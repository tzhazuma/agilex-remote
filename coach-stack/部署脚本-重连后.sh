#!/bin/bash
# ============================================================================
# 机器人 + 5090 重连后的一键部署与验收（在 WSL 里跑）
#   bash 部署脚本-重连后.sh
# 依赖：ssh/scp 已配好（机器人 agilex@10.20.98.212 免密；5090 tangzh@10.19.138.149 需密码）
# ============================================================================
set -u
ROOT="/mnt/c/Users/tzh03/Downloads/AgileX-实验记录"
ROBOT="agilex@10.20.98.212"
G5090="tangzh@10.19.138.149"
PW="4dvlab-agx"
say() { echo; echo "=== $* ==="; }

say "0. 连通性"
ping -c1 -W2 10.20.98.212 >/dev/null && echo "robot UP" || { echo "robot DOWN"; exit 1; }

say "1. 语音运行时（PortAudio + 模型 + voice 包）"
scp -q -r "$ROOT/voice" "$ROBOT:/home/agilex/tpose_assist/pose_runtime/" || echo "voice copy failed"
ssh "$ROBOT" 'echo 4dvlab-agx | sudo -S apt-get install -y libportaudio2 >/tmp/pa.log 2>&1; \
  cd /home/agilex/tpose_assist/pose_runtime && \
  ls ~/voice-models/*/ -d && \
  ~/voice-venv/bin/python -c "import sherpa_onnx, sounddevice; print(\"VOICE RUNTIME OK\")"'

say "2. 语音模型重整（若之前被拉平）"
scp -q "$ROOT/s3_ar/tidy_models_robot.sh" "$ROBOT:/tmp/" && ssh "$ROBOT" 'bash /tmp/tidy_models_robot.sh 2>&1 | tail -5'

say "3. s3_ar 工具链上传"
scp -q -r "$ROOT/s3_ar"/*.py "$ROBOT:/home/agilex/tpose_assist/pose_runtime/" || echo "s3_ar copy failed"

say "4. harness 增强（队列/票据/语音技能/几何升级）"
for f in queueing.py tickets.py skills.py person_3d.py skills_person.py; do
  scp -q "$ROOT/kimi-harness/$f" "$ROBOT:/home/agilex/tpose_assist/kimi_harness/" || echo "miss $f"
done
scp -q "$ROOT/kimi-harness/tools/ticket.py" "$ROBOT:/home/agilex/tpose_assist/kimi_harness/tools/" || echo "miss tools/ticket.py"
scp -q "$ROOT/kimi-harness/catalog_fragments/voice.json" "$ROBOT:/home/agilex/tpose_assist/kimi_harness/catalog_fragments/" || echo "miss voice.json"
ssh "$ROBOT" 'cd /home/agilex/tpose_assist/kimi_harness && python3 merge_catalog.py | tail -3 && ./stop.sh >/dev/null 2>&1; ./start.sh >/dev/null 2>&1; sleep 3; \
  curl -s localhost:8790/health; echo; curl -s localhost:8790/skills | python3 -c "import json,sys; print(len(json.load(sys.stdin)[\"catalog\"][\"skills\"]),\"skills\")"'

say "5. 验收：限速 / 臂 API 契约 / 语音合成 / 桥健康"
ssh "$ROBOT" 'cd /home/agilex/tpose_assist/pose_runtime && \
  curl -s localhost:8765/api/status | python3 -c "import json,sys; d=json.load(sys.stdin); L=d[\"limits\"]; print(\"limits:\", L[\"max_lin\"], L[\"max_ang\"], L[\"default_lin\"], L[\"default_ang\"]); print(\"chassis err:\", d[\"chassis\"][\"error_code\"])" ; \
  ~/voice-venv/bin/python - <<PY
import sys, os
sys.path.insert(0, "/home/agilex/tpose_assist/pose_runtime")
from voice.tts_say import Speaker
sp = Speaker()
print("TTS on robot:", sp.say("机器人已就位"))
PY
  curl -s localhost:8790/actions?since=0 | head -c 120; echo'

say "6. 5090：voice 包 + 代码同步"
sshpass -p "$PW" scp -q -r "$ROOT/voice" "$ROOT/s3_ar" "$G5090:~/agilex-coach/" && echo "5090 synced"
sshpass -p "$PW" ssh "$G5090" 'cd ~/agilex-coach && (setsid nohup python3 -m http.server 8899 --bind 0.0.0.0 --directory ~/voice-models >/tmp/vmodels_http.log 2>&1 </dev/null &); sleep 2; curl -s -o /dev/null -w "5090 models http: %{http_code}\n" http://127.0.0.1:8899/'

say "done"
