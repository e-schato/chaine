"""Publie un livre dans le dépôt de son corpus : TEI nettoyée, identifiant public, catalogue.

    .venv/bin/python scripts/publier.py --id declarationdvro00henr
    .venv/bin/python scripts/publier.py --id adievfaitlaville00fdp --ustc 12345   # n° USTC trouvé à la main
    .venv/bin/python scripts/publier.py --id adievfaitlaville00fdp --hors-ustc    # livre absent de l'USTC
    .venv/bin/python scripts/publier.py --liste                                   # livres publiés
    .venv/bin/python scripts/publier.py --catalogue                               # refaire catalogue.csv

Identifiant public (nom du fichier TEI, adresse de la page sur le site) :
  - ustc-<n°> si le livre a une notice USTC : celle de l'Excel (ou de data/notices_choisies.tsv),
    ou un n° trouvé à la main, noté dans data/ustc_ajoutes.tsv ;
  - sinon eschato-<NNNN>, attribué une fois pour toutes, et seulement si l'on confirme que le livre
    est absent de l'USTC.
Un identifiant publié ne change plus : republier un livre (après corrections) garde son identifiant.

La TEI publiée est la TEI de travail sans ce qui est interne au projet : note et lien de secours de
l'Excel, mention « document de travail ». Les décisions de relecture, l'Excel et les listes de travail
ne sont jamais copiés. Le dépôt git du corpus n'est ni committé ni poussé : c'est à faire à la main.
"""
from __future__ import annotations

import argparse
import copy
import csv
import datetime
import re
import sys
from pathlib import Path

from lxml import etree

import batch
from blocages import blocages
from chemins import BASE, CORPUS_LIBELLES, DATA, OUTPUT

TEI_NS = "http://www.tei-c.org/ns/1.0"
NS = {"t": TEI_NS}
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"
PROJET = "e-schato"
LICENCE = ("CC BY 4.0", "https://creativecommons.org/licenses/by/4.0/")  # décidé le 2026-12-09
USTC_AJOUTES = DATA / "ustc_ajoutes.tsv"  # n° USTC trouvés à la main (doc_id, ustc, date) ; non publié
OCR_RELU = ("OCR relu : les lignes dont Qwen3.5-9B proposait de corriger la lecture ont été tranchées "
            "à la main ; les autres lignes sont celles de l'OCR.")
CHAMPS = ["identifiant", "titre", "annee", "ustc", "bibliotheque", "numerisation", "lien",
          "pages", "segments", "normalisation", "publie_le"]
INTERNE = ["non publié", "secours", "bloccato", "Apocalypse dans la littérature", "Projet Apocalypse"]


class Refus(Exception):
    """Publication impossible ; le message dit quoi faire."""


def T(tag: str) -> str:
    return f"{{{TEI_NS}}}{tag}"


def sub(parent, tag: str, text=None, **attrs):
    el = etree.SubElement(parent, T(tag), {k: str(v) for k, v in attrs.items()})
    if text is not None:
        el.text = str(text)
    return el


def texte(el) -> str:
    return " ".join("".join(el.itertext()).split()) if el is not None else ""


def tei_dir(corpus: Path | None = None) -> Path:
    return (corpus or CORPUS_LIBELLES) / "tei"


# --------------------------------------------------------------------------- lecture du corpus publié
def entete(path: Path, complet: bool = False) -> dict:
    """Informations du catalogue, lues dans l'en-tête d'une TEI publiée."""
    if complet:
        root = etree.parse(str(path)).getroot()
        header = root.find("t:teiHeader", NS)
    else:  # l'en-tête seulement : rapide, pour le tableau de bord
        root, header = None, None
        for _, el in etree.iterparse(str(path), events=("end",), tag=T("teiHeader")):
            header = el
            break
    if header is None:
        raise Refus(f"{path.name} : pas de teiHeader")
    bibl = header.find(".//t:sourceDesc/t:bibl", NS)
    get = lambda xp: texte(header.find(xp, NS))  # noqa: E731
    date = bibl.find("t:date", NS) if bibl is not None else None
    ref = bibl.find("t:ref", NS) if bibl is not None else None
    pub = header.find("t:fileDesc/t:publicationStmt/t:date", NS)
    info = {
        "identifiant": get("t:fileDesc/t:publicationStmt/t:idno[@type='e-schato']") or path.stem,
        "titre": get(".//t:sourceDesc/t:bibl/t:title"),
        "annee": (date.get("when") or texte(date)) if date is not None else "",
        "ustc": get(".//t:sourceDesc/t:bibl/t:idno[@type='USTC']"),
        "bibliotheque": get(".//t:sourceDesc/t:bibl/t:distributor"),
        "numerisation": get(".//t:sourceDesc/t:bibl/t:idno[@type='scan']"),
        "lien": ref.get("target", "") if ref is not None else "",
        "normalisation": "relue" if any(r.get(XML_ID) == "relecture-norm"
                                        for r in header.iterfind(".//t:respStmt", NS)) else "automatique",
        "publie_le": pub.get("when", "") if pub is not None else "",
    }
    if root is not None:
        info["pages"] = len(root.findall(".//t:body//t:pb", NS))
        info["segments"] = len(root.findall(".//t:body//t:reg", NS))
    return info


