import json
from io import StringIO
from pathlib import Path
import shutil
import threading
import unittest

import yaml

from generators.reading_reader.session import (
    correct_annotation,
    load_session,
    main,
    queue_session,
    remove_annotation,
    run_review_cli,
)


_REPO_ROOT = Path(__file__).resolve().parents[3]
_QUEUE_LIBRARY = _REPO_ROOT / "reference" / "lib" / "queue-edit.sh"
_REVIEWED_ANNOTATIONS = ("thought-a", "thought-b")


class ReadingSessionTests(unittest.TestCase):
    def setUp(self):
        self.fixture_root = Path(__file__).parent / ".session-test-fixtures"
        if self.fixture_root.exists():
            raise RuntimeError(f"fixture path already exists: {self.fixture_root}")
        self.fixture_root.mkdir()
        self.vault = self.fixture_root / "vault"
        self.vault.mkdir()
        self.annotations = self.vault / ".reading-reader" / "annotations"
        self.annotations.mkdir(parents=True)
        self.book = self.vault / "books" / "Book.md"
        self.book.parent.mkdir()
        self.book.write_text(
            "# Chapter\n\nThe unchanged source text.\n", encoding="utf-8"
        )
        self.audio = self.vault / "books" / "Book.mp3"
        self.audio.write_bytes(b"unchanged audio")
        self.annotation_paths = (
            self.write_annotation("thought-a", body="First thought."),
            self.write_annotation("thought-b", body="Second thought."),
            self.write_annotation(
                "other-session", session_id="session-2", body="Different session."
            ),
        )

    def tearDown(self):
        shutil.rmtree(self.fixture_root)

    def write_annotation(
        self,
        annotation_id,
        *,
        session_id="session-1",
        body="A thought about this passage.",
        quote="A quoted sentence.",
        chapter="Chapter 2",
    ):
        metadata = {
            "annotation_id": annotation_id,
            "book_ref": "[[Book]]",
            "audio_path": "books/Book.mp3",
            "session_id": session_id,
            "chapter": chapter,
            "quote": quote,
            "passage_start": 12.5,
            "passage_end": 18.0,
            "capture_position": 15.0,
            "alignment": "automatic",
            "context_before": [],
            "context_after": [],
        }
        rendered = ["---"]
        rendered.extend(
            f"{name}: {json.dumps(value, ensure_ascii=False)}"
            for name, value in metadata.items()
        )
        rendered.extend(("---", "", body, ""))
        path = self.annotations / f"{annotation_id}.md"
        path.write_text("\n".join(rendered), encoding="utf-8")
        return path

    def write_yaml_queue(self):
        queue = self.vault / "ops" / "queue" / "queue.yaml"
        queue.parent.mkdir(parents=True)
        queue.write_text(
            "- id: existing\n  type: extract\n  status: pending\n",
            encoding="utf-8",
        )
        return queue

    def test_groups_individual_annotation_records_by_shared_session_id(self):
        session = load_session(self.vault, "session-1")

        self.assertEqual(
            [item.annotation_id for item in session], ["thought-a", "thought-b"]
        )
        self.assertEqual(
            [item.path for item in session],
            [
                ".reading-reader/annotations/thought-a.md",
                ".reading-reader/annotations/thought-b.md",
            ],
        )
        self.assertEqual(
            [item.session_id for item in session], ["session-1", "session-1"]
        )
        self.assertEqual(
            [item.body for item in session], ["First thought.", "Second thought."]
        )

    def test_ordinary_inbox_notes_do_not_block_session_review(self):
        # Annotations land in the vault's shared inbox, beside ordinary captures.
        (self.annotations / "article.md").write_text(
            "A clipped article with no frontmatter.\n", encoding="utf-8"
        )
        (self.annotations / "idea.md").write_text(
            "---\ndescription: an unrelated capture\n---\n\nAn idea.\n",
            encoding="utf-8",
        )

        session = load_session(self.vault, "session-1")

        self.assertEqual(
            [item.annotation_id for item in session], ["thought-a", "thought-b"]
        )

    def test_review_command_lists_sessions_so_the_id_need_not_be_dug_out(self):
        (self.annotations / "article.md").write_text("A clip.\n", encoding="utf-8")
        output = StringIO()

        result = main(
            ["--vault-root", str(self.vault), "--list-sessions"],
            input_stream=StringIO(""),
            output_stream=output,
        )

        self.assertEqual(result, 0)
        self.assertEqual(
            output.getvalue().splitlines(),
            ["session-1\t2 annotations", "session-2\t1 annotation"],
        )

    def test_malformed_reading_annotation_still_fails_loudly(self):
        (self.annotations / "broken.md").write_text(
            "---\nannotation_id: broken\nsession_id: session-1\n---\n\nA thought.\n",
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "missing provenance fields"):
            load_session(self.vault, "session-1")

    def test_review_can_correct_or_remove_one_annotation_without_touching_sources(self):
        original_book = self.book.read_bytes()
        original_audio = self.audio.read_bytes()

        corrected = correct_annotation(
            self.vault,
            ".reading-reader/annotations/thought-a.md",
            body="Corrected thought.",
        )
        remove_annotation(self.vault, ".reading-reader/annotations/thought-b.md")
        remaining = load_session(self.vault, "session-1")

        self.assertEqual(corrected.body, "Corrected thought.")
        self.assertEqual([item.annotation_id for item in remaining], ["thought-a"])
        self.assertEqual(remaining[0].quote, "A quoted sentence.")
        self.assertEqual(self.book.read_bytes(), original_book)
        self.assertEqual(self.audio.read_bytes(), original_audio)

    def test_queue_requires_explicit_confirmation(self):
        queue = self.write_yaml_queue()
        before = queue.read_bytes()

        with self.assertRaises(PermissionError):
            queue_session(
                self.vault,
                "session-1",
                confirmed=False,
                queue_library=_QUEUE_LIBRARY,
                reviewed_annotation_ids=_REVIEWED_ANNOTATIONS,
            )

        self.assertEqual(queue.read_bytes(), before)

    def test_queueing_preserves_each_annotation_provenance_and_is_idempotent(self):
        queue = self.write_yaml_queue()

        first = queue_session(
            self.vault,
            "session-1",
            confirmed=True,
            queue_library=_QUEUE_LIBRARY,
            reviewed_annotation_ids=_REVIEWED_ANNOTATIONS,
            created="2026-12-10T12:00:00Z",
        )
        task_file = queue.parent / "reading-annotation-thought-a.md"
        self.assertTrue(task_file.is_file())
        task_file.write_text(
            task_file.read_text(encoding="utf-8") + "\n## Later phase notes\n",
            encoding="utf-8",
        )
        preserved_task_file = task_file.read_bytes()
        retry = queue_session(
            self.vault,
            "session-1",
            confirmed=True,
            queue_library=_QUEUE_LIBRARY,
            reviewed_annotation_ids=_REVIEWED_ANNOTATIONS,
            created="2026-12-10T12:01:00Z",
        )
        tasks = yaml.safe_load(queue.read_text(encoding="utf-8"))
        tasks = [task for task in tasks if task["id"].startswith("reading-annotation-")]

        self.assertEqual(
            first,
            ("reading-annotation-thought-a", "reading-annotation-thought-b"),
        )
        self.assertEqual(retry, first)
        self.assertEqual(len(tasks), 2)
        by_source = {task["source"]: task for task in tasks}
        self.assertEqual(
            set(by_source),
            {
                ".reading-reader/annotations/thought-a.md",
                ".reading-reader/annotations/thought-b.md",
            },
        )
        task = by_source[".reading-reader/annotations/thought-a.md"]
        self.assertEqual(task["type"], "extract")
        self.assertEqual(task["file"], "reading-annotation-thought-a.md")
        self.assertEqual(task["batch"], "session-1")
        self.assertEqual(task["annotation_path"], task["source"])
        self.assertEqual(task["book_ref"], "[[Book]]")
        self.assertEqual(task["chapter"], "Chapter 2")
        self.assertEqual(task["quote"], "A quoted sentence.")
        self.assertEqual(task["audio_path"], "books/Book.mp3")
        self.assertEqual(task["passage_start"], "12.5")
        self.assertEqual(task["passage_end"], "18.0")
        self.assertEqual(task["capture_position"], "15.0")
        self.assertEqual(task["alignment"], "automatic")
        self.assertEqual(task["session_id"], "session-1")
        self.assertEqual(len({entry["next_claim_start"] for entry in tasks}), 2)
        task_metadata = yaml.safe_load(
            task_file.read_text(encoding="utf-8").split("---", 2)[1]
        )
        self.assertEqual(task_metadata["id"], task["id"])
        self.assertEqual(task_metadata["type"], "extract")
        self.assertEqual(task_metadata["source"], task["source"])
        self.assertEqual(task_metadata["next_claim_start"], task["next_claim_start"])
        self.assertEqual(task_metadata["annotation_id"], "thought-a")
        self.assertEqual(task_metadata["session_id"], "session-1")
        self.assertEqual(task_file.read_bytes(), preserved_task_file)
        batch_tasks = [entry for entry in tasks if entry.get("batch") == "session-1"]
        self.assertEqual(len(batch_tasks), 2)
        self.assertEqual(
            self.annotation_paths[0].read_text(encoding="utf-8").splitlines()[-1],
            "First thought.",
        )

    def test_concurrent_retries_add_a_session_annotation_only_once(self):
        queue = self.write_yaml_queue()
        errors = []

        def enqueue():
            try:
                queue_session(
                    self.vault,
                    "session-1",
                    confirmed=True,
                    queue_library=_QUEUE_LIBRARY,
                    reviewed_annotation_ids=_REVIEWED_ANNOTATIONS,
                    created="2026-12-10T12:00:00Z",
                )
            except Exception as error:  # surfaced below with the originating error
                errors.append(error)

        workers = [threading.Thread(target=enqueue) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=10)

        tasks = yaml.safe_load(queue.read_text(encoding="utf-8"))
        queued = [
            task for task in tasks if task["id"].startswith("reading-annotation-")
        ]
        self.assertEqual(errors, [])
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(len(queued), 2)
        self.assertEqual(len({task["next_claim_start"] for task in queued}), 2)
        self.assertTrue(
            all((queue.parent / task["file"]).is_file() for task in queued)
        )

    def test_claim_reservations_follow_seed_global_and_pending_margin(self):
        queue = self.write_yaml_queue()
        claim_file = queue.parent / "earlier-000123.md"
        claim_file.write_text("---\nclaim: Earlier issued claim.\n---\n", encoding="utf-8")
        queue.write_text(
            "- id: pending-source\n"
            "  type: extract\n"
            "  status: pending\n"
            "  file: pending-000150.md\n"
            "  next_claim_start: 200\n",
            encoding="utf-8",
        )

        queue_session(
            self.vault,
            "session-1",
            confirmed=True,
            queue_library=_QUEUE_LIBRARY,
            reviewed_annotation_ids=_REVIEWED_ANNOTATIONS,
            created="2026-12-10T12:00:00Z",
        )

        tasks = yaml.safe_load(queue.read_text(encoding="utf-8"))
        reservations = [
            task["next_claim_start"]
            for task in tasks
            if task["id"].startswith("reading-annotation-")
        ]
        self.assertEqual(reservations, [251, 302])

    def test_existing_task_file_with_conflicting_identity_is_not_overwritten(self):
        queue = self.write_yaml_queue()
        task_file = queue.parent / "reading-annotation-thought-a.md"
        conflicting = (
            "---\nid: reading-annotation-thought-a\n"
            "type: extract\nsource: another-source.md\n"
            "annotation_id: thought-a\nsession_id: session-1\n"
            "next_claim_start: 1\n---\n"
        )
        task_file.write_text(conflicting, encoding="utf-8")

        with self.assertRaisesRegex(RuntimeError, "identity collision"):
            queue_session(
                self.vault,
                "session-1",
                confirmed=True,
                queue_library=_QUEUE_LIBRARY,
                reviewed_annotation_ids=_REVIEWED_ANNOTATIONS,
                created="2026-12-10T12:00:00Z",
            )

        self.assertEqual(task_file.read_text(encoding="utf-8"), conflicting)
        tasks = yaml.safe_load(queue.read_text(encoding="utf-8"))
        self.assertEqual(
            [task for task in tasks if task.get("id") == "reading-annotation-thought-a"],
            [],
        )

    def test_same_queue_id_with_different_provenance_fails_loudly(self):
        queue = self.write_yaml_queue()
        queue.write_text(
            "- id: reading-annotation-thought-a\n"
            "  type: extract\n"
            "  status: pending\n"
            "  source: wrong.md\n"
            "  file: wrong.md\n"
            "  annotation_path: wrong.md\n"
            "  book_ref: '[[Other Book]]'\n"
            "  chapter: Chapter 2\n"
            "  quote: A quoted sentence.\n"
            "  audio_path: books/Book.mp3\n"
            "  passage_start: '12.5'\n"
            "  passage_end: '18.0'\n"
            "  capture_position: '15.0'\n"
            "  alignment: automatic\n"
            "  session_id: session-1\n",
            encoding="utf-8",
        )
        before = queue.read_bytes()

        with self.assertRaisesRegex(RuntimeError, "collision"):
            queue_session(
                self.vault,
                "session-1",
                confirmed=True,
                queue_library=_QUEUE_LIBRARY,
                reviewed_annotation_ids=_REVIEWED_ANNOTATIONS,
                created="2026-12-10T12:00:00Z",
            )

        self.assertEqual(queue.read_bytes(), before)

    def test_json_queue_uses_same_lock_protected_add_contract(self):
        queue = self.vault / "ops" / "queue" / "queue.json"
        queue.parent.mkdir(parents=True)
        queue.write_text('{"tasks":[]}\n', encoding="utf-8")

        queued = queue_session(
            self.vault,
            "session-1",
            confirmed=True,
            queue_library=_QUEUE_LIBRARY,
            reviewed_annotation_ids=_REVIEWED_ANNOTATIONS,
            created="2026-12-10T12:00:00Z",
        )
        retried = queue_session(
            self.vault,
            "session-1",
            confirmed=True,
            queue_library=_QUEUE_LIBRARY,
            reviewed_annotation_ids=_REVIEWED_ANNOTATIONS,
            created="2026-12-10T12:01:00Z",
        )
        data = json.loads(queue.read_text(encoding="utf-8"))

        self.assertEqual(len(queued), 2)
        self.assertEqual(retried, queued)
        self.assertEqual(len(data["tasks"]), 2)
        self.assertEqual(
            {task["annotation_path"] for task in data["tasks"]},
            {
                ".reading-reader/annotations/thought-a.md",
                ".reading-reader/annotations/thought-b.md",
            },
        )
        data["tasks"][0]["book_ref"] = "[[Different Book]]"
        queue.write_text(json.dumps(data), encoding="utf-8")
        before = queue.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "collision"):
            queue_session(
                self.vault,
                "session-1",
                confirmed=True,
                queue_library=_QUEUE_LIBRARY,
                reviewed_annotation_ids=_REVIEWED_ANNOTATIONS,
                created="2026-12-10T12:02:00Z",
            )
        self.assertEqual(queue.read_bytes(), before)

    def test_queue_search_uses_the_existing_vault_order(self):
        first = self.vault / "ops" / "queue.yaml"
        second = self.vault / "ops" / "queue" / "queue.yaml"
        first.parent.mkdir(parents=True)
        second.parent.mkdir(parents=True)
        first.write_text("- id: top-existing\n  status: pending\n", encoding="utf-8")
        second.write_text(
            "- id: nested-existing\n  status: pending\n", encoding="utf-8"
        )

        queue_session(
            self.vault,
            "session-1",
            confirmed=True,
            queue_library=_QUEUE_LIBRARY,
            reviewed_annotation_ids=_REVIEWED_ANNOTATIONS,
            created="2026-12-10T12:00:00Z",
        )

        first_tasks = yaml.safe_load(first.read_text(encoding="utf-8"))
        second_tasks = yaml.safe_load(second.read_text(encoding="utf-8"))
        self.assertEqual(len(first_tasks), 3)
        self.assertEqual(second_tasks, [{"id": "nested-existing", "status": "pending"}])

    def test_interactive_review_edits_and_removes_before_confirmed_queueing(self):
        original_book = self.book.read_bytes()
        original_audio = self.audio.read_bytes()
        queue = self.write_yaml_queue()
        answers = StringIO("edit\nCorrected through CLI.\nremove\nyes\n")
        output = StringIO()

        result = main(
            [
                "--vault-root",
                str(self.vault),
                "--session-id",
                "session-1",
                "--queue-library",
                str(_QUEUE_LIBRARY),
            ],
            input_stream=answers,
            output_stream=output,
        )

        text = output.getvalue()
        self.assertEqual(result, 0)
        self.assertLess(text.index("Annotation 1/2"), text.index("Annotation 2/2"))
        self.assertLess(
            text.index("Annotation 2/2"), text.index("Queue this session?")
        )
        self.assertIn("A quoted sentence.", text)
        self.assertIn("15.0", text)
        self.assertIn("session-1", text)
        self.assertEqual(
            load_session(self.vault, "session-1")[0].body, "Corrected through CLI."
        )
        self.assertFalse((self.annotations / "thought-b.md").exists())
        tasks = yaml.safe_load(queue.read_text(encoding="utf-8"))
        queued = [
            task for task in tasks if task["id"].startswith("reading-annotation-")
        ]
        self.assertEqual(len(queued), 1)
        self.assertEqual(
            queued[0]["annotation_path"],
            ".reading-reader/annotations/thought-a.md",
        )
        self.assertEqual(queued[0]["quote"], "A quoted sentence.")
        self.assertEqual(queued[0]["audio_path"], "books/Book.mp3")
        self.assertEqual(queued[0]["session_id"], "session-1")
        self.assertEqual(self.book.read_bytes(), original_book)
        self.assertEqual(self.audio.read_bytes(), original_audio)

    def test_declining_final_confirmation_leaves_queue_unchanged(self):
        queue = self.write_yaml_queue()
        before = queue.read_bytes()
        answers = StringIO("keep\nkeep\nno\n")
        output = StringIO()

        result = run_review_cli(
            self.vault,
            "session-1",
            queue_library=_QUEUE_LIBRARY,
            input_stream=answers,
            output_stream=output,
        )

        self.assertEqual(result, ())
        self.assertIn("Queue this session?", output.getvalue())
        self.assertEqual(queue.read_bytes(), before)

    def test_invalid_confirmation_is_not_treated_as_approval(self):
        queue = self.write_yaml_queue()
        before = queue.read_bytes()
        answers = StringIO("keep\nkeep\ny\nno\n")
        output = StringIO()

        result = run_review_cli(
            self.vault,
            "session-1",
            queue_library=_QUEUE_LIBRARY,
            input_stream=answers,
            output_stream=output,
        )

        self.assertEqual(result, ())
        self.assertIn("Please answer yes or no", output.getvalue())
        self.assertEqual(queue.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
