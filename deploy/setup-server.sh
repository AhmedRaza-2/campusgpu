#!/usr/bin/env bash
# CampusGPU: install or update the website on a fresh Ubuntu/Debian server. Run as root (sudo).
#
#   sudo bash setup-server.sh [--domain gpu.example.org] [--admin-email you@example.com]
#
# Without --domain it uses a free name made from the server's public IP (1-2-3-4.sslip.io).
# Safe to run again: it keeps the database, the certificates and the secrets in deploy/.env.
# deploy.cmd on the Windows laptop copies the project here and runs this script for you.
set -euo pipefail

DOMAIN=""
ADMIN_EMAIL=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --domain) DOMAIN="${2:-}"; shift 2 ;;
    --admin-email) ADMIN_EMAIL="${2:-}"; shift 2 ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
done

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="$HERE/.env"
say() { printf '\n==> %s\n' "$*"; }

if [[ $EUID -ne 0 ]]; then echo "Run this with sudo."; exit 1; fi

# ---- 1. Docker ---------------------------------------------------------------------------------
if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
  say "Installing Docker (one time)"
  curl -fsSL https://get.docker.com | sh
fi
systemctl enable --now docker >/dev/null 2>&1 || true

# ---- 2. small servers: add swap so building the web portal does not run out of memory -----------
mem_mb=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
if [[ $mem_mb -lt 2000 ]] && ! swapon --show | grep -q .; then
  say "Adding 2 GB of swap (this server has ${mem_mb} MB of memory)"
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# ---- 3. the address -------------------------------------------------------------------------------
get_env() { [[ -f "$ENV_FILE" ]] && grep -E "^$1=" "$ENV_FILE" | tail -n1 | cut -d= -f2- || true; }
set_env() {  # set_env KEY VALUE: replace the line or add it
  touch "$ENV_FILE"
  if grep -qE "^$1=" "$ENV_FILE"; then
    local tmp; tmp="$(mktemp)"
    awk -v k="$1" -v v="$2" 'BEGIN{FS=OFS="="} $1==k {print k "=" v; next} {print}' "$ENV_FILE" > "$tmp" && mv "$tmp" "$ENV_FILE"
  else
    echo "$1=$2" >> "$ENV_FILE"
  fi
}

[[ -z "$DOMAIN" ]] && DOMAIN="$(get_env CGPU_DOMAIN)"
if [[ -z "$DOMAIN" ]]; then
  ip="$(curl -4 -fsS --max-time 10 https://api.ipify.org || curl -4 -fsS --max-time 10 https://ifconfig.me || true)"
  if [[ ! "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "Could not find this server's public IP address. Run again with --domain your.domain"; exit 1
  fi
  DOMAIN="${ip//./-}.sslip.io"
fi
say "The website will be https://$DOMAIN"

# ---- 4. settings and secrets (kept on later runs) -------------------------------------------------
[[ -f "$ENV_FILE" ]] || { touch "$ENV_FILE"; chmod 600 "$ENV_FILE"; }
[[ -n "$(get_env CGPU_SECRET_KEY)" ]] || set_env CGPU_SECRET_KEY "$(openssl rand -hex 32)"
[[ -n "$(get_env CGPU_INVITE_KEY)" ]] || set_env CGPU_INVITE_KEY "$(openssl rand -hex 6)"
[[ -n "$(get_env CGPU_UNI_EMAIL_RULES)" ]] || set_env CGPU_UNI_EMAIL_RULES "*"
[[ -n "$ADMIN_EMAIL" ]] && set_env CGPU_ADMIN_EMAILS "$ADMIN_EMAIL"
set_env CGPU_DOMAIN "$DOMAIN"
set_env CGPU_PUBLIC_URL "https://$DOMAIN"
set_env CGPU_PUBLIC_SITE true
set_env CGPU_COOKIE_SECURE true
set_env CGPU_DEV_LOGIN false
set_env CGPU_DATA_DIR /data

# ---- 5. firewall (only if ufw is in use; cloud firewalls are set in the cloud portal) ---------------
if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
  ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null
fi

# ---- 6. build and start ------------------------------------------------------------------------------
say "Building and starting CampusGPU (the first time takes a few minutes)"
cd "$HERE"
docker compose up -d --build --remove-orphans
docker image prune -f >/dev/null 2>&1 || true

say "Waiting for the website and its HTTPS certificate"
ok=""
for _ in $(seq 1 60); do
  if curl -fsS --max-time 5 "https://$DOMAIN/api/health" >/dev/null 2>&1; then ok=1; break; fi
  sleep 3
done

INVITE="$(get_env CGPU_INVITE_KEY)"
ADMINS="$(get_env CGPU_ADMIN_EMAILS)"
echo
echo "=========================================================================="
if [[ -n "$ok" ]]; then echo "  CampusGPU is running."; else
  echo "  CampusGPU started, but https://$DOMAIN did not answer yet."
  echo "  Check that ports 80 and 443 are open in the cloud firewall, then wait a minute."
  echo "  Logs: cd $HERE && docker compose logs --tail 50"
fi
echo
echo "  Website      : https://$DOMAIN"
echo "  Invite link  : https://$DOMAIN/?key=$INVITE"
echo "                 (send it to people you invite; they create an account with it once)"
echo "  Admins       : ${ADMINS:-none yet - run again with --admin-email you@example.com}"
echo "  Settings     : $ENV_FILE   (then: cd $HERE && docker compose up -d)"
echo "=========================================================================="
