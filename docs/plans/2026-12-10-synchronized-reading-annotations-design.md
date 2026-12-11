# Synchronized Reading and Annotation

**Status:** Revised 2026-12-11 after the implementation review of PR #35 (see [Revision 2026-12-11](#revision-2026-12-11)). Manual capture, session review and queueing are implemented. Automatic alignment is specified here but has no runtime entry point yet. `whisper.cpp` is selected; its Vulkan/MoltenVK build compiles on the Intel Mac, but no model inference has run on any OS, pending separate model-download approval.

## Problem

Knowledge workers may have a full book in Markdown and a matching-edition audiobook as a local MP3. They need to capture thoughts while listening and preserve enough provenance to return later to the exact passage and audio position. These captures should enter the generated vault's existing processing pipeline, where they can become notes and links without editing or cluttering the book itself.

The primary feature is a synchronized reading and annotation workflow. Automated bridge discovery is a possible downstream use, not the feature's core.

## Goals

- Add an opt-in, reusable capability to Ars Contexta's generated systems.
- Provide a dedicated local reader for Linux and macOS that plays an MP3, displays the Markdown, and follows the passage currently playing.
- Support pause-and-type capture. Save each thought as an individual record linked to the source book and anchored by passage, chapter, and audio time range, with a context window of up to two surrounding paragraphs.
- Keep records from one listening session grouped for review and batch queueing while retaining their individual identities.
- Use local speech recognition with word timestamps, then deterministically map recognized words back to the Markdown book. Surface uncertainty and stale alignment instead of guessing silently.
- Detect required tools and versions in `PATH` and list missing dependencies. `whisper-cli` is bring-your-own: setup reports whether a compatible one is on `PATH` and shows install commands, but never installs it. The only installed dependency is the Python package the review command needs (PyYAML), and only after approval, into an isolated per-vault/per-feature environment.
- Treat model weights as dependencies too: show their provider, expected size, and license, request separate approval before download, and keep approved files in a local feature cache.
- Preserve a useful manual timestamp-and-passage capture mode when dependency setup is declined or fails.

## Non-goals

- Modifying the full-book Markdown or audiobook during annotation.
- PDF offset alignment in the first version; scope is Markdown text paired with MP3 audio.
- Depending on Spotify playback position for synchronization.
- Adding a new graph database, vector database, cloud service, or independent processing queue.
- Generating bridge notes or links automatically without review.
- Relying on an LLM to produce speech timestamps or passage provenance.
- Windows in the first version. Review-and-queue shells out to the vault's bash queue library, and on Windows a bare `bash` resolves to the WSL stub. Setup does not ship `launch.cmd` or the Windows venv commands until Windows is supported.
- Languages other than English in the first version. The selected `base.en` model is English-only.
- Building or installing `whisper.cpp` during setup. Setup detects a `whisper-cli` the user already has and shows how to install one; it never compiles or installs it.

## Existing System Fit

This repository generates vaults; its files are not the user's knowledge system. The feature should therefore be an optional generator block and produce a self-contained local tool in the generated vault, using its configured vocabulary and paths.

Generated systems already route unprocessed material through the inbox and use `/seed`, `/reduce`, and the task queue to process sources. Each annotation can be a small inbox record with provenance and a wiki-link to the book. When this optional feature is enabled, its source type must be added to the generated processing-pipeline provenance contract. Existing graph traversal/backlinks make those records discoverable from the book without writing reverse links into the source. Session identifiers can group separate annotation records for review and batch queueing.

## Approaches Considered

1. **Manual timestamp and passage anchoring.** Simple and robust, but does not keep the text synchronized with playback. Retain as the fallback.
2. **Live speech recognition.** Can follow audio without relying on book text, but adds transcription error and a second matching step. Not the preferred path for matching editions.
3. **Local ASR plus text matching.** `whisper.cpp` produces timestamped recognized words locally; a deterministic matcher maps those words to the Markdown and records match evidence. This is the selected approach because it has an Intel-compatible CPU path and a Vulkan backend worth testing on the target Radeon Pro 580. Whisper's word timestamps are experimental, so uncertain or uncovered spans must remain reviewable and never be silently anchored.

## Proposed Components

