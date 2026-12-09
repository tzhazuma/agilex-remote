#!/bin/bash
cd /home/agilex/tpose_assist/kimi_harness/runs || exit 1
for d in 20261130T183105-d4ee82 20261130T183141-612dc0 20261130T143115-9e1d6f 20261130T143940-2b87fc 20261202T172329-521e25 20261202T172708-fec6d5; do
  echo "##### $d"
  python3 - "$d" <<'PY'
import json,sys,os
d=sys.argv[1]
b=json.load(open(os.path.join(d,"board_in_camera.json")))
print(" cam=%s n=%s ids=%s" % (b.get("cam"), b.get("markers"), [x["id"] for x in b.get("detail",[])]))
print(" plane rms=%.2f mm  normal=%s  centre=%s  dist_mean=%s" % (
    b.get("plane",{}).get("rms_mm",-1),
    [round(v,3) for v in b.get("plane",{}).get("normal_cam",[])],
    [round(v,3) for v in b.get("plane",{}).get("centre_cam_m",[])],
    b.get("distance_m",{}).get("mean")))
r=json.load(open(os.path.join(d,"receipt.json")))
st=r.get("result",{}).get("state_after",{})
arms=st.get("arms",{})
for k in ("left","right"):
    print("  %s joints_deg=%s" % (k, arms.get(k,{}).get("joints_deg")))
PY
done
