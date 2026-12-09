"""Zip importable dans eScriptorium, produit à la demande depuis output/<id>/escriptorium/.

Le zip n'est pas conservé dans le projet (il doublerait les images) : on le fabrique
au moment de l'import, puis on peut le supprimer. Le METS est refait d'après les pages présentes.

Usage : .venv/bin/python scripts/make_zip.py --id histoireampleett00lach [--dest ~/Downloads]
"""
from __future__ import annotations

import argparse
import re
import zipfile
from pathlib import Path


from chemins import OUTPUT


def page_pairs(esc: Path, doc_id: str) -> list[tuple[str, str]]:
    """(image, ALTO) de chaque page dans l'ordre numérique (page 1000 après page 999). Les pages
    dont l'image a été supprimée (pages blanches retirées à la main) sont laissées de côté :
    eScriptorium n'importe que des pages avec image."""
    pairs = []
    for xml in sorted(esc.glob(f"{doc_id}_page_*.xml"), key=lambda x: int(re.search(r"_page_(\d+)", x.name).group(1))):
        img = next((xml.with_suffix(e) for e in (".png", ".jpg") if xml.with_suffix(e).exists()), None)
        if img:
            pairs.append((img.name, xml.name))
    return pairs


def build_mets(pairs: list[tuple[str, str]]) -> str:
    imgs = "".join(f'\n        <file ID="image{i}">\n          <FLocat xlink:href="{im}"/>\n        </file>'
                   for i, (im, _) in enumerate(pairs, 1))
    exps = "".join(f'\n        <file ID="export{i}">\n          <FLocat xlink:href="{x}"/>\n        </file>'
                   for i, (_, x) in enumerate(pairs, 1))
    divs = "".join(f'\n      <div TYPE="page">\n        <fptr FILEID="image{i}"/>\n        <fptr FILEID="export{i}"/>\n      </div>'
                   for i in range(1, len(pairs) + 1))
    return ('<mets xmlns="http://www.loc.gov/METS/" xmlns:xlink="http://www.w3.org/1999/xlink">\n  <fileSec>\n'
            f'    <fileGrp USE="image">{imgs}\n    </fileGrp>\n'
            f'    <fileGrp USE="export">{exps}\n    </fileGrp>\n  </fileSec>\n'
            f'  <structMap TYPE="physical">\n    <div TYPE="document">{divs}\n    </div>\n  </structMap>\n</mets>\n')


def make_zip(doc_id: str, dest: Path) -> Path:
    esc = OUTPUT / doc_id / "escriptorium"
    pairs = page_pairs(esc, doc_id)
    dest.mkdir(parents=True, exist_ok=True)
    zpath = dest / f"{doc_id}_escriptorium.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        for img, xml in pairs:
            z.write(esc / img, img, compress_type=zipfile.ZIP_STORED)  # images déjà compressées
            z.write(esc / xml, xml, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("METS.xml", build_mets(pairs), compress_type=zipfile.ZIP_DEFLATED)
    return zpath


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--id", required=True)
    ap.add_argument("--dest", type=Path, default=Path.home() / "Downloads")
    args = ap.parse_args()
    print(make_zip(args.id, args.dest.expanduser()))


if __name__ == "__main__":
    main()