1. **Generated local reader:** A dedicated interface for selecting a book/audio pair, playing audio, displaying chaptered Markdown, following the aligned passage, and pausing to enter a thought.
2. **Alignment builder:** A local, rebuildable process that runs `whisper.cpp`, maps timestamped transcript words to normalized Markdown with deterministic sequence matching, and creates a sidecar mapping audio times to stable text anchors. The sidecar records fingerprints and match evidence so changes invalidate it and weak matches can be reviewed. It uses whichever backend the user's own `whisper-cli` was built with; the reader passes no backend flags. The Intel Mac Vulkan/MoltenVK build recorded below is evidence that such a build compiles, not a backend this feature selects.
3. **Annotation capture:** Writes one Markdown record per thought, containing the annotation body, source-book link, reading-session identifier, chapter, quoted passage, up to two surrounding paragraphs, aligned passage start/end times, capture position, and alignment status. Use generated vocabulary and paths; do not hardcode a directory layout.
4. **Session review and queueing:** Shows captures together at session end. On confirmation, queues the individual records together through the existing queue rather than merging them into a synthetic transcript.
5. **Dependency setup:** Checks declared executable/version requirements in `PATH` and the feature environment, presents missing items and their purpose, requests approval, installs only approved items into the isolated environment, and repeats validation. Failures are explicit. For `whisper-cli`, "missing" yields install instructions, not an install.
6. **Focus panel:** Shows the word currently playing, taken from the sidecar's word timestamps, with an optional focal cue. It is active only in automatic mode; otherwise it says it is unsynchronized and the reader stays in manual page mode. It never estimates position from a words-per-minute clock.

## Data Flow

1. The user selects a Markdown book and matching local MP3.
2. Setup checks whether dependencies for the reader and a compatible `whisper-cli` are available. A missing Python package for the reader is listed for approval before any installation occurs; a missing `whisper-cli` is reported with install commands and is never installed. Model files are listed separately with provider, expected size, and license, and require approval before download.
3. When the user chooses "Align this book" in the reader, the alignment builder creates or refreshes the pair's sidecar by transcribing locally, matching recognized words against the Markdown, and retaining match evidence. It uses only locally available or approved model files. A failed or below-floor build is reported with its cause and leaves the reader in manual mode.
4. During playback, the reader highlights the mapped passage. The user pauses, types a thought, and saves an annotation record to the generated inbox.
5. Each record links to the book and stores the quote, up to two surrounding paragraphs, passage audio interval, capture position, chapter, alignment status, and shared session identifier. The book remains unchanged.
6. The user reviews the session captures and explicitly queues them as a batch. Existing pipeline skills process the individual records and preserve provenance into resulting notes.
7. If the reader runtime is available but automatic alignment is unavailable, the user can manually select/identify the passage and save a timestamped record. The UI must identify this as manual mode.

## Integrity and Failure Handling

- Never install a dependency before presenting the exact missing list and receiving approval.
- Never download model weights before presenting their provider, expected size, and license and receiving approval.
- Never silently fall back from automatic alignment to manual mode; show which mode is active.
- If transcript timestamps or text-match confidence are insufficient, require passage confirmation or manual anchoring before saving an automatic anchor.
- Treat `whisper.cpp` word-level timestamps as experimental; never claim an exact forced alignment solely from ASR output.
- If the text/audio fingerprint changes, the old sidecar no longer matches the pair, so the reader is in manual mode until the user aligns again.
- If a dependency is missing, incompatible, or fails to install, report the tool, check, and remediation; retain manual capture where possible.
- If the reader runtime itself is unavailable or declined, say that reading capture is unavailable; do not imply the reader can launch.
- Keep the reader local-only during use; do not send book text, audio, or annotations to a cloud service.
- Do not modify the source book or audio as a side effect of capture, alignment, or queueing.

## Revision 2026-12-11

The implementation review found that this spec named an alignment builder but never said who runs it or when, so no plan task owned an entry point and the reader could never leave manual mode. The owner then made the decisions below. Each rule in this section overrides any earlier text that conflicts with it; the conflicting lines above have also been corrected in place.

### Owner decisions

1. **Trigger.** Alignment starts from an "Align this book" action in the reader. The local server runs the builder in the background, reports progress, and switches the reader to automatic mode when the build succeeds.
2. **Provisioning.** `whisper-cli` is bring-your-own on Linux and macOS. Setup reports whether a compatible one is on `PATH` and shows install commands; it never builds or installs `whisper-cli`. The `base.en` model remains a separate, explicit approval.
3. **Mode rule.** The reader is in automatic mode exactly when a sidecar exists for the loaded pair that matches its current book and audio fingerprints, validates, and meets the coverage floor (decision 4). Dependencies and the model matter only for building a sidecar.
4. **Coverage.** A build that anchors less than a minimum share of the book's words is reported as a failure and writes no sidecar. Above the floor, the reader shows the coverage (for example "82% aligned"). The floor's value is provisional until a real-model run measures it.
5. **Discovery.** A sidecar's filename is derived from the book and audio fingerprints, under `ops/reading-reader/runtime/alignments/`. When a pair is loaded, the server finds its sidecar; the user no longer types a sidecar path.
6. **Scope.** Linux and macOS only, English only (`base.en`). Setup stops shipping `launch.cmd` and the Windows venv commands until Windows is supported.
7. **Focus panel.** Keep it and specify it (Proposed Components, item 6).
8. **No reader-free capture.** Capture happens only in the reader, in automatic or manual mode. The earlier requirement for a generated Markdown capture workflow without the reader is dropped.
9. **Queue interpreter.** Review-and-queue keeps running the vault's `queue-edit.sh` with `python3` from `PATH`, so PyYAML is required there. Setup checks that `python3` on `PATH` can import PyYAML and, if it cannot, says review-and-queue is unavailable until it is installed. Setup does not install it there.
10. **Intel Mac GPU backend.** On Intel Macs, the `whisper-cli` used for alignment should be a whisper.cpp build with the Vulkan backend and Metal disabled (`-DGGML_VULKAN=ON -DGGML_METAL=OFF`). Owner ruling 2026-12-11: "fix gpu, switch to vulkan backend". This keeps decision 2: setup never builds or installs `whisper-cli` and only shows the commands, and the reader still passes no `-ng`, because the build chooses the backend.

