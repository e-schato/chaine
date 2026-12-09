"""Essai : Qwen relit la normalisation avec des exemples (vos décisions, corpus FreEMnorm), à comparer à la
relecture actuelle sans exemples. Rien n'est modifié dans les livres : ni décisions, ni TEI, ni qwen.jsonl.

Segments (choisis une fois pour toutes, plan.jsonl) :
- 50 segments que vous avez tranchés (votre texte sert de repère), répartis entre les livres ;
- 10 segments de livres terminés où Qwen sans exemples recopiait M2M100 (vous ne les avez pas vus) :
  pour voir si les exemples lui font trouver des erreurs, ou en inventer.
Les exemples ne viennent jamais du livre du segment : quand Qwen relit un livre, vous ne l'avez pas
encore tranché.

Résultats : travail/essais/exemples_norm/resultats.jsonl (reprise possible), page de comparaison
http://localhost:8760/essai/exemples-norm (tableau de bord) ou travail/essais/exemples_norm/rapport.html.
Calcul lourd (Qwen, ≈ 10 s par segment) : à lancer par la file du tableau de bord (« La machine »).

Usage : .venv/bin/python scripts/essai_exemples_norm.py --preparer   choisit les segments (léger)
        .venv/bin/python scripts/essai_exemples_norm.py              lance l'essai (refuse si un calcul tourne)
        .venv/bin/python scripts/essai_exemples_norm.py --rapport    réécrit seulement la page
"""
from __future__ import annotations

import argparse
import datetime
import difflib
import hashlib
import json
import os
import re
import subprocess
import time
from html import escape
from pathlib import Path

from fichiers import read_jsonl
from memory import last_decisions

from chemins import OUTPUT, DATA, ESSAIS
OUT = ESSAIS / "exemples_norm"
PLAN, RES, PAGE = OUT / "plan.jsonl", OUT / "resultats.jsonl", OUT / "rapport.html"
N_DECIDED, N_UNSEEN = 50, 10
HEAVY = re.compile(r"scripts/(ocr_pipeline|fix_dropcaps|qwen_check|make_tei|qwen_norm|apply_decisions|apply_norm)\.py")


def _order(doc: str, key: str) -> str:
    return hashlib.md5(f"{doc}\t{key}".encode()).hexdigest()  # ordre pseudo-aléatoire mais stable


def _round_robin(by_doc: dict[str, list[dict]], n: int) -> list[dict]:
    lists = [sorted(v, key=lambda x: _order(x["doc"], x["orig"])) for _, v in sorted(by_doc.items())]
    out = []
    while len(out) < n and any(lists):
        for lst in lists:
            if lst and len(out) < n:
                out.append(lst.pop(0))
    return out


def make_plan() -> list[dict]:
    decided, unseen = {}, {}
    for q in sorted((OUTPUT).glob("*/norm/qwen.jsonl")):
        doc = q.parent.parent.name
        dec = last_decisions(q.parent / "decisions.jsonl")
        finished = bool(json.loads((q.parent.parent / "etapes.json").read_text()).get("fait", {}).get("tranche_norm")) \
            if (q.parent.parent / "etapes.json").exists() else False
        for r in read_jsonl(q):
            item = {"doc": doc, "seg_id": r["seg_id"], "orig": r["orig"], "reg": r["reg"], "sans": r["qwen"]}
            d = dec.get(r["orig"])
            if d and not d["decision"].startswith("auto"):
                decided.setdefault(doc, []).append(dict(item, groupe="tranché", decision=d["decision"], votre=d["text"]))
            elif not d and finished and r["qwen"].strip() == r["reg"].strip() and len(r["orig"]) > 40:
                unseen.setdefault(doc, []).append(dict(item, groupe="non vu"))
    return _round_robin(decided, N_DECIDED) + _round_robin(unseen, N_UNSEEN)


def load_plan(create: bool = False) -> list[dict]:
    if PLAN.exists():
        return read_jsonl(PLAN)
    if not create:
        return []
    plan = make_plan()
    OUT.mkdir(parents=True, exist_ok=True)
    PLAN.write_text("".join(json.dumps(p, ensure_ascii=False) + "\n" for p in plan), encoding="utf-8")
    return plan


