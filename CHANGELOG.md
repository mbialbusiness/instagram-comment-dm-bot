# Changelog

Versions follow MAJOR.MINOR.PATCH. A MAJOR change means you have something to do by hand; it is described here.

## 0.9.0 (beta)

First public release. Not yet tested on a fresh server or against Meta.

- Keyword comment → private reply → link, with optional follow requirement, email collection and follow-up
- Daily message limit that only starts conversations it can finish, account-wide pacing, STOP handling,
  pause after repeated Meta restriction errors
- Email sending off by default; with SMTP, the address is verified by a code first
- Export leads, delete one person's data, 30-day log cleanup
- Automatic database migrations, backup, update and rollback scripts
