# Synchronized Reading

Include this block only when the user explicitly opts in and has at least one paired Markdown
reading text and audio file available. If either condition is absent, exclude this block, its
reader assets, and its setup instructions. Record the choice in `ops/derivation.md` and
`ops/config.yaml` as `features.audio-reading: true|false`.

The local reader is an optional capture surface alongside the existing processing pipeline; it
does not replace inbox triage, `/{DOMAIN:process}`, or the later pipeline phases. It reads the
selected book and audio in place and never edits, copies, or downloads either source. Use paths
from the derivation manifest for the user's text, audio, notes, and inbox locations.

## Active mode

Display the active mode explicitly as one of:

- **Automatic alignment** — exactly when the loaded pair's sidecar matches both files' fingerprints,
  validates, and meets the coverage floor. The reader then shows the coverage (for example "82%
  aligned"). `whisper-cli` and the model matter only for building a sidecar.
- **Manual capture** — always available when the feature is enabled, including when a dependency
  is absent, incompatible, declined, or fails verification. State clearly that audio focus is
  unavailable and let the reader select text and enter passage times manually.

Do not silently label manual capture as synchronized alignment. An unavailable or failed optional
dependency is a visible setup result, not a reason to block manual reading and annotation.
Capture happens only in the reader, in automatic or manual mode. A sidecar is built from the
reader's "Align this book" action, which needs a compatible `whisper-cli` and the verified model.
Compatible means an executable at or above the manifest's minimum version; compatibility is judged
by version alone, and the reader checks it again before each build.

## Generated reader layout

When enabled, copy the versioned reader package and `manifest.yaml` together into
`ops/reading-reader/`. Keep package assets below `ops/reading-reader/reader/`, the launcher and
isolated `.venv` at `ops/reading-reader/`, runtime alignment sidecars in
`ops/reading-reader/runtime/alignments/`, and the approved model cache in
`ops/reading-reader/models/`. Write reading annotations directly to `{vocabulary.inbox}`.
Never put runtime state, alignment sidecars, or model cache beside source books, notes, or
annotations. Resolve the inbox and all source paths from `ops/derivation-manifest.md`; do not
assume any domain folder name.

Use the provided launcher, `launch.sh` (Linux and macOS only). It must invoke only the reader's
isolated Python environment and fail with an explicit message if that environment is missing;
never fall back to a global Python installation. It passes the `whisper-cli` found on `PATH`, if
any, and the model path under `ops/reading-reader/models/`. The local service binds only to
loopback. Keep the browser session local and do not expose the service to a network interface.
Automatic alignment supports English audio only (the `base.en` model); a non-English book fails
the coverage floor.

## Optional dependency approval

Before any installation or model download, inspect the actual `PATH` and executable version
through the packaged preflight, then show the user the complete result: the exact missing or
incompatible executable and minimum version, whether manual capture remains available, and the
model's name, provider, source URL, license, and expected size from `manifest.yaml`.

`whisper-cli` is bring-your-own: setup never builds or installs `whisper-cli`. It reports the
resolved path and version, or the exact reason it is unusable, and shows install commands for the
user to run. On Intel Macs, alignment needs a Vulkan build of `whisper-cli` with Metal off, because a
Metal build crashed on an Intel Mac. Ask for explicit approval to install PyYAML into the isolated environment for the
optional review-and-queue command. The model download needs its own explicit approval; setup then
downloads it into `ops/reading-reader/models/` and verifies its size and SHA-256. Review-and-queue
also runs `queue-edit.sh` with `python3` from `PATH`: setup checks that it can import PyYAML and,
if it cannot, reports review-and-queue unavailable until the user installs it there. Do not install
or download anything before the corresponding explicit approval. Declining any optional package or
model action leaves manual capture available; without PyYAML, defer the review-and-queue command
and keep annotations available in the inbox. After an approved installation or download, re-run
the preflight. On any failure, report the exact action and error, say that alignment cannot be
built until it is fixed, and offer manual capture. Never claim success based only on an attempted
command.

## Annotation provenance

Each annotation is an individual source record. Preserve its annotation ID, linked book, chapter,
exact quote, audio path, passage start and end, capture position, alignment mode, and shared
session ID when it enters `/{DOMAIN:process}`. Do not merge sibling thoughts or modify the source
book or audio.

After capture, review and queue annotations through the existing session handoff. Invoke
`reader.session` from the isolated environment with `--vault-root` set to the vault,
`--annotation-directory "{vocabulary.inbox}"`, `--queue-library ops/lib/queue-edit.sh`, and
`--session-id` set to the ID the reader shows under "Reading session". To find an earlier
session, run the same command with `--list-sessions` in place of `--session-id`.
Keep per-annotation task creation and claim-reservation behavior; queue only after the user has
reviewed and explicitly confirmed.
