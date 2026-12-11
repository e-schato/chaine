"""Relecture de la normalisation (<reg>) par Qwen3.5, en texte seul.

Pour chaque <seg> normalisé de la TEI : Qwen reçoit le texte d'origine (recollé, ſ conservé)
et la normalisation de M2M100, et renvoie la normalisation corrigée (ou identique).
Sortie : output/<id>/norm/qwen.jsonl, une ligne par segment, clé = texte d'origine recollé
(stable si la TEI est régénérée), avec reprise possible.

Option --exemples : la consigne reçoit en plus, pour chaque segment, des normalisations déjà validées
qui contiennent ses mots rares (vos décisions, puis le corpus FreEMnorm) et un petit glossaire
(scripts/exemples_norm.py). Pas encore utilisée par la chaîne : essai en cours (essai_exemples_norm.py).

Usage : .venv/bin/python scripts/qwen_norm.py --id histoireampleett00lach [--limit 20] [--exemples]
"""
from __future__ import annotations

import argparse
import json
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

import hors_ligne  # noqa: E402
hors_ligne.configure()  # modèles en cache : jamais de connexion à Hugging Face

from fichiers import read_jsonl  # noqa: E402
from lxml import etree  # noqa: E402

from tei_segments import MARK, T, plain  # noqa: E402

from chemins import OUTPUT
MODEL = "mlx-community/Qwen3.5-9B-MLX-4bit"

# Consigne retenue après essai : une version « prudente » (normalisation donnée en premier, interdiction
# explicite de recopier l'original) ne recopiait plus l'original mais perdait les meilleures corrections
# (« lorsqu'il j'y » -> « lorsque j'y », « faisait édités âmes » -> « en cesdites années »). On garde
# celle-ci ; les retours à la graphie d'origine sont écartés automatiquement dans decide_norm.py.
PROMPT = """Tu relis la normalisation automatique d'un imprimé français du XVIe siècle.
Normaliser = écrire le même texte en orthographe moderne : graphies modernes (ſ→s, u/v, i/j, y→i, accents, \
« eſtoit »→« était », « &»→« et », abréviations développées, mots coupés recollés), sans changer les mots, \
leur ordre ni la syntaxe. Les noms propres gardent leur forme. Les mots anciens restent (« encores », « ladite »).

Texte d'origine : {orig}
Normalisation automatique : {reg}

Si la normalisation automatique est correcte, recopie-la exactement. Sinon, corrige seulement ses erreurs : \
mot mal compris ou inventé, mot oublié ou ajouté, graphie non modernisée, erreur de lecture évidente du texte \
d'origine (ex. « leut » pour « leur »). Ne réécris pas les tournures. Réponds uniquement par la normalisation, \
sur une seule ligne."""


def make_prompt(orig: str, reg: str, block: str = "") -> str:
    """Consigne pour un segment ; block : exemples et glossaire (exemples_norm.Bank.block), insérés avant le texte."""
    text = PROMPT.format(orig=orig, reg=reg)
    if block:
        text = text.replace("\n\nTexte d'origine :", "\n\n" + block + "\n\nTexte d'origine :", 1)
    return text


def orig_text(seg) -> str:
    """Texte d'origine recollé, comme pour la normalisation (césures, lettrine)."""
    orig = seg.find(T("orig"))
    stream, marks = orig.text or "", []
    for child in orig:
        stream += MARK + (child.tail or "")
        marks.append(child)
    return plain(stream, marks)


def segments(doc_id: str):
    tree = etree.parse(str(OUTPUT / doc_id / f"{doc_id}.tei.xml"))
    for seg in tree.iter(T("seg")):
        reg = seg.find(T("reg"))
        if reg is not None and reg.text:
            yield seg.get("{http://www.w3.org/XML/1998/namespace}id"), orig_text(seg), reg.text, reg.get("cert")


def sans_qwen(doc_id: str, out: Path, done: set[str]) -> int:
    """Livre où Qwen est désactivé : chaque segment est noté avec la normalisation automatique telle quelle
    (marque sans_qwen), pour que la relecture et les comptes du tableau fonctionnent comme d'habitude.
    Si Qwen est réactivé, ces lignes sont retirées et Qwen relit les segments (tableau, action qwen_norm_oui)."""
    n = 0
    with out.open("a", encoding="utf-8") as fh:
        for seg_id, orig, reg, cert in segments(doc_id):
            if orig in done:
                continue
            fh.write(json.dumps({"seg_id": seg_id, "orig": orig, "reg": reg, "cert": cert, "qwen": reg,
                                 "sans_qwen": True}, ensure_ascii=False) + "\n")
            done.add(orig)
            n += 1
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--id", required=True)
    ap.add_argument("--limit", type=int, help="nombre maximal de segments (tests)")
    ap.add_argument("--exemples", action="store_true", help="ajouter à la consigne des exemples validés (FreEMnorm, vos décisions)")
    args = ap.parse_args()

    out = OUTPUT / args.id / "norm" / "qwen.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    done = {d["orig"] for d in read_jsonl(out)} if out.exists() else set()
    if (out.parent / "sans_qwen").exists():  # Qwen désactivé pour ce livre (fiche du tableau) : pas de calcul
        sans_qwen(args.id, out, done)
        return

    from mlx_vlm import generate, load
    from mlx_vlm.prompt_utils import apply_chat_template
    model, processor = load(MODEL)
    bank = None
    if args.exemples:
        from exemples_norm import Bank
        bank = Bank.load()
    # livre dont vous avez déjà relu la normalisation : les phrases nouvelles vous seront toutes montrées
    from memory import last_decisions
    reprise = bool(done) and any(not d["decision"].startswith("auto")
                                 for d in last_decisions(out.with_name("decisions.jsonl")).values())
    n = 0
    with out.open("a", encoding="utf-8") as fh:
        for seg_id, orig, reg, cert in segments(args.id):
            if args.limit and n >= args.limit:
                break
            if orig in done:
                continue
            n += 1
            block, trace = bank.block(orig) if bank else ("", None)
            prompt = apply_chat_template(processor, model.config, make_prompt(orig, reg, block),
                                         num_images=0, enable_thinking=False)
            t = time.time()
            res = generate(model, processor, prompt, max_tokens=2 * len(reg) + 40, temperature=0.0, verbose=False)
            text = (res.text if hasattr(res, "text") else res).strip().splitlines()
            rec = {"seg_id": seg_id, "orig": orig, "reg": reg, "cert": cert,
                   "qwen": text[0].strip() if text else "", "secs": round(time.time() - t, 2)}
            if reprise:
                rec["reprise"] = True
            if trace is not None:
                rec["exemples"] = len(trace["exemples"]) + len(trace["glossaire"])
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            fh.flush()
            done.add(orig)


if __name__ == "__main__":
    main()
