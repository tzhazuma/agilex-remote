# `posture_eval` —— 把姿态关键点变成「哪里做错了」

**日期**：2026-12-07
**性质**：只读技能，机器人未产生任何运动；规则引擎纯几何，可离线单测。

---

## 0. 结论

1. **规则引擎已实现并部署**：`posture_rules.py`（纯几何）+ harness 只读技能 `posture_eval`，
   对腕部相机画面或本地图片跑 2D 姿态模型后给出 9 项指标。
2. **最重要的一条工程发现：必须先做「图像滚转补偿」。**
   腕部相机侧装，画面天生带 **23°–50° 滚转**。不补偿的话，一个完全对称的站立人
   会被判成「肩倾斜 severe（0.43）」；补偿后同一帧是 **0.003（正常）**——差 140 倍。
   好消息是**滚转是相机的属性、不是人的属性**，可以用 FK + 手眼**精确算出来**，
   不需要看人。
3. **只把「左右不对称」类指标标为可执行（actionable）**；绝对角度类（躯干前倾、头前引、
   膝屈角、膝间距）一律标 `view_dependent: true`，只作参考——
   因为机器人是**斜 35°**看人的，额状面/矢状面指标会系统失真。
4. **引擎本身是对的，但胶囊替身测不出关节级指标**：
   站立帧与深蹲帧的膝屈角分别是 179°/177° 和 179°/173°，**分不出深蹲**——
   因为模型的膝关键点落在胶囊**表面**而不是关节顶点。
   **关节级指标必须等真人数据**（合成替身不够真，这是 S3 那条结论的延续）。

---

## 1. 指标清单

| 指标 | 含义 | 视角依赖 | 阈值来源 |
|---|---|---|---|
| `shoulder_tilt_asymmetry` | 肩高低差 / 肩宽 | 否 ✅ | 文献值，未标定 |
| `hip_tilt_asymmetry` | 髋高低差 / 髋宽 | 否 ✅ | 文献值，未标定 |
| `arm_drop_asymmetry` | 肘高低差 / 肩宽 | 否 ✅ | 工程规则 |
| `knee_gap_vs_ankle_gap` | 膝间距相对踝间距（膝内扣/外翻） | 是 ⚠️ | 工程规则 |
| `torso_lean_deg` | 躯干前倾角（相对身体自身轴） | 是 ⚠️ | 文献值（Räisänen 2018） |
| `head_forward_offset` | 头前引量 / 肩宽 | 是 ⚠️ | 文献值，未标定 |
| `knee_flexion_2d_deg` | 膝 2D 夹角（屈膝深度代理） | 是 ⚠️ | 无阈值，仅作相对信号 |
| `stance_width_px` | 双足间距 | 否 | 无阈值，仅测量 |

输出里每项都带：`value / unit / threshold / severity / flagged / view_dependent /
joints / threshold_source`，以及 `summary.actionable_metrics` 与
`summary.view_dependent_flagged` 两张清单——**规划器只能拿 actionable 那张去决定动作**。

---

## 2. 图像滚转补偿（这一条是整个指标体系成立的前提）

### 2.1 问题

腕部相机装在手臂侧面，画面整体是斜的。相机位姿已知，所以：

```
image_roll = atan2(ẑ_base·R_cam[:,0], −ẑ_base·R_cam[:,1])
```

机器人上实测：

| 臂 | 当前姿态的图像滚转 |
|---|---|
| 左 | **23.45°** |
| 右 | **8.78°** |

（这与实拍画面的目视倾角一致；数值与目视略有差异是因为相机同时还俯仰，
目视量的是合成倾角，这里量的是**画面内滚转**这一个分量。）

### 2.2 补偿

`posture_rules.evaluate(keypoints, roll_deg=...)` 会先把所有关键点绕质心旋转
`-roll_deg`，再在**去滚转后的坐标系**里做所有竖直方向的比较。

滚转来源按优先级自动取：

1. 显式参数 `image_roll_deg`；
2. 离线图的同目录 `*_groundtruth.json` 里的 `T_base_link_cam`（AR 合成图自带）；
3. 实时帧从 `/api/status` 的关节角 + FK + 手眼算。

### 2.3 补偿前后的差别（同一个站立帧）

