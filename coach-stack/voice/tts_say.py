#!/usr/bin/env python3
"""可中断的中文 TTS（matcha-icefall-zh-baker，research-E §1.3B）。

设计要点（R6/R10）：
- 文本先切成 <=14 字的小句，中止粒度就是一个小句；
- abort() 在“当前小句”内静音：清空待播队列 + 让 generate 回调返回 0；
- 禁词断言：文本含“停/别动/等一下”一律拒播并返回错误（无 AEC，防自触发）。

用法：
    spk = Speaker()
    ret = spk.say("膝盖再打开一点。")        # {"ok": True, "phrases": [...], ...}
    spk.abort()                              # 用户求停 -> 立即静音
禁词：
    spk.say("停一下")   # -> {"ok": False, "error": "forbidden_text", ...}
"""
import queue
import re
import threading
import time

from . import config

_SENTENCE_SPLIT = re.compile(r"(?<=[，。！？、；,.!?;：:])")
_LATIN = re.compile(r"[A-Za-z]")

_MELO_KEYS = ("tts_melo_model", "tts_melo_lexicon", "tts_melo_tokens")
_ZH_KEYS = ("tts_zh_acoustic", "tts_zh_vocoder", "tts_zh_lexicon", "tts_zh_tokens")


def _melo_available(paths):
    """双语模型是否可用（文件齐备）；不可用时一律退回中文模型。"""
    return not config.missing_files(paths, _MELO_KEYS)


class TriggerWordError(ValueError):
    """播报文本含 TTS 禁词（停/别动/等一下），按 R10 必须拒播。"""

    def __init__(self, text, hits):
        self.text = text
        self.hits = tuple(hits)
        super().__init__("播报文本含禁词 %s：%s" % (self.hits, text))


def find_forbidden(text, words=None):
    """返回文本中命中的禁词列表，保持配置顺序。"""
    words = words or config.FORBIDDEN_WORDS
    text = "" if text is None else str(text)
    return [w for w in words if w in text]


def assert_no_trigger(text, words=None):
    """禁词断言：命中即抛 TriggerWordError（R10）。"""
    hits = find_forbidden(text, words)
    if hits:
        raise TriggerWordError(text, hits)


def _split(text, max_len=None):
    """按标点切短句，并保证每句 <= max_len 字（超长句硬切）。"""
    max_len = max_len or config.MAX_CHARS_PER_SENTENCE
    text = "" if text is None else str(text).strip()
    if not text:
        return []

    parts = [p.strip() for p in _SENTENCE_SPLIT.split(text) if p.strip()]
    out, cur = [], ""
    for part in parts:
        while len(part) > max_len:
            if cur:
                out.append(cur)
                cur = ""
            out.append(part[:max_len])
            part = part[max_len:]
        if not part:
            continue
        if cur and len(cur) + len(part) > max_len:
            out.append(cur)
            cur = part
        else:
            cur += part
    if cur:
        out.append(cur)
    return out


