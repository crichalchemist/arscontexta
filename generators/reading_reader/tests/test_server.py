import hashlib
import inspect
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from generators.reading_reader.server import create_server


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
        self.book_bytes = b"# Chapter\n\nA quiet river bends east.\n"
        self.book_path.write_bytes(self.book_bytes)
        self.audio_path = self.books / "Book.mp3"
        self.audio_bytes = b"synthetic mp3 fixture"
        self.audio_path.write_bytes(self.audio_bytes)
        self.alignment_path = self.data / "alignments" / "book.json"
        self.alignment_path.parent.mkdir()
        self.alignment_bytes = b'{"schema_version": 1, "anchors": []}\n'
        self.alignment_path.write_bytes(self.alignment_bytes)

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
        alignment_status, alignment_body, _ = self.request(
            "/api/alignment?" + urlencode({"path": "book.json"})
        )
        reader_status, reader_body, _ = self.request("/")

        self.assertEqual(book_status, 200)
        self.assertEqual(json.loads(book_body)["text"], self.book_bytes.decode())
        self.assertEqual(audio_status, 200)
        self.assertEqual(audio_body, self.audio_bytes)
        self.assertEqual(audio_headers.get_content_type(), "audio/mpeg")
        self.assertEqual(audio_headers.get("Accept-Ranges"), "bytes")
        self.assertEqual(alignment_status, 200)
        self.assertEqual(alignment_body, self.alignment_bytes)
        self.assertEqual(reader_status, 200)
        self.assertIn(b"Reader fixture", reader_body)
        self.assertEqual(self.book_path.read_bytes(), self.book_bytes)
        self.assertEqual(self.audio_path.read_bytes(), self.audio_bytes)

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

    def test_reports_alignment_status_from_streamed_source_fingerprints(self):
        self.alignment_path.write_text(
            json.dumps(
                {
                    "text_fingerprint": hashlib.sha256(self.book_bytes).hexdigest(),
                    "audio_fingerprint": hashlib.sha256(self.audio_bytes).hexdigest(),
                }
            ),
            encoding="utf-8",
        )
        query = urlencode(
            {
                "book": "books/Book.md",
                "audio": "books/Book.mp3",
                "path": "book.json",
            }
        )

        current_status, current_body, _ = self.request(
            "/api/alignment/status?" + query
        )
        self.audio_path.write_bytes(b"changed synthetic audio")
        stale_status, stale_body, _ = self.request("/api/alignment/status?" + query)

        self.assertEqual(current_status, 200)
        self.assertEqual(json.loads(current_body)["status"], "current")
        self.assertEqual(stale_status, 200)
        self.assertEqual(json.loads(stale_body)["status"], "stale")
        self.assertIn("audio", json.loads(stale_body)["reason"].lower())

    def test_alignment_status_fails_closed_for_invalid_sidecar_and_normalizes_book_text(self):
        crlf_bytes = b"# Chapter\r\n\r\nA quiet river bends east.\r\n"
        self.book_path.write_bytes(crlf_bytes)
        normalized_text = crlf_bytes.decode("utf-8").replace("\r\n", "\n")
        query = urlencode(
            {
                "book": "books/Book.md",
                "audio": "books/Book.mp3",
                "path": "book.json",
            }
        )
        self.alignment_path.write_text(
            json.dumps(
                {
                    "text_fingerprint": hashlib.sha256(
                        normalized_text.encode("utf-8")
                    ).hexdigest(),
                    "audio_fingerprint": hashlib.sha256(self.audio_bytes).hexdigest(),
                }
            ),
            encoding="utf-8",
        )

        current_status, current_body, _ = self.request(
            "/api/alignment/status?" + query
        )
        self.alignment_path.write_text('{"text_fingerprint":"unknown"}', encoding="utf-8")
        invalid_status, invalid_body, _ = self.request(
            "/api/alignment/status?" + query
        )

        self.assertEqual(json.loads(current_body)["status"], "current")
        self.assertEqual(invalid_status, 200)
        self.assertEqual(json.loads(invalid_body)["status"], "stale")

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
            "/api/alignment?" + urlencode({"path": "../../books/Book.md"})
        )
        status_traversal, _, _ = self.request(
            "/api/alignment/status?"
            + urlencode(
                {
                    "book": "books/Book.md",
                    "audio": "books/Book.mp3",
                    "path": "../../books/Book.md",
                }
            )
        )
        status_symlink, _, _ = self.request(
            "/api/alignment/status?"
            + urlencode(
                {
                    "book": "books/escape.md",
                    "audio": "books/Book.mp3",
                    "path": "book.json",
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
