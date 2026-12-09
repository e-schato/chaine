"""Lectures et écritures sûres.

Les lots tournent des semaines et peuvent être interrompus à tout moment (arrêt du lot,
coupure de courant). Un fichier n'est donc jamais réécrit sur place : on écrit à côté
(<nom>.part) puis on remplace d'un coup. Une ligne JSONL tronquée est ignorée (elle sera
refaite à la reprise) au lieu de bloquer la lecture de tout le fichier.
"""
from __future__ import annotations

import json
from pathlib import Path


def read_jsonl(path: Path) -> list[dict]:
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass  # ligne vide, ou tronquée par un arrêt brutal
    return out


def write_text(path: Path, text: str):
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def replace_book_rows(path: Path, doc_id: str, rows: list[dict]):
    """Remplace les lignes d'un livre dans un fichier JSONL commun à tous les livres (écriture sûre)."""
    others = [d for d in read_jsonl(path) if d.get("doc_id") != doc_id] if path.exists() else []
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in others + rows))


def write_xml(tree, path: Path):
    tmp = path.with_name(path.name + ".part")
    tree.write(str(tmp), encoding="UTF-8", xml_declaration=True)
    tmp.replace(path)
