# Suraksh — Hyperledger Fabric Blockchain Integration

## 1. Overview & Why Hyperledger Fabric

Suraksh uses **Hyperledger Fabric (v2.5.9 LTS)** as a private, permissioned audit and integrity-verification layer alongside PostgreSQL and Supabase Storage.

### Why Blockchain is Necessary for Suraksh
- **Tamper-Evident Audit Trail**: Question paper generation, encryption, release, download, and integrity verification events are committed to an immutable distributed ledger rather than relying solely on mutable local logs or a single database.
- **Independent Hash Verification**: The SHA-256 hash of the canonical encrypted question paper package is committed on-chain by `ExamAuthorityMSP` before distribution. When an examination center downloads the encrypted package from Supabase Storage, the hash of the downloaded bytes is independently verified by the chaincode (`SurakshAuditContract`) against the ledger record before decryption is permitted.
- **Organization-Level Accountability**: Separate MSP identities (`ExamAuthorityMSP`, `ExamCenterMSP`, `AuditorMSP`) enforce who can record generation/encryption/release vs. downloads vs. independent audits.

### What Blockchain Does NOT Store
- No plaintext or encrypted PDF question papers (stored in Supabase Storage).
- No AES-256 keys, RSA keys, ECDSA private keys, or JWT secrets.
- No personal or biometric/face-verification data.

---

## 2. Architecture

```text
React Frontend (Blockchain Audit & Verification)
        |
        v  (JWT + RBAC)
FastAPI Backend (backend/app/main.py + blockchain_service.py + blockchain_audit_outbox)
        |
        |  Authenticated internal REST (X-Internal-Api-Key)
        v
Node.js Fabric Gateway (blockchain/gateway — @hyperledger/fabric-gateway)
        |
        v  (gRPC + TLS)
Hyperledger Fabric Network (suraksh-channel / suraksh-audit)
        ├── ExamAuthorityMSP (peer0.examauthority.suraksh.local:7051)
        ├── ExamCenterMSP    (peer0.examcenter.suraksh.local:8051)
        ├── AuditorMSP       (peer0.auditor.suraksh.local:9051)
        └── OrdererMSP       (orderer.suraksh.local:7050, etcdraft)
```

---

## 3. Chosen Versions

- **Hyperledger Fabric Peer / Orderer / Tools**: `2.5.9`
- **Chaincode Runtime**: Node.js 20 Alpine (Chaincode-as-a-Service / CCAAS)
- **Chaincode SDK**: `fabric-contract-api@^2.5.4`, `fabric-shim@^2.5.4`
- **Gateway SDK**: `@hyperledger/fabric-gateway@^1.6.0`, `@grpc/grpc-js@^1.10.14`
- **Gateway HTTP Framework**: `express@^4.21.1`

---

## 4. Organizations & MSP Configuration

| Organization | MSP ID | Peer Endpoint | Role & Permissions |
|---|---|---|---|
| Exam Authority | `ExamAuthorityMSP` | `peer0.examauthority.suraksh.local:7051` | Records `PAPER_GENERATED`, `PAPER_ENCRYPTED`, `PAPER_RELEASED` |
| Examination Center | `ExamCenterMSP` | `peer0.examcenter.suraksh.local:8051` | Records `PAPER_DOWNLOADED` and `INTEGRITY_VERIFICATION` |
| Auditor | `AuditorMSP` | `peer0.auditor.suraksh.local:9051` | Queries history/state and records `INTEGRITY_VERIFICATION` (cannot modify paper lifecycle) |
| Orderer | `OrdererMSP` | `orderer.suraksh.local:7050` | `etcdraft` ordering service with TLS & Channel Participation API (`7053`) |

---

## 5. Smart Contract (`SurakshAuditContract` — `suraksh-audit`)

