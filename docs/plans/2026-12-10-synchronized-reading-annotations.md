# Synchronized Reading and Annotation Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add an opt-in, cross-platform local reader to generated Ars Contexta vaults that synchronizes a Markdown book with a matching MP3, captures passage- and time-anchored thoughts, and queues them by reading session through the existing pipeline.

**Architecture:** Keep the plugin a generator. Add an optional feature block and checked-in local-reader templates copied into the generated vault. The reader uses a local helper and an alignment sidecar; each annotation remains a separate inbox Markdown record linked to the book and grouped by session. Setup detects requirements, asks before installing tools or downloading models, and uses an isolated environment. If automatic alignment is unavailable, clearly labeled manual capture remains available.

**Tech Stack:** Static HTML/CSS/JavaScript reader plus a cross-platform local helper. Use `whisper.cpp` for local ASR, word timestamps, and deterministic transcript-to-Markdown matching. Prototype Vulkan/MoltenVK acceleration on the Intel Mac with CPU fallback; use Metal where supported on Apple Silicon and CPU elsewhere. Keep model downloads separately approval-gated.

---

## Context and Constraints

- Read [the validated design](./2026-12-10-synchronized-reading-annotations-design.md) before changing files.
- This repository generates vaults; generated files must use configured paths and vocabulary, not fixed `notes/`, `inbox/`, or `01-Bridges/` paths.
- `generators/claude-md.md` composes feature blocks. `skills/setup/SKILL.md` owns onboarding, generated output, and conditional setup.
- `skill-sources/reduce/SKILL.md` and `skill-sources/seed/SKILL.md` define existing source-processing contracts. Preserve those contracts and use the queue already generated.
- The feature is optional: do not add a universal kernel primitive or modify `reference/kernel.yaml` unless implementation proves the feature is required in every generated system.
- `platforms/shared/skill-blocks/` is frozen. Do not modify it.
- Test implementation logic with synthetic or public-domain fixtures only. Do not copy, upload, or commit a user's book or audiobook.
- Any real dependency or model download must be listed with version/provider, expected size, and license, and must wait for explicit user approval. Declining leaves manual capture usable.
- Continue model-independent implementation with synthetic transcript data while real model download and inference remain separately approval-gated.
- Before adding Python dependencies or writing Python implementation code, invoke `@managing-python-dependencies`; use `@python-fact-grounded-coding` while implementing Python behavior.

## Task 1: Prototype whisper.cpp with Intel Vulkan/MoltenVK

**Files:**
- Modify: `docs/plans/2026-12-10-synchronized-reading-annotations-design.md`

**Step 1: Record the target machine and existing Vulkan baseline**

The target is Intel macOS with an AMD Radeon Pro 580. Check and record:

- whisper.cpp source commit and its CMake Vulkan option
- compiler, CMake, Vulkan loader/headers, MoltenVK, and GPU detected through the existing no-portability ICD
- whether `whisper-cli` is already installed
- CPU-only build remains possible if Vulkan configuration or device initialization fails

Do not change the user's QMD installation, edit its package files, write a new ICD, or change global `launchctl` state. Reuse the already configured Vulkan environment only for the prototype process.

**Step 2: Build whisper.cpp in temporary storage**

Build the official `ggml-org/whisper.cpp` source in a temporary directory with `GGML_VULKAN=ON` and `GGML_METAL=OFF`, pointing CMake at the existing MacPorts Vulkan installation. Disabling Metal makes whisper.cpp's GPU device index unambiguously target Vulkan on this Intel test host; the CPU backend remains built in. Record the exact source commit and configure log. Do not install dependencies or download a model without approval.

**Spike result:** commit `1cffd26ecde93c58913779ba22f66c90afc60ebd` (`1.9.6-dev`) configured and built the x86_64 `whisper-cli`; its linked backends include Vulkan and CPU, and `vulkaninfo` sees the Radeon Pro 580 through MoltenVK 1.4.2. This does not yet verify whisper model inference or GPU offload.

**Step 3: Verify backend initialization and CPU fallback**

Before inference, verify the binary was built with Vulkan and that MoltenVK enumerates the Radeon Pro 580. Present the exact model metadata (provider, expected download size, license) and obtain separate approval before downloading it. The proposed `ggerganov/whisper.cpp` `base.en` model is 142 MiB and its Hugging Face model card labels it MIT; the approval request received no response, so no model was downloaded. Once explicitly approved, use a short synthetic or public-domain audio/text fixture, never the user's book, to compare Vulkan and explicit CPU inference. Record word-timestamp quality, transcript-to-Markdown matching behavior, elapsed time, and fallback behavior. If no model is approved, stop after build/device verification and leave inference unclaimed.

**Step 4: Confirm the implementation contract**

