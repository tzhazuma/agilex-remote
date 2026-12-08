# 两个开源系统调研 + kimi_harness 可落地借鉴清单

**结论先行**：两个项目都真实存在、都活跃，但都与 PPT 描述有偏差——RoboAgentLab 的 Piper 后端**只暴露“位移增量+偏航”四个动作动词，没有关节控制**（因此不能直接承接我们的 `point_target` 关节角）；Fast-RUA **完全没有人体跟踪与语音**（PPT 那句“语音准备期间本地仍跟踪骨架”是推论而非它的功能）。真正值得借鉴的是它们外层的**状态步录制**、**单次票据式人工确认**、**动作队列式并行调度**和**命令级溯源**，合计约 **42 小时**可落地第一批。

---

## 1. 名称核实与活跃度（含 URL 证据）

| 项 | RoboAgentLab | Fast-RUA |
|---|---|---|
| 官方仓库 | https://github.com/RoboAgentLab/RoboAgentLab | https://github.com/fast-rua/making-rua-fast |
| 论文 | https://arxiv.org/abs/2611.39431 （v1 2026-11-29） | 无 arXiv，是**工程/博客配套代码**（“Getting Robot-Use Agents to Run in Real Time”，仓库 README 引用该文标题，但我未找到其可引用的独立博文 URL） |
| 项目页 | https://roboagentlab.github.io/ ；文档 https://roboagentlab.github.io/docs/ | 无，文档在仓库 `docs/` |
| 许可 | Apache-2.0（README 标 MIT 的是上游 pi） | Apache-2.0 |
| 创建 / 最近推送 | 2026-10-20 / **2026-12-07**（今天） | 2026-11-17 / 2026-12-04 |
| 星标 / fork | 13 / 1 | 28 / 1 |
| 语言 | TypeScript（fork 自 `earendil-works/pi`，MIT，126k star） | Python |
| 形态 | agent harness 扩展包 `packages/embodied`，按机器人注册工具与观测 | 单机单 cell 的 robotd + robot API + 模拟器 + agent 运行器 |

**三条对 PPT 的更正，必须先说清：**

1. **“RoboAgentLab 同样基于 Pi”——这个“Pi”是 `pi.dev` 那个 agent harness（`earendil-works/pi`），不是树莓派。** 仓库结构就是 `packages/embodied`（Robotics extensions for the pi agent harness），paper 摘要也写 “coding agents write and refine code for robots”。我们用的是 Kimi Code，**不是同一个底座**，所以只能抄“契约与机制”，不能抄“集成方式”。顺带提醒：PPT 第 8 页“沿用机载 Pi + Python 技能”里的 “Pi” 极易和这个 pi 混淆，建议在文档里改成“机载算力 + Python 技能”。
2. **“作者文档列出单/双 PiPER 实机后端”——属实。** 证据：`packages/embodied/src/robots/piper/index.ts` 头部注释 “One physical AgileX Piper arm, or both arms of the Cobot Magic rig”，`dual.ts` 是双臂入口；SYSTEM.md/SYSTEM_DUAL.md 明确写 “two physical AgileX Piper arms (left and right, 6-DoF, parallel grippers)”，“front, left wrist and right wrist images”（**Orbbec 相机**，env server 注释：“ROS topics to the AgileX arm node and the Orbbec cameras”）。我们的硬件（双 Piper + Orbbec 腕相机）和它**几乎同构**，这是它最大的参考价值。
3. **Fast-RUA 是双臂 YAM + MuJoCo + 运行面板，属实**；但**没有人体骨架跟踪、没有语音**。它的感知是 SAM3 掩膜 / Molmo 指认 / UniDepth 补深度，全部面向**物体**。PPT 那句“语音在准备时，本地仍持续跟踪人体骨架”是**我们自己的设计推论**，不应写成 Fast-RUA 的功能（写进对外材料会被抓错）。

