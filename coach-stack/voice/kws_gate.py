#!/usr/bin/env python3
"""KWS 求停门（3M 中英关键词模型，research-E §1.3C）。

- 白名单监听“停 / 别动 / 等一下”（kws_threshold 默认 0.25）；
- 回声保护窗：TTS 每小句起播后 echo_guard_ms（250 ms）内忽略 KWS 命中；
- mute_kws(seconds) 供 Speaker 起播时调用；构造与 import 都不加载模型。

用法：
    gate = StopGate(on_stop=lambda kw: print("用户求停:", kw))
    gate.start()
    gate.mute_kws()               # TTS 起播
    ...
    gate.close()
离线测试/回放：
    gate.feed(chunk, ts=time.monotonic())
"""
import queue
import threading
import time

from . import config


class EchoGuard:
    """回声保护窗：TTS 起播后的静默期内拒绝 KWS 命中。"""

    def __init__(self, guard_ms=None, clock=None):
        guard_ms = config.ECHO_GUARD_MS if guard_ms is None else guard_ms
        self.guard_s = float(guard_ms) / 1000.0
        self._clock = clock or time.monotonic
        self._muted_until = float("-inf")

    def mute(self, seconds=None):
        """静默一段时间（默认一个 echo_guard_ms）；返回静默截止时刻。"""
        duration = self.guard_s if seconds is None else float(seconds)
        until = self._clock() + max(0.0, duration)
        if until > self._muted_until:
            self._muted_until = until
        return self._muted_until

    def muted(self, ts=None):
        ts = self._clock() if ts is None else ts
        return ts < self._muted_until

    def allow(self, ts=None):
        return not self.muted(ts)

    @property
    def muted_until(self):
        return self._muted_until


class StopGate(threading.Thread):
    """常驻 KWS 监听线程；命中白名单词时回调 on_stop(kw)。"""

    def __init__(self, on_stop, cfg=None, echo_guard=None, use_mic=True,
                 input_blocksize=None, clock=None):
        super().__init__(daemon=True, name="voice-stop-gate")
        self.cfg = cfg or config.VoiceConfig()
        self.paths = self.cfg.paths
        self.on_stop = on_stop
        self.use_mic = use_mic
        self.input_blocksize = input_blocksize or self.cfg.input_blocksize
        self._clock = clock or time.monotonic
        self.echo = echo_guard or EchoGuard(self.cfg.echo_guard_ms,
                                            clock=self._clock)

        self._q = queue.Queue()
        self._kws = None
        self._stream = None
        self._closed = threading.Event()
        self.hits = 0
        self.echo_dropped = 0
        self.filtered = 0

    # ------------------------------------------------------------ 回声/命中
    def mute_kws(self, seconds=None):
        """TTS 起播时调用：在 echo_guard_ms 内屏蔽自触发。"""
        return self.echo.mute(seconds)

    def _handle(self, kw, ts=None):
        """处理一次 KWS 结果；返回是否真正上报（回声窗内丢弃）。"""
        if not kw:
            return False
        phrases = getattr(self.cfg, "kws_phrases", None)
        if phrases and kw not in phrases:
            # 模型可能命中非求停词（例如模型自带的人名关键词），只放行白名单
            self.filtered += 1
            return False
        ts = self._clock() if ts is None else ts
        if not self.echo.allow(ts):
            self.echo_dropped += 1
            return False
        self.hits += 1
        self.on_stop(kw)
        return True

    # ------------------------------------------------------------ 模型加载
    def _build_kws(self):
        if self._kws is not None:
            return
        missing = config.missing_files(self.paths, (
            "kws_tokens", "kws_encoder", "kws_decoder", "kws_joiner",
            "kws_keywords"))
        if missing:
            raise FileNotFoundError(
                "缺少 KWS 模型文件：%s（检查 VOICE_MODEL_DIR/ model_dir 是否指向 "
                "%s）" % ("，".join(missing), self.cfg.model_dir))
        import sherpa_onnx

        self._kws = sherpa_onnx.KeywordSpotter(
            tokens=self.paths["kws_tokens"],
            encoder=self.paths["kws_encoder"],
            decoder=self.paths["kws_decoder"],
            joiner=self.paths["kws_joiner"],
            num_threads=1,
            provider="cpu",
            keywords_score=self.cfg.kws_score,
            keywords_threshold=self.cfg.kws_threshold,
            keywords_file=self.paths["kws_keywords"],
        )
        self._stream = self._kws.create_stream()

    def _accept(self, chunk, ts=None):
        """灌一段波形并解码；返回最后一次命中的关键词（或 None）。"""
        import numpy as np

        if self._kws is None:
            self._build_kws()
        stream = self._stream
        stream.accept_waveform(self.cfg.sr,
                               np.asarray(chunk, dtype=np.float32).reshape(-1))
        hit = None
        while self._kws.is_ready(stream):
            self._kws.decode_stream(stream)
            result = self._kws.get_result(stream)
            if result and result.strip():
                hit = result
                # sherpa-onnx 2.x 的 KeywordSpotter 用 reset_stream()，旧版是 reset()
                reset = (getattr(self._kws, "reset_stream", None)
                         or getattr(self._kws, "reset", None))
                if reset is not None:
                    reset(stream)
                else:
                    self._stream = self._kws.create_stream()
                if self._handle(result, ts):
                    break
        return hit

    def feed(self, chunk, ts=None):
        """离线灌音频（测试/回放）：线程未启动时同步解码，避免静默排队。"""
        ts = self._clock() if ts is None else ts
        if self.is_alive():
            self._q.put((ts, chunk))
            return None
        return self._accept(chunk, ts)

    # ------------------------------------------------------------ 麦克风线程
    def _mic_cb(self, indata, frames, t, status):
        # inputBufferAdcTime 是采集时刻，用于回声窗判定
        self._q.put((t.inputBufferAdcTime, indata[:, 0].copy()))

    def _run(self):
        import sounddevice as sd

        self._build_kws()
        if self.use_mic:
            with sd.InputStream(samplerate=self.cfg.sr, channels=1,
                                dtype="float32",
                                blocksize=self.input_blocksize,
                                callback=self._mic_cb):
                self._loop()
        else:
            self._loop()

    def _loop(self):
        while not self._closed.is_set():
            try:
                ts, chunk = self._q.get(timeout=0.1)
            except queue.Empty:
                continue
            self._accept(chunk, ts)

    def run(self):
        self._run()

    def start(self):
        """在主线程预加载 KWS，模型缺失能在 start() 直接抛出而不是沉在线程里。"""
        self._build_kws()
        super().start()
        return self

    def close(self):
        self._closed.set()
        if self.is_alive():
            self.join(timeout=2.0)
