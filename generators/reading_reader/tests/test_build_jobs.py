import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from generators.reading_reader import server
from generators.reading_reader.alignment import load_sidecar, sidecar_filename
from generators.reading_reader.build_jobs import (
    BuildJobs,
    _book_text_fingerprint,
    _file_fingerprint,
)
from generators.reading_reader.sidecar_index import recorded_sidecar

BOOK = "books/fox.md"
AUDIO = "audio/fox.mp3"
# Written with CRLF line endings so the text fingerprint must normalize newlines
# exactly as the server's status route does.
BOOK_BYTES = b"# Opening\r\n\r\nThe quiet fox crossed the garden wall.\r\n"
BOOK_WORDS = ("The", "quiet", "fox", "crossed", "the", "garden", "wall.")

WHISPER_JSON = json.dumps(
    {
        "transcription": [
            {
                "tokens": [
                    {
                        "text": f" {word}",
                        "offsets": {"from": index * 300, "to": index * 300 + 250},
                        "p": 0.99,
                    }
                    for index, word in enumerate(BOOK_WORDS)
                ]
                + [{"text": "[_EOT_]"}]
            }
        ]
    }
)

FAKE_WHISPER_CLI = f"""#!/bin/sh
if [ "$1" = "--version" ]; then
  echo "whisper.cpp version: ${{FAKE_VERSION:-1.9.6}}"
  exit 0
fi
if [ -n "$FAKE_COUNTER" ]; then
  echo run >> "$FAKE_COUNTER"
fi
case "$FAKE_MODE" in
  fail)
    echo boom >&2
    exit 3
    ;;
  hang)
    exec sleep 30
    ;;
  mutate)
    echo "An appended line." >> "$FAKE_BOOK"
    ;;
esac
output=""
while [ $# -gt 0 ]; do
  if [ "$1" = "--output-file" ]; then
    output="$2"
    shift
  fi
  shift
done
cat > "$output.json" <<'EOF'
{WHISPER_JSON}
EOF
"""


class _EscapingError(BaseException):
    """Not an Exception, so it escapes the job's ordinary error mapping."""


