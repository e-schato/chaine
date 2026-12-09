"""Chaîne OCR : PDF ou manifeste IIIF -> images -> D-FINE (régions) + blla (lignes) -> CATMuS (texte)
-> export au format eScriptorium (image + ALTO v4 par page + METS.xml).

Source IIIF (--iiif) : les pages sont téléchargées en pleine résolution (JPEG, tel quel) depuis
data/manifests/<id>.json (scripts/fetch_manifests.py), et output/<id>/iiif.json garde pour
chaque page l'identifiant IIIF de la page (canvas) et l'URL de l'image, reprises dans la TEI.

Les images ne sont stockées qu'une fois, dans output/<id>/escriptorium/ ; le zip
importable se produit à la demande avec scripts/make_zip.py.

Reproduit la logique d'eScriptorium (kraken 7.2 + dfine-kraken 0.4.4) :
D-FINE fournit les régions, blla les lignes ; chaque ligne est rattachée à la
région qui la contient (fusion kraken).

Usage :
    .venv/bin/python scripts/ocr_pipeline.py data/pdf/XXX.pdf --id XXX [--dpi 300] [--pages 1-10]
    .venv/bin/python scripts/ocr_pipeline.py --iiif --id XXX [--pages 1-10]
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import time
import uuid
import warnings
from pathlib import Path
from statistics import mean
from xml.sax.saxutils import escape, quoteattr

warnings.filterwarnings("ignore")

import hors_ligne  # noqa: E402
hors_ligne.configure()  # modèles en cache : jamais de connexion à Hugging Face

import pymupdf  # noqa: E402
from fichiers import write_text, write_xml  # noqa: E402
from make_zip import build_mets, page_pairs  # noqa: E402
from PIL import Image  # noqa: E402
from kraken.configs import RecognitionInferenceConfig, SegmentationInferenceConfig  # noqa: E402
from kraken.tasks import RecognitionTaskModel, SegmentationTaskModel  # noqa: E402

from chemins import OUTPUT, MODELS
MODELS = MODELS
DFINE_MODEL = MODELS / "dfine_ladas.safetensors"
REC_MODEL = MODELS / "catmus_s_long.mlmodel"

log = logging.getLogger("ocr")


# --------------------------------------------------------------------------- images
def render_pdf(pdf: Path, out_dir: Path, doc_id: str, dpi: int, pages: list[int] | None) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open(pdf)
    numbers = pages or list(range(1, doc.page_count + 1))
    paths = []
    for n in numbers:
        p = out_dir / f"{doc_id}_page_{n:03d}.png"
        if not p.exists():
            doc[n - 1].get_pixmap(dpi=dpi).save(p)
        paths.append(p)
    return paths


def fetch_iiif(doc_id: str, out_dir: Path, pages: list[int] | None) -> list[Path]:
    """Pages IIIF : téléchargées si absentes (aucun accès réseau si elles sont déjà là).
    Les pages dont l'image a été supprimée à la main (pages blanches) ne sont pas renvoyées."""
    from fetch_manifests import download_pages
    return download_pages(doc_id, out_dir, pages)


def write_removed_pages(doc_id: str, out_dir: Path):
    """ALTO vide (aucune zone, aucune ligne) pour chaque page dont l'image a été supprimée à la main :
    la page reste dans la suite des ALTO, et la TEI garde son <pb> avec le lien IIIF."""
    from types import SimpleNamespace

    from fetch_manifests import pages_of, removed_pages
    canv = pages_of(doc_id)
    for name, e in removed_pages(out_dir).items():
        xml = out_dir / Path(name).with_suffix(".xml").name
        if not xml.exists():
            c = canv[e["n"] - 1]
            empty = SimpleNamespace(regions={}, lines=[])
            write_text(xml, build_alto(empty, [], name, (c["w"] or 0, c["h"] or 0), e["image"]))
            log.info("%s : image supprimée à la main -> ALTO vide", name)


# --------------------------------------------------------------------------- pages sans texte
ALTO_NS = "{http://www.loc.gov/standards/alto/ns-v4#}"


def is_noise_page(xml: Path) -> bool:
    """Page sans texte : aucune zone D-FINE ET plus de la moitié des lignes à ≤ 2 caractères.

    Repère les gardes en papier décoratif, les versos où transparaît le texte, les pages
    presque blanches. La double condition protège les vraies pages de texte que D-FINE
    aurait manquées (ex. dernière page « FIN » des Cruautez sanguinaires).
    """
    from lxml import etree
    tree = etree.parse(str(xml))
    if any(b.get("TAGREFS") for b in tree.iter(f"{ALTO_NS}TextBlock")):
        return False
    lines = [s.get("CONTENT") or "" for s in tree.iter(f"{ALTO_NS}String")]
    return bool(lines) and sum(len(c.replace(" ", "")) <= 2 for c in lines) > len(lines) / 2


