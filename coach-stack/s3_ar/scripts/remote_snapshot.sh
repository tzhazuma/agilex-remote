#!/bin/bash
echo "=== state before ==="
curl -s 127.0.0.1:8790/state | python3 -c "
import json,sys
s=json.load(sys.stdin)['state']
print('lease',s['lease'])
print('left ',s['arms']['left']['joints_deg'])
print('right',s['arms']['right']['joints_deg'])
"
echo "=== capture frames ==="
curl -s -o /tmp/board_right.jpg "http://127.0.0.1:8765/frame?cam=0" -w "cam0 http=%{http_code} size=%{size_download}\n"
curl -s -o /tmp/board_left.jpg  "http://127.0.0.1:8765/frame?cam=2" -w "cam2 http=%{http_code} size=%{size_download}\n"
echo "=== board_probe (both cams, one shot) ==="
r=$(curl -s -X POST http://127.0.0.1:8790/propose -H 'Content-Type: application/json' -d '{"skill":"board_probe","args":{"cams":[0,2]}}')
p=$(echo "$r" | python3 -c "import json,sys;print(json.load(sys.stdin).get('proposal_id',''))")
curl -s -X POST http://127.0.0.1:8790/commit -H 'Content-Type: application/json' -d "{\"proposal_id\":\"$p\"}" | python3 -c "
import json,sys
d=json.load(sys.stdin)['receipt']
print('run',d['run_id'])
res=d['result']
print('best',json.dumps(res['best'],ensure_ascii=False))
for v in res['views']:
    print('view cam=%s n=%s ids=%s rms=%.2f dist_mean=%.4f tilt=%.1f' % (
        v['cam'],v['markers'],[x['id'] for x in v['detail']],
        v['plane']['rms_mm'],v['distance_m']['mean'],v['plane']['tilt_deg_from_optical_axis']))
"
echo "=== state after ==="
curl -s 127.0.0.1:8790/state | python3 -c "
import json,sys
s=json.load(sys.stdin)['state']
print('lease',s['lease'])
print('left ',s['arms']['left']['joints_deg'])
print('right',s['arms']['right']['joints_deg'])
"
echo "=== latest board_probe run dir ==="
ls -t /home/agilex/tpose_assist/kimi_harness/runs | head -2
