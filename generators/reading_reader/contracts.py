"""Validated records shared by the reader, alignment builder, and capture flow."""

from __future__ import annotations

from dataclasses import dataclass
import math
import re
from pathlib import PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, List, Tuple, Union

if TYPE_CHECKING:
    # typing.TypeGuard is Python 3.10+; the manifest's minimum is 3.9, which is
    # what stock macOS ships as python3. Annotations here are never evaluated.
    from typing import TypeGuard


_FINGERPRINT_RE = re.compile(r"[0-9a-f]{64}")
_ANNOTATION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_ALIGNMENT_STATES = frozenset({"automatic", "manual"})


def _require_text(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be non-empty text")
    return value


def _require_vault_relative_path(name: str, value: object) -> str:
    path = _require_text(name, value)
    if (
        "\x00" in path
        or "\\" in path
        or path.startswith("/")
        or PureWindowsPath(path).drive
        or any(part in ("", ".", "..") for part in path.split("/"))
        or PurePosixPath(path).is_absolute()
    ):
        raise ValueError(f"{name} must be a safe relative vault path")
    return path


def _require_time(name: str, value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{name} must be a finite non-negative number")
    return float(value)


def _require_range(
    start_name: str, start: object, end_name: str, end: object
) -> Tuple[float, float]:
    start_value = _require_time(start_name, start)
    end_value = _require_time(end_name, end)
    if end_value <= start_value:
        raise ValueError(f"{end_name} must be greater than {start_name}")
    return start_value, end_value


def _is_sequence(
    value: object,
) -> TypeGuard[Union[Tuple[object, ...], List[object]]]:
    return isinstance(value, (tuple, list))


def _is_paragraph_sequence(
    value: object,
) -> TypeGuard[Union[Tuple[str, ...], List[str]]]:
    if not _is_sequence(value):
        return False
    for paragraph in value:
        if not isinstance(paragraph, str):
            return False
    return True


def _paragraphs(name: str, value: object) -> Tuple[str, ...]:
    if not _is_paragraph_sequence(value):
        raise ValueError(f"{name} must be a sequence of paragraphs")
    paragraphs: List[str] = []
    for index, paragraph in enumerate(value):
        paragraphs.append(_require_text(f"{name}[{index}]", paragraph))
    return tuple(paragraphs)


def _require_integer(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _require_confidence(value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not 0 <= value <= 1
    ):
        raise ValueError("confidence must be between 0 and 1")
    return float(value)


def _require_fingerprint(name: str, value: object) -> str:
    if not isinstance(value, str) or not _FINGERPRINT_RE.fullmatch(value):
        raise ValueError(f"{name} must be a lowercase SHA-256 hex digest")
    return value


def _require_schema_version(value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value != 1:
        raise ValueError("schema_version must be 1")


def _is_anchor_sequence(
    value: object,
) -> TypeGuard[Union[Tuple[TextAnchor, ...], List[TextAnchor]]]:
    if not _is_sequence(value):
        return False
    for anchor in value:
        if not isinstance(anchor, TextAnchor):
            return False
    return True


def _anchors(value: object) -> Tuple["TextAnchor", ...]:
    if not _is_anchor_sequence(value):
        raise ValueError("anchors must be a sequence of TextAnchor records")
    return tuple(value)


@dataclass(frozen=True)
class UnmatchedSpan:
    transcript: str
    start: float
    end: float
    confidence: float
    reason: str

    def __post_init__(self) -> None:
        _require_text("transcript", self.transcript)
        _require_range("start", self.start, "end", self.end)
        _require_confidence(self.confidence)
        _require_text("reason", self.reason)


@dataclass(frozen=True)
class AnnotationRecord:
    annotation_id: str
    book_ref: str
    audio_path: str
    session_id: str
    body: str
    chapter: str
    quote: str
    passage_start: float
    passage_end: float
    capture_position: float
    alignment: str
    context_before: Tuple[str, ...] = ()
    context_after: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        annotation_id = _require_text("annotation_id", self.annotation_id)
        if not _ANNOTATION_ID_RE.fullmatch(annotation_id):
            raise ValueError("annotation_id must be a filesystem-safe identifier")
        for name in ("session_id", "body", "chapter", "quote"):
            _require_text(name, getattr(self, name))
        book_ref = _require_text("book_ref", self.book_ref)
        if (
            not book_ref.startswith("[[")
            or not book_ref.endswith("]]")
            or not book_ref[2:-2].strip()
        ):
            raise ValueError("book_ref must be a non-empty wiki-link")
        audio_path = _require_vault_relative_path("audio_path", self.audio_path)
        alignment = _require_text("alignment", self.alignment)
        if alignment not in _ALIGNMENT_STATES:
            raise ValueError("alignment must be 'automatic' or 'manual'")

        passage_start, passage_end = _require_range(
            "passage_start", self.passage_start, "passage_end", self.passage_end
        )
        capture_position = _require_time("capture_position", self.capture_position)
        if not passage_start <= capture_position <= passage_end:
            raise ValueError("capture_position must be inside the passage time range")

        before = _paragraphs("context_before", self.context_before)
        after = _paragraphs("context_after", self.context_after)
        if len(before) + len(after) > 2:
            raise ValueError("context may contain at most two surrounding paragraphs")
        object.__setattr__(self, "context_before", before)
        object.__setattr__(self, "context_after", after)
        object.__setattr__(self, "audio_path", audio_path)


@dataclass(frozen=True)
class TextAnchor:
    chapter: str
    paragraph_index: int
    char_start: int
    char_end: int
    quote: str
    transcript: str
    start: float
    end: float
    confidence: float

    def __post_init__(self) -> None:
        _require_text("chapter", self.chapter)
        _require_text("quote", self.quote)
        _require_text("transcript", self.transcript)
        _require_integer("paragraph_index", self.paragraph_index)
        char_start = _require_integer("char_start", self.char_start)
        char_end = _require_integer("char_end", self.char_end)
        if char_end <= char_start:
            raise ValueError("char_end must be greater than char_start")
        _require_range("start", self.start, "end", self.end)
        _require_confidence(self.confidence)


@dataclass(frozen=True)
class AlignmentSidecar:
    text_fingerprint: str
    audio_fingerprint: str
    engine: str
    engine_version: str
    anchors: Tuple[TextAnchor, ...]
    unmatched: Tuple[UnmatchedSpan, ...] = ()
    schema_version: int = 1

    def __post_init__(self) -> None:
        for name in ("text_fingerprint", "audio_fingerprint"):
            _require_fingerprint(name, getattr(self, name))
        _require_text("engine", self.engine)
        _require_text("engine_version", self.engine_version)
        _require_schema_version(self.schema_version)

        anchors = _anchors(self.anchors)
        previous_start = -1.0
        previous_end = -1.0
        for anchor in anchors:
            if anchor.start < previous_start or anchor.end < previous_end:
                raise ValueError("anchors must be ordered by audio time")
            previous_start = anchor.start
            previous_end = anchor.end
        object.__setattr__(self, "anchors", anchors)

        unmatched = _unmatched_spans(self.unmatched)
        previous_start = -1.0
        previous_end = -1.0
        for span in unmatched:
            if span.start < previous_start or span.end < previous_end:
                raise ValueError("unmatched spans must be ordered by audio time")
            previous_start = span.start
            previous_end = span.end
        object.__setattr__(self, "unmatched", unmatched)


def _is_unmatched_sequence(
    value: object,
) -> TypeGuard[Union[Tuple[UnmatchedSpan, ...], List[UnmatchedSpan]]]:
    if not _is_sequence(value):
        return False
    for span in value:
        if not isinstance(span, UnmatchedSpan):
            return False
    return True


def _unmatched_spans(value: object) -> Tuple[UnmatchedSpan, ...]:
    if not _is_unmatched_sequence(value):
        raise ValueError("unmatched must be a sequence of UnmatchedSpan records")
    return tuple(value)
