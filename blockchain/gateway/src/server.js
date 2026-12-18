"use strict";

require("dotenv").config();
const express = require("express");
const fabricConnection = require("./fabricConnection");
const { requireInternalAuth } = require("./middleware/internalAuth");
const auditController = require("./controllers/auditController");
const verificationController = require("./controllers/verificationController");

const app = express();
app.use(express.json({ limit: "1mb" }));

app.get("/health", async (_req, res) => {
  try {
    const health = await fabricConnection.checkHealth();
    return res.json({ status: "ok", fabric: health });
  } catch (err) {
    return res.status(503).json({
      status: "degraded",
      fabric: {
        connected: false,
        channel: fabricConnection.channelName,
        chaincode: fabricConnection.chaincodeName,
        error: err?.message || "Fabric peer unreachable",
      },
    });
  }
});

app.use("/audit", requireInternalAuth);

app.post("/audit/paper-generated", auditController.postPaperGenerated);
app.post("/audit/paper-encrypted", auditController.postPaperEncrypted);
app.post("/audit/paper-released", auditController.postPaperReleased);
app.post("/audit/paper-downloaded", auditController.postPaperDownloaded);
app.post("/audit/verify-integrity", verificationController.postVerifyIntegrity);

app.get("/audit/paper/:paperId", auditController.getPaperHistory);
app.get("/audit/paper/:paperId/latest", auditController.getLatestPaperRecord);
app.get("/audit/paper/:paperId/transactions", auditController.getTransactionHistory);

const port = Number(process.env.PORT || 4000);
const host = process.env.HOST || "127.0.0.1";

const server = app.listen(port, host, () => {
  console.log(`[suraksh-fabric-gateway] listening on http://${host}:${port}`);
});

function shutdown() {
  console.log("[suraksh-fabric-gateway] shutting down...");
  server.close(() => {
    fabricConnection.closeAll();
    process.exit(0);
  });
}

process.on("SIGINT", shutdown);
process.on("SIGTERM", shutdown);
