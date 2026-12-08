# kimi-harness

机器人侧的多模型 harness：**云端模型做规划，本地技能做执行**。设计参考了同机
`~/tpose_assist/board_harness_r01`（Codex 版）的「模型只选一个技能、本地 worker 执行、逐步留档」，
但补上了它没有的两点：**带类型参数的技能** 与 **propose / commit 两段式**。

## 1. 角色划分

```
┌──────────────────────────────┐        HTTP (127.0.0.1:8790)
│ 规划层：云端大模型            │  ───────────────────────────┐
│  （Kimi Code / GPT / DeepSeek）│   /state /skills /propose /commit
└──────────────────────────────┘                              ▼
                                              ┌───────────────────────────────┐
                                              │ bridge.py（本目录）            │
                                              │  校验 → 预检 → 提案 → 提交     │
                                              └───────────────┬───────────────┘
                                                              ▼
                                              ┌───────────────────────────────┐
                                              │ skills.py                     │
                                              │  只读：observe / snapshot /    │
                                              │        read_markers           │
                                              │  运动：move_joint / gripper    │
                                              └───────────────┬───────────────┘
                                                              ▼
                                        agilex-remote-server  127.0.0.1:8765
                                        （CAN 双臂 / 底盘 / 4 路相机）
```

规划器**永远不直接调 8765**；它只跟 bridge 说话，bridge 决定能不能执行。

## 2. 三个安全边界

1. **参数白名单**：每个技能的 JSON Schema 限定类型、枚举、最小/最大值；未知参数直接拒绝。
2. **两段式**：`/propose` 只校验并返回带 `args_hash` 的提案（TTL 120 s），**不执行**；
   `/commit` 才执行，且必须重新通过预检。
3. **外部互锁**：运动技能要求
   - `catalog.json` 里 `motion_enabled: true`
   - E-STOP 未触发
   - 双臂无 fault、反馈新鲜
   - **控制租约空闲**（别人持有就 409，绝不抢占）
   - 租约 generation 与提案时一致（状态变了要重新提案）

另外：运动技能执行期间每 5 s 心跳续租，结束后无论成败都释放；单技能分步下发（关节 2°/段、
夹爪 5°/段），不会一次给一个大目标。


## 2.5 技能分层（当前 18 个）

按「能力越弱越靠下、越靠近硬件越靠下」排布。上层永远不会直接拿到执行权。

| 层 | 技能 | 动作? | 依赖 | 说明 |
|---|---|---|---|---|
| L1 感知 | `observe` | 否 | 8765 `/api/status` | 紧凑状态（关节/夹爪/租约/电池） |
| L1 感知 | `snapshot` | 否 | `/frame` | 落一帧，给上层做人工核对 |
| L1 感知 | `read_markers` | 否 | cv2 ArUco | 归一化像素；**不做米制声明** |
| L1 感知 | `board_in_camera` | 否 | cv2 solvePnP | 相机系米制平面：法向、倾角、距离、RMS |
| L3 融合 | `board_probe` | 否 | 上面两者 | 多腕相机择优：覆盖优先、精度次之，返回最佳视角 |
| L1 感知 | `vla_propose` | 否 | 5090 π0.5 | 动作块形状/样本；**训练归一化空间，不可执行** |
| L1 感知 | `wm_evaluate` | 否 | 5090 FastWAM | 32×7 LIBERO EEF 动作；**无 Piper 权重，不可执行** |
| L1 感知 | `mocap_analyze` | 否 | 5090 GVHMR | 人体姿态；**描述人而非机器人，无重定向** |
| L1 感知 | `survey_plan` | 否 | FK·手眼 | 「腕部相机看向人」的 J1–J6 + 实测取景；**全局相机缺席时的替代方案** |
| L1 感知 | `point_target` | 否 | FK·手眼 | 指向人体某 3D 点的 J1–J6 + 指向误差 + 净空 + 安全门 |
| L1 感知 | `shadow_plan` | 否 | FK·手眼 + `/api/status` | guard→point→hold→return 四段影子轨迹（JSONL），**零运动** |
| L1 感知 | `model_health` | 否 | 全部后端 | 逐后端探活，部分挂掉仍返回 ok |
| L1 感知 | `vlm_query` | 否 | 本地视觉后端 | 严格 schema；`advisory_only`，**不是清场证明** |
| L1 感知 | `vlm_health` | 否 | 后端 `/health` | 后端可用性；全挂也算 ok |
| L2 运动 | `move_joint` | 是 | `/api/arm` | 2° 分段；读回滞后 >2° 打 `lag_warning` |
| L2 运动 | `set_gripper` | 是 | `/api/gripper` | 绝对 0–70°，5° 分段 |
| L2 运动 | `gripper` | 是 | `/api/gripper` | 相对量，兼容旧调用 |
| L2 运动 | `drive_distance` | 是 | `/api/drive` + `odom` | **里程计不可变就直接拒动**，不盲开 |
| L1 感知 | `chassis_odom_probe` | 否 | status + CAN 0x311 | 探测里程计/轮计数是否可用，不取租约 |
| L2 运动 | `drive_stop` | 是 | `/api/drive` | 只发零速 |
| L2 运动 | `turn_angle` | 是 | `/api/drive` | **开环**（无 yaw 反馈），标注 `requires_verified` |

