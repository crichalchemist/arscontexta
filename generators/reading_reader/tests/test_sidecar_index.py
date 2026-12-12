from pathlib import Path
import tempfile
import unittest

from generators.reading_reader.sidecar_index import record_sidecar, recorded_sidecar


class SidecarIndexTests(unittest.TestCase):
    def test_index_records_and_returns_the_pair_filename(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertIsNone(recorded_sidecar(root, "books/a.md", "audio/a.m4b"))
            record_sidecar(root, "books/a.md", "audio/a.m4b", "one.json")
            record_sidecar(root, "books/b.md", "audio/a.m4b", "two.json")
            record_sidecar(root, "books/a.md", "audio/a.m4b", "three.json")
            self.assertEqual(recorded_sidecar(root, "books/a.md", "audio/a.m4b"), "three.json")
            self.assertEqual(recorded_sidecar(root, "books/b.md", "audio/a.m4b"), "two.json")
            self.assertIsNone(recorded_sidecar(root, "books/a.md", "audio/other.m4b"))

    def test_corrupt_index_reads_as_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "index.json").write_text("{broken", encoding="utf-8")
            self.assertIsNone(recorded_sidecar(root, "books/a.md", "audio/a.m4b"))
            record_sidecar(root, "books/a.md", "audio/a.m4b", "one.json")
            self.assertEqual(recorded_sidecar(root, "books/a.md", "audio/a.m4b"), "one.json")


if __name__ == "__main__":
    unittest.main()
