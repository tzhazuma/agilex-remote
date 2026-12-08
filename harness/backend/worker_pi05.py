#!/usr/bin/env python3
"""vla worker: pi0.5 (pi05_base) 常驻推理，stdin/stdout 逐行 JSON 协议。

只在 stdout 输出 JSON 事件，其它日志走 stderr。
启动即加载权重并做一次 warmup（含 jit 编译），然后发 {"event":"ready"}。
"""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import time

import numpy as np

HOME = os.path.expanduser("~")
CKPT = os.path.join(HOME, "agilex-experiments/pi05/models/pi05_base/params")
DEFAULT_IMAGE = os.path.join(HOME, "agilex-experiments/pi05/images/cam0.jpg")
HORIZON = 50
ACTION_DIM = 32
NUM_STEPS = 10
DEFAULT_PROMPT = "pick up the board"


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def say(msg: str) -> None:
    print(f"[vla] {msg}", file=sys.stderr, flush=True)


def to_array(image_b64: str | None):
    from PIL import Image

    if image_b64:
        raw = base64.b64decode(image_b64)
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        src = "request"
    else:
        img = Image.open(DEFAULT_IMAGE).convert("RGB")
        src = "default_local"
    arr = np.asarray(img, dtype=np.float32) / 127.5 - 1.0
    return arr, src


def main() -> None:
    t_all = time.perf_counter()

    import jax
    from openpi.models import model as _model
    from openpi.models import pi0_config
    from openpi.models.tokenizer import PaligemmaTokenizer
    from openpi.shared import nnx_utils

    say(f"jax {jax.__version__} devices {jax.local_devices()}")

    t0 = time.perf_counter()
    cfg = pi0_config.Pi0Config(pi05=True, action_dim=ACTION_DIM, action_horizon=HORIZON)
    params = _model.restore_params(CKPT, restore_type=np.ndarray, dtype=jax.numpy.bfloat16)
    say(f"restore_params {time.perf_counter() - t0:.1f}s")

    t0 = time.perf_counter()
    model = cfg.load(params)
    tok = PaligemmaTokenizer(max_len=cfg.max_token_len)
    sample_fn = nnx_utils.module_jit(model.sample_actions)
    say(f"cfg.load {time.perf_counter() - t0:.1f}s")

    def build_obs(image_b64, prompt):
        img, src = to_array(image_b64)
        state = np.zeros((1, ACTION_DIM), np.float32)
        tokens, mask = tok.tokenize(prompt or DEFAULT_PROMPT, state=state[0])
        images = {
            # 单路图像复制到三个视角：真实部署必须给三路相机
            "base_0_rgb": img[None],
            "left_wrist_0_rgb": img[None],
            "right_wrist_0_rgb": img[None],
        }
        obs = _model.Observation(
            images=images,
            image_masks={k: np.array([True]) for k in images},
            state=state,
            tokenized_prompt=tokens[None],
            tokenized_prompt_mask=mask[None],
        )
        return obs, src

    say("warmup (jit compile)")
    t0 = time.perf_counter()
    obs, _ = build_obs(None, DEFAULT_PROMPT)
    a = sample_fn(jax.random.key(0), obs, num_steps=NUM_STEPS)
    jax.block_until_ready(a)
    say(f"warmup {time.perf_counter() - t0:.1f}s shape {np.asarray(a).shape}")

    emit(
        {
            "event": "ready",
            "detail": f"load_total_s={time.perf_counter() - t_all:.1f}",
        }
    )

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
            obs, src = build_obs(req.get("image_b64"), prompt)
            t0 = time.perf_counter()
            action = sample_fn(jax.random.key(0), obs, num_steps=NUM_STEPS)
            jax.block_until_ready(action)
            infer_ms = (time.perf_counter() - t0) * 1000.0
            arr = np.asarray(action)
            mem = jax.local_devices()[0].memory_stats() or {}
            emit(
                {
                    "id": rid,
                    "ok": True,
                    "infer_ms": round(infer_ms, 1),
                    "result": {
                        "action_shape": list(arr.shape),
                        "horizon": int(arr.shape[1]),
                        "sample": np.round(arr[0, :3, :3], 5).tolist(),
                        "finite": bool(np.isfinite(arr).all()),
                        "image_source": src,
                        "prompt_echo": prompt,
                        "num_steps": NUM_STEPS,
                        "peak_bytes_in_use": mem.get("peak_bytes_in_use"),
                    },
                }
            )
        except Exception as exc:  # noqa: BLE001
            say(f"infer failed: {exc!r}")
            emit({"id": rid, "ok": False, "error": f"{type(exc).__name__}: {exc}"})


if __name__ == "__main__":
    main()
