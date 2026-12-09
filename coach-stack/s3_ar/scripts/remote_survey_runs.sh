#!/bin/bash
cd /home/agilex/tpose_assist/kimi_harness/runs || exit 1
echo "--- runs count ---"
ls -d 2026* | wc -l
echo "--- runs containing board_in_camera.json (cam + joint fingerprint) ---"
for d in $(ls -d 2026* | sort); do
  for f in "$d"/board_in_camera*.json "$d"/board_in_camera.json; do
    [ -f "$f" ] || continue
    python3 - "$f" <<'PY'
import json,sys
p=sys.argv[1]
try: d=json.load(open(p))
except Exception as e: print(p,"ERR",e); raise SystemExit
cam=d.get("cam"); n=d.get("markers")
print("%s cam=%s n=%s" % (p, cam, n))
PY
  done
done
