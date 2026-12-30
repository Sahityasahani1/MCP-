#!/usr/bin/env bash
# AMRA production bootstrap for an Ubuntu 22.04/24.04 VM (Oracle Cloud Always Free friendly).
#
# Run from the repository root as root:
#   sudo bash deploy/bootstrap_amra_vm.sh --site 203.0.113.10 --mode byok
#   sudo AMRA_SHARED_KEY='AIza...' bash deploy/bootstrap_amra_vm.sh \
#        --site 203.0.113.10 --mode shared --shared-provider gemini
#
# What it does:
#   1. Installs Docker Engine + Compose plugin (official Ubuntu repo, apt fallback)
#   2. Adds swap on low-memory VMs (<= 6 GB RAM) for Next.js / Python builds
#   3. Enables UFW for 22/80/443 (Oracle Security List must also allow 80/443)
#   4. Generates .env.production via scripts/amra_deploy_env.py (strong secrets, sslip.io URLs)
#   5. Builds and starts docker-compose.yml + docker-compose.prod.yml (Caddy TLS edge)
#   6. Installs a daily 02:00 backup cron + logrotate entry
#   7. Verifies the backend health endpoint and creates a first backup
#
# The shared API key is read from AMRA_SHARED_KEY (env or interactive prompt) and is
# never passed on the command line or printed.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SITE=""
MODE="byok"
SHARED_PROVIDER="gemini"
CHAT_RPM=""
SKIP_FIREWALL=0
SKIP_SWAP=0
NO_CRON=0

usage() {
  cat <<'EOF'
Usage: sudo bash deploy/bootstrap_amra_vm.sh --site <public-ip|hostname> [options]

Required:
  --site <ip-or-host>       Public IPv4 (auto -> <ip-dashes>.sslip.io), sslip.io host, or domain

Options:
  --mode byok|shared        byok (default): blank server LLM keys; shared: one demo fallback key
  --shared-provider P       gemini (default) or groq; only used with --mode shared
  --chat-rpm N              Chat limit per user per minute (default: 15 shared / 30 BYOK)
  --skip-firewall           Do not configure UFW
  --skip-swap               Do not create swap
  --no-cron                 Do not install the daily backup cron
  -h, --help                Show this help

Environment:
  AMRA_SHARED_KEY           Shared Gemini/Groq API key for --mode shared
                            (if omitted, an existing .env.production key is reused or you are prompted)
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --site)
      SITE="${2:-}"; shift 2 ;;
    --mode)
      MODE="${2:-}"; shift 2 ;;
    --shared-provider)
      SHARED_PROVIDER="${2:-}"; shift 2 ;;
    --chat-rpm)
      CHAT_RPM="${2:-}"; shift 2 ;;
    --skip-firewall)
      SKIP_FIREWALL=1; shift ;;
    --skip-swap)
      SKIP_SWAP=1; shift ;;
    --no-cron)
      NO_CRON=1; shift ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      echo "Unknown argument: $1" >&2
      usage >&2
      exit 2 ;;
  esac
done

if [[ -z "$SITE" ]]; then
  echo "ERROR: --site is required." >&2
  usage >&2
  exit 2
fi
if [[ "$MODE" != "byok" && "$MODE" != "shared" ]]; then
  echo "ERROR: --mode must be byok or shared." >&2
  exit 2
fi
if [[ "$SHARED_PROVIDER" != "gemini" && "$SHARED_PROVIDER" != "groq" ]]; then
  echo "ERROR: --shared-provider must be gemini or groq." >&2
  exit 2
fi
if [[ "$(id -u)" -ne 0 ]]; then
  echo "ERROR: run this script as root (sudo bash deploy/bootstrap_amra_vm.sh ...)." >&2
  exit 1
