#!/bin/bash
run_one() {
  local cam=$1
  local resp=$(curl -s -X POST http://127.0.0.1:8790/propose -H 'Content-Type: application/json' -d "{\"skill\":\"board_in_camera\",\"args\":{\"cam\":$cam}}")
  local pid=$(echo "$resp" | python3 -c "import json,sys;print(json.load(sys.stdin).get('proposal_id',''))")
  if [ -z "$pid" ]; then echo "$resp"; return; fi
  curl -s -X POST http://127.0.0.1:8790/commit -H 'Content-Type: application/json' -d "{\"proposal_id\":\"$pid\"}" | python3 -c "
import json,sys
d=json.load(sys.stdin)
r=d.get('receipt',{})
print('cam=$cam ok=',d.get('ok'),'run=',r.get('run_id'),'dur=',r.get('duration_s'))
print(json.dumps(r.get('result'),ensure_ascii=False,indent=2)[:4000])
"
}
run_one 0
echo "---------------"
run_one 2
