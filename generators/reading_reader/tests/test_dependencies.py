import os
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from generators.reading_reader.dependencies import (
    DEPENDENCY_SPECS,
    MODEL_SPEC,
    DependencyStatus,
    PreflightReport,
    check_dependencies,
    execute_approved_setup,
)

# Absolute on every OS: a bare "/vault" is drive-relative on Windows, which the
# setup code correctly rejects as not absolute.
READER_ROOT = Path(os.path.abspath("/vault/.reading-reader"))


class DependencyPreflightTests(unittest.TestCase):
    def test_automatic_alignment_requires_a_valid_model(self):
        report = PreflightReport(
            dependencies=(
                DependencyStatus(
                    name="whisper-cli",
                    state="compatible",
                    reason="whisper-cli 1.9.6 satisfies the minimum version",
                    path="/usr/local/bin/whisper-cli",
                    version="1.9.6",
                ),
            ),
            model=MODEL_SPEC,
        )

        self.assertIn("filename", MODEL_SPEC.__dataclass_fields__)
        self.assertFalse(report.automatic_alignment_available)

    def test_approved_model_download_fails_if_expected_file_is_missing(self):
        report = PreflightReport(
            dependencies=(),
            model=MODEL_SPEC,
        )

        with self.assertRaisesRegex(RuntimeError, "model"):
            execute_approved_setup(
                report,
                approved_dependencies=(),
                approve_model_download=True,
                install_root=READER_ROOT / "env",
                model_cache=READER_ROOT / "models",
                installer=Mock(),
                downloader=Mock(),
            )

    def test_detects_compatible_whisper_cli_without_running_installers(self):
        executable = "/isolated/bin/whisper-cli"
        result = subprocess.CompletedProcess(
            args=[executable, "--version"],
            returncode=0,
            stdout="whisper.cpp version: 1.9.6-dev\n",
            stderr="",
        )

        with (
            patch(
                "generators.reading_reader.dependencies.shutil.which",
                return_value=executable,
            ),
            patch(
                "generators.reading_reader.dependencies.subprocess.run",
                return_value=result,
            ) as run,
        ):
            report = check_dependencies(path="/isolated/bin")

        self.assertEqual(len(report.dependencies), 1)
        status = report.dependencies[0]
        self.assertEqual(status.state, "compatible")
        self.assertEqual(status.version, "1.9.6-dev")
        self.assertEqual(status.path, executable)
        self.assertFalse(report.automatic_alignment_available)
        run.assert_called_once_with(
            [executable, "--version"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )

    def test_missing_whisper_cli_keeps_manual_mode_available(self):
        with (
            patch(
                "generators.reading_reader.dependencies.shutil.which",
                return_value=None,
            ),
            patch(
                "generators.reading_reader.dependencies.subprocess.run"
            ) as run,
        ):
            report = check_dependencies(path="/empty")

        self.assertEqual(report.dependencies[0].state, "missing")
        self.assertTrue(report.manual_mode_available)
        self.assertFalse(report.automatic_alignment_available)
        run.assert_not_called()

    def test_reports_incompatible_version_and_model_metadata(self):
        executable = "/usr/local/bin/whisper-cli"
        result = subprocess.CompletedProcess(
            args=[executable, "--version"],
            returncode=0,
            stdout="whisper.cpp version: 1.8.0\n",
            stderr="",
        )

        with (
            patch(
                "generators.reading_reader.dependencies.shutil.which",
                return_value=executable,
            ),
            patch(
                "generators.reading_reader.dependencies.subprocess.run",
                return_value=result,
            ),
        ):
            report = check_dependencies(path="/usr/local/bin")

        self.assertEqual(report.dependencies[0].state, "incompatible")
        self.assertEqual(report.model, MODEL_SPEC)
        self.assertEqual(report.model.provider, "ggerganov/whisper.cpp")
        self.assertEqual(report.model.license, "MIT")
        self.assertEqual(report.model.expected_size_bytes, 142 * 1024 * 1024)
        self.assertEqual(DEPENDENCY_SPECS[0].name, "whisper-cli")

    def test_version_probe_failures_are_reported(self):
        executable = "/usr/local/bin/whisper-cli"

        with (
            patch(
                "generators.reading_reader.dependencies.shutil.which",
                return_value=executable,
            ),
            patch(
                "generators.reading_reader.dependencies.subprocess.run",
                side_effect=subprocess.TimeoutExpired(
                    cmd=[executable, "--version"], timeout=10
                ),
            ),
        ):
            report = check_dependencies(path="/usr/local/bin")

        self.assertEqual(report.dependencies[0].state, "error")
        self.assertIn("timed out", report.dependencies[0].reason)

    def test_declining_install_and_model_download_has_no_side_effects(self):
        report = PreflightReport(
            dependencies=(
                DependencyStatus(
                    name="whisper-cli",
                    state="missing",
                    reason="whisper-cli was not found on PATH",
                ),
            ),
            model=MODEL_SPEC,
        )
        installer = Mock()
        downloader = Mock()

        result = execute_approved_setup(
            report,
            approved_dependencies=(),
            approve_model_download=False,
            install_root=READER_ROOT / "env",
            model_cache=READER_ROOT / "models",
            installer=installer,
            downloader=downloader,
        )

        self.assertIs(result, report)
        installer.assert_not_called()
        downloader.assert_not_called()

    def test_installs_only_approved_dependencies_and_rechecks_version(self):
        report = PreflightReport(
            dependencies=(
                DependencyStatus(
                    name="whisper-cli",
                    state="missing",
                    reason="whisper-cli was not found on PATH",
                ),
            ),
            model=MODEL_SPEC,
        )
        verified = PreflightReport(
            dependencies=(
                DependencyStatus(
                    name="whisper-cli",
                    state="compatible",
                    reason="whisper-cli 1.9.6 satisfies the minimum version",
                    path="/vault/.reading-reader/env/bin/whisper-cli",
                    version="1.9.6",
                ),
            ),
            model=MODEL_SPEC,
        )
        installer = Mock()
        downloader = Mock()

        with patch(
            "generators.reading_reader.dependencies.check_dependencies",
            return_value=verified,
        ) as recheck:
            result = execute_approved_setup(
                report,
                approved_dependencies=("whisper-cli",),
                approve_model_download=False,
                install_root=READER_ROOT / "env",
                model_cache=READER_ROOT / "models",
                installer=installer,
                downloader=downloader,
            )

        installer.assert_called_once_with(
            DEPENDENCY_SPECS[0], READER_ROOT / "env"
        )
        downloader.assert_not_called()
        recheck.assert_called_once_with(
            path=os.pathsep.join(
                (
                    "/vault/.reading-reader/env/bin",
                    os.environ.get("PATH", ""),
                )
            )
        )
        self.assertEqual(result, verified)

    def test_failed_post_install_version_check_is_reported(self):
        report = PreflightReport(
            dependencies=(
                DependencyStatus(
                    name="whisper-cli",
                    state="missing",
                    reason="whisper-cli was not found on PATH",
                ),
            ),
            model=MODEL_SPEC,
        )
        failed = PreflightReport(
            dependencies=(
                DependencyStatus(
                    name="whisper-cli",
                    state="incompatible",
                    reason="whisper-cli 1.8.0 is older than required 1.9.6",
                ),
            ),
            model=MODEL_SPEC,
        )
        downloader = Mock()

        with patch(
            "generators.reading_reader.dependencies.check_dependencies",
            return_value=failed,
        ):
            with self.assertRaisesRegex(RuntimeError, "failed validation"):
                execute_approved_setup(
                    report,
                    approved_dependencies=("whisper-cli",),
                    approve_model_download=True,
                    install_root=READER_ROOT / "env",
                    model_cache=READER_ROOT / "models",
                    installer=Mock(),
                    downloader=downloader,
                )

        downloader.assert_not_called()

    def test_model_download_uses_separate_approval(self):
        report = PreflightReport(
            dependencies=(
                DependencyStatus(
                    name="whisper-cli",
                    state="compatible",
                    reason="whisper-cli 1.9.6 satisfies the minimum version",
                    path="/usr/local/bin/whisper-cli",
                    version="1.9.6",
                ),
            ),
            model=MODEL_SPEC,
        )
        installer = Mock()
        downloader = Mock(
            side_effect=lambda model, cache: (cache / model.filename).write_bytes(
                b"synthetic model bytes"
            )
        )

        with tempfile.TemporaryDirectory() as directory:
            model_cache = Path(directory).resolve()
            result = execute_approved_setup(
                report,
                approved_dependencies=(),
                approve_model_download=True,
                install_root=READER_ROOT / "env",
                model_cache=model_cache,
                installer=installer,
                downloader=downloader,
            )

            installer.assert_not_called()
            downloader.assert_called_once_with(MODEL_SPEC, model_cache)
            self.assertEqual(
                result.model_path, str(model_cache / MODEL_SPEC.filename)
            )
            self.assertTrue(result.automatic_alignment_available)

    def test_rejects_unlisted_dependency_approval(self):
        report = PreflightReport(
            dependencies=(),
            model=MODEL_SPEC,
        )

        with self.assertRaises(ValueError):
            execute_approved_setup(
                report,
                approved_dependencies=("unknown-tool",),
                approve_model_download=False,
                install_root=READER_ROOT / "env",
                model_cache=READER_ROOT / "models",
                installer=Mock(),
                downloader=Mock(),
            )


if __name__ == "__main__":
    unittest.main()
