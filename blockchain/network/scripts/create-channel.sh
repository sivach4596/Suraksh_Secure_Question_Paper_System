#!/usr/bin/env bash
set -euo pipefail

CHANNEL_NAME="suraksh-channel"
ORDERER_CA="/opt/suraksh/network/organizations/ordererOrganizations/suraksh.local/orderers/orderer.suraksh.local/tls/ca.crt"
ORDERER_ADMIN_TLS_SIGN_CERT="/opt/suraksh/network/organizations/ordererOrganizations/suraksh.local/orderers/orderer.suraksh.local/tls/server.crt"
ORDERER_ADMIN_TLS_PRIVATE_KEY="/opt/suraksh/network/organizations/ordererOrganizations/suraksh.local/orderers/orderer.suraksh.local/tls/server.key"
BLOCK_FILE="/opt/suraksh/network/channel-artifacts/${CHANNEL_NAME}.block"

echo "Joining orderer to ${CHANNEL_NAME}..."
osnadmin channel join \
  --channelID "${CHANNEL_NAME}" \
  --config-block "${BLOCK_FILE}" \
  -o orderer.suraksh.local:7053 \
  --ca-file "${ORDERER_CA}" \
  --client-cert "${ORDERER_ADMIN_TLS_SIGN_CERT}" \
  --client-key "${ORDERER_ADMIN_TLS_PRIVATE_KEY}" || true

join_peer() {
  local MSP_ID="$1"
  local PEER_ADDR="$2"
  local ORG_DOMAIN="$3"

  export CORE_PEER_TLS_ENABLED=true
  export CORE_PEER_LOCALMSPID="${MSP_ID}"
  export CORE_PEER_TLS_ROOTCERT_FILE="/opt/suraksh/network/organizations/peerOrganizations/${ORG_DOMAIN}/peers/peer0.${ORG_DOMAIN}/tls/ca.crt"
  export CORE_PEER_MSPCONFIGPATH="/opt/suraksh/network/organizations/peerOrganizations/${ORG_DOMAIN}/users/Admin@${ORG_DOMAIN}/msp"
  export CORE_PEER_ADDRESS="${PEER_ADDR}"

  echo "Joining ${PEER_ADDR} (${MSP_ID}) to ${CHANNEL_NAME}..."
  peer channel join -b "${BLOCK_FILE}" || true
  peer channel list
}

join_peer "ExamAuthorityMSP" "peer0.examauthority.suraksh.local:7051" "examauthority.suraksh.local"
join_peer "ExamCenterMSP" "peer0.examcenter.suraksh.local:8051" "examcenter.suraksh.local"
join_peer "AuditorMSP" "peer0.auditor.suraksh.local:9051" "auditor.suraksh.local"

echo "Channel ${CHANNEL_NAME} is ready."
