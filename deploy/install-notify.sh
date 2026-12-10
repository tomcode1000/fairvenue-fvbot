#!/usr/bin/env bash
# On the server, as root: write /etc/fvbot/telegram.json from a token file and
# run the read-only alert service next to the bot.  install-notify.sh [tokenfile]
set -euo pipefail
if [ -n "${1:-}" ]; then
  umask 077
  python3 - "$1" <<'PY'
import json, sys
tok = open(sys.argv[1]).read().strip()
assert ":" in tok and " " not in tok, "that does not look like a bot token"
json.dump({"token": tok}, open("/etc/fvbot/telegram.json", "w"))
PY
  shred -u "$1"
  chown fvbot:fvbot /etc/fvbot/telegram.json && chmod 600 /etc/fvbot/telegram.json
fi
tee /etc/systemd/system/fvbot-notify.service >/dev/null <<UNIT
[Unit]
Description=fvbot Telegram alerts (reads the journal only)
After=network-online.target fvbot.service

[Service]
User=fvbot
WorkingDirectory=/var/lib/fvbot
ExecStart=/opt/fvbot/.venv/bin/python -m fvbot.notify --journal /var/lib/fvbot/journal.jsonl --telegram /etc/fvbot/telegram.json --key /etc/fvbot/bot-key.json
Environment=PYTHONPATH=/opt/fvbot
Restart=always
RestartSec=10
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/var/lib/fvbot
ProtectHome=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable -q fvbot-notify
systemctl restart fvbot-notify
sleep 3
systemctl is-active fvbot-notify
