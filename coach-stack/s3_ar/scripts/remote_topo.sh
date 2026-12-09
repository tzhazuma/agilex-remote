#!/bin/bash
echo "=== /dev/video* ==="
ls -l /dev/video* 2>&1
echo
echo "=== /dev/v4l/by-id/ ==="
ls -l /dev/v4l/by-id/ 2>&1
echo
echo "=== /dev/v4l/by-path/ ==="
ls -l /dev/v4l/by-path/ 2>&1
echo
echo "=== lsusb (filtered) ==="
lsusb | grep -iE "orbbec|realsense|real sense|logitech|2bc5|8086|046d"
echo
echo "=== lsusb (all) ==="
lsusb
