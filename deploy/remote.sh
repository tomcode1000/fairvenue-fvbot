#!/usr/bin/env bash
# Run a local script on the bot server: deploy/remote.sh path/to/script.sh [args]
HOST=${FVBOT_HOST:-18.181.175.49}
SCRIPT=${1:?script}; shift
exec ssh -i "$HOME/.ssh/fvbot_tokyo" -o BatchMode=yes -o ConnectTimeout=10 "ubuntu@$HOST" \
  bash -s -- "$@" < "$SCRIPT"
