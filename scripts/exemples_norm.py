"""Exemples de normalisation montrés à Qwen (qwen_norm.py --exemples ; essai : essai_exemples_norm.py).

Deux réserves de paires « texte ancien -> normalisation » :
- vos décisions (output/*/norm/decisions.jsonl : dernière décision humaine de chaque segment, toutes passes) :
  même siècle, même OCR, vos choix ; elles passent en premier ;
- le corpus FreEMnorm (data/freemnorm/corpus, ≈ 34 000 paires, surtout du XVIIe s.) ; les textes
  d'avant 1630 sont favorisés.

Pour un segment, on choisit au plus 4 paires courtes qui contiennent ses mots les plus rares, en couvrant le
plus de mots différents ; puis un petit glossaire : pour ses mots rares, les normalisations attestées dans
les deux réserves (alignement mot à mot). Les mots sont comparés sur un squelette : minuscules, sans
accents, ſ=s, u=v, i=j ; les mots de moins de 4 lettres sont ignorés (trop fréquents, trop ambigus).

Test rapide (sans Qwen) : .venv/bin/python scripts/exemples_norm.py "Vous vſerez de ſa puiſſance & authorité"
"""
from __future__ import annotations

import csv
import difflib
import math
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from memory import last_decisions

from chemins import OUTPUT, DATA
FREEM = DATA / "freemnorm"
MAX_LEN = 220      # longueur maximale (texte ancien) d'une paire montrée à Qwen
EARLY = 1630       # textes FreEMnorm favorisés : imprimés avant cette date
K_EXAMPLES = 4
K_GLOSS = 8
TOO_COMMON = 0.03  # mot présent dans plus de 3 % des paires : ne sert pas à choisir les exemples


def skel(word: str) -> str:
    w = unicodedata.normalize("NFD", word.lower().replace("ſ", "s"))
    w = "".join(c for c in w if not unicodedata.combining(c)).replace("v", "u").replace("j", "i")
    return re.sub(r"\W", "", w)


def tokens(text: str) -> list[str]:
    """Mots du texte (coupés aux espaces et aux apostrophes), ponctuation retirée."""
    out = []
    for t in re.split(r"[\s'’]+", unicodedata.normalize("NFC", text)):
        t = re.sub(r"^\W+|\W+$", "", t)
        if t:
            out.append(t)
    return out


def freem_pairs() -> list[dict]:
    if not (FREEM / "corpus").exists():
        return []
    years = {}
    with open(FREEM / "TableOfContent.tsv", encoding="utf-8") as fh:
        for r in csv.DictReader(fh, delimiter="\t"):
            m = re.match(r"\d{4}", (r.get("Publication date") or "").strip())
            years[(r.get("file") or "").strip()] = int(m.group()) if m else None
    out, seen = [], set()
    for f in sorted((FREEM / "corpus").glob("*.tsv")):
        with open(f, encoding="utf-8") as fh:
            for line in fh:
                p = line.rstrip("\n").split("\t")
                if len(p) < 2 or not p[0].strip() or not p[1].strip() or p[0].strip() in seen:
                    continue
                seen.add(p[0].strip())
                out.append({"src": p[0].strip(), "tgt": p[1].strip(), "doc": f.name, "year": years.get(f.name),
                            "own": False})
    return out


def own_pairs() -> list[dict]:
    """Vos décisions de normalisation (décisions d'office de la mémoire exclues)."""
    out = []
    for path in sorted((OUTPUT).glob("*/norm/decisions.jsonl")):
        for key, d in last_decisions(path).items():
            if d["decision"].startswith("auto") or not d.get("text") or d["text"] == key:
                continue
            out.append({"src": key, "tgt": d["text"], "doc": path.parent.parent.name, "year": None, "own": True})
    return out