def clear_noise_page(xml: Path) -> int:
    """Vide une page sans texte (lignes retirées, original gardé dans alto_raw/) ; renvoie le nb de lignes retirées."""
    if not is_noise_page(xml):
        return 0
    from lxml import etree
    raw = xml.parent.parent / "alto_raw"
    raw.mkdir(exist_ok=True)
    if not (raw / xml.name).exists():
        raw.joinpath(xml.name).write_bytes(xml.read_bytes())
    tree = etree.parse(str(xml))
    n = 0
    for block in list(tree.iter(f"{ALTO_NS}TextBlock")):
        n += len(block.findall(f"{ALTO_NS}TextLine"))
        block.getparent().remove(block)
    write_xml(tree, xml)
    return n


# --------------------------------------------------------------------------- OCR
class Pipeline:
    def __init__(self, device: str = "mps"):
        acc, dev = (device, [0]) if device in ("mps", "cuda") else ("cpu", 1)
        self.seg_cfg = SegmentationInferenceConfig(accelerator=acc, device=dev)
        self.rec_cfg = RecognitionInferenceConfig(accelerator=acc, device=dev, num_line_workers=0)
        self.dfine = SegmentationTaskModel.load_model(DFINE_MODEL)
        self.blla = SegmentationTaskModel.load_model()  # modèle blla par défaut de kraken
        self.rec = RecognitionTaskModel.load_model(REC_MODEL)

    def run(self, im: Image.Image):
        regions_seg = self.dfine.predict(im, self.seg_cfg)
        lines_seg = self.blla.predict(im, self.seg_cfg)
        # comme eScriptorium : on garde les régions de D-FINE et les lignes de blla
        regions_seg = dataclasses.replace(regions_seg, lines=[])
        lines_seg = dataclasses.replace(
            lines_seg, regions={}, lines=[dataclasses.replace(l, regions=[]) for l in lines_seg.lines]
        )
        seg = SegmentationTaskModel._merge_segmentations([regions_seg, lines_seg], self.seg_cfg)
        records = list(self.rec.predict(im=im, segmentation=seg, config=self.rec_cfg)) if seg.lines else []
        return seg, records


# --------------------------------------------------------------------------- ALTO
def _short() -> str:
    return uuid.uuid4().hex[:8]


def _bbox(points):
    xs = [int(p[0]) for p in points]
    ys = [int(p[1]) for p in points]
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


def _pts(points) -> str:
    return " ".join(f"{int(x)} {int(y)}" for x, y in points)


def build_alto(seg, records, image_name: str, size: tuple[int, int], source: str) -> str:
    """ALTO v4 dans le style des exports eScriptorium (une String par ligne, types en TAGREFS)."""
    regions = {r.id: (rtype, r) for rtype, regs in seg.regions.items() for r in regs}
    block_types = sorted({rtype for rtype, _ in regions.values()})
    line_types = sorted({(l.tags or {}).get("type", [{}])[0].get("type", "default") for l in seg.lines} or {"default"})
    bt_ids = {t: f"BT{i}" for i, t in enumerate(block_types, 1)}
    lt_ids = {t: f"LT{i}" for i, t in enumerate(line_types, 1)}

    # lignes regroupées par région, dans l'ordre de lecture de kraken
    by_region: dict[str | None, list] = {}
    order: list[str | None] = []
    for rec in records:
        rid = rec.regions[0] if rec.regions else None
        if rid not in by_region:
            by_region[rid] = []
            order.append(rid)
        by_region[rid].append(rec)
    # régions sans ligne (graphiques, numéros de page non segmentés...) à la fin
    order += [rid for rid in regions if rid not in by_region]

    out = []
    w, h = size
    out.append('<?xml version="1.0" encoding="UTF-8"?>\n'
               '<alto xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"\n'
               '      xmlns="http://www.loc.gov/standards/alto/ns-v4#"\n'
               '      xsi:schemaLocation="http://www.loc.gov/standards/alto/ns-v4# '
               'http://www.loc.gov/standards/alto/v4/alto-4-2.xsd">\n'
               '  <Description>\n    <MeasurementUnit>pixel</MeasurementUnit>\n'
               '    <sourceImageInformation>\n'
               f'      <fileName>{image_name}</fileName>\n'
               f'      <fileIdentifier>{escape(source)}</fileIdentifier>\n'
               '    </sourceImageInformation>\n  </Description>\n  <Tags>\n    ')
    out.append("".join(f'<OtherTag ID="{i}" LABEL="{t}" DESCRIPTION="block type {t}"/>' for t, i in bt_ids.items()))
    out.append("\n    ")
    out.append("".join(f'<OtherTag ID="{i}" LABEL="{t}" DESCRIPTION="line type {t}"/>' for t, i in lt_ids.items()))
    out.append('\n  </Tags>\n  <Layout>\n'
               f'    <Page WIDTH="{w}" HEIGHT="{h}" PHYSICAL_IMG_NR="1" ID="eSc_dummypage_">\n'
               f'      <PrintSpace HPOS="0" VPOS="0" WIDTH="{w}" HEIGHT="{h}">\n')

    for rid in order:
        recs = by_region.get(rid, [])
        if rid is None:
            out.append('        <TextBlock ID="eSc_dummyblock_">\n')
        else:
            rtype, reg = regions[rid]
            x, y, bw, bh = _bbox(reg.boundary)
            out.append(f'        <TextBlock HPOS="{x}" VPOS="{y}" WIDTH="{bw}" HEIGHT="{bh}" '
                       f'ID="eSc_textblock_{_short()}" TAGREFS="{bt_ids[rtype]}">\n'
                       f'          <Shape><Polygon POINTS="{_pts(reg.boundary)}"/></Shape>\n')
        for rec in recs:
            ltype = (rec.tags or {}).get("type", [{}])[0].get("type", "default")
            boundary = rec.boundary or rec.baseline
            x, y, lw, lh = _bbox(boundary)
            wc = f' WC="{mean(rec.confidences):.4f}"' if len(rec.confidences) else ""
            out.append(f'          <TextLine ID="eSc_line_{_short()}" TAGREFS="{lt_ids[ltype]}" '
                       f'BASELINE="{_pts(rec.baseline)}" HPOS="{x}" VPOS="{y}" WIDTH="{lw}" HEIGHT="{lh}">\n'
                       f'            <Shape><Polygon POINTS="{_pts(boundary)}"/></Shape>\n'
                       f'            <String CONTENT={quoteattr(rec.prediction)} HPOS="{x}" VPOS="{y}" '
                       f'WIDTH="{lw}" HEIGHT="{lh}"{wc}></String>\n'
                       '          </TextLine>\n')
        out.append('        </TextBlock>\n')
    out.append('      </PrintSpace>\n    </Page>\n  </Layout>\n</alto>\n')
    return "".join(out)