fi
for required in docker-compose.yml docker-compose.prod.yml .env.production.example scripts/amra_deploy_env.py scripts/amra_backup.py; do
  if [[ ! -f "$REPO_ROOT/$required" ]]; then
    echo "ERROR: missing $required under $REPO_ROOT (run from the AMRA repository)." >&2
    exit 1
  fi
done

log() { printf '[amra-bootstrap] %s\n' "$*"; }

if [[ "$MODE" == "shared" && -z "${AMRA_SHARED_KEY:-}" && -t 0 ]]; then
  read -rsp "Paste shared ${SHARED_PROVIDER} API key (input hidden, leave blank to reuse existing): " AMRA_SHARED_KEY
  echo
  if [[ -n "${AMRA_SHARED_KEY:-}" ]]; then
    export AMRA_SHARED_KEY
  fi
fi

export DEBIAN_FRONTEND=noninteractive

log "Installing base packages..."
apt-get update -y
apt-get install -y --no-install-recommends ca-certificates curl gnupg python3 ufw

install_docker() {
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    log "Docker + Compose plugin already installed."
    return 0
  fi
  local distro_id="" codename=""
  if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    distro_id="${ID:-}"
    codename="${UBUNTU_CODENAME:-${VERSION_CODENAME:-}}"
  fi
  if [[ "$distro_id" == "ubuntu" && -n "$codename" ]]; then
    log "Installing Docker Engine from the official Docker apt repository..."
    install -m 0755 -d /etc/apt/keyrings
    if curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc; then
      chmod a+r /etc/apt/keyrings/docker.asc
      echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${codename} stable" \
        > /etc/apt/sources.list.d/docker.list
      apt-get update -y
      if apt-get install -y --no-install-recommends docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin; then
        return 0
      fi
      log "Official Docker repo install failed; falling back to distro packages..."
    fi
  fi
  log "Installing distro Docker packages..."
  apt-get install -y --no-install-recommends docker.io docker-compose-v2
}

install_docker
systemctl enable --now docker
if ! docker compose version >/dev/null 2>&1; then
  echo "ERROR: docker compose plugin is unavailable after installation." >&2
  exit 1
fi
log "Docker version: $(docker --version)"
log "Compose version: $(docker compose version)"

if [[ "$SKIP_SWAP" -eq 0 && ! -f /swapfile ]]; then
  mem_kb="$(awk '/MemTotal/ {print $2}' /proc/meminfo)"
  if [[ "${mem_kb:-0}" -lt 6291456 ]] && ! swapon --show --noheadings | grep -q .; then
    log "Low-memory VM detected; creating a 2 GB swap file..."
    fallocate -l 2G /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
    chmod 600 /swapfile
    mkswap /swapfile >/dev/null
    swapon /swapfile
    if ! grep -q '^/swapfile ' /etc/fstab; then
      echo '/swapfile none swap sw 0 0' >> /etc/fstab
    fi
  fi
fi

if [[ "$SKIP_FIREWALL" -eq 0 ]] && command -v ufw >/dev/null 2>&1; then
  log "Configuring UFW (SSH, HTTP, HTTPS)..."
  ufw allow OpenSSH >/dev/null 2>&1 || ufw allow 22/tcp >/dev/null
  ufw allow 80/tcp >/dev/null
  ufw allow 443/tcp >/dev/null
  ufw allow 443/udp >/dev/null
  ufw --force enable >/dev/null
fi

cd "$REPO_ROOT"
mkdir -p data/raw data/cache processed_data backups
chmod 700 data/cache backups || true

ENV_ARGS=(
  --site "$SITE"
  --mode "$MODE"
  --shared-provider "$SHARED_PROVIDER"
  --output "$REPO_ROOT/.env.production"
  --force
)
if [[ -n "$CHAT_RPM" ]]; then
  ENV_ARGS+=(--chat-rpm "$CHAT_RPM")
fi