Implemented in [surakshAuditContract.js](file:///c:/Users/chodi/Desktop/Suraksh_Secure_Question_Paper_System/blockchain/chaincode/suraksh-audit/lib/surakshAuditContract.js):

- `RecordPaperGenerated(eventId, paperId, documentHash, generatorId, timestamp, metadata)` — `ExamAuthorityMSP` only; validates 64-char hex SHA-256, rejects duplicate `eventId` and duplicate paper generation.
- `RecordPaperEncrypted(eventId, paperId, encryptedPackageHash, encryptionAlgorithm, timestamp, metadata)` — `ExamAuthorityMSP` only; requires `GENERATED` state; records encrypted package SHA-256 and algorithm (`AES-256-GCM`).
- `RecordPaperReleased(eventId, paperId, scheduledReleaseTime, actualReleaseTime, metadata)` — `ExamAuthorityMSP` only; requires `ENCRYPTED` (or already `RELEASED`/`DOWNLOADED`) state; records release timestamps without releasing any encryption keys.
- `RecordPaperDownloaded(eventId, paperId, examinationCenterId, encryptedPackageHash, timestamp, metadata)` — `ExamCenterMSP` only; requires `releaseStatus === 'RELEASED'` and matching `encryptedPackageHash`.
- `RecordIntegrityVerification(eventId, paperId, expectedHash, actualHash, verificationStatus, timestamp)` — `ExamCenterMSP` or `AuditorMSP`; retrieves the trusted `encryptedPackageHash` from the ledger and independently computes `PASS` or `FAIL` (never trusts client-supplied `verificationStatus`).
- `GetPaperHistory(paperId)` — Returns chronological lifecycle audit events.
- `GetLatestPaperRecord(paperId)` — Returns latest committed lifecycle state, hashes, release status, and latest `txId`.
- `GetTransactionHistory(paperId)` — Returns Fabric `getHistoryForKey` ledger transactions and event history.

---

## 6. Node.js Fabric Gateway API (`blockchain/gateway`)

All `/audit/*` routes require `X-Internal-Api-Key` matching `GATEWAY_INTERNAL_API_KEY`.

- `GET /health` — Verifies gRPC/TLS connection to Fabric peers and `suraksh-audit` chaincode.
- `POST /audit/paper-generated` — Submits `RecordPaperGenerated` and waits for commit confirmation.
- `POST /audit/paper-encrypted` — Submits `RecordPaperEncrypted` and waits for commit confirmation.
- `POST /audit/paper-released` — Submits `RecordPaperReleased` and waits for commit confirmation.
- `POST /audit/paper-downloaded` — Submits `RecordPaperDownloaded` and waits for commit confirmation.
- `POST /audit/verify-integrity` — Submits `RecordIntegrityVerification` (`200` on `PASS`, `422` on `FAIL`).
- `GET /audit/paper/:paperId` — Evaluates `GetPaperHistory`.
- `GET /audit/paper/:paperId/latest` — Evaluates `GetLatestPaperRecord`.
- `GET /audit/paper/:paperId/transactions` — Evaluates `GetTransactionHistory`.

---

## 7. FastAPI Integration & Database Outbox

- **Service**: [blockchain_service.py](file:///c:/Users/chodi/Desktop/Suraksh_Secure_Question_Paper_System/backend/app/services/blockchain_service.py)
- **Outbox Table**: `blockchain_audit_outbox` ([007_blockchain_audit_outbox.sql](file:///c:/Users/chodi/Desktop/Suraksh_Secure_Question_Paper_System/backend/migrations/007_blockchain_audit_outbox.sql)) tracks `PENDING`, `SUBMITTED`, `COMMITTED`, and `FAILED` events with `event_id`, `fabric_tx_id`, `block_number`, `msp_id`, and `retry_count`.
- **Integration Points in [main.py](file:///c:/Users/chodi/Desktop/Suraksh_Secure_Question_Paper_System/backend/app/main.py)**:
  - `POST /api/exam/generate` → `record_paper_generated`
  - `POST /api/exam/{paper_id}/secure` → `record_paper_encrypted`
  - `POST /api/controller/paper-assignments` → `record_paper_released`
  - `POST /api/exam/{paper_id}/verify`, `GET /api/exam/{paper_id}/secure-download`, `GET /api/exam/{paper_id}/shared-download`, `GET /api/exam/{paper_id}/timed-release` → `verify_paper_integrity` (fails closed with HTTP `422` and blocks decryption on mismatch or unavailable verification) + `record_paper_downloaded`.
- **New Read/Verify APIs**:
  - `GET /api/blockchain/status`
  - `GET /api/blockchain/outbox`
  - `POST /api/blockchain/outbox/flush`
  - `GET /api/blockchain/papers/{paper_id}/history`
  - `GET /api/blockchain/papers/{paper_id}/latest`
  - `GET /api/blockchain/papers/{paper_id}/transactions`
  - `POST /api/blockchain/papers/{paper_id}/verify`

---

## 8. Docker & Execution Commands

### Prerequisites
- Docker Desktop running
- Node.js 18+ / Python 3.11+

### 1. Generate Crypto Material & Channel Genesis Block
```powershell
$netDir = (Resolve-Path "blockchain\network").Path
docker run --rm -v "${netDir}:/work" -w /work hyperledger/fabric-tools:2.5.9 sh -c "rm -rf organizations channel-artifacts && mkdir -p channel-artifacts && cryptogen generate --config=crypto-config.yaml --output=organizations && FABRIC_CFG_PATH=/work configtxgen -profile SurakshChannel -outputBlock channel-artifacts/suraksh-channel.block -channelID suraksh-channel"
```

### 2. Start Fabric Network & Create Channel
```powershell
docker compose -f blockchain/network/docker-compose.fabric.yml up -d
docker exec suraksh-fabric-tools bash /opt/suraksh/network/scripts/create-channel.sh
```

### 3. Deploy & Start Chaincode (`suraksh-audit` CCAAS)
```powershell
docker exec suraksh-fabric-tools bash /opt/suraksh/network/scripts/deploy-chaincode.sh
docker build -t suraksh-audit-cc:1.0 blockchain/chaincode/suraksh-audit
$ccId = (Get-Content blockchain/network/channel-artifacts/chaincode_package_id.txt).Trim()
docker run -d --name suraksh-audit-cc --network suraksh_fabric -e CHAINCODE_ID="$ccId" suraksh-audit-cc:1.0
```

### 4. Start Node.js Fabric Gateway
```powershell
cd blockchain\gateway
cp .env.example .env   # set GATEWAY_INTERNAL_API_KEY
npm install
node src\server.js
```

### 5. Configure & Run FastAPI Backend
In `backend/.env.development` (or `backend/.env`), set:
```env
FABRIC_ENABLED=true
FABRIC_GATEWAY_URL=http://127.0.0.1:4000
FABRIC_INTERNAL_API_KEY=<same-key-as-gateway>
```
Then apply migration `007` and start Uvicorn:
```powershell
cd backend
$env:APP_ENV="development"
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

### 6. Shutdown & Cleanup
```powershell
docker rm -f suraksh-audit-cc
docker compose -f blockchain/network/docker-compose.fabric.yml down -v
```

---

## 9. Testing

### Chaincode Unit Tests
```powershell
cd blockchain\chaincode\suraksh-audit
npm install
node --test test\surakshAuditContract.test.js
```

### FastAPI Outbox & Live Fabric Integration Tests
```powershell
cd backend
$env:APP_ENV="development"
$env:SURAKSH_RUN_LIVE_FABRIC_TESTS="1"
$env:FABRIC_INTERNAL_API_KEY="<your-gateway-key>"
python -m unittest tests/test_blockchain_integration.py -v
```

---

## 10. Troubleshooting & Known Limitations
- **Docker Desktop on Windows chaincode builds**: Peer-driven Docker-in-Docker chaincode builds can hit `docker.proxy.sock: write: broken pipe` on Windows; this setup uses Fabric 2.5's official **Chaincode-as-a-Service (CCAAS)** (`suraksh-audit-cc`) to avoid Docker-socket build issues.
- **Pre-existing papers**: Papers secured before Fabric was enabled will not have `PAPER_GENERATED`/`PAPER_ENCRYPTED` entries on-chain; `verify_paper_integrity` fails closed when `FABRIC_ENABLED=true`.
- **Single-orderer development topology**: Uses a single `etcdraft` orderer and 1 peer per org for local development; production deployments should use multi-node Raft orderers, Fabric CA enrollment, and HSM/KMS-backed keys.

---

## 11. File Inventory

### Newly Created Files
- `blockchain/network/crypto-config.yaml`
- `blockchain/network/configtx.yaml`
- `blockchain/network/docker-compose.fabric.yml`
- `blockchain/network/scripts/create-channel.sh`
- `blockchain/network/scripts/deploy-chaincode.sh`
- `blockchain/chaincode/suraksh-audit/package.json`
- `blockchain/chaincode/suraksh-audit/index.js`
- `blockchain/chaincode/suraksh-audit/Dockerfile`
- `blockchain/chaincode/suraksh-audit/lib/surakshAuditContract.js`
- `blockchain/chaincode/suraksh-audit/test/surakshAuditContract.test.js`
- `blockchain/gateway/package.json`
- `blockchain/gateway/.env.example`
- `blockchain/gateway/Dockerfile`
- `blockchain/gateway/src/server.js`
- `blockchain/gateway/src/fabricConnection.js`
- `blockchain/gateway/src/middleware/internalAuth.js`
- `blockchain/gateway/src/services/auditService.js`
- `blockchain/gateway/src/controllers/auditController.js`
- `blockchain/gateway/src/controllers/verificationController.js`
- `backend/migrations/007_blockchain_audit_outbox.sql`
- `backend/app/services/blockchain_service.py`
- `backend/tests/test_blockchain_integration.py`
- `blockchain/README.md`

### Modified Existing Files
- `backend/app/config.py`
- `backend/.env.example`
- `backend/app/services/schema.py`
- `backend/app/services/security.py`
- `backend/app/main.py`
- `frontend/src/main.jsx`
- `frontend/src/style.css`
- `.gitignore`
