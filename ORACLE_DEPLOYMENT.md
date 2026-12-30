# AMRA Public Deployment on Oracle Cloud Always Free (No Domain, sslip.io HTTPS)

A complete, reproducible implementation for hosting AMRA publicly at **$0 recurring cost** with:
- **always-on** Oracle Cloud Always Free VM
- **trusted HTTPS** via `https://<ip-with-dashes>.sslip.io` (no domain purchase)
- **open registration** so anyone can create an account and use it
- **BYOK or shared-demo mode** for LLM keys
- **daily backups**, health checks, and a clean resume-ready link

> Mirrored at [`docx/ORACLE_DEPLOYMENT.md`](./docx/ORACLE_DEPLOYMENT.md).

---

## 1. Architecture

```
Visitor browser
   │ HTTPS (Let's Encrypt via sslip.io)
   ▼
Caddy :80/:443  ── /api/* ──▶ FastAPI backend :8000
   │                              ├── SQLite users/sessions (named volume amra_sessions)
   │                              ├── SQLite query cache (named volume amra_cache)
   │                              ├── BYOK encrypted credentials per user
   │                              └── Redis + ARQ pipeline-worker
   └── everything else ──▶ Next.js frontend :3000
```

| Component | Oracle / deployment choice |
|---|---|
| Compute | Always Free `VM.Standard.A1.Flex` (2 OCPU / 8 GB ideal; 1 OCPU / 6 GB ok) or AMD micro |
| OS | Ubuntu 24.04 |
| Public hostname | `<public-ip-with-dashes>.sslip.io` |
| TLS | Caddy automatic Let's Encrypt certificate (ports 80/443 required) |
| Datastore | Docker named volumes for SQLite; host dirs for `data/raw` and `processed_data` |
| LLM cost | BYOK (owner pays $0) or one free-tier shared fallback key |
| Backups | Daily 02:00 cron using `scripts/amra_backup.py` (online SQLite backup + datasets) |

### Why not free PaaS?
- **Cloudflare Pages/Workers** cannot run the Python/FastAPI + Pandas/LightGBM + Redis + ARQ + persistent SQLite volume backend.
- **Render/Railway/Fly free tiers** sleep, have ephemeral disks, or cannot run the full Compose stack.
- A **single Oracle Always Free VM** runs the existing production Compose overlay unchanged and stays awake.

### No-domain URL notes
- sslip.io maps `<ip-with-dashes>.sslip.io` to the embedded IPv4 address, so Caddy can obtain a publicly trusted certificate with no DNS setup.
- **Reserve the public IP** in Oracle so the address (and your resume link) stays stable across reboots.
- Direct-IP HTTPS (`https://<ip>`) also works with Caddy's internal CA, but browsers show a certificate warning — use only as a fallback.
- Optional later upgrade without buying a domain: point a free DuckDNS subdomain (e.g. `amra-demo.duckdns.org`) at the reserved IP and rerun the env generator with `--site amra-demo.duckdns.org --force`.

---

## 2. Deployment modes

Choose one now; you can switch later by regenerating `.env.production` and restarting (existing users/sessions remain intact as long as `JWT_SECRET_KEY` is preserved).

### A. Shared demo fallback (recommended for a resume link)
- Set **one** free-tier Gemini or Groq key on the server (via `AMRA_SHARED_KEY` env var only).
- Visitors can register, log in, and chat **immediately** without configuring anything.
- Users can still save their own key under **Settings → Personal API Keys (BYOK)**; the per-user key takes precedence.
- Rate limits default to **15 chat requests/minute per user** in this mode to protect the free-tier quota.

### B. Strict BYOK (owner pays nothing for LLM usage)
- Leave server `GEMINI_API_KEY` and `GROQ_API_KEY` blank.
- Visitors must add their own Gemini or Groq key in **Settings** before chatting.
- If no key is configured, chat returns clear Settings guidance (never a silent mock response).

---

## 3. Prerequisites

