"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const SurakshAuditContract = require("../lib/surakshAuditContract");

const HASH_DOC = "a".repeat(64);
const HASH_ENC = "b".repeat(64);
const HASH_TAMPERED = "c".repeat(64);

function createMockContext(mspId = "ExamAuthorityMSP", txId = "tx-1") {
  const store = new Map();
  const events = [];
  const historyByKey = new Map();

  const makeKey = (objectType, attrs) => `${objectType}\x00${attrs.join("\x00")}`;

  const stub = {
    createCompositeKey(objectType, attrs) {
      return makeKey(objectType, attrs);
    },
    async getState(key) {
      return store.get(key) || Buffer.alloc(0);
    },
    async putState(key, value) {
      const buf = Buffer.isBuffer(value) ? value : Buffer.from(value);
      store.set(key, buf);
      if (!historyByKey.has(key)) historyByKey.set(key, []);
      historyByKey.get(key).push({
        txId: stub._txId,
        isDelete: false,
        timestamp: { seconds: Math.floor(Date.now() / 1000), nanos: 0 },
        value: buf,
      });
    },
    async getStateByPartialCompositeKey(objectType, attrs) {
      const prefix = makeKey(objectType, attrs) + "\x00";
      const entries = [...store.entries()]
        .filter(([k]) => k.startsWith(prefix))
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([key, value]) => ({ key, value }));
      let idx = 0;
      return {
        async next() {
          if (idx >= entries.length) return { done: true };
          const item = entries[idx++];
          return { done: false, value: item };
        },
        async close() {},
      };
    },
    async getHistoryForKey(key) {
      const entries = [...(historyByKey.get(key) || [])];
      let idx = 0;
      return {
        async next() {
          if (idx >= entries.length) return { done: true };
          return { done: false, value: entries[idx++] };
        },
        async close() {},
      };
    },
    setEvent(name, payload) {
      events.push({ name, payload });
    },
    getTxID() {
      return stub._txId;
    },
    getTxTimestamp() {
      return { seconds: 1734336000, nanos: 0 };
    },
    _txId: txId,
  };

  const clientIdentity = {
    _mspId: mspId,
    _id: `x509::CN=User1@${mspId}`,
    getMSPID() {
      return this._mspId;
    },
    getID() {
      return this._id;
    },
  };

  return {
    stub,
    clientIdentity,
    events,
    setCaller(newMsp, newTxId) {
      clientIdentity._mspId = newMsp;
      clientIdentity._id = `x509::CN=User1@${newMsp}`;
      if (newTxId) stub._txId = newTxId;
    },
  };
}

test("Full valid paper lifecycle and history retrieval", async () => {
  const contract = new SurakshAuditContract();
  const ctx = createMockContext("ExamAuthorityMSP", "tx-gen");

  const genRes = JSON.parse(
    await contract.RecordPaperGenerated(
      ctx,
      "evt-1",
      "paper-100",
      HASH_DOC,
      "controller-1",
      "2026-12-16T10:00:00Z",
      JSON.stringify({ examName: "CS101" })
    )
  );
  assert.equal(genRes.eventType, "PAPER_GENERATED");
  assert.equal(genRes.mspId, "ExamAuthorityMSP");

  ctx.setCaller("ExamAuthorityMSP", "tx-enc");
  const encRes = JSON.parse(
    await contract.RecordPaperEncrypted(
      ctx,
      "evt-2",
      "paper-100",
      HASH_ENC,
      "AES-256-GCM",
      "2026-12-16T10:01:00Z",
      "{}"
    )
  );
  assert.equal(encRes.eventType, "PAPER_ENCRYPTED");
  assert.equal(encRes.encryptedPackageHash, HASH_ENC);

  ctx.setCaller("ExamAuthorityMSP", "tx-rel");
  const relRes = JSON.parse(
    await contract.RecordPaperReleased(
      ctx,
      "evt-3",
      "paper-100",
      "2026-12-16T11:00:00Z",
      "2026-12-16T11:00:05Z",
      "{}"
    )
  );
  assert.equal(relRes.eventType, "PAPER_RELEASED");

  ctx.setCaller("ExamCenterMSP", "tx-ver-pass");
  const verPass = JSON.parse(
    await contract.RecordIntegrityVerification(
      ctx,
      "evt-4",
      "paper-100",
      HASH_ENC,
      HASH_ENC,
      "FAIL", // chaincode must ignore supplied status and compute PASS
      "2026-12-16T11:01:00Z"
    )
  );
  assert.equal(verPass.verificationStatus, "PASS");

  ctx.setCaller("ExamCenterMSP", "tx-dl");
  const dlRes = JSON.parse(
    await contract.RecordPaperDownloaded(
      ctx,
      "evt-5",
      "paper-100",
      "center-42",
      HASH_ENC,
      "2026-12-16T11:01:05Z",
      "{}"
    )
  );
  assert.equal(dlRes.eventType, "PAPER_DOWNLOADED");
  assert.equal(dlRes.examinationCenterId, "center-42");

  ctx.setCaller("AuditorMSP", "tx-ver-fail");
  const verFail = JSON.parse(
    await contract.RecordIntegrityVerification(
      ctx,
      "evt-6",
      "paper-100",
      HASH_ENC,
      HASH_TAMPERED,
      "PASS", // chaincode must ignore supplied status and compute FAIL
      "2026-12-16T11:02:00Z"
    )
  );
  assert.equal(verFail.verificationStatus, "FAIL");
  assert.equal(verFail.expectedHash, HASH_ENC);
  assert.equal(verFail.actualHash, HASH_TAMPERED);

  const history = JSON.parse(await contract.GetPaperHistory(ctx, "paper-100"));
  assert.equal(history.length, 6);
  assert.deepEqual(
    history.map((e) => e.eventType),
    [
      "PAPER_GENERATED",
      "PAPER_ENCRYPTED",
      "PAPER_RELEASED",
      "INTEGRITY_VERIFICATION",
      "PAPER_DOWNLOADED",
      "INTEGRITY_VERIFICATION",
    ]
  );

  const latest = JSON.parse(await contract.GetLatestPaperRecord(ctx, "paper-100"));
  assert.equal(latest.lifecycleState, "DOWNLOADED");
  assert.equal(latest.generatedDocumentHash, HASH_DOC);
  assert.equal(latest.encryptedPackageHash, HASH_ENC);
  assert.equal(latest.releaseStatus, "RELEASED");

  const txHist = JSON.parse(await contract.GetTransactionHistory(ctx, "paper-100"));
  assert.equal(txHist.events.length, 6);
  assert.equal(txHist.ledgerTransactions.length, 6);
});

