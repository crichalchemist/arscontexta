#!/usr/bin/env bash
set -eu

command -v rg >/dev/null || { echo "error: rg is required"; exit 2; }

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$ROOT"

passed=0
failed=0

assert_contains() {
  file=$1
  pattern=$2
  description=$3
  if rg --quiet "$pattern" "$file" 2>/dev/null; then
    printf 'PASS: %s\n' "$description"
    passed=$((passed + 1))
  else
    printf 'FAIL: %s\n' "$description"
    failed=$((failed + 1))
  fi
}

assert_not_contains() {
  file=$1
  pattern=$2
  description=$3
  if rg --quiet "$pattern" "$file" 2>/dev/null; then
    printf 'FAIL: %s\n' "$description"
    failed=$((failed + 1))
  else
    printf 'PASS: %s\n' "$description"
    passed=$((passed + 1))
  fi
}

assert_contains \
  skills/setup/SKILL.md \
  'audio-reading: false' \
  'synchronized reading is disabled in generated config by default'
assert_contains \
  skills/setup/SKILL.md \
  'When disabled, exclude.*all reader assets' \
  'declining the feature excludes its instructions and generated reader assets'
assert_contains \
  generators/claude-md.md \
  'audio-reading.*opt-in.*paired' \
  'feature selection requires user opt-in and paired text/audio'
assert_not_contains \
  generators/claude-md.md \
  'Always-included blocks[^[:cntrl:]]*audio-reading' \
  'synchronized reading is not an always-on block'
assert_contains \
  generators/features/audio-reading.md \
  '\{vocabulary\.inbox\}' \
  'annotation destination is vocabulary-derived'
assert_contains \
  generators/features/audio-reading.md \
  'manual capture' \
  'feature retains manual capture'
assert_contains \
  generators/features/audio-reading.md \
  'never builds or installs `whisper-cli`' \
  'whisper-cli is bring-your-own and never installed'
assert_contains \
  generators/features/audio-reading.md \
  'model download needs its own explicit approval' \
  'the model download requires a separate explicit approval'
assert_contains \
  skills/setup/SKILL.md \
  'manifest.yaml.*together|together.*manifest.yaml' \
  'setup copies reader assets and dependency manifest together'
assert_contains \
  generators/reading_reader/manifest.yaml \
  'expected_size_bytes: 147964211' \
  'dependency manifest records the model size'
assert_contains \
  generators/reading_reader/manifest.yaml \
  'license: MIT' \
  'dependency manifest records the model license'
assert_contains \
  generators/features/processing-pipeline.md \
  'Only when.*audio-reading.*reading-annotation' \
  'reading annotation provenance is conditional on the feature'
assert_contains \
  generators/reading_reader/launch.sh \
  '\.venv/bin/python' \
  'Unix launcher requires the isolated reader environment'
assert_contains \
  generators/reading_reader/launch.sh \
  '[-][-]whisper-cli' \
  'launcher passes whisper-cli to the reader when one is on PATH'
assert_contains \
  generators/reading_reader/launch.sh \
  '[-][-]model-file "\$VAULT_ROOT/ops/reading-reader/models/ggml-base\.en\.bin"' \
  'launcher passes the absolute model path'
assert_contains \
  skills/setup/SKILL.md \
  'never builds or installs `whisper-cli`' \
  'setup never builds or installs whisper-cli'
assert_contains \
  skills/setup/SKILL.md \
  'brew install whisper\.cpp' \
  'setup shows a whisper-cli install command'
assert_contains \
  skills/setup/SKILL.md \
  "python3 -c 'import yaml'" \
  'setup checks that python3 on PATH can import PyYAML'
assert_contains \
  skills/setup/SKILL.md \
  'review-and-queue is unavailable' \
  'setup reports review-and-queue unavailable without PATH PyYAML'
assert_contains \
  generators/features/audio-reading.md \
  'sidecar.*matches.*fingerprints' \
  'automatic mode is defined by a sidecar matching the loaded pair'
