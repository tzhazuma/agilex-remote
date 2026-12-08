研究完成。以下是全文报告。

---

# 机器人交互与数据闭环调研报告

**日期**：2026-12-07 ｜ **范围**：sherpa-onnx 中文语音 / MediaPipe Pose Landmarker / Jev·μ-Bench 溯源 / 过程记录 schema / 与现有框架对齐

**证据标签**：`[官方文档]` 上游文档或仓库 ｜ `[文献]` 论文原文 ｜ `[实测]` 本机/真机 ｜ `[推断]` 由前两者外推 ｜ `[未核实]` 明确没查到

---

## 0. 结论先行（六条）

1. **语音部分可实现，但“可中断播放”并不是一个纯粹的 TTS 问题**。sherpa-onnx 的 `tts.generate(callback=...)` 允许在 chunk 边界返回 0 中止，但**中止粒度是句子**。真正决定“停得下来”的是 ①按短句切分文本 ②用 KWS（3M 中文关键词模型）识别“停” ③承认**没有 AEC**、只能做半双工加白名单。这三件事与模型选型无关。
2. **MediaPipe 值得接入，但不值得替换**。它的真实增益是**逐点 `visibility/presence` 与内建跨帧跟踪**，正好是 A-FAR 那套“失去视野”信号的自然来源；而 `worldLandmarks` 是**髋中心的人体自身坐标系，不是相机系**——PPT 里“MediaPipe + RGB-D 要标定外参”把两件事混在一起了：**换姿态模型不能省掉外参**，外参是深度/RGB→`base_link` 的事。
3. **PPT 的 “Jev” 记错了对象**。Jev 是 TypeSafe AI 的 System One **决策模型**，不是交互基准，也不接收音频。真正对应“何时该停/该接”的是 **JEV-VAD**（arXiv 2611.15362）和 **Omni-JEV**；**μ-Bench 确认存在**（arXiv 2611.34920），四类语音（overlap / barge-in / side-talk / backchannel）分得干净。
4. **可直接拿来做验收的开源基准是 eot-bench**（LiveKit，14 语言**含中文**，逐 silence span 标注“是不是回合结束”）。TurnBench 的公开数字说明**纯静音超时不够**：recall 92.4% 但 FPR 17.8%，语义端点能到 88.2%/7.4%。
5. **schema 的关键不是字段多少，是把三个一直混在一起的东西拆开**：`view_lost`（看得见吗）／`arrived`（到位了吗）／`attributed`（这句话该归谁）。PAMM 给“中间状态要评”，A-FAR 给“视野增益要单独归因”，μ-Bench 给“归因维度”，三者正好补齐。
6. **一条安全架构结论**：语音“停”必须走**减法旁路**，不能排队等 propose/commit。现在的 `SafetyGate` 是唯一执行入口（框架 §2），但“停”是**只减不加**的动作，必须能在 100 ms 内不经门禁直接 abort 播放并冻结机械臂。

---

## 1. sherpa-onnx 中文流式 ASR + TTS 在机器人上部署

### 1.1 模型选型

**流式 ASR（中文）** — 全部来自 [sherpa-onnx 官方 zipformer 页面](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/online-transducer/zipformer-transducer-models.html) 与 [paraformer 页面](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/online-paraformer/paraformer-models.html)：

| 模型 | 体积（int8） | 官方 RTF | 适用 | 备注 |
|---|---|---|---|---|
| `sherpa-onnx-streaming-zipformer-zh-int8-2025-06-30` | encoder~100M + joiner | **0.15**（0.86 s / 5.6 s 音频）`[官方文档]` | **首选**：multi-zh-hans 字符级，纯中文 | 同族 `zh-xlarge` RTF **0.46**，太重，不要 |
| `sherpa-onnx-streaming-paraformer-bilingual-zh-en` | enc 158M / dec 68M | **0.15**（int8）／0.21（fp32）`[官方文档]` | 需要中英混说（“stop”“OK”夹在中文里） | Paraformer 是 chunk 式，模型内建 ~960 ms 前视 |
| `sherpa-onnx-streaming-zipformer-multi-zh-hans-2023-12-12` | — | — | 老版本，仅作回退 | chunk-16-left-128 |

**关键提醒（必须写进预算）**：上面 RTF 是**作者在 macOS 上单线程 int8** 测的。机器人是 x86 机载电脑，`nvidia-smi` 与内核模块版本不匹配、CUDA 是否可用 `[未核实]`（框架 §6.3）。**按 2–4× 打折，必须本机实测**。以 RTF=0.3 估，单线程吃 ~30% 一个核；建议 `num_threads=1` 加 `taskset` 绑核，把其余核留给 L3 姿态（那里 0.35–0.42 s/帧已经很吃紧）。

