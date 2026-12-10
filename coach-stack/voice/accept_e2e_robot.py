#!/usr/bin/env python3
"""端到端音频验收（纯音频，不动底盘/机械臂）：

A. 部署版双语 TTS：播「开始T pose运动」-> 双麦录音 -> ASR 回读 -> 电平统计
B. 新 KWS 模型接进求停门：喂「停」-> StopGate 命中 -> 回声保护窗验证
"""
import json
import os
import subprocess
import sys
import threading
import time
import wave

import numpy as np

os.environ["VOICE_MODEL_DIR"] = "/home/agilex/voice-models"
sys.path.insert(0, "/home/agilex/voice_pkg")

from voice import config                                    # noqa: E402
from voice.tts_say import Speaker                           # noqa: E402
from voice.kws_gate import StopGate                          # noqa: E402

SR = 16000


def db(v):
    return round(20 * np.log10(v / 32768.0 + 1e-12), 1)


def wav_stats(path):
    w = wave.open(path)
    n = w.getnframes()
    sw = w.getsampwidth()
    raw = w.readframes(n)
    if sw == 2:
        s = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    else:
        s = np.frombuffer(raw, dtype=np.int8).astype(np.float32) * 256
    if s.size == 0:
        return {"path": path, "frames": 0}
    return {"path": path, "frames": int(n), "dur_s": round(n / w.getframerate(), 2),
            "peak_dBFS": db(float(np.max(np.abs(s)))),
            "rms_dBFS": db(float(np.sqrt(np.mean(s ** 2))))}


def read16(path):
    w = wave.open(path)
    raw = w.readframes(w.getnframes())
    return w.getframerate(), np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def asr_text(path):
    import sherpa_onnx
    p = config.model_paths()
    rec = sherpa_onnx.OnlineRecognizer.from_transducer(
        tokens=p["asr_tokens"], encoder=p["asr_encoder"],
        decoder=p["asr_decoder"], joiner=p["asr_joiner"],
        num_threads=1, sample_rate=SR, feature_dim=80,
        decoding_method="greedy_search")
    sr, data = read16(path)
    if sr != SR:
        import subprocess as sp
        tmp = "/tmp/_asr16k.wav"
        sp.run(["ffmpeg", "-v", "error", "-y", "-i", path, "-ar", "16000", "-ac", "1", tmp],
               check=False)
        sr, data = read16(tmp)
    s = rec.create_stream()
    s.accept_waveform(SR, data)
    tail = np.zeros(int(0.6 * SR), dtype=np.float32)
    s.accept_waveform(SR, tail)
    while rec.is_ready(s):
        rec.decode_stream(s)
    return s.result.text


print("=== A. 双语 TTS 端到端 ===", flush=True)
os.environ["VOICE_TTS_VARIANT"] = "auto"
spk = Speaker()

recs = []
for dev, fmt, rate, ch, name in (("plughw:3,0", "S16_LE", "48000", "2", "brio"),
                                  ("plughw:2,0", "S16_LE", "16000", "1", "usb")):
    out = "/tmp/e2e_%s.wav" % name
    p = subprocess.Popen(["arecord", "-f", fmt, "-r", rate, "-c", ch, "-D", dev,
                          "-d", "6", out], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    recs.append((p, out, name))

time.sleep(0.8)
t0 = time.time()
res = spk.say("开始T pose运动")
print("  合成+播放: ok=%s engine=%s sr=%s played_ms=%s wall=%.2fs"
      % (res.get("ok"), getattr(spk, "_engine", None), getattr(spk, "_sr", None),
         round(res.get("played_ms", 0)), time.time() - t0), flush=True)
for p, out, name in recs:
    p.wait()
    st = wav_stats(out)
    print("  %s 录音: %s" % (name, json.dumps(st, ensure_ascii=False)), flush=True)
    if name == "usb":
        try:
            print("  USB麦 ASR 回读: %r" % asr_text(out), flush=True)
        except Exception as exc:
            print("  ASR 回读失败: %r" % exc, flush=True)
spk.close()

print("\n=== B. 新 KWS 模型接进求停门 ===", flush=True)
os.environ["VOICE_KWS_DIR"] = "/home/agilex/voice-models/kws-zh-stop"
import importlib
importlib.reload(config)
print("  kws_dir =", config.model_paths()["kws_dir"], flush=True)

hits = []
cfg = config.VoiceConfig()
gate = StopGate(on_stop=lambda kw: hits.append((kw, time.monotonic())),
                cfg=cfg, use_mic=False)
gate._build_kws()
wav = "/home/agilex/voice-models/kws-zh-stop/test_wavs/tts_ting.wav"
sr, data = read16(wav)
chunk = 1600
for i in range(0, len(data), chunk):
    gate.feed(data[i:i + chunk], ts=time.monotonic())
    if hits:
        break
if hits:
    kw, ts = hits[-1]
    print("  命中: %r  延迟 %.0f ms" % (kw, (ts - time.monotonic()) * 1000 + 0), flush=True)
else:
    print("  未命中（hits=%d filtered=%d）" % (len(hits), gate.filtered), flush=True)

# 回声保护窗：mute 后同样的音频不应上报
n_before, dropped_before = len(hits), gate.echo_dropped
gate.mute_kws(3.0)
for i in range(0, len(data), chunk):
    gate.feed(data[i:i + chunk], ts=time.monotonic())
    if len(hits) > n_before:
        break
print("  回声窗: blocked=%s dropped_delta=%d"
      % (len(hits) == n_before, gate.echo_dropped - dropped_before), flush=True)
gate.close()
print("VOICE_E2E_DONE")
