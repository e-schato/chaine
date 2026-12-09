"""Synthèse des relectures Qwen : vitesse, taux de modification, et tri des changements.

Pour chaque ligne, diff mot à mot OCR -> Qwen. Un changement est classé :
- "graphie"  : identique après normalisation (ſ/s, accents, tildes, u/v, i/j) -> modernisation, à rejeter ;
- "lecture"  : vraie correction proposée -> à soumettre à la décision humaine.

Sorties : tableau récapitulatif (stdout) et output/<id>/qwen/propositions.tsv
Usage : .venv/bin/python scripts/qwen_compare.py --id histoireampleett00lach
"""
from __future__ import annotations

import argparse
import difflib
import statistics
import unicodedata
from pathlib import Path

from fichiers import read_jsonl

from chemins import OUTPUT


def norm(w: str) -> str:
    w = unicodedata.normalize("NFD", w.replace("ſ", "s").replace("’", "'").replace("‘", "'"))
    w = w.replace("̃", "n")  # tilde d'abréviation = nasale (tẽps ~ temps, dõné ~ donné)
    w = "".join(c for c in w if not unicodedata.combining(c)).replace("m", "n").replace("nn", "n")
    return w.lower().replace("v", "u").replace("j", "i").strip(".,;:!?¬-")


def changes(ocr: str, new: str):
    a = unicodedata.normalize("NFC", ocr).split()
    b = unicodedata.normalize("NFC", new).split()
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        src, dst = " ".join(a[i1:i2]), " ".join(b[j1:j2])
        kind = "graphie" if norm(src.replace(" ", "")) == norm(dst.replace(" ", "")) else "lecture"
        yield kind, src, dst


def load(path: Path) -> dict:
    return {d["line_id"]: d for d in read_jsonl(path)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", required=True)
    args = ap.parse_args()
    qdir = OUTPUT / args.id / "qwen"
    runs = {p.stem: load(p) for p in sorted(qdir.glob("*.jsonl"))}
    common = set.intersection(*(set(r) for r in runs.values()))

    print(f"Lignes communes : {len(common)}\n")
    print(f"{'modèle':10} {'s/ligne':>8} {'inchangées':>11} {'graphie seule':>14} {'lecture':>8} {'mots lecture':>13}")
    per_model = {}
    for name, run in runs.items():
        same = graph_only = reading = n_read = 0
        per_model[name] = {}
        for lid in common:
            d = run[lid]
            ch = list(changes(d["ocr"], d["qwen"]))
            reads = [(s, t) for k, s, t in ch if k == "lecture"]
            per_model[name][lid] = reads
            if not ch:
                same += 1
            elif not reads:
                graph_only += 1
            else:
                reading += 1
                n_read += len(reads)
        secs = statistics.mean(run[lid]["secs"] for lid in common)
        print(f"{name:10} {secs:8.2f} {same:11} {graph_only:14} {reading:8} {n_read:13}")

    names = list(runs)
    if len(names) == 2:
        a, b = names
        agree = sum(1 for lid in common if per_model[a][lid] and per_model[a][lid] == per_model[b][lid])
        print(f"\nLignes où les deux modèles proposent exactement la même correction de lecture : {agree}")

    out = qdir / "propositions.tsv"
    with out.open("w", encoding="utf-8") as fh:
        fh.write("page\tline_id\twc\tocr\t" + "\t".join(f"{n}_lecture" for n in names) + "\n")
        for lid in sorted(common, key=lambda l: (runs[names[0]][l]["page"], l)):
            if any(per_model[n][lid] for n in names):
                d = runs[names[0]][lid]
                cols = ["; ".join(f"{s} → {t}" for s, t in per_model[n][lid]) for n in names]
                fh.write(f"{d['page']}\t{lid}\t{d['wc']}\t{d['ocr']}\t" + "\t".join(cols) + "\n")
    print(f"\nPropositions de lecture : {out}")


if __name__ == "__main__":
    main()
