#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [ -f bridge.pid ] && kill -0 "$(cat bridge.pid)" 2>/dev/null; then
  echo "already running pid=$(cat bridge.pid)"; exit 0
fi
nohup python3 bridge.py > bridge.log 2>&1 &
echo $! > bridge.pid
sleep 1.2
curl -s --noproxy '*' -m 5 http://127.0.0.1:8790/health || { echo "start failed"; tail -20 bridge.log; exit 1; }
