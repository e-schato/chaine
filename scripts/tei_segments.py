"""Découpage des blocs TEI en <seg><orig/><reg/></seg> (à la manière de TheatreLFSV2/origReg).

- <orig> conserve le texte diplomatique (ſ, tildes, ¬) et les <lb/>/<pb/> à leur place ;
- <reg> reçoit la forme normalisée (texte recollé, césures supprimées) ;
- découpage après . ; : ! ? puis, si le segment reste trop long, après les virgules.
"""
from __future__ import annotations

import re

from lxml import etree as ET

TEI_NS = "http://www.tei-c.org/ns/1.0"
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"
MARK = ""  # emplacement d'un <lb/> ou <pb/> dans le flux de texte
BLOCKS = {"p", "head", "ab", "note", "item", "dateline", "signed", "quote", "l"}  # l : un vers = un segment
MAX_LEN = 300

# Zones LADaS à ne pas segmenter ni normaliser, sous leur forme TEI (cf. LADAS2TEI mappings.py) :
# MusicZone (notatedMusic), Numbering/QuireMarks/RunningTitle/DigitizationArtefact (fw, milestone),
# Seal/Stamp (stamp), Table/Graphic/Graphic-Decoration (figure, et tout ce qu'elles contiennent),
# Damage (damage), DropCapital (hi rend="drop-capital"), MarginTextZone-ManuscriptAddendum (note type="handwritten").
# La page de titre (div type="titlePage") est normalisée depuis le 2026-12-10, une ligne par segment.
EXCLUDED_TAGS = {"notatedMusic", "fw", "milestone", "stamp", "figure", "damage"}
EXCLUDED_TYPED = {("note", "handwritten"), ("hi", "drop-capital")}


def T(tag):
    return f"{{{TEI_NS}}}{tag}"


def _local(el):
    return ET.QName(el).localname


def _split_points(stream: str, pattern: str) -> list[int]:
    # coupe juste après la ponctuation ; espaces et <lb/> suivants vont au segment suivant
    return [m.start() for m in re.finditer(pattern, stream)]


def _cut(stream: str, points: list[int]) -> list[str]:
    # un morceau sans texte (espaces, <lb/>, <pb/>) est rattaché au précédent, jamais jeté :
    # sinon un <pb/> placé en fin de paragraphe disparaît
    bounds = [0, *points, len(stream)]
    out, carry = [], ""
    for a, b in zip(bounds, bounds[1:]):
        piece = stream[a:b]
        if piece.strip(" " + MARK):
            out.append(carry + piece)
            carry = ""
        elif out:
            out[-1] += piece
        else:
            carry += piece
    if carry and not out:
        out = [carry]
    return out


def split_stream(stream: str) -> list[str]:
    # ; : ! ? coupent toujours ; le point seulement s'il est suivi d'une majuscule
    # et ne suit pas une initiale isolée (« M. », « S. »)
    pattern = rf"(?:(?<=[;:!?])|(?<=[^\s{MARK}][^\s{MARK}]\.))(?=[\s{MARK}]+)(?![\s{MARK}]+[a-zà-ÿſ&])"
    parts = _cut(stream, _split_points(stream, pattern))
    out = []
    for p in parts:
        if len(p) <= MAX_LEN:
            out.append(p)
            continue
        # segment trop long : découpe aux virgules en morceaux d'environ MAX_LEN
        commas = _split_points(p, rf"(?<=,)(?=[\s{MARK}]+)")
        start, cut = 0, []
        for c in commas:
            if c - start >= MAX_LEN // 2:
                cut.append(c)
                start = c
        out += _cut(p, cut)
    return out


def title_page(el) -> bool:
    return any(_local(n) == "div" and n.get("type") == "titlePage" for n in el.iterancestors())


def split_lines(stream: str, marks) -> list[str]:
    """Page de titre : un segment par ligne imprimée (titre, lieu, imprimeur, date…). Un mot coupé en fin de
    ligne (¬ ou -) garde ses deux lignes ensemble."""
    pos, k = [], 0
    for i, ch in enumerate(stream):
        if ch != MARK:
            continue
        m = marks[k] if k < len(marks) else None
        k += 1
        avant = stream[:i].rstrip(" ")
        if m is not None and _local(m) == "lb" and avant.strip(" " + MARK) and not avant.endswith(("¬", "-")):
            pos.append(i)
    return _cut(stream, pos)


