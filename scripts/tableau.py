"""Tableau de bord du corpus : tous les livres de l'Excel, l'état de chaque étape, et les actions.

L'interface ne fait que montrer l'état et lancer des commandes : le travail reste fait par
batch.py et les scripts de la chaîne, détachés du tableau. Fermer la page ou arrêter ce
serveur (Ctrl-C) n'interrompt donc rien. Tout fonctionne sans Internet, sauf le
téléchargement des images et l'envoi sur OneDrive.

Usage : .venv/bin/python scripts/tableau.py      puis http://localhost:8760
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from html import escape
from urllib.parse import quote, unquote, urlparse

import pandas as pd

import dialogues
import batch
import claude_norm
import decide
import decide_norm
from fichiers import read_jsonl
import essai_exemples_norm
import mise_en_page
import blocages
import publier
import transcription
import sauvegarder
from fetch_manifests import target

from chemins import ROOT, BASE, OUTPUT, LOGS, DATA, EXCEL, PY
PORT = 8760
# interfaces de relecture, servies par le tableau sous /livre/<id>/<type>/ (plus de serveur à part)
REVIEWS = {"ocr": "Relecture de l'OCR", "norm": "Relecture de la normalisation", "claude": "Propositions de Claude",
           "page": "Mise en page (zones)"}
# étapes affichées, dans l'ordre de la chaîne (« tranche » : bouton « Livre terminé » de decide.py)
COLUMNS = ["images", "ocr", "lettrines", "qwen", batch.HUMAN, "tei", "qwen_norm", "archive"]
SCRIPT_STEP = {"ocr_pipeline.py": "ocr", "fix_dropcaps.py": "lettrines", "qwen_check.py": "qwen",
               "make_tei.py": "tei", "qwen_norm.py": "qwen_norm", "archive_onedrive.sh": "archive"}
CHAIN = "images,ocr,lettrines,qwen,tei,qwen_norm"


# --------------------------------------------------------------------------- catalogue
_catalogue: dict = {"mtime": None, "rows": []}


def catalogue() -> list[dict]:
    """Une ligne par notice de l'Excel, avec son livre (doc_id) s'il a une source IIIF ;
    relu quand data/manifests/index.tsv change."""
    idx_path = DATA / "manifests" / "index.tsv"
    choices_path = DATA / "notices_choisies.tsv"
    mtime = (idx_path.stat().st_mtime if idx_path.exists() else 0,
             choices_path.stat().st_mtime if choices_path.exists() else 0)
    if _catalogue["mtime"] == mtime:
        return _catalogue["rows"]
    index = pd.read_csv(idx_path, sep="\t") if mtime else pd.DataFrame(columns=["ligne_excel"])
    by_line = {int(r["ligne_excel"]): r for _, r in index.iterrows()}
    df = pd.read_excel(EXCEL)
    rows = []
    for i, r in df.iterrows():
        line = i + 2
        t = target(r)
        ix = by_line.get(line)
        manifest_ok = ix is not None and ix["statut"] == "ok" and ix["pages"] > 0
        rows.append({
            "ligne": line,
            "titre": str(r["Titolo"]),
            "annee": None if pd.isna(r["Anno"]) else int(r["Anno"]),
            "ustc": None if pd.isna(r["USTC n."]) else int(r["USTC n."]),
            "source": t["source"] if t else str(r["Fonte"]),
            "doc_id": t["doc_id"] if t else None,
            "pages": int(ix["pages"]) if manifest_ok else None,
            "manifeste": "ok" if manifest_ok else (str(ix["statut"]) if ix is not None else
                                                   ("pas de source IIIF" if not t else "à récolter")),
        })
    # scan cité par plusieurs notices : il ne reste qu'à la notice choisie (data/notices_choisies.tsv)
    chosen = {}
    if choices_path.exists():
        for ln in choices_path.read_text(encoding="utf-8").splitlines()[1:]:
            c = ln.split("\t")
            if len(c) >= 2 and c[1].strip().isdigit():
                chosen[c[0].strip()] = int(c[1].strip())
    for row in rows:
        if row["doc_id"] in chosen and row["ustc"] != chosen[row["doc_id"]]:
            row.update(doc_id=None, pages=None,
                       manifeste=f"scan rattaché à une autre notice (USTC {chosen[row['doc_id']]})")
    _catalogue.update(mtime=mtime, rows=rows)
    return rows


# --------------------------------------------------------------------------- état dynamique
def processes() -> list[tuple[int, str]]:
    out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    procs = []
    for line in out.splitlines():
        pid, _, cmd = line.strip().partition(" ")
        if "scripts/" in cmd and not cmd.startswith("caffeinate"):
            procs.append((int(pid), cmd))
    return procs


def running_by_book(procs) -> dict[str, list[str]]:
    """doc_id -> étapes en cours (scripts lancés avec --id, et lots qui ont noté leur livre)."""
    run: dict[str, list[str]] = {}
    for _, cmd in procs:
        m = re.search(r"--id (\S+)", cmd)
        script = next((s for s in SCRIPT_STEP if f"scripts/{s}" in cmd), None)
        if m and script:
            run.setdefault(m.group(1), []).append(SCRIPT_STEP[script])
        if script == "archive_onedrive.sh" and (m := re.search(r"archive_onedrive\.sh (\S+)", cmd)):
            run.setdefault(m.group(1), []).append("archive")
    for lot in batch.LOTS.glob("*"):
        try:
            parts = lot.read_text().split("\t")
        except FileNotFoundError:
            continue
        if lot.name.isdigit() and batch.alive(int(lot.name)) and len(parts) == 3 and parts[2] == "images":
            run.setdefault(parts[1], []).append("images")  # téléchargement : fait dans le lot lui-même
    return run


def lots(procs) -> list[dict]:
    cmds = dict(procs)
    out = []
    for lot in sorted(batch.LOTS.glob("*")):
        if not lot.name.isdigit() or not batch.alive(int(lot.name)):
            continue
        try:
            parts = lot.read_text().split("\t")
        except FileNotFoundError:
            continue
        steps = re.search(r"--steps (\S+)", cmds.get(int(lot.name), ""))
        out.append({"pid": int(lot.name), "etat": parts[0], "livre": parts[1] if len(parts) == 3 else "",
                    "etape": parts[2] if len(parts) == 3 else "",
                    "etapes": steps.group(1) if steps else "", "boucle": "--boucle" in cmds.get(int(lot.name), "")})
    return out


_net = {"t": 0.0, "ok": False}


def online() -> bool:
    if time.time() - _net["t"] > 60:
        try:
            socket.create_connection(("archive.org", 443), timeout=3).close()
            _net["ok"] = True
        except OSError:
            _net["ok"] = False
        _net["t"] = time.time()
    return _net["ok"]


def count_lines(path: Path) -> int:
    try:
        with open(path, "rb") as fh:
            return sum(1 for _ in fh)
    except FileNotFoundError:
        return 0


def human_decisions(path: Path) -> int:
    """Lignes tranchées par vous (hors décisions d'office de la mémoire), dernière décision par ligne."""
    last = {}
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                last[r.get("line_id")] = r.get("decision", "")
    except FileNotFoundError:
        return 0
    return sum(1 for d in last.values() if not d.startswith("auto"))


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def book_state(doc_id: str, pages: int | None, publies: dict | None = None,
               demandes: dict | None = None) -> dict:
    out = OUTPUT / doc_id
    st = batch.load_state(doc_id)
    fait, err = st.get("fait", {}), st.get("erreurs", {})
    n_img = 0
    if "images" not in fait and (out / "escriptorium").is_dir():
        n_img = sum(1 for p in (out / "escriptorium").iterdir() if p.suffix in (".jpg", ".png"))
    return {"fait": {k: v[:16] for k, v in fait.items()}, "erreurs": err, "images_partielles": n_img,
            "dec_ocr": count_lines(out / "qwen" / "decisions.jsonl"),
            "dec_ocr_vous": human_decisions(out / "qwen" / "decisions.jsonl"),
            "dec_norm": count_lines(out / "norm" / "decisions.jsonl"),
            "norm_etat": read_json(out / "norm" / "etat.json"),
            "tei": (out / f"{doc_id}.tei.xml").exists(), "onedrive": out.is_symlink(),
            "transcription": st.get(transcription.FLAG, ""),
            "publie": (ident := publies.get(doc_id) if publies else None),
            # TEI refaite depuis la publication : la version en ligne est l'ancienne
            "a_republier": bool(ident) and _mtime(out / f"{doc_id}.tei.xml") > _mtime(publier.tei_dir() / f"{ident}.xml"),
            "claude_ocr": (out / "qwen" / "claude_ocr.jsonl").exists(),
            "sans_qwen": (out / "norm" / decide_norm.SANS_QWEN).exists(),
            "bloque": blocages.blocages(doc_id, frais=False, demandes=demandes) if "qwen" in fait else []}


TEI_SECS_PER_PAGE = 7.5  # make_tei n'écrit rien en cours de route : durée estimée (Histoire : 114 p. en 14 min)
_regs: dict = {}


def step_start(doc_id: str, step: str) -> float | None:
    """Début de l'étape, d'après la dernière ligne « === date » de son journal."""
    log = LOGS / "batch" / f"{doc_id}_{step}.log"
    try:
        with open(log, "rb") as fh:
            fh.seek(max(0, log.stat().st_size - 20000))
            tail = fh.read().decode("utf-8", "replace")
    except FileNotFoundError:
        return None
    m = re.findall(r"^=== (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", tail, re.M)
    return time.mktime(time.strptime(m[-1], "%Y-%m-%d %H:%M:%S")) if m else None


def last_line(path: Path) -> str:
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, path.stat().st_size - 4000))
            lines = fh.read().decode("utf-8", "replace").strip().splitlines()
        return lines[-1] if lines else ""
    except FileNotFoundError:
        return ""


def progress(doc_id: str, step: str, pages: int | None) -> dict | None:
    """Avancement de l'étape en cours : {fait, total, debut} ; total None = inconnu."""
    out = OUTPUT / doc_id
    done = total = None
    if step == "images":
        esc = out / "escriptorium"
        done = sum(1 for f in esc.iterdir() if f.suffix in (".jpg", ".png")) if esc.is_dir() else 0
        total = pages
        return {"fait": done, "total": total, "debut": None, "unite": "images"}
    start = step_start(doc_id, step)
    if step == "ocr":
        log = LOGS / "batch" / f"{doc_id}_ocr.log"
        try:
            with open(log, "rb") as fh:
                fh.seek(max(0, log.stat().st_size - 8000))
                tail = fh.read().decode("utf-8", "replace").rsplit("\n=== ", 1)[-1]
        except FileNotFoundError:
            tail = ""
        m = re.findall(r"\[(\d+)/(\d+)\]", tail)
        if m:
            done, total = int(m[-1][0]), int(m[-1][1])
        unit = "pages"
    elif step == "qwen":
        try:
            done, total = json.loads(last_line(out / "qwen" / "qwen3.5.jsonl"))["page"], pages
        except (ValueError, KeyError):
            done, total = 0, pages
        unit = "pages"
    elif step == "tei" and pages and start:
        total = round(pages * TEI_SECS_PER_PAGE)
        done = min(total - 1, round(time.time() - start))
        unit = "estimé"
    elif step == "qwen_norm":
        tei = out / f"{doc_id}.tei.xml"
        if tei.exists():
            key = (str(tei), tei.stat().st_mtime)
            if key not in _regs:
                _regs[key] = len(re.findall(r"<reg[ >]", tei.read_text(encoding="utf-8")))
            total = _regs[key]
        done = count_lines(out / "norm" / "qwen.jsonl")
        unit = "segments"
    else:
        unit = ""
    if total and done is not None:
        done = min(done, total)
    return {"fait": done, "total": total, "debut": start, "unite": unit}


