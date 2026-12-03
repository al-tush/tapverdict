"""Запросы к локальному ollama и подготовка снимка для модели (PIL нужен только img_b64)."""
import base64
import io
import json
import urllib.request

CHAT = "http://127.0.0.1:11434/api/chat"


def img_b64(path, max_side):
    from PIL import Image
    im = Image.open(path).convert("RGB")
    w, h = im.size
    k = max_side / max(w, h)
    if k < 1:
        im = im.resize((round(w * k), round(h * k)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def ask(model, prompt, image=None, timeout=300):
    msg = {"role": "user", "content": prompt}
    if image:
        msg["images"] = [image]
    body = {"model": model, "messages": [msg], "stream": False, "think": False,
            "options": {"temperature": 0, "num_ctx": 8192}}
    req = urllib.request.Request(CHAT, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())["message"]["content"]
