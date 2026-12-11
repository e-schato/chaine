"""Conversion des ALTO (export type eScriptorium) en TEI.

Le corps est produit par LADAS2TEI (vendor/LADAS2TEI) ; le teiHeader est
remplacé par un en-tête construit à partir de la ligne correspondante de
l'Excel USTC (titre, année, n° USTC, bibliothèque source, lien).

Usage :
    .venv/bin/python scripts/make_tei.py --id histoireampleett00lach [--ustc 10307]

Si le lien du scan figure sur plusieurs lignes de l'Excel, la notice retenue se note dans
data/notices_choisies.tsv (identifiant, n° USTC, raison).
"""
from __future__ import annotations

import argparse
import re
import datetime
import importlib.metadata
import json
import sys
from pathlib import Path

import hors_ligne
hors_ligne.configure()  # modèles en cache : jamais de connexion à Hugging Face

import pandas as pd
from lxml import etree as ET

from chemins import ROOT, BASE, OUTPUT, DATA, EXCEL
sys.path.insert(0, str(ROOT / "vendor" / "LADAS2TEI"))
from ladas2tei.models import TeiConversion  # noqa: E402
from ladas2tei.tei import build_tei, write_tei  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tei_segments import segment_tree  # noqa: E402

CHOICES = DATA / "notices_choisies.tsv"  # scan présent sur plusieurs lignes : la notice retenue
TEI_NS = "http://www.tei-c.org/ns/1.0"
XML_NS = "http://www.w3.org/XML/1998/namespace"


def T(tag: str) -> str:
    return f"{{{TEI_NS}}}{tag}"


def sub(parent, tag, text=None, **attrs):
    el = ET.SubElement(parent, T(tag), {k.replace("_", ":") if k != "xml_id" else f"{{{XML_NS}}}id": str(v)
                                         for k, v in attrs.items()})
    if text is not None:
        el.text = str(text)
    return el


def chosen_ustc(doc_id: str) -> int | None:
    """N° USTC choisi à la main dans data/notices_choisies.tsv (même scan sur plusieurs lignes de l'Excel)."""
    if not CHOICES.exists():
        return None
    for line in CHOICES.read_text(encoding="utf-8").splitlines():
        p = line.split("\t")
        if len(p) >= 2 and p[0].strip() == doc_id and p[1].strip().isdigit():
            return int(p[1].strip())
    return None


def find_row(doc_id: str, ustc: int | None) -> dict:
    df = pd.read_excel(EXCEL)
    if ustc is None:
        ustc = chosen_ustc(doc_id)
    if ustc is not None:
        hit = df[df["USTC n."] == ustc]
    else:
        links = df["Link diretto al PDF"].fillna("").astype(str) + " " + df["Link di riserva"].fillna("").astype(str)
        # BSB : doc_id = <volume>_p<début>-<fin> ; on cherche le volume et la plage
        if m := re.fullmatch(r"(bsb\d+)_p(\d+)-(\d+)", doc_id):
            key = f"id={m.group(1)}&nr=1&ersteseite={m.group(2)}&letzteseite={m.group(3)}"
        else:
            key = doc_id
        # l'identifiant entier, pas le début d'un autre (arrestdelacourtd00fran ≠ arrestdelacourtd00fran_0,
        # letzteseite=12 ≠ letzteseite=123)
        hit = df[links.str.contains(r"(?<![\w.-])" + re.escape(key) + r"(?![\w-])", regex=True)]
    if len(hit) > 1 and ustc is None:
        cands = "\n".join(f"  ligne {n + 2} : USTC {r['USTC n.']:.0f}, {r['Anno']}, {r['Titolo']}"
                          for n, r in hit.iterrows())
        raise SystemExit(f"{len(hit)} lignes de l'Excel pour {doc_id} :\n{cands}\n"
                         f"Choisir la bonne : ajouter « {doc_id}<tab>n° USTC<tab>raison » à "
                         f"{CHOICES.relative_to(BASE)}")
    if len(hit) != 1:
        raise SystemExit(f"{len(hit)} ligne(s) trouvée(s) dans l'Excel pour {doc_id} / USTC {ustc}")
    row = hit.iloc[0].to_dict()
    return {k: (None if pd.isna(v) else v) for k, v in row.items()}


def build_header(row: dict, doc_id: str, encoder: str | None) -> ET._Element:
    header = ET.Element(T("teiHeader"))
    fd = sub(header, "fileDesc")

    ts = sub(fd, "titleStmt")
    sub(ts, "title", row["Titolo"])
    rs = sub(ts, "respStmt")
    sub(rs, "resp", "Transcription automatique (OCR) et encodage")
    sub(rs, "name", encoder or "Chaîne automatique D-FINE / kraken / LADAS2TEI", xml_id="resp1")

    ps = sub(fd, "publicationStmt")
    sub(ps, "p", "Document de travail non publié — projet e-schato.")
    sub(ps, "date", str(datetime.date.today()), when=str(datetime.date.today()))
    sub(ps, "idno", doc_id, type="local")

    sd = sub(fd, "sourceDesc")
    bibl = sub(sd, "bibl")
    sub(bibl, "title", row["Titolo"])
    if row.get("Anno"):
        anno = str(int(row["Anno"])) if isinstance(row["Anno"], (int, float)) else str(row["Anno"])
        sub(bibl, "date", anno, when=anno) if anno.isdigit() else sub(bibl, "date", anno)
    if row.get("USTC n."):
        sub(bibl, "idno", int(row["USTC n."]), type="USTC")
    if row.get("Fonte"):
        sub(bibl, "distributor", row["Fonte"])
    if row.get("Link diretto al PDF"):
        sub(bibl, "ref", "Numérisation utilisée", target=row["Link diretto al PDF"])
    if row.get("Link di riserva"):
        sub(bibl, "ref", f"Numérisation de secours ({row.get('Fonte di riserva') or 's.n.'})",
            target=row["Link di riserva"])
    if row.get("Note"):
        sub(bibl, "note", row["Note"])

    ed = sub(header, "encodingDesc")
    app_info = sub(ed, "appInfo")
    for ident, version, desc in [
        ("kraken", importlib.metadata.version("kraken"), "Segmentation en lignes (blla par défaut) et OCR"),
        ("dfine-kraken", importlib.metadata.version("dfine-kraken"), "Analyse de mise en page (modèle dfine_ladas)"),
        ("LADAS2TEI", "git", "Conversion ALTO LADaS vers TEI"),
    ]:
        app = sub(app_info, "application", ident=ident, version=version)
        sub(app, "desc", desc)
    sub(ed, "p", "Modèle OCR : catmus_s_long.mlmodel. Zones nommées selon SegmOnto / LADaS. "
                 "Texte non corrigé.")

    rd = sub(header, "revisionDesc")
    sub(rd, "change", "Génération automatique du TEI depuis les ALTO", when=str(datetime.date.today()), who="#resp1")
    return header


