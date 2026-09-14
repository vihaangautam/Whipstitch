# How Whipstitch Is Hosted — Explained From Zero

This is the learning companion to `DEPLOYMENT.md`. `DEPLOYMENT.md` tells you *what to click and
type*. This file tells you *what each piece is, why it exists, and what happens to a request*
from the moment someone opens the site until the answer comes back.

Read it top to bottom once. The diagrams render on GitHub and in VS Code (with a Mermaid
extension).

---

## 0. The short answer

**Whipstitch has two halves:**

| Half | What it is | Where it will live |
|---|---|---|
| **Frontend** | The React app: HTML, CSS, JS files that run *in the user's browser* | **Cloudflare Pages** |
| **Backend** | The FastAPI server, Temporal worker, workflows: Python that runs *on a server* | **Oracle Cloud VM** (a rented Linux computer) |
| **App database** | Users, tenants, deals, scores | **Supabase** (managed Postgres) |
| **Cache/locks** (optional) | Idempotency locks, rate limits | **Upstash** (managed Redis) |
| **AI** | Text generation | **Gemini / Groq** APIs over the internet |

**Hosting, stripped down, is three jobs:**

1. **Rent computers** that are always on and reachable (Oracle VM, Cloudflare's servers, Supabase's servers).
2. **Give them names** so browsers can find them (DNS: `api.example.com → 140.238.x.x`).
3. **Get your code onto them** and keep it running (Docker + the deploy script + GitHub Actions).

Everything else (Caddy, HTTPS, CORS, firewalls) is making those three jobs **secure and reliable**.

### Have we removed Render?

**No.** Nothing was deleted. Right now the repo supports **two ways to host**:

- **Option A — Render (what you had).** Still works. `render.yaml` + `Dockerfile` are untouched
  (except `render.yaml` now auto-generates `API_KEY`). If Render is live today, it stays live.
- **Option B — Cloudflare Pages + Oracle (what we just built).** Code is ready and tested
  locally, but **not live yet**: you still have to create the Oracle VM, Pages project and
  GitHub secrets (steps in `DEPLOYMENT.md`).

Once Option B is live and you're happy, you can delete the Render service in Render's dashboard
(and optionally `render.yaml`, `railway.json`, `Dockerfile` from the repo). Until then, Render is
your safety net.

---

## 1. The two architectures side by side

### Option A — Render monolith (old, still works)

One container does everything. FastAPI serves both the API *and* the built React files.

```mermaid
flowchart LR
    U["User's browser"] -->|"HTTPS"| R

    subgraph Render["Render (one container, free tier)"]
        R["FastAPI<br/>serves React files + API<br/>runs workflows inline"]
    end

    R -->|"SQL"| S[("Supabase Postgres")]
    R -.->|"optional"| UP[("Upstash Redis")]
    R -->|"HTTPS"| AI["Gemini / Groq"]
    C["cron-job.org"] -->|"/ping every 5 min<br/>(keeps it awake)"| R
```

**Limits:** sleeps after 15 min idle (so you need the pinger), no Temporal (workflows run
*inside* the web request, so a crash mid-analysis loses the work), cold starts of ~50 s.

### Option B — Cloudflare Pages + Oracle VM (new)

The frontend and backend are hosted separately, each on the tool best at it.

```mermaid
flowchart TB
    U["User's browser"]

    subgraph CF["Cloudflare Pages (global CDN)"]
        FE["Static React build<br/>index.html, assets/*.js, *.css"]
    end

    subgraph VM["Oracle Cloud ARM VM (Ubuntu + Docker)"]
        direction TB
        CAD["Caddy<br/>ports 80 / 443<br/>HTTPS + reverse proxy"]
        API["api container<br/>FastAPI :8000"]
        WRK["worker container<br/>Temporal worker"]
        TMP["temporal container<br/>workflow engine :7233"]
        TDB[("temporal-postgres<br/>workflow history")]
        TUI["temporal-ui<br/>127.0.0.1:8080 only"]
        VOL[("reports volume<br/>generated PDFs")]

        CAD -->|"http://api:8000"| API
        API -->|"start workflow"| TMP
        WRK <-->|"poll for tasks"| TMP
        TMP --> TDB
        TUI --> TMP
        WRK -->|"write PDF"| VOL
        API -->|"read PDF"| VOL
    end

    U -->|"1. load the app<br/>https://whipstitch.pages.dev"| FE
    U -->|"2. API calls<br/>https://api.example.com"| CAD

    API -->|"SQL over TLS"| SB[("Supabase Postgres<br/>users, deals, scores")]
    WRK -->|"SQL over TLS"| SB
    API -.->|"optional"| UP[("Upstash Redis")]
    WRK -->|"HTTPS"| AI["Gemini / Groq"]
    API -->|"HTTPS"| AI

    GH["GitHub Actions"] -->|"SSH: run deploy.sh"| VM
    YOU["You, on your laptop"] -.->|"SSH tunnel for Temporal UI"| TUI
```

