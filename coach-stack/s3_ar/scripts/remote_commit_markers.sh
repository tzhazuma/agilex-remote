#!/bin/bash
AUD=/home/agilex/tpose_assist/kimi_harness/audit.jsonl
before=$(wc -l < "$AUD")
for p in p_52bbd8c74b35 p_e530e1a4d64a; do
  echo "=== commit $p ==="
  curl -s -X POST http://127.0.0.1:8790/commit -H 'Content-Type: application/json' -d "{\"proposal_id\":\"$p\"}"
  echo
done
echo "=== new run dirs ==="
ls -t /home/agilex/tpose_assist/kimi_harness/runs | head -5
