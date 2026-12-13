"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");

const {
  beginCapture,
  buildAnnotationPayload,
  describeAlignmentStatus,
  followsPlayback,
  formatClock,
  livePassageAt,
  mapPlaybackTime,
  mapTimeToFocus,
  parseBook,
  parseManualTimeRange,
  playbackSelection,
  pollAlignment,
  watchBuild,
  prepareAlignment,
  selectManualPassage,
  selectionAtPause,
  toggleManualSelection,
} = require("../static/reader.js");

const markdown = [
  "---",
  "title: River",
  "---",
  "# Opening",
  "",
  "The quiet river bends east.",
  "",
  "A heron waits beside the bank.",
  "",
  "## Crossing",
  "",
  "Footsteps fade into the reeds.",
].join("\n");

function anchor(chapter, paragraphIndex, quote, start, end, confidence = 0.96) {
  const paragraph = chapter === "Opening" && paragraphIndex === 0
    ? "The quiet river bends east."
    : "";
  return {
    chapter,
    paragraph_index: paragraphIndex,
    char_start: paragraph.indexOf(quote),
    char_end: paragraph.indexOf(quote) + quote.length,
    quote,
    transcript: quote,
    start,
    end,
    confidence,
  };
}

function sidecar(anchors, unmatched = []) {
  return {
    schema_version: 1,
    text_fingerprint: "a".repeat(64),
    audio_fingerprint: "b".repeat(64),
    engine: "whisper.cpp",
    engine_version: "1.9.6-dev",
    anchors,
    unmatched,
  };
}

test("parses chapter navigation while preserving exact source paragraphs", () => {
  const book = parseBook(markdown);

  assert.deepEqual(book.chapters.map(({ title }) => title), [
    "Opening",
    "Crossing",
  ]);
  assert.equal(book.chapters[0].paragraphs[0].text, "The quiet river bends east.");
  assert.equal(book.chapters[0].paragraphs[1].text, "A heron waits beside the bank.");
  assert.equal(book.chapters[0].paragraphs[0].sourceStart, markdown.indexOf("The quiet"));
});

test("parses H2 sections after frontmatter and gives repeated headings stable unique IDs", () => {
  const source = [
    "---",
    "title: Synthetic title",
    "draft: true",
    "---",
    "## Duplicate Label",
    "",
    "A complete **synthetic paragraph** continues",
    "on its next source line with `inline code` intact.",
    "",
    "## Duplicate Label",
    "",
    "A distinct paragraph belongs to the second section.",
    "",
    "## Gamma Segment",
    "",
    "The final source paragraph remains readable.",
  ].join("\n");

  const firstParse = parseBook(source);
  const secondParse = parseBook(source);

  assert.deepEqual(firstParse.sections.map(({ title }) => title), [
    "Duplicate Label",
    "Duplicate Label",
    "Gamma Segment",
  ]);
  assert.deepEqual(firstParse.sections.map(({ id }) => id), [
    "section-duplicate-label",
    "section-duplicate-label-2",
    "section-gamma-segment",
  ]);
  assert.deepEqual(firstParse.sections.map(({ id }) => id), secondParse.sections.map(({ id }) => id));
  assert.deepEqual(firstParse.sections.map(({ navLabel }) => navLabel), [
    "Duplicate Label (1)",
    "Duplicate Label (2)",
    "Gamma Segment",
  ]);
  assert.ok(firstParse.sections.every((section) => section.level === 2));
  assert.equal(
    firstParse.sections[0].paragraphs[0].text,
    "A complete **synthetic paragraph** continues\non its next source line with `inline code` intact.",
  );
  assert.equal(
    firstParse.sections[1].paragraphs[0].text,
    "A distinct paragraph belongs to the second section.",
  );
  assert.equal(
    firstParse.sections.some((section) => section.paragraphs.some((paragraph) => paragraph.text.includes("title: Synthetic title"))),
    false,
  );
});

test("maps playback to the anchored passage and exposes chapter and audio provenance", () => {
  const book = parseBook(markdown);
  const alignment = sidecar([
    anchor("Opening", 0, "The", 8.2, 8.5),
    anchor("Opening", 0, "quiet", 8.5, 8.9),
    anchor("Opening", 0, "river", 8.9, 9.1),
    anchor("Opening", 0, "bends", 9.3, 9.5),
    anchor("Opening", 0, "east", 9.5, 9.8),
  ]);

  const active = mapPlaybackTime({
    time: 9.2,
    book,
    sidecar: alignment,
    alignmentStatus: "current",
  });

  assert.equal(active.state, "automatic");
  assert.equal(active.passage.chapter, "Opening");
  assert.equal(active.passage.text, "The quiet river bends east.");
  assert.equal(active.passage.start, 8.2);
  assert.equal(active.passage.end, 9.8);
  assert.equal(active.audioPosition, 9.2);
});

