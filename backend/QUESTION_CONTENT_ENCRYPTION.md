# Question-bank content encryption

New question rows and Bloom-classification attempt payloads are envelope-encrypted before PostgreSQL writes. Each row gets a fresh AES-256-GCM data key; the configured key provider wraps that key. Ciphertext and wrapped-key metadata are stored in `content_ciphertext` / `content_security_metadata` and `result_ciphertext` / `result_security_metadata`. Plaintext DEKs are never written to PostgreSQL.

Sensitive question text, options, source references, unit/marks, confidence scores, explanations, evidence, validation details, hold reasons, and classification-attempt result/error payloads are encrypted. The existing text/JSON columns are retained for compatibility but new rows store empty placeholders there. Topic, Bloom level, verification status, classification status, ordering, and IDs remain queryable so filtering and paper generation continue to work.

The question-bank and generated-paper stores authorize against bank/paper ownership before querying encrypted question content. They decrypt only for authorized question retrieval, generation, or paper rendering. The original-source endpoint reads bank metadata without decrypting extracted question rows.

Migration `006_question_bank_content_encryption.sql` only adds columns. Historical plaintext database rows remain readable after authorization until an operator explicitly migrates them. Inspect first:

```sh
cd backend
APP_ENV=development ./venv/bin/python -m app.migrate_question_bank_content --dry-run
```

To explicitly migrate eligible legacy rows in the validated local `127.0.0.1:54329/suraksh_dev` database:

```sh
APP_ENV=development ./venv/bin/python -m app.migrate_question_bank_content \
  --apply --confirm-encrypted-question-migration
```

The migration verifies each envelope before clearing the legacy plaintext columns, commits each row independently, and can resume after interruption. It does not delete application records. Database WAL, replicas, snapshots, and backups may retain older physical plaintext versions and need separate retention/cryptographic-erasure policy.

Production secure-paper operations are disabled and fail closed. The explicit integration-test crypto provider is test-only and cannot be selected by application configuration.
