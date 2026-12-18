"use strict";

const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const grpc = require("@grpc/grpc-js");
const { connect, signers } = require("@hyperledger/fabric-gateway");

const ORG_CONFIGS = {
  examAuthority: {
    mspEnv: "EXAM_AUTHORITY_MSP_ID",
    defaultMsp: "ExamAuthorityMSP",
    domain: "examauthority.suraksh.local",
    endpointEnv: "EXAM_AUTHORITY_PEER_ENDPOINT",
    defaultEndpoint: "127.0.0.1:7051",
    aliasEnv: "EXAM_AUTHORITY_PEER_HOST_ALIAS",
    defaultAlias: "peer0.examauthority.suraksh.local",
  },
  examCenter: {
    mspEnv: "EXAM_CENTER_MSP_ID",
    defaultMsp: "ExamCenterMSP",
    domain: "examcenter.suraksh.local",
    endpointEnv: "EXAM_CENTER_PEER_ENDPOINT",
    defaultEndpoint: "127.0.0.1:8051",
    aliasEnv: "EXAM_CENTER_PEER_HOST_ALIAS",
    defaultAlias: "peer0.examcenter.suraksh.local",
  },
  auditor: {
    mspEnv: "AUDITOR_MSP_ID",
    defaultMsp: "AuditorMSP",
    domain: "auditor.suraksh.local",
    endpointEnv: "AUDITOR_PEER_ENDPOINT",
    defaultEndpoint: "127.0.0.1:9051",
    aliasEnv: "AUDITOR_PEER_HOST_ALIAS",
    defaultAlias: "peer0.auditor.suraksh.local",
  },
};

class FabricConnectionManager {
  constructor() {
    this.channelName = process.env.FABRIC_CHANNEL_NAME || "suraksh-channel";
    this.chaincodeName = process.env.FABRIC_CHAINCODE_NAME || "suraksh-audit";
    this.cryptoBasePath = path.resolve(
      process.env.FABRIC_CRYPTO_BASE_PATH || path.join(__dirname, "..", "..", "network", "organizations")
    );
    this.connections = new Map();
  }

  _firstFileInDir(dirPath) {
    const files = fs.readdirSync(dirPath).filter((f) => !f.startsWith("."));
    if (files.length === 0) {
      throw new Error(`No credential files found in ${dirPath}`);
    }
    return path.join(dirPath, files[0]);
  }

  _buildOrgConnection(orgKey) {
    const cfg = ORG_CONFIGS[orgKey];
    if (!cfg) {
      throw new Error(`Unknown Fabric organization key: ${orgKey}`);
    }

    const mspId = process.env[cfg.mspEnv] || cfg.defaultMsp;
    const peerEndpoint = process.env[cfg.endpointEnv] || cfg.defaultEndpoint;
    const peerHostAlias = process.env[cfg.aliasEnv] || cfg.defaultAlias;

    const orgBase = path.join(this.cryptoBasePath, "peerOrganizations", cfg.domain);
    const tlsCertPath = path.join(orgBase, "peers", `peer0.${cfg.domain}`, "tls", "ca.crt");
    const userBase = path.join(orgBase, "users", `User1@${cfg.domain}`, "msp");
    const certPath = this._firstFileInDir(path.join(userBase, "signcerts"));
    const keyPath = this._firstFileInDir(path.join(userBase, "keystore"));

    const tlsRootCert = fs.readFileSync(tlsCertPath);
    const certBytes = fs.readFileSync(certPath);
    const keyPem = fs.readFileSync(keyPath);

    const client = new grpc.Client(peerEndpoint, grpc.credentials.createSsl(tlsRootCert), {
      "grpc.ssl_target_name_override": peerHostAlias,
    });

    const privateKey = crypto.createPrivateKey(keyPem);
    const gateway = connect({
      client,
      identity: { mspId, credentials: certBytes },
      signer: signers.newPrivateKeySigner(privateKey),
      evaluateOptions: () => ({ deadline: Date.now() + 5000 }),
      endorseOptions: () => ({ deadline: Date.now() + 15000 }),
      submitOptions: () => ({ deadline: Date.now() + 15000 }),
      commitStatusOptions: () => ({ deadline: Date.now() + 60000 }),
    });

    const network = gateway.getNetwork(this.channelName);
    const contract = network.getContract(this.chaincodeName);

    return { orgKey, mspId, peerEndpoint, client, gateway, contract };
  }

  getContract(orgKey) {
    if (!this.connections.has(orgKey)) {
      this.connections.set(orgKey, this._buildOrgConnection(orgKey));
    }
    return this.connections.get(orgKey);
  }

  async checkHealth() {
    const conn = this.getContract("auditor");
    try {
      await conn.contract.evaluateTransaction("GetLatestPaperRecord", "__health_probe__");
      return { connected: true, channel: this.channelName, chaincode: this.chaincodeName, mspId: conn.mspId };
    } catch (err) {
      const msg = err?.message || String(err);
      if (msg.includes("not found on ledger")) {
        return { connected: true, channel: this.channelName, chaincode: this.chaincodeName, mspId: conn.mspId };
      }
      throw err;
    }
  }

  closeAll() {
    for (const conn of this.connections.values()) {
      try {
        conn.gateway.close();
      } catch {}
      try {
        conn.client.close();
      } catch {}
    }
    this.connections.clear();
  }
}

module.exports = new FabricConnectionManager();
