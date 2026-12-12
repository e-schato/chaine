"""Corrections de mise en page (zones SegmOnto / LADaS) depuis le tableau de bord : /livre/<id>/page/.

Chaque correction est une opération sur une page de l'ALTO (escriptorium/), enregistrée dans
output/<id>/mise_en_page/decisions.jsonl puis appliquée. Les opérations sont rejouables et sans effet
si elles sont déjà faites : rejouer(doc_id) les réapplique après toute régénération de l'ALTO
(apply_decisions.apply l'appelle). Opérations :

  etiquette  {bloc, label}            changer l'étiquette d'une zone
  couper     {bloc, ligne, nouveau}   nouvelle zone (même étiquette) à partir de cette ligne (strophe…)
  isoler     {ligne, label, nouveau}  la ligne seule dans une nouvelle zone (note manuscrite, signature…)
  deplacer   {ligne, vers}            la ligne passe dans une autre zone (rangée selon sa hauteur)
  fusionner  {bloc, dans}             toutes les lignes de la zone passent dans l'autre ; la zone disparaît
  ordre      {bloc, avant}            la zone passe avant une autre dans l'ordre de lecture (lettrines…)
  supprimer  {bloc}                   la zone et ses lignes sont retirées
  cadre      {bloc, box}              cadre de la zone [x, y, largeur, hauteur], s'il suit mal le texte (pas de
                                      bouton : fait par Claude à la demande)

« Annuler » rétablit la page d'avant la dernière opération (copie gardée dans mise_en_page/annuler/) et
retire cette opération du journal. Après des corrections, la TEI est à refaire (bouton du tableau).
"""
from __future__ import annotations

import datetime

import json
import re
import shutil
import threading
import uuid
from pathlib import Path

from lxml import etree
from PIL import Image

import dialogues
import batch
from chemins import OUTPUT
from fichiers import read_jsonl, write_xml

ALTO = "{http://www.loc.gov/standards/alto/ns-v4#}"
Image.MAX_IMAGE_PIXELS = None  # numérisations de très grande taille (ce sont nos images)

# étiquettes proposées dans l'interface, dans l'ordre du guide LADaS (fiche : travail/biblio/fiche_zones.md)
LABELS = [
    "MainZone-P", "MainZone-Head", "MainZone-Lg", "MainZone-PStyled", "MainZone-Continued", "MainZone-Signed",
    "MainZone-Dateline", "MainZone-PLabelled", "MainZone-PQuoted", "MainZone-Item", "MainZone-Ab",
    "MainZone-DropCapital", "TitlePageZone", "MarginTextZone-ManuscriptAddendum", "MarginTextZone-P",
    "RunningTitleZone", "NumberingZone", "QuireMarksZone", "StampZone", "DigitizationArtefactZone",
    "GraphicZone", "GraphicZone-Decoration",
]
VIGNETTE = 1400  # largeur de l'image affichée
_locks: dict[str, threading.Lock] = {}


def _lock(doc_id: str) -> threading.Lock:
    return _locks.setdefault(doc_id, threading.Lock())


def dossier(doc_id: str) -> Path:
    return OUTPUT / doc_id / "mise_en_page"


def journal_path(doc_id: str) -> Path:
    return dossier(doc_id) / "decisions.jsonl"


def page_path(doc_id: str, n: int) -> Path:
    return OUTPUT / doc_id / "escriptorium" / f"{doc_id}_page_{n:03d}.xml"


def pages(doc_id: str) -> list[int]:
    return sorted(int(m.group(1)) for p in (OUTPUT / doc_id / "escriptorium").glob(f"{doc_id}_page_*.xml")
                  if (m := re.search(r"_page_(\d+)\.xml$", p.name)))


# --------------------------------------------------------------------------- ALTO

def _f(el, k) -> float:
    try:
        return float(el.get(k) or 0)
    except ValueError:
        return 0.0


def texte(ligne) -> str:
    return " ".join(s.get("CONTENT") or "" for s in ligne.iter(f"{ALTO}String")).strip()


def etiquettes(tree) -> dict[str, str]:
    return {t.get("ID"): t.get("LABEL") for t in tree.iter(f"{ALTO}OtherTag")}


