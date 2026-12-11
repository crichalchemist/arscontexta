"""One background alignment build per book and audio pair."""

from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess
import threading
import time
from typing import Dict, Optional, Tuple

from .alignment import build_alignment, run_whisper_cli, save_sidecar, sidecar_filename
from .dependencies import whisper_cli_version
from .sidecar_index import record_sidecar


def _file_fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _book_text_fingerprint(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class BuildJobs:
    def __init__(
        self,
        vault_root: Path,
        alignment_root: Path,
        whisper_cli: Path,
        model: Path,
        timeout_seconds: float,
    ) -> None:
        self._vault_root = vault_root
        self._alignment_root = alignment_root
        self._whisper_cli = whisper_cli
        self._model = model
        self._timeout_seconds = timeout_seconds
        self._lock = threading.Lock()
        self._running: Dict[Tuple[str, str], Tuple[threading.Thread, float]] = {}
        self._failures: Dict[Tuple[str, str], str] = {}

    def start(self, book: str, audio: str) -> str:
        key = (book, audio)
        with self._lock:
            if key in self._running:
                return "already-running"
            self._failures.pop(key, None)
            thread = threading.Thread(target=self._run, args=(book, audio), daemon=True)
            self._running[key] = (thread, time.monotonic())
            try:
                thread.start()
            except BaseException:
                del self._running[key]
                raise
        return "started"

    def state(self, book: str, audio: str) -> dict:
        key = (book, audio)
        with self._lock:
            running = self._running.get(key)
            if running is not None:
                return {
                    "status": "building",
                    "elapsed_seconds": time.monotonic() - running[1],
                }
            reason = self._failures.get(key)
        if reason is not None:
            return {"status": "failed", "reason": reason}
        return {"status": "idle"}

    def wait(self, book: str, audio: str, timeout: float) -> None:
        with self._lock:
            running = self._running.get((book, audio))
        if running is not None:
            running[0].join(timeout)

    def _run(self, book: str, audio: str) -> None:
        # Stays set if anything escapes the handlers below, so the pair ends failed.
        reason: Optional[str] = "alignment build stopped unexpectedly"
        try:
            self._build(book, audio)
            reason = None
        except subprocess.TimeoutExpired:
            reason = f"whisper-cli timed out after {self._timeout_seconds:.0f}s"
        except Exception as error:
            reason = str(error) or type(error).__name__
        finally:
            with self._lock:
                del self._running[(book, audio)]
                if reason is not None:
                    self._failures[(book, audio)] = reason

    def _build(self, book: str, audio: str) -> None:
        book_path = self._vault_root / book
        audio_path = self._vault_root / audio
        markdown = book_path.read_text(encoding="utf-8")
        text_fingerprint = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
        audio_fingerprint = _file_fingerprint(audio_path)
        # Probe first: an incompatible whisper-cli fails here, before a full transcription.
        engine_version = whisper_cli_version(str(self._whisper_cli))

        words = run_whisper_cli(
            self._whisper_cli,
            self._model,
            audio_path,
            timeout_seconds=self._timeout_seconds,
        )
        result = build_alignment(
            markdown,
            audio_path,
            words,
            engine="whisper.cpp",
            engine_version=engine_version,
        )

        if (
            _book_text_fingerprint(book_path) != text_fingerprint
            or _file_fingerprint(audio_path) != audio_fingerprint
        ):
            raise RuntimeError("sources changed during alignment")

        filename = sidecar_filename(text_fingerprint, audio_fingerprint)
        save_sidecar(self._alignment_root / filename, result.sidecar)
        record_sidecar(self._alignment_root, book, audio, filename)
