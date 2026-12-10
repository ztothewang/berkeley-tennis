# Berkeley tennis email

Daily 10am Pacific emails with 30-minute availability grids for Live Oak and Rose Garden, using Berkeley's public reservation feed.

- Requires Python 3.9+ and a Resend account; no extra dependencies.
- Set `RESEND_API_KEY`, `PRODUCT_EMAIL_FROM`, and comma-separated `TENNIS_RECIPIENTS` in a private, gitignored `env.prod`.
- Install: `chmod 600 env.prod` then `python3 install_cron.py`.
- Preview without sending: `python3 tennis_digest.py`.
- Tests: `python3 -m unittest discover -s tests -v`.
- Runs locally: keep the Mac awake, online, and set to Pacific time at 10am. Missed runs do not catch up.
