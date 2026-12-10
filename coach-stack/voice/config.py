#!/usr/bin/env python3
"""语音链配置：模型路径解析 + 全部门槛值集中（research-E §1.3 / §3.4）。

原则：所有会“调”的数字只写在这里，其余模块不出现魔法数。
模型目录默认指向 WSL 内的 ~/voice-models（Windows 侧按 UNC 挂载访问），
可用环境变量 VOICE_MODEL_DIR 覆盖；构造函数也允许显式传 model_dir。
"""
import os

# Windows 访问 WSL 的默认挂载形态；Linux 上可直接改成 /home/azuma/voice-models
DEFAULT_MODEL_DIR = "//wsl.localhost/Ubuntu/home/azuma/voice-models"

# --- 端点检测（R1）：句内 <=0.8 s 不算说完，>1.2 s 且语义完整才算 ----------
ENDPOINT_SILENCE = 1.0          # rule2：有语音时的句末静音（教练场景 1.0 s）
ENDPOINT_SILENCE_RULE1 = 2.4    # rule1：从未检测到语音时的静音
ENDPOINT_MIN_UTTERANCE = 20     # rule3：最短 utterance 长度（帧）
UTTERANCE_HOLD_SILENCE = 0.8    # 短于这个静音不算说完
UTTERANCE_END_SILENCE = 1.2     # 长于这个静音才可能算说完

# --- KWS 求停（R3）---------------------------------------------------------
KWS_THRESHOLD = 0.25
KWS_SCORE = 1.5
KWS_PHRASES = ("停", "别动", "等一下")
FORBIDDEN_WORDS = ("停", "别动", "等一下")   # 禁词表：TTS 侧绝对禁播（R10）
STOP_WORDS = FORBIDDEN_WORDS + ("不对",)    # 求停识别：多一个“不对”（R3）

# --- 口令解析（耳朵，P5）---------------------------------------------------
# 步长上限是策略闸门：单条口令要求超过它就整条拒绝；技能自身更小的上限再夹一次。
COMMAND_MAX_STEP_M = 0.5          # 安全审查：距离 >0.5 m 直接拒绝
COMMAND_SKILL_STEP_M = 0.25       # drive_distance 的 catalog 上限
COMMAND_DEFAULT_STEP_M = 0.2      # “退后一点/往前走”的默认步长
COMMAND_APPROACH_STEP_M = 0.15    # 只说“靠近”时的默认步长
COMMAND_FUZZY_STEP_M = 0.1        # “一点点/稍微”的步长
COMMAND_SPEED_MPS = 0.08          # 底盘口令统一限速（catalog 0.03–0.12）
COMMAND_BUBBLE_M = 0.6            # 人体安全气泡半径
COMMAND_ARM_DELTA_DEG = 8.0       # 单次抬/放关节角（catalog 上限 10°）

# --- 教练出声节奏（R2/R6/R7/R8）--------------------------------------------
MIN_GAP_BETWEEN_HINTS = 4.0
MAX_CHARS_PER_SENTENCE = 14
MAX_SENTENCES_PER_HINT = 2
ANNOUNCE_PREFIX = "我说一句"

# --- 音频 / 归属（R5）------------------------------------------------------
SR = 16000
ECHO_GUARD_MS = 250
NEAR_FIELD_RATIO = 0.6
STOP_LATENCY_BUDGET_MS = 300
OUTPUT_BLOCKSIZE = 512
INPUT_BLOCKSIZE = 512

# --- TTS 模型选择（中文 / 中英双语）----------------------------------------
# auto: 有双语模型就用双语，否则退回中文；melo: 强制双语；zh: 强制中文；
# split: 纯中文句子用中文模型，含拉丁字母的句子用双语模型。
TTS_VARIANT = os.environ.get("VOICE_TTS_VARIANT", "auto")
TTS_DIR_ZH = "tts-zh"
TTS_DIR_MELO = "tts-melo-zh_en"
# 两个模型的输出电平差很多（实测峰值：中文 0.43，MeloTTS 0.18），按引擎补增益
TTS_GAIN_ZH = float(os.environ.get("VOICE_TTS_GAIN_ZH", "1.0"))
TTS_GAIN_MELO = float(os.environ.get("VOICE_TTS_GAIN_MELO", "3.0"))

ADDRESS_WORDS = ("机器人", "教练")
BACKCHANNEL_WORDS = frozenset((
    "嗯", "嗯嗯", "对", "对对", "好", "好的", "好嘞", "行", "行的",
    "ok", "okay", "yes",
))


def resolve_model_dir(model_dir=None):
    """解析模型根目录：显式参数 > VOICE_MODEL_DIR > 默认 WSL 挂载路径。"""
    path = model_dir or os.environ.get("VOICE_MODEL_DIR") or DEFAULT_MODEL_DIR
    return os.path.abspath(os.path.expanduser(path))


def _first(root, names):
    """在 root 下按顺序找第一个存在的文件；都不存在时返回首选路径（供报错）。"""
    for name in names:
        path = os.path.join(root, name)
        if os.path.isfile(path):
            return path
    return os.path.join(root, names[0])