def results() -> dict[str, dict]:
    return {r["seg_id"]: r for r in read_jsonl(RES)} if RES.exists() else {}


def etat() -> dict:
    """Pour le tableau de bord."""
    plan = load_plan()
    return {"total": len(plan), "fait": len(results()) if plan else 0}


def other_heavy() -> list[str]:
    out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    me = os.getpid()
    return [l.strip() for l in out.splitlines() if HEAVY.search(l) and int(l.split()[0]) != me]


def run(force: bool = False):
    if not force and (busy := other_heavy()):
        raise SystemExit("Un calcul tourne déjà ; l'essai attendra son tour dans la file du tableau de bord :\n  "
                         + "\n  ".join(b[:150] for b in busy))
    plan, done = load_plan(create=True), results()
    todo = [p for p in plan if p["seg_id"] not in done]
    print(f"{len(plan)} segments, {len(todo)} à relire", flush=True)
    if todo:
        from mlx_vlm import generate, load
        from mlx_vlm.prompt_utils import apply_chat_template

        from exemples_norm import Bank
        from qwen_norm import MODEL, make_prompt
        model, processor = load(MODEL)
        bank = Bank.load()
        with RES.open("a", encoding="utf-8") as fh:
            for n, p in enumerate(todo, 1):
                block, trace = bank.block(p["orig"], exclude_doc=p["doc"])
                prompt = apply_chat_template(processor, model.config, make_prompt(p["orig"], p["reg"], block),
                                             num_images=0, enable_thinking=False)
                t = time.time()
                res = generate(model, processor, prompt, max_tokens=2 * len(p["reg"]) + 40, temperature=0.0, verbose=False)
                text = (res.text if hasattr(res, "text") else res).strip().splitlines()
                fh.write(json.dumps({"seg_id": p["seg_id"], "avec": text[0].strip() if text else "",
                                     "secs": round(time.time() - t, 2), **trace}, ensure_ascii=False) + "\n")
                fh.flush()
                print(f"{n}/{len(todo)} {p['seg_id']} {time.time() - t:.1f} s", flush=True)
    PAGE.write_text(rapport_html(), encoding="utf-8")
    print(f"page : {PAGE}")


# --------------------------------------------------------------------------- page de comparaison
def diff_html(base: str, text: str) -> str:
    a, b = base.split(), text.split()
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            out.append(escape(" ".join(a[i1:i2])))
            continue
        if i2 > i1:
            out.append(f"<del>{escape(' '.join(a[i1:i2]))}</del>")
        if j2 > j1:
            out.append(f"<ins>{escape(' '.join(b[j1:j2]))}</ins>")
    return " ".join(out)


def near(a: str, b: str) -> str:
    """Exemple presque identique au segment (livre jumeau, formule répétée) : il donne presque la réponse."""
    r = difflib.SequenceMatcher(None, a.split(), b.split(), autojunk=False).ratio()
    return ' <b class="warn">presque identique au segment</b>' if r >= 0.8 else ""