Use timestamped Whisper output plus deterministic sequence matching to Markdown; keep exact text, matched passage range, confidence/evidence, and unmatched spans. Treat word timestamps as experimental. Require confirmation or manual capture for weak matches. Document the verified OS/backend matrix and retain CPU as the Intel fallback; do not claim MoltenVK support on other systems from this single-machine test.

## Task 2: Define Annotation and Alignment Contracts

**Files:**
- Create: `generators/reading_reader/contracts.py`
- Create: `generators/reading_reader/tests/test_contracts.py`
- Modify: `docs/plans/2026-12-10-synchronized-reading-annotations-design.md`

**Step 1: Write failing contract tests**

Cover an annotation record with a book wiki-link, reading-session ID, chapter path, exact quoted passage, up to two adjacent context paragraphs, aligned passage start/end times, capture position, and `automatic` or `manual` alignment status. Cover an alignment sidecar with text/audio fingerprints and ordered time-to-text anchors.

**Step 2: Run the tests**

Run: `python3 -m unittest discover -s generators/reading_reader/tests -p 'test_contracts.py' -v`

Expected: FAIL because the contract module does not exist.

**Step 3: Implement only the data contract**

Use typed records and explicit validation. Passage anchors must identify a chapter and a stable text range; keep the quote and bounded surrounding context as recovery anchors. Handle book boundaries when constructing the context window. Do not add a second frontmatter system or store generated alignment data inside the source book.

**Step 4: Verify**

Run the same unittest command. Expected: PASS for valid automatic/manual records and rejection of missing provenance, invalid timestamps, and stale fingerprints.

## Task 3: Build the Approved Dependency Preflight

**Files:**
- Create: `generators/reading_reader/dependencies.py`
- Create: `generators/reading_reader/tests/test_dependencies.py`
- Modify: `docs/plans/2026-12-10-synchronized-reading-annotations-design.md`

**Step 1: Test detection without installation**

Stub `PATH` and version responses to cover present, missing, and incompatible executables. Assert that detection alone never invokes an installer or downloads a model.

**Step 2: Implement the manifest-driven check**

Declare required/optional executables, version constraints, install method, and model metadata in one manifest. Report found/missing state, reason, install destination, model provider/license/expected size, and manual-mode availability. Keep platform-specific discovery in small adapters.

**Step 3: Test approval boundaries**

Assert that declining any install or model download produces zero install/download calls. Assert that approval applies only to the listed dependencies and uses the isolated environment. Re-check the installed version and fail loudly if it does not satisfy the manifest.

**Step 4: Verify**

Run: `python3 -m unittest discover -s generators/reading_reader/tests -p 'test_dependencies.py' -v`

Expected: PASS with no network access and no global environment changes.

## Task 4: Implement the Alignment Sidecar Builder

**Files:**
- Create: `generators/reading_reader/alignment.py`
- Create: `generators/reading_reader/tests/test_alignment.py`
- Modify: `docs/plans/2026-12-10-synchronized-reading-annotations-design.md`

**Step 1: Add failing alignment tests**

Use a deterministic fake aligner to test timestamp ordering, conversion from aligned words to Markdown paragraph anchors, book/audio fingerprinting, confidence handling, and invalidation when either source changes.

**Step 2: Implement the whisper.cpp engine adapter**

Wrap the Task 1 `whisper.cpp` runner behind a narrow adapter. Convert Markdown headings/paragraphs into stable locators, normalize text without mutating the source, align timestamped transcript words to the book with deterministic sequence matching, persist the sidecar atomically, and retain enough match evidence to explain uncertain mappings.

**Step 3: Add uncertainty and recovery tests**

Cover skipped/changed words, unalignable punctuation/numbers, missing model/language, interrupted builds, and low-confidence spans. Low-confidence spans must request manual review; they must never receive a fabricated passage anchor.

**Step 4: Verify**

Run: `python3 -m unittest discover -s generators/reading_reader/tests -p 'test_alignment.py' -v`

Expected: PASS. Run the short fixture through the real selected engine only after its local dependencies and model have been explicitly approved.

## Task 5: Implement the Local Reader Service

**Files:**
- Create: `generators/reading_reader/server.py`
- Create: `generators/reading_reader/tests/test_server.py`

**Step 1: Write failing service tests**

Cover reader launch, loading an in-vault Markdown/MP3 pair, serving the alignment sidecar, saving an annotation, and rejecting paths outside the vault or malformed payloads.

**Step 2: Implement the minimal local service**

Bind only to loopback. Use a per-run session token for write requests. Restrict reads/writes to the selected vault and generated reader data directories. Do not expose a network listener or upload source content.

**Step 3: Verify source immutability and recovery**