**成熟度提醒（两条都适用）**：两个仓库分别只有 7 周 / 3 周历史，星标 13 / 28，无 release、无 Docker 镜像（RoboAgentLab 文档明说 “prebuilt images are not part of the v1.0 release”），Fast-RUA README 明说 “meant to be read, run and changed, not installed as a library”。**只能作为设计参照，不能作为依赖引入。**

---

## 2. RoboAgentLab 深度分析

### 2.1 架构：planner × surface 两轴

文档 https://roboagentlab.github.io/docs/modes.html 给出二维网格：观测 **O1 原始图像 / O2 感知工具 / O3 特权真值** × 执行 **A1 action units / A2 原生工具 / A3 写 Python**。关键工程承诺：

> “Every planner drives every surface; the mechanism is the same tool call in every cell, so a session, its `robot_result` row and the eval scripts never notice which planner ran.”

即**换 planner 不改录制格式**。这正是我们缺的：我们的 `runs/<run_id>/receipt.json` 只记录 skill/args，没记录“当时给模型看的观测是什么”。

### 2.2 技能/工具调用接口（Piper 单臂/双臂实测形态）

从 `src/robots/piper/index.ts` 与 SYSTEM_DUAL.md 提取的**完整动词表**：

| 工具 | 参数 | 语义 |
|---|---|---|
| `view_env_state` | `{step?: int}` | 取回第 N 步（或最新）的状态步，**带图** |
| `move_delta` | `{arm?, delta_xyz:[3]}` | 每次 ≤ `max_move`（默认 0.05 m） |
| `rotate_yaw` | `{arm?, yaw}` | 每次 ≤ `max_yaw`（默认 0.2 rad） |
| `open_gripper` / `close_gripper` | `{arm?}` | — |
| `halt_arm` | `{arm, reason?}` | **只双臂有**；停用该臂直到 episode 结束 |
| `finish` | `{status, summary}` | 触发 operator verdict 再结束 |
| 可选 | `point`(Molmo) / `detect`(SAM3 masks, id `d3`, 带 `centroid_pixel`+`depth_m`) / `enhance_depth`(UniDepth) / `xpolicy_act` | 感知与策略 |

**对我们最关键的一条硬事实**（`dual.ts`/`index.ts` 注释原文）：

> “No joint actions: the env server has no joint-position command.” —— 它的运动只有 `delta_xyz` + `yaw`（Piper step 没有 roll/pitch，XPolicy 的旋转会被丢弃）。

所以 **RoboAgentLab 的工具层装不下我们的 `point_target`（输出 J1–J6 关节角 + 指向误差 + 净空）和 `shadow_plan`（四段关节轨迹）**。它能给的是三层外壳，不是动词表。

另外两个可抄的**服务端语义**（`index.ts` 的 `proprio`/`notes`）：

- 服务端**钳位**而不是报错：`clamped or shortened move is reported in notes`；我们现在的 `move_joint` 是“越界报错而非夹紧”（README §2.6 第 4 条），这是**有意的更安全选择，不应改成钳位**，但“把钳位/缩短写进 notes 随回执返回”值得抄。
- **发散守卫**：`a note starting with divergence or gripper ... did not move → halts that arm`。我们有 `lag_warning`（读回滞后 >2°），可以升级为“连续 N 次滞后 → 自动 halt 该臂并标记 `requires_operator_reset`”。

### 2.3 日志与回放格式

**(a) 状态步（state step）——最值得抄的一个数据结构**

```text
artifacts/piper_<task>_<stamp>/
  states.jsonl                       # 每行一条 step
  step_0000/front.png  wrist_left.png  wrist_right.png
  step_0001/...
```

`states.jsonl` 单行（由 `record()` 生成，字段就这 6 个）：

