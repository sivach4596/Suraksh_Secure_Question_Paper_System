"use strict";

const crypto = require("node:crypto");

function requireInternalAuth(req, res, next) {
  const expectedKey = process.env.GATEWAY_INTERNAL_API_KEY;
  if (!expectedKey || expectedKey.trim().length < 16) {
    return res.status(503).json({ error: "Gateway internal authentication is not configured." });
  }

  const provided = req.get("x-internal-api-key") || "";
  const expectedBuf = Buffer.from(expectedKey.trim(), "utf8");
  const providedBuf = Buffer.from(provided, "utf8");

  if (expectedBuf.length !== providedBuf.length || !crypto.timingSafeEqual(expectedBuf, providedBuf)) {
    return res.status(401).json({ error: "Unauthorized internal gateway request." });
  }
  return next();
}

module.exports = { requireInternalAuth };
