#!/usr/bin/env python3
"""流式中文 ASR（streaming zipformer-zh int8）+ 端点检测（research-E §1.3A）。

设计要点：
- 端点规则 rule2 = endpoint_silence（默认 1.0 s），rule1/rule3 用官方推荐值；
- partial 每次文本变化就回调，final 在端点触发时回调；
- import 本模块不依赖 sherpa-onnx / sounddevice，模型与麦克风都在 start() 时按需加载。

用法：
    asr = ASRStream(on_partial=print, on_final=lambda t, ts: print(t))
    asr.start()      # 后台线程读麦克风
    ...
    asr.close()
离线灌音频（测试/回放）：
    ev = asr.feed(chunk)   # 返回 {"partial": str, "final": str or None}
"""
import queue
import threading
import time

from . import config


class ASRStream:
    """流式中文 ASR，支持麦克风实时输入与离线 feed 两种入口。"""

    def __init__(self, cfg=None, on_partial=None, on_final=None,
                 use_mic=True, input_blocksize=None):
        self.cfg = cfg or config.VoiceConfig()
        self.paths = self.cfg.paths
        self.on_partial = on_partial
        self.on_final = on_final
        self.use_mic = use_mic
        self.input_blocksize = input_blocksize or self.cfg.input_blocksize

        self._q = queue.Queue()
        self._recognizer = None
        self._stream = None
        self._last_partial = ""
        self._thread = None
        self._closed = threading.Event()

    # ------------------------------------------------------------ 模型加载
    def _build_recognizer(self):
        missing = config.missing_files(self.paths, (
            "asr_tokens", "asr_encoder", "asr_decoder", "asr_joiner"))
        if missing:
            raise FileNotFoundError(
                "缺少 ASR 模型文件：%s（检查 VOICE_MODEL_DIR/ model_dir 是否指向 "
                "%s）" % ("，".join(missing), self.cfg.model_dir))
        import sherpa_onnx

        return sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=self.paths["asr_tokens"],
            encoder=self.paths["asr_encoder"],
            decoder=self.paths["asr_decoder"],
            joiner=self.paths["asr_joiner"],
            num_threads=1,
            sample_rate=self.cfg.sr,
            feature_dim=80,
            decoding_method="greedy_search",
            enable_endpoint_detection=True,
            rule1_min_trailing_silence=self.cfg.endpoint_silence_rule1,
            rule2_min_trailing_silence=self.cfg.endpoint_silence,
            rule3_min_utterance_length=self.cfg.endpoint_min_utterance,
        )

    def _ensure_stream(self):
        if self._recognizer is None:
            self._recognizer = self._build_recognizer()
        if self._stream is None:
            self._stream = self._recognizer.create_stream()
        return self._stream

    # ------------------------------------------------------------ 解码核心
    def feed(self, samples):
        """灌入一段 float32 单声道波形，返回本次产生的 partial/final。

        返回 {"partial": 最新文本, "final": 端点时的整句文本或 None}。
        """
        import numpy as np

        stream = self._ensure_stream()
        chunk = np.asarray(samples, dtype=np.float32).reshape(-1)
        stream.accept_waveform(self.cfg.sr, chunk)

        while self._recognizer.is_ready(stream):
            self._recognizer.decode_stream(stream)

        result = self._recognizer.get_result(stream) or ""
        partial, final = "", None
        if result and result != self._last_partial:
            self._last_partial = result
            partial = result
            if self.on_partial:
                self.on_partial(result)

        if self._recognizer.is_endpoint(stream):
            final = result
            if final and self.on_final:
                self.on_final(final, time.time())
            self._recognizer.reset(stream)
            self._stream = self._recognizer.create_stream()
            self._last_partial = ""
        return {"partial": partial, "final": final}

    # ------------------------------------------------------------ 麦克风线程
    def _mic_cb(self, indata, frames, t, status):
        # sounddevice 回调必须尽快返回，只拷贝入队
        self._q.put(indata[:, 0].copy())

    def _run(self):
        import sounddevice as sd

        self._ensure_stream()
        with sd.InputStream(samplerate=self.cfg.sr, channels=1,
                            dtype="float32", blocksize=self.input_blocksize,
                            callback=self._mic_cb):
            while not self._closed.is_set():
                try:
                    chunk = self._q.get(timeout=0.1)
                except queue.Empty:
                    continue
                self.feed(chunk)

    def start(self):
        """启动后台采集/解码线程；模型缺失会在这里抛 FileNotFoundError。"""
        if self._thread and self._thread.is_alive():
            return self
        self._ensure_stream()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="voice-asr")
        self._thread.start()
        return self

    def close(self):
        self._closed.set()
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None
