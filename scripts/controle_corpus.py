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
Code de sortie 1 s'il y a un problème.

Si le livre est publié (dépôt corpus-libelles), la TEI reconstruite est aussi comparée à la version
publiée, car « Refaire la TEI » remplace la TEI de travail et ferait passer un changement inaperçu :
  - problème : passage déplacé (ordre de lecture changé, ex. zone sans cadre lue en haut de page),
    décision de normalisation de la version publiée qui ne s'appliquerait plus ;
  - à vérifier : texte changé depuis la publication (corrections attendues, à republier).

Sont aussi listés, « à vérifier » à l'œil (sans faire échouer le contrôle) : les vers en retrait au milieu
d'un bloc de vers (MainZone-Lg), qui ouvrent sans doute une nouvelle strophe (2026-12-10, Mélusine)."""
from __future__ import annotations

import difflib
import re
import sys
import warnings

from lxml import etree

from chemins import OUTPUT, ROOT

sys.path.insert(0, str(ROOT / "vendor" / "LADAS2TEI"))
from ladas2tei.tei import build_tei  # noqa: E402

from apply_norm import correspondances  # noqa: E402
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


def sans_cesure(s: str) -> str:
    """« proſpe¬ » / « proſperer » : la césure disparaît quand les lignes sont recollées."""
    return re.sub(r"[¬\-]\s*", "", s).replace(" ", "")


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


ALTO = "{http://www.loc.gov/standards/alto/ns-v4#}"


