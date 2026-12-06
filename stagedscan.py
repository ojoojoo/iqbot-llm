"""Scan the staged diff for anything personal before it becomes public.

File scans miss things git metadata carries, and a public push cannot be
taken back, so this runs on what is actually about to be committed.
"""
import os
import re
import sys

# Your own names and hostnames go in local.names, one per line, which git
# ignores. They deliberately do NOT live in this file: a scanner that spells
# out the very words it is hunting for would publish them itself the moment
# it was committed. (It did, once. That is why this reads a file.)
def personal():
    words = [w.strip() for w in
             (os.environ.get("IQBOT_SCAN_WORDS") or "").split(",")]
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "local.names"), encoding="utf-8") as fh:
            words += [l.strip() for l in fh]
    except OSError:
        pass
    words = [re.escape(w) for w in words if w and not w.startswith("#")]
    return r"(?i)" + "|".join(words) if words else None


PATS = {
    "IPv4 address":        r"\b(?:\d{1,3}\.){3}\d{1,3}\b",
    "MAC address":         r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b",
    "email address":       r"[\w.+-]+@[\w-]+\.[\w.]{2,}",
    "password literal":    r"(?i)password\s*[=:]\s*\S+",
    "wifi ssid":           r"(?i)ssid\s*[=:]\s*\"?\w+",
    "api key or token":    r"(?i)(api[_-]?key|token|secret)\s*[=:]\s*[\w-]{8,}",
}

# Constants that look personal to a regex but are the same on every board
# or every checkout. Keep this list short and justify each entry.
ALLOWED = {
    "192.168.4.1",                      # the ESP32's own soft-AP gateway
    "255.255.255.0",                    # the netmask that goes with it
    "ojoojoo@users.noreply.github.com",  # the committer identity, on purpose
}

_p = personal()
if _p:
    PATS["your own names"] = _p
else:
    print("  note: no local.names file, so personal names are not checked")

text = open(sys.argv[1], encoding="utf-8", errors="replace").read()
# only look at lines being ADDED; context lines are already in history
added = "\n".join(l for l in text.splitlines()
                  if l.startswith("+") and not l.startswith("+++"))

hits = 0
for label, pat in PATS.items():
    found = sorted(set(re.findall(pat, added)))
    found = [f if isinstance(f, str) else f[0] for f in found]
    found = [f for f in found if f not in ALLOWED]
    if found:
        hits += 1
        print("  %-20s %s" % (label, found[:8]))

print("scanned %d added lines" % len(added.splitlines()))
print("FOUND SOMETHING - review before pushing" if hits else "clean")
sys.exit(1 if hits else 0)
