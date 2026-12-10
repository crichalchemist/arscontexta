# Synchronized Reading and Annotation

**Status:** Validated design; `whisper.cpp` is selected. Its Vulkan/MoltenVK build compiles on the Intel Mac; actual model inference remains unverified pending separate model-download approval.

## Problem

Knowledge workers may have a full book in Markdown and a matching-edition audiobook as a local MP3. They need to capture thoughts while listening and preserve enough provenance to return later to the exact passage and audio position. These captures should enter the generated vault's existing processing pipeline, where they can become notes and links without editing or cluttering the book itself.

The primary feature is a synchronized reading and annotation workflow. Automated bridge discovery is a possible downstream use, not the feature's core.

## Goals

- Add an opt-in, reusable capability to Ars Contexta's generated systems.
- Provide a dedicated, cross-platform local reader that plays an MP3, displays the Markdown, and follows the passage currently playing.
- Support pause-and-type capture. Save each thought as an individual record linked to the source book and anchored by passage, chapter, and audio time range, with a context window of up to two surrounding paragraphs.
- Keep records from one listening session grouped for review and batch queueing while retaining their individual identities.
- Use local speech recognition with word timestamps, then deterministically map recognized words back to the Markdown book. Surface uncertainty and stale alignment instead of guessing silently.
- Detect required tools and versions in `PATH`, list missing dependencies, and request approval before installing. Install only approved dependencies into an isolated per-vault/per-feature environment.
- Treat model weights as dependencies too: show their provider, expected size, and license, request separate approval before download, and keep approved files in a local feature cache.
- Preserve a useful manual timestamp-and-passage capture mode when dependency setup is declined or fails.

## Non-goals

- Modifying the full-book Markdown or audiobook during annotation.
- PDF offset alignment in the first version; scope is Markdown text paired with MP3 audio.
- Depending on Spotify playback position for synchronization.
- Adding a new graph database, vector database, cloud service, or independent processing queue.
- Generating bridge notes or links automatically without review.
- Relying on an LLM to produce speech timestamps or passage provenance.

## Existing System Fit

This repository generates vaults; its files are not the user's knowledge system. The feature should therefore be an optional generator block and produce a self-contained local tool in the generated vault, using its configured vocabulary and paths.

Generated systems already route unprocessed material through the inbox and use `/seed`, `/reduce`, and the task queue to process sources. Each annotation can be a small inbox record with provenance and a wiki-link to the book. When this optional feature is enabled, its source type must be added to the generated processing-pipeline provenance contract. Existing graph traversal/backlinks make those records discoverable from the book without writing reverse links into the source. Session identifiers can group separate annotation records for review and batch queueing.

## Approaches Considered

1. **Manual timestamp and passage anchoring.** Simple and robust, but does not keep the text synchronized with playback. Retain as the fallback.
2. **Live speech recognition.** Can follow audio without relying on book text, but adds transcription error and a second matching step. Not the preferred path for matching editions.
3. **Local ASR plus text matching.** `whisper.cpp` produces timestamped recognized words locally; a deterministic matcher maps those words to the Markdown and records match evidence. This is the selected approach because it has an Intel-compatible CPU path and a Vulkan backend worth testing on the target Radeon Pro 580. Whisper's word timestamps are experimental, so uncertain or uncovered spans must remain reviewable and never be silently anchored.

## Proposed Components

1. **Generated local reader:** A dedicated interface for selecting a book/audio pair, playing audio, displaying chaptered Markdown, following the aligned passage, and pausing to enter a thought.
2. **Alignment builder:** A local, rebuildable process that runs `whisper.cpp`, maps timestamped transcript words to normalized Markdown with deterministic sequence matching, and creates a sidecar mapping audio times to stable text anchors. The sidecar records fingerprints and match evidence so changes invalidate it and weak matches can be reviewed. An optional Vulkan build may accelerate Intel Macs through MoltenVK; CPU inference remains available and is the fallback.
3. **Annotation capture:** Writes one Markdown record per thought, containing the annotation body, source-book link, reading-session identifier, chapter, quoted passage, up to two surrounding paragraphs, aligned passage start/end times, capture position, and alignment status. Use generated vocabulary and paths; do not hardcode a directory layout.
4. **Session review and queueing:** Shows captures together at session end. On confirmation, queues the individual records together through the existing queue rather than merging them into a synthetic transcript.
5. **Dependency setup:** Checks declared executable/version requirements in `PATH` and the feature environment, presents missing items and their purpose, requests approval, installs only approved items into the isolated environment, and repeats validation. Failures are explicit.

## Data Flow

