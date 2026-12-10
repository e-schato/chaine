"""Reporte les décisions de normalisation (output/<id>/norm/decisions.jsonl) dans les <reg> de la TEI.

Le segment est retrouvé par son texte d'origine recollé (et non par son xml:id), si bien que les
décisions survivent à une régénération de la TEI ; make_tei.py appelle d'ailleurs apply_decisions()
à chaque génération. Un <reg> corrigé perd @cert et reçoit @resp="#relecture-norm"
(responsabilité déclarée dans le titleStmt).

Usage : .venv/bin/python scripts/apply_norm.py --id histoireampleett00lach
"""
from __future__ import annotations

import argparse
import difflib
import json
from collections import Counter
from pathlib import Path

from lxml import etree

from fichiers import read_jsonl, write_text
from memory import last_decisions
from qwen_norm import orig_text
from tei_segments import T

from chemins import OUTPUT
RESP_ID = "relecture-norm"


def declare_resp(root):
    title_stmt = root.find(f"{T('teiHeader')}/{T('fileDesc')}/{T('titleStmt')}")
    xml_id = "{http://www.w3.org/XML/1998/namespace}id"
    if title_stmt is None or any(r.get(xml_id) == RESP_ID for r in title_stmt.iter(T("respStmt"))):
        return
    resp_stmt = etree.SubElement(title_stmt, T("respStmt"), {xml_id: RESP_ID})
    etree.SubElement(resp_stmt, T("resp")).text = (
        "Relecture humaine de la normalisation, sur propositions de Qwen3.5-9B (interface decide_norm.py)")
    etree.SubElement(resp_stmt, T("name")).text = "e-schato"


def rattacher(old_root, new_root, doc_id: str) -> int:
    """Une correction de l'OCR change le texte d'origine d'un segment, donc la clé de ses décisions de
    normalisation : sans rattachement, elles ne retrouveraient plus leur segment et la TEI régénérée
    reprendrait la normalisation automatique. On compare l'ancienne TEI et la nouvelle segment par segment
    (même xml:id, texte très proche, par exemple « ayat » devenu « ayãt ») et on renomme la clé dans les
    fichiers de normalisation du livre. Renvoie le nombre de segments rattachés."""
    xid = "{http://www.w3.org/XML/1998/namespace}id"
    old = {s.get(xid): orig_text(s) for s in old_root.iter(T("seg"))}
    new = {s.get(xid): orig_text(s) for s in new_root.iter(T("seg"))}
    norm = OUTPUT / doc_id / "norm"
    known = set(last_decisions(norm / "decisions.jsonl"))
    mapping = {}
    for i, txt in new.items():
        o = old.get(i)
        if o and o != txt and o in known and txt not in known and o not in new.values() \
                and difflib.SequenceMatcher(None, o, txt, autojunk=False).ratio() >= 0.9:
            mapping[o] = txt
    if not mapping:
        return 0
    for name in ("decisions.jsonl", "qwen.jsonl", "claude.jsonl"):
        path = norm / name
        if not path.exists():
            continue
        rows = read_jsonl(path)
        for r in rows:
            for k in ("key", "orig"):
                if r.get(k) in mapping:
                    r[k] = mapping[r[k]]
        write_text(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    path = norm / "pour_claude.tsv"
    if path.exists():
        txt = path.read_text(encoding="utf-8")
        for o, n in mapping.items():
            txt = txt.replace(o, n)
        write_text(path, txt)
    return len(mapping)


def apply_decisions(root, doc_id: str) -> Counter:
    decisions = last_decisions(OUTPUT / doc_id / "norm" / "decisions.jsonl")
    stats = Counter()
    if not decisions:
        return stats
    for seg in root.iter(T("seg")):
        reg = seg.find(T("reg"))
        if reg is None:
            continue
        d = decisions.get(orig_text(seg))
        if d is None:
            continue
        stats[d["decision"]] += 1
        if d["text"] != reg.text:
            reg.text = d["text"]
            reg.attrib.pop("cert", None)
            reg.set("resp", f"#{RESP_ID}")
            stats["modifiés"] += 1
    if stats["modifiés"]:
        declare_resp(root)
    return stats


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--id", required=True)
    args = ap.parse_args()
    path = OUTPUT / args.id / f"{args.id}.tei.xml"
    tree = etree.parse(str(path))
    stats = apply_decisions(tree.getroot(), args.id)
    tree.write(str(path), encoding="UTF-8", xml_declaration=True, pretty_print=True)
    print(f"{dict(stats)} -> {path}")


if __name__ == "__main__":
    main()
