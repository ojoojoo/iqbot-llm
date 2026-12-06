"""Time one tool-calling turn against Ollama and show where the tokens go."""
import json
import os
import sys
import time
import urllib.request

import llmdrive as L

model = sys.argv[1] if len(sys.argv) > 1 else L.MODEL
ph, so = L.catalogue()
msgs = [{"role": "system", "content": L.SYSTEM.format(phrases=ph, sounds=so)},
        {"role": "user", "content": "sonar left 0, centre 0, right 0. temperature 22C."}]

body = {"model": model, "messages": msgs, "tools": L.TOOLS,
        "stream": False, "think": False,
        "options": {"temperature": 0.8, "num_ctx": L.CTX}}
req = urllib.request.Request(L.OLLAMA + "/api/chat",
                             data=json.dumps(body).encode("utf-8"),
                             headers={"Content-Type": "application/json"},
                             method="POST")
t = time.time()
with urllib.request.urlopen(req, timeout=300) as r:
    d = json.load(r)
wall = time.time() - t

m = d.get("message") or {}
print("model              :", model)
print("wall clock         : %.1f s" % wall)
for k in ("total_duration", "load_duration", "prompt_eval_duration", "eval_duration"):
    if k in d:
        print("%-19s: %.2f s" % (k, d[k] / 1e9))
print("prompt tokens      :", d.get("prompt_eval_count"))
print("generated tokens   :", d.get("eval_count"))
if d.get("eval_count") and d.get("eval_duration"):
    print("speed              : %.1f tok/s" % (d["eval_count"] / (d["eval_duration"] / 1e9)))
print("tool calls         :", [c.get("function", {}).get("name") for c in (m.get("tool_calls") or [])])
print("visible content    :", repr((m.get("content") or "")[:200]))
print("thinking field     :", repr((m.get("thinking") or "")[:200]))