闭环在哪里：`drive_distance` 用 `/api/status` 的 `odom_x/odom_y` 判距；关节用读回值判滞后；
夹爪用实测角。没有闭环的量（转向）被显式标注，必须靠标记物复核。

## 2.6 四条已知限制（别踩）

1. **odom 可能不发**：`drive_distance` 启动时采样两次，若 `odom_x/odom_y` 缺失或两次完全相同，直接返回失败。
   这是故意选择的失效模式——宁可不动，也不盲开。
2. **转向无反馈**：`turn_angle` 按 0.35 rad/s 估算时长，实际转速受地面/电量影响；必须用 `read_markers` 前后对比复核。
3. **倒车识别不出**：反向判定基于「锁定首段位移方向」，整段倒着走会被当成正常，属已知盲点。
4. **`arm`/`joint` 越界报错而非夹紧**：夹紧可能把 2° 打到另一只手臂上，所以选择失败。


## 2.7 模型后端协议（VLM / VLA / 世界模型 / 动捕）

四类模型统一成**一个只读契约**，机器人侧不关心它们内部怎么实现：

```json
POST /infer
{"kind":"vlm|vla|world|mocap", "schema_version":1, "task":"...",
 "payload":{ "image_b64":"...", "frames_b64":["..."], "prompt":"...", "cam":4 }}

→ {"ok":true, "kind":"vla", "result":{...}, "latency_ms":1234,
   "usable_for_motion":false, "reason":"no Piper normalisation statistics installed"}
```

端口划分：**8791 = VLM**（已验证端到端 3.8 s），**8792 = VLA + 世界模型 + 动捕**（按需换入换出）。

### 为什么后三者只能当建议

| 模型 | 输出 | 缺什么 | 结论 |
|---|---|---|---|
| π0.5 | `(1, 50, 32)` 动作块 | Piper 归一化统计 + policy transform | 不能下发 |
| FastWAM | `(32, 7)` EEF delta | Piper checkpoint（只有 LIBERO/RoboTwin） | 不能下发 |
| GVHMR | SMPL 人体参数 | 人到机器人的 retargeting | 不能下发 |

harness 在代码里强制这一点：`skills_models.py` 无论后端返回什么，都会覆盖成
`usable_for_motion: false` / `executable: false` 并附 `blocked_reason`，
且 `bridge.execute()` 的运动预检**从不读取这些结果**。有专门测试断言"后端谎报可用也会被覆盖"。


## 2.8 四类模型的真实端到端实测（2026-11-30）

从**机器人侧**发起，经 bridge → 5090 后端，全部为真实权重：

| 技能 | 结果 | 延迟 | 说明 |
|---|---|---|---|
| `model_health` | ok | — | 五个后端的 kind/ok 一次列全 |
| `vlm_query` | ok | **2.3–2.9 s** | Qwen3.5-4B，bbox+bearing+conf 通过 schema |
| `vla_propose` | ok | **59.6 s**（含换入） | π0.5 `(1,50,32)`，warm 约 0.7 s |
| `wm_evaluate` | ok | **1.0 s**（已常驻） | FastWAM `(32,7)`，冷启换入曾 >180 s |
| `mocap_analyze` | ok | **11.2 s**（4 帧） | GVHMR，首帧冷启 24.7 s |

