import dataclasses
import hashlib
import io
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
    download_model,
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
        self.assertFalse(report.can_build_alignment)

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
        self.assertFalse(report.can_build_alignment)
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
        self.assertFalse(report.can_build_alignment)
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
        self.assertEqual(report.model.expected_size_bytes, 147964211)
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


GOOD_BODY = b"0123456789abcdef"
SMALL_SPEC = dataclasses.replace(
    MODEL_SPEC,
    expected_size_bytes=len(GOOD_BODY),
    sha256=hashlib.sha256(GOOD_BODY).hexdigest(),
)


class FakeResponse(io.BytesIO):
    """A urlopen result; `fail_after` raises mid-stream to model a dropped connection."""

    def __init__(self, body, fail_after=None):
        super().__init__(body)
        self.fail_after = fail_after

    def read(self, size=-1):
        if self.fail_after is not None and self.tell() >= self.fail_after:
            raise OSError("connection reset")
        return super().read(size)


class VerifiedModelDownloadTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.cache = Path(self.tempdir.name) / "models"
        patcher = patch("generators.reading_reader.dependencies.MODEL_SPEC", SMALL_SPEC)
        patcher.start()
        self.addCleanup(patcher.stop)

    def opener_for(self, body, **kwargs):
        response = FakeResponse(body, **kwargs)
        self.response = response
        return Mock(return_value=response)

    def test_download_rejects_wrong_size_or_checksum(self):
        cases = (
            ("size", b"<html>rate limited</html>"),
            ("sha256", b"fedcba9876543210"),
        )
        for label, body in cases:
            with self.subTest(label):
                with self.assertRaisesRegex(RuntimeError, label):
                    download_model(self.cache, opener=self.opener_for(body))
                self.assertEqual(list(self.cache.iterdir()), [])
                self.assertTrue(self.response.closed)

        with self.subTest("stale part file"):
            self.cache.mkdir(exist_ok=True)
            part = self.cache / (SMALL_SPEC.filename + ".part")
            part.write_bytes(b"left over from an earlier attempt")
            with self.assertRaisesRegex(RuntimeError, "size"):
                download_model(self.cache, opener=self.opener_for(b"short"))
            self.assertEqual(list(self.cache.iterdir()), [])

    def test_download_leaves_nothing_when_the_connection_drops(self):
        opener = self.opener_for(GOOD_BODY, fail_after=4)
        with self.assertRaises(OSError):
            download_model(self.cache, opener=opener)
        self.assertEqual(list(self.cache.iterdir()), [])
        self.assertTrue(self.response.closed)

    def test_download_writes_verified_model(self):
        opener = self.opener_for(GOOD_BODY)
        path = download_model(self.cache, opener=opener)
        self.assertEqual(path, self.cache / SMALL_SPEC.filename)
        self.assertEqual(path.read_bytes(), GOOD_BODY)
        self.assertEqual([item.name for item in self.cache.iterdir()], [SMALL_SPEC.filename])
        opener.assert_called_once()
        self.assertEqual(opener.call_args[0][0], SMALL_SPEC.url)

    def test_preflight_reports_present_model_only_when_verified(self):
        self.cache.mkdir()
        target = self.cache / SMALL_SPEC.filename
        target.write_bytes(b"fedcba9876543210")
        with patch("generators.reading_reader.dependencies.shutil.which", return_value=None):
            self.assertIsNone(check_dependencies(model_cache=self.cache).model_path)
            target.write_bytes(GOOD_BODY)
            self.assertEqual(
                check_dependencies(model_cache=self.cache).model_path, str(target)
            )
            self.assertIsNone(check_dependencies().model_path)

    def test_declining_model_download_has_no_side_effect(self):
        opener = Mock()
        with patch("generators.reading_reader.dependencies.shutil.which", return_value=None):
            with patch("generators.reading_reader.dependencies.urllib.request.urlopen", opener):
                check_dependencies(model_cache=self.cache)
        opener.assert_not_called()
        self.assertFalse(self.cache.exists())


if __name__ == "__main__":
    unittest.main()