def model_paths(model_dir=None):
    """返回 ASR/TTS/KWS 三个模型目录及其文件路径（不检查目录是否存在）。"""
    root = resolve_model_dir(model_dir)
    asr_dir = os.path.join(root, "asr-zh")
    tts_dir = os.path.join(root, TTS_DIR_ZH)
    tts_melo_dir = os.path.join(root, TTS_DIR_MELO)
    kws_dir = os.environ.get("VOICE_KWS_DIR") or os.path.join(root, "kws-zh-en")

    return {
        "root": root,
        "asr_dir": asr_dir,
        "asr_tokens": _first(asr_dir, ("tokens.txt",)),
        "asr_encoder": _first(asr_dir, ("encoder.int8.onnx", "encoder.onnx")),
        "asr_decoder": _first(asr_dir, ("decoder.onnx", "decoder.int8.onnx")),
        "asr_joiner": _first(asr_dir, ("joiner.int8.onnx", "joiner.onnx")),
        "tts_dir": tts_dir,
        "tts_acoustic": _first(tts_dir, ("model.onnx", "model-steps-3.onnx",
                                         "acoustic_model.onnx")),
        "tts_vocoder": _first(tts_dir, ("vocos-22khz-univ.onnx",
                                        "vocoder.onnx")),
        "tts_lexicon": _first(tts_dir, ("lexicon.txt",)),
        "tts_tokens": _first(tts_dir, ("tokens.txt",)),
        "tts_zh_dir": tts_dir,
        "tts_zh_acoustic": _first(tts_dir, ("model.onnx", "model-steps-3.onnx",
                                            "acoustic_model.onnx")),
        "tts_zh_vocoder": _first(tts_dir, ("vocos-22khz-univ.onnx",
                                           "vocoder.onnx")),
        "tts_zh_lexicon": _first(tts_dir, ("lexicon.txt",)),
        "tts_zh_tokens": _first(tts_dir, ("tokens.txt",)),
        "tts_melo_dir": tts_melo_dir,
        "tts_melo_model": _first(tts_melo_dir, ("model.onnx",)),
        "tts_melo_lexicon": _first(tts_melo_dir, ("lexicon.txt",)),
        "tts_melo_tokens": _first(tts_melo_dir, ("tokens.txt",)),
        "kws_dir": kws_dir,
        "kws_tokens": _first(kws_dir, ("tokens.txt",)),
        "kws_encoder": _first(kws_dir, (
            "encoder-epoch-13-avg-2-chunk-16-left-64.onnx",
            "encoder.onnx")),
        "kws_decoder": _first(kws_dir, (
            "decoder-epoch-13-avg-2-chunk-16-left-64.onnx",
            "decoder.onnx")),
        "kws_joiner": _first(kws_dir, (
            "joiner-epoch-13-avg-2-chunk-16-left-64.onnx",
            "joiner.onnx")),
        "kws_keywords": _first(kws_dir, ("keywords.txt",
                                         os.path.join("test_wavs",
                                                      "keywords.txt"))),
    }


def missing_files(paths, keys):
    """返回 paths 中 keys 对应且不存在的文件列表（用于加载前给出可读报错）。"""
    return [paths[k] for k in keys if not os.path.isfile(paths[k])]


class VoiceConfig:
    """一次语音会话的全部门槛值；字段名与 readonly 属性一一对应。"""

    def __init__(self, model_dir=None, **overrides):
        self.model_dir = resolve_model_dir(model_dir)
        self.endpoint_silence = ENDPOINT_SILENCE
        self.endpoint_silence_rule1 = ENDPOINT_SILENCE_RULE1
        self.endpoint_min_utterance = ENDPOINT_MIN_UTTERANCE
        self.kws_threshold = KWS_THRESHOLD
        self.kws_score = KWS_SCORE
        self.kws_phrases = KWS_PHRASES
        self.min_gap_between_hints = MIN_GAP_BETWEEN_HINTS
        self.stop_latency_budget_ms = STOP_LATENCY_BUDGET_MS
        self.echo_guard_ms = ECHO_GUARD_MS
        self.near_field_ratio = NEAR_FIELD_RATIO
        self.max_chars_per_sentence = MAX_CHARS_PER_SENTENCE
        self.max_sentences_per_hint = MAX_SENTENCES_PER_HINT
        self.announce_prefix = ANNOUNCE_PREFIX
        self.tts_variant = os.environ.get("VOICE_TTS_VARIANT", TTS_VARIANT)
        self.tts_gain_zh = TTS_GAIN_ZH
        self.tts_gain_melo = TTS_GAIN_MELO
        self.forbidden_words = FORBIDDEN_WORDS
        self.stop_words = STOP_WORDS
        self.address_words = ADDRESS_WORDS
        self.backchannel_words = BACKCHANNEL_WORDS
        self.sr = SR
        self.output_blocksize = OUTPUT_BLOCKSIZE
        self.input_blocksize = INPUT_BLOCKSIZE
        self.student_name = overrides.pop("student_name", None)
        for key, value in overrides.items():
            if not hasattr(self, key):
                raise ValueError("未知配置项: %s" % key)
            setattr(self, key, value)

    @property
    def paths(self):
        """模型文件路径字典（每次访问按当前 model_dir 重新解析）。"""
        return model_paths(self.model_dir)