def retraits(lignes: list[tuple[float, float, str]], lettrines: list[tuple[float, float]] = ()) -> list[int]:
    """Indices des vers en retrait dans un bloc de vers : (hpos, vpos, texte) par ligne, lettrines =
    (haut, bas) des lettrines de la page. Le retrait est mesuré par rapport à la médiane du bloc, en
    proportion de l'interligne (indépendant de la résolution de l'image). Ne sont pas retenus : la
    première ligne (le bloc commence déjà là), une ligne qui commence par une minuscule (fin de vers
    trop long reportée à la ligne, « membre »), une ligne à côté d'une lettrine."""
    if len(lignes) < 3:
        return []
    hs = sorted(h for h, _, _ in lignes[1:])
    marge = hs[len(hs) // 2]
    vs = [v for _, v, _ in lignes]
    ecarts = sorted(b - a for a, b in zip(vs, vs[1:]) if b > a)
    interligne = ecarts[len(ecarts) // 2] if ecarts else 50
    out = []
    for i, (h, v, txt) in enumerate(lignes):
        if i == 0 or h - marge < 0.35 * interligne:
            continue
        lettre = next((c for c in txt if c.isalpha()), "")
        if not lettre or not lettre.isupper():
            continue
        if any(haut - 10 <= v <= bas + 10 for haut, bas in lettrines):
            continue
        out.append(i)
    return out


def strophes(files) -> list[str]:
    out = []
    for f in files:
        t = etree.parse(str(f))
        tags = {x.get("ID"): x.get("LABEL") for x in t.iter(f"{ALTO}OtherTag")}
        blocs = list(t.iter(f"{ALTO}TextBlock"))
        lettrines = [(float(b.get("VPOS") or 0), float(b.get("VPOS") or 0) + float(b.get("HEIGHT") or 0))
                     for b in blocs if "DropCapital" in (tags.get(b.get("TAGREFS")) or "")]
        page = int(re.search(r"_page_(\d+)", f.name).group(1))
        for b in blocs:
            if not (tags.get(b.get("TAGREFS")) or "").endswith("-Lg"):
                continue
            ls = [(float(l.get("HPOS") or 0), float(l.get("VPOS") or 0),
                   " ".join(s.get("CONTENT") or "" for s in l.iter(f"{ALTO}String"))) for l in b.iter(f"{ALTO}TextLine")]
            for i in retraits(ls, lettrines):
                out.append(f"p. {page} : nouvelle strophe ? {ls[i][2][:60]!r}")
    return out


def mots(segments: list[str]) -> list[str]:
    """Mots du texte, césures de fin de ligne recollées (« proſpe¬ rer » → « proſperer »)."""
    return re.sub(r"[¬]\s*", "", " ".join(segments)).split()


def comparer(avant: list[str], apres: list[str]) -> tuple[list[str], list[str]]:
    """Mots de la version publiée / de la nouvelle : (passages déplacés, autres changements)."""
    sm = difflib.SequenceMatcher(None, avant, apres, autojunk=False)
    ops = [o for o in sm.get_opcodes() if o[0] != "equal"]
    retires = [" ".join(avant[i1:i2]) for tag, i1, i2, _, _ in ops if tag in ("delete", "replace")]
    ajoutes = [" ".join(apres[j1:j2]) for tag, _, _, j1, j2 in ops if tag in ("insert", "replace")]
    deplaces = [r for r in retires if len(r.split()) >= 3 and any(r in a for a in ajoutes)]
    autres = [f"« {' '.join(avant[i1:i2])[:50]} » → « {' '.join(apres[j1:j2])[:50]} »" for tag, i1, i2, j1, j2 in ops
              if " ".join(avant[i1:i2]) not in deplaces and " ".join(apres[j1:j2]) not in deplaces]
    return deplaces, autres


def tei_publiee(doc_id: str):
    import publier
    ident = publier.registre().get(doc_id)
    p = publier.tei_dir() / f"{ident}.xml" if ident else None
    return etree.parse(str(p)).getroot() if p and p.exists() else None


A_VERIFIER: dict[str, list[str]] = {}  # rempli par controler() : différences attendues avec la version publiée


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
    pub = tei_publiee(doc_id)
    deplaces = []
    A_VERIFIER[doc_id] = []
    if pub is not None:
        publie = [(s.get(XID), orig_text(s)) for s in pub.iter(T("seg"))]
        for k, v in publie:
            par_texte.setdefault(v, k)  # décisions appliquées dans la version publiée
        dep, autres = comparer(mots([v for _, v in publie]), mots(list(new.values())))
        deplaces = [f"passage déplacé depuis la publication : « {x[:80]} »" for x in dep]
        if autres:
            A_VERIFIER[doc_id].append(f"texte changé depuis la publication ({len(autres)} endroit(s)) : "
                                      + " ; ".join(autres[:3]))
    decisions = last_decisions(d / "norm" / "decisions.jsonl")
    couvert = textes_decides(list(new.values()), decisions)
    rattachees = correspondances(ancien, new, set(decisions))
    perdues = []
    for key, dec in decisions.items():
        if dec["decision"].startswith("auto") or key in new.values() or key not in par_texte:
            continue
        if any(sans_cesure(key) in sans_cesure(c) for c in couvert):
            continue  # phrase redécoupée (passage mis en vers…) dont chaque morceau a sa décision
        proche = new.get(par_texte[key])
        if key in rattachees:
            continue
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
    return pbs + deplaces + perdues + blocs + cesures


def main():
    livres = sys.argv[1:] or sorted(p.parent.name for p in OUTPUT.glob("*/*.tei.xml"))
    total = verifier = 0
    for doc_id in livres:
        pbs = controler(doc_id)
        avoir = A_VERIFIER.get(doc_id, []) + strophes(sorted((OUTPUT / doc_id / "escriptorium").glob(f"{doc_id}_page_*.xml")))
        total += len(pbs)
        verifier += len(avoir)
        etat = "ok" if not pbs else f"{len(pbs)} problème(s)"
        print(f"{doc_id[:50]:50} {etat}" + (f", {len(avoir)} à vérifier" if avoir else ""))
        for p in pbs[:10]:
            print("    ", p)
        for p in avoir:
            print("     à vérifier :", p)
    print("aucun problème" if not total else f"{total} problème(s)")
    if verifier:
        print(f"{verifier} point(s) à vérifier à l'œil (texte changé depuis la publication, nouvelle strophe ?)")
    sys.exit(1 if total else 0)


if __name__ == "__main__":
    main()