```json
{"step_idx": 14,
 "state": {"eef_pos":[...], "eef_euler_xyz":[...], "gripper_width_m":0.041, "z_floor_m":0.02,
           "heading_yaw_rad":0.31, "gripper_closed":false, "arm":"left", "halted":null},
 "images": {"front":".../step_0014/front.png","wrist_left":".../wrist_left.png","wrist_right":".../wrist_right.png"},
 "command": {"action":"move_delta","arm":"left","delta_xyz":[0,0,-0.02]},
 "result":  {"ok":true,"notes":["z clamped to floor"]},
 "elapsed_s": 1.83}
```

要点：**先落盘再返回**（`record()` 里 `writeFileSync` 后才 `steps.push`），且**返回给模型的工具结果就是这一行 + 图片**。这解决了“模型看到的和我事后复盘的不是同一份”的问题。

**(b) episode 级结果行**：`robot_result` 一行，明确要求“把环境成功信号与 agent 自述分开”（https://roboagentlab.github.io/docs/evaluation.html）。真机无环境信号 → `success` 只能来自 operator verdict。

**(c) 数据导出**：`--collect-flywheel-data=true` → `~/.pi/embodied/datacollection` → `flywheel-export` 出 **LeRobot v3**（`observation.images.<camera>` / `observation.state` / `action` / `action_source`）。

**(d) 重放**：`--model flash/replay` 无模型重放录下的 plan（`<name>_units.json` / `_plan.json` / `_recipe.jsonl` / `_program.py`），重放时**重新做 grounding**（re-anchor），不重放旧图。

### 2.4 人工确认（三层，粒度很值得学）

| 层 | 机制 | 证据 |
|---|---|---|
| **启动断言** | 真机必须 `--operator` 且 `ctx.hasUI`，否则直接抛错：“piper drives a real robot: run pi interactively … an operator judges every episode”；启动前弹确认：“Clear the workspace and keep both emergency stops in reach.” | `startRobot()` |
| **会话级授权** | MCP 通道默认**拒绝一切 motion 与 reset**，除非 `PI_EMBODIED_MOTION_CONFIRMED=1`（其它值包括 `0` 一律不放行） | 仓库 README |
| **单次票据** | 工具名写进 `--confirm-file`（`~/.pi/agent/confirm-<robot>`），**下一次调用消费掉**；文件必须位于“只有 operator 可写、模型不可写、无软链、group/other 不可写（umask 077）”的目录；若票据来自 Codex `danger-full-access`/`--approve-for-me`，则整会话票据作废直到重启 | 仓库 README |
| **执行后判定** | `request_operator_verdict` → `finish`；判定**成功**后 `SUCCESS_REFUSAL` 会拒绝后续一切运动（“motion refused: the operator judged this attempt a success”） | `SYSTEM(_DUAL).md` + `successJudged()` |
| **reset 也要确认** | 若某夹爪正握着东西，`resetArm()` 先 `ui.confirm("Open a gripper that holds an object?")` | `resetArm()` |

这套东西的**精神**是：*授权是“一次性、可归属、不可被模型伪造的文件”*，而不是环境变量或布尔开关。

---

## 3. Fast-RUA 深度分析

### 3.1 三个进程与 API 面

`robotd`（250 Hz 控制环，4 ms tick，软件里带安全限）/ `camerad` / `robot`（agent 侧 `import robot`）。API 见 `docs/MANUAL.md`：

```python
r = robot.connect()
r.state()                       # q, ee[T,v,force,contact,deflection], grippers[width,stalled,empty]
r.cameras(["top"])["top"]       # .rgb .depth .K .T .t .points(mask)
r.move(pose, ee="left", duration=, line=, free="yaw", until=, then=, on=, after=, dry_run=True)
r.move_at({"z":-0.02}, until=when.force("left","-z")>3)
r.reachable([T1,T2], after=...)  # 批量预检，返回 ok/why/margin
r.gripper("left", w-0.003, speed=, force=)
r.finish("...")
```

