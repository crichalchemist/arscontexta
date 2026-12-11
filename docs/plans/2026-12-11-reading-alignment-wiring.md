# Reading Alignment Wiring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give automatic alignment a runtime entry point: the reader's "Align this book" action builds a fingerprint-named sidecar through the user's own `whisper-cli`, and the reader switches to automatic mode only when a matching sidecar above the coverage floor exists.

**Architecture:** The builder library in `alignment.py` already turns a `whisper-cli` transcript into a sidecar; this plan adds what calls it. Sidecars get names derived from fingerprints, so the server finds them without a user-typed path. A POST endpoint starts one background build per pair, and a status endpoint reports `missing`, `building`, `failed`, `stale` or `current` with coverage. Setup stops offering to build or install `whisper-cli`, gains a real model download, and checks that `PATH` `python3` has PyYAML.

**Tech Stack:** Python 3.9+ standard library (`http.server`, `threading`, `subprocess`, `urllib`), PyYAML only where it already is; static HTML/CSS/JS; `node:test`; bash/zsh contract suite.

**Spec:** `docs/plans/2026-12-10-synchronized-reading-annotations-design.md`, especially "Revision 2026-12-11" and Validation Criteria. Its owner decisions 1–9 are binding. Its "Author's elaboration" items are defaults this plan adopts, except where a task says otherwise.

## Global Constraints

- Python floor 3.9 (`manifest.yaml`); no `typing` names newer than 3.9 at runtime, and no new third-party packages.
- Linux and macOS only; tests that run `sh` or a fake executable skip on Windows with a stated reason.
- Never build or install `whisper-cli`. Never download the model without the separate explicit approval.
- Automatic mode ⇔ a sidecar for the loaded pair that matches both current fingerprints, validates, and meets `MIN_ALIGNMENT_COVERAGE`. Its value, `0.5`, is provisional.
- Sidecars live only under the server's `alignment_root` (vault `ops/reading-reader/runtime/alignments/`) and are named `<text_fingerprint>-<audio_fingerprint>.json`.
- Generated files use `{vocabulary.*}` placeholders; `platforms/shared/skill-blocks/` is frozen.
- Synthetic fixtures only; no real book, audiobook or model in tests or CI.
- Run shell suites one at a time with `/opt/local/bin/bash` and `zsh`; bound gates with `gtimeout`; never time-bound `check-doc-claims.test.sh`.
- Commit messages carry no agent attribution trailer.

Focus-panel validation (word only in automatic mode, none in gaps, no WPM clock) is already pinned by `reader.test.js` ("maps audio time to the timestamped focus word without a WPM clock", "uses visible manual page mode when focus alignment is missing, stale, uncertain, or between anchors"); Task 3 must keep both green.

## Review Focus

1. The user edits the book or replaces the MP3 while a build runs: the finished build must not publish a sidecar for fingerprints that no longer match. Owned by Task 2, test `test_build_discards_result_when_sources_change_mid_build`.
2. `whisper-cli` hangs: the build must end as `failed` with a timeout reason, not stay `building` forever. Owned by Task 2, test `test_hung_whisper_cli_fails_with_timeout`.
3. A transcript of the wrong audio, or of a different edition: the build must fail on coverage, not produce an "automatic" reader with nothing anchored. Owned by Task 1, test `test_wrong_audio_build_fails_coverage_floor`.
4. The server restarts mid-build: no partial sidecar file remains, and status is `missing`, not `building`. Owned by Task 2, test `test_interrupted_build_leaves_no_partial_sidecar`.
5. The model download returns an HTML error page or is truncated: setup must not report the model as present. Owned by Task 4, test `test_download_rejects_wrong_size_or_checksum`.

---

### Task 1: Sidecar naming, discovery and coverage floor

**Files:**
- Modify: `generators/reading_reader/alignment.py`
- Modify: `generators/reading_reader/server.py` (`_serve_alignment_status`, the `/api/alignment` GET)
- Test: `generators/reading_reader/tests/test_alignment.py`, `generators/reading_reader/tests/test_server.py`

**Interfaces:**
- Produces:
  - `MIN_ALIGNMENT_COVERAGE: float = 0.5`
  - `sidecar_filename(text_fingerprint: str, audio_fingerprint: str) -> str`, returning `f"{text_fingerprint}-{audio_fingerprint}.json"`
  - `alignment_coverage(markdown: str, sidecar: AlignmentSidecar) -> float`: anchored source words ÷ all source words, using the same `_source_words` tokenizer; returns 0.0 for a book with no words.
  - `class CoverageError(ValueError)`.
  - `build_alignment(..., min_coverage: float = MIN_ALIGNMENT_COVERAGE)` raises `CoverageError(f"alignment anchored {coverage:.0%} of the book; the minimum is {MIN_ALIGNMENT_COVERAGE:.0%}")` when coverage is below the floor.
  - Server: `GET /api/alignment/status?book=&audio=` returns `{"status": "missing"|"stale"|"current", "reason": str, "coverage": float|null}`. `GET /api/alignment?book=&audio=` returns the matching sidecar, or 404. The `path=` parameter is removed from both.

