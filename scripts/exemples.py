"""Données d'entraînement d'un livre remises à jour d'après ses décisions (entrainement/ocr et norm).

Appelé à chaque régénération de la TEI : une correction de transcription ou de cadre change le texte
d'origine des segments et l'image des lignes ; sans cela, des exemples restaient sur l'ancien texte.

Usage : .venv/bin/python scripts/exemples.py            (tous les livres qui ont des décisions)
        .venv/bin/python scripts/exemples.py --id coppiedeslettres00sixt
"""
from __future__ import annotations

import argparse

import decide
import decide_norm
from chemins import OUTPUT


def rafraichir(doc_id: str) -> tuple[int, int]:
    """Récrit les exemples du livre ; renvoie (lignes pour l'OCR, segments pour la normalisation)."""
    return (decide.ecrire_exemples(doc_id, OUTPUT / doc_id / "qwen" / "decisions.jsonl", recadrer=True),
            decide_norm.ecrire_exemples(doc_id))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--id")
    args = ap.parse_args()
    ids = [args.id] if args.id else sorted({p.parent.parent.name for p in OUTPUT.glob("*/*/decisions.jsonl")
                                            if p.parent.name in ("qwen", "norm")})
    for d in ids:
        print(d, *rafraichir(d))


if __name__ == "__main__":
    main()
