"""Loopback-only local service for the synchronized reading interface."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import functools
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import sys
import tempfile
import threading
from typing import Dict, Optional, Sequence, Tuple, Union
from urllib.parse import parse_qs, urlsplit

from .alignment import (
    MIN_ALIGNMENT_COVERAGE,
    alignment_coverage,
    load_sidecar,
    sidecar_filename,
)
from .build_jobs import BuildJobs
from .contracts import AnnotationRecord
from .dependencies import MODEL_SPEC
from .sidecar_index import recorded_sidecar


_MAX_ANNOTATION_BYTES = 1_048_576
_SIDECAR_NAME_RE = re.compile(r"^[0-9a-f]{64}-[0-9a-f]{64}\.json$")
_STATIC_FILES = {
    "/": "index.html",
    "/reader.js": "reader.js",
    "/reader.css": "reader.css",
    "/fonts/SourceSerif4Variable-Roman.ttf.woff2": "fonts/SourceSerif4Variable-Roman.ttf.woff2",
    "/fonts/SourceSerif4Variable-Italic.ttf.woff2": "fonts/SourceSerif4Variable-Italic.ttf.woff2",
}
# Python 3.9's mimetypes table has no entry for WOFF2.
_STATIC_TYPES = {".woff2": "font/woff2"}
_SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    (
        "Content-Security-Policy",
        "default-src 'self'; connect-src 'self'; media-src 'self' blob:; "
        "style-src 'self'; script-src 'self'; img-src 'self' data:",
    ),
)


class _ReaderConfig:
    def __init__(
        self,
        vault_root: Path,
        alignment_root: Path,
        annotation_root: Path,
        static_root: Path,
        session_token: str,
        whisper_cli: Optional[Path],
        model_path: Optional[Path],
        jobs: BuildJobs,
    ) -> None:
        self.vault_root = vault_root
        self.alignment_root = alignment_root
        self.annotation_root = annotation_root
        self.static_root = static_root
        self.session_token = session_token
        self.whisper_cli = whisper_cli
        self.model_path = model_path
        self.jobs = jobs
        self.write_lock = threading.Lock()


def _ensure_inside(root: Path, candidate: Path, name: str) -> Path:
    try:
        candidate.relative_to(root)
    except ValueError as error:
        raise PermissionError(f"{name} must remain inside the selected vault") from error
    return candidate


def _config_directory(root: Path, directory: Union[str, Path], name: str) -> Path:
    candidate = Path(directory)
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve(strict=True)
    _ensure_inside(root, resolved, name)
    if not resolved.is_dir():
        raise ValueError(f"{name} must be a directory")
    return resolved


def _create_data_directory(root: Path, parent: Path, name: str) -> Path:
    candidate = parent / name
    candidate.mkdir(exist_ok=True)
    resolved = candidate.resolve(strict=True)
    _ensure_inside(root, resolved, name)
    if not resolved.is_dir():
        raise ValueError(f"{name} must be a directory")
    return resolved


def _required_query_value(query: str, name: str) -> str:
    values = parse_qs(query, keep_blank_values=True).get(name, [])
    if len(values) != 1 or not values[0]:
        raise ValueError(f"exactly one non-empty {name} query parameter is required")
    return values[0]


def _contained_file(root: Path, relative_path: str) -> Path:
    if (
        not relative_path
        or "\x00" in relative_path
        or "\\" in relative_path
        or PureWindowsPath(relative_path).is_absolute()
    ):
        raise ValueError("path must be a relative vault path")
    candidate = Path(relative_path)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise ValueError("path must not be absolute or traverse parent directories")
    resolved = (root / candidate).resolve(strict=True)
    _ensure_inside(root, resolved, "requested file")
    if not resolved.is_file():
        raise ValueError("requested path is not a file")
    return resolved


def _file_fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _book_text_fingerprint(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_byte_range(value: str, size: int) -> Tuple[int, int]:
    unit, separator, specification = value.strip().partition("=")
    if not separator or unit.lower() != "bytes" or "," in specification:
        raise ValueError("only one byte range is supported")
    match = re.fullmatch(r"(\d*)-(\d*)", specification)
    if not match or not any(match.groups()):
        raise ValueError("invalid byte range")

    first, last = match.groups()
    if first:
        start = int(first)
        end = int(last) if last else size - 1
        if start >= size or end < start:
            raise ValueError("byte range is not satisfiable")
        return start, min(end, size - 1)

    suffix_length = int(last)
    if size == 0 or suffix_length == 0:
        raise ValueError("byte range is not satisfiable")
    return max(size - suffix_length, 0), size - 1


class _ReaderRequestHandler(BaseHTTPRequestHandler):
    server_version = "ArsContextaReader/1.0"
    sys_version = ""

    def __init__(self, *args, config: _ReaderConfig, **kwargs) -> None:
        self._config = config
        super().__init__(*args, **kwargs)

    def _send_headers(
        self,
        status: int,
        content_type: str,
        content_length: Optional[int] = None,
        extra_headers: Tuple[Tuple[str, str], ...] = (),
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if content_length is not None:
            self.send_header("Content-Length", str(content_length))
        for name, value in extra_headers:
            self.send_header(name, value)
        self.send_header("Cache-Control", "no-store")
        for name, value in _SECURITY_HEADERS:
            self.send_header(name, value)
        self.end_headers()

    def _send_json(self, status: int, payload: Dict[str, object]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_headers(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def _send_error_json(self, status: int, message: str) -> None:
        self._send_json(status, {"error": message})

    def _serve_file(self, path: Path, content_type: str) -> None:
        size = path.stat().st_size
        self._send_headers(200, content_type, size)
        with path.open("rb") as source:
            while True:
                chunk = source.read(64 * 1024)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def _serve_audio_file(
        self, path: Path, content_type: str, range_header: Optional[str]
    ) -> None:
        size = path.stat().st_size
        if range_header is None:
            self._send_headers(
                200,
                content_type,
                size,
                (("Accept-Ranges", "bytes"),),
            )
            start, remaining = 0, size
        else:
            try:
                start, end = _parse_byte_range(range_header, size)
            except ValueError:
                self._send_headers(
                    416,
                    content_type,
                    0,
                    (
                        ("Accept-Ranges", "bytes"),
                        ("Content-Range", f"bytes */{size}"),
                    ),
                )
                return
            remaining = end - start + 1
            self._send_headers(
                206,
                content_type,
                remaining,
                (
                    ("Accept-Ranges", "bytes"),
                    ("Content-Range", f"bytes {start}-{end}/{size}"),
                ),
            )

        with path.open("rb") as source:
            source.seek(start)
            while remaining:
                chunk = source.read(min(64 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _serve_static(self, request_path: str) -> None:
        filename = _STATIC_FILES.get(request_path)
        if filename is None:
            self._send_error_json(404, "not found")
            return
        try:
            path = _contained_file(self._config.static_root, filename)
        except PermissionError as error:
            self._send_error_json(403, str(error))
            return
        except FileNotFoundError:
            self._send_error_json(404, "reader asset not found")
            return
        content_type = (
            _STATIC_TYPES.get(path.suffix)
            or mimetypes.guess_type(path.name)[0]
            or "application/octet-stream"
        )
        self._serve_file(path, content_type)

    def _serve_vault_file(
        self,
        query: str,
        query_name: str,
        root: Path,
        suffix: str,
        content_type: str,
        range_header: Optional[str] = None,
    ) -> None:
        try:
            relative_path = _required_query_value(query, query_name)
            path = _contained_file(root, relative_path)
            if path.suffix.lower() != suffix:
                raise ValueError(f"requested file must have a {suffix} extension")
        except ValueError as error:
            self._send_error_json(400, str(error))
            return
        except PermissionError as error:
            self._send_error_json(403, str(error))
            return
        except FileNotFoundError:
            self._send_error_json(404, "requested file not found")
            return

        if content_type == "application/json; charset=utf-8":
            try:
                body = path.read_bytes()
                json.loads(body)
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                self._send_error_json(500, "alignment sidecar is not readable JSON")
                return
            self._send_headers(200, content_type, len(body))
            self.wfile.write(body)
            return

        if suffix == ".mp3":
            self._serve_audio_file(path, content_type, range_header)
        else:
            self._serve_file(path, content_type)

    def _reject_foreign_host(self) -> bool:
        # Binding to loopback does not stop DNS rebinding: a page whose hostname
        # resolves to 127.0.0.1 reaches this port carrying its own name in Host.
        port = self.server.server_address[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host", "").lower() in allowed:
            return False
        self._send_error_json(403, "requests must address the local reader host")
        return True

    def do_GET(self) -> None:
        if self._reject_foreign_host():
            return
        request = urlsplit(self.path)
        if request.path in _STATIC_FILES:
            self._serve_static(request.path)
        elif request.path == "/api/session":
            self._send_json(200, {"token": self._config.session_token})
        elif request.path == "/api/book":
            self._serve_book(request.query)
        elif request.path == "/api/audio":
            self._serve_vault_file(
                request.query,
                "path",
                self._config.vault_root,
                ".mp3",
                "audio/mpeg",
                self.headers.get("Range"),
            )
        elif request.path == "/api/alignment":
            self._serve_alignment(request.query)
        elif request.path == "/api/alignment/status":
            self._serve_alignment_status(request.query)
        else:
            self._send_error_json(404, "not found")

    def _serve_book(self, query: str) -> None:
        try:
            relative_path = _required_query_value(query, "path")
            path = _contained_file(self._config.vault_root, relative_path)
            if path.suffix.lower() != ".md":
                raise ValueError("requested file must have a .md extension")
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            self._send_error_json(400, "book must be UTF-8 encoded Markdown")
            return
        except ValueError as error:
            self._send_error_json(400, str(error))
            return
        except PermissionError as error:
            self._send_error_json(403, str(error))
            return
        except FileNotFoundError:
            self._send_error_json(404, "requested book not found")
            return
        except OSError:
            self._send_error_json(500, "book could not be read")
            return

        self._send_json(200, {"path": relative_path, "text": text})

    def _query_sources(self, query: str) -> Optional[Tuple[Path, Path]]:
        try:
            book_relative = _required_query_value(query, "book")
            audio_relative = _required_query_value(query, "audio")
        except ValueError as error:
            self._send_error_json(400, str(error))
            return None
        return self._alignment_sources(book_relative, audio_relative)

    def _alignment_sources(
        self, book_relative: str, audio_relative: str
    ) -> Optional[Tuple[Path, Path]]:
        """Resolve a book and audio pair inside the vault; None after sending an error."""
        try:
            book_path = _contained_file(self._config.vault_root, book_relative)
            audio_path = _contained_file(self._config.vault_root, audio_relative)
            if book_path.suffix.lower() != ".md":
                raise ValueError("book must have a .md extension")
            if audio_path.suffix.lower() != ".mp3":
                raise ValueError("audio must have a .mp3 extension")
        except ValueError as error:
            self._send_error_json(400, str(error))
            return None
        except PermissionError as error:
            self._send_error_json(403, str(error))
            return None
        except FileNotFoundError:
            self._send_error_json(404, "alignment source not found")
            return None
        return book_path, audio_path

    def _pair_key(self, book_path: Path, audio_path: Path) -> Tuple[str, str]:
        # One spelling per pair, so build jobs and the sidecar index agree on it.
        root = self._config.vault_root
        return (
            book_path.relative_to(root).as_posix(),
            audio_path.relative_to(root).as_posix(),
        )

    def _alignment_state(
        self, book_path: Path, audio_path: Path
    ) -> Optional[Tuple[dict, Optional[Path]]]:
        """Discover the pair's alignment status; None after sending an error."""
        try:
            markdown = book_path.read_text(encoding="utf-8")
            current_text = _book_text_fingerprint(book_path)
            current_audio = _file_fingerprint(audio_path)
        except (OSError, UnicodeDecodeError):
            self._send_error_json(500, "alignment sources could not be fingerprinted")
            return None

        alignment_root = self._config.alignment_root
        current_name = sidecar_filename(current_text, current_audio)
        current_path = alignment_root / current_name
        defect = None
        if current_path.is_file():
            try:
                sidecar = load_sidecar(current_path)
                coverage = alignment_coverage(markdown, sidecar)
            except ValueError as error:
                defect = "alignment sidecar is not valid: " + str(error)
            else:
                if (
                    sidecar.text_fingerprint != current_text
                    or sidecar.audio_fingerprint != current_audio
                ):
                    defect = "alignment sidecar records different fingerprints"
                elif coverage < MIN_ALIGNMENT_COVERAGE:
                    defect = "alignment coverage %.2f is below the %.2f floor" % (
                        coverage,
                        MIN_ALIGNMENT_COVERAGE,
                    )
                else:
                    return (
                        {
                            "status": "current",
                            "reason": "source fingerprints match",
                            "coverage": coverage,
                        },
                        current_path,
                    )

        recorded = recorded_sidecar(
            alignment_root, *self._pair_key(book_path, audio_path)
        )
        if recorded is not None and not _SIDECAR_NAME_RE.fullmatch(recorded):
            # An entry that is not a sidecar filename counts as no record.
            recorded = None
        if defect is None and recorded and recorded != current_name:
            recorded_path = alignment_root / recorded
            try:
                old = load_sidecar(recorded_path)
            except ValueError:
                old = None
            if old is not None:
                reason = (
                    "book text has changed"
                    if old.text_fingerprint != current_text
                    else "audio has changed"
                )
                return {"status": "stale", "reason": reason, "coverage": None}, None
        return (
            {
                "status": "missing",
                "reason": defect or "no alignment sidecar for these sources",
                "coverage": None,
            },
            None,
        )

    def _serve_alignment_status(self, query: str) -> None:
        sources = self._query_sources(query)
        if sources is None:
            return
        # Checked before discovery so polling a running build hashes nothing.
        job = self._config.jobs.state(*self._pair_key(*sources))
        if job["status"] == "building":
            self._send_json(
                200,
                {
                    "status": "building",
                    "reason": "alignment is being built",
                    "coverage": None,
                    "elapsed_seconds": job["elapsed_seconds"],
                },
            )
            return
        state = self._alignment_state(*sources)
        if state is None:
            return
        status = state[0]
        # A failed re-align never hides a current sidecar.
        if job["status"] == "failed" and status["status"] != "current":
            status = {"status": "failed", "reason": job["reason"], "coverage": None}
        self._send_json(200, status)

    def _serve_alignment(self, query: str) -> None:
        sources = self._query_sources(query)
        if sources is None:
            return
        state = self._alignment_state(*sources)
        if state is None:
            return
        status, sidecar_path = state
        if sidecar_path is None:
            self._send_error_json(404, "alignment is " + status["status"])
            return
        try:
            body = sidecar_path.read_bytes()
        except OSError:
            self._send_error_json(500, "alignment sidecar is not readable")
            return
        self._send_headers(200, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def do_POST(self) -> None:
        if self._reject_foreign_host():
            return
        route = urlsplit(self.path).path
        if route not in ("/api/annotations", "/api/alignment/build"):
            self._send_error_json(404, "not found")
            return
        provided_token = self.headers.get("X-Reader-Session", "")
        if not hmac.compare_digest(provided_token, self._config.session_token):
            self._send_error_json(403, "invalid reader session token")
            return
        if self.headers.get_content_type() != "application/json":
            self._send_error_json(415, "Content-Type must be application/json")
            return

        content_length = self.headers.get("Content-Length")
        if content_length is None:
            self._send_error_json(411, "Content-Length is required")
            return
        try:
            body_length = int(content_length)
        except ValueError:
            self._send_error_json(400, "invalid Content-Length")
            return
        if body_length < 1:
            self._send_error_json(400, "request body must not be empty")
            return
        if body_length > _MAX_ANNOTATION_BYTES:
            self._send_error_json(413, "request body is too large")
            return

        raw_body = self.rfile.read(body_length)
        if len(raw_body) != body_length:
            self._send_error_json(400, "request body ended before Content-Length")
            return
        if route == "/api/alignment/build":
            self._start_alignment_build(raw_body)
            return
        try:
            payload = json.loads(raw_body)
            if not isinstance(payload, dict):
                raise ValueError("annotation payload must be a JSON object")
            record = AnnotationRecord(**payload)
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError) as error:
            self._send_error_json(400, f"invalid annotation: {error}")
            return

        try:
            with self._config.write_lock:
                created = self._save_annotation(record)
        except PermissionError as error:
            self._send_error_json(403, str(error))
            return
        except FileExistsError:
            self._send_error_json(409, "annotation ID already has different content")
            return
        except OSError:
            self._send_error_json(500, "annotation could not be saved")
            return

        self._send_json(
            201 if created else 200,
            {"annotation_id": record.annotation_id, "created": created},
        )

    def _start_alignment_build(self, raw_body: bytes) -> None:
        try:
            payload = json.loads(raw_body)
            if (
                not isinstance(payload, dict)
                or not isinstance(payload.get("book"), str)
                or not isinstance(payload.get("audio"), str)
            ):
                raise ValueError("expected a JSON object with string book and audio")
        except (UnicodeDecodeError, ValueError) as error:
            self._send_error_json(400, f"invalid build request: {error}")
            return
        sources = self._alignment_sources(payload["book"], payload["audio"])
        if sources is None:
            return

        config = self._config
        whisper_cli = config.whisper_cli
        if not (
            whisper_cli is not None
            and os.path.isfile(whisper_cli)
            and os.access(whisper_cli, os.X_OK)
        ):
            self._send_error_json(409, "whisper-cli is not available")
            return
        model = config.model_path
        try:
            model_ready = (
                model is not None
                and model.is_file()
                and model.stat().st_size == MODEL_SPEC.expected_size_bytes
            )
        except OSError:
            model_ready = False
        if not model_ready:
            shown = "(not configured)" if model is None else str(model)
            self._send_error_json(
                409, f"model file is missing or the wrong size: {shown}"
            )
            return

        # Started or already running, the pair is building either way.
        config.jobs.start(*self._pair_key(*sources))
        self._send_json(202, {"status": "building"})

    def _save_annotation(self, record: AnnotationRecord) -> bool:
        target = self._config.annotation_root / f"{record.annotation_id}.md"
        if target.is_symlink():
            raise PermissionError("annotation target must not be a symlink")
        content = _render_annotation(record)
        if target.exists():
            if not target.is_file() or target.read_text(encoding="utf-8") != content:
                raise FileExistsError("annotation ID already exists with different content")
            return False

        temporary_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self._config.annotation_root,
                prefix=f".{record.annotation_id}.",
                suffix=".tmp",
                delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(content)
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_path, target)
            return True
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink()
                except FileNotFoundError:
                    pass


