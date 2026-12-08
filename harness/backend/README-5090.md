# kimi-harness 本地小模型后端（5090）跑通记录

目标：把 `backend/model_server.py` 的 `plugin` 模式从 stub 换成真实模型。本文记录**实际测到的数字**和踩到的坑，全部来自 2026-11-30 在 `tangzh@10.19.138.148` 上的真机运行。

## 1. 部署位置

| 位置 | 内容 |
|---|---|
| 本地 `backend/runner_real.py` | 真实推理插件（本次新增，唯一新增的代码） |
| 服务器 `~/kimi-vlm-backend/model_server.py` | 原样拷过去，协议未改 |
| 服务器 `~/kimi-vlm-backend/runner_real.py` | 同上 |
| 服务器 `~/kimi-vlm-backend/runner.py` | **`runner_real.py` 的副本**，见下面第 4 条 |

模型：`/home/tangzh/.cache/huggingface/hub/models--Qwen--Qwen3.5-4B/snapshots/851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a`（本地快照，离线，未下载任何权重）
解释器：`/home/tangzh/agilex-experiments/qwen35-2b/venv/bin/python`（torch 2.11.0+cu128 / transformers 5.24.0）

## 2. 启动命令（实际用过的）

```bash
ssh -i ~/.ssh/id_ed25519_kimi_5090 tangzh@10.19.138.148
cd ~/kimi-vlm-backend
VP=/home/tangzh/agilex-experiments/qwen35-2b/venv/bin/python
M=/home/tangzh/.cache/huggingface/hub/models--Qwen--Qwen3.5-4B/snapshots/851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a
nohup env VLM_HOST=0.0.0.0 VLM_PORT=8791 \
  VLM_PYTHON=$VP VLM_MODEL=$M VLM_RUNNER=runner_real.py VLM_TIMEOUT=300 \
  CUDA_VISIBLE_DEVICES=0 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
  $VP model_server.py > server.log 2>&1 &
```

注意 `VLM_TIMEOUT=300`：默认 60 s 不够，第一次请求要等 daemon 加载模型 + warmup。

`VLM_RUNNER` 是**装饰性**的——`model_server.py` 把 runner 路径硬编码成 `backend 目录/runner.py`，不会读这个变量。所以：

```bash
cp runner_real.py runner.py    # 部署时必须做这一步
```

## 3. 关闭命令

```bash
ssh -i ~/.ssh/id_ed25519_kimi_5090 tangzh@10.19.138.148 '
  pkill -f "kimi-vlm-backend/runner.py --serve"   # 模型 daemon（释放显存）
  sleep 3
  kill <model_server 的 pid>                       # HTTP 服务
  nvidia-smi --query-gpu=index,memory.used --format=csv,noheader
'
```

**坑**：用 `pkill -f "runner_real.py --serve"` 会把你自己那条 ssh 命令也匹配上，连会话一起杀掉（我第一次就踩了，exit 255）。要么在 pattern 里加路径前缀 `kimi-vlm-backend/runner.py`，要么直接 `kill <pid>`（`pgrep -af "serve --model"` 查）。

确认标准：GPU 0 回到 `2 MiB`。

## 4. 架构：为什么有 daemon

`model_server.py` 每收到一次 `/infer` 就 `subprocess.run([python, runner.py, ...])` 一次。如果 runner 直接加载模型，**每次请求都要重新加载 4B（约 5 s）**，60 s 超时下连续请求会很脆。

所以 `runner_real.py` 两个角色：

- 被 spawn 的进程（默认）：读 stdin 的 base64 → 转发给 daemon → 打印一个 JSON。daemon 不在就自己拉起来（`flock` 防并发重复启动）。
- `--serve`：在 `127.0.0.1:8799` 常驻，模型只加载一次，每请求纯推理。

daemon 是 `start_new_session=True` 拉起的，`model_server.py` 重启它也不受影响——所以**关服务时记得单独 kill 它**，否则显存一直占着。

日志：`~/kimi-vlm-backend/daemon.log`（加载/tok 速率）、`server.log`（是否回落到 stub）、`infer_log.jsonl`（每次请求的模型原话 + 解析结果）。

## 5. 实测数字

| 项 | 实测值 |
|---|---|
| 模型加载 | **4.89 s**（bf16，页缓存热） |
| 显存（torch 分配） | **8.46 GiB** |
| 显存（`nvidia-smi` 稳态 / 峰值） | **9594 MiB / 9808 MiB** |
| 预处理 | 28 ms |
| 单次生成 | **1.47 – 4.51 s**（37–73 tokens，约 16–20 tok/s） |
| 单次端到端（已 warm） | **1.6 – 4.6 s** |
| 冷启动端到端（含加载+warmup） | **17.5 s** |
| 请求总数 / schema 通过 / 重试 | **13 / 13 / 0** |
| 回落 stub 次数 | **0** |

GPU 使用：只用 GPU 0；GPU 1/2 全程 2 MiB，GPU 3 是别人的 9752 MiB，没碰。

### 逐次结果

图：`A` = `right-handeye/p05_j5_p10_cam0.jpg`（640×480，板子特写几乎占满），`B` = `right-stage-b/b02_pre3_cam0.jpg`（640×480，板子局部+斜视角），`C` = `right-locate/a_before_cam4.jpg`（1280×720，整间实验室，板子在画面中部）。

