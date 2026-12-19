"""Explicit, resumable migration of legacy plaintext question-bank DB content.

Default mode is read-only. Apply mode encrypts one record at a time, verifies
each envelope, then replaces old plaintext columns with empty placeholders in
the same transaction. Already migrated rows are skipped safely.
"""
import argparse
import json
from pathlib import Path
from uuid import uuid4

from .config import settings
from .services.database import connect_database, validate_database_target
from .services.security import SecurityManager, create_envelope_crypto_provider


QUESTION_COLUMNS = """source_reference, question_text, formatted, unit, marks, confidence,
    confidence_scores, explanation, evidence, verification_confidence, validation_result,
    hold_reason, classifier_model, verifier_model"""


def validated_target():
    if settings.app_env != "development":
        raise RuntimeError("Question-content migration is development-only.")
    dsn = validate_database_target(settings.database_dsn, settings.app_env)
    from urllib.parse import urlsplit
    parsed = urlsplit(dsn)
    database_name = parsed.path.lstrip("/")
    if (parsed.hostname, parsed.port, database_name) != ("127.0.0.1", 54329, "suraksh_dev"):
        raise RuntimeError("Refusing question-content migration outside 127.0.0.1:54329/suraksh_dev.")
    with connect_database(dsn) as conn:
        actual = conn.execute("SELECT current_database()").fetchone()[0]
    if actual != database_name:
        raise RuntimeError("Refusing question-content migration: connected database identity mismatch.")
    return dsn


def _question_payload(row):
    return {
        "source_reference": row[0] or {}, "text": row[1] or "", "formatted": row[2] or {},
        "unit": row[3], "marks": float(row[4]) if row[4] is not None else None,
        "confidence": row[5], "confidence_scores": row[6] or {}, "explanation": row[7],
        "evidence": row[8] or [], "verification_confidence": row[9],
        "validation_result": row[10] or {}, "hold_reason": row[11],
        "classifier_model": row[12], "verifier_model": row[13],
    }


def inspect(bank_ids=None):
    dsn = validated_target()
    with connect_database(dsn) as conn:
        question_filter = " WHERE bank_id = ANY(%s)" if bank_ids is not None else ""
        attempt_filter = " WHERE bank_id = ANY(%s)" if bank_ids is not None else ""
        params = (list(bank_ids),) if bank_ids is not None else ()
        questions = conn.execute(
            "SELECT COUNT(*), COUNT(*) FILTER (WHERE content_ciphertext IS NOT NULL AND content_security_metadata IS NOT NULL), "
            "COUNT(*) FILTER (WHERE (content_ciphertext IS NULL) <> (content_security_metadata IS NULL)) "
            "FROM question_bank_questions" + question_filter, params
        ).fetchone()
        attempts = conn.execute(
            "SELECT COUNT(*), COUNT(*) FILTER (WHERE result_ciphertext IS NOT NULL AND result_security_metadata IS NOT NULL AND result_record_id IS NOT NULL), "
            "COUNT(*) FILTER (WHERE (result_ciphertext IS NULL) <> (result_security_metadata IS NULL) "
            "OR (result_ciphertext IS NULL) <> (result_record_id IS NULL)) "
            "FROM question_classification_attempts" + attempt_filter, params
        ).fetchone()
    return {
        "question_total": questions[0], "question_encrypted": questions[1], "question_inconsistent": questions[2],
        "attempt_total": attempts[0], "attempt_encrypted": attempts[1], "attempt_inconsistent": attempts[2],
        "question_legacy": questions[0] - questions[1], "attempt_legacy": attempts[0] - attempts[1],
    }


