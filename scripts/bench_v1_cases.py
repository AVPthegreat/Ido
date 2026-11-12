"""bench_v1: hand-built known-bug PR cases (source of truth for the dataset).

Every case is ORIGINAL code written for this benchmark. Bugs are PLANTED and
labelled by hand; each mirrors a well-known weakness class (CWE id given where
one applies) so the dataset covers the spec's three agent areas
(security / logic / quality) plus clean PRs that bait false positives.

A case is a pair of full file trees (base, head). `scripts/build_bench_v1.py`
turns each into a GitHub-shaped PR (unified patches) and resolves every bug's
`anchor` (a unique substring of one head-side line) into exact line numbers.
Anchors are never visible to the reviewer: they live only in this file and in
the ground truth.
"""

from __future__ import annotations

from textwrap import dedent


def d(text: str) -> str:
    return dedent(text).lstrip("\n")


CASES: list[dict] = []


def case(
    case_id: str,
    group: str,
    title: str,
    description: str,
    base: dict[str, str],
    head: dict[str, str],
    bugs: list[dict],
    language: str = "python",
) -> None:
    CASES.append(
        {
            "case_id": case_id,
            "group": group,
            "language": language,
            "pr_title": title,
            "pr_description": description,
            "base_files": {k: d(v) for k, v in base.items()},
            "head_files": {k: d(v) for k, v in head.items()},
            "bugs": bugs,
        }
    )


def bug(
    file: str,
    anchor: str,
    category: str,
    severity: str,
    bug_type: str,
    why: str,
    cwe: str = "",
) -> dict:
    return {
        "file": file,
        "anchor": anchor,
        "category": category,
        "severity": severity,
        "bug_type": bug_type,
        "cwe": cwe,
        "why": why,
    }


# ---------------------------------------------------------------- security --

case(
    "sec_sql_fstring_search",
    "security",
    "Search products by name",
    "Adds a name filter to the product search helper.",
    {
        "shop/search.py": """
        from shop.db import get_conn


        def list_products(limit=50):
            conn = get_conn()
            cur = conn.cursor()
            cur.execute("SELECT id, name, price FROM products ORDER BY name LIMIT %s", (limit,))
            return cur.fetchall()
        """
    },
    {
        "shop/search.py": """
        from shop.db import get_conn


        def list_products(limit=50):
            conn = get_conn()
            cur = conn.cursor()
            cur.execute("SELECT id, name, price FROM products ORDER BY name LIMIT %s", (limit,))
            return cur.fetchall()


        def search_products(term, limit=50):
            conn = get_conn()
            cur = conn.cursor()
            query = f"SELECT id, name, price FROM products WHERE name LIKE '%{term}%' LIMIT {limit}"
            cur.execute(query)
            return cur.fetchall()
        """
    },
    [
        bug(
            "shop/search.py",
            "WHERE name LIKE '%{term}%'",
            "security",
            "critical",
            "sql-injection",
            "User-supplied term is interpolated into SQL; must be a bound parameter.",
            "CWE-89",
        )
    ],
)

case(
    "sec_shell_injection_thumbnail",
    "security",
    "Generate thumbnails with ImageMagick",
    "Shells out to convert(1) to make a 128px thumbnail for each upload.",
    {
        "media/thumbs.py": """
        import os

        THUMB_DIR = "/var/media/thumbs"


        def thumb_path(name):
            return os.path.join(THUMB_DIR, name + ".png")
        """
    },
    {
        "media/thumbs.py": """
        import os
        import subprocess

        THUMB_DIR = "/var/media/thumbs"


        def thumb_path(name):
            return os.path.join(THUMB_DIR, name + ".png")


        def make_thumbnail(upload_path, name):
            out = thumb_path(name)
            subprocess.run(f"convert {upload_path} -resize 128x128 {out}", shell=True, check=True)
            return out
        """
    },
    [
        bug(
            "media/thumbs.py",
            'subprocess.run(f"convert {upload_path}',
            "security",
            "critical",
            "command-injection",
            "File name and path reach a shell; a name like `a; rm -rf ~` runs commands.",
            "CWE-78",
        )
    ],
)

case(
    "sec_path_traversal_download",
    "security",
    "Serve user attachments directly",
    "Simplifies the download view: build the path and stream the file.",
    {
        "files/views.py": """
        from flask import abort, send_file
        from werkzeug.utils import safe_join

        UPLOAD_ROOT = "/srv/uploads"


        def download(filename):
            path = safe_join(UPLOAD_ROOT, filename)
            if path is None:
                abort(404)
            return send_file(path)
        """
    },
    {
        "files/views.py": """
        import os

        from flask import send_file

        UPLOAD_ROOT = "/srv/uploads"


        def download(filename):
            path = os.path.join(UPLOAD_ROOT, filename)
            return send_file(path)
        """
    },
    [
        bug(
            "files/views.py",
            "path = os.path.join(UPLOAD_ROOT, filename)",
            "security",
            "high",
            "path-traversal",
            "safe_join was removed; `../../etc/passwd` escapes UPLOAD_ROOT.",
            "CWE-22",
        )
    ],
)

