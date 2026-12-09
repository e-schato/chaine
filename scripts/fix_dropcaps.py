"""Lecture des lettrines par Qwen et correction directe des ALTO.

CATMuS lit mal une grande lettre ornée isolée (ex. « 3 » pour « M ») et blla n'y
trouve parfois aucune ligne. Pour chaque zone DropCapitalZone / MainZone-DropCapital :
découpe de la zone, demande à Qwen une seule lettre, écriture dans l'ALTO (création
d'une ligne si nécessaire). Les ALTO bruts sont sauvegardés une fois dans output/<id>/alto_raw/
(zip eScriptorium à la demande : scripts/make_zip.py).

Usage : .venv/bin/python scripts/fix_dropcaps.py --id histoireampleett00lach [--model qwen3.5]
"""
from __future__ import annotations

import argparse
import re
import shutil
import uuid
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

import hors_ligne  # noqa: E402
hors_ligne.configure()  # modèles en cache : jamais de connexion à Hugging Face

from fichiers import write_xml  # noqa: E402
from lxml import etree  # noqa: E402
from PIL import Image  # noqa: E402

from chemins import OUTPUT, MODELS
A = "http://www.loc.gov/standards/alto/ns-v4#"
NS = {"a": A}
DROP_LABELS = {"DropCapitalZone", "MainZone-DropCapital"}
MODELS = {"qwen3-vl": "mlx-community/Qwen3-VL-8B-Instruct-4bit", "qwen3.5": "mlx-community/Qwen3.5-9B-MLX-4bit"}
PROMPT = ("This image shows a decorated initial (drop capital) from a 16th-century printed book. "
          "Which letter is it? Answer with the single capital letter only.")


def ask_letter(model, processor, image) -> str:
    from mlx_vlm import apply_chat_template, generate
    prompt = apply_chat_template(processor, model.config, PROMPT, num_images=1, enable_thinking=False)
    res = generate(model, processor, prompt, image=[image], max_tokens=5, temperature=0.0, verbose=False)
    text = (res.text if hasattr(res, "text") else res).strip()
    m = re.search(r"[A-Z]", text)
    return m.group() if m else ""


def set_letter(block, letter: str) -> str:
    """Écrit la lettre dans le bloc ; renvoie l'ancien contenu."""
    lines = block.findall("a:TextLine", NS)
    old = " | ".join(s.get("CONTENT", "") for s in block.iterfind(".//a:String", NS))
    x, y, w, h = (block.get(k) for k in ("HPOS", "VPOS", "WIDTH", "HEIGHT"))
    if lines:
        for extra in lines[1:]:
            block.remove(extra)
        string = lines[0].find("a:String", NS)
    else:
        line_tag = next((o.get("ID") for o in block.getroottree().iterfind(".//a:OtherTag", NS)
                         if o.get("DESCRIPTION", "").startswith("line type")), None)
        xi, yi, wi, hi = map(int, (x, y, w, h))
        line = etree.SubElement(block, f"{{{A}}}TextLine", {
            "ID": f"eSc_line_{uuid.uuid4().hex[:8]}", **({"TAGREFS": line_tag} if line_tag else {}),
            "BASELINE": f"{xi} {yi + hi} {xi + wi} {yi + hi}", "HPOS": x, "VPOS": y, "WIDTH": w, "HEIGHT": h})
        shape = etree.SubElement(line, f"{{{A}}}Shape")
        etree.SubElement(shape, f"{{{A}}}Polygon",
                         POINTS=f"{xi} {yi} {xi + wi} {yi} {xi + wi} {yi + hi} {xi} {yi + hi}")
        string = etree.SubElement(line, f"{{{A}}}String", HPOS=x, VPOS=y, WIDTH=w, HEIGHT=h)
    string.set("CONTENT", letter)
    string.attrib.pop("WC", None)
    return old


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", required=True)
    ap.add_argument("--model", default="qwen3.5", choices=MODELS)
    args = ap.parse_args()
    from mlx_vlm import load

    esc = OUTPUT / args.id / "escriptorium"
    raw = OUTPUT / args.id / "alto_raw"
    model = processor = None
    for xml in sorted(esc.glob(f"{args.id}_page_*.xml")):
        tree = etree.parse(str(xml))
        labels = {o.get("ID"): o.get("LABEL") for o in tree.iterfind(".//a:OtherTag", NS)}
        blocks = [b for b in tree.iterfind(".//a:TextBlock", NS) if labels.get(b.get("TAGREFS")) in DROP_LABELS]
        if not blocks:
            continue
        if model is None:
            model, processor = load(MODELS[args.model])
        img_path = esc / tree.findtext(".//a:fileName", namespaces=NS)
        if not img_path.exists():
            print(f"{img_path.name} absente : lettrine non lue")
            continue
        img = Image.open(img_path).convert("RGB")
        for b in blocks:
            x, y, w, h = (int(b.get(k)) for k in ("HPOS", "VPOS", "WIDTH", "HEIGHT"))
            pad = max(w, h) // 10
            letter = ask_letter(model, processor, img.crop((max(0, x - pad), max(0, y - pad), x + w + pad, y + h + pad)))
            if not letter:
                print(f"{xml.name} : lettrine illisible, laissée telle quelle")
                continue
            raw.mkdir(exist_ok=True)
            if not (raw / xml.name).exists():
                shutil.copy2(xml, raw / xml.name)
            old = set_letter(b, letter)
            print(f"{xml.name} : lettrine « {old or '(vide)'} » -> « {letter} »")
        write_xml(tree, xml)


if __name__ == "__main__":
    main()
