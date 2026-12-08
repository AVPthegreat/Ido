# Deploying Ido (runbook)

This runbook takes a fresh Linux VM to a public Ido instance: the GitHub App, the API, the worker, the
dashboard and HTTPS. The stack was smoke-tested on the build server with throwaway containers
(section 8), and an instance set up this way (the GitHub App `ido-review-g66`) reviewed 87 real PRs
on the public `AVPthegreat/ido-benchmark` repository on 13-14 Nov 2026 (`docs/report/head_to_head.md`).

What you need:

- A Linux VM (2 vCPU, 4 GB RAM is enough; 8 GB if you turn CodeQL on) with Docker Engine and the
  Compose plugin. GitHub webhooks time out after 10 seconds, so do not use a host that sleeps.
- A hostname (written `ido.example.com` below) with a DNS A/AAAA record pointing at the VM, and
  ports 80 and 443 open. Caddy gets the TLS certificate by itself.
- A GitHub account that owns the demo repository (use a **public sample repository**, as the spec
  says, never proprietary code).
- An LLM API key with a hard prepaid limit, when you want AI review. Without one, run with
  `IDO_STATIC_ONLY=true` (Semgrep/CodeQL only, labelled on every PR).

## 1. Layout on the server

```
/opt/ido                         the git checkout (branch main once merged)
/etc/ido/ido.env                 settings + secrets            root:root   0600
/etc/ido/keys/github-app.pem     GitHub App private key        10001:10001 0600
```

Secrets never go into the repository, into the image, or into a command line. The containers run as
uid/gid 10001 (fixed in `infra/docker/Dockerfile`), which is why the key file is owned by 10001: only
that user (and root) can read it. Docker Compose reads `/etc/ido/ido.env` on the host and passes the
values to the containers as environment variables.

```bash
sudo mkdir -p /etc/ido/keys && sudo chmod 700 /etc/ido
sudo git clone https://github.com/AVPthegreat/Ido.git /opt/ido   # private: use a deploy key or token
sudo cp /opt/ido/.env.example /etc/ido/ido.env && sudo chmod 600 /etc/ido/ido.env
```

## 2. Create the GitHub App

GitHub: **Settings > Developer settings > GitHub Apps > New GitHub App** (on the account or
organisation that owns the demo repository).

| Field | Value |
|---|---|
| GitHub App name | e.g. `ido-review-g66` (must be unique on GitHub) |
| Homepage URL | `https://ido.example.com` |
| Callback URL / Setup URL | leave empty (Ido registers repositories from the `installation` webhook) |
| Webhook | **Active** |
| Webhook URL | `https://ido.example.com/api/webhooks/github` |
| Webhook secret | a long random string: `python3 -c "import secrets; print(secrets.token_hex(32))"`; put the same value in `IDO_GITHUB_WEBHOOK_SECRET` |
| SSL verification | Enabled |

**Repository permissions** (least privilege):

