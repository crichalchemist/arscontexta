"""Model-independent dependency checks for the local reading helper."""

from __future__ import annotations

from dataclasses import dataclass
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Iterable, Literal, Optional, Tuple


_VERSION_RE = re.compile(r"(?<!\d)(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)")
DependencyState = Literal["compatible", "missing", "incompatible", "error"]


@dataclass(frozen=True)
class DependencySpec:
    name: str
    executable: str
    minimum_version: str
    required_for: str
    install_method: str


@dataclass(frozen=True)
class ModelSpec:
    name: str
    filename: str
    provider: str
    url: str
    license: str
    expected_size_bytes: int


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
    def automatic_alignment_available(self) -> bool:
        return self.model_path is not None and all(
            item.state == "compatible" for item in self.dependencies
        )


DEPENDENCY_SPECS = (
    DependencySpec(
        name="whisper-cli",
        executable="whisper-cli",
        minimum_version="1.9.6",
        required_for="automatic alignment",
        install_method="build whisper.cpp in the isolated reader environment",
    ),
)

MODEL_SPEC = ModelSpec(
    name="base.en",
    filename="ggml-base.en.bin",
    provider="ggerganov/whisper.cpp",
    url="https://huggingface.co/ggerganov/whisper.cpp",
    license="MIT",
    expected_size_bytes=142 * 1024 * 1024,
)

Installer = Callable[[DependencySpec, Path], None]
Downloader = Callable[[ModelSpec, Path], None]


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
    """Return the version whisper-cli reports, or raise with the reason it could not be read."""
    spec = next(item for item in DEPENDENCY_SPECS if item.name == "whisper-cli")
    status = _status_for(spec, executable)
    if status.version is None:
        raise RuntimeError(status.reason)
    return status.version


def check_dependencies(path: Optional[str] = None) -> PreflightReport:
    """Inspect PATH and version output without installing or downloading anything."""
    statuses = tuple(
        _status_for(spec, shutil.which(spec.executable, path=path))
        for spec in DEPENDENCY_SPECS
    )
    return PreflightReport(
        dependencies=statuses,
        model=MODEL_SPEC,
    )


def execute_approved_setup(
    report: PreflightReport,
    *,
    approved_dependencies: Iterable[str],
    approve_model_download: bool,
    install_root: Path,
    model_cache: Path,
    installer: Installer,
    downloader: Downloader,
) -> PreflightReport:
    """Run only explicitly approved actions, then recheck installed executables."""
    approved_names = frozenset(approved_dependencies)
    specs_by_name = {spec.name: spec for spec in DEPENDENCY_SPECS}
    unknown_names = approved_names - specs_by_name.keys()
    if unknown_names:
        raise ValueError(
            "approval contains dependencies absent from the manifest: "
            + ", ".join(sorted(unknown_names))
        )

    statuses_by_name = {status.name: status for status in report.dependencies}
    install_needed = False
    installed_names: list[str] = []
    for name in sorted(approved_names):
        status = statuses_by_name.get(name)
        if status is None:
            raise ValueError(f"{name} is absent from the preflight report")
        if status.state == "compatible":
            continue
        if status.state not in {"missing", "incompatible"}:
            raise RuntimeError(f"cannot install {name}: {status.reason}")
        if not install_root.is_absolute():
            raise ValueError("install_root must be an absolute isolated path")
        installer(specs_by_name[name], install_root)
        install_needed = True
        installed_names.append(name)

    if install_needed:
        executable_path = os.pathsep.join(
            (str(install_root / "bin"), os.environ.get("PATH", ""))
        )
        verified = check_dependencies(path=executable_path)
        verified_by_name = {
            status.name: status for status in verified.dependencies
        }
        failures: list[str] = []
        for name in installed_names:
            status = verified_by_name.get(name)
            if status is None:
                failures.append(f"{name}: missing from post-install verification")
            elif status.state != "compatible":
                failures.append(f"{name}: {status.reason}")
        if failures:
            raise RuntimeError(
                "installed dependencies failed validation: " + "; ".join(failures)
            )
        report_statuses = tuple(
            verified_by_name.get(status.name, status)
            for status in report.dependencies
        )
        report = PreflightReport(
            dependencies=report_statuses,
            model=report.model,
            manual_mode_available=report.manual_mode_available,
            model_path=report.model_path,
        )

    if approve_model_download:
        if not model_cache.is_absolute():
            raise ValueError("model_cache must be an absolute isolated path")
        downloader(MODEL_SPEC, model_cache)
        model_file = model_cache / MODEL_SPEC.filename
        if not model_file.is_file():
            raise RuntimeError(
                f"model download did not produce the expected file: {model_file}"
            )
        report = PreflightReport(
            dependencies=report.dependencies,
            model=report.model,
            manual_mode_available=report.manual_mode_available,
            model_path=str(model_file),
        )

    return report
