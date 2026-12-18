#!/usr/bin/env bash
set -euo pipefail

CHANNEL_NAME="suraksh-channel"
CC_NAME="suraksh-audit"
CC_VERSION="${1:-1.0}"
CC_SEQUENCE="${2:-1}"
CC_LABEL="${CC_NAME}_${CC_VERSION}"
CC_PKG="/tmp/${CC_NAME}.tar.gz"
ORDERER_CA="/opt/suraksh/network/organizations/ordererOrganizations/suraksh.local/orderers/orderer.suraksh.local/tls/ca.crt"

set_peer_env() {
  local MSP_ID="$1"
  local PEER_ADDR="$2"
  local ORG_DOMAIN="$3"
  export CORE_PEER_TLS_ENABLED=true
  export CORE_PEER_LOCALMSPID="${MSP_ID}"
  export CORE_PEER_TLS_ROOTCERT_FILE="/opt/suraksh/network/organizations/peerOrganizations/${ORG_DOMAIN}/peers/peer0.${ORG_DOMAIN}/tls/ca.crt"
  export CORE_PEER_MSPCONFIGPATH="/opt/suraksh/network/organizations/peerOrganizations/${ORG_DOMAIN}/users/Admin@${ORG_DOMAIN}/msp"
  export CORE_PEER_ADDRESS="${PEER_ADDR}"
}

echo "Packaging CCAAS chaincode ${CC_NAME}..."
rm -rf /tmp/ccaas-pkg
mkdir -p /tmp/ccaas-pkg
cat <<EOF > /tmp/ccaas-pkg/connection.json
{
  "address": "suraksh-audit-cc:9999",
  "dial_timeout": "10s",
  "tls_required": false
}
EOF
cat <<EOF > /tmp/ccaas-pkg/metadata.json
{
  "type": "ccaas",
  "label": "${CC_LABEL}"
}
EOF
tar -C /tmp/ccaas-pkg -czf /tmp/ccaas-pkg/code.tar.gz connection.json
tar -C /tmp/ccaas-pkg -czf "${CC_PKG}" metadata.json code.tar.gz

for org in \
  "ExamAuthorityMSP|peer0.examauthority.suraksh.local:7051|examauthority.suraksh.local" \
  "ExamCenterMSP|peer0.examcenter.suraksh.local:8051|examcenter.suraksh.local" \
  "AuditorMSP|peer0.auditor.suraksh.local:9051|auditor.suraksh.local"; do
  IFS="|" read -r MSP_ID PEER_ADDR ORG_DOMAIN <<< "${org}"
  set_peer_env "${MSP_ID}" "${PEER_ADDR}" "${ORG_DOMAIN}"
  echo "Installing chaincode on ${PEER_ADDR}..."
  peer lifecycle chaincode install "${CC_PKG}" || true
done

set_peer_env "ExamAuthorityMSP" "peer0.examauthority.suraksh.local:7051" "examauthority.suraksh.local"
PACKAGE_ID=$(peer lifecycle chaincode queryinstalled | awk -v label="${CC_LABEL}" '$0 ~ label {sub(/Package ID: /, "", $0); sub(/, Label:.*/, "", $0); print $0; exit}')
echo "Resolved PACKAGE_ID=${PACKAGE_ID}"
if [ -z "${PACKAGE_ID}" ]; then
  echo "Failed to resolve PACKAGE_ID" >&2
  exit 1
fi
echo "${PACKAGE_ID}" > /opt/suraksh/network/channel-artifacts/chaincode_package_id.txt

for org in \
  "ExamAuthorityMSP|peer0.examauthority.suraksh.local:7051|examauthority.suraksh.local" \
  "ExamCenterMSP|peer0.examcenter.suraksh.local:8051|examcenter.suraksh.local" \
  "AuditorMSP|peer0.auditor.suraksh.local:9051|auditor.suraksh.local"; do
  IFS="|" read -r MSP_ID PEER_ADDR ORG_DOMAIN <<< "${org}"
  set_peer_env "${MSP_ID}" "${PEER_ADDR}" "${ORG_DOMAIN}"
  echo "Approving chaincode for ${MSP_ID}..."
  peer lifecycle chaincode approveformyorg \
    -o orderer.suraksh.local:7050 \
    --ordererTLSHostnameOverride orderer.suraksh.local \
    --channelID "${CHANNEL_NAME}" \
    --name "${CC_NAME}" \
    --version "${CC_VERSION}" \
    --package-id "${PACKAGE_ID}" \
    --sequence "${CC_SEQUENCE}" \
    --tls \
    --cafile "${ORDERER_CA}"
done

set_peer_env "ExamAuthorityMSP" "peer0.examauthority.suraksh.local:7051" "examauthority.suraksh.local"
echo "Checking commit readiness..."
peer lifecycle chaincode checkcommitreadiness \
  --channelID "${CHANNEL_NAME}" \
  --name "${CC_NAME}" \
  --version "${CC_VERSION}" \
  --sequence "${CC_SEQUENCE}" \
  --output json

echo "Committing chaincode ${CC_NAME}..."
peer lifecycle chaincode commit \
  -o orderer.suraksh.local:7050 \
  --ordererTLSHostnameOverride orderer.suraksh.local \
  --channelID "${CHANNEL_NAME}" \
  --name "${CC_NAME}" \
  --version "${CC_VERSION}" \
  --sequence "${CC_SEQUENCE}" \
  --tls \
  --cafile "${ORDERER_CA}" \
  --peerAddresses peer0.examauthority.suraksh.local:7051 \
  --tlsRootCertFiles /opt/suraksh/network/organizations/peerOrganizations/examauthority.suraksh.local/peers/peer0.examauthority.suraksh.local/tls/ca.crt \
  --peerAddresses peer0.examcenter.suraksh.local:8051 \
  --tlsRootCertFiles /opt/suraksh/network/organizations/peerOrganizations/examcenter.suraksh.local/peers/peer0.examcenter.suraksh.local/tls/ca.crt \
  --peerAddresses peer0.auditor.suraksh.local:9051 \
  --tlsRootCertFiles /opt/suraksh/network/organizations/peerOrganizations/auditor.suraksh.local/peers/peer0.auditor.suraksh.local/tls/ca.crt

peer lifecycle chaincode querycommitted --channelID "${CHANNEL_NAME}" --name "${CC_NAME}"
