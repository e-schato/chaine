"""Sauvegarde quotidienne de ce qui est irremplaçable, vers OneDrive.

    .venv/bin/python scripts/sauvegarder.py            # seulement si elle n'a pas encore été faite aujourd'hui
    .venv/bin/python scripts/sauvegarder.py --forcer   # maintenant
    .venv/bin/python scripts/sauvegarder.py --etat     # dernière sauvegarde

Deux copies dans <OneDrive>/e-schato_sauvegarde/ (variable CHAINE_ONEDRIVE pour changer de dossier) :
  miroir/       copie à jour, où seuls les fichiers modifiés sont recopiés et où rien n'est jamais effacé :
                décisions de relecture, propositions de Qwen et de Claude, ALTO corrigés, TEI, mémoire, listes
                de travail, Excel, documents, essais, données d'entraînement (images de lignes comprises), code
                de la chaîne et du site ;
  instantanes/  une archive datée par jour (AAAA-MM-JJ.tar.gz) du travail humain et du code, sans images ;
                les 30 dernières sont gardées. Elle permet de revenir en arrière si un fichier est abîmé.
Ni les images des livres ni les modèles : ils se retéléchargent. Les livres déjà archivés sur OneDrive
(lien symbolique dans travail/output) sont ignorés. La sauvegarde marche hors ligne : OneDrive envoie
les fichiers quand le réseau revient. Le tableau de bord la lance une fois par jour.
"""
from __future__ import annotations

import argparse
import datetime
import json
import shutil
import sys
import tarfile
import threading
import time
from pathlib import Path

from chemins import BASE, ENTRAINEMENT, LOGS, ONEDRIVE, ROOT, SAUVEGARDE, TRAVAIL

GARDER = 30  # instantanés gardés
ETAT = LOGS / "sauvegarde.json"
RACINES = {"travail": TRAVAIL, "entrainement": ENTRAINEMENT, "chaine": ROOT, "site": BASE / "site", ".": BASE}

# travail humain et code : miroir + instantané quotidien
HUMAIN = [
    ("travail", "output/*/qwen/decisions.jsonl"),
    ("travail", "output/*/norm/decisions.jsonl"),
    ("travail", "output/*/mise_en_page/decisions.jsonl"),  # corrections de zones faites dans le tableau
    ("travail", "output/*/norm/claude*"),
    ("travail", "output/*/norm/etat.json"),
    ("travail", "output/*/etapes.json"),
    ("travail", "memoire/**/*"),
    ("travail", "data/*.tsv"),
    ("travail", "excel/**/*"),
    ("travail", "documents/**/*"),
    ("travail", "journal.md"),
    ("entrainement", "norm/**/*"),
    ("entrainement", "ocr/*.jsonl"),
    ("chaine", "scripts/*.py"), ("chaine", "scripts/*.html"), ("chaine", "scripts/*.sh"), ("chaine", "scripts/*.swift"),
    ("chaine", "README.md"), ("chaine", "requirements.txt"), ("chaine", "tests/*.py"),
    ("chaine", "vendor/LADAS2TEI/ladas2tei/*.py"), ("chaine", "vendor/LADAS2TEI/tests/*.py"),  # fork, si pas poussé
    ("site", "construire.py"), ("site", "static/*"), ("site", "README.md"), ("site", "requirements.txt"), ("site", "tests/*.py"),
    ("site", ".github/**/*"),
    (".", "LISEZMOI.md"),
]
# résultats de calculs longs (heures de Qwen ou d'OCR) : miroir seulement
CALCULS = [
    ("travail", "output/*/qwen/*.jsonl"),
    ("travail", "output/*/norm/*"),
    ("travail", "output/*/*.tei.xml"),
    ("travail", "output/*/iiif.json"),
    ("travail", "output/*/escriptorium/*.xml"),
    ("travail", "output/*/alto_raw/*.xml"),  # base des pages ; zones et cadres y sont corrigés à la main
    ("travail", "essais/**/*"),
    ("travail", "biblio/**/*"),  # bibliographie de travail : PDF retéléchargeables
    ("travail", "data/manifests/index.tsv"),
    ("entrainement", "**/*"),
]
IGNORER = (".DS_Store", ".part", ".tmp")
_verrou = threading.Lock()


