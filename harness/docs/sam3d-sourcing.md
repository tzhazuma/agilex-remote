# SAM 3D Body 合规获取路径与复议方案

> 核查日期：2026-12-01
> 目标模型：`facebook/sam-3d-body-dinov3`、`facebook/sam-3d-body-vith`（HF 均 `gated: manual`）
> 用途：FlowHMR（arXiv 2610.03691）的 body feature 提取器，学术研究、不商用、不再分发
> 本机未下载任何权重。所有网络探测均为 HEAD / 目录探测，SSH 仅做代码读取（`ls`/`grep`/`sed`）。

---

## 0. 结论速览

**官方非 HF 的权重渠道不存在。** 唯一被 gate 卡住的文件其实只有一个 `model.ckpt`；另一个依赖 `assets/mhr_model.pt` 属于独立项目 MHR，有 Meta 官方无 gate 的 GitHub Release 渠道，可以直接合法取得。

服务器 `/mnt/data/mocap5090/repos/FlowHMR` 当前状态（`run_v2m_demo_generation.py:33-38` 的 `REQUIRED_FILES` 逐项核对）：

| 必需文件 | 状态 |
|---|---|
| `ckpts/sam-3d-body-dinov3/model.ckpt` | **缺失（gated）** |
| `ckpts/sam-3d-body-dinov3/assets/mhr_model.pt` | **缺失（但可合规补）** |
| `assets/body_models/smplh/neutral/model.npz` | 已有 |
| `assets/body_models/smpl_neutral_J_regressor.pt` | 已有 |
| `checkpoints/flowhmr_latest/flowhmr_latest.ckpt` | 已有 |

另外 `third_party/sam-3d-body/` 在服务器上是**空目录**，而 `flowhmr/utils/runtime_sam_features.py:21` 会 `from sam_3d_body import ...`，所以 SAM 3D Body 的**代码**也还没就位——但代码在 GitHub 上不 gated，不是阻塞项。

---

## 1. 渠道核查表

状态码为 2026-12-01 实测（`curl -I -L`，跟随跳转后的最终状态码）。

| # | 渠道 | URL | 是否官方 | 可用性（HEAD） | 许可风险 |
|---|---|---|---|---|---|
| 1 | HF 权重直链（dinov3 `model.ckpt`） | `https://huggingface.co/facebook/sam-3d-body-dinov3/resolve/main/model.ckpt` | ✅ 官方 | **401 GatedRepo** | 无风险，但无权限 |
| 2 | HF 权重直链（vith `model.ckpt`） | 同上，仓库换 `sam-3d-body-vith` | ✅ 官方 | **401** | 同上；**FlowHMR 只用 dinov3，vith 其实不需要** |
| 3 | `hf-mirror.com` 镜像 | `https://hf-mirror.com/facebook/sam-3d-body-dinov3/resolve/main/model.ckpt` | ❌ 镜像 | **401**（308 → huggingface.co → 401） | 镜像绕不过 gate，已复现 |
| 4 | GitHub 仓库 | `https://github.com/facebookresearch/sam-3d-body` | ✅ 官方 | 200，**仓库内无任何权重**（顶层仅 `demo.py`/`sam_3d_body/`/`tools/`/`assets/` 图） | 无 |
| 5 | GitHub Releases | `https://github.com/facebookresearch/sam-3d-body/releases` | ✅ 官方 | 页面 200，但 `/releases` API 返回 `[]`——**从未发布过 release，零资产** | 无 |
| 6 | `dl.fbaipublicfiles.com`（SAM 系列历史 CDN） | 试了 `…/sam-3d-body/model.ckpt`、`…/sam-3d-body-dinov3/model.ckpt`、`…/sam3d_body/model.ckpt` | ✅ 官方 CDN | **403**（该 CDN 对不存在路径同样返回 403，且禁止目录列举，无法确认或排除） | 无 |
| 7 | Meta 官方 blog | `https://ai.meta.com/blog/sam-3d/` | ✅ 官方 | 200；正文确写 "we're sharing … model checkpoints"，但页内 **"Download SAM 3D Body" 按钮的 href 指向 GitHub 仓库**，转发一圈回到第 4 行 | 无 |
| 8 | Meta 官方项目页 | `https://ai.meta.com/research/sam3d/` | ✅ 官方 | 200，但为纯 JS 外壳，正文无 checkpoint/weights/huggingface 字样，无下载链接 | 无 |
| 9 | Meta 官方 Playground | `https://www.aidemos.meta.com/segment-anything/editor/convert-body-to-3d` | ✅ 官方 | 200，**纯在线推理**，不提供权重下载或 API 导出 | 无 |
| 10 | AWS Open Data / Azure AI Catalog | `https://registry.opendata.aws/` | — | 检索无 sam-3d 条目 | 不存在该渠道 |
| 11 | **MHR 官方 Release（`assets/mhr_model.pt`）** | `https://github.com/facebookresearch/MHR/releases/download/v1.2.2/assets.zip`（199 MB） | ✅ 官方 | **200**，可直接下 | 无风险，Apache-2.0 系（`pip install mhr` / `mhr-download-assets` 同样走这里） |
| 12 | Comfy-Org 转载 | `https://huggingface.co/Comfy-Org/sam-3d-body` | ❌ 第三方 | 200（47,697 次下载，`license:other`，`base_model:facebook/sam-3d-body-dinov3`） | **非官方转载**，可能违反 SAM License / 规避 gate，不推荐 |
| 13 | jetjodh 转载 | `https://huggingface.co/jetjodh/sam-3d-body-dinov3`（另有 `-vith`） | ❌ 第三方 | 200（6,685 次下载） | 同上 |
| 14 | 其它转载 | `Blendcap/sam-3d-body`、`gokayokyay/sam-3d-body`、`apozz/sam-3d-body-safetensors`、`mingjiexie/sam-3d-body-dinov3` | ❌ 第三方 | 均 200 | 同上 |

