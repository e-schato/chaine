"""Relecture des lignes OCR par un modèle vision-langage local (Qwen, via mlx-vlm).

Pour chaque ligne ALTO : découpe de l'image de la ligne, envoi au modèle avec le
texte OCR comme brouillon, demande d'une transcription diplomatique corrigée.
Résultats en JSONL (reprise possible : les lignes déjà traitées sont sautées).

Usage :
    .venv/bin/python scripts/qwen_check.py --id histoireampleett00lach --model qwen3-vl --pages 10-29
"""
from __future__ import annotations

import argparse
import json
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

import hors_ligne  # noqa: E402
hors_ligne.configure()  # modèles en cache : jamais de connexion à Hugging Face

from fichiers import read_jsonl  # noqa: E402
from lxml import etree  # noqa: E402
from PIL import Image  # noqa: E402

from chemins import OUTPUT, MODELS
NS = {"a": "http://www.loc.gov/standards/alto/ns-v4#"}
MODELS = {
    "qwen3-vl": "mlx-community/Qwen3-VL-8B-Instruct-4bit",
    "qwen3.5": "mlx-community/Qwen3.5-9B-MLX-4bit",
}

PROMPT = """You are proofreading the OCR of one printed line from a 16th-century French book.
The image shows exactly one line. Below is the OCR draft of that line.

Rules:
- Transcribe diplomatically, exactly as printed. Do NOT modernise anything.
- Keep long s (ſ), u/v and i/j as printed, abbreviation tildes (ã ẽ õ ũ), & and the line-final hyphen ¬.
- Keep the original spelling, accents (or their absence) and punctuation as printed.
- Fix only real misreadings (wrong, missing or extra letters).
- If the draft is correct, repeat it unchanged.
- Output only the line, nothing else.

OCR draft: {ocr}"""


def parse_pages(spec):
    pages = []
    for part in spec.split(","):
        a, _, b = part.partition("-")
        pages += range(int(a), int(b or a) + 1)
    return pages


def iter_lines(doc_id, pages):
    esc = OUTPUT / doc_id / "escriptorium"
    for n in pages:
        xml = esc / f"{doc_id}_page_{n:03d}.xml"
        if not xml.exists():
            continue
        tree = etree.parse(str(xml))
        img = esc / tree.findtext(".//a:fileName", namespaces=NS)
        for line in tree.iterfind(".//a:TextLine", NS):
            s = line.find("a:String", NS)
            box = [int(line.get(k)) for k in ("HPOS", "VPOS", "WIDTH", "HEIGHT")]
            yield n, line.get("ID"), s.get("CONTENT"), float(s.get("WC") or 0), img, box


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", required=True)
    ap.add_argument("--model", required=True, choices=MODELS)
    ap.add_argument("--pages", required=True)
    ap.add_argument("--limit", type=int, help="nombre maximal de lignes (tests)")
    args = ap.parse_args()

    from mlx_vlm import apply_chat_template, generate, load

    out = OUTPUT / args.id / "qwen" / f"{args.model}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    done = {d["line_id"] for d in read_jsonl(out)} if out.exists() else set()

    model, processor = load(MODELS[args.model])
    cache_img, cache_path = None, None
    with out.open("a", encoding="utf-8") as fh:
        for i, (page, lid, ocr, wc, img_path, (x, y, w, h)) in enumerate(iter_lines(args.id, parse_pages(args.pages))):
            if args.limit and i >= args.limit:
                break
            if lid in done:
                continue
            if len(ocr.replace(" ", "")) <= 2:
                continue  # bruit (papier de garde, tache) ou lettrine, traitée par fix_dropcaps.py
            if not img_path.exists():
                print(f"{img_path.name} absente : ligne {lid} non relue", flush=True)
                continue
            if img_path != cache_path:
                cache_img, cache_path = Image.open(img_path).convert("RGB"), img_path
            pad = max(4, h // 6)
            crop = cache_img.crop((max(0, x - pad), max(0, y - pad), x + w + pad, y + h + pad))
            prompt = apply_chat_template(processor, model.config, PROMPT.format(ocr=ocr), num_images=1, enable_thinking=False)
            t = time.time()
            res = generate(model, processor, prompt, image=[crop], max_tokens=2 * len(ocr) + 20,
                           temperature=0.0, verbose=False)
            text = (res.text if hasattr(res, "text") else res).strip().splitlines()
            fh.write(json.dumps({"page": page, "line_id": lid, "wc": wc, "ocr": ocr,
                                 "qwen": text[0].strip() if text else "", "secs": round(time.time() - t, 2)},
                                ensure_ascii=False) + "\n")
            fh.flush()


if __name__ == "__main__":
    main()