| Permission | Access | Why |
|---|---|---|
| Pull requests | Read and write | read the PR and its files, post the review and inline comments |
| Contents | Read-only | read file contents at the head commit for Semgrep/CodeQL and context. Use **Read and write** only if you will demo the fix flow (`/ido approve` creates a branch and a fix PR) |
| Issues | Read and write | PR conversation comments are issue comments: `/ido dismiss ...` replies and the summary notes |
| Metadata | Read-only | mandatory |
| Checks | Read and write | only with `IDO_CHECK_RUN_ENABLED=true`: one "Ido" check run per review ([docs/comments.md](comments.md#check-run-approval-p0-5)). Leave at No access if the check run is off |

**Subscribe to events:** `Pull request`, `Issue comment`. The `installation` and
`installation_repositories` events are delivered to every App automatically; Ido uses them to
register and deactivate repositories.

**Where can this App be installed:** "Only on this account".

After creating it:

1. Note the **App ID** and put it in `IDO_GITHUB_APP_ID`.
2. **Generate a private key**. GitHub downloads a `.pem` once. Copy it straight to the server and lock it:

   ```bash
   scp ido-review-g66.*.private-key.pem server:/tmp/app.pem      # from your laptop
   sudo install -o 10001 -g 10001 -m 600 /tmp/app.pem /etc/ido/keys/github-app.pem
   shred -u /tmp/app.pem                                          # on the server; delete the laptop copy too
   ```
3. **Install App** on the public demo repository only.

## 3. Fill `/etc/ido/ido.env`

Edit with `sudo -e /etc/ido/ido.env`. The essentials (every other setting has a safe default and is
documented in `.env.example`):

```bash
IDO_APP_ENV=prod
IDO_ENV_FILE=/etc/ido/ido.env           # compose reads the container settings from here
IDO_KEYS_DIR=/etc/ido/keys              # mounted read-only at /run/secrets/ido
IDO_HOSTNAME=ido.example.com
POSTGRES_PASSWORD=<python3 -c "import secrets; print(secrets.token_hex(24))">
IDO_GITHUB_WEBHOOK_SECRET=<the value from the App page>
IDO_GITHUB_APP_ID=<App ID>
IDO_ADMIN_TOKEN=<another long random string>   # bearer token for /api/admin/* and /metrics
IDO_LLM_API_KEY=<key with a prepaid limit>      # or leave empty and set IDO_STATIC_ONLY=true
IDO_MAX_USD_PER_RUN=0.50                        # cost caps: keep them low for the demo
IDO_MAX_USD_PER_DAY=2.00
IDO_MAX_USD_PER_MONTH=15.00
```

Leave `IDO_GITHUB_PRIVATE_KEY_PATH` unset: the production overlay sets it to
`/run/secrets/ido/github-app.pem`. Never set `IDO_GITHUB_TOKEN` (a personal token) in production.

## 4. Start the stack

```bash
cd /opt/ido
sudo docker compose --env-file /etc/ido/ido.env \
  -f docker-compose.yml -f deploy/docker-compose.prod.yml up -d --build
```

| Service | What it is | Network exposure |
|---|---|---|
| `migrate` | one-shot `alembic upgrade heads`, runs before api/worker | none |
| `api` | FastAPI (Uvicorn), HEALTHCHECK on `/healthz` | `127.0.0.1:8000` only |
| `worker` | RQ worker on queues `review,fix` (never takes proof jobs) | none |
| `proof-worker` | only with `--profile proof`: RQ worker on queue `proof` (proof-carrying findings, [proof.md](proof.md)) | none |
| `postgres` | Postgres 16, volume `pgdata` | none |
| `redis` | Redis 7 with AOF, volume `redisdata` | none |
| `web` | Caddy 2.10 + the dashboard build; TLS, security headers, `/api` proxy | 80, 443 (public) |

Proof-carrying findings are off by default. To switch them on, set `IDO_PROOF_ENABLED=true` in
`/etc/ido/ido.env` and add `--profile proof` to the `up` command above: that starts the extra
`proof-worker`. Proof jobs wait on the `proof` queue and only that worker takes them, so a proof
that holds a worker for up to about 7 minutes never delays a review.

Caddy does not expose `/metrics` publicly; scrape it on the host with the admin token
(`curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/metrics`).

Create the first dashboard user and API key (the key is shown once):

```bash
sudo docker compose --env-file /etc/ido/ido.env -f docker-compose.yml -f deploy/docker-compose.prod.yml \
  exec api ido users create <github-login> --role REPO_ADMIN
sudo docker compose ... exec api ido keys create <github-login>
```

(`ido users --help` and `ido keys --help` list the options, including the per-user repository allowlist.)

`ido users create` also looks up the login's numeric GitHub account id (public GitHub API) and
links it, printing the id: check it is the right person. "Sign in with GitHub" signs people in by
that id only. If the lookup fails (no network) or the user existed before, link it with
`ido users bind-github <github-login>` (or `--github-id <n>`); `ido users list` shows
`github:unlinked` for users without one.

### Client IPs behind Caddy (`IDO_FORWARDED_ALLOW_IPS`)

The API counts its sign-in and failed-key rate limits per client IP, read from Caddy's
`X-Forwarded-For`. Uvicorn trusts that header only from `IDO_FORWARDED_ALLOW_IPS`:

- `deploy/docker-compose.prod.yml` puts Caddy (`web`) alone on an `edge` network
  (`172.30.250.0/24`) at the fixed address `172.30.250.10`, and that is the default trusted
  address. Any other caller, including host processes using `127.0.0.1:8000`, counts as itself.
- `docker-compose.yml` alone (no proxy) defaults to `127.0.0.1`, which trusts nobody useful.
- If `172.30.250.0/24` collides with a network on the host, change the subnet and Caddy's
  address in `deploy/docker-compose.prod.yml` and set `IDO_FORWARDED_ALLOW_IPS` to the new address.
  Never set it to `*`: anyone could then claim any IP and step around the limits.

Upgrading an install that ran the older file (`--forwarded-allow-ips "*"`): the next
`docker compose ... up -d` creates the `edge` network and recreates `api` and `web`; check
`/healthz` through Caddy afterwards.

## 5. Check it

```bash
curl -s https://ido.example.com/healthz          # {"status":"ok"}
curl -s https://ido.example.com/readyz           # {"status":"ok","checks":{"postgres":"ok","redis":"ok"}}
docker compose --env-file /etc/ido/ido.env -f docker-compose.yml -f deploy/docker-compose.prod.yml \
  exec api ido check-config                      # the setup: LLM, pipeline, static_only, proof, WARNINGs
```

`/readyz` is public: 200 or 503, and for a failed check only the exception type
(`down: OperationalError`). The setup (LLM, pipeline, proof sandbox and runtime, warnings) is
printed by `ido check-config` only, and the full Postgres / Redis error is in the `api` log.

- GitHub App page > **Advanced > Recent Deliveries**: the `installation` delivery should show 200,
  and the repository appears on the dashboard's Repositories page as "Webhook active".
- Open a test PR on the demo repository: a `pull_request` delivery returns **202**, and within about
  a minute the Ido review appears on the PR.
- Dashboard: `https://ido.example.com`, sign in with the API key.

## 6. Operate

| Task | Command / place |
|---|---|
| Logs | `docker compose ... logs -f api worker web` (JSON, rotated: 5 x 20 MB per container) |
| Stop all reviews at once | set `IDO_PAUSED=true` in `/etc/ido/ido.env`, then `docker compose ... up -d` |
| Stop LLM spend, keep static review | `IDO_STATIC_ONLY=true`, then `up -d` |
| Spend so far | `curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/api/admin/spend` |
| Re-run a review | dashboard PR page > Re-run, or `POST /api/v1/pull-requests/{id}/reanalyze` |
| Backup | `docker compose ... exec -T postgres pg_dump -U ido -Fc ido > /var/backups/ido-$(date +%F).dump` (daily cron; keep 7) |
| Restore | `docker compose ... exec -T postgres pg_restore -U ido -d ido --clean < file.dump` |

## 7. Update and roll back

Images are tagged by `IDO_IMAGE_TAG` (default `local`). Build each release with its git commit as the tag:

```bash
cd /opt/ido && git fetch && git checkout <commit>
export IDO_IMAGE_TAG=$(git rev-parse --short HEAD)
docker compose --env-file /etc/ido/ido.env -f docker-compose.yml -f deploy/docker-compose.prod.yml up -d --build
```

Roll back by checking out the previous commit and running the same command with its tag (the old
images are still on disk). Take a `pg_dump` before any release that adds a migration; to undo a
migration run `docker compose ... run --rm migrate alembic downgrade <previous revision>` before
switching back. The migration chain is one line: `0001 ... 0005 -> core_0001 -> static_0001 -> human_0001`.

## 8. What was tested (12 Nov 2026, on the build server)

The production overlay was started with throwaway names (`docker compose -p ido-int`), a throwaway
settings file, no GitHub App key, `IDO_HOSTNAME=:80` (plain HTTP) and `IDO_STATIC_ONLY=true`:

- `migrate` applied all 8 migrations on Postgres 16 and exited 0; `api` became healthy; `worker`
  listened on `review, fix`; Postgres and Redis published no ports.
- Through Caddy: the dashboard (`/`, `/benchmark`) 200; `/healthz`, `/readyz` 200; `/metrics` 404
  (blocked at the edge); `/api/v1/me` without a key 401; `/docs` 200; security headers present.
- Directly on 127.0.0.1: `/metrics` 401 without the admin token and 200 with it; `/api/admin/spend` 200.
- A signed `pull_request` webhook through Caddy: 202 and enqueued; the same delivery again: 200
  duplicate; a bad signature: 401. The worker picked up the job and, with no App key, stopped with a
  configuration error (now marked dead at once instead of retried).
- `ido demo --pipeline single` and `--pipeline multi` inside the `api` container: both completed,
  with the image's Semgrep 1.180.0 finding three of the four planted bugs.

Not tested: a real GitHub App, real TLS issuance, a real LLM call.

## 9. Proofs under gVisor (optional)

Proofs run untrusted, model-written tests. The docker backend can run them under gVisor
(`runsc`, a user-space kernel) so a host-kernel bug is not enough to escape; what it does and
does not protect against, and the speed cost, are in [proof.md](proof.md#gvisor-docker--runsc).
It applies to a proof worker that runs with `IDO_PROOF_SANDBOX=docker` and can reach a docker
daemon (the default Compose stack has no docker socket and uses the `jail`).

**What it does not change: the docker socket.** A worker that can reach the docker daemon is
effectively root on this host (it can start a privileged container with `/` mounted). runsc
makes the test safer, but moving the worker from the `jail` to docker+runsc makes a compromise
of the worker itself worse. Before giving it the socket, pick one: a socket proxy allowing only
container create / start / attach / wait / kill / remove and `info` (no pulls, exec, volumes,
privileged or host mounts); a rootless Docker daemon for the worker; or a dedicated worker host
(or VM) with nothing else on it. Never mount the socket into the API or the review worker. See
[proof.md](proof.md#gvisor-docker--runsc), "What it does not change".

1. Install runsc on the docker host (see gvisor.dev, "Installation": the apt repository or the
   release binary), then register it with Docker and reload the daemon. `reload` re-reads
   `daemon.json` without restarting running containers:

   ```bash
   sudo runsc install            # adds "runsc" to /etc/docker/daemon.json
   sudo systemctl reload docker
   docker info --format '{{json .Runtimes}}'   # must list "runsc"
   docker run --rm --runtime=runsc --network none alpine dmesg   # prints gVisor's boot lines
   ```

2. Set both variables for the proof worker in `/etc/ido/ido.env` and restart only that worker:

   ```bash
   IDO_PROOF_SANDBOX=docker
   IDO_PROOF_DOCKER_RUNTIME=runsc
   ```

3. Check: `ido check-config` prints `proof.sandbox = docker, runtime runsc, gVisor`, then
   `proof.runtime_check = ok (checked by the proof worker ...)` once the restarted proof worker
   has reported (it checks at start; before that: `not checked yet`), and no `WARNING` about
   the runtime. The API never runs docker: it shows what the worker stored in Redis. If the
   worker reports `not installed` or `could not check`, its log has Docker's own message. An unknown value (anything but empty, `runc`, `runsc`) stops
   Ido at start-up with `IDO_PROOF_DOCKER_RUNTIME must be empty, runc or runsc`. If runsc is
   later removed, proofs are skipped ("sandbox unavailable"), never run under runc.

To go back: unset `IDO_PROOF_DOCKER_RUNTIME` (Docker's default runtime, runc).

## Dashboard on Vercel: who can trigger a deploy
The dashboard (`IDO-FE`) deploys to Vercel from `main`. On the current Vercel plan a deployment is **blocked** when the
commit's author is not a member of the Vercel project ("Git author ... must have access to the project on Vercel").
So a PR merged by a collaborator who is not on the Vercel team builds green on GitHub but never goes live.
Until every collaborator is on the Vercel team, the repository owner merges PRs (or redeploys from the Vercel dashboard).
