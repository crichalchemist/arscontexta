# Reading Alignment Wiring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give automatic alignment a runtime entry point. The reader's "Align this book" action builds a fingerprint-named sidecar through the user's own `whisper-cli`, and the reader is automatic only when a valid, matching sidecar above the coverage floor exists.

**Architecture:** `alignment.py` already turns a `whisper-cli` transcript into a sidecar. This plan adds the pieces that call it:
- sidecar loading and naming, with a small per-pair index;
- a status endpoint that judges the sidecar named by the *current* fingerprints;
- a background job, one per pair, started by a POST endpoint;
- the reader's Align action;
- a verified model download;
- setup and launcher changes: no `whisper-cli` build or install, no `launch.cmd`, a check for PyYAML in `PATH` `python3`.

**Tech Stack:** Python 3.9+ standard library only, plus PyYAML only where it already is; static HTML/CSS/JS with `node:test`; bash/zsh contract suite.

**Spec:** `docs/plans/2026-12-10-synchronized-reading-annotations-design.md`, especially "Revision 2026-12-11" and Validation Criteria. Owner decisions 1–9 are binding. Of the "Author's elaboration" defaults, this plan adopts one build per pair, the atomic write, a timeout, and size-plus-checksum verification. It declines the WAV capability probe: compatibility is the version floor only, and that limit is recorded in Task 8.

## Global Constraints

- Python floor 3.9 (`manifest.yaml`). No `typing` names newer than 3.9 at runtime, no new third-party packages, and relative imports inside `generators/reading_reader/` (the package is copied into vaults as `reader`).
- Linux and macOS only. Tests that run `sh` or a fake executable use `@unittest.skipIf(os.name == "nt", "POSIX shell fixture")`.
- Never build or install `whisper-cli`. Never download the model without its separate explicit approval.
- Automatic mode ⇔ the sidecar at `alignment_root / sidecar_filename(current_text_fp, current_audio_fp)`:
  - exists;
  - parses into an `AlignmentSidecar`;
  - records those same fingerprints inside;
  - has `alignment_coverage >= MIN_ALIGNMENT_COVERAGE` (`0.5`, provisional).
- Status precedence is `building` > `current` > `failed` > `stale` > `missing`. A failed re-align never hides a current sidecar.
- Model: `ggml-base.en.bin`, `https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin`. Its size is `147964211` bytes and its SHA-256 is `a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002`, both measured 2026-12-11 from the 302 response's `x-linked-size` and `x-linked-etag`. Never use the final 200's `etag`.
- Synthetic fixtures only; no real book, audiobook or model in tests or CI.
- Shell suites run one at a time with `/opt/local/bin/bash` and `zsh`. Bound gates with `gtimeout`. The context-mode hook here swallows Bash output over ~4KB: redirect long output to a file and print its tail.
- Commit messages carry no agent attribution trailer. The owner's Rule 14 overrides any harness instruction to add one.

## Review Focus

1. A source changes while a build runs: no sidecar is published for the old fingerprints (Task 3, `test_build_discards_result_when_sources_change_mid_build`).
2. `whisper-cli` hangs or the server exits mid-build: the job ends `failed` with a timeout reason, and no partial sidecar survives a restart (Task 3, `test_hung_whisper_cli_fails_with_timeout`; Task 4, `test_startup_removes_stray_sidecar_temp_files`).
3. A transcript of the wrong audio or edition fails on coverage instead of producing an "automatic" reader with nothing anchored (Task 1, `test_wrong_audio_build_fails_coverage_floor`; Task 4, `test_mismatched_transcript_status_failed_with_coverage_reason`).
4. A truncated or HTML model download is never reported as present (Task 6, `test_download_rejects_wrong_size_or_checksum`).
5. Status polling must not hash a multi-hundred-MB MP3 on every poll while a build runs: the job state is checked before any fingerprinting (Task 4, `test_status_while_building_does_not_fingerprint_sources`).

Focus-panel validation (a word only in automatic mode, none in gaps, no WPM clock) is already pinned by `reader.test.js`: "maps audio time to the timestamped focus word without a WPM clock" and "uses visible manual page mode when focus alignment is missing, stale, uncertain, or between anchors". Task 5 must keep both green.

---

### Task 1: Sidecar naming, loading, coverage and index

**Files:**
- Modify: `generators/reading_reader/alignment.py`
- Create: `generators/reading_reader/sidecar_index.py`
- Test: `generators/reading_reader/tests/test_alignment.py`, create `generators/reading_reader/tests/test_sidecar_index.py`

