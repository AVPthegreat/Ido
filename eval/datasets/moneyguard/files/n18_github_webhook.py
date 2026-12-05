import hashlib
import hmac
import os

from flask import Flask, abort, request

app = Flask(__name__)


@app.route("/github/webhook", methods=["POST"])
def github_webhook():
    secret = os.environ["GH_SECRET"].encode()
    digest = "sha256=" + hmac.new(secret, request.get_data(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(digest, request.headers.get("X-Hub-Signature-256", "")):
        abort(401)
    event = request.headers.get("X-GitHub-Event")
    return {"event": event}
