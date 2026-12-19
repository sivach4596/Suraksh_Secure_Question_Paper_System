# Suraksh — Question Paper Generation + Encryption + Secure Storage

This version extends the random MCQ question-paper generator with the security and secure-storage stage:

PPTX/PDF Question Bank
        ↓
Extract existing questions
        ↓
Build a topic and Bloom-level blueprint
        ↓
Select N approved questions matching the blueprint
        ↓
Generate Question Paper PDF
        ↓
AES-256-GCM Encryption
        ↓
Independent PDF SHA-256 + Keccak-256 hashes
Encrypted package SHA-256
        ↓
ECDSA P-256 Digital Signature
        ↓
RSA-4096 OAEP protection of AES key
        ↓
Encrypted PDF → Supabase Storage
Metadata      → Supabase PostgreSQL
Audit event   → Hyperledger Fabric gateway (optional)
               or local append-only JSONL fallback


## Security implementation

### 1. AES-256-GCM

The generated PDF is encrypted with a fresh random AES-256 key and nonce. The original plaintext PDF is deleted after successful secure storage.

### 2. SHA-256

The complete encrypted package is hashed. This hash is stored as metadata and used for integrity verification.

### 3. ECDSA

An ECDSA P-256 key pair signs metadata binding the original PDF's SHA-256 and Keccak-256 digests to the encrypted package hash. Development private keys are encrypted on disk using a key derived from the local development secret.

### 4. AES-key protection

The per-paper AES-256 key is wrapped using RSA-4096-OAEP-SHA256 by the local development crypto provider. Production secure-paper operations remain disabled and fail closed.

### 5. Supabase Storage

The encrypted question paper is stored in the private `encrypted-papers` Supabase Storage bucket.

Storage reference:

supabase://encrypted-papers/<paper_id>/encrypted_question_paper.bin

The plaintext PDF is not stored in Supabase Storage.

### 6. Supabase PostgreSQL

Metadata is stored in the `secure_papers` table, including:

- Paper ID
- Exam name
- Question count
- Source question numbers
- Storage reference
- Security metadata
- Creation timestamp

### 7. Hyperledger Fabric

Set `FABRIC_AUDIT_URL` to an HTTP endpoint backed by the Hyperledger Fabric gateway/chaincode integration.

If it is blank, the application records an append-only JSONL audit ledger at:

storage/audit_ledger.jsonl


## Environment Configuration

Create `backend/.env`:

STORAGE_DIR=./storage
CORS_ORIGINS=http://localhost:5173

SUPABASE_URL=<your-supabase-url>
SUPABASE_KEY=<your-supabase-service-role-key>
SUPABASE_BUCKET=encrypted-papers

POSTGRES_DSN=<your-supabase-postgresql-connection-string>

FABRIC_AUDIT_URL=

# Keep this in backend/.env only; never place it in frontend configuration.
GEMINI_API_KEY=<your-gemini-api-key>
GEMINI_MODEL=gemini-3.8-flash
GEMINI_VERIFIER_MODEL=gemini-3.6-flash
GEMINI_TIMEOUT_SECONDS=45
GEMINI_REQUEST_RETRIES=1
GEMINI_MAX_ATTEMPTS=3
GEMINI_TOTAL_REQUEST_DEADLINE_SECONDS=60
GEMINI_CIRCUIT_FAILURE_THRESHOLD=3
GEMINI_CIRCUIT_COOLDOWN_SECONDS=30
GEMINI_CIRCUIT_MAX_COOLDOWN_SECONDS=300
BLOOM_CONFIDENCE_THRESHOLD=0.78
BLOOM_MIN_CONFIDENCE_MARGIN=0.15
BLOOM_MAX_RECLASSIFICATIONS=1

Do not commit `.env` or secret keys to GitHub.

### Isolated local development database

The existing `backend/.env` is treated as production configuration and is not
used when `APP_ENV=development` is set in the process environment. Development
loads a separate `backend/.env.development` file and accepts only a PostgreSQL
URL with a loopback host and a database name ending in `_dev`. Development
object storage uses `backend/storage_dev/local_objects`; it does not call Supabase.

For local Bloom/topic classification, set `GEMINI_API_KEY` in this active
`backend/.env.development` file (or export it in the backend process
environment). The backend reports only whether the key is configured and the
selected model names; it never logs the key. The authenticated
`GET /api/controller/gemini-readiness` endpoint checks the active process
configuration without a network request. Add `?check_connectivity=true` only
when you explicitly want a minimal authenticated request to the configured
models. Controllers can explicitly request a probe with
`POST /api/controller/gemini-connectivity/retry`. Transient requests use a
bounded retry/deadline policy and a per-process circuit breaker. A missing key
or unverified connectivity keeps questions on HOLD without sending question
content.

From the repository root, create the private development settings file and
replace its placeholders with a local-only password and a long random JWT
secret, and set `DEVELOPMENT_KEY_SECRET` to a separate random value of at least
16 bytes. URL-encode special characters in the password used in `DATABASE_URL`:

```sh
cp backend/.env.example backend/.env.development
```

With Docker Compose installed, start only the local PostgreSQL service:

```sh
docker compose --env-file backend/.env.development up -d postgres
```

Then, from `backend/`, verify the target and connectivity without changing the
schema:

```sh
APP_ENV=development python -m app.migrate --check-connection
```

Migrations are never applied at startup. When you later choose to migrate the
local database, run this explicit command from `backend/`:

```sh
APP_ENV=development python -m app.migrate --apply
```

