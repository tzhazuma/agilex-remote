#!/usr/bin/env python3
"""回读已录到的语音（不重新播放）：BRIO 与 USB 两路各识别一次。"""
import os
import subprocess
import sys
import wave

import numpy as np

os.environ["VOICE_MODEL_DIR"] = "/home/agilex/voice-models"
sys.path.insert(0, "/home/agilex/voice_pkg")
import sherpa_onnx                                    # noqa: E402
from voice import config                               # noqa: E402

SR = 16000
p = config.model_paths()
rec = sherpa_onnx.OnlineRecognizer.from_transducer(
    tokens=p["asr_tokens"], encoder=p["asr_encoder"],
    decoder=p["asr_decoder"], joiner=p["asr_joiner"],
    num_threads=2, sample_rate=SR, feature_dim=80,
    decoding_method="greedy_search", enable_endpoint_detection=False)


def to16k(path):
    tmp = "/tmp/_rb16k.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", path,
                    "-ar", "16000", "-ac", "1", tmp], check=False)
    w = wave.open(tmp)
    raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


for path in ("/tmp/e2e_usb.wav", "/tmp/e2e_brio.wav"):
    data = to16k(path)
    s = rec.create_stream()
    s.accept_waveform(SR, data)
    s.accept_waveform(SR, np.zeros(8000, dtype=np.float32))
    s.input_finished()
    while rec.is_ready(s):
        rec.decode_stream(s)
    print("%-18s -> %r" % (os.path.basename(path), rec.get_result(s).strip()))
print("READBACK_DONE")