**条件与结果都定义得很硬**：`Result(status, reason, t, duration, at)`，status ∈ `done|stopped|replaced|timeout`；异常分 `Aborted / InvalidCommand / Fault / Busy / NotSupported`。**“条件触发是正常路径，读 reason”** ——这条对我们 `until` 类技能的语义设计很有用。

### 3.2 调度架构：pipelining（本报告第二重要的一节）

`python -m robot.kernel` 是常驻 Python 内核；agent 每次调用只是往同一个内核发代码，**变量、函数、连接跨调用保留**。核心原语：

| 原语 | 语义（`docs/MANUAL.md` + `AGENT_PLAYBOOK.md` §6） |
|---|---|
| `kernel.start(fn)` | 立即返回 `Action`，后台跑 |
| `kernel.queue(fn, ends={arm: pose})` | 当前动作结束时**紧接着**启动；最多 **3 个**等待 |
| `kernel.queue([f,g])` | 一次排多个 |
| `kernel.queue(fn, replace_from=15)` | **原子替换** #15 及其之后（#15 已启动则不动并抛错） |
| `kernel.flush()` / `a.stop()` | 清队 / 停单条 |
| `kernel.planned_end()` | 返回“运行中动作到目前为止已发出的最后一条 move 的终点”，`{arm: pose or q}` |
| `kernel.after_motion(fn)` / `after_call(fn)` | 每次动过臂的调用结束时跑 hook，`fn(r, frames)`，**共享一次取图** |
| 推送报告 | `ROBOT_KERNEL_EVENTS` 目录存在时，action 结束**主动推**一条消息（含 `[state]`、相机网格图、hook 输出），"into your running turn or as a new turn" | 

失败语义（很关键，别抄错）：**一个 action 以 error/stop 结束 → 队列全部丢弃（`[queue] dropped`），双臂保持**；`fn` 顶部 `raise` 等价于丢弃。这也是为什么 playbook 要求“错误后一口气把修复+后续重新排”。

时间学证据（playbook §1，cups-01/towel-13 实测）：**“一步 = 一次工具调用 + 一次模型往返，臂在两步之间按墙钟运行”**；cups-01 全程 122 s 而“the arms were moving through most of the episode”。这直接说明：我们的云端规划往返（Kimi Code 大约秒级到数十秒）**必然**需要队列深度 2–3，否则语音/指示会一顿一停。

### 3.3 录制格式：三层分离

`docs/RUNS.md` 给出两套布局。

**Agent episode（`$ROBOT_HOME/agent-runs/<tag>/`）**

```text
TIMELINE.md / timeline.jsonl    # 人可读 + 机器可读的单一时间线：prompt、operator 消息、agent 消息、
                                # 每条命令（时长/退出码）、每个 program 及其结束方式、每条机器人命令与结果/拒绝
meta.json                       # schema "robotapi.agent-run.v1"：模型、argv、沙箱 argv、limits、arms_start/end、
                                # before.json / verdict.json / profile.json 的索引
before.json / verdict.json      # 任务前测量 / 停放后测量 + 任务自带检查（"a first read, not the verdict"）
profile.json                    # 时间去哪了：model / tools / motion / **被运动掩盖的模型时间**
workspace/ + workspace.git      # agent 工作目录及其 git 历史（起止两份）
codex/events.jsonl + egress.jsonl + sessions/**/rollout-*.jsonl   # agent 自己的完整记录（含模型看过的每张图）
steer/inbox.jsonl               # operator 发来的插话
cameras/ + witness/ + video-4x.mp4
```

**robotd 录制（`--record DIR`）** —— 这里有一个**非常值得抄的设计**：

