"""Tests de non-régression de la chaîne : chaque problème rencontré sur le corpus devient un test.

Les données de travail sont redirigées vers un dossier temporaire avant tout import des scripts :
les tests ne lisent ni n'écrivent jamais dans travail/, entrainement/ ou corpus-libelles/.
Lancer :  .venv/bin/python -m pytest -q tests vendor/LADAS2TEI/tests
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="chaine_tests_"))
for var, sub in (("CHAINE_TRAVAIL", "travail"), ("CHAINE_ENTRAINEMENT", "entrainement"),
                 ("CHAINE_CORPUS_LIBELLES", "corpus-libelles"), ("CHAINE_ONEDRIVE", "onedrive")):
    os.environ[var] = str(_TMP / sub)
(_TMP / "travail" / "output").mkdir(parents=True)

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "vendor" / "LADAS2TEI")]