def fichiers(motifs) -> dict[str, Path]:
    """Chemin dans la sauvegarde (racine/relatif) -> fichier local."""
    out = {}
    for nom, motif in motifs:
        racine = RACINES[nom]
        if not racine.is_dir():
            continue
        for f in racine.glob(motif):
            if not f.is_file() or f.name.startswith("~$") or f.name.endswith(IGNORER) or "__pycache__" in f.parts:
                continue
            rel = f.relative_to(racine)
            if any((racine / Path(*rel.parts[:i])).is_symlink() for i in range(1, len(rel.parts))):
                continue  # livre déjà archivé sur OneDrive
            out[str(Path(nom) / rel)] = f
    return out


def lire_etat() -> dict:
    try:
        return json.loads(ETAT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def ecrire_etat(etat: dict) -> None:
    ETAT.parent.mkdir(parents=True, exist_ok=True)
    tmp = ETAT.with_suffix(".json.part")
    tmp.write_text(json.dumps(etat, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(ETAT)


def faite_aujourdhui() -> bool:
    return lire_etat().get("date") == datetime.date.today().isoformat()


def copier(src: Path, dst: Path) -> bool:
    """Copie src si dst manque ou diffère (taille, date) ; renvoie True si copié."""
    try:
        s, d = src.stat(), dst.stat()
        if s.st_size == d.st_size and s.st_mtime <= d.st_mtime + 1:
            return False
    except FileNotFoundError:
        pass
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    shutil.copy2(src, tmp)
    tmp.replace(dst)
    return True


def sauvegarder(forcer: bool = False) -> dict:
    if not _verrou.acquire(blocking=False):
        return {"message": "Une sauvegarde est déjà en cours."}
    try:
        if not forcer and faite_aujourdhui():
            return {"message": "Sauvegarde déjà faite aujourd'hui."}
        etat = lire_etat()
        debut = time.time()
        if not ONEDRIVE.is_dir():
            etat.update(erreur=f"dossier OneDrive introuvable : {ONEDRIVE} (variable CHAINE_ONEDRIVE)",
                        essai=time.strftime("%Y-%m-%d %H:%M"))
            ecrire_etat(etat)
            return {"erreur": etat["erreur"]}
        humain = fichiers(HUMAIN)
        tout = {**fichiers(CALCULS), **humain}
        copies = sum(copier(f, SAUVEGARDE / "miroir" / rel) for rel, f in sorted(tout.items()))

        jour = datetime.date.today().isoformat()
        inst = SAUVEGARDE / "instantanes" / f"{jour}.tar.gz"
        inst.parent.mkdir(parents=True, exist_ok=True)
        tmp = inst.with_name(inst.name + ".part")
        with tarfile.open(tmp, "w:gz") as tar:
            for rel, f in sorted(humain.items()):
                tar.add(f, arcname=rel)
        tmp.replace(inst)
        anciens = sorted(inst.parent.glob("????-??-??.tar.gz"))[:-GARDER]
        for a in anciens:
            a.unlink()

        etat = {"date": jour, "heure": time.strftime("%H:%M"), "fichiers": len(tout), "copies": copies,
                "instantane": inst.name, "taille_instantane": inst.stat().st_size,
                "instantanes": len(list(inst.parent.glob("????-??-??.tar.gz"))),
                "duree_s": round(time.time() - debut, 1), "destination": str(SAUVEGARDE), "erreur": None}
        ecrire_etat(etat)
        return {"message": f"Sauvegarde faite : {len(tout)} fichiers ({copies} recopiés), instantané {inst.name} "
                           f"({etat['taille_instantane'] / 1e6:.1f} Mo)."}
    except OSError as e:
        etat = lire_etat()
        etat.update(erreur=f"{type(e).__name__} : {e}", essai=time.strftime("%Y-%m-%d %H:%M"))
        ecrire_etat(etat)
        return {"erreur": etat["erreur"]}
    finally:
        _verrou.release()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--forcer", action="store_true", help="sauvegarder même si c'est déjà fait aujourd'hui")
    ap.add_argument("--etat", action="store_true", help="afficher la dernière sauvegarde")
    args = ap.parse_args()
    if args.etat:
        print(json.dumps(lire_etat(), ensure_ascii=False, indent=1))
        return
    r = sauvegarder(args.forcer)
    print(r.get("message") or r.get("erreur"))
    if r.get("erreur"):
        sys.exit(1)


if __name__ == "__main__":
    main()