| # | 图 | task | 模型原始输出 | 最终返回 | 判断 |
|---|---|---|---|---|---|
| T1 | A | board_visible | `bbox [0,0,1000,690]` (0–1000 尺度) | `[0,0,1,0.69]` conf .99 | 对（板子确实占满上半部） |
| T2 | B | board_visible | `bbox [0,0,560,848]` | `[0,0,0.56,0.848]` bearing=left | **框偏小**：只框住左侧标记区，白色面板实际延伸到 x≈0.9 |
| T3 | C | board_visible | `bbox [468,433,709,936]` | `[0.468,0.433,0.709,0.936]` | 很准（人工估计 x[0.47,0.72] y[0.42,0.95]） |
| T4 | C | person_present | `false, conf 0.0` | `present=false` | 对（画面里只有机械臂，没有人） |
| T5 | C | scene_summary | `bbox [0.46,0.43,0.71,0.93]`（这次是 0..1） | 摘要合理 | 对 |
| T6 | A | person_present | `false, conf 0.0` | `present=false` | 对 |
| T7 | B | scene_summary | `bbox [0.0,0.0,0.56,0.83]`（0..1） | bearing=left | 框同样偏小 |
| N1 | C 裁 x<0.35（门/桌/墙，无板） | board_visible | `false` | `false` | 对 |
| N2 | A 裁下方 38%（只剩白色面板本体） | board_visible | `true, conf 0.9` | `true` | **存疑**：画面里确实还有板子的白色面板，只是没有棋盘格，不能算纯误报 |
| N3 | C 裁 x>0.75（显示器+墙） | board_visible | `false` | `false` | 对 |
| N4 | C 裁左侧门+桌 | board_visible | `false` | `false` | 对 |
| N5 | C 裁顶部 30%（墙+门楣） | board_visible | `false` | `false` | 对 |

负例裁剪是用 PIL 从 `a_before_cam4.jpg` / `p05_j5_p10_cam0.jpg` 现切的，属于**合成帧**，不是真机新采集的帧，亮度和视角与真实"板子不在了"的光照条件并不等价。

## 6. 失败模式 / 坑

1. **bbox 尺度不统一（最要命）**。同一套 prompt 下，模型有时回 0–1000（Qwen 原生 `bbox_2d` 尺度），有时回 0..1，13 次里两种都出现过。解析层只能按数值大小猜尺度（`runner_real.py::normalise_bbox`：`≤1.5` 原样、`≤101` 当百分比、`≤1005` 除 1000、再大才当像素）。**猜错就整框打偏**，而且错得静默——schema 依然合法。
2. **bbox 在斜视/局部视角偏小**。T2/T7 只框住棋盘格标记，没覆盖整块白色面板。要拿框做区域判断一定偏。
3. **bearing 贴阈值**。T3 的 cx=0.588，离 `center/right` 的 0.6 分界只有 1.2%；框动一点 bearing 就翻，而且是硬三档，没有中间值。
4. **confidence 退化**。无目标时一律 `0.0`，有目标时 0.9–1.0，是二值不是校准概率，下游没法设安全门限。
5. **慢**。缺 `causal_conv1d` 和 `flash-linear-attention`，daemon 日志明确写着回退到参考实现 `"much slower"`，这就是 4B 在 5090 上只有约 18 tok/s 的原因。按约束没有安装；要提速这两个包是第一优先级。
6. **本机 curl 必须带 `--noproxy '*'`**。本机 Clash 在 `127.0.0.1:7897`，不加会拿到 502 并误判成"服务器不可达"。服务器 `0.0.0.0:8791` 本身可达，无需退回 127.0.0.1。
7. 空 `image_b64` / 非法 task 会被 `model_server.py` 正确挡成 400，这一层没问题。

## 7. 结论：不能当清场/运动依据

能用的部分：宽景图上的粗定位（T3 误差约 1–2% 画幅）、场景摘要、以及"画面里有没有板子"这个粗粒度二分类（4 个纯净负例全对）。

不能用的理由，按严重程度：

- **person_present 的召回完全没测过**。2 次测试都是"没有人"的场景，模型都答 false——这只证明了它没在这两张图上误报，**完全没有证据表明画面里真的出现人时它能报出来**。清场逻辑要的正是召回，而这里零样本。
- **坐标不可信**。尺度每次现猜（0..1 或 0..1000），斜视时框还系统性偏小；任何"目标是否进入禁入区"的几何判断都会随时错。
- **没有时序**。单帧 VLM，看不到运动，也没法给出"人正在靠近/离开"，做不了互锁。
- **2–4.6 s/帧、18 tok/s**。人以 1 m/s 走动，一次推理期间已经移动 2–4 m。
- **confidence 二值化**，既不能证明存在也不能证明不存在，无法作为门限。

结论：这套东西现在是一个**可用的"看一眼描述一下"的图像标注器**（离线打标、粗检板子），而不是安全/运动使能信号。要往清场方向走，至少得先补：真实有人场景的召回测试、固定尺度约定的 bbox（或让模型输出原图像素）、以及换成能跑 <100 ms 的检测器——
一个 4B 通用 VLM 每次问一遍，天然不适合做安全回路。