Assert byte-for-byte that the source Markdown and MP3 are unchanged after loading, aligning, and capturing. Cover interrupted writes and duplicate submission IDs so a retry cannot lose or duplicate a capture.

**Step 4: Verify**

Run: `python3 -m unittest discover -s generators/reading_reader/tests -p 'test_server.py' -v`

Expected: PASS with temporary vault fixtures and no external network access.

## Task 6: Build the Synchronized Reader UI

**Files:**
- Create: `generators/reading_reader/static/index.html`
- Create: `generators/reading_reader/static/reader.js`
- Create: `generators/reading_reader/static/reader.css`

**Step 1: Add focused UI behavior tests**

Test the browser-side mapping from playback time to the active passage, stale/low-confidence states, manual passage selection, pause-and-type capture, and display of chapter/audio provenance. Use mocked sidecar data.

**Step 2: Implement the reader**

Show chapter navigation and the currently active passage; pause and retain the current passage when the user types. Save one separate annotation record per thought. Indicate automatic versus manual mode and never hide stale or uncertain alignment.

**Step 3: Verify capture behavior**

Run the UI tests and a local smoke test in a supported browser with the service running. Confirm the pause-and-type interaction records the exact selected passage and current audio position.

## Task 7: Add Session Review and Pipeline Handoff

**Files:**
- Create: `generators/reading_reader/session.py`
- Create: `generators/reading_reader/tests/test_session.py`
- Modify: `skill-sources/reduce/SKILL.md`
- Modify: `skill-sources/seed/SKILL.md` only if a verified queue contract requires it

**Step 1: Test session grouping**

Assert each thought stays an individual Markdown record and shares only the reading-session ID. Review must allow correction/removal before queueing.

**Step 2: Implement explicit batch queueing**

On user confirmation, queue the session's annotation records through the existing queue-edit contract. A retry must be idempotent and must not queue any annotation twice. Do not create a parallel queue or merge annotations into the full book.

**Step 3: Test provenance through processing**

Verify the existing extraction workflow can process a session batch and that resulting notes can trace to the annotation, book, chapter, quote, and audio position.

**Step 4: Verify**

Run the focused Python tests and the existing queue suite, one at a time:

```bash
python3 -m unittest discover -s generators/reading_reader/tests -p 'test_session.py' -v
bash reference/test/queue-edit.test.sh
```

Expected: both pass; no changes to existing queue semantics outside reading-session records.

## Task 8: Integrate the Feature into Generation

**Files:**
- Create: `generators/features/audio-reading.md`
- Create: `generators/reading_reader/manifest.yaml`
- Modify: `generators/claude-md.md`
- Modify: `generators/features/processing-pipeline.md`
- Modify: `skills/setup/SKILL.md`
- Modify: `skill-sources/reduce/SKILL.md`

**Step 1: Test opt-in generation rules**

Add focused assertions to `reference/test/audio-reading.test.sh`: feature absent by default; enabled only when the user opts in and has paired text/audio; generated paths use vocabulary/config; reader assets and dependency manifest are copied together; the enabled feature adds its annotation source type to the generated provenance contract.

**Step 2: Add the feature block and setup flow**

Describe when to enable the feature, how the reader relates to the processing pipeline, and how to label its active mode. Add the annotation source type conditionally to the generated provenance contract. During setup, scan actual `PATH` and versions, show the exact missing dependencies and model metadata, and obtain explicit approval before installation or download.

**Step 3: Generate a self-contained vault reader**

Copy versioned reader assets and a manifest into a generated-vault operational directory. Generate a launcher that activates only the isolated environment. Keep runtime files, model cache, and source media separate from book Markdown and note directories.

**Step 4: Verify manual fallback and feature exclusion**

Use a fixture vault with no optional dependencies and a fixture with all mocked dependencies. Verify manual capture remains available, no installation runs without approval, and vaults that decline the feature receive no reader assets or reader instructions.

**Task 8 implementation result:** Added the opt-in `audio-reading` feature block and generation/setup rules, conditional `reading-annotation` provenance, paired reader assets and dependency manifest, and isolated platform launchers. Generated usage passes the derived inbox path to both capture and review; runtime alignment data and model cache remain under `ops/reading-reader/`. Validation passed: 56 reader Python tests, 17 synthetic Node tests, and 13 shell assertions under both Bash and zsh. The packaged-layout test imports a copied reader without the generator repository, and the server test confirms annotations land in the configured inbox while alignments stay in operational storage. The Windows launcher was not executed on macOS; Task 9 can extend the shell suite and validate it on Windows.

## Task 9: Cross-Platform and Repository Validation

**Files:**
- Create: `.github/workflows/reading-reader.yml`
- Create: `reference/test/audio-reading.test.sh`
- Modify: `CONTRIBUTING.md`
- Modify: `docs/verification.md`
- Modify: `.github/workflows/checks.yml` only if adding the shell contract suite to existing CI

