#!/usr/bin/env python3
"""2D human pose inference on the robot (CPU).

Runs the official MMPose ONNX exports through rtmlib:
  YOLOX-s  -> person boxes
  RTMPose-m -> 17 COCO body7 keypoints per box

Reads one image path (or a JPEG on stdin), writes one JSON object on stdout.
Pure read-only: no camera, no robot, no network.

Models live under ../models/ (downloaded on the robot only; see
pose_runtime/README for the exact sources and licences).
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
MODEL_ROOT = os.environ.get("POSE_MODELS", os.path.join(HERE, "models"))

RTMPOSE_ONNX = os.path.join(
    MODEL_ROOT,
    "rtmpose-m_simcc-body7_pt-body7_420e-256x192-e48f03d0_20230504",
    "20230831", "rtmpose_onnx",
    "rtmpose-m_simcc-body7_pt-body7_420e-256x192-e48f03d0_20230504", "end2end.onnx")
YOLOX_ONNX = os.path.join(
    MODEL_ROOT,
    "yolox_s_8xb8-300e_humanart-3ef259a7",
    "20230928", "yolox_onnx",
    "yolox_s_8xb8-300e_humanart-3ef259a7", "end2end.onnx")

COCO17 = ["nose", "left_eye", "right_eye", "left_ear", "right_ear",
          "left_shoulder", "right_shoulder", "left_elbow", "right_elbow",
          "left_wrist", "right_wrist", "left_hip", "right_hip",
          "left_knee", "right_knee", "left_ankle", "right_ankle"]

# joints we actually care about for the fitness-coach task
FITNESS_JOINTS = ["left_shoulder", "right_shoulder", "left_elbow", "right_elbow",
                   "left_wrist", "right_wrist", "left_hip", "right_hip",
                   "left_knee", "right_knee", "left_ankle", "right_ankle"]


def load_models():
    # rtmlib prints "load ... with onnxruntime backend" to stdout; keep stdout
    # clean so the caller can parse the JSON directly.
    import contextlib
    from rtmlib import RTMPose, YOLOX
    missing = [p for p in (RTMPOSE_ONNX, YOLOX_ONNX) if not os.path.exists(p)]
    if missing:
        raise SystemExit("missing model files: %s" % missing)
    with contextlib.redirect_stdout(sys.stderr):
        det = YOLOX(onnx_model=YOLOX_ONNX)
        pose = RTMPose(onnx_model=RTMPOSE_ONNX)
    return det, pose


def read_image(path):
    import cv2
    if path and path != "-":
        data = open(path, "rb").read()
    else:
        data = sys.stdin.buffer.read()
    buf = np.frombuffer(data, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise SystemExit("could not decode image")
    return img


import numpy as np  # noqa: E402  (after read_image definition for clarity)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("image", nargs="?", default="-", help="image path, or - for stdin")
    ap.add_argument("--score-thr", type=float, default=0.30)
    ap.add_argument("--min-box", type=int, default=64)
    args = ap.parse_args()

    t0 = time.time()
    img = read_image(args.image)
    det, pose = load_models()
    t_load = time.time() - t0

    # YOLOX end2end ONNX: outputs are 'dets' (N,5 = x1,y1,x2,y2,score) and
    # 'labels' (N,).  rtmlib's __call__ drops the scores, so read the raw
    # session outputs and undo the letterbox scaling ourselves.
    t1 = time.time()
    padded, ratio = det.preprocess(img)
    outs = det.inference(padded)
    dets = np.asarray(outs[0]).reshape(-1, 5).astype(float)
    labels = np.asarray(outs[1]).reshape(-1)
    dets[:, :4] /= ratio          # letterbox: uniform scale, pad at bottom/right
    t_det = time.time() - t1
    boxes = []
    for d, lab in zip(dets, labels):
        x1, y1, x2, y2, score = [float(v) for v in d]
        if int(lab) != 0:         # class 0 == person
            continue
        if score < args.score_thr:
            continue
        if (x2 - x1) < args.min_box or (y2 - y1) < args.min_box:
            continue
        boxes.append([x1, y1, x2, y2, score])
    boxes_np = np.asarray(boxes, dtype=np.float32).reshape(-1, 5)

    people = []
    t2 = time.time()
    if len(boxes_np):
        # rtmlib's RTMPose wants a list of 4-element boxes (x1,y1,x2,y2)
        kps, kscores = pose(img, bboxes=boxes_np[:, :4].tolist())
        t_pose = time.time() - t2
        for i in range(len(boxes_np)):
            # rtmlib returns (x, y) positions and scores separately
            kp = np.asarray(kps[i], dtype=float).reshape(-1, 2)
            sc = np.asarray(kscores[i], dtype=float).reshape(-1)
            pts = {}
            for j, name in enumerate(COCO17[:kp.shape[0]]):
                pts[name] = {"x": round(float(kp[j][0]), 2),
                             "y": round(float(kp[j][1]), 2),
                             "score": round(float(sc[j]), 4)}
            people.append({
                "box": [round(float(v), 2) for v in boxes_np[i][:4]],
                "score": round(float(boxes_np[i][4]), 4),
                "keypoints": pts,
                "fitness_joints": {n: pts[n] for n in FITNESS_JOINTS if n in pts},
                "mean_joint_score": round(float(np.mean(sc[:kp.shape[0]])), 4),
            })
    else:
        t_pose = 0.0

    out = {
        "ok": True,
        "image_size": [int(img.shape[1]), int(img.shape[0])],
        "people": people,
        "count": len(people),
        "timing_s": {"model_load": round(t_load, 3), "detect": round(t_det, 3),
                     "pose": round(t_pose, 3), "total": round(time.time() - t0, 3)},
        "models": {"rtmpose": os.path.basename(RTMPOSE_ONNX), "yolox": os.path.basename(YOLOX_ONNX)},
        "keypoint_set": "coco17_body7",
    }
    print(json.dumps(out, ensure_ascii=False, default=float))


if __name__ == "__main__":
    main()