**Key idea:** the browser talks to **two different addresses**. First it downloads the app from
Cloudflare, then the app's JavaScript calls your API on Oracle.

---

## 2. What happens when someone uses the site

### 2.1 Opening the site

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser
    participant DNS as DNS resolver
    participant CF as Cloudflare Pages

    B->>DNS: Where is whipstitch.pages.dev?
    DNS-->>B: Cloudflare IP (nearest data center)
    B->>CF: TLS handshake (Cloudflare's certificate)
    B->>CF: GET /
    CF-->>B: index.html (Cache-Control: no-cache)
    B->>CF: GET /assets/index-a1b2c3.js
    CF-->>B: JS bundle (cached 1 year, filename changes each build)
    Note over B: React boots and shows the default view,<br/>then calls the API
```

**Refreshing on some other path** (say `/anything`) still loads the app instead of a 404:
Pages serves `index.html` for unknown paths when the build has no `404.html` (SPA fallback).
Today the app switches views with React state, not URLs (no router yet), so every path lands
on the default view. When URL routing is added, deep links will work with no hosting change.

**Why the odd caching rules (`frontend/public/_headers`)?** Vite puts a hash in every asset
filename (`index-a1b2c3.js`). A new build means a new filename, so old files can be cached
forever safely. `index.html` must *never* be cached, since it's the file that points at the
newest asset names.

**Why no server here?** The frontend is just files. There's no Python and no database. Cloudflare copies
them to hundreds of data centers, so they load fast worldwide, for free.

### 2.2 Calling the API (e.g. loading deals)

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser (React)
    participant C as Caddy (VM :443)
    participant A as api container (:8000)
    participant S as Supabase Postgres

    Note over B: Code in src/api.js<br/>fetch(API_BASE_URL + "/v1/deals")<br/>header Authorization: Bearer JWT
    B->>C: OPTIONS /v1/deals (CORS preflight)
    C->>A: forward
    A-->>B: Allowed: origin is in CORS_ORIGINS
    B->>C: GET /v1/deals + Bearer token
    Note over C: Decrypts HTTPS,<br/>adds security headers
    C->>A: GET /v1/deals (plain HTTP, private Docker network)
    Note over A: Decode JWT → user → tenant<br/>(tenant comes from the token,<br/>never from the request)
    A->>S: SELECT deals WHERE tenant_id = ...
    S-->>A: rows
    A-->>C: JSON
    C-->>B: JSON, gzip-compressed, over HTTPS
```

### 2.3 Running a deal analysis (the Temporal path)

This is the part that makes the backend "real". The API does **not** do the slow AI work itself.

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser
    participant A as api
    participant T as temporal
    participant W as worker
    participant AI as Gemini / Groq
    participant S as Supabase
    participant V as reports volume

    B->>A: POST /v1/deals/{id}/diagnose
    A->>T: start DealDiagnosticWorkflow
    T-->>A: accepted (history saved in temporal-postgres)
    A-->>B: 202 "scheduled" (returns in milliseconds)

    loop worker polls the task queue
        W->>T: any work for me?
    end
    T->>W: run activity: extract MEDDPICC scores
    W->>AI: prompt + transcript
    AI-->>W: structured scores
    W->>S: save diagnostic
    W->>T: activity done ✓ (recorded)
    T->>W: run activity: render PDF
    W->>V: write medpicc_report.pdf
    W->>T: activity done ✓

    B->>A: GET /v1/deals (page loads the deal again)
    A->>S: read latest diagnostic
    A-->>B: scores
    B->>A: GET /v1/deals/{id}/medpicc/pdf
    A->>V: read file
    A-->>B: PDF blob → browser saves it
```

**Why bother with Temporal?** Suppose the worker crashes after step 12 (scores saved) but before the
PDF. Temporal remembers step 12 finished. When the worker restarts, it **resumes at the PDF
step**. It doesn't re-run the AI call or lose the work. If Gemini times out, Temporal retries
with backoff. This is "durable execution", and it's the core backend-engineering story of this
project.

**What if Temporal is down?** `get_temporal_client()` (`app/core/temporal_client.py`) gives up
after 0.5 s and the API runs the same activity functions **inline**, inside the request. That's
exactly how Render (Option A) works: slower and not crash-safe, but it still works.

### 2.4 The live committee stream (SSE)

The committee finder sends results **as they are found**, not all at the end.

```mermaid
sequenceDiagram
    participant B as Browser
    participant C as Caddy
    participant A as api
    B->>C: GET /v1/deals/{id}/committee/stream (Bearer token)
    C->>A: forward
    A-->>C: event: status ... (connection stays open)
    C-->>B: flushed immediately (flush_interval -1)
    A-->>C: event: member_found ...
    C-->>B: flushed immediately
    A-->>C: event: discovery_complete
    C-->>B: flushed, connection closes
```

Two details that bite people in real hosting, both handled:

- **Proxies buffer by default.** A proxy that waits to collect a full response would show
  nothing for 2 seconds and then everything at once. Caddy's `flush_interval -1` passes each
  event through the instant it arrives, and compression is turned off for that path (gzip
  also buffers).
- **`EventSource` (the browser's built-in SSE client) can't send an `Authorization` header.**
  So `src/api.js` uses `fetch()` and parses the stream manually.

---

## 3. Each piece, explained

### 3.1 DNS — the internet's phone book

Computers find each other by IP address (`140.238.12.34`). Humans use names. **DNS** maps
names to IPs.

```mermaid
flowchart LR
    B["Browser wants<br/>api.example.com"] --> R["DNS resolver<br/>(your ISP / 1.1.1.1)"]
    R --> N["Your domain's DNS host<br/>(Cloudflare DNS or DuckDNS)"]
    N -->|"A record:<br/>api → 140.238.12.34"| R
    R --> B
    B -->|"connect to 140.238.12.34:443"| VM["Oracle VM"]
```

- An **A record** points a name at an IPv4 address. You create one: `api → your VM's IP`.
- `whipstitch.pages.dev` needs nothing from you. Cloudflare owns `pages.dev` and sets it up.
- **Why the API needs a name, not just an IP:** HTTPS certificates are issued for *names*.
  No name, no certificate, no HTTPS.

### 3.2 Cloudflare — it's actually several products

People say "Cloudflare" and mean different things. You might touch three of them:

| Product | What it does | Used here? |
|---|---|---|
| **Pages** | Hosts static sites. Connects to GitHub, runs `npm run build` on every push, serves `dist/` from its global network | **Yes**, the frontend |
| **DNS** | Hosts your domain's DNS records | Only if you own a domain and move it to Cloudflare |
| **Proxy (orange cloud)** | Sits *in front of* your server: hides its IP, caches, blocks attacks | **No** for `api.` (grey cloud). Caddy does TLS itself and SSE must not be buffered |
| **Workers** | Runs small JavaScript functions at the edge | No. Can't run Python, Temporal or long jobs, which is why the backend needs a real VM |

**The build variable, `VITE_API_BASE_URL`.** Vite replaces
`import.meta.env.VITE_API_BASE_URL` with the literal string *at build time*. The built JS file
literally contains `"https://api.example.com"`. That's why changing it requires a rebuild.
It's also why **secrets must never go in `VITE_*` variables**: anyone can read the JS file.
That's the reason the shared API key was removed from the frontend.

### 3.3 The Oracle VM — a rented computer you're responsible for

Oracle gives you a real Linux machine (ARM CPU, 2 cores / 12 GB RAM on Always Free) with a
public IP. Unlike Render, **nobody manages it for you**. You're the sysadmin: updates,
firewall, disk space, restarts.

**The two firewalls (the #1 thing that confuses people on Oracle):**

```mermaid
flowchart LR
    I["Internet<br/>request to :443"] --> SL{"VCN Security List<br/>(Oracle's cloud firewall,<br/>set in the web console)"}
    SL -->|"port not allowed"| X1["dropped<br/>(looks like a timeout)"]
    SL -->|"allowed"| IP{"iptables<br/>(Linux firewall<br/>inside the VM)"}
    IP -->|"REJECT rule"| X2["refused"]
    IP -->|"ACCEPT 80,443"| D["Docker → Caddy"]
```

A packet has to pass **both**. Oracle's Ubuntu image ships with iptables rejecting everything
except SSH, which is why `DEPLOYMENT.md` opens ports in both places.

**Why ARM?** It's what Oracle gives away free (Ampere A1). Your laptop is x86, so the image
must be built **for ARM**. Docker handles that when the deploy script builds *on the VM
itself*. We tested an emulated ARM build locally and it imports cleanly.

### 3.4 Docker — shipping the exact same environment everywhere

**The problem Docker solves:** "works on my machine". Your laptop has Python 3.12 on Windows.
The VM has Ubuntu on ARM. Different OS, different libraries, different paths.

**Docker packages your app *plus its whole environment* (OS files, Python, pip packages) into an
image.** That image runs identically everywhere Docker runs.

| Term | Meaning | In this repo |
|---|---|---|
| **Dockerfile** | Recipe for building an image | `Dockerfile.backend` |
| **Image** | The built, read-only package (like a class / an `.exe` installer) | `whipstitch-backend:latest` |
| **Container** | A running instance of an image (like an object / a running process) | `api`, `worker` both run the *same* image |
| **Volume** | Storage that survives container restarts/rebuilds | `reports`, `temporal_db`, `caddy_data` |
| **Network** | Private network between containers; they find each other by service name | `api` reaches `http://temporal:7233` |
| **Port publish** | Opening a container port on the VM's real network interface | Only Caddy: `80`, `443` |
| **Compose** | A YAML file describing many containers together | `docker-compose.prod.yml` |

**How `Dockerfile.backend` builds, layer by layer:**

```mermaid
flowchart TB
    L1["FROM python:3.11-slim<br/>(Debian + Python, ARM or x86)"] --> L2
    L2["apt-get install curl, build tools"] --> L3
    L3["COPY requirements.txt<br/>RUN pip install"] --> L4
    L4["COPY app/ alembic.ini entrypoint"] --> L5
    L5["create non-root user 'whipstitch'<br/>USER whipstitch"] --> IMG["Image: whipstitch-backend"]
    IMG --> C1["container: api<br/>CMD docker-entrypoint.sh<br/>→ alembic upgrade head → uvicorn"]
    IMG --> C2["container: worker<br/>command: python -m app.worker"]
```

Layers are cached. Requirements are copied *before* app code, so a code-only change skips the
slow `pip install` and rebuilds in seconds. The deploy harness showed this: `CACHED` on
pip, rebuild in ~26 s.

**Why a non-root user?** If someone exploits the app, they get a powerless user inside the
container, not root.

**Why only Caddy publishes ports (important security lesson):** Docker writes its *own* iptables
rules for published ports, and those **bypass** Ubuntu's `ufw` firewall. So "I blocked 5432 in
ufw" doesn't protect a published Postgres. The only safe internal service is one that is
**never published**. In our compose file, `api`, `temporal`, `temporal-postgres` and `worker`
have no `ports:`, so they're reachable only on the private Docker network.

```mermaid
flowchart LR
    NET["Internet"] -->|":80 :443 ✅"| CAD["caddy"]
    NET -.->|":8000 ❌ not published"| API["api"]
    NET -.->|":7233 ❌"| TMP["temporal"]
    NET -.->|":5432 ❌"| TDB["temporal-postgres"]
    LOOP["127.0.0.1 on the VM only"] -->|":8080"| UI["temporal-ui"]
    CAD --> API
    API --> TMP --> TDB
```

### 3.5 Caddy — the front door

Caddy is a **reverse proxy** and web server. It's the only thing the internet talks to.

**"Reverse proxy"** means clients connect to Caddy, and Caddy connects to your app on their behalf.
(A *forward* proxy is the opposite: a proxy *you* use to reach the internet.)

**What Caddy does for you:**

| Job | Without Caddy you'd have to... | Our `Caddyfile` line |
|---|---|---|
| **HTTPS certificates**, obtained and renewed automatically from Let's Encrypt | Run certbot, cron renewals, reload servers, handle expiry | `{$API_DOMAIN} { ... }` (just naming the site is enough) |
| **HTTP → HTTPS redirect** | Write redirect rules | automatic |
| **TLS termination**: decrypts HTTPS so uvicorn only speaks plain HTTP internally | Configure SSL inside uvicorn | automatic |
| **Hide internal ports**: api stays unpublished | Expose uvicorn directly to the internet | `reverse_proxy api:8000` |
| **Stream SSE instantly** | Debug buffering | `flush_interval -1` |
| **Compression** | Add middleware in Python | `encode zstd gzip` (not on the stream path) |
| **Security headers** | Add them in FastAPI | `Strict-Transport-Security`, `nosniff`... |
| **Hide `/metrics`** | Add auth to the metrics route | `respond @metrics 404` |
| **JSON access logs** | Log middleware | `log { format json }` |

**How Caddy gets a certificate (ACME HTTP-01 challenge):**

```mermaid
sequenceDiagram
    autonumber
    participant C as Caddy on your VM
    participant LE as Let's Encrypt
    participant DNS as DNS

    Note over C: First boot. API_DOMAIN=api.example.com
    C->>LE: I want a certificate for api.example.com
    LE-->>C: Prove you control it: serve token XYZ at<br/>http://api.example.com/.well-known/acme-challenge/...
    LE->>DNS: where is api.example.com?
    DNS-->>LE: 140.238.12.34
    LE->>C: GET :80/.well-known/acme-challenge/... 
    C-->>LE: token XYZ
    LE-->>C: ✅ certificate (valid 90 days)
    Note over C: Stored in caddy_data volume.<br/>Renewed automatically ~30 days before expiry.
```

That's why **port 80 must be open** (the challenge uses plain HTTP), **DNS must already point at
the VM**, and **`caddy_data` is a volume**. Without the volume, every rebuild would request new
certificates and hit Let's Encrypt rate limits.

### 3.6 FastAPI — the `api` container

Your Python app. On boot, `docker-entrypoint.sh` runs:

1. `alembic upgrade head` applies any new database migrations to Supabase.
2. `uvicorn app.main:app` serves HTTP on port 8000 inside the container.

Endpoints to know:

- `/ping` returns `ok`, nothing else. Used by Docker's own container healthcheck and by uptime pingers.
- `/health` checks Postgres (required), Redis and Temporal (optional). `healthy`, `degraded`
  (200) or `unhealthy` (503). `deploy.sh` and GitHub Actions use this to decide success or rollback.
- `/docs` is the auto-generated API documentation.

### 3.7 Temporal + worker — durable workflows

| Container | Role | Analogy |
|---|---|---|
| `temporal` | The workflow **engine**. Stores what step every workflow is on, schedules tasks, handles retries and timers. Doesn't run your code. | A project manager with a perfect notebook |
| `worker` | Runs **your** workflow and activity code (`app/workflows`, `app/activities`). Pulls tasks from a queue. | The employee who does the work and reports back |
| `temporal-postgres` | Where Temporal keeps its notebook (workflow history) | The notebook |
| `temporal-ui` | Web dashboard to inspect workflows | Looking over the manager's shoulder |

Temporal UI isn't public, because it has no login. You reach it with an **SSH tunnel**:

```mermaid
flowchart LR
    L["Your laptop<br/>browser → localhost:8080"] -->|"encrypted SSH connection<br/>ssh -L 8080:127.0.0.1:8080 ubuntu@VM"| S["VM sshd"]
    S -->|"127.0.0.1:8080"| UI["temporal-ui container"]
```

`ssh -L local:remote` means "anything I send to my laptop's port 8080, carry it through SSH
and deliver it to port 8080 *on the VM's loopback*". Nothing is exposed to the internet.

### 3.8 Why two Postgres databases?

| Database | Holds | Lives where | If lost |
|---|---|---|---|
| **Supabase** | **Your product data**: users, tenants, deals, scores, BYOK keys | Managed, off the VM | Catastrophic. That's why it's *not* on the VM. |
| **temporal-postgres** | Temporal's workflow history | Docker volume on the VM | Annoying: in-flight workflows are forgotten, no customer data lost |

This split is a deliberate design choice. **The VM is disposable.** If Oracle reclaims it or
you break it, you create a new VM, run `deploy.sh`, point DNS at it, and every account and deal
is still there.

The **worker guard** added earlier protects this. If the worker can't reach Supabase, it
**refuses to start** instead of quietly writing results into a private SQLite file that the API
can never see.

### 3.9 Supabase and Upstash

- **Supabase** is Postgres that someone else runs: backups, patches, a dashboard. You get a
  connection string (`DATABASE_URL`). We use the **session pooler** (port 5432), because Alembic
  migrations need a real session.
- **Upstash** is Redis over the internet. Used for idempotency locks ("don't process this
  webhook twice") and rate limits. Optional here: with only **one** api container, in-process
  locks give the same guarantee. It becomes mandatory the day you run two api containers.

---

## 4. CORS — why it's needed now and wasn't on Render

A browser only lets JavaScript read responses from a **different origin** if that server
explicitly allows it. That rule is **CORS**. An origin is scheme + host + port.

- **Render (Option A):** page from `https://whipstitch.onrender.com`, API at the same origin. No CORS.
- **Option B:** page from `https://whipstitch.pages.dev`, API at `https://api.example.com`.
  Different origins, so CORS is required.

```mermaid
sequenceDiagram
    participant B as Browser on whipstitch.pages.dev
    participant A as api.example.com
    B->>A: OPTIONS /v1/deals<br/>Origin: https://whipstitch.pages.dev
    alt origin is in CORS_ORIGINS
        A-->>B: Access-Control-Allow-Origin: https://whipstitch.pages.dev
        B->>A: real GET request
        A-->>B: data (browser lets JS read it)
    else not listed
        A-->>B: 400, no allow header
        Note over B: Browser blocks it:<br/>"CORS error" in the console
    end
```

CORS is enforced **by the browser**, to protect users. It isn't authentication: `curl` ignores it.
Real protection is the JWT check in `app/api/deps.py`.

---

## 5. Deploying code: from `git push` to live

```mermaid
flowchart TB
    P["git push to main"] --> CI["GitHub Actions: CI<br/>unit tests (SQLite + real Postgres)<br/>migrations apply<br/>frontend builds"]
    P --> PG["Cloudflare Pages<br/>npm run build → publish dist/<br/>(frontend is live in ~1 min)"]
    CI -->|"failed"| STOP["Stop. Nothing deployed."]
    CI -->|"passed"| DEP["GitHub Actions: Deploy<br/>(environment: production)"]
    DEP --> SSH["SSH into VM with deploy key<br/>(host key pinned in known_hosts)"]
    SSH --> SCR["scripts/deploy.sh SHA"]

    subgraph ON_VM["On the VM"]
        SCR --> F["git fetch + remember current commit"]
        F --> CO["git checkout new commit"]
        CO --> B["docker compose build api"]
        B --> UP["docker compose up -d<br/>(recreate changed containers)"]
        UP --> H{"/health OK<br/>within 3 min?"}
        H -->|"yes"| OK["✅ prune old images, exit 0"]
        H -->|"no"| LOG["print api + worker logs"]
        LOG --> RB["checkout PREVIOUS commit<br/>rebuild + restart"]
        RB --> FAIL["❌ exit 1 (old version serving)"]
    end

    OK --> EXT["curl https://api.../health from outside"]
    FAIL --> RED["Job goes red → you get notified"]
```

**Things worth understanding here:**

- **Frontend and backend deploy independently.** Pages rebuilds on every push by itself. The
  backend only deploys after CI passes.
- **SSH key auth.** GitHub holds a private key. The VM's `~/.ssh/authorized_keys` holds the
  matching public key. **`known_hosts` pinning** is the reverse check: GitHub verifies it's talking
  to *your* VM and not an impostor before handing it anything.
- **Why build on the VM?** No container registry to set up, and the image is automatically ARM.
  The trade-off is a slow first build on the small VM. (Upgrade path: build in CI and push to a registry.)
- **Rollback is code-only.** Migrations aren't reversed, so schema changes must work with both
  the old and new code (add first, remove later).
- **Tested for real:** redeploy (exit 0), good release (exit 0), a release that crashes on import
  (exit 1, automatically rolled back, old version kept serving).

---

## 6. Security layers, outside to inside

```mermaid
flowchart TB
    A["1. Oracle Security List: only 22, 80, 443 open"] --> B
    B["2. iptables on the VM: only 22, 80, 443 accepted"] --> C
    C["3. Docker: only Caddy publishes ports"] --> D
    D["4. Caddy: HTTPS only, HSTS, /metrics hidden"] --> E
    E["5. CORS: only your Pages origin can call from a browser"] --> F
    F["6. FastAPI auth: JWT required; tenant comes from the token, never from input"] --> G
    G["7. Secrets in .env on the VM (gitignored), never in the frontend bundle;<br/>production refuses to boot on repo-default secrets"] --> H
    H["8. Containers run as a non-root user"]
```

| Secret | Lives in | Why there |
|---|---|---|
| `JWT_SECRET_KEY`, `ENCRYPTION_MASTER_KEY`, `API_KEY`, AI keys, `DATABASE_URL` | `~/whipstitch/.env` on the VM | Server-only. Never in git, never in the browser |
| `VITE_API_BASE_URL` | Cloudflare Pages settings | **Not a secret**: it's a public URL baked into the JS |
| `DEPLOY_SSH_KEY`, `DEPLOY_KNOWN_HOSTS`, `DEPLOY_HOST`, `DEPLOY_USER` | GitHub → Environments → production | Only the deploy job can read them |

---

## 7. Who does what

| Task | Who | How often |
|---|---|---|
| Create Oracle VM, open ports, install Docker | **You** | Once |
| Create Supabase project, copy `DATABASE_URL` | **You** | Once |
| DNS record `api → VM IP` | **You** | Once (again if the IP changes) |
| Write `.env` on the VM | **You** | Once, plus when adding a secret |
| Connect Pages to GitHub, set `VITE_API_BASE_URL` | **You** | Once |
| Add GitHub secrets | **You** | Once |
| Get and renew HTTPS certificates | Caddy | Automatic |
| Build and publish the frontend | Cloudflare Pages | Every push |
| Test, build, restart, health-check, roll back the backend | GitHub Actions + `deploy.sh` | Every push to main |
| Restart crashed containers | Docker (`restart: unless-stopped`) | Automatic |
| Retry failed AI calls, resume interrupted workflows | Temporal | Automatic |
| Rotate logs (10 MB × 3) | Docker | Automatic |
| Ubuntu security updates | **You** (`sudo apt upgrade`) or enable unattended-upgrades | Monthly-ish |
| Watch for failed deploys / Oracle idle warnings | **You** | When notified |

---

## 8. What breaks when something dies

| If this fails... | What users see | What recovers it |
|---|---|---|
| **worker** crashes mid-analysis | Analysis takes longer | Docker restarts it, Temporal resumes from the last completed step |
| **temporal** is down | Analyses still work, just not crash-safe | API falls back to inline execution after 0.5 s |
| **api** crashes | API errors for a few seconds | Docker restarts it |
| **Bad deploy** | Nothing (old version keeps serving) | `deploy.sh` auto-rollback |
| **Upstash Redis** down | Nothing | In-process locks (single api container) |
| **Supabase** down | Errors: can't log in or load data | Supabase side. `/health` shows `unhealthy` |
| **Gemini** down | Slower generation | Groq, then OpenAI if a key is set. After that, deal scoring returns a fixed mock scorecard (`model_used: mock-deterministic-v1`) and battlecards a template |
| **Caddy** down | API unreachable (frontend still loads) | Docker restarts it |
| **Whole VM** gone (reclaimed/broken) | API unreachable | New VM + `deploy.sh`; data is safe in Supabase |
| **Cloudflare Pages** down | Site doesn't load | Cloudflare's side (rare) |

---

## 9. Glossary

| Term | Plain meaning |
|---|---|
| **Static site** | Just files (HTML/JS/CSS). No server code runs per request. |
| **SPA** (single-page app) | One `index.html`; JavaScript swaps pages without reloading. |
| **CDN** | Copies of your files in data centers worldwide, served from the nearest one. |
| **VM** | A virtual computer carved out of a big physical server. |
| **IP address / port** | IP = which computer. Port = which program on it (443 = HTTPS, 22 = SSH). |
| **DNS / A record** | Name → IP lookup / a record mapping a name to an IPv4 address. |
| **TLS / HTTPS / certificate** | Encryption for HTTP / HTTP over TLS / signed proof that a server owns a name. |
| **Let's Encrypt / ACME** | Free certificate authority / the protocol for proving domain ownership automatically. |
| **Reverse proxy** | Front server that receives requests and forwards them to your app. |
| **TLS termination** | Decrypting HTTPS at the proxy so internal traffic is plain HTTP. |
| **Container / image / volume** | Running process / its packaged template / its persistent storage. |
| **Compose** | Tool + YAML to run several containers as one app. |
| **Healthcheck** | Automated "are you alive?" request. |
| **CORS / preflight** | Browser rule for cross-origin requests / the `OPTIONS` check before the real one. |
| **JWT** | Signed token proving who you are. The server verifies the signature with `JWT_SECRET_KEY`. |
| **Migration (Alembic)** | Versioned script that changes the database schema. |
| **Durable execution** | Workflow progress saved after each step, so crashes resume instead of restarting. |
| **SSE** | Server-Sent Events: the server keeps an HTTP response open and pushes events down it. |
| **SSH / SSH tunnel** | Encrypted remote shell / carrying a port through that encrypted connection. |
| **CI / CD** | Continuous Integration (test every push) / Continuous Deployment (ship passing pushes). |
| **Idle reclamation** | Oracle taking back Always Free VMs that stay near-idle for 7 days. |

---

## 10. Learn by poking at it (safe exercises)

Run these to *see* each concept instead of just reading about it.

**DNS and HTTPS, from your laptop:**

```bash
nslookup whipstitch.pages.dev          # DNS: name → Cloudflare IPs
curl -sI https://whipstitch.pages.dev  # response headers from Pages (look for cache-control)
curl -v https://api.example.com/ping 2>&1 | grep -E "subject|issuer|expire"   # the Let's Encrypt cert Caddy got
```

**CORS, from your laptop:**

```bash
curl -si -X OPTIONS https://api.example.com/v1/deals \
  -H "Origin: https://whipstitch.pages.dev" -H "Access-Control-Request-Method: GET" | grep -i access-control
curl -si -X OPTIONS https://api.example.com/v1/deals \
  -H "Origin: https://evil.example" -H "Access-Control-Request-Method: GET" | head -1   # expect 400
```

**Docker, on the VM (or locally with the prod compose file):**

```bash
cd ~/whipstitch
docker compose -f docker-compose.prod.yml ps               # containers, health, published ports
docker compose -f docker-compose.prod.yml exec api sh      # step INSIDE the api container
    whoami                                                  # → whipstitch (not root)
    getent hosts temporal                                   # Docker's DNS: service name → private IP
    exit
docker image ls whipstitch-backend                         # the image both api and worker run
docker volume ls                                           # the persistent storage
docker stats --no-stream                                   # memory/CPU per container
```

**Prove internal ports aren't public, from your laptop:**

```bash
curl -m 5 http://<VM IP>:8000/ping    # should time out / refuse: api isn't published
curl -m 5 http://<VM IP>:8080         # refused: Temporal UI is loopback-only
curl -sI http://api.example.com/ping  # 308 redirect to https: Caddy's automatic redirect
```

**Watch durable execution happen:**

1. `ssh -L 8080:127.0.0.1:8080 ubuntu@<VM IP>` and open `http://localhost:8080`.
2. Run a deal analysis from the UI.
3. Click the workflow in Temporal UI and watch each activity get recorded.
4. Try it again and run `docker compose -f docker-compose.prod.yml restart worker` mid-run. The
   workflow continues after the worker returns.

**Watch a rollback:**
Look at a failed Deploy run in the GitHub Actions tab. The log shows the crash traceback, then
`rolling back to <sha>`.
