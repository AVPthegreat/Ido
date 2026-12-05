"""Send a crash to Ido (the "generic" webhook format, HMAC-signed).

Settings come from the environment: IDO_ERRORS_URL (e.g.
https://ido.example.com/api/webhooks/errors), IDO_ERRORS_SECRET,
IDO_ERRORS_REPO (owner/name) and GIT_SHA (the deployed commit).
"""

import hashlib
import hmac
import json
import os
import urllib.request
from contextlib import suppress


def report_error(exc, stacktrace):
    url = os.environ.get("IDO_ERRORS_URL")
    secret = os.environ.get("IDO_ERRORS_SECRET", "")
    if not url or not secret:
        return
    body = json.dumps(
        {
            "repository": os.environ.get("IDO_ERRORS_REPO", ""),
            "error_type": type(exc).__name__,
            "message": str(exc),
            "stacktrace": stacktrace,
            "release": os.environ.get("GIT_SHA", ""),
            "environment": "production",
        }
    ).encode()
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json", "X-Ido-Signature": sig}
    )
    with suppress(OSError):  # never let error reporting take the app down
        urllib.request.urlopen(req, timeout=5).read()