### 冷启/换模型是主要延迟来源

- 单模型常驻 + 按需换出：`unload ≈ 27 s`、`load π0.5 ≈ 35 s`、`load FastWAM ≈ 65 s`。
- 三个服务同卡时（VLM 9.5 GiB + π0.5 6.65 GiB + FastWAM 12.7 GiB）会互相挤压，
  实测出现过 world 换入 **>180 s** 仍超时。
- **操作建议**：规划器先调 `model_health` 看 `resident`，尽量复用已常驻的模型；
  或接受"一次换模型 ≈ 1 分钟"的成本。
- **已尝试但未生效**：给 VLM 服务加 `CUDA_VISIBLE_DEVICES=1` 启动，daemon 仍然落在 GPU 0
  （`backend/runner.py` 在拉子进程时重建了环境变量，覆盖了可见性设置）。要真正分卡需要改
  `runner.py` 的 env 构造，属于后端侧改动，本轮未做。
- 冷启动超时已从 12 s / 60 s 统一抬到 120 s（VLM）与 180 s（VLA/世界模型/动捕），
  实测冷启 17 s、换模型 27 s 卸载 + 35/65 s 加载都能容纳。


## 2.9 底盘闭环反馈：两个通道都实测可用（2026-11-30）

`chassis_odom_probe` 真机结果（无运动、不取租约）：

| 通道 | 实测 | 含义 |
|---|---|---|
| `/api/status` `chassis.odom_x/odom_y` | 字段存在，空闲时恒 0.0 | 由 0x221 速度积分得来，**移动时才变化** |
| CAN `0x311` 轮计数 | **2 s 内 200 帧**，值 `[609, 181]`，差值 `[0,0]` | 左右轮 int32 累计计数，**可直接做里程** |

结论：`drive_distance` 用 `odom_x/odom_y` 判距是有依据的；一旦上游不积分（或字段为 0 不变），
技能会返回 `odometry unavailable` 而不是盲开。若需要更硬的里程，可直接读 `0x311` 做差分。

## 3. 接口

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/health` | 版本、`motion_enabled`、在途提案数 |
| GET | `/state` | 紧凑状态：estop / lease / chassis / arms / recorder |
| GET | `/skills` | 技能目录（含参数 schema 与 `limit_s`） |
| POST | `/propose` | `{"skill":..., "args":{...}}` → `proposal_id` + `args_hash` + 当前状态 |
| POST | `/commit` | `{"proposal_id":...}` → 执行，返回 receipt |
| GET | `/runs` | 最近 10 次执行的摘要 |

`/state` 只给结构化文本，不给图像；图像只在技能执行时落盘，避免把视觉塞进规划上下文。

## 4. 用法

```bash
./start.sh                       # 启动（写 bridge.pid）
curl -s localhost:8790/state     # 看状态
curl -s localhost:8790/skills    # 看能力

# 一步：先提案
P=$(curl -s -X POST -H 'Content-Type: application/json' \
      -d '{"skill":"read_markers","args":{"cam":4}}' localhost:8790/propose)
PID=$(echo "$P" | python3 -c 'import sys,json;print(json.load(sys.stdin)["proposal_id"])')

# 再提交
curl -s -X POST -H 'Content-Type: application/json' \
     -d "{\"proposal_id\":\"$PID\"}" localhost:8790/commit