test("maps audio time to the timestamped focus word without a WPM clock", () => {
  const book = parseBook(markdown);
  const alignment = sidecar([
    anchor("Opening", 0, "The", 8.2, 8.5),
    anchor("Opening", 0, "quiet", 8.5, 8.9),
    anchor("Opening", 0, "river", 8.9, 9.1),
    anchor("Opening", 0, "bends", 9.3, 9.5),
    anchor("Opening", 0, "east", 9.5, 9.8),
  ]);
  const prepared = prepareAlignment(book, alignment);
  const focus = mapTimeToFocus({
    time: 8.6,
    book,
    sidecar: alignment,
    alignmentStatus: "current",
    prepared,
  });

  assert.equal(focus.mode, "automatic");
  assert.equal(focus.state, "automatic");
  assert.equal(focus.focus.text, "quiet");
  assert.equal(focus.focus.start, 8.5);
  assert.equal(focus.focus.end, 8.9);
  assert.equal(focus.audioPosition, 8.6);
});

test("uses visible manual page mode when focus alignment is missing, stale, uncertain, or between anchors", () => {
  const book = parseBook(markdown);
  const alignment = sidecar([
    anchor("Opening", 0, "river", 4, 5, 0.42),
    anchor("Opening", 0, "bends", 5, 6, 0.95),
    anchor("Opening", 0, "east", 6, 7, 0.95),
  ]);
  const cases = [
    // Each stop tells the reader the way back: align, or pick the passage by hand.
    { time: 4.5, sidecar: null, alignmentStatus: "unavailable", state: "manual", says: /align this book/i },
    { time: 4.5, sidecar: alignment, alignmentStatus: "stale", state: "stale", says: /align this book again/i },
    { time: 4.5, sidecar: alignment, alignmentStatus: "current", state: "uncertain", says: /pick the one you mean/i },
    {
      time: 6.5,
      sidecar: sidecar([
        anchor("Opening", 0, "river", 6, 6.2),
        anchor("Opening", 0, "bends", 6.8, 7),
      ]),
      alignmentStatus: "current",
      state: "gap",
      // A pause between words is ordinary: no instruction, nothing to fix.
      says: /^Between words\.$/,
    },
  ];

  for (const scenario of cases) {
    const result = mapTimeToFocus({ book, ...scenario });
    assert.equal(result.state, scenario.state);
    assert.equal(result.mode, "manual");
    assert.equal(result.focus, null);
    assert.match(result.message, scenario.says);
  }
});

test("keeps stale and low-confidence alignment visible without treating it as automatic", () => {
  const book = parseBook(markdown);
  const lowConfidence = sidecar([
    anchor("Opening", 0, "river", 4, 5, 0.42),
    anchor("Opening", 0, "bends", 5, 6, 0.95),
    anchor("Opening", 0, "east", 6, 7, 0.95),
  ]);

  const stale = mapPlaybackTime({
    time: 4.5,
    book,
    sidecar: lowConfidence,
    alignmentStatus: "stale",
  });
  const uncertain = mapPlaybackTime({
    time: 4.5,
    book,
    sidecar: lowConfidence,
    alignmentStatus: "current",
  });

  assert.equal(stale.state, "stale");
  assert.equal(stale.passage, null);
  // A stale alignment names its recovery.
  assert.match(stale.message, /align this book again/i);
  assert.equal(uncertain.state, "uncertain");
  assert.equal(uncertain.passage.text, "The quiet river bends east.");
  // The reader sees how unsure the alignment is, as a figure.
  assert.match(uncertain.message, /\d+% confident/);
});

test("reports unmatched time spans instead of hiding alignment uncertainty", () => {
  const result = mapPlaybackTime({
    time: 30,
    book: parseBook(markdown),
    sidecar: sidecar([], [{
      transcript: "unheard words",
      start: 29,
      end: 31,
      confidence: 0.3,
      reason: "low-confidence",
    }]),
    alignmentStatus: "current",
  });

  assert.equal(result.state, "unmatched");
  assert.match(result.message, /unheard words/i);
});

