#!/usr/bin/env bash
# Restart the local :8765 app that serves spotrecap.com (legacy EC2 relay).
set -euo pipefail
ROOT="/home/hoffe/repos/my-repo"
cd "$ROOT"
pids=$(ss -ltnp 2>/dev/null | grep ':8765' | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u || true)
for p in $pids; do
  kill "$p" 2>/dev/null || true
done
sleep 2
export PORT=8765
nohup setsid bash "$ROOT/scripts/serve_local.sh" >/tmp/spotrecap-8765.log 2>&1 < /dev/null &
disown || true
for i in $(seq 1 25); do
  code=$(curl -sS -m 3 -o /dev/null -w '%{http_code}' http://127.0.0.1:8765/health 2>/dev/null || true)
  if [ "$code" = "200" ]; then
    echo "8765 healthy after ${i}s"
    exit 0
  fi
  sleep 1
done
echo "8765 failed to start" >&2
tail -30 /tmp/spotrecap-8765.log >&2 || true
exit 1
