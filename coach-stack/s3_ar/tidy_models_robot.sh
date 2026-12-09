#!/bin/bash
# On the robot: tidy the fetched models into the three expected folders and
# make PortAudio available for sounddevice.
set -x
cd ~/voice-models || exit 1
mkdir -p asr-zh tts-zh kws-zh-en
# ASR
for f in encoder.int8.onnx decoder.onnx joiner.int8.onnx tokens.txt; do
  [ -f "$f" ] && mv -f "$f" asr-zh/ 2>/dev/null
done
# TTS
for f in model-steps-3.onnx vocos-22khz-univ.onnx lexicon.txt tokens.txt \
         phone.fst date.fst number.fst dict en.phone README.md; do
  [ -f "$f" ] && mv -f "$f" tts-zh/ 2>/dev/null
done
# KWS
for f in encoder-epoch-13-avg-2-chunk-16-left-64.int8.onnx \
         decoder-epoch-13-avg-2-chunk-16-left-64.onnx \
         joiner-epoch-13-avg-2-chunk-16-left-64.int8.onnx tokens.txt \
         en.phone phone.fst; do
  [ -f "$f" ] && mv -f "$f" kws-zh-en/ 2>/dev/null
done
du -sh asr-zh tts-zh kws-zh-en
echo 4dvlab-agx | sudo -S apt-get install -y libportaudio2 > /tmp/portaudio.log 2>&1
tail -2 /tmp/portaudio.log
~/voice-venv/bin/python -c "import sherpa_onnx, sounddevice; print('ROBOT VOICE RUNTIME OK')"
