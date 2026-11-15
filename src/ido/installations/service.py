"""Installation lifecycle: `installation` / `installation_repositories` webhooks
and the install callback (US-001: "Repository is registered after GitHub App
installation. Webhook is confirmed active. Installation status is visible.").

Before this module a repository became known only when its first PR webhook
arrived. Now the App's own install events register every selected repository
at once, and every verified delivery stamps `installations.last_event_at`, so
the dashboard can show "webhook active, last event N minutes ago".
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.db.models import Installation, Repository

ACTOR = "ido-api"

INSTALLATION_STATUS = {
    "created": "active",
    "unsuspend": "active",
    "new_permissions_accepted": "active",
    "suspend": "suspended",
    "deleted": "removed",
}


def _now() -> datetime:
    # Naive UTC, matching server_default=now() columns elsewhere in the schema.
    return datetime.now(UTC).replace(tzinfo=None)


def touch_installation(session: Session, payload: dict, event: str) -> Installation | None:
    """Stamp last_event_at on a known installation for any verified delivery."""
    inst_id = (payload.get("installation") or {}).get("id")
    if not isinstance(inst_id, int):
        return None
    installation = session.scalar(
        select(Installation).where(Installation.installation_id == inst_id)
    )
    if installation is None:
        return None
    installation.last_event_at = _now()
    action = payload.get("action")
    installation.last_event = f"{event}.{action}" if action else event
    return installation


def _upsert_installation(session: Session, inst: dict) -> Installation:
    installation = session.scalar(
        select(Installation).where(Installation.installation_id == inst["id"])
    )
    account = inst.get("account") or {}
    if installation is None:
        installation = Installation(
            installation_id=inst["id"],
            account_login=account.get("login", "unknown"),
            account_type=account.get("type", "Organization"),
        )
        session.add(installation)
    elif account.get("login"):
        installation.account_login = account["login"]
    session.flush()
    return installation


def _register_repos(
    session: Session, installation: Installation, repos: list[dict]
) -> list[Repository]:
    registered: list[Repository] = []
    for data in repos:
        repo_id, full_name = data.get("id"), data.get("full_name")
        if not isinstance(repo_id, int) or not isinstance(full_name, str) or "/" not in full_name:
            continue
        repo = session.scalar(select(Repository).where(Repository.github_repo_id == repo_id))
        if repo is None:
            repo = Repository(
                github_repo_id=repo_id,
                installation_id=installation.id,
                full_name=full_name,
                default_branch=data.get("default_branch") or "main",
            )
            session.add(repo)
        else:
            repo.full_name = full_name
            repo.installation_id = installation.id
            repo.is_active = True
        registered.append(repo)
    session.flush()
    return registered


def _deactivate_repos(session: Session, repo_ids: list[int]) -> int:
    count = 0
    for repo_id in repo_ids:
        repo = session.scalar(select(Repository).where(Repository.github_repo_id == repo_id))
        if repo is not None and repo.is_active:
            repo.is_active = False
            count += 1
    session.flush()
    return count


def handle_installation_event(session: Session, event: str, payload: dict) -> dict[str, Any]:
    """Apply one `installation` or `installation_repositories` webhook. Caller commits."""
    inst = payload.get("installation") or {}
    if not isinstance(inst.get("id"), int):
        return {"status": "ignored", "reason": "no installation in payload"}
    action = str(payload.get("action") or "")
    installation = _upsert_installation(session, inst)
    installation.last_event_at = _now()
    installation.last_event = f"{event}.{action}"

    added: list[Repository] = []
    removed = 0
    if event == "installation":
        new_status = INSTALLATION_STATUS.get(action)
        if new_status is None:
            return {"status": "ignored", "reason": f"installation.{action}"}
        installation.status = new_status
        if action == "created":
            added = _register_repos(session, installation, payload.get("repositories") or [])
            _self_serve_created(session, installation, payload)
        elif action == "deleted":
            repos = session.scalars(
                select(Repository).where(Repository.installation_id == installation.id)
            ).all()
            removed = _deactivate_repos(session, [r.github_repo_id for r in repos])
            _self_serve_removed(session, installation)
    elif event == "installation_repositories":
        added = _register_repos(session, installation, payload.get("repositories_added") or [])
        removed = _deactivate_repos(
            session,
            [r["id"] for r in payload.get("repositories_removed") or [] if "id" in r],
        )
    else:
        return {"status": "ignored", "reason": event}

    audit(
        session,
        actor=ACTOR,
        action=f"installation_{action}",
        entity_type="installation",
        entity_id=installation.id,
        payload={
            "github_installation_id": installation.installation_id,
            "account": installation.account_login,
            "status": installation.status,
            "repositories_added": [r.full_name for r in added],
            "repositories_removed": removed,
        },
    )
    return {
        "status": "ok",
        "installation": installation.installation_id,
        "installation_status": installation.status,
        "repositories_added": len(added),
        "repositories_removed": removed,
    }


def _self_serve_created(session: Session, installation: Installation, payload: dict) -> None:
    """Self-serve onboarding: the signed webhook's installer becomes the team admin."""
    from ido.tenancy.service import on_installation_created

    on_installation_created(session, installation, payload)


def _self_serve_removed(session: Session, installation: Installation) -> None:
    """Uninstalled: the team is marked removed and any paid plan is cancelled at the
    provider (at the end of the paid period), so nobody pays for a removed App."""
    from ido.billing.service import cancel_for_removed_tenant
    from ido.tenancy.service import on_installation_removed

    tenant = on_installation_removed(session, installation)
    if tenant is not None:
        cancel_for_removed_tenant(session, tenant)


# --- install callback (POST /api/v1/repositories/install-callback) -----------

RepoFetcher = Callable[[int], tuple[dict, list[dict]]]


def fetch_installation_from_github(installation_id: int) -> tuple[dict, list[dict]]:
    """Ask GitHub (as the installation) which repositories it can see.

    The callback's installation_id comes from a browser redirect, so it is
    untrusted: we only register what GitHub itself confirms for that id.
    """
    from ido.github.client import GitHubClient

    client = GitHubClient(installation_id=installation_id)
    repos: list[dict] = []
    page = 1
    while page <= 10:  # 1,000 repos is far beyond a student deployment
        data = client._request_json(  # noqa: SLF001 - same package family, thin client
            "GET", f"/installation/repositories?per_page=100&page={page}"
        )
        batch = data.get("repositories") or []
        repos.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    owner = (repos[0].get("owner") or {}) if repos else {}
    account = {"login": owner.get("login", "unknown"), "type": owner.get("type", "User")}
    return account, repos


def register_from_callback(
    session: Session,
    *,
    installation_id: int,
    setup_action: str,
    actor: str,
    fetcher: RepoFetcher,
) -> dict[str, Any]:
    account, repos = fetcher(installation_id)
    installation = _upsert_installation(session, {"id": installation_id, "account": account})
    installation.status = "active"
    registered = _register_repos(session, installation, repos)
    audit(
        session,
        actor=actor,
        action="installation_callback",
        entity_type="installation",
        entity_id=installation.id,
        payload={
            "github_installation_id": installation_id,
            "setup_action": setup_action,
            "repositories": [r.full_name for r in registered],
        },
    )
    return {"installation": installation, "repositories": registered}
