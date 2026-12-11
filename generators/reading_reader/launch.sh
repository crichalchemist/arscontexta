#!/bin/sh
set -eu

READER_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
VAULT_ROOT=$(CDPATH= cd -- "$READER_DIR/../.." && pwd)
PYTHON="$READER_DIR/.venv/bin/python"

if [ ! -x "$PYTHON" ]; then
  printf 'error: isolated reader Python is missing at %s; complete the approved setup first\n' "$PYTHON" >&2
  exit 1
fi

# Builds need whisper-cli; without it the reader still starts and the server refuses builds.
W=$(command -v whisper-cli || true)
if [ -n "$W" ]; then
  set -- --whisper-cli "$W"
else
  set --
fi

cd "$READER_DIR"
exec "$PYTHON" -m reader.server \
  --vault-root "$VAULT_ROOT" \
  --data-directory "ops/reading-reader/runtime" \
  --static-directory "ops/reading-reader/reader/static" \
  --annotation-directory "{vocabulary.inbox}" \
  --model-file "$VAULT_ROOT/ops/reading-reader/models/ggml-base.en.bin" \
  "$@"
