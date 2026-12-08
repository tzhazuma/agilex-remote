# GVHMR 单人视频动捕后端（5090）

日期：2026-11-30　主机：`user-MD72-HB3-00`（`tangzh@10.19.138.148`）

## 1. 结论

**能在 5090 上真跑**。用真实画面（GVHMR 官方 `docs/example_video/tennis.mp4` 抽帧）跑出了 SMPL-X 人体参数与逐帧根节点轨迹，不是 stub。

- 服务文件：`~/mocap-backend/mocap_server.py`
- 运行环境：`/mnt/data/mocap5090/envs/gvhmr`（Python 3.10.21 + torch 2.8.0+cu128，`cuda.is_available()=True`，识别为 RTX 5090 / sm_120）
- 权重：全部就位，`weights_found=true`

| 权重 | 路径（相对 `repos/GVHMR/inputs/checkpoints`） | 大小 |
|---|---|---|
| GVHMR | `gvhmr/gvhmr_siga24_release.ckpt` | 163 MB |
| HMR2 (ViT 特征) | `hmr2/epoch=10-step=25000.ckpt` | 2.7 GB |
| ViTPose-H | `vitpose/vitpose-h-multi-coco.pth` | 2.5 GB |
| YOLOv8x | `yolo/yolov8x.pt` | 137 MB |
| SMPL-X neutral | `body_models/smplx/SMPLX_NEUTRAL.npz` | 109 MB |

## 2. 启动

```bash
ssh tangzh@10.19.138.148
cd ~/mocap-backend
nohup python3 mocap_server.py > server.log 2>&1 &
```

- 默认监听 `0.0.0.0:8792`；**端口被占时自动退到 8793，再不行 8794**，日志第一行会写明。
  2026-11-30 15:48 实测时 `8792` 被另一个任务的 `model_hub.py`（kinds=`vla,world`）占用，
  本服务因此实际监听 **8793**；当前实例以 `MOCAP_PORT=8793 nohup python3 mocap_server.py` 常驻在 8793，
  8792 留给那个 hub。
- 可用环境变量覆盖：`MOCAP_HOST` / `MOCAP_PORT` / `MOCAP_GPU`（默认 `0`）/ `MOCAP_TIMEOUT`（默认 900 s）。
- **只用 GPU 0**；GPU 1/2 空闲备用；GPU 3 有他人训练，代码里写死不用。
- 服务进程本身只依赖标准库；所有 torch 逻辑在 `envs/gvhmr/bin/python` 的子进程里跑，
  每次请求一个进程，结束后 CUDA 上下文销毁、显存必然归还，推理崩溃也不会带崩服务。

## 3. 接口

```bash
curl -s http://127.0.0.1:8793/health
# {"ok":true,"mode":"plugin","kinds":["mocap"],"models":{"mocap":"GVHMR"},"weights_found":true}

curl -s -X POST http://127.0.0.1:8793/infer -H 'Content-Type: application/json' -d '{
  "kind":"mocap","schema_version":1,"task":"body_pose",
  "payload":{"frames_b64":["<png/jpg base64>", "..."],"fps":15,"cam":12}}'
```

返回：

```json
{"ok":true,"kind":"mocap",
 "result":{"frames":8,"persons":[{"frames_detected":8,"has_smpl":true,
   "root_traj_shape":[8,3],"joints_used":["smplx"]}],
   "note":"single-person; no retargeting"},
 "latency_ms":24708,"usable_for_motion":false,
 "reason":"SMPL body parameters describe a human; no retargeting to Piper exists"}
```

- `cam`：`cam < 0` 或缺省 → 静态相机（跳过 SLAM，快）；`cam >= 0` → 动态相机（SIFT 视觉里程计估相机旋转）。
- 帧序列在 worker 内用 `cv2.VideoWriter`（mp4v）写成临时 mp4，再走官方 `tools/demo/demo.py`
  的 `parse_args_to_cfg → run_preprocess → load_data_dict → DemoPL.predict` 路径。
- 上限：900 帧、请求体 256 MB。连续请求串行执行（单 GPU 单模型）。
- 任何异常都返回 HTTP 200 + `{"ok":false,"error":"..."}`，进程不倒：
  `frames_b64[0] is not valid base64` / `unknown kind 'vla'` / `missing or oversized body` 已实测。

## 4. 实测数字（2026-11-30，GPU 0）