### 3.1 Oracle Cloud VM
1. Create an **Always Free** instance:
   - **Image:** Ubuntu 24.04
   - **Shape:** `VM.Standard.A1.Flex` (2 OCPU / 8 GB recommended; if Oracle reports *Out of host capacity*, try another availability domain, 1 OCPU / 6 GB, or an Always Free AMD micro shape)
   - **Public IPv4:** assigned
   - **SSH key:** upload your public key
   - **Boot volume:** default (~50 GB)
2. Allow inbound traffic in **Networking → VCN → Security Lists → Default Security List**:
   | Source | Protocol | Port | Purpose |
   |---|---|---|---|
   | `0.0.0.0/0` | TCP | `80` | HTTP→HTTPS redirect + ACME validation |
   | `0.0.0.0/0` | TCP | `443` | HTTPS |
   | your IP `/32` | TCP | `22` | SSH |
3. **Reserve the public IP:** Instance → Attached VNICs → Primary VNIC → IPv4 Addresses → Reserve public IP. Write down the IPv4.
4. Note the SSH username (`ubuntu` on Oracle Ubuntu images) and the path to your private key.

### 3.2 Local machine
- Windows PowerShell with OpenSSH (`ssh`, `scp`) or any terminal.
- The AMRA repository. On the server, clone it to `/opt/amra` (clean path, no spaces):

```bash
sudo mkdir -p /opt/amra && sudo chown "$USER":"$USER" /opt/amra
git clone https://github.com/Sahityasahani1/MCP-.git /opt/amra
cd /opt/amra
```

If the repository is private and the VM cannot clone it, copy the working tree from your PC instead (exclude runtime/secrets):

```powershell
# Run on your PC. Replace key path and IP.
scp -i "$env:USERPROFILE\.ssh\amra_oracle" -r `
  backend mcp_server frontend deploy scripts tests `
  docker-compose.yml docker-compose.prod.yml Dockerfile.backend Dockerfile.frontend `
  .dockerignore .env.production.example .gitignore `
  ubuntu@<PUBLIC_IP>:/opt/amra/
```

> Never copy your local `.env.production`, `data/`, `processed_data/`, `backups/`, or `frontend/node_modules` to the server.

---

## 4. One-command deployment

SSH into the VM:

```bash
ssh -i ~/.ssh/amra_oracle ubuntu@<PUBLIC_IP>
cd /opt/amra
```

### Mode A — shared demo fallback key (recommended)

Do **not** put the key directly in shell history/command line. Export it for the single command:

```bash
read -rsp "Paste Gemini or Groq API key: " AMRA_SHARED_KEY; echo
export AMRA_SHARED_KEY
sudo --preserve-env=AMRA_SHARED_KEY bash deploy/bootstrap_amra_vm.sh \
  --site <PUBLIC_IP> \
  --mode shared \
  --shared-provider gemini
unset AMRA_SHARED_KEY
```

Use `--shared-provider groq` with a Groq key instead if preferred.

### Mode B — strict BYOK

```bash
sudo bash deploy/bootstrap_amra_vm.sh --site <PUBLIC_IP> --mode byok
```

`--site` accepts:
- raw IPv4 → automatically converted to `<ip-with-dashes>.sslip.io`
- an existing `sslip.io` hostname (e.g. `203-0-113-10.sslip.io`)
- `localhost` (local TLS smoke only)
- a real domain (when you later add DNS)

### What the bootstrap script does
1. Installs Docker Engine + Compose plugin (official Ubuntu repo, distro package fallback).
2. Adds a 2 GB swap file on VMs with ≤ 6 GB RAM (prevents Next.js/Python builds from OOMing).
3. Enables UFW rules for SSH, 80/tcp, 443/tcp, 443/udp. *(Oracle Security List must also allow 80/443.)*
4. Generates `.env.production` via `scripts/amra_deploy_env.py`:
   - `AMRA_SITE_ADDRESS=<sslip host>`
   - `APP_BASE_URL`, `BACKEND_BASE_URL`, `CORS_ALLOWED_ORIGINS` = `https://<sslip host>`
   - `NEXT_PUBLIC_API_URL` empty (same-origin `/api/*` through Caddy)
   - `ENVIRONMENT=production`, `AUTH_ENABLED=true`, `ALLOW_DEV_OAUTH=false`, `DEMO_MODE=false`
   - strong random `JWT_SECRET_KEY` (64 hex chars) and `API_AUTH_KEY` (48 hex chars)
   - BYOK keys blank or the single shared fallback key; file mode `600`
