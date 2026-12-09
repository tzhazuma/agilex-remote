# AgileX 实验记录

> **当前主线（2026-12-07 起）**：任务改版为**真人演示的人体健身教练**——识别人 → 底盘开到安全距离 → 机械臂**指向**动作有问题的关节，**不接触人**。
> **入口文档：**[框架v2-人体健身教练指示任务.md](框架v2-人体健身教练指示任务.md)（分层架构 v2、安全包络、S 层安全预演、路线图）
>
> 标定板抓取主线（任务 I）已归档，见下方 v1 入口文档。

## v2 主线

| 文件 | 内容 |
|---|---|
| `框架v2-人体健身教练指示任务.md` | **v2 框架**：任务定义、几何求交、安全气泡、S 层仿真/AR 预演、技能扩展、路线图 |
| `research-A-人体检测与3D定位.md` | 人体检测与 3D 定位方案横评、外参链缺口、延迟预算 |
| `research-B-仿真与AR虚拟人.md` | 仿真选型、AR 虚拟人注入、1 天/1 周/1 月落地路径 |
| `research-C-姿态评估与指示目标.md` | 29 条动作错误指标、指向目标点伪代码、几何复算 |
| `shadow_planner/报告-指向可达性与安全.md` | **实测**：288/288 安全解、指向误差中位 0.27°、IK 路线为何失败、硬件事实更正（腕部相机是 Orbbec 深度相机） |
| `shadow_planner/pointing_planner.py` | 关节空间蒙特卡洛指向搜索器（离线，0 POST，不取租约） |
| `s3_ar/报告-S3虚拟人合成.md` | **实测**：几何链端到端验证（左腕 2.6 mm ✅ / 右腕 21.6 mm ❌）、AR 合成成果、踩坑记录 |
| `shadow_planner/报告-侦测位姿.md` | **实测**：用腕部相机代替缺席的全局相机，人站 1.5–1.9 m 时全身可靠入画；画面天生带 30–50° 滚转 |
| `s3_ar/ar_compositor.py`、`validate_chain.py` | AR 虚拟人合成器 / 几何链验证器 |
| `s3_ar/报告-姿态模型与G2门禁.md` | **实测**：2D 姿态栈上线（机器人本机 0.35–0.42 s/帧）、**S3 门禁 G2 首个真实数字**（人位置 5 cm / 关节左右互换后 7.3 cm） |
| `s3_ar/报告-posture_eval指标引擎.md` | **实测**：9 项动作错误指标、**图像滚转补偿（0.43→0.003）**、关节级指标被替身精度卡住 |
| `s3_ar/报告-person_3d单目定位.md` | **实测**：单目米制 3D 定位 **10.3 cm**、误差预算（踝 17 px → 10 cm）、**深度的卡点定位**（UVC 被服务占用） |
| `s3_ar/报告-离线演练.md` | **实测**：`rehearse` 把全链跑成一份「机器人会怎么做」报告（AR 深蹲帧：2 项 actionable、4 指向全过门、影子轨迹生成；live 模式真机验证；机器人零运动） |
| `multimodel-harness/` | 离线 harness：SafetyGate、状态机、VLM 门、human_coach 拒绝物理接触 |
| `kimi-harness/` | 机器人侧 **27 技能**（含 speak/listen）+ propose/commit + **动作队列 /enqueue /actions /planned_end** + **票据确认** + operator 在场心跳 + 状态步录制；**已部署的只读技能**：`survey_plan` / `point_target` / `shadow_plan` / `person_pose` / `posture_eval` / `person_3d` / `rehearse`（全部零运动、不取租约） |
| `kimi-harness/queueing.py`、`tickets.py`、`tools/ticket.py` | 动作队列（Fast-RUA 语义：深 3/错误清队/原子替换/stale 不重规划）+ 一次性票据（`commit` 时校验，O_EXCL 原子消费） |
| `voice/` | 中文语音链：sherpa-onnx ASR/TTS/KWS 求停门 + R1–R10 教练规则引擎 + trace 事件对接（模型待机器人侧下载，见部署清单 §4） |
| `s3_ar/trace.py` | 过程事件记录 trace/1（六段归因、arrived/view_lost 分事件、hint_effect、`summarize` 聚合 7 指标）；已接入 rehearse.py `--trace-out` |
| `s3_ar/follow_state_machine.py` | **宠物狗跟随 + 观察位策略**状态机（三组对照条件：fixed / follow_fixed_angle / active），含限速、1.0m 硬停、丢人回退、提示间隔 |
| `s3_ar/coach_loop.py` | 教练主循环：camera→pose→指标→状态机→底盘/机械臂→trace→播报（依赖注入，离线可测） |
| `s3_ar/tpose_eval.py` | T-Pose 判定引擎（肩高差/肘角/臂仰角/对称/占比）+ 可播报短句 + 可观测性降级 |
| `部署脚本-重连后.sh` | 机器人+5090 重连后的一键部署与验收（语音运行时/模型重整/harness 增强/限速与臂 API 验收） |
| ⚠️ 已知问题 | Windows 本机 Python 3.15 用户目录 numpy 2.5.5 在 `import numpy.random` 时段错误（环境缺陷，与项目代码无关）；机器人 venv（numpy 1.21）与本机 WSL 均正常。本机跑几何蒙特卡洛请用 WSL python |
| `部署清单-重连后.md` | 机器人到安全实验室后的全部部署步骤 + 验收 + 回滚 |
| `research-D/E/F-*.md` | 三份并行调研：RoboAgentLab/FastRUA 借鉴、语音/姿态/记录、找人/视角/导航（含 PPT 引用更正） |

## v1 主线（标定板抓取，已归档）

入口文档：**[任务I-实验环境与可运行基线.md](任务I-实验环境与可运行基线.md)**（环境审计 + 实跑结果 + 问题清单 + 复现命令）

| 文件 | 内容 |
|---|---|
| `任务I-实验环境与可运行基线.md` | 主报告（环境审计 + 仿真实跑） |
| `feedback-hardware-audit.md` | 底盘/机械臂反馈与闭环可行性只读审计（CAN ID、字段、代码、结论） |
| `model-comparison-round3.md` | 14 视图离线模型对照：Qwen3.5 0.8B/2B/4B/9B-4bit 与 Gemma 4 E2B/E4B 的 bearing/IoU/延迟/显存与门控结果 |
| `camera-recovery/camera-diagnosis.md` | cam0/cam2 暗图诊断（设备映射、控件、亮度试验、历史对照、现场待办） |
| `sim_work/` | 交付仿真脚本的字节一致副本 + MuJoCo 模型 + Python 3.13 venv + 运行产物（609 MB） |
| `tools/check_episode.py` | 独立的 episode 离线校验器（标准库） |
| `tools/bench_sim.py` | 物理/IK/渲染吞吐基准 |
| `artifacts/media/` | 7 张抓放静帧 + `piper_grasp.mp4` + `piper_grasp.gif` |
| `artifacts/bench_sim.json`、`artifacts/ep12_check.json` | 机器可读结果 |
| `env/` | torch / OpenVINO 探测、venv 版本与 freeze、Py3.14 ML 包清单 |
| `logs/` | 每条命令的原始输出（含机器人只读审计） |

关键结论：本机 **无 NVIDIA GPU**（Intel iGPU + NPU，OpenVINO 可见）；MuJoCo 仿真全部跑通（`sim_piper` 102 mm/4.0 mm，`sim_grasp` 106.2 mm/1.8 mm）；真正的 VLA 算力在机器人主机（**RTX 4060 8 GB + LeRobot 0.3.4 conda 环境**）。
