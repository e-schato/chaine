"""Normalisation (orig -> reg) avec les modèles FreEMnorm (models/norm).

- segment_text() : recolle les lignes (césures ¬ / -) et découpe en segments sur . ; : ! ?
- Normalizer(name) : 'marian' (CTranslate2), 'm2m' (M2M100-418M) ou 'mt5' (mT5-small)

Les modèles ont été entraînés sur un texte source sans ſ (ſ -> s) mais avec les tildes :
on applique ce prétraitement avant normalisation.

Test : .venv/bin/python scripts/normalize.py --id histoireampleett00lach --pages 10-12
"""
from __future__ import annotations

import argparse
import re
import time
from pathlib import Path

import hors_ligne
hors_ligne.configure()  # modèles en cache : jamais de connexion à Hugging Face


from chemins import OUTPUT, MODELS
NORM = MODELS / "norm"
SEG_END = re.compile(r"(?<=[.;:!?])\s+")


def join_lines(lines: list[str]) -> str:
    text = ""
    for line in lines:
        line = line.strip()
        if text.endswith(("¬", "-")):
            text = text[:-1] + line
        else:
            text = f"{text} {line}" if text else line
    return text


def segment_text(text: str) -> list[str]:
    return [s for s in SEG_END.split(text) if s.strip()]


def prepare(seg: str) -> str:
    # entrée du modèle uniquement (l'OCR et <orig> gardent ſ et ’)
    return seg.replace("ſ", "s").replace("’", "'").replace("‘", "'")


def postprocess(reg: str) -> str:
    # M2M100 rend parfois l'apostrophe par un guillemet entre deux lettres (n"étaient, qu"à)
    reg = re.sub(r'(?<=\w)"(?=\w)', "'", reg)
    # forme moderne, sans h ni z : arquebusiers, arquebuse, arquebusade, arquebuserie (choix du 2026-12-11)
    return re.sub(r"\b([Hh]?)([Aa])rquebu[sz]{1,2}",
                  lambda m: ("A" if m.group(1) == "H" or m.group(2) == "A" else "a") + "rquebus", reg)


class Normalizer:
    def __init__(self, name: str, device: str = "mps"):
        self.name = name
        if name == "marian":
            import ctranslate2
            import sentencepiece as spm
            self.sp = spm.SentencePieceProcessor(
                model_file=str(NORM / "baseline_updated_FreEMnorm_202503/sp_models/model/spm_model_alltrain.model"))
            self.tr = ctranslate2.Translator(str(NORM / "marian_ct2"), device="cpu", compute_type="int8")
        else:
            import torch
            from transformers import AutoModelForSeq2SeqLM, AutoTokenizer
            path, base = {
                "m2m": ("m2m_updated_FreEMnorm_202503/m2m_6e-6", "facebook/m2m100_418M"),
                "mt5": ("mt5_updated_FreEMnorm_202503/mt5_2e-4", "google/mt5-small"),
            }[name]
            self.tok = AutoTokenizer.from_pretrained(base)
            if name == "m2m":
                self.tok.src_lang = "fr"
                self.tok.tgt_lang = "fr"
            self.device = device if torch.backends.mps.is_available() else "cpu"
            self.model = AutoModelForSeq2SeqLM.from_pretrained(NORM / path).to(self.device).eval()
            self.torch = torch

    def __call__(self, segs: list[str], batch: int = 16) -> list[str]:
        segs = [prepare(s) for s in segs]
        if self.name == "marian":
            toks = [self.sp.encode(s, out_type=str) for s in segs]
            res = self.tr.translate_batch(toks, beam_size=4, max_batch_size=batch)
            return [postprocess(self.sp.decode(r.hypotheses[0])) for r in res]
        out = []
        for i in range(0, len(segs), batch):
            enc = self.tok(segs[i:i + batch], return_tensors="pt", padding=True, truncation=True,
                           max_length=256).to(self.device)
            kw = {"forced_bos_token_id": self.tok.get_lang_id("fr")} if self.name == "m2m" else {}
            with self.torch.no_grad():
                gen = self.model.generate(**enc, num_beams=5, max_length=256, **kw)
            out += self.tok.batch_decode(gen, skip_special_tokens=True)
        return [postprocess(o) for o in out]


def segments_from_alto(doc_id: str, pages: list[int]) -> list[str]:
    from lxml import etree
    ns = {"a": "http://www.loc.gov/standards/alto/ns-v4#"}
    lines = []
    for n in pages:
        t = etree.parse(str(OUTPUT / doc_id / "escriptorium" / f"{doc_id}_page_{n:03d}.xml"))
        tags = {o.get("ID"): o.get("LABEL") for o in t.iterfind(".//a:OtherTag", ns)}
        for b in t.iterfind(".//a:TextBlock", ns):
            if tags.get(b.get("TAGREFS"), "").startswith("MainZone"):
                lines += [s.get("CONTENT") for s in b.iterfind(".//a:String", ns)]
    return segment_text(join_lines(lines))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", required=True)
    ap.add_argument("--pages", default="10-12")
    ap.add_argument("--models", default="marian,mt5,m2m")
    args = ap.parse_args()
    a, _, b = args.pages.partition("-")
    segs = segments_from_alto(args.id, list(range(int(a), int(b or a) + 1)))
    results = {}
    for name in args.models.split(","):
        norm = Normalizer(name)
        t = time.time()
        results[name] = norm(segs)
        print(f"{name}: {len(segs)} segments en {time.time() - t:.1f} s")
    for i, s in enumerate(segs):
        print(f"\n[{i}] ORIG  {s}")
        for name, r in results.items():
            print(f"    {name:6} {r[i]}")


if __name__ == "__main__":
    main()
