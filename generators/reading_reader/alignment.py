"""Deterministic mapping from timestamped transcript words to Markdown text."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple, Union, cast

from .contracts import (
    AlignmentSidecar,
    TextAnchor,
    UnmatchedSpan,
)


_HEADING_RE = re.compile(r"^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$")
_WORD_RE = re.compile(r"\w+(?:['’]\w+)*", re.UNICODE)
_SPECIAL_TOKEN_RE = re.compile(r"(?:\[_[^\]]+\]|<\|[^|]+\|>)")
_DEFAULT_CONFIDENCE = 0.65
_DEFAULT_LOOKAHEAD = 20
_MIN_SEQUENCE_WORDS = 3
_FINGERPRINT_RE = re.compile(r"[0-9a-f]{64}")
MIN_ALIGNMENT_COVERAGE = 0.5


class CoverageError(ValueError):
    """Raised when an alignment anchors too little of the book to be trusted."""


@dataclass(frozen=True)
class TranscriptWord:
    text: str
    start: float
    end: float
    confidence: float

    def __post_init__(self) -> None:
        _validate_transcript_text(self.text)
        _validate_time("start", self.start)
        _validate_time("end", self.end)
        if self.end <= self.start:
            raise ValueError("end must be greater than start")
        _validate_confidence(self.confidence)


@dataclass(frozen=True)
class UnmatchedWord:
    text: str
    start: float
    end: float
    confidence: float
    reason: str


@dataclass(frozen=True)
class AlignmentBuildResult:
    sidecar: AlignmentSidecar

    @property
    def unmatched(self) -> Tuple[UnmatchedSpan, ...]:
        return self.sidecar.unmatched


@dataclass(frozen=True)
class _Paragraph:
    chapter: str
    index: int
    text: str


@dataclass(frozen=True)
class _SourceWord:
    normalized: str
    paragraph: _Paragraph
    start: int
    end: int


@dataclass(frozen=True)
class _CandidateMatch:
    word_index: int
    source_index: int
    word: TranscriptWord
    source: _SourceWord


@dataclass(frozen=True)
class _TimedToken:
    text: str
    char_start: int
    char_end: int
    start_ms: int
    end_ms: int
    confidence: float


def _validate_transcript_text(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("transcript text must be non-empty")
    if len(_WORD_RE.findall(value)) > 1:
        raise ValueError("each transcript item may contain at most one word")
    return value


def _require_markdown(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("markdown must be text")
    return value


def _audio_fingerprint(value: object) -> str:
    if isinstance(value, bytes):
        return hashlib.sha256(value).hexdigest()
    if not isinstance(value, Path):
        raise ValueError("audio fingerprint input must be bytes or a file path")

    digest = hashlib.sha256()
    with value.open("rb") as audio_file:
        for chunk in iter(lambda: audio_file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_time(name: str, value: object) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{name} must be a finite non-negative number")


def _validate_confidence(value: object) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not 0 <= value <= 1
    ):
        raise ValueError("confidence must be between 0 and 1")


def _paragraphs(markdown: str) -> Tuple[_Paragraph, ...]:
    paragraphs: List[_Paragraph] = []
    chapter = "Untitled"
    chapter_index = 0
    lines: List[str] = []
    source_lines = markdown.splitlines()
    if source_lines and source_lines[0].strip() == "---":
        closing = next(
            (
                index
                for index, line in enumerate(source_lines[1:], start=1)
                if line.strip() in {"---", "..."}
            ),
            None,
        )
        if closing is not None:
            source_lines = source_lines[closing + 1 :]

    def flush() -> None:
        nonlocal chapter_index
        if not lines:
            return
        text = "\n".join(lines)
        if text.strip():
            paragraphs.append(
                _Paragraph(chapter=chapter, index=chapter_index, text=text)
            )
            chapter_index += 1
        lines.clear()

    for line in source_lines:
        heading = _HEADING_RE.match(line)
        if heading:
            flush()
            chapter = heading.group(1).strip()
            chapter_index = 0
        elif line.strip():
            lines.append(line)
        else:
            flush()
    flush()
    return tuple(paragraphs)


def _normalize(word: str) -> str:
    return word.casefold().replace("’", "'")


def _source_words(paragraphs: Sequence[_Paragraph]) -> Tuple[_SourceWord, ...]:
    words: List[_SourceWord] = []
    for paragraph in paragraphs:
        for match in _WORD_RE.finditer(paragraph.text):
            words.append(
                _SourceWord(
                    normalized=_normalize(match.group()),
                    paragraph=paragraph,
                    start=match.start(),
                    end=match.end(),
                )
            )
    return tuple(words)


def build_alignment(
    markdown: str,
    audio: Union[bytes, Path],
    words: Sequence[TranscriptWord],
    *,
    engine: str,
    engine_version: str,
    min_confidence: float = _DEFAULT_CONFIDENCE,
    lookahead_tokens: int = _DEFAULT_LOOKAHEAD,
    min_coverage: float = MIN_ALIGNMENT_COVERAGE,
) -> AlignmentBuildResult:
    """Build word anchors; uncertain or unmatched words remain explicitly unanchored."""
    markdown_text = _require_markdown(markdown)
    audio_fingerprint = _audio_fingerprint(audio)
    _validate_confidence(min_confidence)
    lookahead = _validate_lookahead(lookahead_tokens)

    source_words = _source_words(_paragraphs(markdown_text))
    candidates: List[_CandidateMatch] = []
    unmatched: Dict[int, UnmatchedSpan] = {}
    source_cursor = 0
    previous_start = -1.0

    for word_index, word in enumerate(words):
        if word.start < previous_start:
            raise ValueError("transcript words must be ordered by audio time")
        previous_start = word.start

        if word.confidence < min_confidence:
            unmatched[word_index] = UnmatchedSpan(
                transcript=word.text,
                start=word.start,
                end=word.end,
                confidence=word.confidence,
                reason="low-confidence",
            )
            continue

        token = _WORD_RE.search(word.text)
        if token is None:
            unmatched[word_index] = UnmatchedSpan(
                transcript=word.text,
                start=word.start,
                end=word.end,
                confidence=word.confidence,
                reason="no matchable text token",
            )
            continue
        normalized = _normalize(token.group())
        stop = min(len(source_words), source_cursor + lookahead + 1)
        match_index = next(
            (
                index
                for index in range(source_cursor, stop)
                if source_words[index].normalized == normalized
            ),
            None,
        )
        if match_index is None:
            unmatched[word_index] = UnmatchedSpan(
                transcript=word.text,
                start=word.start,
                end=word.end,
                confidence=word.confidence,
                reason="no source match within lookahead",
            )
            continue

        source = source_words[match_index]
        candidates.append(
            _CandidateMatch(
                word_index=word_index,
                source_index=match_index,
                word=word,
                source=source,
            )
        )
        source_cursor = match_index + 1

    candidates_by_word = {match.word_index: match for match in candidates}
    anchors: List[TextAnchor] = []
    for match in candidates:
        sequence_length = 1
        previous_word = match.word_index - 1
        previous_source = match.source_index - 1
        while previous_word in candidates_by_word:
            previous = candidates_by_word[previous_word]
            if previous.source_index != previous_source:
                break
            sequence_length += 1
            previous_word -= 1
            previous_source -= 1

        following_word = match.word_index + 1
        following_source = match.source_index + 1
        while following_word in candidates_by_word:
            following = candidates_by_word[following_word]
            if following.source_index != following_source:
                break
            sequence_length += 1
            following_word += 1
            following_source += 1

        if sequence_length < _MIN_SEQUENCE_WORDS:
            unmatched[match.word_index] = UnmatchedSpan(
                transcript=match.word.text,
                start=match.word.start,
                end=match.word.end,
                confidence=match.word.confidence,
                reason="insufficient sequence evidence",
            )
            continue

        anchors.append(
            TextAnchor(
                chapter=match.source.paragraph.chapter,
                paragraph_index=match.source.paragraph.index,
                char_start=match.source.start,
                char_end=match.source.end,
                quote=match.source.paragraph.text[
                    match.source.start : match.source.end
                ],
                transcript=match.word.text,
                start=match.word.start,
                end=match.word.end,
                confidence=match.word.confidence,
            )
        )

    sidecar = AlignmentSidecar(
        text_fingerprint=hashlib.sha256(markdown_text.encode("utf-8")).hexdigest(),
        audio_fingerprint=audio_fingerprint,
        engine=engine,
        engine_version=engine_version,
        anchors=tuple(anchors),
        unmatched=tuple(unmatched[index] for index in sorted(unmatched)),
    )
    coverage = alignment_coverage(markdown_text, sidecar)
    if coverage < min_coverage:
        raise CoverageError(
            f"alignment anchored {coverage:.1%} of the book; "
            f"the minimum is {min_coverage:.1%}"
        )
    return AlignmentBuildResult(sidecar=sidecar)


def sidecar_filename(text_fingerprint: str, audio_fingerprint: str) -> str:
    for name, value in (
        ("text_fingerprint", text_fingerprint),
        ("audio_fingerprint", audio_fingerprint),
    ):
        if not isinstance(value, str) or not _FINGERPRINT_RE.fullmatch(value):
            raise ValueError(f"{name} must be 64 lowercase hex characters")
    return f"{text_fingerprint}-{audio_fingerprint}.json"


def alignment_coverage(markdown: str, sidecar: AlignmentSidecar) -> float:
    """Share of the book's source words covered by at least one anchor."""
    source_words = _source_words(_paragraphs(_require_markdown(markdown)))
    if not source_words:
        return 0.0
    positions = {
        (word.paragraph.chapter, word.paragraph.index, word.start)
        for word in source_words
    }
    anchored = {
        (anchor.chapter, anchor.paragraph_index, anchor.char_start)
        for anchor in sidecar.anchors
    } & positions
    return len(anchored) / len(source_words)


