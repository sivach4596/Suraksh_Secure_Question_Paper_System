"""PostgreSQL persistence for uploaded question banks and AI classifications."""

import json
import hashlib
from datetime import datetime, timezone
from uuid import uuid4


def _default_dsn():
    from ..config import settings

    return settings.database_dsn


def _connect(dsn: str):
    from .database import connect_database

    return connect_database(dsn)


class DuplicateSourceBankError(ValueError):
    """A source hash already exists in this center or needs cross-center consent."""

    def __init__(self, scope: str, existing_bank_ids: list[str] | None = None):
        self.scope = scope
        self.existing_bank_ids = existing_bank_ids or []
        super().__init__("Duplicate question-bank source was rejected.")


class QuestionBankStore:
    def __init__(self, dsn: str | None = None, content_crypto=None):
        self.dsn = dsn or _default_dsn()
        self.content_crypto = content_crypto

    @staticmethod
    def question_record_id(bank_id: str, question_id: str) -> str:
        return f"question:{bank_id}:{question_id}"

    def _encrypt_content(self, record_id: str, content: dict):
        if self.content_crypto is None:
            raise RuntimeError("Question-content encryption provider is unavailable.")
        return self.content_crypto.encrypt_database_content(content, record_id)

    def _decode_question_row(self, row, bank_id: str):
        payload = {
            "text": row[4] or "",
            "formatted": row[5] or {},
            "unit": row[6],
            "marks": float(row[7]) if row[7] is not None else None,
            "source_reference": row[3] or {},
            "confidence": row[13],
            "confidence_scores": row[14] or {},
            "explanation": row[15],
            "evidence": row[16] or [],
            "verification_confidence": row[19],
            "validation_result": row[20] or {},
            "hold_reason": row[21],
            "classifier_model": row[22],
            "verifier_model": row[23],
        }
        if row[24] is not None or row[25] is not None:
            if row[24] is None or row[25] is None:
                raise RuntimeError("Question content encryption metadata is incomplete.")
            if self.content_crypto is None:
                raise RuntimeError("Question-content decryption provider is unavailable.")
            payload = self.content_crypto.decrypt_database_content(
                bytes(row[24]), self.question_record_id(bank_id, row[0]), row[25]
            )
        return {
            "id": f"Q{row[1]:03d}",
            "question_id": row[0],
            "source_number": row[2],
            "source_reference": payload.get("source_reference", {}),
            "text": payload.get("text", ""),
            "formatted": payload.get("formatted", {}),
            "unit": payload.get("unit"),
            "marks": float(payload["marks"]) if payload.get("marks") is not None else None,
            "topic": row[8],
            "topic_status": row[9],
            "topic_confidence": row[10],
            "classification_status": row[11],
            "bloom_level": row[12],
            "confidence": payload.get("confidence"),
            "confidence_scores": payload.get("confidence_scores", {}),
            "explanation": payload.get("explanation"),
            "evidence": payload.get("evidence", []),
            "verification_status": row[17],
            "verification_bloom_level": row[18],
            "verification_confidence": payload.get("verification_confidence"),
            "validation_result": payload.get("validation_result", {}),
            "approval_method": payload.get("approval_method") or (
                "MANUAL" if payload.get("validation_result", {}).get("decision") == "MANUAL_REVIEW_APPROVED"
                else "AUTOMATIC" if payload.get("validation_result", {}).get("decision") == "AUTO_APPROVED"
                else None
            ),
            "hold_reason": payload.get("hold_reason"),
            "classifier_model": payload.get("classifier_model"),
            "verifier_model": payload.get("verifier_model"),
            "reviewed_by": payload.get("reviewed_by"),
            "reviewed_at": payload.get("reviewed_at"),
            "classified_at": row[26].isoformat() if row[26] else None,
        }

    def create_bank(
        self,
        bank_id: str,
        owner_center_id: int | None,
        filename: str,
        source_path: str,
        source_sha256: str,
        questions: list[dict],
        source_security_metadata: dict | None = None,
        allow_cross_center_duplicate: bool = False,
    ):
        with _connect(self.dsn) as conn:
            # Serialize all uploads of the same content hash across workers.
            # The lock is transaction scoped and the duplicate check plus
            # inserts commit atomically, so simultaneous retries cannot both
            # create a bank for the same center.
            lock_digest = hashlib.sha256(source_sha256.encode("ascii")).digest()[:8]
            lock_left = int.from_bytes(lock_digest[:4], "big", signed=True)
            lock_right = int.from_bytes(lock_digest[4:], "big", signed=True)
            conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (lock_left, lock_right))
            matches = conn.execute(
                """SELECT bank_id, owner_center_id FROM question_banks
                   WHERE source_sha256=%s ORDER BY created_at, bank_id""",
                (source_sha256,),
            ).fetchall()
            same_center = [str(row[0]) for row in matches if row[1] == owner_center_id]
            if same_center:
                raise DuplicateSourceBankError("same_center", same_center)
            cross_center_exists = any(row[1] != owner_center_id for row in matches)
            if cross_center_exists and not allow_cross_center_duplicate:
                raise DuplicateSourceBankError("cross_center")

            conn.execute(
                """
                INSERT INTO question_banks
                    (bank_id, owner_center_id, filename, source_path, source_sha256, question_count,
                     source_security_metadata)
                VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
                """,
                (bank_id, owner_center_id, filename, source_path, source_sha256, len(questions),
                 json.dumps(source_security_metadata) if source_security_metadata is not None else None),
            )
            for ordinal, question in enumerate(questions, 1):
                content = {
                    "text": question["text"],
                    "formatted": question.get("formatted") or {},
                    "unit": question.get("unit"),
                    "marks": question.get("marks"),
                    "source_reference": question.get("source_reference") or {},
                    "confidence": question.get("confidence"),
                    "confidence_scores": question.get("confidence_scores") or {},
                    "explanation": question.get("explanation"),
                    "evidence": question.get("evidence") or [],
                    "verification_confidence": question.get("verification_confidence"),
                    "validation_result": question.get("validation_result") or {},
                    "hold_reason": question.get("hold_reason"),
                    "classifier_model": question.get("classifier_model"),
                    "verifier_model": question.get("verifier_model"),
                }
                record_id = self.question_record_id(bank_id, question["question_id"])
                ciphertext, metadata = self._encrypt_content(record_id, content)
                conn.execute(
                    """
                    INSERT INTO question_bank_questions
                        (question_id, bank_id, ordinal, source_number, source_reference,
                         question_text, formatted, unit, marks, confidence_scores, evidence,
                         validation_result, content_ciphertext, content_security_metadata,
                         topic, topic_status, topic_confidence)
                    VALUES (%s, %s, %s, %s, '{}'::jsonb, '', '{}'::jsonb, NULL, NULL,
                            '{}'::jsonb, '[]'::jsonb, '{}'::jsonb, %s, %s::jsonb, %s, %s, %s)
                    """,
                    (
                        question["question_id"],
                        bank_id,
                        ordinal,
                        question["source_number"],
                        ciphertext,
                        json.dumps(metadata),
                        question.get("topic"),
                        question.get("topic_status", "UNKNOWN"),
                        question.get("topic_confidence"),
                    ),
                )
            conn.commit()

    def inspect_source_hash(self, source_sha256: str, owner_center_id: int | None):
        """Return same-center references and only a boolean for other centers."""
        with _connect(self.dsn) as conn:
            rows = conn.execute(
                """SELECT bank_id, filename, status, created_at
                   FROM question_banks WHERE source_sha256=%s
                     AND owner_center_id IS NOT DISTINCT FROM %s
                   ORDER BY created_at, bank_id""",
                (source_sha256, owner_center_id),
            ).fetchall()
            cross_center = conn.execute(
                """SELECT EXISTS(SELECT 1 FROM question_banks
                   WHERE source_sha256=%s
                     AND owner_center_id IS DISTINCT FROM %s)""",
                (source_sha256, owner_center_id),
            ).fetchone()
        return {
            "same_center_banks": [
                {"bank_id": str(row[0]), "filename": row[1], "status": row[2],
                 "created_at": row[3].isoformat() if row[3] else None}
                for row in rows
            ],
            "cross_center_duplicate": bool(cross_center and cross_center[0]),
        }

    def find_banks_by_source_hash(self, source_sha256: str, owner_center_id: int | None):
        """Compatibility helper returning same-center bank IDs only."""
        return [item["bank_id"] for item in
                self.inspect_source_hash(source_sha256, owner_center_id)["same_center_banks"]]

    def refresh_bank_extraction(self, bank_id: str, questions: list[dict]):
        """Replace extracted content in-place, preserving every stored question ID.

        The operation is atomic for one bank and rejects any count/number mismatch
        before changing a row. AI-derived Bloom fields are reset to HOLD for an
        explicit reclassification pass.
        """
        with _connect(self.dsn) as conn:
            rows = conn.execute(
                """SELECT question_id, ordinal, source_number, question_text, formatted,
                          unit, marks, source_reference, confidence, confidence_scores,
                          explanation, evidence, verification_confidence, validation_result,
                          hold_reason, classifier_model, verifier_model,
                          content_ciphertext, content_security_metadata
                   FROM question_bank_questions WHERE bank_id=%s ORDER BY ordinal FOR UPDATE""",
                (bank_id,),
            ).fetchall()
            if len(rows) != len(questions):
                raise ValueError("Extracted question count differs from stored records; no records were changed.")
            for row, question in zip(rows, questions):
                if int(row[2]) != int(question["source_number"]):
                    raise ValueError("Question numbering differs from stored records; no records were changed.")
            if self.content_crypto is None:
                raise RuntimeError("Question-content encryption provider is unavailable.")

            for row, question in zip(rows, questions):
                question_id = row[0]
                if row[17] is not None or row[18] is not None:
                    if row[17] is None or row[18] is None:
                        raise RuntimeError("Question content encryption metadata is incomplete.")
                    content = self.content_crypto.decrypt_database_content(
                        bytes(row[17]), self.question_record_id(bank_id, question_id), row[18]
                    )
                else:
                    content = {
                        "text": row[3] or "", "formatted": row[4] or {}, "unit": row[5],
                        "marks": float(row[6]) if row[6] is not None else None,
                        "source_reference": row[7] or {}, "confidence": row[8],
                        "confidence_scores": row[9] or {}, "explanation": row[10],
                        "evidence": row[11] or [], "verification_confidence": row[12],
                        "validation_result": row[13] or {}, "hold_reason": row[14],
                        "classifier_model": row[15], "verifier_model": row[16],
                    }
                content.update({
                    "text": question["text"],
                    "formatted": question.get("formatted") or {},
                    "source_reference": question.get("source_reference") or {},
                    "confidence": None, "confidence_scores": {}, "explanation": None,
                    "evidence": [], "verification_confidence": None,
                    "validation_result": {},
                    "hold_reason": "Awaiting explicit Bloom classification and faculty review.",
                    "classifier_model": None, "verifier_model": None,
                })
                ciphertext, metadata = self._encrypt_content(
                    self.question_record_id(bank_id, question_id), content
                )
                conn.execute(
                    """UPDATE question_bank_questions SET source_reference='{}'::jsonb,
                         question_text='', formatted='{}'::jsonb, unit=NULL, marks=NULL,
                         confidence=NULL, confidence_scores='{}'::jsonb, explanation=NULL,
                         evidence='[]'::jsonb, verification_status=NULL,
                         verification_bloom_level=NULL, verification_confidence=NULL,
                         validation_result='{}'::jsonb, hold_reason=NULL,
                         classifier_model=NULL, verifier_model=NULL,
                         classification_status='HELD', bloom_level=NULL, classified_at=NULL,
                         topic=%s, topic_status=%s, topic_confidence=%s,
                         content_ciphertext=%s, content_security_metadata=%s::jsonb
                       WHERE bank_id=%s AND question_id=%s""",
                    (question.get("topic"), question.get("topic_status", "UNKNOWN"),
                     question.get("topic_confidence"), ciphertext, json.dumps(metadata),
                     bank_id, question_id),
                )
                question["question_id"] = question_id
            conn.execute(
                """UPDATE question_banks SET status='PROCESSING', question_count=%s,
                     approved_count=0, held_count=%s, updated_at=NOW() WHERE bank_id=%s""",
                (len(rows), len(rows), bank_id),
            )
            conn.commit()
        return questions

    def mark_classifying(self, bank_id: str, question_id: str):
        with _connect(self.dsn) as conn:
            conn.execute(
                """
                UPDATE question_bank_questions
                SET classification_status = 'CLASSIFYING'
                WHERE bank_id = %s AND question_id = %s
                """,
                (bank_id, question_id),
            )
            conn.commit()

    def save_classification(self, bank_id: str, question_id: str, result: dict):
        classification = result.get("classification") or {}
        verification = result.get("verification") or {}
        validation = result.get("validation") or {}

        with _connect(self.dsn) as conn:
            current = conn.execute(
                """SELECT source_reference, question_text, formatted, unit, marks, confidence,
                          confidence_scores, explanation, evidence, verification_confidence,
                          validation_result, hold_reason, classifier_model, verifier_model,
                          content_ciphertext, content_security_metadata
                   FROM question_bank_questions WHERE bank_id=%s AND question_id=%s FOR UPDATE""",
                (bank_id, question_id),
            ).fetchone()
            if current is None:
                raise LookupError("Question no longer exists in the question bank.")
            if current[14] is not None or current[15] is not None:
                if current[14] is None or current[15] is None or self.content_crypto is None:
                    raise RuntimeError("Question content encryption metadata is incomplete.")
                content = self.content_crypto.decrypt_database_content(
                    bytes(current[14]), self.question_record_id(bank_id, question_id), current[15]
                )
            else:
                content = {
                    "source_reference": current[0] or {}, "text": current[1], "formatted": current[2] or {},
                    "unit": current[3], "marks": float(current[4]) if current[4] is not None else None,
                    "confidence": current[5], "confidence_scores": current[6] or {},
                    "explanation": current[7], "evidence": current[8] or [],
                    "verification_confidence": current[9], "validation_result": current[10] or {},
                    "hold_reason": current[11], "classifier_model": current[12], "verifier_model": current[13],
                }
            content.update({
                "confidence": classification.get("confidence"),
                "confidence_scores": classification.get("scores") or {},
                "explanation": classification.get("explanation"),
                "evidence": classification.get("evidence") or [],
                "verification_confidence": verification.get("confidence"),
                "validation_result": validation,
                "approval_method": validation.get("approval_method") if result.get("status") == "APPROVED" else None,
                "hold_reason": result.get("hold_reason"),
                "classifier_model": result.get("classifier_model"),
                "verifier_model": result.get("verifier_model"),
            })
            ciphertext, content_metadata = self._encrypt_content(
                self.question_record_id(bank_id, question_id), content
            )
            conn.execute(
                """
                UPDATE question_bank_questions
                SET classification_status = %s,
                    bloom_level = %s,
                    confidence = NULL,
                    confidence_scores = '{}'::jsonb,
                    explanation = NULL,
                    evidence = '[]'::jsonb,
                    verification_status = %s,
                    verification_bloom_level = %s,
                    verification_confidence = NULL,
                    validation_result = '{}'::jsonb,
                    hold_reason = NULL,
                    classifier_model = NULL,
                    verifier_model = NULL,
                    content_ciphertext = %s,
                    content_security_metadata = %s::jsonb,
                    classified_at = NOW()
                WHERE bank_id = %s AND question_id = %s
                """,
                (
                    result["status"],
                    classification.get("bloom_level"),
                    verification.get("status"),
                    verification.get("bloom_level"),
                    ciphertext,
                    json.dumps(content_metadata),
                    bank_id,
                    question_id,
                ),
            )
            conn.execute(
                """
                UPDATE question_banks
                SET approved_count = (
                        SELECT COUNT(*) FROM question_bank_questions
                        WHERE bank_id = %s AND classification_status = 'APPROVED'
                    ),
                    held_count = (
                        SELECT COUNT(*) FROM question_bank_questions
                        WHERE bank_id = %s AND classification_status = 'HELD'
                    ),
                    updated_at = NOW()
                WHERE bank_id = %s
                """,
                (bank_id, bank_id, bank_id),
            )

            for attempt in result.get("attempts", []):
                response = attempt.get("result")
                attempt_record_id = uuid4().hex
                attempt_content = {
                    "result": response,
                    "validation_errors": attempt.get("validation_errors") or [],
                    "error": attempt.get("error"),
                }
                attempt_ciphertext, attempt_metadata = self._encrypt_content(
                    f"attempt:{attempt_record_id}", attempt_content
                )
                conn.execute(
                    """
                    INSERT INTO question_classification_attempts
                        (bank_id, question_id, attempt_type, attempt_number, model_name,
                         result, validation_errors, error, result_record_id, result_ciphertext,
                         result_security_metadata)
                    VALUES (%s, %s, %s, %s, %s, NULL, '[]'::jsonb, NULL, %s, %s, %s::jsonb)
                    """,
                    (
                        bank_id,
                        question_id,
                        attempt["type"],
                        attempt["number"],
                        attempt.get("model"),
                        attempt_record_id,
                        attempt_ciphertext,
                        json.dumps(attempt_metadata),
                    ),
                )
            conn.commit()

    def approve_manual_review(self, bank_id: str, question_id: str, *, bloom_level: str,
                              evidence: list[str], note: str, topic: str | None = None,
                              reviewer: str | None = None):
        """Persist an explicit faculty review; never auto-approve uncertain rows."""
        from .bloom_classification import BLOOM_LEVELS

        if bloom_level not in BLOOM_LEVELS:
            raise ValueError("A valid Revised Bloom level is required.")
        if not isinstance(note, str) or len(note.strip()) < 20:
            raise ValueError("Review rationale must contain at least 20 characters.")
        if not isinstance(evidence, list) or not evidence or len(evidence) > 3:
            raise ValueError("Provide one to three exact evidence phrases from the question.")
        if topic is not None:
            topic = " ".join(topic.split())
            if not 2 <= len(topic) <= 80:
                raise ValueError("Manually reviewed topic must contain 2 to 80 characters.")

        with _connect(self.dsn) as conn:
            row = conn.execute(
                """SELECT question_text, formatted, unit, marks, source_reference,
                          confidence, confidence_scores, explanation, evidence,
                          verification_confidence, validation_result, hold_reason,
                          classifier_model, verifier_model, content_ciphertext,
                          content_security_metadata, classification_status
                   FROM question_bank_questions WHERE bank_id=%s AND question_id=%s FOR UPDATE""",
                (bank_id, question_id),
            ).fetchone()
            if row is None:
                raise LookupError("Question not found in this question bank.")
            if row[16] not in {"HELD", "PENDING"}:
                raise ValueError("Only HOLD or pending questions can be manually reviewed.")
            if row[14] is not None or row[15] is not None:
                if row[14] is None or row[15] is None or self.content_crypto is None:
                    raise RuntimeError("Question content encryption metadata is incomplete.")
                content = self.content_crypto.decrypt_database_content(
                    bytes(row[14]), self.question_record_id(bank_id, question_id), row[15]
                )
            else:
                # Compatibility for explicitly authorized historical plaintext rows.
                content = {"text": row[0] or "", "formatted": row[1] or {}, "unit": row[2],
                           "marks": float(row[3]) if row[3] is not None else None,
                           "source_reference": row[4] or {}, "confidence": row[5],
                           "confidence_scores": row[6] or {}, "explanation": row[7],
                           "evidence": row[8] or [], "verification_confidence": row[9],
                           "validation_result": row[10] or {}, "hold_reason": row[11],
                           "classifier_model": row[12], "verifier_model": row[13]}
            question_text = content.get("text") or ""
            normalized_text = " ".join(question_text.casefold().split())
            normalized_evidence = []
            for phrase in evidence:
                if not isinstance(phrase, str) or not phrase.strip():
                    raise ValueError("Evidence phrases must be non-empty strings.")
                clean_phrase = " ".join(phrase.split())
                if " ".join(clean_phrase.casefold().split()) not in normalized_text:
                    raise ValueError("Review evidence must quote text present in the question.")
                normalized_evidence.append(clean_phrase)
            content.update({
                "confidence": None,
                "confidence_scores": {},
                "explanation": note.strip(),
                "evidence": normalized_evidence,
                "verification_confidence": None,
                "validation_result": {"decision": "MANUAL_REVIEW_APPROVED"},
                "approval_method": "MANUAL",
                "hold_reason": None,
                "classifier_model": "MANUAL_REVIEW",
                "verifier_model": "FACULTY_REVIEW",
                "reviewed_by": reviewer,
                "reviewed_at": datetime.now(timezone.utc).isoformat(),
            })
            ciphertext, metadata = self._encrypt_content(
                self.question_record_id(bank_id, question_id), content
            )
            updated = conn.execute(
                """UPDATE question_bank_questions
                   SET classification_status='APPROVED', bloom_level=%s,
                       verification_status='MANUAL_REVIEW_APPROVED', verification_bloom_level=%s,
                       confidence=NULL, confidence_scores='{}'::jsonb, explanation=NULL,
                       evidence='[]'::jsonb, verification_confidence=NULL,
                       validation_result='{}'::jsonb, hold_reason=NULL,
                       classifier_model=NULL, verifier_model=NULL,
                       topic=CASE WHEN %s::text IS NULL THEN topic ELSE %s END,
                       topic_status=CASE WHEN %s::text IS NULL THEN topic_status ELSE 'CLASSIFIED' END,
                       topic_confidence=CASE WHEN %s::text IS NULL THEN topic_confidence ELSE 1.0 END,
                       content_ciphertext=%s, content_security_metadata=%s::jsonb,
                       classified_at=NOW()
                   WHERE bank_id=%s AND question_id=%s AND classification_status IN ('HELD','PENDING')
                   RETURNING classification_status""",
                (bloom_level, bloom_level, topic, topic, topic, topic, ciphertext,
                 json.dumps(metadata), bank_id, question_id),
            ).fetchone()
            if updated is None:
                raise ValueError("Question status changed during review; reload the question bank.")
            conn.execute(
                """UPDATE question_banks SET
                     approved_count=(SELECT COUNT(*) FROM question_bank_questions WHERE bank_id=%s AND classification_status='APPROVED'),
                     held_count=(SELECT COUNT(*) FROM question_bank_questions WHERE bank_id=%s AND classification_status='HELD'),
                     updated_at=NOW() WHERE bank_id=%s""",
                (bank_id, bank_id, bank_id),
            )
            conn.commit()
        return {"question_id": question_id, "classification_status": "APPROVED",
                "bloom_level": bloom_level, "verification_status": "MANUAL_REVIEW_APPROVED",
                "topic": topic, "topic_status": "CLASSIFIED" if topic else None}

    def finish_bank(self, bank_id: str):
        with _connect(self.dsn) as conn:
            counts = conn.execute(
                """
                SELECT COUNT(*) FILTER (WHERE classification_status = 'APPROVED'),
                       COUNT(*) FILTER (WHERE classification_status = 'HELD'),
                       COUNT(*) FILTER (WHERE classification_status IN ('PENDING', 'CLASSIFYING'))
                FROM question_bank_questions
                WHERE bank_id = %s
                """,
                (bank_id,),
            ).fetchone()
            approved_count, held_count, unfinished_count = counts
            status = "COMPLETE" if unfinished_count == 0 else "FAILED"
            conn.execute(
                """
                UPDATE question_banks
                SET status = %s,
                    approved_count = %s,
                    held_count = %s,
                    updated_at = NOW()
                WHERE bank_id = %s
                """,
                (status, approved_count, held_count, bank_id),
            )
            conn.commit()
            return {
                "status": status,
                "approved_count": approved_count,
                "held_count": held_count,
                "unfinished_count": unfinished_count,
            }

    def get_bank(self, bank_id: str, authorizer=None):
        with _connect(self.dsn) as conn:
            row = conn.execute(
                """
                SELECT bank_id, owner_center_id, filename, source_path, source_sha256,
                       source_security_metadata,
                       status, question_count, approved_count, held_count, created_at
                FROM question_banks
                WHERE bank_id = %s
                """,
                (bank_id,),
            ).fetchone()
            if not row:
                return None

            if authorizer is not None:
                authorizer({"bank_id": row[0], "owner_center_id": row[1]})

            questions = conn.execute(
                """
                SELECT question_id, ordinal, source_number, source_reference,
                       question_text, formatted, unit, marks, topic, topic_status,
                       topic_confidence, classification_status,
                       bloom_level, confidence, confidence_scores, explanation, evidence,
                       verification_status, verification_bloom_level,
                       verification_confidence, validation_result, hold_reason,
                       classifier_model, verifier_model, content_ciphertext,
                       content_security_metadata, classified_at
                FROM question_bank_questions
                WHERE bank_id = %s
                ORDER BY ordinal
                """,
                (bank_id,),
            ).fetchall()
            attempt_rows = conn.execute(
                """SELECT question_id, attempt_type, attempt_number, model_name,
                          validation_errors, error, created_at, result_record_id,
                          result_ciphertext, result_security_metadata
                   FROM question_classification_attempts
                   WHERE bank_id=%s ORDER BY question_id, attempt_id""",
                (bank_id,),
            ).fetchall()

        attempts_by_question = {}
        for attempt in attempt_rows:
            if attempt[8] is not None or attempt[9] is not None:
                if attempt[8] is None or attempt[9] is None or self.content_crypto is None:
                    raise RuntimeError("Classification-attempt encryption metadata is incomplete.")
                attempt_content = self.content_crypto.decrypt_database_content(
                    bytes(attempt[8]), f"attempt:{attempt[7]}", attempt[9]
                )
            else:
                attempt_content = {"validation_errors": attempt[4] or [], "error": attempt[5]}
            attempts_by_question.setdefault(attempt[0], []).append({
                "type": attempt[1], "number": attempt[2], "model": attempt[3],
                "created_at": attempt[6].isoformat() if attempt[6] else None,
                "result": attempt_content.get("result"),
                "validation_errors": attempt_content.get("validation_errors", []),
                "error": attempt_content.get("error"),
            })

        decoded_questions = [self._decode_question_row(question, bank_id) for question in questions]
        for question in decoded_questions:
            question["classification_attempts"] = attempts_by_question.get(question["question_id"], [])

        return {
            "bank_id": row[0],
            "owner_center_id": row[1],
            "filename": row[2],
            "path": row[3],
            "source_sha256": row[4].strip(),
            "source_security_metadata": row[5],
            "status": row[6],
            "question_count": row[7],
            "approved_count": row[8],
            "held_count": row[9],
            "created_at": row[10],
            "questions": decoded_questions,
        }

    def get_bank_metadata(self, bank_id: str, authorizer=None):
        """Load only bank metadata for source retrieval; question data stays encrypted."""
        with _connect(self.dsn) as conn:
            row = conn.execute(
                """SELECT bank_id, owner_center_id, filename, source_path, source_sha256,
                          source_security_metadata, status, question_count, approved_count,
                          held_count, created_at
                   FROM question_banks WHERE bank_id=%s""",
                (bank_id,),
            ).fetchone()
            if not row:
                return None
            if authorizer is not None:
                authorizer({"bank_id": row[0], "owner_center_id": row[1]})
        return {
            "bank_id": row[0], "owner_center_id": row[1], "filename": row[2],
            "path": row[3], "source_sha256": row[4].strip(),
            "source_security_metadata": row[5], "status": row[6],
            "question_count": row[7], "approved_count": row[8],
            "held_count": row[9], "created_at": row[10],
        }

    def list_banks(self, authorizer=None):
        """Return question-bank metadata only; never fetch question content here."""
        from fastapi import HTTPException

        with _connect(self.dsn) as conn:
            rows = conn.execute(
                """SELECT bank_id, owner_center_id, filename, status, question_count,
                          approved_count, held_count, created_at
                   FROM question_banks ORDER BY created_at DESC, bank_id"""
            ).fetchall()
        banks = []
        for row in rows:
            if authorizer is not None:
                try:
                    authorizer({"bank_id": row[0], "owner_center_id": row[1]})
                except HTTPException as exc:
                    if exc.status_code == 403:
                        continue
                    raise
            banks.append({
                "bank_id": row[0], "owner_center_id": row[1], "filename": row[2],
                "status": row[3], "question_count": row[4],
                "approved_count": row[5], "held_count": row[6], "created_at": row[7],
            })
        return banks

    def set_source_encryption(self, bank_id: str, storage_reference: str, source_sha256: str,
                              source_security_metadata: dict):
        """Atomically update only an explicitly selected legacy source record."""
        with _connect(self.dsn) as conn:
            conn.execute(
                """UPDATE question_banks
                   SET source_path = %s, source_sha256 = %s, source_security_metadata = %s::jsonb,
                       updated_at = NOW()
                   WHERE bank_id = %s""",
                (storage_reference, source_sha256, json.dumps(source_security_metadata), bank_id),
            )
            if conn.execute("SELECT 1 FROM question_banks WHERE bank_id = %s", (bank_id,)).fetchone() is None:
                raise LookupError("Question bank no longer exists.")
            conn.commit()

