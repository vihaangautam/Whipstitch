# Whipstitch — Production Deployment

Frontend on **Cloudflare Pages**, backend on one **Oracle Cloud Always Free ARM VM**, app data
on **Supabase** (Postgres) and optionally **Upstash** (Redis). All free tiers.

> **New to hosting?** Read [`HOSTING_EXPLAINED.md`](HOSTING_EXPLAINED.md) first. It covers what
> each piece is (Docker, Caddy, Cloudflare, Temporal) and how a request flows, with diagrams.
>
> **Status (Sept 14, 2026):** everything below is built and tested locally but **not provisioned
> yet**. The live site is still the Render deployment ([last section](#alternative-render-single-service-no-temporal)).
> Keep it running until this setup is serving traffic.

```
 browser ──HTTPS──► Cloudflare Pages          whipstitch.pages.dev   (static React build)
    │
    └────HTTPS──► Oracle ARM VM                api.<your-domain>
                  ┌──────────────────────────────────────────────────────┐
                  │ caddy :80/:443  (only published ports, auto HTTPS)    │
                  │   └► api :8000   FastAPI, alembic upgrade head on boot │
                  │ worker           Temporal worker (python -m app.worker)│
                  │ temporal :7233   + temporal-postgres (workflow history)│
                  │ temporal-ui      127.0.0.1:8080 only → SSH tunnel      │
                  └───────────────┬─────────────────────┬────────────────┘
                          DATABASE_URL              REDIS_URL (optional)
                                  ▼                     ▼
                           Supabase Postgres       Upstash Redis
```

Customer data never lives on the VM, so losing the VM loses workflow history and generated
report files, not accounts or deals.

Files involved: `docker-compose.prod.yml`, `Dockerfile.backend`, `Caddyfile`,
`scripts/deploy.sh`, `.github/workflows/deploy.yml`, `frontend/public/_headers`.

---

## First-time setup

### 1. Supabase (database)

1. New project. Project Settings → Database → Connection string → **Session pooler** (port
   `5432`; migrations need a session, not the `6543` transaction pooler).
2. Change the scheme to `postgresql+asyncpg://…`. That's `DATABASE_URL`. TLS is added
   automatically for non-localhost hosts (`app/db/session.py`), no `?sslmode=` needed.

Upstash (optional): new Redis database, copy the `rediss://` URL as `REDIS_URL`. Without it
idempotency locks and rate limits fall back to in-process, which is fine for one API container.

### 2. Oracle VM

1. Create instance → **Ampere A1 Flex**, image **Canonical Ubuntu 24.04 (aarch64)**, up to
   2 OCPU / 12 GB stays within Always Free. Add your SSH public key. "Out of host capacity"
   means try another availability domain or retry later.
2. **Open 80 and 443 in two places.** Both are required; missing either one looks like a timeout.
   - Console: the instance's VCN → Subnet → **Security List** → Add Ingress Rules: source
     `0.0.0.0/0`, TCP, destination ports `80,443`.
   - On the VM (Oracle's Ubuntu image rejects everything but SSH in iptables). Do this
     **before installing Docker** so the saved rules don't include Docker's chains:
     ```bash
     sudo iptables -I INPUT -p tcp -m multiport --dports 80,443 -m conntrack --ctstate NEW -j ACCEPT
     sudo netfilter-persistent save
     ```
3. Install Docker, then log out and back in:
   ```bash
   curl -fsSL https://get.docker.com | sh
   sudo usermod -aG docker "$USER"
   ```
4. Clone into `~/whipstitch` (the deploy job expects that path):
   ```bash
   git clone https://github.com/<you>/<repo>.git ~/whipstitch
   ```
   Private repo: add a read-only **deploy key** (repo Settings → Deploy keys) and clone via SSH,
   because `deploy.sh` runs `git fetch` on the VM.

### 3. A DNS name for the API

Caddy needs a hostname that resolves to the VM's public IP to get a Let's Encrypt certificate.

- **Own domain on Cloudflare:** `A api → <VM IP>` with the proxy **off** (grey cloud), so
  Caddy terminates TLS and the SSE stream isn't buffered by a proxy.
- **No domain:** a free DuckDNS name (`whipstitch.duckdns.org → <VM IP>`).

### 4. `.env` on the VM

One file, `~/whipstitch/.env` (gitignored, so deploys never touch it). Compose reads it for
its own variables, and the api and worker containers load it too.

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"                           # JWT_SECRET_KEY
python3 -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"  # ENCRYPTION_MASTER_KEY
python3 -c "import secrets; print(secrets.token_urlsafe(24))"                           # TEMPORAL_DB_PASSWORD
```

| Variable | Value | Notes |
|---|---|---|
| `API_DOMAIN` | `api.example.com` | Compose. Caddy site address; no scheme. |
| `ACME_EMAIL` | your email | Compose. Required; certificate expiry notices. |
| `TEMPORAL_DB_PASSWORD` | *(generated)* | Compose. Temporal's own Postgres. |
| `ENVIRONMENT` | `production` | Disables `/v1/auth/demo-login`. |
| `DATABASE_URL` | `postgresql+asyncpg://…pooler.supabase.com:5432/postgres` | Step 1. |
| `REDIS_URL` | `rediss://…upstash.io:6379` | Optional. |
| `CORS_ORIGINS` | `https://whipstitch.pages.dev` | The Pages origin(s), comma-separated. Add a custom frontend domain here too. |
| `JWT_SECRET_KEY` | *(generated)* | Leaks = every session forgeable. |
| `ENCRYPTION_MASTER_KEY` | *(generated)* | Encrypts users' BYOK keys. **Losing it makes stored keys unrecoverable**; keep a copy off the VM. |
| `API_KEY` | *(generated)* | Service-to-service key for the default tenant. Never put it in the frontend. |
| `GEMINI_API_KEY` / `GROQ_API_KEY` | real keys | Generators. A value containing `mock` counts as absent. |
| `SERPER_API_KEY` | real key | Hiring-signal discovery, company signals. |
| `MOCK_APOLLO` | `true` | Keep true unless recording a demo (50 credits/month cap). |
| `TENANT_DEFAULT_ID` | `trifid_media` | |
| `LOG_LEVEL` | `INFO` | |

`TEMPORAL_HOST` and `PORT` are set by the compose file; don't set them.

With `ENVIRONMENT=production` the API **refuses to start** if `API_KEY`, `JWT_SECRET_KEY` or
`ENCRYPTION_MASTER_KEY` is still the value committed to the repo, or a `change-me` placeholder.
The error names the variable, and on a deploy the job rolls back instead of shipping an open API.

### 5. First boot

```bash
cd ~/whipstitch && bash scripts/deploy.sh main
```

The same script the CI job runs. The first run pulls images and builds the ARM image on the VM
(a few minutes), then waits for `/health`. Check from your laptop:
`curl https://api.example.com/health`.

### 6. Cloudflare Pages (frontend)

Workers & Pages → Create → Pages → connect the repo:

| Setting | Value |
|---|---|
| Root directory | `frontend` |
| Build command | `npm run build` |
| Output directory | `dist` |
| Environment variable | `VITE_API_BASE_URL=https://api.example.com` (no trailing slash) |

`VITE_API_BASE_URL` is baked in at build time, so changing it means redeploying Pages.
A refresh on any path returns `index.html` instead of a 404, because Pages does SPA fallback
when the build has no `404.html`. The app has no URL routing yet, so that lands on the default
view. Once a router is added, deep links work with no change here. `frontend/public/_headers` sets long caching on hashed assets and
no-cache on `index.html`. Then make sure `CORS_ORIGINS` on the VM matches the Pages URL.

### 7. GitHub deploy job

On your laptop, create a key used only for deploys, and install it on the VM:

```bash
ssh-keygen -t ed25519 -f whipstitch_deploy -N "" -C github-deploy
ssh-copy-id -i whipstitch_deploy.pub ubuntu@<VM IP>
ssh-keyscan -t ed25519 <VM IP>      # compare with the fingerprint from your first manual login
```

Repo Settings → Environments → **`production`**:

| Kind | Name | Value |
|---|---|---|
| Secret | `DEPLOY_SSH_KEY` | contents of `whipstitch_deploy` (private key) |
| Secret | `DEPLOY_KNOWN_HOSTS` | the `ssh-keyscan` line |
| Secret | `DEPLOY_HOST` | VM public IP |
| Secret | `DEPLOY_USER` | `ubuntu` |
| Variable | `API_PUBLIC_URL` | `https://api.example.com` |

The workflow uses a `workflow_run` trigger, which GitHub reads only from the default branch.
It does nothing until `deploy.yml` is merged to `main`.

---

## Deploys

A push to `main` runs **CI**. If CI passes, **Deploy** runs: SSH to the VM and run
`scripts/deploy.sh <sha>`, then check `https://api…/health` from outside.

`deploy.sh` checks out the commit, rebuilds the image, restarts the stack, and polls `/health`
inside the api container for up to 3 minutes. If the new commit never turns healthy, it
re-releases the previous commit and exits 1, so the job goes red while the old version keeps
serving.

Manual deploy of any ref: Actions → Deploy → Run workflow → `ref`. Or, on the VM:
`bash ~/whipstitch/scripts/deploy.sh <sha|branch|tag>`.

## Rollback

```bash
cd ~/whipstitch && git log --oneline -10       # pick the last good commit
bash scripts/deploy.sh <good-sha>
```

Rollback re-deploys **code only**. `alembic upgrade head` runs forward on every boot and nothing
downgrades the schema, so a migration must keep working with the previous release's code: add
columns and tables first, remove them in a later release.

## Logs and debugging

```bash
cd ~/whipstitch
docker compose -f docker-compose.prod.yml ps
docker compose -f docker-compose.prod.yml logs -f --tail 100 api worker   # structlog JSON
docker compose -f docker-compose.prod.yml logs caddy                      # TLS/ACME, access log
docker compose -f docker-compose.prod.yml restart worker
```

Logs rotate at 10 MB × 3 files per container.

Temporal UI (never published publicly):

```bash
ssh -L 8080:127.0.0.1:8080 ubuntu@<VM IP>     # then open http://localhost:8080
```

- Certificate not issuing: DNS must point at the VM, ports 80/443 must be open in **both** the
  security list and iptables, and the Cloudflare proxy must be off.
- Browser shows a CORS error: `CORS_ORIGINS` doesn't exactly match the Pages origin (scheme,
  no trailing slash). Restart with `docker compose -f docker-compose.prod.yml up -d`.
- Worker restarting in a loop with `worker_refusing_sqlite_fallback`: `DATABASE_URL` is
  unreachable. The worker won't write results to a private SQLite file the API can't see.

---

## Free-tier limits to know

- **Oracle idle reclamation.** Oracle may reclaim an Always Free instance if, over 7 days,
  CPU p95 < 20%, network < 20% **and** memory < 20% (A1 only)
  ([docs](https://docs.oracle.com/en-us/iaas/Content/FreeTier/resourceref.htm)). This stack
  idles at about 470 MB and near-zero CPU, so a VM with no traffic can qualify. Upgrading the
  account to Pay As You Go removes the idle reclamation, and Always Free resources stay free.
  Set a budget alert at $1 if you do.
- **Supabase free** pauses projects that go inactive for a while. Real traffic prevents it;
  otherwise resume the project from the dashboard.
- **Gemini / Groq / Serper** free quotas: Serper allows 2,500 searches a month. Responses carry
  `model_used`: `mock-deterministic-v1` (deal scoring) or `template` (battlecards) means no real
  model answered.

## Alternative: Render (single service, no Temporal)

`render.yaml` still deploys the monolith `Dockerfile` (API plus the built frontend on one
origin). Workflows then run inline instead of on Temporal. A free Render service sleeps after
15 minutes idle, so point an uptime pinger at `/ping` **every 5 minutes**: cron jitter on a
10–15 minute schedule lets it fall asleep, and the pinger then sees Render's wake-up page
instead of the API. The 750 free instance-hours a month are shared across the workspace.

**Before Render redeploys this code:** make sure `JWT_SECRET_KEY` and `ENCRYPTION_MASTER_KEY` are
set in the Render dashboard, or the new production secrets check stops the service from booting.
`render.yaml` now generates `API_KEY` itself.

### Retiring Render

Once the Oracle API answers on HTTPS and the Pages site works end to end:

1. Turn off the cron-job.org pinger. The VM doesn't sleep.
2. Render dashboard → the `whipstitch` service → Settings → **Delete Web Service**.
3. Optional: delete `render.yaml`, `railway.json` and the monolith `Dockerfile` from the repo, if
   you don't want the single-container option anymore. The Oracle path only uses
   `Dockerfile.backend`.

Keep the `ENCRYPTION_MASTER_KEY` value when moving. Users' saved BYOK keys in Supabase can only be
decrypted with the same key.
