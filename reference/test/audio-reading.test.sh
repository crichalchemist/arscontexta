#!/usr/bin/env bash
set -eu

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
  'explicit approval' \
  'dependency installation and model downloads require approval'
assert_contains \
  skills/setup/SKILL.md \
  'manifest.yaml.*together|together.*manifest.yaml' \
  'setup copies reader assets and dependency manifest together'
assert_contains \
  generators/reading_reader/manifest.yaml \
  'expected_size_bytes: 148897792' \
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
  generators/reading_reader/launch.cmd \
  '\.venv\\Scripts\\python\.exe' \
  'Windows launcher requires the isolated reader environment'

printf 'passed=%s failed=%s\n' "$passed" "$failed"
[ "$failed" -eq 0 ]
