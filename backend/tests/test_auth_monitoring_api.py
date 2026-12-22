"""Direct HTTP tests. Database and camera boundaries are mocked; no DB is contacted."""
import importlib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from fastapi import HTTPException
import jwt

from app import config as config_module
from app.services import metadata as metadata_module
from app.services import security as security_module
from app.services.risk import assess_login_risk


_storage = tempfile.TemporaryDirectory(prefix="suraksh-auth-tests-")
_old_storage_dir = config_module.settings.storage_dir


class _NoopSecurityManager:
    def __init__(self, *_args, **_kwargs):
        pass


class _NoopMetadataStore:
    mode = "mock"


config_module.settings.storage_dir = _storage.name
with patch.object(security_module, "SecurityManager", _NoopSecurityManager), \
     patch.object(metadata_module, "MetadataStore", _NoopMetadataStore):
    main = importlib.import_module("app.main")
config_module.settings.storage_dir = _old_storage_dir


class _Result:
    def __init__(self, value=None):
        self.value = value
        self.rowcount = 1

    def fetchone(self):
        return self.value

    def fetchall(self):
        return self.value or []


class _FakeConnection:
    def __init__(self, callback=None):
        self.callback = callback

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def commit(self):
        pass

    def execute(self, sql, params=None):
        if self.callback:
            return self.callback(sql, params)
        return _Result()


class _RiskMemoryStore:
    """Shared mock state to exercise login risk decisions across API requests."""
    def __init__(self):
        self.events = []
        self.locks = {}

    def execute(self, sql, params=None):
        now = datetime.now(timezone.utc)
        if "SELECT u.id, u.username" in sql:
            return _Result((17, "faculty-test", "hash", "CENTER_OFFICER", 4, True, "Center"))
        if "COUNT(*)" in sql and "login_risk_events" in sql:
            actor, ip_count, current_ip, actor_for_ip, actor_for_lock, actor_for_location = params
            recent = [event for event in self.events if event["created_at"] >= now - timedelta(minutes=15)]
            failures = sum(1 for event in recent if event["actor_hash"] == actor and
                           event["outcome"] == "FAILURE" and event["risk_level"] != "LOCKED_ATTEMPT")
            ip_attempts = sum(1 for event in recent if event["ip"] == ip_count and
                              event["risk_level"] != "LOCKED_ATTEMPT")
            successes = [event for event in self.events if event["actor_hash"] == actor_for_ip and event["outcome"] == "SUCCESS"]
            ip_changed = bool(successes and successes[-1]["ip"] != current_ip)
            locations = [event["location_hash"] for event in self.events if event["actor_hash"] == actor_for_location and
                         event["outcome"] == "SUCCESS" and event["location_hash"]]
            return _Result((failures, ip_attempts, ip_changed, self.locks.get(actor_for_lock), locations[-1] if locations else None))
        if "INSERT INTO login_risk_events" in sql:
            actor, user_id, ip, outcome, score, level, location_hash = params
            self.events.append({"actor_hash": actor, "user_id": user_id, "ip": ip, "outcome": outcome,
                                "score": score, "risk_level": level, "location_hash": location_hash,
                                "created_at": now})
        elif "INSERT INTO login_risk_locks" in sql:
            actor, minutes, level = params
            self.locks[actor] = now + timedelta(minutes=minutes)
        return _Result()


def _fake_login_connection(sql, _params):
    if "SELECT u.id, u.username" in sql:
        return _Result((17, "faculty-test", "hash", "CENTER_OFFICER", 4, True, "Center"))
    if "login_risk_events" in sql and "COUNT(*)" in sql:
        return _Result((0, 0, False, None, None))
    return _Result()


class AuthenticationAndMonitoringApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app, client=("127.0.0.1", 54321))
        main.pending_face_sessions.clear()
        main.auth_rate_limiter._attempts.clear()
        main.face_rate_limiter._attempts.clear()
        main.app.dependency_overrides.clear()
        self.shared_limiter_patch = patch.object(main.shared_rate_limiter, "allow", return_value=True)
        self.shared_limiter_patch.start()

    def tearDown(self):
        self.shared_limiter_patch.stop()
        main.app.dependency_overrides.clear()

    @staticmethod
    def _master_registration_request(client, *, name="Example Center", code="EXAMPLE", username="example-user", password="not-a-real-password"):
        return client.post("/api/auth/center-registration-requests", data={
            "name": name, "code": code, "username": username,
            "password": password, "center_type": "MASTER_CENTER",
        }, files=[("files", (f"frame-{index}.jpg", b"test-camera-frame", "image/jpeg")) for index in range(3)])

    def test_master_center_registration_rejects_invalid_details_before_db_or_face_work(self):
        with patch.object(main, "ensure_center_schema"), \
             patch.object(main, "connect_database") as connect, \
             patch.object(main, "_registration_face_embedding", new=AsyncMock()) as face:
            response = self._master_registration_request(self.client, name="X", code="X")
        self.assertEqual(response.status_code, 400)
        connect.assert_not_called()
        face.assert_not_awaited()

    def test_master_center_registration_rejects_duplicate_code_and_username(self):
        for flags, expected_message in (( (True, False), "Center code is already registered."),
                                       ( (False, True), "Username is already registered.")):
            with self.subTest(flags=flags), \
                 patch.object(main, "ensure_center_schema"), \
                 patch.object(main, "connect_database", return_value=_FakeConnection(lambda _sql, _params, result=flags: _Result(result))), \
                 patch.object(main, "_registration_face_embedding", new=AsyncMock()) as face:
                response = self._master_registration_request(self.client)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["detail"], expected_message)
            face.assert_not_awaited()

    def test_master_center_registration_face_failure_never_inserts_an_account(self):
        db = _FakeConnection(lambda _sql, _params: _Result((False, False)))
        face_failure = HTTPException(status_code=400, detail="Face registration liveness check failed.")
        with patch.object(main, "ensure_center_schema"), \
             patch.object(main, "connect_database", return_value=db) as connect, \
             patch.object(main, "_registration_face_embedding", new=AsyncMock(side_effect=face_failure)) as face:
            response = self._master_registration_request(self.client)
        self.assertEqual(response.status_code, 400)
        face.assert_awaited_once()
        self.assertEqual(connect.call_count, 1)

    def test_master_center_registration_face_timeout_returns_and_does_not_insert(self):
        import asyncio
        db = _FakeConnection(lambda _sql, _params: _Result((False, False)))

        async def slow_face(_files):
            await asyncio.sleep(0.1)
            return "[]"

        with patch.object(main, "ensure_center_schema"), \
             patch.object(main, "connect_database", return_value=db) as connect, \
             patch.object(main, "CENTER_REGISTRATION_FACE_TIMEOUT_SECONDS", 0.001), \
             patch.object(main, "_registration_face_embedding", new=AsyncMock(side_effect=slow_face)):
            response = self._master_registration_request(self.client)
        self.assertEqual(response.status_code, 504)
        self.assertIn("No center account was created", response.json()["detail"])
        self.assertEqual(connect.call_count, 1)

    def _preauth(self, jti="test-pending", expires_minutes=5):
        token = main.create_access_token(17, "faculty-test", "CENTER_OFFICER", 4,
                                         token_use="preauth", expires_minutes=expires_minutes, jti=jti)
        if expires_minutes > 0:
            now = datetime.now(timezone.utc)
            main.pending_face_sessions[jti] = {
                "user_id": "17", "live": True, "created_at": now,
                "expires_at": now + timedelta(minutes=5), "required_matches": 1, "matches": 0,
                "actor_hash": main.hashlib.sha256(b"faculty-test").hexdigest(),
                "client_ip": "127.0.0.1", "trusted_location_hash": None,
                "risk_score": 0, "risk_level": "low",
            }
        return token

    def test_removed_ai_and_bloom_routes_return_404(self):
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "1", "username": "controller-test", "role": "CONTROLLER", "center_id": None}
        for method, path in (
            ("GET", "/api/classification/status"),
            ("GET", "/api/controller/groq-readiness"),
            ("GET", "/api/question-bank/some-bank/classification-status"),
            ("POST", "/api/question-bank/some-bank/classification-recover"),
            ("POST", "/api/question-bank/some-bank/classification-resume"),
            ("POST", "/api/question-bank/some-bank/questions/q1/classification-retry"),
            ("POST", "/api/exam/bloom-distribution"),
        ):
            with self.subTest(method=method, path=path):
                response = self.client.request(method, path, json={} if method == "POST" else None)
                self.assertEqual(response.status_code, 404)

    def test_admin_user_routes_enforce_authorization(self):
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "17", "username": "faculty-test", "role": "CENTER_OFFICER", "center_id": 4}
        self.assertEqual(self.client.get("/api/controller/users").status_code, 403)
        self.assertEqual(self.client.patch("/api/controller/users/1/status", json={"is_active": False}).status_code, 403)

    def test_dashboard_summary_and_library_scope_to_caller_center(self):
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "8", "username": "master-a", "role": "MASTER_CENTER", "center_id": 4}
        own_bank = {"bank_id": "b-own", "owner_center_id": 4, "filename": "own.pdf",
                    "status": "COMPLETE", "question_count": 1,
                    "created_at": "2026-01-01T00:00:00+00:00"}
        other_bank = {"bank_id": "b-other", "owner_center_id": 9, "filename": "other.pdf",
                      "status": "COMPLETE", "question_count": 1,
                      "created_at": "2026-01-01T00:00:00+00:00"}
        with patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main.question_bank_store, "list_banks", side_effect=lambda authorizer=None: [
                 b for b in (own_bank, other_bank)
                 if authorizer is None or (b["owner_center_id"] == 4)
             ]), \
             patch.object(main.question_bank_store, "get_bank_metadata", return_value=other_bank), \
             patch.object(main.question_bank_store, "count_questions_for_banks", return_value=1) as count_call, \
             patch.object(main.paper_store, "list_for_owner", return_value=[]), \
             patch.object(main, "connect_database", side_effect=lambda **_kw: _FakeConnection(lambda *_: _Result())):
            with patch.object(main, "managed_center_ids", return_value={4}):
                res = self.client.get("/api/dashboard/summary")
                denied_lib = self.client.get("/api/question-bank/library?bank_id=b-other")
        self.assertEqual(res.status_code, 200, res.text)
        count_call.assert_called_once_with(["b-own"])
        self.assertEqual(res.json()["extracted_questions"], 1)
        self.assertEqual(res.json()["banks_count"], 1)
        self.assertNotIn("classification", res.json())
        self.assertEqual(denied_lib.status_code, 403)

    def test_password_login_returns_only_short_lived_preauthentication(self):
        main.auth_rate_limiter._attempts.clear()
        with patch.object(main, "ensure_center_schema"), \
             patch.object(main, "connect_database", side_effect=lambda **_kw: _FakeConnection(_fake_login_connection)), \
             patch.object(main, "verify_password", return_value=True), \
             patch.object(main, "assess_login_risk", return_value={"level": "low", "score": 0, "reasons": []}), \
             patch.object(main.audit, "record_local"):
            response = self.client.post("/api/auth/login", json={"username": "faculty-test", "password": "not-logged"})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("pre_auth_token", payload)
        self.assertNotIn("access_token", payload)
        self.assertEqual(main.decode_access_token(payload["pre_auth_token"])["token_use"], "preauth")

    def test_password_only_and_expired_or_reused_preauth_tokens_cannot_access_protected_api(self):
        token = self._preauth()
        headers = {"Authorization": f"Bearer {token}"}
        self.assertEqual(self.client.get("/api/auth/me", headers=headers).status_code, 401)
        self.assertEqual(self.client.get("/api/center-officer/test", headers=headers).status_code, 401)
        expired = main.create_access_token(17, "faculty-test", "CENTER_OFFICER", 4,
                                           token_use="preauth", expires_minutes=-1, jti="expired-test")
        self.assertEqual(self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"}).status_code, 401)
        legacy_password_only = jwt.encode({
            "sub": "17", "username": "faculty-test", "role": "CENTER_OFFICER", "center_id": 4,
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
        }, main.settings.jwt_secret, algorithm=main.settings.jwt_algorithm)
        self.assertEqual(self.client.get("/api/auth/me",
            headers={"Authorization": f"Bearer {legacy_password_only}"}).status_code, 401)

    def test_generation_enforces_topic_and_total_marks_and_persists_blueprint(self):
        questions = [
            {"question_id": "q-one", "bank_id": "bank-test", "source_number": 1, "text": "Calculate a value.",
             "formatted": {}, "topic": "Algebra", "marks": 2.0},
            {"question_id": "q-two", "bank_id": "bank-test", "source_number": 2, "text": "Analyze a pattern.",
             "formatted": {}, "topic": "Algebra", "marks": 3.0},
            {"question_id": "q-other-topic", "bank_id": "bank-test", "source_number": 3, "text": "Analyze geometry.",
             "formatted": {}, "topic": "Geometry", "marks": 20.0},
        ]
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "1", "username": "controller-test", "role": "CONTROLLER", "center_id": None}
        payload = {"bank_id": "bank-test", "number_of_questions": 2, "exam_name": "Blueprint test",
                   "topics": ["Algebra"], "total_marks": 5}
        with patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main, "load_question_bank", return_value={"bank_id": "bank-test", "questions": questions}), \
             patch.object(main.paper_store, "create") as create, \
             patch.object(main.audit, "record"):
            response = self.client.post("/api/exam/generate", json=payload)

        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual({q["question_id"] for q in result["questions"]}, {"q-one", "q-two"})
        self.assertEqual({q["topic"] for q in result["questions"]}, {"Algebra"})
        self.assertEqual(sum(q["marks"] for q in result["questions"]), 5)
        create.assert_called_once()
        self.assertEqual(create.call_args.args[4]["total_marks"], 5)
        self.assertEqual(set(create.call_args.args[5][i]["question_id"] for i in range(2)),
                         {"q-one", "q-two"})

    def test_generation_rejects_unverifiable_or_incorrect_total_marks(self):
        marked = {"question_id": "q-one", "bank_id": "bank-test", "source_number": 1, "text": "Explain one.",
                  "formatted": {}, "topic": "Algebra", "marks": 2.0}
        unmarked = {"question_id": "q-two", "bank_id": "bank-test", "source_number": 2, "text": "Explain two.",
                    "formatted": {}, "topic": "Algebra", "marks": None}
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "1", "username": "controller-test", "role": "CONTROLLER", "center_id": None}
        base = {"bank_id": "bank-test", "number_of_questions": 1, "exam_name": "Marks test",
                "topics": ["Algebra"], "total_marks": 3}
        with patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main, "load_question_bank", side_effect=[
                 {"bank_id": "bank-test", "questions": [marked]},
                 {"bank_id": "bank-test", "questions": [unmarked]},
             ]), \
             patch.object(main.paper_store, "create") as create:
            mismatched = self.client.post("/api/exam/generate", json=base)
            self.assertEqual(mismatched.status_code, 400)
            self.assertIn("requested 3", mismatched.json()["detail"])
            missing_marks = dict(base, total_marks=5)
            no_mark_result = self.client.post("/api/exam/generate", json=missing_marks)
            self.assertEqual(no_mark_result.status_code, 400)
            self.assertIn("no stored marks", no_mark_result.json()["detail"])
        create.assert_not_called()

    def test_manual_question_workflow_routes_are_removed(self):
        for path in (
            "/api/question-bank/bank/questions/q1/review-approve",
            "/api/question-bank/bank/questions/q1/reclassify",
        ):
            with self.subTest(path=path):
                response = self.client.post(path, json={})
                self.assertEqual(response.status_code, 404)

    def test_question_bank_delete_is_center_owned_and_audited(self):
        actor = {"sub": "4", "username": "master-owner", "role": "MASTER_CENTER", "center_id": 4}
        main.app.dependency_overrides[main.get_current_user] = lambda: actor
        bank = {"bank_id": "own-delete-bank", "owner_center_id": 4,
                "path": "local://encrypted-papers/question-banks/own-delete-bank.pdf.enc"}

        def delete_owned(bank_id, owner_center_id, *, read_source, delete_source, restore_source):
            self.assertEqual((bank_id, owner_center_id), ("own-delete-bank", 4))
            self.assertEqual(read_source(bank["path"]), b"encrypted source fixture")
            delete_source(bank["path"])
            return {"bank_id": bank_id, "owner_center_id": owner_center_id}

        with patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main.question_bank_store, "get_bank_metadata", return_value=bank), \
             patch.object(main.question_bank_store, "delete_bank", side_effect=delete_owned) as delete, \
             patch.object(main.object_storage, "get_reference", return_value=b"encrypted source fixture"), \
             patch.object(main.object_storage, "delete") as delete_object, \
             patch.object(main.audit, "record_local") as audit:
            response = self.client.delete("/api/question-bank/own-delete-bank")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["deleted"])
        delete.assert_called_once()
        delete_object.assert_called_once_with("question-banks/own-delete-bank.pdf.enc")
        self.assertEqual([call.args[0]["event"] for call in audit.call_args_list],
                         ["QUESTION_BANK_DELETE_REQUESTED", "QUESTION_BANK_DELETED"])

    def test_question_bank_delete_rejects_another_center_before_file_or_database_delete(self):
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "4", "username": "master-owner", "role": "MASTER_CENTER", "center_id": 4}
        bank = {"bank_id": "foreign-delete-bank", "owner_center_id": 9,
                "path": "local://encrypted-papers/question-banks/foreign-delete-bank.pdf.enc"}
        with patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main.question_bank_store, "get_bank_metadata", return_value=bank), \
             patch.object(main.question_bank_store, "delete_bank") as delete, \
             patch.object(main.object_storage, "delete") as delete_object:
            response = self.client.delete("/api/question-bank/foreign-delete-bank")
        self.assertEqual(response.status_code, 403)
        delete.assert_not_called()
        delete_object.assert_not_called()

    def test_controller_cannot_delete_a_master_centers_question_bank(self):
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "1", "username": "controller", "role": "CONTROLLER", "center_id": None}
        with patch.object(main.question_bank_store, "get_bank_metadata") as get_bank:
            response = self.client.delete("/api/question-bank/any-bank")
        self.assertEqual(response.status_code, 403)
        get_bank.assert_not_called()

    def test_saved_question_bank_list_is_center_scoped_and_metadata_only(self):
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "18", "username": "center-faculty", "role": "CENTER_OFFICER", "center_id": 4}
        rows = [
            {"bank_id": "own", "owner_center_id": 4, "filename": "own.pdf", "status": "COMPLETE",
             "question_count": 1, "approved_count": 0, "held_count": 1},
            {"bank_id": "other", "owner_center_id": 5, "filename": "other.pdf", "status": "COMPLETE",
             "question_count": 1, "approved_count": 1, "held_count": 0},
        ]
        def scoped(authorizer):
            visible = []
            for row in rows:
                try:
                    authorizer(row)
                    visible.append(row)
                except Exception:
                    pass
            return visible
        with patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main.question_bank_store, "list_banks", side_effect=scoped):
            response = self.client.get("/api/question-bank")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([row["bank_id"] for row in response.json()["banks"]], ["own"])
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertNotIn("source_path", response.text)
        self.assertNotIn("source_sha256", response.text)

    def test_question_bank_upload_never_persists_plaintext_and_keeps_encrypted_orphan_on_db_failure(self):
        actor = {"sub": "1", "username": "controller-test", "role": "CONTROLLER", "center_id": None}
        main.app.dependency_overrides[main.get_current_user] = lambda: actor
        failure_ids = ("cleanup-extract-failure", "cleanup-persist-failure")
        for fixture_id, extract_result, persistence_error in (
            (failure_ids[0], RuntimeError("fixture extraction failure"), False),
            (failure_ids[1], ("Unit 1: Algebra", [{"question_id": "q", "text": "Question text", "topic": "Algebra"}]), True),
        ):
            with self.subTest(fixture_id=fixture_id):
                with patch.object(main, "uuid4", return_value=SimpleNamespace(hex=fixture_id)), \
                     patch.object(main, "extract_questions_from_bytes", side_effect=extract_result if isinstance(extract_result, Exception) else None,
                                  return_value=None if isinstance(extract_result, Exception) else extract_result), \
                     patch.object(main.security, "encrypt_source_file", create=True, return_value=(b"ciphertext", {"key_version": 1})), \
                     patch.object(main.object_storage, "put", return_value=f"local://encrypted-papers/question-banks/{fixture_id}.pdf.enc") as put, \
                     patch.object(main.object_storage, "delete") as delete, \
                     patch.object(main, "ensure_center_schema"), \
                     patch.object(main, "ensure_question_bank_schema"), \
                     patch.object(main.question_bank_store, "create_bank",
                                  side_effect=RuntimeError("fixture persistence failure") if persistence_error else None):
                    response = self.client.post("/api/question-bank/upload",
                        files={"file": (f"{fixture_id}.pdf", b"temporary plaintext fixture", "application/pdf")})
                self.assertIn(response.status_code, {400, 500})
                if persistence_error:
                    put.assert_called_once()
                    delete.assert_not_called()

    def test_same_center_duplicate_upload_returns_409_with_existing_bank(self):
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "8", "username": "center-master", "role": "MASTER_CENTER", "center_id": 5}
        existing = {"bank_id": "dup-bank-1", "owner_center_id": 5, "filename": "existing.pdf",
                    "status": "COMPLETE", "question_count": 10, "approved_count": 4, "held_count": 6,
                    "created_at": "2026-01-01T00:00:00+00:00"}
        with patch.object(main, "ensure_center_schema"), \
             patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main.question_bank_store, "find_duplicate_by_sha256",
                          return_value={"same_center": existing, "cross_center_match": False}), \
             patch.object(main.question_bank_store, "create_bank") as create:
            response = self.client.post("/api/question-bank/upload",
                files={"file": ("duplicate.pdf", b"identical source bytes", "application/pdf")})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["code"], "SAME_CENTER_DUPLICATE")
        self.assertEqual(response.json()["existing_bank"]["bank_id"], "dup-bank-1")
        create.assert_not_called()

    def test_cross_center_same_source_upload_never_exposes_other_center(self):
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "8", "username": "center-master", "role": "MASTER_CENTER", "center_id": 5}
        with patch.object(main, "ensure_center_schema"), \
             patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main.question_bank_store, "find_duplicate_by_sha256",
                          return_value={"same_center": None, "cross_center_match": True}), \
             patch.object(main, "extract_questions_from_bytes", return_value=("text", [{"question_id": "center-copy-q", "source_number": 1, "text": "Explain this independent copy.", "topic": "Algebra"}])), \
             patch.object(main.security, "encrypt_source_file", create=True, return_value=(b"ciphertext", {"key_version": 1})), \
             patch.object(main.object_storage, "put", return_value="local://encrypted-copy"), \
             patch.object(main.question_bank_store, "create_bank") as create:
            response = self.client.post("/api/question-bank/upload",
                files={"file": ("same.pdf", b"same source", "application/pdf")})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(create.call_args.kwargs["owner_center_id"], 5)
        self.assertNotIn("existing_bank", response.json())
        self.assertEqual(response.json()["status"], "COMPLETE")

    def test_different_source_hash_is_not_blocked(self):
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "8", "username": "center-master", "role": "MASTER_CENTER", "center_id": 5}
        question = {"question_id": "different-source-q", "source_number": 1,
                    "text": "Explain a different source question.", "topic": "Algebra"}
        import hashlib
        with patch.object(main, "ensure_center_schema"), \
             patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main.question_bank_store, "find_duplicate_by_sha256",
                          return_value={"same_center": None, "cross_center_match": False}), \
             patch.object(main, "extract_questions_from_bytes", return_value=("text", [question])), \
             patch.object(main.security, "encrypt_source_file", create=True, return_value=(b"ciphertext", {"key_version": 1})), \
             patch.object(main.object_storage, "put", return_value="local://encrypted-copy"), \
             patch.object(main.question_bank_store, "create_bank") as create:
            response = self.client.post("/api/question-bank/upload",
                files={"file": ("different.pdf", b"unique source bytes", "application/pdf")})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(create.call_args.kwargs["source_sha256"], hashlib.sha256(b"unique source bytes").hexdigest())

    def test_question_bank_preview_returns_page_report_without_persisting(self):
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "1", "username": "controller-test", "role": "CONTROLLER", "center_id": None}
        report = {"pages_processed": 1, "text_extracted": 42,
                  "candidate_questions": 1, "accepted_questions": 1,
                  "rejected_candidates": 0, "duplicates": 0,
                  "ocr_required_pages": [], "pages": []}
        question = {"source_number": 1, "source_reference": {"kind": "page", "location": 1},
                    "text": "Explain this question with enough detail."}
        with patch.object(main, "ensure_center_schema"), \
             patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main, "extract_questions_with_diagnostics_from_bytes",
                          return_value=("not returned", [question], report)), \
             patch.object(main.question_bank_store, "create_bank") as create:
            response = self.client.post("/api/question-bank/preview",
                files={"file": ("preview.pdf", b"fixture", "application/pdf")})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["questions"][0]["source_number"], 1)
        self.assertNotIn("not returned", response.text)
        create.assert_not_called()

    def test_source_retrieval_enforces_center_authorization_before_decryption(self):
        bank = {"bank_id": "bank-auth", "owner_center_id": 4, "filename": "exam.pdf",
                "path": "local://encrypted-papers/question-banks/bank-auth.pdf.enc",
                "source_security_metadata": {"key_version": 1}}
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "8", "username": "center-master", "role": "MASTER_CENTER", "center_id": 5}
        with patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main, "load_question_bank_metadata", return_value=bank), \
             patch.object(main.security, "decrypt_source_file", create=True) as decrypt:
            denied = self.client.get("/api/question-bank/bank-auth/source")
        self.assertEqual(denied.status_code, 403)
        decrypt.assert_not_called()

    def test_storage_failure_does_not_leave_plaintext_upload_on_disk(self):
        actor = {"sub": "1", "username": "controller-test", "role": "CONTROLLER", "center_id": None}
        main.app.dependency_overrides[main.get_current_user] = lambda: actor
        with patch.object(main, "uuid4", return_value=SimpleNamespace(hex="storage-interrupt")), \
             patch.object(main, "extract_questions_from_bytes", return_value=("text", [{
                 "question_id": "q", "source_number": 1, "source_reference": {}, "text": "Question text",
                 "formatted": {}, "topic": None, "topic_status": "UNKNOWN"}])), \
             patch.object(main, "ensure_center_schema"), patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main.question_bank_store, "find_duplicate_by_sha256",
                          return_value={"same_center": None, "cross_center_match": False}), \
             patch.object(main.security, "encrypt_source_file", create=True, return_value=(b"ciphertext", {"key_version": 1})), \
             patch.object(main.object_storage, "put", side_effect=OSError("interrupted object write")):
            response = self.client.post("/api/question-bank/upload",
                files={"file": ("interrupted.pdf", b"not-to-be-written-as-plaintext", "application/pdf")})
        self.assertEqual(response.status_code, 503)
        self.assertFalse((main.ROOT / "storage-interrupt.pdf").exists())

    def test_authorized_source_retrieval_has_no_store_headers_and_decrypts_in_memory(self):
        bank = {"bank_id": "bank-owned", "owner_center_id": None, "filename": "exam.pdf",
                "path": "local://encrypted-papers/question-banks/bank-owned.pdf.enc",
                "source_security_metadata": {"key_version": 1}}
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "1", "username": "controller", "role": "CONTROLLER", "center_id": None}
        with patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main, "load_question_bank_metadata", return_value=bank), \
             patch.object(main.object_storage, "get_reference", return_value=b"ciphertext"), \
             patch.object(main.security, "decrypt_source_file", create=True, return_value=b"%PDF plaintext") as decrypt:
            response = self.client.get("/api/question-bank/bank-owned/source")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"%PDF plaintext")
        self.assertIn("no-store", response.headers["cache-control"])
        decrypt.assert_called_once()

    def test_faculty_source_access_requires_matching_center(self):
        bank = {"bank_id": "bank-faculty", "owner_center_id": 4, "filename": "exam.pdf",
                "path": "local://encrypted-papers/question-banks/bank-faculty.pdf.enc",
                "source_security_metadata": {"key_version": 1}}
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "17", "username": "faculty", "role": "CENTER_OFFICER", "center_id": 4}
        with patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main, "load_question_bank_metadata", return_value=bank), \
             patch.object(main.object_storage, "get_reference", return_value=b"ciphertext"), \
             patch.object(main.security, "decrypt_source_file", create=True, return_value=b"source"):
            allowed = self.client.get("/api/question-bank/bank-faculty/source")
        self.assertEqual(allowed.status_code, 200)

        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "18", "username": "other-faculty", "role": "CENTER_OFFICER", "center_id": 5}
        with patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main, "load_question_bank_metadata", return_value=bank), \
             patch.object(main.security, "decrypt_source_file", create=True) as decrypt:
            denied = self.client.get("/api/question-bank/bank-faculty/source")
        self.assertEqual(denied.status_code, 403)
        decrypt.assert_not_called()

    def test_question_api_rejects_another_centers_content_on_direct_request(self):
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "18", "username": "other-center", "role": "CENTER_OFFICER", "center_id": 5}
        bank = {"bank_id": "private-bank", "owner_center_id": 4, "status": "COMPLETE",
                "approved_count": 1, "held_count": 0,
                "questions": [{"text": "confidential question content"}]}
        with patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main, "load_question_bank", return_value=bank):
            response = self.client.get("/api/question-bank/private-bank/questions")
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("confidential question content", response.text)

    def test_authorized_question_response_is_not_cached_and_excludes_ai_fields(self):
        question = {"question_id": "q-1", "id": "Q001", "text": "Question fixture text",
                    "formatted": {}, "topic": "Unit 1"}
        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "1", "username": "controller-review", "role": "CONTROLLER", "center_id": None}
        with patch.object(main, "ensure_question_bank_schema"), \
             patch.object(main, "load_question_bank", return_value={
                 "bank_id": "review-bank", "owner_center_id": 4, "filename": "review.pdf", "status": "COMPLETE",
                 "question_count": 1, "questions": [question]}):
            response = self.client.get("/api/question-bank/review-bank/questions")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("no-store", response.headers["cache-control"])
        payload = response.json()["questions"][0]
        self.assertEqual(payload["text"], question["text"])
        self.assertEqual(payload["topic"], "Unit 1")
        self.assertNotIn("bloom_level", payload)
        self.assertNotIn("classification_status", payload)

    def test_login_rate_limit_is_enforced_at_the_direct_api_boundary(self):
        with patch.object(main, "ensure_center_schema"), \
             patch.object(main, "auth_rate_limiter",
                          main.SlidingWindowRateLimiter(limit=0, window_seconds=60)):
            response = self.client.post("/api/auth/login", json={"username": "faculty-test", "password": "unused"})
        self.assertEqual(response.status_code, 429)

    def test_new_ip_changes_backend_login_decision_to_additional_face(self):
        store = _RiskMemoryStore()
        actor_hash = main.hashlib.sha256(b"faculty-test").hexdigest()
        store.events.append({"actor_hash": actor_hash, "user_id": 17, "ip": "192.0.2.10",
            "outcome": "SUCCESS", "score": 0, "risk_level": "low", "location_hash": None,
            "created_at": datetime.now(timezone.utc)})
        client = TestClient(main.app, client=("198.51.100.12", 54321))
        with patch.object(main, "ensure_center_schema"), \
             patch.object(main, "connect_database", side_effect=lambda **_kw: _FakeConnection(store.execute)), \
             patch.object(main, "verify_password", return_value=True), \
             patch.object(main, "record_local_security_event"):
            response = client.post("/api/auth/login", json={"username": "faculty-test", "password": "correct"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["user"]["risk_level"], "medium")
        self.assertEqual(response.json()["user"]["required_face_matches"], 2)
        token = response.json()["pre_auth_token"]
        self.assertEqual(client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code, 401)

    def test_repeated_failures_trigger_persistent_lockout_and_recover_after_expiry(self):
        store = _RiskMemoryStore()
        main.auth_rate_limiter._attempts.clear()
        with patch.object(main, "ensure_center_schema"), \
             patch.object(main, "connect_database", side_effect=lambda **_kw: _FakeConnection(store.execute)), \
             patch.object(main, "verify_password", side_effect=lambda password, _hash: password == "correct"), \
             patch.object(main, "record_local_security_event"):
            for _ in range(5):
                response = self.client.post("/api/auth/login", json={"username": "faculty-test", "password": "wrong"})
                self.assertEqual(response.status_code, 401)
            denied = self.client.post("/api/auth/login", json={"username": "faculty-test", "password": "correct"})
            self.assertEqual(denied.status_code, 429)
            self.assertEqual(len(store.locks), 1)
            locked = self.client.post("/api/auth/login", json={"username": "faculty-test", "password": "correct"})
            self.assertEqual(locked.status_code, 429)
            store.locks[next(iter(store.locks))] = datetime.now(timezone.utc) - timedelta(seconds=1)
            for event in store.events:
                event["created_at"] -= timedelta(minutes=16)
            recovered = self.client.post("/api/auth/login", json={"username": "faculty-test", "password": "correct"})
        self.assertEqual(recovered.status_code, 200)
        self.assertEqual(recovered.json()["user"]["risk_level"], "low")

    def test_trusted_location_change_is_used_only_when_trusted_server_signal_exists(self):
        from starlette.requests import Request

        untrusted = Request({"type": "http", "method": "POST", "path": "/", "headers": [],
                             "client": ("127.0.0.1", 1)})
        arbitrary_scope = Request({"type": "http", "method": "POST", "path": "/", "headers": [],
                                   "client": ("127.0.0.1", 1),
                                   "suraksh_trusted_location": {"trusted": True, "source": "client_header", "location_id": "building-a"}})
        trusted_a = Request({"type": "http", "method": "POST", "path": "/", "headers": [],
                             "client": ("127.0.0.1", 1),
                             "suraksh_trusted_location": {"trusted": True, "source": "trusted_middleware", "location_id": "opaque-campus-a"}})
        trusted_b = Request({"type": "http", "method": "POST", "path": "/", "headers": [],
                             "client": ("127.0.0.1", 1),
                             "suraksh_trusted_location": {"trusted": True, "source": "trusted_middleware", "location_id": "opaque-campus-b"}})
        self.assertIsNone(main.trusted_location_hash(untrusted))
        self.assertIsNone(main.trusted_location_hash(arbitrary_scope))
        hashed_a = main.trusted_location_hash(trusted_a)
        self.assertEqual(len(hashed_a), 64)
        self.assertNotEqual(hashed_a, "opaque-campus-a")
        self.assertNotEqual(hashed_a, main.trusted_location_hash(trusted_b))
        spoofed_ip_header = Request({"type": "http", "method": "POST", "path": "/",
            "headers": [(b"x-forwarded-for", b"203.0.113.99")], "client": ("192.0.2.8", 1234)})
        trusted_proxy_ip = Request({"type": "http", "method": "POST", "path": "/", "headers": [],
            "client": ("172.20.0.1", 1234), "suraksh_client_ip": "198.51.100.8"})
        self.assertEqual(main.request_client_ip(spoofed_ip_header), "192.0.2.8")
        self.assertEqual(main.request_client_ip(trusted_proxy_ip), "198.51.100.8")

    def test_trusted_location_change_requires_additional_face_in_login_flow(self):
        store = _RiskMemoryStore()
        actor_hash = main.hashlib.sha256(b"faculty-test").hexdigest()
        store.events.append({"actor_hash": actor_hash, "user_id": 17, "ip": "127.0.0.1",
            "outcome": "SUCCESS", "score": 0, "risk_level": "low", "location_hash": "prior-location-hash",
            "created_at": datetime.now(timezone.utc)})
        with patch.object(main, "ensure_center_schema"), \
             patch.object(main, "connect_database", side_effect=lambda **_kw: _FakeConnection(store.execute)), \
             patch.object(main, "verify_password", return_value=True), \
             patch.object(main, "trusted_location_hash", return_value="new-location-hash"), \
             patch.object(main, "record_local_security_event"):
            response = self.client.post("/api/auth/login", json={"username": "faculty-test", "password": "correct"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["user"]["risk_level"], "medium")
        self.assertEqual(response.json()["user"]["required_face_matches"], 2)

    def test_face_verification_rate_limit_is_enforced_after_token_validation(self):
        token = self._preauth("limited-face")
        previous = main.face_rate_limiter
        main.face_rate_limiter = main.SlidingWindowRateLimiter(limit=0, window_seconds=60)
        try:
            response = self.client.post("/api/face/verify", headers={"Authorization": f"Bearer {token}"},
                files={"file": ("capture.jpg", b"mock-face-frame", "image/jpeg")})
        finally:
            main.face_rate_limiter = previous
        self.assertEqual(response.status_code, 429)

    def test_successful_registered_face_verification_issues_access_token_once(self):
        token = self._preauth("face-success")
        def face_or_lock(sql, _params):
            if "SELECT locked_until" in sql:
                return _Result(None)
            if "SELECT face_embedding" in sql:
                return _Result(([0.0] * 128,))
            return _Result(([0.0] * 128,))
        with patch.object(main, "connect_database", return_value=_FakeConnection(face_or_lock)), \
             patch.object(main, "encode_face", return_value=[0.0] * 128), \
             patch.object(main, "compare_faces", return_value={"matched": True, "distance": 0.1}), \
             patch.object(main.audit, "record_local"):
            response = self.client.post("/api/face/verify", headers={"Authorization": f"Bearer {token}"},
                                        files={"file": ("capture.jpg", b"mock-face-frame", "image/jpeg")})
        self.assertEqual(response.status_code, 200, response.text)
        access = response.json().get("access_token")
        self.assertTrue(access)
        with patch.object(main, "connect_database", return_value=_FakeConnection(face_or_lock)):
            self.assertEqual(self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {access}"}).status_code, 200)
        self.assertEqual(self.client.post("/api/face/verify", headers={"Authorization": f"Bearer {token}"},
                                          files={"file": ("capture.jpg", b"mock-face-frame", "image/jpeg")}).status_code, 401)

    def test_protected_api_rejects_access_token_from_a_different_ip(self):
        actor_hash = main.hashlib.sha256(b"faculty-test").hexdigest()
        token = main.create_access_token(17, "faculty-test", "CENTER_OFFICER", 4,
            auth_ip_hash=main.auth_ip_hash("192.0.2.1"), actor_hash=actor_hash, risk_level="low")
        with patch.object(main, "connect_database", return_value=_FakeConnection()), \
             patch.object(main, "persist_login_risk_event") as persist, \
             patch.object(main, "record_local_security_event") as audit:
            response = self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(response.status_code, 401)
        persist.assert_called_once()
        self.assertEqual(audit.call_args.args[0]["event"], "DIRECT_API_IP_CHANGE_DENIED")

    def test_persisted_lockout_also_blocks_a_previously_issued_access_token(self):
        actor_hash = main.hashlib.sha256(b"faculty-test").hexdigest()
        token = main.create_access_token(17, "faculty-test", "CENTER_OFFICER", 4,
            auth_ip_hash=main.auth_ip_hash("127.0.0.1"), actor_hash=actor_hash, risk_level="low")
        active_lock = (datetime.now(timezone.utc) + timedelta(minutes=5),)
        with patch.object(main, "connect_database", return_value=_FakeConnection(lambda *_: _Result(active_lock))), \
             patch.object(main, "record_local_security_event") as audit:
            response = self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(audit.call_args.args[0]["event"], "PROTECTED_API_LOCKOUT_DENIED")

    def test_failed_face_match_consumes_preauth_and_returns_no_access_token(self):
        token = self._preauth("face-failure")
        with patch.object(main, "connect_database", return_value=_FakeConnection(lambda *_: _Result(([0.0] * 128,)))), \
             patch.object(main, "encode_face", return_value=[1.0] * 128), \
             patch.object(main, "compare_faces", return_value={"matched": False, "distance": 0.9}), \
             patch.object(main.audit, "record_local"):
            response = self.client.post("/api/face/verify", headers={"Authorization": f"Bearer {token}"},
                                        files={"file": ("capture.jpg", b"mock-face-frame", "image/jpeg")})
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("access_token", response.json())
        self.assertNotIn("face-failure", main.pending_face_sessions)

    def test_monitoring_multiple_or_unknown_face_fails_closed_and_is_audited(self):
        actor = {"sub": "17", "username": "faculty-test", "role": "CENTER_OFFICER", "center_id": 4}
        main.app.dependency_overrides[main.get_current_user] = lambda: actor
        main.face_rate_limiter._attempts.clear()
        for jti, error, reason in (("multi", "Multiple faces detected", "MULTIPLE_FACES_DETECTED"),
                                   ("unknown", "No face detected", "UNKNOWN_OR_UNREADABLE_FACE")):
            ended = unittest.mock.Mock()
            with self.subTest(reason=reason), \
                 patch.object(main.active_paper_monitoring, "active", return_value={"active": True}), \
                 patch.object(main.active_paper_monitoring, "end", ended), \
                 patch.object(main, "encode_face", side_effect=ValueError(error)), \
                 patch.object(main, "record_local_security_event") as audit:
                response = self.client.post(f"/api/exam/paper-{jti}/monitoring/check",
                    headers={"X-Face-Monitor-Session": f"session-{jti}"},
                    files={"file": ("frame.jpg", b"mock-frame", "image/jpeg")})
            self.assertEqual(response.status_code, 403)
            ended.assert_called_once()
            self.assertEqual(audit.call_args.args[0]["reason"], reason)

    def test_monitoring_empty_camera_frame_blocks_session(self):
        actor = {"sub": "17", "username": "faculty-test", "role": "CENTER_OFFICER", "center_id": 4}
        main.app.dependency_overrides[main.get_current_user] = lambda: actor
        with patch.object(main.active_paper_monitoring, "active", return_value={"active": True}), \
             patch.object(main.active_paper_monitoring, "end") as ended, \
             patch.object(main, "record_local_security_event"):
            response = self.client.post("/api/exam/paper-camera/monitoring/check",
                headers={"X-Face-Monitor-Session": "camera-session"},
                files={"file": ("frame.jpg", b"", "image/jpeg")})
        self.assertEqual(response.status_code, 403)
        ended.assert_called_once_with("camera-session", "paper-camera", "17")

    def test_camera_permission_failure_is_audited_for_assigned_center(self):
        actor = {"sub": "17", "username": "faculty-test", "role": "CENTER_OFFICER", "center_id": 4}
        main.app.dependency_overrides[main.get_current_user] = lambda: actor
        with patch.object(main, "connect_database", return_value=_FakeConnection(lambda *_: _Result((1,)))), \
             patch.object(main, "record_local_security_event") as audit:
            response = self.client.post("/api/exam/paper-camera/monitoring/failure", json={
                "reason": "camera_permission_denied", "monitoring_session": None})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(audit.call_args.args[0]["reason"], "CAMERA_PERMISSION_DENIED")

    def test_camera_disconnection_is_audited_and_revokes_only_its_lease(self):
        actor = {"sub": "17", "username": "faculty-test", "role": "CENTER_OFFICER", "center_id": 4}
        main.app.dependency_overrides[main.get_current_user] = lambda: actor
        with patch.object(main, "connect_database", return_value=_FakeConnection(lambda *_: _Result((1,)))), \
             patch.object(main.active_paper_monitoring, "end", return_value=True) as end, \
             patch.object(main, "record_local_security_event") as audit:
            response = self.client.post("/api/exam/paper-camera/monitoring/failure", json={
                "reason": "camera_disconnected", "monitoring_session": "lease"})
        self.assertEqual(response.status_code, 200)
        end.assert_called_once_with("lease", "paper-camera", "17")
        self.assertEqual(audit.call_args.args[0]["reason"], "CAMERA_DISCONNECTED")

    def test_assigned_center_check_rejects_direct_paper_request(self):
        actor = {"sub": "17", "username": "faculty-test", "role": "CENTER_OFFICER", "center_id": 4}
        main.app.dependency_overrides[main.get_current_user] = lambda: actor
        results = iter((_Result(("paper-x", "paper-x/encrypted.bin", {})), _Result(None)))
        with patch.object(main, "connect_database", return_value=_FakeConnection(lambda *_: next(results))), \
             patch.object(main, "record_local_security_event"):
            response = self.client.get("/api/exam/paper-x/timed-release")
        self.assertEqual(response.status_code, 403)

    def test_controller_assignment_persists_backend_release_time(self):
        release_at = datetime.now(timezone.utc) + timedelta(hours=2)
        paper_id = "paper-scheduled-test"
        inserted = []

        def query(sql, params):
            normalized = " ".join(sql.split())
            if "SELECT paper_id, metadata FROM secure_papers" in normalized:
                return _Result((paper_id, {"owner_center_id": 1}))
            if "FROM exam_centers" in normalized and "parent_center_id" not in normalized:
                return _Result([(4, "Integration Test Center", "IT-4")])
            if "INSERT INTO paper_assignments" in normalized:
                inserted.append(params)
                return _Result((123, paper_id, 4, release_at, "SCHEDULED"))
            self.fail(f"Unexpected database query in assignment test: {normalized}")

        main.app.dependency_overrides[main.get_current_user] = lambda: {
            "sub": "1", "username": "controller-test", "role": "CONTROLLER", "center_id": None}
        with patch.object(main, "ensure_center_schema"), \
             patch.object(main, "managed_center_ids", return_value={4}), \
             patch.object(main, "connect_database", side_effect=lambda **_kw: _FakeConnection(query)), \
             patch.object(main.audit, "record"):
            response = self.client.post("/api/controller/paper-assignments", json={
                "paper_id": paper_id, "center_id": 4, "release_at": release_at.isoformat()})

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(inserted), 1)
        self.assertEqual(inserted[0], (paper_id, 4, release_at))
        self.assertEqual(response.json()["assignment"]["status"], "SCHEDULED")

    def test_timed_release_before_schedule_returns_only_encrypted_package(self):
        now = datetime.now(timezone.utc)
        release_at = now + timedelta(minutes=3)
        rows = iter((
            _Result(("paper-scheduled", "local-object-reference", {"encrypted_aes_key": "wrapped-only"})),
            _Result((release_at, "SCHEDULED")),
        ))
        actor = {"sub": "17", "username": "faculty-test", "role": "CENTER_OFFICER", "center_id": 4}
        main.app.dependency_overrides[main.get_current_user] = lambda: actor

        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return now

        with patch.object(main, "datetime", FrozenDateTime), \
             patch.object(main, "connect_database", side_effect=lambda **_kw: _FakeConnection(lambda *_: next(rows))), \
             patch.object(main.object_storage, "get", return_value=b'{"ciphertext":"opaque"}') as get_object, \
             patch.object(main.security, "verify_package", return_value={"valid": True}, create=True) as verify, \
             patch.object(main.security, "decrypt_pdf", create=True) as decrypt, \
             patch.object(main.active_paper_monitoring, "active") as monitoring, \
             patch.object(main, "record_local_security_event"):
            response = self.client.get("/api/exam/paper-scheduled/timed-release")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "application/json")
        self.assertEqual(response.content, b'{"ciphertext":"opaque"}')
        self.assertIn("no-store", response.headers["cache-control"])
        get_object.assert_called_once_with("local-object-reference")
        verify.assert_called_once()
        decrypt.assert_not_called()
        monitoring.assert_not_called()

    def test_timed_release_at_schedule_decrypts_only_with_monitoring_lease(self):
        release_at = datetime.now(timezone.utc)
        rows = iter((
            _Result(("paper-released", "local-object-reference", {"encrypted_aes_key": "wrapped-only"})),
            _Result((release_at, "SCHEDULED")),
        ))
        actor = {"sub": "17", "username": "faculty-test", "role": "CENTER_OFFICER", "center_id": 4}
        main.app.dependency_overrides[main.get_current_user] = lambda: actor

        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return release_at

        with patch.object(main, "datetime", FrozenDateTime), \
             patch.object(main, "connect_database", side_effect=lambda **_kw: _FakeConnection(lambda *_: next(rows))), \
             patch.object(main.object_storage, "get", return_value=b"encrypted-package"), \
             patch.object(main.active_paper_monitoring, "active", return_value={"active": True}) as monitoring, \
             patch.object(main.security, "decrypt_pdf", return_value=b"%PDF-released", create=True) as decrypt, \
             patch.object(main, "record_local_security_event"):
            response = self.client.get("/api/exam/paper-released/timed-release",
                headers={"X-Face-Monitor-Session": "valid-lease"})

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "application/pdf")
        self.assertIn("no-store", response.headers["cache-control"])
        monitoring.assert_called_once_with("valid-lease", "paper-released", "17")
        decrypt.assert_called_once()

    def test_stale_monitoring_lease_rejects_direct_heartbeat_and_is_audited(self):
        actor = {"sub": "17", "username": "faculty-test", "role": "CENTER_OFFICER", "center_id": 4}
        main.app.dependency_overrides[main.get_current_user] = lambda: actor
        with patch.object(main.active_paper_monitoring, "active", return_value=None), \
             patch.object(main, "record_local_security_event") as audit:
            response = self.client.post("/api/exam/paper-stale/monitoring/check",
                headers={"X-Face-Monitor-Session": "expired-lease"},
                files={"file": ("frame.jpg", b"frame", "image/jpeg")})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(audit.call_args.args[0]["reason"], "INVALID_OR_EXPIRED_MONITORING_SESSION")

    def test_paper_request_after_monitoring_failure_is_blocked_on_backend(self):
        actor = {"sub": "17", "username": "faculty-test", "role": "CENTER_OFFICER", "center_id": 4}
        main.app.dependency_overrides[main.get_current_user] = lambda: actor
        rows = iter((
            _Result(("paper-blocked", "paper-blocked/encrypted.bin", {})),
            _Result((datetime.now(timezone.utc) - timedelta(minutes=1), "ASSIGNED")),
        ))
        with patch.object(main, "connect_database", return_value=_FakeConnection(lambda *_: next(rows))), \
             patch.object(main.object_storage, "get", return_value=b"ciphertext"), \
             patch.object(main.active_paper_monitoring, "active", return_value=None), \
             patch.object(main.security, "decrypt_pdf", create=True) as decrypt, \
             patch.object(main, "record_local_security_event"):
            response = self.client.get("/api/exam/paper-blocked/timed-release",
                                       headers={"X-Face-Monitor-Session": "failed-lease"})
        self.assertEqual(response.status_code, 403)
        decrypt.assert_not_called()


if __name__ == "__main__":
    unittest.main()
