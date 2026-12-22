"""Opt-in end-to-end verification against the local suraksh_dev PostgreSQL database.

Run with:
  APP_ENV=development SURAKSH_RUN_DB_INTEGRATION=1 PYTHONPATH=backend .venv/bin/pytest backend/tests/test_end_to_end_suraksh.py -v

Creates uniquely prefixed synthetic centers/users/banks/papers and removes ONLY
those fixtures on teardown. Never modifies existing question banks or records.
"""

import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4
from unittest.mock import patch

import pymupdf as fitz
from fastapi.testclient import TestClient

from app.config import settings
from app.services.auth import hash_password
from app.services.database import connect_database
from app.services.schema import ensure_question_bank_schema


def _build_synthetic_pdf(questions: list[str], title: str = "Unit 1: Algorithms") -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    lines = [title, ""]
    for idx, q in enumerate(questions, 1):
        lines.append(f"{idx}. {q}")
        lines.append("")
    page.insert_text((50, 50), "\n".join(lines), fontsize=11)
    data = doc.tobytes()
    doc.close()
    return data


class SurakshEndToEndIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("SURAKSH_RUN_DB_INTEGRATION") != "1":
            raise unittest.SkipTest("Set SURAKSH_RUN_DB_INTEGRATION=1 to run local PostgreSQL E2E tests.")
        target = urlsplit(settings.database_dsn)
        if settings.app_env != "development" or (target.hostname, target.port, target.path) != ("127.0.0.1", 54329, "/suraksh_dev"):
            raise RuntimeError("Refusing to run E2E test against any database except 127.0.0.1:54329/suraksh_dev.")
        ensure_question_bank_schema()
        from app import main as main_module
        cls.main = main_module
        cls.client = TestClient(main_module.app)

    def setUp(self):
        self.tag = uuid4().hex[:10]
        self.created_bank_ids: list[str] = []
        self.created_paper_ids: list[str] = []
        self.created_center_ids: list[int] = []
        self.created_user_ids: list[int] = []
        self.created_object_refs: list[str] = []

        with connect_database() as conn:
            c1 = conn.execute(
                "INSERT INTO exam_centers (name, code, is_active, registration_status) VALUES (%s, %s, TRUE, 'APPROVED') RETURNING id",
                (f"E2E Center A {self.tag}", f"E2EA{self.tag[:6].upper()}"),
            ).fetchone()[0]
            c2 = conn.execute(
                "INSERT INTO exam_centers (name, code, is_active, registration_status) VALUES (%s, %s, TRUE, 'APPROVED') RETURNING id",
                (f"E2E Center B {self.tag}", f"E2EB{self.tag[:6].upper()}"),
            ).fetchone()[0]
            u_ctrl = conn.execute(
                "INSERT INTO users (username, password_hash, role, center_id, is_active) VALUES (%s, %s, 'CONTROLLER', %s, TRUE) RETURNING id",
                (f"e2e_ctrl_{self.tag}", hash_password("TestPass123!"), c1),
            ).fetchone()[0]
            u_m1 = conn.execute(
                "INSERT INTO users (username, password_hash, role, center_id, is_active) VALUES (%s, %s, 'MASTER_CENTER', %s, TRUE) RETURNING id",
                (f"e2e_m1_{self.tag}", hash_password("TestPass123!"), c1),
            ).fetchone()[0]
            u_m2 = conn.execute(
                "INSERT INTO users (username, password_hash, role, center_id, is_active) VALUES (%s, %s, 'MASTER_CENTER', %s, TRUE) RETURNING id",
                (f"e2e_m2_{self.tag}", hash_password("TestPass123!"), c2),
            ).fetchone()[0]
            conn.commit()
        self.center_a, self.center_b = c1, c2
        self.created_center_ids = [c1, c2]
        self.created_user_ids = [u_ctrl, u_m1, u_m2]
        self.controller = {"sub": str(u_ctrl), "username": f"e2e_ctrl_{self.tag}", "role": "CONTROLLER", "center_id": c1}
        self.master_a = {"sub": str(u_m1), "username": f"e2e_m1_{self.tag}", "role": "MASTER_CENTER", "center_id": c1}
        self.master_b = {"sub": str(u_m2), "username": f"e2e_m2_{self.tag}", "role": "MASTER_CENTER", "center_id": c2}

    def tearDown(self):
        self.main.app.dependency_overrides.clear()
        with connect_database() as conn:
            if self.created_paper_ids:
                conn.execute("DELETE FROM generated_papers WHERE paper_id = ANY(%s)", (self.created_paper_ids,))
            if self.created_bank_ids:
                rows = conn.execute("SELECT source_path FROM question_banks WHERE bank_id = ANY(%s)", (self.created_bank_ids,)).fetchall()
                for r in rows:
                    self.created_object_refs.append(r[0])
                conn.execute("DELETE FROM question_banks WHERE bank_id = ANY(%s)", (self.created_bank_ids,))
            if self.created_user_ids:
                conn.execute("DELETE FROM users WHERE id = ANY(%s)", (self.created_user_ids,))
            if self.created_center_ids:
                conn.execute("DELETE FROM exam_centers WHERE id = ANY(%s)", (self.created_center_ids,))
            conn.commit()
        prefix = f"{self.main.object_storage.mode.split('-')[0]}://{self.main.object_storage.bucket}/"
        for ref in set(self.created_object_refs):
            if isinstance(ref, str) and ref.startswith(prefix):
                try:
                    self.main.object_storage.delete(ref[len(prefix):])
                except Exception:
                    pass

    def _as(self, actor):
        self.main.app.dependency_overrides[self.main.get_current_user] = lambda: actor

    def test_upload_extract_store_library_generate_preview_download_and_isolation(self):
        questions = [
            "Define a binary search tree and state its ordering invariant.",
            "Explain how hash table collisions are resolved with chaining.",
            "Apply Dijkstra's algorithm to compute shortest paths from source S.",
            "Analyze the worst-case time complexity of quicksort partitioning.",
            "Evaluate merge sort versus heapsort for memory-constrained devices.",
            "Design a rate limiter algorithm supporting burst traffic cleanly.",
        ]
        pdf_a = _build_synthetic_pdf(questions, title="Unit 1: Algorithms")
        pdf_b = _build_synthetic_pdf(
            ["What is ACID in relational databases?", "Describe B-tree indexing for range queries."],
            title="Unit 2: Databases",
        )

        # 1. Upload & extract immediately ready as Center A Master (no AI queue created)
        self._as(self.master_a)
        up = self.client.post(
            "/api/question-bank/upload",
            files={"file": (f"e2e_a_{self.tag}.pdf", pdf_a, "application/pdf")},
        )
        self.assertEqual(up.status_code, 200, up.text)
        bank_a = up.json()["bank_id"]
        self.created_bank_ids.append(bank_a)
        self.assertEqual(up.json()["status"], "COMPLETE")
        self.assertEqual(up.json()["question_count"], 6)

        # Confirm zero classification jobs were created.
        with connect_database() as conn:
            job_count = conn.execute(
                "SELECT COUNT(*) FROM question_classification_jobs WHERE bank_id = %s",
                (bank_a,),
            ).fetchone()[0]
        self.assertEqual(job_count, 0)

        # 2. Same-center duplicate returns 409 SAME_CENTER_DUPLICATE
        dup = self.client.post(
            "/api/question-bank/upload",
            files={"file": (f"e2e_a_{self.tag}.pdf", pdf_a, "application/pdf")},
        )
        self.assertEqual(dup.status_code, 409, dup.text)
        self.assertEqual(dup.json()["code"], "SAME_CENTER_DUPLICATE")
        self.assertEqual(dup.json()["existing_bank"]["bank_id"], bank_a)

        # 3. Upload second bank in Center A for multi-bank ("ALL") generation
        up2 = self.client.post(
            "/api/question-bank/upload",
            files={"file": (f"e2e_a2_{self.tag}.pdf", pdf_b, "application/pdf")},
        )
        self.assertEqual(up2.status_code, 200, up2.text)
        bank_a2 = up2.json()["bank_id"]
        self.created_bank_ids.append(bank_a2)

        # 4. Cross-center upload of same bytes succeeds without exposing Center A
        self._as(self.master_b)
        up_b = self.client.post(
            "/api/question-bank/upload",
            files={"file": (f"e2e_b_{self.tag}.pdf", pdf_a, "application/pdf")},
        )
        self.assertEqual(up_b.status_code, 200, up_b.text)
        bank_b = up_b.json()["bank_id"]
        self.created_bank_ids.append(bank_b)
        self.assertNotIn("existing_bank", up_b.json())

        # 5. Tenant isolation: Center B cannot access Center A's bank, library, or delete
        self.assertEqual(self.client.get(f"/api/question-bank/{bank_a}/questions").status_code, 403)
        self.assertEqual(self.client.get(f"/api/question-bank/{bank_a}/availability").status_code, 403)
        self.assertEqual(self.client.get(f"/api/question-bank/library?bank_id={bank_a}").status_code, 403)
        self.assertEqual(self.client.delete(f"/api/question-bank/{bank_a}").status_code, 403)

        # 6. Dashboard summary for Center A (clean counts, zero AI fields)
        self._as(self.master_a)
        dash = self.client.get("/api/dashboard/summary")
        self.assertEqual(dash.status_code, 200, dash.text)
        dash_body = dash.json()
        self.assertEqual(dash_body["banks_count"], 2)
        self.assertEqual(dash_body["extracted_questions"], 8)
        self.assertNotIn("ai_provider", dash_body)
        self.assertNotIn("classification", dash_body)

        # 7. Question Library search & filter
        lib = self.client.get(f"/api/question-bank/library?bank_id={bank_a}&search=Dijkstra")
        self.assertEqual(lib.status_code, 200, lib.text)
        self.assertEqual(lib.json()["total"], 1)
        self.assertIn("Dijkstra", lib.json()["questions"][0]["text"])

        # 8. Availability & Paper Generation (single bank + shortage + partial + ALL banks)
        self._as(self.controller)
        avail_single = self.client.get(f"/api/question-bank/availability?bank_id={bank_a}")
        self.assertEqual(avail_single.status_code, 200)
        self.assertEqual(avail_single.json()["available_count"], 6)

        gen_single = self.client.post("/api/exam/generate", json={
            "bank_id": bank_a,
            "exam_name": f"E2E Paper {self.tag}",
            "number_of_questions": 4,
        })
        self.assertEqual(gen_single.status_code, 200, gen_single.text)
        paper_id = gen_single.json()["paper_id"]
        self.created_paper_ids.append(paper_id)
        self.assertEqual(gen_single.json()["question_count"], 4)
        self.assertEqual(len({q["question_id"] for q in gen_single.json()["questions"]}), 4)

        # Shortage check & allow_partial
        short = self.client.post("/api/exam/generate", json={
            "bank_id": bank_a,
            "exam_name": f"E2E Short {self.tag}",
            "number_of_questions": 10,
        })
        self.assertEqual(short.status_code, 400)
        partial = self.client.post("/api/exam/generate", json={
            "bank_id": bank_a,
            "exam_name": f"E2E Partial {self.tag}",
            "number_of_questions": 10,
            "allow_partial": True,
        })
        self.assertEqual(partial.status_code, 200, partial.text)
        self.created_paper_ids.append(partial.json()["paper_id"])
        self.assertEqual(partial.json()["question_count"], 6)

        # Multi-bank generation across all authorized banks
        gen_all = self.client.post("/api/exam/generate", json={
            "bank_id": "ALL",
            "exam_name": f"E2E All Banks {self.tag}",
            "number_of_questions": 8,
            "topics": ["Algorithms", "Databases"],
        })
        self.assertEqual(gen_all.status_code, 200, gen_all.text)
        all_paper_id = gen_all.json()["paper_id"]
        self.created_paper_ids.append(all_paper_id)
        self.assertEqual(gen_all.json()["question_count"], 8)
        self.assertEqual(len({q["question_id"] for q in gen_all.json()["questions"]}), 8)

        # 9. Preview paper, download valid PDF, check history
        prev = self.client.get(f"/api/exam/generated-papers/{all_paper_id}")
        self.assertEqual(prev.status_code, 200, prev.text)
        self.assertEqual(len(prev.json()["questions"]), 8)

        dl = self.client.get(f"/api/exam/{all_paper_id}/download")
        self.assertEqual(dl.status_code, 200)
        self.assertEqual(dl.headers["content-type"], "application/pdf")
        self.assertTrue(dl.content.startswith(b"%PDF"))

        hist = self.client.get("/api/exam/generated-papers")
        self.assertEqual(hist.status_code, 200)
        hist_ids = {p["paper_id"] for p in hist.json()["papers"]}
        self.assertTrue({paper_id, all_paper_id}.issubset(hist_ids))

        # 10. Verify obsolete AI routes are gone (404)
        self.assertEqual(self.client.get("/api/classification/status").status_code, 404)
        self.assertEqual(self.client.get("/api/controller/groq-readiness").status_code, 404)
        self.assertEqual(self.client.post("/api/exam/bloom-distribution", json={"bank_id": bank_a, "number_of_questions": 2}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