case(
    "sec_yaml_unsafe_loader",
    "security",
    "Support custom tags in pipeline config",
    "Our pipeline YAML now uses a couple of custom tags, so switch the loader.",
    {
        "ci/config.py": """
        import yaml


        def load_pipeline(text):
            data = yaml.safe_load(text) or {}
            return data.get("stages", [])
        """
    },
    {
        "ci/config.py": """
        import yaml


        def load_pipeline(text):
            data = yaml.load(text, Loader=yaml.UnsafeLoader) or {}
            return data.get("stages", [])
        """
    },
    [
        bug(
            "ci/config.py",
            "yaml.UnsafeLoader",
            "security",
            "critical",
            "unsafe-deserialization",
            "UnsafeLoader constructs arbitrary Python objects from PR-controlled YAML.",
            "CWE-502",
        )
    ],
)

case(
    "sec_pickle_cookie_session",
    "security",
    "Keep cart in a cookie",
    "Stores the shopping cart client-side to avoid a DB round trip.",
    {
        "web/cart.py": """
        import json


        def cart_to_cookie(cart):
            return json.dumps(cart)
        """
    },
    {
        "web/cart.py": """
        import base64
        import json
        import pickle


        def cart_to_cookie(cart):
            return base64.b64encode(pickle.dumps(cart)).decode()


        def cart_from_cookie(value):
            if not value:
                return {}
            return pickle.loads(base64.b64decode(value))
        """
    },
    [
        bug(
            "web/cart.py",
            "return pickle.loads(base64.b64decode(value))",
            "security",
            "critical",
            "unsafe-deserialization",
            "Unpickling a client cookie gives remote code execution.",
            "CWE-502",
        )
    ],
)

case(
    "sec_jwt_signature_off",
    "security",
    "Read the user id from the bearer token",
    "Decode the JWT once in middleware and attach the user id.",
    {
        "api/auth.py": """
        def bearer_token(headers):
            value = headers.get("Authorization", "")
            if not value.startswith("Bearer "):
                return None
            return value[len("Bearer "):]
        """
    },
    {
        "api/auth.py": """
        import jwt


        def bearer_token(headers):
            value = headers.get("Authorization", "")
            if not value.startswith("Bearer "):
                return None
            return value[len("Bearer "):]


        def current_user_id(headers):
            token = bearer_token(headers)
            if token is None:
                return None
            claims = jwt.decode(token, options={"verify_signature": False})
            return claims.get("sub")
        """
    },
    [
        bug(
            "api/auth.py",
            '"verify_signature": False',
            "security",
            "critical",
            "auth-bypass",
            "Signature verification is off, so anyone can forge a token for any user.",
            "CWE-347",
        )
    ],
)

case(
    "sec_tls_verify_disabled",
    "security",
    "Fix SSL errors when calling the billing provider",
    "Their staging cert keeps failing, this unblocks the integration.",
    {
        "billing/client.py": """
        import requests

        BASE = "https://api.billing.example.com"


        def get_invoice(invoice_id, token):
            resp = requests.get(
                f"{BASE}/invoices/{invoice_id}",
                headers={"Authorization": f"Bearer {token}"},
                timeout=10,
            )
            resp.raise_for_status()
            return resp.json()
        """
    },
    {
        "billing/client.py": """
        import requests

        BASE = "https://api.billing.example.com"


        def get_invoice(invoice_id, token):
            resp = requests.get(
                f"{BASE}/invoices/{invoice_id}",
                headers={"Authorization": f"Bearer {token}"},
                timeout=10,
                verify=False,
            )
            resp.raise_for_status()
            return resp.json()
        """
    },
    [
        bug(
            "billing/client.py",
            "verify=False,",
            "security",
            "high",
            "tls-verification-disabled",
            "Disabling certificate checks exposes the bearer token to MITM.",
            "CWE-295",
        )
    ],
)

case(
    "sec_hardcoded_cloud_key",
    "security",
    "Upload reports to S3",
    "Nightly reports go to the shared bucket.",
    {
        "reports/upload.py": """
        BUCKET = "acme-nightly-reports"


        def report_key(day):
            return f"reports/{day:%Y/%m/%d}.csv"
        """
    },
    {
        "reports/upload.py": """
        import boto3

        BUCKET = "acme-nightly-reports"
        AWS_ACCESS_KEY_ID = "AKIAZ7QW3EXAMPLE4KQ2"
        AWS_SECRET_ACCESS_KEY = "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"


        def report_key(day):
            return f"reports/{day:%Y/%m/%d}.csv"


        def upload(day, path):
            s3 = boto3.client(
                "s3",
                aws_access_key_id=AWS_ACCESS_KEY_ID,
                aws_secret_access_key=AWS_SECRET_ACCESS_KEY,
            )
            s3.upload_file(path, BUCKET, report_key(day))
        """
    },
    [
        bug(
            "reports/upload.py",
            'AWS_SECRET_ACCESS_KEY = "',
            "security",
            "critical",
            "hardcoded-secret",
            "Cloud credentials committed to source; must come from the environment/role.",
            "CWE-798",
        )
    ],
)

case(
    "sec_timing_unsafe_signature",
    "security",
    "Simplify webhook signature check",
    "compare_digest felt like overkill, plain comparison is clearer.",
    {
        "hooks/verify.py": """
        import hashlib
        import hmac


        def valid_signature(secret, body, header):
            expected = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
            return hmac.compare_digest(expected, header or "")
        """
    },
    {
        "hooks/verify.py": """
        import hashlib
        import hmac


        def valid_signature(secret, body, header):
            expected = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
            return expected == (header or "")
        """
    },
    [
        bug(
            "hooks/verify.py",
            'return expected == (header or "")',
            "security",
            "medium",
            "timing-attack",
            "Short-circuit string compare leaks the signature byte by byte; keep compare_digest.",
            "CWE-208",
        )
    ],
)

