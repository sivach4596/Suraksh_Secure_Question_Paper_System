"use strict";

const { TextDecoder } = require("node:util");
const fabricConnection = require("../fabricConnection");

const decoder = new TextDecoder();

function parseContractResult(bytes) {
  const text = decoder.decode(bytes);
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

async function submitAndConfirm(orgKey, fnName, args) {
  const conn = fabricConnection.getContract(orgKey);
  const commit = await conn.contract.submitAsync(fnName, {
    arguments: args.map((a) => (typeof a === "string" ? a : JSON.stringify(a))),
  });
  const status = await commit.getStatus();
  if (!status.successful) {
    throw new Error(
      `Fabric transaction ${status.transactionId} failed with validation code ${status.code}`
    );
  }
  const result = parseContractResult(commit.getResult());
  return {
    txId: status.transactionId,
    blockNumber: status.blockNumber !== undefined ? String(status.blockNumber) : null,
    mspId: conn.mspId,
    committed: true,
    record: result,
  };
}

async function evaluateQuery(orgKey, fnName, args) {
  const conn = fabricConnection.getContract(orgKey);
  const bytes = await conn.contract.evaluateTransaction(
    fnName,
    ...args.map((a) => String(a))
  );
  return parseContractResult(bytes);
}

async function recordPaperGenerated({ eventId, paperId, documentHash, generatorId, timestamp, metadata }) {
  return submitAndConfirm("examAuthority", "RecordPaperGenerated", [
    eventId,
    paperId,
    documentHash,
    generatorId,
    timestamp,
    JSON.stringify(metadata || {}),
  ]);
}

async function recordPaperEncrypted({ eventId, paperId, encryptedPackageHash, encryptionAlgorithm, timestamp, metadata }) {
  return submitAndConfirm("examAuthority", "RecordPaperEncrypted", [
    eventId,
    paperId,
    encryptedPackageHash,
    encryptionAlgorithm,
    timestamp,
    JSON.stringify(metadata || {}),
  ]);
}

async function recordPaperReleased({ eventId, paperId, scheduledReleaseTime, actualReleaseTime, metadata }) {
  return submitAndConfirm("examAuthority", "RecordPaperReleased", [
    eventId,
    paperId,
    scheduledReleaseTime,
    actualReleaseTime,
    JSON.stringify(metadata || {}),
  ]);
}

async function recordPaperDownloaded({ eventId, paperId, examinationCenterId, encryptedPackageHash, timestamp, metadata }) {
  return submitAndConfirm("examCenter", "RecordPaperDownloaded", [
    eventId,
    paperId,
    examinationCenterId,
    encryptedPackageHash,
    timestamp,
    JSON.stringify(metadata || {}),
  ]);
}

async function recordIntegrityVerification({ eventId, paperId, expectedHash, actualHash, verificationStatus, timestamp, role }) {
  const orgKey = role === "AUDITOR" ? "auditor" : "examCenter";
  return submitAndConfirm(orgKey, "RecordIntegrityVerification", [
    eventId,
    paperId,
    expectedHash || "",
    actualHash,
    verificationStatus || "",
    timestamp,
  ]);
}

async function getPaperHistory(paperId) {
  return evaluateQuery("auditor", "GetPaperHistory", [paperId]);
}

async function getLatestPaperRecord(paperId) {
  return evaluateQuery("auditor", "GetLatestPaperRecord", [paperId]);
}

async function getTransactionHistory(paperId) {
  return evaluateQuery("auditor", "GetTransactionHistory", [paperId]);
}

module.exports = {
  recordPaperGenerated,
  recordPaperEncrypted,
  recordPaperReleased,
  recordPaperDownloaded,
  recordIntegrityVerification,
  getPaperHistory,
  getLatestPaperRecord,
  getTransactionHistory,
};