test("keeps manual capture available without an alignment and rejects mismatched anchors", () => {
  const book = parseBook(markdown);
  const manual = mapPlaybackTime({
    time: 12,
    book,
    sidecar: null,
    alignmentStatus: "unavailable",
  });
  const invalid = mapPlaybackTime({
    time: 9.3,
    book,
    sidecar: sidecar([{
      ...anchor("Opening", 0, "quiet", 9.2, 9.4),
      char_start: 0,
    }]),
    alignmentStatus: "current",
  });

  assert.equal(manual.state, "manual");
  assert.equal(invalid.state, "stale");
  assert.equal(invalid.passage, null);
});

test("validates Python sidecar character offsets against Unicode source paragraphs", () => {
  const book = parseBook("# Chapter\n\n🌊 river flows east.\n");
  const alignment = sidecar([{
    ...anchor("Chapter", 0, "river", 1, 2),
    char_start: 2,
    char_end: 7,
  }]);

  const active = mapPlaybackTime({
    time: 1.5,
    book,
    sidecar: alignment,
    alignmentStatus: "current",
  });

  assert.equal(active.state, "automatic");
  assert.equal(active.passage.text, "🌊 river flows east.");
});

test("maps repeated H2 section titles to distinct source paragraphs when anchors disambiguate them", () => {
  const firstText = "A copper compass points toward distant hills.";
  const secondText = "A silver compass rests beside quiet water.";
  const book = parseBook([
    "## Duplicate Label",
    "",
    firstText,
    "",
    "## Duplicate Label",
    "",
    secondText,
  ].join("\n"));
  const makeAnchors = (text, words, start) => words.map((word, index) => {
    const charStart = text.indexOf(word);
    return {
      chapter: "Duplicate Label",
      paragraph_index: 0,
      char_start: charStart,
      char_end: charStart + word.length,
      quote: word,
      transcript: word,
      start: start + index * 0.4,
      end: start + index * 0.4 + 0.3,
      confidence: 0.97,
    };
  });
  const alignment = sidecar([
    ...makeAnchors(firstText, ["copper", "points", "distant"], 1),
    ...makeAnchors(secondText, ["silver", "rests", "quiet"], 5),
  ]);
  const firstPassage = mapPlaybackTime({
    time: 1.5,
    book,
    sidecar: alignment,
    alignmentStatus: "current",
  });
  const secondPassage = mapPlaybackTime({
    time: 5.5,
    book,
    sidecar: alignment,
    alignmentStatus: "current",
  });

  assert.equal(firstPassage.state, "automatic");
  assert.equal(firstPassage.passage.sectionId, "section-duplicate-label");
  assert.equal(firstPassage.passage.sectionLabel, "Duplicate Label (1)");
  assert.equal(firstPassage.passage.text, firstText);
  assert.equal(secondPassage.state, "automatic");
  assert.equal(secondPassage.passage.sectionId, "section-duplicate-label-2");
  assert.equal(secondPassage.passage.sectionLabel, "Duplicate Label (2)");
  assert.equal(secondPassage.passage.text, secondText);
});

test("manual selection and pause-for-typing retain the exact confirmed passage", () => {
  const book = parseBook(markdown);
  const paragraph = book.chapters[0].paragraphs[1];
  const selected = selectManualPassage({}, paragraph, {
    start: 44,
    end: 48.5,
    confirmed: true,
  });
  const capture = beginCapture(selected, 46.25);

  assert.equal(capture.mode, "manual");
  assert.equal(capture.paused, true);
  assert.equal(capture.capturePosition, 46.25);
  assert.equal(capture.passage, selected.passage);
  assert.equal(capture.passage.text, "A heron waits beside the bank.");
});

test("automatic capture rejects a stale paragraph selection when playback is in an anchor gap", () => {
  const book = parseBook(markdown);
  const alignment = sidecar([
    anchor("Opening", 0, "river", 6, 6.2),
    anchor("Opening", 0, "bends", 6.8, 7),
  ]);
  const previouslySelected = mapTimeToFocus({
    time: 6.1,
    book,
    sidecar: alignment,
    alignmentStatus: "current",
  });

  assert.equal(previouslySelected.state, "automatic");
  assert.equal(beginCapture(previouslySelected, 6.1).capturePosition, 6.1);
  assert.throws(() => beginCapture(previouslySelected, 6.5), /moved past that word/i);
});