| 用例 | 帧数 | 相机 | 端到端延迟 | 检出帧 | 峰值显存(torch) |
|---|---|---|---|---|---|
| 契约示例 | 8 | 动态（cam=12） | **24.7 s** | 8/8 | 2.94 GiB |
| 中等 | 30 | 静态（cam=-1） | **30.3 s** | 30/30 | 3.08 GiB |
| 直跑 worker | 24 | 静态 | 46 s（含预处理 33.9 s） | 24/24 | 3.08 GiB |
| 历史长序列 | 312 | 动态 | 预处理 48.9 s + 推理 1.7 s | 312/312 | 3.24 GiB |

延迟几乎与帧数无关（8 帧 24.7 s vs 30 帧 30.3 s）：**时间主要花在 YOLOv8x / ViTPose-H / HMR2 三个权重的加载**（约 20 s），
不是模型推理。要让延迟降到秒级，需要改成常驻 worker 进程（见 §6）。

## 5. 能力边界与失败模式

1. **只输出人体 SMPL-X 参数**，不输出机器人关节、不做 retargeting，因此 `usable_for_motion` 恒为 `false`。这是模型定义，不是实现缺陷。
2. **单人**。多人画面只跟第一条轨迹；人一进一出会换 ID。
3. **30 fps 假设**：官方 demo 在拷贝视频时写死 `fps=30`。传入 `fps=15` 的帧序列，模型看到的时间轴会被压缩一半，
   **动作速度会快 2 倍**。做速度/轨迹判断时必须喂 30 fps 帧，或自行按 `30/fps` 校正速度。
4. **渲染段不可用**：官方 demo 的可视化需要编译版 pytorch3d，cp310/cu121 轮子在 sm_120 上装不上。
   已用 `/mnt/data/mocap5090/shim` 下的 `pytorch3d.transforms` 兼容层顶替，只跑推理、不渲染。
   因此没有带骨架叠加的输出视频，只有参数与根轨迹。
5. 动态相机路径用 SIFT 视觉里程计；画面纹理少、镜头静止或序列过短（<10 帧）时可能估不出相机运动。
   此时代码会返回 `ok:false`，请改用 `cam=-1` 走静态路径。
6. GPU 3 有他人训练，**绝不能把 `MOCAP_GPU` 设为 3**。
7. 首次请求约 20 s 花在权重加载上，超时设的是 900 s，正常不会触发。

## 6. 离“判断人是否进入机械臂扫掠区”还差哪几步

现状：能给出人的 3D 骨架与根节点轨迹，但**坐标系是相机坐标系或人体自身对齐的世界系**，和机械臂底座无关。

1. **坐标系对齐（最关键）**：需要相机外参（相机→机械臂基座）标定。GVHMR 的 `smpl_params_global`
   以“人体首帧朝向”定义世界系，不是机器人基座系；没有外参就无法把人体骨盆位置换算到扫掠区所在的坐标。
2. **尺度与地面**：单目重建的米制尺度依赖人体身高先验，实测骨长标准差 1–5 mm，但整体尺度可能有 5–10% 偏差；
   需要以机械臂可达半径做安全裕度补偿，最好加一块标定板或已知尺寸的参照物。
3. **时序延迟**：当前每次请求 25–30 s，属于“事后分析”量级。要用于在线避让，必须改成常驻模型 + 增量滑窗推理，
   目标 < 200 ms/帧；这需要改 worker 生命周期，不是调参能解决的。
4. **扫掠区判定逻辑本身**：还需要机械臂当前位姿（8765/挪走的运动接口）、扫掠体几何（`kimi-harness/geometry.json` 已有雏形）、
   以及“人-扫掠体”最短距离与滞回阈值策略。GVHMR 只提供“人在哪”，不提供“是否侵入”。
5. **可靠性**：单目在遮挡、逆光、只拍到上半身时会给错位姿态；安全相关的判断必须有第二路信号（例如深度相机或 2D 包围框兜底）。

## 7. 相关文件

- 本服务：`~/mocap-backend/mocap_server.py`（本仓库副本 `backend/mocap_server.py`）
- GVHMR 代码：`/mnt/data/mocap5090/repos/GVHMR`（commit `ee960bb6`）
- 运行产物：`/mnt/data/mocap5090/runs/http/<id>_body_pose/`（保留最近 20 次）
- 既有部署报告：`/mnt/data/mocap5090/scripts/`、本机 `AgileX-实验记录/mocap-5090/REPORT.md`
