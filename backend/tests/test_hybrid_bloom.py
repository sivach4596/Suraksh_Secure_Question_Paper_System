"""Tests for automatic local Jrine/blooms classification saving directly as FINAL."""

import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.services.database import connect_database
from app.services.hybrid_bloom_service import (
    HybridBloomService,
    ensure_hybrid_bloom_schema,
)
from app.services.local_bloom_service import CANONICAL_LABELS, local_bloom_service
from app.services.openai_bloom_service import openai_bloom_classifier


class DirectFinalBloomWorkflowTests(unittest.TestCase):
    def setUp(self):
        ensure_hybrid_bloom_schema()
        self.tag = uuid4().hex[:10]
        self.bank_id = f"fin_bank_{self.tag}"
        with connect_database() as conn:
            self.center_id = conn.execute(
                "INSERT INTO exam_centers (name, code, is_active, registration_status) VALUES (%s, %s, TRUE, 'APPROVED') RETURNING id",
                (f"FIN Center {self.tag}", f"FIN{self.tag[:7].upper()}"),
            ).fetchone()[0]
            conn.execute(
                """INSERT INTO question_banks
                   (bank_id, owner_center_id, filename, source_path, source_sha256, status, question_count, approved_count, held_count)
                   VALUES (%s, %s, 'final-fixture.pdf', 'local://none', %s, 'COMPLETE', 6, 6, 0)""",
                (self.bank_id, self.center_id, "b" * 64),
            )
            conn.commit()

    def tearDown(self):
        with connect_database() as conn:
            conn.execute("DELETE FROM bloom_classification_history WHERE bank_id = %s", (self.bank_id,))
            conn.execute("DELETE FROM bloom_classifications WHERE bank_id = %s", (self.bank_id,))
            conn.execute("DELETE FROM bloom_classification_batches WHERE bank_id = %s", (self.bank_id,))
            conn.execute("DELETE FROM question_banks WHERE bank_id = %s", (self.bank_id,))
            conn.execute("DELETE FROM exam_centers WHERE id = %s", (self.center_id,))
            conn.commit()

    def test_openai_runtime_calls_disabled(self):
        self.assertFalse(openai_bloom_classifier.enabled)
        status = openai_bloom_classifier.public_status()
        self.assertFalse(status["enabled"])
        self.assertEqual(status["status_label"], "Disabled – API billing not configured")
        with patch("app.services.openai_bloom_service.httpx.Client") as http_cls:
            res = openai_bloom_classifier.classify_question("List OSI layers.")
        http_cls.assert_not_called()
        self.assertEqual(res["status"], "disabled")
        self.assertEqual(res["attempts"], 0)

    def test_all_local_predictions_saved_directly_as_final_zero_review_queue(self):
        if not local_bloom_service.load():
            self.skipTest("Local Jrine/blooms weights not available.")

        questions = [
            {"question_id": f"q0_{self.tag}", "text": "List the seven layers of the OSI reference model."},
            {"question_id": f"q1_{self.tag}", "text": "Explain the difference between a stack and a queue."},
            {"question_id": f"q2_{self.tag}", "text": "Calculate the shortest path using Dijkstra's algorithm."},
            {"question_id": f"q3_{self.tag}", "text": "Compare and contrast merge sort and quick sort."},
            {"question_id": f"q4_{self.tag}", "text": "Evaluate NoSQL vs SQL for a banking ledger and justify."},
            {"question_id": f"q5_{self.tag}", "text": "Design a fault-tolerant distributed cache architecture."},
        ]

        svc = HybridBloomService(local_model=local_bloom_service, gpt_classifier=openai_bloom_classifier)
        batch = svc.create_batch(
            bank_id=self.bank_id,
            owner_center_id=self.center_id,
            requested_by="auto-upload",
            total_questions=6,
        )
        with patch("app.services.openai_bloom_service.httpx.Client") as http_cls:
            summary = svc.run_batch(
                batch_id=batch["batch_id"],
                bank_id=self.bank_id,
                owner_center_id=self.center_id,
                questions=questions,
                requested_by="auto-upload",
                batch_size=6,
                only_pending=False,
            )
        http_cls.assert_not_called()

        self.assertEqual(summary["status"], "COMPLETED")
        self.assertEqual(summary["processed_count"], 6)
        self.assertEqual(summary["gpt_used_count"], 0)
        self.assertEqual(summary["teacher_review_count"], 0)

        bank_summary = svc.get_bank_classification_summary(self.bank_id, total_questions=6)
        self.assertEqual(bank_summary["status"], "COMPLETED")
        self.assertEqual(bank_summary["final_count"], 6)
        self.assertEqual(bank_summary["pending_count"], 0)
        self.assertTrue(bank_summary["ready_for_paper_generation"])

        cls_map = svc.get_question_classifications_map([self.bank_id])
        self.assertEqual(len(cls_map), 6)
        for info in cls_map.values():
            self.assertEqual(info["classification_status"], "FINAL")
            self.assertIn(info["bloom_level"], CANONICAL_LABELS)
            self.assertGreaterEqual(info["bloom_confidence"], 0.0)
            self.assertLessEqual(info["bloom_confidence"], 1.0)

    def test_manual_teacher_review_and_batch_routes_removed(self):
        from app import main
        client = TestClient(main.app)
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "1", "username": "ctrl", "role": "CONTROLLER", "center_id": None
        }
        try:
            for method, path in (
                ("GET", "/api/bloom/reviews"),
                ("POST", "/api/bloom/reviews/bank/q1"),
                ("GET", "/api/bloom/dashboard"),
                ("GET", "/api/bloom/batches"),
                ("POST", "/api/bloom/batches"),
                ("POST", "/api/bloom/batches/b1/recover"),
                ("GET", "/api/bloom/history/bank/q1"),
            ):
                with self.subTest(method=method, path=path):
                    r = client.request(method, path, json={} if method == "POST" else None)
                    self.assertEqual(r.status_code, 404)
        finally:
            main.app.dependency_overrides.clear()


if __name__ == "__main__":
    unittest.main()
