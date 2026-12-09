#!/bin/bash
run_one() {
  local cam=$1
  echo "=== cam=$cam propose ==="
  local resp=$(curl -s -X POST http://127.0.0.1:8790/propose -H 'Content-Type: application/json' -d "{\"skill\":\"read_markers\",\"args\":{\"cam\":$cam}}")
  local pid=$(echo "$resp" | python3 -c "import json,sys;print(json.load(sys.stdin).get('proposal_id',''))")
  echo "proposal_id=$pid"
  if [ -z "$pid" ]; then echo "$resp"; return; fi
  echo "=== cam=$cam commit ==="
  curl -s -X POST http://127.0.0.1:8790/commit -H 'Content-Type: application/json' -d "{\"proposal_id\":\"$pid\"}" | python3 -m json.tool
}
run_one 0
run_one 2
