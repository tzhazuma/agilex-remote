#!/bin/bash
echo "=== full skill list (names) ==="
curl -s http://127.0.0.1:8790/skills | python3 -c "
import json,sys
d=json.load(sys.stdin)
for s in d['catalog']['skills']:
    print(s['name'], '| motion=', s.get('motion'), '| params=', json.dumps(s.get('params'),ensure_ascii=False))
"
echo
echo "=== capture frames ==="
curl -s -o /tmp/board_right.jpg "http://127.0.0.1:8765/frame?cam=0" -w "cam0 http=%{http_code} size=%{size_download}\n"
curl -s -o /tmp/board_left.jpg  "http://127.0.0.1:8765/frame?cam=2" -w "cam2 http=%{http_code} size=%{size_download}\n"
ls -l /tmp/board_right.jpg /tmp/board_left.jpg
md5sum /tmp/board_right.jpg /tmp/board_left.jpg
