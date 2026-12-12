import unittest

from generators.reading_reader.contracts import (
    AlignmentSidecar,
    AnnotationRecord,
    TextAnchor,
)


class AnnotationRecordTests(unittest.TestCase):
    def test_preserves_passage_provenance_and_context(self):
        record = AnnotationRecord(
            annotation_id="thought-1",
            book_ref="[[The Book]]",
            audio_path="audio/The Book.mp3",
            session_id="session-1",
            body="This passage reminds me of another idea.",
            chapter="chapter-2",
            quote="A quoted sentence.",
            context_before=("The preceding paragraph.",),
            context_after=("The following paragraph.",),
            passage_start=12.5,
            passage_end=18.0,
            capture_position=15.0,
            alignment="automatic",
        )

        self.assertEqual(record.quote, "A quoted sentence.")
        self.assertEqual(record.body, "This passage reminds me of another idea.")
        self.assertEqual(record.context_before, ("The preceding paragraph.",))
        self.assertEqual(record.capture_position, 15.0)
        self.assertEqual(record.audio_path, "audio/The Book.mp3")

    def test_rejects_capture_position_outside_passage(self):
        with self.assertRaises(ValueError):
            AnnotationRecord(
                annotation_id="thought-1",
                book_ref="[[The Book]]",
                audio_path="audio/The Book.mp3",
                session_id="session-1",
                body="This passage is surprising.",
                chapter="chapter-2",
                quote="A quoted sentence.",
                passage_start=12.5,
                passage_end=18.0,
                capture_position=18.1,
                alignment="automatic",
            )

    def test_rejects_more_than_two_context_paragraphs(self):
        with self.assertRaises(ValueError):
            AnnotationRecord(
                annotation_id="thought-1",
                book_ref="[[The Book]]",
                audio_path="audio/The Book.mp3",
                session_id="session-1",
                body="This is an important observation.",
                chapter="chapter-2",
                quote="A quoted sentence.",
                context_before=("Before 1.", "Before 2."),
                context_after=("After.",),
                passage_start=12.5,
                passage_end=18.0,
                capture_position=15.0,
                alignment="manual",
            )

    def test_rejects_annotation_ids_that_could_escape_the_annotation_directory(self):
        with self.assertRaises(ValueError):
            AnnotationRecord(
                annotation_id="../../outside",
                book_ref="[[The Book]]",
                audio_path="audio/The Book.mp3",
                session_id="session-1",
                body="Thought.",
                chapter="chapter-2",
                quote="A quoted sentence.",
                passage_start=12.5,
                passage_end=18.0,
                capture_position=15.0,
                alignment="manual",
            )

    def test_requires_a_safe_relative_audio_path(self):
        for audio_path in ("", "/outside.mp3", "../outside.mp3", "C:\\outside.mp3"):
            with self.subTest(audio_path=audio_path):
                with self.assertRaises(ValueError):
                    AnnotationRecord(
                        annotation_id="thought-1",
                        book_ref="[[The Book]]",
                        audio_path=audio_path,
                        session_id="session-1",
                        body="Thought.",
                        chapter="chapter-2",
                        quote="A quoted sentence.",
                        passage_start=12.5,
                        passage_end=18.0,
                        capture_position=15.0,
                        alignment="manual",
                    )


class AlignmentSidecarTests(unittest.TestCase):
    def test_rejects_anchors_out_of_audio_order(self):
        later = TextAnchor(
            chapter="chapter-1",
            paragraph_index=1,
            char_start=0,
            char_end=10,
            quote="later text",
            transcript="later text",
            start=20.0,
            end=25.0,
            confidence=0.9,
        )
        earlier = TextAnchor(
            chapter="chapter-1",
            paragraph_index=0,
            char_start=0,
            char_end=12,
            quote="earlier text",
            transcript="earlier text",
            start=10.0,
            end=15.0,
            confidence=0.9,
        )

        with self.assertRaises(ValueError):
            AlignmentSidecar(
                text_fingerprint="a" * 64,
                audio_fingerprint="b" * 64,
                engine="whisper.cpp",
                engine_version="1.9.6",
                anchors=(later, earlier),
            )

    def test_rejects_invalid_fingerprint(self):
        with self.assertRaises(ValueError):
            AlignmentSidecar(
                text_fingerprint="not-a-sha256",
                audio_fingerprint="b" * 64,
                engine="whisper.cpp",
                engine_version="1.9.6",
                anchors=(),
            )


if __name__ == "__main__":
    unittest.main()
