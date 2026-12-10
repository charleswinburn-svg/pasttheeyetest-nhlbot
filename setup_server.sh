#!/usr/bin/env bash
# Installs the Past The Eye Test NHL bot as an always-on service on this server.
# Run it as root:   bash setup_server.sh
# Run it again any time to update the bot to the latest version on GitHub.
set -euo pipefail

APP=/opt/ptet-nhlbot
DATA=/var/lib/ptet-nhlbot
ENVFILE=/etc/ptet-nhlbot.env
REPO=https://github.com/charleswinburn-svg/pasttheeyetest-nhlbot

[ "$(id -u)" = 0 ] || { echo "Please run as root: sudo bash setup_server.sh"; exit 1; }

echo "== Installing packages"
apt-get update -qq
apt-get install -y -qq python3-venv python3-pip git >/dev/null

id ptetbot &>/dev/null || useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin ptetbot

echo "== Getting the bot from GitHub"
if [ -d "$APP/.git" ]; then git -C "$APP" pull -q; else git clone -q "$REPO" "$APP"; fi

echo "== Installing Python packages and the headless browser (takes a few minutes the first time)"
python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install -q --upgrade pip
"$APP/venv/bin/pip" install -q -r "$APP/requirements.txt"
PLAYWRIGHT_BROWSERS_PATH="$APP/browsers" "$APP/venv/bin/python" -m playwright install --with-deps chromium >/dev/null

mkdir -p "$DATA"
# Start from what's already been posted, so nothing posts twice.
[ -f "$DATA/state.json" ] || cp "$APP/state.json" "$DATA/state.json"

if [ ! -f "$ENVFILE" ] || [ ! -s "$DATA/refresh_token" ]; then
  echo "== X sign-in details (typing is hidden for the secret and token)"
  read -rp  "X Client ID: " CID
  read -rsp "X Client Secret: " CSEC; echo
  read -rsp "X refresh token (from the Colab notebook): " RT; echo
  umask 077
  printf 'X_CLIENT_ID=%s\nX_CLIENT_SECRET=%s\n' "$CID" "$CSEC" > "$ENVFILE"
  printf '%s' "$RT" > "$DATA/refresh_token"
fi
chown -R ptetbot:ptetbot "$DATA"
chmod 600 "$DATA/refresh_token"
chown root:ptetbot "$ENVFILE"; chmod 640 "$ENVFILE"

echo "== Setting up the service"
cat > /etc/systemd/system/ptet-nhlbot.service <<UNIT
[Unit]
Description=Past The Eye Test NHL bot for X
After=network-online.target
Wants=network-online.target

[Service]
User=ptetbot
WorkingDirectory=$APP
EnvironmentFile=$ENVFILE
Environment=DRY_RUN=false
Environment=TASK=watch
Environment=WATCH_MINUTES=1440
Environment=WATCH_EVERY_SECONDS=30
Environment=STATE_FILE=$DATA/state.json
Environment=X_TOKEN_FILE=$DATA/refresh_token
Environment=PREVIEW_DIR=$DATA/previews
Environment=PLAYWRIGHT_BROWSERS_PATH=$APP/browsers
Environment=PYTHONUNBUFFERED=1
ExecStart=$APP/venv/bin/python $APP/bot.py
Restart=always
RestartSec=300

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable ptet-nhlbot >/dev/null
systemctl restart ptet-nhlbot
sleep 20
echo
echo "== Done. Latest log lines:"
journalctl -u ptet-nhlbot -n 15 --no-pager
echo
echo "Watch it live:   journalctl -u ptet-nhlbot -f"
echo "Status:          systemctl status ptet-nhlbot"
