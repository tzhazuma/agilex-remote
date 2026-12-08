# 8792 统一模型网关：π0.5 (vla) + FastWAM (world)

在 5090 服务器（`tangzh@10.19.138.148`）上把 **π0.5（pi05_base）** 和 **FastWAM（libero_uncond_2cam224）**
暴露成一个 HTTP 服务，监听 `0.0.0.0:8792`，供机器人侧调用。只用 Python 标准库，不需要装任何包。

> 与 8791 的 VLM 后端完全独立，互不影响；没有碰 8765/8790/8791，没有连机器人，没有动 GPU3。

---

## 1. 文件位置

| 本地归档 | 服务器路径 | 说明 |
|---|---|---|
| `model_hub_8792.py` | `~/model-hub/model_hub.py` | HTTP 网关（stdlib `http.server`） |
| `worker_pi05.py` | `~/model-hub/worker_pi05.py` | vla worker，跑在 pi05 的 venv（Python 3.11 + jax 0.5.3） |
| `worker_fastwam.py` | `~/model-hub/worker_fastwam.py` | world worker，跑在 fastwam 的 venv（Python 3.10 + torch 2.7.1） |
| `smoke_8792.sh` | `~/model-hub/smoke_8792.sh` | 端到端验证脚本（真实 JPEG + 交替请求 + 显存采样） |

运行时产物：`~/model-hub/smoke/`（每次跑前清空重建）、`~/model-hub/{vla,world}_worker.log`（worker 的 stderr）。

---

## 2. 启动 / 停止

容器里任何 Python 都能跑 hub（纯标准库）：

```bash
# 启动
nohup python3 -u ~/model-hub/model_hub.py >> ~/model-hub/hub.log 2>&1 &
echo $! > ~/model-hub/hub.pid

# 探活
curl -s http://127.0.0.1:8792/health

# 停止（会先杀掉 worker 子进程，显存自然归还）
kill -TERM "$(cat ~/model-hub/hub.pid)"

# 确认显存
nvidia-smi --query-gpu=index,memory.used --format=csv,noheader
```

重启整个验证流程：

```bash
bash ~/model-hub/smoke_8792.sh     # 约 4.5 分钟，结束后自动停服并打印 GPU 状态
```

hub 本身不加载任何模型：第一次 `/infer` 才会拉起对应 worker（所以第一次请求很慢，见第 4 节）。
空闲时 GPU0 就是 2 MiB。

---

## 3. 接口

### `GET /health`

```json
{"ok": true, "mode": "plugin", "kinds": ["vla", "world"], "resident": "vla",
 "models": {"vla": "pi05_base", "world": "fastwam-libero"},
 "gpus": [{"index": 0, "used_mib": 8870}, {"index": 1, "used_mib": 2},
          {"index": 2, "used_mib": 2}, {"index": 3, "used_mib": 9752}],
 "timings": {"load_s": 34.32, "unload_s": 0.0}}
```

- `resident`：`"vla"` / `"world"` / `null`（空闲）。
- `timings`：最近一次加载 / 换出的耗时（秒），是契约里的附加字段，方便排查。

### `POST /infer`

```json
{"kind": "vla", "schema_version": 1, "task": "board-grasp",
 "payload": {"image_b64": "<base64 JPEG>", "cam": 0, "prompt": "pick up the board"}}
```

vla 返回的 `result`：

```json
{"action_shape": [1, 50, 32], "horizon": 50,
 "sample": [[a,b,c], ...3 步], "finite": true,
 "image_source": "request", "prompt_echo": "pick up the board",
 "num_steps": 10, "peak_bytes_in_use": 7118666752}
```

world 返回的 `result`：

```json
{"action_shape": [32, 7], "sample": [[7 维], ...3 步], "prompt_echo": "...",
 "finite": true, "image_source": "request",
 "context_source": "t5_cached", "num_inference_steps": 10, "seed": 42,
 "peak_allocated_gib": 12.66}
```

