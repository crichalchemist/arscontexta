import json
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from generators.reading_reader.alignment import (
    CoverageError,
    TranscriptWord,
    alignment_coverage,
    build_alignment,
    load_sidecar,
    parse_whisper_json,
    run_whisper_cli,
    save_sidecar,
    sidecar_filename,
)


class AlignmentBuilderTests(unittest.TestCase):
    def test_maps_transcript_words_to_chapter_and_markdown_ranges(self):
        markdown = (
            "# Opening\n\n"
            "The quiet fox crossed the garden.\n\n"
            "It paused beside the old stone wall.\n"
        )
        words = tuple(
            TranscriptWord(text, index * 0.4, index * 0.4 + 0.3, 0.98)
            for index, text in enumerate(
                (
                    "The",
                    "quiet",
                    "fox",
                    "crossed",
                    "the",
                    "garden",
                    "It",
                    "paused",
                    "beside",
                    "the",
                    "old",
                    "stone",
                    "wall",
                )
            )
        )

        result = build_alignment(
            markdown,
            b"synthetic audio fixture",
            words,
            engine="whisper.cpp",
            engine_version="1.9.6-dev",
        )

        self.assertEqual(len(result.sidecar.anchors), 13)
        first = result.sidecar.anchors[1]
        garden = result.sidecar.anchors[5]
        paused = result.sidecar.anchors[7]
        self.assertEqual(first.chapter, "Opening")
        self.assertEqual(first.quote, "quiet")
        self.assertEqual(first.paragraph_index, 0)
        self.assertEqual(
            markdown.splitlines()[2][first.char_start:first.char_end],
            "quiet",
        )
        self.assertEqual(garden.quote, "garden")
        self.assertEqual(paused.paragraph_index, 1)
        self.assertEqual(garden.start, 2.0)
        self.assertEqual(result.unmatched, ())
        self.assertEqual(
            result.sidecar.text_fingerprint,
            hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
        )
        self.assertEqual(
            result.sidecar.audio_fingerprint,
            hashlib.sha256(b"synthetic audio fixture").hexdigest(),
        )

    def test_keeps_low_confidence_and_unmatched_words_without_anchors(self):
        markdown = "# Chapter\n\nA small river bends east."
        words = (
            TranscriptWord("small", 1.0, 1.2, 0.4),
            TranscriptWord("volcano", 1.3, 1.7, 0.99),
            TranscriptWord("river", 1.8, 2.1, 0.98),
            TranscriptWord("bends", 2.1, 2.4, 0.98),
            TranscriptWord("east", 2.4, 2.7, 0.98),
        )

        result = build_alignment(
            markdown,
            b"audio",
            words,
            engine="whisper.cpp",
            engine_version="1.9.6-dev",
        )

        self.assertEqual(
            [anchor.quote for anchor in result.sidecar.anchors],
            ["river", "bends", "east"],
        )
        self.assertEqual(
            [word.reason for word in result.unmatched],
            ["low-confidence", "no source match within lookahead"],
        )
        self.assertEqual(
            [(word.start, word.end) for word in result.unmatched],
            [(1.0, 1.2), (1.3, 1.7)],
        )
        self.assertEqual(result.sidecar.unmatched, result.unmatched)

    def test_rejects_transcript_words_out_of_audio_order(self):
        with self.assertRaises(ValueError):
            build_alignment(
                "# Chapter\n\nA short passage.",
                b"audio",
                (
                    TranscriptWord("passage", 2.0, 2.5, 0.9),
                    TranscriptWord("short", 1.0, 1.5, 0.9),
                ),
                engine="whisper.cpp",
                engine_version="1.9.6-dev",
            )

    def test_does_not_anchor_a_short_sequence_without_sufficient_evidence(self):
        result = build_alignment(
            "# Chapter\n\nThe quiet river opened.",
            b"audio",
            (
                TranscriptWord("quiet", 1.0, 1.3, 0.99),
                TranscriptWord("river", 1.3, 1.6, 0.99),
            ),
            engine="whisper.cpp",
            engine_version="1.9.6-dev",
            min_coverage=0.0,  # fixture deliberately anchors nothing
        )

        self.assertEqual(result.sidecar.anchors, ())
        self.assertEqual(
            [word.reason for word in result.unmatched],
            ["insufficient sequence evidence", "insufficient sequence evidence"],
        )

    def test_source_changes_produce_new_fingerprints(self):
        args = {
            "words": (TranscriptWord("story", 0.1, 0.4, 0.99),),
            "engine": "whisper.cpp",
            "engine_version": "1.9.6-dev",
            "min_coverage": 0.0,  # one-word transcript; only fingerprints matter
        }
        original = build_alignment("# Chapter\n\nA story begins.", b"audio", **args)
        changed_text = build_alignment(
            "# Chapter\n\nA different story begins.", b"audio", **args
        )
        changed_audio = build_alignment(
            "# Chapter\n\nA story begins.", b"changed audio", **args
        )

        self.assertNotEqual(
            original.sidecar.text_fingerprint,
            changed_text.sidecar.text_fingerprint,
        )
        self.assertNotEqual(
            original.sidecar.audio_fingerprint,
            changed_audio.sidecar.audio_fingerprint,
        )

    def test_hashes_audiobook_files_without_requiring_audio_bytes(self):
        markdown = "# Chapter\n\nA story begins here."
        audio_bytes = b"synthetic file-backed audio"
        with tempfile.TemporaryDirectory() as directory:
            audio_path = Path(directory) / "fixture.mp3"
            audio_path.write_bytes(audio_bytes)

            result = build_alignment(
                markdown,
                audio_path,
                (
                    TranscriptWord("story", 0.1, 0.3, 0.99),
                    TranscriptWord("begins", 0.3, 0.6, 0.99),
                    TranscriptWord("here", 0.6, 0.9, 0.99),
                ),
                engine="whisper.cpp",
                engine_version="1.9.6-dev",
            )

        self.assertEqual(
            result.sidecar.audio_fingerprint,
            hashlib.sha256(audio_bytes).hexdigest(),
        )

    def test_skips_yaml_frontmatter_when_selecting_text_anchors(self):
        markdown = (
            "---\n"
            "title: Story\n"
            "---\n"
            "# Chapter\n\n"
            "The story begins here.\n"
        )

        result = build_alignment(
            markdown,
            b"audio",
            (
                TranscriptWord("The", 0.1, 0.3, 0.99),
                TranscriptWord("story", 0.5, 0.8, 0.99),
                TranscriptWord("begins", 0.9, 1.2, 0.99),
            ),
            engine="whisper.cpp",
            engine_version="1.9.6-dev",
        )

        anchor = result.sidecar.anchors[1]
        self.assertEqual(anchor.chapter, "Chapter")
        self.assertEqual(anchor.quote, "story")
        self.assertEqual(anchor.paragraph_index, 0)

    def test_keeps_punctuation_unmatched_and_matches_number_tokens_exactly(self):
        markdown = "# Chapter\n\nThe year 2024 appears here."
        result = build_alignment(
            markdown,
            b"audio",
            (
                TranscriptWord(".", 0.1, 0.2, 0.99),
                TranscriptWord("year", 0.3, 0.5, 0.99),
                TranscriptWord("2024,", 0.5, 0.8, 0.99),
                TranscriptWord("appears", 0.8, 1.1, 0.99),
            ),
            engine="whisper.cpp",
            engine_version="1.9.6-dev",
        )

        self.assertEqual(
            [anchor.quote for anchor in result.sidecar.anchors],
            ["year", "2024", "appears"],
        )
        self.assertEqual(result.unmatched[0].reason, "no matchable text token")

    def test_persists_sidecar_and_unmatched_evidence_as_json(self):
        result = build_alignment(
            "# Chapter\n\nA small river bends east.",
            b"audio",
            (
                TranscriptWord("volcano", 0.1, 0.4, 0.99),
                TranscriptWord("river", 0.5, 0.8, 0.99),
                TranscriptWord("bends", 0.9, 1.2, 0.99),
                TranscriptWord("east", 1.3, 1.5, 0.99),
            ),
            engine="whisper.cpp",
            engine_version="1.9.6-dev",
        )

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "alignment.json"
            save_sidecar(path, result.sidecar)
            saved = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(saved["schema_version"], 1)
        self.assertEqual(saved["anchors"][0]["quote"], "river")
        self.assertEqual(saved["unmatched"][0]["reason"], "no source match within lookahead")

    def test_interrupted_sidecar_write_preserves_previous_file(self):
        result = build_alignment(
            "# Chapter\n\nA short story.",
            b"audio",
            (TranscriptWord("story", 0.1, 0.4, 0.99),),
            engine="whisper.cpp",
            engine_version="1.9.6-dev",
            min_coverage=0.0,  # one-word transcript; only the write path matters
        )

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "alignment.json"
            path.write_text("previous sidecar", encoding="utf-8")
            with patch(
                "generators.reading_reader.alignment.json.dump",
                side_effect=OSError("simulated write interruption"),
            ):
                with self.assertRaisesRegex(OSError, "simulated write interruption"):
                    save_sidecar(path, result.sidecar)

            self.assertEqual(path.read_text(encoding="utf-8"), "previous sidecar")
            self.assertEqual(list(Path(directory).iterdir()), [path])

    def test_parses_whisper_full_json_tokens_into_timed_words(self):
        payload = json.dumps(
            {
                "transcription": [
                    {
                        "tokens": [
                            {
                                "text": " The",
                                "offsets": {"from": 0, "to": 200},
                                "p": 0.99,
                            },
                            {
                                "text": " quick",
                                "offsets": {"from": 200, "to": 400},
                                "p": 0.95,
                            },
                            {
                                "text": " fox.",
                                "offsets": {"from": 400, "to": 650},
                                "p": 0.98,
                            },
                            {"text": "[_EOT_]"},
                        ]
                    }
                ]
            }
        )

        words = parse_whisper_json(payload)

        self.assertEqual([word.text for word in words], ["The", "quick", "fox"])
        self.assertEqual(
            [(word.start, word.end) for word in words],
            [(0.0, 0.2), (0.2, 0.4), (0.4, 0.65)],
        )
        self.assertAlmostEqual(words[1].confidence, 0.95)

    def test_rejects_whisper_json_without_token_timestamps(self):
        payload = json.dumps(
            {"transcription": [{"tokens": [{"text": " word", "p": 0.9}]}]}
        )

        with self.assertRaisesRegex(ValueError, "offsets"):
            parse_whisper_json(payload)

    def test_real_whisper_timestamp_tokens_do_not_reject_the_transcript(self):
        # Token shape copied from real whisper.cpp 1.9.5 --output-json-full output:
        # zero-length special tokens such as [_BEG_] and [_TT_106] bracket the words.
        def token(text, start, end, p):
            return {"text": text, "offsets": {"from": start, "to": end}, "p": p}

        payload = json.dumps(
            {
                "transcription": [
                    {
                        "tokens": [
                            token("[_BEG_]", 0, 0, 0.996163),
                            token(" The", 50, 120, 0.935208),
                            token(" quiet", 240, 520, 0.929382),
                            token(" fox", 640, 730, 0.779532),
                            token(" crossed", 730, 1200, 0.96369),
                            token(" the", 1200, 1400, 0.999094),
                            token(" garden", 1400, 1800, 0.817094),
                            token(" wall", 1800, 2090, 0.877291),
                            token(".", 2090, 2120, 0.911013),
                            token("[_TT_106]", 2120, 2120, 0.147784),
                        ]
                    }
                ]
            }
        )

        words = parse_whisper_json(payload)

        self.assertEqual(
            [word.text for word in words],
            ["The", "quiet", "fox", "crossed", "the", "garden", "wall"],
        )
        markdown = "# Opening\n\nThe quiet fox crossed the garden wall.\n"
        result = build_alignment(
            markdown, b"audio", words, engine="whisper.cpp", engine_version="1.9.5"
        )
        self.assertEqual(alignment_coverage(markdown, result.sidecar), 1.0)
        self.assertEqual(len(result.sidecar.anchors), 7)

    def test_a_word_whisper_could_not_time_stays_unanchored_instead_of_failing_the_book(self):
        # Real whisper.cpp 1.9.6 output on a 32-second clip timed " one" in
        # "write one line" from 27520 to 27520 ms. One untimed word must not fail
        # a whole audiobook's alignment; it is left unanchored, never given a
        # duration it does not have.
        def token(text, start, end, p):
            return {"text": text, "offsets": {"from": start, "to": end}, "p": p}

        payload = json.dumps(
            {
                "transcription": [
                    {
                        "tokens": [
                            token(" write", 27200, 27520, 0.98),
                            token(" one", 27520, 27520, 0.994),
                            token(" line", 27520, 27900, 0.97),
                        ]
                    }
                ]
            }
        )

        words = parse_whisper_json(payload)

        self.assertEqual([word.text for word in words], ["write", "line"])
        self.assertTrue(all(word.end > word.start for word in words))

    def test_a_token_that_ends_before_it_starts_is_still_rejected(self):
        payload = json.dumps(
            {
                "transcription": [
                    {"tokens": [{"text": " back", "offsets": {"from": 900, "to": 400}, "p": 0.9}]}
                ]
            }
        )
        with self.assertRaisesRegex(ValueError, "offsets.to"):
            parse_whisper_json(payload)

    def test_runs_whisper_cli_with_full_json_and_temporary_output(self):
        whisper_json = json.dumps(
            {
                "transcription": [
                    {
                        "tokens": [
                            {
                                "text": " The",
                                "offsets": {"from": 0, "to": 200},
                                "p": 0.99,
                            },
                            {
                                "text": " quick",
                                "offsets": {"from": 200, "to": 400},
                                "p": 0.99,
                            },
                            {
                                "text": " fox.",
                                "offsets": {"from": 400, "to": 600},
                                "p": 0.99,
                            },
                        ]
                    }
                ]
            }
        )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / "whisper-cli"
            model = root / "model.bin"
            audio = root / "fixture.mp3"
            for path in (executable, model, audio):
                path.write_bytes(b"fixture")
            commands = []

            def fake_run(command, **kwargs):
                commands.append((command, kwargs))
                output_prefix = Path(command[command.index("--output-file") + 1])
                output_prefix.with_suffix(".json").write_text(
                    whisper_json, encoding="utf-8"
                )
                return subprocess.CompletedProcess(
                    args=command, returncode=0, stdout="", stderr=""
                )

            words = run_whisper_cli(executable, model, audio, runner=fake_run)

        self.assertEqual([word.text for word in words], ["The", "quick", "fox"])
        command, options = commands[0]
        self.assertIn("--output-json-full", command)
        self.assertIn("--no-prints", command)
        self.assertEqual(options["capture_output"], True)
        self.assertEqual(options["check"], False)


