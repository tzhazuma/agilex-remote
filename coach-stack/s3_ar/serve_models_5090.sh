#!/bin/bash
# Serve the voice models over HTTP for the robot to fetch (temporary).
cd ~ || exit 1
pkill -f "http.server 8899" 2>/dev/null
setsid nohup python3 -m http.server 8899 --bind 0.0.0.0 --directory ~/voice-models > /tmp/vmodels_http.log 2>&1 < /dev/null &
sleep 2
curl -s -o /dev/null -w "5090 http server: %{http_code}\n" http://127.0.0.1:8899/
ls ~/voice-models
