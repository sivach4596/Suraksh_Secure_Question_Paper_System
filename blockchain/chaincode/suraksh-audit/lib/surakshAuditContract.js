"use strict";

const { Contract } = require("fabric-contract-api");

const SHA256_HEX_REGEX = /^[a-f0-9]{64}$/;

const EXAM_AUTHORITY_MSP = "ExamAuthorityMSP";
const EXAM_CENTER_MSP = "ExamCenterMSP";
const AUDITOR_MSP = "AuditorMSP";

class SurakshAuditContract extends Contract {
  constructor() {
    super("SurakshAuditContract");
  }

  _requireNonEmpty(value, fieldName) {
    if (typeof value !== "string" || value.trim().length === 0) {
      throw new Error(`Missing or invalid mandatory field: ${fieldName}`);
    }
    return value.trim();
  }

  _validateSha256(hash, fieldName) {
    const normalized = this._requireNonEmpty(hash, fieldName).toLowerCase();
    if (!SHA256_HEX_REGEX.test(normalized)) {
      throw new Error(`Invalid SHA-256 hash for ${fieldName}: must be a 64-character hex string.`);
    }
    return normalized;
  }

  _parseMetadata(metadata) {
    if (metadata === undefined || metadata === null || metadata === "") {
      return {};
    }
    if (typeof metadata === "object") {
      return metadata;
    }
    try {
      const parsed = JSON.parse(metadata);
      if (parsed && typeof parsed === "object") {
        return parsed;
      }
      return { value: parsed };
    } catch {
      throw new Error("metadata must be a valid JSON string or object.");
    }
  }

  _requireMsp(ctx, allowedMsps, action) {
    const mspId = ctx.clientIdentity.getMSPID();
    if (!allowedMsps.includes(mspId)) {
      throw new Error(
        `Unauthorized organization '${mspId}' for ${action}. Allowed: ${allowedMsps.join(", ")}.`
      );
    }
    return mspId;
  }

  _txTimestampIso(ctx) {
    const ts = ctx.stub.getTxTimestamp();
    if (!ts || ts.seconds === undefined) {
      return new Date().toISOString();
    }
    const seconds = Number(ts.seconds.low !== undefined ? ts.seconds.low : ts.seconds);
    const nanos = Number(ts.nanos || 0);
    return new Date(seconds * 1000 + Math.floor(nanos / 1e6)).toISOString();
  }

  async _ensureEventNotExists(ctx, eventId) {
    const eventKey = ctx.stub.createCompositeKey("event", [eventId]);
    const existing = await ctx.stub.getState(eventKey);
    if (existing && existing.length > 0) {
      throw new Error(`Duplicate eventId '${eventId}': audit events are immutable.`);
    }
    return eventKey;
  }

  async _getPaperState(ctx, paperId) {
    const paperKey = ctx.stub.createCompositeKey("paper", [paperId]);
    const data = await ctx.stub.getState(paperKey);
    if (!data || data.length === 0) {
      return { paperKey, state: null };
    }
    return { paperKey, state: JSON.parse(data.toString("utf8")) };
  }

  async _commitEvent(ctx, { eventKey, paperId, eventType, eventRecord, paperKey, paperState }) {
    await ctx.stub.putState(eventKey, Buffer.from(JSON.stringify(eventRecord), "utf8"));
    const indexKey = ctx.stub.createCompositeKey("paperEvent", [
      paperId,
      String(paperState.eventCount).padStart(8, "0"),
      eventRecord.eventId,
    ]);
    await ctx.stub.putState(indexKey, Buffer.from(JSON.stringify(eventRecord), "utf8"));
    await ctx.stub.putState(paperKey, Buffer.from(JSON.stringify(paperState), "utf8"));
    ctx.stub.setEvent(eventType, Buffer.from(JSON.stringify({
      eventId: eventRecord.eventId,
      paperId,
      eventType,
      txId: eventRecord.txId,
      mspId: eventRecord.mspId,
    }), "utf8"));
    return eventRecord;
  }

