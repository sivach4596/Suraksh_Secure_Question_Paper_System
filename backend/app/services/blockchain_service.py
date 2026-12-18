"""Hyperledger Fabric integration and database-backed audit outbox."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from uuid import uuid4

import httpx

from ..config import settings
from .database import connect_database

logger = logging.getLogger("suraksh.blockchain")


class BlockchainVerificationError(RuntimeError):
    """Raised when Fabric integrity verification fails or cannot be confirmed."""


class BlockchainService:
    """Reliable outbox + authenticated REST client for the Node.js Fabric Gateway."""

    MAX_RETRIES = 5

    def __init__(self, gateway_url: str | None = None, api_key: str | None = None):
        self._gateway_url = gateway_url
        self._api_key = api_key

    @property
    def enabled(self) -> bool:
        return bool(settings.fabric_enabled and self.gateway_url)

    @property
    def gateway_url(self) -> str:
        base = self._gateway_url if self._gateway_url is not None else settings.fabric_gateway_url
        return (base or "").rstrip("/")

    @property
    def api_key(self) -> str:
        return self._api_key if self._api_key is not None else (settings.fabric_internal_api_key or "")

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["X-Internal-Api-Key"] = self.api_key
        return headers

    def _now_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def _insert_outbox(self, event_id: str, paper_id: str, event_type: str, endpoint: str, payload: dict) -> None:
        with connect_database() as conn:
            conn.execute(
                """
                INSERT INTO blockchain_audit_outbox (event_id, paper_id, event_type, endpoint, payload, status)
                VALUES (%s, %s, %s, %s, %s::jsonb, 'PENDING')
                ON CONFLICT (event_id) DO NOTHING
                """,
                (event_id, paper_id, event_type, endpoint, json.dumps(payload)),
            )
            conn.commit()

    def _mark_submitted(self, event_id: str) -> None:
        with connect_database() as conn:
            conn.execute(
                """
                UPDATE blockchain_audit_outbox
                SET status = 'SUBMITTED', updated_at = NOW()
                WHERE event_id = %s AND status IN ('PENDING', 'FAILED')
                """,
                (event_id,),
            )
            conn.commit()

    def _mark_committed(self, event_id: str, tx_id: str | None, block_number: str | None, msp_id: str | None) -> None:
        with connect_database() as conn:
            conn.execute(
                """
                UPDATE blockchain_audit_outbox
                SET status = 'COMMITTED',
                    fabric_tx_id = %s,
                    block_number = %s,
                    msp_id = %s,
                    last_error = NULL,
                    updated_at = NOW(),
                    committed_at = NOW()
                WHERE event_id = %s
                """,
                (tx_id, block_number, msp_id, event_id),
            )
            conn.commit()

    def _mark_retry_or_failed(self, event_id: str, error_message: str) -> None:
        with connect_database() as conn:
            row = conn.execute(
                "SELECT retry_count FROM blockchain_audit_outbox WHERE event_id = %s",
                (event_id,),
            ).fetchone()
            retries = (row[0] if row else 0) + 1
            next_status = "FAILED" if retries >= self.MAX_RETRIES else "PENDING"
            conn.execute(
                """
                UPDATE blockchain_audit_outbox
                SET status = %s,
                    retry_count = %s,
                    last_error = %s,
                    updated_at = NOW()
                WHERE event_id = %s
                """,
                (next_status, retries, error_message[:1000], event_id),
            )
            conn.commit()

    def _submit_to_gateway(self, endpoint: str, payload: dict) -> dict:
        url = f"{self.gateway_url}{endpoint}"
        response = httpx.post(
            url,
            json=payload,
            headers=self._headers(),
            timeout=settings.fabric_timeout_seconds,
        )
        if response.status_code == 409:
            # Duplicate eventId on ledger means this idempotent event was already committed.
            return {"committed": True, "duplicate": True, "txId": None, "mspId": None}
        if response.status_code >= 400 and response.status_code != 422:
            detail = response.text
            try:
                detail = response.json().get("error") or detail
            except Exception:
                pass
            raise RuntimeError(f"Gateway HTTP {response.status_code}: {detail}")
        return response.json()

    def enqueue_and_submit(
        self,
        *,
        event_type: str,
        paper_id: str,
        endpoint: str,
        payload: dict,
        event_id: str | None = None,
    ) -> dict:
        resolved_event_id = event_id or uuid4().hex
        full_payload = {"eventId": resolved_event_id, "paperId": paper_id, **payload}
        self._insert_outbox(resolved_event_id, paper_id, event_type, endpoint, full_payload)

        if not self.enabled:
            return {
                "event_id": resolved_event_id,
                "status": "PENDING",
                "fabric_enabled": False,
                "tx_id": None,
            }

        try:
            self._mark_submitted(resolved_event_id)
            data = self._submit_to_gateway(endpoint, full_payload)
            if not data.get("committed"):
                raise RuntimeError("Fabric gateway did not confirm transaction commit.")
            tx_id = data.get("txId")
            block_number = data.get("blockNumber")
            msp_id = data.get("mspId")
            self._mark_committed(resolved_event_id, tx_id, block_number, msp_id)
            return {
                "event_id": resolved_event_id,
                "status": "COMMITTED",
                "fabric_enabled": True,
                "tx_id": tx_id,
                "block_number": block_number,
                "msp_id": msp_id,
                "record": data.get("record"),
            }
        except Exception as exc:
            logger.warning("Fabric submission failed for %s (%s): %s", event_type, resolved_event_id, exc)
            self._mark_retry_or_failed(resolved_event_id, str(exc))
            return {
                "event_id": resolved_event_id,
                "status": "PENDING",
                "fabric_enabled": True,
                "tx_id": None,
                "error": str(exc),
            }

    def flush_pending_outbox(self, limit: int = 25) -> dict:
        if not self.enabled:
            return {"processed": 0, "committed": 0, "failed": 0, "fabric_enabled": False}
        with connect_database() as conn:
            rows = conn.execute(
                """
                SELECT event_id, event_type, endpoint, payload
                FROM blockchain_audit_outbox
                WHERE status IN ('PENDING', 'SUBMITTED')
                ORDER BY created_at ASC
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
        committed = 0
        failed = 0
        for event_id, _event_type, endpoint, payload in rows:
            try:
                self._mark_submitted(event_id)
                data = self._submit_to_gateway(endpoint, dict(payload))
                if data.get("committed"):
                    self._mark_committed(event_id, data.get("txId"), data.get("blockNumber"), data.get("mspId"))
                    committed += 1
                else:
                    self._mark_retry_or_failed(event_id, "Commit not confirmed")
                    failed += 1
            except Exception as exc:
                self._mark_retry_or_failed(event_id, str(exc))
                failed += 1
        return {"processed": len(rows), "committed": committed, "failed": failed, "fabric_enabled": True}

    def record_paper_generated(
        self,
        paper_id: str,
        document_hash: str,
        generator_id: str,
        metadata: dict | None = None,
        *,
        event_id: str | None = None,
    ) -> dict:
        return self.enqueue_and_submit(
            event_type="PAPER_GENERATED",
            paper_id=paper_id,
            endpoint="/audit/paper-generated",
            event_id=event_id,
            payload={
                "documentHash": document_hash,
                "generatorId": str(generator_id),
                "timestamp": self._now_iso(),
                "metadata": metadata or {},
            },
        )

    def record_paper_encrypted(
        self,
        paper_id: str,
        encrypted_package_hash: str,
        encryption_algorithm: str = "AES-256-GCM",
        metadata: dict | None = None,
        *,
        event_id: str | None = None,
    ) -> dict:
        return self.enqueue_and_submit(
            event_type="PAPER_ENCRYPTED",
            paper_id=paper_id,
            endpoint="/audit/paper-encrypted",
            event_id=event_id,
            payload={
                "encryptedPackageHash": encrypted_package_hash,
                "encryptionAlgorithm": encryption_algorithm,
                "timestamp": self._now_iso(),
                "metadata": metadata or {},
            },
        )

    def record_paper_released(
        self,
        paper_id: str,
        scheduled_release_time: str,
        actual_release_time: str | None = None,
        metadata: dict | None = None,
        *,
        event_id: str | None = None,
    ) -> dict:
        return self.enqueue_and_submit(
            event_type="PAPER_RELEASED",
            paper_id=paper_id,
            endpoint="/audit/paper-released",
            event_id=event_id,
            payload={
                "scheduledReleaseTime": scheduled_release_time,
                "actualReleaseTime": actual_release_time or self._now_iso(),
                "metadata": metadata or {},
            },
        )

    def record_paper_downloaded(
        self,
        paper_id: str,
        examination_center_id: str,
        encrypted_package_hash: str,
        metadata: dict | None = None,
        *,
        event_id: str | None = None,
    ) -> dict:
        return self.enqueue_and_submit(
            event_type="PAPER_DOWNLOADED",
            paper_id=paper_id,
            endpoint="/audit/paper-downloaded",
            event_id=event_id,
            payload={
                "examinationCenterId": str(examination_center_id),
                "encryptedPackageHash": encrypted_package_hash,
                "timestamp": self._now_iso(),
                "metadata": metadata or {},
            },
        )

    def verify_paper_integrity(
        self,
        paper_id: str,
        actual_hash: str,
        expected_hash: str | None = None,
        role: str = "CENTER_OFFICER",
    ) -> dict:
        """Verify downloaded package hash against Fabric ledger (fail-closed when Fabric is enabled)."""
        event_id = uuid4().hex
        payload = {
            "eventId": event_id,
            "paperId": paper_id,
            "expectedHash": expected_hash or "",
            "actualHash": actual_hash,
            "verificationStatus": "",
            "timestamp": self._now_iso(),
            "role": role,
        }
        self._insert_outbox(event_id, paper_id, "INTEGRITY_VERIFICATION", "/audit/verify-integrity", payload)

        if not self.enabled:
            return {
                "verified": True,
                "verification_status": "SKIPPED_FABRIC_DISABLED",
                "fabric_enabled": False,
                "event_id": event_id,
                "expected_hash": expected_hash,
                "actual_hash": actual_hash,
                "tx_id": None,
            }

        try:
            self._mark_submitted(event_id)
            data = self._submit_to_gateway("/audit/verify-integrity", payload)
            record = data.get("record") or {}
            status = record.get("verificationStatus")
            tx_id = data.get("txId")
            self._mark_committed(event_id, tx_id, data.get("blockNumber"), data.get("mspId"))
            if status != "PASS":
                raise BlockchainVerificationError(
                    f"Blockchain integrity verification FAILED for paper {paper_id}."
                )
            return {
                "verified": True,
                "verification_status": "PASS",
                "fabric_enabled": True,
                "event_id": event_id,
                "expected_hash": record.get("expectedHash"),
                "actual_hash": record.get("actualHash"),
                "tx_id": tx_id,
                "msp_id": data.get("mspId"),
                "timestamp": record.get("txTimestamp"),
            }
        except BlockchainVerificationError:
            raise
        except Exception as exc:
            self._mark_retry_or_failed(event_id, str(exc))
            raise BlockchainVerificationError(
                f"Blockchain integrity verification could not be confirmed: {exc}"
            ) from exc

    def _get_from_gateway(self, path: str) -> dict:
        if not self.enabled:
            raise RuntimeError("Hyperledger Fabric integration is disabled.")
        response = httpx.get(
            f"{self.gateway_url}{path}",
            headers=self._headers(),
            timeout=settings.fabric_timeout_seconds,
        )
        if response.status_code >= 400:
            detail = response.text
            try:
                detail = response.json().get("error") or detail
            except Exception:
                pass
            raise RuntimeError(f"Gateway HTTP {response.status_code}: {detail}")
        return response.json()

    def get_paper_audit_history(self, paper_id: str) -> dict:
        return self._get_from_gateway(f"/audit/paper/{paper_id}")

    def get_latest_paper_record(self, paper_id: str) -> dict:
        return self._get_from_gateway(f"/audit/paper/{paper_id}/latest")

    def get_transaction_history(self, paper_id: str) -> dict:
        return self._get_from_gateway(f"/audit/paper/{paper_id}/transactions")

    def get_gateway_health(self) -> dict:
        if not self.enabled:
            return {
                "status": "disabled",
                "fabric": {
                    "connected": False,
                    "channel": settings.fabric_channel_name,
                    "chaincode": settings.fabric_chaincode_name,
                },
            }
        try:
            response = httpx.get(f"{self.gateway_url}/health", timeout=5.0)
            return response.json()
        except Exception as exc:
            return {
                "status": "unreachable",
                "fabric": {
                    "connected": False,
                    "channel": settings.fabric_channel_name,
                    "chaincode": settings.fabric_chaincode_name,
                    "error": str(exc),
                },
            }

    def list_outbox_events(self, paper_id: str | None = None, limit: int = 100) -> list[dict]:
        with connect_database() as conn:
            if paper_id:
                rows = conn.execute(
                    """
                    SELECT event_id, paper_id, event_type, status, fabric_tx_id, block_number,
                           msp_id, retry_count, last_error, created_at, committed_at
                    FROM blockchain_audit_outbox
                    WHERE paper_id = %s
                    ORDER BY created_at DESC
                    LIMIT %s
                    """,
                    (paper_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT event_id, paper_id, event_type, status, fabric_tx_id, block_number,
                           msp_id, retry_count, last_error, created_at, committed_at
                    FROM blockchain_audit_outbox
                    ORDER BY created_at DESC
                    LIMIT %s
                    """,
                    (limit,),
                ).fetchall()
        return [
            {
                "event_id": r[0],
                "paper_id": r[1],
                "event_type": r[2],
                "status": r[3],
                "fabric_tx_id": r[4],
                "block_number": r[5],
                "msp_id": r[6],
                "retry_count": r[7],
                "last_error": r[8],
                "created_at": r[9].isoformat() if r[9] else None,
                "committed_at": r[10].isoformat() if r[10] else None,
            }
            for r in rows
        ]