class Speaker:
    """半双工可中断播放器；构造时不加载模型，首句 say() 时才初始化。"""

    def __init__(self, cfg=None, on_phrase_start=None):
        self.cfg = cfg or config.VoiceConfig()
        self.paths = self.cfg.paths
        self.on_phrase_start = on_phrase_start

        self._tts = None
        self._engine = None
        self._gain = 1.0       # "zh" / "melo"
        self._engines = {}        # 每种引擎只建一次（split 模式会同时用到两种）
        self._out = None
        self._out_sr = None
        self._np = None
        self._sr = None
        self._q = queue.Queue()
        self._stop = threading.Event()
        self._cur = None          # 当前小句的 float32 波形
        self._pos = 0
        self._playing = False
        self.last_abort_ts = None
        self.last_phrase = None

    # ------------------------------------------------------------ 初始化
    def _build_engine(self, kind):
        """按引擎类型建 sherpa-onnx OfflineTts；melo=VITS 双语，zh=Matcha 中文。"""
        import sherpa_onnx

        if kind == "melo":
            missing = config.missing_files(self.paths, _MELO_KEYS)
            if missing:
                raise FileNotFoundError(
                    "缺少双语 TTS 模型文件：%s（检查 VOICE_MODEL_DIR/ model_dir 是否指向 "
                    "%s）" % ("，".join(missing), self.cfg.model_dir))
            model_cfg = sherpa_onnx.OfflineTtsModelConfig(
                vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                    model=self.paths["tts_melo_model"],
                    lexicon=self.paths["tts_melo_lexicon"],
                    tokens=self.paths["tts_melo_tokens"],
                ),
                num_threads=2,
                provider="cpu",
            )
        else:
            missing = config.missing_files(self.paths, _ZH_KEYS)
            if missing:
                raise FileNotFoundError(
                    "缺少 TTS 模型文件：%s（检查 VOICE_MODEL_DIR/ model_dir 是否指向 "
                    "%s）" % ("，".join(missing), self.cfg.model_dir))
            model_cfg = sherpa_onnx.OfflineTtsModelConfig(
                matcha=sherpa_onnx.OfflineTtsMatchaModelConfig(
                    acoustic_model=self.paths["tts_zh_acoustic"],
                    vocoder=self.paths["tts_zh_vocoder"],
                    lexicon=self.paths["tts_zh_lexicon"],
                    tokens=self.paths["tts_zh_tokens"],
                ),
                num_threads=2,
                provider="cpu",
            )

        tts_cfg = sherpa_onnx.OfflineTtsConfig(
            model=model_cfg,
            rule_fsts="",          # 需要念数字时填 phone.fst,date.fst,number.fst
            max_num_sentences=1,   # 关键：一句一块，才能尽早出首帧
        )
        return sherpa_onnx.OfflineTts(tts_cfg)

    def _engine_for(self, phrase):
        """按文本选择引擎：双语模型优先；缺失或含英文时按配置回退中文。"""
        want = str(getattr(self.cfg, "tts_variant", "auto"))
        if want == "zh":
            kind = "zh"
        elif want == "melo":
            kind = "melo"
        elif want == "split" and not _LATIN.search(phrase):
            kind = "zh"
        else:                      # auto / split(含拉丁字母)
            kind = "melo" if _melo_available(self.paths) else "zh"
        if kind == "melo" and not _melo_available(self.paths):
            kind = "zh"            # 模型没拷全：静默退回中文，不让链路挂掉

        tts = self._engines.get(kind)
        if tts is None:
            try:
                tts = self._build_engine(kind)
            except Exception:
                if kind != "melo":
                    raise
                tts = self._build_engine("zh")   # 双语模型加载失败 -> 中文模型
                kind = "zh"
            self._engines[kind] = tts
        self._gain = float(getattr(self.cfg, "tts_gain_melo" if kind == "melo"
                                   else "tts_gain_zh", 1.0))
        return kind, tts

    def _build_tts(self):
        """兼容旧调用：按配置预建一个引擎。"""
        kind, tts = self._engine_for("")
        self._engine, self._tts, self._sr = kind, tts, tts.sample_rate
        return tts

    def _play_cb(self, outdata, frames, t, status):
        buf = outdata[:, 0]
        buf.fill(0.0)
        n = 0
        while n < frames:
            cur = self._cur        # 先取本地引用，避免 abort 清空时竞态
            if cur is None or self._pos >= len(cur):
                try:
                    self._cur = self._q.get_nowait()
                    self._pos = 0
                except queue.Empty:
                    break
            else:
                k = min(frames - n, len(cur) - self._pos)
                buf[n:n + k] = cur[self._pos:self._pos + k]
                self._pos += k
                n += k

    def _ensure_output(self):
        """按当前模型采样率开输出流；两种模型采样率不同时自动重建。"""
        if self._out is not None and self._out_sr == self._sr:
            return
        import numpy as np
        import sounddevice as sd

        self._np = np
        if self._out is not None:      # split 模式：中文 22.05k / 双语 44.1k 切换
            try:
                self._out.stop()
                self._out.close()
            finally:
                self._out = None
        self._out = sd.OutputStream(samplerate=self._sr, channels=1,
                                    dtype="float32",
                                    blocksize=self.cfg.output_blocksize,
                                    callback=self._play_cb)
        self._out.start()
        self._out_sr = self._sr

    # ------------------------------------------------------------ 播放控制
    @property
    def is_playing(self):
        return self._playing

    def abort(self):
        """用户求停 / 安全门拒绝：清空队列与当前小句，立即静音。"""
        self._stop.set()
        self.last_abort_ts = time.monotonic()
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        self._cur = None
        self._pos = 0

    def _push(self, samples, progress):
        """sherpa-onnx 生成回调：返回 0 表示停止生成（官方约定）。"""
        if self._stop.is_set():
            return 0
        a = self._np.asarray(samples, dtype=self._np.float32)
        if self._gain != 1.0:                 # 双语模型电平偏低，按引擎补增益
            a = self._np.clip(a * self._gain, -1.0, 1.0)
        self._q.put(a)
        return 1

    def _generate(self, phrase):
        import sherpa_onnx

        try:
            gen = sherpa_onnx.GenerationConfig()
            gen.speed = 1.0
            self._tts.generate(phrase, gen, callback=self._push)
        except (AttributeError, TypeError):
            # 兼容只接受关键字参数的 sherpa-onnx 版本
            self._tts.generate(phrase, sid=0, speed=1.0,
                               callback=self._push)

    def _has_pending_audio(self):
        cur = self._cur
        return (not self._q.empty()) or (cur is not None
                                         and self._pos < len(cur))

    def say(self, text, interruptible=True):
        """播报一段文本，阻塞到播完或被 abort()；返回结果 dict（禁词/模型缺失体现在 ok 上）。"""
        hits = find_forbidden(text, self.cfg.forbidden_words)
        if hits:
            return {"ok": False, "error": "forbidden_text", "hits": hits,
                    "text": text, "phrases": [], "truncated": False,
                    "played_ms": 0.0}

        phrases = _split(text, self.cfg.max_chars_per_sentence)
        if not phrases:
            return {"ok": False, "error": "empty_text", "text": text,
                    "phrases": [], "truncated": False, "played_ms": 0.0}

        try:
            kind, tts = self._engine_for(phrases[0])
            self._engine, self._tts, self._sr = kind, tts, tts.sample_rate
            self._ensure_output()
        except Exception as exc:  # 模型/设备问题原样报给调用方
            return {"ok": False, "error": "init_failed", "detail": str(exc),
                    "text": text, "phrases": phrases, "truncated": False,
                    "played_ms": 0.0}

        self._stop.clear()
        self.last_abort_ts = None
        self._playing = True
        t0 = time.monotonic()
        try:
            for phrase in phrases:
                if self._stop.is_set():
                    break
                self.last_phrase = phrase
                if self.on_phrase_start:
                    self.on_phrase_start(phrase)
                if interruptible is False:
                    # 不可中断播报也照样禁词（R10 不因模式豁免）
                    assert_no_trigger(phrase, self.cfg.forbidden_words)
                kind, tts = self._engine_for(phrase)
                if kind != self._engine:
                    # 换模型前先把上一句的尾巴播完，避免切换采样率截断
                    while (not self._stop.is_set()
                           and self._has_pending_audio()):
                        time.sleep(0.005)
                    self._engine, self._tts = kind, tts
                    self._sr = tts.sample_rate
                    self._ensure_output()
                self._generate(phrase)
            # 生成通常快于实时：等播放队列排空，才能如实报告 truncated/played_ms
            while not self._stop.is_set() and self._has_pending_audio():
                time.sleep(0.005)
        finally:
            self._playing = False

        truncated = self._stop.is_set()
        return {"ok": True, "error": None, "hits": [], "text": text,
                "phrases": phrases, "truncated": truncated,
                "played_ms": (time.monotonic() - t0) * 1000.0}

    def close(self):
        self.abort()
        if self._out is not None:
            try:
                self._out.stop()
                self._out.close()
            finally:
                self._out = None
