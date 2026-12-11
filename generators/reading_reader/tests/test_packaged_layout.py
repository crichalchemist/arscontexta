import shutil
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from generators.reading_reader.dependencies import (
    check_dependencies,
    execute_approved_setup,
)

class PackagedReaderTests(unittest.TestCase):
    def test_missing_optional_dependency_keeps_manual_mode_without_installing(self):
        with (
            patch(
                "generators.reading_reader.dependencies.shutil.which",
                return_value=None,
            ),
            patch("generators.reading_reader.dependencies.subprocess.run") as run,
        ):
            report = check_dependencies(path="/empty")

        calls = []
        result = execute_approved_setup(
            report,
            approved_dependencies=(),
            approve_model_download=False,
            install_root=Path("/isolated/reader/.venv"),
            model_cache=Path("/isolated/reader/models"),
            installer=lambda dependency, root: calls.append((dependency, root)),
            downloader=lambda model, cache: calls.append((model, cache)),
        )

        self.assertEqual(report.dependencies[0].state, "missing")
        self.assertFalse(result.automatic_alignment_available)
        self.assertTrue(result.manual_mode_available)
        self.assertEqual(calls, [])
        run.assert_not_called()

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
            for launcher in ("launch.sh", "launch.cmd"):
                shutil.copy2(source / launcher, operational_root / launcher)
            self.assertTrue((operational_root / "manifest.yaml").is_file())
            self.assertTrue((package_root / "static" / "index.html").is_file())
            self.assertTrue((operational_root / "launch.sh").is_file())
            self.assertTrue((operational_root / "launch.cmd").is_file())
            result = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-c",
                    (
                        "import sys; "
                        f"sys.path.insert(0, {str(operational_root)!r}); "
                        "import reader.alignment, reader.contracts, "
                        "reader.dependencies, reader.server, reader.session; "
                        "assert not any(name == 'generators' or "
                        "name.startswith('generators.') for name in sys.modules)"
                    ),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

            isolated_python = operational_root / ".venv" / "bin" / "python"
            isolated_python.parent.mkdir(parents=True)
            isolated_python.write_text(
                "#!/bin/sh\nprintf '%s\\n' \"$PWD\"\nprintf '%s\\n' \"$*\"\n",
                encoding="utf-8",
            )
            isolated_python.chmod(0o755)
            launch_result = subprocess.run(
                ["sh", str(operational_root / "launch.sh")],
                cwd=source.parents[1],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(launch_result.returncode, 0, launch_result.stderr)
            self.assertEqual(launch_result.stdout.splitlines()[0], str(operational_root))
            self.assertIn("-m reader.server", launch_result.stdout)
        finally:
            shutil.rmtree(generated_root)


if __name__ == "__main__":
    unittest.main()