# --------------------------------------------------------------------------- main
def parse_pages(spec: str | None) -> list[int] | None:
    if not spec:
        return None
    pages = []
    for part in spec.split(","):
        a, _, b = part.partition("-")
        pages += list(range(int(a), int(b or a) + 1))
    return pages


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pdf", type=Path, nargs="?", help="PDF source (sinon --iiif)")
    ap.add_argument("--iiif", action="store_true", help="pages depuis data/manifests/<id>.json")
    ap.add_argument("--id", required=True, help="identifiant du document (nom des fichiers)")
    ap.add_argument("--dpi", type=int, default=300)
    ap.add_argument("--pages", help="ex. 1-10 ou 3,5,8 (défaut : toutes)")
    ap.add_argument("--device", default="mps", choices=["mps", "cuda", "cpu"])
    ap.add_argument("--out", type=Path, default=OUTPUT)
    ap.add_argument("--force", action="store_true", help="refaire les pages déjà traitées")
    ap.add_argument("--clean-only", action="store_true",
                    help="sans OCR : vider les pages sans texte des ALTO existants")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("kraken", "dfine", "lightning", "lightning.fabric"):
        logging.getLogger(noisy).setLevel(logging.ERROR)

    esc_dir = args.out / args.id / "escriptorium"
    if args.clean_only:
        for xml in sorted(esc_dir.glob(f"{args.id}_page_*.xml")):
            if removed := clear_noise_page(xml):
                log.info("%s : page sans texte -> %d lignes retirées", xml.name, removed)
        return
    esc_dir.mkdir(parents=True, exist_ok=True)
    if args.iiif:
        images = fetch_iiif(args.id, esc_dir, parse_pages(args.pages))
        iiif = json.loads((esc_dir.parent / "iiif.json").read_text(encoding="utf-8"))
        write_removed_pages(args.id, esc_dir)
    elif args.pdf:
        images = render_pdf(args.pdf, esc_dir, args.id, args.dpi, parse_pages(args.pages))
    else:
        ap.error("donner un PDF ou --iiif")
    log.info("%d pages à traiter", len(images))

    pipe = Pipeline(args.device)
    t0 = time.time()
    for i, img_path in enumerate(images, 1):
        if img_path.with_suffix(".xml").exists() and not args.force:
            continue  # page déjà traitée (reprise) ; --force pour refaire
        im = Image.open(img_path)
        seg, records = pipe.run(im)
        xml_name = img_path.with_suffix(".xml").name
        write_text(esc_dir / xml_name, build_alto(seg, records, img_path.name, im.size,
                                                  iiif[img_path.name]["image"] if args.iiif else f"pdf//{args.pdf.name}"))
        if removed := clear_noise_page(esc_dir / xml_name):
            log.info("    %s : page sans texte (garde, verso, blanc) -> %d lignes retirées", img_path.name, removed)
        # METS réécrit à chaque page, avec toutes les pages déjà présentes : le dossier reste
        # importable même si le traitement s'interrompt ou ne porte que sur quelques pages
        # tri numérique : page_1000 après page_999 (les livres de plus de 999 pages existent)
        write_text(esc_dir / "METS.xml", build_mets(page_pairs(esc_dir, args.id)))
        log.info("[%d/%d] %s : %d régions, %d lignes", i, len(images), img_path.name,
                 sum(len(v) for v in seg.regions.values()), len(records))
    log.info("Terminé en %.0f s -> %s (zip : scripts/make_zip.py --id %s)", time.time() - t0, esc_dir, args.id)


if __name__ == "__main__":
    main()
