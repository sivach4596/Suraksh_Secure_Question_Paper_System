import tempfile
import unittest
import base64
import json
from unittest.mock import patch
from pathlib import Path

from app.config import settings
from app.services.security import DevelopmentKeyProvider, SecurityManager, create_envelope_crypto_provider, keccak_256
from app.services.storage import SecureObjectStorage


class SecurityHashTests(unittest.TestCase):
    def test_keccak_256_is_legacy_keccak_not_sha3(self):
        self.assertEqual(
            keccak_256(b"").hex(),
            "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470",
        )
        self.assertNotEqual(keccak_256(b"").hex(), "a7ffc6f8bf1ed76651c14756a061d662f580ff4de43b49fa82d80a4b80f8434a")

    def test_original_pdf_hashes_are_bound_and_checked_after_decryption(self):
        original_pdf = b"%PDF-1.7\nrepresentative content\n%%EOF"
        with tempfile.TemporaryDirectory() as directory:
            manager = SecurityManager(directory, DevelopmentKeyProvider(directory, b"unit-test-key-provider-secret"))
            encrypted_signing_key = (Path(directory) / "ecdsa_private.enc").read_bytes()
            self.assertTrue(encrypted_signing_key.startswith(b"SDK1"))
            self.assertNotIn(b"BEGIN PRIVATE KEY", encrypted_signing_key)
            encrypted, metadata = manager.secure_pdf(original_pdf, "paper-1", {})
            self.assertEqual(metadata["pdf_sha256_hash"], __import__("hashlib").sha256(original_pdf).hexdigest())
            self.assertEqual(metadata["pdf_keccak256_hash"], keccak_256(original_pdf).hex())
            self.assertNotEqual(metadata["sha256_hash"], metadata["pdf_sha256_hash"])
            self.assertTrue(manager.verify_package(encrypted, metadata)["valid"])
            self.assertEqual(manager.decrypt_pdf(encrypted, metadata), original_pdf)
            corrupted = dict(metadata, pdf_sha256_hash="0" * 64)
            self.assertFalse(manager.verify_package(encrypted, corrupted)["valid"])

    def test_production_crypto_operations_fail_closed(self):
        with self.assertRaisesRegex(RuntimeError, "unavailable in production"):
            create_envelope_crypto_provider("production", None, "/unused")

    def test_encrypted_package_survives_local_storage_and_rejects_tampering(self):
        original_pdf = b"%PDF-1.7\nlocal secure storage test\n%%EOF"
        with tempfile.TemporaryDirectory() as key_directory, tempfile.TemporaryDirectory() as storage_directory:
            manager = SecurityManager(key_directory,
                DevelopmentKeyProvider(key_directory, b"unit-test-key-provider-secret"))
            with patch.object(settings, "app_env", "development"), \
                 patch.object(settings, "storage_dir", storage_directory):
                storage = SecureObjectStorage()
                encrypted, metadata = manager.secure_pdf(original_pdf, "storage-paper", {})
                reference = storage.put("test-paper.json", encrypted)
                persisted = storage.get("test-paper.json")

            self.assertEqual(reference, "local://encrypted-papers/test-paper.json")
            self.assertEqual(persisted, encrypted)
            self.assertNotIn(original_pdf, persisted)
            self.assertTrue(manager.verify_package(persisted, metadata)["valid"])
            self.assertEqual(manager.decrypt_pdf(persisted, metadata), original_pdf)

            package = json.loads(persisted)
            ciphertext = bytearray(base64.b64decode(package["ciphertext"]))
            ciphertext[-1] ^= 1
            package["ciphertext"] = base64.b64encode(ciphertext).decode("ascii")
            tampered = json.dumps(package, separators=(",", ":")).encode()
            self.assertFalse(manager.verify_package(tampered, metadata)["valid"])
            with self.assertRaises(Exception):
                manager.decrypt_pdf(tampered, metadata)

            modified_signature = dict(metadata)
            signature = bytearray(base64.b64decode(modified_signature["ecdsa_signature"]))
            signature[-1] ^= 1
            modified_signature["ecdsa_signature"] = base64.b64encode(signature).decode("ascii")
            self.assertFalse(manager.verify_package(persisted, modified_signature)["valid"])


if __name__ == "__main__":
    unittest.main()