def tag_id(tree, label: str) -> str:
    """Identifiant de l'étiquette dans l'en-tête de l'ALTO, ajoutée si la page ne l'a pas encore."""
    tags = tree.find(f".//{ALTO}Tags")
    for t in tags:
        if t.get("LABEL") == label:
            return t.get("ID")
    bt = [t for t in tags if re.fullmatch(r"BT\d+", t.get("ID") or "")]
    new = f"BT{max((int(t.get('ID')[2:]) for t in bt), default=0) + 1}"
    el = etree.Element(f"{ALTO}OtherTag", ID=new, LABEL=label, DESCRIPTION=f"block type {label}")
    (bt[-1].addnext(el) if bt else tags.insert(0, el))
    return new


def cadre(bloc):
    """Recalcule le cadre de la zone d'après ses lignes (le polygone d'origine n'est plus juste)."""
    ls = [l for l in bloc.iter(f"{ALTO}TextLine") if l.get("WIDTH")]
    if not ls:
        return
    x0 = min(_f(l, "HPOS") for l in ls)
    y0 = min(_f(l, "VPOS") for l in ls)
    x1 = max(_f(l, "HPOS") + _f(l, "WIDTH") for l in ls)
    y1 = max(_f(l, "VPOS") + _f(l, "HEIGHT") for l in ls)
    for k, v in (("HPOS", x0), ("VPOS", y0), ("WIDTH", x1 - x0), ("HEIGHT", y1 - y0)):
        bloc.set(k, str(int(v)))
    s = bloc.find(f"{ALTO}Shape")
    if s is not None:
        bloc.remove(s)


def uniques(tree) -> bool:
    """L'OCR nomme « eSc_dummyblock_ » toutes les zones qu'il n'a pas su classer : plusieurs sur une page
    porteraient le même identifiant. Elles sont renumérotées dans l'ordre de la page (toujours de la même
    façon, pour que le journal se rejoue sur une page régénérée)."""
    vus: dict[str, int] = {}
    change = False
    for b in tree.iter(f"{ALTO}TextBlock"):
        i = b.get("ID") or "bloc"
        if i in vus:
            vus[i] += 1
            b.set("ID", f"{i}{vus[i]}")
            change = True
        else:
            vus[i] = 0
    return change


BORDS = ("QuireMarksZone", "NumberingZone", "RunningTitleZone")  # petites zones en haut ou en bas de page


def resserrer(tree) -> bool:
    """Une zone de texte (MainZone-…) qui déborde sur une réclame, une signature, un folio ou un titre courant
    est resserrée sur ses lignes : son bas remonte au-dessus de la zone d'en dessous, son haut descend sous
    celle d'au-dessus, sans qu'aucune de ses lignes n'en sorte (le centre de chaque ligne reste dedans).
    Demandé le 2026-12-12 : les zones P descendaient un peu sous le texte et mordaient sur « A ij »."""
    tags = etiquettes(tree)
    cles = ("HPOS", "VPOS", "WIDTH", "HEIGHT")
    def cadre(e):
        return [float(e.get(k) or 0) for k in cles]
    blocs = [(b, tags.get(b.get("TAGREFS"), "")) for b in tree.iter(f"{ALTO}TextBlock")]
    bords = [cadre(b) for b, lab in blocs if lab in BORDS]
    change = False
    for b, lab in blocs:
        if not lab.startswith("MainZone") or lab == "MainZone-DropCapital":
            continue
        x, y, w, h = cadre(b)
        lignes = [cadre(l) for l in b.iter(f"{ALTO}TextLine")]
        centres = [ly + lh / 2 for _, ly, _, lh in lignes]
        if not centres or w * h == 0:
            continue
        haut, bas = y, y + h
        for bx, by, bw, bh in bords:
            if bw * bh == 0 or min(x + w, bx + bw) <= max(x, bx) or min(bas, by + bh) <= max(haut, by):
                continue
            if by + bh / 2 > (haut + bas) / 2:  # zone d'en dessous : le bas remonte
                bas = min(bas, max(by - 2, max(centres) + 1))
            else:  # zone d'au-dessus : le haut descend
                haut = max(haut, min(by + bh + 2, min(centres) - 1))
        if (haut, bas) != (y, y + h):
            b.set("VPOS", str(int(round(haut))))
            b.set("HEIGHT", str(int(round(bas - haut))))
            s = b.find(f"{ALTO}Shape")
            if s is not None:  # le polygone d'origine contredirait le nouveau cadre
                b.remove(s)
            change = True
    return change


