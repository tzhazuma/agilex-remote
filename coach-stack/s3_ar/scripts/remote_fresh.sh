#!/bin/bash
echo "=== capture fresh frames ==="
curl -s -o /tmp/board_right.jpg "http://127.0.0.1:8765/frame?cam=0" -w "cam0 http=%{http_code} size=%{size_download}\n"
curl -s -o /tmp/board_left.jpg  "http://127.0.0.1:8765/frame?cam=2" -w "cam2 http=%{http_code} size=%{size_download}\n"
md5sum /tmp/board_right.jpg /tmp/board_left.jpg
ls -l /tmp/board_right.jpg /tmp/board_left.jpg
echo "=== read_markers cam0 ==="
r=$(curl -s -X POST http://127.0.0.1:8790/propose -H 'Content-Type: application/json' -d '{"skill":"read_markers","args":{"cam":0}}')
p=$(echo "$r" | python3 -c "import json,sys;print(json.load(sys.stdin).get('proposal_id',''))")
curl -s -X POST http://127.0.0.1:8790/commit -H 'Content-Type: application/json' -d "{\"proposal_id\":\"$p\"}" | python3 -c "
import json,sys
print(json.dumps(json.load(sys.stdin)['receipt']['result'],ensure_ascii=False))
"
echo "=== read_markers cam2 ==="
r=$(curl -s -X POST http://127.0.0.1:8790/propose -H 'Content-Type: application/json' -d '{"skill":"read_markers","args":{"cam":2}}')
p=$(echo "$r" | python3 -c "import json,sys;print(json.load(sys.stdin).get('proposal_id',''))")
curl -s -X POST http://127.0.0.1:8790/commit -H 'Content-Type: application/json' -d "{\"proposal_id\":\"$p\"}" | python3 -c "
import json,sys
print(json.dumps(json.load(sys.stdin)['receipt']['result'],ensure_ascii=False))
"
