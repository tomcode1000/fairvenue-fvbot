#!/usr/bin/env bash
# Wait until the new instance accepts SSH and the launch script has installed fvbot.
HOST=${1:?host}
KEY=${2:-$HOME/.ssh/fvbot_tokyo}
for i in $(seq 1 60); do
  out=$(ssh -i "$KEY" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5 -o BatchMode=yes \
        "ubuntu@$HOST" 'test -f /etc/systemd/system/fvbot.service && echo INSTALLED || echo booting' 2>&1)
  case "$out" in
    *INSTALLED*) echo READY; exit 0 ;;
  esac
  echo "try $i: ${out##*$'\n'}"
  sleep 10
done
echo TIMEOUT; exit 1
