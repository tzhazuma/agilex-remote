import py_compile

p = "/home/agilex/tpose_assist/kimi_harness/skills_person.py"
src = open(p, encoding="utf-8").read()

func = '''
def skill_rehearse(out_dir, args):
    """Offline rehearsal of the whole coach chain: person -> posture metrics ->
    metric 3D -> pointing pose + safety gate -> guard/point/hold/return shadow
    trajectory. Reports what the robot WOULD do. Read-only, no motion.

    Default is live mode: grabs the current wrist frame via /frame and computes
    the camera pose from /state joints + FK + hand-eye. Give image_path (+
    groundtruth for AR composites) to score a recorded frame instead.
    """
    import subprocess
    arm = str(args.get("arm", "left"))
    if arm not in ("left", "right"):
        return {"ok": False, "error": "arm must be left or right"}
    py = os.path.join(POSE_RUNTIME, "venv", "bin", "python")
    script = os.path.join(POSE_RUNTIME, "rehearse.py")
    if not (os.path.exists(py) and os.path.exists(script)):
        return {"ok": False, "error": "rehearse runtime not installed at %s" % POSE_RUNTIME}
    cmd = [py, script, "--arm", arm]
    image_path = args.get("image_path")
    if image_path:
        if not os.path.exists(str(image_path)):
            return {"ok": False, "error": "image not found: %s" % image_path}
        cmd += ["--image", str(image_path)]
        gt = args.get("groundtruth")
        if gt:
            cmd += ["--groundtruth", str(gt)]
    else:
        cmd += ["--live"]
    out_json = os.path.join(out_dir, "rehearse_report.json")
    cmd += ["--out", out_json]
    t0 = time.time()
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=180)
    except Exception as exc:
        return {"ok": False, "error": "rehearse failed: %r" % (exc,)}
    if proc.returncode != 0:
        return {"ok": False, "error": "rehearse exited %d: %s"
                % (proc.returncode, proc.stderr.decode()[-300:])}
    try:
        rep = json.loads(proc.stdout.decode())
    except Exception:
        rep = {"ok": True, "note": "non-json stdout",
               "stdout_tail": proc.stdout.decode()[-500:]}
    rep["elapsed_s"] = round(time.time() - t0, 3)
    rep["motion_performed"] = False
    _write(out_dir, "rehearse.json", rep)
    return rep


'''

anchor = "READ_ONLY = {"
assert anchor in src, "anchor not found"
assert "def skill_rehearse" not in src, "already patched"
src = src.replace(anchor, func + anchor, 1)
old = '"person_3d": skill_person_3d}'
assert old in src, "dict tail not found"
src = src.replace(old, '"person_3d": skill_person_3d,\n             "rehearse": skill_rehearse}', 1)
open(p, "w", encoding="utf-8").write(src)
py_compile.compile(p, doraise=True)
print("skills_person.py patched + compiles")
