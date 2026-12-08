核查已完成。四份材料中，三项确认为真实且可获取，一项（A-FAR）在 arXiv、GitHub 和 Semantic Scholar 上均查不到。以下是完整报告。

---

# 机器人感知与导航调研报告（AgileX 双臂 + 真人健身教练任务）

**核查日期**：2026-12 ｜ **证据标签**：`[已核实]` 打开原始页面确认 ｜ `[未核实]` 检索不到或无法访问 ｜ `[推断]` 由已核实事实外推

---

## 0. 结论速览

| 同学 PPT 的说法 | 核查结果 | 链接 | 开源 / 权重 | 对我们可用性 |
|---|---|---|---|---|
| **ReferTrack** 提供找人参考 | ✅ **真实**，2026-07 arXiv，腾讯 Robotics X + 南科大 | [arXiv 2607.20061](https://arxiv.org/abs/2607.20061) / [代码](https://github.com/MedlarTea/referTrack) / [项目页](https://medlartea.github.io/referTrack/) | 代码 **Apache-2.0** 全量；权重 `hjyeee/ReferTrack-Qwen3-4B`（约 7.6 GB，HF）| **接口与思路可借鉴；模型本身不建议直接上机**（4B VLA + 需 ≥16 GB 显存） |
| **A-FAR** 提醒「失去视野」与「到位」分别记录 | ❌ **查不到这个系统** | — | — | 这条**原则成立**，但**没有可引用的论文**，需向同学索要一手链接 |
| **PepperPose** 主动改视角选位 | ✅ **真实**，CHI '24（ACM） | [ACM 全文](https://dl.acm.org/doi/fullHtml/10.1145/3613904.3642231) / [代码仓](https://github.com/Mvrjustid/pepperpose) | **代码 embargo 至 2026-12**，需签 EULA 并邮件申请；仅限非商业学术 | **论文结论可直接用（量化先验表极有价值）；代码拿不到，也不需要** |
| **LingBot-Navi** 后续大场地 / 转角 / 未知位置搜索，作者已公开代码权重 | ✅ **真实**，蚂蚁灵波（Robbyant），2026-11-26 首发 | [代码](https://github.com/Robbyant/lingbot-navi) / [项目页](https://technology.robbyant.com/lingbot-navi) / 权重 HF `robbyant/lingbot-navi` + [ModelScope](https://www.modelscope.cn/models/Robbyant/lingbot-navi) | 代码 Apache-2.0；**数据集 511 个真实重建场景**（含 36 测试场景）| **短中期不可上机**：需 NVIDIA GPU + CUDA 12.8 + LingBot-Map + 3DGS 渲染，我们 4060 的 CUDA 还是坏的 |

> 一句话：**PPT 的 3/4 站得住，1/4（A-FAR）站不住。Nav2 那条路判断正确，但真正的瓶颈不是 Nav2，是「定位 + yaw 反馈」。**

---

## 1. 四项逐一核实

### 1.1 ReferTrack —— 真实，且是「refers-then-tracks」范式，不是普通的跟踪器

`[已核实]`

- 论文：**ReferTrack: Referring Then Tracking for Embodied Visual Tracking**，Hanjing Ye, Tianle Zeng, Jiazhao Zhang, Shaoan Wang, Zibo Zhang, Weisi Situ, Yuchen Zhou, Yonggen Ling, Hong Zhang（南科大 RCV + 腾讯 Robotics X + 北大 + 福田实验室）。arXiv **2607.20061**，2026-07-22。
- 代码 **已全量发布**（2026-09-30 补全训练代码 + 数据引擎），许可证 **Apache-2.0**（HM3D/MP3D/SYNTH-PEDES 沿原许可，SYNTH-PEDES **仅限非商业研究**）。
- 权重：`hjyeee/ReferTrack-Qwen3-4B`，约 **7.6 GB**，`scripts/eval/download_ckpt.sh` 拉取（可用 `HF_ENDPOINT=https://hf-mirror.com`——我们机器人正好只通镜像，这条路通）。
- 性能：EVT-Bench 单视角 **SR 89.4 / 73.3 / 74.1 %**（STT / DT / AT），声称追平甚至超过多相机基线；**已在四足与类人平台上做真机 sim2real**。

**三个对我们真正有价值的机制**（比模型本身值钱）：

1. **Catalog-based referring**：先用在线检测器（YOLO11）把当前视野里的行人整理成**带索引的候选目录**，让 LLM 从中选一个 ID 或输出 `NO_EXIST`。
   → 直接对应我们现在 `max(people, key=score)` 的**隐患**：分最高的人不一定是「那个学员」。
2. **TVBI（Temporal-Viewpoint-Bbox Indicator）**：把**上一帧选中的 bbox** 作为 token 注入视觉历史，保住目标的运动线索。
   → 等价于我们用一个廉价方式就能实现的「上一帧 ROI 先验 + ByteTrack ID」。
3. **`NO_EXIST` → 显式停**：模型判「人不存在」时 `FALLBACK_STOP=1` 会强制停。
   → 现在的 `rotate_search` 是「转满 12 步才停」，没有「不存在」这一语义状态。

**部署形态（关键工程事实）**：论文附录 B.2 说明它是 **remote-GPU WebSocket 服务**——单目**前视** D455，JPEG 流上行、目标槽位 + 轨迹下行。这正好是我们 §6.3 那条「只通镜像、8.3 MB/s 上行」的瓶颈上的**唯一可行形态**（传 JPEG 而非深度），但**需要 5090 打通 SSH**（`§6.4` 仍是硬门禁）。

**判断**：**不把模型接上机**，把上面 3 条机制抄进现有脚本（见 §4 的 R1/R2/R3）。若要做对照实验，条件成熟时用 5090 跑视频离线推理（`eval_refer_video.sh`，无需 Habitat），输入我们 `cam2` 的录像。

---

### 1.2 A-FAR —— 查不到，判定为**记错或拼错**

`[未核实]`

检索过程（全部无匹配）：
- arXiv 全站 `"A-FAR"` / `"AFAR"` 精确检索（61 条结果，全部是 "from afar"、埃塞俄比亚 Afar 地区、AFAR-BSFT 抑郁数据集、Cambridge-AFAR 课题组名）；
- GitHub 仓库检索 `A-FAR robot` / `AFAR navigation`（返回 Autonomous-Farm-Robot 之类，无关）；
- Semantic Scholar、中文技术媒体检索（限流/无关）。

**最可能被误记的三个真实候选**（供你和同学对齐）：

| 候选 | 真实存在？ | 为什么可能被记成 A-FAR | 与「失去视野 / 到位」的关系 |
|---|---|---|---|
| **Air-FAR**: Fast and Adaptable Routing for Aerial Navigation in Large-scale Complex Unknown Environments | ✅ [arXiv 2409.11188](https://arxiv.org/abs/2409.11188)，2024-09 | 名字最接近（Air-FAR ≈ "A-FAR"） | 是**无人机**三维可见图路由，**没有**"lost view/arrived 分记"的设计 |
| **EVT-Bench / TrackVLA** 的指标分解 SR / TR / CR | ✅ [TrackVLA](https://arxiv.org/abs/2505.17289) | "追踪失败要单独记"正是 TR（tracking rate）与 SR（success rate）分离 | 这才是"失去视野"与"到位"要**分别进指标**的真实出处 |
| **PepperPose** 的 Track-Losing Rate + Reaction Speed | ✅ CHI'24 | 同一篇里就有"丢失率"与"到位耗时"两个独立指标 | 见 §1.3 |

**结论**：`[建议]` PPT 第 4 页那句"提醒失去视野和到位要分别记录"**作为工程原则完全正确，必须做**（我在 §4 把它落成 `arrived / framed / visible` 三态事件日志）。但**不要把它写成一篇可引用的论文**——报告里出现无法回溯的引用，评审时是硬伤。建议：**向同学要原文链接**；若拿不到，改写成"借鉴 EVT-Bench 的 SR/TR 分解与 PepperPose 的 Track-Losing Rate"。

顺带发现 PPT 第 7 页还有同类的引用脆弱点（`Recova`、`AgentRoboCritic`、`ATLAS/FAB`、`PAMM/BAPL`），本次任务未核查，但**建议在定稿前逐条过一遍**，方法同上。

---

### 1.3 PepperPose —— 真实，论文的量化先验是我们最该拿的东西

`[已核实]` 论文 CHI '24（Wang, Zheng, Zhong, Yu, Liang, Wang, Gao, Lam, Shi；清华 + CUHK-SZ）。

代码状态（原文照录）："Due to our implementation of a new project, we are placing an **embargo (period: 202501-202612)** on the full release of the code... please sign the EULA and contact me via email. **Non-commercial Academic purposes only.**" → **即本月才到期，现在仍拿不到；论文已给足信息，不必等代码。**

**可直接引用的量化结论**：

| 项 | 数值 | 备注 |
|---|---|---|
| 视角—动作类别先验 | **站立 0°（正对）**；**俯身 45° / 315°**；**躺卧 90° / 270°** | 8 个视角 × 45° 网格，1.5 m，手机 1080p60，PoseFormerV2 置信度打分 |
| 最优帧占比 | 人体竖直方向占画面 **50%–80%** | 对应工作距离 **1.5–2.5 m**（180 cm 被试） |
| 帧占比 → 距离的实测映射 | 90% ≈ 1 m；20% ≈ 5 m | 这是我们「用 bbox 高度当距离传感器」的直接依据 |
| 人朝向估计 | 肩平面法向：`n = (J_head→J_R_shoulder) × (J_R_shoulder→J_L_shoulder)`，把 Z⁺ 投到地面 ⟨x,y⟩ | **不需要人的全局位姿**，单目关键点即可 |
| 人距估计 | 用**动作不变骨长**（如 head–neck）在画面中的长度反推 | 与我们 `person_3d` 的踝平面约束互补 |
| 跟踪丢失处理 | **原地旋转重捕** | 与 `rotate_search.py` 一致，可互相印证 |
| 丢失指标 | **Track Losing Rate（%）** 与 **Reaction Speed（s，≤5 s）** 分开记 | 这就是"失去视野"和"到位"分记的真实出处 |
| 相机 | 320P@10fps，FOV **54.4°×44.6°**，高 120 cm | 我们的腕相机在 1.31–1.46 m、FOV 更宽 → 1.5–1.9 m 窗口合理 |
| 决策 | 动作分类（SVM, macro-F1 0.949）+ 先验查表 → 候选视角 (γ, D) → **RRT\*** 路径 | **不需要 RL 也能复现**：几何选位 + 任意路径规划器 |
| 反应速度瓶颈 | 机器人 0.5 m/s 上限 + Wi-Fi 传图（约 300 ms/帧 TCP） | 我们的 0.15 m/s 与 0.35–0.42 s/帧 更差，必须靠"少重解算、多复用" |

---

### 1.4 LingBot-Navi —— 真实且确实开源了，但硬性门槛超出我们当前条件

`[已核实]`

- 发布：**2026-11-26 首发**（蚂蚁灵波 / Robbyant），含**推理代码 + 模型权重 + 数据集**。
- 论文：*Scene-aware Navigation with Spatial Memory*，技术报告随仓库发布（`tech_report/…pdf`）。
- 许可证：代码 **Apache-2.0**（媒体多源一致）。⚠️ **同批发布的 LingBot-Map 2.0 是 CC BY-NC 4.0（禁商用）**——两者别混用。
- 数据：**511 个真实重建场景**（475 训练 / 36 held-out），HF `robbyant/LingBot-Navi` + ModelScope 同名（**ModelScope 我们机器人可达**）。
- 指标（GOAT-Bench 子集）：目标预测设定 **68.60% SR / 38.04% SPL**；**模型自己出动作**的设定 **56.09% SR / 28.98% SPL**；自建闭环集 32.36% vs GPT-6 Astra 26.97%。

**硬性要求（安装节原文）**：Linux x86_64、Python 3.10+、**NVIDIA GPU**、**渲染需 CUDA 12.8 toolkit + C++ 编译器**；依赖 `lingbot-map`（空间记忆重建）+ **Qwen3.5-4B 视觉特征** + 3DGS `.ply` 场景。

**对我们意味着什么**：
- 本机 RTX 4060 + **驱动/用户态版本不一致（580.178 vs 580.196）** + 只能走镜像 + 8.3 MB/s → **不具备上机条件**。
- 它的能力面（object grounding / image localization / coordinate navigation / **frontier exploration** / local route execution）**恰好对得上 PPT 里"大场地、转角、未知位置搜索"**，所以作为**后续对照方向**是对的。
- 但它是**端到端策略**，输出的是自己的动作/路线；接到 TRACER 需要写平台适配层（把它的动作映射成 `/cmd_vel`），且它训练分布是我们没有的 Habitat 式场景。

**判断**：**P1 之前不碰。** 若要引入，先决条件是：① 5090 打通；② 机器人 CUDA 修好；③ 我们已经有可信里程计（否则它的空间记忆没有参照系）。第三条恰好和 Nav2 那条线共享同一个前置条件。

---

## 2. Nav2 NavigateToPose 接入 TRACER 的现实路径

### 2.1 先承认三个硬约束（这决定了方案形态，而不是反过来）

| # | 事实 | 证据 | 后果 |
|---|---|---|---|
| C1 | **CAN 已被 `agilex-remote` 服务独占** | `§6.5`：服务端 ffmpeg/SDK 占 UVC；服务本身维护 CAN 桥 | 直接跑 `tracer_ros2` 会和现有服务**抢 can0**，两个写者 → 绝对不能默认并行 |
| C2 | **转向无 yaw 反馈** | `§3.5`：`turn_angle` 是开环 | Nav2 的 `FollowPath` 靠 yaw 闭环；开环转向会让所有路径跟踪失效 |
| C3 | **odom 是 0x221 速度积分，且协方差不可信** | `§3.5` / 社区 fork 明确写 "has proper Covariances"（言下之意官方版没有） | `robot_localization` EKF 与 Nav2 控制器都依赖协方差 |
| C4 | 无雷达 | 现状文档全篇无 lidar；社区把 Tracer 跑通 Nav2 是**外挂 RPLidar + WIT IMU + cartographer** | 首轮只能做**静态地图 + 无动态避障** |
| C5 | ROS 2 已在机器人上 | OrbbecSDK_ROS2 已编译在 `/home/agilex/camera_ros/src/` | **省掉最大的一步**；但**发行版待确认**（Humble/Jazzy 决定用哪个 fork） |

### 2.2 三条候选路线

| 路线 | 做法 | 是否动 CAN | 工作量 | 风险 | 结论 |
|---|---|---|---|---|---|
| **A. HTTP↔ROS2 桥（推荐先做）** | `cmd_vel_bridge`：订阅 `/cmd_vel` → **过 SafetyGate** → `POST /api/drive` + 租约心跳 + 看门狗；`odom_publisher`：`GET /api/status` → `/odom` + `odom→base_link` TF | ❌ 不动 | **2 人日** | odom/yaw 质量不变（C2/C3 仍在）；`agilex-remote` 的 10 Hz 流式语义要保住 | ✅ 零硬件、零冲突，**Nav2 其它部分可以先跑起来** |
| B. 换用 `tracer_ros2` 直连 | 停掉服务里的驱动路径，`colcon build ugv_sdk + tracer_ros2`，Nav2 直接吃 `/odom` | ✅ 换成 ROS 写 | **3–5 人日** + 重新实现租约/安全门 | 服务里还有相机、审计、`/state`，**拆一半会牵动现有 18 个技能** | 中期目标，不是第一步 |
| C. 全栈（lidar + cartographer + Nav2） | 抄 [mkeehn211/AgileX_Tracer](https://github.com/mkeehn211/AgileX_Tracer)（`my_cartographer_launch` + `my_nav2_pkg` + `tracer_description` + `sllidar_ros2` + `wit_ros2_imu` + `Simple-2D-LiDAR-Odometry`） | ✅ | **2–3 周**（含采购+装+标定） | 硬件到货；雷达装在双 Piper 机身上要重新算碰撞体 | **场地内可长期跑时的正解**，不是首轮 |

**官方 `tracer_ros2`** 已核实存在（`agilexrobotics/tracer_ros2`，2026-07-30 仍在更新），只提供 `tracer_base`（ugv_sdk 包装）+ `tracer_msgs`，`/cmd_vel` 收发、`tracer_mini_base.launch.py` 支持 Tracer-mini。**社区 fork [indro-robotics/tracer_ros2](https://github.com/indro-robotics/tracer_ros2) 明确针对 Humble 修了协方差** —— 如果机器人是 22.04，优先用这个 fork。

### 2.3 最小可行方案（路线 A 的具体形态）

```
[L4 语义层]  Subgoal: "去 A 点看学员"
      │  (语义，不含米制)
[L3 感知]    person_3d / posture_eval  ──►  /person_pose_map (PoseStamped, map 系, 5–10 Hz)
      │                                    /goal_update   (Nav2 官方 BT 的输入口)
[Nav2]       bt_navigator(follow_point | navigate_to_pose)
      │        planner: NavFn/Smac 2D ｜ controller: RPP 或 DWB
      │        静态地图 10×10 m，costmap = static + inflation（无 obstacle 层）
      │        /cmd_vel  (20 Hz)
      ▼
[L1 SafetyGate]  ← 唯一执行入口，保持现状语义
      │  8 项预检 + 驻留圆柱 + 速度带 + watchdog（0.3 s 无指令即 0）
      ▼
[bridge]     POST /api/drive (10 Hz 降频) + /api/lease/heartbeat
      ▲
      └── GET /api/status → /odom + TF odom→base_link（协方差按实测填）
```

**TF 树**：
```
map ──(identity 或 AprilTag 校正)──► odom ──(bridge)──► base_link ──(URDF，暂缺)──► 各 link
```
> ⚠️ **整机 URDF 我们没有**（`§5.3`"整机（Tracer+双 Piper）没有官方 URDF"）。但 **Nav2 只需要 `base_link` 的 2D 位姿 + 机器人轮廓**，不需要完整 URDF —— 给 `base_link` 一个 0.8×0.6 m 的 `footprint` 多边形就够。**这是本方案能立刻推进的关键**：把"整机 URDF"这个缺口从 Nav2 路径上摘掉。

**Nav2 官方已有一个正好对口的现成件** `[已核实]`：[Dynamic Object Following 教程](https://docs.nav2.org/jazzy/tutorials/general_tutorials/navigation2_dynamic_point_following/navigation2_dynamic_point_following/) —— 行为树 = `GoalUpdater`（订阅 `/goal_update` 更新目标）+ **`TruncatePath distance="1.0"`**（把路径截短，不撞人）+ `KeepRunningUntilFailure`。**这个行为树随 `nav2_bt_navigator` 一起发布（follow point），不用自己写。**
→ 我们要做的只有两件事：**把 `/TruncatePath` 的 `distance` 设为 1.5，把 `person_3d` 的结果发到 `/goal_update`**。这一条把"接近人"的工作量从"写控制器"降到"配一个参数"。

### 2.4 定位方案对比（室内无 GPS）

| 方案 | 精度 | 成本 | 依赖 | 适用阶段 |
|---|---|---|---|---|
| **map ≡ odom（identity）** | 10 m 内漂移 **20–50 cm** `[推断]`（0x221 积分，无 yaw） | **0** | 每次任务**把机器人摆回同一个起点标记**（地上贴十字/靠墙） | ✅ **首轮就用这个**；配合"短段行驶 + 中途视觉重锚" |
| **IMU + EKF**（WIT/BNO085 外挂 USB，~¥200） | yaw 漂移 ~1–3°/min；解掉 C2 | 低 | 一条 USB、一次安装角标定 | ⭐ **性价比最高的一步，优先做** |
| **AprilTag 重锚** | 5 cm / 2° | 低（打印 + `apriltag_ros`） | **需要一个固定不动的相机**——腕相机会随臂动，不能用；BRIO 现在**不在 USB 上** | 二阶段；需先把 BRIO 插回并做 `base→BRIO` 外参 |
| **2D 雷达 + cartographer/AMCL** | 3–5 cm | ¥1000–3000 + 2–3 周 | 硬件 + 装 + 标定 | 场地长期使用时的正解 |

**建议顺序**：`identity map≡odom`（本周，0 成本） → `IMU + EKF`（1–2 天，解 yaw） → `AprilTag`（有固定相机时） → `lidar`（有预算时）。
**不要**在没有 yaw 的情况下做 AprilTag 单点定位：PnP 能给你 yaw，但腕相机装上去就得先解决"臂在动"这个矛盾。

### 2.5 工作量与风险

| 编号 | 任务 | 人日 | 主要风险 |
|---|---|---|---|
| N0 | 现场确认：`ls /opt/ros`（Humble/Jazzy）、`candump can0`（确认 0x221 在跑）、`systemctl status agilex-remote` | 0.5 | 版本不符要换 fork |
| N1 | `cmd_vel_bridge.py`（/cmd_vel → SafetyGate → HTTP + 心跳 + 0.3 s 看门狗） | 1 | **看门狗与租约 TTL 必须实测**；否则 Nav2 卡死时会一直保持上一帧速度 |
| N2 | `odom_publisher.py`（`/api/status` → `/odom` + TF，协方差按实测填） | 0.5 | 0x221 积分在打滑时误差大 |
| N3 | 静态地图 PGM/YAML（卷尺量 10×10 m）+ costmap 仅 static+inflation | 0.5 | 地图与实测不符 → 规划穿墙 |
| N4 | `follow_point` BT + `/goal_update`（`person_3d` → map 系 PoseStamped） | 1 | 人方位抖动 → 目标点抖 → 需要低通 |
| N5 | IMU（WIT）接入 + EKF | 1–2 | 安装角/轴向标定 |
| N6 | 验收：已知场地 3 点 `NavigateToPose` + 1 段 1.5 m 视觉收尾 | 1 | — |
| **合计** | | **5–6.5 人日**（≈1.5 周，1 人） | 集中在 N1 的看门狗与 N5 的 yaw |

**必须坚持的安全结构**：**Nav2 绝不直连底盘**。Nav2 的 `/cmd_vel` 必须先进 SafetyGate（`§2` 的 L1 唯一入口），否则我们把「模型输出不得直接驱动执行器」这条已经立住的架构破了。Nav2 自带 `collision monitor` 节点可以作为宿主，把我们的 8 项预检塞进它的 `cmd_vel` 链。

---

## 3. 「找到人之后站在哪看」——观察选位

### 3.1 三组约束必须先摆清楚，否则会自相矛盾

| 约束 | 数值 | 来源 |
|---|---|---|
| **侦测距离**（全身入画、判姿态、定位） | **1.50–1.90 m**（<1.4 m 全身**不可能**入画） | `§3.6` survey_planner 实测（左腕 3.91°/0.44°/1.71° 光轴误差；人体占画面 62–71%） |
| **指向距离**（指某个关节） | **1.10–1.30 m** | `§3.3` 影子规划器 288/288 实测 |
| 画面**滚转** | **30°–50°**（真机当前 31.3°），是相机侧装的固有属性 | `§3.6` / `§4.3.5`（不补偿：对称人被判 0.43；补偿后 0.003，**差 140 倍**） |
| 画面**下部约 1/4 被夹爪遮挡** | 有效视场是**画面上部** | `§5.4.2` 实拍 |
| 与 PepperPose 的对比 | 他们 54.4°×44.6° FOV / 1.5–2.5 m / 50–80% 帧占比；我们 1.5–1.9 m → **同一区间** | 互相印证 |

> **推论（很重要）**：因为**底部 25% 不可用**，1.5 m 时人体占画面 71%×76% 其实是在**可用区里塞满**。所以「全身入画」的真实门槛比 FOV 算出来的更严 —— 这解释了为什么 1.3 m 就崩，不是算法保守。**选位判据必须带"顶部/底部安全边距"，不能只看 bbox 在不在画面内。**

### 3.2 从 PepperPose 拿什么、不拿什么

**拿**：
1. **视角—姿态类型查表**（可直接用）：站立/深蹲 0°（正对）→ **但我们改成 ±35°（见 §3.3 的冲突处理）**；俯身类（硬拉、俯身划船、体前屈）**±45°**；躺卧类（卧推、平板支撑）**±90°**。
2. **帧占比当距离传感器**（50–80%）：**这比米制距离可靠得多**，见 §4 的 A1。
3. **人朝向 = 肩平面法向投影到地面**：让我们能算「相对人正面的方位角 γ」，从而站到**人的斜前方 35°**，而不是"机器人的正前方"。
4. **丢失即原地旋转重捕** + **两个分开的指标**（Losing Rate / Reaction Speed）。
5. **"动作分类 → 查表"而不是强化学习**：他们用 RL 是为了仿真流畅性；我们的场景有明确的几何先验，**查表 + 几何解算 + Nav2 规划**足够，不要为了对齐论文去训 RL。

**不拿**：Omniverse 训练、RRT* 具体实现、Pepper 的全身导航（我们是底盘，转向靠 `/cmd_vel`）。

### 3.3 选位策略（可执行）

**输入**：人 3D 位置 `p`（base 系，`person_3d`，10 cm 精度）、人朝向 `ψ`（肩法向）、姿态类别 `c`（2D 关键点 → 三条规则：髋高/膝高比 + 躯干与地面夹角）。

**输出**：底盘目标位姿 `(q, θ)` + 腕部相机姿态约束。

```
1) γ = γ(c, side)          # 0° / ±45° / ±90°；符号取"与左腕同侧"，避免臂跨身体
2) D₀ = 1.70 m             # 侦测窗中点（1.50–1.90 的稳健值）
3) q = p + D₀ · [cos(ψ+γ), sin(ψ+γ)]      # 站在人的斜前方
4) θ = atan2(p − q)                        # 机器人正对人（相机光轴过人体中轴）
5) 到位后“转 35°”改成“γ 已经在式(1)里” —— 不再需要额外转体
6) 相机姿态：survey_planner 解 J1–J6，**显式约束**：
     · 光轴与人中轴夹角 < 5°
     · 图像竖直方向与重力夹角 < 5°（扶正滚转，否则上下颠倒的解会被选中）
     · 人体 bbox 顶部留 ≥ 10% 画面高、底部 ≥ 20%（避开夹爪遮挡区）
7) 距离闭环：用 bbox 高度占比做 servo（目标 0.60–0.72），米制只作安全上限
```

**三个状态必须分开记（这就是 A-FAR 那条原则落地处）**：

| 状态 | 判据 | 不满足时的恢复动作 |
|---|---|---|
| `arrived` | 底盘位置误差 < 0.3 m，yaw < 10° | 回 Nav2 重规划（`NavigateToPose` 再发一次） |
| `framed` | 全身关键点全在画面**可用区**内，bbox 占比 0.60–0.72，|roll| < 5° | 改 D（前后 0.2 m）或重解 survey 位姿 |
| `visible` | 待评估/待指向的关节 confidence > 0.5 且未被自遮挡 | 改 γ（±15°）→ 重解 → 再判；仍不行则**上报"看不清，请侧身"**（语音） |

**冲突处理（必须写进设计，答辩会被问）**：
> PepperPose 说"站立类最优视角是 **0° 正对**"，我们要 **35° 斜**。**不矛盾，因为优化的量不同**：PepperPose 优化的是 *3D 姿态置信度*（正对时关节不易互遮）；我们优化的是 *指标的可测性*（`§4.2`：正对时膝内扣可测、但躯干前倾/头前引/骨盆前倾全部失真；侧对反过来）。
> 因此正确解是**两级**：**0° 正对 @ 1.7–1.9 m 做「识别 + 姿态置信度 + 定位」→ 转 35° @ 1.5 m 做「指标判定 + 指向」**。这恰好复用 `§3.5` 已有的「侦测 1.5–1.9 → 指向 1.1–1.3」两阶段，只是第二阶段的**方位角**从 0 改成 35°。

---

## 4. 可落地清单

> 每条给：借鉴什么 → 改哪个文件/函数 → 工作量 → 风险 → 验收。文件均在 `AgileX-实验记录/s3_ar/`。

### P0（本周，零/低风险，不改底盘）

| # | 借鉴 | 具体改法 | 人日 | 风险 | 验收 |
|---|---|---|---|---|---|
| **R1** | ReferTrack 的 **catalog + ID 选择** | `rotate_search.py::wrist_person()` 现在返回 `float(best["score"])`。改为返回候选目录 `[{id,bbox,score}]`，用 IoU 跨步关联成临时 ID，输出 **`found / no_match / no_person` 三态**（`no_match`=检测到人但都不是描述的那位）。调用方只看三态，不看分数 | 0.5 | 无检测器 ID 时 IoU 关联在 30° 步进下会断（步进期间人可能出画再入画）| 12 步里至少一次输出 `no_person` 而非静默继续 |
| **R2** | ReferTrack 的 **`NO_EXIST` → 停** | `rotate_search.py` 现在「转满 12 步才停」。改为：连续 N 步 `no_person` → 提前 `RESULT: no_person`，并把最后可见方位写入事件日志，供人工/上层决策（"学员可能不在这个房间"） | 0.25 | 阈值太松会误判"人不在"| 空场跑一次，<4 步内报 `no_person` |
| **R3** | TrackVLA/EVT-Bench 的 **TR/SR 分解**（A-FAR 原则的真实出处） | 新增 `events.jsonl`，字段 `{t, phase, az, dist, bbox_frac, roll, event∈{lost_view, refound, arrived, framed, visible}}`。`rotate_search` 与 `approach_person` 都写同一个文件 | 0.5 | — | 一次完整任务产出可离线重放的 JSONL，能回答「丢失几次、每次多久恢复」 |
| **A1** | PepperPose 的 **帧占比 50–80% 当距离判据** | `approach_person.py::person_metric()` 增加 `bbox_h_frac = (y_max−y_min)/480`。主循环的 `dist <= args.standoff` 判据改为 **`0.60 <= bbox_h_frac <= 0.72`**；米制 `dist` 只保留为 `overshoot guard`（<1.0 m 硬停）。**同时修一个真 bug**：现在 `dist` 是**相机到人**的距离，而 `standoff` 被当成**底盘中心到人**用——相机比底盘中心靠前约 0.2–0.3 m，实际站距系统偏近 | 0.5 | bbox 高度受手臂/自遮挡影响会跳；需 3 帧中值 | 停在 1.5–1.9 m 窗口内，`bbox_h_frac∈[0.60,0.72]`，连续 3 次任务不越界 |
| **A2** | PepperPose 的 **γ 视角查表 + 肩法向ψ** | `person_3d` 增加输出 `facing_yaw`（肩法向投地面）与 `posture_class`（站立/俯身/躺卧，三条几何规则）。`approach_person.py` 的 `phase=="rotate"` 目标从 `|az|<4°` 改为 **`|az − γ| < 5°`**（γ 由 `posture_class` 查表取 0/±45/±90）| 1 | 肩法向在侧视时不稳定（两肩接近共线）→ 需退化保护：confidence 低时退回 γ=35° | 深蹲时机器人停在**人的斜前方**，`facing_yaw` 与人工量角差 <15° |
| **A3** | A-FAR 原则的落地（三态） | `approach_person.py` 主循环结束条件从单一 `standoff reached` 改为**依次达成 `arrived → framed → visible`**，每态独立打日志、独立恢复动作（见 §3.3 表） | 0.75 | 恢复动作要限次（≤2 轮），否则会来回蹭 | 三类失败各构造 1 次，系统在 ≤2 轮内给结论 |
| **A4** | PepperPose 的 **rotating to recapture** | `approach_person.py` 现在 `lost > 3` 直接 `break`。改为：停 → **反向小角扫（±20°，0.8 s）** → 再停 → 仍无则 `lost_view` 结论 + 语音 | 0.5 | 人真的走了时反复扫浪费时间（限 1 轮）| 人走出画面后能自行重捕并继续 |
| **P1** | `§4.3.5` 已实现的滚转补偿 | `person_3d` 复用 `posture_rules` 的 roll 估计，**同一次 roll 同时用于指标与几何**，避免"指标补偿了、几何没补偿"的不一致 | 0.25 | — | 同一帧两处 roll 值一致（±0.5°） |
| **P2** | PepperPose 的 **距离由骨长反推** | `person_3d` 增加 `dist_from_bone_m`（head–neck 或 hip–shoulder 在画面中的长度 × 已知骨长），与踝平面约束做**择优选一**（沿用现有"不融合、择优选一个"的策略，保留失败模式可见性）| 0.5 | 骨长个体差异 ±10% | 与踝平面法偏差 <15 cm 时被采纳 |

### P1（两周内，需要底盘动 / 需要硬件）

| # | 借鉴 | 改法 | 人日 | 风险 |
|---|---|---|---|---|
| **N1–N4** | Nav2 `NavigateToPose` + **官方 `follow_point` BT** | 见 §2.5；`/goal_update` 由 `person_3d` 出（map 系），`TruncatePath distance:=1.5` | 3 | 看门狗/租约时序；sts 抖动 |
| **N5** | 社区 Tracer Nav2 实践 | 外挂 WIT IMU → EKF，解 C2（yaw）| 1.5 | 安装角标定 |
| **V1** | PepperPose 的"reaction speed"验收 | 加一个"**从看见人到 framed 的耗时**"指标（目标 <8 s @0.15 m/s）| 0.25 | — |
| **V2** | PepperPose 的 **track losing rate** | 同 R3，但按"每分钟丢失次数"统计，作为回归基线 | 0.25 | — |

### P2（不排期，先决条件未满足）

| # | 项 | 为什么现在不做 |
|---|---|---|
| ReferTrack 端到端 | 需 ≥16 GB 显存 + 5090 SSH（`§6.4` 仍被拒）+ 7.6 GB 权重 | 仅在 5090 上做**离线视频对照**（`eval_refer_video.sh` 吃我们的录像）|
| LingBot-Navi | 需 NVIDIA GPU + CUDA 12.8 + LingBot-Map + 3DGS；且依赖可信里程计 | 与 N5 共享前置条件；到"大场地/转角"阶段再启动 |
| PepperPose 代码 | embargo 至 202612，EULA + 邮件，非商业 | 论文信息已足够 |

---

## 5. 明确不建议做的事

1. ❌ **不要把 `tracer_ros2` 和 `agilex-remote` 同时跑**——两个 CAN 写者。要走直连就先停服务的驱动路径，别试探。
2. ❌ **不要让 Nav2 的 `/cmd_vel` 绕过 SafetyGate**——这是目前唯一还立着的架构不变量。
3. ❌ **不要在无 yaw 反馈时用 Nav2 的 `FollowPath` 做转向闭环**——`§3.5` 已说明 `turn_angle` 开环；先补 IMU 或先只用"直行 + 视觉转向"。
4. ❌ **不要为了接 Nav2 去补整机 URDF**——Nav2 只需要 `base_link` + `footprint`。URDF 是 MuJoCo/Isaac 那条线（S2）的需求，别混。
5. ❌ **不要用腕部相机做底盘定位**（AprilTag/视觉里程计）——臂一动相机就动，观测模型直接崩。要固定相机就先把 BRIO 插回去（`§6.3`）。
6. ❌ **不要在选位解算里漏掉"画面竖直方向"约束**——会解出上下颠倒的位姿（`§3.6`/`1g`）。
7. ❌ **不要用 bbox "在画面内"当全身入画的判据**——底部 25% 被夹爪挡，必须留边距（§3.1 推论）。
8. ❌ **不要把 A-FAR 写进参考文献**——查不到。要么拿到同学的一手链接，要么改引 EVT-Bench/PepperPose 的指标分解。

---

## 6. 待你确认 / 我没能核实的

| 项 | 状态 | 怎么确认 |
|---|---|---|
| 机器人 ROS 2 发行版 | `[未核实]` | `ls /opt/ros`（决定用官方 `tracer_ros2` 还是 Humble fork） |
| `agilex-remote` 的租约 TTL 与看门狗语义 | `[未核实]` | 只在 `§3.5` 提到"转向开环"，心跳周期代码里是每 3 循环；**N1 前必须实测** |
| `tracer_ros2` 实际发布的话题/协方差 | `[未核实]`（GitHub 页面 HTML 抓取失败，raw 路径 404） | 在机器人上 clone 后 `ros2 topic list`；社区 fork 描述暗示官方版协方差有问题 |
| Tracer 是否自带可用 IMU | `[未核实]`（社区方案外挂 WIT，暗示没有或不靠谱） | `candump can0` 看是否有 IMU 帧；或查 `ugv_sdk` 的 `tracer` 协议文档 |
| A-FAR 的真实出处 | **查不到** | 向同学要链接 |
| PepperPose 代码是否已解禁 | 截至今日**仍在 embargo 期**（至 202612） | 月末再查一次仓库 |

---

## 附：一手链接汇总

- ReferTrack：[arXiv 2607.20061](https://arxiv.org/abs/2607.20061) ｜ [代码 Apache-2.0](https://github.com/MedlarTea/referTrack) ｜ [项目页](https://medlartea.github.io/referTrack/) ｜ 权重 `hjyeee/ReferTrack-Qwen3-4B`
- PepperPose：[ACM CHI'24 全文](https://dl.acm.org/doi/fullHtml/10.1145/3613904.3642231) ｜ [代码仓（embargo 说明）](https://github.com/Mvrjustid/pepperpose)
- LingBot-Navi：[代码 Apache-2.0](https://github.com/Robbyant/lingbot-navi) ｜ [项目页](https://technology.robbyant.com/lingbot-navi) ｜ [HF 权重](https://huggingface.co/robbyant/lingbot-navi) ｜ [ModelScope 权重](https://www.modelscope.cn/models/Robbyant/lingbot-navi) ｜ [发布公告](https://www.businesswire.com/news/home/20261126690702/en/)
- Nav2：[Dynamic Object Following 教程](https://docs.nav2.org/jazzy/tutorials/general_tutorials/navigation2_dynamic_point_following/navigation2_dynamic_point_following/)（`GoalUpdater` + `TruncatePath`，随 `nav2_bt_navigator` 发布）
- Tracer ROS 2：[官方 tracer_ros2](https://github.com/agilexrobotics/tracer_ros2) ｜ [Humble + 协方差修正 fork](https://github.com/indro-robotics/tracer_ros2) ｜ [Tracer + LiDAR + cartographer + Nav2 完整实例](https://github.com/mkeehn211/AgileX_Tracer)
- 存疑候选：[Air-FAR, arXiv 2409.11188](https://arxiv.org/abs/2409.11188)（无人机大场景路由，**不是** PPT 里那个 A-FAR）

**总工作量估计**：P0 清单 ≈ **4.5 人日**（不动底盘，可立即开始）；Nav2 路线 A ≈ **5–6.5 人日**；P0 + Nav2 串起来 **≈2 周单人**，与 `§9` 的 P1 档期相当。