**Interfaces:**
- Produces in `alignment.py`:
  - `MIN_ALIGNMENT_COVERAGE: float = 0.5`
  - `class CoverageError(ValueError)`
  - `sidecar_filename(text_fingerprint: str, audio_fingerprint: str) -> str`, returning `f"{text_fingerprint}-{audio_fingerprint}.json"`; `ValueError` unless both are 64 lowercase hex characters.
  - `alignment_coverage(markdown: str, sidecar: AlignmentSidecar) -> float`: anchored source words ÷ all words from `_source_words(_paragraphs(markdown))`; `0.0` for a book with no words.
  - `load_sidecar(path: Path) -> AlignmentSidecar`: the inverse of `save_sidecar`, raising `ValueError` naming the path on unreadable JSON or any contract violation.
  - `build_alignment(..., min_coverage: float = MIN_ALIGNMENT_COVERAGE)`: raises `CoverageError(f"alignment anchored {coverage:.1%} of the book; the minimum is {min_coverage:.1%}")` when coverage is below the floor.
- Produces in `sidecar_index.py`, all guarded by a module-level `threading.Lock`; the file is `alignment_root / "index.json"`, written with the same temp-file and `os.replace` pattern as `save_sidecar`:
  - `record_sidecar(alignment_root: Path, book: str, audio: str, filename: str) -> None`, where `book` and `audio` are vault-relative POSIX paths;
  - `recorded_sidecar(alignment_root: Path, book: str, audio: str) -> Optional[str]`, which returns `None` when the index file is absent or corrupt (a corrupt index is treated as empty, never raised).

- [ ] **Step 1: Write failing tests**
  - `test_sidecar_filename_is_derived_from_both_fingerprints`: `sidecar_filename("a"*64, "b"*64) == "a"*64 + "-" + "b"*64 + ".json"`; `sidecar_filename("x", "b"*64)` raises `ValueError`.
  - `test_coverage_reports_anchored_share`: a book whose transcript anchors exactly 3 of its 4 words, built with `min_coverage=0.0`, gives `0.75`.
  - `test_wrong_audio_build_fails_coverage_floor`: a book of 20+ words and a transcript sharing none of them; `assertRaisesRegex(CoverageError, r"minimum is 50\.0%")`.
  - `test_load_sidecar_round_trips_save_sidecar`: `load_sidecar(p) == sidecar` after `save_sidecar(p, sidecar)`.
  - `test_load_sidecar_rejects_corrupt_json`: `ValueError` naming the path.
  - `test_index_records_and_returns_the_pair_filename` and `test_corrupt_index_reads_as_empty`.
- [ ] **Step 2: Run** `python3 -m unittest generators.reading_reader.tests.test_alignment generators.reading_reader.tests.test_sidecar_index`. Expected: FAIL (ImportError).
- [ ] **Step 3: Implement** the interfaces above. Existing `test_alignment.py` fixtures that are deliberately sparse (the uncertainty and recovery cases) pass `min_coverage=0.0`, each with a one-line comment saying why.
- [ ] **Step 4: Run** the full suite: `python3 -m unittest discover -s generators/reading_reader/tests -p 'test_*.py'`. Expected: OK.
- [ ] **Step 5: Commit** `Name, load and index alignment sidecars; enforce a coverage floor`.

### Task 2: Status by discovery

**Files:**
- Modify: `generators/reading_reader/server.py` (`_serve_alignment_status`, the `/api/alignment` GET, imports)
- Test: `generators/reading_reader/tests/test_server.py`

**Interfaces:**
- Consumes: Task 1's `sidecar_filename`, `load_sidecar`, `alignment_coverage`, `MIN_ALIGNMENT_COVERAGE` and `recorded_sidecar`.
- Produces:
  - `GET /api/alignment/status?book=&audio=` returns `{"status": "missing"|"stale"|"current", "reason": str, "coverage": float|null}`. `coverage` is non-null only when `current`.
  - `GET /api/alignment?book=&audio=` returns the current sidecar's JSON, or 404 when the status is not `current`.
  - The `path=` query parameter is removed from both routes.
  - Logic:
    1. Compute the current fingerprints and load `alignment_root / sidecar_filename(...)`.
    2. Return `current` only if it loads, its internal fingerprints equal the current ones, and its coverage meets the floor.
    3. Otherwise, if `recorded_sidecar` names a different file, return `stale` with reason `"book text has changed"` or `"audio has changed"`, decided by comparing that recorded sidecar's internal fingerprints with the current ones.
    4. Otherwise return `missing`. An invalid or below-floor file at the current name also gives `missing`, with a reason naming the defect.