两者都固定返回：

```json
"usable_for_motion": false,
"reason": "..."
```

**`latency_ms` 是这次请求的端到端耗时**，包含可能的换入/换出。想在客户端区分「等了多久加载」和「推理多快」，
看 hub 日志里的 `load_s` / `unload_s` / `infer_ms` 三个字段。

错误一律 HTTP 200 + `{"ok": false, "error": "..."}`：

```bash
$ curl -s -X POST -d '{"kind":"bogus"}' http://127.0.0.1:8792/infer
{"ok": false, "error": "kind must be one of ['vla', 'world'], got 'bogus'"}
$ curl -s -X POST -d '{"kind":"world","schema_version":9}' http://127.0.0.1:8792/infer
{"ok": false, "error": "unsupported schema_version 9 (expect 1)"}
```

---

## 4. 显存策略与实测

### 做法

一个进程里同时装 jax 和 torch 不现实（两个 venv、两个 Python 版本），所以：

**每个模型 = 一个子进程，换模型 = 杀掉当前子进程再拉起另一个。**

- 换模型时 `terminate()` → `wait()` → 轮询 `nvidia-smi` 直到 GPU0 用量 < 500 MiB（驱动回收有几秒滞后，
  实测最长 2.4 s），确认内存真的还回来了才去加载下一个模型。这样保证任何时刻只有一个模型占显存。
- 加载超时 180 s（超过则 `ok:false` 且 `error` 以 `load_timeout:` 开头），推理超时 240 s。
- worker 启动时立刻做一次 warmup（含 jit 编译），把编译/首次分配的开销摊进「加载」，不摊进请求。
- 单模型常驻，`resident` 与换入换出耗时写进 `~/model-hub/hub.log` 和 `/health.timings`。

### 实测（2026-11-30，真实 JPEG `pi05/images/cam0.jpg` 640×480，交替请求）

| # | kind | prompt | 端到端 latency_ms | 纯推理 infer_ms | 换入 load_s | 换出 unload_s | 峰值显存 | finite |
|---|---|---|---|---|---|---|---|---|
| 1 | vla | pick up the board | 35140 | 716 | 34.32 | 0 (GPU 空闲起) | 7.19 GB (jax 内部) / GPU0 8870 MiB | true |
| 2 | world | pick up the board | 72438 | 503 | 67.85 | 3.90 | 12.66 GiB | true |
| 3 | vla | pick up the board | 34031 | 621 | 32.76 | 0.45 | 7.12 GB / GPU0 13147 MiB | true |
| 4 | world | describe the weather in Paris | 69408 | 513 | 66.86 | 1.86 | 12.66 GiB | true |
| 5 | vla | pick up the board | 34860 | 1606¹ | 32.60 | 0.46 | 7.12 GB / GPU0 8806 MiB | true |

¹ 第 5 次推理出现 1.6 s 抖动（其余 0.62–0.72 s），判断是权重页回收/首次访存，不是稳态表现。

- **GPU0 全程最高 13646 MiB**（32 GB 卡，余量充足）；最开始的版本曾出现 17353 MiB 的瞬时尖峰，
  加了「等显存真正释放」之后回落到 13646 MiB。
- 每次换出后 GPU0 实测回到 **2 MiB**（日志 `gpu0 released after 0.08–2.42s`），证明换入换出确实生效，
  两个模型不会同时驻留。
- 服务停止后：`0=2 MiB, 1=2 MiB, 2=2 MiB, 3=9752 MiB`（GPU3 是别人的任务，全程未受影响）。

### 换入换出成本的现实含义

- vla 换入约 **33 s**，world 换入约 **67 s**（12 GB 权重读盘 + 编译，磁盘带宽受限）。
- 交替请求意味着每次切换都是 ~35 s / ~70 s 的等待，端到端延迟被换模型主导。
- 结论：**这条路径适合离线/低频调用，不适合实时闭环控制**。真要做实时策略，必须把模型量化到能同时常驻，
  或者固定只用一个模型常驻。

