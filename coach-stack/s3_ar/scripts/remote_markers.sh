#!/bin/bash
H=/home/agilex/tpose_assist/kimi_harness
echo "=== tree top ==="
ls "$H"
echo
echo "=== files mentioning propose ==="
grep -rln "propose" "$H" --include=*.py --include=*.md --include=*.json 2>/dev/null | head -20
echo
echo "=== README head ==="
ls "$H"/*.md 2>/dev/null
echo
echo "=== try propose read_markers cam0 ==="
curl -s -X POST http://127.0.0.1:8790/propose -H 'Content-Type: application/json' -d '{"skill":"read_markers","args":{"cam":0}}'
echo
echo "=== try propose read_markers cam2 ==="
curl -s -X POST http://127.0.0.1:8790/propose -H 'Content-Type: application/json' -d '{"skill":"read_markers","args":{"cam":2}}'
echo
