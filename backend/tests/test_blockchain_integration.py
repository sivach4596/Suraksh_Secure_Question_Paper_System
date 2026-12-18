import hashlib
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx

from app.config import settings
from app.services.blockchain_service import BlockchainService, BlockchainVerificationError


class FakeOutboxConn:
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def commit(self):
        pass

    def execute(self, sql, params=None):
        sql_norm = " ".join(sql.split())
        if sql_norm.startswith("INSERT INTO blockchain_audit_outbox"):
            event_id, paper_id, event_type, endpoint, payload = params
            if event_id not in self.store:
                import json
                self.store[event_id] = {
                    "event_id": event_id,
                    "paper_id": paper_id,
                    "event_type": event_type,
                    "endpoint": endpoint,
                    "payload": json.loads(payload),
                    "status": "PENDING",
                    "fabric_tx_id": None,
                    "block_number": None,
                    "msp_id": None,
                    "retry_count": 0,
                    "last_error": None,
                }
            return type("Res", (), {"fetchone": lambda _: None, "fetchall": lambda _: []})()
        if sql_norm.startswith("UPDATE blockchain_audit_outbox SET status = 'SUBMITTED'"):
            event_id = params[0]
            if event_id in self.store and self.store[event_id]["status"] in ("PENDING", "FAILED"):
                self.store[event_id]["status"] = "SUBMITTED"
            return type("Res", (), {})()
        if sql_norm.startswith("UPDATE blockchain_audit_outbox SET status = 'COMMITTED'"):
            tx_id, block_number, msp_id, event_id = params
            row = self.store[event_id]
            row["status"] = "COMMITTED"
            row["fabric_tx_id"] = tx_id
            row["block_number"] = block_number
            row["msp_id"] = msp_id
            row["last_error"] = None
            return type("Res", (), {})()
        if sql_norm.startswith("SELECT retry_count FROM blockchain_audit_outbox"):
            row = self.store.get(params[0])
            return type("Res", (), {"fetchone": lambda _: (row["retry_count"],) if row else None})()
        if sql_norm.startswith("UPDATE blockchain_audit_outbox SET status = %s, retry_count"):
            status, retries, err, event_id = params
            row = self.store[event_id]
            row["status"] = status
            row["retry_count"] = retries
            row["last_error"] = err
            return type("Res", (), {})()
        if "FROM blockchain_audit_outbox WHERE status IN ('PENDING', 'SUBMITTED')" in sql_norm:
            pending = [
                (r["event_id"], r["event_type"], r["endpoint"], r["payload"])
                for r in self.store.values()
                if r["status"] in ("PENDING", "SUBMITTED")
            ]
            return type("Res", (), {"fetchall": lambda _: pending})()
        return type("Res", (), {"fetchall": lambda _: [], "fetchone": lambda _: None})()


