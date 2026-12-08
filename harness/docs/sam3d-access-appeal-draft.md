# SAM 3D Body 访问申请复议 — 草稿（未发布）

> 用途：在 `facebook/sam-3d-body-dinov3` 的 Discussions 发帖，或在 GitHub 仓库提 issue。
> 发布前请你自己过一遍：这是以你的 HF 账号（`Azuma114514`）公开发帖。
> 需要改的地方：日期、导师姓名（如有）、以及是否愿意公开单位。

---

## 建议发布位置（按优先级）

1. **HF 模型页 Discussions**（最贴近审核人）
   `https://huggingface.co/facebook/sam-3d-body-dinov3/discussions/new`
   标题建议：`Access request rejected — would like to re-apply (academic, ShanghaiTech University)`

2. **GitHub issue**（如果 Discussions 一周内无回应）
   `https://github.com/facebookresearch/sam-3d-body/issues`（先搜 `access` 看是否已有模板）

---

## 帖子正文（英文，可直接用）

```
Title: Access request rejected — would like to re-apply (academic use, ShanghaiTech University)

Hi,

My access request for facebook/sam-3d-body-dinov3 (and sam-3d-body-vith) shows
"rejected by the repo's authors". I would like to understand what was wrong with
the request and, if possible, re-apply.

Who I am:
- HF account: Azuma114514 (display name: Zhi Hao Tang)
- Affiliation: ShanghaiTech University, China
- Role: student
- Primary email on this account: tangzhh2022@shanghaitech.edu.cn (verified)

What I intend to use the checkpoints for:
- academic research on monocular human motion capture for a mobile dual-arm
  robot (AgileX Tracer + 2x Piper);
- SAM 3D Body would serve as the body-feature extractor inside FlowHMR
  (arXiv 2610.03691) for offline evaluation, not for any commercial product;
- no redistribution of weights; results stay inside our lab.

Possible reasons for the rejection I would like to check with you:
1. the account handle (Azuma114514) may look non-professional — if that is the
   issue I can re-apply from an institutional account;
2. my first form submission may have been incomplete (the gate renders the form
   after the first click, so the first attempt may have been recorded with empty
   fields);
3. if the rejection is due to the region of the requesting IP, please let me know,
   since our campus network routes through a VPN.

Could you tell me which of these applies, or point me to the correct process to
re-apply? If a different account or additional documentation is required, I am
happy to provide it.

Thank you for your time.
```

---

## 如果对方要求补充材料，准备这些

| 材料 | 现状 |
|---|---|
| 学校邮箱（已验证） | ✅ `tangzhh2022@shanghaitech.edu.cn` |
| HF 组织归属 | ✅ 已在 `ShanghaiTech` 组织内 |
| 用途说明 | ✅ 上面正文已写 |
| 导师/实验室主页（可选，加分） | ❓ 需要你补 |
| 机构邮箱重开账号（备选） | 可注册 `zhihao-tang-shtech` 之类，用同一学校邮箱 |

## 备选方案（不依赖复议）

- **C 找同学代下**：已有权限的账号执行
  `hf download facebook/sam-3d-body-dinov3 --local-dir ...`，再把目录拷到
  `/mnt/data/mocap5090/repos/FlowHMR/ckpts/sam-3d-body-dinov3`。
  这是最快路径，且不涉及任何绕过授权。
- **D 先不用**：GVHMR 已可用，FlowHMR 仅作质量对照。