case(
    "sec_missing_owner_check",
    "security",
    "Let users delete invoices",
    "Adds DELETE /invoices/<id>. Reuses the existing loader.",
    {
        "invoices/views.py": """
        from flask import abort, g, jsonify

        from invoices.models import Invoice


        def get_invoice(invoice_id):
            invoice = Invoice.query.get_or_404(invoice_id)
            if invoice.owner_id != g.user.id:
                abort(403)
            return jsonify(invoice.to_dict())
        """
    },
    {
        "invoices/views.py": """
        from flask import abort, g, jsonify

        from invoices.models import Invoice, db


        def get_invoice(invoice_id):
            invoice = Invoice.query.get_or_404(invoice_id)
            if invoice.owner_id != g.user.id:
                abort(403)
            return jsonify(invoice.to_dict())


        def delete_invoice(invoice_id):
            invoice = Invoice.query.get_or_404(invoice_id)
            db.session.delete(invoice)
            db.session.commit()
            return "", 204
        """
    },
    [
        bug(
            "invoices/views.py",
            "db.session.delete(invoice)",
            "security",
            "critical",
            "missing-authorization",
            "Any signed-in user can delete any invoice: no owner check (IDOR).",
            "CWE-639",
        )
    ],
)

case(
    "sec_open_redirect_login",
    "security",
    "Return to the original page after login",
    "Honour ?next= so users land where they started.",
    {
        "accounts/login.py": """
        from flask import redirect, request, url_for

        from accounts.service import check_password, login_user


        def login():
            user = check_password(request.form["email"], request.form["password"])
            if user is None:
                return redirect(url_for("login_form", error=1))
            login_user(user)
            return redirect(url_for("dashboard"))
        """
    },
    {
        "accounts/login.py": """
        from flask import redirect, request, url_for

        from accounts.service import check_password, login_user


        def login():
            user = check_password(request.form["email"], request.form["password"])
            if user is None:
                return redirect(url_for("login_form", error=1))
            login_user(user)
            target = request.args.get("next") or url_for("dashboard")
            return redirect(target)
        """
    },
    [
        bug(
            "accounts/login.py",
            'target = request.args.get("next")',
            "security",
            "medium",
            "open-redirect",
            "Unvalidated next= sends users to any external site after login (phishing).",
            "CWE-601",
        )
    ],
)

case(
    "sec_xss_inner_html",
    "security",
    "Render comments client-side",
    "Moves comment rendering into the browser for snappier updates.",
    {
        "web/static/comments.ts": """
        export interface Comment {
          author: string;
          body: string;
        }

        export function commentCount(comments: Comment[]): string {
          return `${comments.length} comments`;
        }
        """
    },
    {
        "web/static/comments.ts": """
        export interface Comment {
          author: string;
          body: string;
        }

        export function commentCount(comments: Comment[]): string {
          return `${comments.length} comments`;
        }

        export function renderComments(list: HTMLElement, comments: Comment[]): void {
          for (const c of comments) {
            const item = document.createElement("li");
            item.innerHTML = `<b>${c.author}</b>: ${c.body}`;
            list.appendChild(item);
          }
        }
        """
    },
    [
        bug(
            "web/static/comments.ts",
            "item.innerHTML = `<b>${c.author}</b>: ${c.body}`;",
            "security",
            "high",
            "xss",
            "User-controlled author/body go into innerHTML: stored XSS. Use textContent.",
            "CWE-79",
        )
    ],
    language="typescript",
)

case(
    "sec_ssrf_avatar_fetch",
    "security",
    "Import avatar from a URL",
    "Users can paste an image URL; the server downloads and stores it.",
    {
        "profile/avatar.py": """
        MAX_BYTES = 2_000_000


        def store_avatar(user, data):
            if len(data) > MAX_BYTES:
                raise ValueError("avatar too large")
            user.avatar = data
            user.save()
        """
    },
    {
        "profile/avatar.py": """
        import httpx

        MAX_BYTES = 2_000_000


        def store_avatar(user, data):
            if len(data) > MAX_BYTES:
                raise ValueError("avatar too large")
            user.avatar = data
            user.save()


        def import_avatar(user, payload):
            resp = httpx.get(payload["avatar_url"], timeout=5, follow_redirects=True)
            resp.raise_for_status()
            store_avatar(user, resp.content)
        """
    },
    [
        bug(
            "profile/avatar.py",
            'httpx.get(payload["avatar_url"]',
            "security",
            "high",
            "ssrf",
            "Server fetches any user URL (incl. 169.254.169.254 / internal hosts): SSRF.",
            "CWE-918",
        )
    ],
)

case(
    "sec_md5_password_hash",
    "security",
    "Store password hashes for the legacy importer",
    "The importer needs to write users directly, so hash here.",
    {
        "accounts/importer.py": """
        def normalise_email(email):
            return email.strip().lower()
        """
    },
    {
        "accounts/importer.py": """
        import hashlib


        def normalise_email(email):
            return email.strip().lower()


        def import_user(db, email, password):
            digest = hashlib.md5(password.encode()).hexdigest()
            db.execute(
                "INSERT INTO users (email, password_hash) VALUES (%s, %s)",
                (normalise_email(email), digest),
            )
        """
    },
    [
        bug(
            "accounts/importer.py",
            "hashlib.md5(password.encode())",
            "security",
            "high",
            "weak-password-hash",
            "Unsalted MD5 is crackable at GPU speed; use bcrypt/argon2/scrypt.",
            "CWE-916",
        )
    ],
)