```text
requests.jsonl   # 一行一请求：{n, wall, dur_s, client, t0, t1, req, rep}
                 # req.op: hello|state|command|wait|status|cancel|step|stop|zero_force|recover|signal|cameras|finish
                 # req.src: [[file, line, function, code_sha], ...]  ← 最内层在前
code/<sha>.txt   # 每个 policy 文件在它运行时的源码
frames/<n>-<camera>.png + _depth.png   # 第 n 条请求时模型真的拿到的图
ticks/NNNNN.npz  # 每 4 ms：t,q,dq,q_ref,q_cmd,tau,wrench_<arm>,obj/<name>,cloth/<name>
```

`req.src` 让**每一条机器人命令都能追到产生它的那一行代码**（含 sha）。我们完全没有这一层。

### 3.4 人工确认与停控

- 三档停止：**FREEZE / SOFT / PARK**，且 **latch until RELEASE**；停止时运行中的命令以 `aborted / operator_stop` 结束，之后所有命令抛 `Fault` 直到释放。
- **安全边界写得很诚实**：`robotd` 的限制“None of them sees people”；`r.finish()` 不返回成功信号，“check with your own eyes”；RPC **无鉴权**（“Anyone who can reach its port can move the arms”）；`RELEASE` 与 `PARK` 与 agent 共用同一 socket，且“A latched stop does not hold against a program that sends RELEASE. The power switch does.”
- operator 与 agent 的分工：operator 用 dashboard（3D 视图、相机、停控），agent 用 monitor（消息/代码/程序 + “a box to steer it” → `steer/inbox.jsonl`）。

---

## 4. 可落地借鉴清单（按优先级）

工时按“已有 kimi-harness 代码、熟悉 bridge 的人”估计；风险分 **低/中/高**，只标对我们任务实际成立的。

### P0 —— 调度与溯源（约 26 h，零机器人运动风险）

#### 借鉴 1：动作队列（Fast-RUA `kernel.queue`）——**最高价值**
**借鉴**：单队列、最深 3、原子替换、错误即清队、结束时**推送**报告（不轮询）、`planned_end()` 供下一次预检。
**为什么对我们特别重要**：我们的 “语音播报 + 腕相机持续姿态跟踪” 与 “机械臂指示动作” 必须并行；云端往返期间臂不能空转。

**改造点**（`AgileX-实验记录/kimi-harness/bridge.py`，新增 `/enqueue` `/actions` `/cancel`）：

```jsonc
POST /enqueue
{"episode_id":"ep_20261207_01",
 "replace_from": null,                 // null=追加；数字=原子替换该 action_id 及其后
 "actions":[
   {"skill":"point_at","args":{"joint":"left_knee","arm":"left","after":"planned_end"},
    "ends":{"left":{"q_deg":[...]}},
    "on_error":"drop_rest"}             // 默认 drop_rest（与 Fast-RUA 一致）
 ]}
→ {"ok":true,"episode_id":"ep_...","queue_depth":1,
   "queued":[{"action_id":"a_7f3a","index":3,"skill":"point_at","args_hash":"9c1e...","state":"queued"}]}

GET /actions?since=12
→ {"ok":true,
   "running":{"action_id":"a_7f2b","index":2,"skill":"say_hint","elapsed_s":3.1,"phase":"motion","command":3},
   "queued":[{"action_id":"a_7f3a","index":3,"skill":"point_at"}],
   "reports":[...]}                    // 也可 SSE: GET /events

// 推送体（每次 action 结束时产生并追加到 runs/<run>/actions.jsonl）
{"type":"action_report","action_id":"a_7f2b","index":2,"skill":"say_hint",
 "status":"done","t":1765200000.2,"duration_s":6.2,
 "state_after":{"arms":{...},"chassis":{...}},
 "steps":[{"step_idx":14,"dir":"runs/20261207T101500-ab12cd/step_0014",
           "images":{"cam0":"cam0.png","cam2":"cam2.png"}}],
 "hooks":{"posture_eval":{"actionable":2,"metrics":[...]}}}
```