def migrate(security, bank_ids=None):
    dsn = validated_target()
    question_filter = " WHERE bank_id = ANY(%s)" if bank_ids is not None else ""
    params = (list(bank_ids),) if bank_ids is not None else ()
    with connect_database(dsn) as conn:
        question_ids = conn.execute(
            "SELECT question_id, bank_id FROM question_bank_questions" + question_filter + " ORDER BY bank_id, ordinal", params
        ).fetchall()
    question_count = 0
    for question_id, bank_id in question_ids:
        with connect_database(dsn) as conn:
            row = conn.execute(
                f"SELECT {QUESTION_COLUMNS}, content_ciphertext, content_security_metadata "
                "FROM question_bank_questions WHERE question_id=%s AND bank_id=%s FOR UPDATE",
                (question_id, bank_id),
            ).fetchone()
            if row is None:
                continue
            ciphertext, metadata = row[-2], row[-1]
            if ciphertext is not None and metadata is not None:
                continue
            if ciphertext is not None or metadata is not None:
                raise RuntimeError(f"Question record {question_id} has inconsistent encryption metadata.")
            payload = _question_payload(row[:14])
            record_id = f"question:{bank_id}:{question_id}"
            encrypted, envelope = security.encrypt_database_content(payload, record_id)
            if security.decrypt_database_content(encrypted, record_id, envelope) != payload:
                raise RuntimeError(f"Question record {question_id} failed encryption verification.")
            result = conn.execute(
                """UPDATE question_bank_questions
                   SET content_ciphertext=%s, content_security_metadata=%s::jsonb,
                       source_reference='{}'::jsonb, question_text='', formatted='{}'::jsonb,
                       unit=NULL, marks=NULL, confidence=NULL, confidence_scores='{}'::jsonb,
                       explanation=NULL, evidence='[]'::jsonb, verification_confidence=NULL,
                       validation_result='{}'::jsonb, hold_reason=NULL, classifier_model=NULL,
                       verifier_model=NULL
                   WHERE question_id=%s AND bank_id=%s AND content_ciphertext IS NULL
                     AND content_security_metadata IS NULL""",
                (encrypted, json.dumps(envelope), question_id, bank_id),
            )
            if result.rowcount == 1:
                question_count += 1

    with connect_database(dsn) as conn:
        attempt_ids = conn.execute(
            "SELECT attempt_id FROM question_classification_attempts" + question_filter + " ORDER BY attempt_id", params
        ).fetchall()
    attempt_count = 0
    for (attempt_id,) in attempt_ids:
        with connect_database(dsn) as conn:
            row = conn.execute(
                """SELECT result, validation_errors, error, result_record_id,
                          result_ciphertext, result_security_metadata
                   FROM question_classification_attempts WHERE attempt_id=%s FOR UPDATE""",
                (attempt_id,),
            ).fetchone()
            if row is None:
                continue
            raw_result, errors, error, record_id, ciphertext, metadata = row
            if ciphertext is not None and metadata is not None and record_id:
                continue
            if ciphertext is not None or metadata is not None or record_id:
                raise RuntimeError(f"Classification attempt {attempt_id} has inconsistent encryption metadata.")
            record_id = uuid4().hex
            payload = {"result": raw_result, "validation_errors": errors or [], "error": error}
            encrypted, envelope = security.encrypt_database_content(payload, f"attempt:{record_id}")
            if security.decrypt_database_content(encrypted, f"attempt:{record_id}", envelope) != payload:
                raise RuntimeError(f"Classification attempt {attempt_id} failed encryption verification.")
            result = conn.execute(
                """UPDATE question_classification_attempts
                   SET result_record_id=%s, result_ciphertext=%s, result_security_metadata=%s::jsonb,
                       result=NULL, validation_errors='[]'::jsonb, error=NULL
                   WHERE attempt_id=%s AND result_ciphertext IS NULL AND result_security_metadata IS NULL""",
                (record_id, encrypted, json.dumps(envelope), attempt_id),
            )
            if result.rowcount == 1:
                attempt_count += 1
    return {"questions_migrated": question_count, "attempts_migrated": attempt_count}


def main():
    parser = argparse.ArgumentParser(description="Dry-run or explicitly encrypt historical question-bank rows in local development PostgreSQL.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="report counts only (default)")
    mode.add_argument("--apply", action="store_true", help="encrypt legacy rows, verify, then clear plaintext columns")
    parser.add_argument("--confirm-encrypted-question-migration", action="store_true",
                        help="required confirmation with --apply")
    args = parser.parse_args()
    if args.apply != args.confirm_encrypted_question_migration:
        parser.error("Use --apply --confirm-encrypted-question-migration together; default is a read-only dry run.")
    try:
        counts = inspect()
        print("Question rows: total={question_total}, encrypted={question_encrypted}, legacy={question_legacy}, inconsistent={question_inconsistent}".format(**counts))
        print("Attempt rows: total={attempt_total}, encrypted={attempt_encrypted}, legacy={attempt_legacy}, inconsistent={attempt_inconsistent}".format(**counts))
        if args.apply:
            provider = create_envelope_crypto_provider(settings.app_env,
                settings.development_key_secret.encode() if settings.development_key_secret else None,
                str(Path(settings.storage_dir) / "keys")
            )
            manager = SecurityManager(str(Path(settings.storage_dir) / "keys"), provider)
            print(json.dumps(migrate(manager), sort_keys=True))
    except Exception as exc:
        # Avoid surfacing provider details or key/config values in terminal output.
        raise SystemExit(f"Question-content migration stopped safely: {exc.__class__.__name__}") from exc


if __name__ == "__main__":
    main()
