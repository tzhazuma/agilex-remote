#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [ -f bridge.pid ]; then
  pid=$(cat bridge.pid)
  kill "$pid" 2>/dev/null || true
  rm -f bridge.pid
  echo "stopped pid=$pid"
else
  echo "no pid file"
fi