**判定**：按"只有作者/所属机构自己发布才算合规替代"的标准，**本模型不存在任何官方非 HF 权重渠道**。第 7、8、9 行看起来像"官方下载页"，实际全部回指 HF 或只提供在线推理；第 6 行无法证实也不可依赖。

---

## 2. SAM License 原文与结论

许可证：`https://github.com/facebookresearch/sam-3d-body/blob/main/LICENSE`（`Last Updated: November 19, 2025`），HF 仓库的 `LICENSE` 是同一份，HF 卡片 `license` 字段为 `other` / 标签 `sam-license`。

### 2.1 是否允许再分发权重？——允许

> §1(a) Grant of Rights. "You are granted a non-exclusive, worldwide, non-transferable and royalty-free limited license under Meta's intellectual property or other rights owned by Meta embodied in the SAM Materials to use, **reproduce, distribute, copy**, create derivative works of, and make modifications to the SAM Materials."

> §1(b)(i) "**If you distribute or make the SAM Materials, or any derivative works thereof, available to a third party, you may only do so under the terms of this Agreement and you shall provide a copy of this Agreement with any such SAM Materials.**"

即：**可以**转给第三方，条件是①仍受本协议约束、②随附协议副本。这解释了为什么第 12–14 行的转载在法律文本层面并非"必然侵权"。

### 2.2 是否要求"必须通过官方渠道获取"？——没有这样的条款

全文逐条读完（§1 授予权利与再分发、§2 支持、§3 免责、§4 责任限制、§5 知识产权、§6 期限与终止、§7 管辖、§8 修改），**不存在任何"must obtain from Meta/official channel"或"access is non-transferable to you"之类的获取渠道限制**。协议对"Licensee"的定义只要求你因"使用或分发"而受约束：

> "By using or distributing any portion or element of the SAM Materials, you agree to be bound by this Agreement."

真正限制获取渠道的不是许可证，而是两处**非许可文本**：

> `INSTALL.md`: "⚠️ Please note that you need to **request access** on the SAM 3D Body Hugging Face repos above. Once accepted, you need to be authenticated to download the checkpoints."
>
> `INSTALL.md`: "⚠️ SAM 3D Body is available via HuggingFace globally, **except** in comprehensively sanctioned jurisdictions. Sanctioned jurisdiction will result in requests being **rejected**."

### 2.3 用第三方转载是否违反许可？——精确答案：许可证文本不直接禁止，但风险不在许可条款

分三层说清楚，避免把话说满：

1. **许可层面**：SAM License 允许再分发（§1(b)(i)），所以"从转载处取得并使用"不构成对许可条款的字面违反；你的使用行为本身会把你纳入本协议（§6 起算点为"access to the SAM Materials"）。
2. **访问控制层面**：Meta 的实际意图是通过 HF manual gate 逐人审批。转载实质上规避了这个审批，属于与权利人意愿冲突。这条不是许可条款能追责的，但它是**你为什么不该走这条路**的真正理由——不是在法庭上输，而是在学术伦理与合规记录上说不清。
3. **转载者层面**：转载者若未随附协议副本（多数转载仓库只挂 `license:other` 标签），其**自身**已违反 §1(b)(i)；你从违约方手里取得文件，provenance 不可验证（无法排除被改过的权重）。