- [ ] **Step 1: Write failing tests**
  - `test_sidecar_filename_is_derived_from_both_fingerprints`: `sidecar_filename("a"*64, "b"*64) == "a"*64 + "-" + "b"*64 + ".json"`.
  - `test_wrong_audio_build_fails_coverage_floor`: use a fixture book of 20+ words and a transcript sharing none of them; `assertRaisesRegex(CoverageError, "minimum is 50%")`.
  - `test_coverage_reports_anchored_share`: a fixture where 3 of 4 words anchor gives `alignment_coverage(...) == 0.75`.
  - `test_status_finds_sidecar_by_fingerprint_without_a_path`: save a built sidecar to `alignment_root / sidecar_filename(...)`; `GET /api/alignment/status?book=books/Book.md&audio=books/Book.mp3` returns `status == "current"` and the coverage.
  - `test_status_is_missing_when_no_sidecar_exists`: returns `missing`, even with a `whisper-cli` and model configured.
  - `test_status_is_current_without_whisper_cli`: a matching sidecar with `whisper_cli=None` and no model still returns `current`, because the tools only matter for building.
  - `test_status_is_stale_after_book_changes`: build, then edit the book; returns `stale` with reason `"book text has changed"`. Discovery uses the sidecar named from the *recorded* pair, so keep a per-pair index (below).
- [ ] **Step 2: Run** `python3 -m unittest generators.reading_reader.tests.test_alignment generators.reading_reader.tests.test_server`. Expected: the new tests fail (NameError or 400 on the missing `path`).
- [ ] **Step 3: Implement.** To detect stale, the server must know which sidecar belongs to a pair even after a source changes. Keep `alignment_root / "index.json"`, mapping `"<book>\n<audio>"` (vault-relative POSIX paths) to the last sidecar filename, written atomically with the same pattern as `save_sidecar`. Status logic:
  - no index entry or no file: `missing`;
  - the entry's fingerprints differ from the current ones: `stale`;
  - otherwise: `current`.
- [ ] **Step 4: Run** the same command plus `python3 -m unittest discover -s generators/reading_reader/tests -p 'test_*.py'`. Expected: OK. Existing `test_alignment.py` fixtures that are deliberately sparse (uncertainty and recovery cases) pass `min_coverage=0.0`, and each such call gets a one-line comment saying why.
- [ ] **Step 5: Commit** `Find alignment sidecars by fingerprint and enforce a coverage floor`.

### Task 2: Background build endpoint

**Files:**
- Create: `generators/reading_reader/build_jobs.py` (one job per pair; thread, state, timeout)
- Modify: `generators/reading_reader/alignment.py` (`run_whisper_cli` gains `timeout_seconds: float`), `generators/reading_reader/server.py` (POST route, config fields)
- Test: `generators/reading_reader/tests/test_build_jobs.py`, `generators/reading_reader/tests/test_server.py`

**Interfaces:**
- Consumes: Task 1's `sidecar_filename`, `CoverageError`, the index, and `run_whisper_cli(executable, model, audio, *, runner=None, timeout_seconds)`.
- Produces:
  - `class BuildJobs` with `start(book: Path, audio: Path) -> str` and `state(book: Path, audio: Path) -> dict`.
    - `start` returns `"started"` or `"already-running"`.
    - `state` returns `{"status": "building"|"failed"|"idle", "reason": str}`.
  - `create_server(..., whisper_cli: Optional[Path] = None, model_path: Optional[Path] = None, build_timeout_seconds: float = 3600.0)`.
  - `POST /api/alignment/build`, body `{"book": str, "audio": str}`, requires the session token and the Host check:
    - `202 {"status": "building"}` when started or already running;
    - `409 {"error": "<which of whisper-cli/model is missing>"}` when a precondition fails.
  - Status precedence: a running job reports `building`; a failed last job reports `failed` with its reason until the next start; otherwise Task 1's result.

