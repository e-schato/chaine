"""Réinjecte les décisions de l'interface (output/<id>/qwen/decisions.jsonl) dans les ALTO.

Pour chaque ligne décidée (dernière décision retenue), le CONTENT de la String est
remplacé par le texte validé et le WC retiré s'il change ; une ligne « supprimée »
(erreur de détection) est retirée de l'ALTO, donc de la TEI. Les ALTO bruts sont
sauvegardés une fois dans output/<id>/alto_raw/ avant toute modification.
Régénérer ensuite la TEI : scripts/make_tei.py --id <id>.

Usage : .venv/bin/python scripts/apply_decisions.py --id histoireampleett00lach
"""
from __future__ import annotations

import argparse
import shutil
from collections import Counter
from pathlib import Path

from lxml import etree

from fichiers import write_xml

from qwen_compare import load

from chemins import OUTPUT
ALTO = "{http://www.loc.gov/standards/alto/ns-v4#}"


def apply(doc_id: str) -> tuple[Counter, int]:
    """Reporte toutes les décisions prises jusqu'ici ; peut être relancé sans risque à tout moment.
    Une ligne décidée « delete » (erreur de détection) est retirée de l'ALTO ; si une décision
    ultérieure la rétablit, la page est reprise depuis alto_raw/ puis toutes ses décisions réappliquées."""
    out = OUTPUT / doc_id
    path = out / "qwen" / "decisions.jsonl"
    decisions = load(path) if path.exists() else {}
    stats = Counter(d["decision"] for d in decisions.values())
    raw = out / "alto_raw"
    changed = 0
    for xml in sorted((out / "escriptorium").glob(f"{doc_id}_page_*.xml")):
        tree = etree.parse(str(xml))
        dirty = False
        if (raw / xml.name).exists():
            here = {tl.get("ID") for tl in tree.iter(f"{ALTO}TextLine")}
            gone = {tl.get("ID") for tl in etree.parse(str(raw / xml.name)).iter(f"{ALTO}TextLine")} - here
            # une ligne absente sans décision a été retirée par une autre étape (lettrines) : on ne repart pas
            # de l'ALTO brut, ce qui déferait ces corrections ; seulement si vous avez rétabli une ligne supprimée
            if any(i in decisions and decisions[i]["decision"] != "delete" for i in gone):
                tree = etree.parse(str(raw / xml.name))  # ligne supprimée puis rétablie : on repart de l'ALTO brut
                dirty = True
        for tl in list(tree.iter(f"{ALTO}TextLine")):
            d = decisions.get(tl.get("ID"))
            if d is None:
                continue
            if d["decision"] == "delete":
                tl.getparent().remove(tl)
                dirty = True
                changed += 1
                continue
            s = tl.find(f"{ALTO}String")
            if s is None or s.get("CONTENT") == d["text"]:
                continue
            s.set("CONTENT", d["text"])
            s.attrib.pop("WC", None)
            dirty = True
            changed += 1
        if dirty:
            raw.mkdir(exist_ok=True)
            if not (raw / xml.name).exists():
                shutil.copy2(xml, raw / xml.name)
            write_xml(tree, xml)
    import mise_en_page  # corrections de zones faites dans le tableau : rejouées si une page a été reprise
    mise_en_page.rejouer(doc_id)
    return stats, changed


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--id", required=True)
    args = ap.parse_args()
    stats, changed = apply(args.id)
    print(f"Décisions : {dict(stats)} ; lignes modifiées dans l'ALTO : {changed}")


if __name__ == "__main__":
    main()
