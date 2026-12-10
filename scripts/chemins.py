"""Où la chaîne trouve ses données.

Le dépôt de la chaîne (ce dossier chaine/) ne contient que le code et la méthode. Les données de
travail, jamais publiées, sont dans un dossier voisin travail/ ; les données d'entraînement dans
entrainement/ (dataset Hugging Face) :

    e-schato/             dossier du projet (son nom importe peu)
    ├── chaine/          dépôt « chaîne » (scripts, méthode, .venv)
    ├── corpus-libelles/ dépôt du corpus (TEI publiées)
    ├── site/            dépôt du site
    ├── entrainement/    dataset d'entraînement (ocr/, norm/)
    └── travail/         excel/, data/, output/, models/, logs/, memoire/, essais/

Les variables d'environnement CHAINE_TRAVAIL, CHAINE_ENTRAINEMENT, CHAINE_CORPUS_LIBELLES et CHAINE_ONEDRIVE
permettent de les mettre ailleurs.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # dépôt de la chaîne
BASE = ROOT.parent                             # dossier du projet
TRAVAIL = Path(os.environ.get("CHAINE_TRAVAIL", BASE / "travail"))
ENTRAINEMENT = Path(os.environ.get("CHAINE_ENTRAINEMENT", BASE / "entrainement"))
CORPUS_LIBELLES = Path(os.environ.get("CHAINE_CORPUS_LIBELLES", BASE / "corpus-libelles"))  # dépôt du corpus (publié)

OUTPUT = TRAVAIL / "output"      # un dossier par livre : images, ALTO, TEI, décisions
DATA = TRAVAIL / "data"          # manifestes, PDF, FreEMnorm, listes de travail (écartés, notices choisies…)
MODELS = TRAVAIL / "models"      # modèles OCR, mise en page, normalisation
LOGS = TRAVAIL / "logs"
MEMOIRE = TRAVAIL / "memoire"    # mémoire des décisions (corrections reprises d'office)
ESSAIS = TRAVAIL / "essais"
EXCEL = TRAVAIL / "excel" / "USTC_libelli_link_accessibili_29nov.xlsx"  # catalogue de travail (non publié)
# OneDrive : livres archivés (archive_onedrive.sh) et sauvegarde quotidienne (sauvegarder.py)
ONEDRIVE = Path(os.environ.get("CHAINE_ONEDRIVE",
                               Path.home() / "Library" / "CloudStorage" / "OneDrive-UniversitédeGenève" / "github"))
SAUVEGARDE = ONEDRIVE / "e-schato_sauvegarde"
PY = str(ROOT / ".venv" / "bin" / "python")  # interpréteur de la chaîne (chaîne de caractères, pour subprocess)