### Author's elaboration (not owner-reviewed)

These fill gaps the decisions leave. They are defaults for the plan to adopt or replace; none is owner-approved.
- At most one build runs per pair; a second Align request while one runs reports the running build instead of starting another.
- The sidecar is written atomically (temp file, then rename), and the previous sidecar stays in use until the new one is complete.
- The builder gets a timeout. If the server exits mid-build, no partial sidecar remains and the next launch reports no build in progress.
- The model is downloaded from `https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin`, the URL whisper.cpp's `models/download-ggml-model.sh` builds at commit `1cffd26`, into `ops/reading-reader/models/ggml-base.en.bin`. A present file is necessary but not sufficient: verifying size and checksum against values measured from that URL is required before the model counts as approved and present.
- "Compatible `whisper-cli`" means an executable at or above the minimum version, currently 1.9.5, judged by version alone. The floor was lowered from 1.9.6 (the source the spike built) on 2026-12-11, after a real-inference run with a 1.9.5-dev build transcribed correctly on CPU. The reader probes the version before each build and fails the build, naming both versions, when the executable is below the floor. A capability probe on a short bundled WAV is planned but not implemented; see Known limitations. Whether packaged builds meet that floor is unverified.

### Files this revision makes obsolete

These still describe the old design and must change in the plan that implements it: `generators/features/audio-reading.md` (automatic mode tied to dependencies, "build the alignment dependency"), `skills/setup/SKILL.md` (building the alignment executable, `launch.cmd`, the Windows venv commands; add the `PATH` `python3` PyYAML check), `generators/reading_reader/dependencies.py` (`install_method` building whisper.cpp, the installer path), `generators/reading_reader/manifest.yaml` (`installation_requires_explicit_approval` for `whisper-cli`), and the reader's manual sidecar-path field in `static/index.html`.

### Known limitations

Not exhaustive; these were found by the 2026-12-11 reviews.
- In CI the queue lock once admitted two concurrent writers (both reported "task added", and one rename lost its shared temp file): run 48828900332 on `crichalchemist/arscontexta`. It does not reproduce locally or in a Linux container, and the lock predates this feature.
- An annotation quote containing C1 control or DEL characters is written raw, and the session's YAML parsing later fails on it.
- The reader mints a new annotation ID per Save click, so a retry after a lost response can duplicate a record.
- The MP3 is hashed in full on every alignment status request and every alignment request.
- The 3600 s build timeout is provisional and likely too short for a full audiobook on a CPU-only machine; this is unmeasured. The server accepts `--build-timeout-seconds`, but `launch.sh` does not pass it.
- Quitting the server mid-build leaves `whisper-cli` running, along with its temporary directory.
- On an Intel Mac, a Metal-enabled `whisper-cli` build (1.9.5-dev, measured 2026-12-11) crashes in ggml-metal with `GGML_ASSERT(buf_src)`, so Align fails loudly with whisper's error. The same binary transcribes correctly with `-ng` (CPU). The reader does not pass `-ng`, because the user's own build chooses its backend (decision 2); this is now answered by decision 10. Measured 2026-12-11 on that Intel Mac (macOS 13.7.8, AMD Radeon Pro 580): no Homebrew binary ever ran, because Homebrew's whisper.cpp on macOS 13 builds from source and that install failed. The spike's stated rationale for turning Metal off, not measured here, is that ggml loads Metal before Vulkan when both are built. A build of `ggml-org/whisper.cpp` at commit `1cffd26` (1.9.6-dev) with `-DGGML_VULKAN=ON -DGGML_METAL=OFF` ran on the Radeon Pro 580 through MoltenVK 1.4.2, transcribed a test clip exactly in about 0.95 s, and through the reader's Align endpoint gave status current, coverage 1.0 and 7 anchors. Without `-DCMAKE_INSTALL_RPATH=@loader_path/../lib` the installed binary has no rpath and picked up an incompatible Homebrew `ggml` (`Symbol not found: _ggml_backend_load_all`); with the flag it loads its own libraries.
- The confidence threshold (`0.65`) and the anchor policy were chosen in code without the controlled fixture this spec requires, and no OS/backend matrix has been measured. All three are provisional until a real model run measures them.
- Compatibility is checked by version only. The design above calls for a capability probe on a short bundled WAV; none exists, so a `whisper-cli` at or above 1.9.5 that lacks a needed flag or output format is not detected before a build.