---

## 5. 为什么 `usable_for_motion` 必须是 false

这不是保守起见，是两边的输出缺了执行所需的关键信息：

**vla（π0.5）缺的是归一化与动作变换**

- `~/agilex-experiments/pi05/models/pi05_base/` 下**只有 `assets/` 和 `params/`，没有任何 `norm_stats`**
  （`find ... -iname "*norm*"` 空结果）。openpi 的策略输出是归一化空间的量，
  没有 norm_stats 就无法反归一化回真实物理量。
- 没有 Piper 的 `DeltaActions` / `EEDelta` 变换：模型输出的是 32 维向量，但维度语义、是否增量、
  单位全都没定义。
- 没有 Piper 的输入契约：本实现把**单路图像复制到三个视角**（`base_0_rgb` / `left_wrist_0_rgb` /
  `right_wrist_0_rgb`），state 固定填 32 维零向量。真实部署必须给三路相机和真实本体状态。

**world（FastWAM）缺的是机型与标定**

- 输出是 **LIBERO 仿真的 7 维末端位姿增量**（x, y, z, r, p, y, gripper），不是 Piper 的关节指令，
  也没有仿真单位到真实米/弧度的换算。
- 没有 Piper 的任务统计与 checkpoint，gripper 一维是 LIBERO 的二值语义，不是这台夹爪的开合量。
- proprio 固定填 8 维零向量，prompt 走的是**预编码 T5 缓存**：`contexts.pt` 里只有
  `"pick up the board"` 和 `"describe the weather in Paris"` 两条；其它 prompt 用按 prompt 哈希
  播种的随机 context 顶替，结果里 `context_source` 会标成 `random_unencoded_prompt`。
  要支持任意 prompt，需要用 `~/agilex-experiments/fastwam/scripts/encode_text_prompts.py`
  扩充缓存（它会额外加载 UMT5 文本编码器，约 +5 GB 显存，本次没做）。

所以两个端点的定位是：**打通了「有没有模型、输出是否数值有效」这条链路，但输出不能直接下发给执行器。**

---

## 6. 已验证 / 未验证

已验证（本次真跑）：

- 真实 JPEG 经 HTTP 分别请求 vla 与 world 各成功，`finite=true`，形状 `[1,50,32]` 与 `[32,7]` 符合契约。
- 交替请求 5 次（vla→world→vla→world→vla），每次换模型后 GPU0 回落到 2 MiB，`resident` 字段随请求正确翻转。
- 错误 kind、错误 schema_version 均返回 `ok:false`，hub 进程不退出。
- `SIGTERM` 停止后 GPU0 = 2 MiB，无残留进程。

未做 / 已知限制：

- 多路相机（三路 for π0.5，双目 for FastWAM）→ 目前单图复制，payload 里没有多相机字段。
- 真实 proprio / 真实 prompt 文本编码 → 见第 5 节。
- 并发：全局一把锁 + 单模型常驻，本质是串行的；并发请求会排队，不会并行加速。
- world 的 `image_source=request` 时两路（cam0/cam2）用的是同一张图。
- 没有加鉴权，仅适合内网。

---

## 7. 日志样例

```
15:52:15 [vla] ready in 34.32s (load_total_s=34.1)
15:52:16 [infer] kind=vla resident=vla latency_ms=35140.4 infer_ms=715.7 load_s=34.32 unload_s=0.00 swapped=True prompt='pick up the board'
15:52:18 [vla] stopped in 1.47s
15:52:20 [hub] gpu0 released after 2.42s (used_mib=2)
15:53:28 [world] ready in 67.85s (load_total_s=65.8)
15:53:29 [infer] kind=world resident=world latency_ms=72437.7 infer_ms=502.9 load_s=67.85 unload_s=3.90 swapped=True prompt='pick up the board'
```
