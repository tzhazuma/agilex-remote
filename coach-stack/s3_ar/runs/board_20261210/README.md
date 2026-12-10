# board_20261210 证据索引

2026-12-10 标定板重标定实验的采集与扫描证据。报告见
[`../../报告-标定板重标定-20261210.md`](../../报告-标定板重标定-20261210.md)。

## 内容

| 文件 | 说明 |
|---|---|
| `cap_XX/manifest.json` | 每组的采集记录：图像 sha256、左右臂前后反馈窗口（`range_deg` 全 0 表示窗口内静止）、时间戳 |
| `cap_XX/metric.json` | 每组的板位姿（`board_to_color_camera`）、板参数、图像/manifest 绑定 sha256、`exposure_synchronization_verified: false` |
| `folders.json` | 机器人上 12 组有效采集的目录清单（原始路径 `/tmp/board_caps9/cap_*`） |
| `scale_sweep2.csv` | 尺寸扫描 26 个候选（去畸变 × marker 边长 × 格距）的 RMSE / 留一误差汇总，按 mean LOO 升序 |
| `legacy_handeye_caps7.json` | 早期 12 组「腕部小扰动」采集 + 默认 70/40 mm 的解算结果，用于对照旋转激励（`relative_rotation_singular_values_rad ≈ [0.46, 0.30, 0.041]`） |

**图像未归档**（体积原因）。原始图像在机器人 `/tmp/board_caps9/cap_XX/{left_wrist,right_observer}.jpg`，
其 sha256 记录在各自的 `manifest.json` 与 `metric.json` 中，可据此校验。

## 需要注意的证据瑕疵

`metric.json` 里的 `board` 与 `views.*.board_to_color_camera` **不是采集当时的原始值**：
机器上的尺寸扫描脚本是原地重写 `metric.json` 的，最后一次成功写入的候选参数
（marker 38.7 mm / 格距 61 mm）留在了文件里。因此：

- `manifest.json`、`metric.json` 的 `source_image_sha256` / `manifest_sha256` 仍然可信；
- `board_to_color_camera` 只能作为「某个候选尺寸下的解」，不能当作采集时板位姿的独立记录；
- 扫描结论的权威记录是 `scale_sweep2.csv`（同一环境、同一批图像内的横向比较）。

仓库里的 `board_scale_sweep2.py` 已改为在临时工作副本上重写 `metric.json`，不再原地修改采集目录。
