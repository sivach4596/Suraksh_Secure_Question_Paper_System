"""Download the Jrine/blooms model and tokenizer into a persistent local directory.

Idempotent: skips downloading when all required runtime files already exist locally.
Usage:
    .venv/bin/python backend/scripts/download_bloom_model.py
    BLOOM_MODEL_DIR=/models/jrine-blooms python backend/scripts/download_bloom_model.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REQUIRED_FILES = (
    "config.json",
    "model.safetensors",
    "special_tokens_map.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.txt",
)

DEFAULT_MODEL_ID = "Jrine/blooms"
DEFAULT_MODEL_DIR = Path(__file__).resolve().parent.parent / "models" / "jrine-blooms"


def is_model_complete(model_dir: Path) -> bool:
    return all((model_dir / name).is_file() and (model_dir / name).stat().st_size > 0 for name in REQUIRED_FILES)


def download_model(model_id: str | None = None, target_dir: Path | None = None, force: bool = False) -> Path:
    model_id = (model_id or os.environ.get("BLOOM_MODEL_ID") or DEFAULT_MODEL_ID).strip()
    model_dir = Path(target_dir or os.environ.get("BLOOM_MODEL_DIR") or DEFAULT_MODEL_DIR).resolve()
    model_dir.mkdir(parents=True, exist_ok=True)

    if not force and is_model_complete(model_dir):
        total_mb = sum((model_dir / name).stat().st_size for name in REQUIRED_FILES) / (1024 * 1024)
        print(f"[bloom] Model already present at {model_dir} ({total_mb:.1f} MB). Skipping download.")
        return model_dir

    from huggingface_hub import snapshot_download

    print(f"[bloom] Downloading {model_id} -> {model_dir} ...")
    snapshot_download(
        repo_id=model_id,
        local_dir=str(model_dir),
        allow_patterns=list(REQUIRED_FILES),
    )

    missing = [name for name in REQUIRED_FILES if not (model_dir / name).is_file()]
    if missing:
        raise RuntimeError(f"Download incomplete; missing files: {', '.join(missing)}")

    total_mb = sum((model_dir / name).stat().st_size for name in REQUIRED_FILES) / (1024 * 1024)
    print(f"[bloom] Download complete: {model_dir} ({total_mb:.1f} MB)")
    return model_dir


if __name__ == "__main__":
    force_flag = "--force" in sys.argv[1:]
    try:
        download_model(force=force_flag)
    except Exception as exc:
        print(f"[bloom] ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
