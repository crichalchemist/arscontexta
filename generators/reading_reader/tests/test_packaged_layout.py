import os
import shutil
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from generators.reading_reader.dependencies import check_dependencies

class PackagedReaderTests(unittest.TestCase):
    def test_missing_optional_dependency_keeps_manual_mode(self):
        with (
            patch(
                "generators.reading_reader.dependencies.shutil.which",
                return_value=None,
            ),
            patch("generators.reading_reader.dependencies.subprocess.run") as run,
        ):
            report = check_dependencies(path="/empty")

        self.assertEqual(report.dependencies[0].state, "missing")
        self.assertFalse(report.can_build_alignment)
        self.assertTrue(report.manual_mode_available)
        run.assert_not_called()

    def test_capture_server_loads_without_optional_pyyaml(self):
        # Setup promises manual capture when the user declines PyYAML; only the
        # review-and-queue command may need it.
        repository_root = Path(__file__).resolve().parents[3]
        program = (
            "import sys\n"
            "class BlockYaml:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'yaml' or name.startswith('yaml.'):\n"
            "            raise ModuleNotFoundError(\"No module named 'yaml'\", name='yaml')\n"
            "        return None\n"
            "sys.meta_path.insert(0, BlockYaml())\n"
            f"sys.path.insert(0, {str(repository_root)!r})\n"
            "import generators.reading_reader.alignment\n"
            "import generators.reading_reader.contracts\n"
            "import generators.reading_reader.dependencies\n"
            "import generators.reading_reader.server\n"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-c", program],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_copied_reader_imports_without_generator_repository(self):
        source = Path(__file__).resolve().parents[1]
        generated_root = Path(__file__).resolve().parent / "_generated-layout"
        self.assertFalse(generated_root.exists(), "generated-layout fixture is already present")
        operational_root = generated_root / "ops" / "reading-reader"
        operational_root.mkdir(parents=True)
        package_root = operational_root / "reader"
        try:
            shutil.copytree(
                source,
                package_root,
                ignore=shutil.ignore_patterns(
                    "__pycache__", "tests", "manifest.yaml", "launch.*"
                ),
            )
            shutil.copy2(source / "manifest.yaml", operational_root / "manifest.yaml")
            shutil.copy2(source / "launch.sh", operational_root / "launch.sh")
            self.assertTrue((operational_root / "manifest.yaml").is_file())
            self.assertTrue((package_root / "static" / "index.html").is_file())
            self.assertTrue((operational_root / "launch.sh").is_file())
            result = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-c",
                    (
                        "import sys; "
                        f"sys.path.insert(0, {str(operational_root)!r}); "
                        "import reader.alignment, reader.build_jobs, reader.contracts, "
                        "reader.dependencies, reader.server, reader.session, "
                        "reader.sidecar_index; "
                        "assert not any(name == 'generators' or "
                        "name.startswith('generators.') for name in sys.modules)"
                    ),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

            if os.name == "nt":
                self.skipTest("imports verified; launch.sh is POSIX-only")
            # The fake interpreter prints its working directory, then one argument per line.
            isolated_python = operational_root / ".venv" / "bin" / "python"
            isolated_python.parent.mkdir(parents=True)
            isolated_python.write_text(
                "#!/bin/sh\nprintf '%s\\n' \"$PWD\" \"$@\"\n",
                encoding="utf-8",
            )
            isolated_python.chmod(0o755)
            fake_whisper = generated_root / "bin" / "whisper-cli"
            fake_whisper.parent.mkdir()
            fake_whisper.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_whisper.chmod(0o755)
            model_file = str(
                generated_root / "ops" / "reading-reader" / "models"
                / "ggml-base.en.bin"
            )

            def launch(path):
                return subprocess.run(
                    ["sh", str(operational_root / "launch.sh")],
                    cwd=source.parents[1],
                    env={**os.environ, "PATH": path},
                    check=False,
                    capture_output=True,
                    text=True,
                )

            with_whisper = launch(f"{fake_whisper.parent}{os.pathsep}/usr/bin:/bin")
            self.assertEqual(with_whisper.returncode, 0, with_whisper.stderr)
            lines = with_whisper.stdout.splitlines()
            self.assertEqual(lines[0], str(operational_root))
            self.assertEqual(lines[1:3], ["-m", "reader.server"])
            self.assertEqual(
                lines[lines.index("--whisper-cli") + 1], str(fake_whisper)
            )
            self.assertEqual(lines[lines.index("--model-file") + 1], model_file)

            # A reader without whisper-cli still starts; the server refuses builds.
            bare_path = "/usr/bin:/bin"
            self.assertIsNone(
                shutil.which("whisper-cli", path=bare_path),
                "this machine has whisper-cli in /usr/bin or /bin",
            )
            without_whisper = launch(bare_path)
            self.assertEqual(without_whisper.returncode, 0, without_whisper.stderr)
            lines = without_whisper.stdout.splitlines()
            self.assertNotIn("--whisper-cli", lines)
            self.assertEqual(lines[lines.index("--model-file") + 1], model_file)
        finally:
            shutil.rmtree(generated_root)


if __name__ == "__main__":
    unittest.main()
