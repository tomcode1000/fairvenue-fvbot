#!/usr/bin/env bash
# Health check of the bot server (read-only).
echo "== install log"; sudo tail -3 /var/log/fvbot-install.log
echo "== clock"; timedatectl | grep -E "synchronized|NTP service"; date -u
echo "== latency to FairVenue (connect total)"
for i in 1 2 3; do
  curl -s -o /dev/null -w "%{time_connect} %{time_total}\n" -X POST \
    -H 'content-type: application/json' -d '{"type":"native_market"}' \
    https://app.fairvenue.xyz/api/v1/info
done
echo "== memory"; free -m | head -2
echo "== service"; systemctl is-enabled fvbot 2>&1; systemctl is-active fvbot 2>&1
sudo ls -la /etc/fvbot 2>&1