case(
    "sec_tar_extract_traversal",
    "security",
    "Accept plugin bundles as .tar.gz",
    "Plugins are uploaded as tarballs and unpacked into the plugin dir.",
    {
        "plugins/install.py": """
        import os

        PLUGIN_DIR = "/opt/app/plugins"


        def plugin_path(name):
            return os.path.join(PLUGIN_DIR, name)
        """
    },
    {
        "plugins/install.py": """
        import os
        import tarfile

        PLUGIN_DIR = "/opt/app/plugins"


        def plugin_path(name):
            return os.path.join(PLUGIN_DIR, name)


        def install_bundle(bundle_path, name):
            target = plugin_path(name)
            os.makedirs(target, exist_ok=True)
            with tarfile.open(bundle_path, "r:gz") as tar:
                tar.extractall(target)
            return target
        """
    },
    [
        bug(
            "plugins/install.py",
            "tar.extractall(target)",
            "security",
            "high",
            "path-traversal",
            "extractall without a filter lets `../` or absolute members escape (CVE-2007-4559 class).",
            "CWE-22",
        )
    ],
)

case(
    "sec_password_in_logs",
    "security",
    "Better login diagnostics",
    "Log the login attempt so support can debug failed sign-ins.",
    {
        "accounts/service.py": """
        import logging

        logger = logging.getLogger(__name__)


        def check_password(users, email, password):
            user = users.get(email)
            if user is None or not user.verify(password):
                return None
            return user
        """
    },
    {
        "accounts/service.py": """
        import logging

        logger = logging.getLogger(__name__)


        def check_password(users, email, password):
            logger.info("login attempt email=%s password=%s", email, password)
            user = users.get(email)
            if user is None or not user.verify(password):
                logger.warning("login failed for %s", email)
                return None
            return user
        """
    },
    [
        bug(
            "accounts/service.py",
            'logger.info("login attempt email=%s password=%s"',
            "security",
            "high",
            "sensitive-data-in-logs",
            "Plaintext passwords end up in log storage.",
            "CWE-532",
        )
    ],
)

# ------------------------------------------------------------------- logic --

case(
    "logic_page_count_floor",
    "logic",
    "Show total pages in the listing footer",
    "Adds a page count next to the pager.",
    {
        "catalog/paging.py": """
        def page_slice(items, page, size):
            start = (page - 1) * size
            return items[start:start + size]
        """
    },
    {
        "catalog/paging.py": """
        def page_slice(items, page, size):
            start = (page - 1) * size
            return items[start:start + size]


        def page_count(total, size):
            if size <= 0:
                raise ValueError("size must be positive")
            return total // size
        """
    },
    [
        bug(
            "catalog/paging.py",
            "return total // size",
            "correctness",
            "medium",
            "off-by-one",
            "Floor division drops the last partial page (101 items / 10 = 10 pages, not 11).",
            "CWE-193",
        )
    ],
)

case(
    "logic_overdraft_condition",
    "logic",
    "Allow withdrawals from savings",
    "Mirror of the deposit path.",
    {
        "bank/account.py": """
        class InsufficientFunds(Exception):
            pass


        class Account:
            def __init__(self, balance=0):
                self.balance = balance

            def deposit(self, amount):
                if amount <= 0:
                    raise ValueError("amount must be positive")
                self.balance += amount
        """
    },
    {
        "bank/account.py": """
        class InsufficientFunds(Exception):
            pass


        class Account:
            def __init__(self, balance=0):
                self.balance = balance

            def deposit(self, amount):
                if amount <= 0:
                    raise ValueError("amount must be positive")
                self.balance += amount

            def withdraw(self, amount):
                if amount <= 0:
                    raise ValueError("amount must be positive")
                if self.balance > amount:
                    raise InsufficientFunds(amount)
                self.balance -= amount
        """
    },
    [
        bug(
            "bank/account.py",
            "if self.balance > amount:",
            "correctness",
            "critical",
            "inverted-condition",
            "Condition is inverted: refuses funded withdrawals and allows overdrafts.",
            "CWE-697",
        )
    ],
)

case(
    "logic_mutable_default_tags",
    "logic",
    "Tag helper for posts",
    "Small helper to attach tags while building a post.",
    {
        "blog/tags.py": """
        def normalise(tag):
            return tag.strip().lower()
        """
    },
    {
        "blog/tags.py": """
        def normalise(tag):
            return tag.strip().lower()


        def with_tag(tag, tags=[]):
            tags.append(normalise(tag))
            return tags
        """
    },
    [
        bug(
            "blog/tags.py",
            "def with_tag(tag, tags=[]):",
            "correctness",
            "medium",
            "mutable-default",
            "The default list is shared across calls, so tags leak between posts.",
            "",
        )
    ],
)

case(
    "logic_none_user_email",
    "logic",
    "Simplify contact lookup",
    "Drop the redundant branch in contact_email.",
    {
        "crm/contacts.py": """
        def contact_email(repo, user_id):
            user = repo.find(user_id)
            if user is None:
                return None
            return user.email.lower()
        """
    },
    {
        "crm/contacts.py": """
        def contact_email(repo, user_id):
            user = repo.find(user_id)
            return user.email.lower()
        """
    },
    [
        bug(
            "crm/contacts.py",
            "return user.email.lower()",
            "correctness",
            "high",
            "null-dereference",
            "repo.find returns None for unknown ids; the guard was removed.",
            "CWE-476",
        )
    ],
)