It applies `migrations/001_center_hierarchy.sql` followed by
`migrations/002_question_banks_and_bloom.sql`. The command rejects production
mode, non-loopback hosts, and database names that do not end in `_dev`. Do not
use it for the hosted production database.


## Run Infrastructure

Production uses:

- Supabase PostgreSQL for metadata
- Supabase Storage for encrypted question papers
- Hyperledger Fabric for optional audit integration

For local development, use the separate PostgreSQL service above. Local
development storage stays on disk and does not use Supabase Storage.


## Backend

cd backend
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
APP_ENV=development python -m uvicorn app.main:app --reload


## Frontend

cd frontend
npm install
npm run dev

Open:

http://localhost:5173


## API Flow

1. `POST /api/question-bank/upload`
2. `POST /api/exam/generate`
3. `POST /api/exam/{paper_id}/secure`
4. `POST /api/controller/paper-assignments`
5. `GET /api/exam/{paper_id}/security`
6. `POST /api/exam/{paper_id}/verify`

Controller accounts can additionally use `/api/exam/{paper_id}/generate-pdf`, `/api/exam/{paper_id}/download`, and `/api/exam/{paper_id}/secure-download`. Master Center accounts cannot generate or download a plaintext PDF; securing the paper creates a temporary PDF on the server, encrypts it, stores the encrypted package, and removes the temporary plaintext file.

## Time-Locked Share Links

When a Controller secures a paper, it can optionally provide a future `release_at` timestamp:

```json
{"release_at":"2026-10-10T09:00:00+05:30"}
```

The response includes a share token once when the paper is secured. The frontend places it in the link fragment (`#token=...`), so browsers do not send it in the URL to the server. Recipients use the link to view a countdown and download the paper after release. The server checks the token and release time on every status and download request. Securing the paper again rotates the token and invalidates the previous link. Master Centers secure papers without a public share link, then choose one or more registered Sub-Centers in the dashboard's release controls.

Set `VITE_API_BASE_URL` to the backend's reachable origin when building the frontend for recipients on other devices. It defaults to `http://127.0.0.1:8000` for local development.


## Master Center and Sub-Centers

The sign-in screen has separate registration flows for Master Centers and Sub-Centers. Both require a live three-frame camera capture; the backend checks liveness and stores the face encoding with the account during registration. Master Center registration creates an active root center and `MASTER_CENTER` login immediately. Sub-Center registration happens from the sign-in screen: choose an active Master Center and create the Sub-Center officer's own login. No Master password or approval is required.

The Master Center dashboard includes question bank upload, random paper generation, encryption/signing, and integrity verification. Generated question text is hidden from Master Center accounts. They can release a secure paper to one or more active Sub-Centers registered under their center and review assignments and audit history. Before the assignment release time, the assigned Sub-Center can open the encrypted package; after that time, the server decrypts the paper and opens the PDF. The backend checks the center assignment and release time on every access. The `CONTROLLER` account can oversee all centers, assignments, and audit history.

The backend creates or extends `exam_centers`, `users`, and `paper_assignments` when the master-center APIs or login are first used. The matching SQL migration is also available at `backend/migrations/001_center_hierarchy.sql` for database administrators who prefer to apply schema changes manually. Registration, assignment, login, face verification, and paper-access events are mirrored to `backend/storage/audit_ledger.jsonl` for the master dashboard, including when a Fabric audit endpoint is configured.

### Automated Bloom classification (Stage 1)

After upload confirmation, the system classifies every extracted question using the Gemini Interactions API and saves the result, explanation, evidence, and six confidence scores. Automatic approval requires valid classifier and verifier results that agree and pass the configured confidence and score-margin thresholds; when automatic reclassification is enabled, its result must also agree and pass those thresholds. Invalid, uncertain, unavailable, or conflicting results remain held for optional evidence-backed faculty review. Paper generation calculates a weighted Bloom distribution from approved questions and selected topics, reports shortages, and persists the actual distribution and selected question IDs in `generated_papers`. Faculty can optionally customize the level counts. The default weights (Remember 10, Understand 20, Apply 30, Analyze 20, Evaluate 10, Create 10) are configurable with `BLOOM_DISTRIBUTION_WEIGHTS` as a JSON object.

Apply `backend/migrations/002_question_banks_and_bloom.sql` and then `003_topics_blueprints_generated_papers.sql` after the center hierarchy migration when managing the database manually. These are additive; this change did not apply them. Approval provenance is stored in the encrypted classification validation payload, so no schema migration is needed. The application also ensures the matching tables when question-bank APIs are first used. Classification thresholds, retry limits, and distribution weights are configurable through the backend environment. Unit and marks fields remain unset unless explicit source metadata is available; the classifier does not invent them.


## Important Security Note

Development uses encrypted private-key files under the configured storage directory. Keep the local development crypto secret unchanged so existing encrypted papers and question-bank records remain decryptable. Production secure-paper operations are disabled and fail closed.

Released center-officer viewing now requires a short-lived backend face-monitoring lease. The frontend checks a registered-face match at startup and sends periodic camera frames; a mismatch or camera failure closes the viewer. A delivered plaintext PDF cannot be revoked from a technically capable client, so this is a deterrent and session gate, not DRM. Risk scoring uses recent failures and observed IP changes; no location is inferred. Fabric remains excluded and no blockchain connection is made.

For a production examination system, use authenticated institute/exam-center identities, access control, TLS, and a real Hyperledger Fabric gateway/chaincode deployment.


## Input Limitations

The existing question extractor supports numbered questions in PPTX text boxes and text-based PDFs. Image-only/scanned documents still require OCR.
