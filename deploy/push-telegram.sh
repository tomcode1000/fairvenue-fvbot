#!/usr/bin/env bash
# Copy a Telegram bot token to the server without printing it, then install
# and start the alert service.  deploy/push-telegram.sh path/to/telegram-token.txt
# (the file holds only the token that @BotFather gave you)
set -euo pipefail
HOST=${FVBOT_HOST:-18.181.175.49}
SSHK="$HOME/.ssh/fvbot_tokyo"
SRC=${1:?token file}
TMP=$(ssh -i "$SSHK" -o BatchMode=yes "ubuntu@$HOST" 'umask 077; mktemp')
scp -q -i "$SSHK" -o BatchMode=yes "$SRC" "ubuntu@$HOST:$TMP"
ssh -i "$SSHK" -o BatchMode=yes "ubuntu@$HOST" "sudo bash -s -- '$TMP'" < "$(dirname "$0")/install-notify.sh"
