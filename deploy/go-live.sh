#!/usr/bin/env bash
# On the server: run the service with --live (survives reboots). Undo: go-live.sh off
set -euo pipefail
sudo mkdir -p /etc/systemd/system/fvbot.service.d
if [ "${1:-on}" = off ]; then
  sudo rm -f /etc/systemd/system/fvbot.service.d/live.conf
else
  printf '[Service]\nEnvironment=FVBOT_FLAGS=--live\n' | sudo tee /etc/systemd/system/fvbot.service.d/live.conf >/dev/null
fi
sudo systemctl daemon-reload
sudo systemctl enable -q fvbot
sudo systemctl restart fvbot
sleep 20
systemctl is-active fvbot
sudo grep -c '"kind": "sent"' /var/lib/fvbot/journal.jsonl || true
sudo tail -5 /var/lib/fvbot/journal.jsonl | cut -c1-220
