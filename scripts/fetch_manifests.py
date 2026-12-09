"""Récupère les manifestes IIIF des notices Internet Archive et BSB de l'Excel.

Pour chaque notice : manifeste brut dans data/manifests/<doc_id>.json, et une ligne dans
data/manifests/index.tsv (n° de ligne Excel, USTC, source, doc_id, pages, dimensions, statut).
Pour BSB, le lien de l'Excel ne couvre qu'une plage de pages du volume (ersteseite /
letzteseite) : la plage est conservée et seules ces pages sont comptées.

Une requête à la fois, pause entre deux requêtes, reprise possible (manifestes déjà
présents non retéléchargés). Gallica (Cloudflare) et Google Books (pas d'IIIF) sont ignorés.

Usage : .venv/bin/python scripts/fetch_manifests.py [--limit N] [--pause 1.5]
"""
from __future__ import annotations

import argparse
import json
import re
import time
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import pandas as pd

from chemins import DATA, EXCEL
OUT = DATA / "manifests"
UA = "Mozilla/5.0 (research OCR pipeline; IIIF manifest harvest)"


REJETES = DATA / "liens_rejetes.tsv"  # (USTC, doc_id, raison) : lien du tableur qui ne donne pas ce livre


def rejected() -> set[tuple[int, str]]:
    if not REJETES.exists():
        return set()
    out = set()
    for line in REJETES.read_text(encoding="utf-8").splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0].strip().isdigit():
            out.add((int(parts[0]), parts[1].strip()))
    return out


def target(row) -> dict | None:
    """Source, identifiant et URL du manifeste pour une notice (lien principal, sinon de réserve) ;
    un lien noté dans data/liens_rejetes.tsv pour cette notice est ignoré."""
    try:
        ustc = int(row["USTC n."])
    except (TypeError, ValueError):
        ustc = None
    bad = {d for u, d in rejected() if u == ustc}
    for url in (row["Link diretto al PDF"], row["Link di riserva"]):
        url = str(url)
        if bad and any(f"/{d}/" in url or f"id={d.split('_p')[0]}" in url for d in bad):
            continue
        if m := re.match(r"https?://archive\.org/download/([^/]+)/", url):
            ia = unquote(m.group(1))
            return {"source": "IA", "doc_id": ia, "range": None,
                    "manifest": f"https://iiif.archive.org/iiif/{ia}/manifest.json"}
        if "digitale-sammlungen.de" in url:
            q = parse_qs(urlparse(url).query)
            bsb = q["id"][0]
            rng = (int(q["ersteseite"][0]), int(q["letzteseite"][0])) if "ersteseite" in q else None
            doc_id = f"{bsb}_p{rng[0]}-{rng[1]}" if rng else bsb
            return {"source": "BSB", "doc_id": doc_id, "range": rng,
                    "manifest": f"https://api.digitale-sammlungen.de/iiif/presentation/v2/{bsb}/manifest"}
    return None


class Offline(RuntimeError):
    """Pas de réseau : inutile de réessayer."""


# codes de sortie de curl qui signalent l'absence de réseau (proxy ou hôte introuvable, connexion refusée)
CURL_OFFLINE = {5, 6, 7}


def get(url: str, tries: int = 4) -> bytes:
    """Téléchargement par curl : il utilise les certificats du trousseau macOS
    (Python seul échoue ici : certificat intermédiaire non reconnu).
    Sans réseau, lève Offline aussitôt ; sur 429 / 5xx / coupure, réessaie en ralentissant."""
    code = "000"
    for i in range(tries):
        r = subprocess.run(["curl", "-sS", "-L", "--connect-timeout", "15", "--max-time", "180", "-A", UA,
                            "-w", "\\n%{http_code}", url], capture_output=True)
        if r.returncode in CURL_OFFLINE:
            raise Offline("pas de réseau")
        body, _, code = r.stdout.rpartition(b"\n")
        code = code.decode() or "000"
        if r.returncode == 0 and code == "200":
            return body
        if code in ("403", "404"):
            raise RuntimeError(f"HTTP {code}")
        time.sleep(10 * (i + 1))
    raise RuntimeError(f"échec après {tries} essais (dernier code {code})")


def canvases(man: dict) -> list[dict]:
    """Liste de pages (id de la page, URL de l'image, largeur, hauteur), IIIF v2 ou v3."""
    out = []
    if "items" in man:  # v3 (Internet Archive)
        for c in man["items"]:
            body = c["items"][0]["items"][0]["body"]
            out.append({"canvas": c["id"], "image": body["id"], "w": c.get("width"), "h": c.get("height")})
    else:  # v2 (BSB)
        for c in man["sequences"][0]["canvases"]:
            out.append({"canvas": c["@id"], "image": c["images"][0]["resource"]["@id"],
                        "w": c.get("width"), "h": c.get("height")})
    return out