def _blocs(tree) -> dict:
    return {b.get("ID"): b for b in tree.iter(f"{ALTO}TextBlock")}


def _lignes(tree) -> dict:
    return {l.get("ID"): l for l in tree.iter(f"{ALTO}TextLine")}


def _vider(bloc):
    if bloc is not None and not list(bloc.iter(f"{ALTO}TextLine")):
        bloc.getparent().remove(bloc)


def _ranger(bloc, ligne):
    """Met la ligne dans la zone, à sa place selon la hauteur ; à même hauteur (« Signé,   TARDIEV. »),
    de gauche à droite."""
    ligne.getparent().remove(ligne)

    def apres(l):
        dy = _f(l, "VPOS") - _f(ligne, "VPOS")
        cote_a_cote = (_f(l, "HPOS") >= _f(ligne, "HPOS") + _f(ligne, "WIDTH")
                       or _f(ligne, "HPOS") >= _f(l, "HPOS") + _f(l, "WIDTH"))
        if cote_a_cote and abs(dy) < min(_f(l, "HEIGHT"), _f(ligne, "HEIGHT")) / 2:
            return _f(l, "HPOS") > _f(ligne, "HPOS")
        return dy > 0
    suiv = next((l for l in bloc.iter(f"{ALTO}TextLine") if apres(l)), None)
    if suiv is not None:
        suiv.addprevious(ligne)
    else:
        bloc.append(ligne)


def appliquer(tree, op: dict) -> bool:
    """Applique une opération ; False si elle est déjà faite ou ne s'applique plus (ligne supprimée…)."""
    B, L = _blocs(tree), _lignes(tree)
    o = op["op"]
    if o == "etiquette":
        b = B.get(op["bloc"])
        tid = tag_id(tree, op["label"])
        if b is None or b.get("TAGREFS") == tid:
            return False
        b.set("TAGREFS", tid)
        if not _f(b, "WIDTH"):  # zone de l'OCR sans cadre : LADAS2TEI la placerait en haut de la page
            cadre(b)
        return True
    if o == "couper":
        b, l = B.get(op["bloc"]), L.get(op["ligne"])
        if b is None or l is None or op["nouveau"] in B or l.getparent() is not b:
            return False
        ls = list(b.iter(f"{ALTO}TextLine"))
        i = ls.index(l)
        if i == 0:
            return False
        nb = etree.Element(f"{ALTO}TextBlock", ID=op["nouveau"])
        if b.get("TAGREFS"):
            nb.set("TAGREFS", b.get("TAGREFS"))
        b.addnext(nb)
        for x in ls[i:]:
            b.remove(x)
            nb.append(x)
        cadre(b), cadre(nb)
        return True
    if o == "isoler":
        l = L.get(op["ligne"])
        if l is None or op["nouveau"] in B:
            return False
        src = l.getparent()
        nb = etree.Element(f"{ALTO}TextBlock", ID=op["nouveau"], TAGREFS=tag_id(tree, op["label"]))
        src.addnext(nb)
        src.remove(l)
        nb.append(l)
        cadre(nb), cadre(src)
        _vider(src)
        return True
    if o == "deplacer":
        l, b = L.get(op["ligne"]), B.get(op["vers"])
        if l is None or b is None or l.getparent() is b:
            return False
        src = l.getparent()
        _ranger(b, l)
        cadre(b), cadre(src)
        _vider(src)
        return True
    if o == "fusionner":
        b, d = B.get(op["bloc"]), B.get(op["dans"])
        if b is None or d is None or b is d:
            return False
        for l in list(b.iter(f"{ALTO}TextLine")):
            _ranger(d, l)
        cadre(d)
        _vider(b)
        return True
    if o == "ordre":
        b, a = B.get(op["bloc"]), B.get(op["avant"])
        if b is None or a is None or b.getnext() is a:
            return False
        b.getparent().remove(b)
        a.addprevious(b)
        return True
    if o == "supprimer":  # zone et ses lignes retirées de la page (bruit, zone vide, doublon de l'OCR)
        b = B.get(op["bloc"])
        if b is None:
            return False
        b.getparent().remove(b)
        return True
    if o == "cadre":
        b = B.get(op["bloc"])
        box = [str(int(v)) for v in op["box"]]
        cles = ("HPOS", "VPOS", "WIDTH", "HEIGHT")
        if b is None or [b.get(k) for k in cles] == box:
            return False
        for k, v in zip(cles, box):
            b.set(k, v)
        s = b.find(f"{ALTO}Shape")
        if s is not None:  # le polygone d'origine contredirait le nouveau cadre
            b.remove(s)
        return True
    raise ValueError(f"opération inconnue : {o}")


