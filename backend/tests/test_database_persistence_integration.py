"""Opt-in local PostgreSQL end-to-end persistence test.

Run only against the verified development database with
SURAKSH_RUN_DB_INTEGRATION=1 and APP_ENV=development. The test inserts unique
fixture rows and removes only those rows and its uploaded temporary source file.
"""
import os
import socket
import multiprocessing
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import hashlib
import importlib
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
from unittest.mock import patch
import uvicorn

from app.config import settings


RESTARTED_BACKEND_STARTUP_TIMEOUT_SECONDS = 90


class ExplicitIntegrationTestKeyProvider:
    """Explicit test-only envelope provider using a fixed non-production key."""
    test_only = True
    key_wrap_algorithm = "AES-256-GCM-TEST-WRAP"
    signature_algorithm = "TEST-ONLY"
    def __init__(self):
        self._active_version = 1

    @property
    def active_wrapping_key_version(self):
        return self._active_version

    @staticmethod
    def _test_wrap_key(version):
        return hashlib.sha256(f"Suraksh local integration only wrapping key v{version}".encode()).digest()

    def ensure_keys(self):
        pass

    def wrap_data_key(self, key, key_version=None):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        nonce = secrets.token_bytes(12)
        version = int(key_version or self._active_version)
        return nonce + AESGCM(self._test_wrap_key(version)).encrypt(nonce, key, f"integration-test-wrap:{version}".encode())

    def unwrap_data_key(self, wrapped, key_version=None):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        version = int(key_version or self._active_version)
        return AESGCM(self._test_wrap_key(version)).decrypt(wrapped[:12], wrapped[12:], f"integration-test-wrap:{version}".encode())

    @staticmethod
    def sign_digest(digest):
        return __import__("hmac").new(b"integration-only-signing-key", digest, hashlib.sha256).digest()

    @staticmethod
    def verify_digest(signature, digest):
        expected = ExplicitIntegrationTestKeyProvider.sign_digest(digest)
        if not __import__("hmac").compare_digest(signature, expected):
            raise ValueError("Test signature mismatch")


class DatabasePaperPersistenceIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("SURAKSH_RUN_DB_INTEGRATION") != "1":
            raise unittest.SkipTest("Set SURAKSH_RUN_DB_INTEGRATION=1 to run local PostgreSQL integration tests.")
        target = urlsplit(settings.database_dsn)
        if settings.app_env != "development" or (target.hostname, target.port, target.path) != ("127.0.0.1", 54329, "/suraksh_dev"):
            raise RuntimeError("Integration test refuses any database except 127.0.0.1:54329/suraksh_dev.")

        # Explicit test-only envelope crypto permits local integration tests;
        # it is never available to application configuration.
        from fastapi.testclient import TestClient
        from pptx import Presentation
        from app import main as main_module
        with patch("app.services.security.create_envelope_crypto_provider", return_value=ExplicitIntegrationTestKeyProvider()):
            # Another test module may have imported the cached app with a
            # no-op development fixture. Rebuild it under this explicitly
            # scoped provider so integration paths exercise real crypto code.
            main = importlib.reload(main_module)

        cls.TestClient = TestClient
        cls.Presentation = Presentation
        cls.main = main

    def test_master_center_secures_own_paper_and_persists_envelope(self):
        """Regression: retain question records while deriving source numbers."""
        from app.services.database import connect_database

        suffix = uuid4().hex
        bank_id = f"secure-regression-bank-{suffix}"
        paper_id = f"secure-regression-paper-{suffix}"
        question_id = f"secure-regression-question-{suffix}"
        object_name = f"{paper_id}/encrypted_question_paper.bin"
        prior_current_user = self.main.app.dependency_overrides.get(self.main.get_current_user)
        try:
            with connect_database() as conn:
                center = conn.execute(
                    "SELECT id FROM exam_centers WHERE is_active=TRUE ORDER BY id LIMIT 1"
                ).fetchone()
            if center is None:
                self.skipTest("No active development center is available for the ownership fixture.")
            center_id = center[0]
            fixture_user = {
                "sub": "secure-regression-test-user", "username": "secure-regression-test-user",
                "role": "MASTER_CENTER", "center_id": center_id,
            }
            # Keep the real require_master_admin role check and resource ownership
            # authorization in the request path; only the authenticated identity
            # is supplied by this test fixture.
            self.main.app.dependency_overrides[self.main.get_current_user] = lambda: fixture_user

            self.main.question_bank_store.create_bank(
                bank_id=bank_id,
                owner_center_id=center_id,
                filename=f"{bank_id}.pdf",
                source_path=f"local://integration/{bank_id}",
                source_sha256=hashlib.sha256(suffix.encode()).hexdigest(),
                questions=[{
                    "question_id": question_id, "source_number": 1,
                    "text": "Synthetic regression question: explain a linear equation.",
                    "topic": "Algebra", "topic_status": "CLASSIFIED", "marks": 2,
                }],
            )
            with connect_database() as conn:
                conn.execute(
                    """UPDATE question_bank_questions
                       SET classification_status='APPROVED', bloom_level='Understand'
                       WHERE bank_id=%s AND question_id=%s""",
                    (bank_id, question_id),
                )
                conn.execute(
                    "UPDATE question_banks SET approved_count=1 WHERE bank_id=%s", (bank_id,)
                )
                conn.commit()

            blueprint = {
                "number_of_questions": 1, "topics": ["Algebra"],
                "bloom_distribution": {"Understand": 1}, "total_marks": 2,
            }
            self.main.paper_store.create(
                paper_id, bank_id, center_id, "Synthetic secure regression",
                blueprint, [{"question_id": question_id}],
            )

            storage_put = self.main.object_storage.put
            metadata_save = self.main.metadata_store.save
            with patch.object(self.main.object_storage, "put", wraps=storage_put) as put_spy, \
                 patch.object(self.main.metadata_store, "save", wraps=metadata_save) as save_spy, \
                 self.TestClient(self.main.app, raise_server_exceptions=False) as client:
                response = client.post(f"/api/exam/{paper_id}/secure")

            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(put_spy.call_count, 1)
            self.assertEqual(put_spy.call_args.args[0], object_name)
            self.assertEqual(save_spy.call_count, 1)
            persisted_metadata = self.main.metadata_store.get(paper_id)
            self.assertIsNotNone(persisted_metadata)
            self.assertEqual(persisted_metadata["storage_path"], object_name)
            self.assertEqual(persisted_metadata["metadata"]["object_name"], object_name)
            stored_package = self.main.object_storage.get(object_name)
            self.assertTrue(stored_package)
            self.assertFalse(stored_package.startswith(b"%PDF"))
            self.assertTrue(self.main.security.verify_package(
                stored_package, persisted_metadata["metadata"]
            )["valid"])
            with connect_database() as conn:
                status = conn.execute(
                    "SELECT status FROM generated_papers WHERE paper_id=%s", (paper_id,)
                ).fetchone()
            self.assertEqual(status[0], "SECURED")
        finally:
            if prior_current_user is None:
                self.main.app.dependency_overrides.pop(self.main.get_current_user, None)
            else:
                self.main.app.dependency_overrides[self.main.get_current_user] = prior_current_user
            # Remove only records and the encrypted object created by this unique fixture.
            try:
                self.main.object_storage.delete(object_name)
                with connect_database() as conn:
                    conn.execute("DELETE FROM secure_papers WHERE paper_id=%s", (paper_id,))
                    conn.execute("DELETE FROM generated_papers WHERE paper_id=%s", (paper_id,))
                    conn.execute("DELETE FROM question_classification_attempts WHERE bank_id=%s", (bank_id,))
                    conn.execute("DELETE FROM question_bank_questions WHERE bank_id=%s", (bank_id,))
                    conn.execute("DELETE FROM question_banks WHERE bank_id=%s", (bank_id,))
                    conn.commit()
            except Exception:
                # Do not hide assertion/test failures if fixture cleanup also fails.
                raise

    def test_upload_generate_retrieve_after_backend_restart(self):
        from app.services.database import connect_database
        from app.services.auth import create_access_token
        import pymupdf as fitz

        fixture_user = {"sub": "0", "username": "local-db-integration", "role": "CONTROLLER", "center_id": None}
        self.main.app.dependency_overrides[self.main.require_master_admin] = lambda: fixture_user
        self.main.app.dependency_overrides[self.main.get_current_user] = lambda: fixture_user
        original_classifier = self.main.bloom_classifier
        original_audit = self.main.audit.record
        self.main.audit.record = lambda _event: {"recorded": False, "mode": "integration-test"}

        class DeterministicClassifier:
            async def classify_question(self, question):
                level = "Apply" if "Calculate" in question["text"] else "Understand"
                scores = {item: (0.97 if item == level else 0.006) for item in
                          ("Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create")}
                return {
                    "status": "APPROVED",
                    "classification": {"bloom_level": level, "confidence": 0.97, "scores": scores,
                                        "explanation": "Deterministic local integration fixture classification.", "evidence": ["Explain how" if "Explain" in question["text"] else "Calculate"]},
                    "verification": {"status": "AGREED", "bloom_level": level, "confidence": 0.97},
                    "validation": {"decision": "AUTO_APPROVED", "verified": True},
                    "hold_reason": None,
                    "attempts": [{"type": "CLASSIFIER", "number": 1,
                                  "model": "local-integration-fixture",
                                  "result": {"evidence": question["text"]},
                                  "validation_errors": []}], "events": [],
                    "classifier_model": "local-integration-fixture", "verifier_model": None,
                }

        self.main.bloom_classifier = DeterministicClassifier()

        bank_id = paper_id = None
        bank_ids = []
        source_paths = []
        fixture_filename = f"suraksh-integration-{uuid4().hex}.pptx"
        fixture_pdf_filename = f"suraksh-integration-{uuid4().hex}.pdf"
        server_processes = []
        try:
            presentation = self.__class__.Presentation()
            slide = presentation.slides.add_slide(presentation.slide_layouts[6])
            box = slide.shapes.add_textbox(100, 100, 8000000, 6000000)
            box.text = (
                "Unit 1: Algebra\n"
                "1. Explain how a linear equation is solved.\n"
                "2. Calculate x when 2x + 4 = 10.\n"
                "Unit 2: Geometry\n"
                "3. Explain why the angles of a triangle sum to 180 degrees.\n"
                "4. Calculate the area of a triangle with base 8 and height 5."
            )
            with tempfile.NamedTemporaryFile(suffix=".pptx") as input_file:
                presentation.save(input_file.name)
                input_file.seek(0)
                pptx_bytes = input_file.read()
                with self.TestClient(self.main.app, client=("127.0.0.1", 54322)) as client:
                    upload = client.post(
                        "/api/question-bank/upload",
                        files={"file": (fixture_filename, pptx_bytes, "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
                    )
            self.assertEqual(upload.status_code, 200, upload.text)
            bank = upload.json()
            bank_id = bank["bank_id"]
            self.assertEqual(bank["question_count"], 4)
            self.assertEqual(bank["status"], "COMPLETE")
            self.assertEqual({q["topic"] for q in bank["questions"]}, {"Algebra", "Geometry"})
            self.assertEqual(bank["approved_count"], 4)
            self.assertEqual(bank["held_count"], 0)
            self.assertTrue(all(q["classification_status"] == "APPROVED" for q in bank["questions"]))
            self.assertTrue(all(q["validation_result"]["decision"] == "AUTO_APPROVED" for q in bank["questions"]))
            bank_ids.append(bank["bank_id"])

            pdf_document = fitz.open()
            pdf_page = pdf_document.new_page()
            pdf_page.insert_text((72, 72),
                "Chapter 1: Chemistry\n"
                "1. Explain how matter changes state.\n"
                "2. Calculate the mass from the given measurements.")
            pdf_bytes = pdf_document.tobytes()
            pdf_document.close()
            with self.TestClient(self.main.app, client=("127.0.0.1", 54325)) as client:
                pdf_upload = client.post(
                    "/api/question-bank/upload",
                    files={"file": (fixture_pdf_filename, pdf_bytes, "application/pdf")},
                )
            self.assertEqual(pdf_upload.status_code, 200, pdf_upload.text)
            pdf_bank = pdf_upload.json()
            self.assertEqual(pdf_bank["question_count"], 2)
            self.assertEqual(pdf_bank["status"], "COMPLETE")
            self.assertEqual({q["topic"] for q in pdf_bank["questions"]}, {"Chemistry"})
            self.assertTrue(all(q["classification_status"] == "APPROVED" for q in pdf_bank["questions"]))
            bank_ids.append(pdf_bank["bank_id"])

            with self.TestClient(self.main.app) as client:
                questions_response = client.get(f"/api/question-bank/{bank_id}/questions")
            self.assertEqual(questions_response.status_code, 200, questions_response.text)
            self.assertTrue(any("linear equation" in q["text"] for q in questions_response.json()["questions"]))

            with self.TestClient(self.main.app) as client:
                pptx_source = client.get(f"/api/question-bank/{bank_id}/source")
                pdf_source = client.get(f"/api/question-bank/{pdf_bank['bank_id']}/source")
            self.assertEqual(pptx_source.status_code, 200, pptx_source.text)
            self.assertEqual(pdf_source.status_code, 200, pdf_source.text)
            self.assertEqual(hashlib.sha256(pptx_source.content).hexdigest(), hashlib.sha256(pptx_bytes).hexdigest())
            self.assertEqual(hashlib.sha256(pdf_source.content).hexdigest(), hashlib.sha256(pdf_bytes).hexdigest())
            self.assertIn("no-store", pptx_source.headers["cache-control"])

            request_payload = {
                "bank_id": bank_id,
                "number_of_questions": 2,
                "exam_name": "Local Persistence Integration",
                "topics": ["Algebra", "Geometry"],
                "bloom_distribution": {"Understand": 1, "Apply": 1},
            }
            with self.TestClient(self.main.app) as client:
                generated = client.post("/api/exam/generate", json=request_payload)
            self.assertEqual(generated.status_code, 200, generated.text)
            result = generated.json()
            paper_id = result["paper_id"]
            self.assertEqual(result["question_count"], 2)
            self.assertEqual({q["bloom_level"] for q in result["questions"]}, {"Understand", "Apply"})
            selected_ids = {q["question_id"] for q in result["questions"]}
            self.assertEqual(len(selected_ids), 2)

            # Persist and retrieve a secure PDF envelope at its original key version.
            secure_pdf_plaintext = b"%PDF-1.7\nlocal encrypted-paper persistence fixture"
            secure_package, secure_metadata = self.main.security.secure_pdf(
                secure_pdf_plaintext, paper_id, {"exam_name": "crypto-fixture", "question_count": 1,
                                                  "source_numbers": [1]}
            )
            secure_metadata.update({"storage_reference": "local://integration/crypto-fixture",
                                    "object_name": "integration/crypto-fixture.bin"})
            self.main.metadata_store.save(paper_id, "crypto-fixture", 1, [1],
                                          "integration/crypto-fixture.bin", secure_metadata)
            stored_secure_metadata = self.main.metadata_store.get(paper_id)["metadata"]
            self.assertEqual(self.main.security.decrypt_pdf(secure_package, stored_secure_metadata),
                             secure_pdf_plaintext)
            self.assertTrue(self.main.security.verify_package(secure_package, stored_secure_metadata)["valid"])

            with self.TestClient(self.main.app) as client:
                retrieved = client.get(f"/api/exam/generated-papers/{paper_id}")
            self.assertEqual(retrieved.status_code, 200, retrieved.text)
            record = retrieved.json()
            self.assertEqual(record["blueprint"]["number_of_questions"], 2)
            self.assertEqual(record["blueprint"]["topics"], ["Algebra", "Geometry"])
            self.assertEqual(
                {level: count for level, count in record["blueprint"]["bloom_distribution"].items() if count},
                {"Understand": 1, "Apply": 1},
            )
            self.assertEqual(sum(record["blueprint"]["bloom_distribution"].values()), 2)
            self.assertEqual(record["blueprint"]["total_marks"], None)
            self.assertEqual(set(record["selected_question_ids"]), selected_ids)

            with connect_database() as conn:
                source_rows = conn.execute(
                    "SELECT source_path, source_security_metadata FROM question_banks WHERE bank_id = ANY(%s)", (bank_ids,)
                ).fetchall()
                source_paths = [row[0] for row in source_rows]
                self.assertTrue(all(str(row[0]).startswith("local://encrypted-papers/question-banks/") for row in source_rows))
                self.assertTrue(all(isinstance(row[1], dict) and "encrypted_aes_key" in row[1] for row in source_rows))
                self.assertTrue(all("data_key" not in json.dumps(row[1]).lower() for row in source_rows))
                for bank_source_path, _metadata in source_rows:
                    encrypted_source = self.main.object_storage.get_reference(bank_source_path)
                    self.assertNotIn(b"Unit 1: Algebra", encrypted_source)
                question_rows = conn.execute(
                    """SELECT question_text, formatted, confidence_scores, explanation, evidence,
                              validation_result, content_ciphertext, content_security_metadata
                       FROM question_bank_questions WHERE bank_id = ANY(%s)""", (bank_ids,)
                ).fetchall()
                self.assertTrue(question_rows)
                self.assertTrue(all(row[0] == "" and row[1] == {} and row[2] == {} and row[3] is None
                                    and row[4] == [] and row[5] == {} for row in question_rows))
                self.assertTrue(all(row[6] is not None and isinstance(row[7], dict)
                                    and "encrypted_aes_key" in row[7] for row in question_rows))
                attempt_rows = conn.execute(
                    """SELECT result, validation_errors, error, result_ciphertext,
                              result_record_id, result_security_metadata
                       FROM question_classification_attempts WHERE bank_id = ANY(%s)""", (bank_ids,)
                ).fetchall()
                self.assertTrue(attempt_rows)
                self.assertTrue(all(row[0] is None and row[1] == [] and row[2] is None
                                    and row[3] is not None and row[4] and isinstance(row[5], dict)
                                    for row in attempt_rows))

            local_actor_hash = hashlib.sha256(b"local-db-integration").hexdigest()
            token = create_access_token(0, "local-db-integration", "CONTROLLER",
                auth_ip_hash=self.main.auth_ip_hash("127.0.0.1"), actor_hash=local_actor_hash, risk_level="low")
            authorization = {"Authorization": f"Bearer {token}"}
            for restart_number in range(2):
                port = self._free_port()
                startup_log = tempfile.TemporaryFile(mode="w+b")
                # A cold Python import of the full PDF/numerical dependency
                # stack can exceed ten minutes on development hosts. Launch a
                # fresh backend-serving PID from the loaded app, then replace
                # its persistent stores and clear its question-bank cache.
                self.main.app.dependency_overrides.clear()
                self.main.question_banks.clear()
                self.main.question_bank_store = self.main.QuestionBankStore(content_crypto=self.main.security)
                self.main.paper_store = self.main.GeneratedPaperStore(content_crypto=self.main.security)
                process = multiprocessing.get_context("fork").Process(
                    target=self._serve_test_backend,
                    args=(self.main.app, port, startup_log.fileno()),
                )
                process.start()
                server_processes.append(process)
                try:
                    base_url = f"http://127.0.0.1:{port}"
                    self._wait_for_backend_health(base_url, process, startup_log)
                    response = self._get_json(
                        f"{base_url}/api/exam/generated-papers/{paper_id}", authorization
                    )
                    self.assertEqual(response["paper_id"], paper_id)
                    self.assertEqual(response["blueprint"], record["blueprint"])
                    self.assertEqual(set(response["selected_question_ids"]), selected_ids)
                    self.assertEqual({q["bloom_level"] for q in response["questions"]}, {"Understand", "Apply"})
                finally:
                    try:
                        if process.pid is not None and process.is_alive():
                            process.terminate()
                        if process.pid is not None:
                            process.join(timeout=15)
                        if process.pid is not None and process.is_alive():
                            process.kill()
                            process.join(timeout=5)
                        if process in server_processes:
                            server_processes.remove(process)
                        self._assert_port_released(port)
                    finally:
                        startup_log.close()
                        if process.pid is not None:
                            process.close()

        finally:
            for process in server_processes:
                if process.pid is not None and process.is_alive():
                    process.terminate()
                if process.pid is not None:
                    process.join(timeout=15)
                if process.pid is not None and process.is_alive():
                    process.kill()
                    process.join(timeout=5)
            self.main.audit.record = original_audit
            self.main.bloom_classifier = original_classifier
            self.main.app.dependency_overrides.pop(self.main.require_master_admin, None)
            self.main.app.dependency_overrides.pop(self.main.get_current_user, None)
            with connect_database() as conn:
                own_banks = conn.execute(
                    "SELECT bank_id, source_path FROM question_banks WHERE filename = ANY(%s)",
                    ([fixture_filename, fixture_pdf_filename],),
                ).fetchall()
                for own_bank_id, own_source_path in own_banks:
                    if own_bank_id not in bank_ids:
                        bank_ids.append(own_bank_id)
                    if own_source_path not in source_paths:
                        source_paths.append(own_source_path)
                if paper_id:
                    conn.execute("DELETE FROM secure_papers WHERE paper_id=%s", (paper_id,))
                    conn.execute("DELETE FROM generated_papers WHERE paper_id=%s", (paper_id,))
                for fixture_bank_id in bank_ids:
                    conn.execute("DELETE FROM question_classification_attempts WHERE bank_id=%s", (fixture_bank_id,))
                    conn.execute("DELETE FROM question_bank_questions WHERE bank_id=%s", (fixture_bank_id,))
                    conn.execute("DELETE FROM question_banks WHERE bank_id=%s", (fixture_bank_id,))
                conn.commit()
            for source_path in source_paths:
                if source_path.startswith("local://"):
                    try:
                        self.main.object_storage.delete(source_path.split("/encrypted-papers/", 1)[1])
                    except (ValueError, IndexError):
                        pass

    def test_upload_hold_remains_ineligible_and_manual_routes_are_absent(self):
        from app.services.database import connect_database
        from pptx import Presentation

        actor = {"sub": "0", "username": "local-held-classification-fixture", "role": "CONTROLLER", "center_id": None}
        self.main.app.dependency_overrides[self.main.require_master_admin] = lambda: actor
        original_classifier = self.main.bloom_classifier
        original_audit = self.main.audit.record

        class HeldClassifier:
            async def classify_question(self, _question):
                return {"status": "HELD", "classification": {}, "verification": {},
                        "validation": {"decision": "HELD", "verified": False},
                        "hold_reason": "Automatic classification could not be completed.", "attempts": [], "events": [],
                        "classifier_model": None, "verifier_model": None}

        self.main.bloom_classifier = HeldClassifier()
        self.main.audit.record = lambda _event: {"recorded": False, "mode": "integration-test"}
        filename = f"suraksh-held-classification-{uuid4().hex}.pptx"
        bank_id = None
        source_path = None
        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        box = slide.shapes.add_textbox(100, 100, 8000000, 6000000)
        box.text = "Unit 1: Algebra\n1. Explain how a linear equation is solved."
        with tempfile.NamedTemporaryFile(suffix=".pptx") as temporary:
            presentation.save(temporary.name)
            temporary.seek(0)
            content = temporary.read()
        try:
            with patch.object(self.main.audit, "record_local"):
                with self.TestClient(self.main.app) as client:
                    uploaded = client.post("/api/question-bank/upload",
                        files={"file": (filename, content,
                                "application/vnd.openxmlformats-officedocument.presentationml.presentation")})
                    self.assertEqual(uploaded.status_code, 200, uploaded.text)
                    result = uploaded.json()
                    bank_id = result["bank_id"]
                    question = result["questions"][0]
                    self.assertEqual(question["classification_status"], "HELD")
                    self.assertFalse(question["validation_result"]["verified"])
                    generated = client.post("/api/exam/generate", json={
                        "bank_id": bank_id, "number_of_questions": 1,
                        "exam_name": "Held question integration", "topics": ["Algebra"],
                        "bloom_distribution": {"Understand": 1},
                    })
                    self.assertEqual(generated.status_code, 400)
                    removed = client.post(
                        f"/api/question-bank/{bank_id}/questions/{question['question_id']}/review-approve", json={})
                    self.assertEqual(removed.status_code, 404)
            with connect_database() as conn:
                status = conn.execute(
                    "SELECT classification_status FROM question_bank_questions WHERE bank_id=%s AND question_id=%s",
                    (bank_id, question["question_id"]),
                ).fetchone()[0]
                self.assertEqual(status, "HELD")
                source_path = conn.execute("SELECT source_path FROM question_banks WHERE bank_id=%s", (bank_id,)).fetchone()[0]
        finally:
            self.main.bloom_classifier = original_classifier
            self.main.audit.record = original_audit
            self.main.app.dependency_overrides.pop(self.main.require_master_admin, None)
            if bank_id:
                self.main.question_banks.pop(bank_id, None)
                with connect_database() as conn:
                    conn.execute("DELETE FROM question_classification_attempts WHERE bank_id=%s", (bank_id,))
                    conn.execute("DELETE FROM question_bank_questions WHERE bank_id=%s", (bank_id,))
                    conn.execute("DELETE FROM question_banks WHERE bank_id=%s", (bank_id,))
                    conn.commit()
                if source_path and source_path.startswith("local://"):
                    self.main.object_storage.delete(source_path.split("/encrypted-papers/", 1)[1])

    def test_owned_question_bank_delete_cascades_classifications_and_removes_source(self):
        from app.services.database import connect_database

        suffix = uuid4().hex
        bank_id = f"delete-bank-{suffix}"
        question_id = f"delete-question-{suffix}"
        paper_id = f"delete-blocking-paper-{suffix}"
        object_name = f"question-banks/{bank_id}.pdf.enc"
        source_path = None
        prior_current_user = self.main.app.dependency_overrides.get(self.main.get_current_user)
        prior_audit = self.main.audit.record_local
        with connect_database() as conn:
            center = conn.execute(
                "SELECT id FROM exam_centers WHERE is_active=TRUE ORDER BY id LIMIT 1"
            ).fetchone()
        if center is None:
            self.skipTest("No active development center is available for the deletion fixture.")
        center_id = center[0]
        actor = {"sub": "delete-fixture", "username": "delete-fixture",
                 "role": "MASTER_CENTER", "center_id": center_id}
        original_source = b"synthetic encrypted-source fixture"
        encrypted_source, source_metadata = self.main.security.encrypt_source_file(
            original_source, bank_id, hashlib.sha256(original_source).hexdigest()
        )
        source_path = self.main.object_storage.put(
            object_name, encrypted_source, content_type="application/vnd.suraksh.encrypted-source"
        )
        self.main.question_bank_store.create_bank(
            bank_id=bank_id, owner_center_id=center_id, filename=f"{bank_id}.pdf",
            source_path=source_path, source_sha256=hashlib.sha256(original_source).hexdigest(),
            source_security_metadata=source_metadata,
            questions=[{"question_id": question_id, "source_number": 1,
                        "text": "Synthetic deletion fixture.", "topic": "Testing",
                        "topic_status": "HEADING"}],
        )
        self.main.question_bank_store.save_classification(bank_id, question_id, {
            "status": "HELD", "classification": {}, "verification": {},
            "validation": {"decision": "HELD", "verified": False},
            "hold_reason": "Synthetic test fixture.",
            "attempts": [{"type": "CLASSIFIER", "number": 1, "model": "test-model",
                          "result": {"bloom_level": "Understand"}, "validation_errors": []}],
            "events": [],
        })
        self.main.paper_store.create(
            paper_id, bank_id, center_id, "Deletion blocker fixture",
            {"number_of_questions": 1, "topics": ["Testing"], "bloom_distribution": {"Understand": 1}},
            [{"question_id": question_id}],
        )
        self.main.app.dependency_overrides[self.main.get_current_user] = lambda: actor
        self.main.audit.record_local = lambda _event: {"recorded": True, "mode": "test"}
        try:
            with self.TestClient(self.main.app) as client:
                blocked = client.delete(f"/api/question-bank/{bank_id}")
                self.assertEqual(blocked.status_code, 409, blocked.text)
                self.assertEqual(self.main.object_storage.get_reference(source_path), encrypted_source)
                with connect_database() as conn:
                    self.assertEqual(conn.execute(
                        "SELECT COUNT(*) FROM question_bank_questions WHERE bank_id=%s", (bank_id,)
                    ).fetchone()[0], 1)
                    conn.execute("DELETE FROM generated_papers WHERE paper_id=%s", (paper_id,))
                    conn.commit()

                deleted = client.delete(f"/api/question-bank/{bank_id}")
                self.assertEqual(deleted.status_code, 200, deleted.text)
                self.assertTrue(deleted.json()["deleted"])
            with connect_database() as conn:
                self.assertEqual(conn.execute(
                    "SELECT COUNT(*) FROM question_banks WHERE bank_id=%s", (bank_id,)
                ).fetchone()[0], 0)
                self.assertEqual(conn.execute(
                    "SELECT COUNT(*) FROM question_bank_questions WHERE bank_id=%s", (bank_id,)
                ).fetchone()[0], 0)
                self.assertEqual(conn.execute(
                    "SELECT COUNT(*) FROM question_classification_attempts WHERE bank_id=%s", (bank_id,)
                ).fetchone()[0], 0)
            with self.assertRaises(FileNotFoundError):
                self.main.object_storage.get_reference(source_path)
        finally:
            self.main.audit.record_local = prior_audit
            if prior_current_user is None:
                self.main.app.dependency_overrides.pop(self.main.get_current_user, None)
            else:
                self.main.app.dependency_overrides[self.main.get_current_user] = prior_current_user
            self.main.question_banks.pop(bank_id, None)
            with connect_database() as conn:
                conn.execute("DELETE FROM generated_papers WHERE paper_id=%s", (paper_id,))
                conn.execute("DELETE FROM question_classification_attempts WHERE bank_id=%s", (bank_id,))
                conn.execute("DELETE FROM question_bank_questions WHERE bank_id=%s", (bank_id,))
                conn.execute("DELETE FROM question_banks WHERE bank_id=%s", (bank_id,))
                conn.commit()
            if source_path:
                self.main.object_storage.delete(object_name)

    def test_existing_master_and_center_question_bank_isolation_without_content_mutation(self):
        """Exercise real local DB owner scopes without returning or printing question text."""
        from app.services.database import connect_database

        with connect_database() as conn:
            master_centers = [row[0] for row in conn.execute(
                "SELECT DISTINCT center_id FROM users WHERE role='MASTER_CENTER' AND center_id IS NOT NULL ORDER BY center_id"
            ).fetchall()]
            bank_owners = conn.execute(
                "SELECT bank_id, owner_center_id FROM question_banks WHERE owner_center_id IS NOT NULL ORDER BY bank_id"
            ).fetchall()
        if len(master_centers) < 2 or len({row[1] for row in bank_owners}) < 2:
            self.skipTest("Local database does not contain two master centers and two bank-owner centers.")

        with self.TestClient(self.main.app) as client:
            for center_id in master_centers[:2]:
                self.main.app.dependency_overrides[self.main.get_current_user] = lambda c=center_id: {
                    "sub": "isolation-fixture", "username": "", "role": "MASTER_CENTER", "center_id": c}
                with patch.object(self.main, "ensure_question_bank_schema"):
                    listed = client.get("/api/question-bank")
                self.assertEqual(listed.status_code, 200, listed.text)
                self.assertTrue(all(item["owner_center_id"] == center_id for item in listed.json()["banks"]))
                self.assertIn("no-store", listed.headers["cache-control"])
                for bank_id, owner_center_id in bank_owners:
                    if owner_center_id != center_id:
                        with patch.object(self.main, "ensure_question_bank_schema"):
                            denied = client.get(f"/api/question-bank/{bank_id}/questions")
                        self.assertEqual(denied.status_code, 403)
                        self.assertNotIn("questions", denied.json())
        self.main.app.dependency_overrides.clear()

    def test_explicit_legacy_content_migration_encrypts_question_and_attempt_payloads(self):
        from app.services.database import connect_database
        from app.migrate_question_bank_content import inspect, migrate

        bank_id = f"legacy-content-{uuid4().hex}"
        question_id = f"legacy-question-{uuid4().hex}"
        question_text = "Explain this migration-only fixture question."
        attempt_text = "private classification evidence fixture"
        try:
            with connect_database() as conn:
                conn.execute(
                    """INSERT INTO question_banks
                       (bank_id, owner_center_id, filename, source_path, source_sha256, question_count)
                       VALUES (%s, NULL, %s, %s, %s, 1)""",
                    (bank_id, "legacy-fixture.pdf", "legacy-fixture-only", "a" * 64),
                )
                conn.execute(
                    """INSERT INTO question_bank_questions
                       (question_id, bank_id, ordinal, source_number, question_text, formatted, topic)
                       VALUES (%s, %s, 1, 1, %s, %s::jsonb, 'Test topic')""",
                    (question_id, bank_id, question_text,
                     json.dumps({"question": question_text, "options": [{"text": attempt_text}]})),
                )
                conn.execute(
                    """INSERT INTO question_classification_attempts
                       (bank_id, question_id, attempt_type, attempt_number, result, validation_errors, error)
                       VALUES (%s, %s, 'CLASSIFIER', 1, %s::jsonb, %s::jsonb, %s)""",
                    (bank_id, question_id, json.dumps({"evidence": attempt_text}),
                     json.dumps([attempt_text]), attempt_text),
                )
                conn.commit()

            before = inspect([bank_id])
            self.assertEqual(before["question_legacy"], 1)
            self.assertEqual(before["attempt_legacy"], 1)
            self.assertEqual(inspect([bank_id])["question_encrypted"], 0)  # dry-run did not write

            changed = migrate(self.main.security, [bank_id])
            self.assertEqual(changed, {"questions_migrated": 1, "attempts_migrated": 1})
            after = inspect([bank_id])
            self.assertEqual(after["question_encrypted"], 1)
            self.assertEqual(after["attempt_encrypted"], 1)
            with connect_database() as conn:
                q = conn.execute(
                    """SELECT question_text, formatted, explanation, evidence, content_ciphertext,
                              content_security_metadata FROM question_bank_questions WHERE question_id=%s""",
                    (question_id,),
                ).fetchone()
                attempt = conn.execute(
                    """SELECT result, validation_errors, error, result_record_id, result_ciphertext,
                              result_security_metadata FROM question_classification_attempts WHERE question_id=%s""",
                    (question_id,),
                ).fetchone()
            self.assertEqual(q[:4], ("", {}, None, []))
            self.assertNotIn(question_text.encode(), bytes(q[4]))
            decrypted_q = self.main.security.decrypt_database_content(
                bytes(q[4]), f"question:{bank_id}:{question_id}", q[5])
            self.assertEqual(decrypted_q["text"], question_text)
            self.assertEqual(attempt[:3], (None, [], None))
            self.assertNotIn(attempt_text.encode(), bytes(attempt[4]))
            decrypted_attempt = self.main.security.decrypt_database_content(
                bytes(attempt[4]), f"attempt:{attempt[3]}", attempt[5])
            self.assertEqual(decrypted_attempt["result"]["evidence"], attempt_text)
        finally:
            with connect_database() as conn:
                conn.execute("DELETE FROM question_classification_attempts WHERE bank_id=%s", (bank_id,))
                conn.execute("DELETE FROM question_bank_questions WHERE bank_id=%s", (bank_id,))
                conn.execute("DELETE FROM question_banks WHERE bank_id=%s", (bank_id,))
                conn.commit()

    def test_login_risk_events_and_temporary_lockout_persist_in_local_postgresql(self):
        from app.services.database import connect_database
        from app.services.auth import hash_password

        username = f"risk-integration-{uuid4().hex}"
        actor_hash = hashlib.sha256(username.casefold().encode("utf-8")).hexdigest()
        user_id = None
        with connect_database() as conn:
            user_id = conn.execute(
                """INSERT INTO users (username, password_hash, role, center_id, is_active, face_embedding)
                   VALUES (%s, %s, 'CONTROLLER', NULL, TRUE, %s::jsonb) RETURNING id""",
                (username, hash_password("Local-only-test-password"), json.dumps([0.0] * 128)),
            ).fetchone()[0]
            conn.commit()

        client = self.TestClient(self.main.app, client=("127.0.0.1", 54323))
        original_liveness = self.main.check_liveness
        original_encode = self.main.encode_face
        original_compare = self.main.compare_faces
        try:
            with patch.object(self.main.audit, "record_local"), \
                 patch.object(self.main, "check_liveness", return_value={"live": True, "movement_score": 5.0}), \
                 patch.object(self.main, "encode_face", return_value=[0.0] * 128), \
                 patch.object(self.main, "compare_faces", return_value={"matched": True, "distance": 0.1}):
                failed = client.post("/api/auth/login", json={"username": username, "password": "wrong"})
                self.assertEqual(failed.status_code, 401)
                login = client.post("/api/auth/login", json={"username": username, "password": "Local-only-test-password"})
                self.assertEqual(login.status_code, 200, login.text)
                preauth = login.json()["pre_auth_token"]
                face_headers = {"Authorization": f"Bearer {preauth}"}
                liveness = client.post("/api/face/liveness", headers=face_headers,
                    files=[("files", (f"frame-{i}.jpg", b"mock-camera-frame", "image/jpeg")) for i in range(3)])
                self.assertEqual(liveness.status_code, 200, liveness.text)
                verified = client.post("/api/face/verify", headers=face_headers,
                    files={"file": ("face.jpg", b"mock-camera-frame", "image/jpeg")})
                self.assertEqual(verified.status_code, 200, verified.text)
                access = verified.json()["access_token"]
                self.assertEqual(client.get("/api/auth/me", headers={"Authorization": f"Bearer {access}"}).status_code, 200)
                with connect_database() as conn:
                    rows = conn.execute(
                        """SELECT outcome, risk_score, risk_level, trusted_location_hash
                           FROM login_risk_events WHERE actor_hash=%s ORDER BY event_id""",
                        (actor_hash,),
                    ).fetchall()
                self.assertEqual([row[0] for row in rows], ["FAILURE", "SUCCESS"])
                self.assertEqual(rows[-1][1:3], (12, "low"))
                self.assertIsNone(rows[-1][3])
        finally:
            self.main.check_liveness = original_liveness
            self.main.encode_face = original_encode
            self.main.compare_faces = original_compare
            with connect_database() as conn:
                conn.execute("DELETE FROM login_risk_events WHERE actor_hash=%s", (actor_hash,))
                conn.execute("DELETE FROM login_risk_locks WHERE actor_hash=%s", (actor_hash,))
                bucket_hashes = [self._rate_bucket(actor_hash, "127.0.0.1")]
                bucket_hashes.extend((self._rate_bucket(f"liveness:{user_id}", "127.0.0.1"),
                                      self._rate_bucket(f"verify:{user_id}", "127.0.0.1")))
                conn.execute("DELETE FROM auth_rate_limit_buckets WHERE bucket_hash = ANY(%s)", (bucket_hashes,))
                conn.execute("DELETE FROM users WHERE id=%s", (user_id,))
                conn.commit()

    def test_high_risk_lockout_expires_and_allows_recovery(self):
        from app.services.database import connect_database

        username = f"risk-lockout-{uuid4().hex}"
        actor_hash = hashlib.sha256(username.casefold().encode("utf-8")).hexdigest()
        user_id = None
        with connect_database() as conn:
            user_id = conn.execute(
                "INSERT INTO users (username, password_hash, role, center_id, is_active) VALUES (%s, 'test-hash', 'CONTROLLER', NULL, TRUE) RETURNING id",
                (username,),
            ).fetchone()[0]
            conn.commit()

        client = self.TestClient(self.main.app, client=("127.0.0.1", 54324))
        try:
            with patch.object(self.main.audit, "record_local"), \
                 patch.object(self.main, "verify_password", side_effect=lambda password, _stored: password == "correct"):
                for _ in range(5):
                    failed = client.post("/api/auth/login", json={"username": username, "password": "wrong"})
                    self.assertEqual(failed.status_code, 401)
                blocked = client.post("/api/auth/login", json={"username": username, "password": "correct"})
                self.assertEqual(blocked.status_code, 429)
                with connect_database() as conn:
                    lock = conn.execute("SELECT locked_until, risk_level FROM login_risk_locks WHERE actor_hash=%s", (actor_hash,)).fetchone()
                self.assertIsNotNone(lock)
                self.assertEqual(lock[1], "HIGH")

                # Advance only this fixture's lock and attempts to emulate expiry.
                with connect_database() as conn:
                    conn.execute("UPDATE login_risk_locks SET locked_until=NOW()-INTERVAL '1 second' WHERE actor_hash=%s", (actor_hash,))
                    conn.execute("UPDATE login_risk_events SET created_at=NOW()-INTERVAL '16 minutes' WHERE actor_hash=%s", (actor_hash,))
                    conn.commit()
                recovered = client.post("/api/auth/login", json={"username": username, "password": "correct"})
                self.assertEqual(recovered.status_code, 200, recovered.text)
                self.assertEqual(recovered.json()["user"]["risk_level"], "low")
        finally:
            with connect_database() as conn:
                conn.execute("DELETE FROM login_risk_events WHERE actor_hash=%s", (actor_hash,))
                conn.execute("DELETE FROM login_risk_locks WHERE actor_hash=%s", (actor_hash,))
                conn.execute("DELETE FROM auth_rate_limit_buckets WHERE bucket_hash=%s", (self._rate_bucket(actor_hash, "127.0.0.1"),))
                conn.execute("DELETE FROM users WHERE id=%s", (user_id,))
                conn.commit()

    def test_postgresql_rate_limit_is_shared_across_limiter_instances(self):
        from app.services.database import connect_database
        from app.services.rate_limit import DatabaseSlidingWindowRateLimiter

        bucket_hash = hashlib.sha256(f"integration-rate-limit-{uuid4().hex}".encode()).hexdigest()
        first_worker = DatabaseSlidingWindowRateLimiter()
        second_worker = DatabaseSlidingWindowRateLimiter()
        try:
            self.assertTrue(first_worker.allow(bucket_hash, 2, 60))
            self.assertTrue(second_worker.allow(bucket_hash, 2, 60))
            self.assertFalse(first_worker.allow(bucket_hash, 2, 60))
        finally:
            with connect_database() as conn:
                conn.execute("DELETE FROM auth_rate_limit_buckets WHERE bucket_hash=%s", (bucket_hash,))
                conn.commit()

    def test_identical_source_can_create_independent_same_and_cross_center_banks(self):
        """Identical PDFs create separately owned banks for any center."""
        from app.services.database import connect_database

        source_hash = hashlib.sha256(f"duplicate-race-{uuid4().hex}".encode()).hexdigest()
        center_ids = []
        with connect_database() as conn:
            center_ids = [int(row[0]) for row in conn.execute(
                "SELECT id FROM exam_centers ORDER BY id LIMIT 2").fetchall()]
        if not center_ids:
            self.skipTest("No local development centers are available for an ownership-scoped fixture.")
        owner_center_id = center_ids[0]
        bank_ids = [uuid4().hex, uuid4().hex]
        barrier = Barrier(2)

        def create(index):
            barrier.wait(timeout=10)
            return self.main.question_bank_store.create_bank(
                bank_id=bank_ids[index], owner_center_id=owner_center_id,
                filename="concurrent-duplicate-fixture.pdf",
                source_path="local://integration-test/encrypted-fixture",
                source_sha256=source_hash, questions=[])

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(create, index) for index in range(2)]
                for future in futures:
                    future.result(timeout=30)
            with connect_database() as conn:
                rows = conn.execute(
                    "SELECT bank_id, owner_center_id FROM question_banks WHERE source_sha256=%s",
                    (source_hash,)).fetchall()
            self.assertEqual(len(rows), 2)
            self.assertEqual({str(row[0]) for row in rows}, set(bank_ids))
            self.assertEqual({int(row[1]) for row in rows}, {owner_center_id})

            if len(center_ids) > 1:
                cross_bank_id = uuid4().hex
                bank_ids.append(cross_bank_id)
                self.main.question_bank_store.create_bank(
                    bank_id=cross_bank_id, owner_center_id=center_ids[1],
                    filename="cross-center-fixture.pdf",
                    source_path="local://integration-test/encrypted-fixture-copy",
                    source_sha256=source_hash, questions=[])
                with connect_database() as conn:
                    owners = conn.execute(
                        "SELECT owner_center_id FROM question_banks WHERE source_sha256=%s ORDER BY owner_center_id",
                        (source_hash,)).fetchall()
                self.assertEqual(sorted(int(row[0]) for row in owners), sorted(center_ids))
        finally:
            with connect_database() as conn:
                conn.execute("DELETE FROM question_banks WHERE bank_id = ANY(%s)", (bank_ids,))
                conn.commit()

    def test_master_center_registration_persists_hashed_password_and_mocked_face_after_local_db_commit(self):
        """Real local DB transaction; camera/liveness is intentionally mocked."""
        from app.services.database import connect_database
        from app.services.auth import verify_password

        suffix = uuid4().hex[:12].upper()
        center_code = f"T{suffix}"
        username = f"integration-master-{suffix.lower()}"
        password = f"fixture-{uuid4().hex}"
        embedding = [round(index / 1000, 3) for index in range(128)]
        try:
            with patch.object(self.main, "check_liveness", return_value={"live": True, "movement_score": 3.0}), \
                 patch.object(self.main, "encode_face", return_value=embedding), \
                 patch.object(self.main.audit, "record"):
                with self.TestClient(self.main.app, raise_server_exceptions=False) as client:
                    response = client.post("/api/auth/center-registration-requests", data={
                        "name": f"Integration Center {suffix}", "code": center_code,
                        "username": username, "password": password,
                        "center_type": "MASTER_CENTER",
                    }, files=[("files", (f"fixture-frame-{index}.jpg", b"opaque integration frame", "image/jpeg"))
                             for index in range(3)])
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["status"], "APPROVED")
            with connect_database() as conn:
                row = conn.execute(
                    """SELECT ec.id, ec.is_active, u.id, u.role, u.is_active,
                              u.password_hash, u.face_embedding
                       FROM exam_centers ec JOIN users u ON u.center_id=ec.id
                       WHERE ec.code=%s AND u.username=%s""", (center_code, username)
                ).fetchone()
            self.assertIsNotNone(row)
            self.assertTrue(row[1] and row[4])
            self.assertEqual(row[3], "MASTER_CENTER")
            self.assertNotEqual(row[5], password)
            self.assertTrue(verify_password(password, row[5]))
            self.assertEqual(row[6], embedding)
        finally:
            with connect_database() as conn:
                conn.execute("DELETE FROM users WHERE username=%s", (username,))
                conn.execute("DELETE FROM exam_centers WHERE code=%s", (center_code,))
                conn.commit()

    def test_master_center_registration_database_failure_rolls_back_center_insert(self):
        """A failure between center and user inserts leaves no partial center."""
        from app.services.database import connect_database
        import psycopg

        suffix = uuid4().hex[:12].upper()
        center_code = f"R{suffix}"
        username = f"rollback-master-{suffix.lower()}"
        real_connect = self.main.connect_database

        class FailUserInsertConnection:
            def __init__(self, connection):
                self.connection = connection
            def __enter__(self):
                self.connection.__enter__()
                return self
            def __exit__(self, exc_type, exc, traceback):
                return self.connection.__exit__(exc_type, exc, traceback)
            def execute(self, sql, params=None):
                if "INSERT INTO users" in sql:
                    raise psycopg.OperationalError("integration-only forced insert failure")
                return self.connection.execute(sql, params)

        calls = {"count": 0}
        def fail_user_insert(*args, **kwargs):
            calls["count"] += 1
            connection = real_connect(*args, **kwargs)
            return FailUserInsertConnection(connection) if calls["count"] == 2 else connection

        try:
            with patch.object(self.main, "check_liveness", return_value={"live": True, "movement_score": 3.0}), \
                 patch.object(self.main, "encode_face", return_value=[0.0] * 128), \
                 patch.object(self.main.audit, "record"), \
                 patch.object(self.main, "connect_database", side_effect=fail_user_insert):
                with self.TestClient(self.main.app, raise_server_exceptions=False) as client:
                    response = client.post("/api/auth/center-registration-requests", data={
                        "name": f"Rollback Center {suffix}", "code": center_code,
                        "username": username, "password": f"fixture-{uuid4().hex}",
                        "center_type": "MASTER_CENTER",
                    }, files=[("files", (f"rollback-frame-{index}.jpg", b"opaque integration frame", "image/jpeg"))
                             for index in range(3)])
            self.assertEqual(response.status_code, 503, response.text)
            self.assertIn("could not be saved", response.json()["detail"].lower())
            with connect_database() as conn:
                count = conn.execute("SELECT COUNT(*) FROM exam_centers WHERE code=%s", (center_code,)).fetchone()[0]
            self.assertEqual(count, 0)
        finally:
            with connect_database() as conn:
                conn.execute("DELETE FROM users WHERE username=%s", (username,))
                conn.execute("DELETE FROM exam_centers WHERE code=%s", (center_code,))
                conn.commit()

    def test_concurrent_master_center_registration_creates_only_one_account(self):
        from app.services.database import connect_database

        suffix = uuid4().hex[:12].upper()
        center_code = f"C{suffix}"
        username = f"concurrent-master-{suffix.lower()}"
        barrier = Barrier(2)

        def submit():
            barrier.wait(timeout=10)
            with self.TestClient(self.main.app, raise_server_exceptions=False) as client:
                return client.post("/api/auth/center-registration-requests", data={
                    "name": f"Concurrent Center {suffix}", "code": center_code,
                    "username": username, "password": f"fixture-{suffix}",
                    "center_type": "MASTER_CENTER",
                }, files=[("files", (f"concurrent-frame-{index}.jpg", b"opaque integration frame", "image/jpeg"))
                         for index in range(3)])

        try:
            with patch.object(self.main, "check_liveness", return_value={"live": True, "movement_score": 3.0}), \
                 patch.object(self.main, "encode_face", return_value=[0.0] * 128), \
                 patch.object(self.main.audit, "record"):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    responses = [future.result(timeout=120) for future in
                                 [pool.submit(submit), pool.submit(submit)]]
            self.assertCountEqual([response.status_code for response in responses], [200, 409])
            with connect_database() as conn:
                counts = conn.execute(
                    """SELECT COUNT(DISTINCT ec.id), COUNT(DISTINCT u.id)
                       FROM exam_centers ec JOIN users u ON u.center_id=ec.id
                       WHERE ec.code=%s OR u.username=%s""", (center_code, username)
                ).fetchone()
            self.assertEqual(counts, (1, 1))
        finally:
            with connect_database() as conn:
                conn.execute("DELETE FROM users WHERE username=%s", (username,))
                conn.execute("DELETE FROM exam_centers WHERE code=%s", (center_code,))
                conn.commit()

    @staticmethod
    def _rate_bucket(identity, ip_address):
        return hashlib.sha256(f"{identity}|{ip_address}".encode("utf-8")).hexdigest()

    @staticmethod
    def _free_port():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    @staticmethod
    def _assert_port_released(port):
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
            except OSError as exc:
                raise AssertionError(f"Temporary backend port {port} was not released after process shutdown.") from exc

    @staticmethod
    def _startup_log_tail(startup_log):
        startup_log.flush()
        startup_log.seek(0)
        return startup_log.read()[-4000:].decode("utf-8", errors="replace")

    @staticmethod
    def _serve_test_backend(app, port, startup_log_fd):
        os.dup2(startup_log_fd, 2)
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="error")

    @classmethod
    def _wait_for_backend_health(cls, base_url, process, startup_log):
        deadline = time.monotonic() + RESTARTED_BACKEND_STARTUP_TIMEOUT_SECONDS
        last_error = None
        while time.monotonic() < deadline:
            if not process.is_alive():
                raise AssertionError("Restarted backend exited before becoming ready.")
            try:
                with urllib.request.urlopen(f"{base_url}/api/health", timeout=5) as response:
                    payload = json.loads(response.read())
                    if response.status != 200 or payload.get("status") != "ok":
                        raise AssertionError("Restarted backend health check returned an invalid response.")
                    return
            except urllib.error.HTTPError as exc:
                # A responding server is distinguishable from a process that
                # has not bound its port; fail promptly on an unhealthy route.
                raise AssertionError(f"Restarted backend health endpoint returned HTTP {exc.code}.") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
                time.sleep(0.5)
        log_tail = cls._startup_log_tail(startup_log)
        raise AssertionError(
            f"Restarted backend did not become healthy within "
            f"{RESTARTED_BACKEND_STARTUP_TIMEOUT_SECONDS}s; last probe error: {last_error}. "
            f"Startup log tail: {log_tail}"
        )

    @staticmethod
    def _get_json(url, headers):
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read())

if __name__ == "__main__":
    unittest.main()
