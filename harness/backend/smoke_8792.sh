#!/bin/bash
# 8792 model_hub 端到端验证：真实 JPEG + 交替请求 + 显存采样
set -u
cd "$HOME/model-hub" || exit 1
OUT="$HOME/model-hub/smoke"
rm -rf "$OUT"; mkdir -p "$OUT"

PY=$(command -v python3)
echo "hub python: $PY"

# 真实 JPEG -> base64
IMG="$HOME/agilex-experiments/pi05/images/cam0.jpg"
base64 -w0 "$IMG" > "$OUT/img.b64"
echo "image: $IMG $(stat -c%s "$IMG") bytes, b64=$(stat -c%s "$OUT/img.b64") bytes"

# 显存采样（只采 GPU0）
(
  while true; do
    echo "$(date +%s) $(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits -i 0)"
    sleep 1
  done
) > "$OUT/gpu_samples.txt" &
SAMPLER=$!

# 启动 hub
nohup "$PY" -u "$HOME/model-hub/model_hub.py" >> "$OUT/hub_stdout.log" 2>&1 &
HUBPID=$!
echo "hub pid=$HUBPID"

for _ in $(seq 1 30); do
  if curl -s -m 2 http://127.0.0.1:8792/health > /dev/null 2>&1; then break; fi
  sleep 1
done

curl -s -m 10 http://127.0.0.1:8792/health > "$OUT/health_before.json"
echo "HEALTH_BEFORE: $(cat "$OUT/health_before.json")"

post() {  # $1=idx $2=kind $3=prompt
  python3 - "$OUT/img.b64" "$2" "$3" > "$OUT/req_$1.json" <<'PY'
import json, sys
b64, kind, prompt = sys.argv[1], sys.argv[2], sys.argv[3]
img = open(b64).read().strip()
print(json.dumps({"kind": kind, "schema_version": 1, "task": "board-grasp",
                  "payload": {"image_b64": img, "cam": 0, "prompt": prompt}}))
PY
  START=$(date +%s%N)
  curl -s -m 300 -X POST -H 'Content-Type: application/json' \
       --data-binary "@$OUT/req_$1.json" http://127.0.0.1:8792/infer > "$OUT/resp_$1.json"
  END=$(date +%s%N)
  echo "== RESP $1 ($2) wall=$(( (END-START)/1000000 ))ms"
  python3 - "$OUT/resp_$1.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
if d.get("ok"):
    r = d["result"]
    print("  ok=True kind=%s latency_ms=%s shape=%s finite=%s usable=%s" % (
        d["kind"], d["latency_ms"], r.get("action_shape"), r.get("finite"),
        d.get("usable_for_motion")))
    print("  sample=%s" % json.dumps(r.get("sample")))
    print("  reason=%s" % d.get("reason"))
    for k in ("context_source", "image_source", "peak_allocated_gib", "peak_bytes_in_use"):
        if k in r:
            print("  %s=%s" % (k, r[k]))
else:
    print("  ok=False error=%s" % d.get("error"))
PY
  curl -s -m 10 http://127.0.0.1:8792/health > "$OUT/health_after_$1.json"
  echo "  health.resident=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["resident"])' "$OUT/health_after_$1.json")"
}

post 1 vla   "pick up the board"
post 2 world "pick up the board"
post 3 vla   "pick up the board"
post 4 world "describe the weather in Paris"
post 5 vla   "pick up the board"

# 异常路径
curl -s -m 10 -X POST -H 'Content-Type: application/json' -d '{"kind":"bogus"}' \
  http://127.0.0.1:8792/infer > "$OUT/resp_bad_kind.json"
echo "BAD_KIND: $(cat "$OUT/resp_bad_kind.json")"
curl -s -m 10 -X POST -H 'Content-Type: application/json' -d '{"kind":"world","schema_version":9}' \
  http://127.0.0.1:8792/infer > "$OUT/resp_bad_schema.json"
echo "BAD_SCHEMA: $(cat "$OUT/resp_bad_schema.json")"

# 停止并确认显存
kill -TERM "$HUBPID"
for _ in $(seq 1 60); do
  if ! kill -0 "$HUBPID" 2>/dev/null; then break; fi
  sleep 1
done
sleep 3
kill "$SAMPLER" 2>/dev/null
echo "GPU_AFTER_STOP:"
nvidia-smi --query-gpu=index,memory.used --format=csv,noheader
echo "HUB alive? $(kill -0 "$HUBPID" 2>/dev/null && echo yes || echo no)"
echo "PEAK_GPU0_MIB=$(sort -k2 -n "$OUT/gpu_samples.txt" | tail -1 | awk '{print $2}')"
echo "DONE"