def make_normalizer(mode: str):
    if mode == "none":
        return None
    from normalize import Normalizer

    def run(texts):
        if mode in ("marian", "m2m"):
            return [(r, None) for r in Normalizer(mode)(texts)]
        marian, m2m = Normalizer("marian")(texts), Normalizer("m2m")(texts)
        return [(b, "high" if " ".join(a.split()) == " ".join(b.split()) else "low") for a, b in zip(marian, m2m)]
    return run


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--id", required=True)
    ap.add_argument("--ustc", type=int, help="n° USTC si l'identifiant n'apparaît pas dans les liens")
    ap.add_argument("--encoder", help="nom de la personne responsable de l'encodage")
    ap.add_argument("--out", type=Path, default=OUTPUT)
    ap.add_argument("--norm", default="both", choices=["none", "marian", "m2m", "both"],
                    help="normalisation des segments (both : M2M en <reg>, cert=low si Marian diffère)")
    args = ap.parse_args()

    alto_dir = args.out / args.id / "escriptorium"
    alto_files = sorted(p for p in alto_dir.glob("*.xml") if p.name != "METS.xml")
    row = find_row(args.id, args.ustc)

    tree = build_tei(alto_files, TeiConversion(title=row["Titolo"], metadata={}))
    root = tree.getroot()
    root.replace(root.find(T("teiHeader")), build_header(row, args.id, args.encoder))
    # <pb> : @n = numéro de la page dans le document source (_page_012 -> 12) ;
    # @facs = image en ligne (IIIF) si le livre vient d'un manifeste, sinon l'image locale ;
    # @corresp = identifiant IIIF de la page (canvas)
    iiif_path = args.out / args.id / "iiif.json"
    iiif = json.loads(iiif_path.read_text(encoding="utf-8")) if iiif_path.exists() else {}
    for i, pb in enumerate(root.iter(T("pb")), 1):
        xml = alto_dir / Path(pb.get("facs", "")).name
        # image sur le disque, sinon (image d'une page blanche supprimée à la main) celle de iiif.json
        names = [xml.with_suffix(e).name for e in (".png", ".jpg")]
        img = next((n for n in names if (alto_dir / n).exists()), None) or next((n for n in names if n in iiif), names[0])
        num = re.search(r"_page_(\d+)\.", img)
        pb.set("n", str(int(num.group(1))) if num else str(i))
        if img in iiif:
            pb.set("facs", iiif[img]["image"])
            pb.set("corresp", iiif[img]["canvas"])
        else:
            pb.set("facs", img)

    out = args.out / args.id / f"{args.id}.tei.xml"
    n_segs = segment_tree(root, args.id, make_normalizer(args.norm))
    if args.norm != "none":
        ed = root.find(f"{T('teiHeader')}/{T('encodingDesc')}")
        app_info = ed.find(T("appInfo"))
        app = sub(app_info, "application", ident="FreEMnorm", version="202503")
        sub(app, "desc", {"both": "Normalisation : M2M100 (reg) contrôlé par Marian",
                          "m2m": "Normalisation : M2M100", "marian": "Normalisation : Marian"}[args.norm])
        sub(ed, "p", "Texte découpé en segments (après . ; : ! ? puis virgules si trop long). <orig> : texte "
                     "diplomatique de l'OCR avec ses <lb/>/<pb/> ; <reg> : forme normalisée automatique "
                     "(ſ ramené à s avant normalisation)." +
                     (" @cert=\"low\" : Marian et M2M100 divergent." if args.norm == "both" else ""))
    print(f"{n_segs} segments")
    if args.norm != "none":
        # décisions déjà prises dans decide_norm.py : reportées à chaque régénération
        from apply_norm import apply_decisions, rattacher, reporter
        if out.exists() and (n := rattacher(ET.parse(str(out)).getroot(), root, args.id)):
            print(f"décisions de normalisation rattachées au texte corrigé : {n} segment(s)")
        if out.exists() and (n := reporter(ET.parse(str(out)).getroot(), root, args.id)):
            print(f"décisions de normalisation reportées sur le nouveau découpage : {n} segment(s)")
        if stats := apply_decisions(root, args.id):
            print(f"décisions de normalisation reportées : {dict(stats)}")

    write_tei(tree, out)
    print(f"TEI écrit : {out} ({len(alto_files)} pages)")
    if args.out == OUTPUT:
        import exemples  # le texte ou les cadres ont pu changer : données d'entraînement à jour
        print("exemples d'entraînement : {} ligne(s), {} segment(s)".format(*exemples.rafraichir(args.id)))


if __name__ == "__main__":
    main()
