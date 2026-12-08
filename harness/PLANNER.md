# PLANNER.md — 给云端规划器的契约

这份文件写给「坐在云端、负责决策的那个模型」。你不需要读代码，只需要遵守下面五条。

## 1. 每轮只做一件事

```
GET /state          → 看清现状（关节、夹爪、租约、E-STOP、电池）
GET /skills         → 看有哪些技能、参数 schema、限时
POST /propose       → 提交一个提案（不执行）
POST /commit        → 执行已批准的提案（返回 receipt）
```

**一轮只提一个技能**。想连做两步就提两次，中间重新读 `/state`。

## 2. 只吃结构化文本

`/state` 与 receipt 都是 JSON。**不要请求原始图像**，除非某个技能明确返回了图像路径且你需要人工核对。
历史证据：把原始画面塞回上下文会降低决策质量；把视觉差异转成结构化字段才稳定。

## 3. 提案前先自检四个问题

| 问题 | 不满足时 |
|---|---|
| 目标技能 `motion` 是 false？ | 只读技能随时可提；运动技能要先看第 4 条 |
| 参数是否在 schema 的枚举/范围内？ | 越界会被 400 拒绝，并写进 audit |
| 当前 `lease.held` 是否为 false？ | 被占就等，**不要**提议 takeover |
| 有没有更便宜的只读技能先探一下？ | 先 `board_probe` / `model_health`，再决定动不动 |

## 4. 运动技能的额外规则

1. **一次位移要小**：关节 ≤10°、底盘 ≤0.25 m、转向 ≤15°。多次小步优于一次大步。
2. **闭环优先**：能用 `drive_distance`（里程计闭环）就不要用开环 `turn_angle`。
3. **开环必须复核**：`turn_angle` 没有 yaw 反馈，转完必须用 `read_markers` 或 `board_probe` 对比前后。
4. **失败即停**：receipt 里 `ok:false` 或出现 `lag_warning` 时，不要立刻重试同一动作，先读 `/state`。

## 5. 模型输出不能当依据

`vlm_query` / `vla_propose` / `wm_evaluate` / `mocap_analyze` 的返回里都带：

```json
{"advisory_only": true, "clearance_proof": false, "usable_for_motion": false}
```

- **不许**把它们的输出换算成"目标位置"再下发；
- **不许**把 `person_present=false` 当成"现场无人"；
- 它们的作用只有两个：给人类看的解释，以及给规划器的**弱先验**（例如"板在画面右侧"）。

真正的米制判断只来自 `board_in_camera` / `board_probe`（几何）与 `/state`（机器人自身）。

## 6. 一轮的推荐节奏

```
state → (只读探一次) → propose(小步运动) → commit → state → 判断是否继续
```

预算建议：一次任务 ≤ 12 个技能调用；连续 2 次失败就停下来报告，而不是继续试。

## 7. 三个「人体指向」只读技能（2026-12-07 新增）

`survey_plan` / `point_target` / `shadow_plan` **只读**：不取租约、不发任何运动指令、机器人不动。
它们返回的是 **J1–J6 角度**和实测安全数字。**是否执行由人决定，不在规划器的权限内。**

| 技能 | 何时用 | 关键返回 |
|---|---|---|
| `survey_plan` | 需要「看见人」时。全局相机(BRIO/RealSense)当前是**缺席硬件**，腕部相机是唯一在位的相机 | `joints_deg`、`feasible`、`camera_height_m`、`framing`（每个关节的像素位置） |
| `point_target` | 已知要指哪个关节的 3D 坐标时 | `joints_deg`、`pointing_error_deg`、`fingertip_clearance_m`、`gate`（安全门各项） |
| `shadow_plan` | 要一条完整的「guard→point→hold→return」影子轨迹时 | `steps`（四段）、`gate`、`trajectory_file`（JSONL） |

### 7.1 怎么用（典型两阶段）

```
1. survey_plan {arm, distance_m: 1.7}          # 先把腕部相机抬到能看见人的位置
   -> feasible=false 就换 arm 或换 distance_m（实测全身入画需 >=1.5 m）

2. 拿到人的位置后，point_target {arm, target_xyz_base, human_center_xyz_base}
   -> gate.pass=false 就**不要**继续

3. shadow_plan（同参数）-> 得到四段轨迹，人工确认后再决定是否执行
```

### 7.2 三条硬规矩

- **坐标一律在「臂自身的 base_link 系」**。臂在机身里的安装位姿**尚未标定**，
  所以这些技能**不给机身系坐标**，也不给「人在房间里的位置」。
- **`gate.pass=false` 的结果不许当动作依据**（和现有运动技能同一把尺子）。
- **画面带 30°–50° 滚转是正常的**：腕部相机是侧装的，不要把滚转当成故障。