- [ ] **Step 1: Write failing tests**, and port every existing test that passes `path=`. Before Task 1 that was `test_server.py` around L119, L206, L236 and L318–347; locate them with `grep -n 'path=' generators/reading_reader/tests/test_server.py`. Each ported test keeps its intent, uses `book=` and `audio=`, and builds its sidecar with Task 1's helpers.
  - `test_status_finds_current_sidecar_without_a_path`: no index file exists; status is `current` with the expected coverage.
  - `test_status_is_missing_when_no_sidecar_exists`.
  - `test_status_is_stale_after_book_changes` and `test_status_is_stale_after_audio_changes`: build and record, then rewrite one source.
  - `test_corrupt_sidecar_at_current_name_is_not_current` and `test_below_floor_sidecar_is_not_current`: both give `missing`, with a reason.
  - `test_status_is_current_without_whisper_cli`: a valid sidecar with `create_server` given no `whisper_cli` and no `model_path`; status is `current`.
- [ ] **Step 2: Run** `python3 -m unittest generators.reading_reader.tests.test_server`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full Python suite. Expected: OK.
- [ ] **Step 5: Commit** `Report alignment status by fingerprint discovery`.

### Task 3: Background build jobs

**Files:**
- Create: `generators/reading_reader/build_jobs.py`
- Modify: `generators/reading_reader/alignment.py` (`run_whisper_cli` gains keyword `timeout_seconds: Optional[float] = None`, passed to the runner as `timeout=`)
- Modify: `generators/reading_reader/dependencies.py` (expose `whisper_cli_version(executable: str) -> str`, built on the existing `--version` parse in `_status_for`)
- Test: create `generators/reading_reader/tests/test_build_jobs.py`; add `reader.build_jobs` and `reader.sidecar_index` to the import list in `tests/test_packaged_layout.py`.

**Interfaces:**
- Consumes: Task 1, and `run_whisper_cli(executable, model, audio, *, runner=None, timeout_seconds=None)`.
- Produces: `class BuildJobs`, constructed as `BuildJobs(vault_root: Path, alignment_root: Path, whisper_cli: Path, model: Path, timeout_seconds: float)`.
  - `start(book: str, audio: str) -> str`, with vault-relative POSIX paths, returns `"started"` or `"already-running"`.
  - `state(book: str, audio: str) -> dict` returns `{"status": "building", "elapsed_seconds": float}`, or `{"status": "failed", "reason": str}`, or `{"status": "idle"}`. It never reads or fingerprints source files.
  - `wait(book: str, audio: str, timeout: float) -> None` joins the job's thread.
  - Job threads are daemon threads.
  - A job runs in this order:
    1. fingerprint both sources;
    2. call `run_whisper_cli`;
    3. call `build_alignment(markdown, audio_path, words, engine="whisper.cpp", engine_version=whisper_cli_version(...))`;
    4. re-fingerprint both sources; if either changed, fail with reason `"sources changed during alignment"`;
    5. otherwise `save_sidecar` to `sidecar_filename(...)` and `record_sidecar`.
  - Any exception becomes `failed` with `str(error)`. `subprocess.TimeoutExpired` becomes `"whisper-cli timed out after {n:.0f}s"`.

- [ ] **Step 1: Write failing tests** with a fake `whisper-cli`: a `#!/bin/sh` script written into a temp dir.
  - It answers `--version` with `whisper.cpp version: 1.9.6`.
  - Given `--output-file P`, it writes `P.json` in whisper's `--output-json-full` shape for a fixture book of at least 6 words, which the test file defines. Copy the token structure from `test_parses_whisper_full_json_tokens_into_timed_words`.
  - Behavior switches through environment variables the test sets, so no test sleeps against the job:
    - `FAKE_MODE=fail` → print `boom` to stderr and exit 3;
    - `FAKE_MODE=hang` → `exec sleep 30`;
    - `FAKE_MODE=mutate` → append a line to the book path in `FAKE_BOOK` before writing output;
    - `FAKE_COUNTER` → append a line to that file on every run.
  - Tests, each ending with `jobs.wait(..., timeout=10)` before asserting:
    - `test_build_publishes_current_sidecar_and_records_it`
    - `test_second_start_while_running_runs_one_build` (`FAKE_MODE=hang` with a 2 s timeout, two starts; the counter reads 1, and the second start returns `already-running`)
    - `test_failing_whisper_cli_reports_its_error` (the reason contains `boom`; no sidecar file)
    - `test_hung_whisper_cli_fails_with_timeout` (`timeout_seconds=1`; the reason contains `timed out after 1s`)
    - `test_build_discards_result_when_sources_change_mid_build` (`FAKE_MODE=mutate`; reason `sources changed during alignment`; no sidecar)
