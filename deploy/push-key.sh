#!/usr/bin/env bash
# Copy a downloaded bot key to the server, owner-only. The running bot sees the
# new file, goes flat, exits, and systemd restarts it on the new key.
#   deploy/push-key.sh [path/to/fairvenue-TESTNET-agent.json]
set -euo pipefail
HOST=${FVBOT_HOST:-18.181.175.49}
SSHK="$HOME/.ssh/fvbot_tokyo"
SRC=${1:-$HOME/.fairvenue/bot-key.json}
TMP=$(ssh -i "$SSHK" -o BatchMode=yes "ubuntu@$HOST" 'umask 077; mktemp')
scp -q -i "$SSHK" -o BatchMode=yes "$SRC" "ubuntu@$HOST:$TMP"
ssh -i "$SSHK" -o BatchMode=yes "ubuntu@$HOST" \
  "sudo install -o fvbot -g fvbot -m 600 '$TMP' /etc/fvbot/bot-key.json.new && \
   sudo mv /etc/fvbot/bot-key.json.new /etc/fvbot/bot-key.json && shred -u '$TMP' && \
   sudo ls -l /etc/fvbot/bot-key.json"
