import contextlib
import inspect
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from generators.reading_reader import alignment as alignment_module
from generators.reading_reader import server as server_module
from generators.reading_reader.alignment import (
    TranscriptWord,
    build_alignment,
    save_sidecar,
    sidecar_filename,
)
from generators.reading_reader.dependencies import MODEL_SPEC
from generators.reading_reader.server import create_server
from generators.reading_reader.sidecar_index import record_sidecar
# Imported as a module so its test class is not collected a second time here.
from generators.reading_reader.tests import test_build_jobs as build_fixtures


class ReadingReaderServerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        temporary_root = Path(self.temporary.name)
        self.vault = temporary_root / "vault"
        self.vault.mkdir()
        self.books = self.vault / "books"
        self.books.mkdir()
        self.data = self.vault / ".reading-reader"
        self.data.mkdir()
        self.static = self.vault / "reader"
        self.static.mkdir()
        (self.static / "index.html").write_text(
            "<!doctype html><title>Reader fixture</title>", encoding="utf-8"
        )
        self.book_path = self.books / "Book.md"
        self.book_bytes = (
            b"# Chapter\n\nThe quiet river bends east past the old mill"
            b" and the sleeping town.\n"
        )
        self.book_path.write_bytes(self.book_bytes)
        self.audio_path = self.books / "Book.mp3"
        self.audio_bytes = b"synthetic mp3 fixture"
        self.audio_path.write_bytes(self.audio_bytes)
        self.alignment_root = self.data / "alignments"
        self.alignment_root.mkdir()

        self.server, self.token = create_server(
            self.vault,
            self.data,
            self.static,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.temporary.cleanup()

    def status_query(self):
        return urlencode({"book": "books/Book.md", "audio": "books/Book.mp3"})

    def restart_server(self, **options):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.server, self.token = create_server(
            self.vault, self.data, self.static, **options
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"

    def restart_with_aligner(self, *, timeout_seconds=10.0):
        """Serve with the fake whisper-cli and a correctly sized model file."""
        outside = self.vault.parent
        whisper_cli = outside / "whisper-cli"
        whisper_cli.write_text(build_fixtures.FAKE_WHISPER_CLI, encoding="utf-8")
        whisper_cli.chmod(0o755)
        model = outside / "ggml-base.en.bin"
        with model.open("wb") as handle:
            handle.truncate(MODEL_SPEC.expected_size_bytes)
        self.restart_server(
            whisper_cli=whisper_cli,
            model_path=model,
            build_timeout_seconds=timeout_seconds,
        )

    def use_transcribed_book(self):
        """Make the book say exactly what the fake whisper-cli transcribes."""
        self.book_path.write_bytes(build_fixtures.BOOK_BYTES)

    def fake_env(self, mode=""):
        self.counter = self.vault.parent / "whisper-runs"
        return patch.dict(
            os.environ,
            {
                "FAKE_MODE": mode,
                "FAKE_BOOK": str(self.book_path),
                "FAKE_COUNTER": str(self.counter),
            },
        )

    @contextlib.contextmanager
    def held_whisper_cli(self):
        """Hold every transcription until the block exits, then fail it.

        The build stays running for the whole block however slow the runner is,
        and ends at once on exit instead of waiting out a timeout.
        """
        release = threading.Event()
        runs = []

        def held_run(command, **options):
            runs.append(command)
            release.wait(30)
            raise subprocess.CalledProcessError(1, command)

        with patch.object(alignment_module.subprocess, "run", side_effect=held_run):
            try:
                yield runs
            finally:
                release.set()
                self.wait_for_build()

    def request_build(self, *, token, book="books/Book.md", headers=None):
        body = json.dumps({"book": book, "audio": "books/Book.mp3"}).encode("utf-8")
        return self.request(
            "/api/alignment/build", body=body, token=token, headers=headers
        )

    def wait_for_build(self):
        self.server.jobs.wait("books/Book.md", "books/Book.mp3", timeout=10)
        state = self.server.jobs.state("books/Book.md", "books/Book.mp3")
        self.assertNotEqual(state["status"], "building")
        return state

    def build_sidecar(self, *, record=True, min_coverage=0.5):
        markdown = self.book_path.read_text(encoding="utf-8")
        words = [
            TranscriptWord(word, index * 0.5, index * 0.5 + 0.4, 0.95)
            for index, word in enumerate(markdown.replace("#", " ").split()[1:])
        ]
        result = build_alignment(
            markdown,
            self.audio_path,
            words,
            engine="whisper.cpp",
            engine_version="test",
            min_coverage=min_coverage,
        )
        sidecar = result.sidecar
        filename = sidecar_filename(
            sidecar.text_fingerprint, sidecar.audio_fingerprint
        )
        path = self.alignment_root / filename
        save_sidecar(path, sidecar)
        if record:
            record_sidecar(
                self.alignment_root, "books/Book.md", "books/Book.mp3", filename
            )
        return path

    def alignment_status(self):
        status, body, _ = self.request("/api/alignment/status?" + self.status_query())
        self.assertEqual(status, 200)
        return json.loads(body)

    def request(self, path, *, body=None, token=None, headers=None):
        headers = dict(headers or {})
        if body is not None:
            headers["Content-Type"] = "application/json"
        if token is not None:
            headers["X-Reader-Session"] = token
        request = Request(
            self.base_url + path,
            data=body,
            headers=headers,
            method="POST" if body is not None else "GET",
        )
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, response.read(), response.headers
        except HTTPError as error:
            return error.code, error.read(), error.headers

    @staticmethod
    def annotation_payload(**overrides):
        payload = {
            "annotation_id": "thought-1",
            "book_ref": "[[Book]]",
            "audio_path": "books/Book.mp3",
            "session_id": "session-1",
            "body": "This passage reminds me of another idea.",
            "chapter": "Chapter",
            "quote": "A quiet river bends east.",
            "passage_start": 12.5,
            "passage_end": 16.0,
            "capture_position": 14.0,
            "alignment": "automatic",
            "context_before": [],
            "context_after": [],
        }
        payload.update(overrides)
        return payload

    def test_dns_rebinding_page_cannot_read_token_or_save_annotations(self):
        # A hostile page whose hostname rebinds to 127.0.0.1 reaches this port with
        # its own name in Host; it must get neither the write token nor vault data.
        port = self.server.server_address[1]
        foreign = {"Host": f"attacker.example:{port}"}

        status, _, _ = self.request("/api/session", headers=foreign)
        self.assertEqual(status, 403)
        status, _, _ = self.request("/", headers=foreign)
        self.assertEqual(status, 403)
        status, _, _ = self.request(
            "/api/annotations",
            body=json.dumps(self.annotation_payload()).encode("utf-8"),
            token=self.token,
            headers=foreign,
        )
        self.assertEqual(status, 403)
        self.assertEqual(list((self.data / "annotations").glob("*.md")), [])

        for local in (f"127.0.0.1:{port}", f"localhost:{port}"):
            status, body, _ = self.request("/api/session", headers={"Host": local})
            self.assertEqual(status, 200, local)
            self.assertEqual(json.loads(body)["token"], self.token)

    def test_serves_reader_book_audio_and_sidecar_without_mutating_sources(self):
        book_status, book_body, _ = self.request(
            "/api/book?" + urlencode({"path": "books/Book.md"})
        )
        audio_status, audio_body, audio_headers = self.request(
            "/api/audio?" + urlencode({"path": "books/Book.mp3"})
        )
        sidecar_path = self.build_sidecar()
        alignment_status, alignment_body, _ = self.request(
            "/api/alignment?" + self.status_query()
        )
        reader_status, reader_body, _ = self.request("/")

        self.assertEqual(book_status, 200)
        self.assertEqual(json.loads(book_body)["text"], self.book_bytes.decode())
        self.assertEqual(audio_status, 200)
        self.assertEqual(audio_body, self.audio_bytes)
        self.assertEqual(audio_headers.get_content_type(), "audio/mpeg")
        self.assertEqual(audio_headers.get("Accept-Ranges"), "bytes")
        self.assertEqual(alignment_status, 200)
        self.assertEqual(alignment_body, sidecar_path.read_bytes())
        self.assertEqual(reader_status, 200)
        self.assertIn(b"Reader fixture", reader_body)
        self.assertEqual(self.book_path.read_bytes(), self.book_bytes)
        self.assertEqual(self.audio_path.read_bytes(), self.audio_bytes)

    def test_serves_the_reader_typeface_from_its_own_static_folder(self):
        # The page's CSP allows fonts only from 'self', so the reader's typeface must
        # come from this server, as WOFF2, and nothing else under fonts/ is reachable.
        fonts = self.static / "fonts"
        fonts.mkdir()
        roman = b"wOF2-roman-fixture"
        (fonts / "SourceSerif4Variable-Roman.ttf.woff2").write_bytes(roman)
        (fonts / "SourceSerif4Variable-Italic.ttf.woff2").write_bytes(b"wOF2-italic")
        (fonts / "LICENSE.md").write_text("license", encoding="utf-8")

        status, body, headers = self.request("/fonts/SourceSerif4Variable-Roman.ttf.woff2")
        italic_status, _, _ = self.request("/fonts/SourceSerif4Variable-Italic.ttf.woff2")
        license_status, _, _ = self.request("/fonts/LICENSE.md")

        self.assertEqual(status, 200)
        self.assertEqual(body, roman)
        self.assertEqual(headers.get_content_type(), "font/woff2")
        self.assertEqual(italic_status, 200)
        self.assertEqual(license_status, 404)

    def test_serves_bounded_audio_ranges_with_standard_headers(self):
        self.audio_path.write_bytes(bytes(range(100)))
        path = "/api/audio?" + urlencode({"path": "books/Book.mp3"})

        status, body, headers = self.request(path, headers={"Range": "bytes=10-19"})

        self.assertEqual(status, 206)
        self.assertEqual(body, bytes(range(10, 20)))
        self.assertEqual(headers.get("Accept-Ranges"), "bytes")
        self.assertEqual(headers.get("Content-Range"), "bytes 10-19/100")
        self.assertEqual(headers.get("Content-Length"), "10")

        clipped_status, clipped_body, clipped_headers = self.request(
            path, headers={"Range": "bytes=98-150"}
        )
        self.assertEqual(clipped_status, 206)
        self.assertEqual(clipped_body, bytes(range(98, 100)))
        self.assertEqual(clipped_headers.get("Content-Range"), "bytes 98-99/100")

    def test_serves_open_ended_and_suffix_audio_ranges(self):
        self.audio_path.write_bytes(bytes(range(100)))
        path = "/api/audio?" + urlencode({"path": "books/Book.mp3"})

        open_status, open_body, open_headers = self.request(
            path, headers={"Range": "bytes=95-"}
        )
        suffix_status, suffix_body, suffix_headers = self.request(
            path, headers={"Range": "bytes=-5"}
        )

        self.assertEqual(open_status, 206)
        self.assertEqual(open_body, bytes(range(95, 100)))
        self.assertEqual(open_headers.get("Content-Range"), "bytes 95-99/100")
        self.assertEqual(suffix_status, 206)
        self.assertEqual(suffix_body, bytes(range(95, 100)))
        self.assertEqual(suffix_headers.get("Content-Range"), "bytes 95-99/100")

    def test_rejects_unsatisfiable_or_multiple_audio_ranges(self):
        self.audio_path.write_bytes(bytes(range(10)))
        path = "/api/audio?" + urlencode({"path": "books/Book.mp3"})

        unsatisfiable, _, unsatisfiable_headers = self.request(
            path, headers={"Range": "bytes=10-"}
        )
        multiple, _, multiple_headers = self.request(
            path, headers={"Range": "bytes=0-1,4-5"}
        )

        self.assertEqual(unsatisfiable, 416)
        self.assertEqual(unsatisfiable_headers.get("Accept-Ranges"), "bytes")
        self.assertEqual(unsatisfiable_headers.get("Content-Range"), "bytes */10")
        self.assertEqual(multiple, 416)
        self.assertEqual(multiple_headers.get("Accept-Ranges"), "bytes")
        self.assertEqual(multiple_headers.get("Content-Range"), "bytes */10")

    def test_serves_a_per_run_session_token_and_binds_loopback(self):
        status, body, _ = self.request("/api/session")

        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["token"], self.token)

    def test_status_finds_current_sidecar_without_a_path(self):
        self.build_sidecar(record=False)

        result = self.alignment_status()

        self.assertEqual(result["status"], "current")
        self.assertEqual(result["coverage"], 1.0)
        self.assertFalse((self.alignment_root / "index.json").exists())

    def test_status_is_missing_when_no_sidecar_exists(self):
        result = self.alignment_status()

        self.assertEqual(result["status"], "missing")
        self.assertIsNone(result["coverage"])

    def test_status_is_stale_after_book_changes(self):
        self.build_sidecar()
        self.book_path.write_text(
            self.book_bytes.decode().replace("quiet", "loud"), encoding="utf-8"
        )

        result = self.alignment_status()

        self.assertEqual(result["status"], "stale")
        self.assertEqual(result["reason"], "book text has changed")
        self.assertIsNone(result["coverage"])

    def test_status_is_stale_after_audio_changes(self):
        self.build_sidecar()
        self.audio_path.write_bytes(b"changed synthetic audio")

        result = self.alignment_status()

        self.assertEqual(result["status"], "stale")
        self.assertEqual(result["reason"], "audio has changed")

    def test_index_entry_outside_the_sidecar_name_shape_is_ignored(self):
        # A hand-edited index must not steer the server to a file outside alignment_root.
        path = self.build_sidecar(record=False)
        outside = self.alignment_root.parent / "outside.json"
        outside.write_bytes(path.read_bytes())
        path.unlink()
        record_sidecar(
            self.alignment_root, "books/Book.md", "books/Book.mp3", "../outside.json"
        )

        result = self.alignment_status()

        self.assertEqual(result["status"], "missing")

    def test_status_normalizes_book_line_endings(self):
        crlf = self.book_bytes.replace(b"\n", b"\r\n")
        self.book_path.write_bytes(crlf)
        self.build_sidecar()

        self.assertEqual(self.alignment_status()["status"], "current")

    def test_corrupt_sidecar_at_current_name_is_not_current(self):
        path = self.build_sidecar()
        path.write_text('{"text_fingerprint":"unknown"}', encoding="utf-8")

        result = self.alignment_status()
        served, _, _ = self.request("/api/alignment?" + self.status_query())

        self.assertEqual(result["status"], "missing")
        self.assertTrue(result["reason"])
        self.assertEqual(served, 404)

    def test_below_floor_sidecar_is_not_current(self):
        path = self.build_sidecar(min_coverage=0.0)
        sidecar_data = json.loads(path.read_text(encoding="utf-8"))
        sidecar_data["anchors"] = sidecar_data["anchors"][:1]
        path.write_text(json.dumps(sidecar_data), encoding="utf-8")

        result = self.alignment_status()

        self.assertEqual(result["status"], "missing")
        self.assertIn("coverage", result["reason"])
        self.assertIsNone(result["coverage"])

    def test_status_is_current_without_whisper_cli(self):
        self.restart_server(whisper_cli=None, model_path=None)
        self.build_sidecar()

        self.assertEqual(self.alignment_status()["status"], "current")

    @unittest.skipIf(os.name == "nt", "POSIX shell fixture")
    def test_align_action_builds_sidecar_and_status_turns_current(self):
        self.use_transcribed_book()
        self.restart_with_aligner()

        with self.fake_env():
            status, body, _ = self.request_build(token=self.token)
            self.wait_for_build()

        self.assertEqual(status, 202)
        self.assertEqual(json.loads(body), {"status": "building"})
        result = self.alignment_status()
        self.assertEqual(result["status"], "current")
        self.assertGreaterEqual(result["coverage"], 0.5)

    @unittest.skipIf(os.name == "nt", "POSIX shell fixture")
    def test_failed_realign_keeps_current_sidecar(self):
        self.use_transcribed_book()
        self.restart_with_aligner()
        with self.fake_env():
            self.request_build(token=self.token)
            self.wait_for_build()

        with self.fake_env("fail"):
            status, _, _ = self.request_build(token=self.token)
            state = self.wait_for_build()

        self.assertEqual(status, 202)
        self.assertEqual(state["status"], "failed")
        self.assertEqual(self.alignment_status()["status"], "current")

    @unittest.skipIf(os.name == "nt", "POSIX shell fixture")
    def test_mismatched_transcript_status_failed_with_coverage_reason(self):
        # The fixture book is about a river; the fake transcribes a fox.
        self.restart_with_aligner()

        with self.fake_env():
            self.request_build(token=self.token)
            self.wait_for_build()

        result = self.alignment_status()
        self.assertEqual(result["status"], "failed")
        self.assertIn("minimum is 50.0%", result["reason"])
        self.assertIsNone(result["coverage"])
        self.assertEqual(list(self.alignment_root.glob("*.json")), [])

    @unittest.skipIf(os.name == "nt", "POSIX shell fixture")
    def test_status_while_building_does_not_fingerprint_sources(self):
        self.use_transcribed_book()
        self.restart_with_aligner()
        refuse = AssertionError("status must not fingerprint while building")

        with self.held_whisper_cli():
            self.request_build(token=self.token)
            with patch.object(
                server_module, "_file_fingerprint", side_effect=refuse
            ), patch.object(
                server_module, "_book_text_fingerprint", side_effect=refuse
            ):
                result = self.alignment_status()

        self.assertEqual(result["status"], "building")
        self.assertIsInstance(result["elapsed_seconds"], float)
        self.assertGreaterEqual(result["elapsed_seconds"], 0.0)

    @unittest.skipIf(os.name == "nt", "POSIX shell fixture")
    def test_differently_spelled_paths_share_one_build(self):
        self.use_transcribed_book()
        self.restart_with_aligner()

        with self.held_whisper_cli() as runs:
            first, _, _ = self.request_build(token=self.token)
            second, body, _ = self.request_build(
                token=self.token, book="./books/Book.md"
            )

        self.assertEqual((first, second), (202, 202))
        self.assertEqual(json.loads(body), {"status": "building"})
        self.assertEqual(len(runs), 1)

    @unittest.skipIf(os.name == "nt", "POSIX executable fixture")
    def test_align_without_whisper_cli_or_model_is_refused(self):
        unavailable = {"error": "whisper-cli is not available"}
        status, body, _ = self.request_build(token=self.token)
        self.assertEqual((status, json.loads(body)), (409, unavailable))

        whisper_cli = self.vault.parent / "whisper-cli"
        self.restart_server(whisper_cli=whisper_cli)
        absent, absent_body, _ = self.request_build(token=self.token)
        self.assertEqual((absent, json.loads(absent_body)), (409, unavailable))

        whisper_cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        whisper_cli.chmod(0o755)
        model = self.vault.parent / "ggml-base.en.bin"
        self.restart_server(whisper_cli=whisper_cli, model_path=model)
        missing, missing_body, _ = self.request_build(token=self.token)
        model.write_bytes(b"truncated download")
        short, short_body, _ = self.request_build(token=self.token)

        expected = {"error": f"model file is missing or the wrong size: {model}"}
        self.assertEqual((missing, json.loads(missing_body)), (409, expected))
        self.assertEqual((short, json.loads(short_body)), (409, expected))
        self.assertEqual(
            self.server.jobs.state("books/Book.md", "books/Book.mp3"),
            {"status": "idle"},
        )

    @unittest.skipIf(os.name == "nt", "POSIX shell fixture")
    def test_build_requires_token_and_local_host(self):
        self.use_transcribed_book()
        self.restart_with_aligner()
        port = self.server.server_address[1]

        with self.fake_env():
            no_token, _, _ = self.request_build(token=None)
            wrong_token, _, _ = self.request_build(token="not-the-token")
            foreign, _, _ = self.request_build(
                token=self.token, headers={"Host": f"attacker.example:{port}"}
            )

        self.assertEqual((no_token, wrong_token, foreign), (403, 403, 403))
        self.assertEqual(
            self.server.jobs.state("books/Book.md", "books/Book.mp3"),
            {"status": "idle"},
        )
        self.assertFalse(self.counter.exists())

    def test_startup_removes_stray_sidecar_temp_files(self):
        stray = self.alignment_root / ".x.json.abc.tmp"
        stray.write_text("{partial", encoding="utf-8")
        unrelated = self.alignment_root / "notes.txt"
        unrelated.write_text("kept", encoding="utf-8")
        directory = self.alignment_root / ".d.tmp"
        directory.mkdir()

        self.restart_server()

        self.assertFalse(stray.exists())
        self.assertTrue(unrelated.exists())
        self.assertTrue(directory.is_dir())
        self.assertEqual(self.alignment_status()["status"], "missing")

    def test_saves_annotation_idempotently_and_rejects_conflicting_retry(self):
        payload = self.annotation_payload()
        encoded = json.dumps(payload).encode("utf-8")

        first_status, _, _ = self.request(
            "/api/annotations", body=encoded, token=self.token
        )
        retry_status, _, _ = self.request(
            "/api/annotations", body=encoded, token=self.token
        )
        conflict_status, _, _ = self.request(
            "/api/annotations",
            body=json.dumps(self.annotation_payload(body="Different thought.")).encode(),
            token=self.token,
        )

        saved = self.data / "annotations" / "thought-1.md"
        self.assertEqual(first_status, 201)
        self.assertEqual(retry_status, 200)
        self.assertEqual(conflict_status, 409)
        self.assertIn("This passage reminds me of another idea.", saved.read_text())
        self.assertIn('audio_path: "books/Book.mp3"', saved.read_text())
        self.assertEqual(self.book_path.read_bytes(), self.book_bytes)
        self.assertEqual(self.audio_path.read_bytes(), self.audio_bytes)

    def test_requires_write_token_and_rejects_malformed_or_invalid_payloads(self):
        unauthorized, _, _ = self.request(
            "/api/annotations",
            body=json.dumps(self.annotation_payload()).encode(),
        )
        malformed, _, _ = self.request(
            "/api/annotations",
            body=b"{bad json",
            token=self.token,
        )
        invalid, _, _ = self.request(
            "/api/annotations",
            body=json.dumps(
                self.annotation_payload(annotation_id="../../outside")
            ).encode(),
            token=self.token,
        )

        self.assertEqual(unauthorized, 403)
        self.assertEqual(malformed, 400)
        self.assertEqual(invalid, 400)

    def test_rejects_traversal_and_symlinks_outside_the_vault(self):
        outside = Path(self.temporary.name) / "outside.md"
        outside.write_text("must not be served", encoding="utf-8")
        (self.books / "escape.md").symlink_to(outside)

        traversal_status, _, _ = self.request(
            "/api/book?" + urlencode({"path": "../../outside.md"})
        )
        symlink_status, _, _ = self.request(
            "/api/book?" + urlencode({"path": "books/escape.md"})
        )
        invalid_alignment_status, _, _ = self.request(
            "/api/alignment?"
            + urlencode({"book": "../../outside.md", "audio": "books/Book.mp3"})
        )
        status_traversal, _, _ = self.request(
            "/api/alignment/status?"
            + urlencode({"book": "books/Book.md", "audio": "../../outside.md"})
        )
        status_symlink, _, _ = self.request(
            "/api/alignment/status?"
            + urlencode(
                {
                    "book": "books/escape.md",
                    "audio": "books/Book.mp3",
                }
            )
        )

        self.assertIn(traversal_status, (400, 403))
        self.assertEqual(symlink_status, 403)
        self.assertIn(invalid_alignment_status, (400, 403))
        self.assertIn(status_traversal, (400, 403))
        self.assertEqual(status_symlink, 403)
        self.assertEqual(outside.read_text(encoding="utf-8"), "must not be served")

    def test_refuses_annotation_symlink_targets(self):
        outside = Path(self.temporary.name) / "outside.md"
        outside.write_text("untouched", encoding="utf-8")
        annotation_path = self.data / "annotations" / "thought-1.md"
        annotation_path.parent.mkdir(exist_ok=True)
        annotation_path.symlink_to(outside)

        status, _, _ = self.request(
            "/api/annotations",
            body=json.dumps(self.annotation_payload()).encode(),
            token=self.token,
        )

        self.assertEqual(status, 403)
        self.assertEqual(outside.read_text(encoding="utf-8"), "untouched")

    def test_annotations_use_configured_inbox_separate_from_reader_sidecars(self):
        inbox = self.vault / "thoughts"
        inbox.mkdir()
        self.assertIn("annotation_directory", inspect.signature(create_server).parameters)
        server, token = create_server(
            self.vault,
            self.data,
            self.static,
            annotation_directory="thoughts",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address[:2]
        request = Request(
            f"http://{host}:{port}/api/annotations",
            data=json.dumps(self.annotation_payload()).encode(),
            headers={
                "Content-Type": "application/json",
                "X-Reader-Session": token,
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=5) as response:
                self.assertEqual(response.status, 201)
            self.assertTrue((inbox / "thought-1.md").is_file())
            self.assertTrue((self.data / "alignments").is_dir())
            self.assertFalse((self.data / "annotations" / "thought-1.md").exists())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