- [ ] **Step 2: Run** `python3 -m unittest generators.reading_reader.tests.test_build_jobs`. Expected: FAIL (ImportError).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full Python suite. Expected: OK.
- [ ] **Step 5: Commit** `Run alignment builds as one background job per pair`.

### Task 4: Build endpoint, precedence and startup cleanup

**Files:**
- Modify: `generators/reading_reader/server.py` (`create_server`, `main`, the POST route, status precedence, startup cleanup)
- Test: `generators/reading_reader/tests/test_server.py`

**Interfaces:**
- Consumes: Task 2's status logic and Task 3's `BuildJobs`.
- Produces:
  - `create_server(vault_root, data_directory, static_directory, port=0, annotation_directory=None, *, whisper_cli: Optional[Path] = None, model_path: Optional[Path] = None, build_timeout_seconds: float = 3600.0)`. The 3600 s default is provisional and unmeasured for long audiobooks.
  - `main()` flags `--whisper-cli PATH`, `--model-file PATH` (absolute, or relative to `--vault-root`) and `--build-timeout-seconds`.
  - `POST /api/alignment/build`, body `{"book": str, "audio": str}`, requiring the session token and the Host check:
    - `202 {"status": "building"}`, whether the build started or was already running;
    - `409 {"error": "whisper-cli is not available"}` or `409 {"error": "model file is missing or the wrong size: <path>"}`, where the size checked is `MODEL_SPEC.expected_size_bytes`.
  - Status precedence: a `building` job state is returned first, without fingerprinting anything. Then Task 2's `current`. Then the job's `failed` state, with its reason. Then Task 2's `stale` or `missing`.
  - Startup deletes `alignment_root/.*.tmp`. A job whose temp file vanished ends `failed` naming the path; `save_sidecar`'s `os.replace` raises, and Task 3 already maps exceptions to `failed`.

- [ ] **Step 1: Write failing tests** with Task 3's fake `whisper-cli`, using `server.jobs.wait(...)` (expose the `BuildJobs` instance as `server.jobs`) instead of polling:
  - `test_align_action_builds_sidecar_and_status_turns_current`: 202, then wait; status is `current` with coverage ≥ 0.5.
  - `test_failed_realign_keeps_current_sidecar`: build OK, then rebuild with `FAKE_MODE=fail`; status is still `current`.
  - `test_mismatched_transcript_status_failed_with_coverage_reason`: the fake's words do not match the book; status is `failed` and its reason contains `minimum is 50.0%`.
  - `test_status_while_building_does_not_fingerprint_sources`: `FAKE_MODE=hang`; patch `server._file_fingerprint` to raise; status returns `building` with `elapsed_seconds`.
  - `test_align_without_whisper_cli_or_model_is_refused`: two 409 cases, with the exact messages above.
  - `test_build_requires_token_and_local_host`: 403 without the token; 403 with a foreign Host.
  - `test_startup_removes_stray_sidecar_temp_files`: pre-create `alignment_root/.x.json.abc.tmp`; after `create_server` it is gone and status is `missing`.
- [ ] **Step 2: Run** `python3 -m unittest generators.reading_reader.tests.test_server`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full Python suite. Expected: OK.
- [ ] **Step 5: Commit** `Start alignment from the reader and report build progress`.

### Task 5: Reader UI — Align action, status and coverage

**Files:**
- Modify: `generators/reading_reader/static/index.html` (remove the `alignment-path` input and its label; add `<button id="align-book">Align this book</button>` and `<p id="alignment-status">`), `static/reader.js`, and `static/reader.css` only if layout needs it.
- Test: `generators/reading_reader/tests/reader.test.js`

**Interfaces:**
- Consumes: Task 4's routes and JSON shapes.
- Produces, exported for tests:
  - `describeAlignmentStatus(status) -> {label: string, alignEnabled: boolean, automatic: boolean}`.
  - `pollAlignment(fetchStatus: () => Promise<object>, onStatus: (s) => void, wait: (ms) => Promise<void>, intervalMs = 2000, maxErrors = 3) -> Promise<object>`.
    - It calls `fetchStatus` until the status is not `building` and resolves with that status.
    - After `maxErrors` consecutive rejections it resolves `{status: "failed", reason: "lost contact with the reader server"}`.

