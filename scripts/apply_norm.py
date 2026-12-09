"""Reporte les décisions de normalisation (output/<id>/norm/decisions.jsonl) dans les <reg> de la TEI.

Le segment est retrouvé par son texte d'origine recollé (et non par son xml:id), si bien que les
décisions survivent à une régénération de la TEI ; make_tei.py appelle d'ailleurs apply_decisions()
à chaque génération. Un <reg> corrigé perd @cert et reçoit @resp="#relecture-norm"
(responsabilité déclarée dans le titleStmt).

Usage : .venv/bin/python scripts/apply_norm.py --id histoireampleett00lach
"""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from lxml import etree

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
    etree.SubElement(resp_stmt, T("name")).text = "e-scato"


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
