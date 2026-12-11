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


def _proche(a: str, b: str) -> float:
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return sm.ratio() if sm.real_quick_ratio() >= 0.9 and sm.quick_ratio() >= 0.9 else 0.0


def correspondances(old: dict, new: dict, known: set) -> dict[str, str]:
    """Ancien texte de segment -> nouveau, pour les décisions que le changement laisserait orphelines."""
    mapping, pris, textes = {}, set(), set(new.values())
    for i, txt in new.items():
        o = old.get(i)
        if o and o != txt and o in known and txt not in known and o not in textes and _proche(o, txt) >= 0.9:
            mapping[o] = txt
            pris.add(txt)
    for o in old.values():
        if o not in known or o in textes or o in mapping:
            continue
        notes = sorted(((_proche(o, t), t) for t in textes - known - pris), reverse=True)[:2]
        if notes and notes[0][0] >= 0.9 and (len(notes) == 1 or notes[0][0] > notes[1][0]):
            mapping[o] = notes[0][1]
            pris.add(notes[0][1])
    return mapping


def rattacher(old_root, new_root, doc_id: str) -> int:
    """Une correction de l'OCR change le texte d'origine d'un segment, donc la clé de ses décisions de
    normalisation : sans rattachement, elles ne retrouveraient plus leur segment et la TEI régénérée
    reprendrait la normalisation automatique. On compare l'ancienne TEI et la nouvelle segment par segment
    (même xml:id, sinon n'importe où
    dans le livre si la mise en page a décalé les numéros ; texte très proche, « ayat » devenu « ayãt ») et on renomme la clé dans les
    fichiers de normalisation du livre. Renvoie le nombre de segments rattachés."""
    xid = "{http://www.w3.org/XML/1998/namespace}id"
    old = {s.get(xid): orig_text(s) for s in old_root.iter(T("seg"))}
    new = {s.get(xid): orig_text(s) for s in new_root.iter(T("seg"))}
    norm = OUTPUT / doc_id / "norm"
    mapping = correspondances(old, new, set(last_decisions(norm / "decisions.jsonl")))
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


# --------------------------------------------------------------------------- report sur un nouveau découpage

def _jetons(textes: list[str]) -> tuple[list[str], list[int]]:
    """Mots d'une suite de segments, césures de fin de ligne recollées (« proſpe¬ » + « rer »), et pour
    chaque mot l'indice du segment où il commence."""
    mots, segs = [], []
    coupe = False
    for i, t in enumerate(textes):
        for w in t.split():
            if coupe:
                mots[-1] += w.rstrip("¬")
            else:
                mots.append(w.rstrip("¬"))
                segs.append(i)
            coupe = w.endswith("¬")
    return mots, segs


def _plier(w: str) -> str:
    import unicodedata
    w = w.lower().replace("ſ", "s").replace("v", "u").replace("j", "i")
    return "".join(c for c in unicodedata.normalize("NFD", w) if not unicodedata.combining(c))


def _correspondance(orig: list[str], norm: list[str]) -> list[int]:
    """Pour chaque mot d'origine, indice du mot normalisé où il commence (len(orig) + 1 bornes)."""
    sm = difflib.SequenceMatcher(None, [_plier(w) for w in orig], [_plier(w) for w in norm], autojunk=False)
    m = [0] * (len(orig) + 1)
    for _, i1, i2, j1, j2 in sm.get_opcodes():
        for a in range(i1, i2):
            m[a] = j1 + round((a - i1) * (j2 - j1) / max(1, i2 - i1))
    m[len(orig)] = len(norm)
    return m


def reporter(old_root, new_root, doc_id: str) -> int:
    """Un passage redécoupé (vers devenus prose, prose devenue vers, zone recollée à la page précédente…)
    change les segments, donc les clés des décisions de normalisation. Pour chaque nouveau segment sans
    décision humaine dont tous les mots se retrouvent, dans le même ordre, dans d'anciens segments tous
    tranchés par vous, la normalisation est recomposée à partir de vos textes (mot à mot) et inscrite comme
    décision (src « report »). Renvoie le nombre de décisions écrites."""
    path = OUTPUT / doc_id / "norm" / "decisions.jsonl"
    if not path.exists():
        return 0
    decisions = last_decisions(path)
    humain = {k: d for k, d in decisions.items() if not d["decision"].startswith("auto")}
    xid = "{http://www.w3.org/XML/1998/namespace}id"
    old = [orig_text(s) for s in old_root.iter(T("seg"))]
    new = [(s.get(xid), orig_text(s)) for s in new_root.iter(T("seg"))]
    if not humain or not any(t not in humain for _, t in new):
        return 0
    om, oseg = _jetons(old)
    nm, nseg = _jetons([t for _, t in new])
    # suites d'anciens segments tous tranchés : mots d'origine -> mots de votre texte
    norm_de: dict[int, tuple[int, int, list[str], list[int]]] = {}  # mot ancien -> (début, fin, texte, bornes)
    i = 0
    while i < len(old):
        if old[i] not in humain:
            i += 1
            continue
        j = i
        while j < len(old) and old[j] in humain:
            j += 1
        debut = oseg.index(i) if i in oseg else None
        fin = oseg.index(j) if j in oseg else len(om)
        if debut is not None:
            nt, _ = _jetons([humain[o]["text"] for o in old[i:j]])
            bornes = _correspondance(om[debut:fin], nt)
            for k in range(debut, fin):
                norm_de[k] = (debut, fin, nt, bornes)
        i = j
    sm = difflib.SequenceMatcher(None, om, nm, autojunk=False)
    vers_ancien = {}
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for d in range(j2 - j1):
                vers_ancien[j1 + d] = i1 + d
    lignes = []
    for s, (sid, txt) in enumerate(new):
        if txt in humain or s not in nseg:
            continue
        a = nseg.index(s)
        b = nseg.index(s + 1) if s + 1 in nseg else len(nm)
        anc = [vers_ancien.get(k) for k in range(a, b)]
        if None in anc or anc != list(range(anc[0], anc[0] + len(anc))) or anc[0] not in norm_de:
            continue
        debut, fin, nt, bornes = norm_de[anc[0]]
        if anc[-1] >= fin:
            continue  # le segment déborde sur un passage que vous n'avez pas tranché
        texte = " ".join(nt[bornes[anc[0] - debut]:bornes[anc[-1] + 1 - debut]])
        if texte:
            lignes.append({"key": txt, "seg_id": sid, "decision": "edit", "base": texte, "text": texte, "pairs": [],
                           "passe": "qwen", "src": "report",
                           "note": "passage redécoupé : normalisation recomposée à partir de vos décisions"})
    if lignes:
        with path.open("a", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in lignes)
    return len(lignes)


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