def state() -> dict:
    procs = processes()
    run = running_by_book(procs)
    books = {}
    try:
        publies = publier.registre()
    except Exception:  # noqa: BLE001  (une TEI publiée illisible ne doit pas bloquer le tableau)
        publies = {}
    demandes = claude_norm.requests()
    for r in catalogue():
        if r["doc_id"] and r["doc_id"] not in books:
            cur = run.get(r["doc_id"], [])
            books[r["doc_id"]] = dict(book_state(r["doc_id"], r["pages"], publies, demandes), en_cours=cur,
                                      ocr_etat=_ocr["etats"].get(r["doc_id"]))
            if cur:
                step = [s for s in COLUMNS if s in cur][-1]
                try:
                    books[r["doc_id"]]["avance"] = dict(progress(r["doc_id"], step, r["pages"]) or {}, etape=step)
                except OSError:
                    pass
    other = [{"pid": p, "commande": re.sub(r"^\S*[Pp]ython\S* (-W ignore )?", "", c)[:160]} for p, c in procs
             if "scripts/tableau.py" not in c]
    q = read_queue()
    if q["courant"] and not batch.alive(q["courant"]["pid"]):
        q["courant"] = None
    return {"livres": books, "lots": lots(procs), "processus": other, "file": q, "ecartes": batch.ecartes(),
            "claude_demandes": claude_norm.requests(), "claude_precisions": claude_norm.precisions(), "vitesses": step_rates(), "essai": essai_exemples_norm.etat(),
            "disque": round(shutil.disk_usage(ROOT).free / 1e9, 1), "reseau": online(),
            "memoire": decide_norm.duree_memoire(), "seuil_memoire": decide_norm.SEUIL_MEMOIRE,
            "corpus_a_envoyer": publier.a_envoyer(),
            "sauvegarde": sauvegarder.lire_etat(), "aujourdhui": time.strftime("%Y-%m-%d"),
            "heure": time.strftime("%H:%M:%S"), "maintenant": time.time()}


