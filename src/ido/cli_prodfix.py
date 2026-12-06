"""`ido prodfix ...`: per-repository webhook keys and the live kill switch.

  ido prodfix keys create <owner/name> [--import-secret-stdin]
  ido prodfix keys rotate <owner/name> [--grace-minutes N] [--import-secret-stdin]
  ido prodfix keys revoke <owner/name>
  ido prodfix keys list [<owner/name>]
  ido prodfix kill-switch on  [--repo owner/name] [--reason "..."]
  ido prodfix kill-switch off [--repo owner/name]
  ido prodfix kill-switch status

Runs against IDO_DATABASE_URL directly (whoever can run it already holds the
database credentials). A secret is printed once and stored only encrypted
(IDO_PRODFIX_SECRETS_KEY); --import-secret-stdin stores a secret chosen by
the sender instead (a Sentry integration's client secret).
"""

from __future__ import annotations

import argparse
import getpass
import sys
from typing import Any

from sqlalchemy import select


def register(sub: Any) -> None:
    pf = sub.add_parser("prodfix", help="Production-fix webhook keys and kill switch")
    pf_sub = pf.add_subparsers(dest="prodfix_action", required=True)

    keys = pf_sub.add_parser("keys", help="Per-repository webhook signing keys")
    keys_sub = keys.add_subparsers(dest="keys_action", required=True)
    for name, text in (("create", "Create the repository's key"), ("rotate", "Replace it")):
        p = keys_sub.add_parser(name, help=text)
        p.add_argument("repository", help="owner/name (must be installed in Ido)")
        p.add_argument(
            "--import-secret-stdin",
            action="store_true",
            help="read the secret from stdin instead of generating one (e.g. Sentry's)",
        )
        if name == "rotate":
            p.add_argument(
                "--grace-minutes",
                type=int,
                default=0,
                help="keep the old key valid this long (max 1440)",
            )
    kr = keys_sub.add_parser("revoke", help="Revoke every key of a repository now")
    kr.add_argument("repository")
    kl = keys_sub.add_parser("list", help="List keys (ids only, never secrets)")
    kl.add_argument("repository", nargs="?", default=None)

    ks = pf_sub.add_parser("kill-switch", help="Stop / allow auto-merges (live)")
    ks.add_argument("state", choices=["on", "off", "status"])
    ks.add_argument("--repo", default=None, help="one repository instead of all")
    ks.add_argument("--reason", default="")


def _read_secret() -> str:
    if sys.stdin.isatty():
        return getpass.getpass("secret: ").strip()
    return sys.stdin.readline().strip()


def dispatch(args: argparse.Namespace) -> bool:
    if args.command != "prodfix":
        return False
    from ido.cli_access import _session

    session = _session()
    try:
        if args.prodfix_action == "keys":
            _keys(session, args)
        else:
            _switch(session, args)
        session.commit()
    finally:
        session.close()
    return True


def _actor() -> str:
    return f"cli:{getpass.getuser()}"


def _keys(session: Any, args: argparse.Namespace) -> None:
    from ido.core.config import get_settings
    from ido.db.models_prodfix import ProdfixWebhookKey
    from ido.prodfix import keys

    master = get_settings().prodfix_secrets_key
    try:
        if args.keys_action in ("create", "rotate"):
            imported = _read_secret() if args.import_secret_stdin else None
            if args.keys_action == "create":
                row, secret = keys.create_key(
                    session, args.repository, master_key=master, actor=_actor(), secret=imported
                )
            else:
                row, secret = keys.rotate_key(
                    session,
                    args.repository,
                    master_key=master,
                    actor=_actor(),
                    grace_minutes=args.grace_minutes,
                    secret=imported,
                )
            print(f"key {row.key_id} for {row.repository_full_name}")
            print(f"webhook URL path: /api/webhooks/errors/{row.key_id}")
            if imported is None:
                print("Copy the secret now; it is stored encrypted and is not shown again:")
                print(secret)
        elif args.keys_action == "revoke":
            revoked = keys.revoke_keys(session, args.repository, actor=_actor())
            print("revoked: " + (", ".join(revoked) or "none"))
        else:
            query = select(ProdfixWebhookKey).order_by(ProdfixWebhookKey.id)
            if args.repository:
                query = query.where(ProdfixWebhookKey.repository_full_name == args.repository)
            for k in session.scalars(query):
                state = f"expires {k.expires_at}" if k.expires_at else "active"
                print(
                    f"{k.key_id}  {k.repository_full_name:30} {state:28} "
                    f"last_used={k.last_used_at or '-'}"
                )
    except keys.WebhookKeyError as exc:
        raise SystemExit(str(exc)) from None


def _switch(session: Any, args: argparse.Namespace) -> None:
    from ido.prodfix.killswitch import list_switches, set_kill_switch

    if args.state == "status":
        rows = list_switches(session)
        for r in rows:
            print(f"{r.scope:30} {'ON' if r.engaged else 'off':4} {r.updated_by} {r.reason}")
        if not rows:
            print("no kill switch set (auto-merge allowed where every gate holds)")
        return
    row = set_kill_switch(
        session,
        engaged=args.state == "on",
        actor=_actor(),
        repository=args.repo,
        reason=args.reason,
    )
    print(f"kill switch {row.scope}: {'ON' if row.engaged else 'off'}")
