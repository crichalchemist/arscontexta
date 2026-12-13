"use strict";

(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.ReaderLogic = api;
  if (root && root.document) api.mount(root.document);
})(typeof globalThis === "object" ? globalThis : this, function () {
  const CONFIDENCE_THRESHOLD = 0.65;
  const FINGERPRINT_RE = /^[0-9a-f]{64}$/;

  function headingSlug(title) {
    const slug = title
      .normalize("NFKD")
      .toLowerCase()
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/[^\p{Letter}\p{Number}]+/gu, "-")
      .replace(/^-|-$/g, "");
    return slug || "section";
  }

  function parseBook(markdown) {
    if (typeof markdown !== "string") throw new TypeError("Book content must be text.");
    const lines = markdown.split("\n");
    const offsets = [];
    let offset = 0;
    for (const line of lines) {
      offsets.push(offset);
      offset += line.length + 1;
    }

    let firstLine = 0;
    if (lines[0] && lines[0].replace(/\r$/, "").trim() === "---") {
      const closing = lines.findIndex(
        (line, index) => index > 0 && ["---", "..."].includes(line.replace(/\r$/, "").trim()),
      );
      if (closing > 0) firstLine = closing + 1;
    }

    const sections = [];
    const slugCounts = new Map();
    let currentSection = {
      id: null,
      title: "Untitled",
      level: 0,
      headingStart: null,
      paragraphs: [],
      hasHeading: false,
    };
    let paragraphLines = [];
    let paragraphIndex = 0;

    function assignSectionId(section) {
      if (section.id) return;
      const slug = headingSlug(section.title);
      const occurrence = (slugCounts.get(slug) || 0) + 1;
      slugCounts.set(slug, occurrence);
      section.id = `section-${slug}${occurrence > 1 ? `-${occurrence}` : ""}`;
    }

    function flushParagraph() {
      if (!paragraphLines.length) return;
      const text = paragraphLines.map(({ text }) => text).join("\n");
      if (text.trim()) {
        assignSectionId(currentSection);
        const paragraph = {
          chapter: currentSection.title,
          sectionId: currentSection.id,
          paragraphIndex,
          text,
          sourceStart: paragraphLines[0].sourceStart,
          contextBefore: [],
          contextAfter: [],
        };
        currentSection.paragraphs.push(paragraph);
        paragraphIndex += 1;
      }
      paragraphLines = [];
    }

    function flushSection() {
      flushParagraph();
      if (currentSection.hasHeading || currentSection.paragraphs.length) {
        assignSectionId(currentSection);
        sections.push(currentSection);
      }
    }

    for (let index = firstLine; index < lines.length; index += 1) {
      const rawLine = lines[index];
      const line = rawLine.replace(/\r$/, "");
      const heading = /^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$/.exec(line);
      if (heading) {
        flushSection();
        const title = heading[2].trim();
        currentSection = {
          id: null,
          title,
          level: heading[1].length,
          headingStart: offsets[index],
          paragraphs: [],
          hasHeading: true,
        };
        assignSectionId(currentSection);
        paragraphIndex = 0;
      } else if (line.trim()) {
        paragraphLines.push({ text: line, sourceStart: offsets[index] });
      } else {
        flushParagraph();
      }
    }
    flushSection();

    const titleCounts = new Map();
    for (const section of sections) {
      titleCounts.set(section.title, (titleCounts.get(section.title) || 0) + 1);
    }
    const titleOccurrences = new Map();
    for (const section of sections) {
      const occurrence = (titleOccurrences.get(section.title) || 0) + 1;
      titleOccurrences.set(section.title, occurrence);
      section.navLabel = titleCounts.get(section.title) > 1
        ? `${section.title} (${occurrence})`
        : section.title;
      for (let index = 0; index < section.paragraphs.length; index += 1) {
        const paragraph = section.paragraphs[index];
        paragraph.sectionLabel = section.navLabel;
        if (index > 0) paragraph.contextBefore.push(section.paragraphs[index - 1].text);
        if (index + 1 < section.paragraphs.length) {
          paragraph.contextAfter.push(section.paragraphs[index + 1].text);
        }
      }
    }
    let sourceOrder = 0;
    sections.forEach((section, sectionIndex) => {
      section.index = sectionIndex;
      section.paragraphs.forEach((paragraph) => {
        paragraph.sectionIndex = sectionIndex;
        paragraph.sourceOrder = sourceOrder;
        sourceOrder += 1;
      });
    });
    return { sections, chapters: sections };
  }

  function validSidecar(sidecar, book) {
    if (
      !sidecar ||
      sidecar.schema_version !== 1 ||
      !FINGERPRINT_RE.test(sidecar.text_fingerprint || "") ||
      !FINGERPRINT_RE.test(sidecar.audio_fingerprint || "") ||
      typeof sidecar.engine !== "string" ||
      !sidecar.engine ||
      typeof sidecar.engine_version !== "string" ||
      !sidecar.engine_version ||
      !Array.isArray(sidecar.anchors) ||
      !Array.isArray(sidecar.unmatched)
    ) return false;
    let previousStart = -1;
    let previousEnd = -1;
    const anchorsValid = sidecar.anchors.every((anchor) => {
      const valid =
        anchor &&
        typeof anchor.chapter === "string" &&
        anchor.chapter.trim() &&
        Number.isInteger(anchor.paragraph_index) &&
        anchor.paragraph_index >= 0 &&
        Number.isInteger(anchor.char_start) &&
        anchor.char_start >= 0 &&
        Number.isInteger(anchor.char_end) &&
        anchor.char_end > anchor.char_start &&
        typeof anchor.quote === "string" &&
        anchor.quote.trim() &&
        typeof anchor.transcript === "string" &&
        anchor.transcript.trim() &&
        Number.isFinite(anchor.start) &&
        Number.isFinite(anchor.end) &&
        anchor.start >= previousStart &&
        anchor.end >= previousEnd &&
        anchor.end > anchor.start &&
        Number.isFinite(anchor.confidence) &&
        anchor.confidence >= 0 &&
        anchor.confidence <= 1;
      if (!valid) return false;
      previousStart = anchor.start;
      previousEnd = anchor.end;
      if (book) {
        const candidates = findParagraphCandidates(book, anchor.chapter, anchor.paragraph_index);
        if (!candidates.some((paragraph) => anchorMatchesParagraph(anchor, paragraph))) return false;
      }
      return true;
    });
    let previousUnmatchedStart = -1;
    let previousUnmatchedEnd = -1;
    const unmatchedValid = sidecar.unmatched.every((span) => {
      const valid =
        span &&
        typeof span.transcript === "string" &&
        span.transcript.trim() &&
        Number.isFinite(span.start) &&
        Number.isFinite(span.end) &&
        span.start >= previousUnmatchedStart &&
        span.end >= previousUnmatchedEnd &&
        span.end > span.start &&
        Number.isFinite(span.confidence) &&
        span.confidence >= 0 &&
        span.confidence <= 1 &&
        typeof span.reason === "string" &&
        span.reason.trim();
      if (!valid) return false;
      previousUnmatchedStart = span.start;
      previousUnmatchedEnd = span.end;
      return true;
    });
    return anchorsValid && unmatchedValid;
  }

  function findParagraphCandidates(book, chapterName, paragraphIndex) {
    return book.sections
      .filter((section) => section.title === chapterName)
      .map((section) => section.paragraphs[paragraphIndex])
      .filter(Boolean);
  }

  function anchorMatchesParagraph(anchor, paragraph) {
    const sourceCharacters = Array.from(paragraph.text);
    return (
      anchor.char_end <= sourceCharacters.length &&
      sourceCharacters.slice(anchor.char_start, anchor.char_end).join("") === anchor.quote
    );
  }

  function anchorSegments(book, anchors) {
    const segments = [];
    let current = [];
    let currentKey = null;
    let previousCharacterStart = -1;
    let previousSourceOrder = -1;

    function finishSegment() {
      if (!current.length) return;
      const candidates = findParagraphCandidates(
        book,
        current[0].chapter,
        current[0].paragraph_index,
      ).filter((paragraph) =>
        current.every((anchor) => anchorMatchesParagraph(anchor, paragraph)),
      );
      const orderedCandidates = candidates.filter(
        (paragraph) => paragraph.sourceOrder > previousSourceOrder,
      );
      const start = Math.min(...current.map((anchor) => anchor.start));
      const end = Math.max(...current.map((anchor) => anchor.end));
      const confidence = Math.min(...current.map((anchor) => anchor.confidence));
      const paragraph = orderedCandidates.length === 1 ? orderedCandidates[0] : null;
      segments.push({
        start,
        end,
        confidence,
        paragraph,
        ambiguous: orderedCandidates.length !== 1,
        anchors: current,
      });
      if (paragraph) previousSourceOrder = paragraph.sourceOrder;
      current = [];
    }

    for (const anchor of anchors) {
      const key = `${anchor.chapter}\u0000${anchor.paragraph_index}`;
      if (
        current.length &&
        (key !== currentKey || anchor.char_start < previousCharacterStart)
      ) finishSegment();
      current.push(anchor);
      currentKey = key;
      previousCharacterStart = anchor.char_start;
    }
    finishSegment();
    return segments;
  }

  function prepareAlignment(book, sidecar) {
    const valid = validSidecar(sidecar, book);
    return {
      book,
      sidecar,
      valid,
      segments: valid ? anchorSegments(book, sidecar.anchors) : [],
      unmatched: valid ? sidecar.unmatched : [],
    };
  }

  function findContainingRange(ranges, time) {
    let low = 0;
    let high = ranges.length - 1;
    let candidateIndex = -1;
    while (low <= high) {
      const middle = Math.floor((low + high) / 2);
      if (ranges[middle].start <= time) {
        candidateIndex = middle;
        low = middle + 1;
      } else {
        high = middle - 1;
      }
    }
    if (candidateIndex < 0) return null;
    const candidate = ranges[candidateIndex];
    return time <= candidate.end ? candidate : null;
  }

  function mapPlaybackTime({
    time,
    book,
    sidecar,
    alignmentStatus,
    minConfidence = CONFIDENCE_THRESHOLD,
    prepared,
  }) {
    if (!Number.isFinite(time) || time < 0) {
      return { state: "unmatched", passage: null, message: "The audio position isn't available yet." };
    }
    if (!sidecar) {
      return { state: "manual", passage: null, message: "This book isn't aligned yet, so the page won't follow the audio. Choose Align this book." };
    }
    if (alignmentStatus !== "current") {
      return {
        state: "stale",
        passage: null,
        message: alignmentStatus === "stale"
          ? "The book or audio changed since it was aligned. Align this book again to follow the audio."
          : "This alignment couldn't be checked against the book. Align this book again to follow the audio.",
      };
    }
    const alignment = prepared && prepared.book === book && prepared.sidecar === sidecar
      ? prepared
      : prepareAlignment(book, sidecar);
    if (!alignment.valid) {
      return { state: "stale", passage: null, message: "This alignment can't be read. Align this book again to follow the audio." };
    }

    const unmatched = findContainingRange(alignment.unmatched, time);
    if (unmatched) {
      return {
        state: "unmatched",
        passage: null,
        unmatched,
        message: `The narration here (“${unmatched.transcript}”) isn't in the book text.`,
      };
    }

    const activeGroup = findContainingRange(alignment.segments, time);
    if (activeGroup) {
      if (activeGroup.ambiguous || !activeGroup.paragraph) {
        return {
          state: "uncertain",
          passage: null,
          message: "This passage appears more than once in the book. Pick the one you mean.",
        };
      }
      const passage = {
        ...activeGroup.paragraph,
        start: activeGroup.start,
        end: activeGroup.end,
        confidence: activeGroup.confidence,
      };
      if (activeGroup.confidence < minConfidence) {
        return {
          state: "uncertain",
          passage,
          message: `The alignment is unsure of this passage (${Math.round(activeGroup.confidence * 100)}% confident). Pick the one you mean.`,
        };
      }
      return { state: "automatic", passage, audioPosition: time, message: "Automatic alignment." };
    }
    // Before the first aligned passage (an intro, a publisher preamble) and after the
    // last, nothing is wrong: the reader is waiting for the narration.
    const segments = alignment.segments || [];
    if (segments.length && time < segments[0].start) {
      return { state: "waiting", passage: null, message: "Ready. The page follows from the first spoken word." };
    }
    if (segments.length && time > segments[segments.length - 1].end) {
      return { state: "waiting", passage: null, message: "The narration is past the last aligned passage." };
    }
    return { state: "unmatched", passage: null, message: "No passage matches this point in the audio." };
  }

  function mapTimeToFocus(options) {
    const { time, book, sidecar, alignmentStatus, minConfidence = CONFIDENCE_THRESHOLD, prepared } = options;
    const passageResult = mapPlaybackTime({
      time,
      book,
      sidecar,
      alignmentStatus,
      minConfidence,
      prepared,
    });
    if (passageResult.state !== "automatic") {
      return {
        ...passageResult,
        mode: "manual",
        focus: null,
      };
    }

    const alignment = prepared && prepared.book === book && prepared.sidecar === sidecar
      ? prepared
      : prepareAlignment(book, sidecar);
    const segment = findContainingRange(alignment.segments, time);
    const anchor = segment && findContainingRange(segment.anchors, time);
    if (!anchor || anchor.confidence < minConfidence) {
      return {
        state: "gap",
        mode: "manual",
        passage: passageResult.passage,
        focus: null,
        message: "Between words.",
      };
    }

    return {
      state: "automatic",
      mode: "automatic",
      passage: passageResult.passage,
      audioPosition: time,
      focus: {
        text: anchor.quote,
        start: anchor.start,
        end: anchor.end,
        confidence: anchor.confidence,
        chapter: anchor.chapter,
        sectionId: passageResult.passage.sectionId,
        paragraphIndex: anchor.paragraph_index,
        charStart: anchor.char_start,
        charEnd: anchor.char_end,
      },
      message: "Audio-timestamped focus word.",
    };
  }

  // Playback drives the page unless the user is typing or has picked a passage.
  function followsPlayback(selectedState, typingStarted) {
    return !typingStarted && (!selectedState || selectedState.mode !== "manual");
  }

  // The selection one playback tick leaves behind. A tick with no confirmed passage
  // selects nothing: marking it "manual" would read as a user's pick and stop
  // playback from driving the page for good, as at load, before the first word.
  function playbackSelection(focusResult) {
    return focusResult.state === "automatic" ? { ...focusResult, mode: "automatic" } : null;
  }

  // What a pause anchors to, mapped at the pause itself rather than at the last screen
  // update, which can be a word behind. A passage the user picked wins. Otherwise the
  // spoken word anchors it; between words of a confirmed passage, the passage does.
  function selectionAtPause(options) {
    const { selectedState, ...timing } = options;
    if (selectedState && selectedState.mode === "manual") return selectedState;
    const word = playbackSelection(mapTimeToFocus(timing));
    if (word) return word;
    const passage = mapPlaybackTime(timing);
    if (passage.state === "automatic") return { ...passage, mode: "automatic", focus: null };
    if (passage.state === "uncertain") return { ...passage, mode: "uncertain" };
    return null;
  }

  // A paragraph click picks that passage; clicking the picked one again gives the page
  // back to the audio.
  function toggleManualSelection(selectedState, paragraph) {
    const passage = selectedState && selectedState.mode === "manual" && selectedState.passage;
    if (
      passage &&
      passage.sectionId === paragraph.sectionId &&
      passage.paragraphIndex === paragraph.paragraphIndex
    ) {
      return null;
    }
    return selectManualPassage(selectedState, paragraph);
  }

  function selectManualPassage(state, paragraph, timeRange) {
    if (!paragraph || typeof paragraph.text !== "string") {
      throw new Error("Pick a passage in the text first.");
    }
    const range = timeRange || {};
    const confirmed =
      range.confirmed === true &&
      Number.isFinite(range.start) &&
      Number.isFinite(range.end) &&
      range.start >= 0 &&
      range.end > range.start;
    return {
      ...(state || {}),
      mode: "manual",
      paused: Boolean(state && state.paused),
      passage: {
        ...paragraph,
        start: confirmed ? range.start : null,
        end: confirmed ? range.end : null,
        confidence: null,
        rangeConfirmed: confirmed,
      },
    };
  }

  // The passage the audio is in. Passage-level, not word-level: the word result is not
  // automatic in a pause between words, and keying the highlight on it made the live
  // passage flicker off at every gap.
  function livePassageAt(timing) {
    const result = mapPlaybackTime(timing);
    return result.state === "automatic" ? result.passage : null;
  }

  // Whole seconds as m:ss, or h:mm:ss from an hour on, matching the player's clock.
  function formatClock(seconds) {
    const total = Number.isFinite(seconds) && seconds > 0 ? Math.floor(seconds) : 0;
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const secs = String(total % 60).padStart(2, "0");
    return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${secs}` : `${minutes}:${secs}`;
  }

  // Accepts h:mm:ss, m:ss or plain seconds; returns seconds, or NaN when unreadable.
  function parseClock(value) {
    const parts = value.trim().split(":");
    if (parts.length > 3 || parts.some((part) => !/^\d+(\.\d+)?$/.test(part))) return Number.NaN;
    const numbers = parts.map(Number);
    if (numbers.slice(1).some((part) => part >= 60)) return Number.NaN;
    return numbers.reduce((total, part) => total * 60 + part, 0);
  }

  function parseManualTimeRange(startValue, endValue) {
    if (typeof startValue !== "string" || !startValue.trim()) {
      throw new Error("Enter where the passage starts.");
    }
    if (typeof endValue !== "string" || !endValue.trim()) {
      throw new Error("Enter where the passage ends.");
    }
    const start = parseClock(startValue);
    const end = parseClock(endValue);
    if (!Number.isFinite(start)) {
      throw new Error("Write the start as 1:02:41 or as seconds.");
    }
    if (!Number.isFinite(end)) {
      throw new Error("Write the end as 1:02:41 or as seconds.");
    }
    if (end <= start) {
      throw new Error("The end must come after the start.");
    }
    return { start, end };
  }

  function safeAudioPath(value) {
    if (typeof value !== "string" || !value.trim()) {
      throw new Error("Open the book's audio before saving.");
    }
    const path = value.trim();
    const parts = path.split("/");
    if (
      path.startsWith("/") ||
      path.includes("\\") ||
      path.includes("\0") ||
      /^[A-Za-z]:/.test(path) ||
      parts.some((part) => !part || part === "." || part === "..")
    ) {
      throw new Error("Audio path must be a safe relative vault path.");
    }
    return path;
  }

  function beginCapture(state, audioPosition) {
    if (!state || !state.passage) throw new Error("Pick a passage in the text first.");
    if (!["automatic", "manual"].includes(state.mode)) {
      throw new Error("The alignment is unsure here. Pick the passage in the text and set its times by hand.");
    }
    if (state.mode === "manual" && !state.passage.rangeConfirmed) {
      throw new Error("Set this passage's times by hand before writing.");
    }
    if (!Number.isFinite(audioPosition) || audioPosition < 0) {
      throw new Error("The audio position isn't available yet.");
    }
    // A word anchor must still hold at the capture position. A passage-level anchor (no
    // word, between words of a confirmed passage) is bounded by the passage range below.
    if (state.mode === "automatic" && state.focus !== null) {
      const anchor = state.focus;
      if (
        !anchor ||
        !Number.isFinite(anchor.start) ||
        !Number.isFinite(anchor.end) ||
        audioPosition < anchor.start ||
        audioPosition > anchor.end
      ) {
        throw new Error("The audio has moved past that word. Pick the passage in the text.");
      }
    }
    if (audioPosition < state.passage.start || audioPosition > state.passage.end) {
      throw new Error("The audio is outside the times set for this passage. Check them, or pause inside them.");
    }
    return {
      ...state,
      paused: true,
      capturePosition: audioPosition,
    };
  }

  function buildAnnotationPayload(capture, details) {
    if (!capture || !capture.passage) throw new Error("Pick a passage in the text first.");
    const { passage } = capture;
    const body = details.body;
    if (typeof body !== "string" || !body.trim()) throw new Error("Write a thought before saving.");
    if (capture.mode === "manual" && !passage.rangeConfirmed) {
      throw new Error("Confirm the manual passage time range before capture.");
    }
    if (
      !Number.isFinite(passage.start) ||
      !Number.isFinite(passage.end) ||
      !Number.isFinite(capture.capturePosition) ||
      capture.capturePosition < passage.start ||
      capture.capturePosition > passage.end
    ) throw new Error("Capture position must be within the passage range.");

    const filename = String(details.bookPath || "").split("/").pop() || "";
    const basename = filename.replace(/\.md$/i, "").trim();
    if (!basename) throw new Error("Open a book before saving.");
    const audioPath = safeAudioPath(details.audioPath);
    const contextBefore = Array.isArray(passage.contextBefore) ? passage.contextBefore : [];
    const contextAfter = Array.isArray(passage.contextAfter) ? passage.contextAfter : [];
    const beforeCount = Math.min(2, contextBefore.length);
    const afterCount = Math.min(2 - beforeCount, contextAfter.length);

    return {
      annotation_id: details.annotationId,
      book_ref: `[[${basename}]]`,
      audio_path: audioPath,
      session_id: details.sessionId,
      body: body.trim(),
      chapter: passage.chapter,
      quote: passage.text,
      passage_start: passage.start,
      passage_end: passage.end,
      capture_position: capture.capturePosition,
      alignment: capture.mode,
      context_before: contextBefore.slice(-beforeCount),
      context_after: contextAfter.slice(0, afterCount),
    };
  }

  function describeAlignmentStatus(status) {
    const state = (status && status.status) || "missing";
    if (state === "current") {
      const percent = Math.round((Number(status.coverage) || 0) * 100);
      return { label: `${percent}% aligned`, alignEnabled: false, automatic: true };
    }
    if (state === "building") {
      const total = Math.max(0, Math.floor(Number(status.elapsed_seconds) || 0));
      const seconds = String(total % 60).padStart(2, "0");
      return { label: `Aligning… ${Math.floor(total / 60)}m ${seconds}s`, alignEnabled: false, automatic: false };
    }
    if (state === "failed") {
      return { label: `Alignment failed: ${status.reason || "unknown reason"}`, alignEnabled: true, automatic: false };
    }
    if (state === "stale") {
      return {
        label: "The book or audio changed since this alignment was built. Align this book again.",
        alignEnabled: true,
        automatic: false,
      };
    }
    return { label: "Not aligned yet. Align this book to follow the audio automatically.", alignEnabled: true, automatic: false };
  }

  async function pollAlignment(fetchStatus, onStatus, wait, intervalMs = 2000, maxErrors = 3, cancelled = () => false) {
    let errors = 0;
    for (;;) {
      if (cancelled()) return { status: "cancelled" };
      let status;
      try {
        status = await fetchStatus();
        errors = 0;
      } catch {
        errors += 1;
        if (errors >= maxErrors) return { status: "failed", reason: "lost contact with the reader server" };
        await wait(intervalMs);
        continue;
      }
      if (cancelled()) return { status: "cancelled" };
      onStatus(status);
      if (status.status !== "building") return status;
      await wait(intervalMs);
    }
  }

  async function watchBuild({ fetchStatus, show, apply, wait, cancelled, intervalMs = 2000, maxErrors = 3 }) {
    try {
      const final = await pollAlignment(
        fetchStatus,
        (status) => { if (!cancelled()) show(status); },
        wait,
        intervalMs,
        maxErrors,
        cancelled,
      );
      if (cancelled()) return;
      await apply(final);
    } catch (error) {
      if (!cancelled()) show({ status: "failed", reason: error.message });
    }
  }

  function mount(document) {
    const form = document.getElementById("load-form");
    if (!form) return;
    const elements = {
      bookPath: document.getElementById("book-path"),
      audioPath: document.getElementById("audio-path"),
      alignButton: document.getElementById("align-book"),
      alignmentStatus: document.getElementById("alignment-status"),
      status: document.getElementById("status"),
      focusDisplay: document.getElementById("focus-display"),
      focusMode: document.getElementById("focus-mode"),
      focusWord: document.getElementById("focus-word"),
      focusCue: document.getElementById("focus-cue"),
      focalCueToggle: document.getElementById("focal-cue-toggle"),
      focusMessage: document.getElementById("focus-message"),
      sectionNav: document.getElementById("section-nav"),
      sectionSelect: document.getElementById("section-select"),
      paragraphs: document.getElementById("paragraphs"),
      audio: document.getElementById("audio"),
      provenance: document.getElementById("provenance"),
      rangeStart: document.getElementById("range-start"),
      rangeEnd: document.getElementById("range-end"),
      confirmRange: document.getElementById("confirm-range"),
      thought: document.getElementById("thought"),
      saveThought: document.getElementById("save-thought"),
      sessionLabel: document.getElementById("session-label"),
      currentPassage: document.getElementById("current-passage"),
      mode: document.getElementById("mode"),
      followAudio: document.getElementById("follow-audio"),
      discardThought: document.getElementById("discard-thought"),
      bookTitle: document.getElementById("book-title"),
      openBook: document.getElementById("open-book"),
      sectionTitle: document.getElementById("section-title"),
      captureStatus: document.getElementById("capture-status"),
      playPause: document.getElementById("play-pause"),
      skipBack: document.getElementById("skip-back"),
      skipForward: document.getElementById("skip-forward"),
      scrub: document.getElementById("scrub"),
      timeNow: document.getElementById("time-now"),
      timeTotal: document.getElementById("time-total"),
      speed: document.getElementById("speed"),
      manualRange: document.getElementById("manual-range"),
      rules: document.getElementById("rules"),
      dock: document.querySelector(".dock"),
    };
    let book;
    let sidecar = null;
    let preparedAlignment = null;
    let alignmentStatus = "unavailable";
    let bookPath = "";
    let audioPath = "";
    let token = "";
    let sessionId = "";
    let selectedState = null;
    let captureState = null;
    let activeSection = 0;
    let typingStarted = false;
    // Whether the audio was playing when capture paused it, so leaving capture resumes it.
    let resumeAfterCapture = false;
    // Thoughts saved this session for the loaded pair; they hang beside their passages.
    let sessionNotes = [];
    let renderedSection = -1;
    let renderedNotes = -1;
    let lastLiveKey = "";
    // The passage the audio is in, from passage-level mapping: it stays live between
    // words, and clears when the audio leaves every aligned passage.
    let livePassage = null;
    let followPausedUntil = 0;
    let scrubbing = false;
    let lastFocusResult = {
      state: "manual",
      mode: "manual",
      message: "Open a book to begin.",
    };

    const say = (message, kind = "info") => {
      elements.status.textContent = message;
      elements.status.dataset.kind = kind;
    };
    const note = (message, kind = "info") => {
      elements.captureStatus.textContent = message;
      elements.captureStatus.dataset.kind = kind;
    };
    const request = async (path, options) => {
      const response = await fetch(path, options);
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}));
        throw new Error(payload.error || `Request failed (${response.status}).`);
      }
      return response;
    };
    const clear = (node) => node.replaceChildren();

    let alignRun = 0;
    const alignmentQuery = () => new URLSearchParams({ book: bookPath, audio: audioPath }).toString();
    const fetchAlignmentStatus = async () => {
      const response = await request(`/api/alignment/status?${alignmentQuery()}`);
      return response.json();
    };
    const showAlignment = (status) => {
      const view = describeAlignmentStatus(status);
      elements.alignmentStatus.textContent = view.label;
      elements.alignmentStatus.dataset.kind = status.status === "failed" ? "error" : "info";
      elements.alignButton.disabled = !view.alignEnabled;
      alignmentStatus = status.status === "current" ? alignmentStatus : status.status;
    };
    // Fetches the sidecar only when the server reports it current, then switches to automatic mode.
    const applyAlignmentStatus = async (status) => {
      if (status.status !== "current") {
        sidecar = null;
        alignmentStatus = status.status;
        showAlignment(status);
        return;
      }
      const loaded = await (await request(`/api/alignment?${alignmentQuery()}`)).json();
      if (!validSidecar(loaded, book)) {
        sidecar = null;
        alignmentStatus = "stale";
        showAlignment({ status: "failed", reason: "alignment anchors do not match the source text" });
        return;
      }
      sidecar = loaded;
      alignmentStatus = "current";
      showAlignment(status);
    };

    const followBuild = (run) => watchBuild({
      fetchStatus: fetchAlignmentStatus,
      show: showAlignment,
      apply: async (status) => {
        await applyAlignmentStatus(status);
        preparedAlignment = prepareAlignment(book, sidecar);
        acceptMappedTime();
      },
      wait: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
      cancelled: () => run !== alignRun,
    });

    function renderFocus(result) {
      lastFocusResult = result;
      const state = result.mode === "automatic" ? "automatic" : result.state;
      elements.focusDisplay.dataset.state = state;
      elements.focusMode.textContent = result.mode === "automatic"
        ? "Following the audio"
        : state === "waiting"
          ? "Waiting for the narration"
          : state === "gap"
            ? "Between words"
            : "Not following the audio";

      clear(elements.focusWord);
      clear(elements.focusCue);
      if (result.mode === "automatic" && result.focus) {
        const letters = Array.from(result.focus.text);
        const focalIndex = Math.floor((letters.length - 1) / 2);
        elements.focusWord.setAttribute("aria-label", result.focus.text);
        if (elements.focalCueToggle.checked && letters.length > 1) {
          elements.focusWord.append(
            document.createTextNode(letters.slice(0, focalIndex).join("")),
          );
          const focalLetter = document.createElement("span");
          focalLetter.className = "focus-letter";
          focalLetter.textContent = letters[focalIndex];
          elements.focusWord.append(focalLetter);
          elements.focusWord.append(
            document.createTextNode(letters.slice(focalIndex + 1).join("")),
          );
          elements.focusCue.textContent = "Focal letter";
        } else {
          elements.focusWord.textContent = result.focus.text;
        }
        elements.focusMessage.textContent =
          `${result.passage.sectionLabel || result.passage.chapter} · ${formatClock(result.audioPosition)}`;
        elements.mode.textContent = "Following the audio";
        elements.mode.classList.remove("warning");
      } else {
        elements.focusWord.textContent = "—";
        elements.focusWord.setAttribute("aria-label", "No synchronized focus word");
        elements.focusMessage.textContent = result.message;
        const pageMode = state === "stale"
          ? "Not following · alignment out of date"
          : state === "uncertain"
            ? "Not following · alignment unsure here"
            : state === "gap"
              ? "Following the audio · between words"
              : state === "unmatched"
                ? "Not following · no passage here"
                : state === "waiting"
                  ? "Waiting for the narration"
                  : "Not following the audio";
        elements.mode.textContent = pageMode;
        elements.mode.classList.toggle(
          "warning",
          ["stale", "uncertain"].includes(state),
        );
      }
    }

    function renderSections() {
      clear(elements.sectionNav);
      book.sections.forEach((section, index) => {
        const button = document.createElement("button");
        button.type = "button";
        button.id = section.id;
        button.className = "section-button";
        button.textContent = section.navLabel;
        button.setAttribute("aria-current", index === activeSection ? "page" : "false");
        button.addEventListener("click", () => {
          activeSection = index;
          renderSections();
          renderParagraphs();
        });
        elements.sectionNav.append(button);
      });
      clear(elements.sectionSelect);
      book.sections.forEach((section, index) => {
        const option = document.createElement("option");
        option.value = String(index);
        option.textContent = `${index + 1}. ${section.navLabel}`;
        elements.sectionSelect.append(option);
      });
      elements.sectionSelect.value = String(activeSection);
    }

    function describePassage(passage, label) {
      elements.currentPassage.textContent = passage
        ? `${label}: ${passage.sectionLabel || passage.chapter} · ${passage.text}`
        : label;
    }

    function updateProvenance(state, position) {
      const at = Number.isFinite(position) ? `at ${formatClock(position)}` : "audio position unknown";
      if (state && state.passage) {
        const passage = state.passage;
        const sectionLabel = passage.sectionLabel || passage.chapter;
        const range = Number.isFinite(passage.start) && Number.isFinite(passage.end)
          ? `${formatClock(passage.start)}–${formatClock(passage.end)}`
          : "times not set";
        const how = state.mode === "manual" ? " · picked by hand" : state.mode === "uncertain" ? " · unsure" : "";
        elements.provenance.textContent = `${sectionLabel} · ${range} · ${at}${how}`;
      } else {
        elements.provenance.textContent = `No passage · ${at}`;
      }
    }

    function sameParagraph(passage, paragraph) {
      return Boolean(
        passage &&
        passage.sectionId === paragraph.sectionId &&
        passage.paragraphIndex === paragraph.paragraphIndex,
      );
    }

    function selectParagraph(paragraph) {
      selectedState = toggleManualSelection(selectedState, paragraph);
      captureState = null;
      elements.rangeStart.value = "";
      elements.rangeEnd.value = "";
      if (!selectedState) {
        followAudio();
        return;
      }
      renderFocus({
        mode: "manual",
        state: "manual",
        message: "You picked this passage, so the page has stopped following the audio.",
      });
      describePassage(paragraph, "Selected passage");
      updateProvenance(selectedState, elements.audio.currentTime || 0);
      renderParagraphs();
    }

    // Builds the section's passages once, then only updates their state on each tick, so
    // keyboard focus and hover survive playback.
    function buildEntries(section) {
      for (const node of elements.paragraphs.querySelectorAll(".entry")) node.remove();
      for (const paragraph of section.paragraphs) {
        const entry = document.createElement("div");
        entry.className = "entry";
        const button = document.createElement("button");
        button.type = "button";
        button.className = "passage";
        button.textContent = paragraph.text;
        button.addEventListener("click", () => selectParagraph(paragraph));
        entry.append(button);
        const notes = sessionNotes.filter((note) => sameParagraph(note, paragraph));
        if (notes.length) {
          const list = document.createElement("ul");
          list.className = "notes";
          list.setAttribute("aria-label", "Thoughts on this passage");
          for (const note of notes) {
            const item = document.createElement("li");
            item.className = "note";
            const mark = document.createElement("span");
            mark.className = "note-mark";
            mark.textContent = formatClock(note.position);
            item.append(mark, document.createTextNode(note.body));
            list.append(item);
          }
          entry.append(list);
        }
        elements.paragraphs.append(entry);
      }
      renderedSection = activeSection;
      renderedNotes = sessionNotes.length;
    }

    function renderParagraphs() {
      const section = book.sections[activeSection];
      if (renderedSection !== activeSection || renderedNotes !== sessionNotes.length) {
        buildEntries(section);
      }
      elements.sectionTitle.textContent = section.navLabel;
      const live = livePassage;
      const following = Boolean(live) && !(selectedState && selectedState.mode === "manual");
      elements.paragraphs.dataset.following = String(following);
      const entries = elements.paragraphs.querySelectorAll(".entry");
      section.paragraphs.forEach((paragraph, index) => {
        const button = entries[index] && entries[index].querySelector(".passage");
        if (!button) return;
        // Pressed means picked by hand; the passage the audio is on is marked as live instead.
        const pressed = Boolean(
          selectedState && selectedState.mode === "manual" && selectedState.passage &&
          sameParagraph(selectedState.passage, paragraph),
        );
        button.setAttribute("aria-pressed", String(pressed));
        const isLive = following && sameParagraph(live, paragraph);
        const wasLive = button.dataset.live === "true";
        button.dataset.live = String(isLive);
        if (isLive) {
          markSpokenWord(button, paragraph.text, lastFocusResult.focus);
          followPassage(button, `${paragraph.sectionId}:${paragraph.paragraphIndex}`);
        } else if (wasLive) {
          button.textContent = paragraph.text;
        }
      });
      elements.followAudio.hidden = !(book && selectedState && selectedState.mode === "manual");
      elements.manualRange.hidden = following && !(typingStarted && !captureState);
      drawRules();
    }

    // The spoken word is underlined in rubric inside the live passage.
    function markSpokenWord(button, text, focus) {
      const key = focus ? `${focus.charStart}:${focus.charEnd}` : "";
      if (button.dataset.mark === key) return;
      button.dataset.mark = key;
      clear(button);
      if (!focus || !Number.isInteger(focus.charStart) || !Number.isInteger(focus.charEnd)) {
        button.textContent = text;
        return;
      }
      const mark = document.createElement("mark");
      mark.textContent = text.slice(focus.charStart, focus.charEnd);
      button.append(
        document.createTextNode(text.slice(0, focus.charStart)),
        mark,
        document.createTextNode(text.slice(focus.charEnd)),
      );
    }

    // Keeps the live passage in view, unless the reader scrolled away in the last moments.
    function followPassage(button, key) {
      if (key === lastLiveKey) return;
      lastLiveKey = key;
      if (Date.now() < followPausedUntil) return;
      const reduce = globalThis.matchMedia && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
      button.scrollIntoView({ block: "center", behavior: reduce ? "auto" : "smooth" });
    }

    // The ruling engine: draws the live passage's rubric rule and the bracket that ties each
    // margin note back to its passage, from live layout boxes, at one device pixel.
    function drawRules() {
      const svg = elements.rules;
      const box = elements.paragraphs.getBoundingClientRect();
      svg.setAttribute("width", String(Math.round(box.width)));
      svg.setAttribute("height", String(Math.round(box.height)));
      const paths = [];
      const edge = (value) => Math.round(value) + 0.5;
      for (const entry of elements.paragraphs.querySelectorAll(".entry")) {
        const passage = entry.querySelector(".passage");
        const p = passage.getBoundingClientRect();
        const top = edge(p.top - box.top + 4);
        const bottom = edge(p.bottom - box.top - 4);
        if (passage.dataset.live === "true") {
          const x = edge(p.left - box.left + 4);
          paths.push({ d: `M${x + 4},${top}H${x}V${bottom}H${x + 4}`, live: true });
        }
        const notes = entry.querySelector(".notes");
        if (!notes) continue;
        const n = notes.getBoundingClientRect();
        if (n.left - p.right > 8) {
          // Margin: the top arm leaves the passage's edge and crosses the gutter, so the
          // note is visibly ruled back to the passage it belongs to.
          const x = edge(n.left - box.left - 6);
          const from = edge(p.right - box.left + 6);
          paths.push({ d: `M${from},${top}H${x}V${Math.max(bottom, edge(n.bottom - box.top - 4))}H${x + 6}` });
        } else {
          const x = edge(n.left - box.left + 8);
          paths.push({ d: `M${x + 6},${top}H${x}V${edge(n.bottom - box.top - 4)}H${x + 6}` });
        }
      }
      clear(svg);
      for (const rule of paths) {
        const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
        path.setAttribute("d", rule.d);
        if (rule.live) path.setAttribute("class", "live-rule");
        svg.append(path);
      }
    }

    function followAudio() {
      selectedState = null;
      captureState = null;
      lastLiveKey = "";
      followPausedUntil = 0;
      say("Following the audio again.", "info");
      renderParagraphs();
      acceptMappedTime();
    }

    const draftKey = () => `arscontexta-reader-draft:${bookPath}|${audioPath}`;

    // F43: keep the draft and its anchor for this book and audio until saved or discarded,
    // so a reload or crash does not lose a thought.
    function storeDraft() {
      try {
        if (!elements.thought.value.trim()) {
          globalThis.sessionStorage.removeItem(draftKey());
        } else {
          globalThis.sessionStorage.setItem(draftKey(), JSON.stringify({
            text: elements.thought.value,
            capture: captureState,
          }));
        }
      } catch (error) {
        note(`Couldn't keep a backup of this draft: ${error.message}`, "warning");
      }
    }

    function restoreDraft() {
      let saved = null;
      try {
        saved = JSON.parse(globalThis.sessionStorage.getItem(draftKey()) || "null");
      } catch (error) {
        say(`Couldn't read the backed-up draft: ${error.message}`, "warning");
        return;
      }
      if (!saved || typeof saved.text !== "string" || !saved.text.trim()) return;
      elements.thought.value = saved.text;
      if (saved.capture && saved.capture.passage) {
        captureState = saved.capture;
        selectedState = captureState;
        typingStarted = true;
        elements.discardThought.hidden = false;
        updateProvenance(captureState, captureState.capturePosition);
      }
      elements.saveThought.disabled = !captureState;
      note(captureState
        ? "Restored your unsaved thought and the passage it was anchored to."
        : "Restored your unsaved thought. Select a passage to anchor it.", "info");
    }

    // F5: leave capture without saving. Resumes the audio only if capture paused it.
    function releaseCapture(resume) {
      typingStarted = false;
      captureState = null;
      if (selectedState && selectedState.mode !== "manual") selectedState = null;
      elements.discardThought.hidden = true;
      elements.saveThought.disabled = true;
      if (resume && resumeAfterCapture) {
        elements.audio.play().catch((error) => {
          say(`Couldn't resume playback: ${error.message}`, "warning");
        });
      }
      resumeAfterCapture = false;
      acceptMappedTime();
    }

    function discardThought() {
      const resumed = resumeAfterCapture;
      elements.thought.value = "";
      storeDraft();
      elements.thought.blur();
      releaseCapture(true);
      note(resumed ? "Thought discarded; playback resumed." : "Thought discarded.", "info");
    }

    function acceptMappedTime() {
      if (!book || !elements.audio) return;
      if (typingStarted && selectedState && selectedState.mode === "automatic") {
        renderFocus(mapTimeToFocus({
          time: elements.audio.currentTime || 0,
          book,
          sidecar,
          alignmentStatus,
          prepared: preparedAlignment,
        }));
        updateProvenance(selectedState, elements.audio.currentTime || 0);
        return;
      }
      if (!followsPlayback(selectedState, typingStarted)) {
        renderFocus({
          mode: "manual",
          state: "manual",
          message: typingStarted
            ? "Paused while you write. Your thought will be pinned to the passage below."
            : "You picked a passage, so the page isn't following the audio. Press Escape or choose Follow audio to return.",
        });
        updateProvenance(selectedState, elements.audio.currentTime || 0);
        return;
      }
      const focusResult = mapTimeToFocus({
        time: elements.audio.currentTime || 0,
        book,
        sidecar,
        alignmentStatus,
        prepared: preparedAlignment,
      });
      renderFocus(focusResult);
      selectedState = playbackSelection(focusResult);
      captureState = null;
      const result = mapPlaybackTime({
        time: elements.audio.currentTime || 0,
        book,
        sidecar,
        alignmentStatus,
        prepared: preparedAlignment,
      });
      livePassage = livePassageAt({
        time: elements.audio.currentTime || 0,
        book,
        sidecar,
        alignmentStatus,
        prepared: preparedAlignment,
      });
      if (result.passage && result.state === "automatic") {
        const sectionIndex = book.sections.findIndex(
          (candidate) => candidate.id === result.passage.sectionId,
        );
        if (sectionIndex >= 0 && sectionIndex !== activeSection) {
          activeSection = sectionIndex;
          renderSections();
          renderParagraphs();
        } else {
          renderParagraphs();
        }
        describePassage(result.passage, "Now reading");
      } else if (result.state === "uncertain") {
        selectedState = { mode: "uncertain", passage: result.passage, state: result.state };
        describePassage(result.passage, "Unsure of this passage");
        renderParagraphs();
      } else if (result.state !== "automatic") {
        if (!selectedState || selectedState.mode !== "manual") selectedState = null;
        describePassage(null, result.message);
        renderParagraphs();
      }
      updateProvenance(selectedState, elements.audio.currentTime || 0);
    }

    function startTypingCapture() {
      if (typingStarted) return;
      resumeAfterCapture = !elements.audio.paused;
      elements.audio.pause();
      typingStarted = true;
      elements.discardThought.hidden = false;
      const currentTime = elements.audio.currentTime || 0;
      if (book) {
        selectedState = selectionAtPause({
          time: currentTime,
          book,
          sidecar,
          alignmentStatus,
          prepared: preparedAlignment,
          selectedState,
        });
      }
      if (!selectedState || selectedState.mode === "uncertain") {
        captureState = null;
        note("Paused. No passage matches this point: pick one in the text, then set its times by hand.", "warning");
        return;
      }
      try {
        captureState = beginCapture(selectedState, currentTime);
        selectedState = captureState;
        note("Paused while you write.", "success");
        updateProvenance(captureState, captureState.capturePosition);
      } catch (error) {
        captureState = null;
        note(`Paused. ${error.message}`, "warning");
      }
    }

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const submit = form.querySelector('button[type="submit"]');
      submit.disabled = true;
      submit.textContent = "Opening…";
      try {
        const nextBookPath = elements.bookPath.value.trim();
        const nextAudioPath = elements.audioPath.value.trim();
        if (!nextBookPath.toLowerCase().endsWith(".md")) throw new Error("The book path must end in .md.");
        if (!nextAudioPath.toLowerCase().endsWith(".mp3")) throw new Error("The audio path must end in .mp3.");
        const session = await request("/api/session");
        token = (await session.json()).token;
        let payload;
        try {
          const response = await request(`/api/book?path=${encodeURIComponent(nextBookPath)}`);
          payload = await response.json();
        } catch (error) {
          throw new Error(`Couldn't open ${nextBookPath} (${error.message}). Check the path is relative to your vault.`);
        }
        const nextBook = parseBook(payload.text);
        if (!nextBook.sections.length) throw new Error("No Markdown sections were found.");
        // Commit only now: a failed load leaves the open book, its paths and any running
        // build untouched, so later thoughts are never filed under a path that never loaded.
        alignRun += 1;
        bookPath = nextBookPath;
        audioPath = nextAudioPath;
        book = nextBook;
        const bookName = nextBookPath.split("/").pop().replace(/\.md$/i, "");
        elements.bookTitle.textContent = bookName;
        document.title = `${bookName} · Synchronized Reader`;
        document.body.dataset.loaded = "true";
        say("");
        form.dataset.collapsed = "true";
        elements.openBook.setAttribute("aria-expanded", "false");
        renderedSection = -1;
        lastLiveKey = "";
        livePassage = null;
        loadNotes();
        elements.thought.value = "";
        elements.discardThought.hidden = true;
        resumeAfterCapture = false;
        sidecar = null;
        alignmentStatus = "unavailable";
        const loadRun = alignRun;
        let resume = false;
        elements.alignButton.disabled = true;
        try {
          const initial = await fetchAlignmentStatus();
          await applyAlignmentStatus(initial);
          resume = initial.status === "building";
        } catch (error) {
          showAlignment({ status: "failed", reason: error.message });
        }
        preparedAlignment = prepareAlignment(book, sidecar);
        elements.audio.src = `/api/audio?path=${encodeURIComponent(audioPath)}`;
        elements.audio.load();
        activeSection = 0;
        selectedState = null;
        captureState = null;
        typingStarted = false;
        renderSections();
        renderParagraphs();
        acceptMappedTime();
        restoreDraft();
        if (resume) followBuild(loadRun);
      } catch (error) {
        say(error.message, "error");
      } finally {
        submit.disabled = false;
        submit.textContent = "Open";
      }
    });

    elements.alignButton.addEventListener("click", async () => {
      const run = alignRun;
      elements.alignButton.disabled = true;
      try {
        await request("/api/alignment/build", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Reader-Session": token },
          body: JSON.stringify({ book: bookPath, audio: audioPath }),
        });
        await followBuild(run);
      } catch (error) {
        if (run !== alignRun) return;
        showAlignment({ status: "failed", reason: error.message });
      }
    });

    elements.audio.addEventListener("timeupdate", acceptMappedTime);
    elements.audio.addEventListener("seeked", acceptMappedTime);
    try {
      const savedCue = globalThis.localStorage.getItem("arscontexta-reader-focal-letter");
      if (savedCue !== null) elements.focalCueToggle.checked = savedCue === "on";
    } catch {
      // Storage refused (private mode): the toggle still works for this page.
    }
    elements.focalCueToggle.addEventListener("change", () => {
      try {
        globalThis.localStorage.setItem(
          "arscontexta-reader-focal-letter",
          elements.focalCueToggle.checked ? "on" : "off",
        );
      } catch {
        // Storage refused: the choice lasts for this page only.
      }
      renderFocus(lastFocusResult);
    });
    elements.sectionSelect.addEventListener("change", () => {
      activeSection = Number(elements.sectionSelect.value);
      renderSections();
      renderParagraphs();
    });
    elements.thought.addEventListener("focus", startTypingCapture);
    elements.thought.addEventListener("input", () => {
      elements.saveThought.disabled = !elements.thought.value.trim() || !captureState;
      if (book) storeDraft();
    });
    elements.discardThought.addEventListener("click", discardThought);
    elements.followAudio.addEventListener("click", followAudio);
    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || !book) return;
      if (typingStarted) {
        if (elements.thought.value.trim()) {
          note("Your thought is kept. Choose Discard and resume to drop it.", "info");
        } else {
          discardThought();
        }
      } else if (selectedState && selectedState.mode === "manual") {
        followAudio();
      }
    });
    // Pressing play with an empty thought box means the pause was not for a thought.
    elements.audio.addEventListener("play", () => {
      if (typingStarted && !elements.thought.value.trim()) releaseCapture(false);
    });
    elements.audio.addEventListener("error", () => {
      if (!elements.audio.getAttribute("src")) return;
      say(`Couldn't load the audio at ${audioPath}. Check the path and that the file is an MP3.`, "error");
    });

    elements.confirmRange.addEventListener("click", () => {
      if (!selectedState || !selectedState.passage) {
        note("Pick a passage in the text first, then set its times.", "warning");
        return;
      }
      try {
        const { start, end } = parseManualTimeRange(
          elements.rangeStart.value,
          elements.rangeEnd.value,
        );
        selectedState = selectManualPassage(
          selectedState,
          selectedState.passage,
          { start, end, confirmed: true },
        );
        if (typingStarted) {
          captureState = beginCapture(selectedState, elements.audio.currentTime || 0);
          selectedState = captureState;
        }
        elements.mode.textContent = "Picked by hand · times set";
        updateProvenance(selectedState, elements.audio.currentTime || 0);
        note("Times set. Write your thought now.", "success");
        elements.saveThought.disabled = !elements.thought.value.trim() || !captureState;
      } catch (error) {
        captureState = null;
        note(error.message, "warning");
      }
    });

    elements.saveThought.addEventListener("click", async () => {
      try {
        if (!captureState) throw new Error("Click in the thought box first; that pauses the audio and pins the passage.");
        const payload = buildAnnotationPayload(captureState, {
          body: elements.thought.value,
          bookPath,
          audioPath,
          sessionId,
          annotationId: globalThis.crypto.randomUUID(),
        });
        await request("/api/annotations", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Reader-Session": token,
          },
          body: JSON.stringify(payload),
        });
        sessionNotes.push({
          sectionId: captureState.passage.sectionId,
          paragraphIndex: captureState.passage.paragraphIndex,
          position: captureState.capturePosition,
          body: elements.thought.value.trim(),
        });
        storeNotes();
        const resume = resumeAfterCapture;
        elements.thought.value = "";
        storeDraft();
        elements.thought.blur();
        releaseCapture(resume);
        note(resume
          ? "Thought saved. Playing again."
          : "Thought saved.", "success");
      } catch (error) {
        note(error.message, "error");
      }
    });

    const notesKey = () => `arscontexta-reader-notes:${bookPath}|${audioPath}`;

    function storeNotes() {
      try {
        globalThis.sessionStorage.setItem(notesKey(), JSON.stringify(sessionNotes));
      } catch (error) {
        note(`Couldn't keep this session's notes for a reload: ${error.message}`, "warning");
      }
    }

    function loadNotes() {
      try {
        const saved = JSON.parse(globalThis.sessionStorage.getItem(notesKey()) || "[]");
        sessionNotes = Array.isArray(saved) ? saved : [];
      } catch (error) {
        sessionNotes = [];
        note(`Couldn't read this session's earlier notes: ${error.message}`, "warning");
      }
    }

    function showClock() {
      const { audio } = elements;
      elements.timeNow.textContent = formatClock(audio.currentTime);
      if (!scrubbing) elements.scrub.value = String(Math.floor(audio.currentTime || 0));
    }

    function togglePlayback() {
      const { audio } = elements;
      if (!audio.getAttribute("src")) return;
      if (audio.paused) {
        audio.play().catch((error) => say(`Couldn't start playback: ${error.message}`, "warning"));
      } else {
        audio.pause();
      }
    }

    function skip(seconds) {
      const { audio } = elements;
      const end = Number.isFinite(audio.duration) ? audio.duration : audio.currentTime + seconds;
      audio.currentTime = Math.min(Math.max((audio.currentTime || 0) + seconds, 0), end);
    }

    elements.audio.addEventListener("loadedmetadata", () => {
      const duration = Number.isFinite(elements.audio.duration) ? elements.audio.duration : 0;
      elements.scrub.max = String(Math.floor(duration));
      elements.timeTotal.textContent = formatClock(duration);
      for (const control of [elements.playPause, elements.skipBack, elements.skipForward, elements.scrub, elements.speed]) {
        control.disabled = false;
      }
      elements.audio.playbackRate = Number(elements.speed.value);
      showClock();
    });
    elements.audio.addEventListener("timeupdate", showClock);
    elements.audio.addEventListener("seeked", showClock);
    elements.audio.addEventListener("play", () => {
      elements.playPause.textContent = "Pause";
    });
    elements.audio.addEventListener("pause", () => {
      elements.playPause.textContent = "Play";
    });
    elements.playPause.addEventListener("click", togglePlayback);
    elements.skipBack.addEventListener("click", () => skip(-15));
    elements.skipForward.addEventListener("click", () => skip(15));
    elements.speed.addEventListener("change", () => {
      elements.audio.playbackRate = Number(elements.speed.value);
    });
    elements.scrub.addEventListener("pointerdown", () => {
      scrubbing = true;
    });
    elements.scrub.addEventListener("change", () => {
      scrubbing = false;
      elements.audio.currentTime = Number(elements.scrub.value);
    });
    elements.scrub.addEventListener("input", () => {
      elements.timeNow.textContent = formatClock(Number(elements.scrub.value));
    });
    document.addEventListener("keydown", (event) => {
      const target = event.target;
      const typing = target && target.closest && target.closest("input, textarea, select, button, summary");
      if (event.key === " " && !typing && book) {
        event.preventDefault();
        togglePlayback();
      }
      if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && target === elements.thought) {
        event.preventDefault();
        if (!elements.saveThought.disabled) elements.saveThought.click();
      }
    });
    // A reader who scrolls away is reading elsewhere; let them, for a few seconds.
    for (const type of ["wheel", "touchmove"]) {
      globalThis.addEventListener(type, () => {
        followPausedUntil = Date.now() + 8000;
      }, { passive: true });
    }
    elements.openBook.addEventListener("click", () => {
      const open = form.dataset.collapsed === "true";
      form.dataset.collapsed = String(!open);
      elements.openBook.setAttribute("aria-expanded", String(open));
      if (open) elements.bookPath.focus();
    });
    if (globalThis.ResizeObserver) {
      new ResizeObserver(() => {
        document.documentElement.style.setProperty("--dock-h", `${Math.ceil(elements.dock.getBoundingClientRect().height)}px`);
        if (book) drawRules();
      }).observe(elements.dock);
      new ResizeObserver(() => {
        if (book) drawRules();
      }).observe(elements.paragraphs);
    }
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(() => {
        if (book) drawRules();
      });
    }

    try {
      sessionId = globalThis.sessionStorage.getItem("arscontexta-reader-session");
      if (!sessionId) {
        sessionId = globalThis.crypto.randomUUID();
        globalThis.sessionStorage.setItem("arscontexta-reader-session", sessionId);
      }
    } catch {
      sessionId = globalThis.crypto.randomUUID();
    }
    // Review-and-queue groups thoughts by this ID; show it so the user need not
    // open an annotation's frontmatter to find it.
    elements.sessionLabel.textContent = `Reading session: ${sessionId}`;
    say("Enter the book and audio paths, relative to your vault.");
  }

  return {
    beginCapture,
    buildAnnotationPayload,
    describeAlignmentStatus,
    followsPlayback,
    formatClock,
    livePassageAt,
    mapPlaybackTime,
    mapTimeToFocus,
    mount,
    parseBook,
    parseManualTimeRange,
    playbackSelection,
    pollAlignment,
    prepareAlignment,
    watchBuild,
    selectManualPassage,
    selectionAtPause,
    toggleManualSelection,
    validSidecar,
  };
});
