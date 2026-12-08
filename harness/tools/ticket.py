#!/usr/bin/env python3
"""One-shot operator tickets for ticket_required skills (RoboAgentLab-style
single-use confirmation, adapted for this project).

A ticket is a small JSON file in TICKET_DIR:
  {"ticket": "T-...", "skill": "point_at", "issued_by": ...,
   "issued_at": ..., "expires_at": ..., "consumed_at": null}

Consume is atomic (os.replace) and one-time. The directory is a process
boundary, not a security boundary - the real boundary is the physical
E-STOP. Ticket files must live on the operator's own machine.

CLI:
  python tools/ticket.py issue --skill point_at --ttl 300 [--by tzh]
  python tools/ticket.py list
"""
import argparse
import json
import os
import secrets
import time

TICKET_DIR = os.environ.get(
    "KIMI_TICKET_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tickets"))
TTL_DEFAULT = 300.0


def _path(tid):
    return os.path.join(TICKET_DIR, tid + ".json")


def issue(skill, ttl=TTL_DEFAULT, by="operator"):
    os.makedirs(TICKET_DIR, exist_ok=True)
    tid = "T-" + time.strftime("%Y%m%d") + "-" + secrets.token_hex(3).upper()
    rec = {"ticket": tid, "skill": skill, "issued_by": by,
           "issued_at": time.time(), "expires_at": time.time() + ttl,
           "consumed_at": None}
    fd, tmp = os.path.splitext(_path(tid))[0], None
    p = _path(tid)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=1)
    os.replace(p + ".tmp", p)
    return rec


def consume(tid, skill):
    """Atomic one-time consume. Returns (ok, reason)."""
    if not tid:
        return False, "no ticket presented"
    p = _path(str(tid))
    try:
        with open(p, encoding="utf-8") as f:
            rec = json.load(f)
    except FileNotFoundError:
        return False, "unknown ticket"
    except Exception as exc:
        return False, "unreadable ticket: %r" % exc
    if rec.get("consumed_at"):
        return False, "ticket already consumed"
    if time.time() > float(rec.get("expires_at", 0)):
        return False, "ticket expired"
    if rec.get("skill") != skill:
        return False, "ticket skill mismatch (%s != %s)" % (rec.get("skill"), skill)
    rec["consumed_at"] = time.time()
    tmp = p + ".consume"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False)
    os.replace(tmp, p)   # atomic; a race loser re-reads consumed_at
    return True, "ok"


def list_all():
    os.makedirs(TICKET_DIR, exist_ok=True)
    out = []
    for n in sorted(os.listdir(TICKET_DIR)):
        if n.endswith(".json"):
            with open(os.path.join(TICKET_DIR, n), encoding="utf-8") as f:
                out.append(json.load(f))
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("issue")
    i.add_argument("--skill", required=True)
    i.add_argument("--ttl", type=float, default=TTL_DEFAULT)
    i.add_argument("--by", default="operator")
    sub.add_parser("list")
    a = ap.parse_args()
    if a.cmd == "issue":
        print(json.dumps(issue(a.skill, a.ttl, a.by), ensure_ascii=False, indent=1))
    else:
        for rec in list_all():
            print(json.dumps(rec, ensure_ascii=False))
