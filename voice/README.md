# voice — AgileX 中文语音链

面向「真人健身教练」场景的语音包：流式中文 ASR、可中断 TTS、KWS 求停门、
R1-R10 教练规则引擎，以及与 `s3_ar/trace.py` 的过程记录对接。纯 Python，
依赖 **sherpa-onnx + sounddevice + numpy**（本目录不安装、不下载任何模型）。

调研依据：`research-E-语音姿态与过程记录调研.md` §1（模型/打断/代码草图）
与 §3.4（R1-R10）。

## 目录

| 文件 | 职责 |
|---|---|
| `config.py` | 模型路径解析（`VOICE_MODEL_DIR` 可覆盖）+ 全部门槛值集中 |
| `asr_stream.py` | streaming zipformer-zh int8，端点检测（rule2 = 1.0 s），partial/final 回调 |
| `tts_say.py` | matcha TTS，`Speaker.say()` 短句 ≤14 字、`abort()` 一句内静音、禁词拒播 |
| `kws_gate.py` | `StopGate` 线程监听“停/别动/等一下”，250 ms 回声保护窗，`mute_kws()` |
| `coach_voice.py` | `CoachRules`（纯逻辑）+ `VoiceCoach`（接线），R1-R10 决策 dict |
| `trace_hooks.py` | `TraceHooks`：utter/user_speech/stop_request/hint_decided 事件 |
| `tests/test_voice_offline.py` | 40 项纯逻辑测试，不需要模型/麦克风/扬声器 |

## 模型目录

默认（Windows 访问 WSL）：

```
//wsl.localhost/Ubuntu/home/azuma/voice-models/
├── asr-zh/     # tokens.txt, encoder.int8.onnx, decoder.onnx, joiner.int8.onnx
├── tts-zh/     # model.onnx, vocos-22khz-univ.onnx, lexicon.txt, tokens.txt
└── kws-zh-en/  # tokens.txt, encoder/decoder/joiner-*.onnx, keywords.txt
```

覆盖方式（任选其一，显式参数优先）：

```bash
# Linux 机载电脑
export VOICE_MODEL_DIR=$HOME/voice-models
# 或代码里
cfg = VoiceConfig(model_dir="/home/azuma/voice-models")
```

`config.model_paths()` 会在目录内按常见文件名回退查找（例如 `keywords.txt`
也接受 `test_wavs/keywords.txt`）；加载时缺文件会抛出带完整路径的
`FileNotFoundError`。

依赖（只写在代码里，请自行在目标机安装）：

```bash
pip install sherpa-onnx sounddevice numpy
```

## 最小接线

```python
from voice import VoiceConfig, ASRStream, Speaker, StopGate, VoiceCoach, TraceHooks

cfg = VoiceConfig()
speaker = Speaker(cfg)
tracer = TraceHooks.from_path("runs/trace.jsonl", ep="ep-0001")

coach = VoiceCoach(speaker=speaker, cfg=cfg, tracer=tracer,
                   on_freeze=lambda kw: robot.freeze_in_place())
asr = ASRStream(cfg, on_final=lambda text, ts: coach.on_user_speech(text))
coach.asr = asr
gate = StopGate(on_stop=coach.stop, cfg=cfg)   # 命中 -> abort + freeze + trace
coach.attach_gate(gate)                        # 同时接上 TTS 起播的 mute_kws
coach.start()

decision = coach.on_rep(rep_index=3, at_rep_boundary=True,
                        text="膝盖再打开一点", metric_id="knee_angle",
                        target_joint="knee")
# 用户说“停” -> StopGate 命中 -> coach.stop("停") -> abort + freeze + trace
```

`coach.on_rep()` 返回决策 dict，关键字段：

- `action`: `speak` / `suppress`
- `suppressed_by`: `not_rep_boundary` / `same_rep` / `min_gap` / `frozen` /
  `forbidden_text` / `no_text`
- `phrases`: 已按 ≤14 字切好的小句；`trimmed=True` 表示超过 2 句被截断
- `say`: 实际播报结果（`Speaker.say()` 的返回）

