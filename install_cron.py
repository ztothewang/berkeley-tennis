#!/usr/bin/env python3
"""Install this standalone project's daily 10am Pacific email on this Mac."""
import argparse
from datetime import datetime
import os
from pathlib import Path
import shlex
import subprocess
import sys

from tennis_digest import STATE, load_config

MARKERS = ('# berkeley-tennis', '# debreu-berkeley-tennis')


def cron_lines(current, runner=None):
    lines = [line for line in current.splitlines()
             if not any(line.rstrip().endswith(marker) for marker in MARKERS)]
    if runner:
        lines.append(f'0 10 * * * {shlex.quote(str(runner))} {MARKERS[0]}')
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--remove', action='store_true')
    args = parser.parse_args()
    current = subprocess.run(['crontab', '-l'], capture_output=True, text=True)
    if current.returncode and 'no crontab for' not in current.stderr:
        raise SystemExit('Cannot read existing crontab: ' + current.stderr.strip())
    os.umask(0o077)
    STATE.mkdir(parents=True, exist_ok=True)
    STATE.chmod(0o700)
    runner = None
    if not args.remove:
        if not str(Path('/etc/localtime').resolve()).endswith('/America/Los_Angeles'):
            raise SystemExit('System timezone must be America/Los_Angeles for 10am Pacific cron.')
        project = Path(__file__).resolve().parent
        env = project / 'env.prod'
        load_config(env)  # Fail before changing cron if configuration is incomplete.
        env.chmod(0o600)
        command = shlex.join([sys.executable, str(project / 'tennis_digest.py'), '--send',
                              '--env-file', str(env), '--state-dir', str(STATE)])
        runner = STATE / 'run.sh'
        runner.write_text('#!/bin/sh\numask 077\nexec ' + command + ' >> '
                          + shlex.quote(str(STATE / 'cron.log')) + ' 2>&1\n', encoding='utf-8')
        runner.chmod(0o700)
    backup = STATE / f'crontab-backup-{datetime.now():%Y%m%d-%H%M%S-%f}.txt'
    backup.write_text(current.stdout, encoding='utf-8')
    subprocess.run(['crontab', '-'], input=cron_lines(current.stdout, runner), text=True, check=True)
    print('Removed tennis schedule.' if args.remove else
          f'Installed daily 10am Pacific email. Project: {project}\nState and logs: {STATE}')


if __name__ == '__main__':
    main()
