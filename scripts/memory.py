"""Mémoire des décisions prises dans les interfaces, commune à tous les livres.

La mémoire n'est pas un fichier qu'on incrémente : elle est recalculée à partir de toutes
les décisions humaines enregistrées (output/*/qwen/decisions.jsonl, dernière décision par
ligne et par passe), ce qui évite tout double comptage. Une même ligne peut être tranchée dans deux
passes (normalisation : relecture de Qwen, puis passe Claude partant du texte déjà corrigé) : ce sont
deux décisions distinctes, et la seconde n'efface pas ce que la première a appris. Les décisions automatiques (« auto_… ») ne sont
pas comptées, pour que la mémoire ne se renforce pas elle-même.
Une copie lisible est écrite dans memoire/<nom>.tsv (paire, acceptations, refus).

Règles (validées par S. Gabay) :
- une paire déjà refusée n'est plus proposée ;
- une paire acceptée au moins AUTO_MIN fois et jamais refusée est appliquée automatiquement,
  sauf si elle porte sur un mot court (≤ SHORT caractères), dont la correction dépend du contexte ;
- les autres restent à trancher, avec l'indication « déjà vue ».
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from fichiers import read_jsonl

from chemins import OUTPUT, MEMOIRE
AUTO_MIN = 2
SHORT = 3


def last_decisions(path: Path) -> dict:
    """Dernière décision par ligne, toutes passes confondues : c'est elle qui donne le texte final."""
    out = {}
    if path.exists():
        for d in read_jsonl(path):
            out[d.get("key") or d["line_id"]] = d  # key : segments de normalisation
    return out


def last_decisions_by_round(path: Path) -> dict:
    """Dernière décision par ligne et par passe (« qwen » par défaut) : ce que la mémoire apprend."""
    out = {}
    if path.exists():
        for d in read_jsonl(path):
            out[(d.get("key") or d["line_id"], d.get("passe", "qwen"))] = d
    return out


class Memory:
    def __init__(self, pattern: str, name: str, pairs_of):
        """pattern : glob des fichiers de décisions sous travail/output ; pairs_of(src, dst) -> paires (avant, après).
        Une décision porte le texte de départ dans « ocr » (OCR) ou « base » (normalisation)."""
        self.name, self.pairs_of = name, pairs_of
        self.counts: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])  # [acceptées, refusées]
        for path in sorted(OUTPUT.glob(pattern)):
            for d in last_decisions_by_round(path).values():
                self.add(d)

    def add(self, d: dict):
        if d["decision"].startswith("auto") or d["decision"] == "delete" or "pairs" not in d:  # ligne supprimée : rien à apprendre
            return
        proposed = [tuple(p) for p in d["pairs"]]
        if d["decision"] == "accept":
            kept, extra = proposed, []
        elif d["decision"] in ("ocr_kept", "kept"):  # proposition refusée
            kept, extra = [], []
        else:  # edit : ce que la personne a réellement écrit
            done = list(self.pairs_of(d.get("base", d.get("ocr")), d["text"]))
            kept = [p for p in proposed if p in done]
            extra = [p for p in done if p not in proposed]
        for p in proposed:
            self.counts[p][0 if p in kept else 1] += 1
        for p in extra:
            self.counts[p][0] += 1

    @staticmethod
    def short(pair, norm) -> bool:
        return len(norm(pair[0].replace(" ", ""))) <= SHORT

    def status(self, pair, norm) -> str:
        acc, rej = self.counts.get(tuple(pair), (0, 0))
        if rej:
            return "refused"
        if acc >= AUTO_MIN and not self.short(pair, norm):
            return "auto"
        return "seen" if acc else "new"

    def hint(self, pair) -> str:
        acc, rej = self.counts.get(tuple(pair), (0, 0))
        return f"{pair[0]} → {pair[1]} : acceptée {acc} fois" if acc else ""

    def write_tsv(self):
        out = MEMOIRE / f"{self.name}.tsv"
        out.parent.mkdir(exist_ok=True)
        with out.open("w", encoding="utf-8") as fh:
            fh.write("avant\taprès\tacceptée\trefusée\n")
            for (s, t), (a, r) in sorted(self.counts.items(), key=lambda kv: (-sum(kv[1]), kv[0])):
                fh.write(f"{s}\t{t}\t{a}\t{r}\n")
        return out
