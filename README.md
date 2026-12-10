# Berkeley tennis email

A local daily email for **Live Oak and Rose Garden**, sent at **10am Pacific** to
recipients configured privately in `env.prod`. Python 3.9+ standard library only.
No website, server, database, or Debreu application dependency.

The email shows today's 6am-10pm schedule for both reservable courts in each park.
Each empty colored cell is 30 minutes. Full hours have bold labels and dividers:

- Green: the full 30 minutes are available.
- Yellow: less than 30 minutes are available; exact openings appear below the grid.
- Gray: reserved or blocked.
- Dashed white: outside published booking hours, not verified as available.
- Purple: lookup failed or availability is unknown; an explicit warning is included.

The email includes plain text and ASCII-safe HTML with inline styles. The approved
design reference is in `design/tennis-email-half-hour.html`.

## Local setup

Create a private, gitignored `env.prod` in this repository with:

```dotenv
RESEND_API_KEY=your_key
PRODUCT_EMAIL_FROM=your_verified_sender_address
PRODUCT_EMAIL_REPLY_TO=your_reply_address
TENNIS_RECIPIENTS=first@example.com,second@example.com
```

`SIGNUP_NOTIFICATION_FROM` is also accepted as a fallback sender.
Only these mail settings are read. Recipient addresses have no defaults in code
and belong only in `env.prod`. The env file is parsed, never executed.

```bash
chmod 600 env.prod
python3 install_cron.py
```

The installer preserves unrelated cron entries, replaces the previous tennis entry,
and checks the Mac's timezone is `America/Los_Angeles`. It uses an absolute Python
path and runs the code directly from this repository, reading its own `env.prod`.
Code updates therefore take effect on the next run; keep this repository in place.

**The Mac must be awake and online at 10am. Cron does not catch up missed runs.**
Keep its timezone set to Pacific. The schedule follows daylight saving time.

## Preview, send, inspect

```bash
# Read the real city feed and save reports without sending.
python3 tennis_digest.py

# Run exactly what cron runs. Already-sent dates are skipped.
~/.local/share/berkeley-tennis/run.sh

crontab -l
tail -30 ~/.local/share/berkeley-tennis/cron.log

# Remove only the tennis schedule; retain reports and delivery records.
python3 install_cron.py --remove
```

State lives under `~/.local/share/berkeley-tennis/` (mode 0700). `latest.html`,
`latest.txt`, and `latest.json` hold the latest report. `outbox/` records the exact
payload and accepted Resend ID. Credentials stay in this repository's `env.prod`
(mode 0600) and never enter Git or logs. Do not delete outbox entries to retry an
uncertain delivery: the exact payload is frozen before sending, retries use the
same Resend idempotency key, and unconfirmed sends older than 23 hours require
manual inspection. A process lock prevents simultaneous sends. Delivery identity
includes the date, recipients, sender, and email format version.

`--date YYYY-MM-DD`, `--days 1..7`, `--state-dir PATH`, and `--env-file PATH` are
available for inspection. Cron sends one day; longer multi-day HTML can be clipped
by email clients. A dry run never sends mail.

## Public data source

The checker creates an anonymous session at
https://ca-berkeley.civicrec.com/CA/berkeley-ca/catalog and calls the same public
`getLocationFacilities`, `getFacilityRates`, and `getFacilityHours` endpoints as
the city's reservation UI. It does not use the third-party tennis site.

Date-specific public adult rates determine reservation hours. Overlapping opening
intervals are merged; `startDtm` and `endDtm` are treated as Berkeley wall-clock
times. Failed lookups never become available blocks. Requests have bounded retries.

Reservation availability is not physical court occupancy. Short openings may not
meet minimum booking duration. Rose Garden has no lights; Court 3 is absent from
the feed and is not shown. Outside booking hours is not assumed free.

## Verification

```bash
python3 -m unittest discover -s tests -v
TENNIS_LIVE_TEST=1 python3 -m unittest discover -s tests -v
```

The opt-in functional test fetches two days from the real city API and verifies
the generated reports without sending. Pure tests cover half-hour status rules,
partial windows, date parsing, missing data, escaping/encoding, and cron replacement.
