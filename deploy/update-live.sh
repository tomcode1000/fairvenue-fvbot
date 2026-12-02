#!/usr/bin/env bash
# On the server: pull the latest code and restart the live service.
# (No dry run here: one process per bot key.)
set -euo pipefail
cd /opt/fvbot && sudo git pull -q --ff-only && sudo git log --oneline -1
sudo REPO_URL=https://github.com/tomcode1000/fairvenue-fvbot.git bash deploy/install-lightsail.sh >/dev/null
sudo systemctl restart fvbot
sleep 30
systemctl is-active fvbot
sudo tail -6 /var/lib/fvbot/journal.jsonl | cut -c1-200
