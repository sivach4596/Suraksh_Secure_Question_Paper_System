"""Tests for the local singleton Jrine/blooms model service and endpoints."""

import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services.local_bloom_service import (
    CANONICAL_LABELS,
    LocalBloomModelService,
    local_bloom_service,
)


SAMPLE_SIX_LEVEL_QUESTIONS = [
    ("Remember", "List the seven layers of the OSI reference model."),
    ("Understand", "Explain the difference between a stack and a queue in your own words."),
    ("Apply", "Calculate the shortest path from node A to node D using Dijkstra's algorithm."),
    ("Analyze", "Compare and contrast merge sort and quick sort in terms of time and space complexity."),
    ("Evaluate", "Evaluate whether a NoSQL database is more suitable than a relational database for a banking ledger and justify your decision."),
    ("Create", "Design a fault-tolerant distributed caching architecture for a high-traffic examination portal."),
]


class LocalBloomServiceTests(unittest.TestCase):
    def test_missing_model_directory_reports_not_downloaded_without_crashing(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = LocalBloomModelService(model_dir=Path(tmp) / "missing")
            self.assertFalse(svc.load())
            info = svc.health()
            self.assertFalse(info["ready"])
            self.assertEqual(info["status"], "not_downloaded")
            self.assertFalse(info["files_present"])
            self.assertTrue(len(info["missing_files"]) > 0)

    def test_empty_questions_rejected(self):
        svc = LocalBloomModelService()
        with self.assertRaises(ValueError):
            svc.predict_batch([])
        with self.assertRaises(ValueError):
            svc.predict_batch(["   "])

    def test_singleton_reuse_and_all_six_bloom_levels(self):
        if not local_bloom_service.load():
            self.skipTest(f"Local Jrine/blooms weights not downloaded yet: {local_bloom_service.health()['error']}")

        # Calling load() again must NOT reload the model.
        first_count = local_bloom_service.health()["load_count"]
        self.assertTrue(local_bloom_service.load())
        self.assertEqual(local_bloom_service.health()["load_count"], first_count)

        questions = [q for _, q in SAMPLE_SIX_LEVEL_QUESTIONS]
        results = local_bloom_service.predict_batch(questions, batch_size=3)
        self.assertEqual(len(results), 6)

        for item in results:
            self.assertIn(item["bloom_level"], CANONICAL_LABELS)
            self.assertGreaterEqual(item["confidence"], 0.0)
            self.assertLessEqual(item["confidence"], 1.0)
            self.assertEqual(set(item["scores"].keys()), set(CANONICAL_LABELS))
            self.assertTrue(all(math.isfinite(v) and 0.0 <= v <= 1.0 for v in item["scores"].values()))
            self.assertAlmostEqual(sum(item["scores"].values()), 1.0, places=3)
            best_label = max(item["scores"], key=item["scores"].get)
            self.assertEqual(item["bloom_level"], best_label)
            self.assertAlmostEqual(item["confidence"], item["scores"][best_label], places=5)

    def test_model_health_ready_and_classify_endpoints(self):
        from fastapi.testclient import TestClient
        from app import main

        client = TestClient(main.app)
        health_res = client.get("/api/model/health")
        self.assertEqual(health_res.status_code, 200)
        self.assertEqual(health_res.json()["model_id"], "Jrine/blooms")
        self.assertTrue(health_res.json()["offline_only"])

        # Unauthenticated classify must fail with 401.
        self.assertEqual(
            client.post("/api/model/classify", json={"questions": ["Define a binary tree."]}).status_code,
            401,
        )

        # Authenticated classify using real singleton if downloaded, or mock check.
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "1", "username": "bloom-test", "role": "CONTROLLER", "center_id": None
        }
        try:
            if local_bloom_service.is_ready:
                ready_res = client.get("/api/model/ready")
                self.assertEqual(ready_res.status_code, 200)
                cls_res = client.post("/api/model/classify", json={
                    "questions": [q for _, q in SAMPLE_SIX_LEVEL_QUESTIONS],
                    "batch_size": 6,
                })
                self.assertEqual(cls_res.status_code, 200, cls_res.text)
                body = cls_res.json()
                self.assertEqual(body["count"], 6)
                self.assertEqual(len(body["predictions"]), 6)
            else:
                with patch.object(local_bloom_service, "predict_batch", return_value=[{
                    "question": "Define a binary tree.",
                    "bloom_level": "Remember",
                    "confidence": 0.95,
                    "scores": {l: (0.95 if l == "Remember" else 0.01) for l in CANONICAL_LABELS},
                }]):
                    cls_res = client.post("/api/model/classify", json={"questions": ["Define a binary tree."]})
                    self.assertEqual(cls_res.status_code, 200)
                    self.assertEqual(cls_res.json()["predictions"][0]["bloom_level"], "Remember")
        finally:
            main.app.dependency_overrides.clear()


if __name__ == "__main__":
    unittest.main()
