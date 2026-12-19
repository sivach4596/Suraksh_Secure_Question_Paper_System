"""Explicit development-only migration for historical plaintext question-bank sources.

Default behavior is a read-only dry run. Apply mode encrypts qualifying files,
updates their DB reference, and deliberately retains the original plaintext.
"""
import argparse
import hashlib
import os
import stat
from pathlib import Path

from .config import settings
from .services.database import connect_database, validate_database_target
from .services.question_bank_store import QuestionBankStore
from .services.security import SecurityManager, create_envelope_crypto_provider
from .services.storage import SecureObjectStorage


def _validated_target():
    if settings.app_env != "development":
        raise RuntimeError("Historical source migration is development-only.")
    target = validate_database_target(settings.database_dsn, settings.app_env)
    with connect_database(target) as conn:
        actual = conn.execute("SELECT current_database(), inet_server_addr()::text").fetchone()
    from urllib.parse import urlsplit
    parsed = urlsplit(target)
    # Docker port forwarding can report the container's private inet_server_addr;
    # the configured DSN must still be loopback and the connected DB identity exact.
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"} or actual[0] != parsed.path.lstrip("/"):
        raise RuntimeError("Refusing migration: connected database is not the validated local development database.")
    return target


def candidates(root: Path):
    target = _validated_target()
    root = root.resolve()
    with connect_database(target) as conn:
        rows = conn.execute(
            """SELECT bank_id, source_path, source_sha256, filename, source_security_metadata
               FROM question_banks ORDER BY bank_id"""
        ).fetchall()
    report = []
    for bank_id, source_path, expected_hash, filename, metadata in rows:
        result = {"bank_id": bank_id, "filename": filename, "status": "SKIP", "reason": ""}
        if metadata:
            result["reason"] = "already has encryption metadata"
            report.append((result, None))
            continue
        if not isinstance(source_path, str) or source_path.startswith(("local://", "supabase://")):
            result["reason"] = "source_path is not a legacy local file"
            report.append((result, None))
            continue
        path = Path(source_path)
        absolute_path = Path(os.path.abspath(path))
        if root.is_symlink():
            result["reason"] = "development storage root is a symbolic link"
            report.append((result, None))
            continue
        try:
            relative_path = absolute_path.relative_to(root)
        except ValueError:
            result["reason"] = "source is outside development storage"
            report.append((result, None))
            continue
        component = root
        has_symlink_component = False
        for part in relative_path.parts:
            component = component / part
            if component.is_symlink():
                has_symlink_component = True
                break
        if has_symlink_component:
            result["reason"] = "symbolic link rejected"
            report.append((result, None))
            continue
        try:
            resolved = absolute_path.resolve(strict=True)
            resolved.relative_to(root)
            info = resolved.stat()
        except (OSError, ValueError):
            result["reason"] = "missing file or path outside development storage"
            report.append((result, None))
            continue
        if not stat.S_ISREG(info.st_mode):
            result["reason"] = "source is not a regular file"
        elif hasattr(os, "getuid") and info.st_uid != os.getuid():
            result["reason"] = "source file is not owned by current service user"
        elif resolved.suffix.lower() not in {".pdf", ".pptx"}:
            result["reason"] = "unsupported source file type"
        else:
            try:
                data = resolved.read_bytes()
                actual_hash = hashlib.sha256(data).hexdigest()
                result["sha256_matches"] = actual_hash == str(expected_hash).strip()
                result["status"] = "READY" if result["sha256_matches"] else "SKIP"
                result["reason"] = "hash verified" if result["sha256_matches"] else "source SHA-256 does not match database"
                report.append((result, (resolved, data, actual_hash)))
                continue
            except OSError:
                result["reason"] = "source file could not be read"
        report.append((result, None))
    return target, report


def run(apply=False):
    target, items = candidates(Path(settings.storage_dir))
    if not apply:
        return items
    provider = create_envelope_crypto_provider(settings.app_env,
        settings.development_key_secret.encode() if settings.development_key_secret else None,
        str(Path(settings.storage_dir) / "keys"))
    crypto = SecurityManager(str(Path(settings.storage_dir) / "keys"), provider)
    storage = SecureObjectStorage()
    store = QuestionBankStore(target)
    for result, candidate in items:
        if result["status"] != "READY" or candidate is None:
            continue
        path, data, digest = candidate
        source_id = result["bank_id"]
        encrypted, metadata = crypto.encrypt_source_file(data, source_id, digest)
        name = f"question-banks/{source_id}{path.suffix.lower()}.enc"
        reference = storage.put(name, encrypted, "application/vnd.suraksh.encrypted-source")
        # Read-after-write verifies the complete ciphertext before updating the row.
        verified = crypto.decrypt_source_file(storage.get_reference(reference), source_id, metadata)
        if hashlib.sha256(verified).hexdigest() != digest:
            raise RuntimeError(f"Verification failed for bank {source_id}; plaintext original retained.")
        store.set_source_encryption(source_id, reference, digest, metadata)
        result["status"] = "MIGRATED"
        result["reason"] = "encrypted object verified; plaintext original retained"
    return items


def main():
    parser = argparse.ArgumentParser(description="Dry-run or explicitly encrypt legacy local question-bank source files.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="inspect candidates without changing files or database (default)")
    mode.add_argument("--apply", action="store_true", help="encrypt qualifying files and update local development DB references")
    parser.add_argument("--confirm-local-source-migration", action="store_true", help="explicit confirmation required with --apply")
    args = parser.parse_args()
    if args.apply != args.confirm_local_source_migration:
        parser.error("Use --apply --confirm-local-source-migration together; without --apply, this is a dry run.")
    for result, _candidate in run(apply=args.apply):
        print(f"{result['status']} bank={result['bank_id']} reason={result['reason']}")


if __name__ == "__main__":
    main()