test("Rejects duplicate eventId", async () => {
  const contract = new SurakshAuditContract();
  const ctx = createMockContext("ExamAuthorityMSP", "tx-1");
  await contract.RecordPaperGenerated(ctx, "dup-evt", "paper-1", HASH_DOC, "gen", "2026-12-16T10:00:00Z", "{}");
  await assert.rejects(
    () => contract.RecordPaperGenerated(ctx, "dup-evt", "paper-2", HASH_DOC, "gen", "2026-12-16T10:00:00Z", "{}"),
    /Duplicate eventId/
  );
});

test("Rejects unauthorized organizations", async () => {
  const contract = new SurakshAuditContract();
  const ctx = createMockContext("AuditorMSP", "tx-1");
  await assert.rejects(
    () => contract.RecordPaperGenerated(ctx, "evt-unauth", "paper-1", HASH_DOC, "gen", "2026-12-16T10:00:00Z", "{}"),
    /Unauthorized organization 'AuditorMSP'/
  );

  ctx.setCaller("ExamAuthorityMSP", "tx-2");
  await contract.RecordPaperGenerated(ctx, "evt-1", "paper-1", HASH_DOC, "gen", "2026-12-16T10:00:00Z", "{}");
  await contract.RecordPaperEncrypted(ctx, "evt-2", "paper-1", HASH_ENC, "AES-256-GCM", "2026-12-16T10:01:00Z", "{}");
  await contract.RecordPaperReleased(ctx, "evt-3", "paper-1", "2026-12-16T11:00:00Z", "2026-12-16T11:00:00Z", "{}");

  await assert.rejects(
    () => contract.RecordPaperDownloaded(ctx, "evt-4", "paper-1", "c1", HASH_ENC, "2026-12-16T11:01:00Z", "{}"),
    /Unauthorized organization 'ExamAuthorityMSP'/
  );
});

test("Rejects invalid hashes and invalid lifecycle transitions", async () => {
  const contract = new SurakshAuditContract();
  const ctx = createMockContext("ExamAuthorityMSP", "tx-1");

  await assert.rejects(
    () => contract.RecordPaperGenerated(ctx, "evt-bad-hash", "paper-1", "not-a-sha256", "gen", "2026-12-16T10:00:00Z", "{}"),
    /Invalid SHA-256 hash/
  );

  await assert.rejects(
    () => contract.RecordPaperEncrypted(ctx, "evt-no-gen", "paper-missing", HASH_ENC, "AES-256-GCM", "2026-12-16T10:01:00Z", "{}"),
    /has not been generated/
  );

  await contract.RecordPaperGenerated(ctx, "evt-1", "paper-1", HASH_DOC, "gen", "2026-12-16T10:00:00Z", "{}");
  await assert.rejects(
    () => contract.RecordPaperReleased(ctx, "evt-early-rel", "paper-1", "2026-12-16T11:00:00Z", "2026-12-16T11:00:00Z", "{}"),
    /must be generated and encrypted before release/
  );
});
