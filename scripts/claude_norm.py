"""Passe Claude à la demande sur la normalisation d'un livre (jamais automatique).

1. export : écrit output/<id>/norm/pour_claude.tsv (n° de segment, texte d'origine, texte actuel :
   M2M100 corrigé par vos décisions). On demande alors à Claude, dans une session Claude Code :
   « fais une passe de normalisation sur <id> ».
2. Claude relit ce fichier et écrit ses propositions dans output/<id>/norm/claude_propositions.tsv
   (seg_id, origine, proposition, remarque), seulement pour les segments qu'il changerait. La colonne
   page (facultative) ouvre la mise en page ; une remarque commençant par « doute » fait un cas à trancher même
   sans changement proposé (doute sur l'OCR, les zones…) : tout ce que Claude laisse à décider passe par là.
   La colonne origine (texte d'origine recopié de pour_claude.tsv) départage deux segments au même seg_id.
3. import : vérifie ces propositions et les range dans output/<id>/norm/claude.jsonl.
4. Vous les tranchez dans l'interface habituelle, ouverte par le tableau de bord (« Passe Claude ») ou par
   .venv/bin/python scripts/decide_norm.py --id <id> --passe claude
   Ce qui porte sur l'OCR ou les zones avant la TEI : export-ocr et import-ocr (relecture de l'OCR).
   Rien n'entre dans la TEI sans votre décision ; elles y sont reportées par « Livre terminé ».

Les décisions de cette passe portent "passe": "claude" dans norm/decisions.jsonl ; la TEI prend la
dernière décision de chaque segment, toutes passes confondues.

Demandes : les boutons « Claude » (ligne du tableau de bord, fiche), « Demander à Claude (cette page) »
(mise en page) et « Doute : demander à Claude » (relecture de la normalisation) notent le livre dans
data/passes_claude.tsv, avec le point précis à regarder s'il y en a un (sinon : passe complète). Il suffit
ensuite de dire à Claude « fais les demandes Claude » (liste : claude_norm.py demandes). L'import retire
le livre de la liste.

Usage : .venv/bin/python scripts/claude_norm.py export --id coppiedeslettres00sixt
        .venv/bin/python scripts/claude_norm.py import --id coppiedeslettres00sixt
        .venv/bin/python scripts/claude_norm.py demandes
"""
from __future__ import annotations

import argparse
import csv
import datetime
import json
from pathlib import Path

from fichiers import read_jsonl
from memory import last_decisions

from chemins import OUTPUT, DATA
REQUESTS = DATA / "passes_claude.tsv"  # demandes faites depuis le tableau de bord (doc_id, date, précisions)
# précisions : vide = passe complète sur la normalisation ; sinon les points à regarder, séparés par « | »
# (« p. 3 : la lettrine ? », « segment s21 « SCAVOIR FAISONS… » : Roi ou Reine ? »), demandés depuis
# une page de la mise en page ou un cas de la relecture de la normalisation.


def _lire() -> dict[str, tuple[str, str]]:
    if not REQUESTS.exists():
        return {}
    out = {}
    for line in REQUESTS.read_text(encoding="utf-8").splitlines()[1:]:
        parts = line.split("\t")
        if parts[0].strip():
            out[parts[0].strip()] = (parts[1].strip() if len(parts) > 1 else "", parts[2].strip() if len(parts) > 2 else "")
    return out


def requests() -> dict[str, str]:
    """Livres pour lesquels Claude est demandé -> date de la demande."""
    return {d: t for d, (t, _) in _lire().items()}


def precisions() -> dict[str, list[str]]:
    """Livres -> points précis à regarder (liste vide : passe complète)."""
    return {d: [x.strip() for x in n.split("|") if x.strip()] for d, (_, n) in _lire().items()}