# --------------------------------------------------------------------------- actions
def spawn(cmd: list[str], log: Path, keep_awake: bool = True) -> int:
    """Lance une commande détachée du tableau (elle survit à sa fermeture)."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(cmd)}\n")
        fh.flush()
        p = subprocess.Popen((["caffeinate", "-is"] if keep_awake else []) + cmd, cwd=ROOT, stdout=fh,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    return p.pid


NAV_CSS = """<style>.tdb{display:flex;gap:1.2em;align-items:baseline;flex-wrap:wrap;font:14px/1.4 system-ui,sans-serif;
border-bottom:1px solid #ddd;padding:0 0 .5em;margin:-1em 0 1em;color:#555}.tdb a{color:#2a4fa3;text-decoration:none}
.tdb a:hover{text-decoration:underline}.tdb .tt{flex:1;min-width:12em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tdb .nx{font-weight:600}</style>"""


def nav_bar(kind: str, doc_id: str) -> str:
    """Barre du haut des interfaces de relecture : retour au tableau, fiche du livre, relecture suivante."""
    r = next((r for r in catalogue() if r["doc_id"] == doc_id), {})
    q = quote(doc_id, safe="")
    info = ", ".join(x for x in [str(r.get("annee") or ""), f"{r['pages']} p." if r.get("pages") else ""] if x)
    return (NAV_CSS + f'<nav class="tdb"><a href="/">← Tableau de bord</a>'
            f'<span class="tt"><b>{REVIEWS[kind]}</b> · <a href="/#livre={q}" title="Fiche du livre">'
            f'{escape(r.get("titre") or doc_id)}</a>{" (" + escape(info) + ")" if info else ""}</span>'
            f'<a class="nx" href="/#suivant={kind}/{q}" title="Relecture suivante de la pile « À vous » '
            f'(commencées d\'abord, puis les plus courtes)">Relecture suivante →</a></nav>')


# --------------------------------------------------------------------------- pile « à vous » et durées
# Avancement des relectures OCR (cas tranchés / cas à trancher par vous), calculé à part toutes les 20 s :
# il faut relire les sorties de Qwen et la mémoire (≈ 4 s pour 50 livres), trop lent pour chaque rafraîchissement.
_ocr = {"global": None, "keys": {}, "etats": {}}


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def refresh_ocr_states() -> None:
    out = OUTPUT
    dec_files = list(out.glob("*/qwen/decisions.jsonl"))
    glob_key = (len(dec_files), max((_mtime(p) for p in dec_files), default=0))
    if glob_key != _ocr["global"]:  # une décision quelque part : la mémoire a pu changer, tout est à revoir
        _ocr["keys"] = {}
        _ocr["global"] = glob_key
    mem = None
    etats = {}
    for r in catalogue():
        d = r["doc_id"]
        if not d:
            continue
        f = batch.load_state(d).get("fait", {})
        if "qwen" not in f or batch.HUMAN in f:
            continue
        q = out / d / "qwen"
        key = (_mtime(q / f"{decide.MODEL}.jsonl"), _mtime(q / "decisions.jsonl"), _mtime(q / "claude_ocr.jsonl"))
        if _ocr["keys"].get(d) == key and d in _ocr["etats"]:
            etats[d] = _ocr["etats"][d]
            continue
        if mem is None:
            mem = decide.Memory("*/qwen/decisions.jsonl", "ocr", decide.reading_pairs)
        try:
            etats[d] = decide.etat(d, mem)
            _ocr["keys"][d] = key
        except Exception as e:  # noqa: BLE001 — un livre illisible ne bloque pas le tableau
            print(f"avancement OCR de {d} : {e}")
    _ocr["etats"] = etats


_norm_vus: set[str] = set()


def refresh_norm_states() -> None:
    """Recompte les cas de normalisation des livres dont la TEI (ou la relecture de Qwen, de Claude) a changé
    depuis le dernier compte : les phrases changées par une correction doivent réapparaître dans « À vous »."""
    mem = None
    for q in sorted(OUTPUT.glob("*/norm/qwen.jsonl")):
        d = q.parent.parent.name
        sources = max(_mtime(p) for p in (q, q.with_name("claude.jsonl"), q.with_name("decisions.jsonl"),
                                          OUTPUT / d / f"{d}.tei.xml"))
        if d in _norm_vus and sources <= _mtime(q.with_name(decide_norm.ETAT)):
            continue
        mem = mem or decide_norm._memory()
        try:
            decide_norm.write_etat(d, mem)
            _norm_vus.add(d)
        except Exception as e:  # noqa: BLE001
            print(f"avancement de la normalisation de {d} : {e}")


def ocr_worker() -> None:
    while True:
        try:
            refresh_norm_states()
        except Exception as e:  # noqa: BLE001
            print("avancement de la normalisation :", e)
        try:
            refresh_ocr_states()
        except Exception as e:  # noqa: BLE001
            print("avancement OCR :", e)
        time.sleep(20)


_rates = {"t": 0, "v": {}}


def step_rates() -> dict[str, float]:
    """Secondes par page de chaque étape (médiane des livres déjà faits, d'après etapes.json), pour les estimations."""
    if time.time() - _rates["t"] < 600:
        return _rates["v"]
    per: dict[str, list[float]] = {}
    for r in catalogue():
        if not r["doc_id"] or not r["pages"]:
            continue
        for step, v in batch.load_state(r["doc_id"]).get("fait", {}).items():
            if m := re.search(r"\((\d+) s\)", v):
                if int(m.group(1)) > 0:
                    per.setdefault(step, []).append(int(m.group(1)) / r["pages"])
    _rates["v"] = {k: round(sorted(v)[len(v) // 2], 1) for k, v in per.items() if len(v) >= 2}
    _rates["t"] = time.time()
    return _rates["v"]


def ready_books(limit: int | None = None) -> list[dict]:
    """Livres prêts à calculer hors ligne : images là, chaîne OCR pas finie, ni en cours, ni en file, ni en erreur, ni écartés."""
    q = read_queue()
    busy = {j["id"] for j in q["attente"]} | ({q["courant"]["id"]} if q["courant"] else set())
    ecart = batch.ecartes()
    run = running_by_book(processes())
    seen, books = set(), []
    for r in catalogue():
        d = r["doc_id"]
        if not d or d in seen or d in ecart or d in busy or d in run:
            continue
        seen.add(d)
        st = batch.load_state(d)
        f = st.get("fait", {})
        if "images" in f and "qwen" not in f and not st.get("erreurs"):
            books.append({"id": d, "pages": r["pages"] or 0})
    books.sort(key=lambda b: b["pages"])
    return books[:limit] if limit else books


# --------------------------------------------------------------------------- file d'attente
# Les calculs demandés depuis le tableau passent un par un : jamais deux OCR ou deux Qwen en même
# temps (mémoire). Un calcul ne démarre que si aucun autre ne tourne, y compris ceux des lots de
# lancer_lots.sh ; les téléchargements, eux, ne comptent pas. La file est gardée sur disque :
# arrêter le tableau la met en pause, le relancer la reprend.
QUEUE = LOGS / "batch" / "file_attente.json"
HEAVY = re.compile(r"scripts/(ocr_pipeline|fix_dropcaps|qwen_check|make_tei|qwen_norm|apply_decisions|apply_norm|essai_exemples_norm)\.py")
# calculs de la file qui ne sont pas un livre : un seul pour l'instant, l'essai d'exemples pour Qwen
ESSAI = "essai-exemples-norm"
SPECIAL = {ESSAI: {"cmd": ["scripts/essai_exemples_norm.py"], "quoi": "Essai : exemples pour Qwen (normalisation)",
                   "log": "essai_exemples_norm.log", "motif": r"scripts/essai_exemples_norm\.py"}}


def job_log(job_id: str) -> Path:
    return LOGS / SPECIAL[job_id]["log"] if job_id in SPECIAL else LOGS / "batch" / f"tableau_{job_id}.log"
_qlock = threading.Lock()


def read_queue() -> dict:
    try:
        q = json.loads(QUEUE.read_text())
    except (FileNotFoundError, ValueError):
        q = {}
    return {"courant": q.get("courant"), "attente": q.get("attente", [])}


def priorite(job: dict) -> int:
    """TEI et normalisation (vos relectures en attendent le résultat) passent avant l'OCR d'un nouveau livre
    (demandé le 2026-12-12) ; à priorité égale, l'ordre d'arrivée est gardé."""
    if job["id"] in SPECIAL:
        return 1
    return 1 if {"images", "ocr", "lettrines", "qwen"} & set(job["steps"].split(",")) else 0


def write_queue(q: dict) -> None:
    q["attente"] = sorted(q["attente"], key=priorite)  # tri stable
    QUEUE.parent.mkdir(parents=True, exist_ok=True)
    tmp = QUEUE.with_name(QUEUE.name + ".part")
    tmp.write_text(json.dumps(q, ensure_ascii=False, indent=1))
    tmp.replace(QUEUE)


def qwen_norm_actif(doc_id: str, oui: bool) -> str:
    """Active ou désactive Qwen dans la normalisation de ce livre (fichier norm/sans_qwen). Désactivé : la relecture
    ne montre plus ses cas, et s'il n'a pas encore tourné, il ne tourne pas. Réactivé : les segments qu'il n'a
    jamais relus (notés sans_qwen par qwen_norm.py) lui sont rendus ; « Traiter » le relance sur eux."""
    norm = OUTPUT / doc_id / "norm"
    marque, q = norm / decide_norm.SANS_QWEN, norm / "qwen.jsonl"
    if not oui:
        norm.mkdir(parents=True, exist_ok=True)
        marque.touch()
        return f"{doc_id} : Qwen désactivé pour la normalisation ; seules vos décisions et celles de Claude comptent."
    marque.unlink(missing_ok=True)
    recs = read_jsonl(q) if q.exists() else []
    garde = [r for r in recs if not r.get("sans_qwen")]
    if len(garde) == len(recs):
        return f"{doc_id} : Qwen réactivé pour la normalisation ; ses propositions reviennent dans la relecture."
    q.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in garde), encoding="utf-8")
    batch.unmark(doc_id, ["qwen_norm"])
    return (f"{doc_id} : Qwen réactivé ; il n'a pas encore relu {len(recs) - len(garde)} segments : "
            "cliquez « Traiter » pour qu'il le fasse.")


def enqueue(doc_id: str, steps: str, label: str) -> str:
    with _qlock:
        q = read_queue()
        if (q["courant"] or {}).get("id") == doc_id and batch.alive(q["courant"]["pid"]):
            return f"{doc_id} est déjà en cours de calcul."
        for job in q["attente"]:
            if job["id"] == doc_id:  # déjà dans la file : on fusionne les étapes demandées
                job["steps"] = ",".join(s for s in batch.STEPS if s in set(job["steps"].split(",")) | set(steps.split(",")))
                write_queue(q)
                return f"{doc_id} est déjà dans la file (position {q['attente'].index(job) + 1})."
        q["attente"].append({"id": doc_id, "steps": steps, "quoi": label, "depuis": time.strftime("%H:%M")})
        write_queue(q)
        n = len(q["attente"])
    queue_tick()
    if (read_queue()["courant"] or {}).get("id") == doc_id:
        return f"{doc_id} : {label} lancé (journal : {job_log(doc_id).relative_to(BASE)})."
    return f"{doc_id} : {label} mis dans la file (position {n}) ; il démarrera quand le calcul en cours sera fini."


def heavy_busy() -> bool:
    """Un calcul lourd tourne-t-il (quel qu'en soit le lanceur) ?"""
    q = read_queue()
    if q["courant"] and batch.alive(q["courant"]["pid"]):
        return True
    procs = processes()
    if any(HEAVY.search(c) for _, c in procs):
        return True
    # lot entre deux étapes : il a noté un livre et une étape autre qu'un téléchargement
    return any(l["etat"].startswith("travail") and l["etape"] not in ("", "images") for l in lots(procs))


def queue_tick() -> None:
    with _qlock:
        q = read_queue()
        if q["courant"] and not batch.alive(q["courant"]["pid"]):
            q["courant"] = None
            write_queue(q)
        if q["courant"] or not q["attente"] or heavy_busy():
            return
        job = q["attente"].pop(0)
        cmd = ([PY] + SPECIAL[job["id"]]["cmd"] if job["id"] in SPECIAL
               else [PY, "scripts/batch.py", "--ids", job["id"], "--steps", job["steps"]])
        pid = spawn(cmd, job_log(job["id"]))
        q["courant"] = dict(job, pid=pid, debut=time.strftime("%H:%M"))
        write_queue(q)


def queue_worker() -> None:
    while True:
        try:
            queue_tick()
        except Exception as e:  # noqa: BLE001 - le tableau ne doit pas tomber pour autant
            print("file d'attente :", e)
        time.sleep(5)


def act(action: str, doc_id: str | None, reason: str | None = None, n: int | None = None,
        ustc: int | None = None, hors_ustc: bool = False) -> dict:
    ids = {r["doc_id"] for r in catalogue() if r["doc_id"]}
    if doc_id is not None and doc_id not in ids and doc_id not in SPECIAL:
        return {"erreur": f"livre inconnu : {doc_id}"}
    log = LOGS / "batch" / f"tableau_{doc_id}.log" if doc_id else LOGS / "tableau.log"
    run_batch = [PY, "scripts/batch.py", "--ids", str(doc_id), "--steps"]
    if action == "ajouter_prets":  # les n plus courts parmi les livres prêts hors ligne
        books = ready_books(max(1, min(int(n or 10), 100)))
        if not books:
            return {"message": "Aucun livre prêt hors ligne à ajouter (images téléchargées, OCR pas encore fait)."}
        for b in books:
            enqueue(b["id"], CHAIN, "traitement")
        return {"message": f"{len(books)} livres ajoutés à la file ({sum(b['pages'] for b in books)} pages) : "
                           + ", ".join(b["id"] for b in books[:5]) + (" …" if len(books) > 5 else "")}
    if action == "traiter":  # tout ce qui reste à faire pour ce livre (sauf OneDrive)
        return {"message": enqueue(doc_id, CHAIN, "traitement")}
    if action == "suite":  # bouton « Livre terminé » de decide.py : la mise en page passe avant la TEI
        if batch.PAGE_HUMAN not in batch.load_state(doc_id).get("fait", {}):
            return {"message": f"{doc_id} : OCR terminé. À vous : la mise en page (zones), avant la TEI."}
        return {"message": enqueue(doc_id, "tei,qwen_norm", "TEI et normalisation")}
    if action == "page_terminee":  # bouton « Mise en page terminée » de mise_en_page.py
        batch.mark(doc_id, batch.PAGE_HUMAN, None, 0)
        fait = batch.load_state(doc_id).get("fait", {})
        if batch.HUMAN not in fait:
            return {"message": f"{doc_id} : mise en page notée terminée ; la TEI attend la fin de la relecture de l'OCR."}
        if "tei" in fait and batch.NORM_HUMAN in fait:  # normalisation déjà relue : « Refaire la TEI » au besoin
            return {"message": f"{doc_id} : mise en page notée terminée."}
        if "tei" in fait:  # TEI faite, normalisation pas encore relue : la TEI n'est pas refaite maintenant ;
            # les zones corrigées passeront dans la TEI au « Livre terminé » de la normalisation (audit 2026-12-12)
            if transcription.FLAG not in batch.load_state(doc_id):
                return {"message": f"{doc_id} : mise en page notée terminée (aucune zone changée, TEI inchangée)."}
            return {"message": f"{doc_id} : mise en page notée terminée. Vos corrections passeront dans la TEI "
                               "quand vous cliquerez « Livre terminé » dans la relecture de la normalisation."}
        # la TEI est à faire : une normalisation déjà notée faite portait sur l'ancienne TEI, le lot la sauterait
        batch.unmark(doc_id, ["qwen_norm"])
        transcription.clear_flag(doc_id)
        return {"message": enqueue(doc_id, "tei,qwen_norm", "TEI et normalisation")}
    if action == "tei_transcription":  # transcription corrigée depuis la normalisation : TEI seule
        batch.unmark(doc_id, ["tei"])
        transcription.clear_flag(doc_id)
        return {"message": enqueue(doc_id, "tei", "TEI refaite (transcription corrigée)")}
    if action in ("qwen_norm_oui", "qwen_norm_non"):  # interrupteur de la fiche : Qwen dans la normalisation
        return {"message": qwen_norm_actif(doc_id, action == "qwen_norm_oui")}
    if action == "tei":  # refaire la TEI (et la relecture des segments changés)
        batch.unmark(doc_id, ["tei", "qwen_norm", batch.NORM_HUMAN])
        return {"message": enqueue(doc_id, "tei,qwen_norm", "TEI refaite")}
    if action == "publier":  # TEI nettoyée dans le dépôt du corpus (rapide : pas de file d'attente)
        try:
            r = publier.publier(doc_id, ustc=int(ustc) if ustc else None, hors_ustc=bool(hors_ustc))
        except publier.Refus as e:
            return {"erreur": f"Non publié : {e}"}
        return {"message": f"{doc_id} {'republié' if r['deja'] else 'publié'} sous {r['id']} ({r['chemin']}). "
                           "Le dépôt du corpus n'est pas encore envoyé sur GitHub."}
    if action == "envoyer_corpus":  # commit + push du dépôt du corpus (bouton, après confirmation)
        try:
            return {"message": publier.envoyer()}
        except publier.Refus as e:
            return {"erreur": str(e)}
        except Exception as e:  # noqa: BLE001  (réseau, délai)
            return {"erreur": f"envoi impossible : {e}"}
    if action in ("demander_claude", "annuler_claude"):
        if action == "annuler_claude":
            claude_norm.set_request(doc_id, False)
            return {"message": f"{doc_id} : demande de passe Claude annulée."}
        # reason : point précis (une page, un segment, un doute) ; sans : passe complète sur la normalisation
        if (OUTPUT / doc_id / "norm" / "qwen.jsonl").exists():
            claude_norm.export(doc_id)
        elif "qwen" in batch.load_state(doc_id).get("fait", {}):  # avant la TEI : l'OCR et les zones
            claude_norm.export_ocr(doc_id)
            reason = reason or "relecture de l'OCR et des zones"
        elif not reason:
            return {"erreur": "L'OCR de ce livre n'est pas encore fait : précisez ce que Claude doit regarder."}
        claude_norm.set_request(doc_id, True, reason)
        suite = ("Claude corrigera la page quand vous lui direz « fais les demandes Claude » (rien ne se fait avant)."
                 if (reason or "").startswith("mise en page") else
                 "Rien ne se fait avant que vous disiez à Claude « fais les demandes Claude » ; ses propositions "
                 "apparaîtront alors dans le tableau de bord, à trancher.")
        return {"message": f"{doc_id} : demande à Claude notée{' (' + reason + ')' if reason else ' (passe complète)'}. {suite}"}
    if action in ("ecarter", "reintegrer"):
        cur = batch.ecartes()
        if action == "ecarter":
            cur[doc_id] = (reason or "").replace("\t", " ").replace("\n", " ").strip()
        else:
            cur.pop(doc_id, None)
        lines = ["doc_id\traison\tdate"]
        old_lines = {l.split("\t")[0]: l for l in (batch.ECARTES.read_text(encoding="utf-8").splitlines()[1:]
                                                     if batch.ECARTES.exists() else [])}
        for d, why in cur.items():
            lines.append(old_lines.get(d) if d in old_lines and d != doc_id else f"{d}\t{why}\t{time.strftime('%Y-%m-%d')}")
        tmp = batch.ECARTES.with_name("ecartes.tsv.part")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tmp.replace(batch.ECARTES)
        if action == "ecarter":
            with _qlock:
                q = read_queue()
                q["attente"] = [j for j in q["attente"] if j["id"] != doc_id]
                write_queue(q)
            return {"message": f"{doc_id} écarté : il ne sera plus traité (filtre « Écartés » pour le revoir)."}
        return {"message": f"{doc_id} réintégré dans le corpus."}
    if action == "sauvegarder":  # sauvegarde vers OneDrive tout de suite (en arrière-plan)
        threading.Thread(target=sauvegarder.sauvegarder, kwargs={"forcer": True}, daemon=True).start()
        return {"message": "Sauvegarde lancée vers OneDrive ; la pastille « Sauvegarde » se met à jour à la fin."}
    if action == "tete":  # passer en tête de la file (après le calcul en cours, sans l'interrompre)
        with _qlock:
            q = read_queue()
            job = next((j for j in q["attente"] if j["id"] == doc_id), None)
            if job is None:
                return {"erreur": f"{doc_id} n'est pas dans la file."}
            q["attente"].remove(job)
            q["attente"].insert(0, job)
            write_queue(q)
        return {"message": f"{doc_id} passe en tête : il démarrera dès la fin du calcul en cours."}
    if action == "retirer":
        with _qlock:
            q = read_queue()
            q["attente"] = [j for j in q["attente"] if j["id"] != doc_id]
            write_queue(q)
        return {"message": f"{doc_id} retiré de la file."}
    if action == "essai_exemples_norm":  # mis dans la file comme un livre ; reprend où il en était
        return {"message": enqueue(ESSAI, "", SPECIAL[ESSAI]["quoi"])}
    if action == "stopper" and doc_id in SPECIAL:
        subprocess.run(["pkill", "-f", SPECIAL[doc_id]["motif"]])
        return {"message": f"{SPECIAL[doc_id]['quoi']} : arrêté ; il reprendra où il en était."}
    if action == "stopper":  # arrêter le calcul en cours sur ce livre (il reprendra où il en était)
        pat = re.escape(doc_id)
        subprocess.run(["pkill", "-f", rf"scripts/batch\.py --ids {pat} "])
        subprocess.run(["pkill", "-f", HEAVY.pattern + rf" .*--id {pat}( |$)"])  # pas les interfaces
        return {"message": f"{doc_id} : calcul arrêté ; « Traiter » le reprendra où il en était."}
    if action == "archive":
        spawn(run_batch + ["archive"], log)
        return {"message": f"{doc_id} : envoi sur OneDrive lancé"}
    if action in ("decide_ocr", "decide_norm", "decide_claude"):
        return {"url": f"/livre/{quote(doc_id, safe='')}/{action[7:]}/"}
    if action == "lancer":
        out = subprocess.run(["zsh", "scripts/lancer_lots.sh"], cwd=ROOT, capture_output=True, text=True, timeout=120)
        return {"message": out.stdout.strip() or out.stderr.strip()}
    if action == "arreter":
        with _qlock:
            write_queue({"courant": None, "attente": []})
        subprocess.run(["pkill", "-f", "scripts/batch.py"])
        return {"message": "File vidée et arrêt demandé à tous les lots (les étapes en cours seront reprises au prochain lancement)."}
    return {"erreur": f"action inconnue : {action}"}


def journal(doc_id: str) -> str:
    logs = sorted((LOGS / "batch").glob(f"{doc_id}_*.log"), key=lambda p: p.stat().st_mtime)
    logs += sorted((LOGS / "batch").glob(f"tableau_{doc_id}.log"))
    parts = []
    for p in logs[-4:]:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        parts.append(f"──── {p.name} (fin)\n" + "\n".join(lines[-40:]))
    return "\n\n".join(parts) or "Aucun journal pour ce livre."


# --------------------------------------------------------------------------- page
PAGE = r"""<!doctype html><html lang="fr"><meta charset="utf-8"><title>e-schato — tableau de bord</title>
<style>
body{font:14px/1.4 system-ui,sans-serif;margin:0;color:#222;background:#fafafa}
header{position:sticky;top:0;background:#fff;border-bottom:1px solid #ddd;padding:.5em 1em;z-index:3}
h1{font-size:17px;margin:0}h2{font-size:16px;margin:0 0 .5em;font-weight:600}
#zones{display:grid;grid-template-columns:minmax(0,1.35fr) minmax(0,1fr);gap:1em;padding:1em}
@media (max-width:1050px){#zones{grid-template-columns:minmax(0,1fr)}}
.zone{background:#fff;border:1px solid #ddd;border-radius:10px;padding:.8em 1em}
.it{display:grid;grid-template-columns:minmax(0,1fr) 150px 150px 92px;gap:.6em;align-items:center;padding:.45em 0;border-top:1px solid #eee}
.it:first-child{border-top:none}.it .ti{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tag{font-size:12px;padding:.1em .5em;border-radius:6px;white-space:nowrap;justify-self:start}
.tag.ocr{background:#ece3fa;color:#4b2a85}.tag.norm{background:#dff1ee;color:#0f5a4e}.tag.claude{background:#fff0dc;color:#8a4b00}
.pbar{height:7px;background:#e6e6e6;border-radius:4px;overflow:hidden}.pbar span{display:block;height:100%;background:#2a6fd6}
.it .main,.it button{justify-self:end}
.big .prog{white-space:normal}.big .bar{width:100%;height:8px}
#file ol{margin:.3em 0 .6em;padding-left:1.6em}#file li{margin:.15em 0}
.add{margin-top:.6em}
#tools{position:sticky;top:var(--h,40px);background:#fafafa;padding:.4em 1em;z-index:2;border-bottom:1px solid #ddd}#tools h2{margin:0}
.row{display:flex;gap:1.2em;flex-wrap:wrap;align-items:center}
.pill{padding:.1em .5em;border-radius:9px;background:#eee}.ok{background:#d6efd6}.ko{background:#f4dede}
button{font:13px system-ui;padding:.2em .6em;cursor:pointer}
input,select{font:14px system-ui;padding:.2em .4em}
table{border-collapse:collapse;width:100%;background:#fff}
th,td{padding:.25em .45em;border-bottom:1px solid #eee;text-align:left;vertical-align:top}
th{position:sticky;top:calc(var(--h,40px) + var(--h2,40px));background:#f3f3f3;cursor:pointer;white-space:nowrap;z-index:1}
td.t{max-width:420px}.t div{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.id{color:#888;font-size:12px}
.c{display:inline-block;min-width:1.6em;text-align:center;border-radius:4px;font-size:12px;padding:0 .25em;margin-right:2px;background:#fff;color:#aaa;border:1px dashed #ccc}
.c.f{background:#2e7d32;color:#fff;border:1px solid #2e7d32}.c.e{background:#c62828;color:#fff;border:1px solid #c62828}.c.r{background:#1e6fd9;color:#fff;border:1px solid #1e6fd9;animation:p 1.5s infinite}
.c.w{background:#fff3e0;color:#a35a00;border:1px dashed #e08a00}
.c.p{background:#f2b705;color:#3a2a00;border:1px solid #d9a400}.c.h{background:#7b3fc4;color:#fff;border:1px solid #7b3fc4;font-weight:600}
@keyframes p{50%{opacity:.5}}
.bar{display:inline-block;vertical-align:middle;width:80px;height:6px;background:#e3e3e3;border-radius:3px;overflow:hidden;margin:3px 4px 0 0}
.bar span{display:block;height:100%;background:#2a6fd6}
.bar .ind{width:30%;animation:ind 1.4s infinite linear}@keyframes ind{from{margin-left:-30%}to{margin-left:100%}}
.qb{display:inline-block;margin-top:3px;padding:0 .5em;border-radius:9px;background:#fde7c2;color:#7a4a00;font-size:12px;font-weight:600}
.prog{white-space:nowrap;margin-top:2px}.bt{font-size:11px;color:#555;vertical-align:middle}
.acts button{margin:0 2px 2px 0}
.main{background:#2a6fd6;color:#fff;border:1px solid #1f56a8;border-radius:4px;font-weight:600}
.sec{background:none;border:none;color:#2a6fd6;text-decoration:underline;padding:0 .3em;font-size:12px}
.busy{color:#1f4a8a;font-size:12px;font-style:italic}
#msg{color:#2a4fa3}.lots div{font-size:13px}
pre{white-space:pre-wrap;background:#111;color:#ddd;padding:1em;max-height:60vh;overflow:auto}
dialog{width:80vw}
.legend .sg{vertical-align:middle}
.segs{display:flex;gap:3px;align-items:center}
.sg{display:inline-block;width:24px;height:9px;border-radius:2px;background:#e4e4e4}
.sg.hu{width:11px;height:11px;border-radius:50%;margin:0 4px}
.sg.f{background:#2e7d32}.sg.r{background:#1e6fd9;animation:p 1.5s infinite}.sg.h{background:#7b3fc4}.sg.p{background:#f2b705}.sg.e{background:#c62828}
.st{font-size:12px;color:#555;margin-top:2px}.st.h{color:#4b2a85;font-weight:600}.st.r{color:#1f4a8a}.st.e{color:#a11}.st.f{color:#225c22}.st.q{color:#7a4a00}
.mini{font-size:11px;padding:0 .4em;border-radius:6px;margin-left:.3em;font-weight:400}.mini.f{background:#dcefdc;color:#225c22}.mini.h{background:#ece3fa;color:#4b2a85}.mini.w{background:#fff0dc;color:#8a4b00}
td.t a{color:inherit;text-decoration:none}td.t a:hover{text-decoration:underline;color:#2a6fd6}.it .ti a{color:inherit;text-decoration:none}.it .ti a:hover{text-decoration:underline}
#fiche{width:min(860px,92vw);border:1px solid #ccc;border-radius:10px;padding:1.2em 1.4em}#fiche::backdrop{background:rgba(0,0,0,.35)}
#fiche h2{font-size:18px;margin:0 2em .2em 0}#fiche h3{font-size:14px;margin:1em 0 .3em}
#fiche .close{position:absolute;top:.5em;right:.6em;border:none;background:none;font-size:22px;cursor:pointer}
.big2 .sg{width:40px;height:12px}.big2 .sg.hu{width:14px;height:14px}.sgl{font-size:11px;color:#666;margin-right:.6em}
.facts{display:flex;flex-wrap:wrap;gap:.4em;margin:.5em 0}.facts button{padding:.3em .7em}
.ft td{padding:.15em .6em .15em 0;border:none}.err{color:#a11}
button.main:disabled{background:#ccc;border-color:#ccc;color:#fff;cursor:not-allowed}
tr.fini td{color:#999;background:#f4f4f4}tr.fini .sg{opacity:.45}tr.fini button{opacity:.6}tr.fini:hover td{color:inherit}
</style>
<header id="hd">
 <div class="row"><h1>e-schato — tableau de bord</h1>
  <span id="disk" class="pill"></span><span id="net" class="pill"></span><span id="mem" class="pill ko" hidden></span><span id="sauv" class="pill" style="cursor:pointer" onclick="sauver()"></span><span id="corpus" class="pill" style="cursor:pointer;background:#fff3cd" onclick="envoyerCorpus(false)" title="Des publications attendent d'être envoyées sur GitHub" hidden></span><span id="counts" class="id"></span>
  <span id="msg"></span><span id="clock" class="id"></span></div>
</header>
<section id="zones">
 <div class="zone"><h2>À vous <span class="id" id="nvous"></span></h2><div id="vous"></div></div>
 <div class="zone"><h2>La machine <span class="id">un calcul à la fois, dans l'ordre de la file</span></h2>
  <div id="cur"></div><div id="file"></div><div class="lots" id="lots"></div>
  <div class="row add"><button id="add" class="main">Ajouter à la file</button>
   <span>les <select id="addn"><option>5</option><option selected>10</option><option>20</option><option>50</option></select> plus courts des livres prêts</span></div>
  <div class="id" id="prets"></div>
  <div class="id" id="essai" style="margin-top:.4em"></div>
  <div class="id" style="margin-top:.6em"><button class="sec" id="stop">tout arrêter (vide la file)</button> · <button class="sec" id="go" title="scripts/lancer_lots.sh : lots qui traitent tout le corpus en continu, hors de la file du tableau">lancer les lots en continu</button></div>
 </div>
</section>
<div id="tools" class="row"><h2>Corpus</h2>
  <input id="q" placeholder="Chercher (titre, identifiant, année…)" size="34">
  <select id="f">
   <option value="">Tous les livres</option><option value="ocr">OCR à trancher</option>
   <option value="norm">Normalisation à trancher</option><option value="run">En cours ou en file</option>
   <option value="err">En erreur</option><option value="noimg">Images à télécharger</option>
   <option value="none">Sans source IIIF</option><option value="done">Normalisation tranchée</option><option value="claude">Passe Claude demandée ou à trancher</option><option value="ecartes">Écartés du corpus</option>
  </select>
  <span id="n" class="id"></span>
  <span class="legend id">Étapes : <span class="sg f"></span> images · OCR · <span class="sg hu h"></span> votre relecture · normalisation · <span class="sg hu h"></span> votre relecture —
   <span class="sg f"></span> fait <span class="sg r"></span> en cours <span class="sg hu h"></span> à vous <span class="sg hu p"></span> commencé <span class="sg e"></span> erreur <span class="sg"></span> à faire</span>
</div>
<table><thead><tr>
 <th data-k="ligne">Ligne</th><th data-k="titre">Titre</th><th data-k="annee">Année</th><th data-k="source">Source</th>
 <th data-k="pages">Pages</th><th data-k="avance" title="Du plus avancé au moins avancé (nombre d'étapes faites), puis du plus court au plus long">Étapes</th><th>Actions</th></tr></thead><tbody id="tb"></tbody></table>
<dialog id="dlg"><pre id="log"></pre><button onclick="dlg.close()">Fermer</button></dialog>
<dialog id="fiche"><button class="close" onclick="closeFiche()" aria-label="Fermer">×</button><div id="fbody"></div></dialog>
<script>
const COLS=[["images","Img","Images téléchargées"],["ocr","OCR","OCR (D-FINE, blla, CATMuS)"],["lettrines","Let","Lettrines lues par Qwen"],
 ["qwen","Qw","Lignes relues par Qwen3.5"],["tranche","Tr","OCR tranché par vous (bouton « Livre terminé »)"],["tei","TEI","TEI normalisée"],
 ["qwen_norm","Nq","Normalisation relue par Qwen"],["archive","1D","Envoyé sur OneDrive"]];
let S=null,R=[],key="avance",asc=true;
const $=id=>document.getElementById(id);
const esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
// Cinq étapes lisibles : trois calculs (barres) et vos deux relectures (ronds)
const PH=[{k:"img",lab:"Images",steps:["images"]},{k:"ocr",lab:"OCR",steps:["ocr","lettrines","qwen"]},
 {k:"rocr",lab:"Votre relecture de l'OCR",human:1},{k:"rpage",lab:"Votre relecture de la mise en page",human:1},
 {k:"norm",lab:"Normalisation (TEI)",steps:["tei","qwen_norm"]},
 {k:"rnorm",lab:"Votre relecture de la normalisation",human:1}];
const STEPLAB=Object.fromEntries(COLS.map(([k,,t])=>[k,t]));
function phase(r,b,P){const f=b.fait;
 if(!P.human){const tip=P.steps.map(k=>`${STEPLAB[k]} : ${b.en_cours.includes(k)?"en cours":b.erreurs[k]?"ERREUR "+b.erreurs[k]:f[k]?"fait le "+f[k]:"à faire"}`).join("\n");
  if(P.steps.some(k=>b.en_cours.includes(k)))return["r",tip];
  if(P.steps.some(k=>b.erreurs[k]&&!f[k]))return["e",tip];
  if(P.steps.every(k=>f[k]))return["f",tip];
  if(P.k==="img"&&b.images_partielles)return["p",`Images : ${b.images_partielles} / ${r.pages??"?"} téléchargées`];
  return[P.steps.some(k=>f[k])?"p":"",tip]}
 if(P.k==="rocr"){if(f.tranche)return["f","Relecture de l'OCR terminée le "+f.tranche];if(!f.qwen)return["","Relecture de l'OCR : après la relecture par Qwen"];
  const e=b.ocr_etat;const t=e?` (${e.par_vous} / ${e.a_vous} cas)`:"";return[b.dec_ocr_vous?"p":"h",(b.dec_ocr_vous?"Relecture de l'OCR commencée":"Relecture de l'OCR à faire")+t]}
 if(P.k==="rpage"){if(f.mise_en_page)return["f","Mise en page relue le "+f.mise_en_page];if(!f.tranche)return["","Mise en page : après la relecture de l'OCR"];
  return["h","Mise en page à relire (zones, strophes, lignes hors zone), avant la TEI"]}
 if(!f.qwen_norm)return["","Relecture de la normalisation : après la normalisation"];
 const e=b.norm_etat||{},t=e.a_vous!==undefined?` (${ncas(e).join(" / ")} cas)`:"";
 if(!npend(b))return["f","Relecture de la normalisation terminée le "+f.tranche_norm+t];
 return[e.par_vous?"p":"h",(f.tranche_norm?"Normalisation : nouveaux cas à trancher":e.par_vous?"Relecture de la normalisation commencée":"Relecture de la normalisation à faire")+t]}
function statut(r,b){const id=r.doc_id,f=b.fait,E=Object.keys(b.erreurs).filter(k=>!f[k]);
 const qn=S.file.attente.findIndex(j=>j.id===id);
 if(b.en_cours.length){const P=PH.find(P=>P.steps&&P.steps.some(k=>b.en_cours.includes(k)));return["r","en cours : "+(b.en_cours.length===1&&b.en_cours[0]==="tei"&&f.qwen_norm?"TEI refaite (vos corrections d'OCR), sans relancer la normalisation":P?P.lab:b.en_cours.join(", "))]}
 if(qn>=0)return["q",`en file d'attente, n° ${qn+1}`];
 if(E.length)return["e","erreur : "+E.map(k=>STEPLAB[k]).join(", ")];
 if(f.qwen&&!f.tranche){const e=b.ocr_etat;return["h","à vous : relecture de l'OCR"+(e?` (${e.par_vous} / ${e.a_vous})`:"")]}
 if(f.tranche&&!f.mise_en_page)return["h","à vous : mise en page"];
 if(npend(b)){const e=b.norm_etat||{};return["h","à vous : relecture de la normalisation"+(e.a_vous!==undefined?` (${ncas(e).join(" / ")})`:"")+(b.transcription?" · corrections à reporter au « Livre terminé »":"")]}
 if(b.transcription)return["h","à vous : transcription corrigée, TEI à refaire"];
 if(S.claude_demandes[id]!==undefined&&f.qwen_norm)return["w","Claude demandé"];
 if(b.publie&&b.a_republier)return["h","à vous : republier (TEI changée depuis la publication)"];
 if(f.tranche_norm)return["f",(b.publie?"publié":"terminé")+(b.onedrive?" · sur OneDrive":"")];
 if(f.tranche)return["","prêt : TEI et normalisation à calculer"];
 if(f.images)return["",f.qwen?"":"prêt à calculer (hors ligne)"];
 if(b.images_partielles)return["",`images en partie (${b.images_partielles} / ${r.pages??"?"})`];
 return["","images à télécharger"+(S.reseau?"":" (Internet)")]}
function etapes(r,b){if(!b)return `<span class="id">${esc(r.manifeste)}</span>`;
 if(S.ecartes[r.doc_id]!==undefined)return `<span class="id">écarté${S.ecartes[r.doc_id]?" : "+esc(S.ecartes[r.doc_id]):""}</span>`;
 const segs=PH.map(P=>{const[c,t]=phase(r,b,P);return `<span class="sg ${P.human?"hu":""} ${c}" title="${esc(P.lab+"\n"+t)}"></span>`}).join("");
 const[c,t]=statut(r,b);const e=b.norm_etat||{},d=S.claude_demandes[r.doc_id];
 const extra=(e.claude_total?` <span class="mini ${e.claude?"h":"f"}" title="Passe Claude : ${e.claude?e.claude+" propositions à trancher":"toutes tranchées"}">Claude</span>`:d!==undefined?` <span class="mini w" title="Demandé à Claude le ${esc(d)} : ${esc(((S.claude_precisions||{})[r.doc_id]||[]).join("\n")||"passe complète")}">Claude demandé</span>`:"")
  +(b.onedrive?` <span class="mini f" title="Envoyé sur OneDrive">OneDrive</span>`:"");
 return `<div class="segs">${segs}</div><div class="st ${c}">${esc(t)}${extra}</div>${bar(b)}`}
// relecture de la normalisation en attente : des cas restent à trancher, ou le livre n'est pas noté terminé
// une seule liste à trancher : cas de Qwen, phrases changées et propositions de Claude (decide_norm.liste_unique)
function npend(b){const e=b.norm_etat||{};return !!b.fait.qwen_norm&&(e.a_vous>e.par_vous||e.claude>0||!b.fait.tranche_norm)}
function ncas(e){const t=e.claude_total||0;return[e.par_vous+t-(e.claude||0),e.a_vous+t]}
function dur(s){if(s>=48*3600)return Math.round(s/86400)+" jours de calcul";s=Math.round(s/60);return s<60?s+" min":Math.floor(s/60)+" h "+String(s%60).padStart(2,"0")}
const BARLAB={images:"Téléchargement",ocr:"OCR",lettrines:"Lettrines",qwen:"Relecture par Qwen",tei:"TEI",qwen_norm:"Normalisation par Qwen",archive:"Envoi OneDrive"};
function bar(b){const a=b.avance;if(!a)return"";const L=BARLAB[a.etape]||a.etape;
 if(!a.total)return `<div class="prog"><div class="bar" title="${esc(L)} : avancement inconnu"><span class="ind"></span></div><span class="bt">${esc(L)}…</span></div>`;
 const pc=Math.min(100,100*(a.fait||0)/a.total);let eta="";
 if(a.debut&&a.fait>0){const el=S.maintenant-a.debut;eta=" · ≈ "+dur(el*(a.total-a.fait)/a.fait)}
 const what=a.unite==="estimé"?"durée estimée":`${a.fait}/${a.total} ${a.unite}`;
 return `<div class="prog" title="${esc(L)} : ${esc(what)}${eta?", reste"+eta.slice(2):""}"><div class="bar"><span style="width:${pc.toFixed(1)}%"></span></div><span class="bt">${esc(L)} ${Math.floor(pc)} %${eta}</span></div>`}
function nextAct(id,b){const f=b.fait,e=b.norm_etat||{};const qpos=S.file.attente.findIndex(j=>j.id===id);
 if(S.ecartes[id]!==undefined)return["reintegrer","Réintégrer","Remettre ce livre dans le corpus",0];
 if(b.en_cours.length)return b.en_cours.some(k=>k!=="images")?["stopper","Arrêter","Arrêter le calcul sur ce livre ; « Traiter » le reprendra où il en était",0]:null;
 if(qpos>=0)return["retirer","Retirer de la file","Retirer ce livre de la file d'attente",0];
 // Claude passe avant vous (OCR et zones, puis normalisation) ; vous pouvez toujours vous en passer (bouton à côté)
 const dem=S.claude_demandes[id],attente=["","Claude demandé","Demandé à Claude le "+dem+" : dites-lui « fais les demandes Claude » ; ses propositions apparaîtront dans la relecture",-1];
 if(f.qwen&&!f.tranche){const e=b.ocr_etat;
  if(dem!==undefined)return attente;
  if(!b.claude_ocr&&!b.dec_ocr_vous)return["claude_livre","Relecture par Claude","Claude relit d'abord l'OCR et les zones ; vous trancherez ensuite ses propositions avec celles de Qwen",1];
  if(e&&e.a_vous>0&&e.par_vous>=e.a_vous)return["decide_ocr","Terminer l'OCR","Toutes les lignes sont tranchées : cliquer « Livre terminé » dans la relecture",1];
  return["decide_ocr",b.dec_ocr_vous?"Reprendre l'OCR":"Relire l'OCR","À vous : relire les propositions de Qwen",1]}
 if(f.tranche&&!f.mise_en_page)return["decide_page","Relire la mise en page","À vous : vérifier les zones page par page, avant la TEI",1];
 if(b.transcription&&f.qwen_norm&&!npend(b))return["tei_transcription","Refaire la TEI","Transcription ou zones corrigées (le "+b.transcription+") : les reporter dans la TEI ; les phrases changées reviendront à relire",1];
 if(dem!==undefined&&f.qwen_norm)return attente;
 if(f.qwen_norm&&e.claude_total===undefined&&!e.par_vous&&!f.tranche_norm)return["claude_livre","Relecture par Claude","Claude relit d'abord toute la normalisation (contresens, mots coupés, noms propres) ; vous trancherez ensuite ses propositions avec celles de Qwen",1];
 if(npend(b))return["decide_norm",e.par_vous?"Reprendre la norm.":"Relire la norm.","À vous : relire la normalisation"+(e.claude?" (avec "+e.claude+" proposition"+(e.claude>1?"s":"")+" de Claude)":""),1];
 if(!f.images&&!S.reseau)return["","Traiter","Hors ligne : les images de ce livre ne sont pas encore téléchargées. Il faut Internet pour le traiter.",-1];
 if(!f.qwen||(f.tranche&&!f.qwen_norm))return["traiter","Traiter",f.images?"Faire maintenant tout ce qui reste pour ce livre":"Télécharger les images puis faire tout ce qui reste pour ce livre",1];
 if(b.tei&&f.tranche_norm&&!b.bloque.length&&(!b.publie||b.a_republier)){
  return["publier",b.publie?"Republier":"Publier",b.publie?"La TEI a changé depuis la publication":"Livre entièrement relu : copier la TEI nettoyée dans le dépôt du corpus (corpus-libelles)",1]}
 return null}
// livre publié sans rien en attente (relecture, propositions de Claude, demande, TEI à refaire, calcul) : ligne grisée
function fini(id,b){return !!(b&&b.publie&&!nextAct(id,b)&&!b.bloque.length&&S.claude_demandes[id]===undefined&&!b.en_cours.length)}
function actBtn(id,n,cls){if(!n)return"";const[a,l,t,m]=n;const go=a==="publier"?`publier('${esc(id)}')`:a==="claude_livre"?`act('demander_claude','${esc(id)}')`:`act('${a}','${esc(id)}')`;
 return m<0?`<button class="main" disabled title="${esc(t)}">${l}</button>`:`<button class="${m?"main":cls||"sec"}" title="${esc(t)}" onclick="${go}">${l}</button>`}
function acts(r,b){if(!b)return"";const id=r.doc_id;const nx=nextAct(id,b);
 // étape Claude proposée : on peut relire tout de suite sans l'attendre
 if(nx&&(nx[0]==="claude_livre"||nx[1]==="Claude demandé")){const f=b.fait,k=f.qwen&&!f.tranche?"ocr":f.qwen_norm&&npend(b)?"norm":"";
  return actBtn(id,nx)+(k?` <button class="sec" title="Relire sans attendre Claude" onclick="act('decide_${k}','${esc(id)}')">Relire</button>`:"")+` <button class="sec" onclick="fiche('${esc(id)}')">fiche</button>`}
 const cl=b.fait.qwen&&S.ecartes[id]===undefined?` <button class="sec" title="Demander à Claude de relire ce livre (passe complète) ou un point précis" onclick="demanderClaude('${esc(id)}')">Claude</button>`:"";
 return actBtn(id,nx)+cl+` <button class="sec" onclick="fiche('${esc(id)}')">fiche</button>`}
function rank(r){const b=S.livres[r.doc_id];if(!b)return[1,3,0,r.pages??1e9];
 // avancement : nombre d'étapes faites (normalisation tranchée comprise), du plus avancé au moins avancé ; puis taille
 const n=[...COLS.map(c=>c[0]),"tranche_norm"].filter(k=>b.fait[k]).length;
 // livres finis (publiés, rien en attente) tout en haut, puis prêts à publier, puis le reste par avancement
 const nx=nextAct(r.doc_id,b),groupe=fini(r.doc_id,b)?0:nx&&nx[0]==="publier"?1:2;
 return [0,groupe,-n,r.pages??1e9]}
function keep(r,b,q,f){if(q&&!(`${r.titre} ${r.doc_id} ${r.annee} ${r.ustc} ${r.source}`.toLowerCase().includes(q)))return false;
 const out=r.doc_id&&S.ecartes[r.doc_id]!==undefined;if(f==="ecartes")return out;if(out)return false;
 if(!f)return true;if(f==="none")return!b;if(!b)return false;
 return {ocr:b.fait.qwen&&!b.fait.tranche,norm:npend(b),run:b.en_cours.length||S.file.attente.some(j=>j.id===r.doc_id)||(S.file.courant||{}).id===r.doc_id,err:Object.keys(b.erreurs).length,
  noimg:!b.fait.images&&r.pages,claude:S.claude_demandes[r.doc_id]!==undefined||(b.norm_etat||{}).claude>0,done:b.fait.qwen_norm&&b.fait.tranche_norm}[f]}
function render(){if(!S)return;const q=$("q").value.trim().toLowerCase(),f=$("f").value;
 const rows=R.filter(r=>keep(r,S.livres[r.doc_id],q,f)).sort((a,b)=>{if(key==="avance"){const x=rank(a),y=rank(b);return (x[0]-y[0]||x[1]-y[1]||x[2]-y[2]||x[3]-y[3])*(asc?1:-1)}
  const x=a[key]??"",y=b[key]??"";return (x>y?1:x<y?-1:0)*(asc?1:-1)});
 $("n").textContent=rows.length+" notices";
 $("tb").innerHTML=rows.map(r=>{const b=S.livres[r.doc_id];return `<tr${fini(r.doc_id,b)?' class="fini" title="Publié, rien à faire"':''}><td>${r.ligne}</td>
  <td class="t"><div title="${esc(r.titre)}">${r.doc_id?`<a href="#livre=${encodeURIComponent(r.doc_id)}" onclick="fiche('${esc(r.doc_id)}');return false">${esc(r.titre)}</a>`:esc(r.titre)}</div><span class="id">${esc(r.doc_id??"")}${r.ustc?" · USTC "+r.ustc:""}</span></td>
  <td>${r.annee??""}</td><td>${esc(r.source)}</td><td>${r.pages??""}</td><td>${etapes(r,b)}</td><td class="acts">${acts(r,b)}</td></tr>`}).join("")}
const T={};  // doc_id -> notice du tableur (titre, pages)
const SPEC={"essai-exemples-norm":"Essai : exemples de normalisation pour Qwen"};  // calculs qui ne sont pas un livre
function titre(id){const r=T[id];return r?r.titre:SPEC[id]||id}
function pages(id){return (T[id]||{}).pages||0}
// ---- zone « À vous » : relectures en attente, commencées d'abord, puis les plus courtes
let tousVous=false;
function pile(){const L=[];
 for(const [id,b] of Object.entries(S.livres)){if(S.ecartes[id]!==undefined)continue;const f=b.fait;
  if(f.qwen&&!f.tranche){const e=b.ocr_etat;L.push({id,k:"ocr",lab:"Relecture OCR",a:"decide_ocr",fait:e?e.par_vous:null,tot:e?e.a_vous:null,
   note:b.en_cours.includes("qwen")?"Qwen relit encore ce livre":""})}
  if(f.tranche&&!f.mise_en_page)L.push({id,k:"page",lab:"Mise en page",a:"decide_page",fait:null,tot:null,note:""});
  if(npend(b)&&!(f.tranche&&!f.mise_en_page)){const e=b.norm_etat||{};L.push({id,k:"norm",lab:f.tranche_norm?"Normalisation (nouveau)":"Normalisation",a:"decide_norm",
   fait:e.a_vous!==undefined?ncas(e)[0]:null,tot:e.a_vous!==undefined?ncas(e)[1]:null,note:e.claude?"dont "+e.claude+" de Claude":""})}}
 const started=x=>x.fait>0?0:1;
 return L.sort((x,y)=>started(x)-started(y)||pages(x.id)-pages(y.id)||x.id.localeCompare(y.id))}
function vous(){const L=pile(),n0=L.filter(x=>x.fait>0).length;
 $("nvous").textContent=L.length?`${L.length} relectures${n0?`, dont ${n0} commencée${n0>1?"s":""}`:""} · commencées d'abord, puis les plus courtes`:"";
 if(!L.length){$("vous").innerHTML=`<div class="id">Rien à relire pour l'instant : les livres arrivent ici quand Qwen a fini de les relire.</div>`;return}
 const show=tousVous?L:L.slice(0,8);
 $("vous").innerHTML=show.map(x=>{const id=esc(x.id),known=x.tot!==null&&x.tot!==undefined;
  const pc=known&&x.tot?Math.min(100,100*x.fait/x.tot):0,done=known&&x.tot&&x.fait>=x.tot;
  const prog=known?`${x.fait} / ${x.tot} cas`+(done?" : tout est tranché, cliquer « Livre terminé »":""):"avancement calculé dans un instant";
  return `<div class="it"><div><div class="ti" title="${esc(titre(x.id))}"><a href="#livre=${encodeURIComponent(x.id)}" onclick="fiche('${id}');return false">${esc(titre(x.id))}</a></div><span class="id">${id} · ${pages(x.id)} p.${x.note?" · "+esc(x.note):""}</span></div>
   <span class="tag ${x.k}">${esc(x.lab)}</span>
   <div title="${esc(prog)}"><div class="pbar"><span style="width:${pc.toFixed(0)}%"></span></div><span class="id">${known?`${x.fait} / ${x.tot} cas`:"…"}${done?" · à finir":""}</span></div>
   <button class="${x.fait>0?"main":""}" onclick="act('${x.a}','${id}')">${done?"Finir":x.fait>0?"Reprendre":"Commencer"}</button></div>`}).join("")
  +(L.length>8?`<div style="padding-top:.4em"><button class="sec" onclick="tousVous=!tousVous;vous()">${tousVous?"n'afficher que les 8 premières":`voir les ${L.length-8} autres`}</button></div>`:"")}
// ---- zone « La machine » : calcul en cours, file, estimations
function reste(id,steps){const b=S.livres[id]||{fait:{}},v=S.vitesses||{},p=pages(id);let s=0;
 for(const st of steps.split(","))if(!b.fait[st]&&v[st])s+=v[st]*p;return s}
function machine(){const F=S.file,cur=F.courant;let h="";
 if(cur){const b=S.livres[cur.id]||{},a=b.avance;let eta=reste(cur.id,cur.steps);
  if(a&&a.total&&a.fait>0&&a.debut){const el=S.maintenant-a.debut,v=(S.vitesses||{})[a.etape]||0;eta+=el*(a.total-a.fait)/a.fait-v*pages(cur.id)}
  const sp=SPEC[cur.id],E=S.essai||{};
  h+=`<div><b>En cours :</b> ${esc(titre(cur.id))} <span class="id">${sp?"":esc(cur.id)+" · "+pages(cur.id)+" p. · "}${esc(cur.quoi)} depuis ${esc(cur.debut)}</span>
   <button class="sec" onclick="act('stopper','${esc(cur.id)}')">arrêter</button></div>
   <div class="big">${sp?`<span class="id">${E.fait||0} / ${E.total||"?"} segments relus · <a href="/essai/exemples-norm">voir les résultats</a></span>`:bar(b)||'<span class="id">démarrage…</span>'}</div>${eta>60?`<div class="id">fin de ce livre ≈ ${dur(eta)}</div>`:""}`}
 else h+=`<div class="id">Aucun calcul du tableau en cours.</div>`;
 $("cur").innerHTML=h;
 let tot=0;const items=F.attente.map((j,n)=>{const e=reste(j.id,j.steps);tot+=e;
  return `<li>${esc(titre(j.id)).slice(0,70)} <span class="id">${SPEC[j.id]?"":pages(j.id)+" p. · "}${esc(j.quoi)}${e?" · ≈ "+dur(e):""}</span>
   ${n?`<button class="sec" onclick="act('tete','${esc(j.id)}')">passer en tête</button>`:""}<button class="sec" onclick="act('retirer','${esc(j.id)}')">retirer</button></li>`});
 $("file").innerHTML=F.attente.length?`<div style="margin-top:.6em"><b>File d'attente :</b> ${F.attente.length} livre${F.attente.length>1?"s":""}${tot?` · ≈ ${dur(tot)} au total`:""}</div><ol>${items.join("")}</ol>`
  :`<div class="id" style="margin-top:.4em">File d'attente vide.</div>`;
 const lots=S.lots.filter(l=>!(cur&&l.livre===cur.id));  // le calcul du tableau est déjà affiché plus haut
 $("lots").innerHTML=lots.length?`<div class="id" style="margin-top:.3em">Lots en continu (lancer_lots.sh) :</div>`+lots.map(l=>`<div class="id">· lot ${l.pid} (${esc(l.etapes)}${l.boucle?", en boucle":""}) : ${l.etat==="attente"?"attend des livres":esc(l.livre)+" → "+esc(l.etape)}</div>`).join(""):"";
 const inq=new Set(F.attente.map(j=>j.id).concat(cur?[cur.id]:[]));let pr=0,np=0,noimg=0;
 for(const [id,b] of Object.entries(S.livres)){if(S.ecartes[id]!==undefined||inq.has(id)||b.en_cours.length)continue;const f=b.fait;
  if(f.images&&!f.qwen&&!Object.keys(b.erreurs).length){pr++;np+=pages(id)}else if(!f.images&&pages(id))noimg++}
 $("prets").textContent=`${pr} livres prêts hors ligne (${np} pages${S.vitesses&&S.vitesses.qwen?", ≈ "+dur(np*((S.vitesses.ocr||0)+(S.vitesses.lettrines||0)+(S.vitesses.qwen||0))):""}) · ${noimg} attendent leurs images (Internet nécessaire${S.reseau?"":", hors ligne en ce moment"})`;
 $("add").disabled=!pr;
 const E=S.essai||{},qd=inq.has("essai-exemples-norm");  // essai : exemples FreEMnorm et vos décisions dans la consigne de Qwen
 $("essai").innerHTML=!E.total?"":E.fait>=E.total?`Essai « exemples pour Qwen » terminé : <a href="/essai/exemples-norm">comparer les propositions</a>`
  :`Essai « exemples pour Qwen » (normalisation) : ${E.fait} / ${E.total} segments relus`+(qd?" · dans la file":` · <button class="sec" onclick="essai()">mettre dans la file</button>`)
  +(E.fait?` · <a href="/essai/exemples-norm">résultats partiels</a>`:"")}
async function essai(){if(await confirmer("Mettre l'essai dans la file ?\nQwen relit 60 segments avec des exemples (≈ 10 à 15 min, calcul lourd) ; il passe quand son tour vient, comme un livre. Rien n'est modifié dans les livres."))act("essai_exemples_norm",null)}
function header(){const b=Object.entries(S.livres).filter(([d])=>S.ecartes[d]===undefined).map(([,x])=>x),n=k=>b.filter(x=>x.fait[k]).length;
 $("disk").textContent=`Disque : ${S.disque} Go libres`+(S.disque<15?" · place disque : supprimer les images des livres publiés (retéléchargeables depuis IIIF)":"");$("disk").className="pill "+(S.disque<15?"ko":"ok");
 {const M=S.memoire||{};$("mem").hidden=!(M.secondes>S.seuil_memoire);
  $("mem").textContent=`Mémoire des décisions à optimiser (${M.secondes} s à charger, le ${M.date}) : demandez-le à Claude`}
 $("net").textContent=S.reseau?"Réseau : oui":"Réseau : non (hors ligne)";$("net").className="pill "+(S.reseau?"ok":"ko");
 const V=S.sauvegarde||{},vj=V.date?Math.round((new Date(S.aujourdhui)-new Date(V.date))/864e5):null;
 {const c=S.corpus_a_envoyer||{fichiers:[],commits:0},n=c.fichiers.filter(f=>f.startsWith("tei/")).length;
  $("corpus").hidden=!(c.fichiers.length||c.commits);$("corpus").textContent=`Corpus : à envoyer sur GitHub${n?" ("+n+" TEI)":""}`}
 $("sauv").textContent=V.erreur?"Sauvegarde : erreur":vj===null?"Sauvegarde : jamais":vj===0?`Sauvegarde : ${V.heure}`:`Sauvegarde : il y a ${vj} j`;
 $("sauv").className="pill "+(!V.erreur&&vj!==null&&vj<=1?"ok":"ko");
 $("sauv").title=V.erreur?`${V.erreur} (essai du ${V.essai}) — cliquer pour réessayer`:V.date?`Dernière sauvegarde vers OneDrive le ${V.date} à ${V.heure} : ${V.fichiers} fichiers, ${V.instantanes} instantanés quotidiens — cliquer pour sauvegarder maintenant`:"Aucune sauvegarde encore — cliquer pour sauvegarder maintenant";
 $("counts").textContent=[["images","Images"],["qwen","OCR"],["tranche","relu OCR"],["qwen_norm","normalisés"],["tranche_norm","relu norm."],["archive","OneDrive"]].map(([k,l])=>`${l} ${n(k)}`).join(" · ")+` · publiés ${b.filter(x=>x.publie).length} (sur ${b.length} livres)`
  +(Object.keys(S.claude_demandes).length?` · Passes Claude demandées : ${Object.keys(S.claude_demandes).length}`:"");
 $("clock").textContent="mis à jour à "+S.heure;vous();machine();
 document.documentElement.style.setProperty("--h",$("hd").offsetHeight+"px");document.documentElement.style.setProperty("--h2",$("tools").offsetHeight+"px")}
async function load(){S=await (await fetch("/etat")).json();header();render();if(FID&&$("fiche").open)drawFiche()}
async function act(a,id,extra){if(a==="archive"&&!await confirmer("Envoyer "+id+" sur OneDrive ?"))return;
 if(a==="arreter"&&!await confirmer("Vider la file et arrêter tous les calculs ?"))return;
 if(a==="stopper"&&!await confirmer("Arrêter le calcul sur "+id+" ?"))return;

 let raison=null;if(a==="ecarter"){raison=await saisir("Écarter "+id+" du corpus ? Il ne sera plus traité (on peut le réintégrer).\nRaison (facultatif) :","");if(raison===null)return}
 if(a.startsWith("decide")){location.href=revUrl(a.slice(7),id);return}
 $("msg").textContent="…";
 const r=await (await fetch("/action",{method:"POST",body:JSON.stringify(Object.assign({action:a,id,raison},extra||{}))})).json();
 $("msg").textContent=r.erreur||r.message;setTimeout(load,1500)}
async function sauver(){if(await confirmer("Sauvegarder maintenant vers OneDrive ?\nDécisions, mémoire, listes de travail, Excel, données d'entraînement et code (pas les images ni les modèles)."))act("sauvegarder",null)}
async function demanderClaude(id){const n=await saisir(`Demander à Claude de relire ${id}.\nLaissez vide pour une passe complète sur la normalisation, ou précisez le point à regarder (page, phrase, doute) :`,"");
 if(n===null)return;act("demander_claude",id,{raison:n.trim()||null})}
async function publier(id){const r=T[id]||{},b=S.livres[id],extra={};
 if(b.bloque.length){avertir(`Pas encore publiable :\n– ${b.bloque.join("\n– ")}`);return}
 if(b.publie){if(!await confirmer(`Republier ${id} sous ${b.publie} ?\nLa TEI publiée est remplacée par la TEI actuelle, nettoyée. L'identifiant ne change pas.`))return}
 else if(r.ustc){if(!await confirmer(`Publier ${id} sous l'identifiant ustc-${r.ustc} ?\nLa TEI nettoyée (sans note ni lien de secours de l'Excel) est copiée dans le dépôt du corpus. Un identifiant publié ne change plus.`))return}
 else{const u=await saisir(`${id} n'a pas de n° USTC dans l'Excel.\nCherchez le livre sur ustc.ac.uk et saisissez son n°.\nLaissez vide s'il est absent de l'USTC : il recevra un numéro eschato-NNNN.\nUn identifiant publié ne change plus.`,"");if(u===null)return;
  const v=u.trim().replace(/^ustc[- ]?/i,"");
  if(v){if(!/^\d+$/.test(v)){avertir("N° USTC : des chiffres seulement.");return}extra.ustc=+v}
  else{if(!await confirmer(`Confirmer que ${id} est absent de l'USTC ?\nIl sera publié sous un numéro eschato-NNNN, définitif.`))return;extra.hors_ustc=true}}
 await act("publier",id,extra);
 if(!/^Non publié/.test($("msg").textContent))envoyerCorpus(true)}
async function envoyerCorpus(apres){const c=(S&&S.corpus_a_envoyer)||{fichiers:[],commits:0};
 const q=apres?"Livre publié dans le dépôt du corpus (sur cet ordinateur).\n\nL'envoyer maintenant sur GitHub ?\n(TEI et catalogue seulement ; il faudra ensuite relancer le site : Actions → « Publier le site »)"
  :`Envoyer le dépôt du corpus sur GitHub ?\n${c.fichiers.length} fichier(s) à enregistrer, ${c.commits} enregistrement(s) en attente d'envoi.\n(Il faudra ensuite relancer le site : Actions → « Publier le site »)`;
 if(!await confirmer(q))return;await act("envoyer_corpus",null)}
function revUrl(k,id){return "/livre/"+encodeURIComponent(id)+"/"+k+"/"}
// « Relecture suivante » des interfaces : première relecture de la pile, hors celle qu'on quitte
function suivant(k,id){const x=pile().find(x=>!(x.id===id&&x.k===k));
 if(x){location.replace(revUrl(x.k,x.id));return true}
 history.replaceState(null,"",location.pathname);$("msg").textContent="Plus rien à relire pour l'instant.";return false}
async function journal(id){$("log").textContent=await (await fetch("/journal/"+encodeURIComponent(id))).text();$("dlg").showModal()}
let FID=null;
function fiche(id){FID=id;history.replaceState(null,"","#livre="+encodeURIComponent(id));drawFiche();if(!$("fiche").open)$("fiche").showModal()}
function closeFiche(){FID=null;history.replaceState(null,"",location.pathname);$("fiche").close()}
function srcUrl(r){const d=r.doc_id;if(r.source==="IA")return"https://archive.org/details/"+d;
 const m=d.match(/^(bsb\d+)(?:_p(\d+)-\d+)?$/);return m?`https://www.digitale-sammlungen.de/de/view/${m[1]}?page=${m[2]||1}`:""}
function drawFiche(){const id=FID;if(!id||!S)return;const r=T[id]||{doc_id:id,titre:id},b=S.livres[id];
 if(!b){$("fbody").innerHTML=`<p>Livre inconnu : ${esc(id)}</p>`;return}
 const f=b.fait,eo=b.ocr_etat,en=b.norm_etat||{},A=(a,l,t)=>`<button title="${esc(t||"")}" onclick="act('${a}','${esc(id)}')">${l}</button>`;
 const links=[r.ustc?`<a href="https://www.ustc.ac.uk/editions/${r.ustc}" target="_blank">notice USTC ${r.ustc}</a>`:"",
  srcUrl(r)?`<a href="${srcUrl(r)}" target="_blank">numérisation (${esc(r.source)})</a>`:"",
  b.tei?`<a href="/tei/${encodeURIComponent(id)}" target="_blank">TEI</a>`:"",
  b.publie?`<b>publié : ${esc(b.publie)}</b>`:""].filter(Boolean).join(" · ");
 const rows=COLS.map(([k,,t])=>`<tr><td>${esc(t)}</td><td>${b.en_cours.includes(k)?"<b>en cours</b>":b.erreurs[k]&&!f[k]?`<span class="err">ERREUR ${esc(b.erreurs[k])}</span>`:f[k]?"fait le "+esc(f[k]):k==="images"&&b.images_partielles?`en partie (${b.images_partielles} / ${r.pages??"?"})`:'<span class="id">à faire</span>'}</td></tr>`).join("")
  +`<tr><td>Normalisation tranchée par vous</td><td>${f.tranche_norm?"fait le "+esc(f.tranche_norm):'<span class="id">à faire</span>'}</td></tr>`;
 const rel=[eo?`OCR : ${eo.par_vous} / ${eo.a_vous} cas tranchés par vous (${eo.cas} propositions de Qwen)`:f.tranche?`OCR : terminé (${b.dec_ocr} décisions)`:"",
  en.a_vous!==undefined?`Normalisation : ${en.par_vous} / ${en.a_vous} cas tranchés par vous (${en.cas} propositions)${en.propagation?`, dont ${en.propagation} issues de vos corrections`:""}`:"",
  b.transcription?`<b>Transcription ou mise en page corrigée le ${esc(b.transcription)} : TEI à refaire</b>`:"",
  en.claude_total?`Passe Claude : ${en.claude_total-en.claude} / ${en.claude_total} propositions tranchées`:S.claude_demandes[id]!==undefined?`Passe Claude demandée le ${esc(S.claude_demandes[id])}`:""].filter(Boolean);
 const acts=[actBtn(id,nextAct(id,b),""),
  f.qwen?A("decide_ocr","Relecture OCR","Ouvrir l'interface de décision OCR"):"",
  f.ocr?A("decide_page","Mise en page","Corriger les zones (étiquettes, strophes, lignes hors zone, ordre de lecture) page par page"):"",
  f.qwen_norm?A("decide_norm","Relecture norm.","Ouvrir l'interface de décision de la normalisation"):"",
  b.en_cours.length?"":b.sans_qwen?A("qwen_norm_oui","Normalisation avec Qwen : non → oui","Qwen relira la normalisation de ce livre et ses propositions seront à trancher"):A("qwen_norm_non","Normalisation avec Qwen : oui → non","Sans Qwen : la relecture ne montre que les propositions de Claude et vos décisions ; Qwen ne tourne pas s'il n'a pas encore tourné"),
  b.transcription?A("tei_transcription","Refaire la TEI (corrections)","Reporter dans la TEI la transcription ou la mise en page corrigées, sans relancer Qwen ; seules les phrases changées reviendront à relire"):"",
  S.claude_demandes[id]!==undefined?A("annuler_claude","Annuler la demande à Claude"):"",
  `<button title="Claude relira la normalisation (passe complète) ou le point que vous précisez ; vous trancherez ses propositions" onclick="demanderClaude('${esc(id)}')">Demander à Claude</button>`,
  f.tranche&&!b.en_cours.length?A("tei","Refaire la TEI","Régénérer la TEI et relire les segments changés"):"",
  b.tei&&f.tranche&&!b.en_cours.length?`<button ${b.bloque.length?"disabled ":""}title="${b.bloque.length?"Pas encore publiable : "+esc(b.bloque.join(" ; ")):"Copier la TEI nettoyée dans le dépôt du corpus (corpus-libelles)"}" onclick="publier('${esc(id)}')">${b.publie?"Republier ("+esc(b.publie)+")":"Publier"}</button>`:"",
  f.ocr&&!b.onedrive&&!b.en_cours.length?A("archive","Envoyer sur OneDrive","Libère de la place une fois envoyé"):"",
  `<button onclick="journal('${esc(id)}')">Journal</button>`,
  S.ecartes[id]!==undefined?A("reintegrer","Réintégrer"):(!b.en_cours.length?A("ecarter","Écarter du corpus","Il ne sera plus traité (réversible)"):"")].filter(Boolean).join(" ");
 const[c,t]=statut(r,b);
 $("fbody").innerHTML=`<h2>${esc(r.titre)}</h2><div class="id">${esc(id)} · ${r.annee??""} · ${esc(r.source??"")} · ${r.pages??"?"} pages · ligne ${r.ligne??"?"} du tableur</div>
  <div style="margin:.5em 0">${links}</div>
  <div class="segs big2">${PH.map(P=>{const[c,t]=phase(r,b,P);return `<span class="sg ${P.human?"hu":""} ${c}" title="${esc(t)}"></span><span class="sgl">${esc(P.lab)}</span>`}).join("")}</div>
  <div class="st ${c}" style="margin:.3em 0 .6em">${esc(t)}</div>${bar(b)}
  <div class="facts">${acts}</div>
  ${f.qwen&&b.bloque.length?`<h3>${b.publie?"Avant de republier":"Avant de publier"}</h3><ul>${b.bloque.map(x=>`<li>${esc(x)}</li>`).join("")}</ul>`:""}
  ${rel.length?`<h3>Relectures</h3><ul>${rel.map(x=>`<li>${x}</li>`).join("")}</ul>`:""}
  <h3>Détail des étapes</h3><table class="ft">${rows}</table>
  <div class="id" style="margin-top:.6em">Dossier : travail/output/${esc(id)}</div>`}

$("go").onclick=async()=>{if(await confirmer("Lancer les lots en continu (scripts/lancer_lots.sh) ? Ils traitent tout le corpus, hors de la file du tableau ; « tout arrêter » les arrête."))act("lancer",null)};$("stop").onclick=()=>act("arreter",null);
$("add").onclick=()=>act("ajouter_prets",null,{n:+$("addn").value});
$("q").oninput=render;$("f").onchange=render;
document.querySelectorAll("th[data-k]").forEach(th=>th.onclick=()=>{asc=key===th.dataset.k?!asc:true;key=th.dataset.k;render()});
fetch("/catalogue").then(r=>r.json()).then(j=>{R=j;for(const r of R)if(r.doc_id&&!T[r.doc_id])T[r.doc_id]=r;
 load().then(()=>{const s=location.hash.match(/^#suivant=(\w+)\/(.+)$/);if(s&&suivant(s[1],decodeURIComponent(s[2])))return;
  const m=location.hash.match(/^#livre=(.+)$/);if(m)fiche(decodeURIComponent(m[1]))});setInterval(load,10000)});
window.addEventListener("hashchange",()=>{const m=location.hash.match(/^#livre=(.+)$/);if(m&&decodeURIComponent(m[1])!==FID)fiche(decodeURIComponent(m[1]))});
$("fiche").addEventListener("close",()=>{if(FID&&!$("fiche").open){FID=null;history.replaceState(null,"",location.pathname)}});  // Échap
</script></html>"""
PAGE = dialogues.installer(PAGE)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, body: bytes, ctype: str, code: int = 200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if not ctype.startswith("image/"):  # pages et données toujours redemandées (code mis à jour, état changé)
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def json(self, obj):
        self.send(json.dumps(obj, ensure_ascii=False).encode(), "application/json")

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            self.send(PAGE.encode(), "text/html; charset=utf-8")
        elif path == "/catalogue":
            self.json(catalogue())
        elif path == "/etat":
            self.json(state())
        elif path.startswith("/livre/"):
            self.review("GET", path)
        elif path == "/essai/exemples-norm":  # page de comparaison de l'essai (partielle pendant le calcul)
            self.send(essai_exemples_norm.rapport_html().encode(), "text/html; charset=utf-8")
        elif path.startswith("/ouvrir/"):  # anciens liens /ouvrir/<type>/<id>
            _, _, kind, doc_id = path.split("/", 3)
            self.redirect(f"/livre/{doc_id}/{kind}/")
        elif path.startswith("/tei/"):  # TEI du livre, pour la lire dans le navigateur
            doc_id = unquote(path[5:])
            tei = OUTPUT / doc_id / f"{doc_id}.tei.xml"
            if doc_id in {r["doc_id"] for r in catalogue() if r["doc_id"]} and tei.exists():
                self.send(tei.read_bytes(), "text/xml; charset=utf-8")
            else:
                self.send_error(404, "pas de TEI pour ce livre")
        elif path.startswith("/journal/"):
            self.send(journal(unquote(path[9:])).encode(), "text/plain; charset=utf-8")
        else:
            self.send_error(404)

    def redirect(self, url: str):
        self.send_response(302)
        self.send_header("Location", url)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def review(self, method: str, path: str):
        """/livre/<id>/<ocr|norm|claude>/… : interfaces de relecture (decide.py, decide_norm.py)."""
        parts = path.split("/", 4)  # '', 'livre', id, type, reste
        doc_id = unquote(parts[2]) if len(parts) > 2 else ""
        kind = parts[3] if len(parts) > 3 else ""
        if kind not in REVIEWS or doc_id not in {r["doc_id"] for r in catalogue() if r["doc_id"]}:
            return self.send(b"livre ou interface inconnus", "text/plain; charset=utf-8", 404)
        if len(parts) == 4:  # URL relatives de la page : il faut la barre finale
            return self.redirect(path + "/")
        sub = "/" + parts[4]
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        nav = nav_bar(kind, doc_id) if sub == "/" else ""
        try:
            if kind == "page":
                code, ctype, out = mise_en_page.serve(doc_id, method, sub, self.headers, body, nav=nav)
            elif kind == "ocr":
                code, ctype, out = decide.serve(doc_id, method, sub, self.headers, body, nav=nav,
                                                suite=lambda d: "file : " + act("suite", d).get("message", ""))
            else:
                code, ctype, out = decide_norm.serve(doc_id, "claude" if kind == "claude" else "qwen", method, sub,
                                                     self.headers, body, nav=nav,
                                                     suite=lambda d: act("tei_transcription", d).get("message", ""))
        except Exception as e:  # noqa: BLE001 — l'erreur s'affiche dans la page, le tableau continue
            import traceback
            traceback.print_exc()
            code, ctype, out = 500, "text/plain; charset=utf-8", f"{type(e).__name__} : {e}".encode()
        if code != 200 and sub == "/":
            msg = escape(out.decode())
            out = (f"<meta charset=utf-8>{NAV_CSS}<body style='font:16px system-ui;max-width:900px;margin:2em auto'>"
                   f"{nav}<p>Impossible d'ouvrir cette relecture : {msg}.</p>").encode()
            ctype = "text/html; charset=utf-8"
        self.send(out, ctype, code)

    def do_POST(self):
        path = urlparse(self.path).path
        if path.startswith("/livre/"):
            return self.review("POST", path)
        if path != "/action":
            return self.send_error(404)
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        try:
            self.json(act(req["action"], req.get("id"), req.get("raison"), req.get("n"),
                          req.get("ustc"), req.get("hors_ustc", False)))
        except Exception as e:  # noqa: BLE001
            self.json({"erreur": f"{type(e).__name__} : {e}"})


def sauvegarde_worker() -> None:
    """Sauvegarde quotidienne vers OneDrive (sauvegarder.py) : vérifie toutes les 30 min si elle est faite."""
    time.sleep(60)
    while True:
        try:
            if not sauvegarder.faite_aujourdhui():
                r = sauvegarder.sauvegarder()
                with (LOGS / "tableau.log").open("a", encoding="utf-8") as fh:
                    fh.write(f"{time.strftime('%Y-%m-%d %H:%M')} sauvegarde : {r.get('message') or r.get('erreur')}\n")
        except Exception:  # noqa: BLE001  (la sauvegarde ne doit jamais arrêter le tableau)
            pass
        time.sleep(1800)


def main():
    catalogue()
    print(f"Tableau de bord -> http://localhost:{PORT}  (Ctrl-C pour arrêter le tableau ; les traitements continuent)")
    threading.Thread(target=queue_worker, daemon=True).start()
    threading.Thread(target=ocr_worker, daemon=True).start()
    threading.Thread(target=sauvegarde_worker, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    os.chdir(ROOT)
    main()