if [[ "$MODE" == "shared" && -n "${AMRA_SHARED_KEY:-}" ]]; then
  log "Generating .env.production (shared demo fallback key supplied via environment)..."
  AMRA_SHARED_KEY="$AMRA_SHARED_KEY" python3 "$REPO_ROOT/scripts/amra_deploy_env.py" "${ENV_ARGS[@]}"
else
  log "Generating .env.production..."
  env -u AMRA_SHARED_KEY python3 "$REPO_ROOT/scripts/amra_deploy_env.py" "${ENV_ARGS[@]}"
fi
chmod 600 "$REPO_ROOT/.env.production"
SITE_HOST="$(grep -E '^AMRA_SITE_ADDRESS=' "$REPO_ROOT/.env.production" | cut -d= -f2-)"

log "Building and starting the production stack (this can take several minutes)..."
docker compose --env-file "$REPO_ROOT/.env.production" \
  -f "$REPO_ROOT/docker-compose.yml" \
  -f "$REPO_ROOT/docker-compose.prod.yml" \
  up -d --build

if [[ "$NO_CRON" -eq 0 ]]; then
  if [[ "$REPO_ROOT" =~ [[:space:]] ]]; then
    log "WARNING: repository path contains whitespace; skipping cron install. Move to /opt/amra."
  else
    log "Installing daily 02:00 backup cron and logrotate rule..."
    cat > /etc/cron.d/amra-backup <<EOF
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
0 2 * * * root cd $REPO_ROOT && /usr/bin/python3 scripts/amra_backup.py backup --keep 7 >> $REPO_ROOT/backups/scheduled_backup.log 2>&1
EOF
    chmod 644 /etc/cron.d/amra-backup
    cat > /etc/logrotate.d/amra-backup <<EOF
$REPO_ROOT/backups/scheduled_backup.log {
    weekly
    rotate 4
    compress
    missingok
    notifempty
    copytruncate
}
EOF
    chmod 644 /etc/logrotate.d/amra-backup
  fi
fi

log "Waiting for backend health endpoint..."
healthy=0
for _ in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:8000/api/health >/tmp/amra_health.json 2>/dev/null; then
    healthy=1
    break
  fi
  sleep 3
done
if [[ "$healthy" -ne 1 ]]; then
  echo "ERROR: backend did not become healthy. Inspect: docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.prod.yml logs --tail=100" >&2
  exit 1
fi
log "Backend health: $(cat /tmp/amra_health.json)"
rm -f /tmp/amra_health.json

log "Checking public HTTPS health at https://${SITE_HOST}/api/health ..."
public_ok=0
for _ in $(seq 1 12); do
  if curl -fsS "https://${SITE_HOST}/api/health" >/dev/null 2>&1; then
    public_ok=1
    break
  fi
  sleep 5
done
if [[ "$public_ok" -eq 1 ]]; then
  log "Public HTTPS health check PASSED."
else
  log "WARNING: public HTTPS check not ready yet (DNS/ports/ACME can take a minute). Check: curl -fsS https://${SITE_HOST}/api/health"
fi

log "Creating an initial verified backup..."
python3 "$REPO_ROOT/scripts/amra_backup.py" backup --keep 7 || log "WARNING: initial backup failed; run manually after checking logs."

cat <<EOF

[amra-bootstrap] Deployment complete.
  Public URL : https://${SITE_HOST}
  Mode       : ${MODE} (provider: ${SHARED_PROVIDER})
  Env file   : $REPO_ROOT/.env.production (chmod 600)
  Backups    : $REPO_ROOT/backups (daily 02:00 cron via /etc/cron.d/amra-backup)
  Logs       : docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.prod.yml logs -f
  Restore    : python3 scripts/amra_backup.py restore backups/<archive>.zip --yes

Next:
  1. Open https://${SITE_HOST}, register a normal email/password account, and sign in.
  2. Run a query; BYOK users add their Gemini/Groq key under Settings.
  3. Keep Oracle Security List ingress open for TCP 80/443 (and SSH 22 restricted).
EOF
