#!/usr/bin/env python3
"""AgileX 中文语音链（流式 ASR / 可中断 TTS / KWS 求停 / 教练规则）。

子模块按需导入，`import voice` 不会加载 sherpa-onnx 或 sounddevice：

    from voice.config import VoiceConfig
    from voice.asr_stream import ASRStream
    from voice.tts_say import Speaker
    from voice.kws_gate import StopGate
    from voice.coach_voice import VoiceCoach, CoachRules
    from voice.trace_hooks import TraceHooks
    from voice.announcer import Announcer
    from voice.commands import CommandParser, parse_command
"""

__version__ = "0.1.0"

__all__ = [
    "ASRStream", "VoiceCoach", "CoachRules", "Speaker", "StopGate",
    "EchoGuard", "VoiceConfig", "TraceHooks", "Announcer", "LevelPolicy",
    "AnnounceConfig", "CommandParser", "parse_command",
]

_LAZY = {
    "ASRStream": ("voice.asr_stream", "ASRStream"),
    "VoiceCoach": ("voice.coach_voice", "VoiceCoach"),
    "CoachRules": ("voice.coach_voice", "CoachRules"),
    "Speaker": ("voice.tts_say", "Speaker"),
    "StopGate": ("voice.kws_gate", "StopGate"),
    "EchoGuard": ("voice.kws_gate", "EchoGuard"),
    "VoiceConfig": ("voice.config", "VoiceConfig"),
    "TraceHooks": ("voice.trace_hooks", "TraceHooks"),
    "Announcer": ("voice.announcer", "Announcer"),
    "LevelPolicy": ("voice.levels", "LevelPolicy"),
    "AnnounceConfig": ("voice.levels", "AnnounceConfig"),
    "CommandParser": ("voice.commands", "CommandParser"),
    "parse_command": ("voice.commands", "parse_command"),
}


def __getattr__(name):
    if name not in _LAZY:
        raise AttributeError("module %r has no attribute %r" % (__name__, name))
    module_name, attr = _LAZY[name]
    import importlib
    return getattr(importlib.import_module(module_name), attr)
