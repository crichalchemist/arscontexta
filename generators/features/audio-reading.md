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

- **Automatic alignment** — only when the approved local `whisper-cli` dependency and approved
  `base.en` model are present and validated.
- **Manual capture** — always available when the feature is enabled, including when a dependency
  is absent, incompatible, declined, or fails verification. State clearly that audio focus is
  unavailable and let the reader select text and enter passage times manually.

Do not silently label manual capture as synchronized alignment. An unavailable or failed optional
dependency is a visible setup result, not a reason to block manual reading and annotation.

## Generated reader layout

When enabled, copy the versioned reader package and `manifest.yaml` together into
`ops/reading-reader/`. Keep package assets below `ops/reading-reader/reader/`, the launcher and
isolated `.venv` at `ops/reading-reader/`, runtime alignment sidecars in
`ops/reading-reader/runtime/alignments/`, and the approved model cache in
`ops/reading-reader/models/`. Write reading annotations directly to `{vocabulary.inbox}`.
Never put runtime state, alignment sidecars, or model cache beside source books, notes, or
annotations. Resolve the inbox and all source paths from `ops/derivation-manifest.md`; do not
assume any domain folder name.

Use the provided platform launcher. It must invoke only the reader's isolated Python environment
and fail with an explicit message if that environment is missing; never fall back to a global
Python installation. The local service binds only to loopback. Keep the browser session local and
do not expose the service to a network interface.

## Optional dependency approval

Before any installation or model download, inspect the actual `PATH` and executable version
through the packaged preflight, then show the user the complete result: the exact missing or
incompatible executable and minimum version, whether manual capture remains available, and the
model's name, provider, source URL, license, and expected size from `manifest.yaml`.

Ask separately for explicit approval to install PyYAML for the optional review-and-queue command,
build the alignment dependency, and download the model. Do not install, build, or download
anything before the corresponding explicit approval. Declining any optional package or model
action leaves manual capture available; without PyYAML, defer the review-and-queue command and
keep annotations available in the inbox. Keep installs in the reader's isolated environment and
the model in its separate operational cache. After an approved installation, re-run the version
check; after an approved download, verify the expected model file is present. On any failure,
report the exact action and error, leave automatic alignment disabled, and offer manual capture.
Never claim success based only on an attempted command.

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
