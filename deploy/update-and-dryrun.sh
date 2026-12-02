#!/usr/bin/env bash
# On the server: pull the latest code, refresh the service, one no-order cycle.
set -euo pipefail
cd /opt/fvbot && sudo git pull -q --ff-only && sudo git log --oneline -1
sudo REPO_URL=https://github.com/tomcode1000/fairvenue-fvbot.git bash deploy/install-lightsail.sh >/dev/null
sudo -u fvbot env PYTHONPATH=/opt/fvbot /opt/fvbot/.venv/bin/python -m fvbot.runner \
  --key /etc/fvbot/bot-key.json --installation /etc/fvbot/installation.json \
  --custody /var/lib/fvbot/continuity --config /opt/fvbot/config.json \
  --journal /var/lib/fvbot/journal-dryrun.jsonl --once
sudo tail -4 /var/lib/fvbot/journal-dryrun.jsonl