def align(src: str, tgt: str):
    """Paires (mot ancien, mot normalisé) alignées mot à mot (remplacements de même longueur seulement)."""
    a, b = tokens(src), tokens(tgt)
    sm = difflib.SequenceMatcher(None, [skel(x) for x in a], [skel(x) for x in b], autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal" or (op == "replace" and i2 - i1 == j2 - j1):
            yield from zip(a[i1:i2], b[j1:j2])


def sig(text: str) -> str:
    """Signature d'un texte : deux textes de même signature ne diffèrent que par la forme des caractères."""
    return " ".join(skel(t) for t in tokens(text))


class Bank:
    def __init__(self, pairs: list[dict]):
        self.pairs = [p for p in pairs if len(p["src"]) <= MAX_LEN]  # montrables
        for p in self.pairs:
            p["sig"] = sig(p["src"])
        self.index = defaultdict(list)
        for i, p in enumerate(self.pairs):
            for w in {skel(t) for t in tokens(p["src"]) if len(t) >= 4}:
                self.index[w].append(i)
        n = max(1, len(self.pairs))
        self.idf = {w: math.log(n / len(ix)) for w, ix in self.index.items()}
        self.common = {w for w, ix in self.index.items() if len(ix) > TOO_COMMON * n}
        self.lex = {True: defaultdict(Counter), False: defaultdict(Counter)}  # vos décisions / FreEMnorm
        for p in pairs:
            for old, new in align(p["src"], p["tgt"]):
                if len(old) >= 4:
                    self.lex[p["own"]][skel(old)][new.lower()] += 1

    @classmethod
    def load(cls) -> "Bank":
        return cls(own_pairs() + freem_pairs())

    def rare_words(self, text: str) -> list[str]:
        """Mots du segment (forme du texte), du plus rare au plus courant ; inconnus des réserves en dernier."""
        seen, out = set(), []
        for t in tokens(text):
            k = skel(t)
            if len(t) >= 4 and k not in seen and k not in self.common:
                seen.add(k)
                out.append(t)
        return sorted(out, key=lambda t: -self.idf.get(skel(t), 0))

    def examples(self, text: str, exclude_doc: str | None = None, k: int = K_EXAMPLES) -> list[dict]:
        todo = {skel(t) for t in self.rare_words(text) if skel(t) in self.index}
        cand = {i for w in todo for i in self.index[w]}
        own_sig = sig(text)
        picked = []
        while todo and len(picked) < k:
            best, score = None, 0.0
            for i in cand:
                p = self.pairs[i]
                if p["sig"] == own_sig or (exclude_doc and p["doc"] == exclude_doc):  # jamais le segment lui-même
                    continue
                gain = sum(self.idf[w] for w in {skel(t) for t in tokens(p["src"])} & todo)
                gain *= 2.0 if p["own"] else (1.3 if p["year"] and p["year"] < EARLY else 1.0)
                gain /= 1 + len(p["src"]) / 400  # à gain égal, la plus courte
                if gain > score:
                    best, score = i, gain
            if best is None or score < 1.0:
                break
            picked.append(self.pairs[best])
            cand.discard(best)
            todo -= {skel(t) for t in tokens(self.pairs[best]["src"])}
        return picked

    def glossary(self, text: str, k: int = K_GLOSS) -> list[dict]:
        """Normalisations attestées des mots rares du segment (seulement celles qui changent le mot)."""
        out = []
        for t in self.rare_words(text):
            key = skel(t)
            own, fre = self.lex[True].get(key, Counter()), self.lex[False].get(key, Counter())
            c = own or fre  # vos décisions d'abord
            if not c:
                continue
            top, n = c.most_common(1)[0]
            if top == t.lower().replace("ſ", "s") or (c is fre and n < 2):
                continue  # rien à apprendre, ou attesté une seule fois dans FreEMnorm
            alts = [(w, m) for w, m in c.most_common(3)[1:] if m >= max(2, 0.2 * n)]
            if t[0].isupper():  # la casse du texte
                top, alts = top[:1].upper() + top[1:], [(w[:1].upper() + w[1:], m) for w, m in alts]
            out.append({"mot": t, "norm": top, "n": n, "autres": alts, "source": "vos décisions" if c is own else "FreEMnorm"})
            if len(out) >= k:
                break
        return out

    def block(self, text: str, exclude_doc: str | None = None) -> tuple[str, dict]:
        """Bloc à insérer dans la consigne de Qwen, et ce qu'il contient (pour la trace)."""
        ex, gl = self.examples(text, exclude_doc), self.glossary(text)
        lines = []
        if ex:
            lines.append("Exemples de normalisations déjà validées dans des textes anciens (texte ancien → normalisation) :")
            lines += [f"- {p['src']} → {p['tgt']}" for p in ex]
        if gl:
            lines.append("Normalisations attestées de certains mots du texte d'origine :")
            lines += [f"- {g['mot']} → {g['norm']}" + "".join(f" (ou {w})" for w, _ in g["autres"]) for g in gl]
        trace = {"exemples": [{k: p[k] for k in ("src", "tgt", "doc", "own")} for p in ex], "glossaire": gl}
        return "\n".join(lines), trace


if __name__ == "__main__":
    import time
    t = time.time()
    bank = Bank.load()
    print(f"{len(bank.pairs)} paires montrables, dont {sum(p['own'] for p in bank.pairs)} de vos décisions "
          f"({time.time() - t:.1f} s)")
    for text in sys.argv[1:]:
        print("\n" + bank.block(text)[0])
