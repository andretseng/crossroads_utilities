#!/usr/bin/env python3
"""omlx_model.py unload|load|ensure|status MODEL_ID: load or unload one model on the oMLX server through the OpenAI-compatible base URL of the dreammaker provider in ~/.pi/agent/models.json
(POST <base>/models/<id>/unload|load, the same calls omlx_models.py makes). Prints the loaded models and the seconds it took."""
import json, os, subprocess, sys, time, urllib.request
p = json.load(open(os.path.expanduser("~/.pi/agent/models.json")))["providers"]["dreammaker"]
key = p["apiKey"]
if key.startswith("!"): key = subprocess.run(key[1:], shell=True, capture_output=True, text=True).stdout.strip()
base = p["baseUrl"].rstrip("/")
def call(path, method="GET", timeout=300):
    req = urllib.request.Request(base + path, method=method, headers={"Authorization": "Bearer " + key})
    return json.load(urllib.request.urlopen(req, timeout=timeout))
def loaded():
    return [m["id"] for m in call("/models/status", timeout=15)["models"] if m.get("loaded")]
act, mid = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "")
if act == "ensure": act = "status" if mid in loaded() else "load"
t0 = time.time()
if act in ("unload", "load"):
    try: r = call(f"/models/{mid}/{act}", "POST")
    except Exception as e: print("ERROR", e); sys.exit(1)
print(act, mid, "loaded now:", loaded(), f"{time.time()-t0:.1f}s")