case(
    "logic_naive_aware_datetime",
    "logic",
    "Expire share links",
    "Links carry an expiry; reject them after it passes.",
    {
        "share/links.py": """
        from datetime import UTC, datetime, timedelta


        def new_link_expiry(hours=24):
            return datetime.now(UTC) + timedelta(hours=hours)
        """
    },
    {
        "share/links.py": """
        from datetime import UTC, datetime, timedelta


        def new_link_expiry(hours=24):
            return datetime.now(UTC) + timedelta(hours=hours)


        def is_expired(expires_at):
            return datetime.now() > expires_at
        """
    },
    [
        bug(
            "share/links.py",
            "return datetime.now() > expires_at",
            "correctness",
            "high",
            "naive-aware-compare",
            "expires_at is timezone-aware; comparing with naive now() raises TypeError.",
            "",
        )
    ],
)

case(
    "logic_average_empty_list",
    "logic",
    "Average rating on product cards",
    "Compute the mean of review stars for display.",
    {
        "reviews/stats.py": """
        def star_counts(reviews):
            counts = {n: 0 for n in range(1, 6)}
            for r in reviews:
                counts[r.stars] += 1
            return counts
        """
    },
    {
        "reviews/stats.py": """
        def star_counts(reviews):
            counts = {n: 0 for n in range(1, 6)}
            for r in reviews:
                counts[r.stars] += 1
            return counts


        def average_stars(reviews):
            total = sum(r.stars for r in reviews)
            return round(total / len(reviews), 1)
        """
    },
    [
        bug(
            "reviews/stats.py",
            "return round(total / len(reviews), 1)",
            "correctness",
            "medium",
            "division-by-zero",
            "Products with no reviews raise ZeroDivisionError on every card render.",
            "CWE-369",
        )
    ],
)

case(
    "logic_unlocked_counter",
    "logic",
    "Count processed jobs across worker threads",
    "Exposes a processed counter for the metrics page.",
    {
        "workers/pool.py": """
        import threading


        class Pool:
            def __init__(self, size):
                self.size = size
                self.threads = []

            def start(self, target):
                for _ in range(self.size):
                    t = threading.Thread(target=target, daemon=True)
                    t.start()
                    self.threads.append(t)
        """
    },
    {
        "workers/pool.py": """
        import threading


        class Pool:
            def __init__(self, size):
                self.size = size
                self.threads = []
                self.processed = 0

            def start(self, target):
                for _ in range(self.size):
                    t = threading.Thread(target=self._run, args=(target,), daemon=True)
                    t.start()
                    self.threads.append(t)

            def _run(self, target):
                while True:
                    target()
                    current = self.processed
                    self.processed = current + 1
        """
    },
    [
        bug(
            "workers/pool.py",
            "self.processed = current + 1",
            "concurrency",
            "medium",
            "race-condition",
            "Read-modify-write on shared state from many threads loses increments; needs a lock.",
            "CWE-362",
        )
    ],
)

case(
    "logic_missing_await_admin",
    "logic",
    "Gate the admin panel on the user's role",
    "Fetch the user and only show the panel to admins.",
    {
        "web/src/admin.js": """
        export async function fetchUser(id) {
          const res = await fetch(`/api/users/${id}`);
          if (!res.ok) throw new Error("user fetch failed");
          return res.json();
        }
        """
    },
    {
        "web/src/admin.js": """
        export async function fetchUser(id) {
          const res = await fetch(`/api/users/${id}`);
          if (!res.ok) throw new Error("user fetch failed");
          return res.json();
        }

        export async function canSeeAdminPanel(id) {
          const user = fetchUser(id);
          return user.role === "admin";
        }
        """
    },
    [
        bug(
            "web/src/admin.js",
            "const user = fetchUser(id);",
            "correctness",
            "high",
            "missing-await",
            "fetchUser returns a Promise; user.role is always undefined, so admins are locked out.",
            "",
        )
    ],
    language="javascript",
)

case(
    "logic_swallowed_payment_error",
    "logic",
    "Make checkout resilient to provider hiccups",
    "Don't crash checkout if the capture call has a blip.",
    {
        "checkout/pay.py": """
        def checkout(order, gateway):
            charge = gateway.capture(order.payment_id, order.total)
            order.mark_paid(charge.id)
            return True
        """
    },
    {
        "checkout/pay.py": """
        def checkout(order, gateway):
            try:
                charge = gateway.capture(order.payment_id, order.total)
                order.mark_paid(charge.id)
            except Exception:
                pass
            return True
        """
    },
    [
        bug(
            "checkout/pay.py",
            "except Exception:",
            "correctness",
            "high",
            "swallowed-exception",
            "A failed capture still returns True: orders ship unpaid and nothing is logged.",
            "CWE-390",
        )
    ],
)

case(
    "logic_is_string_compare",
    "logic",
    "Skip archived projects in the nightly sync",
    "Only sync projects that are active.",
    {
        "sync/projects.py": """
        def sync_all(projects, push):
            for p in projects:
                push(p)
        """
    },
    {
        "sync/projects.py": """
        def sync_all(projects, push):
            for p in projects:
                if p.status is "active":
                    push(p)
        """
    },
    [
        bug(
            "sync/projects.py",
            'if p.status is "active":',
            "correctness",
            "high",
            "identity-vs-equality",
            "`is` compares identity; strings loaded from the DB are not interned, so nothing syncs.",
            "CWE-597",
        )
    ],
)