- [ ] **Step 1: Write failing tests.** These use a fake `whisper-cli`: a `sh` script written into a temp dir. It answers `--version` with `whisper.cpp version: 1.9.6`, and given `--output-file P` writes `P.json` copied from the `test_alignment.py` full-JSON fixture whose words match the fixture book. Skip on `os.name == "nt"`.
  - `test_align_action_builds_sidecar_and_status_turns_current`: POST returns 202; poll status for up to 10 s; it reaches `current` with coverage ≥ 0.5, and the file `alignment_root / sidecar_filename(...)` exists.
  - `test_second_align_request_runs_one_build`: two POSTs, and the fake appends to a counter file; the counter reads 1.
  - `test_failing_whisper_cli_reports_its_error`: the fake exits 3 with stderr `boom`; status reaches `failed` and its reason contains `boom`; no sidecar is written.
  - `test_hung_whisper_cli_fails_with_timeout`: the fake sleeps 30, with `build_timeout_seconds=1`; status reaches `failed` and the reason contains `timed out`.
  - `test_build_discards_result_when_sources_change_mid_build`: the fake sleeps 1 while the test rewrites the book; status ends `failed` with reason `sources changed during alignment`, and no sidecar is published.
  - `test_interrupted_build_leaves_no_partial_sidecar`: the temp file pattern is `*.tmp`; after `server.shutdown()` mid-build and a new server, no `*.tmp` or sidecar exists and status is `missing`.
  - `test_align_without_whisper_cli_or_model_is_refused`: `whisper_cli=None` gives 409 naming `whisper-cli`; a missing model file gives 409 naming the model.
- [ ] **Step 2: Run** `python3 -m unittest generators.reading_reader.tests.test_build_jobs generators.reading_reader.tests.test_server`. Expected: FAIL (import error, then 404 on POST).
- [ ] **Step 3: Implement.**
  - The job thread fingerprints both sources first, runs `run_whisper_cli`, builds, and re-fingerprints.
  - It publishes only if the fingerprints are unchanged: write `<name>.tmp`, `os.replace` it to the sidecar, then update the index.
  - Startup deletes stray `*.tmp` files in `alignment_root`.
  - `subprocess.TimeoutExpired` becomes the reason `whisper-cli timed out after {n:.0f}s`.
- [ ] **Step 4: Run** the full Python suite. Expected: OK, with the Windows skips shown as skipped.
- [ ] **Step 5: Commit** `Start alignment builds from the reader through a background job`.

### Task 3: Reader UI — Align action, status, coverage

**Files:**
- Modify: `generators/reading_reader/static/index.html` (remove the `alignment-path` field; add an `align-book` button and an `alignment-status` line), `static/reader.js`, `static/reader.css` if needed
- Test: `generators/reading_reader/tests/reader.test.js`

**Interfaces:**
- Consumes: Task 1 and 2 endpoints and the shapes above.
- Produces (exported for tests): `describeAlignmentStatus(status: {status, reason, coverage}) -> {label: string, alignEnabled: boolean, automatic: boolean}`.

- [ ] **Step 1: Write failing tests** for `describeAlignmentStatus`:
  - `current` with coverage 0.82 → `label` contains `"82% aligned"`, `automatic === true`.
  - `missing` → `automatic === false`, `alignEnabled === true`, label mentions `Align this book`.
  - `building` → `alignEnabled === false`, label mentions `Aligning`.
  - `failed` with reason `boom` → label contains `boom`, `alignEnabled === true`, `automatic === false`.
  - `stale` → `automatic === false`, label says the sources changed.
- [ ] **Step 2: Run** `node --test generators/reading_reader/tests/reader.test.js`. Expected: FAIL (not exported).
- [ ] **Step 3: Implement.**
  - On load, call status with `book` and `audio`; fetch the sidecar only when the status is `current`.
  - The Align button POSTs, then polls status every 2 s until it is no longer `building`.
  - The reader switches to automatic mode without a reload when the status turns `current`.
  - The Focus panel and capture logic keep their existing per-position rules.
- [ ] **Step 4: Run** the Node tests, plus a manual browser check against the Task 2 fake. Record what was observed in the commit body. Expected: 17 existing + 5 new pass.
- [ ] **Step 5: Commit** `Add the Align this book action and coverage to the reader`.

### Task 4: Model download and preflight that sees the model

**Files:**
- Modify: `generators/reading_reader/dependencies.py`, `generators/reading_reader/manifest.yaml`
- Test: `generators/reading_reader/tests/test_dependencies.py`

**Interfaces:**
- Produces:
  - `ModelSpec` gains `url: str` (the file URL), `sha256: str`, and `expected_size_bytes` (measured).
  - `download_model(model_cache: Path, *, opener=urllib.request.urlopen) -> Path`: streams to `<file>.part`, verifies size and SHA-256, then `os.replace`s it to `model_cache / MODEL_SPEC.filename`. A mismatch raises `RuntimeError` naming the field and leaves no file.
  - `check_dependencies(path=None, *, model_cache: Optional[Path] = None)` sets `model_path` when the file exists and its size matches.