**结论**：不建议使用第 12–14 行任何渠道。若最终确实使用（例如与合作者共享），必须满足 §1(b)(ii)：

> §1(b)(ii) "If you submit for publication the results of research you perform on, using, or otherwise in connection with SAM Materials, **you must acknowledge the use of SAM Materials in your publication.**"

即论文里必须致谢 SAM Materials 的使用——这条**无论权重从哪来都成立**。

---

## 3. 复议帖草稿（英文，未发布）

### 3.1 投递位置与现实期望

| 位置 | URL | 实测情况 |
|---|---|---|
| HF Discussions（首选） | `https://huggingface.co/facebook/sam-3d-body-dinov3/discussions/new` | 该仓库共 **84 个 discussion，其中 62 个是 access 被拒求助**，而 `repoOwner.isParticipating` 统计为 **0**——Meta 侧一次都没回 |
| GitHub issue（次选） | `https://github.com/facebookresearch/sam-3d-body/issues` | 12 个 access 相关 issue，维护者零回复；#144/#145 是提问者本人关的；#144 下唯一回复是路人中文留言"别想了，中国人拿不到申请的"（非官方，仅作现象参考） |

**因此**：发帖的价值是"合规留痕 + 万一被看到"，**不能把它当作阻塞解除手段**。同一仓库大量同质请求没人处理，说明这套流程目前事实上停摆。

### 3.2 正文（可直接粘贴，长版）

```
Title: Access rejected — request for reason and a way to re-apply (academic use, ShanghaiTech University)

Hi,

My access request for facebook/sam-3d-body-dinov3 shows "rejected by the repo's
authors", and the repo page offers no button to re-apply. I would like to know why
it was rejected and, if possible, how to submit a corrected request.

Who I am
- Hugging Face account: Azuma114514
- Affiliation: ShanghaiTech University, China (the account is already a member of
  the ShanghaiTech organization on the Hub)
- Role: student, working on monocular human motion capture for a mobile dual-arm
  robot
- Email on this account: tangzhh2022@shanghaitech.edu.cn (verified)

What I would use the checkpoints for
- SAM 3D Body as the body-feature extractor inside FlowHMR (arXiv 2610.03691),
  for offline academic evaluation of motion reconstruction on our own recordings;
- research use only: no commercial product, no redistribution of the weights,
  no public demo serving the model;
- derived results stay inside our lab, and any publication will acknowledge the
  use of SAM Materials as required by the SAM License.

Possible reasons for the rejection that I would like to confirm
1. Account handle: "Azuma114514" is a personal alias and may look non-professional.
   If that is the issue, I am happy to re-apply from an institutional account.
2. Incomplete submission: the gate renders its form only after the first click, so
   my first attempt may have been recorded with empty fields. I cannot edit or
   resubmit it from my side.
3. Requesting region: our campus network egresses through a VPN, so the request may
   have originated from an IP that looks unrelated to the stated affiliation. If the
   region is the reason, please tell me, because I have no way to change it silently.

Could you tell me which of these applies, or point me to the correct process to
re-apply? If a different account, an institutional email, or additional
documentation is required, I will provide it.

Thank you for your time.
```

### 3.3 正文（短版，HF discussion 更吃这个长度）

```
Title: Rejected access — could you tell me the reason so I can re-apply?

Hi, my request for facebook/sam-3d-body-dinov3 was rejected and there is no
re-apply button. Account: Azuma114514 (ShanghaiTech University, member of the
ShanghaiTech org; tangzhh2022@shanghaitech.edu.cn). Use: academic only — the
body-feature extractor for FlowHMR (arXiv 2610.03691), no commercial use, no
redistribution, results stay in the lab.

Three things I suspect, and I would rather ask than guess: (1) the handle
"Azuma114514" may look unprofessional — I can re-apply from an institutional
account; (2) my first form submission may have been empty because the form only
renders after the first click; (3) our campus egress is a VPN, so the request IP
may not match my stated affiliation.

Which one is it, and what is the correct way to submit a new request? Happy to
provide any documentation you need. Thank you.
```

