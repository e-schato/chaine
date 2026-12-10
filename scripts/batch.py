"""Traitement par lots du corpus, livre par livre, à partir de data/manifests/index.tsv.

Étapes (dans cet ordre, au choix avec --steps) :
  images    téléchargement des pages IIIF (seule étape, avec archive, qui demande Internet)
  ocr       D-FINE / blla / CATMuS sur les images locales  (scripts/ocr_pipeline.py --iiif)
  lettrines lecture des lettrines par Qwen3.5               (scripts/fix_dropcaps.py)
  qwen      relecture des lignes par Qwen3.5                 (scripts/qwen_check.py)
  -- ensuite on tranche l'OCR dans decide.py ; le bouton « Livre terminé » note l'étape « tranche » --
  tei       TEI normalisée (M2M100 + Marian)                 (scripts/make_tei.py)
  qwen_norm relecture de la normalisation par Qwen3.5        (scripts/qwen_norm.py)
  archive   déplacement vers OneDrive + lien symbolique      (scripts/archive_onedrive.sh)

Une étape ne se lance que si les étapes dont elle dépend sont faites (images <- ocr <- lettrines
<- qwen ; ocr <- archive). Chaque étape réussie est notée dans output/<id>/etapes.json ; une
étape déjà faite est sautée, donc on peut arrêter et relancer un lot à tout moment. Un échec est
noté et le lot passe au livre suivant. Le lot s'arrête si l'espace libre descend sous --min-free Go.

Avec --boucle, un lot qui n'a plus rien à faire attend (nouvel essai toutes les 10 min) tant
qu'un autre lot travaille ou que la récolte des manifestes tourne : le lot « qwen » prend ainsi
les livres au fur et à mesure que le lot « ocr,lettrines » les termine, qui les prend lui-même
au fur et à mesure que le lot « images » les télécharge. Quand tous les lots attendent, ils
s'arrêtent. scripts/lancer_lots.sh lance cette chaîne en une commande.

Sans Internet (détecté au lancement, ou si le réseau tombe en cours de route) : pas
d'« images » ni d'« archive » ; seuls les livres dont les images sont déjà là sont traités,
les autres attendent la prochaine connexion (aucune erreur notée). Les modèles sont chargés
depuis le cache local (scripts/hors_ligne.py).

Les décisions humaines (decide.py), leur report (apply_decisions.py) et la TEI (make_tei.py)
restent hors du lot : elles se font livre par livre, quand on a le temps de trancher.

Exemples :
  .venv/bin/python scripts/batch.py --etat                        # bilan d'avancement
  .venv/bin/python scripts/batch.py --steps ocr,lettrines --dry-run   # ce qui reste à faire
  zsh scripts/lancer_lots.sh                                      # toute la chaîne, détachée

Options : --ids a,b,c (livres précis), --source IA|BSB, --ordre pages (les plus courts
d'abord), --limit N (nombre de livres, un seul passage), --dry-run, --etat.
"""
from __future__ import annotations

import argparse
import atexit
import datetime
import json
import os
import shutil
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd

from fetch_manifests import Offline, download_pages, missing_images

from chemins import ROOT, OUTPUT, LOGS, DATA, PY
STEPS = ["images", "ocr", "lettrines", "qwen", "tei", "qwen_norm", "archive"]
# qwen après les lettrines : les deux lisent / modifient les mêmes ALTO.
# « tranche » n'est pas une étape du lot : c'est le bouton « Livre terminé » de decide.py, une fois
# l'OCR tranché ; la TEI ne se fait qu'après (sinon il faudrait la refaire, et la relecture de
# la normalisation, rattachée au texte des segments, serait en partie à reprendre).
HUMAN = "tranche"
NORM_HUMAN = "tranche_norm"  # normalisation relue par vous (bouton « Livre terminé » de decide_norm.py)
# mise en page (zones) relue par vous, entre l'OCR et la TEI : bouton « Mise en page terminée » de
# mise_en_page.py. Après la TEI, une correction de zone change les segments déjà relus ; avant, rien à reprendre.
PAGE_HUMAN = "mise_en_page"
NEEDS = {"images": [], "ocr": ["images"], "lettrines": ["ocr"], "qwen": ["lettrines"],
         "tei": ["qwen", HUMAN, PAGE_HUMAN], "qwen_norm": ["tei"], "archive": ["ocr"]}