test("manual range parsing rejects blank start or end before numeric conversion", () => {
  assert.throws(() => parseManualTimeRange("", "12"), /passage starts/i);
  assert.throws(() => parseManualTimeRange("10", ""), /passage ends/i);
  assert.throws(() => parseManualTimeRange(" ", "12"), /passage starts/i);
  assert.deepEqual(parseManualTimeRange("10", "12"), { start: 10, end: 12 });
});

test("annotation payload preserves manual source and audio provenance per thought", () => {
  const book = parseBook(markdown);
  const selected = selectManualPassage(
    {},
    book.chapters[0].paragraphs[1],
    { start: 44, end: 48.5, confirmed: true },
  );
  const capture = beginCapture(selected, 46.25);
  const payload = buildAnnotationPayload(capture, {
    body: "The patience of the heron feels deliberate.",
    bookPath: "books/River.md",
    audioPath: "books/River.mp3",
    sessionId: "session-7",
    annotationId: "thought-9",
  });

  assert.deepEqual(payload, {
    annotation_id: "thought-9",
    book_ref: "[[River]]",
    audio_path: "books/River.mp3",
    session_id: "session-7",
    body: "The patience of the heron feels deliberate.",
    chapter: "Opening",
    quote: "A heron waits beside the bank.",
    passage_start: 44,
    passage_end: 48.5,
    capture_position: 46.25,
    alignment: "manual",
    context_before: ["The quiet river bends east."],
    context_after: [],
  });
});

test("annotation payload requires a safe vault-relative audio source path", () => {
  const paragraph = parseBook(markdown).chapters[0].paragraphs[0];
  const capture = beginCapture(
    selectManualPassage({}, paragraph, { start: 10, end: 12, confirmed: true }),
    11,
  );
  const details = {
    body: "Thought",
    bookPath: "books/River.md",
    sessionId: "session-7",
    annotationId: "thought-11",
  };

  assert.throws(() => buildAnnotationPayload(capture, details), /audio before saving/i);
  for (const audioPath of ["/outside.mp3", "../outside.mp3", "C:\\outside.mp3"]) {
    assert.throws(
      () => buildAnnotationPayload(capture, { ...details, audioPath }),
      /audio.*relative|audio.*path/i,
    );
  }
});

test("manual capture rejects an unconfirmed range or a position outside it", () => {
  const paragraph = parseBook(markdown).chapters[0].paragraphs[0];
  const unconfirmed = selectManualPassage({}, paragraph);

  assert.throws(() => beginCapture(unconfirmed, 10), /times by hand/i);
  const selected = selectManualPassage(
    {},
    paragraph,
    { start: 11, end: 13, confirmed: true },
  );
  assert.throws(() => beginCapture(selected, 14), /outside the times set/i);
  assert.throws(() => buildAnnotationPayload({
    ...selected,
    capturePosition: 14,
  }, {
    body: "Thought",
    bookPath: "books/River.md",
    sessionId: "session-7",
    annotationId: "thought-10",
  }), /capture position.*passage range/i);
});

test("uncertain alignment cannot be captured as if it were confirmed automatic mapping", () => {
  const passage = parseBook(markdown).chapters[0].paragraphs[0];
  assert.throws(() => beginCapture({
    mode: "uncertain",
    passage: { ...passage, start: 8, end: 10 },
  }, 9), /unsure.*by hand/i);
});

test("describeAlignmentStatus reports coverage and enables automatic mode only when current", () => {
  const view = describeAlignmentStatus({ status: "current", coverage: 0.82 });
  assert.match(view.label, /82% aligned/);
  assert.equal(view.automatic, true);
});

test("describeAlignmentStatus offers the Align action when nothing is built", () => {
  const view = describeAlignmentStatus({ status: "missing" });
  assert.equal(view.alignEnabled, true);
  assert.equal(view.automatic, false);
  assert.match(view.label, /Align this book/);
});

test("describeAlignmentStatus blocks a second build while one runs and shows elapsed time", () => {
  const view = describeAlignmentStatus({ status: "building", elapsed_seconds: 65 });
  assert.equal(view.alignEnabled, false);
  assert.match(view.label, /Aligning… 1m 05s/);
});

test("describeAlignmentStatus shows the failure reason and allows a retry", () => {
  const view = describeAlignmentStatus({ status: "failed", reason: "boom" });
  assert.match(view.label, /boom/);
  assert.equal(view.alignEnabled, true);
  assert.equal(view.automatic, false);
});

