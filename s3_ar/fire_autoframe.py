#!/usr/bin/env python3
"""One-shot trigger: wait until a person is stably visible in BOTH the room
view (cam12) and the wrist view (cam2), then run auto_frame.py --execute once.
Exits after the first completed autoframe run (success or abort).
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "venv", "bin", "python")
MAX_WAIT_S = 15 * 60
STABLE = 3          # consecutive hits on both cameras before firing
MIN_SCORE = 0.45
ROOM_URL = "http://127.0.0.1:8765/frame?cam=12"
WRIST_URL = "http://127.0.0.1:8765/frame?cam=2"


def log(msg):
    print(time.strftime("[%H:%M:%S]"), msg, flush=True)


def grab(url, path):
    data = urllib.request.urlopen(url, timeout=30).read()
    if not data.startswith(b"\xff\xd8"):
        return False
    open(path, "wb").write(data)
    return True


def people(image):
    p = subprocess.run([PY, os.path.join(HERE, "pose_infer.py"), image],
                       capture_output=True, timeout=120)
    if p.returncode != 0:
        return []
    try:
        return json.loads(p.stdout.decode()).get("people", [])
    except Exception:
        return []


def main():
    t0 = time.time()
    hits = 0
    tmp_r = "/tmp/trigger_room.jpg"
    tmp_w = "/tmp/trigger_wrist.jpg"
    log("trigger armed (max %.0f min)" % (MAX_WAIT_S / 60))
    while time.time() - t0 < MAX_WAIT_S:
        try:
            if not grab(ROOM_URL, tmp_r):
                time.sleep(3)
                continue
            rs = max((float(p.get("score", 0)) for p in people(tmp_r)), default=0.0)
            if rs < MIN_SCORE:
                hits = 0
                time.sleep(3)
                continue
            if not grab(WRIST_URL, tmp_w):
                time.sleep(3)
                continue
            ws = max((float(p.get("score", 0)) for p in people(tmp_w)), default=0.0)
            if ws >= MIN_SCORE:
                hits += 1
            else:
                hits = 0
            if hits >= STABLE:
                log("person stable on both views (room %.2f wrist %.2f) - firing frame_servo --execute"
                    % (rs, ws))
                p = subprocess.run([PY, os.path.join(HERE, "frame_servo.py"),
                                    "--execute"],
                                   capture_output=True, timeout=600)
                out = p.stdout.decode()
                for line in out.splitlines():
                    log("  | " + line)
                if p.returncode != 0:
                    log("auto_frame rc=%d: %s" % (p.returncode, p.stderr.decode()[-300:]))
                log("trigger done")
                return 0
            time.sleep(3)
        except Exception as exc:
            log("poll error: %r" % (exc,))
            time.sleep(3)
    log("timed out waiting for a stable person")
    return 1


if __name__ == "__main__":
    sys.exit(main())
