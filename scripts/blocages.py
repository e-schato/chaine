"""Ce qui manque à un livre avant de pouvoir être publié (ou republié), dans l'ordre de la chaîne.

Seul endroit où cet ordre est écrit : publier.py refuse tant que la liste n'est pas vide, et le tableau de bord
l'affiche. 1. OCR tranché ; 2. mise en page relue ; 3. TEI à jour ; 4. demandes à Claude faites ;
5. normalisation entièrement relue (phrases changées depuis et propositions de Claude comprises)."""
from __future__ import annotations

import json

import batch
import claude_norm
import transcription

from chemins import OUTPUT


def _s(n: int, mot: str) -> str:
    return f"{n} {mot}{'s' if n > 1 else ''}"


def blocages(doc_id: str, frais: bool = True, demandes: dict | None = None) -> list[str]:
    """frais : recompte les cas à trancher (quelques secondes) ; sinon, dernier avancement enregistré."""
    st = batch.load_state(doc_id)
    fait, out = st.get("fait", {}), []
    if batch.HUMAN not in fait:
        out.append("l'OCR n'a pas encore été tranché (« Livre terminé » de la relecture de l'OCR)")
    if batch.PAGE_HUMAN not in fait:
        out.append("la mise en page n'est pas encore relue (« Mise en page terminée »)")
    if not (OUTPUT / doc_id / f"{doc_id}.tei.xml").exists() or "tei" not in fait:
        out.append("la TEI n'est pas faite")
    elif st.get(transcription.FLAG):
        out.append("la transcription ou la mise en page a été corrigée : TEI à refaire")
    if doc_id in (claude_norm.requests() if demandes is None else demandes):
        out.append("une demande à Claude est en attente")
    norm = OUTPUT / doc_id / "norm"
    if "qwen_norm" not in fait or not (norm / "qwen.jsonl").exists():
        out.append("la normalisation n'a pas encore été relue par Qwen")
        return out
    if frais:
        from decide_norm import _memory, write_etat
        write_etat(doc_id, _memory())
    try:
        e = json.loads((norm / "etat.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        e = {}
    claude = e.get("claude", 0)  # dans la même liste que les autres cas (decide_norm.liste_unique)
    reste = max(0, e.get("a_vous", 0) - e.get("par_vous", 0)) + claude
    if reste:
        out.append(f"{reste} cas à trancher dans la relecture de la normalisation"
                   + (f", dont {_s(claude, 'proposition')} de Claude" if claude else ""))
    if batch.NORM_HUMAN not in fait:
        out.append("la normalisation n'est pas notée terminée (« Livre terminé »)")
    return out