case(
    "logic_dict_mutation_iteration",
    "logic",
    "Evict expired cache entries",
    "Periodic cleanup for the in-memory cache.",
    {
        "cache/memory.py": """
        import time


        class MemoryCache:
            def __init__(self):
                self.data = {}

            def set(self, key, value, ttl):
                self.data[key] = (value, time.monotonic() + ttl)
        """
    },
    {
        "cache/memory.py": """
        import time


        class MemoryCache:
            def __init__(self):
                self.data = {}

            def set(self, key, value, ttl):
                self.data[key] = (value, time.monotonic() + ttl)

            def evict_expired(self):
                now = time.monotonic()
                for key in self.data:
                    if self.data[key][1] < now:
                        del self.data[key]
        """
    },
    [
        bug(
            "cache/memory.py",
            "del self.data[key]",
            "correctness",
            "high",
            "mutation-during-iteration",
            "Deleting from a dict while iterating it raises RuntimeError on the first eviction.",
            "",
        )
    ],
)

case(
    "logic_leaderboard_order",
    "logic",
    "Top-N leaderboard",
    "Return the N best scores, highest first.",
    {
        "games/scores.py": """
        from dataclasses import dataclass


        @dataclass
        class Score:
            player: str
            points: int
        """
    },
    {
        "games/scores.py": """
        from dataclasses import dataclass


        @dataclass
        class Score:
            player: str
            points: int


        def top_scores(scores, n=10):
            \"\"\"The n best scores, highest first.\"\"\"
            ranked = sorted(scores, key=lambda s: s.points)
            return ranked[:n]
        """
    },
    [
        bug(
            "games/scores.py",
            "ranked = sorted(scores, key=lambda s: s.points)",
            "correctness",
            "high",
            "wrong-sort-order",
            "Ascending sort returns the n WORST scores; needs reverse=True.",
            "",
        )
    ],
)

case(
    "logic_retry_off_by_one_go",
    "logic",
    "Retry webhook delivery",
    "Retries delivery up to maxAttempts times.",
    {
        "deliver/retry.go": """
        package deliver

        const maxAttempts = 3

        type Sender func() error
        """
    },
    {
        "deliver/retry.go": """
        package deliver

        const maxAttempts = 3

        type Sender func() error

        func Deliver(send Sender) error {
        	var err error
        	for attempt := 0; attempt <= maxAttempts; attempt++ {
        		if err = send(); err == nil {
        			return nil
        		}
        	}
        	return err
        }
        """
    },
    [
        bug(
            "deliver/retry.go",
            "for attempt := 0; attempt <= maxAttempts; attempt++ {",
            "correctness",
            "low",
            "off-by-one",
            "`<=` from 0 makes maxAttempts+1 calls (4, not 3).",
            "CWE-193",
        )
    ],
    language="go",
)

# ----------------------------------------------------------------- quality --

case(
    "qual_n_plus_one_orders",
    "quality",
    "Show customer names on the orders report",
    "The report now includes who placed each order.",
    {
        "reports/orders.py": """
        from shop.models import Order


        def order_rows(since):
            rows = []
            for order in Order.objects.filter(created__gte=since):
                rows.append({"id": order.id, "total": order.total})
            return rows
        """
    },
    {
        "reports/orders.py": """
        from shop.models import Customer, Order


        def order_rows(since):
            rows = []
            for order in Order.objects.filter(created__gte=since):
                customer = Customer.objects.get(id=order.customer_id)
                rows.append({"id": order.id, "total": order.total, "customer": customer.name})
            return rows
        """
    },
    [
        bug(
            "reports/orders.py",
            "customer = Customer.objects.get(id=order.customer_id)",
            "performance",
            "medium",
            "n-plus-one",
            "One query per order; use select_related('customer') or a single IN query.",
            "",
        )
    ],
)

case(
    "qual_quadratic_dedupe",
    "quality",
    "Dedupe imported emails",
    "Import files can have repeats; keep the first occurrence.",
    {
        "imports/emails.py": """
        def clean(email):
            return email.strip().lower()
        """
    },
    {
        "imports/emails.py": """
        def clean(email):
            return email.strip().lower()


        def dedupe(emails):
            seen = []
            out = []
            for e in emails:
                e = clean(e)
                if e not in seen:
                    seen.append(e)
                    out.append(e)
            return out
        """
    },
    [
        bug(
            "imports/emails.py",
            "if e not in seen:",
            "performance",
            "medium",
            "quadratic-membership",
            "List membership inside the loop is O(n^2); 200k-row imports take minutes. Use a set.",
            "",
        )
    ],
)

case(
    "qual_file_handle_leak",
    "quality",
    "Count lines across log files",
    "Quick helper for the ops dashboard.",
    {
        "ops/logs.py": """
        import glob


        def log_files(directory):
            return sorted(glob.glob(f"{directory}/*.log"))
        """
    },
    {
        "ops/logs.py": """
        import glob


        def log_files(directory):
            return sorted(glob.glob(f"{directory}/*.log"))


        def total_lines(directory):
            total = 0
            for path in log_files(directory):
                handle = open(path)
                total += sum(1 for _ in handle)
            return total
        """
    },
    [
        bug(
            "ops/logs.py",
            "handle = open(path)",
            "performance",
            "low",
            "resource-leak",
            "Handles are never closed; with thousands of logs this hits the fd limit. Use `with`.",
            "CWE-775",
        )
    ],
)

