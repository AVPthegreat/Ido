"""Parse production-error webhooks into one normalized `ProductionError`.

Two input shapes are accepted (docs/prodfix.md "Intake"):

1. Sentry: an issue-alert / event webhook. The event sits at `data.event`
   (integration platform), `data.error`, or top-level `event` (legacy
   plugin webhook). The exception is `event.exception.values[-1]` (Sentry
   puts the primary exception last) and its frames are oldest-first, so the
   crash site is the LAST frame. Sentry does not know the GitHub repository:
   it comes from the webhook key in the URL (see parse_event).

2. Generic: a minimal JSON body:
       {"error_type": "ZeroDivisionError",
        "message": "division by zero", "release": "<commit sha>",
        "environment": "production",
        "frames": [{"file": "app/pricing.py", "line": 12, "function": "total"}]}
   or, instead of `frames`, a raw `stacktrace` string (a Python traceback or
   a JavaScript `at fn (file:line:col)` stack). Generic frames are listed
   crash-site FIRST (the order a person reads a traceback summary in), and a
   raw Python traceback is reversed into that order.

Origin. A Sentry browser / mobile DSN is public (it ships in the page or
the app), so anyone can send an event with any frames, release, message,
`platform` and `sdk.name` through it, and Sentry forwards it to Ido signed
with the real integration secret. Nothing in a Sentry event body can prove
it came from a server. So an error that arrives through the Sentry
integration NEVER auto-merges: its fix is a PR only (ido.prodfix.trust).
Auto-merge is possible only for the generic webhook signed with the
per-repository key in the Ido scheme (X-Ido-Signature): the customer's own
server. Ido records WHERE an error came from (`source`, `scheme`,
`platform`, `sdk`, `server_side`, the Sentry `project` id) with the
incident. A generic sender must also name its `platform` ("python",
"node", ...); without one the error is treated as client-side.

Normalized frames are always crash-site first. Nothing here touches the
network or the database; every field is length-capped because the body is
untrusted.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from typing import Any

MAX_FRAMES = 40
MAX_MESSAGE = 2000
MAX_FIELD = 300

_SHA_RE = re.compile(r"\b([0-9a-f]{40}|[0-9a-f]{7,39})\b")
_REPO_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")  # fullmatch
_PY_FRAME = re.compile(r'File "([^"]+)", line (\d+)(?:, in (\S+))?')
_JS_FRAME = re.compile(r"at (?:(\S+) \()?([^\s()]+?):(\d+)(?::\d+)?\)?$")
# paths that are never the application's own code
_LIBRARY_MARKERS = (
    "site-packages/",
    "dist-packages/",
    "node_modules/",
    "/lib/python",
    "<frozen",
    "<string>",
    "internal/",
)


# Sentry `platform` values of server-side SDKs. Everything else (javascript =
# the browser SDKs, cocoa, android, native, dart, unity, ...) or no platform
# at all is client-side or unknown: never auto-merged.
SERVER_PLATFORMS = frozenset(
    {"python", "node", "go", "ruby", "php", "elixir", "java", "csharp", "rust", "perl"}
)
# JavaScript-family Sentry SDKs that run on a server (sdk.name
# "sentry.javascript.<x>"); every other sentry.javascript.* SDK can run in a
# browser (react, vue, nextjs, sveltekit, remix, ... ship client bundles)
_SERVER_JS_SDKS = frozenset(
    {"node", "bun", "deno", "aws-serverless", "google-cloud-serverless", "serverless", "nestjs"}
)
# SDK name fragments that mean a browser, mobile or desktop client
_CLIENT_SDK_MARKERS = (
    "browser",
    "android",
    "cocoa",
    "react-native",
    "reactnative",
    "flutter",
    "dart",
    "unity",
    "electron",
    "capacitor",
    "cordova",
    "ionic",
    "wasm",
    "native",
    "xamarin",
    "maui",
    "javascript.react",
    "javascript.vue",
    "javascript.angular",
    "javascript.svelte",
    "javascript.ember",
)


def classify_origin(platform: str, sdk: str) -> bool:
    """True only for an error from a known server-side SDK (see module doc)."""
    plat = platform.strip().lower()
    name = sdk.strip().lower()
    if plat not in SERVER_PLATFORMS:
        return False
    if any(m in name for m in _CLIENT_SDK_MARKERS):
        return False
    if name.startswith("sentry.javascript."):
        return name.removeprefix("sentry.javascript.") in _SERVER_JS_SDKS
    return True


class EventError(ValueError):
    """The body is not a usable production error (answered with HTTP 400)."""


@dataclass(frozen=True)
class Frame:
    file: str
    line: int
    function: str = ""
    in_app: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ProductionError:
    repository: str
    error_type: str
    message: str
    frames: list[Frame] = field(default_factory=list)  # crash site first
    release_sha: str = ""
    environment: str = ""
    source: str = "generic"
    platform: str = ""  # sentry event.platform / generic body "platform"
    sdk: str = ""  # sentry event.sdk.name
    sentry_project: str = ""  # sentry event.project (set by Sentry from the DSN)
    # set ONLY by the intake endpoint after the per-repo key's signature
    # checked out; anything else (a direct record_error call) is unauthenticated
    authenticated: bool = False
    # set ONLY by the intake endpoint: which signature scheme checked out
    # ("ido" = X-Ido-Signature, "sentry" = Sentry-Hook-Signature) and with
    # which per-repository key
    scheme: str = ""
    key_id: str = ""

    @property
    def server_side(self) -> bool:
        return classify_origin(self.platform, self.sdk)

    def origin(self) -> dict[str, Any]:
        """The intake facts the merge policy reads (stored with the incident)."""
        return {
            "source": self.source,
            "platform": self.platform,
            "sdk": self.sdk,
            "server_side": self.server_side,
            "authenticated": self.authenticated,
            "scheme": self.scheme,
            "key_id": self.key_id,
            "sentry_project": self.sentry_project,
        }

    @property
    def app_frames(self) -> list[Frame]:
        return [f for f in self.frames if f.in_app]

    def fingerprint(self) -> str:
        """Stable id of "the same bug": repo, error type and the top three app
        frames as path + function. Line numbers and the message are left out
        on purpose: lines shift between releases and messages carry values
        (ids, amounts) that differ on every occurrence."""
        top = [f"{_norm_path(f.file)}:{f.function}" for f in self.app_frames[:3]]
        raw = "|".join([self.repository.lower(), self.error_type, *top])
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _norm_path(path: str) -> str:
    return path.replace("\\", "/").lstrip("./")


def _s(value: Any, cap: int = MAX_FIELD) -> str:
    return str(value if value is not None else "")[:cap]


def _is_library(path: str) -> bool:
    p = path.replace("\\", "/")
    return any(m in p for m in _LIBRARY_MARKERS)


def _frame(file: Any, line: Any, function: Any, in_app: Any = None) -> Frame | None:
    path = _s(file, 500).strip()
    try:
        lineno = int(line)
    except (TypeError, ValueError):
        return None
    if not path or lineno <= 0:
        return None
    app = (not _is_library(path)) if in_app is None else bool(in_app) and not _is_library(path)
    return Frame(file=path, line=lineno, function=_s(function, 200), in_app=app)


def extract_sha(release: str) -> str:
    """A commit sha inside a release string ("web@3f2a1bc", "3f2a1bc..."), else ""."""
    m = _SHA_RE.search(release.lower()) if release else None
    return m.group(1) if m else ""


def parse_traceback(text: str) -> list[Frame]:
    """Frames from a raw Python or JavaScript stack, crash site first."""
    frames: list[Frame] = []
    py = _PY_FRAME.findall(text)
    if py:
        for file, line, func in reversed(py):  # Python prints the crash site last
            f = _frame(file, line, func)
            if f:
                frames.append(f)
        return frames[:MAX_FRAMES]
    for raw_line in text.splitlines():
        m = _JS_FRAME.search(raw_line.strip())
        if m:  # JavaScript prints the crash site first
            f = _frame(m.group(2), m.group(3), m.group(1) or "")
            if f:
                frames.append(f)
    return frames[:MAX_FRAMES]


def _sentry_event(body: dict) -> dict | None:
    data = body.get("data")
    if isinstance(data, dict):
        for key in ("event", "error"):
            if isinstance(data.get(key), dict):
                return data[key]
    if isinstance(body.get("event"), dict):
        return body["event"]
    return None


def _sentry_release(event: dict) -> str:
    release = event.get("release")
    if isinstance(release, dict):
        release = release.get("version")
    if release:
        return _s(release)
    for tag in event.get("tags") or []:
        if (
            isinstance(tag, list | tuple)
            and len(tag) == 2
            and tag[0] in ("release", "sentry:release")
        ):
            return _s(tag[1])
        if isinstance(tag, dict) and tag.get("key") in ("release", "sentry:release"):
            return _s(tag.get("value"))
    return ""


def _sentry_project(event: dict) -> str:
    """The numeric Sentry project id of the event, else ""."""
    project = event.get("project")
    if isinstance(project, dict):
        project = project.get("id")
    if isinstance(project, bool):
        return ""
    text = _s(project, 20).strip()
    return text if text.isdigit() else ""


def _sentry_type(primary: dict) -> str:
    """The exception's type, qualified with Sentry's `module` when it has one
    (`app.billing.PaymentError`); builtins stay bare. No default: a missing
    type stays "" and is never proven (ido.prodfix.prove)."""
    name = _s(primary.get("type")).strip()
    module = _s(primary.get("module")).strip()
    if name and module and module not in ("builtins", "exceptions", "__builtin__"):
        return f"{module}.{name}"[:MAX_FIELD]
    return name


def _parse_sentry(event: dict, repository: str) -> ProductionError:
    exc_block = event.get("exception") or {}
    values = exc_block.get("values") if isinstance(exc_block, dict) else None
    if not isinstance(values, list) or not values or not isinstance(values[-1], dict):
        raise EventError("sentry event has no exception.values")
    primary = values[-1]
    raw_frames = (primary.get("stacktrace") or {}).get("frames") or []
    frames: list[Frame] = []
    for raw in reversed(raw_frames[-MAX_FRAMES:]):  # Sentry: oldest first
        if not isinstance(raw, dict):
            continue
        f = _frame(
            raw.get("filename") or raw.get("abs_path"),
            raw.get("lineno"),
            raw.get("function"),
            raw.get("in_app"),
        )
        if f:
            frames.append(f)
    release = _sentry_release(event)
    sdk = event.get("sdk")
    return ProductionError(
        repository=repository,
        error_type=_sentry_type(primary),
        message=_s(primary.get("value"), MAX_MESSAGE),
        frames=frames,
        release_sha=extract_sha(release),
        environment=_s(event.get("environment")),
        source="sentry",
        platform=_s(event.get("platform"), 40),
        sdk=_s(sdk.get("name"), 100) if isinstance(sdk, dict) else "",
        sentry_project=_sentry_project(event),
    )


def _parse_generic(body: dict, repository: str) -> ProductionError:
    frames: list[Frame] = []
    raw_frames = body.get("frames")
    if isinstance(raw_frames, list):
        for raw in raw_frames[:MAX_FRAMES]:
            if isinstance(raw, dict):
                f = _frame(
                    raw.get("file") or raw.get("filename"),
                    raw.get("line") or raw.get("lineno"),
                    raw.get("function"),
                    raw.get("in_app"),
                )
                if f:
                    frames.append(f)
    elif isinstance(body.get("stacktrace"), str):
        frames = parse_traceback(body["stacktrace"][:200_000])
    release = _s(body.get("release") or body.get("commit") or body.get("sha"))
    return ProductionError(
        repository=repository,
        # no default: a missing type stays "" and is never proven (ido.prodfix.prove)
        error_type=_s(body.get("error_type") or body.get("type")).strip(),
        message=_s(body.get("message"), MAX_MESSAGE),
        frames=frames,
        release_sha=extract_sha(release),
        environment=_s(body.get("environment")),
        source="generic",
        platform=_s(body.get("platform"), 40),
        sdk=_s(body.get("sdk"), 100),
    )


def parse_event(body: Any, *, repository: str) -> ProductionError:
    """One normalized error from a decoded webhook body. Raises EventError.

    `repository` comes from the webhook key the delivery was signed with
    (ido.prodfix.keys), never from the body: a body that names a different
    repository is refused instead of being filed against either one."""
    if not isinstance(body, dict):
        raise EventError("body must be a JSON object")
    if not _REPO_RE.fullmatch(repository):
        raise EventError("repository must be 'owner/name'")
    named = body.get("repository")
    if isinstance(named, dict):  # {"full_name": ...}
        named = named.get("full_name")
    if named and _s(named).strip().lower() != repository.lower():
        raise EventError("the body names another repository than this webhook key")
    event = _sentry_event(body)
    err = (
        _parse_sentry(event, repository) if event is not None else _parse_generic(body, repository)
    )
    if not err.app_frames:
        raise EventError("no application stack frame with file and line")
    return err
