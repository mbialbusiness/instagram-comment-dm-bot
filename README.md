# Instagram comment-to-DM bot

> **Beta (0.9.0).** This is a new release. It has **not yet been tested on a fresh server or against Meta**: the
> Docker image has never been built and the install, update and rollback scripts have never been run. The
> automated tests use a fake Meta. Please report problems in
> [GitHub Issues](https://github.com/mbialbusiness/instagram-comment-dm-bot/issues).

Someone comments your keyword on your post. The bot sends them a private message, and then your link.
It runs on your own server, with your own Meta app, for one Instagram account.

- No telemetry, analytics, licence checks or calls home. See [PRIVACY.md](PRIVACY.md).
- Optional per campaign: follow requirement, email collection, one follow-up.
- A daily send limit, random pauses between messages, STOP handling and an automatic pause when Meta objects.
- Free software under the [AGPL-3.0](LICENSE).

## Need help installing?

Can't install it? I'll set it up on your own server for $99 one-time.
Email [info@mbial.com](mailto:info@mbial.com?subject=Bot%20setup).

## Warning

**Instagram can restrict or disable accounts that send automated messages. You use this at your own risk.**
The limits in this bot lower the risk; they do not remove it. You are responsible for following Meta's terms and
the privacy laws that apply to you.

## What you need

- An Instagram **professional** (business or creator) account that is **public**
- A Facebook Page you manage, linked to that Instagram account
- A Facebook account registered at [developers.facebook.com](https://developers.facebook.com), and a Meta
  business portfolio
- A small Linux server (Ubuntu, 1 GB RAM) with a public IP and ports 80 and 443 open
- A domain or subdomain you can point at that server
- The web address of your privacy policy
- Basic comfort with typing commands over SSH

**Costs:** the software is free. You pay your own providers for the server, the domain and, if you use it, an
email sending service.

## About the Meta steps

The steps below follow Meta's developer documentation as read on 30 December 2026, but **nobody has walked
through them with this release**. Screen names may differ. Lines marked **Unverified** are the ones to watch.

### Standard or Advanced Access? (unverified)

Meta's own pages disagree, and we have not settled it:

| Meta page | What it says |
| --- | --- |
| [Webhook setup](https://developers.facebook.com/documentation/instagram-platform/webhooks/setup) | With Facebook Login, comment webhooks need **Advanced Access** |
| [Access levels](https://developers.facebook.com/docs/graph-api/overview/access-levels/) | **Standard Access** only works for people who have a role on your app |
| [Instagram Platform overview](https://developers.facebook.com/docs/instagram-platform/overview/) | Standard Access is enough if your app only serves your own account |

Advanced Access means App Review, and can require business verification. To find out what you need, finish the
setup, then comment from an account with **no role** on your app and check the log (see
[Test it](#7-test-it)). If you only ever see `(backup scan)`, webhooks are not reaching you.

## 1. Prepare Instagram

1. Switch your account to professional and make sure it is public.
2. Link it to your Facebook Page.
3. In Instagram: Settings > Messages and story replies > Message controls > Connected tools > turn on
   **Allow access to messages**.

## 2. Create the Meta app

1. Open [developers.facebook.com/apps/creation](https://developers.facebook.com/apps/creation/). Enter a name and
   contact email, choose the use case **Other**, then the type **Business**, and connect your business portfolio.
   **Unverified:** Meta has been changing this flow.
2. In the app dashboard, find **Instagram** and click **Set up**.
3. Choose **API setup with Facebook login**, not "API setup with Instagram login".
4. Under **App settings > Basic**, copy the **App ID** and **App secret**, and add your privacy policy address.

## 3. Permissions and token

1. Open [Business settings > System users](https://business.facebook.com/settings/system-users) and add a system
   user in the same business portfolio as the app.
2. Assign it your app, your Facebook Page and your Instagram account, with full control.
3. Generate a token for your app. Choose **never expires**, and select:

   `instagram_basic`, `instagram_manage_comments`, `instagram_manage_messages`, `pages_show_list`,
   `pages_read_engagement`, `pages_manage_metadata`, `pages_messaging`, `business_management`

   **Unverified:** that all eight are needed, or that they are enough. Meta's pages also mention that installing
   an app on a system user may require Standard Access for Ads Management.
4. Find your Instagram account id. Run this on any Linux or macOS terminal; the token is not saved in history:

   ```sh
   read -rsp "Token: " T; echo
   curl -s -H "Authorization: Bearer $T" \
     "https://graph.facebook.com/v27.0/me/accounts?fields=name,instagram_business_account{id,username}"
   unset T
   ```

   The number under `instagram_business_account` is your `IG_USER_ID`. **Unverified.**

Treat the token like a password.

## 4. Prepare the server

1. In your domain's DNS, add an **A record** (for example `bot.example.com`) pointing to the server's IP.
2. Log in to the server as root and install git and Docker:

   ```sh
   apt-get update && apt-get install -y git curl && curl -fsSL https://get.docker.com | sh
   ```

## 5. Install and create your first campaign

```sh
git clone https://github.com/mbialbusiness/instagram-comment-dm-bot.git
cd instagram-comment-dm-bot
git checkout v0.9.0
./scripts/install.sh
nano .env
```

Fill in `BOT_DOMAIN`, `ACME_EMAIL`, `IG_APP_ID`, `IG_APP_SECRET`, `IG_ACCESS_TOKEN` and `IG_USER_ID`. For
`WEBHOOK_VERIFY_TOKEN`, run `./botctl new-secret` and paste the result. Keep `DAILY_SEND_CAP` low at first.

```sh
nano campaigns.yaml
```

A minimal campaign:

```yaml
campaigns:
  - id: guide
    keywords: ["guide"]
    match: exact               # only a comment that is just "guide"
    link: "https://example.com/your-guide"
    public_replies: ["Sent you a DM!"]
```

[campaigns.example.yaml](campaigns.example.yaml) shows every option. Then start the bot:

```sh
docker compose up -d --build
docker compose ps          # the bot should show "healthy"
./botctl check
```

Edit `.env` and `campaigns.yaml` with `nano`: some editors replace the file, and the bot can then no longer read
it. After a change, run `docker compose restart bot`.

## 6. Webhook

1. In the app dashboard, open the webhook settings of your Instagram setup.
2. Callback URL: `https://<your domain>/webhook`. Verify token: the `WEBHOOK_VERIFY_TOKEN` from `.env`. Verify and
   save.
3. Subscribe to `comments`, `messages` and `messaging_postbacks`.
4. Publish the app (**Live** mode). Meta says webhooks are only delivered to published apps.
   **Unverified:** one Meta page says publishing needs a verified business; another says apps used only by people
   with a role do not.
5. Subscribe your Page:

   ```sh
   ./botctl connect
   ```

   It should answer `Connected @yourname through the Page '...'`. **Unverified:** this command has never run
   against Meta.

## 7. Test it

```sh
docker compose logs -f bot
```

1. From a **second account** with no role on your app, comment your keyword on one of your posts.
2. The log shows `Comment ... (webhook) ...` if Meta's webhook delivered it, or `(backup scan)` if the bot found
   it by itself, up to 3 minutes later.
3. The second account gets a private message (check **Message requests**). Tap the button; the link arrives.
4. Send `STOP` from the second account. Nothing more is sent to it.

## Commands

| Command | What it does |
| --- | --- |
| `./botctl check` | Checks `.env` and `campaigns.yaml` |
| `./botctl connect` | Checks the token and subscribes your Page to webhooks |
| `./botctl status` | Sends today, queue, opt-outs, errors |
| `./botctl export-leads > leads.csv` | Collected email addresses (opted-out people left out) |
| `./botctl forget <username, email or id>` | Deletes one person's data |
| `./botctl resume` | Lifts the pause after Meta restriction errors. Find the cause first |
| `./botctl hash-password`, `./botctl new-secret` | For the settings in `.env` |
| `docker compose logs -f bot` | Live log |

**Status page (optional):** set `ADMIN_USERNAME`, `ADMIN_PASSWORD_HASH` and `SESSION_SECRET` in `.env`. It is not
public. Run `ssh -L 8000:127.0.0.1:8000 root@your-server` on your computer and open
`http://127.0.0.1:8000/status`.

**Email (optional):** set `collect_email: true` in a campaign. Addresses are saved on your server. To also email
the link, set `EMAIL_BACKEND=smtp` and the SMTP settings; the person must first type back a code sent to them.

## How the daily limit works

`DAILY_SEND_CAP` counts messages, not people. One person uses 2 messages (private reply and link), plus 1 for
each of: public reply, follow requirement, follow-up; email collection adds 2, or 3 with SMTP. A new person's
conversation starts only if there is room left to finish it. Otherwise the comment waits, and is answered when
there is room, within Meta's 7-day window. The day starts at 00:00 UTC.

A person who sends STOP (or "unsubscribe" or "cancel") is recorded immediately and gets nothing more.

## Troubleshooting

| Problem | What to check |
| --- | --- |
| The bot is not "healthy" | `docker compose logs bot` names the missing or wrong setting |
| No HTTPS certificate | The A record points to the server, ports 80 and 443 are open: `docker compose logs caddy` |
| Meta cannot verify the callback | The address ends in `/webhook` and the verify token matches `.env` |
| Only `(backup scan)` appears | App is Live, fields are subscribed, `./botctl connect` worked, access level (above) |
| Nothing happens on a comment | Keyword and `match` setting; replies to comments and your own comments are ignored; `./botctl status` for a queue or a pause |
| The commenter sees no message | Their **Message requests** folder |
| The bot cannot read `.env` or `campaigns.yaml` | Run `./scripts/install.sh` again, then restart |
| `./botctl connect` fails | Permissions in step 3, and that the Page is linked to the Instagram account |

## Updating

Updates are never installed automatically. Read [CHANGELOG.md](CHANGELOG.md), then:

```sh
./scripts/update.sh v0.9.1     # the version you want
```

This backs up the database and your settings, switches to that version and rebuilds. Your `.env`,
`campaigns.yaml` and data are kept, and the database is upgraded automatically. If the new version does not
start, it rolls back by itself. To go back later:

```sh
./scripts/rollback.sh backups/<time>
```

Rolling back restores the database as it was at the backup (STOP requests received since then are kept).

`./scripts/backup.sh` makes a backup at any time. Backups hold personal data and your secrets, stay on your
server and are not deleted for you. **The backup, update and rollback scripts are unverified:** after your first
backup, check that `backups/<time>/bot.db` is not empty.

## Limits of this version

- One Instagram account per install.
- Campaigns are edited in `campaigns.yaml`; there is no web editor.
- If the server crashes in the middle of sending, one message can be repeated. A comment is never privately
  answered twice, because Meta allows only one private reply per comment.

## Reporting problems

Open a [GitHub Issue](https://github.com/mbialbusiness/instagram-comment-dm-bot/issues) with the step, what you
expected and the error. Issues are public: **never include your `.env`, token, app secret, or other people's
names or emails.**

## Tests

```sh
pip install -r requirements-dev.txt
pytest
```