### 3.4 发帖前的自检

- [ ] 确认 `tangzhh2022@shanghaitech.edu.cn` 是该 HF 账号的主邮箱（若不是，正文要改，否则自相矛盾）
- [ ] 决定是否公开单位（正文已公开，若不愿公开需改写"Affiliation"一行）
- [ ] 若同时投 GitHub issue，标题换成 `Access request rejected — reason and re-apply process?`，正文去掉 Markdown 标题行

---

## 4. 工程替代：能不能不等授权就跑 FlowHMR？

### 4.1 SAM 3D Body 的输出被谁消费（完整链路，带 file:line）

以下路径均相对 `/mnt/data/mocap5090/repos/FlowHMR`。

1. **代码依赖**：`flowhmr/utils/runtime_sam_features.py:21`
   `from sam_3d_body import SAM3DBodyEstimator, load_sam_3d_body`（`third_party/sam-3d-body` 当前为空目录，代码需从 GitHub 补，不 gated）
2. **权重路径硬编码**：`flowhmr/utils/runtime_sam_features.py:25-27`
   `ckpts/sam-3d-body-dinov3/model.ckpt`、`.../assets/mhr_model.pt`
3. **取 token 的方式**：`runtime_sam_features.py:61-80` 在 `model.decoder` / `model.decoder_hand` 上挂 forward hook，抓 `output[0]`（pose token）
4. **拼成 3072 维**：`runtime_sam_features.py:131-143`
   `body_token[0,0,:] ⊕ lhand_token[0,0,:] ⊕ rhand_token[0,0,:]` → 1024×3 = **3072**
5. **批量抽取**：`runtime_sam_features.py:145-172`，返回 `(N, 3072)`；`:161` 空输入也返回 `(0, 3072)`
6. **落盘缓存**：`flowhmr/pipeline/v2m_inference.py:786-812`
   `{video}_sam_tokens.npz`，命中缓存直接读
7. **形状硬校验**：`v2m_inference.py:1114` `token_dim=3072`；`:1121-1124` 不匹配直接 `raise ValueError`
8. **转成条件字典**：`v2m_inference.py:153-161` `build_feature_dict` → `{"feature": (1,T,3072), "camera_R": (1,T,9)}`
9. **进网络**：`checkpoints/flowhmr_latest/config.yml:46-48`
   `ctxt_input_dim: {camera_R: 9, feature: 3072}`、`feat_dim: 1024`
   → `flowhmr/network/hymotion_mmdit_for_v2m.py:381-392`：
   `self.ctxt_encoder = ModuleDict({k: nn.Linear(ctxt_input_dim[k], feat_dim)})`，即 **`Linear(3072 → 1024)`**
10. **其它入口同样硬要求**：`run_v2m_demo_generation.py:33-38`（预检）、`tools/web/server.py:52-53`（Web 端 GPU 预检直接点名这两个文件）

### 4.2 换成别的 body feature 行不行？——**不能**

不是"改几行"的问题，而是**条件空间不匹配**：

- FlowHMR 的 0.46B DiT 是在"3072 维 SAM3D 解码器 pose token"这个条件分布上训练的；`ctxt_encoder` 是唯一把该空间投影到 `feat_dim=1024` 的入口（`hymotion_mmdit_for_v2m.py:381-392`），它的权重已经和 SAM3D token 的统计特性绑定。
- 换成 GVHMR / HMR2.0 的输出（SMPL 参数，或它们自己的 backbone 特征），维度、语义、尺度都不同。直接塞进去有两个后果：要么形状不符（3072 硬校验，`v2m_inference.py:1121-1124` 直接抛错），要么靠 padding/截断凑到 3072 后变成 OOD 输入，DiT 生成质量会崩——**不是"略差"，是"不可用"**。
- 想真正替换，最小工作量是：改 `ctxt_input_dim` → 换掉 `ctxt_encoder`（3.1M 参数）→ **重训整个扩散模型**。这已经是一个独立研究课题，不是工程改动。此外训练数据管线本身也依赖 SAM3D 特征（`data/rendering_data/scripts/make_webdataset.py:109-142`、`configs/grpo/data.yml:12,23`、`checkpoints/flowhmr_latest/config.yml:94,126` 的 `{name}_sam3d_feat*.pt`），换特征等于重做数据集。

所以：**"用 GVHMR backbone 或 HMR2.0 替代 SAM 3D Body 喂 FlowHMR" 这条路不存在。** 明确否定，不编造折中方案。

