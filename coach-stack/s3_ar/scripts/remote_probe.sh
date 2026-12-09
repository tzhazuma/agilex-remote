#!/bin/bash
echo "=== listening ports ==="
ss -ltnp 2>/dev/null | grep -E "8765|8790|5000" 
echo
echo "=== /frame?cam=0 headers ==="
curl -s -o /tmp/probe0.bin -w "http=%{http_code} type=%{content_type} size=%{size_download}\n" "http://127.0.0.1:8765/frame?cam=0"
file /tmp/probe0.bin
echo "=== /frame?cam=2 headers ==="
curl -s -o /tmp/probe2.bin -w "http=%{http_code} type=%{content_type} size=%{size_download}\n" "http://127.0.0.1:8765/frame?cam=2"
file /tmp/probe2.bin
echo
echo "=== harness skills ==="
curl -s http://127.0.0.1:8790/skills | head -c 4000
echo
echo "=== harness state ==="
curl -s http://127.0.0.1:8790/state | head -c 1000
