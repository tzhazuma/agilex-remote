#!/bin/bash
# On the robot: pull the voice models from the 5090 and install the runtime.
set -x
mkdir -p ~/voice-models && cd ~/voice-models || exit 1
for d in asr-zh tts-zh kws-zh-en; do
  wget -q -r -np -nH --cut-dirs=1 -P . "http://10.19.138.149:8899/$d/" && echo "got $d"
done
du -sh ~/voice-models/*
ls ~/voice-models/tts-zh | head
python3 -m venv ~/voice-venv 2>/dev/null
~/voice-venv/bin/pip install -q -i https://pypi.tuna.tsinghua.edu.cn/simple \
    sherpa-onnx sounddevice numpy 2>&1 | tail -3
~/voice-venv/bin/python -c "import sherpa_onnx, sounddevice; print('ROBOT VOICE RUNTIME OK')"
