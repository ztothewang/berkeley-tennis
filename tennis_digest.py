#!/usr/bin/env python3
"""Fetch Berkeley's public CivicRec feed and render/send a daily tennis digest.

Standard library only. No city login, database, or application server required.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import html
from html.parser import HTMLParser
import http.cookiejar
import json
import logging
import os
from pathlib import Path
import re
import shlex
from string import Template
import time
from datetime import date, datetime, timedelta
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

TZ = ZoneInfo('America/Los_Angeles')
BASE = 'https://ca-berkeley.civicrec.com/CA/berkeley-ca/catalog'
PARKS = {'17517': 'Live Oak Park', '17568': 'Berkeley Rose Garden'}
STATE = Path.home() / '.local/share/berkeley-tennis'
FORMAT_VERSION = 'half-hour-v3'
LOG = logging.getLogger('tennis')


class FeedError(ValueError):
    pass


class CatalogParser(HTMLParser):
    key = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if 'data-page-data' in attrs:
            data = json.loads(attrs['data-page-data'])
            self.key = data.get('checkoutData', {}).get('key')


def request_text(opener, url, *, payload=None, headers=None):
    """Bounded retries; POST callers must supply an idempotency key."""
    body = None if payload is None else json.dumps(payload).encode()
    for attempt in range(3):
        try:
            request = urllib.request.Request(url, data=body, headers=headers or {})
            with opener.open(request, timeout=25) as response:
                return response.read().decode('utf-8')
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == 2:
                # Don't log request headers, credentials, or server response bodies.
                raise FeedError(f'HTTP {exc.code}') from None
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt == 2:
                raise FeedError('Network request failed after 3 attempts') from None
        time.sleep(2 ** attempt)
    raise AssertionError('unreachable')


class CivicRec:
    def __init__(self):
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.opener.addheaders = [('User-Agent', 'BerkeleyTennisDigest/1.0')]
        parser = CatalogParser()
        parser.feed(request_text(self.opener, BASE))
        if not parser.key or not re.fullmatch(r'[a-f0-9]{32}', parser.key):
            raise FeedError('City catalog session could not be initialized')
        self.key = parser.key

    def get(self, action, *parts):
        path = '/'.join([action, self.key, *(str(p) for p in parts)])
        try:
            data = json.loads(request_text(self.opener, f'{BASE}/{path}'))
        except json.JSONDecodeError:
            raise FeedError('City returned an unreadable response') from None
        if not isinstance(data, dict) or data.get('errors'):
            raise FeedError('City returned an error')
        return data

    def courts(self, park_id):
        data = self.get('getLocationFacilities', 7865, park_id)
        courts = [c for c in data.get('items', [])
                  if c.get('type') == 'reservation' and c.get('text', '').startswith('Tennis Court #')]
        if len(courts) != 2 or {c['text'] for c in courts} != {'Tennis Court #1', 'Tennis Court #2'}:
            raise FeedError('Expected two reservable tennis courts; city catalog changed')
        return sorted(courts, key=lambda c: c['text'])

    def windows(self, court_id, day):
        rates = self.get('getFacilityRates', court_id, day).get('rates')
        if not isinstance(rates, list):
            raise FeedError('City rate data missing')
        # Date-specific public adult rates avoid historical/seasonal templates and
        # restricted program/internal rates. Do not assume an empty rate list is free.
        rates = [r for r in rates if r.get('label', '').startswith('Adult')
                 and str(r.get('account_flag')) == '0']
        if not rates:
            raise FeedError('No public adult reservation hours published for this date')
        windows = []
        booking_hours = []
        for rate in rates:
            start, end = (datetime.fromisoformat(rate[k]) for k in ('from_dtm', 'to_dtm'))
            interval = (start.hour * 60 + start.minute, end.hour * 60 + end.minute)
            if interval[0] >= interval[1]:
                raise FeedError('Invalid published reservation hours')
            booking_hours.append(interval)
            response = self.get('getFacilityHours', court_id, rate['id'], day)
            if not isinstance(response.get('hours'), list):
                raise FeedError('City availability hours missing')
            if response.get('info'):
                raise FeedError('City returned a notice; check the reservation site')
            for slot in response['hours']:
                if str(slot.get('rateType', {}).get('id')) == str(rate['id']):
                    windows.append(parse_window(slot, day))
        return merge_windows(windows), merge_windows(booking_hours)


def parse_window(slot, day):
    try:
        start, end = (datetime.fromisoformat(slot[k]) for k in ('startDtm', 'endDtm'))
        if start.date() != day or end.date() != day or end <= start:
            raise ValueError()
        return (start.hour * 60 + start.minute, end.hour * 60 + end.minute)
    except (KeyError, TypeError, ValueError):
        raise FeedError('City returned an invalid availability interval') from None


def merge_windows(windows, lower=0):
    result = []
    for start, end in sorted(windows):
        start = max(start, lower)
        if start >= end:
            continue
        if result and start <= result[-1][1]:
            result[-1] = (result[-1][0], max(end, result[-1][1]))
        else:
            result.append((start, end))
    return result


def collect(start, days, now):
    results = []
    try:
        client = CivicRec()
    except (FeedError, ValueError) as exc:
        client, startup_error = None, str(exc)
    for park_id, park in PARKS.items():
        try:
            if client is None:
                raise FeedError(startup_error)
            courts = client.courts(park_id)
            discovery_error = None
        except (FeedError, ValueError, KeyError) as exc:
            discovery_error = str(exc)
            courts = [{'text': f'Tennis Court #{i}', 'id': None} for i in (1, 2)]
        for offset in range(days):
            day = start + timedelta(days=offset)
            for court in courts:
                row = {'park': park, 'court': court['text'], 'date': day.isoformat(),
                       'windows': [], 'booking_hours': [], 'error': discovery_error}
                if not row['error']:
                    try:
                        row['windows'], row['booking_hours'] = client.windows(court['id'], day)
                    except (FeedError, ValueError, KeyError, TypeError) as exc:
                        row['error'] = str(exc)
                results.append(row)
    return {'checked_at': now.isoformat(), 'start': start.isoformat(), 'days': days, 'courts': results}


def clock(minutes):
    hour, minute = divmod(minutes, 60)
    return f'{hour % 12 or 12}:{minute:02d} {"AM" if hour < 12 else "PM"}'


def overlap(windows, start, end):
    return merge_windows([(max(a, start), min(b, end)) for a, b in windows
                          if a < end and b > start])


def block_cell(row, start, end):
    """Classify only inside verified booking hours; preserve partial openings."""
    if row['error']:
        return 'unknown', 'Unknown'
    openings = overlap(row['windows'], start, end)
    if openings == [(start, end)]:
        return 'open', 'Available'
    if openings:
        times = ', '.join(f'{clock(a)}–{clock(b)}' for a, b in openings)
        return 'partial', 'Available ' + times
    hours = overlap(row['booking_hours'], start, end)
    if hours == [(start, end)]:
        return 'blocked', 'Reserved / blocked'
    if hours:
        return 'unknown', 'Partly outside booking hours'
    return 'outside', 'Outside booking hours'


def load_config(path):
    """Read only email settings; never execute an env file as shell code."""
    values = {}
    allowed = {'RESEND_API_KEY', 'PRODUCT_EMAIL_FROM', 'SIGNUP_NOTIFICATION_FROM',
               'PRODUCT_EMAIL_REPLY_TO', 'TENNIS_RECIPIENTS'}
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip().removeprefix('export ')
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        if key.strip() in allowed:
            values[key.strip()] = ' '.join(shlex.split(value, comments=True))
    sender = values.get('PRODUCT_EMAIL_FROM') or values.get('SIGNUP_NOTIFICATION_FROM')
    if not values.get('RESEND_API_KEY') or not sender:
        raise FeedError('env.prod requires RESEND_API_KEY and a configured email sender')
    recipients = [address.strip() for address in values.get('TENNIS_RECIPIENTS', '').split(',')
                  if address.strip()]
    if not recipients or any(not re.fullmatch(r'[^@\s,<>]+@[^@\s,<>]+\.[^@\s,<>]+', address)
                             for address in recipients):
        raise FeedError('env.prod requires TENNIS_RECIPIENTS as comma-separated email addresses')
    recipients = list(dict.fromkeys(recipients))
    return {'resend_api_key': values['RESEND_API_KEY'],
            'from': sender if '<' in sender else f'Berkeley Tennis <{sender}>',
            'to': recipients, 'reply_to': values.get('PRODUCT_EMAIL_REPLY_TO')}


def render(report):
    """Render the approved light email with empty half-hour cells and bold hours."""
    checked = datetime.fromisoformat(report['checked_at']).astimezone(TZ)
    title = f'Berkeley tennis - {date.fromisoformat(report["start"]):%a, %b %d}'
    meta = f'Checked {checked:%-I:%M %p} &middot; 30-min blocks &middot; Pacific'
    note = ('Each row covers the following 30 minutes. These are city reservation records, '
            'not live court occupancy. Openings can change after this check. '
            'Outside booking hours and unknown cells are not verified as free. '
            'Short openings may not meet the city\'s minimum booking duration. '
            'Rose Garden Court 3 is not in the reservation feed.')
    colors = {'open': '#9bd2b2', 'partial': '#f3ce80', 'blocked': '#e8ece9',
              'unknown': '#ddd5ee', 'outside': '#ffffff'}
    template = Template(Path(__file__).with_name('email_card.html').read_text(encoding='utf-8'))
    text = [title, f'Checked {checked:%b %d at %-I:%M %p %Z} | All times Pacific', '', note]
    sections = []
    for offset in range(report['days']):
        day = date.fromisoformat(report['start']) + timedelta(days=offset)
        day_label = day.strftime('%A, %B %-d')
        courts = []
        for park in PARKS.values():
            for number in (1, 2):
                court_name = f'Tennis Court #{number}'
                match = next((r for r in report['courts'] if r['park'] == park
                              and r['date'] == day.isoformat() and r['court'] == court_name), None)
                courts.append(match or {'park': park, 'court': court_name, 'error': 'Missing court data',
                                         'windows': [], 'booking_hours': []})
        text.extend(['', day_label])
        failed = [r for r in courts if r['error']]
        warning = (f'<p style="margin:16px 0;padding:12px;background:#eee9f5;color:#4f3d68;'
                   f'font-size:12px;line-height:18px">{len(failed)} court lookup(s) could not be verified. '
                   'Purple means unknown, not available.</p>' if failed else '')
        rows, partials = [], []
        for start in range(360, 1320, 30):
            end = start + 30
            whole_hour = start % 60 == 0
            border = 'border-top:1px solid #d4dcd6;' if whole_hour else ''
            padding = '5px 2px 2px' if whole_hour else '2px 2px 5px'
            time_style = (f'{border}padding:{padding};padding-left:0;text-align:left;font-size:11px;'
                          f'line-height:20px;white-space:nowrap;font-weight:{700 if whole_hour else 400};'
                          f'color:{"#222825" if whole_hour else "#59645e"};')
            cells = []
            line = [f'{clock(start)} to {clock(end)}']
            for index, court in enumerate(courts):
                if index == 2:
                    cells.append(f'<td aria-hidden="true" style="{border}padding:0;width:4%"></td>')
                status, label = block_cell(court, start, end)
                accessible = html.escape(f'{court["park"]}, {court["court"]}: {label}', quote=True)
                outline = 'border:1px dashed #c8d0ca;box-sizing:border-box;' if status == 'outside' else ''
                cells.append(f'<td class="court-slot" data-status="{status}" aria-label="{accessible}" '
                             f'style="{border}padding:{padding};width:18.5%">'
                             f'<div class="slot" style="display:block;height:20px;line-height:20px;'
                             f'border-radius:3px;background:{colors[status]};{outline}"></div></td>')
                line.append(f'{court["park"]}, {court["court"]}: {label}')
                if status == 'partial':
                    park_label = 'Live Oak' if court['park'] == 'Live Oak Park' else 'Rose Garden'
                    court_label = court['court'].replace('Tennis Court #', 'Court ')
                    partials.append(f'{park_label}, {court_label}: {label.removeprefix("Available ")}')
            text.append(' | '.join(line))
            rows.append(f'<tr class="{"hour" if whole_hour else "half-hour"}"><th scope="row" '
                        f'style="{time_style}">{clock(start)}</th>{"".join(cells)}</tr>')
        details = ''
        if partials:
            details = ('<p style="margin:14px 0 0;padding:11px 0 0;border-top:1px solid #e4e8e5;'
                       'font-size:12px;line-height:19px;color:#59645e">'
                       '<b style="font-weight:600;color:#222825">Openings under 30 minutes</b><br>'
                       + '<br>'.join(html.escape(p) for p in partials) + '</p>')
        sections.append(template.substitute(day=day_label, meta=meta, warning=warning,
                                           rows=''.join(rows), details=details, note=html.escape(note),
                                           booking=html.escape(BASE, quote=True)))
    text.append('\nCheck availability & reserve: ' + BASE)
    document = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                '<meta name="color-scheme" content="light"><meta name="supported-color-schemes" content="light">'
                f'<title>{html.escape(title)}</title>'
                '<style>:root{color-scheme:only light}body{margin:0!important} '
                '@media(max-width:420px){.email-paper{padding:22px 14px 20px!important;'
                'border-radius:12px!important}.email-title{font-size:26px!important;line-height:32px!important}'
                '.park-name{font-size:13px!important}}</style></head>'
                '<body style="margin:0;padding:16px 0;background:#f6f7f6;color:#222825;'
                'font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Arial,sans-serif">'
                + ''.join(sections) + '</body></html>')
    # ASCII wire HTML is unambiguous even in clients that guess the wrong charset.
    return title, '\n'.join(text), document.encode('ascii', 'xmlcharrefreplace').decode('ascii')


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(content, encoding='utf-8')
    temporary.replace(path)


def send_pending(state, config, report):
    """Freeze the payload before sending so retries reuse exactly the same email."""
    recipients = config['to']
    identity = hashlib.sha256(json.dumps([config['from'], sorted(recipients)]).encode()).hexdigest()[:16]
    key = f'berkeley-tennis/{FORMAT_VERSION}/{report["start"]}/{identity}'
    path = state / 'outbox' / f'{report["start"]}-{identity}-{FORMAT_VERSION}.json'
    if path.exists():
        envelope = json.loads(path.read_text())
        if envelope.get('email_id'):
            LOG.info('Already sent: %s', envelope['email_id'])
            return envelope['email_id']
        age = datetime.now(TZ) - datetime.fromisoformat(envelope['created_at'])
        if age > timedelta(hours=23):
            raise FeedError('Unconfirmed outbox entry is older than 23 hours; inspect Resend before retrying')
    else:
        title, text, document = render(report)
        envelope = {'created_at': datetime.now(TZ).isoformat(), 'payload': {
            'from': config['from'], 'to': recipients, 'subject': title,
            'text': text, 'html': document}}
        if config.get('reply_to'):
            envelope['payload']['reply_to'] = config['reply_to']
        atomic_write(path, json.dumps(envelope, indent=2))
    opener = urllib.request.build_opener()
    opener.addheaders = [('User-Agent', 'BerkeleyTennisDigest/1.0')]
    response = json.loads(request_text(opener, 'https://api.resend.com/emails', payload=envelope['payload'], headers={
        'Authorization': f'Bearer {config["resend_api_key"]}', 'Content-Type': 'application/json',
        'Idempotency-Key': key}))
    if not response.get('id'):
        raise FeedError('Resend did not return an email ID')
    envelope['email_id'] = response['id']
    atomic_write(path, json.dumps(envelope, indent=2))
    LOG.info('Resend accepted email: %s', response['id'])
    return response['id']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', type=date.fromisoformat, help='Default: today in Berkeley')
    parser.add_argument('--days', type=int, choices=range(1, 8), default=1)
    parser.add_argument('--send', action='store_true', help='Send once per report date and recipient set')
    parser.add_argument('--state-dir', type=Path, default=STATE)
    parser.add_argument('--env-file', type=Path, default=Path(__file__).with_name('env.prod'))
    args = parser.parse_args()
    os.umask(0o077)
    args.state_dir.mkdir(parents=True, exist_ok=True)
    with (args.state_dir / 'run.lock').open('w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            LOG.info('Another run is already active')
            return
        config = load_config(args.env_file) if args.send else None
        now = datetime.now(TZ)
        start = args.date or now.date()
        report = collect(start, args.days, now)
        title, text, document = render(report)
        for filename, content in [('latest.json', json.dumps(report, indent=2)),
                                  ('latest.html', document), ('latest.txt', text)]:
            atomic_write(args.state_dir / filename, content)
        LOG.info('Checked %s court-days; %s unknown; report: %s', len(report['courts']),
                 sum(bool(r['error']) for r in report['courts']), args.state_dir / 'latest.html')
        if args.send:
            send_pending(args.state_dir, config, report)
        else:
            print(text)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    try:
        main()
    except Exception as exc:
        LOG.error('%s: %s', type(exc).__name__, str(exc))
        raise SystemExit(1)