test("describeAlignmentStatus tells the reader the sources changed when stale", () => {
  const view = describeAlignmentStatus({ status: "stale" });
  assert.equal(view.automatic, false);
  assert.match(view.label, /changed/);
});

test("pollAlignment keeps polling through building and reports every status", async () => {
  const sequence = [{ status: "building" }, { status: "building" }, { status: "current" }];
  const seen = [];
  let calls = 0;
  const result = await pollAlignment(
    async () => sequence[calls++],
    (s) => seen.push(s.status),
    async () => {},
  );
  assert.equal(result.status, "current");
  assert.equal(calls, 3);
  assert.deepEqual(seen, ["building", "building", "current"]);
});

test("pollAlignment gives up as failed after consecutive lost contact", async () => {
  let calls = 0;
  const result = await pollAlignment(
    async () => { calls += 1; throw new Error("down"); },
    () => {},
    async () => {},
  );
  assert.equal(calls, 3);
  assert.deepEqual(result, { status: "failed", reason: "lost contact with the reader server" });
});

test("pollAlignment stops when cancelled so a page change leaves no orphan poll", async () => {
  let calls = 0;
  const result = await pollAlignment(
    async () => { calls += 1; return { status: "building" }; },
    () => {},
    async () => {},
    2000,
    3,
    () => calls >= 2,
  );
  assert.equal(calls, 2);
  assert.equal(result.status, "cancelled");
});

test("watchBuild resumes a build already running at load and ends in current", async () => {
  const sequence = [{ status: "building" }, { status: "current", coverage: 0.9 }];
  const shown = [];
  const applied = [];
  let calls = 0;
  await watchBuild({
    fetchStatus: async () => sequence[calls++],
    show: (s) => shown.push(s.status),
    apply: async (s) => applied.push(s.status),
    wait: async () => {},
    cancelled: () => false,
  });
  assert.deepEqual(shown, ["building", "current"]);
  assert.deepEqual(applied, ["current"]);
});

test("watchBuild surfaces a thrown apply error as failed instead of swallowing it", async () => {
  const shown = [];
  await watchBuild({
    fetchStatus: async () => ({ status: "current" }),
    show: (s) => shown.push(s),
    apply: async () => { throw new Error("bad sidecar"); },
    wait: async () => {},
    cancelled: () => false,
  });
  assert.deepEqual(shown.at(-1), { status: "failed", reason: "bad sidecar" });
});

test("watchBuild applies nothing once cancelled by a later load", async () => {
  const applied = [];
  await watchBuild({
    fetchStatus: async () => ({ status: "building" }),
    show: () => {},
    apply: async (s) => applied.push(s),
    wait: async () => {},
    cancelled: () => true,
  });
  assert.deepEqual(applied, []);
});

test("a reader loaded before the first spoken word still follows playback once it starts", () => {
  const book = parseBook(markdown);
  const alignment = sidecar([
    anchor("Opening", 0, "The", 0.05, 0.12),
    anchor("Opening", 0, "quiet", 0.24, 0.52),
  ]);
  const prepared = prepareAlignment(book, alignment);
  let selected = null;
  let focus = null;
  // Load renders time 0.00, in the silence before the first word; playback then reaches 0.30.
  for (const time of [0, 0.3]) {
    assert.equal(followsPlayback(selected, false), true, `playback stopped driving the page at ${time}s`);
    focus = mapTimeToFocus({ time, book, sidecar: alignment, alignmentStatus: "current", prepared });
    selected = playbackSelection(focus);
  }
  assert.equal(focus.mode, "automatic");
  assert.equal(focus.focus.text, "quiet");
  assert.equal(selected.mode, "automatic");
});

test("a passage the user picks still stops playback from moving the page", () => {
  const book = parseBook(markdown);
  const picked = selectManualPassage(null, book.sections[0].paragraphs[0]);
  assert.equal(followsPlayback(picked, false), false);
  assert.equal(followsPlayback(null, true), false);
});

function riverAlignment() {
  return sidecar([
    anchor("Opening", 0, "The", 8.2, 8.5),
    anchor("Opening", 0, "quiet", 8.5, 8.9),
    anchor("Opening", 0, "river", 8.9, 9.1),
    anchor("Opening", 0, "bends", 9.3, 9.5),
    anchor("Opening", 0, "east", 9.5, 9.8),
  ]);
}

