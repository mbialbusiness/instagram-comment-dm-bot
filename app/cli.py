"""Commands: botctl <command> (see README). None of them sends a message."""

from __future__ import annotations

import argparse
import getpass
import secrets
import sys

from app import __version__
from app.auth import hash_password
from app.config import ConfigError, load_settings, require_credentials
from app.db import Database
from app.privacy import export_leads, forget


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="botctl")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (("serve", "run the bot"), ("check", "check .env and campaigns.yaml"), ("status", "counts"),
                       ("connect", "check the token and subscribe to webhooks (contacts Meta)"),
                       ("resume", "lift a sending pause"), ("version", "show the version"),
                       ("hash-password", "create ADMIN_PASSWORD_HASH"), ("new-secret", "create a random secret")):
        sub.add_parser(name, help=text)
    export = sub.add_parser("export-leads", help="print collected emails as CSV")
    export.add_argument("--include-opted-out", action="store_true")
    drop = sub.add_parser("forget", help="delete one person's data")
    drop.add_argument("who", help="username, email or Instagram id")
    args = parser.parse_args(argv)

    if args.command == "version":
        print(__version__)
    elif args.command == "new-secret":
        print(secrets.token_urlsafe(48))
    elif args.command == "hash-password":
        password = getpass.getpass("Password (at least 10 characters): ")
        if len(password) < 10 or password != getpass.getpass("Repeat: "):
            print("Too short, or the two did not match.")
            return 1
        print(hash_password(password))
    elif args.command == "serve":
        import uvicorn

        uvicorn.run("app.server:app", host="0.0.0.0", port=8000)  # published on localhost only, see compose
    else:
        try:
            settings = load_settings()
            if args.command in ("check", "connect"):
                require_credentials(settings)
            if args.command == "check":
                print(f"OK: {sum(c.enabled for c in settings.campaigns)} campaign(s) enabled")
                return 0
        except ConfigError as exc:
            print(f"Problem: {exc}")
            return 1
        db = Database(settings.data_dir / "bot.db")
        try:
            if args.command == "connect":
                from app.client import APIError, InstagramClient

                try:
                    print(InstagramClient(settings, db).connect())
                except APIError as exc:
                    print(f"Problem: {exc}")
                    return 1
            elif args.command == "export-leads":
                export_leads(db, sys.stdout, include_opted_out=args.include_opted_out)
            elif args.command == "forget":
                print(f"Deleted data for {forget(db, args.who)} person(s). Old backups still contain it.")
            elif args.command == "resume":
                db.reset_breaker()
                print("Sending resumed.")
            else:
                from app.bot import Bot
                from app.client import InstagramClient
                from app.server import summary

                for key, value in summary(Bot(settings, db, InstagramClient(settings, db))).items():
                    print(f"{key}: {value}")
        finally:
            db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
