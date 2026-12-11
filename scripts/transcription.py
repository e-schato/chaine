"""Lignes de l'OCR derrière chaque segment de la TEI, pour l'interface de normalisation.

On y montre l'image des lignes d'une phrase et on peut en corriger la transcription. Le segment ne
garde pas l'identifiant de ses lignes : on les retrouve en suivant le livre dans l'ordre, chaque
morceau du texte d'origine (entre deux <lb/>) étant cherché dans les lignes ALTO qui suivent.

Une correction est une décision OCR ordinaire (qwen/decisions.jsonl, "src": "normalisation"),
reportée tout de suite dans l'ALTO ; le livre est noté « transcription corrigée » et le tableau de
bord propose de refaire la TEI, sans relancer Qwen ni rouvrir les relectures.
"""
from __future__ import annotations

import datetime
import difflib
import io
import json
import re
import unicodedata

from lxml import etree
from PIL import Image

import apply_decisions
import batch
from decide import ecrire_exemples, reading_pairs
from qwen_compare import load
from qwen_norm import orig_text
from tei_segments import T

from chemins import OUTPUT
ALTO = "{http://www.loc.gov/standards/alto/ns-v4#}"
FLAG = "transcription_corrigee"  # clé de l'état du livre (etapes.json) : date de la dernière correction


def _n(s: str) -> str:
    """Forme de comparaison : sans espaces ni tiret de fin de ligne."""
    return re.sub(r"[\s¬\-]+", "", unicodedata.normalize("NFC", s))


def book_lines(doc_id: str) -> list[dict]:
    """Lignes du livre dans l'ordre des pages, avec leur texte actuel (dernière décision comprise)."""
    out_dir = OUTPUT / doc_id
    dec_path = out_dir / "qwen" / "decisions.jsonl"
    dec = load(dec_path) if dec_path.exists() else {}
    lines = []
    for xml in sorted((out_dir / "escriptorium").glob(f"{doc_id}_page_*.xml")):
        page = int(re.search(r"_page_(\d+)", xml.name).group(1))
        img = next((xml.with_suffix(e).name for e in (".jpg", ".png") if xml.with_suffix(e).exists()), None)
        for tl in etree.parse(str(xml)).iter(f"{ALTO}TextLine"):
            lid = tl.get("ID")
            d = dec.get(lid)
            if d and d["decision"] == "delete":
                continue
            text = d["text"] if d else " ".join(s.get("CONTENT", "") for s in tl.iter(f"{ALTO}String"))
            box = tuple(int(float(tl.get(k))) for k in ("HPOS", "VPOS", "WIDTH", "HEIGHT"))
            lines.append({"id": lid, "page": page, "img": img, "box": box, "text": text})
    return lines


def _fragments(seg) -> list[str]:
    """Morceaux du texte d'origine d'un segment, coupés aux <lb/> et <pb/>."""
    orig = seg.find(T("orig"))
    if orig is None:
        return []
    parts = [orig.text or ""]
    for el in orig.iterdescendants():
        if el.getparent() is not orig and el.getparent().tag in (T("fw"), T("stamp"), T("note")):
            continue
        # titre courant, signature, tampon : hors du texte de la phrase
        parts.append("\n" if el.tag in (T("lb"), T("pb"), T("fw"), T("stamp"), T("note")) else (el.text or ""))
        parts.append(el.tail or "")
    return [f for f in (p.strip() for p in "".join(parts).split("\n")) if len(_n(f)) > 3]


