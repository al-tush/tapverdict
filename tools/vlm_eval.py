#!/usr/bin/env python3
"""Стенд: насколько локальные модели и OCR понимают скриншоты приложения.

Эталон - ground_truth.json в каталоге config.vlm_dir (file, screen_class, key_texts, questions[{q,a}]).

Методы (--method):
  vision            Apple Vision OCR (бинарь vision_ocr, см. vision_ocr.swift) - только тексты
  tesseract         tesseract rus+eng - только тексты
  vlm:<model>       модель ollama по картинке: класс экрана, вопросы да/нет, все тексты
  ocrllm:<model>    текст Vision OCR с координатами -> текстовая модель ollama: класс, вопросы

Метрики: text_recall (доля key_texts, найденных в распознанном тексте после нормализации),
class_acc, yesno_acc, false_yes (ответ "да", где эталон "нет"), сек на снимок.
Результат построчно - JSONL в --out; сводка - в stdout.

Запуск (ollama на localhost и Vision - вне песочницы):
  ~/.venvs/archive-semantic-arm64/bin/python vlm_eval.py --method vlm:qwen2.5vl:3b --out <файл.jsonl>
"""
import argparse
import importlib.util
import json
import re
import subprocess
import time
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tapverdict import config  # noqa: E402
from tapverdict.ollama import ask as ollama, img_b64  # noqa: E402

OCR_BIN = Path(__file__).resolve().parents[1] / "emu" / "vision_ocr"
DATA = Path(config.load().vlm_dir)
_spec = importlib.util.spec_from_file_location("app_vlm", DATA / "eval_config.py")
APP = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(APP)

HOMO = str.maketrans({"A": "а", "B": "в", "C": "с", "E": "е", "H": "н", "K": "к", "M": "м", "O": "о",
                      "P": "р", "T": "т", "X": "х", "Y": "у", "a": "а", "c": "с", "e": "е", "o": "о",
                      "p": "р", "x": "х", "y": "у", "ё": "е", "Ё": "е"})


def norm(s):
    s = s.replace("Nº", "№").replace("N°", "№").translate(HOMO).lower()
    s = re.sub(r"[«»\"'’‘“”„.,:;!?()\[\]•·–—-]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def text_recall(key_texts, recognized):
    if not key_texts:
        return None
    hay = norm(recognized)
    return sum(1 for k in key_texts if norm(k) and norm(k) in hay) / len(key_texts)


def parse_json(s):
    m = re.search(r"\{.*\}", s, re.S)
    if not m:
        return {}
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return {}


def ask_prompt(questions, ocr_text=None):
    qs = "\n".join(f"{i + 1}. {q['q']}" for i, q in enumerate(questions))
    src = ("Ниже - текст, распознанный OCR со скриншота мобильного приложения (Android, 1080x2400), "
           "по строке: текст | x | y (левый верхний угол строки в пикселях).\n\n" + ocr_text + "\n\n"
           if ocr_text else f"Перед тобой скриншот {APP.APP_KIND} (Android).\n\n")
    return (src + "Определи класс экрана - одно из:\n" + APP.CLASS_HELP + "\n\nОтветь на вопросы да/нет по экрану:\n" + qs +
            '\n\nОтвет - только JSON без пояснений: {"class": "<класс>", "answers": ["yes"|"no", ...]} '
            "(answers - в порядке вопросов).")


TEXT_PROMPT = ("Выпиши весь текст, который виден на этом скриншоте мобильного приложения, построчно, "
               "точно как написано, ничего не добавляя и не переводя. Только текст, без пояснений.")


def vision_ocr(paths):
    exe = OCR_BIN
    out = subprocess.run([str(exe), *map(str, paths)], capture_output=True, text=True, check=True).stdout
    res = {}
    for line in out.splitlines():
        d = json.loads(line)
        res[d["file"]] = d
    return res


def ocr_lines_text(d):
    return "\n".join(f"{l['text']} | {l['x']} | {l['y']}" for l in sorted(d["lines"], key=lambda l: (l["y"], l["x"])))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--method", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-side", type=int, default=1280)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-text", action="store_true", help="vlm: не просить выписать текст (быстрее)")
    a = ap.parse_args()

    gt = json.load(open(DATA / "ground_truth.json"))
    if a.limit:
        gt = gt[:a.limit]
    paths = [APP.ROOT / g["file"] for g in gt]
    kind, _, model = a.method.partition(":")
    pre = {}
    if kind in ("vision", "ocrllm"):
        t0 = time.time()
        pre = vision_ocr(paths)
        ocr_sec = (time.time() - t0) / len(paths)

    rows = []
    with open(a.out, "w") as f:
        for g, p in zip(gt, paths):
            r = {"file": g["file"], "method": a.method}
            t0 = time.time()
            if kind == "vision":
                d = pre[str(p)]
                r["text"] = "\n".join(l["text"] for l in d["lines"])
                r["sec"] = d["ms"] / 1000
            elif kind == "tesseract":
                r["text"] = subprocess.run(["tesseract", str(p), "-", "-l", "rus+eng", "--tessdata-dir", APP.TESSDATA],
                                           capture_output=True, text=True).stdout
                r["sec"] = time.time() - t0
            elif kind == "vlm":
                img = img_b64(p, a.max_side)
                ans = parse_json(ollama(model, ask_prompt(g["questions"]), img))
                r["class"], r["answers"] = ans.get("class"), ans.get("answers")
                r["sec_qa"] = time.time() - t0
                if not a.no_text:
                    t1 = time.time()
                    r["text"] = ollama(model, TEXT_PROMPT, img)
                    r["sec_text"] = time.time() - t1
                r["sec"] = time.time() - t0
            elif kind == "ocrllm":
                ans = parse_json(ollama(model, ask_prompt(g["questions"], ocr_lines_text(pre[str(p)]))))
                r["class"], r["answers"] = ans.get("class"), ans.get("answers")
                r["sec"] = time.time() - t0 + ocr_sec
            else:
                raise SystemExit(f"неизвестный метод {a.method}")
            if "text" in r:
                r["text_recall"] = text_recall(g["key_texts"], r["text"])
            if "answers" in r:
                exp = [q["a"] for q in g["questions"]]
                got = [str(x).strip().lower() for x in (r["answers"] or [])]
                got += [""] * (len(exp) - len(got))
                r["yesno_ok"] = sum(e == x for e, x in zip(exp, got))
                r["yesno_n"] = len(exp)
                r["false_yes"] = sum(e == "no" and x == "yes" for e, x in zip(exp, got))
                r["class_ok"] = r["class"] == g["screen_class"]
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()
            rows.append(r)
            print(f"{g['file']}: {r.get('class_ok', '-')}, {r.get('yesno_ok', '-')}/{r.get('yesno_n', '-')}, "
                  f"recall={r.get('text_recall')}, {r['sec']:.1f}s", flush=True)

    def avg(k):
        v = [r[k] for r in rows if r.get(k) is not None]
        return round(sum(v) / len(v), 3) if v else None

    s = {"method": a.method, "n": len(rows), "sec_per_image": avg("sec"), "text_recall": avg("text_recall")}
    if any("answers" in r for r in rows):
        s["class_acc"] = avg("class_ok")
        s["yesno_acc"] = round(sum(r["yesno_ok"] for r in rows) / sum(r["yesno_n"] for r in rows), 3)
        s["false_yes"] = sum(r["false_yes"] for r in rows)
        s["no_total"] = sum(r["yesno_n"] for r in rows) // 2
    print("SUMMARY", json.dumps(s, ensure_ascii=False))


if __name__ == "__main__":
    main()