function pauseAt(time, selectedState, alignment = riverAlignment()) {
  const book = parseBook(markdown);
  return selectionAtPause({
    time,
    book,
    sidecar: alignment,
    alignmentStatus: "current",
    prepared: prepareAlignment(book, alignment),
    selectedState,
  });
}

test("a pause a moment after the last screen update still captures the word being spoken", () => {
  const book = parseBook(markdown);
  const alignment = riverAlignment();
  // The page last updated during "quiet"; the listener pauses during "river".
  const lastTick = playbackSelection(mapTimeToFocus({
    time: 8.6, book, sidecar: alignment, alignmentStatus: "current", prepared: prepareAlignment(book, alignment),
  }));
  assert.throws(() => beginCapture(lastTick, 8.95), /moved past that word/i);

  const capture = beginCapture(pauseAt(8.95, lastTick), 8.95);
  assert.equal(capture.mode, "automatic");
  assert.equal(capture.focus.text, "river");
  assert.equal(capture.passage.text, "The quiet river bends east.");
});

test("a pause between two words of a confirmed passage still captures that passage", () => {
  const selection = pauseAt(9.2, null);
  assert.equal(selection.mode, "automatic");
  assert.equal(selection.focus, null);
  const capture = beginCapture(selection, 9.2);
  assert.equal(capture.passage.text, "The quiet river bends east.");
  assert.equal(capture.capturePosition, 9.2);
  assert.throws(() => beginCapture(selection, 12), /outside the times set/i);
});

test("a pause outside any confirmed passage captures nothing, and a passage the user picked is kept", () => {
  assert.equal(pauseAt(2, null), null);
  const book = parseBook(markdown);
  const picked = selectManualPassage(null, book.chapters[0].paragraphs[1]);
  assert.equal(pauseAt(9.2, picked), picked);
});

test("clicking the picked paragraph again hands the page back to the audio", () => {
  const book = parseBook(markdown);
  const [first, second] = book.chapters[0].paragraphs;
  const picked = toggleManualSelection(null, first);
  assert.equal(picked.mode, "manual");
  assert.equal(picked.passage.text, first.text);
  assert.equal(toggleManualSelection(picked, first), null);
  assert.equal(toggleManualSelection(picked, second).passage.text, second.text);
});

test("audio positions read as clock time a listener can find on the player", () => {
  assert.equal(formatClock(0), "0:00");
  assert.equal(formatClock(42.7), "0:42");
  assert.equal(formatClock(61), "1:01");
  assert.equal(formatClock(3761.9), "1:02:41");
  assert.equal(formatClock(Number.NaN), "0:00");
});

test("before the first spoken word and after the last, the reader is waiting, not failing", () => {
  const book = parseBook(markdown);
  const alignment = riverAlignment();
  const at = (time) => mapPlaybackTime({
    time, book, sidecar: alignment, alignmentStatus: "current", prepared: prepareAlignment(book, alignment),
  });
  assert.equal(at(2).state, "waiting");
  assert.equal(at(2).passage, null);
  assert.equal(at(12).state, "waiting");
  assert.equal(at(8.6).state, "automatic");
});

test("hand-entered times accept the clock form the player shows, as well as seconds", () => {
  assert.deepEqual(parseManualTimeRange("1:02:41", "1:02:47.5"), { start: 3761, end: 3767.5 });
  assert.deepEqual(parseManualTimeRange("2:05", "125.5"), { start: 125, end: 125.5 });
  assert.deepEqual(parseManualTimeRange("12", "14"), { start: 12, end: 14 });
  assert.throws(() => parseManualTimeRange("1:75", "2:00"), /start/i);
  assert.throws(() => parseManualTimeRange("ten", "12"), /start/i);
  assert.throws(() => parseManualTimeRange("0:10", "0:10"), /end.*after/i);
});

test("the passage being narrated stays live through a pause between words, and nothing is live past the narration", () => {
  const book = parseBook(markdown);
  const alignment = riverAlignment();
  const at = (time) => livePassageAt({
    time, book, sidecar: alignment, alignmentStatus: "current", prepared: prepareAlignment(book, alignment),
  });
  const gap = at(9.2);
  assert.ok(gap, "a word gap inside a passage keeps that passage live");
  assert.equal(gap.text, at(9.4).text);
  assert.equal(at(12), null);
  assert.equal(livePassageAt({ time: 9.2, book, sidecar: null, alignmentStatus: "unavailable" }), null);
});
