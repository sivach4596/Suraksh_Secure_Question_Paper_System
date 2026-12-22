"""PostgreSQL persistence for uploaded question banks and extracted questions.

Historical AI classification columns/tables remain untouched in PostgreSQL for
safe audit compatibility, but the active application no longer writes or reads
AI classification, Bloom taxonomy, verifier, or queue records.
"""

import json


class QuestionBankInUseError(RuntimeError):
    """Raised when generated papers still refer to a bank."""


def _default_dsn():
    from ..config import settings

    return settings.database_dsn


def _connect(dsn: str):
    from .database import connect_database

    return connect_database(dsn)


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

    def _decode_question_row(self, row, bank_id: str, bank_filename: str | None = None):
        payload = {
            "text": row[4] or "",
            "formatted": row[5] or {},
            "unit": row[6],
            "marks": float(row[7]) if row[7] is not None else None,
            "source_reference": row[3] or {},
        }
        if row[9] is not None or row[10] is not None:
            if row[9] is None or row[10] is None:
                raise RuntimeError("Question content encryption metadata is incomplete.")
            if self.content_crypto is None:
                raise RuntimeError("Question-content decryption provider is unavailable.")
            payload = self.content_crypto.decrypt_database_content(
                bytes(row[9]), self.question_record_id(bank_id, row[0]), row[10]
            )
        item = {
            "id": f"Q{row[1]:03d}",
            "question_id": row[0],
            "bank_id": bank_id,
            "ordinal": row[1],
            "source_number": row[2],
            "source_reference": payload.get("source_reference", {}),
            "text": payload.get("text", ""),
            "formatted": payload.get("formatted", {}),
            "unit": payload.get("unit"),
            "marks": float(payload["marks"]) if payload.get("marks") is not None else None,
            "topic": row[8],
        }
        if bank_filename is not None:
            item["bank_filename"] = bank_filename
        return item

    def find_duplicate_by_sha256(self, source_sha256: str, owner_center_id: int | None):
        """Return only same-center duplicate bank metadata; never leak other centers."""
        with _connect(self.dsn) as conn:
            if owner_center_id is None:
                same_center = conn.execute(
                    """SELECT bank_id, owner_center_id, filename, status, question_count, created_at
                       FROM question_banks
                       WHERE source_sha256 = %s AND owner_center_id IS NULL
                       ORDER BY created_at DESC LIMIT 1""",
                    (source_sha256,),
                ).fetchone()
            else:
                same_center = conn.execute(
                    """SELECT bank_id, owner_center_id, filename, status, question_count, created_at
                       FROM question_banks
                       WHERE source_sha256 = %s AND owner_center_id = %s
                       ORDER BY created_at DESC LIMIT 1""",
                    (source_sha256, owner_center_id),
                ).fetchone()
            cross_center_exists = False
            if same_center is None:
                if owner_center_id is None:
                    cross_center_exists = bool(conn.execute(
                        "SELECT 1 FROM question_banks WHERE source_sha256 = %s AND owner_center_id IS NOT NULL LIMIT 1",
                        (source_sha256,),
                    ).fetchone())
                else:
                    cross_center_exists = bool(conn.execute(
                        "SELECT 1 FROM question_banks WHERE source_sha256 = %s AND owner_center_id IS DISTINCT FROM %s LIMIT 1",
                        (source_sha256, owner_center_id),
                    ).fetchone())
        if same_center:
            return {
                "same_center": {
                    "bank_id": same_center[0],
                    "owner_center_id": same_center[1],
                    "filename": same_center[2],
                    "status": "COMPLETE",
                    "question_count": same_center[4],
                    "created_at": same_center[5],
                },
                "cross_center_match": False,
            }
        return {"same_center": None, "cross_center_match": cross_center_exists}

    def create_bank(
        self,
        bank_id: str,
        owner_center_id: int | None,
        filename: str,
        source_path: str,
        source_sha256: str,
        questions: list[dict],
        source_security_metadata: dict | None = None,
    ):
        """Persist an uploaded bank and all encrypted extracted questions ready immediately."""
        with _connect(self.dsn) as conn:
            conn.execute(
                """
                INSERT INTO question_banks
                    (bank_id, owner_center_id, filename, source_path, source_sha256,
                     status, question_count, approved_count, held_count, source_security_metadata)
                VALUES (%s, %s, %s, %s, %s, 'COMPLETE', %s, %s, 0, %s::jsonb)
                """,
                (
                    bank_id,
                    owner_center_id,
                    filename,
                    source_path,
                    source_sha256,
                    len(questions),
                    len(questions),
                    json.dumps(source_security_metadata) if source_security_metadata is not None else None,
                ),
            )
            for ordinal, question in enumerate(questions, 1):
                content = {
                    "text": question["text"],
                    "formatted": question.get("formatted") or {},
                    "unit": question.get("unit"),
                    "marks": question.get("marks"),
                    "source_reference": question.get("source_reference") or {},
                }
                record_id = self.question_record_id(bank_id, question["question_id"])
                ciphertext, metadata = self._encrypt_content(record_id, content)
                conn.execute(
                    """
                    INSERT INTO question_bank_questions
                        (question_id, bank_id, ordinal, source_number, source_reference,
                         question_text, formatted, unit, marks, confidence_scores, evidence,
                         validation_result, content_ciphertext, content_security_metadata,
                         topic, topic_status, topic_confidence, classification_status)
                    VALUES (%s, %s, %s, %s, '{}'::jsonb, '', '{}'::jsonb, NULL, NULL,
                            '{}'::jsonb, '[]'::jsonb, '{}'::jsonb, %s, %s::jsonb, %s, %s, %s, 'APPROVED')
                    """,
                    (
                        question["question_id"],
                        bank_id,
                        ordinal,
                        question["source_number"],
                        ciphertext,
                        json.dumps(metadata),
                        question.get("topic"),
                        "HEADING" if question.get("topic") else "UNKNOWN",
                        1.0 if question.get("topic") else None,
                    ),
                )
            conn.commit()

    def get_bank(self, bank_id: str, authorizer=None):
        with _connect(self.dsn) as conn:
            row = conn.execute(
                """
                SELECT bank_id, owner_center_id, filename, source_path, source_sha256,
                       source_security_metadata, status, question_count, created_at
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
                       question_text, formatted, unit, marks, topic,
                       content_ciphertext, content_security_metadata
                FROM question_bank_questions
                WHERE bank_id = %s
                ORDER BY ordinal
                """,
                (bank_id,),
            ).fetchall()

        decoded_questions = [self._decode_question_row(q, bank_id, row[2]) for q in questions]
        return {
            "bank_id": row[0],
            "owner_center_id": row[1],
            "filename": row[2],
            "path": row[3],
            "source_sha256": row[4].strip(),
            "source_security_metadata": row[5],
            "status": "COMPLETE",
            "question_count": row[7],
            "created_at": row[8],
            "questions": decoded_questions,
        }

    def get_bank_metadata(self, bank_id: str, authorizer=None):
        """Load only bank metadata; question content stays encrypted."""
        with _connect(self.dsn) as conn:
            row = conn.execute(
                """SELECT bank_id, owner_center_id, filename, source_path, source_sha256,
                          source_security_metadata, status, question_count, created_at
                   FROM question_banks WHERE bank_id=%s""",
                (bank_id,),
            ).fetchone()
            if not row:
                return None
            if authorizer is not None:
                authorizer({"bank_id": row[0], "owner_center_id": row[1]})
        return {
            "bank_id": row[0],
            "owner_center_id": row[1],
            "filename": row[2],
            "path": row[3],
            "source_sha256": row[4].strip(),
            "source_security_metadata": row[5],
            "status": "COMPLETE",
            "question_count": row[7],
            "created_at": row[8],
        }

    def list_banks(self, authorizer=None):
        """Return question-bank metadata only; never decrypt question content here."""
        from fastapi import HTTPException

        with _connect(self.dsn) as conn:
            rows = conn.execute(
                """SELECT bank_id, owner_center_id, filename, status, question_count, created_at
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
                "bank_id": row[0],
                "owner_center_id": row[1],
                "filename": row[2],
                "status": "COMPLETE",
                "question_count": row[4],
                "created_at": row[5],
            })
        return banks

    def count_questions_for_banks(self, bank_ids: list[str]) -> int:
        if not bank_ids:
            return 0
        with _connect(self.dsn) as conn:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM question_bank_questions WHERE bank_id = ANY(%s)",
                    (bank_ids,),
                ).fetchone()[0]
            )

    def get_topics_for_banks(self, bank_ids: list[str]) -> list[str]:
        if not bank_ids:
            return []
        with _connect(self.dsn) as conn:
            rows = conn.execute(
                """SELECT DISTINCT topic FROM question_bank_questions
                   WHERE bank_id = ANY(%s) AND topic IS NOT NULL AND BTRIM(topic) <> ''
                   ORDER BY topic""",
                (bank_ids,),
            ).fetchall()
        return [r[0].strip() for r in rows if r[0] and r[0].strip()]

    def get_availability_for_banks(self, bank_ids: list[str], topics: list[str] | None = None) -> dict:
        """Fast SQL-only availability count and distinct topics (zero RSA decryption)."""
        if not bank_ids:
            return {"total_extracted": 0, "available_count": 0, "topics": []}
        normalized_topics = [t.strip().casefold() for t in (topics or []) if t and t.strip()]
        with _connect(self.dsn) as conn:
            total_extracted = conn.execute(
                "SELECT COUNT(*) FROM question_bank_questions WHERE bank_id = ANY(%s)",
                (bank_ids,),
            ).fetchone()[0]
            topic_rows = conn.execute(
                """SELECT DISTINCT topic FROM question_bank_questions
                   WHERE bank_id = ANY(%s) AND topic IS NOT NULL AND BTRIM(topic) <> ''
                   ORDER BY topic""",
                (bank_ids,),
            ).fetchall()
            if normalized_topics:
                available_count = conn.execute(
                    """SELECT COUNT(*) FROM question_bank_questions
                       WHERE bank_id = ANY(%s) AND LOWER(BTRIM(COALESCE(topic, ''))) = ANY(%s)""",
                    (bank_ids, normalized_topics),
                ).fetchone()[0]
            else:
                available_count = total_extracted
        return {
            "total_extracted": int(total_extracted),
            "available_count": int(available_count),
            "topics": [r[0].strip() for r in topic_rows if r[0] and r[0].strip()],
        }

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

    def delete_bank(self, bank_id: str, owner_center_id: int, *, read_source,
                    delete_source, restore_source):
        """Delete an owned bank and its cascaded children with source rollback safety."""
        with _connect(self.dsn) as conn:
            row = conn.execute(
                """SELECT owner_center_id, source_path FROM question_banks
                   WHERE bank_id=%s FOR UPDATE""",
                (bank_id,),
            ).fetchone()
            if row is None:
                return None
            if row[0] is None or str(row[0]) != str(owner_center_id):
                raise PermissionError("This question bank belongs to another center.")
            generated_count = conn.execute(
                "SELECT COUNT(*) FROM generated_papers WHERE bank_id=%s", (bank_id,)
            ).fetchone()[0]
            if generated_count:
                raise QuestionBankInUseError(
                    "This question bank has generated papers and cannot be deleted while those papers exist."
                )

            source_reference = row[1]
            source_payload = read_source(source_reference)
            try:
                delete_source(source_reference)
                deleted = conn.execute(
                    "DELETE FROM question_banks WHERE bank_id=%s AND owner_center_id=%s",
                    (bank_id, owner_center_id),
                )
                if deleted.rowcount != 1:
                    raise LookupError("Question bank no longer exists.")
                conn.commit()
            except Exception:
                conn.rollback()
                if source_payload is not None:
                    try:
                        restore_source(source_reference, source_payload)
                    except Exception as restore_error:
                        raise RuntimeError(
                            "Question-bank deletion failed and the encrypted source could not be restored."
                        ) from restore_error
                raise
        return {"bank_id": bank_id, "owner_center_id": owner_center_id}

    def delete_question(self, bank_id: str, question_id: str, owner_center_id: int | None, is_controller: bool = False):
        """Delete one authorized question and keep bank question_count synchronized."""
        with _connect(self.dsn) as conn:
            bank = conn.execute(
                "SELECT owner_center_id FROM question_banks WHERE bank_id = %s FOR UPDATE",
                (bank_id,),
            ).fetchone()
            if not bank:
                return None
            if not is_controller and (bank[0] is None or str(bank[0]) != str(owner_center_id)):
                raise PermissionError("This question bank belongs to another center.")
            deleted = conn.execute(
                "DELETE FROM question_bank_questions WHERE bank_id = %s AND question_id = %s",
                (bank_id, question_id),
            )
            if deleted.rowcount == 0:
                return False
            new_count = conn.execute(
                "SELECT COUNT(*) FROM question_bank_questions WHERE bank_id = %s",
                (bank_id,),
            ).fetchone()[0]
            conn.execute(
                "UPDATE question_banks SET question_count = %s, approved_count = %s, updated_at = NOW() WHERE bank_id = %s",
                (new_count, new_count, bank_id),
            )
            conn.commit()
        return True
