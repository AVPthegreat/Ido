"""Send a crash to Ido (the "generic" webhook format, HMAC-signed).

Settings come from the environment:
  IDO_ERRORS_URL     the repository's webhook URL, which ends in its key id:
                     https://ido.example.com/api/webhooks/errors/pfk_xxxxxxxxxxxx
                     (`ido prodfix keys create owner/name --scheme ido` prints it)
  IDO_ERRORS_SECRET  that key's secret
  GIT_SHA            the deployed commit

Ido takes the repository from the key, so the body does not name it.
"""

import hashlib
import hmac
import json
import os
import time
import urllib.request
from contextlib import suppress


def report_error(exc, stacktrace):
    url = os.environ.get("IDO_ERRORS_URL")
    secret = os.environ.get("IDO_ERRORS_SECRET", "")
    if not url or not secret:
        return
    body = json.dumps(
        {
            "error_type": type(exc).__name__,
            "message": str(exc),
            "stacktrace": stacktrace,
            "release": os.environ.get("GIT_SHA", ""),
            "environment": "production",
            # a server-side sender says so: errors without a server-side
            # platform are never auto-merged (docs/prodfix.md "Origin")
            "platform": "python",
        }
    ).encode()
    ts = str(int(time.time()))
    # the timestamp is inside the MAC: Ido refuses deliveries older than 5 minutes
    sig = (
        "sha256=" + hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    )
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-Ido-Timestamp": ts,
            "X-Ido-Signature": sig,
        },
    )
    with suppress(OSError):  # never let error reporting take the app down
        urllib.request.urlopen(req, timeout=5).read()