```

产物：`runs/<run_id>/{receipt.json, cam*.jpg}`；全过程另有 `audit.jsonl`。

## 5. 已实测

| 用例 | 结果 |
|---|---|
| `observe` 提案 + 提交 | 通过，返回双臂 6 关节、夹爪、租约、电池 |
| `read_markers` 四路 | cam0=0、cam2=1、**cam4=18**、cam12=0（DICT_4X4_50） |
| 运动技能在 `motion_enabled=false` | 拒绝：`motion disabled in catalog.json` |
| 运动技能在别人持租约时 | 拒绝：`lease held by 'codex-board-online'` |
| 越界参数 `cam=7` | 拒绝：`argument 'cam' outside enum` |
| 未知参数 `evil=1` | 拒绝：`unknown argument 'evil'` |


## 5.1 分层后的实测（2026-11-30）

| 用例 | 结果 |
|---|---|
| `board_in_camera` cam0（真实帧） | 6 个标记、平面倾角 26.1°、RMS **0.84 mm**、距离 0.300–0.424 m |
| `board_probe`（真机） | 选中 cam2：15 个标记、0.49–0.69 m、倾角 37.9°、RMS 5.2 mm |
| `vlm_health`（无后端） | `ok:true`，两个后端均 `unreachable`，不抛异常 |
| `vlm_query`（无后端） | `ok:false`，`backend unreachable: Connection refused` |
| `vlm_query`（stub 后端） | `ok:true`，`latency_ms 7`，携带 `advisory_only:true` / `clearance_proof:false` / `simulated:true` |
| `vlm_query`（5090 真实 Qwen3.5-4B，端到端） | `ok:true`，**3.8 s** 往返（GPU 上 3.81 s），bbox `[0.52,0.44,0.78,0.96]` / bearing right / conf 0.99，仍带 `advisory_only:true` |
| 运动技能（`motion_enabled=false`） | 拒绝：`motion disabled in catalog.json` |
| 运动技能（别人持租约） | 拒绝：`lease held by 'codex-board-online'` |
| 单元测试 | **43 项全通过**（几何 4 / VLM 21 / 运动 18） |

## 5.2 目录与合并

```
catalog.json               单一真源（bridge 读它）
catalog_fragments/*.json   各工作包的技能声明
merge_catalog.py           合并（幂等；冲突不覆盖，退出码非 0）
backend/model_server.py    本地视觉后端（默认 stub，VLM_PYTHON/VLM_MODEL 时走真实模型）
backend/runner_real.py     真实模型插件（Qwen3.5-4B on RTX 5090）
geometry.json              相机内参与标记边长（含来源说明，不冒充计量结果）
```

加技能：`skills_xxx.py` 导出 `READ_ONLY`/`READ_ONLY_SKILLS` 与 `MOTION`/`MOTION_SKILLS` →
`catalog_fragments/xxx.json` 声明 schema → `python merge_catalog.py` → 重启 bridge。

## 5.3 为什么 VLM 不能进运动门控

`vlm_query` 的返回值里硬编码 `advisory_only: true` 与 `clearance_proof: false`，
且 bridge 的运动预检只看 E-STOP / fault / 租约，**不读任何模型输出**。
这不是疏忽而是设计：四视图实测里两个小 VLM 都在「2 人紧贴机械臂」的画面中报过「附近无人」。

真实 4B 的补充证据（`backend/README-5090.md`）：同一 prompt 下 bbox 有时回 0–1000、有时回 0–1，
解析层只能按数值大小现猜；斜视时框会系统性偏小；`confidence` 有目标时 0.9–1.0、无目标时 0.0，
是二值而非校准概率；人检测只测到"无人"场景，**召回没有证据**。

## 6. 扩展点

- **加技能**：在 `skills.py` 写函数 + `catalog.json` 加 schema；只读函数放 `READ_ONLY`，运动函数放 `MOTION`（自动获得租约/预检）。
- **接本地小模型**：新增如 `vlm_query` 只读技能，在本目录放独立 venv（机器人 4060 8 GB，Qwen3.5-2B 级别可跑），
  输出必须是结构化 JSON 且**不得输出米制**，与 `read_markers` 同一约定。
- **接世界模型**：只做 `advisory` 类只读技能（返回建议与置信度），不允许直接产生运动。
- **规划器**：任何能发 HTTP 的模型都行。Kimi Code 通过 SSH 执行 `curl` 调 bridge；
  若规划器在别的机器，用 `ssh -L 8790:127.0.0.1:8790` 转发即可，bridge 不对外监听。

## 7. 与 Codex 版的差异

| 维度 | Codex 版 | 本版 |
|---|---|---|
| 技能参数 | 固定空对象，能力靠技能名 | 类型化 schema（枚举/范围/必填） |
| 执行入口 | 模型直接触发 worker | propose → commit 两段 |
| 并发保护 | 文件锁 | 文件锁 + 租约 generation 校验 |
| 规划器 | 校内网关 `gpt-6.1-sol` | 任意（当前为 Kimi Code） |
| 记录 | step 目录 + receipt | runs + receipt + audit.jsonl |
| 底盘 | 有 `dock_right_edge` 等技能 | 暂不开放（需单独授权） |
