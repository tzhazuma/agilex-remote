#!/bin/bash
cd /home/agilex/tpose_assist/kimi_harness || exit 1
echo "--- grep tvec_scale / marker_side ---"
grep -rn "tvec_scale" . 2>/dev/null | head -20
echo "--- grep dual arm base transform ---"
grep -rn -i "left_base\|right_base\|arm base\|mount\|separation\|0.3.*base_link\|base_link.*offset" docs/*.md PLANNER.md README.md 2>/dev/null | head -30
echo "--- ls docs ---"
ls docs | head -40