def segment_lines(doc_id: str) -> dict[str, list[dict]]:
    """Texte d'origine du segment (clé des décisions de normalisation) -> ses lignes OCR, dans l'ordre."""
    tei = OUTPUT / doc_id / f"{doc_id}.tei.xml"
    if not tei.exists():
        return {}
    lines = book_lines(doc_id)
    norm = [_n(l["text"]) for l in lines]
    out, cur = {}, 0
    for seg in etree.parse(str(tei)).getroot().iter(T("seg")):
        found = []
        for k, frag in enumerate(_fragments(seg)):
            f = _n(frag)
            # le morceau est dans la ligne (début ou fin de ligne partagée avec la phrase voisine),
            # ou la ligne dans le morceau (lettrine collée au premier mot). Seul le premier morceau peut
            # être sur la ligne où finit la phrase précédente ; les suivants sont sur des lignes nouvelles
            # (sinon un mot rejeté seul à la ligne, « membre », serait retrouvé dans la ligne du dessus)
            start = cur if k == 0 or not found else cur + 1
            hit = next((i for i in range(start, min(start + 60, len(lines)))
                        if f in norm[i] or (len(norm[i]) > 3 and norm[i] in f)), None)
            if hit is None:  # transcription corrigée depuis la TEI : ligne la plus proche, si elle l'est assez
                cands = range(start, min(start + 8, len(lines)))
                best = max(cands, key=lambda i: difflib.SequenceMatcher(None, f, norm[i], autojunk=False).ratio(),
                           default=None)
                if best is not None and difflib.SequenceMatcher(None, f, norm[best], autojunk=False).ratio() >= 0.8:
                    hit = best
            if hit is None and len(f) > 3:
                # ordre de lecture différent de l'ordre des lignes dans l'ALTO (colonnes, signatures, zones
                # déplacées) : le morceau est cherché dans tout le livre
                hit = next((i for i in range(len(lines)) if f in norm[i] or (len(norm[i]) > 3 and norm[i] in f)), None)
            if hit is None:
                continue
            cur = hit  # la phrase suivante peut commencer sur la même ligne
            if lines[hit]["id"] not in {l["id"] for l in found}:
                found.append(lines[hit])
        out[orig_text(seg)] = [{"id": l["id"], "page": l["page"], "text": l["text"]} for l in found]
    return out


def line_png(doc_id: str, line_id: str) -> bytes | None:
    """Image de la ligne, même cadrage que dans la relecture de l'OCR."""
    line = next((l for l in book_lines(doc_id) if l["id"] == line_id), None)
    if line is None or not line["img"]:
        return None
    x, y, w, h = line["box"]
    m = max(6, h // 3)
    im = Image.open(OUTPUT / doc_id / "escriptorium" / line["img"])
    buf = io.BytesIO()
    im.crop((max(0, x - m), max(0, y - m), min(im.width, x + w + m), min(im.height, y + h + m))).save(buf, "PNG")
    return buf.getvalue()


def corriger(doc_id: str, line_id: str, text: str) -> dict:
    """Enregistre une correction de transcription faite depuis la normalisation."""
    text = " ".join(text.split())
    line = next((l for l in book_lines(doc_id) if l["id"] == line_id), None)
    if line is None:
        raise ValueError("ligne inconnue")
    if not text or unicodedata.normalize("NFC", text) == unicodedata.normalize("NFC", line["text"]):
        return {"ok": True, "change": False}
    raw = OUTPUT / doc_id / "alto_raw" / f"{doc_id}_page_{line['page']:03d}.xml"
    ocr = line["text"]
    if raw.exists():  # texte brut de l'OCR, comme dans les décisions de la relecture de l'OCR
        tl = next((t for t in etree.parse(str(raw)).iter(f"{ALTO}TextLine") if t.get("ID") == line_id), None)
        if tl is not None:
            ocr = " ".join(s.get("CONTENT", "") for s in tl.iter(f"{ALTO}String"))
    dec_path = OUTPUT / doc_id / "qwen" / "decisions.jsonl"
    rec = {"line_id": line_id, "page": line["page"], "decision": "edit", "ocr": ocr, "text": text,
           "pairs": [list(p) for p in reading_pairs(ocr, text)], "src": "normalisation"}
    with dec_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    apply_decisions.apply(doc_id)
    ecrire_exemples(doc_id, dec_path)
    state = batch.load_state(doc_id)
    state[FLAG] = f"{datetime.datetime.now():%Y-%m-%d %H:%M}"
    batch.save_state(doc_id, state)
    return {"ok": True, "change": True}


def clear_flag(doc_id: str):
    state = batch.load_state(doc_id)
    if state.pop(FLAG, None):
        batch.save_state(doc_id, state)
