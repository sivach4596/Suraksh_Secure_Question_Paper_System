"use strict";

const auditService = require("../services/auditService");

async function postVerifyIntegrity(req, res) {
  try {
    const result = await auditService.recordIntegrityVerification(req.body || {});
    const status = result.record?.verificationStatus === "PASS" ? 200 : 422;
    return res.status(status).json(result);
  } catch (err) {
    const msg = err?.details?.[0]?.message || err?.message || "Integrity verification failed";
    if (msg.includes("Duplicate eventId")) return res.status(409).json({ error: msg });
    if (msg.includes("Unauthorized organization")) return res.status(403).json({ error: msg });
    if (msg.includes("no encrypted package hash") || msg.includes("Invalid SHA-256") || msg.includes("Missing or invalid")) {
      return res.status(400).json({ error: msg });
    }
    return res.status(502).json({ error: msg });
  }
}

module.exports = { postVerifyIntegrity };
