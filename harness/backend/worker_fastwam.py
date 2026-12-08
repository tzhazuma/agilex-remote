#!/usr/bin/env python3
"""world worker: FastWAM (libero_uncond_2cam224) 常驻推理。

只在 stdout 输出 JSON 事件，其它日志走 stderr。
文本 prompt 用预先编码好的 T5 context 缓存（out/round2/text_contexts/contexts.pt）；
缓存里没有的 prompt 用按 prompt 哈希播种的随机 context 顶替，并在结果里标注
context_source，不假装做了真正的文本编码。
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import sys
import time

import numpy as np
import torch
from PIL import Image

HOME = os.path.expanduser("~")
FW = os.path.join(HOME, "agilex-experiments/fastwam")
CONFIG_DIR = os.path.join(FW, "FastWAM/configs")
CKPT = os.path.join(FW, "checkpoints/libero_uncond_2cam224.pt")
CONTEXTS = os.path.join(FW, "out/round2/text_contexts/contexts.pt")
DEFAULT_IMAGE = os.path.join(FW, "round2/images/baseline_cam0.jpg")
HORIZON = 32
STEPS = 10
SEED = 42
DEFAULT_PROMPT = "pick up the board"


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def say(msg: str) -> None:
    print(f"[world] {msg}", file=sys.stderr, flush=True)


def main() -> None:
    t_all = time.perf_counter()

    from hydra import compose, initialize_config_dir
    from hydra.utils import instantiate

    with initialize_config_dir(config_dir=CONFIG_DIR, version_base="1.3"):
        cfg = compose(
            config_name="sim_libero.yaml",
            overrides=[
                "task=libero_uncond_2cam224_1e-4",
                f"ckpt={CKPT}",
                "model.load_text_encoder=false",
                "model.redirect_common_files=false",
                "model.skip_dit_load_from_pretrain=true",
                "model.action_dit_pretrained_path=null",
                "EVALUATION.device=cuda",
            ],
        )

    device = torch.device("cuda:0")
    torch.cuda.set_device(device)
    say(f"gpu={torch.cuda.get_device_name(device)}")

    t0 = time.perf_counter()
    model = instantiate(cfg.model, model_dtype=torch.bfloat16, device=str(device))
    model.load_checkpoint(CKPT)
    model.eval()
    say(f"load_checkpoint {time.perf_counter() - t0:.1f}s")

    height, width = (int(v) for v in cfg.data.train.video_size)
    proprio_dim = int(cfg.data.train.processor.proprio_output_dim)
    context_len = int(cfg.data.train.context_len)
    text_dim = int(model.text_dim)
    say(f"video=({height},{width}) proprio={proprio_dim} ctx={context_len}x{text_dim}")

    cache = {}
    if os.path.exists(CONTEXTS):
        payload = torch.load(CONTEXTS, map_location="cpu")
        for key, value in payload.items():
            cache[key] = (
                value["context"].to(device=device, dtype=torch.bfloat16),
                value["context_mask"].to(device=device, dtype=torch.bool),
            )
        say(f"cached prompts: {list(cache)}")

    def get_context(prompt: str):
        if prompt in cache:
            return cache[prompt], "t5_cached"
        seed = int(hashlib.md5(prompt.encode("utf-8")).hexdigest()[:8], 16)
        gen = torch.Generator().manual_seed(seed)
        ctx = torch.randn(1, context_len, text_dim, generator=gen).to(
            device=device, dtype=torch.bfloat16
        )
        mask = torch.ones(1, context_len, dtype=torch.bool, device=device)
        return (ctx, mask), "random_unencoded_prompt"

    def load_image(image_b64):
        if image_b64:
            img = Image.open(io.BytesIO(base64.b64decode(image_b64))).convert("RGB")
            src = "request"
        else:
            img = Image.open(DEFAULT_IMAGE).convert("RGB")
            src = "default_local"
        half = img.resize((width // 2, height), Image.BICUBIC)
        arr = np.asarray(half, dtype=np.float32) / 127.5 - 1.0
        t = torch.from_numpy(arr).permute(2, 0, 1)
        # 单路图像同时充当 cam0 与 cam2；真实部署需要两路相机
        return torch.cat([t, t], dim=2).unsqueeze(0), src

    proprio = torch.zeros(1, proprio_dim, device=device, dtype=torch.bfloat16)

    say("warmup")
    t0 = time.perf_counter()
    warm_img, _ = load_image(None)
    warm_ctx, _ = get_context(DEFAULT_PROMPT)
    with torch.no_grad():
        model.infer_action(
            prompt=None,
            input_image=warm_img.to(device=device, dtype=torch.bfloat16),
            action_horizon=HORIZON,
            proprio=proprio,
            context=warm_ctx[0],
            context_mask=warm_ctx[1],
            num_inference_steps=STEPS,
            seed=SEED,
            rand_device="cpu",
            compile_action_infer=False,
        )
    torch.cuda.synchronize(device)
    say(f"warmup {time.perf_counter() - t0:.1f}s")

    emit({"event": "ready", "detail": f"load_total_s={time.perf_counter() - t_all:.1f}"})

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            emit({"id": None, "ok": False, "error": "bad json"})
            continue
        rid = req.get("id")
        try:
            prompt = req.get("prompt") or DEFAULT_PROMPT
            image, src = load_image(req.get("image_b64"))
            (ctx, mask), ctx_src = get_context(prompt)
            torch.cuda.synchronize(device)
            torch.cuda.reset_peak_memory_stats(device)
            t0 = time.perf_counter()
            with torch.no_grad():
                out = model.infer_action(
                    prompt=None,
                    input_image=image.to(device=device, dtype=torch.bfloat16),
                    action_horizon=HORIZON,
                    proprio=proprio,
                    context=ctx,
                    context_mask=mask,
                    num_inference_steps=STEPS,
                    seed=SEED,
                    rand_device="cpu",
                    compile_action_infer=False,
                )
            torch.cuda.synchronize(device)
            infer_ms = (time.perf_counter() - t0) * 1000.0
            action = out["action"].detach().float().cpu()
            emit(
                {
                    "id": rid,
                    "ok": True,
                    "infer_ms": round(infer_ms, 1),
                    "result": {
                        "action_shape": list(action.shape),
                        "sample": np.round(action[:3].numpy(), 5).tolist(),
                        "prompt_echo": prompt,
                        "finite": bool(torch.isfinite(action).all().item()),
                        "image_source": src,
                        "context_source": ctx_src,
                        "num_inference_steps": STEPS,
                        "seed": SEED,
                        "peak_allocated_gib": round(
                            torch.cuda.max_memory_allocated(device) / 1024**3, 2
                        ),
                    },
                }
            )
        except Exception as exc:  # noqa: BLE001
            say(f"infer failed: {exc!r}")
            emit({"id": rid, "ok": False, "error": f"{type(exc).__name__}: {exc}"})


if __name__ == "__main__":
    main()
