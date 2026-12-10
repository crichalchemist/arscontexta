"""Review individual reading annotations and hand confirmed sessions to the queue."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import subprocess
import sys
import tempfile
from typing import Optional, Sequence, TextIO, Tuple

import yaml

from generators.reading_reader.contracts import AnnotationRecord


_DEFAULT_ANNOTATION_DIRECTORY = ".reading-reader/annotations"
_QUEUE_SEARCH_ORDER = (
    "ops/queue.yaml",
    "ops/queue/queue.yaml",
    "ops/queue/queue.json",
)
_JSON_ADD_FILTER = """
if (.tasks | type) != "array" then
  error("queue must contain a .tasks array")
else
  (.tasks | map(select(.id == $task.id))) as $existing
  | if ($existing | length) == 0 then
      .tasks += [$task]
    elif ($existing | length) == 1
      and all($immutable_keys[]; . as $key | $existing[0][$key] == $task[$key]) then
      .
    else
      error("queue task ID collision: " + $task.id)
    end
end
""".strip()
_IMMUTABLE_TASK_FIELDS = (
    "id",
    "type",
    "source",
    "file",
    "annotation_path",
    "book_ref",
    "chapter",
    "quote",
    "audio_path",
    "passage_start",
    "passage_end",
    "capture_position",
    "alignment",
    "session_id",
)


@dataclass(frozen=True)
class ReadingAnnotation:
    annotation_id: str
    path: str
    session_id: str
    body: str
    book_ref: str
    chapter: str
    quote: str
    audio_path: str
    passage_start: float
    passage_end: float
    capture_position: float
    alignment: str


def _relative_directory(value: str) -> Path:
    path = PurePosixPath(value)
    if (
        not value
        or path.is_absolute()
        or "\\" in value
        or PureWindowsPath(value).drive
        or any(part in {"", ".", ".."} for part in value.split("/"))
    ):
        raise ValueError("annotation_directory must be a safe relative vault path")
    return Path(*path.parts)


def _annotation_root(vault_root: Path, annotation_directory: str) -> Path:
    root = Path(vault_root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("vault_root must be a directory")
    directory = root / _relative_directory(annotation_directory)
    if directory.is_symlink():
        raise PermissionError("annotation directory must not be a symlink")
    resolved = directory.resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError as error:
        raise PermissionError(
            "annotation directory must remain inside the vault"
        ) from error
    if resolved.exists() and not resolved.is_dir():
        raise ValueError("annotation directory must be a directory")
    return resolved


def _annotation_path(
    vault_root: Path, path: str, annotation_directory: str
) -> Tuple[Path, Path]:
    root = Path(vault_root).resolve(strict=True)
    annotations = _annotation_root(root, annotation_directory)
    relative = _relative_directory(path)
    candidate = root / relative
    if candidate.is_symlink():
        raise PermissionError("annotation file must not be a symlink")
    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError:
        raise
    try:
        resolved.relative_to(annotations)
    except ValueError as error:
        raise PermissionError(
            "path must identify an annotation in the annotation directory"
        ) from error
    if not resolved.is_file() or resolved.suffix.lower() != ".md":
        raise ValueError("annotation path must be a Markdown file")
    return annotations, resolved


def _split_frontmatter(content: str, path: Path) -> Tuple[str, str]:
    lines = content.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise ValueError(f"{path}: missing YAML frontmatter")
    offset = len(lines[0])
    for line in lines[1:]:
        if line.strip() in {"---", "..."}:
            frontmatter_end = offset + len(line)
            remainder = content[frontmatter_end:]
            if remainder.startswith("\r\n"):
                remainder = remainder[2:]
            elif remainder.startswith("\n"):
                remainder = remainder[1:]
            return content[:frontmatter_end], remainder
        offset += len(line)
    raise ValueError(f"{path}: unterminated YAML frontmatter")


def _read_annotation(path: Path, vault_root: Path) -> ReadingAnnotation:
    content = path.read_text(encoding="utf-8")
    frontmatter, body = _split_frontmatter(content, path)
    metadata_text = frontmatter.splitlines()[1:-1]
    try:
        metadata = yaml.safe_load("\n".join(metadata_text))
    except yaml.YAMLError as error:
        raise ValueError(f"{path}: invalid YAML frontmatter: {error}") from error
    if not isinstance(metadata, dict):
        raise ValueError(f"{path}: frontmatter must be a mapping")

    required = (
        "annotation_id",
        "book_ref",
        "audio_path",
        "session_id",
        "chapter",
        "quote",
        "passage_start",
        "passage_end",
        "capture_position",
        "alignment",
    )
    missing = [key for key in required if key not in metadata]
    if missing:
        raise ValueError(f"{path}: missing provenance fields: {', '.join(missing)}")
    if metadata["annotation_id"] != path.stem:
        raise ValueError(f"{path}: annotation_id does not match the Markdown filename")
    if not body.strip():
        raise ValueError(f"{path}: annotation thought must not be empty")

    try:
        record = AnnotationRecord(
            annotation_id=metadata["annotation_id"],
            book_ref=metadata["book_ref"],
            audio_path=metadata["audio_path"],
            session_id=metadata["session_id"],
            body=body.rstrip("\r\n"),
            chapter=metadata["chapter"],
            quote=metadata["quote"],
            passage_start=metadata["passage_start"],
            passage_end=metadata["passage_end"],
            capture_position=metadata["capture_position"],
            alignment=metadata["alignment"],
            context_before=metadata.get("context_before", ()),
            context_after=metadata.get("context_after", ()),
        )
    except (TypeError, ValueError) as error:
        raise ValueError(f"{path}: invalid annotation provenance: {error}") from error

    try:
        relative_path = path.resolve(strict=True).relative_to(vault_root).as_posix()
    except ValueError as error:
        raise PermissionError(
            f"{path}: annotation must remain inside the selected vault"
        ) from error
    return ReadingAnnotation(
        annotation_id=record.annotation_id,
        path=relative_path,
        session_id=record.session_id,
        body=record.body,
        book_ref=record.book_ref,
        chapter=record.chapter,
        quote=record.quote,
        audio_path=record.audio_path,
        passage_start=record.passage_start,
        passage_end=record.passage_end,
        capture_position=record.capture_position,
        alignment=record.alignment,
    )


def load_session(
    vault_root: Path,
    session_id: str,
    *,
    annotation_directory: str = _DEFAULT_ANNOTATION_DIRECTORY,
) -> Tuple[ReadingAnnotation, ...]:
    """Load each Markdown annotation sharing session_id without combining records."""
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError("session_id must be non-empty text")
    root = Path(vault_root).resolve(strict=True)
    annotations = _annotation_root(root, annotation_directory)
    if not annotations.exists():
        return ()

    matching = []
    for path in sorted(annotations.glob("*.md")):
        if path.is_symlink():
            raise PermissionError(f"{path}: annotation file must not be a symlink")
        annotation = _read_annotation(path, root)
        if annotation.session_id == session_id:
            matching.append(annotation)
    return tuple(matching)


def _write_annotation(path: Path, content: str) -> None:
    temporary_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.stem}.",
            suffix=".review",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(content)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def correct_annotation(
    vault_root: Path,
    annotation_path: str,
    *,
    body: str,
    annotation_directory: str = _DEFAULT_ANNOTATION_DIRECTORY,
) -> ReadingAnnotation:
    """Correct one thought while preserving its existing provenance frontmatter."""
    if not isinstance(body, str) or not body.strip():
        raise ValueError("body must be non-empty text")
    _, path = _annotation_path(vault_root, annotation_path, annotation_directory)
    original = path.read_text(encoding="utf-8")
    frontmatter, _ = _split_frontmatter(original, path)
    _write_annotation(path, f"{frontmatter}\n{body.rstrip()}\n")
    root = Path(vault_root).resolve(strict=True)
    return _read_annotation(path, root)


def remove_annotation(
    vault_root: Path,
    annotation_path: str,
    *,
    annotation_directory: str = _DEFAULT_ANNOTATION_DIRECTORY,
) -> None:
    """Remove only the selected annotation Markdown file."""
    _, path = _annotation_path(vault_root, annotation_path, annotation_directory)
    path.unlink()


def _queue_file(vault_root: Path) -> Path:
    for relative in _QUEUE_SEARCH_ORDER:
        candidate = vault_root / relative
        if candidate.is_file():
            return candidate
    searched = ", ".join(_QUEUE_SEARCH_ORDER)
    raise FileNotFoundError(f"no queue file found; searched {searched}")


def _queue_task(annotation: ReadingAnnotation, created: str) -> dict[str, str]:
    task_id = f"reading-annotation-{annotation.annotation_id}"
    return {
        "id": task_id,
        "type": "extract",
        "status": "pending",
        "source": annotation.path,
        "file": annotation.path,
        "created": created,
        "annotation_path": annotation.path,
        "book_ref": annotation.book_ref,
        "chapter": annotation.chapter,
        "quote": annotation.quote,
        "audio_path": annotation.audio_path,
        "passage_start": str(annotation.passage_start),
        "passage_end": str(annotation.passage_end),
        "capture_position": str(annotation.capture_position),
        "alignment": annotation.alignment,
        "session_id": annotation.session_id,
    }


def _queue_yaml_task(
    queue_library: Path, queue_file: Path, task: dict[str, str]
) -> None:
    command = [
        "bash",
        "-c",
        'library=$1; queue=$2; shift 2; . "$library"; '
        'queue_yaml "$queue" --add-task-if-absent "$@"',
        "reading-session",
        str(queue_library),
        str(queue_file),
        *(f"{key}={value}" for key, value in task.items()),
    ]
    _run_queue_command(command)


def _queue_json_task(
    queue_library: Path, queue_file: Path, task: dict[str, str]
) -> None:
    immutable_keys = [key for key in _IMMUTABLE_TASK_FIELDS]
    command = [
        "bash",
        "-c",
        'library=$1; queue=$2; filter=$3; task=$4; fields=$5; '
        '. "$library"; '
        'queue_edit "$filter" "$queue" --argjson task "$task" '
        '--argjson immutable_keys "$fields"',
        "reading-session",
        str(queue_library),
        str(queue_file),
        _JSON_ADD_FILTER,
        json.dumps(task, ensure_ascii=False, separators=(",", ":")),
        json.dumps(immutable_keys),
    ]
    _run_queue_command(command)


def _run_queue_command(command: list[str]) -> None:
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(
            detail or f"queue edit failed with status {result.returncode}"
        )


def queue_session(
    vault_root: Path,
    session_id: str,
    *,
    confirmed: bool,
    queue_library: Path,
    reviewed_annotation_ids: Tuple[str, ...],
    annotation_directory: str = _DEFAULT_ANNOTATION_DIRECTORY,
    created: Optional[str] = None,
) -> Tuple[str, ...]:
    """Queue only reviewed session annotations after explicit user confirmation."""
    if confirmed is not True:
        raise PermissionError("queueing requires explicit user confirmation")
    if not isinstance(reviewed_annotation_ids, tuple) or not reviewed_annotation_ids:
        raise ValueError("reviewed_annotation_ids must be a non-empty tuple")
    if any(not isinstance(item, str) or not item for item in reviewed_annotation_ids):
        raise ValueError("reviewed annotation IDs must be non-empty text")
    if len(reviewed_annotation_ids) != len(set(reviewed_annotation_ids)):
        raise ValueError("reviewed annotation IDs must be unique")
    root = Path(vault_root).resolve(strict=True)
    library = Path(queue_library).resolve(strict=True)
    if not library.is_file():
        raise ValueError("queue_library must identify a file")
    if created is None:
        timestamp = (
            datetime.now(timezone.utc)
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z")
        )
    else:
        timestamp = created
    if not isinstance(timestamp, str) or not timestamp.strip():
        raise ValueError("created must be non-empty text")
    annotations = load_session(
        root, session_id, annotation_directory=annotation_directory
    )
    by_id = {annotation.annotation_id: annotation for annotation in annotations}
    missing = [
        annotation_id
        for annotation_id in reviewed_annotation_ids
        if annotation_id not in by_id
    ]
    if missing:
        raise ValueError(
            "reviewed annotations changed before queueing: " + ", ".join(missing)
        )
    annotations = tuple(
        by_id[annotation_id] for annotation_id in reviewed_annotation_ids
    )
    if not annotations:
        raise ValueError(f"no annotations found for reading session {session_id!r}")

    queue_file = _queue_file(root)
    for annotation in annotations:
        task = _queue_task(annotation, timestamp)
        if queue_file.suffix.lower() in {".yaml", ".yml"}:
            _queue_yaml_task(library, queue_file, task)
        elif queue_file.suffix.lower() == ".json":
            _queue_json_task(library, queue_file, task)
        else:
            raise ValueError(f"unsupported queue file format: {queue_file}")
    return tuple(
        f"reading-annotation-{annotation.annotation_id}" for annotation in annotations
    )


def run_review_cli(
    vault_root: Path,
    session_id: str,
    *,
    queue_library: Path,
    annotation_directory: str = _DEFAULT_ANNOTATION_DIRECTORY,
    input_stream: Optional[TextIO] = None,
    output_stream: Optional[TextIO] = None,
) -> Tuple[str, ...]:
    """Review each thought, then require a separate explicit confirmation to queue."""
    reader = sys.stdin if input_stream is None else input_stream
    writer = sys.stdout if output_stream is None else output_stream
    annotations = load_session(
        vault_root, session_id, annotation_directory=annotation_directory
    )
    if not annotations:
        writer.write(f"No annotations found for reading session {session_id!r}.\n")
        return ()

    def ask(prompt: str) -> Optional[str]:
        writer.write(prompt)
        writer.flush()
        answer = reader.readline()
        return None if answer == "" else answer.rstrip("\r\n")

    reviewed_ids = []
    for index, annotation in enumerate(annotations, start=1):
        writer.write(f"\nAnnotation {index}/{len(annotations)}: {annotation.path}\n")
        writer.write(f"Book: {annotation.book_ref}\n")
        writer.write(f"Chapter: {annotation.chapter}\n")
        writer.write(f"Quote: {annotation.quote}\n")
        writer.write(f"Audio: {annotation.audio_path}\n")
        writer.write(
            "Passage: "
            f"{annotation.passage_start}-{annotation.passage_end}; "
            f"capture {annotation.capture_position}\n"
        )
        writer.write(f"Alignment: {annotation.alignment}\n")
        writer.write(f"Session: {annotation.session_id}\n")
        writer.write(f"Thought:\n{annotation.body}\n")

        while True:
            choice = ask("Action [keep/edit/remove]: ")
            if choice is None:
                writer.write("\nInput ended; session not queued.\n")
                return ()
            action = choice.strip().lower()
            if action in {"keep", "k"}:
                reviewed_ids.append(annotation.annotation_id)
                break
            if action in {"remove", "r"}:
                remove_annotation(
                    vault_root,
                    annotation.path,
                    annotation_directory=annotation_directory,
                )
                writer.write(f"Removed {annotation.annotation_id}.\n")
                break
            if action in {"edit", "e"}:
                replacement = ask(
                    "Replacement thought (one line; empty keeps current): "
                )
                if replacement is None:
                    writer.write("\nInput ended; session not queued.\n")
                    return ()
                if replacement.strip():
                    correct_annotation(
                        vault_root,
                        annotation.path,
                        body=replacement,
                        annotation_directory=annotation_directory,
                    )
                    writer.write(f"Updated {annotation.annotation_id}.\n")
                else:
                    writer.write(f"Kept {annotation.annotation_id} unchanged.\n")
                reviewed_ids.append(annotation.annotation_id)
                break
            writer.write("Choose keep, edit, or remove.\n")

    if not reviewed_ids:
        writer.write("\nNo annotations remain to queue.\n")
        return ()

    while True:
        answer = ask(
            f"\nQueue this session? {len(reviewed_ids)} reviewed annotation(s) will "
            "be queued. Type yes or no: "
        )
        if answer is None:
            writer.write("\nInput ended; session not queued.\n")
            return ()
        confirmation = answer.strip().lower()
        if confirmation == "yes":
            queued = queue_session(
                vault_root,
                session_id,
                confirmed=True,
                queue_library=queue_library,
                annotation_directory=annotation_directory,
                reviewed_annotation_ids=tuple(reviewed_ids),
            )
            writer.write(f"Queued {len(queued)} annotation task(s).\n")
            return queued
        if confirmation == "no":
            writer.write("Not queued.\n")
            return ()
        writer.write("Please answer yes or no.\n")


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    input_stream: Optional[TextIO] = None,
    output_stream: Optional[TextIO] = None,
) -> int:
    """Run the interactive review command with ``python -m``."""
    parser = argparse.ArgumentParser(
        description="Review and queue reading annotations."
    )
    parser.add_argument("--vault-root", required=True, type=Path)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--queue-library", type=Path)
    parser.add_argument(
        "--annotation-directory", default=_DEFAULT_ANNOTATION_DIRECTORY
    )
    arguments = parser.parse_args(argv)
    queue_library = arguments.queue_library or (
        arguments.vault_root / "ops" / "lib" / "queue-edit.sh"
    )
    writer = sys.stdout if output_stream is None else output_stream
    try:
        run_review_cli(
            arguments.vault_root,
            arguments.session_id,
            queue_library=queue_library,
            annotation_directory=arguments.annotation_directory,
            input_stream=input_stream,
            output_stream=writer,
        )
    except (OSError, RuntimeError, ValueError) as error:
        writer.write(f"error: {error}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