5. Builds and starts `docker-compose.yml` + `docker-compose.prod.yml`.
6. Installs `/etc/cron.d/amra-backup` (daily 02:00, keep 7) and logrotate for the backup log.
7. Waits for `http://127.0.0.1:8000/api/health` and `https://<host>/api/health`.
8. Creates an initial verified backup.

Expected final output:

```
[amra-bootstrap] Deployment complete.
  Public URL : https://203-0-113-10.sslip.io
  Mode       : shared (provider: gemini)
  Env file   : /opt/amra/.env.production (chmod 600)
  Backups    : /opt/amra/backups (daily 02:00 cron via /etc/cron.d/amra-backup)
```

> First build typically takes 3–8 minutes depending on VM CPU/RAM.

---

## 5. Post-deploy verification checklist

### From your PC (public internet)

```powershell
$site = "203-0-113-10.sslip.io"
curl.exe -fsS "https://$site/api/health"
curl.exe -fsS "https://$site/api/health/ready"
```

- [ ] Both return HTTP 200 JSON with `"status":"healthy"` (readiness may include dependency checks).
- [ ] Certificate is trusted with no browser warning (Let's Encrypt via sslip.io).
- [ ] Open `https://<host>` → register a fresh email/password account → sign in.
- [ ] Chat: ask a research question; SSE answer streams and cost audit shows provider/model.
- [ ] Dataset/HITL: trigger a dataset cleaning plan → approval prompt appears → approve → cleaned output downloads.
- [ ] Settings: save a personal Gemini/Groq key (BYOK) → indicator shows configured → chat uses it.
- [ ] In shared mode: a brand-new user with no saved key can still chat immediately.
- [ ] In BYOK mode: a brand-new user with no key sees clear **Settings** guidance (no crash/mock).
- [ ] Unauthenticated `/api/chat/stream` or protected API call returns HTTP 401.
- [ ] Public registration works without dev OAuth buttons.

### On the VM

```bash
cd /opt/amra
docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.prod.yml ps
docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.prod.yml logs --tail=80 backend caddy
cat /etc/cron.d/amra-backup
python3 scripts/amra_backup.py list
```

- [ ] `redis`, `backend`, `pipeline-worker`, `frontend`, `caddy` are healthy/running.
- [ ] `caddy` logs show certificate obtained successfully for `<host>`.
- [ ] `backups/` contains a verified `amra_backup_*.zip`.
- [ ] `ss -ltnp | grep -E ':(80|443|8000|3000)\b'` shows `8000`/`3000` bound to `127.0.0.1` only, and `80/443` on Caddy.

### From Oracle Console
- [ ] Security List ingress allows TCP 80 and 443 from `0.0.0.0/0`.
- [ ] Public IPv4 is reserved (does not change on instance stop/start).

---

## 6. Resume-ready link & uptime

### Link format
```
https://<public-ip-with-dashes>.sslip.io
```

### Resume bullet template
> **AMRA — Autonomous ML Research Agent** · [Live Demo](https://<host>) · [GitHub](https://github.com/Sahityasahani1/MCP-.)
> Deployed a production FastAPI + Next.js multi-agent research platform on a cost-free Oracle Cloud VM with Docker Compose, Caddy automatic HTTPS, per-user encrypted BYOK credentials, HITL-gated data pipelines, and daily verified backups.

### Reliability tips
1. **Reserve the public IP** so the link never changes.
2. **External uptime monitor (free):** add a free UptimeRobot/Better Stack HTTP monitor for `https://<host>/api/health` every 5 minutes. This alerts on downtime and keeps the VM active.
3. **Keep Docker restart policy** (`restart: unless-stopped` is already set) so services return after VM reboot.
4. **Image size / memory:** if you later run on a 1 GB/6 GB VM, verify swap is active (`swapon --show`) and keep `MAX_CONCURRENT_PIPELINE_JOBS=2`.
5. **Optional cleaner URL:** use a free DuckDNS subdomain if you want `https://<name>.duckdns.org` on the resume instead of `.sslip.io`.

---

## 7. Operations

### Daily commands
```bash
cd /opt/amra
export COMPOSE="docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.prod.yml"

$COMPOSE ps
$COMPOSE logs -f --tail=100 backend caddy
$COMPOSE restart backend
$COMPOSE up -d --build            # deploy updated code
```

### Backups
```bash
python3 scripts/amra_backup.py backup --keep 7     # manual backup
python3 scripts/amra_backup.py list
python3 scripts/amra_backup.py verify backups/<archive>.zip
python3 scripts/amra_backup.py restore backups/<archive>.zip --yes
```

- Backups include the SQLite user/session DB (`amra_sessions` volume), `processed_data/`, and `data/raw/`.
- Backups **exclude** `.env.production` and secrets. Keep a safe copy of `JWT_SECRET_KEY` and `API_AUTH_KEY` in a password manager:
  - `JWT_SECRET_KEY` is required to decrypt stored BYOK credentials. Losing it forces users to re-enter keys.
  - `API_AUTH_KEY` is the developer/admin bearer key.
- Verify the daily cron log: `tail -n 50 /opt/amra/backups/scheduled_backup.log`.

### Updating the deployment / changing site or mode
The env generator preserves existing `JWT_SECRET_KEY` / `API_AUTH_KEY` and an existing shared key when `--force` is used (unless `--rotate-secrets`):

```bash
# Example: switch BYOK -> shared Gemini, same site
read -rsp "Gemini key: " AMRA_SHARED_KEY; echo
sudo --preserve-env=AMRA_SHARED_KEY bash deploy/bootstrap_amra_vm.sh \
  --site <SAME_SITE> --mode shared --shared-provider gemini
unset AMRA_SHARED_KEY
```

Or regenerate env only:
```bash
python3 scripts/amra_deploy_env.py --site <host> --mode byok --force
$COMPOSE up -d
```

> `--rotate-secrets` invalidates existing login tokens and makes stored BYOK credentials undecryptable. Use only for a fresh deployment or full credential reset.

### Logs & troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Browser shows `NET::ERR_CONNECTION_TIMED_OUT` | Oracle Security List or UFW blocks 80/443 | Open TCP 80/443 in Oracle VCN Security List; verify `sudo ufw status` |
| `https://<host>` TLS error | ACME HTTP challenge failed or sslip DNS mismatch | Confirm `dig +short <host>` returns the VM IP; ensure port 80 reachable from internet; check `docker compose ... logs caddy` |
| Build killed / OOM | Small VM without swap | `swapon --show`; rerun bootstrap without `--skip-swap` or add 2 GB swap |
| `docker compose` permission denied | Ran as non-root without docker group | Use `sudo` or `sudo usermod -aG docker $USER && newgrp docker` |
| `AMRA_SITE_ADDRESS` mismatch / CORS errors | Env URLs do not match browser origin | Regenerate `.env.production` with the exact public host and restart stack |
| Chat says “No Gemini API key configured” | Strict BYOK mode and user has not saved a key | User adds key in Settings, or redeploy in `--mode shared` |
| Chat returns 429 / quota errors | Free-tier LLM rate limit or shared demo abuse | Lower `RATE_LIMIT_CHAT_RPM`, wait for quota reset, or move users to BYOK |
| Public health works but login fails | Frontend proxy / stale build | Rebuild: `$COMPOSE up -d --build`; check `frontend` logs |
| Oracle says “Out of host capacity” | Free ARM capacity unavailable in chosen AD | Try another availability domain/region, 1 OCPU, or AMD micro shape |
| Backups missing | Cron path/spaces or Docker unavailable | Check `/etc/cron.d/amra-backup`, `backups/scheduled_backup.log`, run backup manually |
| `AMRA_SHARED_KEY` not used | Shell didn’t preserve env through `sudo` | Use `sudo --preserve-env=AMRA_SHARED_KEY ...` or interactive prompt |

---

## 8. Security model for a public resume deployment

- **Production auth is mandatory:** `AUTH_ENABLED=true`, `ALLOW_DEV_OAUTH=false`, `DEMO_MODE=false`, explicit CORS origin only, no wildcard CORS.
- **Strong generated secrets:** 64-char hex JWT secret and 48-char hex API key; `.env.production` mode `600`; never committed.
- **BYOK encryption:** per-user credentials are Fernet-encrypted with a key derived from `JWT_SECRET_KEY`, scoped to the authenticated user, and never returned by the API.
- **Shared key safety:** server fallback key is only in server env, never sent to browsers. Per-user rate limiting (`RATE_LIMIT_CHAT_RPM`) limits abuse. For a long-lived high-traffic deployment, prefer BYOK or add stricter gateway rate limiting.
- **TLS edge:** only Caddy publishes 80/443; backend `8000` and frontend `3000` bind to `127.0.0.1`.
- **HITL gating:** all disk-modifying dataset pipelines still require a single-use approval token.
- **SSH:** key-only login by default on Oracle images; restrict port 22 ingress to your IP where possible; keep the VM patched (`sudo apt-get update && sudo apt-get upgrade -y`).

---

## 9. Manual deployment (without the bootstrap script)

If you prefer to run steps by hand:

```bash
# 1. Install Docker + Compose plugin (Ubuntu)
sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg python3 ufw
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo tee /etc/apt/keyrings/docker.asc >/dev/null
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo ${UBUNTU_CODENAME:-$VERSION_CODENAME}) stable" | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

# 2. Firewall
sudo ufw allow OpenSSH && sudo ufw allow 80/tcp && sudo ufw allow 443/tcp && sudo ufw allow 443/udp && sudo ufw --force enable

# 3. Environment
cd /opt/amra
python3 scripts/amra_deploy_env.py --site <PUBLIC_IP> --mode shared --shared-provider gemini
# (provide AMRA_SHARED_KEY in env, or use --mode byok with no key)

# 4. Start production overlay
docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.prod.yml up -d --build

# 5. Backup cron
(crontab -l 2>/dev/null; echo "0 2 * * * cd /opt/amra && /usr/bin/python3 scripts/amra_backup.py backup --keep 7 >> /opt/amra/backups/scheduled_backup.log 2>&1") | crontab -
```

---

## 10. Implementation file map

| File | Purpose |
|---|---|
| `scripts/amra_deploy_env.py` | Validated `.env.production` generator for IP/sslip.io/host; BYOK or shared key; secret preservation |
| `deploy/bootstrap_amra_vm.sh` | One-command Ubuntu VM bootstrap (Docker, swap, firewall, env, Compose deploy, cron, health checks) |
| `deploy/Caddyfile` | Caddy TLS edge; automatic HTTPS for sslip.io/domains, internal CA for localhost/IP |
| `docker-compose.prod.yml` | Production overlay: Caddy on 80/443, loopback-only backend/frontend |
| `scripts/amra_backup.py` | Online SQLite backup + datasets archive; verify/restore/prune |
| `scripts/amra_backup_cron.example` | Generic Linux cron reference |
| `tests/test_deploy_env_generator.py` | Offline tests for hostname normalization, BYOK/shared modes, secret preservation, overwrite safety |
| `.env.production.example` | Tracked template with BYOK/no-domain guidance |
