#!/bin/bash
# Run on the home server: sudo bash ~/yt-mp3/install.sh
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
[ "$(id -u)" = 0 ] || { echo "Run this with sudo."; exit 1; }

serving=$(tailscale serve status 2>&1 || true)
if ! grep -q "No serve config" <<<"$serving" && ! grep -q "127.0.0.1:8765" <<<"$serving"; then
  echo "Tailscale is already serving something else, so nothing was changed:"
  echo "$serving"
  exit 1
fi

docker compose up -d --build
up=no
for _ in $(seq 30); do
  if wget -q -T 5 -t 1 --method=OPTIONS -O /dev/null http://127.0.0.1:8765/api/mp3; then up=yes; break; fi
  sleep 1
done
[ "$up" = yes ] || { docker compose logs --tail 30; echo "The converter didn't start."; exit 1; }

# YouTube changes often, so rebuild weekly with the newest yt-dlp.
cat > /etc/cron.weekly/yt-mp3 <<CRON
#!/bin/sh
cd "$PWD" && docker compose build --pull --no-cache -q && docker compose up -d
CRON
chmod 755 /etc/cron.weekly/yt-mp3

echo "Converter is running. Making it public (open the link if Tailscale asks you to approve):"
tailscale funnel --bg 8765
tailscale funnel status
echo "DONE"
