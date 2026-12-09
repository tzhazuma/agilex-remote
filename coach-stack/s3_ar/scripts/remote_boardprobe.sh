#!/bin/bash
resp=$(curl -s -X POST http://127.0.0.1:8790/propose -H 'Content-Type: application/json' -d '{"skill":"board_probe","args":{"cams":[0,2]}}')
pid=$(echo "$resp" | python3 -c "import json,sys;print(json.load(sys.stdin).get('proposal_id',''))")
echo "proposal_id=$pid"
[ -z "$pid" ] && { echo "$resp"; exit 1; }
curl -s -X POST http://127.0.0.1:8790/commit -H 'Content-Type: application/json' -d "{\"proposal_id\":\"$pid\"}" | python3 -c "
import json,sys
d=json.load(sys.stdin); r=d.get('receipt',{})
print('ok=',d.get('ok'),'run=',r.get('run_id'),'dur=',r.get('duration_s'))
print(json.dumps(r.get('result'),ensure_ascii=False,indent=2)[:6000])
"
