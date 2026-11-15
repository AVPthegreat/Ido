"""`ido users|keys|demo-seed`: API access administration + demo data (lane human).

  ido users create <login> --role REVIEWER [--repos owner/a,owner/b] [--github-id N | --no-github]
  ido users bind-github <login> [--github-id N]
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
import sys
from typing import Any

from sqlalchemy import func, select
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
    _github_args(uc, allow_skip=True)
    ub = users_sub.add_parser(
        "bind-github",
        help="Link (or re-link) a user to their GitHub account id, for 'Sign in with GitHub'",
    )
    ub.add_argument("login")
    _github_args(ub, allow_skip=False)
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


def _github_args(parser: Any, *, allow_skip: bool) -> None:
    parser.add_argument(
        "--github-id",
        type=int,
        default=None,
        help="GitHub's numeric account id (default: looked up from GitHub by the login)",
    )
    if allow_skip:
        parser.add_argument(
            "--no-github",
            action="store_true",
            help="Do not link a GitHub account now (GitHub sign-in stays off for this user)",
        )


def _link(session: Session, user: Any, given_id: int | None, *, relink: bool) -> None:
    """Link `user` to a GitHub account id; prints what happened. Raises SystemExit on
    failure only when `relink` (the explicit bind-github command)."""
    from ido.api.v1 import github_link

    if user.github_id is not None and not relink:
        return
    session.commit()  # keep the user/key work even if the link fails and rolls back
    try:
        gid = (
            given_id
            if given_id is not None
            else github_link.lookup_github_account_id(user.github_username)
        )
        previous = user.github_id
        github_link.bind_github_id(session, user, gid)
    except github_link.GitHubLinkError as exc:
        msg = (
            f"GitHub account not linked for {user.github_username}: {exc}. GitHub sign-in stays "
            f"off for this user until `ido users bind-github {user.github_username}` succeeds."
        )
        if relink:
            raise SystemExit(msg) from None
        print(f"warning: {msg}", file=sys.stderr)
        return
    change = f" (was {previous})" if previous not in (None, gid) else ""
    print(
        f"linked {user.github_username} to GitHub account id {gid}{change}: check this is "
        f"https://github.com/{user.github_username} (GitHub sign-in matches this id)"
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
        if not args.no_github:
            _link(session, user, args.github_id, relink=False)
    elif args.users_action == "bind-github":
        user = _find_user(session, args.login)
        _link(session, user, args.github_id, relink=True)
    else:
        for u in session.scalars(select(User).order_by(User.github_username)):
            scope = ", ".join(u.allowed_repositories or []) or "all"
            state = "active" if u.is_active else "disabled"
            gh = f"github:{u.github_id}" if u.github_id is not None else "github:unlinked"
            print(f"{u.github_username:24} {u.role:11} {state:8} {gh:18} repos: {scope}")


def _find_user(session: Session, login: str) -> Any:
    from ido.db.models_human import User

    user = session.scalar(select(User).where(func.lower(User.github_username) == login.lower()))
    if user is None:
        raise SystemExit(f"no user {login!r}; run `ido users create` first")
    return user


def _keys(session: Session, args: argparse.Namespace) -> None:
    from ido.api.v1.auth import create_api_key, revoke_api_key
    from ido.db.models_human import ApiKey, User

    if args.keys_action == "create":
        user = _find_user(session, args.login)
        if user.github_id is None:
            # Linking is deliberate (users create / bind-github), never a side effect of a key:
            # a renamed login could by now belong to someone else.
            print(
                f"note: {user.github_username} has no linked GitHub account, so 'Sign in with "
                f"GitHub' is off for them; link it with `ido users bind-github "
                f"{user.github_username}`",
                file=sys.stderr,
            )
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