`coach.on_user_speech(text, attribution, cls, near_field_ratio)` 的 `action`：

- `stop`（最高优先级，abort + freeze）
- `presence`（短附和，仅更新 `rules.presence`）
- `yield`（学员正常说话，停止播报但**不**冻结）
- `respond`（旁人 + 寻址词 + 近场占优）
- `ignore`（旁人/归属不明/噪声，`suppressed_by` 给出原因）

## 打断语义

三档来自报告 §1.2：

1. **物理急停 / 遥操器**：安全底线，不经过本包；
2. **KWS 白名单**（本包 `StopGate`）：主路径，命中即 `abort()`；
   TTS 每小句起播时 `gate.mute_kws()` 拉 250 ms 回声保护窗；
3. **ASR 兜底**：`on_user_speech` 文本出现求停词也会走同一条减法旁路。

**硬约束**：sherpa-onnx 不含 AEC，本实现只能宣称“半双工可中断”。
TTS 侧禁词断言（`停/别动/等一下`）是防自触发的第一道闸门，不要把提示语写成
“先停一下”，改成“保持住 / 慢一点”。

## 验收指标（research-E §1.4）

| 指标 | 定义 | 目标 | 本包现状 |
|---|---|---|---|
| `stop_latency_ms` | 用户说完“停” → 音频输出真静音 | < 300 ms | `coach.stop()` 记录命中→abort 的实测值，写入 `utter_end.stop_latency_ms`；整链路需真机实测 |
| `false_stop_per_10min` | 播报中误停次数 | 0 | 禁词断言 + 250 ms 回声窗；需真机统计 |
| `open_latency_ms` | ASR endpoint → 首个音频块 | < 400 ms | `max_num_sentences=1` 保首帧；需真机实测 |
| `kws_recall` | 3 口令 @1.2/1.5/1.8 m、噪声下召回 | ≥95% @1.5 m | `kws_threshold=0.25`；需真机实测 |

`stop_latency_ms` 目前只覆盖“KWS 命中 → 播放器静音”，不包含 KWS 声学延迟
（约 160–400 ms），报告里也明确这是两段账。低于 300 ms 的是本包这一段。

## R1-R10 落点

| 规则 | 落点 |
|---|---|
| R1 端点/语义完整 | `config.endpoint_silence=1.0`（ASR rule2）、`CoachRules.utterance_complete()`（>1.2 s 且非连接词收尾） |
| R2 只在 rep 边界出声 | `CoachRules.decide_hint(at_rep_boundary=...)` |
| R3 求停最高优先 | `CoachRules.decide_stop()` / `VoiceCoach.stop()`：abort + freeze |
| R4 短附和只更新在场 | `action="presence"`，不改 `last_hint_ts` |
| R5 旁人默认不响应 | `address_words` + `near_field_ratio=0.6`，否则 `ignore` |
| R6 一次一件事 | `_split(max_len=14)`、`max_sentences_per_hint=2` |
| R7 提示间隔 | 同 rep 或 `<4 s` 一律 `suppress` |
| R8 出声前报名 | `decide_hint(announce=True)` 加“我说一句”前缀 |
| R9 归属不明不响应 | `attribution="unknown"` → `unattributed_speech` |
| R10 播报禁词 | `find_forbidden()` / `Speaker.say()` 拒播；规则层也不生成 |

求停后 `rules.frozen=True`，后续提示全部 `suppressed_by="frozen"`；恢复训练时
由调用方显式 `coach.rules.frozen = False`（是否恢复是产品决策，包不做自动解锁）。

## 测试

```bash
cd AgileX-实验记录
python -m unittest                          # 自动发现，40 项
python -m unittest tests.test_voice_offline -v
```

测试只覆盖纯逻辑：短句切分、禁词断言、R1-R10 决策、回声保护窗、
TraceHooks 事件写入、VoiceCoach 接线；不加载 sherpa-onnx，不打开音频设备。
