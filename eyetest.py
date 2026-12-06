"""Point the vision model at archived robot photos, no robot required.

    python eyetest.py                 three pictures from camera-roll
    python eyetest.py pict0007.jpg    one in particular
"""
import os
import sys
import time

import llmdrive as L

ROLL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "camera-roll")
names = sys.argv[1:] or ["pict0001.jpg", "pict0007.jpg", "pict0020.jpg"]

print("eye model:", L.EYE)
for n in names:
    p = os.path.join(ROLL, n)
    if not os.path.exists(p):
        print("\n%-16s missing" % n)
        continue
    raw = open(p, "rb").read()
    t = time.time()
    try:
        out = L.describe(raw, "")
    except Exception as e:                      # noqa: BLE001
        print("\n%-16s FAILED %s: %s" % (n, type(e).__name__, e))
        continue
    print("\n%s  (%d kB, %.1fs)" % (n, len(raw) // 1024, time.time() - t))
    print("  " + out.replace("\n", "\n  "))