assert_contains \
  generators/features/audio-reading.md \
  'coverage floor' \
  'automatic mode requires the sidecar to meet the coverage floor'
assert_contains \
  generators/features/audio-reading.md \
  'Capture happens only in the reader' \
  'capture happens only in the reader'
assert_contains \
  generators/features/audio-reading.md \
  'Automatic alignment supports English audio only' \
  'feature block states automatic alignment is English only'
assert_contains \
  skills/setup/SKILL.md \
  'Automatic alignment supports English audio only' \
  'setup states automatic alignment is English only'
assert_not_contains \
  skills/setup/SKILL.md \
  'optional alignment executable' \
  'setup no longer offers to build the alignment executable'
assert_not_contains \
  generators/features/audio-reading.md \
  'build the alignment dependency' \
  'feature block no longer offers to build the alignment dependency'
assert_not_contains \
  skills/setup/SKILL.md \
  'launch\.cmd' \
  'setup no longer ships the Windows launcher'
assert_not_contains \
  skills/setup/SKILL.md \
  'py -3 -m venv' \
  'setup no longer creates a Windows environment'
assert_contains \
  skills/setup/SKILL.md \
  'GGML_VULKAN=ON' \
  'setup shows the Vulkan build for Intel Macs'
assert_contains \
  skills/setup/SKILL.md \
  'GGML_METAL=OFF' \
  'setup shows the Vulkan build with Metal off, because Metal builds crash on Intel Macs'
assert_contains \
  generators/features/audio-reading.md \
  'alignment needs a Vulkan build of `whisper-cli` with Metal off' \
  'feature block says Intel Macs need a Vulkan whisper-cli with Metal off'
assert_contains \
  skills/setup/SKILL.md \
  'Setup only displays these commands and never runs them' \
  'setup only displays the Vulkan build commands and never runs them'
assert_contains \
  skills/setup/SKILL.md \
  'model download needs its own explicit approval' \
  'setup asks a separate explicit approval before downloading the model'
assert_contains \
  skills/setup/SKILL.md \
  'from reader.dependencies import download_model' \
  'setup downloads and verifies the model through download_model'
assert_contains \
  skills/setup/SKILL.md \
  'only when the preflight reports `model_path` as `None`' \
  'setup offers the model download only when no verified model is present'

# Setup copies the reader package by naming its modules. Both directions must hold:
# every top-level module is named (else the copied server fails at import), and
# every named module exists (else the copy instruction cannot be followed).
copy_sentence=$(sed -n '/^Copy `__init__\.py`/,/complete `static\/` directory/p' skills/setup/SKILL.md)
named=$(printf '%s\n' "$copy_sentence" | /usr/bin/grep -o '`[A-Za-z_]*\.py`' | tr -d '`' || true)
if [ -z "$named" ]; then
  printf 'FAIL: %s\n' 'setup copy sentence not found or names no .py module'
  failed=$((failed + 1))
else
  unnamed=''
  for module in generators/reading_reader/*.py; do
    base=${module##*/}
    printf '%s\n' "$named" | /usr/bin/grep -qx "$base" || unnamed="$unnamed $base"
  done
  if [ -z "$unnamed" ]; then
    printf 'PASS: %s\n' 'setup names every reader module it must copy'
    passed=$((passed + 1))
  else
    printf 'FAIL: %s:%s\n' 'setup copy sentence omits reader modules' "$unnamed"
    failed=$((failed + 1))
  fi
  absent=''
  while IFS= read -r base; do
    [ -f "generators/reading_reader/$base" ] || absent="$absent $base"
  done <<EOF
$named
EOF
  if [ -z "$absent" ]; then
    printf 'PASS: %s\n' 'every module setup names exists in the reader package'
    passed=$((passed + 1))
  else
    printf 'FAIL: %s:%s\n' 'setup copy sentence names absent modules' "$absent"
    failed=$((failed + 1))
  fi
fi

printf 'passed=%s failed=%s\n' "$passed" "$failed"
[ "$failed" -eq 0 ]