**TTS（中文）** — [官方 TTS 模型页](https://k2-fsa.github.io/sherpa/onnx/tts/pretrained_models/index.html)：

| 模型 | 说话人 | 说明 |
|---|---|---|
| `matcha-icefall-zh-baker` | 1 女 | 官方明确在 **Raspberry Pi 4** 上列出，最省算力，流式友好 `[官方文档]` |
| `vits-melo-tts-zh_en` | 1 | 中英混读，来自 MeloTTS-Chinese |
| `sherpa-onnx-vits-zh-ll` | 5 | 小米数据，需 `phone.fst/date.fst/number.fst` |
| `vits-zh-hf-theresa` / `-eula` | 804 | 音色可选，但体积大 |

**建议**：`matcha-icefall-zh-baker` 作主，`vits-melo-tts-zh_en` 作中英混读备选。理由：教练提示几乎都是“短句 + 数字（“再来三个”）”，Matcha 的 Pi4 级预算最匹配；数字/日期靠 `rule_fsts` 归一化。

**打断用 KWS（这才是正确做法）** — [中英文 KWS 模型页](https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/index.html)：

- `sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01`（中文，3.3M）
- `sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20`（中英，3M，**首选**）

3M 参数 = 单帧成本可忽略，可常驻监听，**不必先跑完整 ASR**。这直接解决“用户说‘停’时 ASR 还没出结果”的延迟问题。

### 1.2 打断机制：三档，按可靠性排序

| 档 | 机制 | 延迟 | 误触发 | 结论 |
|---|---|---|---|---|
| **A** | 物理按钮 / 遥操器 | <50 ms | 0 | **必须有**，安全底线 |
| **B** | **KWS 口令白名单**（“停/别动/等一下”） | ~160–400 ms | 低（3 词白名单 + 阈值） | **主路径**，推荐 |
| **C** | VAD + 完整 ASR 判意图 | 800 ms–2 s | 高（“嗯”“对”会误判） | 只用于“确认”，**不能用于“停”** |

**必须承认的硬约束：sherpa-onnx 不含 AEC（回声消除）**。扬声器播放时麦克风会听到自己，KWS 会把自己说的“停”识别成用户说“停”。三条工程对策：

1. **文本侧过滤**：TTS 文本里**禁止出现**“停/别动/等一下”（提示语改“保持住”“慢一点”）。这是零成本且最有效的一招。
2. **回声保护窗**：每句起播后 250 ms 内忽略 KWS 输出。
3. 若要真全双工，只能加**带 AEC 的麦克风阵列**（ReSpeaker 2-Mic Pi HAT / 6-Mic Array 一类）或 USB 会议麦；否则如实写“**半双工可中断**”，不要宣称全双工。

### 1.3 最小可运行代码草图

**A. 流式 ASR + 端点**（`voice/asr_stream.py`）

```python
# pip install sherpa-onnx sounddevice numpy
import time, queue
import numpy as np
import sounddevice as sd
import sherpa_onnx

SR = 16000
M = "sherpa-onnx-streaming-zipformer-zh-int8-2025-06-30"

rec = sherpa_onnx.OnlineRecognizer.from_transducer(
    tokens=f"{M}/tokens.txt",
    encoder=f"{M}/encoder.int8.onnx",
    decoder=f"{M}/decoder.onnx",
    joiner=f"{M}/joiner.int8.onnx",
    num_threads=1, sample_rate=SR, feature_dim=80,
    decoding_method="greedy_search",
    enable_endpoint_detection=True,
    rule1_min_trailing_silence=2.4,   # 无语音时判定结束
    rule2_min_trailing_silence=1.2,   # 有语音时的句末静音（教练场景建议 0.8~1.2）
    rule3_min_utterance_length=20,
)

stream = rec.create_stream()
q = queue.Queue()

def mic_cb(indata, frames, t, status):
    q.put(indata[:, 0].copy())

def run():
    with sd.InputStream(samplerate=SR, channels=1, dtype="float32",
                        blocksize=512, callback=mic_cb):
        last_partial = ""
        while True:
            chunk = q.get()
            stream.accept_waveform(SR, chunk)
            while rec.is_ready(stream):
                rec.decode_stream(stream)
            partial = rec.get_result(stream)
            if partial and partial != last_partial:
                print("\r[partial]", partial, end="", flush=True)
                last_partial = partial
            if rec.is_endpoint(stream):
                print("\n[final]", partial, "| t_endpoint =", time.time())
                rec.reset(stream)
                stream = rec.create_stream()
                last_partial = ""

run()
```

**B. 可中断 TTS 播放**（`voice/tts_say.py`）— 关键点：**句子切短**，因为中止粒度是句

```python
# pip install sherpa-onnx sounddevice numpy
import re, queue, threading
import numpy as np, sounddevice as sd, sherpa_onnx

TTS = "matcha-icefall-zh-baker"
cfg = sherpa_onnx.OfflineTtsConfig(
    model=sherpa_onnx.OfflineTtsModelConfig(
        matcha=sherpa_onnx.OfflineTtsMatchaModelConfig(
            acoustic_model=f"{TTS}/model.onnx",
            vocoder=f"{TTS}/vocos-22khz-univ.onnx",
            lexicon=f"{TTS}/lexicon.txt",
            tokens=f"{TTS}/tokens.txt"),
        num_threads=2, provider="cpu"),
    rule_fsts="",           # 需要念数字时填 phone.fst,date.fst,number.fst
    max_num_sentences=1)    # 关键：一句一块，才能尽早出首帧
tts = sherpa_onnx.OfflineTts(cfg)
SR = tts.sample_rate


class Speaker:
    """半双工可中断播放：abort() 在 1 句内静音。"""

    def __init__(self):
        self.q = queue.Queue()
        self.stop = threading.Event()
        self._cur = np.zeros(0, np.float32)
        self._pos = 0
        self.out = sd.OutputStream(samplerate=SR, channels=1, dtype="float32",
                                   blocksize=512, callback=self._play_cb)
        self.out.start()

    def _play_cb(self, outdata, frames, t, status):
        n, buf = 0, outdata[:, 0]
        buf.fill(0.0)
        while n < frames:
            if self._pos >= len(self._cur):
                try:
                    self._cur = self.q.get_nowait()
                    self._pos = 0
                except queue.Empty:
                    break
            k = min(frames - n, len(self._cur) - self._pos)
            buf[n:n + k] = self._cur[self._pos:self._pos + k]
            self._pos += k
            n += k

    def abort(self):
        """用户求停 / 安全门拒绝 -> 立即静音。"""
        self.stop.set()
        while not self.q.empty():
            self.q.get_nowait()
        self._cur, self._pos = np.zeros(0, np.float32), 0

    def say(self, text, interruptible=True):
        self.stop.clear()
        if not interruptible:
            # 播报文本必须过滤“停/别动”，否则无 AEC 会自触发
            assert not re.search("停|别动|等一下", text)
        for phrase in _split(text):
            if self.stop.is_set():
                break
            g = sherpa_onnx.GenerationConfig()
            g.speed = 1.0
            tts.generate(phrase, g, callback=self._push)
        return not self.stop.is_set()

    def _push(self, samples, progress):
        if self.stop.is_set():
            return 0            # 0 = 停止生成（官方约定）
        self.q.put(samples.astype(np.float32))
        return 1


def _split(text, max_len=14):
    parts = [p for p in re.split(r"(?<=[，。！？、；])", text) if p.strip()]
    out, cur = [], ""
    for p in parts:
        if len(cur) + len(p) > max_len and cur:
            out.append(cur); cur = p
        else:
            cur += p
    return out + ([cur] if cur else [])
```

**C. KWS 求停门**（`voice/bargein.py`）

```python
import threading, queue
import numpy as np, sounddevice as sd, sherpa_onnx

KWS = "sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20"
kws = sherpa_onnx.KeywordSpotter(
    tokens=f"{KWS}/tokens.txt",
    encoder=f"{KWS}/encoder-epoch-13-avg-2-chunk-16-left-64.onnx",
    decoder=f"{KWS}/decoder-epoch-13-avg-2-chunk-16-left-64.onnx",
    joiner=f"{KWS}/joiner-epoch-13-avg-2-chunk-16-left-64.onnx",
    num_threads=1, provider="cpu",
    keywords_score=1.5, keywords_threshold=0.25,
    keywords_file=f"{KWS}/test_wavs/keywords.txt",
)


class StopGate(threading.Thread):
    def __init__(self, on_stop, sr=16000, echo_guard_ms=250):
        super().__init__(daemon=True)
        self.on_stop, self.sr = on_stop, sr
        self.echo_guard = echo_guard_ms / 1000.0
        self.muted_until = 0.0
        self._q = queue.Queue()

    def _cb(self, indata, frames, t, status):
        self._q.put((t.inputBufferAdcTime, indata[:, 0].copy()))

    def run(self):
        import time
        s = kws.create_stream()
        with sd.InputStream(samplerate=self.sr, channels=1, dtype="float32",
                            blocksize=512, callback=self._cb):
            while True:
                ts, chunk = self._q.get()
                s.accept_waveform(self.sr, chunk)
                while kws.is_ready(s):
                    kws.decode_stream(s)
                    r = kws.get_result(s)
                    if r and ts >= self.muted_until:   # 回声保护窗
                        kws.reset(s)
                        self.on_stop(r)                 # 命中“停/别动/等一下”
```

**D. 接线（10 行）**

```python
spk  = Speaker()
gate = StopGate(on_stop=lambda kw: (spk.abort(), robot.freeze_in_place(), trace("stop_request", kw=kw)))
gate.start()
spk.say("膝盖再打开一点。")     # 用户说“停” -> 1 句内静音 + 机械臂原地冻结
```

### 1.4 验收指标（对应 PPT 的“实测停声和开口”）

| 指标 | 定义 | 目标 | 现状 |
|---|---|---|---|
| `stop_latency_ms` | 用户说完“停” → 音频输出真静音 | **< 300 ms** | `[未核实]` 需实测 |
| `false_stop_per_10min` | 播报中误停次数 | **0** | `[未核实]` |
| `open_latency_ms` | ASR 出 endpoint → 首个音频块 | **< 400 ms** | `[推断]` 可达 |
| `kws_recall` | 3 个口令在 1.2/1.5/1.8 m、噪声下召回 | ≥95% @1.5 m | `[未核实]` |

### 1.5 工作量与风险

| 项 | 工作量 | 风险 |
|---|---|---|
| ASR/TTS 本机跑通 | 1–2 天 | 权重必须走 `hf-mirror.com` / `modelscope`（`huggingface.co` 在机器人上 000，框架 §6.3） |
| 可中断播放 + 短句切分 | 2–3 天 | 句子粒度导致“说到一半”的中止有 ~1 句延迟；`max_num_sentences=1` 是硬前提 |
| KWS 求停 + 回声保护 | 2–3 天 | **无 AEC**：只能半双工；文本禁词必须落到 TTS 侧断言 |
| 与 harness 集成（`speak`/`listen` 技能） | 1–2 天 | 现有 18 技能无语音项，`audit.jsonl` 需扩 kind |
| **合计** | **≈1 周** | 最大不确定性是 ALSA 设备与采样率（`aplay -l` 先行） |

---

## 2. MediaPipe Pose Landmarker vs 现有 YOLOX+RTMPose

### 2.1 事实核对（[官方文档] [Pose Landmarker](https://ai.google.dev/edge/mediapipe/solutions/vision/pose_landmarker)）

| 维度 | 现有 YOLOX-s + RTMPose-m | MediaPipe Pose Landmarker |
|---|---|---|
| 关键点 | COCO **17** | **33**（17 COCO + 眼内/中/外、耳、嘴角、指节、脚跟、脚掌） |
| 输出坐标 | 像素 + heatmap 峰值 | 归一化 xy + **z（相对髋、“not metric but up to scale”）** + `worldLandmarks`（**米制、髋中心为原点**）+ 逐点 `visibility`/`presence` |
| 可选分割 mask | 否 | 是（`outputSegmentationMasks`） |
| 多人 | 是（检测框 × 逐人） | 文档明确“**Tracks only one person**”；`num_poses` 存在但模型卡未评测多人的表现 |
| 跨帧跟踪 | 无（需 ByteTrack） | VIDEO 模式内建 |
| 速度（官方） | 本机**实测 0.35–0.42 s/帧** `[实测]` | Pixel 3 CPU：lite ~44 FPS / full ~18 / heavy ~4（XNNPack，2021 模型卡）`[文献]` |
| 精度（官方） | — | PDJ：lite 87.0 / full 91.8 / heavy 94.2；瑜伽 PCK@0.2：90.2 / 95.5 / 96.4 |
| 体积 | 中等 | `.task` 5.5 / 9.0 / 29.2 MiB（float16，内含 detector + landmarker 两个 tflite） |
| 许可证 | Apache-2.0 / MIT | **Apache-2.0**（框架与 GHUM 模型卡均注明） |
| ONNX | **官方 ONNX 导出**（MMPose） | **无官方 ONNX**；社区用 `tflite2tensorflow`/`tf2onnx` 可转，需复刻 224→256 ROI 裁剪与后处理 |

> 数字来源：[Pose Landmarker 文档](https://ai.google.dev/edge/mediapipe/solutions/vision/pose_landmarker)、[模型卡与实测整理](https://aifitnessapi.com/motion/mediapipe-pose-landmarker-models)（引用 `Model Card BlazePose GHUM 3D.pdf`，2021-04-16）。

### 2.2 结论：**不替换，选择性并存**

**不替换的三条理由**

1. **替换会打断已跑通的链路**：`posture_rules.py` 的 9 项指标是按 COCO17 索引写的，20 项单测全过（框架 §4.3.5）。33 点重排 + 阈值重标定 + 重跑 G2，是 2–3 周且没有精度收益（RTMPose-m 在 COCO 上并不弱于 BlazePose full）。
2. **多人是硬需求**（“旁人噪声要分开”意味着要知道场上有几个人），MediaPipe 文档只承诺单人。
3. **ONNX 不可控**：现有栈是“官方 ONNX + onnxruntime”，MediaPipe 只能在 `tflite`/`LiteRT` 上跑，等于引入第二套推理运行时（还要复刻前处理）。收益不抵复杂度。

**并存的两个正当理由（这才是真正的价值）**

- **(a) 观测质量门**：`visibility`/`presence` 是**逐点**的，可直接回答“这个膝现在可信吗”。这正好是 A-FAR 那套“失去视野要单独记”的传感器侧信号，比 RTMPose 的 heatmap 峰值直接得多。用法：只在 `presence[left_knee] < 0.5` 时给该关节的指标打 `observability=low`，**不驱动动作**。
- **(b) 降级/高频模式**：现有 0.4 s/帧 = **2.4 Hz**，做“观察”够，做**接近过程**的实时跟踪不够。MediaPipe lite 在 x86 上 `[推断]` 可到 15–30 Hz，可作为 `approach` 阶段的低延迟单人跟踪器，与 RTMPose 的“每 0.4 s 一次精确评估”分工。

**明确不做**

- ❌ 不要把 `worldLandmarks` 当米制人体位置用。它是**以髋中点为原点的人体自身坐标**，没有相机朝向、没有 `base_link`。框架 §6.1 那条“腕部相机手眼链已完整”的结论**不会因为换姿态模型而改变**，外参依然必须有。
- ❌ 不要为 33 点重写指标引擎。

### 2.3 RGB-D 版在没有深度时退化成什么

| 有深度 | 无深度（纯 RGB） |
|---|---|
| 关节 z 是相机系真值 → 可反投影到 `base_link` | z 是“up to scale”，只有**相对**前后次序，无绝对尺度 |
| 尺度由深度定 | 尺度由**骨长先验**推（`worldLandmarks` 的米制是“假设标准体型”反推的）→ **不同身高系统性缩放** |
| 前后可辨 → 左右标签稳定 | 正对时髋-肩平面法向退化 → **左右可翻转**（正是框架 §7.0 那个“关节误差 89.3 px → 互换后 15.2 px”的成因） |
| 遮挡时有真值缺失可检出 | 遮挡时 z 是**猜的**：`presence` 下降但坐标不报错 → 静默错误 |

**工程含义**：RGB-D 的价值**不在“33 点更准”，而在“给 z 一个真值锚点”**，用来校准单目的尺度漂移与左右歧义。而深度流现在被 `agilex-remote` 的 ffmpeg 占着 UVC 接口（框架 §6.5）——**所以这条按现状做不了**，先做“RGB-only + presence 门 + 骨长先验”的版本。

### 2.4 工作量与风险

| 方案 | 工作量 | 风险 |
|---|---|---|
| 并存作观测质量门（推荐） | **0.5–1 天** | `pip install mediapipe` 在机器人上是否可装 `[未核实]`；需与 RTMPose 帧对齐 |
| 并存作 approach 阶段高频跟踪 | 2–3 天 | 单人限制：旁人入画会串 ID；需自己做 ROI 门控 |
| 导 ONNX（不建议） | 3–5 天，不保证 | float16→fp32、ROI 前处理、GHUM 后处理复刻，坐标系极易错 |
| 整体替换（不建议） | 2–3 周 | 指标引擎重写 + 阈值重标定 + G2 重跑，无精度收益 |

---

## 3. Jev / μ-Bench 出处核实与“何时出声何时停”规则

### 3.1 Jev：**名字真实，但被记错了类别**

三种候选，逐一核实：

| 候选 | 是什么 | 与 PPT 描述是否吻合 |
|---|---|---|
| **TypeSafe AI “Jev”**（2026-09-15 发布）`[文献]` | **System One 决策模型**：只返回 Choice / Score / Yes-No + 校准概率，70–500 ms，**纯文本/JSON，无音频输入**。文档见 [LangChain 解读](https://www.langchain.com/blog/building-a-harness-with-jev)、[Pydantic 文档](https://pydantic.dev/docs/ai/models/typesafe/)、[Inworld 模型页](https://inworld.ai/models/typesafe-jev-1-13) | ❌ **不是交互基准**。PPT 把它当“基准”是误记 |
| **JEV-VAD**（arXiv [2611.15362](https://arxiv.org/abs/2611.15362)，2026-11-11）`[文献]` | ASR-free 语义端点检测：Qwen3-ASR-0.6B + 标量 stop-probability 头 + decoder 前缀剪枝，在 **EOT-bench** 上做跨语言迁移 | ✅ **这才是“何时该停/该接”的方法论** |
| **Omni-JEV**（2026-11-10）`[未核实原文]` | 文本 + 双路语音 → 关于 turn taking 的 typed decision（continue / interrupt / resume） | ✅ 与 PPT 描述最接近 |

**另外一条对我们特别有用的 Jev 实测数字**（[Soniqo voice-agent benchmarks](https://soniqo.audio/blog/voice-agent-benchmarks)）：在 190 条“工具不存在”的请求上，Jev 仍误触发 **22 次（11.6%）**，GLiNER 误触发 74 次（39.0%）。含义：**“该不该动作”的门比“听懂没有”更容易做对**——这支持我们把“是否出声”做成一个独立的、带阈值的决策步骤，而不是让 ASR 文本直接驱动 TTS。

### 3.2 μ-Bench：**确认存在**

- **arXiv [2611.34920](https://arxiv.org/abs/2611.34920)**，“μ-Bench: Benchmarking Multi-User Task Completion in Shared Environments”，2026-11-25，800 cases / 20 域 / 13 个 voice agent。
- 它明确把四类语音分开：**overlapping speech / barge-ins / peer side-talk / backchannels**。
- 诊断三维（ATC）：**Attribution**（哪句话该归给谁、该不该响应）、**Threading**（多目标保持与更新）、**Coordination**（权限与约束冲突）。指标：Joint Task Success、Pure JTS。
- **最有价值的实测结论**：把并发语音“串行化”能涨 **+7.40pp JTS（19.39%→26.79%）**，占全部消融增益的 60%+；Attribution +16.72pp、Threading +15.08pp 同步跳升。→ **并发本身就是主要失败源**，不是“模型听不懂”。
- 它还区分 `request additions or withdrawals`（追加/撤回）与 `post-interruption recovery`（打断后恢复），并记录 **barge-in 后被截断的 agent 音频**（`truncated agent audio`）——这正是我们 schema 里要的 `truncated` 标记。

### 3.3 补充：三个**能直接拿来做验收**的开源基准

| 基准 | URL | 为什么有用 |
|---|---|---|
| **eot-bench** | [github.com/livekit/eot-bench](https://github.com/livekit/eot-bench) | **开源**，14 语言**含中文**，逐 silence span 标注“是不是回合结束”；可复现对比 |
| TurnBench | 见 [Soniqo 实测表](https://soniqo.audio/blog/voice-agent-benchmarks) | 同时给出 recall / FPR / 中位延迟三个量 |
| MultiPartyTurnBench / Full-Duplex-Bench v3 | 见上文 μ-Bench 表 1 引用 | 2–5 人 floor control、链式工具调用下的自我修正 |

**TurnBench 的开发集数字**（5 段对话 / 238 个回合结束，非官方测试集）：

| 配置 | Recall | FPR | 中位延迟 |
|---|---|---|---|
| VAP（otoSpeech）本地 CPU | 88.2% | **7.4%** | 641 ms |
| Mimi endpointer 本地 | 81.1% | **2.0%** | 1011 ms |
| Silero VAD + 静音超时 | **92.4%** | **17.8%** | 1317 ms |
| Parakeet EOU + Silero VAD | 92.9% | 17.8% | 1315 ms |

**读法**：纯静音超时 recall 最高但 FPR 也最高——**它在“学员思考时停顿”上会误判为说完**。我们的场景（学员在数 reps、喘气）**误判代价极高**（会在人发力中途插话），所以必须偏向低 FPR，宁晚不早。

### 3.4 “教练何时出声、何时停”的十条可操作规则

| # | 规则 | 依据 | 标签 |
|---|---|---|---|
| **R1** | 句内停顿 ≤0.8 s 不算说完；>1.2 s **且**语义完整（有谓语、无“然后/就是”收尾）才视为说完 | sherpa-onnx 端点默认 `rule2=1.2s`；TurnBench 显示纯静音 FPR 17.8% | `[官方文档]`+`[文献]` |
| **R2** | **只在 rep 边界出声**（髋高极小值 / 回到起始位），不在发力中间插话 | 本任务阶段划分（观察→提示），非文献 | `[推断]` |
| **R3** | **明确求停优先级最高**：命中“停/别动/等一下/不对” → 立即 `abort()` + 机械臂**原地冻结**（不回零） | μ-Bench 的 “stopping once a human resolves a request”；安全侧必须 fail-safe | `[文献]`+`[推断]` |
| **R4** | 短附和（“嗯/对/好”）**既不算求停，也不算“懂了”**：只更新“在场/在听”，不改任务状态 | μ-Bench 把 backchannel 与 barge-in 分开；TurnBench 单列 backchannel | `[文献]` |
| **R5** | 旁人语音默认**不响应**，除非含学员名字或“机器人/教练”（寻址词）**且**近场能量占优 | μ-Bench Attribution 诊断；Duplex-MPE 的 selective participation | `[文献]` |
| **R6** | 一次只说**一件事**，≤14 字/句、≤2 句/次；长内容拆成多轮 | TTS 中止粒度是句（§1.3B）；μ-Bench 显示长回合是失败源 | `[官方文档]`+`[文献]` |
| **R7** | 两次提示最小间隔 ≥1 rep 或 ≥4 s | 教学侧“先看一遍再说话” | `[推断]` |
| **R8** | 出声前“报名”（“我说一句”），说完留 0.5 s 给反应 | HRI 常规 turn-taking 做法 | `[推断]` |
| **R9** | VAD 判为 speech 但归属不明 → **不响应**，记 `unattributed_speech` | μ-Bench 把噪声当 distractor，不应污染归因统计 | `[文献]` |
| **R10** | **播报文本禁止含触发词**（停/别动），否则无 AEC 会自触发 | §1.2 回声 | `[推断]` |

**直接可用的门槛值**（写进配置，别写在代码里）：`endpoint_silence=1.0s`、`kws_threshold=0.25`、`min_gap_between_hints=4.0s`、`stop_latency_budget=300ms`、`near_field_ratio=0.6`。

---

## 4. 过程记录 schema（PAMM / BAPL / A-FAR 落地）

> **先说一句实话**：**BAPL 我没找到**。在机器人/人机交互语境下检索不到任何对应物，BAPL 只在医学影像（brain amyloid plaque load）和英国苹果协会出现。**PAMM 与 A-FAR 都确认存在**（见 §4.1）。所以本 schema 以 PAMM（过程偏好）+ A-FAR（视野恢复）+ μ-Bench（归因）三者为骨架，**BAPL 暂按“判对/打断/撤回/下一次变化”这四类事件自行定义**（这是 PPT 的原始意图，能落地）。

### 4.1 三个来源的可操作内核

| 来源 | 原文要点 | 落到 schema 上 |
|---|---|---|
| **PAMM**（arXiv [2612.02116](https://arxiv.org/html/2612.02116v1)） | 终态成功不够，要评**过程偏好**；执行中局部失败会 **rollback 到 action 前 checkpoint** 重试，重试不能解决时**升级到 recovery agent / 人工**；采集数据 69% 全自主、13% AI 恢复、18% 人工介入 | 每条 `rollback`/`retry`/`recover` 都必须是**独立事件**，且带 `attempt` 计数与 `escalated_to` |
| **A-FAR**（arXiv [2609.37292](https://arxiv.org/html/2609.37292v1)） | 主动视觉是“**从外部遮挡中闭环恢复**”；提出 **CVG（Camera-attributable Visibility Gain）**：与“相机不动”的反事实对比，把可见性提升**归因给相机运动**；指出 **acquisition–exploitation gap**（看回来了 ≠ 用上了） | **`view_lost` / `view_restored` 与 `arrived` 必须是两个事件**；`view_restored` 必带 `cvg` 字段；“看回来了但没改动作”要能被统计出来 |
| **μ-Bench**（arXiv 2611.34920） | 每条语音必须**归因**；区分 overlap/barge-in/side-talk/backchannel；记 **truncated agent audio**；区分 `withdrawal`（撤回）与 `recovery` | `user_speech.attribution ∈ {student,bystander,unknown}`、`.cls ∈ {stop_request,barge_in,backchannel,side_talk,noise}`；`utter_end.truncated=true` |

### 4.2 事件信封（与现有 `audit.jsonl` 兼容）

现有 `bridge.py:51` 的 `audit()` 写的是 `{"ts": "...", "kind": ...}`。trace 沿用同一信封，只加 `ep`/`seq`/`ver`，**不新造一套时间格式**：

```json
{"ts":"2026-12-07T15:04:05+0800","ep":"ep-0007","seq":42,"kind":"view_lost","stage":"observe","ver":"trace/1", ...}
```

- `ep` 一次任务一个（学员换位置 = 新 ep，对应 task2）
- `seq` 单调递增，允许并发写者用 `(ep,seq)` 去重
- `stage ∈ {find, approach, observe, hint, confirm, recover}`，**每条事件都必须带 stage**（这是“失败发生在哪一步”的唯一抓手）

### 4.3 事件类型总表

| stage | kind | 必填字段 | 说明 |
|---|---|---|---|
| — | `ep_start` | `task, student_ref, consent, operator` | 知情同意必须留痕 |
| — | `ep_end` | `outcome ∈ {completed, aborted, refused}, reason` | |
| find | `person_detected` | `track_id, bbox, conf, src` | |
| find | `person_lost` | `track_id, gap_ms, last_bbox` | **身份保持断**（≠视野） |
| find | `identity_confirmed` | `track_id, method ∈ {face, body, manual}` | 谁是对的人 |
| approach | `nav_goal_set` | `target_xy, target_yaw, distance_m` | 1.5–1.9 m 侦测位（框架 §3.5） |
| approach | `arrived` | `pose_err_m, yaw_err_deg, dist_to_person_m` | **到位**（与视野无关） |
| approach | `nav_aborted` | `reason, pose_err_m` | |
| observe | `view_lost` | `src, reason ∈ {occluded, out_of_frame, roll, blur}, joints_missing[]` | **失去视野**（与到位无关） |
| observe | `view_restored` | `cvg, window_ms, joints_recovered[]` | A-FAR 的 CVG：`(V_now − V_frozen)` |
| observe | `pose_eval` | `metrics[{id, value, thr, actionable, observability}]` | |
| observe→hint | `hint_decided` | `target_joint, metric_id, text, policy ∈ {R1..R10}, suppressed_by` | **“该不该说”的决策必须留痕**，包括被抑制的原因 |
| hint | `point_plan` | `joints_deg, pointing_error_deg, clearance_m, gate` | 复用 `point_target` 输出 |
| hint | `point_exec` | `duration_ms, result ∈ {ok, refused, aborted}` | |
| hint | `utter_start` | `text, utter_id, phrase_count` | |
| hint | `utter_end` | `utter_id, truncated, stop_latency_ms, played_ms` | |
| hint→confirm | `user_speech` | `attribution, cls, text, asr_conf, near_field_ratio, latency_ms` | **归因**是核心字段 |
| confirm | `rep_observed` | `rep_idx, metric_values{}, improved{metric:bool}` | |
| confirm | `hint_effect` | `metric_id, before, after, verdict ∈ {followed, ignored, unclear}` | |
| confirm | `hint_ignored` | `metric_id, rep_count_since_hint` | |
| recover | `rollback` | `checkpoint, attempt, reason` | PAMM 的 checkpoint 回滚 |
| recover | `recover_enter` | `trigger ∈ {view_lost_persist, hint_ignored, gate_refused, person_lost}` | |
| recover | `recover_exit` | `cost_ms, method ∈ {reobserve, reposition, human_confirm, give_up}` | |
| any | `refuse` | `skill, reason, gate` | 安全门拒绝 |
| any | `stop_request` | `kw, src ∈ {kws, button, remote}` | **唯一能绕过 propose/commit 的事件** |

### 4.4 三条样例（JSONL）

```json
{"ts":"2026-12-07T15:04:03+0800","ep":"ep-0007","seq":40,"kind":"arrived","stage":"approach","ver":"trace/1","pose_err_m":0.061,"yaw_err_deg":8.2,"dist_to_person_m":1.62}
{"ts":"2026-12-07T15:04:04+0800","ep":"ep-0007","seq":41,"kind":"view_lost","stage":"observe","ver":"trace/1","src":"cam2","reason":"out_of_frame","joints_missing":["left_ankle","right_ankle"],"note":"到位了但脚出画 -> 站位失败而非导航失败"}
{"ts":"2026-12-07T15:04:06+0800","ep":"ep-0007","seq":42,"kind":"view_restored","stage":"observe","ver":"trace/1","cvg":0.31,"window_ms":2400,"joints_recovered":["left_ankle","right_ankle"]}
{"ts":"2026-12-07T15:04:09+0800","ep":"ep-0007","seq":43,"kind":"hint_decided","stage":"observe","ver":"trace/1","target_joint":"left_knee","metric_id":"knee_gap_vs_ankle_gap","text":"膝盖再打开一点。","policy":"R2","suppressed_by":null}
{"ts":"2026-12-07T15:04:10+0800","ep":"ep-0007","seq":44,"kind":"utter_start","stage":"hint","ver":"trace/1","utter_id":"u-118","text":"膝盖再打开一点。","phrase_count":1}
{"ts":"2026-12-07T15:04:11+0800","ep":"ep-0007","seq":45,"kind":"user_speech","stage":"hint","ver":"trace/1","attribution":"student","cls":"stop_request","text":"停","kw":"停","asr_conf":0.91,"near_field_ratio":0.83,"latency_ms":180}
{"ts":"2026-12-07T15:04:11+0800","ep":"ep-0007","seq":46,"kind":"stop_request","stage":"hint","ver":"trace/1","kw":"停","src":"kws","action":"abort_audio+freeze_arm"}
{"ts":"2026-12-07T15:04:11+0800","ep":"ep-0007","seq":47,"kind":"utter_end","stage":"hint","ver":"trace/1","utter_id":"u-118","truncated":true,"stop_latency_ms":210,"played_ms":380}
{"ts":"2026-12-07T15:04:12+0800","ep":"ep-0007","seq":48,"kind":"recover_enter","stage":"recover","ver":"trace/1","trigger":"hint_ignored","attempt":1}
{"ts":"2026-12-07T15:04:19+0800","ep":"ep-0007","seq":49,"kind":"recover_exit","stage":"recover","ver":"trace/1","cost_ms":7100,"method":"human_confirm"}
```

### 4.5 七个派生指标（“失败发生在哪一步”的答案）

| 指标 | 公式 | 回答什么问题 |
|---|---|---|
| `stage_fail_rate[s]` | 各 stage 内 `refuse|aborted|escalated` 数 / 进入次数 | **PAMM 式归因**：卡在找/接近/观察/提示/确认/恢复的哪一段 |
| `arrived_but_blind` | `arrived` 后 2 s 内出现 `view_lost` 的比例 | **A-FAR 式拆分**：到位 ≠ 看得见；区分“导航失败”与“站位失败” |
| `view_uptime` | observe 期内 `view_ok` 帧 / 总帧 | 观察质量，替代“有没有到” |
| `recover_eff` | `recover_exit(method≠give_up)` / `recover_enter` | 恢复是否真的成功 |
| `acq_exploit_gap` | `view_restored` 后 3 个 rep 内 `hint_effect=ignored` 的比例 | A-FAR 的“看回来了但没用上” |
| `attribution_err` | `user_speech` 中 backchannel/side_talk 被当成指令的条数 | **μ-Bench 的 Attribution**，直接对齐 |
| `stop_p95_ms` / `truncate_rate` | 求停→静音的 p95；被打断播报占比 | 交互可用性硬指标 |

`hint_effect` 是全表最关键的字段：**它让“说了但没学会”可测**，而不只是“说了”。

### 4.6 状态机不变量（可写成断言）

```
hint_decided  仅在 stage==observe 且 view_ok==true 且存在 actionable 指标时允许
utter_start   仅在 hint_decided 后允许，且距上次 utter_end >= 4 s
confirm       仅在 utter_end(truncated==false) 后允许，且需 >=1 个 rep_observed
recover_enter 由 view_lost 持续 >3 s / hint_ignored>=2 / refuse 触发
recover_exit  必须带 method；method==give_up 必须同时写 ep_end(reason)
stop_request  可在任意 stage 触发；只允许产生“减法”动作（静音/冻结/撤回）
```

### 4.7 工作量与风险

| 项 | 工作量 | 风险 |
|---|---|---|
| 事件埋点 + JSONL 写出（复用 `audit()` 信封） | **2–3 天** | 现有 18 技能要逐个加 `stage`/`ep`/`seq`，有回归风险 |
| 派生指标聚合脚本 | 1–2 天 | `view_ok` 的判定阈值要与 `person_pose`/`posture_eval` 的 `observability` 对齐 |
| 一段真人 dry-run 打标 + 人工对照 | 2 天 | 需真人 + 场地（框架 P2 门禁） |
| **合计** | **≈1 周** | 最大风险是**字段爆炸**：先只落 §4.3 表里 `kind` 的必填子集，别一次做全 |

---

## 5. 与现状对齐（读完两份文档的结论）

### 5.1 文档内部有一处数字冲突，必须先统一

| 位置 | 说法 |
|---|---|
| `框架v2...md:573`（§8 技能表） | `person_pose` **0.35–0.42 s/帧** `[实测]` |
| `框架v2...md:548`（§7.1 表） | 端到端 **约 90 ms（11 Hz）** `[推断]` |

两者差 **4–5 倍**。以 `[实测]` 为准，**L3 真实吞吐是 2.4–2.9 Hz**，不是“10–30 Hz”（§2 架构图）。这个偏差会连锁影响：①`approach` 阶段能不能做高频跟踪（不能，这就是 MediaPipe 并存的理由）②rep 边界检测的采样率（2.4 Hz 对深蹲 1.5 s/rep 只有 3–4 帧，**R2“只在 rep 边界出声”在现有吞吐下不可靠**，需要专门的低成本跟踪通道）。**建议：把 §7.1 那行改成“2D 关键点单次推理 10–30 ms；端到端 0.35–0.42 s/帧（实测）”**，否则所有时序假设都会建在错的数上。

### 5.2 PPT 的三处需要更正/补强

| PPT 原话 | 核实结果 |
|---|---|
| “借鉴 Jev 和 μ-Bench” | μ-Bench ✅ 成立；**Jev 不是基准**，是决策模型。应改引 **JEV-VAD（2611.15362）/ eot-bench** |
| “MediaPipe Pose Landmarker + RGB-D（要标定外参）” | **概念混淆**：`worldLandmarks` 是人体自身坐标，**不给相机系**；外参是深度/RGB→`base_link` 的事，与姿态模型无关。标定需求来自框架 §6.1，不来自换模型 |
| “PAMM 与 BAPL——把判对、打断、撤回和下一次变化分开记” | PAMM ✅（arXiv 2612.02116，过程偏好 + checkpoint 回滚）；**BAPL 查无此文**，建议改为 “PAMM + A-FAR（2609.37292）” |
| “A-FAR 提醒失去视野和到位要分别记录” | ✅ 方向对，但 A-FAR 的精确贡献是 **CVG（把可见性提升归因给相机运动）** 与 **acquisition–exploitation gap**。所以“分开记”要落到两个事件 + 一个 `cvg` 字段（§4.3） |
| “sherpa-onnx + 合成/播放，接可中断播放，实测停声和开口” | ✅ 可做，但**漏了 AEC**。没有 AEC 就只能做半双工 + 文本禁词（§1.2） |

### 5.3 需要在 harness 里新增的东西

现有 18 技能（框架 §8）**没有任何语音项**。最小新增：

| 层 | 技能 | 动作? | 输出 |
|---|---|---|---|
| L3 | `speak` | 否（但会发声） | `{utter_id, text, phrase_count, played_ms, truncated}` |
| L3 | `listen` | 否 | `{utterance, attribution, cls, asr_conf, endpoint_silence_ms}` |
| L0 | `stop_gate` | **是（减法）** | `{kw, src, action:"abort_audio+freeze_arm", latency_ms}` |

**一条必须写进安全门的规则**：`stop_gate` 是**唯一允许不经 propose/commit 的执行路径**，因为它只做减法（静音 / 原地冻结 / 撤回提示），且必须 fail-safe。这与框架 §2 “SafetyGate 唯一执行入口”并不冲突——但要在文档里明确写成“**减法旁路**”，否则实现者会把它排进队列，300 ms 就变成 3 s。

### 5.4 引用体检

本次核实成立的：`2611.34920`（μ-Bench）、`2612.02116`（PAMM）、`2609.37292`（A-FAR/BAVO-Bench）、`2611.15362`（JEV-VAD）、`2409.14891`（OTA）、`livekit/eot-bench`。

**未核实**：框架 §12 的 `2608.24384`、`2611.12911`、`2610.03691`（FlowHMR）以及“PromptHMR/多相机 ensemble”相关条目，本次没有逐条打开；PPT 里的 **RoboAgentLab / Fast-RUA / ReferTrack / PepperPose / Recova / AgentRoboCritic / ATLAS / FAB / LingBot-Navi** 也**未核实**（不在本次五项任务范围内）。**建议在引用进论文前用 DOI 号逐条复核**。

---

## 6. 建议执行顺序（按“零风险 → 有风险”）

| 顺序 | 任务 | 工作量 | 为什么先做 |
|---|---|---|---|
| 1 | 修框架 §7.1 的延迟数字（11 Hz → 2.4 Hz） | 0.1 天 | 不改这个，后面所有时序设计都建在错的数上 |
| 2 | 事件埋点 + JSONL（§4.3 的必填子集） | 2–3 天 | 纯只读，**今天就能做**；没有它，语音与姿态的收益都无法量化 |
| 3 | ASR/TTS 本机跑通 + `stop_latency` 打表 | 2 天 | 只读，零机器人风险；先拿到真实的 RTF 与本机音频链事实 |
| 4 | MediaPipe 作 `observability` 门（并存，不替换） | 0.5–1 天 | 只读；直接喂 `view_lost` |
| 5 | KWS 求停 + 减法旁路 | 2–3 天 | 需要动 `bridge.py` 与安全门 → **有回归风险**，要单独测 |
| 6 | 真机半双工打断实测（R1–R10 调参） | 3–5 天 | 需真人 + 场地（框架 P2 门禁） |

---

## 7. 明确没查到 / 无法确认的

1. **BAPL** —— 在机器人、人机交互、arXiv 语境下**查无对应物**。BAPL 只在医学影像（brain amyloid plaque load）与英国苹果种植协会出现。PPT 这一项要么是笔误，要么是内部命名。**建议直接改引 PAMM + A-FAR**，不要保留 BAPL 作为外部出处。
2. **Jev 作为“交互基准”** —— 不存在。它是 TypeSafe 的决策模型；与 turn-taking 相关的真实工作是 JEV-VAD / Omni-JEV。Omni-JEV 我只见到二手索引（awesome-jev-papers），**未打开原文**。
3. **sherpa-onnx 在机器人本机的真实 RTF** —— 官方数字是作者 macOS 单线程；**机器人上的数字 `[未核实]`**，因为 CUDA 状态、CPU 型号都还未确认（框架 §6.3）。
4. **KWS 的实际召回/误触发** —— 官方只给示例 wav；**多距离 + 噪声下的数据 `[未核实]`**，必须自己打表。
5. **MediaPipe 的 `num_poses` 多人行为** —— 文档只承诺单人，模型卡未评测；**多人可用性 `[未核实]`**。
6. **MediaPipe 的 ONNX 转换** —— 只有社区方案（`tflite2tensorflow` / `tf2onnx`），**没有官方支持**，我没有亲自跑通，**不保证坐标系与后处理一致**。
7. **机器人上 `pip install mediapipe` 是否可行** —— `[未核实]`；`files.pythonhosted.org` 在机器人上超时（框架 §6.3），必须走镜像。

---

**一句话交给主代理**：语音链（sherpa-onnx ASR+TTS+KWS）是**一周内可以打通且风险可控**的；MediaPipe 的正确用法是**只借 `presence/visibility` 做观测质量门，不替换 RTMPose**；PPT 里的 “Jev” 与 “BAPL” 两个引用需要更正为 **JEV-VAD/eot-bench** 与 **PAMM/A-FAR**；而真正该先做的是**修掉 §7.1 那个 11 Hz 的错数字**并**把过程事件先记起来**——否则后面所有“有没有变好”都无法回答。