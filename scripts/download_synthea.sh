#!/usr/bin/env bash
# Download the pinned Synthea release jar and verify its SHA-256 against the digest GitHub
# publishes for the release asset. Idempotent: skips the download if a verified jar exists.
set -euo pipefail

VERSION="v4.0.0"
SHA256="ed43c20ad40ba5c3bc724503a5af032715fe3c491620b766148e7c2361e6ecc1"
URL="https://github.com/synthetichealth/synthea/releases/download/${VERSION}/synthea-with-dependencies.jar"
DEST_DIR="$(cd "$(dirname "$0")/.." && pwd)/synthea"
DEST="${DEST_DIR}/synthea-${VERSION}.jar"

verify() { [ -f "$DEST" ] && [ "$(shasum -a 256 "$DEST" | cut -d' ' -f1)" = "$SHA256" ]; }

if verify; then
  echo "Synthea ${VERSION} already present and verified: ${DEST}"
  exit 0
fi

mkdir -p "$DEST_DIR"
echo "Downloading Synthea ${VERSION} (~200 MB)..."
curl -fL --retry 3 --connect-timeout 20 -o "${DEST}.part" "$URL"
mv "${DEST}.part" "$DEST"

if verify; then
  echo "OK: sha256 matches (${SHA256})"
else
  echo "ERROR: sha256 mismatch for ${DEST}" >&2
  exit 1
fi
