#!/bin/sh
# Download the InsightFace "buffalo_l" model pack from the official InsightFace
# release and extract only the two models irface uses into models/:
#   det_10g.onnx    SCRFD face detector
#   w600k_r50.onnx  ArcFace ResNet-50 face recognizer
#
# LICENSE: the InsightFace pretrained models are for NON-COMMERCIAL RESEARCH
# USE ONLY. They are not covered by the MIT license of this repository.
# See models/README.md.
#
# Usage: ./scripts/download-models.sh
set -eu

URL="https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
ZIP_SHA256="80ffe37d8a5940d59a7384c201a2a38d4741f2f3c51eef46ebb28218a7b0ca2f"
DET_SHA256="5838f7fe053675b1c7a08b633df49e7af5495cee0493c7dcf6697200b85b5b91"
REC_SHA256="4c06341c33c2ca1f86781dab0e829f88ad5b64be9fba56e56bc9ebdefc619e43"

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$ROOT/models"

for tool in curl unzip sha256sum; do
    command -v "$tool" >/dev/null 2>&1 || { echo "Missing tool: $tool" >&2; exit 1; }
done

check() {  # check FILE SHA256
    echo "$2  $1" | sha256sum -c --quiet - 2>/dev/null
}

if [ -f "$DEST/det_10g.onnx" ] && [ -f "$DEST/w600k_r50.onnx" ] &&
   check "$DEST/det_10g.onnx" "$DET_SHA256" && check "$DEST/w600k_r50.onnx" "$REC_SHA256"; then
    echo "Models already present and verified in $DEST"
    exit 0
fi

cat <<'MSG'
The InsightFace models are licensed for non-commercial research use only.
By downloading them you accept the InsightFace model license:
  https://github.com/deepinsight/insightface#license
MSG

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT INT TERM

echo "Downloading buffalo_l.zip (about 280 MB)..."
curl -fL --retry 3 -o "$TMP/buffalo_l.zip" "$URL"
check "$TMP/buffalo_l.zip" "$ZIP_SHA256" || { echo "Checksum mismatch: buffalo_l.zip" >&2; exit 1; }

unzip -q -o "$TMP/buffalo_l.zip" det_10g.onnx w600k_r50.onnx -d "$TMP"
check "$TMP/det_10g.onnx" "$DET_SHA256" || { echo "Checksum mismatch: det_10g.onnx" >&2; exit 1; }
check "$TMP/w600k_r50.onnx" "$REC_SHA256" || { echo "Checksum mismatch: w600k_r50.onnx" >&2; exit 1; }

mkdir -p "$DEST"
mv "$TMP/det_10g.onnx" "$TMP/w600k_r50.onnx" "$DEST/"
echo "Done: $DEST/det_10g.onnx and $DEST/w600k_r50.onnx"