  async RecordPaperGenerated(ctx, eventId, paperId, documentHash, generatorId, timestamp, metadata) {
    const mspId = this._requireMsp(ctx, [EXAM_AUTHORITY_MSP], "RecordPaperGenerated");
    const cleanEventId = this._requireNonEmpty(eventId, "eventId");
    const cleanPaperId = this._requireNonEmpty(paperId, "paperId");
    const cleanHash = this._validateSha256(documentHash, "documentHash");
    const cleanGeneratorId = this._requireNonEmpty(generatorId, "generatorId");
    const cleanTimestamp = this._requireNonEmpty(timestamp, "timestamp");
    const parsedMeta = this._parseMetadata(metadata);

    const eventKey = await this._ensureEventNotExists(ctx, cleanEventId);
    const { paperKey, state } = await this._getPaperState(ctx, cleanPaperId);
    if (state !== null) {
      throw new Error(`Invalid lifecycle transition: paper '${cleanPaperId}' is already generated.`);
    }

    const txId = ctx.stub.getTxID();
    const txTimestamp = this._txTimestampIso(ctx);
    const clientId = ctx.clientIdentity.getID();

    const eventRecord = {
      docType: "auditEvent",
      eventId: cleanEventId,
      paperId: cleanPaperId,
      eventType: "PAPER_GENERATED",
      documentHash: cleanHash,
      generatorId: cleanGeneratorId,
      clientTimestamp: cleanTimestamp,
      txTimestamp,
      mspId,
      clientId,
      txId,
      metadata: parsedMeta,
    };

    const paperState = {
      docType: "paperState",
      paperId: cleanPaperId,
      lifecycleState: "GENERATED",
      generatedDocumentHash: cleanHash,
      encryptedPackageHash: null,
      encryptionAlgorithm: null,
      releaseStatus: "NOT_RELEASED",
      scheduledReleaseTime: null,
      actualReleaseTime: null,
      lastVerificationStatus: null,
      latestTxId: txId,
      latestEventId: cleanEventId,
      updatedAt: txTimestamp,
      eventCount: 1,
    };

    await this._commitEvent(ctx, {
      eventKey,
      paperId: cleanPaperId,
      eventType: "PAPER_GENERATED",
      eventRecord,
      paperKey,
      paperState,
    });
    return JSON.stringify(eventRecord);
  }

  async RecordPaperEncrypted(ctx, eventId, paperId, encryptedPackageHash, encryptionAlgorithm, timestamp, metadata) {
    const mspId = this._requireMsp(ctx, [EXAM_AUTHORITY_MSP], "RecordPaperEncrypted");
    const cleanEventId = this._requireNonEmpty(eventId, "eventId");
    const cleanPaperId = this._requireNonEmpty(paperId, "paperId");
    const cleanHash = this._validateSha256(encryptedPackageHash, "encryptedPackageHash");
    const cleanAlgo = this._requireNonEmpty(encryptionAlgorithm, "encryptionAlgorithm");
    const cleanTimestamp = this._requireNonEmpty(timestamp, "timestamp");
    const parsedMeta = this._parseMetadata(metadata);

    const eventKey = await this._ensureEventNotExists(ctx, cleanEventId);
    const { paperKey, state } = await this._getPaperState(ctx, cleanPaperId);
    if (!state) {
      throw new Error(`Invalid lifecycle transition: paper '${cleanPaperId}' has not been generated.`);
    }
    if (state.lifecycleState !== "GENERATED") {
      throw new Error(
        `Invalid lifecycle transition: cannot encrypt paper '${cleanPaperId}' in state '${state.lifecycleState}'.`
      );
    }

    const txId = ctx.stub.getTxID();
    const txTimestamp = this._txTimestampIso(ctx);
    const clientId = ctx.clientIdentity.getID();

    const eventRecord = {
      docType: "auditEvent",
      eventId: cleanEventId,
      paperId: cleanPaperId,
      eventType: "PAPER_ENCRYPTED",
      encryptedPackageHash: cleanHash,
      encryptionAlgorithm: cleanAlgo,
      clientTimestamp: cleanTimestamp,
      txTimestamp,
      mspId,
      clientId,
      txId,
      metadata: parsedMeta,
    };

    const nextState = {
      ...state,
      lifecycleState: "ENCRYPTED",
      encryptedPackageHash: cleanHash,
      encryptionAlgorithm: cleanAlgo,
      latestTxId: txId,
      latestEventId: cleanEventId,
      updatedAt: txTimestamp,
      eventCount: state.eventCount + 1,
    };

    await this._commitEvent(ctx, {
      eventKey,
      paperId: cleanPaperId,
      eventType: "PAPER_ENCRYPTED",
      eventRecord,
      paperKey,
      paperState: nextState,
    });
    return JSON.stringify(eventRecord);
  }

