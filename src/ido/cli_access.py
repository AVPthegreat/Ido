"""`ido users|keys|demo-seed`: API access administration + demo data (lane human).

  ido users create <login> --role REVIEWER [--repos owner/a,owner/b]
  ido users list
  ido keys create <login> [--name dashboard] [--scopes read,resolve] [--days 90]
  ido keys list [<login>]
  ido keys revoke <prefix>
  ido demo-seed

Runs against IDO_DATABASE_URL directly (no API key needed: whoever can run
this already holds the database credentials). A key's plaintext is printed
once and never stored.
"""

from __future__ import annotations

import argparse
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker


def register(sub: Any) -> None:
    users = sub.add_parser("users", help="Manage API users (RBAC roles)")
    users_sub = users.add_subparsers(dest="users_action", required=True)
    uc = users_sub.add_parser("create", help="Create or update a user")
    uc.add_argument("login", help="GitHub username")
    uc.add_argument(
        "--role", default="VIEWER", choices=["REPO_ADMIN", "REVIEWER", "VIEWER"], type=str.upper
    )
    uc.add_argument("--repos", default=None, help="Comma-separated owner/name allowlist")
    users_sub.add_parser("list", help="List users")

    keys = sub.add_parser("keys", help="Manage API keys")
    keys_sub = keys.add_subparsers(dest="keys_action", required=True)
    kc = keys_sub.add_parser("create", help="Create a key (printed once)")
    kc.add_argument("login")
    kc.add_argument("--name", default="")
    kc.add_argument("--scopes", default=None, help="Comma-separated: read,resolve,admin")
    kc.add_argument("--days", type=int, default=None, help="Expire after N days")
    kl = keys_sub.add_parser("list", help="List keys (prefixes only)")
    kl.add_argument("login", nargs="?", default=None)
    kr = keys_sub.add_parser("revoke", help="Revoke a key by prefix")
    kr.add_argument("prefix")

    sub.add_parser(
        "demo-seed", help="Load the labelled demo dataset (repos ido-demo/*) for the dashboard"
    )


def _session() -> Session:
    import ido.db.models  # noqa: F401 - register tables
    from ido.db.session import get_engine

    return sessionmaker(bind=get_engine(), expire_on_commit=False)()


def dispatch(args: argparse.Namespace) -> bool:
    if args.command not in ("users", "keys", "demo-seed"):
        return False
    session = _session()
    try:
        if args.command == "users":
            _users(session, args)
        elif args.command == "keys":
            _keys(session, args)
        else:
            from ido.demo.seed import seed_demo

            print(seed_demo(session))
        session.commit()
    finally:
        session.close()
    return True


def _users(session: Session, args: argparse.Namespace) -> None:
    from ido.api.v1.auth import create_user
    from ido.db.models_human import User

    if args.users_action == "create":
        repos = [r.strip() for r in args.repos.split(",") if r.strip()] if args.repos else None
        user = create_user(session, args.login, args.role, repos)
        scope = ", ".join(user.allowed_repositories or []) or "all repositories"
        print(f"user {user.github_username}: role {user.role}, access: {scope}")
    else:
        for u in session.scalars(select(User).order_by(User.github_username)):
            scope = ", ".join(u.allowed_repositories or []) or "all"
            state = "active" if u.is_active else "disabled"
            print(f"{u.github_username:24} {u.role:11} {state:8} repos: {scope}")


def _keys(session: Session, args: argparse.Namespace) -> None:
    from ido.api.v1.auth import create_api_key, revoke_api_key
    from ido.db.models_human import ApiKey, User

    if args.keys_action == "create":
        user = session.scalar(select(User).where(User.github_username == args.login))
        if user is None:
            raise SystemExit(f"no user {args.login!r}; run `ido users create` first")
        scopes = [s.strip() for s in args.scopes.split(",")] if args.scopes else None
        try:
            key, token = create_api_key(
                session, user, name=args.name, scopes=scopes, expires_in_days=args.days
            )
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
        print(f"key {key.prefix} for {user.github_username} (scopes: {', '.join(key.scopes)})")
        print("Copy it now; it is not stored and cannot be shown again:")
        print(token)
    elif args.keys_action == "list":
        query = select(ApiKey, User).join(User, User.id == ApiKey.user_id).order_by(ApiKey.id)
        if args.login:
            query = query.where(User.github_username == args.login)
        for key, user in session.execute(query).all():
            state = "revoked" if key.revoked_at else "active"
            print(
                f"{key.prefix}  {user.github_username:20} {state:8} "
                f"scopes={','.join(key.scopes)} name={key.name!r} "
                f"last_used={key.last_used_at or '-'}"
            )
    elif not revoke_api_key(session, args.prefix):
        raise SystemExit(f"no active key with prefix {args.prefix!r}")
    else:
        print(f"revoked {args.prefix}")
