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
| `commands.py` | 口令解析器 `CommandParser`：中文文本 → 意图/技能/参数 + 安全审查 |
| `trace_hooks.py` | `TraceHooks`：utter/user_speech/stop_request/hint_decided 事件 |
| `levels.py` | 播报分级 L0-L3 + trace 事件 → 话术模板表（`DEFAULT_RULES`） |
| `announcer.py` | `Announcer` 播报桥：分级过滤、4 s 间隔、去重、禁词、优雅降级 |
| `tests/test_voice_offline.py` | 40 项纯逻辑测试，不需要模型/麦克风/扬声器 |
| `tests/test_announcer.py` | 28 项播报桥测试（分级/去重/间隔/禁词/降级） |
| `tests/test_commands.py` | 27 项口令解析/安全审查测试，不需要模型/麦克风/扬声器 |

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

## 耳朵（口令解析）

`voice/commands.py` 是“耳朵”的后半段：`ASRStream` / `listen` 技能给出中文文本，
解析器把它变成**结构化意图 + 技能参数 + 安全约束**。纯规则、纯逻辑，不加载
模型、不联网、不需要麦克风，可直接离线测试。

### 支持的指令

| 类别 | 示例 | `intent` | `skill` | 关键参数 |
|---|---|---|---|---|
| 运动 | 退后一点 / 后退 / 往后退 | `drive_backward` | `drive_distance` | `distance_m=-0.2` |
| 运动 | 向前一点 / 往前走 | `drive_forward` | `drive_distance` | `distance_m=+0.2` |
| 运动 | 靠近一点 / 走过来 | `drive_approach` | `drive_distance` | `distance_m=+0.2`（只说“靠近”时 0.15） |
| 运动 | 停下 / 停 / 别动 / 等一下 / 站住 | `stop` | `drive_stop` | `{}`（减法旁路） |
| 机械臂 | 机械臂举起来 / 把左臂抬起来 | `arm_raise` | `move_joint` | `arm=0/1`、`joint=1`、`delta_deg=+8` |
| 机械臂 | 放下来 / 把右手放低 | `arm_lower` | `move_joint` | `arm=0/1`、`joint=1`、`delta_deg=-8` |
| 机械臂 | 指向我的膝盖 / 指一下我的右肩 | `point_target` | `point_target` | `arm=left/right`、`target_body_part=knee/right_shoulder` |
| 观察 | 看我的左肘 / 看一下我的右膝 | `look_at_joint` | `person_pose` | `cam=0`，关节在 `slot.joint` |
| 观察 | 我在做 T-Pose / 我在深蹲 | `pose_claim` | `posture_eval` | `cam=0`、`person_index=0` |
| 问答 | 我做得对吗 / 这个动作对不对 | `ask_feedback` | `posture_eval` | `cam=0`、`person_index=0` |
| 问答 | 为什么 / 为啥 / 哪里错 | `ask_why` | `None` | `{}` |
| 兜底 | 其他任何文本 | `unknown` | `None` | `{}` |

返回结构：

```python
{
  "intent": "drive_backward",
  "slot": {"direction": "backward", "requested_distance_m": -0.2,
           "distance_m": -0.2, "clamped": False, "speed_mps": 0.08},
  "confidence": 0.9,
  "skill": "drive_distance",
  "args": {"distance_m": -0.2, "speed_mps": 0.08},
  "say": "好的，向后退 20 厘米。",
  "requires_motion": True,
  "safety": {"max_step_m": 0.5, "skill_step_limit_m": 0.25,
             "speed_mps": 0.08, "bubble_m": 0.6,
             "requires_operator": True, "requires_ticket": True,
             "requires_lease": True, "preempt": False},
  "ok": True, "reason": None,   # 仅 parse_command() / review() 添加
}
```

### 距离与参数规则

| 说法 | 解析结果 |
|---|---|
| `退后一点` / `往前走` | ±0.2 m（`COMMAND_DEFAULT_STEP_M`） |
| `再往后一点点` / `稍微往前` | ±0.1 m（`COMMAND_FUZZY_STEP_M`） |
| `退后三十厘米` / `向前0.4米` | 中文数字或小数都识别；再夹到技能上限 ±0.25 m |
| `退后一米` | 请求 1.0 m > 0.5 m，整条拒绝 |
| `靠近`（无数量词） | +0.15 m |

显式距离优先于模糊量词；`slot.requested_distance_m` 保留用户原始请求，
`slot.distance_m` 是夹到 catalog `drive_distance` 上限（±0.25 m）后的值，
`slot.clamped=True` 表示发生过夹取。底盘统一限速 `speed_mps=0.08`。

### 安全审查 `review()`