@unittest.skipIf(os.name == "nt", "POSIX shell fixture")
class BuildJobsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.root = root
        self.vault_root = root / "vault"
        self.book_path = self.vault_root / BOOK
        self.audio_path = self.vault_root / AUDIO
        self.book_path.parent.mkdir(parents=True)
        self.audio_path.parent.mkdir(parents=True)
        self.book_path.write_bytes(BOOK_BYTES)
        self.audio_path.write_bytes(b"synthetic audio fixture")
        self.alignment_root = root / "alignments"
        self.alignment_root.mkdir()
        self.whisper_cli = root / "whisper-cli"
        self.whisper_cli.write_text(FAKE_WHISPER_CLI, encoding="utf-8")
        self.whisper_cli.chmod(0o755)
        self.model = root / "ggml-base.en.bin"
        self.model.write_bytes(b"synthetic model fixture")
        self.counter = root / "counter.txt"

    def jobs(self, timeout_seconds=10.0):
        return BuildJobs(
            self.vault_root,
            self.alignment_root,
            self.whisper_cli,
            self.model,
            timeout_seconds,
        )

    def fake_env(self, mode="", version="1.9.6"):
        return patch.dict(
            os.environ,
            {
                "FAKE_MODE": mode,
                "FAKE_VERSION": version,
                "FAKE_BOOK": str(self.book_path),
                "FAKE_COUNTER": str(self.counter),
            },
        )

    def test_build_publishes_current_sidecar_and_records_it(self):
        jobs = self.jobs()
        with self.fake_env():
            self.assertEqual(jobs.start(BOOK, AUDIO), "started")
            jobs.wait(BOOK, AUDIO, timeout=10)

        self.assertEqual(jobs.state(BOOK, AUDIO), {"status": "idle"})
        # The status route looks the sidecar up by the server's own fingerprints.
        expected_name = sidecar_filename(
            server._book_text_fingerprint(self.book_path),
            server._file_fingerprint(self.audio_path),
        )
        sidecar = load_sidecar(self.alignment_root / expected_name)
        self.assertEqual(sidecar.engine, "whisper.cpp")
        self.assertEqual(sidecar.engine_version, "1.9.6")
        self.assertEqual(len(sidecar.anchors), len(BOOK_WORDS))
        self.assertEqual(
            recorded_sidecar(self.alignment_root, BOOK, AUDIO), expected_name
        )

    def test_job_fingerprints_match_the_status_route_for_a_crlf_book(self):
        self.assertIn(b"\r\n", self.book_path.read_bytes())
        self.assertEqual(
            _book_text_fingerprint(self.book_path),
            server._book_text_fingerprint(self.book_path),
        )
        self.assertEqual(
            _file_fingerprint(self.audio_path),
            server._file_fingerprint(self.audio_path),
        )

    def test_second_start_while_running_runs_one_build(self):
        jobs = self.jobs(timeout_seconds=2)
        with self.fake_env("hang"):
            self.assertEqual(jobs.start(BOOK, AUDIO), "started")
            self.assertEqual(jobs.start(BOOK, AUDIO), "already-running")
            state = jobs.state(BOOK, AUDIO)
            jobs.wait(BOOK, AUDIO, timeout=10)

        self.assertEqual(state["status"], "building")
        self.assertIsInstance(state["elapsed_seconds"], float)
        self.assertEqual(self.counter.read_text(encoding="utf-8").splitlines(), ["run"])

    def test_failing_whisper_cli_reports_its_error(self):
        jobs = self.jobs()
        with self.fake_env("fail"):
            jobs.start(BOOK, AUDIO)
            jobs.wait(BOOK, AUDIO, timeout=10)

        state = jobs.state(BOOK, AUDIO)
        self.assertEqual(state["status"], "failed")
        self.assertIn("boom", state["reason"])
        self.assertEqual(list(self.alignment_root.iterdir()), [])

    def test_whisper_cli_below_the_minimum_fails_before_transcribing(self):
        jobs = self.jobs()
        with self.fake_env(version="1.9.4"):
            jobs.start(BOOK, AUDIO)
            jobs.wait(BOOK, AUDIO, timeout=10)

        state = jobs.state(BOOK, AUDIO)
        self.assertEqual(state["status"], "failed")
        self.assertIn("1.9.4", state["reason"])
        self.assertIn("1.9.5", state["reason"])
        self.assertFalse(self.counter.exists())
        self.assertEqual(list(self.alignment_root.iterdir()), [])

    def test_restart_after_failure_clears_the_failure(self):
        jobs = self.jobs()
        with self.fake_env("fail"):
            jobs.start(BOOK, AUDIO)
            jobs.wait(BOOK, AUDIO, timeout=10)
        self.assertEqual(jobs.state(BOOK, AUDIO)["status"], "failed")

        with self.fake_env():
            self.assertEqual(jobs.start(BOOK, AUDIO), "started")
            jobs.wait(BOOK, AUDIO, timeout=10)

        self.assertEqual(jobs.state(BOOK, AUDIO), {"status": "idle"})

    def test_hung_whisper_cli_fails_with_timeout(self):
        jobs = self.jobs(timeout_seconds=1)
        with self.fake_env("hang"):
            jobs.start(BOOK, AUDIO)
            jobs.wait(BOOK, AUDIO, timeout=10)

        state = jobs.state(BOOK, AUDIO)
        self.assertEqual(state["status"], "failed")
        self.assertIn("timed out after 1s", state["reason"])
        self.assertEqual(list(self.alignment_root.iterdir()), [])

    def test_build_discards_result_when_sources_change_mid_build(self):
        jobs = self.jobs()
        with self.fake_env("mutate"):
            jobs.start(BOOK, AUDIO)
            jobs.wait(BOOK, AUDIO, timeout=10)

        self.assertEqual(
            jobs.state(BOOK, AUDIO),
            {"status": "failed", "reason": "sources changed during alignment"},
        )
        self.assertEqual(list(self.alignment_root.iterdir()), [])

    def test_job_never_stays_building_after_an_escaping_error(self):
        jobs = self.jobs()
        with self.fake_env(), patch(
            "generators.reading_reader.build_jobs.build_alignment",
            side_effect=_EscapingError("escaped"),
        ), patch("threading.excepthook") as excepthook:
            jobs.start(BOOK, AUDIO)
            jobs.wait(BOOK, AUDIO, timeout=10)

        state = jobs.state(BOOK, AUDIO)
        self.assertEqual(state["status"], "failed")
        self.assertTrue(state["reason"])
        # The escaping error still reaches the thread's excepthook; it is not swallowed.
        self.assertIs(excepthook.call_args[0][0].exc_type, _EscapingError)
        with self.fake_env():
            self.assertEqual(jobs.start(BOOK, AUDIO), "started")
            jobs.wait(BOOK, AUDIO, timeout=10)
        self.assertEqual(jobs.state(BOOK, AUDIO), {"status": "idle"})

    def test_unknown_pair_is_idle(self):
        self.assertEqual(self.jobs().state(BOOK, AUDIO), {"status": "idle"})


if __name__ == "__main__":
    unittest.main()