1. The user selects a Markdown book and matching local MP3.
2. Setup checks whether dependencies for the reader and local `whisper.cpp` runner are available. Missing dependencies are listed for approval before any installation occurs. Model files are listed separately with provider, expected size, and license, and require approval before download.
3. The alignment builder creates or refreshes a sidecar by transcribing locally, matching recognized words against the Markdown, and retaining match evidence. It uses only locally available or approved model files. On Intel macOS, Vulkan/MoltenVK is an optional acceleration path; failure to initialize it is reported and the explicitly selected CPU path remains available.
4. During playback, the reader highlights the mapped passage. The user pauses, types a thought, and saves an annotation record to the generated inbox.
5. Each record links to the book and stores the quote, up to two surrounding paragraphs, passage audio interval, capture position, chapter, alignment status, and shared session identifier. The book remains unchanged.
6. The user reviews the session captures and explicitly queues them as a batch. Existing pipeline skills process the individual records and preserve provenance into resulting notes.
7. If the reader runtime is available but automatic alignment is unavailable, the user can manually select/identify the passage and save a timestamped record. The UI must identify this as manual mode. If reader dependencies are declined, the generated Markdown capture workflow remains available without the reader app.

## Integrity and Failure Handling

- Never install a dependency before presenting the exact missing list and receiving approval.
- Never download model weights before presenting their provider, expected size, and license and receiving approval.
- Never silently fall back from automatic alignment to manual mode; show which mode is active.
- If transcript timestamps or text-match confidence are insufficient, require passage confirmation or manual anchoring before saving an automatic anchor.
- Treat `whisper.cpp` word-level timestamps as experimental; never claim an exact forced alignment solely from ASR output.
- If the text/audio fingerprint changes, mark alignment stale and require rebuild or review before using it.
- If a dependency is missing, incompatible, or fails to install, report the tool, check, and remediation; retain manual capture where possible.
- If the reader runtime itself is unavailable or declined, route capture through the generated Markdown workflow rather than implying the reader app can launch.
- Keep the reader local-only during use; do not send book text, audio, or annotations to a cloud service.
- Do not modify the source book or audio as a side effect of capture, alignment, or queueing.

## Validation Criteria

- A controlled fixture with known text/audio anchors demonstrates that playback highlights the corresponding chapter and passage; uncertain mappings are surfaced for review.
- A capture round trip preserves the thought, book link, quoted passage, surrounding context window, passage audio interval, capture position, alignment status, and session grouping.
- Capturing and queueing annotations leaves the source Markdown and MP3 unchanged.
- Session review queues each annotation once and keeps them grouped without merging their records.
- Changing either source fingerprint invalidates its alignment map.
- Declining installation causes no install side effects and leaves clearly labeled manual capture available.
- Declining model download causes no model-download side effects and leaves clearly labeled manual capture available.
- Approved dependencies install only into the isolated feature environment and pass post-install version checks.
- Setup checks and reader launch behavior are verified on the supported operating systems before claiming cross-platform support.

## Open Implementation Research

- Verify `whisper.cpp` Vulkan inference through the existing Intel Mac MoltenVK stack, including the no-portability ICD behavior, and compare it with CPU inference on a controlled fixture. Do not copy QMD/node-llama-cpp package patches or mutate global launchd configuration.
- Define the deterministic transcript-to-Markdown matching and review thresholds using an approved, controlled fixture; do not download model weights until provider, size, and license are presented and separately approved.
- Define the supported OS/backend matrix and dependency/version manifest. Do not claim MoltenVK support on Intel Macs until inference is measured on the target hardware.
- Define stable Markdown passage anchors and a confidence policy using a representative book/audio fixture.

### Intel Mac build spike

On 2026-12-10, the official `ggml-org/whisper.cpp` source at commit `1cffd26ecde93c58913779ba22f66c90afc60ebd` (`1.9.6-dev`) configured and built `whisper-cli` on x86_64 macOS 13.7.8. The build used `GGML_VULKAN=ON`, `GGML_METAL=OFF`, and the existing MacPorts Vulkan root. The resulting x86_64 executable links both `libggml-vulkan` and `libggml-cpu`; the CLI lists MP3 support. `vulkaninfo --summary` using the existing no-portability ICD enumerated MoltenVK 1.4.2 and the AMD Radeon Pro 580. Disabling Metal keeps the whisper GPU index unambiguous because ggml loads Metal before Vulkan when both are built.

This verifies source configuration, compilation, and Vulkan device enumeration—not Whisper inference or GPU offload. A separate approval request to download `ggerganov/whisper.cpp`'s English `base.en` model (142 MiB; Hugging Face model card labels it MIT) received no response, so no weights were downloaded and no audio was processed. Do not claim a working inference path until that test is approved and passes.
- Determine how session batch metadata should extend the existing queue contract without creating a parallel scheduler.
