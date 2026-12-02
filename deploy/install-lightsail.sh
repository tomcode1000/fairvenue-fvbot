#!/usr/bin/env bash
# Run on the Lightsail box (Ubuntu). Installs fvbot as a systemd service.
# Secrets never enter the repo: copy the bot key separately (see README).
set -euo pipefail
APP=/opt/fvbot
SECRETS=/etc/fvbot           # bot-key.json + installation.json, owner-only
STATE=/var/lib/fvbot         # continuity DB (must survive restarts) + journal

sudo apt-get update -qq && sudo apt-get install -y -qq python3-venv git
sudo useradd --system --home "$STATE" --shell /usr/sbin/nologin fvbot 2>/dev/null || true
sudo mkdir -p "$APP" "$SECRETS" "$STATE/continuity"
sudo chown -R fvbot:fvbot "$STATE" "$SECRETS"
sudo chmod 700 "$SECRETS" "$STATE" "$STATE/continuity"

if [ ! -d "$APP/.git" ]; then
  sudo git clone "${REPO_URL:?set REPO_URL}" "$APP"
else
  sudo git -C "$APP" pull --ff-only
fi
sudo python3 -m venv "$APP/.venv"
sudo "$APP/.venv/bin/pip" install -q -r "$APP/requirements.txt"

# Public installation pins, copied from the pinned SDK (hash checked at load).
if [ ! -f "$SECRETS/installation.json" ]; then
  PIN=$("$APP/.venv/bin/python" -c "import fairvenue_schema6,os;print(os.path.join(os.path.dirname(fairvenue_schema6.__file__),'deployments','arbitrum-sepolia-ts2.json'))")
  sudo install -o fvbot -g fvbot -m 600 "$PIN" "$SECRETS/installation.json"
fi

sudo tee /etc/systemd/system/fvbot.service >/dev/null <<UNIT
[Unit]
Description=fvbot FairVenue testnet market maker
After=network-online.target
Wants=network-online.target

[Service]
User=fvbot
WorkingDirectory=$STATE
ExecStart=$APP/.venv/bin/python -m fvbot.runner --key $SECRETS/bot-key.json --installation $SECRETS/installation.json --custody $STATE/continuity/original.sqlite --journal $STATE/journal.jsonl --config $APP/config.json \$FVBOT_FLAGS
Environment=PYTHONPATH=$APP
Environment=FVBOT_FLAGS=
Restart=always
RestartSec=5
KillSignal=SIGTERM
TimeoutStopSec=60
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=$STATE
ProtectHome=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
echo "Installed. Next: copy bot-key.json to $SECRETS (chmod 600, chown fvbot),"
echo "run the first-time --init dry run, then: sudo systemctl enable --now fvbot"