def set_request(doc_id: str, on: bool, note: str | None = None):
    reqs = _lire()
    if on:
        t, n = reqs.get(doc_id, (f"{datetime.datetime.now():%Y-%m-%d %H:%M}", ""))
        note = " ".join((note or "").replace("|", "/").split())
        if note and note not in n.split(" | "):
            n = f"{n} | {note}" if n else note
        reqs[doc_id] = (t, n)
    else:
        reqs.pop(doc_id, None)
    tmp = REQUESTS.with_suffix(".part")
    tmp.write_text("doc_id\tdemande\tprecisions\n" + "".join(f"{d}\t{t}\t{n}\n" for d, (t, n) in reqs.items()),
                   encoding="utf-8")
    tmp.replace(REQUESTS)


def current_text(doc_id: str) -> list[dict]:
    """Segments du livre avec leur texte actuel : dernière décision (toutes passes), sinon M2M100."""
    norm = OUTPUT / doc_id / "norm"
    dec = last_decisions(norm / "decisions.jsonl")
    from decide_norm import current_origs
    current = current_origs(doc_id)  # sans les phrases d'une transcription remplacée depuis
    out = []
    for d in read_jsonl(norm / "qwen.jsonl"):
        if current is not None and d["orig"] not in current:
            continue
        cur = dec[d["orig"]]["text"] if d["orig"] in dec else d["reg"]
        out.append({"seg_id": d["seg_id"], "orig": d["orig"], "actuel": cur})
    # phrases changées depuis la relecture de Qwen (transcription ou zones corrigées) : absentes de qwen.jsonl
    from lxml import etree
    from qwen_norm import orig_text
    from tei_segments import T
    tei, vus = OUTPUT / doc_id / f"{doc_id}.tei.xml", {s["orig"] for s in out}
    for seg in etree.parse(str(tei)).getroot().iter(T("seg")) if tei.exists() else ():
        o, reg = orig_text(seg), seg.find(T("reg"))
        if o not in vus and reg is not None and (reg.text or "").strip():
            vus.add(o)
            out.append({"seg_id": seg.get("{http://www.w3.org/XML/1998/namespace}id"), "orig": o,
                        "actuel": dec[o]["text"] if o in dec else reg.text})
    return out


def export(doc_id: str) -> Path:
    path = OUTPUT / doc_id / "norm" / "pour_claude.tsv"
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["seg_id", "origine", "actuel"])
        for s in current_text(doc_id):
            w.writerow([s["seg_id"], s["orig"].replace("\t", " "), s["actuel"].replace("\t", " ")])
    return path


def import_(doc_id: str) -> tuple[int, list[str]]:
    norm = OUTPUT / doc_id / "norm"
    # un même seg_id peut désigner deux phrases (texte redécoupé depuis la relecture de Qwen) : la colonne
    # « origine », si elle est là, départage ; sinon une proposition ambiguë est refusée
    segs: dict[str, list[dict]] = {}
    for s in current_text(doc_id):
        segs.setdefault(s["seg_id"], []).append(s)
    out, problems = [], []
    lot = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}"  # chaque passe est une nouvelle série de cas
    with (norm / "claude_propositions.tsv").open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh, delimiter="\t"):
            sid, prop = (row.get("seg_id") or "").strip(), " ".join((row.get("proposition") or "").split())
            orig = " ".join((row.get("origine") or "").split())
            cands = [s for s in segs.get(sid, []) if not orig or " ".join(s["orig"].split()) == orig]
            if len(cands) != 1:
                problems.append(f"{sid} : segment {'inconnu' if not cands else 'ambigu (ajouter la colonne origine)'}")
                continue
            s = cands[0]
            note = (row.get("remarque") or "").strip()
            # un doute (remarque commençant par « doute ») est un cas à trancher même sans autre texte à proposer :
            # OCR, zone… Rien de ce que Claude laisse à décider ne doit rester dans le chat seulement.
            if not prop or (prop == s["actuel"] and not note.lower().startswith("doute")):
                continue
            out.append({"seg_id": sid, "orig": s["orig"], "base": s["actuel"], "proposal": prop,
                        "note": note, "lot": lot})
            if (row.get("page") or "").strip().isdigit():
                out[-1]["page"] = int(row["page"])
    # propositions d'une passe précédente que vous n'avez pas encore tranchées : gardées
    from decide_norm import interface_decisions
    old = [d for d in (read_jsonl(norm / "claude.jsonl") if (norm / "claude.jsonl").exists() else [])
           if d["orig"] not in {o["orig"] for o in out}]
    done = interface_decisions([{"key": d["orig"], "lot": d.get("lot")} for d in old], norm / "decisions.jsonl", "claude")
    actuels = {s["orig"] for ss in segs.values() for s in ss}
    gardees = [d for d in old if d["orig"] not in done and d["orig"] in actuels]
    n = len(out)
    out = gardees + out
    tmp = norm / "claude.jsonl.part"
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in out), encoding="utf-8")
    tmp.replace(norm / "claude.jsonl")
    set_request(doc_id, False)
    from decide_norm import write_etat  # pastille « Cl n » du tableau de bord à jour tout de suite
    from memory import Memory
    from decide_norm import norm_pairs
    write_etat(doc_id, Memory("*/norm/decisions.jsonl", "norm", norm_pairs))
    return n, problems


