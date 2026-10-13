# Lesson 00 — Phase 0: The Skeleton

> **Kaunsa task?** Project bootstrap — repo scaffold, app skeleton, database
> wiring, queue worker, webhook security primitive, Docker, CI, tests.
> **Skill level assumed:** beginner–intermediate. Everything is explained.

---

## Changelog of this task

48 files created, one commit (`3674b5b`). The ones that matter:

```
pyproject.toml                  project definition + tool config
docker-compose.yml              postgres + redis + api + worker
infra/docker/Dockerfile         one image, two commands
.github/workflows/ci.yml        lint + types + tests on every PR
alembic.ini, alembic/*          database migrations
.env.example                    config template (no secrets!)
Makefile                        command shortcuts
src/ido/
  core/config.py                settings from environment
  core/logging.py               text/JSON logging
  core/errors.py, core/ids.py   error base class, id generators
  api/app.py                    FastAPI app factory + middleware
  api/routers/health.py         /healthz and /readyz
  api/deps.py                   readiness checks (injectable)
  db/base.py, db/session.py     SQLAlchemy base + lazy engine
  queue/worker.py               RQ worker entrypoint
  github/webhook.py             HMAC-SHA256 signature verification
  cli.py                        `ido` command
tests/unit/*, tests/integration/*  19 tests, no network needed
docs/runbook.md, docs/api.md, README.md
```

---

## 1. The big picture: why build a "skeleton" first?

### English
Phase 0 builds a **walking skeleton**: the smallest version of the project where
every *layer* exists (web framework, database, queue, worker, tests, CI, deploy
config) and connects to the next — but almost no *business logic* exists yet.
The point is to de-risk: if the boring plumbing works end-to-end on day one,
then every later phase only adds logic to pipes that already carry water.

### Hinglish mein
Socho ek insaan ka nanga frame — haddiyan (layers) sab judri hui hain, par
muscles (business logic) abhi nahi hain. Phase 0 mein hum ye frame bana rahe
hain taaki baad mein jab muscles add karein, toh pata ho ki frame ke saare
joints already kaam kar rahe hain. Agar din 1 pe plumbing sahi hai, toh din 50
pe jo problem hogi woh logic ki hogi, plumbing ki nahi — debug karna 10x aasan.

---

## 2. `pyproject.toml` — the project's identity card

### English
This one file replaces four older things: `setup.py` (how to install the
package), `requirements.txt` (dependencies), and scattered tool configs
(`.ruff.toml`, `mypy.ini`, `pytest.ini`). Modern Python keeps it all here.

Dependencies, each with a *reason*:

| Package | What it gives us |
|---|---|
| `fastapi` | the web framework — routes, request parsing, auto docs |
| `uvicorn[standard]` | the **server** that runs FastAPI (framework ≠ server) |
| `pydantic` + `pydantic-settings` | data validation + config from environment |
| `sqlalchemy` | ORM — Python classes ↔ database tables |
| `alembic` | database migrations (version control for schema) |
| `psycopg[binary]` | the actual Postgres driver SQLAlchemy speaks through |
| `redis` + `rq` | Redis client + the job queue library on top of it |
| `httpx` | HTTP client (GitHub API later) + powers FastAPI's test client |

`[dependency-groups] dev` holds dev-only tools (`pytest`, `ruff`, `mypy`) —
production containers install without them: smaller image, smaller attack surface.

`[project.scripts] ido = "ido.cli:main"` is what makes the command `ido
check-config` work — it maps a shell command to a Python function, like a
shortcut link.

**Why `src/` layout?** (package at `src/ido/`, not `ido/` at repo root) — it
prevents accidentally importing the code from the current folder during tests.
Tests must use the *installed* package, exactly like production will. Subtle
bug class, gone by design.

### Hinglish mein
`pyproject.toml` project ka Aadhaar card + rulebook hai — kaun hai, kya chahiye
(usko), aur kis discipline mein rehna hai (ruff/mypy rules). Har dependency ki
ek majboori hai: FastAPI sirf *banata* hai response, *chalaata* uvicorn hai —
jaise recipe aur cook alag hote hain. Dev dependencies alag drawer mein hain
kyunki production container mein tester ke tools ka koi kaam nahi — kam
cheezein, kam risk, chota image.

