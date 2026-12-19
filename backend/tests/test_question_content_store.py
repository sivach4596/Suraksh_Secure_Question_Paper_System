import hashlib
import tempfile
import unittest
from unittest.mock import patch

from app.services.question_bank_store import QuestionBankStore
from app.services.paper_store import GeneratedPaperStore
from app.services.security import SecurityManager


class FixedEnvelopeProvider:
    key_wrap_algorithm = "TEST-AES-GCM-WRAP"
    active_wrapping_key_version = 1

    def ensure_keys(self):
        pass

    def wrap_data_key(self, key, key_version=None):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        import secrets
        nonce = secrets.token_bytes(12)
        return nonce + AESGCM(hashlib.sha256(b"test-only wrap key").digest()).encrypt(
            nonce, key, b"question-store-test")

    def unwrap_data_key(self, wrapped, key_version=None):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        return AESGCM(hashlib.sha256(b"test-only wrap key").digest()).decrypt(
            wrapped[:12], wrapped[12:], b"question-store-test")


class Result:
    def __init__(self, one=None, many=None):
        self.one, self.many = one, many or []

    def fetchone(self):
        return self.one

    def fetchall(self):
        return self.many


class Connection:
    def __init__(self, bank_row, question_row):
        self.bank_row = bank_row
        self.question_row = question_row
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql, _params=None):
        self.queries.append(sql)
        if "SELECT bank_id, owner_center_id" in sql:
            return Result(one=self.bank_row)
        if "SELECT question_id, ordinal" in sql:
            return Result(many=[self.question_row])
        if "FROM question_classification_attempts" in sql:
            return Result(many=[])
        raise AssertionError("Unexpected database query")


class PaperConnection:
    def __init__(self):
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql, _params=None):
        self.queries.append(sql)
        if "FROM generated_papers WHERE paper_id" in sql:
            return Result(one=("paper-1", "bank-1", 12, "Exam", {}, ["q-1"], "GENERATED", {}))
        if "FROM question_bank_questions q" in sql:
            return Result(many=[])
        raise AssertionError("Unexpected generated-paper query")


class QuestionContentStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.crypto = SecurityManager(self.temp.name, FixedEnvelopeProvider())
        self.bank_id = "bank-1"
        self.question_id = "q-1"
        record_id = QuestionBankStore.question_record_id(self.bank_id, self.question_id)
        content = {
            "text": "Explain how evaporation works.",
            "formatted": {"question": "Explain how evaporation works.", "options": []},
            "unit": "Water cycle", "marks": 5,
            "source_reference": {"ordinal": 1, "source_number": 1, "kind": "page", "location": 1},
            "confidence": 0.97, "confidence_scores": {"Understand": 0.97},
            "explanation": "The question requires an explanation.",
            "evidence": ["Explain how evaporation works"],
            "verification_confidence": 0.96,
            "validation_result": {"decision": "APPROVED"},
            "hold_reason": None, "classifier_model": "test-model", "verifier_model": "test-verifier",
        }
        self.ciphertext, self.metadata = self.crypto.encrypt_database_content(content, record_id)
        self.bank_row = (self.bank_id, 12, "bank.pdf", "local://bucket/source.enc", "a" * 64,
                         None, "COMPLETE", 1, 1, 0, None)
        self.question_row = (
            self.question_id, 1, 1, {}, "", {}, None, None, "Water cycle", "CLASSIFIED", 0.97,
            "APPROVED", "Understand", None, {}, None, [], "AGREED", "Understand", None, {}, None,
            None, None, self.ciphertext, self.metadata, None,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_center_authorization_runs_before_question_rows_are_read(self):
        conn = Connection(self.bank_row, self.question_row)
        store = QuestionBankStore(dsn="local-test", content_crypto=self.crypto)

        def reject(resource):
            self.assertEqual(resource["owner_center_id"], 12)
            raise PermissionError("unauthorized center")

        with patch("app.services.question_bank_store._connect", return_value=conn):
            with self.assertRaisesRegex(PermissionError, "unauthorized"):
                store.get_bank(self.bank_id, authorizer=reject)
        self.assertEqual(len(conn.queries), 1)
        self.assertIn("SELECT bank_id, owner_center_id", conn.queries[0])

    def test_authorized_read_decrypts_question_but_keeps_bloom_and_topic_metadata(self):
        conn = Connection(self.bank_row, self.question_row)
        store = QuestionBankStore(dsn="local-test", content_crypto=self.crypto)
        with patch("app.services.question_bank_store._connect", return_value=conn):
            bank = store.get_bank(self.bank_id, authorizer=lambda resource: self.assertEqual(resource["owner_center_id"], 12))
        question = bank["questions"][0]
        self.assertEqual(question["text"], "Explain how evaporation works.")
        self.assertEqual(question["formatted"]["options"], [])
        self.assertEqual(question["marks"], 5.0)
        self.assertEqual(question["bloom_level"], "Understand")
        self.assertEqual(question["topic"], "Water cycle")
        self.assertEqual(question["classification_status"], "APPROVED")

    def test_generated_paper_center_authorization_precedes_question_decryption(self):
        conn = PaperConnection()
        store = GeneratedPaperStore(dsn="local-test", content_crypto=self.crypto)
        with patch("app.services.paper_store._connect", return_value=conn):
            with self.assertRaisesRegex(PermissionError, "unauthorized"):
                store.get("paper-1", authorizer=lambda _paper: (_ for _ in ()).throw(
                    PermissionError("unauthorized center")))
        self.assertEqual(len(conn.queries), 1)
        self.assertIn("FROM generated_papers", conn.queries[0])


if __name__ == "__main__":
    unittest.main()