_cache: dict = {}


def registre(corpus: Path | None = None) -> dict[str, str]:
    """Livres publiés : identifiant de la numérisation (doc_id) -> identifiant public."""
    d = tei_dir(corpus)
    if not d.is_dir():
        return {}
    files = sorted(d.glob("*.xml"))
    cle = (str(d), tuple((f.name, f.stat().st_mtime_ns) for f in files))
    if _cache.get("cle") != cle:
        reg = {}
        for f in files:
            h = entete(f)
            if h["numerisation"]:
                reg[h["numerisation"]] = h["identifiant"]
        _cache.update(cle=cle, reg=reg)
    return dict(_cache["reg"])


def ecrire_catalogue(corpus: Path | None = None) -> Path:
    """catalogue.csv du dépôt, refait entièrement à partir des en-têtes des TEI publiées."""
    corpus = corpus or CORPUS_LIBELLES
    lignes = [entete(f, complet=True) for f in sorted(tei_dir(corpus).glob("*.xml"))]
    lignes.sort(key=lambda r: (str(r["annee"]), r["titre"]))
    dest = corpus / "catalogue.csv"
    tmp = dest.with_suffix(".csv.part")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=CHAMPS)
        w.writeheader()
        w.writerows({k: r.get(k, "") for k in CHAMPS} for r in lignes)
    tmp.replace(dest)
    return dest


def readme(corpus: Path) -> None:
    """README minimal du dépôt du corpus, s'il n'en a pas encore."""
    f = corpus / "README.md"
    if f.exists():
        return
    f.write_text(f"""# {PROJET} — corpus des libelles

Éditions TEI des libelles du projet {PROJET} (eschatologie et présence de l'Apocalypse dans les textes du XVIe siècle).

- `tei/` : une TEI par texte, nommée d'après son identifiant : `ustc-<n°>` (notice de l'Universal Short Title
  Catalogue) ou `eschato-<n°>` pour un texte absent de l'USTC. Un identifiant ne change jamais.
- `catalogue.csv` : liste des textes, produite à partir des en-têtes TEI.

Le texte est découpé en segments `<seg>`, chacun sous deux formes : diplomatique (`<orig>`, avec fins de ligne et
sauts de page) et normalisée (`<reg>`). Une normalisation relue à la main porte `@resp="#relecture-norm"` ;
`@cert="low"` signale une normalisation automatique incertaine. Les sauts de page (`<pb>`) renvoient aux images
IIIF de la bibliothèque qui conserve l'exemplaire.

Licence : [Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/deed.fr).
Manière de citer : à compléter.
""", encoding="utf-8")


# --------------------------------------------------------------------------- n° USTC trouvés à la main
def ustc_ajoutes() -> dict[str, int]:
    if not USTC_AJOUTES.exists():
        return {}
    out = {}
    for line in USTC_AJOUTES.read_text(encoding="utf-8").splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1].strip().isdigit():
            out[parts[0].strip()] = int(parts[1])
    return out


def noter_ustc(doc_id: str, ustc: int) -> None:
    cur = {}
    if USTC_AJOUTES.exists():
        cur = {l.split("\t")[0]: l for l in USTC_AJOUTES.read_text(encoding="utf-8").splitlines()[1:] if l.strip()}
    cur[doc_id] = f"{doc_id}\t{ustc}\t{datetime.date.today().isoformat()}"
    tmp = USTC_AJOUTES.with_suffix(".tsv.part")
    tmp.write_text("doc_id\tustc\tdate\n" + "\n".join(cur.values()) + "\n", encoding="utf-8")
    tmp.replace(USTC_AJOUTES)