def load_sidecar(path: Path) -> AlignmentSidecar:
    """Read a sidecar written by save_sidecar, enforcing the contract."""
    source = Path(path)
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("top level must be an object")
        return AlignmentSidecar(
            text_fingerprint=payload["text_fingerprint"],
            audio_fingerprint=payload["audio_fingerprint"],
            engine=payload["engine"],
            engine_version=payload["engine_version"],
            anchors=tuple(TextAnchor(**anchor) for anchor in payload["anchors"]),
            unmatched=tuple(UnmatchedSpan(**span) for span in payload["unmatched"]),
            schema_version=payload["schema_version"],
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError(f"invalid alignment sidecar {source}: {error}") from error


def save_sidecar(path: Path, sidecar: AlignmentSidecar) -> None:
    """Atomically replace a sidecar after its complete JSON representation is written."""
    destination = Path(path)
    temporary_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=destination.parent,
            prefix=f".{destination.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(asdict(sidecar), temporary, ensure_ascii=False, indent=2, sort_keys=True)
            temporary.write("\n")
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_path, destination)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def _validate_lookahead(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("lookahead_tokens must be a non-negative integer")
    return value


def _require_mapping(value: object, name: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a JSON object")
    return cast(Mapping[str, object], value)


def _require_list(value: object, name: str) -> List[object]:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a JSON array")
    return cast(List[object], value)


def _require_json_text(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be text")
    return value


def _require_json_integer(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _require_json_probability(value: object, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not 0 <= value <= 1
    ):
        raise ValueError(f"{name} must be between 0 and 1")
    return float(value)


def parse_whisper_json(payload: str) -> Tuple[TranscriptWord, ...]:
    """Parse whisper.cpp --output-json-full token offsets into timed words."""
    try:
        decoded: object = json.loads(payload)
    except json.JSONDecodeError as error:
        raise ValueError(f"invalid whisper JSON: {error.msg}") from error

    root = _require_mapping(decoded, "root")
    segments = _require_list(root.get("transcription"), "transcription")
    timed_tokens: List[_TimedToken] = []
    character_offset = 0

    for segment_index, segment_value in enumerate(segments):
        segment = _require_mapping(segment_value, f"transcription[{segment_index}]")
        tokens = _require_list(
            segment.get("tokens"), f"transcription[{segment_index}].tokens"
        )
        for token_index, token_value in enumerate(tokens):
            token = _require_mapping(
                token_value,
                f"transcription[{segment_index}].tokens[{token_index}]",
            )
            text = _require_json_text(
                token.get("text"),
                f"transcription[{segment_index}].tokens[{token_index}].text",
            )
            if _SPECIAL_TOKEN_RE.fullmatch(text.strip()):
                continue
            offsets = _require_mapping(
                token.get("offsets"),
                f"transcription[{segment_index}].tokens[{token_index}].offsets",
            )
            start_ms = _require_json_integer(
                offsets.get("from"), "token offsets.from"
            )
            end_ms = _require_json_integer(offsets.get("to"), "token offsets.to")
            # whisper.cpp times some real words with zero length (from == to); those
            # words are dropped below. A token that ends before it starts is corrupt.
            if end_ms < start_ms:
                raise ValueError("token offsets.to must not be less than offsets.from")
            confidence = _require_json_probability(
                token.get("p"), f"transcription[{segment_index}].tokens[{token_index}].p"
            )
            if not text:
                continue
            char_start = character_offset
            character_offset += len(text)
            timed_tokens.append(
                _TimedToken(
                    text=text,
                    char_start=char_start,
                    char_end=character_offset,
                    start_ms=start_ms,
                    end_ms=end_ms,
                    confidence=confidence,
                )
            )

    transcript = "".join(token.text for token in timed_tokens)
    words: List[TranscriptWord] = []
    token_start = 0
    for word_match in _WORD_RE.finditer(transcript):
        while (
            token_start < len(timed_tokens)
            and timed_tokens[token_start].char_end <= word_match.start()
        ):
            token_start += 1

        overlapping: List[_TimedToken] = []
        token_index = token_start
        while (
            token_index < len(timed_tokens)
            and timed_tokens[token_index].char_start < word_match.end()
        ):
            token = timed_tokens[token_index]
            if token.char_end > word_match.start():
                overlapping.append(token)
            token_index += 1

        if not overlapping:
            raise ValueError("transcript word has no timestamped tokens")
        start_ms = min(token.start_ms for token in overlapping)
        end_ms = max(token.end_ms for token in overlapping)
        if end_ms <= start_ms:
            # An untimed word cannot anchor anything; leave it unanchored rather than
            # invent a duration or fail the whole book.
            continue
        words.append(
            TranscriptWord(
                text=word_match.group(),
                start=start_ms / 1000,
                end=end_ms / 1000,
                confidence=min(token.confidence for token in overlapping),
            )
        )

    return tuple(words)


WhisperRunner = Callable[..., subprocess.CompletedProcess[str]]


def _existing_file(value: Path, name: str) -> Path:
    path = value
    if not path.is_file():
        raise FileNotFoundError(f"{name} file does not exist: {path}")
    return path.resolve()


def run_whisper_cli(
    executable: Path,
    model: Path,
    audio: Path,
    *,
    runner: Optional[WhisperRunner] = None,
    timeout_seconds: Optional[float] = None,
) -> Tuple[TranscriptWord, ...]:
    """Run whisper.cpp with token-level JSON output inside a temporary directory."""
    executable_path = _existing_file(executable, "whisper-cli")
    model_path = _existing_file(model, "model")
    audio_path = _existing_file(audio, "audio")
    run_command = subprocess.run if runner is None else runner

    with tempfile.TemporaryDirectory(prefix="arscontexta-whisper-") as directory:
        output_prefix = Path(directory) / "transcript"
        command = [
            str(executable_path),
            "--model",
            str(model_path),
            "--output-json-full",
            "--no-prints",
            "--output-file",
            str(output_prefix),
            "--file",
            str(audio_path),
        ]
        try:
            result = run_command(
                command,
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout_seconds,
            )
        except OSError as error:
            raise RuntimeError(f"failed to execute whisper-cli: {error}") from error

        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            reason = detail or f"whisper-cli exited with status {result.returncode}"
            raise RuntimeError(reason)

        output_path = output_prefix.with_suffix(".json")
        if not output_path.is_file():
            raise RuntimeError("whisper-cli did not produce its JSON output file")
        return parse_whisper_json(output_path.read_text(encoding="utf-8"))
