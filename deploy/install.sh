#!/usr/bin/env bash
# Briefy installer / updater for Ubuntu Server. Run from the copied project folder:
#   sudo bash deploy/install.sh
# Safe to re-run for updates: your .env and state/ (database) are kept.
set -euo pipefail

APP_DIR=/opt/briefy
APP_USER=briefy
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ $EUID -ne 0 ]]; then echo "Run with sudo." >&2; exit 1; fi

echo "==> System packages"
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3 python3-venv python3-pip rsync >/dev/null

echo "==> Service user '$APP_USER'"
id -u "$APP_USER" >/dev/null 2>&1 || useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"

echo "==> Code -> $APP_DIR"
mkdir -p "$APP_DIR/state"
if [[ "$SRC_DIR" != "$APP_DIR" ]]; then
  rsync -a --delete \
    --exclude '.env' --exclude '.venv/' --exclude 'state/' --exclude 'output/' \
    --exclude '__pycache__/' --exclude '.git/' \
    "$SRC_DIR"/ "$APP_DIR"/
fi

if [[ ! -f "$APP_DIR/.env" ]]; then
  cp "$APP_DIR/.env.example" "$APP_DIR/.env"
  echo "    created $APP_DIR/.env from the template — fill in your keys"
fi
NEW_PASS=""
if ! grep -qE '^BRIEFY_PASSWORD=.+' "$APP_DIR/.env"; then
  NEW_PASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(9))')"
  sed -i '/^BRIEFY_PASSWORD=/d' "$APP_DIR/.env"
  printf '\n# Login password for the Briefy web app (change it any time, then: sudo systemctl restart briefy)\nBRIEFY_PASSWORD=%s\n' "$NEW_PASS" >> "$APP_DIR/.env"
fi

echo "==> Python virtualenv + dependencies"
[[ -x "$APP_DIR/.venv/bin/python" ]] || python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/.venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"
"$APP_DIR/.venv/bin/python" -m compileall -q "$APP_DIR/main.py" "$APP_DIR/briefy" >/dev/null || true

chown -R "$APP_USER:$APP_USER" "$APP_DIR"
chmod 600 "$APP_DIR/.env"

echo "==> systemd"
install -m 644 "$APP_DIR/deploy/briefy.service" /etc/systemd/system/briefy.service
systemctl daemon-reload
systemctl enable briefy.service >/dev/null
systemctl restart briefy.service
sleep 3
systemctl is-active --quiet briefy.service && echo "    briefy.service is running" || {
  echo "    briefy.service failed to start — see: journalctl -u briefy -n 50 --no-pager" >&2; }

IP="$(hostname -I | awk '{print $1}')"
echo
echo "Briefy: http://$IP:8085/"
if [[ -n "$NEW_PASS" ]]; then echo "Login password: $NEW_PASS   (stored in $APP_DIR/.env as BRIEFY_PASSWORD)"; fi
cat <<EOF

Next:
  sudo nano $APP_DIR/.env                     # keys, Telegram, BRIEFY_PUBLIC_URL
  sudo systemctl restart briefy
  sudo -u $APP_USER $APP_DIR/.venv/bin/python $APP_DIR/main.py check
EOF