# --------------------------------------------------------------------------- nettoyage de la TEI
def nettoyer(root, doc_id: str, ident: str, ustc: int | None, historique: list) -> None:
    today = datetime.date.today().isoformat()
    header = root.find("t:teiHeader", NS)
    fd = header.find("t:fileDesc", NS)

    for name in fd.iterfind("t:titleStmt/t:respStmt/t:name", NS):
        if name.text and "Apocalypse" in name.text:
            name.text = PROJET

    ps = fd.find("t:publicationStmt", NS)
    for c in list(ps):
        ps.remove(c)
    ps.text = None
    sub(ps, "publisher", PROJET)
    sub(ps, "idno", ident, type="e-schato")
    sub(ps, "date", today, when=today)
    av = sub(ps, "availability", status="free")
    sub(av, "licence", f"Creative Commons Attribution 4.0 International ({LICENCE[0]})", target=LICENCE[1])

    bibl = fd.find("t:sourceDesc/t:bibl", NS)
    for el in bibl.findall("t:note", NS):  # notes de correspondance de l'Excel
        bibl.remove(el)
    for el in bibl.findall("t:ref", NS):  # lien de secours de l'Excel
        if "secours" in texte(el):
            bibl.remove(el)
    idnos = bibl.findall("t:idno", NS)
    if ustc and not any(i.get("type") == "USTC" for i in idnos):
        el = etree.Element(T("idno"), type="USTC")
        el.text = str(ustc)
        apres = bibl.find("t:date", NS)
        (apres.addnext(el) if apres is not None else bibl.append(el))
    if not any(i.get("type") == "scan" for i in idnos):
        el = etree.Element(T("idno"), type="scan")
        el.text = doc_id
        ref = bibl.find("t:ref", NS)
        (ref.addprevious(el) if ref is not None else bibl.append(el))

    for p in header.iterfind("t:encodingDesc/t:p", NS):
        if p.text and "Texte non corrigé." in p.text:
            p.text = p.text.replace("Texte non corrigé.", OCR_RELU)

    rd = header.find("t:revisionDesc", NS)
    if rd is None:
        rd = sub(header, "revisionDesc")
    for ch in historique:
        rd.append(ch)
    verbe = "Republication" if historique else "Publication"
    sub(rd, "change", f"{verbe} dans le corpus {PROJET} sous l'identifiant {ident}", when=today)
    etree.indent(header, space="  ", level=1)


def verifier(root) -> None:
    header = copy.deepcopy(root.find("t:teiHeader", NS))
    for title in header.findall(".//t:title", NS):  # un titre peut contenir « secours » ou « Apocalypse »
        title.getparent().remove(title)
    head = etree.tostring(header, encoding="unicode")
    reste = [m for m in INTERNE if m in head]
    if reste:
        raise Refus(f"l'en-tête contient encore des mentions internes : {', '.join(reste)}")
    if root.find(".//t:sourceDesc//t:note", NS) is not None:
        raise Refus("l'en-tête contient encore une note de l'Excel")


# --------------------------------------------------------------------------- publication
def prochain_hors_ustc(identifiants) -> str:
    """Numéro suivant pour un texte absent de l'USTC : eschato-0001, eschato-0002…"""
    nums = [int(m.group(1)) for i in identifiants if (m := re.fullmatch(r"eschato-(\d+)", i))]
    return f"eschato-{max(nums, default=0) + 1:04d}"


def publier(doc_id: str, ustc: int | None = None, hors_ustc: bool = False, corpus: Path | None = None) -> dict:
    corpus = corpus or CORPUS_LIBELLES
    src = OUTPUT / doc_id / f"{doc_id}.tei.xml"
    if not src.exists():
        raise Refus(f"{doc_id} : pas encore de TEI.")
    if doc_id in batch.ecartes():
        raise Refus(f"{doc_id} est écarté du corpus.")
    if reste := blocages(doc_id):  # ordre de la chaîne : rien ne se publie avant d'avoir été entièrement relu
        raise Refus(f"{doc_id}, il reste à faire : {' ; '.join(reste)}.")
    root = etree.parse(str(src)).getroot()
    bibl = root.find(".//t:sourceDesc/t:bibl", NS)
    if bibl is None:
        raise Refus(f"{doc_id} : en-tête TEI sans sourceDesc/bibl.")
    ustc_tei = texte(bibl.find("t:idno[@type='USTC']", NS))
    ustc_tei = int(ustc_tei) if ustc_tei.isdigit() else None
    if ustc is not None:
        ustc = int(ustc)
        if ustc_tei and ustc_tei != ustc:
            raise Refus(f"{doc_id} a déjà le n° USTC {ustc_tei} (Excel), pas {ustc}.")
    else:
        ustc = ustc_tei or ustc_ajoutes().get(doc_id)

    reg = registre(corpus)
    existant = reg.get(doc_id)
    if existant:
        ident = existant
    elif ustc:
        ident = f"ustc-{ustc}"
        autre = next((d for d, i in reg.items() if i == ident), None)
        if autre:
            raise Refus(f"{ident} est déjà publié pour une autre numérisation ({autre}) : deux exemplaires de la "
                        "même édition. À trancher à la main.")
    elif hors_ustc:
        ident = prochain_hors_ustc(reg.values())
    else:
        raise Refus(f"{doc_id} n'a pas de n° USTC. Cherchez le livre sur ustc.ac.uk : s'il y est, publiez avec son "
                    "n° ; sinon, confirmez qu'il est absent de l'USTC : il recevra un numéro eschato-NNNN, définitif.")

    dest = tei_dir(corpus) / f"{ident}.xml"
    historique = []
    if existant and dest.exists():  # garder la trace des publications précédentes
        old = etree.parse(str(dest)).getroot()
        historique = [c for c in old.iterfind(".//t:revisionDesc/t:change", NS)
                      if texte(c).startswith(("Publication", "Republication"))]
    nettoyer(root, doc_id, ident, ustc, historique)
    verifier(root)

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".xml.part")
    etree.ElementTree(root).write(str(tmp), encoding="utf-8", xml_declaration=True)
    tmp.replace(dest)
    if ustc and not ustc_tei and ustc_ajoutes().get(doc_id) != ustc:
        noter_ustc(doc_id, ustc)
    readme(corpus)
    ecrire_catalogue(corpus)
    try:
        lieu = dest.relative_to(BASE)
    except ValueError:
        lieu = dest
    return {"id": ident, "deja": bool(existant), "chemin": str(lieu), "ustc": ustc}


