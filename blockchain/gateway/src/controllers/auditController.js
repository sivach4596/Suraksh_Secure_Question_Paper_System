"use strict";

const auditService = require("../services/auditService");

function mapFabricError(err) {
  const msg = err?.details?.[0]?.message || err?.message || "Fabric gateway error";
  if (msg.includes("Duplicate eventId")) return { status: 409, message: msg };
  if (msg.includes("Unauthorized organization")) return { status: 403, message: msg };
  if (msg.includes("Invalid lifecycle transition") || msg.includes("Invalid SHA-256") || msg.includes("Missing or invalid")) {
    return { status: 400, message: msg };
  }
  if (msg.includes("not found on ledger")) return { status: 404, message: msg };
  return { status: 502, message: msg };
}

async function postPaperGenerated(req, res) {
  try {
    const result = await auditService.recordPaperGenerated(req.body || {});
    return res.status(201).json(result);
  } catch (err) {
    const mapped = mapFabricError(err);
    return res.status(mapped.status).json({ error: mapped.message });
  }
}

async function postPaperEncrypted(req, res) {
  try {
    const result = await auditService.recordPaperEncrypted(req.body || {});
    return res.status(201).json(result);
  } catch (err) {
    const mapped = mapFabricError(err);
    return res.status(mapped.status).json({ error: mapped.message });
  }
}

async function postPaperReleased(req, res) {
  try {
    const result = await auditService.recordPaperReleased(req.body || {});
    return res.status(201).json(result);
  } catch (err) {
    const mapped = mapFabricError(err);
    return res.status(mapped.status).json({ error: mapped.message });
  }
}

async function postPaperDownloaded(req, res) {
  try {
    const result = await auditService.recordPaperDownloaded(req.body || {});
    return res.status(201).json(result);
  } catch (err) {
    const mapped = mapFabricError(err);
    return res.status(mapped.status).json({ error: mapped.message });
  }
}

async function getPaperHistory(req, res) {
  try {
    const events = await auditService.getPaperHistory(req.params.paperId);
    return res.json({ paperId: req.params.paperId, events });
  } catch (err) {
    const mapped = mapFabricError(err);
    return res.status(mapped.status).json({ error: mapped.message });
  }
}

async function getLatestPaperRecord(req, res) {
  try {
    const record = await auditService.getLatestPaperRecord(req.params.paperId);
    return res.json({ paperId: req.params.paperId, record });
  } catch (err) {
    const mapped = mapFabricError(err);
    return res.status(mapped.status).json({ error: mapped.message });
  }
}

async function getTransactionHistory(req, res) {
  try {
    const history = await auditService.getTransactionHistory(req.params.paperId);
    return res.json(history);
  } catch (err) {
    const mapped = mapFabricError(err);
    return res.status(mapped.status).json({ error: mapped.message });
  }
}

module.exports = {
  postPaperGenerated,
  postPaperEncrypted,
  postPaperReleased,
  postPaperDownloaded,
  getPaperHistory,
  getLatestPaperRecord,
  getTransactionHistory,
};
