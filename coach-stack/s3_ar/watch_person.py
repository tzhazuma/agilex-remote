#!/usr/bin/env python3
"""Person watcher: poll the left wrist camera; the moment a person appears,
run the full offline rehearsal (rehearse.py --live) and save the report.

Read-only: frame grabs + pose inference + rehearsal are all zero-motion.
Stops after MAX_S seconds or after N reports, whichever comes first.

Usage (on the robot):
    nohup ./venv/bin/python watch_person.py > watch_person.log 2>&1 &
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "venv", "bin", "python")
POSE = os.path.join(HERE, "pose_infer.py")
REHEARSE = os.path.join(HERE, "rehearse.py")
FRAME_URL = "http://127.0.0.1:8765/frame?cam=2"
# global third-person view: the remote server's RealSense hub (cam12).
# Do NOT read /dev/video8 directly - agilex-remote's ffmpeg holds it exclusively.
ROOM_URL = "http://127.0.0.1:8765/frame?cam=12"
OUT_DIR = os.path.join(HERE, "runs")
LOCK = os.path.join(HERE, "watch_person.lock")
POLL_S = 5.0
MAX_S = 2 * 3600.0
MAX_REPORTS = 3          # stop after this many successful person reports
MIN_SCORE = 0.45         # person box score needed to trigger
COOLDOWN_S = 120.0       # min gap between reports (person may hold a pose)


def log(msg):
    print(time.strftime("[%H:%M:%S]"), msg, flush=True)


def grab(path, url):
    data = urllib.request.urlopen(url, timeout=30).read()
    if not data.startswith(b"\xff\xd8"):
        return False
    with open(path, "wb") as f:
        f.write(data)
    return True


def people_in(image):
    p = subprocess.run([PY, POSE, image], capture_output=True, timeout=120)
    if p.returncode != 0:
        return []
    try:
        return json.loads(p.stdout.decode()).get("people", [])
    except Exception:
        return []


def main():
    if os.path.exists(LOCK):
        log("lock exists, another watcher running - exit")
        return 1
    open(LOCK, "w").write(str(os.getpid()))
    os.makedirs(OUT_DIR, exist_ok=True)
    t0 = time.time()
    reports = 0
    last_report = 0.0
    tmp = os.path.join(OUT_DIR, "_watch_frame.jpg")
    tmp_room = os.path.join(OUT_DIR, "_watch_room.jpg")
    room_state = None  # None=unknown, False=empty, (score)=person present
    log("watcher started (poll %.0fs, max %.0fh)" % (POLL_S, MAX_S / 3600))
    try:
        while time.time() - t0 < MAX_S and reports < MAX_REPORTS:
            # --- global room view: log presence transitions only ---
            try:
                if grab(tmp_room, ROOM_URL):
                    rs_people = people_in(tmp_room)
                    best = max((float(p.get("score", 0)) for p in rs_people),
                               default=0.0)
                    new_state = round(best, 2) if best >= MIN_SCORE else False
                    if new_state != room_state:
                        room_state = new_state
                        log("room: %s" % (("person present (score %.2f)" % new_state)
                                          if new_state else "empty"))
            except Exception as exc:
                log("room poll error: %r" % (exc,))
            try:
                if not grab(tmp, FRAME_URL):
                    time.sleep(POLL_S)
                    continue
                ps = people_in(tmp)
            except Exception as exc:
                log("poll error: %r" % (exc,))
                time.sleep(POLL_S)
                continue
            good = [p for p in ps if float(p.get("score", 0)) >= MIN_SCORE]
            if not good:
                time.sleep(POLL_S)
                continue
            if time.time() - last_report < COOLDOWN_S:
                time.sleep(POLL_S)
                continue
            ts = time.strftime("%Y%m%d_%H%M%S")
            log("person detected (score %.2f) - running rehearsal" % good[0]["score"])
            out_json = os.path.join(OUT_DIR, "rehearse_live_%s.json" % ts)
            kept = os.path.join(OUT_DIR, "frame_%s.jpg" % ts)
            try:
                os.replace(tmp, kept)
            except OSError:
                kept = tmp
            try:
                p = subprocess.run(
                    [PY, REHEARSE, "--live", "--arm", "left", "--out", out_json],
                    capture_output=True, timeout=300)
            except Exception as exc:
                log("rehearse exception: %r" % (exc,))
                time.sleep(POLL_S)
                continue
            if p.returncode == 0 and os.path.exists(out_json):
                rep = json.loads(open(out_json, encoding="utf-8").read())
                log("report saved: %s verdict=%s" % (out_json, rep.get("verdict")))
                reports += 1
                last_report = time.time()
            else:
                log("rehearse failed: %s" % p.stderr.decode()[-200:])
                time.sleep(POLL_S)
    finally:
        try:
            os.remove(LOCK)
        except OSError:
            pass
    log("watcher done (%d reports)" % reports)
    return 0


if __name__ == "__main__":
    sys.exit(main())