  async RecordPaperReleased(ctx, eventId, paperId, scheduledReleaseTime, actualReleaseTime, metadata) {
    const mspId = this._requireMsp(ctx, [EXAM_AUTHORITY_MSP], "RecordPaperReleased");
    const cleanEventId = this._requireNonEmpty(eventId, "eventId");
    const cleanPaperId = this._requireNonEmpty(paperId, "paperId");
    const cleanScheduled = this._requireNonEmpty(scheduledReleaseTime, "scheduledReleaseTime");
    const cleanActual = this._requireNonEmpty(actualReleaseTime, "actualReleaseTime");
    const parsedMeta = this._parseMetadata(metadata);

    const eventKey = await this._ensureEventNotExists(ctx, cleanEventId);
    const { paperKey, state } = await this._getPaperState(ctx, cleanPaperId);
    if (!state || !state.encryptedPackageHash) {
      throw new Error(`Invalid lifecycle transition: paper '${cleanPaperId}' must be generated and encrypted before release.`);
    }
    if (!["ENCRYPTED", "RELEASED", "DOWNLOADED"].includes(state.lifecycleState)) {
      throw new Error(
        `Invalid lifecycle transition: cannot release paper '${cleanPaperId}' in state '${state.lifecycleState}'.`
      );
    }

    const txId = ctx.stub.getTxID();
    const txTimestamp = this._txTimestampIso(ctx);
    const clientId = ctx.clientIdentity.getID();

    const eventRecord = {
      docType: "auditEvent",
      eventId: cleanEventId,
      paperId: cleanPaperId,
      eventType: "PAPER_RELEASED",
      scheduledReleaseTime: cleanScheduled,
      actualReleaseTime: cleanActual,
      txTimestamp,
      mspId,
      clientId,
      txId,
      metadata: parsedMeta,
    };

    const nextState = {
      ...state,
      lifecycleState: state.lifecycleState === "ENCRYPTED" ? "RELEASED" : state.lifecycleState,
      releaseStatus: "RELEASED",
      scheduledReleaseTime: cleanScheduled,
      actualReleaseTime: cleanActual,
      latestTxId: txId,
      latestEventId: cleanEventId,
      updatedAt: txTimestamp,
      eventCount: state.eventCount + 1,
    };

    await this._commitEvent(ctx, {
      eventKey,
      paperId: cleanPaperId,
      eventType: "PAPER_RELEASED",
      eventRecord,
      paperKey,
      paperState: nextState,
    });
    return JSON.stringify(eventRecord);
  }

  async RecordPaperDownloaded(ctx, eventId, paperId, examinationCenterId, encryptedPackageHash, timestamp, metadata) {
    const mspId = this._requireMsp(ctx, [EXAM_CENTER_MSP], "RecordPaperDownloaded");
    const cleanEventId = this._requireNonEmpty(eventId, "eventId");
    const cleanPaperId = this._requireNonEmpty(paperId, "paperId");
    const cleanCenterId = this._requireNonEmpty(examinationCenterId, "examinationCenterId");
    const cleanHash = this._validateSha256(encryptedPackageHash, "encryptedPackageHash");
    const cleanTimestamp = this._requireNonEmpty(timestamp, "timestamp");
    const parsedMeta = this._parseMetadata(metadata);

    const eventKey = await this._ensureEventNotExists(ctx, cleanEventId);
    const { paperKey, state } = await this._getPaperState(ctx, cleanPaperId);
    if (!state || state.releaseStatus !== "RELEASED") {
      throw new Error(`Invalid lifecycle transition: paper '${cleanPaperId}' has not been released.`);
    }
    if (cleanHash !== state.encryptedPackageHash) {
      throw new Error(
        `Downloaded package hash mismatch for paper '${cleanPaperId}'; download cannot be recorded as valid.`
      );
    }

    const txId = ctx.stub.getTxID();
    const txTimestamp = this._txTimestampIso(ctx);
    const clientId = ctx.clientIdentity.getID();

    const eventRecord = {
      docType: "auditEvent",
      eventId: cleanEventId,
      paperId: cleanPaperId,
      eventType: "PAPER_DOWNLOADED",
      examinationCenterId: cleanCenterId,
      encryptedPackageHash: cleanHash,
      clientTimestamp: cleanTimestamp,
      txTimestamp,
      mspId,
      clientId,
      txId,
      metadata: parsedMeta,
    };

    const nextState = {
      ...state,
      lifecycleState: "DOWNLOADED",
      latestTxId: txId,
      latestEventId: cleanEventId,
      updatedAt: txTimestamp,
      eventCount: state.eventCount + 1,
    };

    await this._commitEvent(ctx, {
      eventKey,
      paperId: cleanPaperId,
      eventType: "PAPER_DOWNLOADED",
      eventRecord,
      paperKey,
      paperState: nextState,
    });
    return JSON.stringify(eventRecord);
  }