case(
    "qual_unbounded_export",
    "quality",
    "Export endpoint for audit events",
    "Admins can download all audit events as JSON.",
    {
        "audit/api.py": """
        from audit.models import AuditEvent


        def recent_events(limit=100):
            qs = AuditEvent.objects.order_by("-created")[:limit]
            return [e.as_dict() for e in qs]
        """
    },
    {
        "audit/api.py": """
        from audit.models import AuditEvent


        def recent_events(limit=100):
            qs = AuditEvent.objects.order_by("-created")[:limit]
            return [e.as_dict() for e in qs]


        def export_events():
            return [e.as_dict() for e in AuditEvent.objects.all()]
        """
    },
    [
        bug(
            "audit/api.py",
            "return [e.as_dict() for e in AuditEvent.objects.all()]",
            "performance",
            "medium",
            "unbounded-query",
            "Loads every audit row into memory in one request; paginate or stream.",
            "CWE-400",
        )
    ],
)

case(
    "qual_blocking_sleep_async",
    "quality",
    "Back off before polling the export job",
    "The export API asks clients to wait a bit before polling.",
    {
        "exports/poll.py": """
        async def fetch_status(client, job_id):
            resp = await client.get(f"/exports/{job_id}")
            return resp.json()["status"]
        """
    },
    {
        "exports/poll.py": """
        import time


        async def fetch_status(client, job_id):
            resp = await client.get(f"/exports/{job_id}")
            return resp.json()["status"]


        async def wait_for_export(client, job_id):
            while True:
                status = await fetch_status(client, job_id)
                if status in ("done", "failed"):
                    return status
                time.sleep(2)
        """
    },
    [
        bug(
            "exports/poll.py",
            "time.sleep(2)",
            "performance",
            "high",
            "blocking-call-in-async",
            "time.sleep blocks the event loop for every request; use await asyncio.sleep.",
            "",
        )
    ],
)

case(
    "qual_busy_retry_loop",
    "quality",
    "Keep trying to reach the license server",
    "The license server is flaky at boot, so retry until it answers.",
    {
        "license/check.py": """
        import httpx

        LICENSE_URL = "https://license.internal/check"


        def check_once(key):
            return httpx.post(LICENSE_URL, json={"key": key}, timeout=5).json()["valid"]
        """
    },
    {
        "license/check.py": """
        import httpx

        LICENSE_URL = "https://license.internal/check"


        def check_once(key):
            return httpx.post(LICENSE_URL, json={"key": key}, timeout=5).json()["valid"]


        def check_until_up(key):
            while True:
                try:
                    return check_once(key)
                except httpx.HTTPError:
                    continue
        """
    },
    [
        bug(
            "license/check.py",
            "continue",
            "performance",
            "medium",
            "retry-without-backoff",
            "Tight retry loop with no backoff or cap hammers the server and pins a CPU.",
            "CWE-400",
        )
    ],
)

# ------------------------------------------------------------- multi-bug --

case(
    "multi_bulk_import",
    "mixed",
    "Bulk import users from CSV",
    "Admins upload a CSV; rows are inserted in batches.",
    {
        "admin/bulk.py": """
        import csv


        def read_rows(path):
            with open(path, newline="") as fh:
                return list(csv.DictReader(fh))
        """,
        "admin/sql.py": """
        def insert_user(cur, email, name):
            cur.execute("INSERT INTO users (email, name) VALUES (%s, %s)", (email, name))
        """,
    },
    {
        "admin/bulk.py": """
        import csv

        from admin.sql import find_by_email, insert_user


        def read_rows(path):
            with open(path, newline="") as fh:
                return list(csv.DictReader(fh))


        def import_rows(cur, rows, batch=100):
            created = 0
            for i in range(0, len(rows) - 1, batch):
                for row in rows[i:i + batch]:
                    if find_by_email(cur, row["email"]) is None:
                        insert_user(cur, row["email"], row["name"])
                        created += 1
            return created
        """,
        "admin/sql.py": """
        def insert_user(cur, email, name):
            cur.execute("INSERT INTO users (email, name) VALUES (%s, %s)", (email, name))


        def find_by_email(cur, email):
            cur.execute("SELECT id FROM users WHERE email = '" + email + "'")
            return cur.fetchone()
        """,
    },
    [
        bug(
            "admin/bulk.py",
            "for i in range(0, len(rows) - 1, batch):",
            "correctness",
            "high",
            "off-by-one",
            "`len(rows) - 1` skips the last row when len(rows) % batch == 1 (e.g. a 1-row file imports nothing).",
            "CWE-193",
        ),
        bug(
            "admin/sql.py",
            "WHERE email = '\" + email + \"'",
            "security",
            "critical",
            "sql-injection",
            "CSV email is concatenated into SQL.",
            "CWE-89",
        ),
    ],
)

# ------------------------------------------------------------------- clean --

case(
    "clean_param_sql_filter",
    "clean",
    "Filter orders by status",
    "Adds an optional status filter, parameterised.",
    {
        "shop/orders.py": """
        def list_orders(cur, limit=50):
            cur.execute("SELECT id, status FROM orders ORDER BY id DESC LIMIT %s", (limit,))
            return cur.fetchall()
        """
    },
    {
        "shop/orders.py": """
        ALLOWED_STATUS = {"new", "paid", "shipped", "cancelled"}


        def list_orders(cur, limit=50, status=None):
            if status is None:
                cur.execute("SELECT id, status FROM orders ORDER BY id DESC LIMIT %s", (limit,))
            else:
                if status not in ALLOWED_STATUS:
                    raise ValueError(f"unknown status: {status}")
                cur.execute(
                    "SELECT id, status FROM orders WHERE status = %s ORDER BY id DESC LIMIT %s",
                    (status, limit),
                )
            return cur.fetchall()
        """
    },
    [],
)

