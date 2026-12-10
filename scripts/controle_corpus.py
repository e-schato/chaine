"""Contrôle de non-régression sur le corpus réel, à lancer avant de committer un changement de
LADAS2TEI ou du découpage en segments (tei_segments.py) :

    .venv/bin/python scripts/controle_corpus.py            # tous les livres
    .venv/bin/python scripts/controle_corpus.py LIVRE ...  # quelques livres

Pour chaque livre, la TEI est reconstruite en mémoire avec le code actuel (rien n'est écrit) et comparée
à la TEI de travail. Sont signalés :
  - pages dans le désordre (sauts de page qui reculent) ;
  - décisions de normalisation humaines qui perdraient leur segment (ni texte identique, ni segment
    de même xml:id assez proche pour être rattaché) ;
  - paragraphes, titres ou vers non découpés en segments (donc ni normalisés ni affichés comme tels) ;
  - mots recollés de travers (« Re ligion ») : césure suivie d'une espace dans le texte normalisé.
Code de sortie 1 s'il y a un problème."""
from __future__ import annotations

import difflib
import re
import sys
import warnings

from lxml import etree

from chemins import OUTPUT, ROOT

sys.path.insert(0, str(ROOT / "vendor" / "LADAS2TEI"))
from ladas2tei.tei import build_tei  # noqa: E402

from memory import last_decisions  # noqa: E402
from qwen_norm import orig_text  # noqa: E402
from tei_segments import T, excluded, segment_tree  # noqa: E402

XID = "{http://www.w3.org/XML/1998/namespace}id"
warnings.filterwarnings("ignore")


def pages(root) -> list[int]:
    out = []
    for pb in root.iter(T("pb")):
        m = re.search(r"_page_(\d+)", pb.get("facs") or "")
        if m:
            out.append(int(m.group(1)))
    return out


def textes_decides(segments: list[str], decisions: dict) -> list[str]:
    """Suites de segments consécutifs qui ont tous une décision humaine, recollées : une ancienne phrase
    contenue dans l'une d'elles n'est pas perdue (ses morceaux ont chacun leur décision)."""
    out, cur = [], []
    for s in segments:
        d = decisions.get(s)
        if d and not d["decision"].startswith("auto"):
            cur.append(s)
        elif cur:
            out.append(" ".join(cur))
            cur = []
    if cur:
        out.append(" ".join(cur))
    return out


def controler(doc_id: str) -> list[str]:
    d = OUTPUT / doc_id
    files = sorted((d / "escriptorium").glob(f"{doc_id}_page_*.xml"))
    tei = d / f"{doc_id}.tei.xml"
    if not files or not tei.exists():
        return []
    root = build_tei(files).getroot()
    segment_tree(root, doc_id, None)
    old = etree.parse(str(tei)).getroot()
    pb = pages(root)
    pbs = [f"pages dans le désordre : {a} puis {b}" for a, b in zip(pb, pb[1:]) if b < a]

    new = {s.get(XID): orig_text(s) for s in root.iter(T("seg"))}
    ancien = {s.get(XID): orig_text(s) for s in old.iter(T("seg"))}
    par_texte = {v: k for k, v in ancien.items()}
    decisions = last_decisions(d / "norm" / "decisions.jsonl")
    couvert = textes_decides(list(new.values()), decisions)
    perdues = []
    for key, dec in decisions.items():
        if dec["decision"].startswith("auto") or key in new.values() or key not in par_texte:
            continue
        if any(key in c for c in couvert):
            continue  # phrase redécoupée (passage mis en vers…) dont chaque morceau a sa décision
        proche = new.get(par_texte[key])
        if proche and difflib.SequenceMatcher(None, key, proche, autojunk=False).ratio() >= 0.9:
            continue  # rattachée à la prochaine TEI (apply_norm.rattacher)
        perdues.append(f"décision perdue : {key[:90]!r}")

    blocs = []
    for el in root.find(f".//{T('body')}").iter(T("p"), T("head"), T("ab"), T("l")):
        if excluded(el) or el.find(f".//{T('seg')}") is not None:
            continue
        txt = "".join(t for t in el.itertext()).strip()
        if txt and not any(a.tag in (T("fw"), T("stamp"), T("note")) for a in el.iterancestors()):
            blocs.append(f"bloc non segmenté ({etree.QName(el).localname}) : {txt[:70]!r}")

    cesures = [f"césure mal recollée : {t[:90]!r}" for t in new.values() if re.search(r"\w[¬] \w", t)]
    return pbs + perdues + blocs + cesures


def main():
    livres = sys.argv[1:] or sorted(p.parent.name for p in OUTPUT.glob("*/*.tei.xml"))
    total = 0
    for doc_id in livres:
        pbs = controler(doc_id)
        total += len(pbs)
        print(f"{doc_id[:50]:50} {'ok' if not pbs else f'{len(pbs)} problème(s)'}")
        for p in pbs[:10]:
            print("    ", p)
    print("aucun problème" if not total else f"{total} problème(s)")
    sys.exit(1 if total else 0)


if __name__ == "__main__":
    main()