`src/` layout ek chhupa hua hero hai: isse test hamesha *installed* package
pakadta hai, current folder ka accident nahi. Prod jaisa test, warna test jhooth bolega.

---

## 3. `core/config.py` — configuration that never touches code

### English
Hardcoding `postgresql://ido:ido@localhost` inside your code is a classic
mistake: you cannot change it per environment (laptop vs CI vs prod) without
editing code, and secrets end up in git history forever. The fix is the
[12-factor app](https://12factor.net/config) rule: **config lives in the
environment**.

```python
class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="IDO_", env_file=".env", ...)
    database_url: str = "postgresql+psycopg://ido:ido@localhost:5432/ido"
    api_port: int = 8000
```

- `env_prefix="IDO_"` → the variable `IDO_DATABASE_URL` fills `database_url`.
  The prefix avoids collisions with other software reading env vars.
- Defaults exist so **local dev works with zero configuration**.
- `.env` file is a convenience for local machines; real environments inject
  real env vars (see `docker-compose.yml` doing exactly that for the api/worker
  containers).
- `pydantic-settings` also **validates types** — `IDO_API_PORT=abc` fails
  loudly at startup instead of exploding mysteriously later.
- `@lru_cache` on `get_settings()` means settings are parsed **once** per
  process. Parsing is cheap but consistency matters: if something changes an
  env var mid-process, you don't want half the app on old values.

Two files, one rule: `.env.example` is committed (a menu of every knob),
`.env` is git-ignored (your actual values). GitHub webhook secrets in git
history = attacker can forge webhooks. Never.

Why are `github_webhook_secret`, `llm_api_key` declared now, in Phase 0,
when nothing uses them? **One home for config.** Phase 1 code will find its
settings already waiting; we never scramble to add config under pressure.

### Hinglish mein
Config ko code se alag rakhna = ghar ka naksha deewar pe, taaki doosra maakaan
banao toh sirf naksha badlo, deewar todke nahi. Environment variables se har
jagah (laptop, CI, prod) same code, alag values. `.env.example` menu card hai
(commit hota hai), `.env` asli order (kabhi commit nahi hota). Aur `IDO_`
prefix isliye ki system mein already 100 env variables pade hote hain —
naam takraane pe galat app ki setting padh loge, bug ka pata hi nahi chalega.

Secrets git mein gaye toh history mein hamesha ke liye gaye — "delete" git
mein sach nahi hai. Phase 1 wale keys abhi declare karna pehle se drawer
bana dena hai, taaki jab zaroorat pade toh dhundhna na pade.

---

## 4. `core/logging.py` — why `print()` is banned

### English
`print()` has no timestamp, no level, no source, and mixes into stdout with
everything else. Logging gives you all four, plus a level system
(DEBUG/INFO/WARNING/ERROR) so you can turn volume up/down without code changes.

Two formats, one reason each:
- **text** (default, dev): `2026-10-07 INFO ido.api: GET /healthz -> 200 1.2ms` — human eyes.
- **json** (prod): one JSON object per line — machines grep/parse it, alerting
  tools eat it. Set via `IDO_LOG_FORMAT=json`.

`setup_logging()` is **idempotent** (the `_CONFIGURED` guard): API, worker,
and CLI all call it; without the guard, handlers would stack and every message
would print twice — a real bug we prevent by design.

We also raise `uvicorn.access` to WARNING: our own request middleware already
logs every request *with our request-id*, so uvicorn's copy is pure noise.

### Hinglish mein
`print()` debugging ke liye hai, operations ke liye nahi. Production mein aap
server pe nahi baithe — logs aapki aankhen hain. Level system = volume knob:
dino mein normal INFO, jaise hi bug aaye DEBUG on, jaise teek ho jaye wapas.
JSON format machines ke liye hai — jaise doctor ki report table format mein
hoti hai taaki ek nazar mein sab dikh jaye. Idempotency ka matlab: function
kai baar call ho, kaam ek hi baar ho — nahi toh ek hi baat do baar print hogi
aur log padhne wala confuse ho jayega.

---

## 5. `core/errors.py` and `core/ids.py` — small, but habits form here

### English
- `IdoError` is the base class for *expected* errors (bad config, GitHub API
  trouble). Later phases add subclasses (`GateRejectedError`, …). The payoff:
  `except IdoError` catches "things we predicted" while real bugs still crash
  loudly. Error taxonomy is built bottom-up from day one.
- `short_id("F")` makes human-referenceable ids like `F-3K7QD`. Why not UUIDs?
  A developer will *type* `/ido fix F-3K7QD` in a PR comment — twelve hex bytes
  of UUID is cruelty. Why exclude `0/O/1/I`? Read aloud over a call, they sound
  identical; misheard id = wrong finding fixed. We use `secrets`, not
  `random`, because `random` is predictable and these ids become authority
  tokens (only the person who names the right id may approve a fix).

### Hinglish mein
Chhoti cheezein, par aadatein yahin banti hain. Error classes ka hierarchy
aisa hai jaise hospital ke departments — sab bimar ek gate pe nahi aate;
"expected error" (network hiccup) aur "asli bug" alag alag dikhte hain. ID
ke liye UUID mat socho — user ko PR comment mein *type* karna hai. Phone pe
"F zero ya O?" wali confusion hata di: 0/O/1/I ko alphabet se hi nikal diya.
Aur `random` module game ke liye hai, security ke liye `secrets` — kyunki
`random` ka pattern guess kiya ja sakta hai.

---

## 6. `api/app.py` — the app factory and the request pipeline

### English

```python
def create_app() -> FastAPI: ...


app = create_app()
```

**Factory pattern**: instead of building the app at import time as a pile of
module-level statements, we wrap construction in `create_app()`. Tests can
build a fresh app with different overrides; later, a worker-facing app or an
admin app can share the factory. The module-level `app` exists only because
uvicorn needs a python path to point at (`ido.api.app:app`).

**Middleware** is code that wraps *every* request/response — a checkpoint on
the highway. Ours does one job: **request-id tracing**.

1. Take the caller's `X-Request-ID` header, or generate one (`a1b2c3...`).
2. Stash it on `request.state`, echo it on the response, log the line
   `GET /healthz -> 200 1.2ms id=a1b2c3`.

Why this matters: when a webhook triggers a job that makes 30 LLM calls and
posts 5 comments, one id threads through every log line. Without it, a bug
report means "search all logs and hope". With it: `grep id=a1b2c3`, done.
This is the *cheapest* observability you will ever install.

**Exception handler**: unhandled exceptions return
`{"error": {"code": "internal_error", "request_id": ...}}` — a stable JSON
shape machines can parse, with the request-id so the user's bug report maps
straight to our log line. The full traceback goes to *server logs only*
(stack traces to clients leak internals).

### Hinglish mein
Factory = asli restaurant vs dabba kholke khana. `create_app()` se hum har
baar fresh app bana sakte hain — test ke liye ek, prod ke liye ek, bina doosre
ko chhere. Middleware highway ka toll booth hai: har gaadi (request) wahan
rukta hai, number plate (request-id) lagti hai, phir aage jaati hai. Ye id
wahi " ek tag poore trip pe" wala concept hai — jab 3 din baad koi bole
"Ido ne galat comment post kiya", hum id se poori kahani ek grep mein
nikal lenge. Exception handler client ko sirf polite JSON deta hai;
poora secret (traceback) sirf apni diary (logs) mein likhta hai.

---

## 7. `/healthz` vs `/readyz` — the most important ops concept in Phase 0

### English
Two different questions, two different endpoints:

| | `/healthz` (liveness) | `/readyz` (readiness) |
|---|---|---|
| Question | "Is the process alive?" | "Can it serve traffic *correctly*?" |
| Checks | nothing — instant | Postgres `SELECT 1`, Redis `PING` |
| Down means | restart the process | stop sending it traffic (don't restart!) |
| Code | 200 always (if reachable) | 503 when any dependency is down |

The distinction exists because "process running" ≠ "able to work". If Postgres
is restarting, killing and restarting the API helps nothing — you just want
the load balancer to route around it until readyz goes green again.

`/readyz` returns **503 with per-component detail** — we proved it live:

```
{"status":"degraded","checks":{"postgres":"down: OperationalError ... password
authentication failed","redis":"down: TimeoutError"}}   ← HTTP 503
```

(The fact it caught a *real* misconfig on this machine — a local Postgres with
different credentials squatting on port 5432 — is the endpoint doing its job
on day one.)

### How the checks stay testable: dependency injection

```python
def readyz(
    db: ComponentHealth = Depends(db_readiness),
    cache: ComponentHealth = Depends(redis_readiness),
) -> JSONResponse: ...
```

`Depends(fn)` tells FastAPI: "call `fn`, give me the result". The endpoint
never touches Postgres directly — it receives a *verdict*. In tests we swap
the verdict-giver:

```python
app.dependency_overrides[db_readiness] = lambda: ComponentHealth("postgres", False, "conn refused")
```

No Postgres needed, no redis needed, four scenarios tested in milliseconds.
This inversion — *ask for what you need, don't build it yourself* — is the
same pattern that will make the LLM client fakeable in Phase 1.

### Hinglish mein
Do sawaal, do jawab. **healthz** = "main zinda hoon" — bas saans chal rahi hai,
koi I/O nahi, turant 200. **readyz** = "main kaam ke laayak hoon?" — database
se haath mila, Redis ne ping ka jawab diya, tabhi haan. Farak kyun zaroori
hai? Agar DB 2 minute ke liye restart ho rahi hai, toh API ko maar ke dobara
uthana koi madad nahi karta — bas us time traffic doosre API ko bhejo. Isliye
monitoring tools healthz failure pe *restart* karte hain, readyz failure pe
*suspend* karte hain.

Dependency injection ka simple funda: endpoint khud database se baat nahi
karta, wo "report" maangta hai (`Depends`). Test mein asli reporter ko
nakli reporter se badal do — `dependency_overrides` — aur poori test
bina kisi server ke chal jaati hai. Jaise driving test real traffic mein
nahi, simulator mein dete hain.

---

## 8. Database layer — `db/base.py`, `db/session.py`, and Alembic

### English
**ORM in one line:** instead of writing SQL strings, you declare tables as
Python classes and the ORM writes SQL for you:

```python
class Base(DeclarativeBase):
    pass  # the registry — every model inherits this
```

Phase 0 has zero models; `Base` exists because **Alembic reads `Base.metadata`**
to know what the schema *should* be. Phase 1 models plug in here.

**Lazy engine** — the engine is created on first *use*, not on import:

```python
def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_engine(settings.database_url, pool_pre_ping=True)
    return _engine
```

Why lazy? Importing the app (tests, `ido check-config`) must never *require* a
live Postgres. Import-time side effects (connections, file reads, network)
are how projects become un-testable. `pool_pre_ping=True` makes the pool test
each connection before handing it over — a stale connection (DB restarted
overnight) heals itself instead of throwing at your user.

**`get_session()` as a generator** with `yield` + `finally: close()` — FastAPI
runs code up to `yield` before the request, and the cleanup after the response.
Request-scoped session, guaranteed closed. We will `Depends()` this in Phase 1.

**Migrations (Alembic)** = git for your schema. Hand-editing tables in prod is
unrecoverable; migrations are ordered, reviewable, reversible steps:
`0001 → 0002 → 0003`, each with `upgrade()` and `downgrade()`. Our `0001` is
deliberately empty — it exists to prove the *mechanism* (config → env.py →
database → `alembic_version` table) before any real table rides on it.

One subtle wiring: `alembic/env.py` takes the URL from **settings**,
not from `alembic.ini`. Single source of truth — the same `IDO_DATABASE_URL`
runs the app *and* its migrations, so they can never disagree.

### Hinglish mein
ORM = translator. Aap Python classes likhte ho, wo SQL banata hai — typos
kam, refactoring aasan. `Base` khaali registry hai jaise plot ka khaali
register — Phase 1 ke tables wahin dakhil honge, aur Alembic isi register
se dekhta hai ki schema kya hona chahiye.

**Lazy engine** ka funda: "import karna" aur "kaam karna" alag hona chahiye.
Import hote hi DB dhoondhna galat hai — test CLI chalao aur crash, kyunki
Postgres band tha? Bekaar ka drama. Jab zaroorat pade, tab connection.

**Migration** = schema ka version control. Production mein `ALTER TABLE`
haath se chalana jaise production code vim mein edit karke deploy karna —
chalega, jab tak ek din nahi chalega. Har migration ek *reversible* step hai:
aage jao (`upgrade`), wapas aao (`downgrade`), sab git mein review hota hai.
Aur URL settings se aata hai, alembic.ini se nahi — ek hi source of truth,
warna app DB-A pe aur migration DB-B pe chal jayegi, hasi ki Baat nahi,
real disaster.

---

## 9. `queue/worker.py` — why the API must not do the work

### English
This is **the architectural lesson of the whole project**.

GitHub webhook deliveries come with a hard expectation: respond in ~10
seconds, or GitHub considers delivery failed (and eventually disables the
webhook). A full review takes 1–3 minutes (diff fetch + several LLM calls +
posting). Therefore the API's only job is: **verify signature → write job to
queue → 200 OK**. A separate worker process picks the job up and takes all
the time it needs.

What we gain beyond the 10s rule:
1. **Crash resilience** — if the worker dies mid-review, the job is retried;
   the API never even noticed.
2. **Independent scaling** — 50 webhooks at once? The queue absorbs them;
   workers drain at their own pace.
3. **Isolation** — a hung LLM call eats a worker slot, not your API.

Analogy: the API is the *waiter* (takes the order, pins the ticket), Redis is
the *ticket rail*, the worker is the *cook*. The waiter does not stand in the
kitchen until the biryani is done — the table would starve.

**The job contract** (decided now, used in Phase 1): the queue carries only a
`job_id`. The worker loads everything else from Postgres. Why not put the
whole payload in Redis? Because the **database is the source of truth** — a
job can be replayed, inspected, and audited even if Redis is flushed; payload
drift between two stores becomes impossible.

Small real-world lesson from this task: our first worker code used
`with Connection(redis):` — an RQ 1.x idiom. The installed RQ 2.x removed it;
`Worker(queues, connection=...)` is the modern signature. **Read the installed
version's API, not your memory of a tutorial.** Libraries are dependencies,
not laws of physics.

### Hinglish mein
Sabse bada concept, seedha samjho: **waiter order lete hi kitchen mein khada
nahi ho jaata.** GitHub bolta hai "10 second mein OK bolo warna delivery
failed maan lunga". Review lagta hai 2-3 minute. Toh API (waiter) sirf ye
karega: signature check, job Redis (ticket rail) pe tangi, "OK" bol diya.
Worker (cook) apni speed se order uthayega aur banayega.

Isse teen fayde: server gir bhi jaye toh order rail pe hai, dobara ban jayega
(resilience); rush hour mein 50 orders ek saath aayein toh rail le legi, cook
apne pace pe banata rahega (scaling); aur ek order jal gaya toh cook jalega,
waiter nahi (isolation).

Job mein sirf `job_id` jaata hai, poora payload nahi — kyunki **asli kadai
Postgres hai**. Redis sirf reminder bell hai. Bell baj jaye, recipe DB se
lo. Redis ur jaye toh bhi kuch "lost" nahi — naya bell, wahi recipe.

Aur ek bonus seekh: RQ ka purana `Connection` wala tareeka humne likha tha,
install version 2.x mein wo hata hi diya gaya tha. Tutorial yaad se code
likhna band, installed library ka signature dekhna seekh — `inspect.signature`
hi sahi dost.

---

## 10. `github/webhook.py` — HMAC, and why it's the first security code we wrote

### English
Your webhook URL is public. **Anyone can POST to it.** The only thing
distinguishing a real GitHub delivery from an attacker's forgery is a shared
secret — and this file.

**HMAC (Hash-based Message Authentication Code)** in three steps:
1. You and GitHub share a secret (set when creating the App).
2. GitHub computes `sha256 = HMAC(secret, raw_body)` and sends it in the
   `X-Hub-Signature-256` header.
3. You compute the same over the *bytes you received* and compare.

An attacker without the secret cannot produce a matching digest even though
they can see the algorithm — that's the "keyed" in keyed-hash. A plain hash
(like md5 of body) would be forgeable by anyone; the secret is everything.

Two rules in this file that are easy to get wrong and fatal to skip:

```python
return hmac.compare_digest(expected, signature_header.strip())
```

**(a) Constant-time comparison.** Normal `==` short-circuits: the first
differing byte ends the comparison *earlier*. An attacker who can measure
response time can guess the signature byte-by-byte from timing differences
(a *timing attack*). `compare_digest` always takes the same time regardless
of where strings differ — the leak is sealed.

**(b) Verify raw bytes, then parse.** The signature is over the *exact bytes*
GitHub sent. If you `json.loads()` then `json.dumps()` and sign that, key
order or whitespace may differ → different bytes → invalid signature for a
perfectly good delivery. Order is non-negotiable: **verify → parse → trust**.

We also expose `compute_signature` — not used by the server path, but tests
and fixtures use it to *manufacture* validly-signed payloads. Testing security
code with the same function it validates is circular, which is why the test
file contains **hardcoded digests computed independently** — if someone
breaks `compute_signature`, the golden values catch it.

### Hinglish mein
Webhook URL ghar ka khula darwaza hai — koi bhi POST kar sakta hai. Toh
kaise pehchanein ki knock asli GitHub ki hai? **HMAC = envelope pe mohar.**
Aapke paas aur GitHub ke paas ek secret shabd hai (koi teesre ko nahi pata).
GitHub envelope ke andar ka content + secret mila ek seal banata hai, seal
envelope pe chipkata hai. Aap andar ka content + apna secret se wahi seal
banate ho — match hui toh seal asli hai, kyunki secret ke bina wahi seal
banana namumkin hai.

Do zanjeerein baarish mein mat phenko: (1) `==` se comparison mat karo —
wo pehli hi galat letter pe ruk jaata hai, aur rukne ka *time* attacker ko
letter-by-letter hint deta hai (timing attack). `compare_digest` hamesha
barabar time leta hai — jaise har lock ghumane mein same force. (2) Signature
*hamesha* original bytes pe — JSON ko parse karke dobara banaya toh spacing/
order badal sakti hai, seal toot jayegi bina kisi galti ke. Order: **pehle
seal check, phir kholo, phir bharosa.**

---

## 11. Docker & docker-compose — reproducible everything

### English
- **Image vs container**: image is the frozen recipe (code + deps + runtime),
  container is a running instance of it. One image, many containers.
- Why containers for Postgres/Redis? Every laptop gets the *same* Postgres 16,
  disposable and resettable (`docker compose down -v`), and your host machine
  stays clean. On this very machine, a *local* Postgres was squatting on port
  5432 with different credentials — containers would have made that conflict
  impossible to hit silently.

**One image, two commands** — api and worker are the *same* image with
different `command:` overrides. The code is identical; only the entrypoint
differs. Two images would mean two builds to drift apart.

**Multi-stage Dockerfile** — `builder` stage has uv and compiles everything;
final stage copies only the finished `.venv` + source onto a slim base.
Result: smaller image, and build tools (which attackers love) simply don't
exist in production. We also run as a non-root `ido` user: if someone breaks
in, they're a guest, not the owner.

**Healthchecks + `depends_on: condition: service_healthy`** — the classic
race: containers start "at the same time", but Postgres needs ~5s to accept
connections; the API would crash-loop on startup without this gate. The
healthcheck (`pg_isready`, `redis-cli ping`) turns "started" into "actually
ready", and only then does api/worker boot. Same idea as `/readyz`, one level
down — you'll see this pattern at every layer of infra; it's *the* answer to
"who guarantees ordering in distributed systems?" (nobody — you poll).

**`--appendonly yes` on Redis** — the queue's bookkeeping is written to disk,
so a Redis restart doesn't evaporate pending jobs. Cheap insurance for our
"jobs survive crashes" promise.

### Hinglish mein
Image = tiffin ka recipe card (code + dependencies + Python sab packed),
container = us recipe se bana chalu tiffin. Ek recipe, jitne chaho tiffin.

**Ek image, do commands** — waiter aur cook ka uniform same hai (same code),
bas duty alag (uvicorn vs worker). Do alag images banate toh do baar build,
do jagah drift — ek hi banai, dono kaam.

**Multi-stage build** = pehle workshop mein sab jodkar ready product banao,
phir sirf product box mein daalo, workshop ka tool-box production mein bhejo
hi mat. Chota image, kam tools = kam jagah attacker ko khelne ke liye.
Non-root user = mehmaan ke account se chalao; ghar ke malik (root) ka
chabhi kabhi nahi.

**Healthcheck** ka funda: "container chalu hua" aur "kaam karne ko ready"
alag baat hai — jaise "light on hai" aur "khana pak gaya" alag hai. Compose
ko bola: Postgres ke *ready* hone tak API mat uthao. Ye pattern har jagah
milega — koi ordering guarantee nahi karta, sab poll karte hain.

---

## 12. CI (GitHub Actions) — the robot reviewer before Ido exists

### English
The workflow runs on every push/PR: `uv sync` → `ruff format --check` →
`ruff check` → `mypy` → `pytest`. Three deliberate choices:

1. **`format --check` (don't format) in CI** — CI *fails* on unformatted code
   instead of silently fixing it. The fix belongs in your commit, where you
   can see it; CI is a gate, not a janitor.
2. **Tests need zero services** (no Postgres/Redis in CI). We designed tests
   with fakes precisely so CI is fast (seconds) and *flaky-free* — a CI that
   randomly fails teaches people to ignore it, which is worse than no CI.
3. **uv's cache** (`enable-cache: true`) — dependency wheels are cached
   between runs, keeping the loop tight.

And a habit worth locking in now: Ido reviewing its own PRs is the plan's
"dogfooding" — but until Ido exists, this dumb, ruthless robot is our
reviewer. Every change we make from now on goes through a PR. Practice what
we're building, from day one.

### Hinglish mein
CI ek robot reviewer hai jo har PR pe tapkta hai: "format theek? types theek?
tests green? — merge." Do biswas ke points: CI *check* karta hai, chupke se
*theek* nahi karta — correction aapke commit mein aaye, taaki pata ho kya
badla. Aur CI mein koi service nahi chahiye kyunki tests aise hi likhe gaye
hain (fakes!) — fast aur kabhi jhooth nahi bolta. Flaky CI wo hai jo
bina baat pe fail hota hai; log usse ignore karna seekh jaate hain, aur phir
wo kisi ke kaam nahi. Chhota sa golden rule: **jo tool hum bana rahe hain
(code reviewer), usko khud apne PRs pe lagana shuru karo pehle din se** —
isi liye abhi bhi har cheez PR mein jaati hai.

---

## 13. Tests — unit vs integration, fakes vs mocks, golden values

### English
- **`tests/unit/`** — no I/O at all, milliseconds: signature math, settings
  parsing, id shape.
- **`tests/integration/`** — the real FastAPI app through `TestClient`
  (in-process ASGI — no network, no server), with readiness dependencies
  overridden. "Integration" = are the pieces *wired together* correctly.

**Fake vs mock** — opinionated distinction: a *mock* is a nail-stub that
asserts "you called me twice"; a *fake* is a working stand-in (our
`ComponentHealth("postgres", False, ...)` lambda is a fake verdict-giver).
Fakes test *behavior* (what the app does with a "postgres down" verdict);
mocks test *interactions*. Behavior is what we care about; we'll use fakes
for the GitHub client and LLM client in Phase 1 the same way.

**Hardcoded HMAC vectors** — the test contains
`894166f2...` computed with the stdlib, *outside* our module. Tests that only
compare our function against itself pass even if both are wrong. A golden
value anchors correctness to an independent fact. When crypto is involved,
always have at least one.

The `verify_signature` tests read like a threat model checklist: tampered
body, wrong secret, missing header, garbage header, wrong algorithm prefix.
Each is an attack we promise to reject — the test suite *is* the security
specification.

### Hinglish mein
Unit test = tukde ka test alag-alag (kholke dekho seal sahi bani?);
integration test = juryad pulse (poora app uthao, fake reporter laga ke
dekho reaction sahi hai?). `TestClient` ka matlab: asli server nahi lagana,
bas function ko seat pe bitha ke request-handling ka poora raasta ghar ke
andar test karo — fast, no network, no flakiness.

Fake vs mock ka farak simple hai: **mock** "tumne mujhe do baar bulaya?"
check karta hai (interactions); **fake** kaam karta hai, jaise stunt double —
dikhata hai "postgres band hai", aur hum dekhte hain app kya karta hai
(behavior). Humein behavior se matlab hai, call-count se nahi.

Aur wo `894166f2...` kya hai? **Golden value** — apne hi function se
khud ko test karna cheating hai (dono galat ho sakte hain saath mein).
Independent source se ek pakka answer pin kar do. Crypto wali cheez mein
golden value zaroori hai, full stop. Signature tests ki list ek threat
checklist hai — har test ek hamla jo hum reject karne ka vaada karte hain.

---

## 14. Repo tour — where things live (and will live)

```
src/ido/
  core/    config, logging, errors, ids      ← infrastructure-agnostic
  api/     FastAPI app + routers + deps      ← entrypoint #1 (web)
  queue/   worker entrypoint + jobs          ← entrypoint #2 (background)
  db/      Base, sessions, (models P1)       ← persistence
  github/  webhook.py now; client P1         ← the outside world
  llm/     (P1) provider wrapper + prompts   ← the other outside world
  review/  (P1→P4) the agent pipeline        ← the product
  verify/  (P1→P3) the gate                  ← the differentiator
  fixes/   (P5) safe one-click fix flow
  audit/   (P1) append-only trail
alembic/   schema history
eval/      datasets + harness + results      ← from Phase 3
mentor/    these lessons
```

Direction of dependency (learn it now, enforced forever):
`api` and `queue` are entrypoints that call `review`/`verify`/`fixes`
(services), which use `db`/`github`/`llm` (gateways), which sit on `core`.
Gateways never import services. Services never import entrypoints. The day
`github/client.py` imports from `review/`, architecture rot begins.

### Hinglish mein
Ghar ke rooms ka plan fix hai: `core` = foundation + bijli-paani;
`api`/`queue` = do darwaze (web aur background); services (`review`, `verify`)
= kamre jahan asli kaam hota hai; gateways (`db`, `github`, `llm`) = bahar ki
duniya se judne ke raaste. **Ilaaka (layer) apne se upar wale ko nahi jaanta**
— gateway service ko import karega toh ghar ulta banega. Chhota rule, badi
hifazat: aaj ye ek aadat hai, 6 mahine baad ye wahi cheez maintainable vs
spaghetti ka farak hai.

---

## 15. Glossary — quick EN ↔ Hinglish

| Term | Hinglish-ish meaning |
|---|---|
| Webhook | GitHub ka "event hone pe hum aapke URL pe POST kar denge" wala system |
| HMAC | Envelope pe mohar — secret se bana, secret ke bina nakli namumkin |
| Middleware | Har request ka toll-booth checkpoint |
| Liveness / Readiness | "Zinda hoon" / "kaam ke laayak hoon" |
| ORM | Python ↔ SQL translator |
| Migration | Schema ka version control, har step reversible |
| Queue (RQ/Redis) | Ticket rail: order le lo, cook baad mein banayega |
| Source of truth | Asli kadai = Postgres; Redis sirf bell |
| DI (Depends) | "Report maango, khud dhoondo nahi" — testability ka jaadui chabi |
| Fake vs Mock | stunt double (kaam karta hai) vs narad-muni (sirf ginti karta hai) |
| Golden value | Independent source se pin kiya pakka answer |
| Idempotent | Kai baar bulao, kaam ek hi baar ho |
| Timing attack | Response-time se chhupa hua secret guessing |
| Image vs Container | recipe vs usse bana tiffin |
| Healthcheck | "Light on hai" ≠ "khana tayyar hai" |

---

## 16. Homework — 10 minutes each, do them, they're load-bearing

1. **Break the seal**: in `test_webhook_signature.py`, change one character of
   `KNOWN_DIGEST` — run pytest. See the golden value catch it. Fix it back.
2. **Watch 503 live**: `uv run uvicorn ido.api.app:app --port 8000`, then
   `curl -i localhost:8000/readyz`. Read every word of the failure. That
   output *is* your first debugging session, pre-solved.
3. **Request-id magic**: `curl -i -H "X-Request-ID: mytrace99" localhost:8000/healthz`
   — find your id echoed back, then find it in the server logs.
4. **JSON logs**: start the API with `IDO_LOG_FORMAT=json` and read one line —
   you're looking at what prod logs will look like.
5. **Migration drill**: `uv run alembic history`, then
   `uv run alembic downgrade base`, then `upgrade head` (needs Postgres from
   `docker compose up -d postgres`). Watch the `alembic_version` table row change.
6. **Think**: why does `/healthz` check *nothing*? What breaks if it checks
   Postgres? (Hint: restart loops.)

---

## 17. Next lesson (Phase 1 preview)

The vertical slice: the real webhook endpoint (using today's `verify_signature`),
the GitHub client (installation tokens, diff fetch, comment posting), the first
job flowing through the queue, the finding schema, gate G0, and the first
fakes for GitHub + LLM in tests. The bones move; the muscles begin.

Har lesson yahin `mentor/` folder mein aayega — code ke saath, code ke baad.
