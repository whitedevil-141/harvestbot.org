"""Operator CLI. Run from apps/api:

    python -m app.cli create-admin you@example.com
    python -m app.cli reset-password you@example.com
    python -m app.cli list-admins
    python -m app.cli revoke-sessions you@example.com
    python -m app.cli clear-throttle you@example.com    # unlock after failed sign-ins

There is no default account and no signup endpoint: the first admin is created
here, by someone with shell access and DATABASE_URL.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys

from sqlalchemy import delete, select

from app.core.config import get_settings
from app.db.models import AdminUser, AuthAttempt
from app.db.session import create_engine, create_sessionmaker
from app.modules.auth import passwords, service


def _prompt_password(args: argparse.Namespace) -> str:
    if args.password:
        return args.password
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat password: "):
        raise SystemExit("Passwords do not match.")
    return first


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    if not settings.database_url:
        print("DATABASE_URL is not set.", file=sys.stderr)
        return 2
    engine = create_engine(settings)
    sm = create_sessionmaker(engine)
    try:
        async with sm() as db:
            if args.command == "create-admin":
                user = await service.create_admin(db, args.email, _prompt_password(args))
                print(f"Created admin {user.email}")
            elif args.command == "reset-password":
                email = service.normalize_email(args.email)
                user = (await db.execute(select(AdminUser).where(AdminUser.email == email))).scalar_one_or_none()
                if not user:
                    print(f"No admin with email {email}", file=sys.stderr)
                    return 1
                new = _prompt_password(args)
                passwords.validate_policy(new, email=email)
                user.password_hash = passwords.hash_password(new)
                revoked = await service.revoke_all(db, user.id)
                await db.commit()
                print(f"Password reset for {email}; {revoked} session(s) revoked")
            elif args.command == "revoke-sessions":
                email = service.normalize_email(args.email)
                user = (await db.execute(select(AdminUser).where(AdminUser.email == email))).scalar_one_or_none()
                if not user:
                    print(f"No admin with email {email}", file=sys.stderr)
                    return 1
                print(f"{await service.revoke_all(db, user.id)} session(s) revoked")
                await db.commit()
            elif args.command == "clear-throttle":
                # The per-account failure cap is keyed on the email alone, so anyone
                # who knows an admin's address can keep it locked. This is the way out.
                email = service.normalize_email(args.email)
                result = await db.execute(
                    delete(AuthAttempt).where(AuthAttempt.email == email, AuthAttempt.succeeded.is_(False))
                )
                await db.commit()
                print(f"Cleared {result.rowcount} failed sign-in attempt(s) for {email}")
            elif args.command == "list-admins":
                for u in (await db.execute(select(AdminUser).order_by(AdminUser.created_at))).scalars():
                    print(
                        f"{u.email}\t{'active' if u.is_active else 'disabled'}\t2fa={'on' if u.totp_enabled else 'off'}"
                    )
    except (service.AuthError, passwords.WeakPassword) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        await engine.dispose()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="app.cli", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("create-admin", "reset-password"):
        p = sub.add_parser(name)
        p.add_argument("email")
        p.add_argument("--password", help="Avoid: visible in shell history. Prompted if omitted.")
    sub.add_parser("revoke-sessions").add_argument("email")
    sub.add_parser("clear-throttle", help="Unlock an account locked by failed sign-ins").add_argument("email")
    sub.add_parser("list-admins")
    raise SystemExit(asyncio.run(_run(parser.parse_args())))


if __name__ == "__main__":
    main()
