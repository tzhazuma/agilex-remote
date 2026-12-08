#!/usr/bin/env python3
"""Merge catalog fragments into catalog.json (idempotent).

`catalog.json` is the single source of truth the bridge reads. Sibling work
packages each ship a `catalog_fragments/<name>.json` with the same shape;
this tool folds them in, keeps `motion_enabled` untouched, and refuses to
produce duplicates with conflicting limits.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CATALOG = os.path.join(HERE, "catalog.json")
FRAG_DIR = os.path.join(HERE, "catalog_fragments")


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main():
    cat = load(CATALOG)
    existing = {s["name"]: s for s in cat["skills"]}
    added, updated, conflicts = [], [], []

    if os.path.isdir(FRAG_DIR):
        for name in sorted(os.listdir(FRAG_DIR)):
            if not name.endswith(".json"):
                continue
            frag = load(os.path.join(FRAG_DIR, name))
            for spec in frag.get("skills", []):
                key = spec["name"]
                if key not in existing:
                    existing[key] = spec
                    cat["skills"].append(spec)
                    added.append(key)
                else:
                    same = json.dumps(existing[key], sort_keys=True) == json.dumps(spec, sort_keys=True)
                    if same:
                        continue
                    # A fragment may only refine limits if it is explicitly newer;
                    # otherwise keep the installed spec and report the conflict.
                    conflicts.append({"skill": key, "fragment": name})

    cat["skills"].sort(key=lambda s: s["name"])
    with open(CATALOG, "w", encoding="utf-8") as f:
        json.dump(cat, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(json.dumps({"added": added, "conflicts": conflicts,
                      "total": len(cat["skills"]),
                      "motion_enabled": cat.get("motion_enabled")}, ensure_ascii=False, indent=2))
    return 1 if conflicts else 0


if __name__ == "__main__":
    sys.exit(main())
