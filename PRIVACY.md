# Privacy

This describes what the software does. It is not a legal privacy policy for your business; you are responsible
for the data of the people who message you.

## What the software sends, and to whom

The bot has no telemetry, analytics, licence checks or update checks. Its author receives nothing.

| Service | When | What it receives |
| --- | --- | --- |
| Meta (`graph.facebook.com`) | Always | Your access token, app id and secret (for the token check), the messages and replies the bot sends, and requests for your posts, comments, chats and the profile of people in a conversation |
| Your email provider (SMTP) | Only with `EMAIL_BACKEND=smtp` | The person's email address, the email text (a code, your link), your sender address and SMTP login |
| Let's Encrypt | Caddy, to get the HTTPS certificate | Your domain name, server IP and `ACME_EMAIL` |
| Docker Hub and PyPI | Installing and updating | Your server's IP and which software it downloads |
| GitHub | Only when you run `git clone` or `update.sh` | Your server's IP |

Your server also uses DNS to look up these names. Docker, the operating system and your hosting provider may
have their own reporting, which this project does not control.

## What is stored, on your server only

| Data | Where | Kept |
| --- | --- | --- |
| Instagram id and username of people in a conversation, campaign, state, time of last message | `data/bot.db` | Until you delete it |
| Email address, consent text and time, verification status | `data/bot.db` | Until you delete it |
| Comments already answered (comment id, commenter's id and username, no comment text), and opt-outs | `data/bot.db` | Until you delete it (stops double replies and messages after STOP) |
| Fingerprints (hashes) of received messages, with the sender's id | `data/bot.db` | Until you delete it |
| Incoming webhook events, **including message and comment text** | `data/bot.db` | Removed as soon as they are handled; if handling keeps failing, after 5 tries |
| A message waiting for room under the daily limit (your text, the recipient's id) | `data/bot.db` | Until sent or expired |
| Log of calls to Meta (action, result, error text) and of emails sent (address as a hash) | `data/bot.db` | `LOG_RETENTION_DAYS` (30) |
| Text logs: comment ids, last 4 characters of user ids, message length. No message text | `logs/` | 30 days |
| Docker container logs: the same lines, plus the IP address of web requests | Docker, on your server | Rotated by size (3 files of 10 MB), not by date |
| Copies of all of the above, plus your `.env` | `backups/` | Until you delete them |

The database is **not encrypted**. Anyone with administrator access to the server can read it.

## Who else can see data

- **Meta** carries every comment and message and sees all of it, under Meta's own terms.
- **Your server host** controls the machine and could access the disk or memory.
- **Your email provider** sees the addresses and emails sent through it.
- **If someone installs or maintains the bot for you**, they can see the leads, the logs, the backups and your
  Meta token for as long as they have access to your server. When they are done, remove their access (SSH key or
  password) and create a new token if they saw it.

## Deleting and exporting

- `./botctl export-leads` writes the collected addresses as CSV.
- `./botctl forget <username, email or id>` deletes that person. What stays, without name or email: the ids of
  comments already answered, and, if they sent STOP, their id marked as opted out.
- `forget` does not change old backups, the text logs (deleted after 30 days), Meta's copy of the
  conversation, or emails already sent through your provider.