def export_ocr(doc_id: str) -> Path:
    """Lignes du livre, dans l'ordre, avec leur texte actuel et la lecture de Qwen quand elle diffère :
    qwen/pour_claude_ocr.tsv, à relire par Claude avant vous."""
    import decide
    import transcription
    qdir = OUTPUT / doc_id / "qwen"
    props = {c["line_id"]: c["proposal"] for c in decide.build_cases(doc_id)}
    path = qdir / "pour_claude_ocr.tsv"
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["line_id", "page", "texte", "qwen"])
        for l in transcription.book_lines(doc_id):
            w.writerow([l["id"], l["page"], l["text"].replace("\t", " "), props.get(l["id"], "").replace("\t", " ")])
    return path


def import_ocr(doc_id: str) -> tuple[int, list[str]]:
    """Propositions et doutes de Claude sur l'OCR (qwen/claude_ocr_propositions.tsv : line_id, proposition,
    remarque) -> qwen/claude_ocr.jsonl, à trancher dans la relecture de l'OCR. Un fichier sans proposition
    note que la passe est faite."""
    import transcription
    qdir = OUTPUT / doc_id / "qwen"
    lignes = {l["id"]: l for l in transcription.book_lines(doc_id)}
    lot = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}"
    out, problems = [], []
    with (qdir / "claude_ocr_propositions.tsv").open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh, delimiter="\t"):
            lid, l = (row.get("line_id") or "").strip(), None
            l = lignes.get(lid)
            if l is None:
                problems.append(f"{lid} : ligne inconnue")
                continue
            prop = " ".join((row.get("proposition") or "").split()) or l["text"]
            note = " ".join((row.get("remarque") or "").split())
            if prop == l["text"] and not note:
                continue
            out.append({"line_id": lid, "page": l["page"], "ocr": l["text"], "proposal": prop, "note": note, "lot": lot})
    tmp = qdir / "claude_ocr.jsonl.part"
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in out), encoding="utf-8")
    tmp.replace(qdir / "claude_ocr.jsonl")
    set_request(doc_id, False)
    return len(out), problems


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["export", "import", "export-ocr", "import-ocr", "demandes"])
    ap.add_argument("--id")
    args = ap.parse_args()
    if args.action == "demandes":
        p = precisions()
        for d, t in requests().items():
            print(f"{d}\tdemandée le {t}\t" + (" | ".join(p.get(d, [])) or "passe complète"))
        return
    if not args.id:
        ap.error("--id est requis pour export et import")
    if args.action == "export-ocr":
        print(f"lignes à relire -> {export_ocr(args.id)}")
    elif args.action == "import-ocr":
        n, problems = import_ocr(args.id)
        print(f"{n} propositions ou doutes de Claude sur l'OCR")
        for p in problems:
            print("  ignoré :", p)
    elif args.action == "export":
        print(f"segments à relire -> {export(args.id)}")
    else:
        n, problems = import_(args.id)
        print(f"{n} propositions de Claude -> output/{args.id}/norm/claude.jsonl")
        for p in problems:
            print("  ignoré :", p)


if __name__ == "__main__":
    main()