# --------------------------------------------------------------------------- journal et rejeu

def journal(doc_id: str) -> list[dict]:
    p = journal_path(doc_id)
    return read_jsonl(p) if p.exists() else []


def rejouer(doc_id: str, page: int | None = None) -> int:
    """Réapplique les opérations du journal (après une régénération de l'ALTO) ; renvoie les pages changées."""
    par_page: dict[int, list[dict]] = {}
    for op in journal(doc_id):
        par_page.setdefault(op["page"], []).append(op)
    n = 0
    for p in sorted(set(pages(doc_id)) | set(par_page)):  # toutes les pages : resserrer() vaut partout
        ops = par_page.get(p, [])
        if page is not None and p != page:
            continue
        # un cadre refait ensuite par une autre correction (ligne déplacée…) ne doit pas revenir
        ops = [op for i, op in enumerate(ops) if op["op"] != "cadre"
               or not any(op["bloc"] in x.get("cadres_refaits", []) for x in ops[i + 1:])]
        path = page_path(doc_id, p)
        if not path.exists():
            continue
        tree = etree.parse(str(path))
        if any([uniques(tree)] + [appliquer(tree, op) for op in ops] + [resserrer(tree)]):
            write_xml(tree, path)
            n += 1
    return n


def faire(doc_id: str, op: dict) -> bool:
    """Applique une opération demandée dans l'interface et l'inscrit au journal."""
    op = {k: v for k, v in op.items() if v is not None}
    if op["op"] in ("couper", "isoler") and not op.get("nouveau"):
        op["nouveau"] = f"eschato_bloc_{uuid.uuid4().hex[:8]}"
    if op["op"] in ("etiquette", "isoler") and op.get("label") not in LABELS:
        raise ValueError(f"étiquette inconnue : {op.get('label')}")
    path = page_path(doc_id, op["page"])
    tree = etree.parse(str(path))
    avant = path.read_bytes()
    uniques(tree)
    cles = ("HPOS", "VPOS", "WIDTH", "HEIGHT")
    cadres = {i: [b.get(k) for k in cles] for i, b in _blocs(tree).items()}
    if not appliquer(tree, op):
        return False
    if op["op"] != "cadre":
        apres = _blocs(tree)
        poses = {x["bloc"] for x in journal(doc_id) if x["op"] == "cadre" and x["page"] == op["page"]}
        refaits = sorted(i for i in poses if i in apres and cadres.get(i) != [apres[i].get(k) for k in cles])
        if refaits:
            op["cadres_refaits"] = refaits
    d = dossier(doc_id)
    (d / "annuler").mkdir(parents=True, exist_ok=True)
    n = len(journal(doc_id))
    (d / "annuler" / f"{n:05d}_page_{op['page']:03d}.xml").write_bytes(avant)
    op.update(date=f"{datetime.datetime.now():%Y-%m-%d %H:%M}", src="interface")
    with journal_path(doc_id).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(op, ensure_ascii=False) + "\n")
    write_xml(tree, path)
    _a_refaire(doc_id)
    return True


def annuler(doc_id: str) -> dict | None:
    """Défait la dernière opération du journal (la page reprend son état d'avant)."""
    ops = journal(doc_id)
    if not ops:
        return None
    op = ops[-1]
    copie = dossier(doc_id) / "annuler" / f"{len(ops) - 1:05d}_page_{op['page']:03d}.xml"
    if not copie.exists():
        raise ValueError("pas de copie de la page d'avant : annulation impossible")
    shutil.copy2(copie, page_path(doc_id, op["page"]))
    copie.unlink()
    p = journal_path(doc_id)
    tmp = p.with_name(p.name + ".part")
    tmp.write_text("".join(json.dumps(o, ensure_ascii=False) + "\n" for o in ops[:-1]), encoding="utf-8")
    tmp.replace(p)
    _a_refaire(doc_id)
    return op