def plain(orig_stream: str, marks=()) -> str:
    """Texte recollé pour la normalisation : césure (¬ ou -) + saut de ligne -> rien, saut -> espace.
    Une lettrine (<hi>) est remplacée par sa lettre, collée au mot qui suit."""
    chunks = orig_stream.split(MARK)
    s = chunks[0]
    for m, tail in zip(marks, chunks[1:]):
        s += ((m.text or "") if _local(m) == "hi" else MARK) + tail
    # césure suivie de plusieurs repères (<pb/>, <fw/>, <lb/> au saut de page) : le mot est recollé
    s = re.sub(rf"[¬\-][\s{MARK}]*{MARK}[\s{MARK}]*", "", s)
    s = s.replace(MARK, " ")
    return re.sub(r"\s+", " ", s).strip()


def excluded(el) -> bool:
    """Vrai si l'élément ou l'un de ses ancêtres correspond à une zone non normalisée."""
    for node in (el, *el.iterancestors()):
        name = _local(node)
        if name in EXCLUDED_TAGS or (name, node.get("type") or node.get("rend")) in EXCLUDED_TYPED:
            return True
    return False


def collect_blocks(root) -> list[tuple]:
    """Repère les blocs dont le contenu n'est que du texte et des <lb/>/<pb/>."""
    found = []
    for el in root.find(f".//{T('body')}").iter(*(T(b) for b in BLOCKS)):
        if excluded(el):
            continue
        kids = list(el)
        # milestone : numéro de page ajouté par LADAS2TEI ; fw, stamp : titre courant, signature, tampon posés
        # au saut de page quand le paragraphe continue sur la page suivante (leur texte n'est pas normalisé)
        # (de même pour une note manuscrite en tête de page : folio d'un possesseur)
        allowed = ("lb", "pb", "milestone", "fw", "stamp")
        if not kids or any(_local(k) not in allowed and (_local(k), k.get("type")) != ("note", "handwritten") and (_local(k), k.get("rend")) != ("hi", "drop-capital")
                           for k in kids):
            continue
        stream, marks = el.text or "", []
        for k in kids:
            stream += MARK + (k.tail or "")
            marks.append(k)
        found.append((el, stream, marks))
    return found


def segment_tree(root, doc_id: str, normalize=None) -> int:
    """Remplace le contenu des blocs par des <seg>. normalize(list[str]) -> list[(reg, cert)]."""
    blocks = collect_blocks(root)
    pieces = []  # (élément, [(orig_stream, marks), ...])
    for el, stream, marks in blocks:
        segs, i = [], 0
        parts = [stream] if _local(el) == "l" else split_lines(stream, marks) if title_page(el) else split_stream(stream)
        for part in parts:
            n = part.count(MARK)
            segs.append((part, marks[i:i + n]))
            i += n
        pieces.append((el, segs))

    texts = [plain(s, m) for _, segs in pieces for s, m in segs]
    regs = normalize(texts) if normalize else [(None, None)] * len(texts)

    k = 0
    for el, segs in pieces:
        for child in list(el):
            el.remove(child)
        el.text = None
        prev = None
        for part, marks in segs:
            k += 1
            stripped = part.lstrip(" ")
            if prev is not None and len(stripped) < len(part):
                prev.tail = " "  # l'espace entre deux segments reste hors de <orig>
            part = stripped
            seg = prev = ET.SubElement(el, T("seg"), {XML_ID: f"{doc_id}_s{k}"})
            orig = ET.SubElement(seg, T("orig"))
            chunks = part.split(MARK)
            orig.text = chunks[0]
            for m, tail in zip(marks, chunks[1:]):
                m.tail = tail
                orig.append(m)
            reg_text, cert = regs[k - 1]
            if reg_text is not None:
                reg = ET.SubElement(seg, T("reg"))
                reg.text = reg_text
                if cert:
                    reg.set("cert", cert)
    return k