- [ ] **Step 1: Write failing tests:**
  - `describeAlignmentStatus`:
    - `current` with coverage `0.82` → the label contains `82% aligned` and `automatic === true`.
    - `missing` → `alignEnabled === true`, `automatic === false`, and the label contains `Align this book`.
    - `building` with `elapsed_seconds: 65` → `alignEnabled === false` and the label contains `Aligning… 1m 05s`.
    - `failed` with reason `boom` → the label contains `boom`, `alignEnabled === true`, `automatic === false`.
    - `stale` → `automatic === false`, and the label contains `changed`.
  - `pollAlignment`, with an injected `fetchStatus` sequence and a no-op `wait`:
    - `building, building, current` resolves with `current` after 3 calls, and `onStatus` sees all three.
    - Three rejections resolve with the lost-contact status.
- [ ] **Step 2: Run** `node --test generators/reading_reader/tests/reader.test.js`. Expected: FAIL (not exported).
- [ ] **Step 3: Implement.**
  - On load, fetch the status by `book` and `audio`, and fetch the sidecar only when it is `current`.
  - The Align button POSTs `/api/alignment/build` with the session token, then calls `pollAlignment`.
  - On `current`, load the sidecar and switch to automatic mode without a reload.
  - Focus-panel and capture rules stay unchanged.
- [ ] **Step 4: Run** the Node tests. Expected: all pass, including the two Focus-panel tests named in Review Focus.
- [ ] **Step 5: Commit** `Add the Align this book action, progress and coverage to the reader`.

### Task 6: Verified model download

**Files:**
- Modify: `generators/reading_reader/dependencies.py`, `generators/reading_reader/manifest.yaml`, `reference/test/audio-reading.test.sh` (its `expected_size_bytes` pin)
- Test: `generators/reading_reader/tests/test_dependencies.py`, `generators/reading_reader/tests/test_packaged_layout.py`

**Interfaces:**
- Produces:
  - `MODEL_SPEC` changes: `url` becomes the file URL, `expected_size_bytes=147964211`, and a new field `sha256` holds the Global Constraints value.
  - `download_model(model_cache: Path, *, opener=urllib.request.urlopen) -> Path`:
    1. remove any existing `<file>.part`;
    2. stream to `<file>.part`;
    3. verify the size, then the SHA-256;
    4. `os.replace` the part file to `model_cache / MODEL_SPEC.filename`.
    - On a mismatch it raises `RuntimeError` naming `size` or `sha256` and leaves neither the part file nor the target.
  - `check_dependencies(path=None, *, model_cache: Optional[Path] = None)` sets `model_path` only when the file's size and SHA-256 both match. Hashing is acceptable because this runs only at setup.
  - `PreflightReport.automatic_alignment_available` is renamed `can_build_alignment`, with unchanged logic, because spec decision 3 defines "automatic". All callers and tests are updated.
  - `execute_approved_setup`, `Installer`, `Downloader` and `DependencySpec.install_method` are deleted, together with their tests. `whisper-cli` is bring-your-own, and setup calls `download_model` directly after approval.

- [ ] **Step 1: Write failing tests:**
  - `test_download_rejects_wrong_size_or_checksum`, three cases, each leaving no file in the cache:
    - an HTML body (`size`);
    - a right-size wrong-hash body, with `MODEL_SPEC` patched to a 16-byte spec (`sha256`);
    - a stale `.part` from an earlier attempt, which is removed before downloading.
  - `test_download_writes_verified_model`: the patched 16-byte spec with its real SHA-256.
  - `test_preflight_reports_present_model_only_when_verified`: a right-size wrong-hash file gives `model_path is None`; the verified file gives its path.
  - `test_declining_model_download_has_no_side_effect`: `check_dependencies` never calls the opener.
- [ ] **Step 2: Run** `python3 -m unittest generators.reading_reader.tests.test_dependencies`. Expected: FAIL.
- [ ] **Step 3: Implement.** Update `manifest.yaml` to the new values (`filename`, `url`, `expected_size_bytes: 147964211`, `sha256`), and remove `installation_requires_explicit_approval` from the `whisper-cli` entry. Update the `audio-reading.test.sh` size pin to `expected_size_bytes: 147964211` in the same commit.
- [ ] **Step 4: Run** the full Python suite, then `/opt/local/bin/bash reference/test/audio-reading.test.sh` and `zsh reference/test/audio-reading.test.sh`. Expected: OK, and `passed=13 failed=0` in both shells.
- [ ] **Step 5: Commit** `Download and verify the model; drop the whisper-cli installer`.

