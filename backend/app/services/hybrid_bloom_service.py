"""Automatic local Bloom classification service (Jrine/blooms -> FINAL).

Every extracted question is automatically classified using the singleton local
Jrine/blooms BERT model and saved directly with status='FINAL'.
No pending review, teacher approval, or manual classification workflow is used.
OpenAI/GPT runtime calls remain disabled via settings.openai_bloom_enabled=False.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any
from uuid import uuid4

from ..config import settings
from .local_bloom_service import CANONICAL_LABELS, local_bloom_service
from .openai_bloom_service import VALID_BLOOM_LEVELS, openai_bloom_classifier
from .question_bank_store import _connect, _default_dsn

logger = logging.getLogger("suraksh.bloom_auto")

_schema_lock = threading.Lock()
_schema_ready = False


def ensure_hybrid_bloom_schema(dsn: str | None = None) -> None:
    """Create additive Bloom tables if missing without touching existing question data."""
    global _schema_ready
    if _schema_ready:
        return
    with _schema_lock:
        if _schema_ready:
            return
        with _connect(dsn or _default_dsn()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bloom_classification_batches (
                    batch_id TEXT PRIMARY KEY,
                    bank_id TEXT NOT NULL REFERENCES question_banks(bank_id) ON DELETE CASCADE,
                    owner_center_id INTEGER,
                    requested_by TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'QUEUED',
                    total_questions INTEGER NOT NULL DEFAULT 0,
                    processed_count INTEGER NOT NULL DEFAULT 0,
                    local_only_count INTEGER NOT NULL DEFAULT 0,
                    gpt_used_count INTEGER NOT NULL DEFAULT 0,
                    auto_eligible_count INTEGER NOT NULL DEFAULT 0,
                    teacher_review_count INTEGER NOT NULL DEFAULT 0,
                    failed_count INTEGER NOT NULL DEFAULT 0,
                    gpt_error_count INTEGER NOT NULL DEFAULT 0,
                    error_summary TEXT,
                    started_at TIMESTAMPTZ,
                    completed_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bloom_classifications (
                    bank_id TEXT NOT NULL REFERENCES question_banks(bank_id) ON DELETE CASCADE,
                    question_id TEXT NOT NULL,
                    owner_center_id INTEGER,
                    batch_id TEXT REFERENCES bloom_classification_batches(batch_id) ON DELETE SET NULL,
                    local_bloom_level TEXT,
                    local_confidence DOUBLE PRECISION,
                    local_calibrated_confidence DOUBLE PRECISION,
                    local_score_margin DOUBLE PRECISION,
                    local_scores JSONB,
                    local_model_id TEXT,
                    gpt_used BOOLEAN NOT NULL DEFAULT FALSE,
                    gpt_bloom_level TEXT,
                    gpt_explanation TEXT,
                    gpt_model TEXT,
                    gpt_status TEXT NOT NULL DEFAULT 'disabled',
                    gpt_error TEXT,
                    gpt_usage JSONB,
                    models_agree BOOLEAN,
                    predicted_bloom_level TEXT,
                    status TEXT NOT NULL DEFAULT 'FINAL',
                    review_reason TEXT,
                    reviewed_by TEXT,
                    reviewer_user_id INTEGER,
                    reviewed_at TIMESTAMPTZ,
                    review_note TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (bank_id, question_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bloom_classification_history (
                    history_id BIGSERIAL PRIMARY KEY,
                    batch_id TEXT,
                    bank_id TEXT NOT NULL,
                    question_id TEXT NOT NULL,
                    owner_center_id INTEGER,
                    event_type TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    actor_user_id INTEGER,
                    previous_level TEXT,
                    new_level TEXT,
                    model_name TEXT,
                    confidence DOUBLE PRECISION,
                    explanation TEXT,
                    details JSONB,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS bloom_cls_owner_status_idx ON bloom_classifications(owner_center_id, status)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS bloom_cls_bank_idx ON bloom_classifications(bank_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS bloom_hist_question_idx ON bloom_classification_history(bank_id, question_id, created_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS bloom_batch_owner_idx ON bloom_classification_batches(owner_center_id, created_at DESC)"
            )
            conn.commit()
        _schema_ready = True


class HybridBloomService:
    """Runs automatic local Jrine/blooms classification and saves results directly as FINAL."""

    def __init__(
        self,
        dsn: str | None = None,
        local_model=None,
        gpt_classifier=None,
    ) -> None:
        self.dsn = dsn or _default_dsn()
        self.local_model = local_model or local_bloom_service
        self.gpt_classifier = gpt_classifier or openai_bloom_classifier

    def create_batch(
        self,
        *,
        bank_id: str,
        owner_center_id: int | None,
        requested_by: str,
        total_questions: int,
    ) -> dict[str, Any]:
        ensure_hybrid_bloom_schema(self.dsn)
        batch_id = f"bb_{uuid4().hex[:16]}"
        with _connect(self.dsn) as conn:
            conn.execute(
                """
                INSERT INTO bloom_classification_batches
                    (batch_id, bank_id, owner_center_id, requested_by, status, total_questions, started_at)
                VALUES (%s, %s, %s, %s, 'RUNNING', %s, NOW())
                """,
                (batch_id, bank_id, owner_center_id, requested_by, total_questions),
            )
            conn.commit()
        return {
            "batch_id": batch_id,
            "bank_id": bank_id,
            "status": "RUNNING",
            "total_questions": total_questions,
        }

    def run_batch(
        self,
        *,
        batch_id: str,
        bank_id: str,
        owner_center_id: int | None,
        questions: list[dict[str, Any]],
        requested_by: str,
        batch_size: int | None = None,
        only_pending: bool = True,
        **_ignored,
    ) -> dict[str, Any]:
        """Classify questions with local Jrine/blooms and save every prediction directly as FINAL."""
        ensure_hybrid_bloom_schema(self.dsn)

        target_questions = questions
        if only_pending and questions:
            qids = [q["question_id"] for q in questions]
            with _connect(self.dsn) as conn:
                existing = conn.execute(
                    """SELECT question_id FROM bloom_classifications
                       WHERE bank_id = %s AND question_id = ANY(%s)
                         AND status = 'FINAL'""",
                    (bank_id, qids),
                ).fetchall()
            done_ids = {r[0] for r in existing}
            target_questions = [q for q in questions if q["question_id"] not in done_ids]

        if not target_questions:
            with _connect(self.dsn) as conn:
                conn.execute(
                    """UPDATE bloom_classification_batches
                       SET status = 'COMPLETED', total_questions = 0, processed_count = 0,
                           teacher_review_count = 0, completed_at = NOW(), updated_at = NOW()
                       WHERE batch_id = %s""",
                    (batch_id,),
                )
                conn.commit()
            return self.get_batch(batch_id) or {"batch_id": batch_id, "status": "COMPLETED"}

        eff_batch = max(1, min(64, int(batch_size or settings.bloom_batch_size)))
        with _connect(self.dsn) as conn:
            conn.execute(
                "UPDATE bloom_classification_batches SET total_questions = %s, updated_at = NOW() WHERE batch_id = %s",
                (len(target_questions), batch_id),
            )
            conn.commit()

        try:
            local_predictions = self.local_model.predict_batch(
                [q["text"] for q in target_questions],
                batch_size=eff_batch,
            )
        except Exception as exc:
            err_msg = f"Local Bloom model failed: {exc}"
            logger.exception("[bloom_auto] %s", err_msg)
            with _connect(self.dsn) as conn:
                for q in target_questions:
                    conn.execute(
                        """INSERT INTO bloom_classifications
                               (bank_id, question_id, owner_center_id, batch_id, status, review_reason, updated_at)
                           VALUES (%s, %s, %s, %s, 'FAILED', %s, NOW())
                           ON CONFLICT (bank_id, question_id) DO UPDATE
                           SET batch_id = EXCLUDED.batch_id, status = 'FAILED',
                               review_reason = EXCLUDED.review_reason, updated_at = NOW()""",
                        (bank_id, q["question_id"], owner_center_id, batch_id, err_msg),
                    )
                    conn.execute(
                        """INSERT INTO bloom_classification_history
                               (batch_id, bank_id, question_id, owner_center_id, event_type, actor, explanation)
                           VALUES (%s, %s, %s, %s, 'FAILED', %s, %s)""",
                        (batch_id, bank_id, q["question_id"], owner_center_id, requested_by, err_msg),
                    )
                conn.execute(
                    """UPDATE bloom_classification_batches
                       SET status = 'FAILED', failed_count = %s, error_summary = %s,
                           completed_at = NOW(), updated_at = NOW()
                       WHERE batch_id = %s""",
                    (len(target_questions), err_msg, batch_id),
                )
                conn.commit()
            return self.get_batch(batch_id) or {"batch_id": batch_id, "status": "FAILED", "error_summary": err_msg}

        processed = 0
        failed = 0
        with _connect(self.dsn) as conn:
            for q, pred in zip(target_questions, local_predictions):
                qid = q["question_id"]
                level = str(pred.get("bloom_level") or "").strip()
                conf = float(pred.get("confidence") or 0.0)
                scores = pred.get("scores") or {}
                if level not in VALID_BLOOM_LEVELS:
                    failed += 1
                    err = f"Invalid Bloom level from local model: {level!r}"
                    conn.execute(
                        """INSERT INTO bloom_classifications
                               (bank_id, question_id, owner_center_id, batch_id, status, review_reason, updated_at)
                           VALUES (%s, %s, %s, %s, 'FAILED', %s, NOW())
                           ON CONFLICT (bank_id, question_id) DO UPDATE
                           SET batch_id = EXCLUDED.batch_id, status = 'FAILED',
                               review_reason = EXCLUDED.review_reason, updated_at = NOW()""",
                        (bank_id, qid, owner_center_id, batch_id, err),
                    )
                    continue

                sorted_scores = sorted((float(v) for v in scores.values()), reverse=True)
                margin = round((sorted_scores[0] - sorted_scores[1]) if len(sorted_scores) > 1 else conf, 4)

                conn.execute(
                    """
                    INSERT INTO bloom_classifications (
                        bank_id, question_id, owner_center_id, batch_id,
                        local_bloom_level, local_confidence, local_calibrated_confidence,
                        local_score_margin, local_scores, local_model_id,
                        gpt_used, gpt_bloom_level, gpt_explanation, gpt_model,
                        gpt_status, gpt_error, gpt_usage, models_agree,
                        predicted_bloom_level, status, review_reason, updated_at
                    ) VALUES (
                        %s, %s, %s, %s,
                        %s, %s, %s,
                        %s, %s::jsonb, %s,
                        FALSE, NULL, NULL, NULL,
                        'disabled', NULL, NULL, NULL,
                        %s, 'FINAL', NULL, NOW()
                    )
                    ON CONFLICT (bank_id, question_id) DO UPDATE SET
                        batch_id = EXCLUDED.batch_id,
                        local_bloom_level = EXCLUDED.local_bloom_level,
                        local_confidence = EXCLUDED.local_confidence,
                        local_calibrated_confidence = EXCLUDED.local_calibrated_confidence,
                        local_score_margin = EXCLUDED.local_score_margin,
                        local_scores = EXCLUDED.local_scores,
                        local_model_id = EXCLUDED.local_model_id,
                        gpt_used = FALSE,
                        gpt_status = 'disabled',
                        gpt_error = NULL,
                        predicted_bloom_level = EXCLUDED.predicted_bloom_level,
                        status = 'FINAL',
                        review_reason = NULL,
                        updated_at = NOW()
                    """,
                    (
                        bank_id, qid, owner_center_id, batch_id,
                        level, conf, conf,
                        margin, json.dumps(scores), self.local_model.model_id,
                        level,
                    ),
                )
                conn.execute(
                    """INSERT INTO bloom_classification_history
                           (batch_id, bank_id, question_id, owner_center_id, event_type,
                            actor, new_level, model_name, confidence, explanation)
                       VALUES (%s, %s, %s, %s, 'AUTO_CLASSIFIED_FINAL', %s, %s, %s, %s, %s)""",
                    (
                        batch_id, bank_id, qid, owner_center_id, requested_by,
                        level, self.local_model.model_id, conf,
                        "Classified automatically by local Jrine/blooms model as FINAL.",
                    ),
                )
                processed += 1

            final_status = "COMPLETED" if failed == 0 else ("FAILED" if processed == 0 else "PARTIAL")
            conn.execute(
                """UPDATE bloom_classification_batches
                   SET status = %s,
                       processed_count = %s,
                       local_only_count = %s,
                       gpt_used_count = 0,
                       auto_eligible_count = %s,
                       teacher_review_count = 0,
                       failed_count = %s,
                       gpt_error_count = 0,
                       error_summary = NULL,
                       completed_at = NOW(),
                       updated_at = NOW()
                   WHERE batch_id = %s""",
                (final_status, processed, processed, processed, failed, batch_id),
            )
            conn.commit()

        return self.get_batch(batch_id) or {"batch_id": batch_id, "status": final_status}

    def migrate_all_to_final(self) -> int:
        """Promote every existing non-FINAL classification row with a local prediction directly to FINAL."""
        ensure_hybrid_bloom_schema(self.dsn)
        with _connect(self.dsn) as conn:
            cur = conn.execute(
                """UPDATE bloom_classifications
                   SET predicted_bloom_level = COALESCE(predicted_bloom_level, local_bloom_level),
                       status = 'FINAL',
                       review_reason = NULL,
                       gpt_used = FALSE,
                       gpt_status = 'disabled',
                       gpt_error = NULL,
                       updated_at = NOW()
                   WHERE status <> 'FINAL'
                     AND local_bloom_level IS NOT NULL"""
            )
            conn.execute(
                """UPDATE bloom_classification_batches
                   SET teacher_review_count = 0,
                       gpt_error_count = 0,
                       error_summary = NULL,
                       updated_at = NOW()
                   WHERE teacher_review_count > 0 OR gpt_error_count > 0"""
            )
            conn.commit()
            return int(cur.rowcount or 0)

    def get_batch(self, batch_id: str) -> dict[str, Any] | None:
        ensure_hybrid_bloom_schema(self.dsn)
        with _connect(self.dsn) as conn:
            row = conn.execute(
                """SELECT batch_id, bank_id, owner_center_id, requested_by, status,
                          total_questions, processed_count, local_only_count, gpt_used_count,
                          auto_eligible_count, teacher_review_count, failed_count, gpt_error_count,
                          error_summary, started_at, completed_at, created_at
                   FROM bloom_classification_batches WHERE batch_id = %s""",
                (batch_id,),
            ).fetchone()
        if not row:
            return None
        return {
            "batch_id": row[0],
            "bank_id": row[1],
            "owner_center_id": row[2],
            "requested_by": row[3],
            "status": row[4],
            "total_questions": row[5],
            "processed_count": row[6],
            "local_only_count": row[7],
            "gpt_used_count": row[8],
            "auto_eligible_count": row[9],
            "teacher_review_count": row[10],
            "failed_count": row[11],
            "gpt_error_count": row[12],
            "error_summary": row[13],
            "started_at": row[14].isoformat() if row[14] else None,
            "completed_at": row[15].isoformat() if row[15] else None,
            "created_at": row[16].isoformat() if row[16] else None,
        }

    def get_question_classifications_map(self, bank_ids: list[str]) -> dict[tuple[str, str], dict[str, Any]]:
        """Fast SQL-only lookup returning (bank_id, question_id) -> Bloom classification dict."""
        if not bank_ids:
            return {}
        ensure_hybrid_bloom_schema(self.dsn)
        with _connect(self.dsn) as conn:
            rows = conn.execute(
                """SELECT bank_id, question_id, predicted_bloom_level, local_bloom_level,
                          local_confidence, local_scores, status
                   FROM bloom_classifications
                   WHERE bank_id = ANY(%s)""",
                (bank_ids,),
            ).fetchall()
        out: dict[tuple[str, str], dict[str, Any]] = {}
        for r in rows:
            level = r[2] or r[3]
            out[(r[0], r[1])] = {
                "bloom_level": level,
                "bloom_confidence": float(r[4]) if r[4] is not None else None,
                "bloom_scores": r[5] or {},
                "classification_status": r[6] or "FINAL",
            }
        return out

    def get_bank_classification_summary(self, bank_id: str, total_questions: int | None = None) -> dict[str, Any]:
        """Return automatic classification progress and paper-generation readiness for one bank."""
        ensure_hybrid_bloom_schema(self.dsn)
        with _connect(self.dsn) as conn:
            batch_row = conn.execute(
                """SELECT batch_id, status, total_questions, processed_count, failed_count,
                          error_summary, started_at, completed_at
                   FROM bloom_classification_batches
                   WHERE bank_id = %s
                   ORDER BY created_at DESC LIMIT 1""",
                (bank_id,),
            ).fetchone()
            cls_row = conn.execute(
                """SELECT
                       COUNT(*),
                       COUNT(*) FILTER (WHERE status = 'FINAL'),
                       COUNT(*) FILTER (WHERE status = 'FAILED')
                   FROM bloom_classifications
                   WHERE bank_id = %s""",
                (bank_id,),
            ).fetchone()
            dist_rows = conn.execute(
                """SELECT COALESCE(predicted_bloom_level, local_bloom_level) AS lvl, COUNT(*)
                   FROM bloom_classifications
                   WHERE bank_id = %s AND COALESCE(predicted_bloom_level, local_bloom_level) IS NOT NULL
                   GROUP BY lvl""",
                (bank_id,),
            ).fetchall()
            if total_questions is None:
                bq = conn.execute(
                    "SELECT question_count FROM question_banks WHERE bank_id = %s",
                    (bank_id,),
                ).fetchone()
                total_questions = int(bq[0]) if bq and bq[0] is not None else 0

        classified_count = int(cls_row[0] or 0)
        final_count = int(cls_row[1] or 0)
        failed_count = int(cls_row[2] or 0)
        batch_status = batch_row[1] if batch_row else None
        in_progress = batch_status in {"QUEUED", "RUNNING"}

        if in_progress:
            status = "RUNNING"
            ready = False
        elif failed_count > 0:
            status = "FAILED"
            ready = False
        elif total_questions > 0 and final_count >= total_questions:
            status = "COMPLETED"
            ready = True
        elif final_count > 0 and final_count < total_questions:
            status = "PARTIAL"
            ready = False
        elif batch_status == "COMPLETED":
            status = "COMPLETED"
            ready = True
        else:
            status = "NOT_CLASSIFIED"
            ready = True

        bloom_distribution = {lvl: 0 for lvl in CANONICAL_LABELS}
        for lvl, cnt in dist_rows:
            if lvl in bloom_distribution:
                bloom_distribution[lvl] = int(cnt)

        return {
            "bank_id": bank_id,
            "status": status,
            "in_progress": in_progress,
            "completed": status == "COMPLETED",
            "ready_for_paper_generation": ready,
            "total_questions": int(total_questions),
            "classified_count": classified_count,
            "final_count": final_count,
            "pending_count": max(0, int(total_questions) - classified_count),
            "failed_count": failed_count,
            "bloom_distribution": bloom_distribution,
            "latest_batch": {
                "batch_id": batch_row[0],
                "status": batch_row[1],
                "total_questions": batch_row[2],
                "processed_count": batch_row[3],
                "failed_count": batch_row[4],
                "error_summary": batch_row[5],
                "started_at": batch_row[6].isoformat() if batch_row[6] else None,
                "completed_at": batch_row[7].isoformat() if batch_row[7] else None,
            } if batch_row else None,
        }

    def get_bank_summaries_map(self, bank_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Bulk-fetch classification summaries for the Question Banks table (2 SQL queries total)."""
        if not bank_ids:
            return {}
        ensure_hybrid_bloom_schema(self.dsn)
        with _connect(self.dsn) as conn:
            batch_rows = conn.execute(
                """SELECT DISTINCT ON (bank_id) bank_id, status, total_questions
                   FROM bloom_classification_batches
                   WHERE bank_id = ANY(%s)
                   ORDER BY bank_id, created_at DESC""",
                (bank_ids,),
            ).fetchall()
            cls_rows = conn.execute(
                """SELECT bank_id,
                          COUNT(*),
                          COUNT(*) FILTER (WHERE status = 'FINAL'),
                          COUNT(*) FILTER (WHERE status = 'FAILED')
                   FROM bloom_classifications
                   WHERE bank_id = ANY(%s)
                   GROUP BY bank_id""",
                (bank_ids,),
            ).fetchall()
        batches = {r[0]: r for r in batch_rows}
        counts = {r[0]: r for r in cls_rows}
        out: dict[str, dict[str, Any]] = {}
        for bid in bank_ids:
            b = batches.get(bid)
            c = counts.get(bid)
            classified = int(c[1]) if c else 0
            final_c = int(c[2]) if c else 0
            failed = int(c[3]) if c else 0
            b_status = b[1] if b else None
            in_prog = b_status in {"QUEUED", "RUNNING"}
            if in_prog:
                st, ready = "RUNNING", False
            elif failed > 0:
                st, ready = "FAILED", False
            elif final_c > 0:
                st, ready = "COMPLETED", True
            elif b_status == "COMPLETED":
                st, ready = "COMPLETED", True
            else:
                st, ready = "NOT_CLASSIFIED", True
            out[bid] = {
                "classification_status": st,
                "classification_in_progress": in_prog,
                "classified_count": classified,
                "final_count": final_c,
                "failed_count": failed,
                "ready_for_paper_generation": ready,
            }
        return out


hybrid_bloom_service = HybridBloomService()