def rapport_html() -> str:
    plan, res = load_plan(), results()
    norm = lambda s: " ".join(s.split())  # noqa: E731
    cards = {"tranché": [], "non vu": []}
    for p in plan:
        r = res.get(p["seg_id"])
        votre = p.get("votre")
        rows = [("Texte d'origine", f'<div class="t orig">{escape(p["orig"])}</div>'),
                ("M2M100", f'<div class="t">{escape(p["reg"])}</div>')]

        def line(label, text):
            same_m2m = norm(text) == norm(p["reg"])
            tag = ' <span class="ok">= votre texte</span>' if votre is not None and norm(text) == norm(votre) else ""
            body = '<span class="id">identique à M2M100</span>' if same_m2m else diff_html(p["reg"], text)
            return label + tag, f'<div class="t">{body}</div>'
        rows.append(line("Qwen sans exemples", p["sans"]))
        rows.append(line("Qwen avec exemples", r["avec"]) if r else ("Qwen avec exemples", '<div class="id">pas encore relu</div>'))
        if votre is not None:
            rows.append((f"Votre texte ({escape(p['decision'])})", f'<div class="t votre">{diff_html(p["reg"], votre)}</div>'))
        ex = ""
        if r and (r["exemples"] or r["glossaire"]):
            ex = "<details><summary>Ce qui a été montré à Qwen</summary><ul>" + "".join(
                f"<li>{escape(e['src'])} → {escape(e['tgt'])} <span class='id'>({'vos décisions' if e['own'] else 'FreEMnorm'}, {escape(e['doc'])})</span>"
                f"{near(e['src'], p['orig'])}</li>" for e in r["exemples"]) + "".join(
                f"<li>{escape(g['mot'])} → {escape(g['norm'])} <span class='id'>(glossaire, {escape(g['source'])}, {g['n']}×)</span></li>"
                for g in r["glossaire"]) + "</ul></details>"
        cards[p["groupe"]].append(f'<div class="card"><div class="id">{escape(p["doc"])} · {escape(p["seg_id"])}'
                                  f'{" · " + str(r["secs"]) + " s" if r else ""}</div><table>'
                                  + "".join(f"<tr><th>{a}</th><td>{b}</td></tr>" for a, b in rows) + f"</table>{ex}</div>")
    src = (DATA / "freemnorm" / "SOURCE.txt")
    commit = re.search(r"commit (\w{10})", src.read_text(encoding="utf-8")) if src.exists() else None
    head = (f"<p>{len(res)} / {len(plan)} segments relus avec exemples"
            f"{' (FreEMnorm, commit ' + commit.group(1) + ')' if commit else ''} · page faite le "
            f"{datetime.datetime.now():%Y-%m-%d %H:%M}. Différences surlignées par rapport à M2M100. "
            "Les exemples ne viennent jamais du livre du segment.</p>")
    return f"""<!doctype html><html lang="fr"><meta charset="utf-8"><title>Essai : exemples pour Qwen</title>
<style>body{{font:15px/1.5 system-ui,sans-serif;max-width:1100px;margin:2em auto;padding:0 1em;color:#222}}
.card{{border:1px solid #ddd;border-radius:6px;padding:.6em .8em;margin:1em 0}}table{{border-collapse:collapse;width:100%}}
th{{text-align:left;vertical-align:top;font-weight:600;width:13em;padding:.2em .6em .2em 0;font-size:14px}}
.t{{font:17px/1.5 "Junicode",Georgia,serif}}.orig{{background:#f3efe4;padding:0 .3em}}.votre{{background:#eef3fb;padding:0 .3em}}
del{{background:#f4c7c7;text-decoration:none}}ins{{background:#bfe5bf;text-decoration:none}}
.id{{color:#777;font-size:13px}}.warn{{color:#a33;font-size:13px}}.ok{{color:#2a7a2a;font-size:13px}}a{{color:#2a4fa3}}</style>
<p><a href="/">← Tableau de bord</a></p>
<h1>Essai : exemples de normalisation pour Qwen</h1>{head}
<h2>Segments que vous avez tranchés ({len(cards["tranché"])})</h2>{"".join(cards["tranché"])}
<h2>Segments où Qwen sans exemples recopiait M2M100 ({len(cards["non vu"])})</h2>
<p class="id">Vous ne les avez pas vus (livres terminés) : une proposition ici est soit une erreur trouvée, soit une erreur inventée.</p>
{"".join(cards["non vu"])}</html>"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--preparer", action="store_true", help="choisir les segments seulement")
    ap.add_argument("--rapport", action="store_true", help="réécrire seulement la page")
    ap.add_argument("--forcer", action="store_true", help="lancer même si un autre calcul tourne")
    args = ap.parse_args()
    if args.preparer:
        plan = load_plan(create=True)
        print(f"{len(plan)} segments choisis -> {PLAN}")
        for g in ("tranché", "non vu"):
            docs = {}
            for p in plan:
                if p["groupe"] == g:
                    docs[p["doc"]] = docs.get(p["doc"], 0) + 1
            print(f"  {g} : " + ", ".join(f"{d} {n}" for d, n in docs.items()))
        PAGE.write_text(rapport_html(), encoding="utf-8")
    elif args.rapport:
        PAGE.write_text(rapport_html(), encoding="utf-8")
        print(f"page : {PAGE}")
    else:
        run(args.forcer)


if __name__ == "__main__":
    main()