  async RecordIntegrityVerification(ctx, eventId, paperId, expectedHash, actualHash, verificationStatus, timestamp) {
    const mspId = this._requireMsp(ctx, [EXAM_CENTER_MSP, AUDITOR_MSP], "RecordIntegrityVerification");
    const cleanEventId = this._requireNonEmpty(eventId, "eventId");
    const cleanPaperId = this._requireNonEmpty(paperId, "paperId");
    const submittedExpected = expectedHash ? this._validateSha256(expectedHash, "expectedHash") : null;
    const cleanActual = this._validateSha256(actualHash, "actualHash");
    const cleanTimestamp = this._requireNonEmpty(timestamp, "timestamp");

    const eventKey = await this._ensureEventNotExists(ctx, cleanEventId);
    const { paperKey, state } = await this._getPaperState(ctx, cleanPaperId);
    if (!state || !state.encryptedPackageHash) {
      throw new Error(`Cannot verify integrity: no encrypted package hash on ledger for paper '${cleanPaperId}'.`);
    }

    const ledgerHash = state.encryptedPackageHash;
    const computedStatus = cleanActual === ledgerHash ? "PASS" : "FAIL";

    const txId = ctx.stub.getTxID();
    const txTimestamp = this._txTimestampIso(ctx);
    const clientId = ctx.clientIdentity.getID();

    const eventRecord = {
      docType: "auditEvent",
      eventId: cleanEventId,
      paperId: cleanPaperId,
      eventType: "INTEGRITY_VERIFICATION",
      expectedHash: ledgerHash,
      submittedExpectedHash: submittedExpected,
      actualHash: cleanActual,
      verificationStatus: computedStatus,
      suppliedStatus: verificationStatus || null,
      clientTimestamp: cleanTimestamp,
      txTimestamp,
      mspId,
      clientId,
      txId,
    };

    const nextState = {
      ...state,
      lastVerificationStatus: computedStatus,
      latestTxId: txId,
      latestEventId: cleanEventId,
      updatedAt: txTimestamp,
      eventCount: state.eventCount + 1,
    };

    await this._commitEvent(ctx, {
      eventKey,
      paperId: cleanPaperId,
      eventType: "INTEGRITY_VERIFICATION",
      eventRecord,
      paperKey,
      paperState: nextState,
    });
    return JSON.stringify(eventRecord);
  }

  async GetPaperHistory(ctx, paperId) {
    const cleanPaperId = this._requireNonEmpty(paperId, "paperId");
    const iterator = await ctx.stub.getStateByPartialCompositeKey("paperEvent", [cleanPaperId]);
    const events = [];
    try {
      while (true) {
        const res = await iterator.next();
        if (res.value && res.value.value) {
          events.push(JSON.parse(res.value.value.toString("utf8")));
        }
        if (res.done) {
          break;
        }
      }
    } finally {
      await iterator.close();
    }
    return JSON.stringify(events);
  }

  async GetLatestPaperRecord(ctx, paperId) {
    const cleanPaperId = this._requireNonEmpty(paperId, "paperId");
    const { state } = await this._getPaperState(ctx, cleanPaperId);
    if (!state) {
      throw new Error(`Paper '${cleanPaperId}' not found on ledger.`);
    }
    return JSON.stringify(state);
  }

  async GetTransactionHistory(ctx, paperId) {
    const cleanPaperId = this._requireNonEmpty(paperId, "paperId");
    const { paperKey, state } = await this._getPaperState(ctx, cleanPaperId);
    if (!state) {
      throw new Error(`Paper '${cleanPaperId}' not found on ledger.`);
    }

    const ledgerTxHistory = [];
    const iterator = await ctx.stub.getHistoryForKey(paperKey);
    try {
      while (true) {
        const res = await iterator.next();
        if (res.value) {
          const ts = res.value.timestamp;
          const seconds = ts && ts.seconds ? Number(ts.seconds.low !== undefined ? ts.seconds.low : ts.seconds) : 0;
          const nanos = ts && ts.nanos ? Number(ts.nanos) : 0;
          ledgerTxHistory.push({
            txId: res.value.txId,
            isDelete: Boolean(res.value.isDelete),
            timestamp: seconds ? new Date(seconds * 1000 + Math.floor(nanos / 1e6)).toISOString() : null,
            state: res.value.value ? JSON.parse(res.value.value.toString("utf8")) : null,
          });
        }
        if (res.done) {
          break;
        }
      }
    } finally {
      await iterator.close();
    }

    const events = JSON.parse(await this.GetPaperHistory(ctx, cleanPaperId));
    return JSON.stringify({
      paperId: cleanPaperId,
      events,
      ledgerTransactions: ledgerTxHistory,
    });
  }
}

module.exports = SurakshAuditContract;