def _a_refaire(doc_id: str):
    """Le tableau propose « Refaire la TEI » (même signal qu'une transcription corrigée)."""
    import transcription
    state = batch.load_state(doc_id)
    state[transcription.FLAG] = f"{datetime.datetime.now():%Y-%m-%d %H:%M}"
    batch.save_state(doc_id, state)


# --------------------------------------------------------------------------- ce que l'interface affiche

def alertes(doc_id: str) -> dict[int, list[str]]:
    """Par page : lignes hors zone, vers en retrait (nouvelle strophe ?)."""
    from controle_corpus import retraits
    out: dict[int, list[str]] = {}
    for p in pages(doc_id):
        tree = etree.parse(str(page_path(doc_id, p)))
        tags = etiquettes(tree)
        lettrines = [(_f(b, "VPOS"), _f(b, "VPOS") + _f(b, "HEIGHT")) for b in tree.iter(f"{ALTO}TextBlock")
                     if "DropCapital" in (tags.get(b.get("TAGREFS")) or "")]
        a = []
        for b in tree.iter(f"{ALTO}TextBlock"):
            lab = tags.get(b.get("TAGREFS"))
            ls = list(b.iter(f"{ALTO}TextLine"))
            if not lab or lab == "default":
                ts = [texte(l) for l in ls if texte(l)]
                if ts:
                    a.append(f"hors zone : « {ts[0][:40]} »" + (f" (+ {len(ts) - 1} lignes)" if len(ts) > 1 else ""))
            elif lab.endswith("-Lg"):
                v = [(_f(l, "HPOS"), _f(l, "VPOS"), texte(l)) for l in ls]
                a += [f"strophe ? « {v[i][2][:40]} »" for i in retraits(v, lettrines)]
        if a:
            out[p] = a
    return out


def ordre_lecture(tree) -> list[str]:
    """Identifiants des zones dans l'ordre où LADAS2TEI les lira : il range les zones d'après leur position
    sur la page (titres courants d'abord, colonnes, lettrine avant son paragraphe), pas d'après l'ordre du
    fichier. Les zones vides qu'il ignore n'y sont pas."""
    import sys
    import tempfile
    vendor = str(Path(__file__).resolve().parent.parent / "vendor" / "LADAS2TEI")
    if vendor not in sys.path:
        sys.path.insert(0, vendor)
    from ladas2tei.alto import parse_alto
    from ladas2tei.ordering import order_page
    with tempfile.NamedTemporaryFile(suffix=".xml") as tmp:
        tree.write(tmp.name, encoding="UTF-8", xml_declaration=True)
        return [b.block_id for b in order_page(parse_alto(tmp.name)).blocks]