NETWORK = {"images", "archive"}
LOTS = LOGS / "batch" / "lots"  # un fichier par lot en cours : <pid> contenant « attente » ou « travail[\t<id>\t<étape>] »


def log(msg: str):
    print(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def free_gb() -> float:
    return shutil.disk_usage(ROOT).free / 1e9


def online() -> bool:
    r = subprocess.run(["curl", "-sS", "-I", "-o", "/dev/null", "--connect-timeout", "8", "--max-time", "15",
                        "https://archive.org"], capture_output=True)
    return r.returncode == 0


def esc_dir(doc_id: str) -> Path:
    return OUTPUT / doc_id / "escriptorium"


def state_path(doc_id: str) -> Path:
    return OUTPUT / doc_id / "etapes.json"


def load_state(doc_id: str) -> dict:
    p = state_path(doc_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save_state(doc_id: str, state: dict):
    p = state_path(doc_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".part")
    tmp.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)  # écriture atomique : un autre lot peut lire ce fichier au même moment


def mark(doc_id: str, step: str, err: str | None, secs: float):
    state = load_state(doc_id)
    now = f"{datetime.datetime.now():%Y-%m-%d %H:%M}"
    if err:
        state.setdefault("erreurs", {})[step] = f"{now} {err}"
    else:
        state.setdefault("fait", {})[step] = f"{now} ({secs:.0f} s)"
        state.get("erreurs", {}).pop(step, None)
    save_state(doc_id, state)


def unmark(doc_id: str, steps: list[str]) -> bool:
    """Retire des étapes faites (par ex. le livre est retranché : TEI et relecture de la
    normalisation sont à refaire ; qwen_norm ne relira que les segments changés)."""
    state = load_state(doc_id)
    fait = state.get("fait", {})
    if not any(s in fait for s in steps):
        return False
    for s in steps:
        fait.pop(s, None)
    save_state(doc_id, state)
    return True


def run(cmd: list[str], doc_id: str, step: str) -> bool:
    """Lance une étape ; sa sortie va dans logs/batch/<id>_<étape>.log."""
    out = LOGS / "batch" / f"{doc_id}_{step}.log"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a", encoding="utf-8") as fh:
        fh.write(f"\n=== {datetime.datetime.now():%Y-%m-%d %H:%M:%S} {' '.join(cmd)}\n")
        fh.flush()
        r = subprocess.run(cmd, cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT)
    return r.returncode == 0


def commands(step: str, doc_id: str, pages: int) -> list[list[str]]:
    s = str(ROOT / "scripts")
    if step == "ocr":
        return [[PY, "-W", "ignore", f"{s}/ocr_pipeline.py", "--iiif", "--id", doc_id]]
    if step == "lettrines":
        return [[PY, "-W", "ignore", f"{s}/fix_dropcaps.py", "--id", doc_id]]
    if step == "qwen":
        # Qwen3.5 seul (décision du 2026-12-06) : l'accord exigé de deux modèles cachait les lignes
        # où ils divergent, et doublait le temps de calcul
        return [[PY, "-W", "ignore", f"{s}/qwen_check.py", "--id", doc_id, "--model", "qwen3.5", "--pages", f"1-{pages}"]]
    if step == "tei":
        return [[PY, "-W", "ignore", f"{s}/make_tei.py", "--id", doc_id]]
    if step == "qwen_norm":
        return [[PY, "-W", "ignore", f"{s}/qwen_norm.py", "--id", doc_id]]
    if step == "archive":
        return [["zsh", f"{s}/archive_onedrive.sh", doc_id]]
    raise ValueError(step)


def check(step: str, doc_id: str, pages: int) -> str | None:
    """Contrôle après une étape ; renvoie un message d'erreur ou None."""
    if step == "images":
        n = missing_images(doc_id, esc_dir(doc_id))
        return None if n == 0 else f"{n} images manquantes"
    if step == "ocr":
        n = len(list(esc_dir(doc_id).glob(f"{doc_id}_page_*.xml")))
        return None if n == pages else f"{n} ALTO pour {pages} pages"
    if step == "tei":
        return None if (OUTPUT / doc_id / f"{doc_id}.tei.xml").exists() else "TEI absente"
    return None


def report(min_free: float):
    """Bilan : livres et pages par étape faite, erreurs, disque, processus en cours."""
    index = pd.read_csv(DATA / "manifests" / "index.tsv", sep="\t")
    ok = index[(index["statut"] == "ok") & (index["pages"] > 0)].drop_duplicates("doc_id")
    print(f"Index : {len(ok)} livres, {int(ok['pages'].sum())} pages "
          f"({(index['statut'] != 'ok').sum()} notices sans manifeste)")
    errors = []
    for step in STEPS[:4] + [HUMAN, PAGE_HUMAN] + STEPS[4:]:
        books = pages = 0
        for _, r in ok.iterrows():
            st = load_state(r["doc_id"])
            if step in st.get("fait", {}):
                books += 1
                pages += int(r["pages"])
            if step in st.get("erreurs", {}):
                errors.append(f"  {r['doc_id']} / {step} : {st['erreurs'][step]}")
        print(f"  {step:10} fait pour {books:4} livres ({pages} pages)")
    if errors:
        print(f"Erreurs ({len(errors)}) :", *errors[:20], sep="\n")
    def books_with(cond):
        return [r["doc_id"] for _, r in ok.iterrows() if cond(set(load_state(r["doc_id"]).get("fait", {})))]
    for label, ids in (("OCR à trancher avec decide.py", books_with(lambda f: "qwen" in f and HUMAN not in f)),
                       ("mise en page à relire (tableau)", books_with(lambda f: HUMAN in f and PAGE_HUMAN not in f)),
                       ("normalisation à trancher avec decide_norm.py", books_with(lambda f: "qwen_norm" in f and NORM_HUMAN not in f))):
        if ids:
            print(f"{label} ({len(ids)}) : {', '.join(ids[:10])}{' …' if len(ids) > 10 else ''}")
    print(f"Disque : {free_gb():.1f} Go libres (arrêt du lot sous {min_free} Go)")
    procs = subprocess.run(["pgrep", "-fl", "batch.py|ocr_pipeline|fix_dropcaps|qwen_check|qwen_norm|fetch_manifests"],
                           capture_output=True, text=True).stdout.strip()
    print("En cours :", "\n  " + procs.replace("\n", "\n  ") if procs else "rien")


def others(pattern: str) -> list[int]:
    """Processus dont la ligne de commande correspond au motif, sauf ce lot et ses parents
    (caffeinate, nohup, zsh, dont la ligne de commande contient aussi « scripts/batch.py »)."""
    mine, p = set(), os.getpid()
    while p > 1:
        mine.add(p)
        out = subprocess.run(["ps", "-o", "ppid=", "-p", str(p)], capture_output=True, text=True).stdout.strip()
        p = int(out) if out else 1
    pids = subprocess.run(["pgrep", "-f", "--", pattern], capture_output=True, text=True).stdout.split()
    return [int(x) for x in pids if int(x) not in mine]


def busy(doc_id: str) -> bool:
    """Vrai si un autre processus travaille déjà sur ce livre (lancé à la main ou par un autre lot)."""
    # les interfaces de décision (decide.py, decide_norm.py) ne comptent pas : elles ne touchent
    # qu'à leurs fichiers de décisions, et peuvent rester ouvertes longtemps
    return bool(others(rf"(ocr_pipeline|fix_dropcaps|qwen_check|make_tei|qwen_norm|apply_decisions|apply_norm)\.py .*--id {re.escape(doc_id)}( |$)"))


def set_lot_state(state: str | None):
    LOTS.mkdir(parents=True, exist_ok=True)
    p = LOTS / str(os.getpid())
    if state:
        p.write_text(state)
    else:
        p.unlink(missing_ok=True)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def others_working() -> bool:
    """Vrai si un autre lot travaille (et n'attend pas lui-même) ou si la récolte des manifestes tourne."""
    if others(r"scripts/fetch_manifests\.py"):
        return True
    for p in LOTS.glob("*"):
        if not p.name.isdigit() or int(p.name) == os.getpid():
            continue
        if not alive(int(p.name)):
            p.unlink(missing_ok=True)  # lot tué sans avoir pu se désinscrire
            continue
        try:
            if p.read_text().startswith("travail"):
                return True
        except FileNotFoundError:
            pass
    return False


ECARTES = DATA / "ecartes.tsv"  # livres écartés du corpus (doc_id, raison, date) : jamais traités


def ecartes() -> dict[str, str]:
    if not ECARTES.exists():
        return {}
    out = {}
    for line in ECARTES.read_text(encoding="utf-8").splitlines()[1:]:
        parts = line.split("\t")
        if parts and parts[0]:
            out[parts[0]] = parts[1] if len(parts) > 1 else ""
    return out


def make_todo(args, steps: list[str], net: bool) -> list[tuple[str, int, list[str]]]:
    """Livres à traiter, avec pour chacun les étapes à faire (dépendances comprises)."""
    index = pd.read_csv(DATA / "manifests" / "index.tsv", sep="\t")
    index = index[(index["statut"] == "ok") & (index["pages"] > 0)].drop_duplicates("doc_id")
    if args.source:
        index = index[index["source"] == args.source]
    if args.ids:
        wanted = args.ids.split(",")
        index = index[index["doc_id"].isin(wanted)]
        if missing := set(wanted) - set(index["doc_id"]):
            log(f"absents de l'index (ou en erreur) : {', '.join(sorted(missing))}")
    if out := set(ecartes()) & set(index["doc_id"]):
        index = index[~index["doc_id"].isin(out)]
        if args.ids:
            log(f"écartés (data/ecartes.tsv), non traités : {', '.join(sorted(out))}")
    if args.ordre == "pages":
        index = index.sort_values("pages", kind="stable")

    def plan(doc_id: str) -> list[str]:
        done = set(load_state(doc_id).get("fait", {}))
        if "images" not in done and esc_dir(doc_id).exists() and missing_images(doc_id, esc_dir(doc_id)) == 0:
            done.add("images")  # images déjà là (téléchargées par un lancement précédent ou à la main)
        left = []
        for s in steps:
            if s in done:
                continue
            if any(n not in done and n not in left for n in NEEDS[s]):
                continue  # dépendance ni faite ni prévue dans ce lancement
            if s in NETWORK and not net:
                continue
            left.append(s)
        return left

    return [(r["doc_id"], int(r["pages"]), left) for _, r in index.iterrows() if (left := plan(r["doc_id"]))]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--steps", default="images,ocr,lettrines,qwen,tei,qwen_norm", help=f"parmi {','.join(STEPS)}")
    ap.add_argument("--ids", help="identifiants séparés par des virgules")
    ap.add_argument("--source", choices=["IA", "BSB"])
    ap.add_argument("--limit", type=int, help="nombre maximal de livres traités dans ce lancement")
    ap.add_argument("--min-free", type=float, default=5.0, help="espace libre minimal (Go)")
    ap.add_argument("--ordre", choices=["excel", "pages"], default="excel",
                    help="ordre des livres : celui de l'Excel, ou les plus courts d'abord")
    ap.add_argument("--boucle", action="store_true",
                    help="quand il n'y a plus rien à faire, attendre et recommencer tant qu'un autre lot tourne")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--etat", action="store_true", help="bilan d'avancement, sans rien lancer")
    args = ap.parse_args()
    if unknown := set(args.steps.split(",")) - set(STEPS):
        ap.error(f"étapes inconnues : {unknown}")
    steps = [s for s in STEPS if s in args.steps.split(",")]

    if args.etat:
        return report(args.min_free)

    failed: set[str] = set()  # livres en échec dans ce lancement : pas de nouvel essai avant la relance
    if not args.dry_run:
        set_lot_state("travail")
        atexit.register(set_lot_state, None)
        # arrêt par « pkill -f scripts/batch.py » (SIGTERM) : sortie propre, l'étape en cours est
        # interrompue (son sous-processus tué) et sera reprise au prochain lancement
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    t_start = time.time()
    first = True
    while True:
        net = online()
        if not net:
            log("HORS LIGNE : ni téléchargement d'images ni archivage ; seuls les livres dont les images "
                "sont déjà là sont traités")
        todo = [t for t in make_todo(args, steps, net) if t[0] not in failed]
        log(f"{len(todo)} livres à traiter ({sum(p for _, p, _ in todo)} pages), "
            f"étapes demandées : {', '.join(steps)}")
        if first and args.limit:
            todo = todo[:args.limit]
        if args.dry_run:
            for doc_id, pages, left in todo:
                print(f"  {doc_id} ({pages} p.) : {', '.join(left)}")
            return
        first = False
        progressed = False
        for k, (doc_id, pages, left) in enumerate(todo, 1):
            if busy(doc_id):
                log(f"[{k}/{len(todo)}] {doc_id} : déjà en cours dans un autre processus, sauté pour l'instant")
                continue
            for step in left:
                if step in NETWORK and not net:
                    break  # réseau tombé en cours de lot : ce livre attendra la prochaine connexion
                if step != "archive" and free_gb() < args.min_free:
                    log(f"ARRÊT : {free_gb():.1f} Go libres (< {args.min_free}) ; archiver des livres puis relancer")
                    sys.exit(1)
                log(f"[{k}/{len(todo)}] {doc_id} ({pages} p.) : {step}")
                set_lot_state(f"travail\t{doc_id}\t{step}")  # lu par le tableau de bord (scripts/tableau.py)
                t0 = time.time()
                if step == "images":
                    try:
                        download_pages(doc_id, esc_dir(doc_id))
                        err = None
                    except Exception as e:  # noqa: BLE001
                        # Offline : plus de réseau ; sinon (délais dépassés, coupures) on vérifie
                        # que le réseau est toujours là avant d'accuser le livre
                        if isinstance(e, Offline) or not online():
                            net = False
                            log("    réseau perdu : la suite du lot se fait sans téléchargement")
                            break  # pas d'erreur notée : le livre attend la prochaine connexion
                        err = f"échec : {e}"[:200]
                else:
                    ok = all(run(cmd, doc_id, step) for cmd in commands(step, doc_id, pages))
                    err = None if ok else "échec (voir logs/batch)"
                err = err or check(step, doc_id, pages)
                mark(doc_id, step, err, time.time() - t0)
                progressed = True
                if err:
                    failed.add(doc_id)
                    log(f"    {step} : {err} -> livre suivant")
                    break
                log(f"    {step} : ok en {time.time() - t0:.0f} s")
        if not args.boucle or args.limit:
            break
        if progressed:
            continue  # on refait le plan aussitôt : d'autres livres ont pu devenir prêts
        set_lot_state("attente")  # avant de regarder les autres : deux lots qui attendent l'un l'autre s'arrêtent
        if not others_working() and not any(busy(d) for d, _, _ in todo):
            break
        log("rien à faire pour l'instant (un autre lot prépare des livres) ; nouvel essai dans 10 min")
        time.sleep(600)
        set_lot_state("travail")
    if failed:
        log(f"{len(failed)} livres en échec (voir --etat et logs/batch)")
    log(f"Lot terminé en {(time.time() - t_start) / 3600:.1f} h")


if __name__ == "__main__":
    main()