## Validation Criteria

- A controlled fixture with known text/audio anchors demonstrates that playback highlights the corresponding chapter and passage; uncertain mappings are surfaced for review.
- A capture round trip preserves the thought, book link, quoted passage, surrounding context window, passage audio interval, capture position, alignment status, and session grouping.
- Capturing and queueing annotations leaves the source Markdown and MP3 unchanged.
- Session review queues each annotation once and keeps them grouped without merging their records.
- Changing either source fingerprint invalidates its alignment map.
- Declining installation causes no install side effects and leaves clearly labeled manual capture available.
- Declining model download causes no model-download side effects and leaves clearly labeled manual capture available.
- Approved Python packages install only into the isolated feature environment and pass post-install version checks. Setup never offers to build or install `whisper-cli`.
- Setup checks and reader launch behavior are verified on Linux and macOS (the supported systems) before claiming support for either.
- Wiring without a model: a fake `whisper-cli` on `PATH` answers `--version` with 1.9.5 or later and, given `--output-file <prefix>`, writes `<prefix>.json` whose words match the fixture book; a placeholder model file is present. Choosing Align writes a sidecar named from the pair's fingerprints with at least one anchor, and the reader switches to automatic mode and shows its coverage without a reload. A fake that exits non-zero, or whose words do not match the book, reports its exact cause, writes no sidecar, and leaves the reader in manual mode. The controlled real-model fixture above remains gated on model approval.
- Mode rule, both directions: with `whisper-cli` and the model present but no sidecar, the reader is in manual mode; with a matching sidecar and no `whisper-cli` on `PATH`, it is in automatic mode.
- A build below the coverage floor writes no sidecar and is reported as a failure.
- Loading a pair finds its sidecar without the user typing a path; changing either source file makes that sidecar no longer apply.
- Choosing Align twice for one pair starts one build.
- When `python3` on `PATH` cannot import PyYAML, setup reports review-and-queue as unavailable and names the fix; reading and capture still work.
- The Focus panel shows the word at the current playback time only in automatic mode, shows no word between anchors or on uncertain spans, and never advances on a words-per-minute clock.

## Open Implementation Research

- Outside v1 (the user's own `whisper-cli` decides its backend): verify `whisper.cpp` Vulkan inference through the existing Intel Mac MoltenVK stack, including the no-portability ICD behavior, and compare it with CPU inference on a controlled fixture. Do not copy QMD/node-llama-cpp package patches or mutate global launchd configuration.
- Define the deterministic transcript-to-Markdown matching and review thresholds using an approved, controlled fixture; do not download model weights until provider, size, and license are presented and separately approved.
- Measure alignment on Linux and macOS with a user-provided `whisper-cli`, and record the versions and packages that pass the capability probe. Do not claim MoltenVK support on Intel Macs until inference is measured on the target hardware.
- Define stable Markdown passage anchors and a confidence policy using a representative book/audio fixture.
- Session batch metadata extends the existing queue contract through `queue_add_task --add-task-if-absent` (decided in implementation; no parallel scheduler).

### Intel Mac build spike

On 2026-12-10, the official `ggml-org/whisper.cpp` source at commit `1cffd26ecde93c58913779ba22f66c90afc60ebd` (`1.9.6-dev`) configured and built `whisper-cli` on x86_64 macOS 13.7.8. The build used `GGML_VULKAN=ON`, `GGML_METAL=OFF`, and the existing MacPorts Vulkan root. The resulting x86_64 executable links both `libggml-vulkan` and `libggml-cpu`; the CLI lists MP3 support. `vulkaninfo --summary` using the existing no-portability ICD enumerated MoltenVK 1.4.2 and the AMD Radeon Pro 580. Disabling Metal keeps the whisper GPU index unambiguous because ggml loads Metal before Vulkan when both are built.

This verifies source configuration, compilation, and Vulkan device enumeration—not Whisper inference or GPU offload. A separate approval request to download `ggerganov/whisper.cpp`'s English `base.en` model (142 MiB; Hugging Face model card labels it MIT) received no response, so no weights were downloaded and no audio was processed. Do not claim a working inference path until that test is approved and passes.