# --------------------------------------------------------------------------- envoi sur GitHub (bouton du tableau)

ENVOYABLES = ("tei/", "catalogue.csv", "README.md")  # seuls fichiers que le tableau envoie lui-même


def _git(corpus: Path, *args, timeout: int = 20):
    import os
    import subprocess
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")  # jamais d'invite de mot de passe : échec franc
    return subprocess.run(["git", "-C", str(corpus), *args], capture_output=True, text=True, timeout=timeout, env=env)


def a_envoyer(corpus: Path | None = None) -> dict:
    """Ce qui attend dans le dépôt du corpus : fichiers changés (non commités) et commits non poussés."""
    corpus = corpus or CORPUS_LIBELLES
    if not (corpus / ".git").exists():
        return {"fichiers": [], "commits": 0}
    st = _git(corpus, "status", "--porcelain", "--untracked-files=all")
    fichiers = [l[3:].strip().strip('"') for l in st.stdout.splitlines() if l.strip()]
    ahead = _git(corpus, "rev-list", "--count", "@{u}..HEAD")
    return {"fichiers": fichiers, "commits": int(ahead.stdout.strip() or 0) if ahead.returncode == 0 else 0}


def envoyer(corpus: Path | None = None) -> str:
    """Commite les TEI publiées et le catalogue, puis pousse le dépôt du corpus. Refuse tout autre fichier
    (rien d'interne ne doit partir : Excel, choix de notices, décisions…)."""
    corpus = corpus or CORPUS_LIBELLES
    etat = a_envoyer(corpus)
    autres = [f for f in etat["fichiers"] if not f.startswith(ENVOYABLES)]
    if autres:
        raise Refus("fichiers inattendus dans le dépôt du corpus, à regarder à la main : " + ", ".join(autres))
    if etat["fichiers"]:
        ids = sorted({Path(f).stem for f in etat["fichiers"] if f.startswith("tei/")})
        _git(corpus, "add", "--", *etat["fichiers"])
        msg = ("Publication : " + ", ".join(ids)) if ids else "Catalogue mis à jour"
        c = _git(corpus, "commit", "-q", "-m", msg)
        if c.returncode:
            raise Refus("commit impossible : " + (c.stderr or c.stdout).strip()[:300])
    p = _git(corpus, "push", timeout=120)
    if p.returncode:
        raise Refus("envoi sur GitHub impossible (" + (p.stderr.strip().splitlines() or ["?"])[-1][:200]
                    + f"). Dans un terminal : cd {corpus} && git push")
    return "Corpus envoyé sur GitHub. Pour mettre le site à jour : Actions → « Publier le site »."


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--id", help="identifiant du livre dans la chaîne (dossier travail/output/<id>)")
    ap.add_argument("--ustc", type=int, help="n° USTC trouvé à la main (livre sans n° dans l'Excel)")
    ap.add_argument("--hors-ustc", action="store_true", help="le livre est absent de l'USTC : numéro eschato-NNNN")
    ap.add_argument("--liste", action="store_true", help="livres publiés")
    ap.add_argument("--catalogue", action="store_true", help="refaire catalogue.csv")
    args = ap.parse_args()
    if args.liste:
        for doc_id, ident in sorted(registre().items(), key=lambda x: x[1]):
            print(f"{ident}\t{doc_id}")
        return
    if args.catalogue:
        print(ecrire_catalogue())
        return
    if not args.id:
        ap.error("--id, --liste ou --catalogue")
    try:
        r = publier(args.id, args.ustc, args.hors_ustc)
    except Refus as e:
        sys.exit(f"Non publié : {e}")
    print(f"{args.id} {'republié' if r['deja'] else 'publié'} sous {r['id']} : {r['chemin']}")


if __name__ == "__main__":
    main()