实现约束（必须写死，否则会打架）：
- **入队即校验 `args`（schema），启动前**再跑一次 `preflight()` + **lease generation** 校验；generation 变了 → 该 action `stale`，不执行、不静默重排。
- **同一时刻只允许一个持租约的 action**（我们 lease 是单写者）。语音类 `say_hint` 必须是 `READ_ONLY`（不取租约）且**可与运动 action 并行**——这是与 Fast-RUA 不同的地方，他们不区分；我们必须显式分层：`motion_slot`（容量 1）与 `aux_slot`（容量 N）。
- 运动命令**抢占**语义照抄：新 motion action 启动时，先 `stop` 正在跑的运动 action（Fast-RUA 原文：“a call that sends the arms a command stops the running action first”），并清空其后续。
- `on_error` 默认 `drop_rest`（与 Fast-RUA 一致）；错误报告必须带 `reason`（复用我们已有的 `lag_warning` / `odometry unavailable` 文本）。
- 队列深度上限 3；`enqueue` 返回 `queue_depth` 便于规划器自控。

**工时**：14 h（状态机 6 + `/actions` 与报告 3 + lease/文案与单测 5）。**风险**：**中**。租约 generation 与队列语义天然冲突（提案时冻结状态 vs 排队时状态推进）——**必须接受“入队只是排队，真正执行前重新预检，预检不过就 stale 而不是自动修正”**，否则会退化成“绕过安全门”。这一步做错，等于把 propose/commit 的保证拆掉。

#### 借鉴 2：`planned_end()` + 预检的 `after=` 参数
**借鉴**：下一步的 IK / 可达性**从“队列将留下的位姿”求解**，而不是从当前位姿。
**改造点**：`skills_person.py` 的 `point_target` 增加 `after` 参数（枚举 `"now" | "planned_end" | {"left": {"q_deg":[...]}}`）；`shadow_plan` 回执新增 `ends`：

```jsonc
{"ok":true,"trajectory_id":"sp_31","segments":["guard","point","hold","return"],
 "ends":{"right":{"q_deg":[...]},"chassis":{"x":0,"yaw":0}},
 "ends_source":"declared"}            // declared | inferred（推断时 confidence:"low"）
```

**工时**：7 h。**风险**：低（纯几何，零风险）。

#### 借鉴 3：命令级溯源（Fast-RUA `req.src`）
**借鉴**：每条命令带“哪段代码/哪次调用产生”。
**改造点**：`bridge.execute()` 的 receipt 增 `origin`；`audit.jsonl` 同步：

```jsonc
"origin":{"planner":"kimi-code","prompt_hash":"sha256:...","turn":7,
          "skill_call_index":3,"caller":"s3_ar/rehearse.py:218","client_ip":"127.0.0.1"}
```

**工时**：5 h（`skills.run_skill` 里抓 `inspect.stack()` 一层即可；planner 侧 prompt hash 由调用方传 `X-Origin` 头）。**风险**：低。

### P1 —— 录制与人工确认（约 16 h）

#### 借鉴 4：状态步录制 + 回执带图（RoboAgentLab `record()`）
**改造点**：`bridge.execute()` 成功/失败后统一 `capture_step()`：

```text
runs/<run_id>/
  receipt.json            # 现有
  states.jsonl            # 每行一条（见 §2.3 的 6 字段，加 origin）
  step_0014/cam0.png cam2.png state.json
  audit.jsonl（全局）
```

回执新增：

```jsonc
"steps":[{"step_idx":14,"dir":".../step_0014",
          "images":{"cam0":"step_0014/cam0.png","cam2":"step_0014/cam2.png"}}],
"images_returned":false        // 默认不把图塞回规划上下文
```

**关键纪律（沿用我们 README §3 的“不给图像”约定）**：图**只落盘**，不进 `/state`；规划器需要时用 `GET /runs/<id>/step/14?cam=cam2` 显式拉。理由是实测带宽 8.3 MB/s、Z16 单帧 600 KB、15 fps 即 72 Mbps（框架 §6.3）。
**工时**：5 h。**风险**：低（磁盘增长要加保留策略：保留最近 20 个 run 的图）。

