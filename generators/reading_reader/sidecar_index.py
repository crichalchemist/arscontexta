"""Index of which sidecar file was last built for a book and audio pair."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Dict, Optional

_LOCK = threading.Lock()


def _read(alignment_root: Path) -> Dict[str, Dict[str, str]]:
    try:
        payload = json.loads((Path(alignment_root) / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return {
        book: audios
        for book, audios in payload.items()
        if isinstance(audios, dict)
    }


def recorded_sidecar(alignment_root: Path, book: str, audio: str) -> Optional[str]:
    with _LOCK:
        filename = _read(alignment_root).get(book, {}).get(audio)
    return filename if isinstance(filename, str) else None


def record_sidecar(alignment_root: Path, book: str, audio: str, filename: str) -> None:
    destination = Path(alignment_root) / "index.json"
    with _LOCK:
        index = _read(alignment_root)
        index.setdefault(book, {})[audio] = filename
        temporary_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=destination.parent,
                prefix=".index.json.",
                suffix=".tmp",
                delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)
                json.dump(index, temporary, ensure_ascii=False, indent=2, sort_keys=True)
                temporary.write("\n")
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_path, destination)
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()