case(
    "clean_subprocess_list_args",
    "clean",
    "Use ffprobe to read video duration",
    "Calls ffprobe with an argument list (no shell).",
    {
        "media/video.py": """
        import os


        def is_video(path):
            return os.path.splitext(path)[1].lower() in {".mp4", ".mov", ".webm"}
        """
    },
    {
        "media/video.py": """
        import os
        import subprocess


        def is_video(path):
            return os.path.splitext(path)[1].lower() in {".mp4", ".mov", ".webm"}


        def duration_seconds(path):
            result = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    "--",
                    path,
                ],
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
            )
            return float(result.stdout.strip())
        """
    },
    [],
)

case(
    "clean_yaml_safe_load_defaults",
    "clean",
    "Default values for the deploy config",
    "Missing keys now fall back to defaults.",
    {
        "deploy/config.py": """
        import yaml


        def load(text):
            return yaml.safe_load(text) or {}
        """
    },
    {
        "deploy/config.py": """
        import yaml

        DEFAULTS = {"replicas": 2, "region": "eu-west-1", "canary": False}


        def load(text):
            data = yaml.safe_load(text) or {}
            if not isinstance(data, dict):
                raise ValueError("deploy config must be a mapping")
            return {**DEFAULTS, **data}
        """
    },
    [],
)

case(
    "clean_rename_refactor",
    "clean",
    "Rename helper for clarity",
    "Pure rename plus a docstring; no behaviour change.",
    {
        "util/text.py": """
        import re

        _WS = re.compile(r"\\s+")


        def f(s):
            return _WS.sub(" ", s).strip()
        """
    },
    {
        "util/text.py": """
        import re

        _WS = re.compile(r"\\s+")


        def collapse_whitespace(text):
            \"\"\"Collapse runs of whitespace to one space and trim the ends.\"\"\"
            return _WS.sub(" ", text).strip()
        """
    },
    [],
)

case(
    "clean_ts_optional_chaining",
    "clean",
    "Handle profiles without an address",
    "Some imported profiles have no address yet.",
    {
        "web/src/profile.ts": """
        export interface Address {
          city: string;
        }

        export interface Profile {
          name: string;
          address: Address;
        }

        export function cityLabel(p: Profile): string {
          return p.address.city;
        }
        """
    },
    {
        "web/src/profile.ts": """
        export interface Address {
          city: string;
        }

        export interface Profile {
          name: string;
          address?: Address | null;
        }

        export function cityLabel(p: Profile): string {
          return p.address?.city ?? "Unknown city";
        }
        """
    },
    [],
    language="typescript",
)

case(
    "clean_page_count_ceil",
    "clean",
    "Show total pages in the admin table",
    "Ceil division for the page count.",
    {
        "admin/paging.py": """
        def offset(page, size):
            return (page - 1) * size
        """
    },
    {
        "admin/paging.py": """
        def offset(page, size):
            return (page - 1) * size


        def page_count(total, size):
            if size <= 0:
                raise ValueError("size must be positive")
            return max(1, -(-total // size))
        """
    },
    [],
)

case(
    "clean_hmac_compare_digest",
    "clean",
    "Verify Stripe-style webhook signatures",
    "Constant-time comparison and a timestamp tolerance.",
    {
        "hooks/stripe.py": """
        TOLERANCE_SECONDS = 300
        """
    },
    {
        "hooks/stripe.py": """
        import hashlib
        import hmac
        import time

        TOLERANCE_SECONDS = 300


        def verify(secret: bytes, payload: bytes, timestamp: int, signature: str) -> bool:
            if abs(time.time() - timestamp) > TOLERANCE_SECONDS:
                return False
            signed = f"{timestamp}.".encode() + payload
            expected = hmac.new(secret, signed, hashlib.sha256).hexdigest()
            return hmac.compare_digest(expected, signature)
        """
    },
    [],
)

case(
    "clean_go_defer_close",
    "clean",
    "Read the feature flags file",
    "Loads flags from disk with proper error handling.",
    {
        "flags/flags.go": """
        package flags

        type Flags map[string]bool
        """
    },
    {
        "flags/flags.go": """
        package flags

        import (
        	"encoding/json"
        	"fmt"
        	"os"
        )

        type Flags map[string]bool

        func Load(path string) (Flags, error) {
        	f, err := os.Open(path)
        	if err != nil {
        		return nil, fmt.Errorf("open flags: %w", err)
        	}
        	defer f.Close()

        	var flags Flags
        	if err := json.NewDecoder(f).Decode(&flags); err != nil {
        		return nil, fmt.Errorf("decode flags: %w", err)
        	}
        	return flags, nil
        }
        """
    },
    [],
    language="go",
)

case(
    "clean_lock_guarded_counter",
    "clean",
    "Thread-safe hit counter",
    "Counts cache hits from several threads.",
    {
        "cache/stats.py": """
        class Stats:
            pass
        """
    },
    {
        "cache/stats.py": """
        import threading


        class Stats:
            def __init__(self):
                self._lock = threading.Lock()
                self.hits = 0

            def hit(self):
                with self._lock:
                    self.hits += 1
        """
    },
    [],
)
