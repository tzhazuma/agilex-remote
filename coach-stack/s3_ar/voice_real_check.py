#!/usr/bin/env python3
"""Real-model check of the voice stack on the machine that holds the models:
ASR transcribes a sample wav, TTS synthesises a coaching phrase.
"""
import os
import sys
import time
import wave

import numpy as np
import sherpa_onnx

VM = os.environ.get("VOICE_MODEL_DIR", os.path.expanduser("~/voice-models"))
ASR = os.path.join(VM, "asr-zh")
TTS = os.path.join(VM, "tts-zh")


def wav_read(path):
    with wave.open(path, "rb") as f:
        sr = f.getframerate()
        x = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16)
    return sr, x.astype(np.float32) / 32768.0


def asr_test():
    rec = sherpa_onnx.OnlineRecognizer.from_transducer(
        tokens=os.path.join(ASR, "tokens.txt"),
        encoder=os.path.join(ASR, "encoder.int8.onnx"),
        decoder=os.path.join(ASR, "decoder.onnx"),
        joiner=os.path.join(ASR, "joiner.int8.onnx"),
        num_threads=2, sample_rate=16000, feature_dim=80,
        decoding_method="greedy_search")
    wavs = sorted(f for f in os.listdir(os.path.join(ASR, "test_wavs"))
                  if f.endswith(".wav")) if os.path.isdir(os.path.join(ASR, "test_wavs")) else []
    if not wavs:
        print("ASR  no sample wavs - skipped")
        return
    path = os.path.join(ASR, "test_wavs", wavs[0])
    sr, x = wav_read(path)
    s = rec.create_stream()
    t0 = time.time()
    s.accept_waveform(sr, x)
    while rec.is_ready(s):
        rec.decode_stream(s)
    el = time.time() - t0
    dur = len(x) / sr
    print("ASR  %.2fs audio -> %.3fs (RTF %.2f) text=%r"
          % (dur, el, el / dur, rec.get_result(s)))


def tts_test():
    cfg = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            matcha=sherpa_onnx.OfflineTtsMatchaModelConfig(
                acoustic_model=os.path.join(TTS, "model-steps-3.onnx"),
                vocoder=os.path.join(TTS, "vocos-22khz-univ.onnx"),
                lexicon=os.path.join(TTS, "lexicon.txt"),
                tokens=os.path.join(TTS, "tokens.txt")),
            num_threads=2, provider="cpu"),
        max_num_sentences=1)
    tts = sherpa_onnx.OfflineTts(cfg)
    text = "膝盖再打开一点。"
    t0 = time.time()
    audio = tts.generate(text)
    el = time.time() - t0
    dur = len(audio.samples) / audio.sample_rate
    out = "/tmp/tts_phrase.wav"
    with wave.open(out, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(audio.sample_rate)
        f.writeframes(np.asarray(audio.samples, dtype=np.int16).tobytes())
    print("TTS  %r -> %.2fs audio in %.3fs (sr=%d) saved %s"
          % (text, dur, el, audio.sample_rate, out))


if __name__ == "__main__":
    asr_test()
    tts_test()