**Step 1: Add a lightweight OS matrix**

Run standard-library helper tests and mocked reader/dependency checks on Ubuntu, macOS, and Windows. Do not install the ML stack or download weights in routine CI.

**Step 2: Run the new contract suite**

Run one shell at a time:

```bash
bash reference/test/audio-reading.test.sh
zsh reference/test/audio-reading.test.sh
```

Expected: both pass. Tests must prove the no-install path, no-source-mutation invariant, session idempotency, visible manual mode, and preservation of the quote, context window, passage time range, and capture position.

**Step 3: Update verification documentation**

If a new test suite or CI step changes pinned counts, measure the new values and update `CONTRIBUTING.md` and `docs/verification.md` in the same change. Do not predict counts.

**Step 4: Run focused repository gates**

Run the new suite first, then the related existing queue suite, then:

```bash
/opt/local/bin/bash reference/check-portability.sh
/opt/local/bin/bash reference/check-vocabulary-schema.sh
gtimeout 600 /opt/local/bin/bash reference/check-doc-claims.sh
```

Follow `docs/verification.md` for any broader gate required by the changed files. Never run mutating suites concurrently. Verify `git status` after every suite that uses temporary mutations.

**Step 5: Review and report**

Review the generated output in a temporary fixture vault. Report selected engine and supported languages/OSes, dependency/model sizes and licenses, setup approval flow, manual fallback, measured anchor behavior, and any unsupported configurations. Do not claim cross-platform support until the OS matrix passes.

**Task 9 result note (alignment wiring, measured 2026-12-11):**

Suite counts, each run once on 2026-12-11: 96 reader Python tests, 28 Node tests, and `reference/test/audio-reading.test.sh` at 36 assertions (`passed=36 failed=0`). `generators/features/*.md` holds 18 blocks.

GPU end-to-end (2026-12-11, owner decision 10): on the Intel Mac with an AMD Radeon Pro 580, a whisper.cpp build at commit `1cffd26` (1.9.6-dev) with Vulkan on and Metal off ran through MoltenVK 1.4.2, transcribed a test clip exactly in about 0.95 s, and through the reader's Align endpoint gave status current, coverage 1.0 and 7 anchors. The Metal-enabled hyperframes 1.9.5-dev build crashes in ggml-metal; Homebrew's install failed, so no Homebrew binary ran.

Measured about the model and `whisper-cli`:
- The owner approved the `base.en` model download. It was downloaded once with the branch's own `download_model` into a cache outside the repo. Size 147964211 bytes and the SHA-256 both verified, so the real download path ran once.
- No `whisper-cli` was on PATH on the macOS 13 development machine. A copy built by another tool (hyperframes) sits outside PATH and reports `1.9.5-dev`, below the 1.9.6 floor. It supports `--output-json-full` and `--output-file`. The 1.9.6 floor is the version of the source the spike built, not a known incompatibility. The floor is now 1.9.5; see the real-inference results below.
- Homebrew's `whisper.cpp` formula is 1.9.6. On macOS 13 it builds from source with 26 dependencies, because there is no bottle. That install was in progress when this note was written; it later failed (macOS 13 is Homebrew Tier 3 with no bottles, and a build dependency failed). The old formula name `whisper-cpp` is an alias; `brew install whisper-cli` fails.

Real inference, measured 2026-12-11:
- Real inference ran with the hyperframes `whisper-cli` 1.9.5-dev and the verified `base.en` model, on a clip generated with macOS `say` from a synthetic sentence (not a real book), on CPU via `-ng`.
- With the default backend, the Metal-enabled build crashed in ggml-metal (`GGML_ASSERT(buf_src)`) on this Intel Mac, and the job failed loudly with whisper's error. The reader does not pass `-ng`; see the design's Known limitations.
- On CPU the transcript was exact, but the reader rejected it: the special-token pattern missed zero-length timestamp tokens such as `[_TT_106]`. That parser bug is fixed, with a regression test built from the real token shape; the same transcript now aligns with coverage 1.0 and 7 anchors.
- The `whisper-cli` floor is now 1.9.5, and the build enforces it before transcribing.

Not verified:
- Real inference on a real book or audiobook, and on any machine or backend other than the one above.
- The browser click-through of the Align flow. The HTTP-level flow ran with a fake `whisper-cli`; the DOM click-through has not.
- Packaged `whisper-cli` versions beyond Homebrew's.
- The queue-lock race (CI run 48828900332).
- The provisional coverage floor of 0.5 and the build timeout of 3600 s.
- The audio-reading suite total (33 since the English-only assertions) is pinned in `CONTRIBUTING.md` and `docs/verification.md` by review only; `reference/check-doc-claims.sh` does not gate it.