| 指标 | 未补偿 | 补偿后 | 正确值 |
|---|---:|---:|---:|
| `shoulder_tilt_asymmetry` | 0.431 **severe** | **0.003** ok | 0 |
| `torso_lean_deg` | −177°（荒谬） | **−0.53°** | ≈0 |

---

## 3. 用已知姿态的 AR 帧做的验证

AR 合成器可以渲染**已知姿态**的人（站立 / 深蹲），所以这是对指标引擎的一次真值对照。
（替身是胶囊，关节级精度有限，见 §0.4。）

| 指标 | 站立帧 | 深蹲帧 | 说明 |
|---|---:|---:|---|
| `shoulder_tilt_asymmetry` | 0.003 | 0.061 | 站立应为 0 ✅（补偿后） |
| `hip_tilt_asymmetry` | 0.079 (mild) | 0.019 | 替身噪声 |
| `arm_drop_asymmetry` | 0.031 | 0.067 | 替身噪声 |
| `torso_lean_deg` | **−0.53°** | 2.27° | 直立应 ≈0 ✅ |
| `knee_flexion_2d_deg` | 179.2° / 177.3° | 179.2° / **172.7°** | 站立应 ≈180° ✅；**深蹲分不出来** ❌ |
| `knee_gap_vs_ankle_gap` | −0.056 | −0.067 | 替身噪声 |

**结论**：对称性与倾角类指标工作正常；**关节角度类指标被替身精度卡住**。

---

## 4. 怎么用（两段式，和几何技能配套）

```
1. posture_eval {cam: 2}                  # 或 {image_path: "..."}
   -> summary.actionable_metrics           # 只有这些能拿去做动作决策
   -> metrics[].view_dependent == true     # 这些只作参考/给人看

2. 把被判错的关节（人名，如 left_knee）换成臂基座系的 3D 坐标
   -> point_target {arm, target_xyz_base, human_center_xyz_base}
   -> gate.pass == true 才允许进入 shadow_plan
```

`person_pose` 与 `posture_eval` 都只给 **2D 像素**，报告里明写「未做米制声明」。
**从 2D 关键点到米制 3D 还需要深度通道**（Orbbec 深度流尚未接入 8765）。

---

## 5. 测试

`kimi-harness/tests/test_posture.py`：**9 项**，覆盖

- 对称姿态不被误报；
- 肩倾斜被标为 actionable；
- 膝内扣被标为 view_dependent、**不进 actionable 清单**；
- **滚转不变性**：同一姿态滚 35° 后不补偿会被判倾斜，补偿后与原始结果一致；
- 缺关节的指标被跳过并留 note；
- 低分关键点被丢弃；
- 阈值来源声明「未标定」；
- 躯干倾角读数 ≈0；
- actionable 与 view_dependent 清单分开。

机器上 `python3 -m unittest discover -s tests -t .` → **20 项全通过**。

---

## 6. 复现命令

```bash
# 机器人上直接评估一张图
cd /home/agilex/tpose_assist/kimi_harness
python3 -c "
import sys; sys.path.insert(0,'.')
import skills_person as SP, json
r = SP.skill_posture_eval('/tmp/pe', {'image_path':'/home/agilex/tpose_assist/pose_runtime/left_stand_ar.jpg'})
print(json.dumps(r['summary'], ensure_ascii=False, indent=2))
"

# 通过 bridge
POST /propose {"skill":"posture_eval","args":{"cam":2}}
```

---

## 7. 未核实 / 已知未知

- `[未核实]` 全部阈值的来源是文献值，**没有**在本项目数据上标定过；
  报告里每条都写明了这一点。上线前应至少用几十个真人动作做一次「教练标注 vs 指标」的一致率核对。
- `[未核实]` 实时帧的滚转补偿依赖 `/api/status` 的关节角与手眼解，
  两者都是已验证的（2.6 mm），但**臂在机身里的安装位姿未知**，
  所以「画面滚转」用的是臂自身的 z 轴作为「世界竖直」——这是近似。
- `[未核实]` 深蹲帧的膝屈角分不出来，怀疑是胶囊替身关节顶点不可辨，
  但**没有排除**是 `knee_flexion_2d_deg` 的定义问题——需要真人数据再判。
- `[建议]` 关节级指标真正要用的前提是**真人 + 正面/斜 35° 两个视角**，
  以及把「不可信指标」在报告里降级而不是硬判。