def _render_annotation(record: AnnotationRecord) -> str:
    values = asdict(record)
    metadata = (
        ("annotation_id", record.annotation_id),
        ("book_ref", record.book_ref),
        ("audio_path", record.audio_path),
        ("session_id", record.session_id),
        ("chapter", record.chapter),
        ("quote", record.quote),
        ("passage_start", record.passage_start),
        ("passage_end", record.passage_end),
        ("capture_position", record.capture_position),
        ("alignment", record.alignment),
        ("context_before", values["context_before"]),
        ("context_after", values["context_after"]),
    )
    lines = ["---"]
    for name, value in metadata:
        lines.append(f"{name}: {json.dumps(value, ensure_ascii=False)}")
    lines.extend(("---", "", record.body))
    if not record.body.endswith("\n"):
        lines.append("")
    return "\n".join(lines)


def create_server(
    vault_root: Union[str, Path],
    data_directory: Union[str, Path],
    static_directory: Union[str, Path],
    port: int = 0,
    annotation_directory: Optional[Union[str, Path]] = None,
    *,
    whisper_cli: Optional[Path] = None,
    model_path: Optional[Path] = None,
    build_timeout_seconds: float = 3600.0,
) -> Tuple[ThreadingHTTPServer, str]:
    """Create a loopback-only reader server and return it with its write token.

    The server's ``jobs`` attribute holds its alignment builds. The default build
    timeout is provisional and unmeasured for long audiobooks.
    """
    root = Path(vault_root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("vault_root must be a directory")
    data_root = _config_directory(root, data_directory, "data directory")
    static_root = _config_directory(root, static_directory, "static directory")
    alignment_root = _create_data_directory(root, data_root, "alignments")
    if annotation_directory is None:
        annotation_root = _create_data_directory(root, data_root, "annotations")
    else:
        annotation_root = _config_directory(
            root, annotation_directory, "annotation directory"
        )
    # A build interrupted by the last exit leaves its save_sidecar temp file behind.
    # Only regular files; another server may have removed one already.
    for stray in alignment_root.glob(".*.tmp"):
        if stray.is_file() and not stray.is_symlink():
            stray.unlink(missing_ok=True)
    jobs = BuildJobs(
        root, alignment_root, whisper_cli, model_path, build_timeout_seconds
    )
    token = secrets.token_urlsafe(32)
    config = _ReaderConfig(
        root,
        alignment_root,
        annotation_root,
        static_root,
        token,
        whisper_cli,
        model_path,
        jobs,
    )
    handler = functools.partial(_ReaderRequestHandler, config=config)
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.jobs = jobs
    return server, token


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the local reader using explicit generated-vault paths."""
    parser = argparse.ArgumentParser(description="Run the local synchronized reader.")
    parser.add_argument("--vault-root", required=True, type=Path)
    parser.add_argument("--data-directory", required=True)
    parser.add_argument("--static-directory", required=True)
    parser.add_argument("--annotation-directory", required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--whisper-cli", type=Path)
    parser.add_argument(
        "--model-file", type=Path, help="absolute, or relative to --vault-root"
    )
    parser.add_argument("--build-timeout-seconds", type=float, default=3600.0)
    arguments = parser.parse_args(argv)
    model_path = arguments.model_file
    if model_path is not None and not model_path.is_absolute():
        model_path = arguments.vault_root / model_path
    try:
        server, _ = create_server(
            arguments.vault_root,
            arguments.data_directory,
            arguments.static_directory,
            port=arguments.port,
            annotation_directory=arguments.annotation_directory,
            whisper_cli=arguments.whisper_cli,
            model_path=model_path,
            build_timeout_seconds=arguments.build_timeout_seconds,
        )
    except (OSError, PermissionError, ValueError) as error:
        sys.stderr.write(f"error: {error}\n")
        return 1

    host, port = server.server_address[:2]
    print(f"Local reader listening at http://{host}:{port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
