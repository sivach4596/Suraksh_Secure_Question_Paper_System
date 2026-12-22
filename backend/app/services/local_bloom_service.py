"""Singleton local inference service for the Jrine/blooms BERT classifier.

Loads the model and tokenizer from disk ONCE and reuses them across all requests.
Runs strictly offline (`local_files_only=True`) once downloaded into `model_dir`.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any

from ..config import settings

logger = logging.getLogger("suraksh.bloom_local")

REQUIRED_MODEL_FILES = (
    "config.json",
    "model.safetensors",
    "special_tokens_map.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.txt",
)

CANONICAL_LABELS = ("Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create")


class LocalBloomModelService:
    """Thread-safe singleton wrapper around the local Jrine/blooms model."""

    def __init__(
        self,
        model_id: str | None = None,
        model_dir: str | Path | None = None,
        device: str | None = None,
        max_length: int | None = None,
        default_batch_size: int | None = None,
    ) -> None:
        self.model_id = (model_id or settings.bloom_model_id).strip()
        self.model_dir = Path(model_dir or settings.bloom_model_dir).resolve()
        self.requested_device = (device or settings.bloom_device or "auto").strip().lower()
        self.max_length = int(max_length or settings.bloom_max_length)
        self.default_batch_size = max(1, int(default_batch_size or settings.bloom_batch_size))

        self._lock = threading.Lock()
        self._inference_lock = threading.Lock()
        self._tokenizer: Any = None
        self._model: Any = None
        self._torch: Any = None
        self._device: str | None = None
        self._id2label: dict[int, str] = {}

        self._status: str = "uninitialized"  # uninitialized | loading | ready | not_downloaded | error
        self._error: str | None = None
        self._load_time_ms: float | None = None
        self._loaded_at: float | None = None
        self._load_count: int = 0
        self._inference_requests: int = 0
        self._questions_classified: int = 0

    def _missing_files(self) -> list[str]:
        if not self.model_dir.exists():
            return list(REQUIRED_MODEL_FILES)
        return [
            name for name in REQUIRED_MODEL_FILES
            if not (self.model_dir / name).is_file() or (self.model_dir / name).stat().st_size == 0
        ]

    def _resolve_device(self, torch_mod: Any) -> str:
        req = self.requested_device
        if req == "cuda" and torch_mod.cuda.is_available():
            return "cuda"
        if req == "mps" and getattr(torch_mod.backends, "mps", None) and torch_mod.backends.mps.is_available():
            return "mps"
        if req == "cpu":
            return "cpu"
        if torch_mod.cuda.is_available():
            return "cuda"
        if getattr(torch_mod.backends, "mps", None) and torch_mod.backends.mps.is_available():
            return "mps"
        return "cpu"

    def load(self) -> bool:
        """Load tokenizer and model once from the local directory. Safe to call repeatedly."""
        if self._status == "ready" and self._model is not None and self._tokenizer is not None:
            return True

        with self._lock:
            if self._status == "ready" and self._model is not None and self._tokenizer is not None:
                return True

            missing = self._missing_files()
            if missing:
                self._status = "not_downloaded"
                self._error = (
                    f"Model files not found in {self.model_dir}. "
                    f"Missing: {', '.join(missing)}. Run backend/scripts/download_bloom_model.py."
                )
                logger.warning("[bloom] %s", self._error)
                return False

            self._status = "loading"
            self._error = None
            t0 = time.perf_counter()
            try:
                import torch
                # Work around torch 2.16 + transformers 4.57.6 lazy-import order issue
                # where NP_SUPPORTED_MODULES can be absent during nested dynamo imports.
                try:
                    import torch._dynamo.utils  # noqa: F401
                except ImportError:
                    pass
                from transformers import AutoModelForSequenceClassification, AutoTokenizer

                device = self._resolve_device(torch)
                tokenizer = AutoTokenizer.from_pretrained(
                    str(self.model_dir),
                    local_files_only=True,
                )
                model = AutoModelForSequenceClassification.from_pretrained(
                    str(self.model_dir),
                    local_files_only=True,
                )
                model.eval()
                model.to(device)

                raw_map = getattr(model.config, "id2label", None) or {}
                id2label = {int(k): str(v) for k, v in raw_map.items()}
                if not id2label:
                    id2label = {idx: label for idx, label in enumerate(CANONICAL_LABELS)}

                self._torch = torch
                self._tokenizer = tokenizer
                self._model = model
                self._device = device
                self._id2label = id2label
                self._load_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                self._loaded_at = time.time()
                self._load_count += 1
                self._status = "ready"
                logger.info(
                    "[bloom] Loaded %s from %s on device=%s in %.1fms (load_count=%d)",
                    self.model_id,
                    self.model_dir,
                    device,
                    self._load_time_ms,
                    self._load_count,
                )
                return True
            except Exception as exc:
                self._status = "error"
                self._error = f"{type(exc).__name__}: {exc}"
                logger.exception("[bloom] Failed to load model from %s", self.model_dir)
                return False

    @property
    def is_ready(self) -> bool:
        return self._status == "ready" and self._model is not None and self._tokenizer is not None

    def ensure_loaded(self) -> None:
        if not self.is_ready:
            ok = self.load()
            if not ok:
                raise RuntimeError(self._error or "Local Bloom model is not ready.")

    def predict_batch(self, questions: list[str], batch_size: int | None = None) -> list[dict[str, Any]]:
        """Run batched sequence-classification inference over English question strings."""
        if not isinstance(questions, list) or len(questions) == 0:
            raise ValueError("Provide a non-empty list of questions.")
        cleaned = [str(q or "").strip() for q in questions]
        if any(not q for q in cleaned):
            raise ValueError("Questions must not be empty or whitespace-only.")

        self.ensure_loaded()
        eff_batch = max(1, min(64, int(batch_size or self.default_batch_size)))
        torch = self._torch
        tokenizer = self._tokenizer
        model = self._model
        device = self._device
        id2label = self._id2label

        results: list[dict[str, Any]] = []
        with self._inference_lock, torch.inference_mode():
            for start in range(0, len(cleaned), eff_batch):
                chunk = cleaned[start:start + eff_batch]
                encoded = tokenizer(
                    chunk,
                    padding=True,
                    truncation=True,
                    max_length=self.max_length,
                    return_tensors="pt",
                )
                encoded = {k: v.to(device) for k, v in encoded.items()}
                outputs = model(**encoded)
                probs = torch.softmax(outputs.logits, dim=-1).detach().cpu().tolist()

                for question_text, row_probs in zip(chunk, probs):
                    best_idx = max(range(len(row_probs)), key=lambda i: row_probs[i])
                    scores = {
                        id2label.get(i, str(i)): round(float(p), 6)
                        for i, p in enumerate(row_probs)
                    }
                    results.append({
                        "question": question_text,
                        "bloom_level": id2label.get(best_idx, str(best_idx)),
                        "confidence": round(float(row_probs[best_idx]), 6),
                        "scores": scores,
                    })

        self._inference_requests += 1
        self._questions_classified += len(results)
        return results

    def predict_one(self, question: str) -> dict[str, Any]:
        return self.predict_batch([question], batch_size=1)[0]

    def health(self) -> dict[str, Any]:
        missing = self._missing_files()
        size_mb = None
        if not missing:
            size_mb = round(
                sum((self.model_dir / name).stat().st_size for name in REQUIRED_MODEL_FILES) / (1024 * 1024),
                2,
            )
        return {
            "model_id": self.model_id,
            "model_dir": str(self.model_dir),
            "status": self._status,
            "ready": self.is_ready,
            "files_present": len(missing) == 0,
            "missing_files": missing,
            "model_size_mb": size_mb,
            "device": self._device,
            "max_length": self.max_length,
            "default_batch_size": self.default_batch_size,
            "labels": [self._id2label[k] for k in sorted(self._id2label)] if self._id2label else list(CANONICAL_LABELS),
            "load_count": self._load_count,
            "load_time_ms": self._load_time_ms,
            "inference_requests": self._inference_requests,
            "questions_classified": self._questions_classified,
            "error": self._error,
            "offline_only": True,
        }


# Process-wide singleton instance reused across every FastAPI request.
local_bloom_service = LocalBloomModelService()
