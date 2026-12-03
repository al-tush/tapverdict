"""Имитация 8 ГБ видеопамяти: в Ollama всегда одна модель. Запуск: vram8.py <лог> <скрипт> [аргументы]."""
import io
import json
import runpy
import sys
import time
import urllib.request
from pathlib import Path

LIMIT = 8.0
real = urllib.request.urlopen
log_path, script = sys.argv[1], str(Path(sys.argv[2]).resolve())


def call(url, body=None):
    data = json.dumps(body).encode() if body else None
    with real(urllib.request.Request(url, data, {"Content-Type": "application/json"}), timeout=600) as r:
        return json.loads(r.read())


def limited(req, *args, **kwargs):
    url = getattr(req, "full_url", str(req))
    if not url.endswith(("/api/chat", "/api/generate")):
        return real(req, *args, **kwargs)
    base = url.rsplit("/", 1)[0]
    model = json.loads(req.data)["model"]
    t0 = time.time()
    while others := [m["name"] for m in call(base + "/ps")["models"] if m["name"] != model]:
        for name in others:
            call(base + "/generate", {"model": name, "keep_alive": 0})
        time.sleep(0.5)
    swap = time.time() - t0
    t1 = time.time()
    with real(req, *args, **kwargs) as r:
        body = r.read()
    loaded = call(base + "/ps")["models"]
    total = sum(m["size"] for m in loaded) / 1e9
    with open(log_path, "a") as f:
        f.write(json.dumps({"model": model, "gb": round(total, 2), "models": len(loaded),
                            "over": total > LIMIT, "unload_s": round(swap, 1), "req_s": round(time.time() - t1, 1),
                            "load_s": round(json.loads(body).get("load_duration", 0) / 1e9, 1)}) + "\n")
    return io.BytesIO(body)


urllib.request.urlopen = limited
sys.argv = [script, *sys.argv[3:]]
sys.path.insert(0, str(Path(script).parent))
runpy.run_path(script, run_name="__main__")