def page_json(doc_id: str, n: int) -> dict:
    ps = pages(doc_id)
    if n not in ps:  # page demandée absente (lien ancien, livre sans page 1) : la plus proche
        n = min(ps, key=lambda p: abs(p - n))
    tree = etree.parse(str(page_path(doc_id, n)))
    uniques(tree)  # mêmes identifiants que ceux que faire() verra
    tags = etiquettes(tree)
    page = tree.find(f".//{ALTO}Page")
    W, H = _f(page, "WIDTH"), _f(page, "HEIGHT")

    def box(el):
        return [_f(el, "HPOS"), _f(el, "VPOS"), _f(el, "WIDTH"), _f(el, "HEIGHT")]

    blocs = []
    for b in tree.iter(f"{ALTO}TextBlock"):
        lab = tags.get(b.get("TAGREFS"))
        bx = box(b)
        if not bx[2] and list(b.iter(f"{ALTO}TextLine")):  # zone de l'OCR sans cadre (hors zone) : celui des lignes
            c = etree.Element("c")
            c.extend(etree.fromstring(etree.tostring(l)) for l in b.iter(f"{ALTO}TextLine"))
            cadre(c)
            bx = box(c)
        blocs.append({"id": b.get("ID"), "label": lab if lab and lab != "default" else None, "box": bx,
                      "lignes": [{"id": l.get("ID"), "texte": texte(l), "box": box(l)}
                                 for l in b.iter(f"{ALTO}TextLine")]})
    try:
        lu = ordre_lecture(tree)
    except Exception as e:  # page illisible : ordre du fichier (signalé dans le journal du serveur)
        print(f"mise_en_page : ordre de lecture indisponible, p. {n} de {doc_id} : {e!r}", flush=True)
        lu = [b["id"] for b in blocs]
    rang = {i: k for k, i in enumerate(lu)}
    for b in blocs:
        b["ignoree"] = b["id"] not in rang
    blocs.sort(key=lambda b: rang.get(b["id"], len(rang)))
    ops = journal(doc_id)
    import transcription
    st = batch.load_state(doc_id)
    livre = {"terminee": st.get("fait", {}).get(batch.PAGE_HUMAN), "tei": "tei" in st.get("fait", {}),
             "a_refaire": transcription.FLAG in st,
             "norm_finie": batch.NORM_HUMAN in st.get("fait", {}),
             # case « Normalisation avec Qwen » à côté de « Mise en page terminée » (décochée : norm/sans_qwen)
             "qwen_norm": not (OUTPUT / doc_id / "norm" / "sans_qwen").exists(),
             "qwen_norm_fait": "qwen_norm" in st.get("fait", {})}
    return {"page": n, "pages": ps, "livre": livre, "w": W, "h": H, "blocs": blocs, "labels": LABELS,
            "ops_page": sum(1 for o in ops if o["page"] == n), "derniere": ops[-1] if ops else None}


def vignette(doc_id: str, n: int) -> bytes:
    """Image de la page réduite (gardée dans mise_en_page/vignettes/)."""
    out = dossier(doc_id) / "vignettes" / f"page_{n:03d}.jpg"
    if not out.exists():
        src = page_path(doc_id, n)
        img = next((src.with_suffix(e) for e in (".jpg", ".png") if src.with_suffix(e).exists()), None)
        if img is None:
            raise FileNotFoundError("image de la page introuvable")
        im = Image.open(img).convert("RGB")
        im.thumbnail((VIGNETTE, VIGNETTE * 3))
        out.parent.mkdir(parents=True, exist_ok=True)
        im.save(out, quality=85)
    return out.read_bytes()


# --------------------------------------------------------------------------- serveur (monté par tableau.py)

def serve(doc_id: str, method: str, path: str, headers, body: bytes = b"", nav: str = "") -> tuple[int, str, bytes]:
    js = "application/json"
    if method == "GET":
        if path == "/":
            return 200, "text/html; charset=utf-8", PAGE.replace("__NAV__", nav).replace("__ID__", doc_id).encode()
        if path == "/alertes":
            return 200, js, json.dumps(alertes(doc_id), ensure_ascii=False).encode()
        if m := re.fullmatch(r"/page/(\d+)", path):
            return 200, js, json.dumps(page_json(doc_id, int(m.group(1))), ensure_ascii=False).encode()
        if m := re.fullmatch(r"/image/(\d+)", path):
            return 200, "image/jpeg", vignette(doc_id, int(m.group(1)))
        return 404, "text/plain", b"introuvable"
    if headers.get("X-Livre") != doc_id:  # page restée ouverte sur un autre livre : on n'écrit rien
        return 409, "text/plain", "page d'un autre livre".encode()
    req = json.loads(body or b"{}")
    with _lock(doc_id):
        if path == "/op":
            fait = faire(doc_id, req)
            return 200, js, json.dumps({"fait": fait, **page_json(doc_id, req["page"])}, ensure_ascii=False).encode()
        if path == "/annuler":
            op = annuler(doc_id)
            n = op["page"] if op else req.get("page", 1)
            return 200, js, json.dumps({"annule": op, **page_json(doc_id, n)}, ensure_ascii=False).encode()
    return 404, "text/plain", b"introuvable"


PAGE = (Path(__file__).with_name("mise_en_page.html")).read_text(encoding="utf-8") \
    if Path(__file__).with_name("mise_en_page.html").exists() else "<p>mise_en_page.html manquant</p>"
PAGE = dialogues.installer(PAGE)