| `reason` | 触发条件 | 处理 |
|---|---|---|
| `distance_too_large` | 请求距离 > 0.5 m | 拒绝，提示“一次最多走半米，可以分两步说” |
| `contact_with_human` | 抓/拉/扶/握/牵/抱/碰/摸 + 我/手/胳膊/身体等 | 拒绝，不接触人体 |
| `unknown_motion_word` | 跑/跳/转圈/掉头/加速/冲/爬/飞/翻/蹲下/躺下/打滚/跳舞 | 拒绝，不猜动作 |
| `missing_skill` | `requires_motion=True` 却没有技能 | 拒绝 |
| `missing_safety` | `requires_motion=True` 却没有安全约束 | 拒绝 |
| `forbidden_say` | 回复语含 TTS 禁词 | 拒绝（内部兜底，正常不会触发） |

拒绝时返回：

```python
{"ok": False, "reason": "distance_too_large", "skill": None, "args": {},
 "requires_motion": False, "requested_skill": "drive_distance",
 "say": "这个距离超过我的单次上限，一次最多走半米，可以分两步说。"}
```

原技能名保留在 `requested_skill` 供日志排查，但 `skill` 清空，桥接层不会
拿到可执行动作。所有拒绝话术都不含 `停/别动/等一下`，不会被本地 KWS
误当成求停词。

### 求停优先

文本里只要出现求停词（`停`、`别动`、`等一下`、`不要动`、`站住`、`刹车`），
`intent` 恒为 `stop`，先于运动/机械臂/问答分类，且：

- `requires_motion=False`（减法动作：中止当前动作，不是新动作）；
- `skill="drive_stop"`、`args={}`；
- `safety.preempt=True`、`requires_ticket=False`（允许绕过 propose/commit，
  与 `s3_ar/trace.py` 的 `stop_request` 例外一致）；
- 回复语固定为“收到，我保持原位。”。

注意：“对不对 / 对吗”是疑问句，不算求停词；`config.STOP_WORDS` 里的
“不对”也不进入口令解析，避免把“这个动作对不对”判成 stop。

### 与技能桥对接

```python
from voice.commands import parse_command

out = parse_command(asr_final_text)
speak(out["say"])                       # TTS 只播这一句

if not out["ok"]:
    trace.event("hint_decided", suppressed_by=out["reason"])
elif out["intent"] == "stop":
    # 减法旁路：本地直发，不经 propose/commit
    robot.abort_motion(); bridge.call("drive_stop", {})
elif out["requires_motion"]:
    # 1) 安全门：operator 在场心跳 + 租约空闲 + 0.6 m 气泡 + 距离/限速
    # 2) 所有运动仍走 propose -> commit，绝不直接下发
    bridge.propose(out["skill"], out["args"])
else:
    bridge.call(out["skill"], out["args"])   # 只读：person_pose / posture_eval
```

几点约定：

- `point_target` 在 catalog 里 `motion=false`（只解算、不动），所以解析器把
  `requires_motion=True`（用户意图最终要抬臂）并在 `safety.plan_only=True`
  中标注“先规划”。桥接层先用 `person_pose` / `person_3d` 把
  `args.target_body_part` 解析成 `target_xyz_base`，再决定是否申请租约执行。
- `slot.needs_resolve=["target_xyz_base"]` 是给下游解析器的占位：桥接层先用
  `person_3d` 把 `args.target_body_part` 解析成 `target_xyz_base` 再补进
  `point_target` 的参数，不要在解析器里伪造坐标。
- `arm_raise/arm_lower` 使用 `move_joint`，单次 `delta_deg=8`（catalog 上限
  10°），`joint=1` 约定为肩俯仰；`arm` 编号 `0=右、1=左`，与 bridge 的
  臂序一致，上机时需再核对一次。
- 运动类结果一律带 `safety`：`max_step_m`、`requires_operator`、
  `requires_ticket`、`requires_lease`、`bubble_m=0.6`、`speed_mps`。
  解析器只做“文本 → 意图”的第一道闸门，租约、限速、心跳、气泡由桥接层
  二次校验；两道都过才允许 commit。

## 播报桥（announcer）

`s3_ar/trace.py` 的事件与 `s3_ar/follow_state_machine.py` 的动作都带文本/`say`，
`voice/announcer.py` 负责把它们变成扬声器上的短句：分级、节流、去重、禁词过滤，
以及“没接扬声器 / 模型缺失 / 设备异常”时的安静降级。分级与话术在
`voice/levels.py`，节流数字复用 `config.py`，改话术不用碰播放逻辑。

### 分级（档位是上限，逐级打开）

