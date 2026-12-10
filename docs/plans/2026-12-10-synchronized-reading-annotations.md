# Synchronized Reading and Annotation Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add an opt-in, cross-platform local reader to generated Ars Contexta vaults that synchronizes a Markdown book with a matching MP3, captures passage- and time-anchored thoughts, and queues them by reading session through the existing pipeline.

**Architecture:** Keep the plugin a generator. Add an optional feature block and checked-in local-reader templates copied into the generated vault. The reader uses a local helper and an alignment sidecar; each annotation remains a separate inbox Markdown record linked to the book and grouped by session. Setup detects requirements, asks before installing tools or downloading models, and uses an isolated environment. If automatic alignment is unavailable, clearly labeled manual capture remains available.

**Tech Stack:** Static HTML/CSS/JavaScript reader plus a cross-platform local helper. Python 3 is the leading helper candidate. Select the alignment engine and environment manager in Task 1; do not install or pin a production ML stack before that gate. Compare direct transcript alignment (Montreal Forced Aligner) with local word-timestamping plus text-to-Markdown matching (WhisperX). Reject any option that cannot meet the cross-platform, licensing, model-consent, or long-audio requirements.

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
- Before adding Python dependencies or writing Python implementation code, invoke `@managing-python-dependencies`; use `@python-fact-grounded-coding` while implementing Python behavior.

## Task 1: Select and Record the Local Alignment Stack

**Files:**
- Modify: `docs/plans/2026-12-10-synchronized-reading-annotations-design.md`

**Step 1: Compare candidate contracts**

Read the official workflows and installation instructions:

- WhisperX: https://github.com/m-bain/whisperX
- Montreal Forced Aligner workflows: https://montreal-forced-aligner.readthedocs.io/en/latest/user_guide/workflows/
- Montreal Forced Aligner installation: https://montreal-forced-aligner.readthedocs.io/en/v3.4.0/installation.html
- Stable-ts (historical comparison only; repository is archived): https://github.com/jianfch/stable-ts
- aeneas (historical comparison only): https://github.com/readbeyond/aeneas

Record whether each candidate accepts the known book text directly, handles long audio, supplies useful confidence, supports CPU execution and the target operating systems, its software/model licenses, install route, and model download size. Do not equate an OS-independent package classifier with tested support on every OS.

**Step 2: Run a bounded local prototype**

Use a short synthetic or public-domain audio/text fixture. Test one English chapter and one long segment; never use the user's book for this spike. Install candidates only in a temporary isolated environment after displaying the full dependency and model list and obtaining approval.

**Step 3: Choose or stop**

Choose the smallest candidate that maps known spoken text to the correct Markdown passage, exposes enough evidence to reject uncertain anchors, supports the targeted OSes, and can be installed without global package changes. If no candidate meets those constraints, stop before implementation and present the trade-off; manual capture remains the fallback.

**Step 4: Update the design**

Record the selected engine, helper runtime, environment manager, supported languages/OSes, pinned versions, model provider/license/size, benchmark result, and any limits in the design document. Re-read the design to ensure model downloads require separate approval.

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

**Step 2: Implement the selected engine adapter**

Wrap the Task 1 engine behind a narrow adapter. Convert Markdown headings/paragraphs into stable locators, normalize text without mutating the source, persist the sidecar atomically, and retain enough match evidence to explain uncertain mappings.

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