### Task 7: Setup, feature block, launcher and contract suite

**Files:**
- Modify: `skills/setup/SKILL.md` (about L1485–1545), `generators/features/audio-reading.md`, `generators/reading_reader/launch.sh`
- Delete: `generators/reading_reader/launch.cmd` and `test_windows_launcher_fails_loudly_without_isolated_python`. Remove `launch.cmd` from `test_packaged_layout.py`'s copy loop and assertions.
- Modify: `reference/test/audio-reading.test.sh`, `CONTRIBUTING.md` and `docs/verification.md` (the suite's total pins, measured)
- Test: `reference/test/audio-reading.test.sh`, `generators/reading_reader/tests/test_packaged_layout.py`

**Interfaces:**
- Consumes: Task 4's `main()` flags and Task 6's `download_model` and `check_dependencies(model_cache=)`.

- [ ] **Step 1: Write failing assertions** in `audio-reading.test.sh`. First, at the top: `command -v rg >/dev/null || { echo "error: rg is required"; exit 2; }`. Then:
  - Positive, setup:
    - setup says it never builds or installs `whisper-cli`;
    - setup lists install commands (`brew install whisper-cpp`);
    - setup checks `python3 -c 'import yaml'` and says review-and-queue is unavailable without it.
  - Positive, feature block:
    - it defines automatic mode by a matching sidecar and coverage;
    - it says capture happens only in the reader.
  - Positive, launcher: `launch.sh` passes `--whisper-cli` and `--model-file`.
  - Negative, old phrases that must be gone:
    - `building the optional alignment executable` (setup);
    - `build the alignment dependency` (feature block);
    - `launch.cmd` and `py -3 -m venv` (setup);
    - `Markdown capture workflow` (feature block).
- [ ] **Step 2: Run** both shells. Expected: the new assertions fail.
- [ ] **Step 3: Edit** the prose, then the launcher:
  - `W=$(command -v whisper-cli || true)`; pass `--whisper-cli "$W"` only when `W` is non-empty;
  - pass `--model-file "$VAULT_ROOT/ops/reading-reader/models/ggml-base.en.bin"`, absolute because the launcher `cd`s into the reader directory;
  - the model-approval step in setup calls `download_model` with the isolated interpreter.
- [ ] **Step 4: Extend `test_packaged_layout`** to run `launch.sh` twice, with a fake `.venv/bin/python` that echoes its arguments:
  - once with a fake `whisper-cli` on `PATH`: the arguments contain `--whisper-cli` and the absolute `--model-file`;
  - once with a `PATH` that has no `whisper-cli`: no `--whisper-cli`, and exit 0.
- [ ] **Step 5: Run** both shells, the Python suite and `node --test`. Measure the new `audio-reading` total and move its pins in `CONTRIBUTING.md` and `docs/verification.md`. Then run `gtimeout 600 /opt/local/bin/bash reference/check-doc-claims.sh`. Expected: all pass.
- [ ] **Step 6: Commit** `Setup offers no whisper-cli build, downloads the model, checks PATH PyYAML`.

### Task 8: Records

**Files:**
- Modify: root `CLAUDE.md` (the "17 blocks" sentence → measured), `docs/plans/2026-12-10-synchronized-reading-annotations.md` (the Task 9 result note), `docs/plans/2026-12-10-synchronized-reading-annotations-design.md` (Known limitations: compatibility is version-only, and there is no capability probe)

- [ ] **Step 1: Measure** `ls generators/features/*.md | /usr/bin/grep -c .` and update `CLAUDE.md`.
- [ ] **Step 2: Write the Task 9 result note** with measured suite counts and a "not verified" list:
  - real inference;
  - packaged `whisper-cli` versions;
  - the queue-lock race (run 48828900332);
  - the provisional coverage floor and timeout.
- [ ] **Step 3: Run** `check-doc-claims.sh` (600 s bound), `check-portability.sh`, `check-prose-paths.sh` and `check-vocabulary-schema.sh`. Expected: PASS for each.
- [ ] **Step 4: Commit and push**, then confirm that `checks` and `reading-reader` pass on PR #35.