class SidecarNamingAndCoverageTests(unittest.TestCase):
    def test_sidecar_filename_is_derived_from_both_fingerprints(self):
        self.assertEqual(
            sidecar_filename("a" * 64, "b" * 64), "a" * 64 + "-" + "b" * 64 + ".json"
        )
        with self.assertRaises(ValueError):
            sidecar_filename("x", "b" * 64)
        with self.assertRaises(ValueError):
            sidecar_filename("a" * 64, "B" * 64)

    def test_coverage_reports_anchored_share(self):
        markdown = "# Chapter\n\nOne two three four.\n"
        words = tuple(
            TranscriptWord(text, index * 0.4, index * 0.4 + 0.3, 0.98)
            for index, text in enumerate(("One", "two", "three"))
        )
        result = build_alignment(
            markdown, b"audio", words, engine="e", engine_version="1", min_coverage=0.0
        )
        self.assertEqual(alignment_coverage(markdown, result.sidecar), 0.75)

    def test_coverage_of_a_book_with_no_words_is_zero(self):
        result = build_alignment(
            "# Chapter\n\n...\n", b"audio", (), engine="e", engine_version="1",
            min_coverage=0.0,
        )
        self.assertEqual(alignment_coverage("# Chapter\n\n...\n", result.sidecar), 0.0)

    def test_wrong_audio_build_fails_coverage_floor(self):
        markdown = "# Chapter\n\n" + " ".join(f"word{n}" for n in range(24)) + ".\n"
        words = tuple(
            TranscriptWord(f"other{n}", n * 0.4, n * 0.4 + 0.3, 0.98) for n in range(24)
        )
        with self.assertRaisesRegex(CoverageError, r"minimum is 50\.0%"):
            build_alignment(markdown, b"audio", words, engine="e", engine_version="1")

    def test_load_sidecar_round_trips_save_sidecar(self):
        markdown = "# Chapter\n\nOne two three four.\n"
        words = tuple(
            TranscriptWord(text, index * 0.4, index * 0.4 + 0.3, 0.98)
            for index, text in enumerate(("One", "two", "three", "four"))
        )
        sidecar = build_alignment(
            markdown, b"audio", words, engine="e", engine_version="1"
        ).sidecar
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "s.json"
            save_sidecar(path, sidecar)
            self.assertEqual(load_sidecar(path), sidecar)

    def test_load_sidecar_rejects_corrupt_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broken.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "broken.json"):
                load_sidecar(path)
            path.write_text('{"schema_version": 1}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "broken.json"):
                load_sidecar(path)
            with self.assertRaisesRegex(ValueError, "missing.json"):
                load_sidecar(Path(directory) / "missing.json")


if __name__ == "__main__":
    unittest.main()
