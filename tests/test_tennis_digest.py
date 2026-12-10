"""Pure interval tests plus an opt-in live CLI functional test (no mocked city feed)."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime
from html.parser import HTMLParser

from install_cron import cron_lines

SCRIPT = Path(__file__).resolve().parents[1] / 'tennis_digest.py'
spec = importlib.util.spec_from_file_location('tennis_digest', SCRIPT)
tennis = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tennis)


class TennisDigestTests(unittest.TestCase):
    def test_half_hour_is_green_and_fifteen_minutes_is_yellow(self):
        row = {'error': None, 'windows': [(960, 990)], 'booking_hours': [(420, 1320)]}
        self.assertEqual(tennis.block_cell(row, 960, 990), ('open', 'Available'))
        row['windows'] = [(960, 975)]
        self.assertEqual(tennis.block_cell(row, 960, 990),
                         ('partial', 'Available 4:00 PM–4:15 PM'))
        self.assertEqual(tennis.block_cell(row, 990, 1020)[0], 'blocked')

    def test_render_has_empty_half_hour_cells_and_exact_partial_details(self):
        report = {'checked_at': '2026-12-10T10:00:00-08:00', 'start': '2026-12-10',
                  'days': 1, 'courts': [
                      {'park': park, 'court': f'Tennis Court #{i}', 'date': '2026-12-10',
                       'windows': [(600, 630), (960, 975)], 'booking_hours': [(420, 1320)],
                       'error': None} for park in tennis.PARKS.values() for i in (1, 2)]}
        _, text, document = tennis.render(report)
        self.assertTrue(document.isascii())
        self.assertLess(len(document), 102000, 'One-day email must stay below Gmail clipping limit')
        self.assertEqual(document.count('class="hour"'), 16)
        self.assertEqual(document.count('class="half-hour"'), 16)
        self.assertEqual(document.count('data-status="open"'), 4)
        self.assertEqual(document.count('data-status="partial"'), 4)
        self.assertIn('4:00 PM&#8211;4:15 PM', document)
        self.assertIn('4:00 PM–4:15 PM', text)
        class Cells(HTMLParser):
            in_cell = False
            count = 0
            characters = ''

            def handle_starttag(self, tag, attrs):
                if tag == 'td' and dict(attrs).get('class') == 'court-slot':
                    self.in_cell = True
                    self.count += 1

            def handle_endtag(self, tag):
                if tag == 'td':
                    self.in_cell = False

            def handle_data(self, data):
                if self.in_cell:
                    self.characters += data
        parsed = Cells()
        parsed.feed(document)
        self.assertEqual(parsed.count, 128)
        self.assertEqual(parsed.characters, '')

    def test_cron_replaces_legacy_tennis_but_keeps_other_jobs(self):
        current = ('15 9 * * * /some/other/job # unrelated\n'
                   '0 10 * * * /old/run.sh # debreu-berkeley-tennis\n')
        updated = cron_lines(current, Path('/new/run.sh'))
        self.assertIn('15 9 * * * /some/other/job # unrelated', updated)
        self.assertNotIn('/old/run.sh', updated)
        self.assertEqual(updated.count('0 10 * * *'), 1)
        self.assertNotIn('tennis', cron_lines(updated))

    def test_env_parsing_does_not_execute_shell(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / 'env.prod'
            env.write_text("RESEND_API_KEY='test-only'\nPRODUCT_EMAIL_FROM='Tennis <test@example.org>'\n"
                           "PRODUCT_EMAIL_REPLY_TO='$(touch should-not-exist)'\nUNRELATED_SECRET=unused\n"
                           "TENNIS_RECIPIENTS='first@example.org, second@example.org,first@example.org'\n")
            config = tennis.load_config(env)
            self.assertEqual(config['from'], 'Tennis <test@example.org>')
            self.assertEqual(config['reply_to'], '$(touch should-not-exist)')
            self.assertEqual(config['to'], ['first@example.org', 'second@example.org'])
            self.assertNotIn('UNRELATED_SECRET', config)

    def test_recipients_must_be_explicitly_configured(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / 'env.prod'
            for recipients in ('', 'not-an-address', 'first@example.org,broken'):
                env.write_text('RESEND_API_KEY=test-only\nPRODUCT_EMAIL_FROM=test@example.org\n'
                               f'TENNIS_RECIPIENTS={recipients}\n')
                with self.assertRaises(tennis.FeedError):
                    tennis.load_config(env)

    def test_partial_hours_merge_duplicates_and_clip_past(self):
        self.assertEqual(tennis.merge_windows([(600, 630), (600, 630), (630, 660),
                                              (690, 720), (500, 590)], lower=615),
                         [(615, 660), (690, 720)])

    def test_grid_states_and_partial_hour(self):
        row = {'error': None, 'windows': [(600, 660), (960, 990)], 'booking_hours': [(420, 1320)]}
        self.assertEqual(tennis.block_cell(row, 600, 660), ('open', 'Available'))
        self.assertEqual(tennis.block_cell(row, 660, 720), ('blocked', 'Reserved / blocked'))
        self.assertEqual(tennis.block_cell(row, 360, 420), ('outside', 'Outside booking hours'))
        self.assertEqual(tennis.block_cell(row, 960, 1020), ('partial', 'Available 4:00 PM–4:30 PM'))
        row['error'] = 'HTTP 500'
        self.assertEqual(tennis.block_cell(row, 600, 660), ('unknown', 'Unknown'))

    def test_seasonal_hours_not_marked_free(self):
        winter = {'error': None, 'windows': [], 'booking_hours': [(420, 1020)]}
        summer = {'error': None, 'windows': [], 'booking_hours': [(420, 1200)]}
        self.assertEqual(tennis.block_cell(winter, 1080, 1140)[0], 'outside')
        self.assertEqual(tennis.block_cell(summer, 1080, 1140)[0], 'blocked')

    def test_wrong_dates_and_reversed_intervals_rejected(self):
        for end in ('2026-12-11 12:00:00', '2026-12-10 09:00:00'):
            with self.assertRaises(tennis.FeedError):
                tennis.parse_window({'startDtm': '2026-12-10 10:00:00', 'endDtm': end},
                                    date(2026, 12, 10))
        with self.assertRaises(tennis.FeedError):
            tennis.parse_window({}, date(2026, 12, 10))

    def test_display_uses_city_wall_clock_not_ambiguous_epoch(self):
        self.assertEqual(tennis.parse_window({'startDtm': '2026-12-10 16:00:00',
                                              'endDtm': '2026-12-10 16:30:00'}, date(2026, 12, 10)),
                         (960, 990))
        self.assertEqual(tennis.clock(12 * 60), '12:00 PM')
        self.assertEqual(tennis.clock(22 * 60), '10:00 PM')

    def test_failure_digest_is_explicit_and_html_escaped(self):
        report = {'checked_at': '2026-12-10T10:00:00-08:00', 'start': '2026-12-10',
                  'days': 1, 'courts': [{'park': 'Live Oak Park', 'court': 'Tennis Court #1',
                                       'date': '2026-12-10', 'windows': [], 'error': 'HTTP 500'}]}
        title, text, document = tennis.render(report)
        self.assertIn('Unknown', text)
        self.assertIn('4 court lookup(s)', document)
        self.assertIn('not live court occupancy', document)
        self.assertNotIn('<Court>', document)

    @unittest.skipUnless(os.environ.get('TENNIS_LIVE_TEST') == '1', 'Set TENNIS_LIVE_TEST=1 for real city API')
    def test_cli_live_feed_to_reports(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, str(SCRIPT), '--days', '2', '--state-dir', directory],
                                    capture_output=True, text=True, timeout=180)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads((Path(directory) / 'latest.json').read_text())
            self.assertEqual(len(report['courts']), 8)
            self.assertEqual({r['park'] for r in report['courts']}, set(tennis.PARKS.values()))
            for row in report['courts']:
                self.assertIsNone(row['error'], row)
                for start, end in row['windows']:
                    self.assertLess(start, end)
                    self.assertGreaterEqual(start, 0)
                    self.assertLessEqual(end, 1440)
            document = (Path(directory) / 'latest.html').read_text()
            self.assertIn('Check availability &amp; reserve', document)
            self.assertIn('No lights', document)
            self.assertEqual(document.count('class="hour"'), 32)
            self.assertEqual(document.count('class="half-hour"'), 32)
            self.assertEqual(document.count('class="court-slot"'), 256)
            self.assertIn('background:#9bd2b2', document)
            self.assertTrue(document.isascii())
            self.assertFalse((Path(directory) / 'outbox').exists(), 'Preview must not send')



if __name__ == '__main__':
    unittest.main()