#### 借鉴 5：单次票据 + operator verdict（RoboAgentLab 三层确认）
**改造点**：为**唯一待授权的运动技能 `point_at`** 加第三人通道：

```jsonc
// operator 侧（人执行）：python tools/ticket.py issue --skill point_at --ttl 300
{"ticket":"T-20261207-0003","skill":"point_at","issued_by":"tzh",
 "issued_at":1765200000,"expires_at":1765200300,"consumed_at":null}

POST /propose {"skill":"point_at","args":{...}}
→ {"ok":true,"proposal_id":"p_ab12","awaiting_operator":true,
   "requires":"ticket","ticket_hint":"point_at 将指向人体左膝；确认净空 ≥0.15 m 后再签发票据"}

POST /commit {"proposal_id":"p_ab12","ticket":"T-20261207-0003"}
→ 409 {"ok":false,"error":"ticket skill mismatch (point_at != set_gripper)"}
→ 409 {"ok":false,"error":"ticket already consumed"}   // 一次性
```

落点：`bridge.py:300` 的 `/commit` 分支 + 新 `tools/ticket.py` + `catalog.json` 里 `point_at` 加 `"ticket_required": true`。
**明确不抄的部分**：RoboAgentLab 的票据**文件系统权限模型**（只在 operator 可写目录、umask 077、无软链）在 Windows 上不可照搬；我们先把票据目录放 `C:\Users\tzh03\.kimi-harness\tickets\`（仅当前用户 ACL），并在文档里注明“这是流程约束，不是安全边界，真正的边界是物理急停”。
**工时**：8 h。**风险**：中（票据目录权限 + 并发消费竞态；必须用 `O_EXCL` 或文件锁原子取用）。

#### 借鉴 6：operator 必须在场（启动断言）
**改造点**：`catalog.json` 增 `operator_required`；`/health` 返回 `operator_heartbeat_age_s`；motion 技能在 `operator_heartbeat_age_s > 30` 时拒绝（`409 operator absent`）；`tools/operator.py` 提供心跳 CLI。**必须留 `HARNESS_TEST_MODE=1` 关掉**，否则 43 项单测全挂。
**工时**：3 h。**风险**：低-中。

### P2 —— 回放与数据（约 25 h，价值滞后）

#### 借鉴 7：Flash 式重放（RoboAgentLab）
把 `shadow_plan` 的 JSONL 升级成可重放 `plan.json`（含 `state_anchor`、`args`、`expect.guard`），加 `harness replay runs/<id> --shadow`：影子模式重跑并**diff 期望与实际 guard**。
**工时**：10 h。**风险**：低。

#### 借鉴 8：LeRobot v3 旁路导出
`export_lerobot.py`：`observation.images.cam{0,2}` / `observation.state`(q, gripper, chassis) / `action`(J1–J6 目标 + 标签 `action_source:"kimi_harness.point_at"`)。**只读、离线**。
**工时**：7 h。**风险**：低（但要先解决“我们的 action 是关节目标、不是 Fast-RUA 的 delta”——导出时明确写 `action_space:"joint_position_deg"`）。

#### 借鉴 9：SOFT / PARK 档位
现只有 E-STOP；补 `soft_stop`（减速停，不释放租约）与 `park`（回 begin pose，走 shadow_plan 的 `return` 段）。**必须在 UI 文案里写明“不替代物理急停”**（Fast-RUA 自己就承认 “A latched stop does not hold against a program that sends RELEASE. The power switch does.”）。
**工时**：6 h。**风险**：中（`park` 是运动，需租约 + 轨迹 + 障碍检查）。

#### 借鉴 10：断言即暂停（Fast-RUA program runner）
`rehearse` 里“某步 `assert` 失败 → 暂停并保存 `pause-N/`（全相机 rgb+depth+state+消息）”的语义，配 `retry/skip/goto`。
**工时**：8 h。**风险**：低。

**合计**：P0 26 h + P1 16 h ≈ **42 h ≈ 1.5 人周**；全量 ≈ 80 h。

---

## 5. 不建议借鉴 / 明确不做

| 项 | 原因 |
|---|---|
| RoboAgentLab 的**工具动词表**（`move_delta`/`rotate_yaw`） | 它没有关节命令（原文明说）；我们的指向必须下发 J1–J6。硬套会把 `point_target` 降级成“增量挪”，丢掉 0.27° 的指向精度 |
| RoboAgentLab 的**服务端钳位** | 与我们 README §2.6 第 4 条相反。钳位可能把越界目标打到另一只臂上；**保留“越界报错”**，只抄“把钳位写进 notes”的汇报方式 |
| 直接引入 `pi` / `packages/embodied` | 底座不同（我们 Kimi Code），且 7 周新仓库、无 release；集成成本远大于抄机制 |
| 直接跑 Fast-RUA | Linux-only（bwrap、uv、unix socket）、需 OpenAI/Codex 账号、`robotd` RPC 无鉴权、显式“不是库”。只抄语义 |
| RoboAgentLab 的**票据文件权限方案** | Windows ACL 模型不同，照搬会得到虚假的安全感 |
| Fast-RUA 的“失败即清空队列”**原样**用于真人场景 | 我们还需要“失败后自动进入观察/道歉/重试”的安全剧本；清空队列后必须**强制**进入 `recover` 子状态，而不是把控制权直接还给云端 planner |

## 6. 一周内可验收的两步

1. **第 1 步（3 天）**：`/enqueue` + `/actions` + 推送报告 + `planned_end`。验收：用 `rehearse` 造一条 “语音 → 指左膝 → 语音 → 指右肩” 的队列，**在机器人不动的前提下**证明（a）第二条 action 的报告在第一条例行结束后 ≤200 ms 出现；（b）`point_at` 的 `after="planned_end"` 与 `after="now"` 在臂位姿不同时给出不同的 IK 结果；（c）错误注入后队列被清空且 `reason` 可读。
2. **第 2 步（2 天）**：状态步录制 + 票据式确认。验收：`point_at` 在无票据时 `commit` 返回 409 且 `audit.jsonl` 有 `commit_refused`；有票据时一次性消费，第二次 409；每个 run 目录下 `states.jsonl` 行数与 receipt 的 `steps` 长度一致，且每行都能用 `step_idx` 找到对应 PNG。

---

## 7. 未核实与风险汇总

- **未核实**：RoboAgentLab 的 Piper 后端是否有公开的**真机运行视频/复现记录**。仓库与 SYSTEM.md 只证明**适配存在**，PPT 说“双 PiPER 适配仍待在本项目 TRACER 上验证”——这个保留意见是对的，我也没有找到第三方复现。
- **未核实**：Fast-RUA 那篇博文的规范 URL（仓库只引用标题 “Getting Robot-Use Agents to Run in Real Time”，未给链接）；引用时建议只引仓库。
- **风险**：两仓库均在高速变动期（RoboAgentLab 今天还在 push），`index.ts` 的字段名随时可能改；本报告引用的字段以 **2026-12-07 的 main 分支**为准，落地前应再 diff 一次。
- **风险**：把 `say_hint` 设为 `READ_ONLY` 并允许与运动并行，是我们相对 Fast-RUA 的**新增设计**（他们不区分语音），没有现成实现可对照，需要在 `aux_slot` 上单独写并发测试。
- **已改动的文件**：无。本次只做调研与阅读（读了 `research-1207-pptx-text.txt`、`框架v2-人体健身教练指示任务.md`、`kimi-harness/README.md`、`kimi-harness/bridge.py`），未创建、修改或删除任何文件，也未在项目里留下临时产物。