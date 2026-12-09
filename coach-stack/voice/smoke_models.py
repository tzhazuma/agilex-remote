#!/usr/bin/env python3
"""Smoke-test the three voice models on this machine (load + one inference)."""
import glob
import os
import sys
import time
import wave

import numpy as np
import sherpa_onnx

VM = os.path.expanduser("~/voice-models")


def load_wav(path):
    with wave.open(path, "rb") as f:
        sr = f.getframerate()
        data = f.readframes(f.getnframes())
    x = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
    return sr, x


def test_asr():
    d = os.path.join(VM, "asr-zh")
    rec = sherpa_onnx.OnlineRecognizer.from_transducer(
        tokens=os.path.join(d, "tokens.txt"),
        encoder=os.path.join(d, "encoder.int8.onnx"),
        decoder=os.path.join(d, "decoder.onnx"),
        joiner=os.path.join(d, "joiner.int8.onnx"),
        num_threads=2, sample_rate=16000, feature_dim=80,
        decoding_method="greedy_search")
    wav = sorted(glob.glob(os.path.join(d, "test_wavs", "*.wav")))[0]
    sr, x = load_wav(wav)
    assert sr == 16000, sr
    s = rec.create_stream()
    t0 = time.time()
    s.accept_waveform(16000, x)
    while rec.is_ready(s):
        rec.decode_stream(s)
    text = rec.get_result(s)
    dur = len(x) / 16000.0
    el = time.time() - t0
    print("ASR  OK  %.2fs audio -> %.3fs  (RTF %.2f)  text=%r"
          % (dur, el, el / dur, text))


def test_tts():
    d = os.path.join(VM, "tts-zh")
    cfg = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            matcha=sherpa_onnx.OfflineTtsMatchaModelConfig(
                acoustic_model=os.path.join(d, "model-steps-3.onnx"),
                vocoder=os.path.join(d, "vocos-22khz-univ.onnx"),
                lexicon=os.path.join(d, "lexicon.txt"),
                tokens=os.path.join(d, "tokens.txt")),
            num_threads=2, provider="cpu"),
        max_num_sentences=1)
    tts = sherpa_onnx.OfflineTts(cfg)
    t0 = time.time()
    audio = tts.generate("膝盖再打开一点。")
    el = time.time() - t0
    dur = len(audio.samples) / audio.sample_rate
    print("TTS  OK  %.2fs to synth %.2fs audio (sr=%d)"
          % (el, dur, audio.sample_rate))


def test_kws():
    d = os.path.join(VM, "kws-zh-en")
    enc = os.path.join(d, "encoder-epoch-13-avg-2-chunk-16-left-64.int8.onnx")
    dec = os.path.join(d, "decoder-epoch-13-avg-2-chunk-16-left-64.onnx")
    joi = os.path.join(d, "joiner-epoch-13-avg-2-chunk-16-left-64.int8.onnx")
    kws = sherpa_onnx.KeywordSpotter(
        tokens=os.path.join(d, "tokens.txt"),
        encoder=enc, decoder=dec, joiner=joi,
        num_threads=1, provider="cpu",
        keywords_file=os.path.join(d, "test_wavs", "keywords.txt"),
        keywords_score=1.5, keywords_threshold=0.25)
    s = kws.create_stream()
    print("KWS  OK  loaded (stream created: %s)" % (s is not None))


if __name__ == "__main__":
    ok = True
    for fn in (test_asr, test_tts, test_kws):
        try:
            fn()
        except Exception as exc:
            ok = False
            print("%s FAILED: %r" % (fn.__name__, exc))
    sys.exit(0 if ok else 1)
