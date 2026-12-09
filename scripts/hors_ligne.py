"""Fonctionnement sans Internet.

Les modèles Hugging Face (réseau de base de D-FINE, tokenizers de M2M100 et mT5, Qwen3.5,
Qwen3-VL) sont gardés dans le cache local. Par défaut, les bibliothèques contactent pourtant
le Hub à chaque chargement et, sans réseau, font 5 tentatives avec pauses avant de se
rabattre sur le cache (~30 s perdues par modèle, et fragile si le réseau est capricieux).

configure() active le mode hors ligne de Hugging Face (HF_HUB_OFFLINE=1) dès que tous les
modèles sont déjà en cache, ou qu'il n'y a pas de réseau. À appeler en tête de script,
avant tout import de kraken, transformers ou mlx_vlm. HF_HUB_OFFLINE=0 dans
l'environnement force le comportement en ligne (première installation sur une autre machine).

Les images IIIF, elles, ne peuvent venir que du réseau : voir l'étape « images » de batch.py.
"""
from __future__ import annotations

import os
import socket
from pathlib import Path

HF_MODELS = (
    "timm/hgnetv2_b4.ssld_stage1_in22k_in1k",   # réseau de base de D-FINE
    "facebook/m2m100_418M",                     # tokenizer de M2M100 (FreEMnorm)
    "google/mt5-small",                         # tokenizer de mT5 (FreEMnorm)
    "mlx-community/Qwen3.5-9B-MLX-4bit",
    "mlx-community/Qwen3-VL-8B-Instruct-4bit",
)


def hub_cache() -> Path:
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"])
    return Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub"


def cached(repo: str) -> bool:
    snaps = hub_cache() / f"models--{repo.replace('/', '--')}" / "snapshots"
    return snaps.is_dir() and any(snaps.iterdir())


def online(host: str = "huggingface.co", timeout: float = 3) -> bool:
    try:
        socket.create_connection((host, 443), timeout=timeout).close()
        return True
    except OSError:
        return False


def configure() -> bool:
    """Active le mode hors ligne si possible ; renvoie True s'il est actif."""
    if os.environ.get("HF_HUB_OFFLINE") == "0":
        return False
    if all(cached(m) for m in HF_MODELS) or not online():
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    return os.environ.get("HF_HUB_OFFLINE") == "1"


if __name__ == "__main__":
    for m in HF_MODELS:
        print(f"{'en cache ' if cached(m) else 'ABSENT   '} {m}")
    print("réseau :", "oui" if online() else "non")
    print("mode hors ligne Hugging Face :", "actif" if configure() else "inactif")
