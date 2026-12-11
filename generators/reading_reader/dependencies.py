"""Model-independent dependency checks for the local reading helper."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
import re
import shutil
import subprocess
import urllib.request
from pathlib import Path
from typing import Literal, Optional, Tuple


_VERSION_RE = re.compile(r"(?<!\d)(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)")
_CHUNK_BYTES = 1024 * 1024
DependencyState = Literal["compatible", "missing", "incompatible", "error"]


@dataclass(frozen=True)
class DependencySpec:
    name: str
    executable: str
    minimum_version: str
    required_for: str


@dataclass(frozen=True)
class ModelSpec:
    name: str
    filename: str
    provider: str
    url: str
    license: str
    expected_size_bytes: int
    sha256: str


@dataclass(frozen=True)
class DependencyStatus:
    name: str
    state: DependencyState
    reason: str
    path: Optional[str] = None
    version: Optional[str] = None


@dataclass(frozen=True)
class PreflightReport:
    dependencies: Tuple[DependencyStatus, ...]
    model: ModelSpec
    manual_mode_available: bool = True
    model_path: Optional[str] = None

    @property
    def can_build_alignment(self) -> bool:
        return self.model_path is not None and all(
            item.state == "compatible" for item in self.dependencies
        )


DEPENDENCY_SPECS = (
    DependencySpec(
        name="whisper-cli",
        executable="whisper-cli",
        minimum_version="1.9.5",
        required_for="building alignment",
    ),
)

MODEL_SPEC = ModelSpec(
    name="base.en",
    filename="ggml-base.en.bin",
    provider="ggerganov/whisper.cpp",
    url="https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin",
    license="MIT",
    expected_size_bytes=147964211,
    sha256="a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002",
)

def _version_numbers(version: str) -> Tuple[int, int, int]:
    match = _VERSION_RE.search(version)
    if match is None:
        raise ValueError(f"unrecognized version string: {version!r}")
    numeric = match.group(1).split("-", 1)[0].split("+", 1)[0]
    major, minor, patch = numeric.split(".")
    return int(major), int(minor), int(patch)


def _status_for(spec: DependencySpec, path: Optional[str]) -> DependencyStatus:
    if path is None:
        return DependencyStatus(
            name=spec.name,
            state="missing",
            reason=f"{spec.executable} was not found on PATH",
        )

    try:
        result = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        return DependencyStatus(
            name=spec.name,
            state="error",
            reason=f"{spec.executable} version check timed out after 10 seconds",
            path=path,
        )
    except OSError as error:
        return DependencyStatus(
            name=spec.name,
            state="error",
            reason=f"{spec.executable} could not be executed: {error}",
            path=path,
        )

    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        reason = detail or f"version check exited with status {result.returncode}"
        return DependencyStatus(
            name=spec.name,
            state="error",
            reason=reason,
            path=path,
        )

    version_output = f"{result.stdout}\n{result.stderr}"
    match = _VERSION_RE.search(version_output)
    if match is None:
        return DependencyStatus(
            name=spec.name,
            state="error",
            reason="version output did not contain a semantic version",
            path=path,
        )

    version = match.group(1)
    try:
        compatible = _version_numbers(version) >= _version_numbers(spec.minimum_version)
    except ValueError as error:
        return DependencyStatus(
            name=spec.name,
            state="error",
            reason=str(error),
            path=path,
            version=version,
        )

    if not compatible:
        return DependencyStatus(
            name=spec.name,
            state="incompatible",
            reason=(
                f"{spec.executable} {version} is older than "
                f"the required {spec.minimum_version}"
            ),
            path=path,
            version=version,
        )

    return DependencyStatus(
        name=spec.name,
        state="compatible",
        reason=f"{spec.executable} {version} satisfies the minimum version",
        path=path,
        version=version,
    )


def whisper_cli_version(executable: str) -> str:
    """Return the version of a compatible whisper-cli, or raise with the reason it is not one."""
    spec = next(item for item in DEPENDENCY_SPECS if item.name == "whisper-cli")
    status = _status_for(spec, executable)
    if status.state != "compatible" or status.version is None:
        raise RuntimeError(status.reason)
    return status.version


def _verification_failure(path: Path) -> Optional[str]:
    """Return which check a model file fails ("size" or "sha256"), or None if it is intact."""
    if path.stat().st_size != MODEL_SPEC.expected_size_bytes:
        return "size"
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK_BYTES), b""):
            digest.update(chunk)
    if digest.hexdigest() != MODEL_SPEC.sha256:
        return "sha256"
    return None


def check_dependencies(
    path: Optional[str] = None, *, model_cache: Optional[Path] = None
) -> PreflightReport:
    """Inspect PATH and the model cache without installing or downloading anything."""
    statuses = tuple(
        _status_for(spec, shutil.which(spec.executable, path=path))
        for spec in DEPENDENCY_SPECS
    )
    model_path = None
    if model_cache is not None:
        candidate = model_cache / MODEL_SPEC.filename
        if candidate.is_file() and _verification_failure(candidate) is None:
            model_path = str(candidate)
    return PreflightReport(
        dependencies=statuses,
        model=MODEL_SPEC,
        model_path=model_path,
    )


def download_model(model_cache: Path, *, opener=urllib.request.urlopen) -> Path:
    """Download the model, verify its size and SHA-256, and install it atomically."""
    model_cache.mkdir(parents=True, exist_ok=True)
    target = model_cache / MODEL_SPEC.filename
    part = model_cache / (MODEL_SPEC.filename + ".part")
    if part.exists():
        part.unlink()
    try:
        response = opener(MODEL_SPEC.url)
        try:
            with open(part, "wb") as handle:
                while True:
                    chunk = response.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    handle.write(chunk)
        finally:
            response.close()
        failure = _verification_failure(part)
        if failure is not None:
            raise RuntimeError(
                f"downloaded model failed the {failure} check; nothing was installed"
            )
        os.replace(part, target)
    except BaseException:
        if part.exists():
            part.unlink()
        raise
    return target