def pages_of(doc_id: str) -> list[dict]:
    """Pages du document d'après son manifeste local (plage « _pA-B » des volumes BSB respectée)."""
    canv = canvases(json.loads((OUT / f"{doc_id}.json").read_text(encoding="utf-8")))
    if m := re.search(r"_p(\d+)-(\d+)$", doc_id):
        canv = canv[int(m.group(1)) - 1:int(m.group(2))]
    return canv


def image_name(doc_id: str, n: int) -> str:
    return f"{doc_id}_page_{n:03d}.jpg"


def read_iiif(out_dir: Path) -> dict:
    """output/<id>/iiif.json : image -> {n, canvas, image}, une entrée par page téléchargée."""
    p = out_dir.parent / "iiif.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def removed_pages(out_dir: Path) -> dict[str, dict]:
    """Pages dont l'image a été supprimée à la main (pages blanches, pour gagner de la place) :
    téléchargées une fois (donc notées dans iiif.json) mais absentes du disque. Elles ne sont
    jamais retéléchargées ; l'OCR leur donne un ALTO vide, si bien que la TEI garde leur <pb>
    et leur lien IIIF."""
    return {name: e for name, e in read_iiif(out_dir).items() if not (out_dir / name).exists()}


def missing_images(doc_id: str, out_dir: Path) -> int:
    removed = {e["n"] for e in removed_pages(out_dir).values()}
    return sum(1 for n in range(1, len(pages_of(doc_id)) + 1)
               if n not in removed and not (out_dir / image_name(doc_id, n)).exists()
               and not (out_dir / image_name(doc_id, n)).with_suffix(".png").exists())  # .png : livres tirés d'un PDF


def download_pages(doc_id: str, out_dir: Path, pages: list[int] | None = None, pause: float = 1.0) -> list[Path]:
    """Télécharge les pages IIIF en pleine résolution (JPEG tel quel), sans retélécharger l'existant,
    et tient à jour output/<id>/iiif.json (n° de page, identifiant de la page, URL de l'image)."""
    canv = pages_of(doc_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    index_path = out_dir.parent / "iiif.json"
    index = read_iiif(out_dir)
    removed = removed_pages(out_dir)
    paths = []
    try:
        for n in pages or range(1, len(canv) + 1):
            if n > len(canv):
                break
            c = canv[n - 1]
            p = out_dir / image_name(doc_id, n)
            if p.name in removed:
                continue  # image supprimée à la main (page blanche) : ni retéléchargée ni lue
            if not p.exists():
                tmp = p.with_suffix(".part")
                tmp.write_bytes(get(c["image"]))
                tmp.rename(p)  # jamais d'image tronquée sous le nom définitif
                time.sleep(pause)  # politesse envers le serveur
            index[p.name] = {"n": n, "canvas": c["canvas"], "image": c["image"]}
            paths.append(p)
    finally:
        tmp = index_path.with_suffix(".part")
        tmp.write_text(json.dumps(index, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(index_path)  # jamais de iiif.json tronqué, même si le lot est arrêté en pleine écriture
    return paths


def write_index(rows: list[dict]):
    tmp = OUT / "index.tsv.part"
    pd.DataFrame(rows).to_csv(tmp, sep="\t", index=False)
    tmp.replace(OUT / "index.tsv")  # écriture atomique : le lot peut lire l'index pendant la récolte


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--pause", type=float, default=1.5)
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    df = pd.read_excel(EXCEL)
    rows = []
    done = 0
    offline = False
    for i, row in df.iterrows():
        t = target(row)
        if t is None:
            continue
        path = OUT / f"{t['doc_id']}.json"
        status = "ok"
        try:
            if not path.exists():
                if args.limit is not None and done >= args.limit:
                    continue
                if offline:
                    raise Offline("pas de réseau")
                path.write_bytes(get(t["manifest"]))
                done += 1
                time.sleep(args.pause)
            pages = canvases(json.loads(path.read_text(encoding="utf-8")))
            if t["range"]:
                a, b = t["range"]
                pages = pages[a - 1:b]
        except Offline:
            offline = True  # les manifestes déjà là restent lus ; les autres, à la prochaine connexion
            status, pages = "à récupérer (hors ligne)", []
        except Exception as e:  # noqa: BLE001 — on note l'échec et on continue
            status, pages = f"erreur : {e}"[:120], []
            path.unlink(missing_ok=True)
        px = sum((p["w"] or 0) * (p["h"] or 0) for p in pages)
        rows.append({"ligne_excel": i + 2, "ustc": row["USTC n."], "source": t["source"], "doc_id": t["doc_id"],
                     "pages": len(pages), "largeur_p1": pages[0]["w"] if pages else "",
                     "hauteur_p1": pages[0]["h"] if pages else "", "megapixels": round(px / 1e6, 1),
                     "statut": status})
        print(f"{len(rows):4} {t['source']:3} {t['doc_id'][:50]:50} {len(pages):4} p. {status}", flush=True)
        write_index(rows)
    print(f"index : {OUT / 'index.tsv'}" + (" — hors ligne : relancer à la prochaine connexion" if offline else ""))


if __name__ == "__main__":
    main()
