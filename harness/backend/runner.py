#!/usr/bin/env python3
"""Minimal transformer VLM runner used by backend/model_server.py --plugin.

Reads the base64 image on stdin, writes one JSON result object to stdout.
Never imported by the server; it is only executed in a separate interpreter
(a venv with torch/transformers), so a missing dependency here cannot take
the server down.
"""
import argparse
import base64
import io
import json
import re
import sys

PROMPTS = {
    "board_visible": (
        "Look at the image. Is a rectangular board/panel visible? Answer only "
        "with JSON: {\"present\": true|false, \"bbox\": [x1,y1,x2,y2] normalized "
        "to 0..1, \"bearing\": \"left\"|\"center\"|\"right\", \"confidence\": 0..1}. "
        "Never give distances or metric units."),
    "person_present": (
        "Look at the image. Is a person visible? Answer only with JSON: "
        "{\"present\": true|false, \"bbox\": [x1,y1,x2,y2], \"bearing\": "
        "\"left\"|\"center\"|\"right\", \"confidence\": 0..1}. No distances."),
    "scene_summary": (
        "Describe the scene in one short Chinese sentence. Answer only with JSON: "
        "{\"summary\": str, \"bbox\": [x1,y1,x2,y2] of the main region, "
        "\"bearing\": \"left\"|\"center\"|\"right\", \"confidence\": 0..1}. "
        "No distances, no metric units."),
}


def fail(message, code=2):
    sys.stderr.write(message + "\n")
    sys.exit(code)


def extract_json(text):
    text = text.strip()
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        fail("model output contains no JSON object: %r" % text[:200])
    try:
        return json.loads(match.group(0))
    except Exception as exc:
        fail("model output JSON is invalid: %r (%s)" % (match.group(0)[:200], exc))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--task", required=True, choices=sorted(PROMPTS))
    args = ap.parse_args()

    try:
        import torch
        from PIL import Image
        from transformers import AutoModelForImageTextToText, AutoProcessor
    except Exception as exc:
        fail("missing inference dependency: %s (install backend/requirements.txt)" % exc)

    image_b64 = sys.stdin.read().strip()
    try:
        image = Image.open(io.BytesIO(base64.b64decode(image_b64))).convert("RGB")
    except Exception as exc:
        fail("cannot decode input image: %s" % exc)

    try:
        processor = AutoProcessor.from_pretrained(args.model)
        model = AutoModelForImageTextToText.from_pretrained(
            args.model, torch_dtype="auto", device_map="auto")
        messages = [{"role": "user", "content": [
            {"type": "image"},
            {"type": "text", "text": PROMPTS[args.task]},
        ]}]
        prompt = processor.apply_chat_template(messages, add_generation_prompt=True)
        inputs = processor(text=prompt, images=[image], return_tensors="pt").to(model.device)
        with torch.no_grad():
            out = model.generate(**inputs, max_new_tokens=128, do_sample=False)
        text = processor.batch_decode(
            out[:, inputs["input_ids"].shape[1]:], skip_special_tokens=True)[0]
    except Exception as exc:
        fail("inference failed: %s" % exc)

    json.dump(extract_json(text), sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()
