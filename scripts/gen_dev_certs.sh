#!/usr/bin/env bash
# Generate local development mTLS certificates (CA + c2-core server + edge-agent client).
# Output directory defaults to ./certs (gitignored).
set -euo pipefail

OUT_DIR="${1:-certs}"
mkdir -p "${OUT_DIR}"

echo "[gen_dev_certs] Generating dev mTLS CA, server, and client certs in ${OUT_DIR}/ ..."

# 1. Local Development Root CA
openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 365 \
  -keyout "${OUT_DIR}/ca.key" \
  -out "${OUT_DIR}/ca.crt" \
  -subj "/CN=uav-c2-dev-ca/O=UAV-C2-Resilience-Hub" 2>/dev/null

# 2. c2-core gRPC Server Certificate (SAN covers Docker DNS + localhost + 127.0.0.1)
cat > "${OUT_DIR}/server.ext" <<'EOF'
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:c2-core,DNS:localhost,IP:127.0.0.1
EOF

openssl req -newkey rsa:2048 -nodes \
  -keyout "${OUT_DIR}/server.key" \
  -out "${OUT_DIR}/server.csr" \
  -subj "/CN=c2-core/O=UAV-C2-Resilience-Hub" 2>/dev/null

openssl x509 -req -sha256 -days 365 \
  -in "${OUT_DIR}/server.csr" \
  -CA "${OUT_DIR}/ca.crt" -CAkey "${OUT_DIR}/ca.key" -CAcreateserial \
  -out "${OUT_DIR}/server.crt" \
  -extfile "${OUT_DIR}/server.ext" 2>/dev/null

# 3. edge-agent gRPC Client Certificate
cat > "${OUT_DIR}/client.ext" <<'EOF'
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=clientAuth
subjectAltName=DNS:edge-agent,DNS:localhost
EOF

openssl req -newkey rsa:2048 -nodes \
  -keyout "${OUT_DIR}/client.key" \
  -out "${OUT_DIR}/client.csr" \
  -subj "/CN=edge-agent/O=UAV-C2-Resilience-Hub" 2>/dev/null

openssl x509 -req -sha256 -days 365 \
  -in "${OUT_DIR}/client.csr" \
  -CA "${OUT_DIR}/ca.crt" -CAkey "${OUT_DIR}/ca.key" -CAcreateserial \
  -out "${OUT_DIR}/client.crt" \
  -extfile "${OUT_DIR}/client.ext" 2>/dev/null

rm -f "${OUT_DIR}"/*.csr "${OUT_DIR}"/*.ext "${OUT_DIR}"/*.srl
# Keep CA private key restricted; local dev bind mounts for server/client are read by
# non-root container users (uavc2 / edgeagent).
chmod 600 "${OUT_DIR}/ca.key"
chmod 644 "${OUT_DIR}/ca.crt" \
  "${OUT_DIR}/server.crt" "${OUT_DIR}/server.key" \
  "${OUT_DIR}/client.crt" "${OUT_DIR}/client.key"

echo "[gen_dev_certs] Done: ca.crt, server.{crt,key}, client.{crt,key} created in ${OUT_DIR}/"
