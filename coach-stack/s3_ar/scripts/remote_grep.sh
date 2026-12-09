#!/bin/bash
cd /home/agilex/tpose_assist/kimi_harness || exit 1
echo "--- files mentioning handeye ---"
grep -rl "handeye" . --include="*.py" 2>/dev/null | head -20
echo "--- usage context ---"
for f in $(grep -rl "camera_to_link6\|handeye" . --include="*.py" 2>/dev/null | head -8); do
  echo "### $f"
  grep -n "camera_to_link6\|handeye\|link6\|base_cam\|T_base" "$f" | head -25
done