| 档位 | 名称 | 内容 | 典型句 |
|---|---|---|---|
| L0 | 静默（默认） | 什么都不说 | — |
| L1 | 状态短语 | 找到人 / 在看哪 / 视野变化 / 到位 | 找到你了；在看你左臂；我看不清了，我换个位置 |
| L2 | 教学提示 | `posture_eval` / `tpose_eval` 的短句，只在 rep 边界 | 左肩再抬高一点 |
| L3 | 异常 | 掉线 / 跟丢 / 安全门拒绝 | 安全门没放行，这个动作不做 |

`Announcer(speaker, level=N)` 播 `0 < 事件级别 <= N` 的事件；默认 `N=0`（出厂静默），
要听异常就把档位开到 3。单条事件的级别在 `levels.DEFAULT_RULES`，也可运行时
`ann.policy.set_rule(kind, EventRule(...))` 覆盖；`ann.set_level(n)` 只改档位。

### trace 事件 → 播报

| 事件 `kind` | 级别 | 播报 |
|---|---|---|
| `person_detected` | L1 | 找到你了 |
| `person_lost` | L3 | 我跟不上你了，先看看周围 |
| `view_lost`（`reason=blur` / `out_of_frame`） | L1 | 画面有点糊，我换个位置 / 你出画了，我换个位置 |
| `view_restored` | L1 | 又能看清了 |
| `arrived` | L1 | 到位了 |
| `joint_focus`（`joint=left_elbow`） | L1 | 在看你左臂 |
| `correction`（`text=...`） | L1 | 刚才那句是&lt;text&gt; |
| `hint_decided` | L2 | 事件自带的 `text`；`suppressed_by` 非空则不播 |
| `refuse` | L3 | 安全门没放行，这个动作不做 |
| `link_lost` / `link_restored` | L3 / L1 | 我这边掉线了 / 连接回来了 |
| `recover_enter`（`trigger=...`） | L1 / L3 | 我换个位置再看看 / 我跟不上你了 / 安全门没放行，我先守在这里 |
| `stop_request` | L0 | 不播（求停只做减法，R3/R10） |

### 接入

```python
from voice import Speaker, Announcer

ann = Announcer(Speaker(), level=2)     # 播 L1+L2
ann.speak_event(trace_record)           # trace/1 事件 dict（带 seq 时可去重）
ann.speak_action(action)                # follow_state_machine.decide() 的返回
ann.speak_text("左肩再抬高一点", now=t, key="hint #1")   # 已有成品短句
```

`s3_ar/coach_loop.py` 走的就是 `speak_text(..., key=action["reason"])`：
同一句提示在去重窗口内不会重复，换了话术（例如从抬肩变成伸直手臂）且过了
4 s 才会再说。

节流规则（都可配置，见 `levels.AnnounceConfig`）：

- **最小间隔 4 s**（`config.MIN_GAP_BETWEEN_HINTS`），跨级别共用；
- **每次最多 2 句、每句 ≤14 字**（与 `tts_say._split` 同一套切分）；
- **去重窗口 30 s**，键为“文本 / 显式 key / 事件 seq”三路取或；设为 `None`
  表示整场只播一次；
- **R2 rep 边界**：L2 提示的事件显式带 `at_rep_boundary=False` 时不播；
  trace 里的 `hint_decided` 仍以上游 `CoachRules` 的边界判定为准；
- **R10 禁词**：按小句剔除。例如“膝盖再打开一点。先停一下。”只播前半句，
  `filtered=["先停一下。"]`；整句都是禁词时 `skipped_by="forbidden_text"`。

### 返回值与降级

`speak_event` / `speak_action` / `speak_text` 统一返回 dict：

- `action`：`speak` / `skip`
- `skipped_by`：`silent` / `level_off` / `unmapped` / `suppressed` /
  `not_rep_boundary` / `empty_text` / `forbidden_text` / `duplicate` /
  `min_gap` / `no_speaker` / `speaker_error`
- `phrases`、`filtered`、`truncated`、`say`（`Speaker.say()` 原样返回）

没有 speaker 时返回 `skipped_by="no_speaker"`；模型缺失时 `speaker.say()` 返回
`init_failed`，设备异常被收成 `speaker_error`——三者都不向上抛异常，播报是附加
功能，不能拖垮运动链路。

## 测试

```bash
cd AgileX-实验记录
python -m unittest                          # 自动发现
python -m unittest tests.test_voice_offline -v
python -m unittest tests.test_commands -v   # 口令解析 27 项
python -m unittest tests.test_announcer -v   # 播报桥 28 项
```

测试只覆盖纯逻辑：短句切分、禁词断言、R1-R10 决策、回声保护窗、
TraceHooks 事件写入、VoiceCoach 接线、口令意图/参数/安全审查、播报分级/
去重/降级；不加载 sherpa-onnx，不打开音频设备。