class BlockchainOutboxUnitTests(unittest.TestCase):
    def setUp(self):
        self.outbox = {}
        self.service = BlockchainService(gateway_url="http://127.0.0.1:4000", api_key="test-internal-secret-key")

    def test_outbox_retries_after_network_failure_and_commits_idempotently(self):
        with (
            patch.object(settings, "fabric_enabled", True),
            patch("app.services.blockchain_service.connect_database", side_effect=lambda: FakeOutboxConn(self.outbox)),
            patch("app.services.blockchain_service.httpx.post", side_effect=httpx.ConnectError("gateway down")),
        ):
            res = self.service.record_paper_generated("paper-1", "a" * 64, "controller")
            self.assertEqual(res["status"], "PENDING")
            event_id = res["event_id"]
            self.assertEqual(self.outbox[event_id]["retry_count"], 1)

        ok_response = type("Resp", (), {
            "status_code": 201,
            "json": lambda _: {"committed": True, "txId": "tx-abc", "blockNumber": "5", "mspId": "ExamAuthorityMSP"},
        })()
        with (
            patch.object(settings, "fabric_enabled", True),
            patch("app.services.blockchain_service.connect_database", side_effect=lambda: FakeOutboxConn(self.outbox)),
            patch("app.services.blockchain_service.httpx.post", return_value=ok_response),
        ):
            flushed = self.service.flush_pending_outbox()
            self.assertEqual(flushed["committed"], 1)
            self.assertEqual(self.outbox[event_id]["status"], "COMMITTED")
            self.assertEqual(self.outbox[event_id]["fabric_tx_id"], "tx-abc")

    def test_verify_integrity_fails_closed_when_gateway_unreachable_or_tampered(self):
        with (
            patch.object(settings, "fabric_enabled", True),
            patch("app.services.blockchain_service.connect_database", side_effect=lambda: FakeOutboxConn(self.outbox)),
            patch("app.services.blockchain_service.httpx.post", side_effect=httpx.ConnectError("unreachable")),
        ):
            with self.assertRaises(BlockchainVerificationError):
                self.service.verify_paper_integrity("paper-1", "b" * 64, "b" * 64)

        fail_response = type("Resp", (), {
            "status_code": 422,
            "json": lambda _: {
                "committed": True,
                "txId": "tx-fail",
                "blockNumber": "6",
                "mspId": "ExamCenterMSP",
                "record": {"verificationStatus": "FAIL", "expectedHash": "b" * 64, "actualHash": "c" * 64},
            },
        })()
        with (
            patch.object(settings, "fabric_enabled", True),
            patch("app.services.blockchain_service.connect_database", side_effect=lambda: FakeOutboxConn(self.outbox)),
            patch("app.services.blockchain_service.httpx.post", return_value=fail_response),
        ):
            with self.assertRaises(BlockchainVerificationError):
                self.service.verify_paper_integrity("paper-1", "c" * 64, "b" * 64)


@unittest.skipUnless(os.environ.get("SURAKSH_RUN_LIVE_FABRIC_TESTS") == "1", "Live Fabric network test")
class LiveFabricGatewayIntegrationTests(unittest.TestCase):
    def test_end_to_end_lifecycle_and_tamper_detection_on_real_fabric(self):
        outbox = {}
        gateway_url = os.environ.get("FABRIC_GATEWAY_URL", "http://127.0.0.1:4000")
        api_key = os.environ["FABRIC_INTERNAL_API_KEY"]
        service = BlockchainService(gateway_url=gateway_url, api_key=api_key)
        paper_id = f"e2e-{uuid4().hex[:10]}"
        doc_hash = hashlib.sha256(b"generated-paper-content").hexdigest()
        encrypted_bytes = b'{"version":1,"ciphertext":"valid-encrypted-package"}'
        enc_hash = hashlib.sha256(encrypted_bytes).hexdigest()
        tampered_bytes = b'{"version":1,"ciphertext":"tampered-encrypted-package"}'
        tampered_hash = hashlib.sha256(tampered_bytes).hexdigest()

        with (
            patch.object(settings, "fabric_enabled", True),
            patch("app.services.blockchain_service.connect_database", side_effect=lambda: FakeOutboxConn(outbox)),
        ):
            gen = service.record_paper_generated(paper_id, doc_hash, "controller-e2e")
            self.assertEqual(gen["status"], "COMMITTED")
            self.assertTrue(gen["tx_id"])

            enc = service.record_paper_encrypted(paper_id, enc_hash, "AES-256-GCM")
            self.assertEqual(enc["status"], "COMMITTED")

            rel = service.record_paper_released(paper_id, "2026-12-16T10:00:00Z", "2026-12-16T10:00:01Z")
            self.assertEqual(rel["status"], "COMMITTED")

            ver_ok = service.verify_paper_integrity(paper_id, enc_hash, enc_hash, role="CENTER_OFFICER")
            self.assertTrue(ver_ok["verified"])
            self.assertEqual(ver_ok["verification_status"], "PASS")

            dl = service.record_paper_downloaded(paper_id, "center-e2e", enc_hash)
            self.assertEqual(dl["status"], "COMMITTED")

            with self.assertRaises(BlockchainVerificationError):
                service.verify_paper_integrity(paper_id, tampered_hash, enc_hash, role="AUDITOR")

            hist = service.get_paper_audit_history(paper_id)
            self.assertEqual(len(hist["events"]), 6)
            latest = service.get_latest_paper_record(paper_id)
            self.assertEqual(latest["record"]["lastVerificationStatus"], "FAIL")