### 4.3 但有三条真实的推进路径（不依赖授权）

| 路径 | 内容 | 代价 | 合规性 |
|---|---|---|---|
| **A. 合作者代取**（最快） | 由**已获批**的同学/合作者在自己账号下 `hf download facebook/sam-3d-body-dinov3 --local-dir ...`，再把目录拷到 `ckpts/sam-3d-body-dinov3/` | 几十分钟 | ✅ 干净。SAM License §1(b)(i) 明确允许再分发给第三方，只要随附协议副本；这不是"绕过 gate"，是"持权者行权" |
| **B. 先补不 gated 的依赖** | 从 `https://github.com/facebookresearch/MHR/releases/download/v1.2.2/assets.zip` 取 `mhr_model.pt`；从 GitHub clone `sam-3d-body` 到 `third_party/sam-3d-body`；装 `detectron2`、`MoGe`、`sam3`（`INSTALL.md` 步骤 4-6） | 1–2 小时 | ✅ 全部官方无 gate 渠道 |
| **C. 并行做对照实验** | GVHMR 已在 `/mnt/data/mocap5090/repos/GVHMR` 且环境可用；FlowHMR 论文里 GVHMR 就是最强 baseline（`checkpoints/README.md:13` 引用 82.47% vs 62.82%） | 0 | ✅ 可先出 baseline 数据，等授权到位再补 FlowHMR 侧 |

路径 B 值得**今天先做**：它不解决 `model.ckpt`，但把"拿到权重后要跑的第一公里"全部铺平，且零合规风险。

---

## 5. 可直接执行的清单

```bash
# 1) 补不 gated 的 SAM3D 代码（在 5090 上）
cd /mnt/data/mocap5090/repos/FlowHMR
git clone https://github.com/facebookresearch/sam-3d-body third_party/sam-3d-body   # 代码不 gated

# 2) 补 MHR 资产（官方 GitHub Release，无 gate）
pip install mhr
mhr-download-assets --member assets/mhr_model.pt --output mhr_model.pt
mkdir -p ckpts/sam-3d-body-dinov3/assets
mv mhr_model.pt ckpts/sam-3d-body-dinov3/assets/

# 3) 剩最后一步等人:model.ckpt + model_config.yaml
#    获批账号执行:
#    hf download facebook/sam-3d-body-dinov3 --local-dir ckpts/sam-3d-body-dinov3
```

`model_config.yaml` 同样在 gated 仓库里，别忘了它（`docs/resources.md:25` 把它们列为一组）。

---

## 6. 五句话总结

1. **最推荐**：走"合作者代取 + 自己补齐 MHR 资产"的组合——先用官方无 gate 的 `MHR/releases/download/v1.2.2/assets.zip` 和 GitHub 上的 `sam-3d-body` 代码把环境铺到只差一个文件，再请已获批的账号下载 `model.ckpt`/`model_config.yaml` 拷过来，这是 SAM License §1(b)(i) 明文允许的再分发，也是唯一能几小时内解除阻塞的路径。
2. **次选**：在 HF Discussions 发第 3.2 节的复议帖（不是 GitHub issue——12 个同类 issue 零回复、84 个 discussion 作者参与数为 0），它的作用是留痕和碰运气，同时并行用 GVHMR 出对照 baseline 保持项目推进。
3. **被否决**：`hf-mirror.com`（实测 308 跳回 HF 后仍是 401）、`ai.meta.com` 的"Download"按钮（href 回指 GitHub，仓库无权重）、`dl.fbaipublicfiles.com`（403 且无法证实存在）、GitHub Releases（API 返回 `[]`，从未发过）。
4. **被否决（合规原因）**：`Comfy-Org/sam-3d-body`、`jetjodh/...`、`Blendcap/...`、`apozz/...` 等第三方转载——许可文本虽允许再分发，但转载者多半未随附协议、provenance 不可验证，实质是规避 manual gate，学术用途上说不清。
5. **工程上不能替代**：FlowHMR 的条件输入是 `Linear(3072→1024)`（`hymotion_mmdit_for_v2m.py:385`），3072 维 = SAM3D 的 body 1024 + 左右手各 1024 个解码器 token，与 checkpoint 权重耦合，换 GVHMR/HMR2.0 特征必须重训整个扩散模型和数据集，因此"换个 backbone 就能跑"不成立——`model.ckpt` 是不可绕过的硬依赖。