- [ ] **Step 1: Measure, without downloading weights.** Run `curl -sIL https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin`. Record `x-linked-size` and `x-linked-etag` (the LFS SHA-256) in `MODEL_SPEC` and `manifest.yaml`, and quote the raw header lines in the commit body. Replace `142 * 1024 * 1024` and `148897792`. If either header is absent, stop and ask the owner.
- [ ] **Step 2: Write failing tests:**
  - `test_download_rejects_wrong_size_or_checksum`: a fake opener serves `b"<html>error</html>"`; expect `RuntimeError` matching `size`, and no file left in the cache.
  - `test_download_writes_verified_model`: patch `MODEL_SPEC` to a 16-byte payload with its real SHA-256; the returned path exists.
  - `test_preflight_reports_present_model`: create a correctly sized file; `check_dependencies(path=..., model_cache=...).model_path` equals it.
- [ ] **Step 3: Run** the dependency tests. Expected: FAIL.
- [ ] **Step 4: Implement.** Delete `Installer`, the installer branch of `execute_approved_setup`, and `install_method`; `whisper-cli` is bring-your-own. Keep `execute_approved_setup` only for the model, or remove it if setup calls `download_model` directly, and update its tests to match.
- [ ] **Step 5: Run** the full Python suite. Expected: OK.
- [ ] **Step 6: Commit** `Download and verify the model; stop modelling a whisper-cli install`.

### Task 5: Setup, feature block and launcher rules

**Files:**
- Modify: `skills/setup/SKILL.md` (about L1489–1540), `generators/features/audio-reading.md`, `generators/reading_reader/launch.sh`, `generators/reading_reader/server.py` `main()` (new `--whisper-cli` and `--model-file` flags)
- Remove from setup's copy list: `launch.cmd`; keep the file in the generator tree only if the shell suite still needs it, otherwise delete it and its test
- Test: `reference/test/audio-reading.test.sh`, `generators/reading_reader/tests/test_packaged_layout.py`

**Interfaces:**
- Consumes: Task 2's `create_server` parameters and Task 4's `download_model` and `check_dependencies(model_cache=)`.

- [ ] **Step 1: Write failing shell assertions** in `audio-reading.test.sh`, and keep `assert_not_contains` loud when `rg` is absent: check `command -v rg` once and fail the suite if missing.
  - The setup text never says to build or install `whisper-cli` (`assert_not_contains skills/setup/SKILL.md 'build.*(whisper|alignment executable)'`).
  - Setup checks `python3 -c 'import yaml'` on `PATH` and states that review-and-queue is unavailable without it.
  - The feature block defines automatic mode by a matching sidecar and coverage, not by dependencies being present.
  - Setup no longer copies `launch.cmd`.
  - `launch.sh` passes `--whisper-cli` and `--model-file ops/reading-reader/models/ggml-base.en.bin`.
- [ ] **Step 2: Run** both shells. Expected: the new assertions fail.
- [ ] **Step 3: Edit the prose and launcher.**
  - `launch.sh` resolves `command -v whisper-cli` at launch and passes it only if found.
  - The model approval step calls `download_model` with the isolated interpreter.
- [ ] **Step 4: Run** both shells, the Python suite and `node --test`. Expected: all pass. `test_packaged_layout` covers the new launcher arguments.
- [ ] **Step 5: Commit** `Setup offers no whisper-cli build, downloads the model, checks PATH PyYAML`.

### Task 6: Pins, ledger, and plan records

**Files:**
- Modify: `CONTRIBUTING.md` and `docs/verification.md` (the `audio-reading.test.sh` total), `docs/plans/2026-12-10-synchronized-reading-annotations.md` (Task 9 result note, superseded file lists), and root `CLAUDE.md:98` ("17 blocks" → measured)

- [ ] **Step 1: Measure.** Run `ls generators/features/*.md | /usr/bin/grep -c .` and the new suite totals under both shells.
- [ ] **Step 2: Update** the pins and the Task 9 result note with measured counts and a "not verified" list: real inference, packaged `whisper-cli` versions, and the queue-lock race (run 48828900332).
- [ ] **Step 3: Run** `gtimeout 600 /opt/local/bin/bash reference/check-doc-claims.sh`, `check-portability.sh`, `check-prose-paths.sh` and `check-vocabulary-schema.sh`. Expected: PASS for each.
- [ ] **Step 4: Commit** and push; confirm that both workflows pass on PR #35.
