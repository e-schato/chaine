"""Interface de décision pour la normalisation : corrections de Qwen3.5 sur les <reg> de M2M100.

Pour chaque segment où Qwen propose autre chose que M2M100 (output/<id>/norm/qwen.jsonl) :
- les modifications qui ramènent un mot à sa graphie d'origine (« faisait » -> « faisoit »,
  recopie du texte ancien) sont écartées d'office ;
- la mémoire commune (memoire/norm.tsv) écarte les paires déjà refusées et applique
  celles acceptées au moins deux fois (mêmes règles que pour l'OCR, voir memory.py).

Propagation de vos corrections : un mot que vous avez corrigé (accepté ou édité) ailleurs, et jamais
refusé, est proposé dans les segments du livre que vous n'avez pas encore vus (segments sans proposition
de Qwen, ou écartés d'office). Ces cas ne sont jamais tranchés d'office : vous les validez un par un.

Passe Claude à la demande (--passe claude) : propositions écrites dans norm/claude.jsonl par
scripts/claude_norm.py, relues dans la même interface ; voir README.

Raccourcis : A accepter · O garder le texte du dessus (M2M100 ; texte actuel dans la passe Claude) · E éditer
(Entrée valide) · → / ← naviguer.
Décisions : output/<id>/norm/decisions.jsonl, clé = texte d'origine du segment (stable si la
TEI est régénérée). Report dans la TEI : scripts/apply_norm.py (fait aussi par make_tei.py).

Normalement servie par le tableau de bord (http://localhost:8760/livre/<id>/norm/ ou …/claude/).
Seule : .venv/bin/python scripts/decide_norm.py --id histoireampleett00lach [--port 8766] [--passe claude]
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import subprocess
import threading
import time
import unicodedata
from http.server import ThreadingHTTPServer
from pathlib import Path

import dialogues
import batch
import transcription
from decide import make_handler, units
from fichiers import read_jsonl, replace_book_rows
from memory import Memory, last_decisions
from qwen_compare import norm
from lxml import etree
from qwen_norm import orig_text
from tei_segments import T

from chemins import ROOT, OUTPUT, ENTRAINEMENT, PY, LOGS
ETAT = "etat.json"  # norm/etat.json : avancement lu par le tableau de bord


def round_decisions(dec_path: Path, passe: str) -> dict:
    """Dernière décision par segment pour une passe (« qwen » : relecture de Qwen et propagation ;
    « claude » : passe à la demande). Le report dans la TEI, lui, prend la dernière toutes passes confondues."""
    out = {}
    for d in read_jsonl(dec_path) if dec_path.exists() else []:
        if d.get("passe", "qwen") == passe:
            out[d["key"]] = d
    return out


def interface_decisions(cases: list[dict], dec_path: Path, passe: str) -> dict:
    """Décisions montrées dans l'interface : un cas proposé par la propagation n'est tranché que par vous."""
    done = round_decisions(dec_path, passe)
    if passe == "claude":  # une nouvelle proposition sur une phrase déjà tranchée lors d'une passe précédente
        lots = {c["key"]: c.get("lot") for c in cases}  # est un nouveau cas
        return {k: d for k, d in done.items() if k in lots and d.get("lot") == lots[k]}
    prop = {c["key"] for c in cases if c.get("src") == "mémoire"}
    return {k: d for k, d in done.items() if not (k in prop and d["decision"].startswith("auto"))}


def write_etat(doc_id: str, mem: Memory):
    """Avancement pour le tableau de bord : cas à trancher par vous (hors décisions d'office) et déjà tranchés ;
    « claude » : cas de la passe Claude encore à trancher (si elle a été faite)."""
    dec_path = OUTPUT / doc_id / "norm" / "decisions.jsonl"
    cases = qwen_cases(doc_id, mem)
    done = interface_decisions(cases, dec_path, "qwen")
    yours = {c["key"] for c in cases if c["key"] in done and not done[c["key"]]["decision"].startswith("auto")}
    mine = [c for c in cases if not c["auto"] or c["key"] in yours]  # déjà tranché par vous : compte même si la mémoire le ferait d'office
    etat = {"a_vous": len(mine), "par_vous": len(yours), "cas": len(cases),
            "propagation": sum(1 for c in cases if c.get("src") == "mémoire" and c["key"] not in yours)}
    if (dec_path.parent / "claude.jsonl").exists():
        cl = claude_cases(doc_id)
        cdone = interface_decisions(cl, dec_path, "claude")
        etat["claude"] = sum(1 for c in cl if c["key"] not in cdone)
        etat["claude_total"] = len(cl)
    tmp = dec_path.with_name(f"{ETAT}.{threading.get_ident()}.part")  # deux requêtes à la fois : un fichier chacune
    tmp.write_text(json.dumps(etat), encoding="utf-8")
    tmp.replace(dec_path.with_name(ETAT))


def refresh_etats(mem: Memory):
    """Recalcule l'avancement de tous les livres : une correction faite ici peut créer des propositions ailleurs."""
    for q in sorted((OUTPUT).glob("*/norm/qwen.jsonl")):
        try:
            write_etat(q.parent.parent.name, mem)
        except Exception as e:  # noqa: BLE001 — un livre illisible ne bloque pas l'interface
            print(f"avancement de {q.parent.parent.name} non recalculé : {e}")


TRAIN = ENTRAINEMENT / "norm"  # exemples pour adapter Qwen (ou M2M100) plus tard


def current_origs(doc_id: str) -> set[str] | None:
    """Textes d'origine des segments de la TEI actuelle (None si pas de TEI)."""
    tei = OUTPUT / doc_id / f"{doc_id}.tei.xml"
    return {orig_text(s) for s in etree.parse(str(tei)).getroot().iter(T("seg"))} if tei.exists() else None


def ecrire_exemples(doc_id: str) -> int:
    """Exemples d'entraînement du livre : une ligne par segment tranché par vous, avec le texte d'origine
    (source) et la dernière version retenue (cible), celle qui va dans la TEI. Les décisions d'office n'en
    sont pas : personne ne les a validées. Récrit à chaque décision : seule la version finale reste."""
    dec_path = OUTPUT / doc_id / "norm" / "decisions.jsonl"
    if not dec_path.exists():
        return 0
    current = current_origs(doc_id)
    rows = [{"doc_id": doc_id, "seg_id": d.get("seg_id"), "source": k, "cible": d["text"]}
            for k, d in last_decisions(dec_path).items() if not d["decision"].startswith("auto") and d.get("text")
            and (current is None or k in current)]  # pas de phrase dans une transcription abandonnée
    replace_book_rows(TRAIN / "segments.jsonl", doc_id, rows)
    return len(rows)


def _w(word: str) -> str:
    return re.sub(r"[^\w']", "", unicodedata.normalize("NFC", word.replace("ſ", "s").replace("’", "'")).lower())


def norm_pairs(base: str, text: str) -> list[tuple[str, str]]:
    return [(x, y) for x, y in units(base, text) if x != y]


OLD_SIGNS = re.compile("[ſ&]|[aeiouAEIOU]\u0303|[ãẽĩõũ]")


def regression(pair, old_words: set[str]) -> bool:
    """Vrai si la modification remet la graphie du texte d'origine à la place d'une forme moderne."""
    x, y = pair
    if OLD_SIGNS.search(y) and not OLD_SIGNS.search(x):
        return True  # ſ, &, voyelle tildée : jamais dans une normalisation
    ys = [_w(w) for w in y.split() if _w(w)]
    return bool(ys) and all(w in old_words for w in ys) and not all(_w(w) in old_words for w in x.split())


def apply(base: str, qwen: str, skip) -> str:
    out = [y if x != y and (x, y) not in skip else x for x, y in units(base, qwen)]
    return " ".join(w for w in out if w)


def learned_rules(mem: Memory | None) -> list[tuple[str, str]]:
    """Paires que vous avez acceptées ou écrites au moins une fois et jamais refusées, une seule forme
    corrigée par mot ; les plus longues d'abord (« avertissez nous » avant « nous »)."""
    if not mem:
        return []
    by_x: dict[str, set] = {}
    for (x, y), (acc, rej) in mem.counts.items():
        if acc and not rej and x and y and x != y:
            by_x.setdefault(x, set()).add(y)
    rules = [(x, next(iter(ys))) for x, ys in by_x.items() if len(ys) == 1]
    # pas les mots courts (« à » -> « a » vaut pour le latin, pas pour le français) ni les simples changements de casse
    rules = [(x, y) for x, y in rules if not Memory.short((x, y), norm) and x.lower() != y.lower()]
    return sorted(rules, key=lambda r: -len(r[0]))


def _skel(w: str) -> str:
    """Forme de comparaison : sans accents, ſ = s, u = v, i = j, minuscules."""
    w = unicodedata.normalize("NFD", w.replace("ſ", "s")).lower()
    w = "".join(ch for ch in w if ch.isalpha())
    return w.replace("v", "u").replace("j", "i")


def supported(pair: tuple[str, str], orig: str) -> bool:
    """La correction est attestée par le texte d'origine du segment : chaque mot corrigé ressemble
    à un mot de l'original (« ut » ~ « vt », « avertissez-nous » ~ « aduertiſſez nous »), au moins
    autant que le texte qu'il remplace. Cela écarte les corrections propres à un seul contexte
    (« devant » -> « dûment » là où l'original a « deuëment » ; « autorité » -> « authoritate »,
    appris sur un passage latin, dans une phrase française)."""
    words = [w for w in (_skel(w) for w in orig.split()) if w]

    def fit(text: str) -> list[float]:  # pour chaque mot : ressemblance avec le mot le plus proche de l'original
        return [max((difflib.SequenceMatcher(None, k, w).ratio() for w in words), default=0)
                for k in (_skel(p) for p in re.split(r"[\s'’-]+", text)) if k]

    fy, fx = fit(pair[1]), fit(pair[0])
    return bool(fy) and min(fy) >= 0.75 and sum(fy) / len(fy) >= (sum(fx) / len(fx) if fx else 0)


def propagate(base: str, rules: list[tuple[str, str]]) -> tuple[str, list[tuple[str, str]]]:
    s, used = f" {base} ", []
    for x, y in rules:
        if f" {x} " in s:
            s = s.replace(f" {x} ", f" {y} ")
            used.append((x, y))
    return s.strip(), used


# Fichier vide dans norm/ : pour ce livre, on saute la relecture de Qwen ; seules les propositions de Claude sont
# à trancher (vos décisions déjà prises restent appliquées).
SANS_QWEN = "sans_qwen"


def qwen_cases(doc_id: str, mem: Memory | None) -> list[dict]:
    """Cas de la relecture de Qwen, moins ceux que la passe Claude a repris : un segment que vous n'avez pas
    tranché ici et sur lequel Claude a fait une proposition se tranche dans la passe Claude (livre où l'on
    saute la relecture de Qwen, comme un texte italien que M2M100 ne sait pas normaliser). Sinon, une
    décision prise ensuite ici remplacerait celle de la passe Claude."""
    cases = build_cases(doc_id, mem)
    if (OUTPUT / doc_id / "norm" / SANS_QWEN).exists():  # relu directement par Claude : pas de cas de Qwen
        return []
    if not (OUTPUT / doc_id / "norm" / "claude.jsonl").exists():
        return cases
    done = round_decisions(OUTPUT / doc_id / "norm" / "decisions.jsonl", "qwen")
    yours = {k for k, d in done.items() if not d["decision"].startswith("auto")}
    # … ou tranchée lors d'une passe Claude précédente, dont claude.jsonl ne garde plus la proposition
    claude = {c["key"] for c in claude_cases(doc_id)} | set(round_decisions(OUTPUT / doc_id / "norm" / "decisions.jsonl", "claude"))
    return [c for c in cases if c["key"] in yours or c["key"] not in claude]


def claude_cases(doc_id: str) -> list[dict]:
    """Propositions de la passe Claude (norm/claude.jsonl, écrit par scripts/claude_norm.py)."""
    path = OUTPUT / doc_id / "norm" / "claude.jsonl"
    out = []
    current = current_origs(doc_id)
    for d in read_jsonl(path) if path.exists() else []:
        if current is not None and d["orig"] not in current:
            continue  # phrase transcrite ou découpée autrement depuis
        out.append({"key": d["orig"], "seg_id": d["seg_id"], "orig": d["orig"], "base": d["base"],
                    "proposal": d["proposal"], "auto": None, "src": "claude",
                    "pairs": [list(p) for p in norm_pairs(d["base"], d["proposal"])],
                    "hints": [f"Claude : {d['note']}"] if d.get("note") else [], "removed": [],
                    "lot": d.get("lot"), "page": d.get("page")})
    return out


def liste_unique(doc_id: str, qwen: list[dict]) -> tuple[list[dict], dict]:
    """Tout ce qu'il y a à trancher pour ce livre, en une seule liste : cas de Qwen, phrases changées et
    propositions de Claude. Séparées, la deuxième liste apparaissait quand on croyait avoir fini la première.
    Chaque cas garde sa passe ; sur une même phrase, la proposition de Claude remplace le cas de Qwen."""
    dec_path, claude = OUTPUT / doc_id / "norm" / "decisions.jsonl", claude_cases(doc_id)
    pris = {c["key"] for c in claude}
    qwen = [c for c in qwen if c["key"] not in pris]
    cas = [dict(c, passe="qwen") for c in qwen] + [dict(c, passe="claude") for c in claude]
    # une phrase reprise par Claude ne compte que tranchée dans sa passe : votre ancienne décision ne vaut pas pour elle
    tranchees = {k: d for k, d in interface_decisions(qwen, dec_path, "qwen").items() if k not in pris}
    return cas, {**tranchees, **interface_decisions(claude, dec_path, "claude")}


def phrases_changees(doc_id: str) -> list[dict]:
    """Phrases de la TEI que personne n'a relues : nées d'une correction (transcription, zones) faite après la
    relecture de Qwen, donc absentes de qwen.jsonl. Sans cela, elles n'apparaîtraient dans aucune interface."""
    tei = OUTPUT / doc_id / f"{doc_id}.tei.xml"
    path = OUTPUT / doc_id / "norm" / "qwen.jsonl"
    if not tei.exists() or not path.exists() or "qwen_norm" not in batch.load_state(doc_id).get("fait", {}):
        return []  # normalisation pas encore faite (ou en cours) : Qwen verra ces phrases
    vues = {d["orig"] for d in read_jsonl(path) if not d.get("reprise")}
    dec = last_decisions(path.with_name("decisions.jsonl"))
    out, pris = [], set()
    for seg in etree.parse(str(tei)).getroot().iter(T("seg")):
        o, reg = orig_text(seg), seg.find(T("reg"))
        d = dec.get(o)
        if o in vues or o in pris or reg is None or not re.search(r"\w", reg.text or ""):
            continue
        if d and not d["decision"].startswith("auto") and d.get("src") != "changé":
            continue  # déjà tranchée par vous autrement
        pris.add(o)
        base = d["base"] if d and d.get("src") == "changé" else reg.text
        out.append({"key": o, "seg_id": seg.get("{http://www.w3.org/XML/1998/namespace}id"), "orig": o, "base": base,
                    "proposal": base, "auto": None, "src": "changé", "pairs": [], "removed": [],
                    "hints": ["phrase changée par une correction : sa normalisation n'a pas encore été relue"]})
    return out


def build_cases(doc_id: str, mem: Memory | None) -> list[dict]:
    path = OUTPUT / doc_id / "norm" / "qwen.jsonl"
    # qwen.jsonl garde aussi les phrases dans une transcription remplacée depuis (relecture de l'OCR
    # faite après Qwen) : elles ne sont plus dans la TEI, les trancher ne servirait à rien
    current = current_origs(doc_id)
    cases = []
    for d in read_jsonl(path):
        if not d["qwen"] or d["qwen"] == d["reg"] or (current is not None and d["orig"] not in current):
            continue
        pairs = norm_pairs(d["reg"], d["qwen"])
        if not pairs:
            continue
        old = {_w(w) for w in d["orig"].split()}
        regress = {p for p in pairs if regression(p, old)}
        status = {p: mem.status(p, norm) if mem else "new" for p in pairs if p not in regress}
        refused = {p for p, s in status.items() if s == "refused"}
        rest = [p for p in pairs if p not in regress and p not in refused]
        if len(regress) * 2 >= len(pairs):
            rest = []  # segment recopié depuis l'original : on l'écarte en entier
        auto = "auto_reject" if not rest else "auto_accept" if all(status[p] == "auto" for p in rest) else None
        cases.append({"key": d["orig"], "seg_id": d["seg_id"], "orig": d["orig"], "base": d["reg"],
                      "proposal": apply(d["reg"], d["qwen"], regress | refused), "auto": auto,
                      "pairs": [list(p) for p in pairs],
                      "hints": [h for p in rest if mem and (h := mem.hint(p))],
                      "removed": [f"{x} → {y} (retour à la graphie d'origine)" for x, y in regress]
                                 + [f"{x} → {y} (déjà refusée)" for x, y in refused]})
    # propagation de vos corrections dans les segments que vous n'avez pas vus
    rules = learned_rules(mem)
    if rules:
        dec = last_decisions(OUTPUT / doc_id / "norm" / "decisions.jsonl")
        seen = {k for k, d in dec.items() if not d["decision"].startswith("auto")}
        by_key = {c["key"]: i for i, c in enumerate(cases)}
        for d in read_jsonl(path):
            key = d["orig"]
            if key in seen or not d["reg"] or (current is not None and key not in current):
                continue
            i = by_key.get(key)
            if i is not None and cases[i]["auto"] != "auto_reject":
                continue  # Qwen propose quelque chose : la mémoire l'aide déjà (indications)
            old = {_w(w) for w in d["orig"].split()}
            padded = f" {d['reg']} "
            fits = [r for r in rules if f" {r[0]} " in padded]  # d'abord le test rapide : le mot est-il là ?
            new, used = propagate(d["reg"], [r for r in fits if not regression(r, old) and supported(r, d["orig"])])
            if not used or new == d["reg"]:
                continue
            case = {"key": key, "seg_id": d["seg_id"], "orig": d["orig"], "base": d["reg"], "proposal": new,
                    "auto": None, "src": "mémoire", "pairs": [list(p) for p in used],
                    "hints": [f"vos corrections : {mem.hint(p)}" for p in used], "removed": []}
            if i is None:
                cases.append(case)
            else:
                cases[i] = case  # écarté d'office pour Qwen, mais vos corrections s'y appliquent
    # phrases changées depuis : à relire, même quand il n'y a rien à proposer
    by_key = {c["key"]: c for c in cases}
    for c in phrases_changees(doc_id):
        if c["key"] in by_key:
            by_key[c["key"]]["auto"] = None
        else:
            cases.append(c)
    return cases


PAGE = """<!doctype html><html lang="fr"><meta charset="utf-8"><title>Normalisation — __ID__</title>
<style>
body{font:16px/1.5 system-ui,sans-serif;max-width:1100px;margin:2em auto;padding:0 1em;color:#222}
.t{font:19px/1.6 "Junicode",Georgia,serif;padding:.3em .5em;border-radius:4px;margin-bottom:.6em}
.orig{background:#f3efe4}.base{background:#f6f6f6}.prop{background:#eef6ee}
del{background:#f4c7c7;text-decoration:none}ins{background:#bfe5bf;text-decoration:none}
textarea{font:19px/1.6 "Junicode",Georgia,serif;width:100%;box-sizing:border-box;padding:.3em .5em;resize:vertical;overflow:hidden}
.bar{display:flex;gap:1em;align-items:center;color:#666;font-size:14px;flex-wrap:wrap}
.st{font-weight:600}.accept,.auto_accept{color:#2a7a2a}.kept,.auto_reject{color:#a33}.edit{color:#2a4fa3}
kbd{border:1px solid #bbb;border-radius:3px;padding:0 .3em;font-size:13px}
.verdict{border:2px dashed #bbb;color:#888;font:italic 17px system-ui,sans-serif}
.v-accept,.v-edit,.v-auto_accept{background:#d6efd6;border:2px solid #2a7a2a;color:#222;font:19px/1.6 "Junicode",Georgia,serif}
.v-kept,.v-auto_reject{background:#f4dede;border:2px solid #a33;color:#222;font:19px/1.6 "Junicode",Georgia,serif}
.lab{font:600 14px system-ui,sans-serif;margin-right:.6em}
body{transition:background .2s}body.tranche{background:#f1f8f1}
.pick{cursor:pointer;outline:2px solid transparent;transition:outline-color .15s}.pick:hover{outline-color:#2a6fd6}
.btns button{font:15px system-ui;padding:.3em .8em;margin-right:.5em;cursor:pointer;border-radius:4px;border:1px solid #999;background:#fff}
.btns .ok{background:#2a7a2a;color:#fff;border-color:#2a7a2a}
#tr{margin:-.3em 0 .8em}.ln{margin:.15em 0}.ln img{display:block;max-width:100%;max-height:64px;border-radius:3px}
.lt{font:15px/1.4 "Junicode",Georgia,serif;color:#555}.li{font:17px/1.4 "Junicode",Georgia,serif;width:100%;box-sizing:border-box;padding:.15em .4em}
#tr button{font:14px system-ui;padding:.15em .7em;margin:.3em .4em 0 0;cursor:pointer;border-radius:4px;border:1px solid #999;background:#fff}
#trm{color:#8a4b00;font-size:14px}
.haut{position:sticky;top:0;z-index:5;background:#fff;display:flex;gap:.8em;align-items:center;flex-wrap:wrap;padding:.5em 0;border-bottom:1px solid #e3e3e3;margin-bottom:.8em}
body.tranche .haut{background:#f1f8f1}
.haut button{font:14px system-ui;padding:.25em .7em;cursor:pointer;border-radius:4px;border:1px solid #bbb;background:#fff}
.haut .nav{display:flex;gap:.3em;align-items:center}
.haut #pos{font-weight:600}.haut #meta{color:#999;font-size:13px}
.haut .droite{margin-left:auto;display:flex;gap:.6em;align-items:center}
#done{color:#666;font-size:14px}
button.prim{background:#2a7a2a!important;color:#fff!important;border-color:#2a7a2a!important;font-weight:600}
details.repli{margin:.2em 0 .8em;font-size:14px}details.repli summary{cursor:pointer;color:#666}
#remL{color:#7a5a00;margin-top:.3em}
.btns{display:flex;gap:.5em;align-items:center;flex-wrap:wrap}.btns .sep{flex:1}
.btns #doute{font-size:14px;border-color:#ccc;color:#555}
.aide{color:#888;font-size:13px}
</style>
__NAV__
<div class="haut">
 <div class="nav"><button data-k="ArrowLeft" title="Cas précédent (←)">←</button><span id="pos"></span><button data-k="ArrowRight" title="Cas suivant (→)">→</button>
  <button data-k="n" title="Prochain cas non tranché (N)">Prochain non tranché</button></div>
 <span id="st" class="st"></span><span id="meta"></span>
 <div class="droite"><span id="done"></span><span id="finished" class="aide"></span>
  <button id="finish" title="Reporter toutes les décisions dans la TEI">Livre terminé</button></div>
</div>
<div class="bar" id="mem" style="color:#7a5a00"></div>
<details class="repli" id="rem" hidden><summary id="remS"></summary><div id="remL"></div></details>
<div>Texte d'origine</div><div id="orig" class="t orig"></div>
<details class="repli" id="trd" open><summary id="trS">Lignes sur l'image · corriger la transcription</summary><div id="tr"></div></details>
<div><span id="blab">Normalisation (M2M100)</span> <small style="color:#888">— cliquer pour la garder</small></div><div id="base" class="t base pick" title="Garder ce texte (O)"></div>
<div><span id="plab">Proposition (Qwen3.5)</span> <small style="color:#888">— cliquer pour l'accepter</small></div><div id="prop" class="t prop pick" title="Accepter la proposition (A)"></div>
<div>Verdict</div><div id="verdict" class="t verdict"></div>
<div class="btns"><button class="ok" data-k="a">Accepter la proposition (A)</button><button data-k="o">Garder le texte du dessus (O)</button><button data-k="e">Éditer (E)</button>
 <span class="sep"></span><button id="doute" type="button" title="Vous hésitez : Claude regardera ce segment quand vous le lui direz ; vous pouvez trancher autre chose en attendant">Doute : demander à Claude</button></div>
<div id="ed" hidden><textarea id="inp" rows="2"></textarea><div class="bar">Entrée : enregistrer · Échap : annuler</div></div>
<p class="aide"><kbd>A</kbd> accepter · <kbd>O</kbd> garder le texte du dessus · <kbd>E</kbd> éditer · <kbd>←</kbd><kbd>→</kbd> naviguer sans trancher · <kbd>N</kbd> prochain cas non tranché</p>
<script>
const post=async u=>{let r;try{r=await fetch(u.url||u,{method:'POST',headers:{'X-Livre':'__ID__'},body:u.body})}catch(e){avertir('Le serveur ne répond pas (tableau de bord fermé ?) : rien n’a été enregistré. Relancez-le, puis rechargez cette page.');throw e}
 if(r.status===409){avertir('Cette page est restée ouverte sur « __ID__ », mais l’interface sert maintenant un autre livre. Rien n’a été enregistré : rouvrez le livre depuis le tableau de bord.');throw new Error('autre livre')}
 if(!r.ok){avertir('Erreur '+r.status+' du serveur : rien n’a été enregistré.');throw new Error(r.status)}return r};
let C=[],D={},i=0,CLF=false,LG={},TRF='';
const SRC={qwen:'Proposition (Qwen3.5)','mémoire':'Proposition (vos corrections, propagées)',claude:'Proposition (Claude)','changé':'Phrase changée : garder ce texte, ou éditer'};
const LAB={accept:'Acceptée',kept:'M2M100 gardé',kept_claude:'Texte actuel gardé',edit:'Éditée',auto_accept:'Acceptée par la mémoire',auto_reject:'Écartée d’office'};
const $=id=>document.getElementById(id);
function esc(s){return s.replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))}
function diff(a,b){a=a.normalize('NFC').split(' ');b=b.normalize('NFC').split(' ');const m=a.length,n=b.length,L=[...Array(m+1)].map(()=>Array(n+1).fill(0));
 for(let x=m-1;x>=0;x--)for(let y=n-1;y>=0;y--)L[x][y]=a[x]===b[y]?L[x+1][y+1]+1:Math.max(L[x+1][y],L[x][y+1]);
 let x=0,y=0,A=[],B=[];while(x<m||y<n){if(x<m&&y<n&&a[x]===b[y]){A.push(esc(a[x]));B.push(esc(b[y]));x++;y++}
 else if(y<n&&(x>=m||L[x][y+1]>=L[x+1][y])){B.push('<ins>'+esc(b[y])+'</ins>');y++}else{A.push('<del>'+esc(a[x])+'</del>');x++}}
 return [A.join(' '),B.join(' ')]}
function show(){if(!C.length){$('pos').textContent='Aucun cas.';return}
 const c=C[i],d=D[c.key],[o,p]=diff(c.base,c.proposal);
 $('pos').textContent=`${i+1} / ${C.length}`;$('meta').textContent=c.seg_id;
 $('mem').textContent=c.hints.map(h=>h.startsWith('Claude')?h:'mémoire : '+h).join(' · ').replace('mémoire : phrase changée','Phrase changée');
 if(c.page){const a=document.createElement('a');a.href='../page/#p'+c.page;a.target='_blank';a.textContent='Ouvrir la page '+c.page+' dans la mise en page';$('mem').append(a)}
 $('rem').hidden=!c.removed.length;$('remS').textContent=`${c.removed.length} différence${c.removed.length>1?'s':''} écartée${c.removed.length>1?'s':''} d’office (retour à la graphie d’origine, déjà refusé…)`;
 $('remL').textContent=c.removed.join(' · ');
 $('plab').textContent=SRC[c.src||'qwen'];$('blab').textContent=c.passe==='claude'?'Texte actuel (après vos décisions)':'Normalisation (M2M100)';
 $('orig').textContent=c.orig;showLines(c);$('base').innerHTML=o;$('prop').innerHTML=p;
 $('st').textContent=d?'tranché':'pas encore tranché';$('st').className='st '+(d?d.decision:'');
 const v=$('verdict');document.body.classList.toggle('tranche',!!d);
 if(d){v.className='t verdict v-'+d.decision;v.innerHTML=`<span class="lab">${LAB[d.decision==='kept'&&d.passe==='claude'?'kept_claude':d.decision]}</span>${esc(d.text)}`}
 else{v.className='t verdict';v.textContent='Pas encore tranché : A, O ou E pour trancher, flèches pour passer'}
 const nd=C.filter(x=>D[x.key]).length;$('done').textContent=`${nd} / ${C.length} tranchés`;
 $('finish').className=nd>=C.length?'prim':'';$('ed').hidden=true}
async function save(decision,text){const c=C[i];const r={key:c.key,seg_id:c.seg_id,decision,base:c.base,text,pairs:c.pairs,passe:c.passe,src:c.src||'qwen',lot:c.lot||undefined};
 await post({url:'decide',body:JSON.stringify(r)});D[c.key]=r;show()}
document.addEventListener('keydown',e=>{if(e.target.classList&&e.target.classList.contains('li')){
 if(e.key==='Enter'){e.preventDefault();saveLines()}else if(e.key==='Escape'){showLines(C[i])}return}
 if(!$('ed').hidden){if(e.key==='Enter'){e.preventDefault();save('edit',$('inp').value.replace(/\\s+/g,' ').trim())}
 else if(e.key==='Escape'){$('ed').hidden=true}return}
 const k=e.key.toLowerCase(),c=C[i];
 if(k==='a')save('accept',c.proposal);else if(k==='o')save('kept',c.base);
 else if(k==='e'){e.preventDefault();$('ed').hidden=false;$('inp').value=(D[c.key]||{}).text||c.proposal;fit();$('inp').focus()}
 else if(k==='n'){const j=C.findIndex((x,m)=>m>i&&!D[x.key]);const j0=j>=0?j:C.findIndex(x=>!D[x.key]);if(j0>=0){i=j0;show()}}
 else if(e.key==='ArrowRight'&&i<C.length-1){i++;show()}else if(e.key==='ArrowLeft'&&i>0){i--;show()}});
const escA=s=>esc(s).replace(/"/g,'&quot;');
const TRNOTE='Transcription corrigée : elle passera dans la TEI quand vous cliquerez sur « Livre terminé » (en une fois avec vos autres corrections ; seules les phrases changées reviendront à relire).';
function showLines(c){const L=LG[c.key]||[];$('trd').hidden=!L.length;
 $('trS').textContent=`Lignes sur l’image (${L.length}) · corriger la transcription`+(TRF?' — transcription déjà corrigée, TEI à refaire':'');
 $('tr').innerHTML=L.map(l=>`<div class="ln"><img src="img/${encodeURIComponent(l.id)}" alt="" title="page ${l.page}"><span class="lt">${esc(l.text)}</span><input class="li" data-id="${escA(l.id)}" value="${escA(l.text)}" hidden></div>`).join('')
  +(L.length?`<button id="trb" type="button">Corriger la transcription</button><button id="trs" type="button" hidden>Enregistrer (Entrée)</button><button id="tra" type="button" hidden>Annuler (Échap)</button> <span id="trm">${TRF?TRNOTE:''}</span>`:'');
 if(!L.length)return;
 $('trb').onclick=()=>{document.querySelectorAll('#tr .lt').forEach(x=>x.hidden=true);document.querySelectorAll('#tr .li').forEach(x=>x.hidden=false);
  $('trb').hidden=true;$('trs').hidden=false;$('tra').hidden=false;document.querySelector('#tr .li').focus()};
 $('trs').onclick=saveLines;$('tra').onclick=()=>showLines(C[i])}
async function saveLines(){let n=0;
 for(const inp of document.querySelectorAll('#tr .li')){const id=inp.dataset.id,v=inp.value.replace(/\\s+/g,' ').trim();
  const old=(LG[C[i].key].find(l=>l.id===id)||{}).text;if(!v||v.normalize('NFC')===(old||'').normalize('NFC'))continue;
  const r=await (await post({url:'transcription',body:JSON.stringify({line_id:id,text:v})})).json();
  if(r.change){n++;Object.values(LG).forEach(L=>L.forEach(l=>{if(l.id===id)l.text=v}))}}
 if(n)TRF='1';showLines(C[i]);if(n)$('trm').textContent=TRNOTE}
function fit(){const a=$('inp');a.style.height='auto';a.style.height=a.scrollHeight+4+'px'}
$('inp').addEventListener('input',fit);
const press=k=>document.dispatchEvent(new KeyboardEvent('keydown',{key:k}));
document.querySelectorAll('button[data-k]').forEach(b=>b.onclick=()=>{b.blur();press(b.dataset.k)});
$('finish').onclick=async()=>{const left=C.filter(c=>!D[c.key]).length;
 if(!await confirmer(`Noter la normalisation de ce livre comme terminée ?${left?` (${left} cas non tranchés garderont le texte actuel)`:''}\nLes décisions sont reportées dans la TEI.`))return;
 const r=await (await post('finish')).json();
 $('finished').textContent=`Normalisation notée terminée : ${r.changed} segments modifiés dans la TEI.`+(r.tei?` Vos corrections de transcription et de zones passent dans la TEI (${r.tei}) ; seules les phrases changées reviendront à relire.`:'');$('finish').blur()};
const pick=(id,k)=>$(id).onclick=()=>{if(window.getSelection().isCollapsed&&$('ed').hidden)press(k)};
pick('prop','a');pick('base','o');
$('doute').onclick=async()=>{const c=C[i];if(!c)return;const n=await saisir('Votre doute sur ce segment (facultatif) :','');if(n===null)return;
 const r=await (await fetch('/action',{method:'POST',body:JSON.stringify({action:'demander_claude',id:'__ID__',raison:`normalisation ${c.seg_id||''} « ${c.orig.slice(0,40)}… »${n.trim()?' : '+n.trim():''}`})})).json();
 avertir(r.erreur||r.message)};
fetch('cases').then(r=>r.json()).then(j=>{C=j.cases;D=j.decisions;CLF=j.claude_fait;LG=j.lignes||{};TRF=j.transcription||'';if(j.finished)$('finished').textContent='Normalisation notée terminée le '+j.finished+'. Une nouvelle décision la rouvre.';i=Math.max(0,C.findIndex(c=>!D[c.key]));show()});
</script></html>"""
PAGE = dialogues.installer(PAGE)


def write_auto(dec_path: Path, cases: list[dict]) -> int:
    """Écrit les décisions d'office de la mémoire (passe qwen) pour les cas pas encore tranchés."""
    done = round_decisions(dec_path, "qwen")
    yours = {k for k, d in last_decisions(dec_path).items() if not d["decision"].startswith("auto")}
    auto = [c for c in cases if c["auto"] and c["key"] not in done and c["key"] not in yours]  # jamais par-dessus vous
    with dec_path.open("a", encoding="utf-8") as fh:
        for c in auto:
            text = c["base"] if c["auto"] == "auto_reject" else c["proposal"]
            fh.write(json.dumps({"key": c["key"], "seg_id": c["seg_id"], "decision": c["auto"], "base": c["base"],
                                 "text": text, "pairs": c["pairs"]}, ensure_ascii=False) + "\n")
    return len(auto)


_books: dict[tuple[str, str], dict] = {}  # état par (livre, passe), pour servir plusieurs livres
_books_lock = threading.Lock()


def _book(doc_id: str, passe: str) -> dict:
    with _books_lock:
        if (doc_id, passe) not in _books:
            _books[doc_id, passe] = {"lock": threading.Lock(), "cases": [], "backfill": False,
                                     "dec": OUTPUT / doc_id / "norm" / "decisions.jsonl"}
        return _books[doc_id, passe]


DUREE_MEMOIRE = LOGS / "duree_memoire.json"  # dernier temps de chargement de la mémoire (avertissement du tableau)
SEUIL_MEMOIRE = 3.0  # secondes : au-delà, la mémoire est à garder en cache (audit du 2026-12-12)


def _memory() -> Memory:
    t = time.time()
    mem = Memory("*/norm/decisions.jsonl", "norm", norm_pairs)
    try:
        DUREE_MEMOIRE.parent.mkdir(parents=True, exist_ok=True)
        DUREE_MEMOIRE.write_text(json.dumps({"secondes": round(time.time() - t, 2),
                                             "date": time.strftime("%Y-%m-%d %H:%M")}), encoding="utf-8")
    except OSError:
        pass
    return mem


def duree_memoire() -> dict:
    try:
        return json.loads(DUREE_MEMOIRE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def serve(doc_id: str, passe: str, method: str, path: str, headers, body: bytes = b"",
          nav: str = "", suite=None) -> tuple[int, str, bytes]:
    """Une requête de l'interface d'un livre -> (code, type, contenu). Sert l'interface seule (main) ou
    montée dans le tableau de bord sous /livre/<id>/norm/ ou /livre/<id>/claude/ (URL relatives)."""
    bk = _book(doc_id, passe)
    dec_path, lock = bk["dec"], bk["lock"]
    js = "application/json"
    if method == "GET":
        if path == "/":
            if not (dec_path.parent / "qwen.jsonl").exists():
                return 404, "text/plain", "normalisation pas encore relue par Qwen".encode()
            return 200, "text/html; charset=utf-8", PAGE.replace("__NAV__", nav).replace("__ID__", doc_id).encode()
        if path == "/cases":  # à chaque chargement : la propagation tient compte de vos dernières décisions
            with lock:
                mem = _memory()
                qwen = qwen_cases(doc_id, mem)
                write_auto(dec_path, qwen)
                if not bk["backfill"]:
                    ecrire_exemples(doc_id)
                    bk["backfill"] = True
                # /norm/ et /claude/ montrent la même liste
                cases, decisions = liste_unique(doc_id, qwen)
                bk["cases"] = cases
                lignes = transcription.segment_lines(doc_id)
                etat_livre = batch.load_state(doc_id)
                out = {"cases": cases, "decisions": decisions, "passe": passe,
                       "claude_fait": (dec_path.parent / "claude.jsonl").exists(),
                       "finished": etat_livre.get("fait", {}).get(batch.NORM_HUMAN, "")[:16],
                       "lignes": {c["key"]: lignes.get(c["key"], []) for c in cases},
                       "transcription": etat_livre.get(transcription.FLAG, "")}
            mem.write_tsv()
            write_etat(doc_id, mem)
            return 200, js, json.dumps(out, ensure_ascii=False).encode()
        if path.startswith("/img/"):  # image d'une ligne de l'OCR
            png = transcription.line_png(doc_id, path[5:])
            return (200, "image/png", png) if png else (404, "text/plain", b"ligne inconnue")
        return 404, "text/plain", b"introuvable"
    if headers.get("X-Livre") != doc_id:  # page restée ouverte sur un autre livre : on n'écrit rien
        return 409, "text/plain", "page d'un autre livre".encode()
    if path == "/finish":  # normalisation terminée : report dans la TEI, livre noté fait
        with lock:
            r = subprocess.run([PY, str(ROOT / "scripts" / "apply_norm.py"),
                                "--id", doc_id], capture_output=True, text=True, cwd=ROOT)
            m = re.search(r"'modifiés': (\d+)", r.stdout)
            if r.returncode == 0:
                batch.mark(doc_id, batch.NORM_HUMAN, None, 0)
        refresh_etats(_memory())  # vos corrections peuvent créer des propositions dans d'autres livres
        # point 2 de l'audit du 2026-12-12 : les corrections d'OCR et de zones faites depuis la TEI s'accumulent
        # et ne passent dans la TEI qu'ici, en une fois ; seules les phrases changées reviendront à relire
        tei = ""
        if r.returncode == 0 and transcription.FLAG in batch.load_state(doc_id) and suite:
            tei = suite(doc_id)
        return 200, js, json.dumps({"ok": r.returncode == 0, "changed": int(m.group(1)) if m else 0,
                                    "tei": tei}).encode()
    if path == "/transcription":  # correction de la transcription d'une ligne (TEI à refaire)
        r = json.loads(body)
        with lock:
            try:
                res = transcription.corriger(doc_id, r["line_id"], r["text"])
            except ValueError as e:
                return 400, "text/plain", str(e).encode()
        return 200, js, json.dumps(res).encode()
    if path != "/decide":
        return 404, "text/plain", b"introuvable"
    rec = json.loads(body)
    with lock:
        with dec_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        ecrire_exemples(doc_id)
        batch.unmark(doc_id, [batch.NORM_HUMAN])  # une nouvelle décision rouvre le livre
    write_etat(doc_id, _memory())
    return 200, "text/plain", b"ok"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--id", required=True)
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--passe", choices=["qwen", "claude"], default="qwen")
    args = ap.parse_args()
    dec_path = OUTPUT / args.id / "norm" / "decisions.jsonl"
    mem = Memory("*/norm/decisions.jsonl", "norm", norm_pairs)
    mem.write_tsv()
    if args.passe == "claude":
        cases = claude_cases(args.id)
        if not cases:
            raise SystemExit(f"Pas de passe Claude pour {args.id} (output/{args.id}/norm/claude.jsonl absent ou vide).")
        done = interface_decisions(cases, dec_path, "claude")
        print(f"passe Claude : {len(cases)} propositions, {sum(c['key'] not in done for c in cases)} à trancher "
              f"-> http://localhost:{args.port}")
    else:
        cases = qwen_cases(args.id, mem)
        done = round_decisions(dec_path, "qwen")
        n_auto = write_auto(dec_path, cases)
        prop = sum(1 for c in cases if c.get("src") == "mémoire")
        todo = sum(1 for c in cases if c["key"] not in done and not c["auto"])
        print(f"{len(cases)} cas ({prop} proposés par la propagation de vos corrections), dont {n_auto} tranchés "
              f"d'office ; {todo} à trancher -> http://localhost:{args.port}  (Ctrl-C pour arrêter)")
        ecrire_exemples(args.id)
        _book(args.id, "qwen")["backfill"] = True
    refresh_etats(mem)
    ThreadingHTTPServer(("127.0.0.1", args.port),
                        make_handler(args.id, lambda *r: serve(args.id, args.passe, *r))).serve_forever()


if __name__ == "__main__":
    main()
