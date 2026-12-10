"use strict";

(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.ReaderLogic = api;
  if (root && root.document) api.mount(root.document);
})(typeof globalThis === "object" ? globalThis : this, function () {
  const CONFIDENCE_THRESHOLD = 0.65;
  const FINGERPRINT_RE = /^[0-9a-f]{64}$/;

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

    const chapters = [];
    let currentChapter = { title: "Untitled", paragraphs: [] };
    let paragraphLines = [];
    let paragraphIndex = 0;

    function flushParagraph() {
      if (!paragraphLines.length) return;
      const text = paragraphLines.map(({ text }) => text).join("\n");
      if (text.trim()) {
        const paragraph = {
          chapter: currentChapter.title,
          paragraphIndex,
          text,
          sourceStart: paragraphLines[0].sourceStart,
          contextBefore: [],
          contextAfter: [],
        };
        currentChapter.paragraphs.push(paragraph);
        paragraphIndex += 1;
      }
      paragraphLines = [];
    }

    function flushChapter() {
      flushParagraph();
      if (currentChapter.paragraphs.length) chapters.push(currentChapter);
    }

    for (let index = firstLine; index < lines.length; index += 1) {
      const rawLine = lines[index];
      const line = rawLine.replace(/\r$/, "");
      const heading = /^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$/.exec(line);
      if (heading) {
        flushChapter();
        currentChapter = { title: heading[1].trim(), paragraphs: [] };
        paragraphIndex = 0;
      } else if (line.trim()) {
        paragraphLines.push({ text: line, sourceStart: offsets[index] });
      } else {
        flushParagraph();
      }
    }
    flushChapter();

    for (const chapter of chapters) {
      chapter.paragraphs.forEach((paragraph, index) => {
        if (index > 0) paragraph.contextBefore.push(chapter.paragraphs[index - 1].text);
        if (index + 1 < chapter.paragraphs.length) {
          paragraph.contextAfter.push(chapter.paragraphs[index + 1].text);
        }
      });
    }
    return { chapters };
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
        const paragraph = findParagraph(book, anchor.chapter, anchor.paragraph_index);
        if (!paragraph) return false;
        const sourceCharacters = Array.from(paragraph.text);
        if (
          anchor.char_end > sourceCharacters.length ||
          sourceCharacters.slice(anchor.char_start, anchor.char_end).join("") !== anchor.quote
        ) return false;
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

  function findParagraph(book, chapterName, paragraphIndex) {
    const chapter = book.chapters.find((candidate) => candidate.title === chapterName);
    return chapter && chapter.paragraphs[paragraphIndex];
  }

  function mapPlaybackTime({ time, book, sidecar, alignmentStatus, minConfidence = CONFIDENCE_THRESHOLD }) {
    if (!Number.isFinite(time) || time < 0) {
      return { state: "unmatched", passage: null, message: "Audio position is unavailable." };
    }
    if (!sidecar) {
      return { state: "manual", passage: null, message: "Manual mode: no alignment sidecar loaded." };
    }
    if (alignmentStatus !== "current") {
      return {
        state: "stale",
        passage: null,
        message: alignmentStatus === "stale"
          ? "Alignment is stale; automatic passage mapping is disabled."
          : "Alignment could not be verified; automatic passage mapping is disabled.",
      };
    }
    if (!validSidecar(sidecar, book)) {
      return { state: "stale", passage: null, message: "Alignment sidecar is invalid or unverifiable." };
    }

    const unmatched = sidecar.unmatched.find(
      (span) => time >= span.start && time <= span.end,
    );
    if (unmatched) {
      return {
        state: "unmatched",
        passage: null,
        unmatched,
        message: `Unmatched audio (“${unmatched.transcript}”): ${unmatched.reason}.`,
      };
    }

    const groups = new Map();
    for (const anchor of sidecar.anchors) {
      const key = `${anchor.chapter}\u0000${anchor.paragraph_index}`;
      const group = groups.get(key) || [];
      group.push(anchor);
      groups.set(key, group);
    }
    const activeGroup = [...groups.values()].find((group) =>
      time >= group[0].start && time <= group[group.length - 1].end,
    );
    if (activeGroup) {
      const selected = activeGroup[0];
      const paragraph = findParagraph(book, selected.chapter, selected.paragraph_index);
      if (!paragraph) {
        return { state: "unmatched", passage: null, message: "Anchor does not match a source paragraph." };
      }
      const start = Math.min(...activeGroup.map((anchor) => anchor.start));
      const end = Math.max(...activeGroup.map((anchor) => anchor.end));
      const confidence = Math.min(...activeGroup.map((anchor) => anchor.confidence));
      const passage = {
        ...paragraph,
        start,
        end,
        confidence,
      };
      if (confidence < minConfidence) {
        return {
          state: "uncertain",
          passage,
          message: `Low-confidence alignment (${Math.round(confidence * 100)}%); confirm manually.`,
        };
      }
      return { state: "automatic", passage, audioPosition: time, message: "Automatic alignment." };
    }
    return { state: "unmatched", passage: null, message: "No confirmed passage at this audio position." };
  }

  function selectManualPassage(state, paragraph, timeRange) {
    if (!paragraph || typeof paragraph.text !== "string") {
      throw new Error("Select a source paragraph before manual capture.");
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

  function beginCapture(state, audioPosition) {
    if (!state || !state.passage) throw new Error("Select a passage before typing a thought.");
    if (!["automatic", "manual"].includes(state.mode)) {
      throw new Error("Uncertain alignment must be confirmed with a manual passage and time range.");
    }
    if (state.mode === "manual" && !state.passage.rangeConfirmed) {
      throw new Error("Confirm the manual passage time range before capture.");
    }
    if (!Number.isFinite(audioPosition) || audioPosition < 0) {
      throw new Error("Audio position is unavailable.");
    }
    if (audioPosition < state.passage.start || audioPosition > state.passage.end) {
      throw new Error("Capture position must be within the confirmed passage range.");
    }
    return {
      ...state,
      paused: true,
      capturePosition: audioPosition,
    };
  }

  function buildAnnotationPayload(capture, details) {
    if (!capture || !capture.passage) throw new Error("No passage is selected for capture.");
    const { passage } = capture;
    const body = details.body;
    if (typeof body !== "string" || !body.trim()) throw new Error("Thought text is required.");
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
    if (!basename) throw new Error("Load a Markdown book before saving.");
    const contextBefore = Array.isArray(passage.contextBefore) ? passage.contextBefore : [];
    const contextAfter = Array.isArray(passage.contextAfter) ? passage.contextAfter : [];
    const beforeCount = Math.min(2, contextBefore.length);
    const afterCount = Math.min(2 - beforeCount, contextAfter.length);

    return {
      annotation_id: details.annotationId,
      book_ref: `[[${basename}]]`,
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

  function mount(document) {
    const form = document.getElementById("load-form");
    if (!form) return;
    const elements = {
      bookPath: document.getElementById("book-path"),
      audioPath: document.getElementById("audio-path"),
      alignmentPath: document.getElementById("alignment-path"),
      status: document.getElementById("status"),
      chapterNav: document.getElementById("chapter-nav"),
      paragraphs: document.getElementById("paragraphs"),
      audio: document.getElementById("audio"),
      provenance: document.getElementById("provenance"),
      rangeStart: document.getElementById("range-start"),
      rangeEnd: document.getElementById("range-end"),
      confirmRange: document.getElementById("confirm-range"),
      thought: document.getElementById("thought"),
      saveThought: document.getElementById("save-thought"),
      currentPassage: document.getElementById("current-passage"),
      mode: document.getElementById("mode"),
    };
    let book;
    let sidecar = null;
    let alignmentStatus = "unavailable";
    let bookPath = "";
    let token = "";
    let sessionId = "";
    let selectedState = null;
    let captureState = null;
    let activeChapter = 0;
    let typingStarted = false;

    const say = (message, kind = "info") => {
      elements.status.textContent = message;
      elements.status.dataset.kind = kind;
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

    function renderChapters() {
      clear(elements.chapterNav);
      book.chapters.forEach((chapter, index) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "chapter-button";
        button.textContent = chapter.title;
        button.setAttribute("aria-current", index === activeChapter ? "page" : "false");
        button.addEventListener("click", () => {
          activeChapter = index;
          renderChapters();
          renderParagraphs();
        });
        elements.chapterNav.append(button);
      });
    }

    function describePassage(passage, label) {
      elements.currentPassage.textContent = passage
        ? `${label}: ${passage.chapter} · ${passage.text}`
        : label;
    }

    function updateProvenance(state, position) {
      const audioPosition = Number.isFinite(position) ? `${position.toFixed(2)}s` : "unknown";
      if (state && state.passage) {
        const passage = state.passage;
        const range = Number.isFinite(passage.start) && Number.isFinite(passage.end)
          ? `${passage.start.toFixed(2)}–${passage.end.toFixed(2)}s`
          : "time range unconfirmed";
        elements.provenance.textContent =
          `${passage.chapter} · ${range} · audio ${audioPosition} · ${state.mode}`;
      } else {
        elements.provenance.textContent =
          `Audio position ${audioPosition} · ${state ? state.state : "manual"}`;
      }
    }

    function renderParagraphs() {
      clear(elements.paragraphs);
      const chapter = book.chapters[activeChapter];
      for (const paragraph of chapter.paragraphs) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "passage";
        button.textContent = paragraph.text;
        button.setAttribute("aria-pressed", Boolean(
          selectedState &&
          selectedState.passage.chapter === paragraph.chapter &&
          selectedState.passage.paragraphIndex === paragraph.paragraphIndex,
        ));
        button.addEventListener("click", () => {
          selectedState = selectManualPassage(selectedState, paragraph);
          captureState = null;
          elements.rangeStart.value = "";
          elements.rangeEnd.value = "";
          elements.mode.textContent = "Manual passage selected — confirm start and end times.";
          describePassage(paragraph, "Selected passage");
          updateProvenance(selectedState, elements.audio.currentTime || 0);
          renderParagraphs();
        });
        elements.paragraphs.append(button);
      }
    }

    function acceptMappedTime() {
      if (!book || !elements.audio) return;
      const result = mapPlaybackTime({
        time: elements.audio.currentTime || 0,
        book,
        sidecar,
        alignmentStatus,
      });
      const followPlayback = !typingStarted && (!selectedState || selectedState.mode !== "manual");
      if (followPlayback && result.passage && result.state === "automatic") {
        selectedState = { mode: "automatic", passage: result.passage, state: result.state };
        captureState = null;
        const chapterIndex = book.chapters.findIndex(
          (chapter) => chapter.title === result.passage.chapter,
        );
        if (chapterIndex >= 0 && chapterIndex !== activeChapter) {
          activeChapter = chapterIndex;
          renderChapters();
          renderParagraphs();
        } else {
          renderParagraphs();
        }
        describePassage(result.passage, "Now reading");
        elements.mode.textContent = "Automatic alignment";
        elements.mode.classList.remove("warning");
        say("Source fingerprints match; automatic alignment is active.", "info");
      } else if (followPlayback && result.state === "uncertain") {
        selectedState = { mode: "uncertain", passage: result.passage, state: result.state };
        describePassage(result.passage, "Uncertain passage");
        elements.mode.textContent = result.message;
        elements.mode.classList.add("warning");
        say(result.message, "warning");
      } else if (followPlayback && result.state !== "automatic") {
        if (!selectedState || selectedState.mode !== "manual") selectedState = null;
        describePassage(null, result.message);
        elements.mode.textContent = result.message;
        elements.mode.classList.toggle(
          "warning",
          result.state === "stale" || result.state === "unmatched",
        );
        if (result.state === "stale" || result.state === "unmatched") {
          say(result.message, "warning");
        } else if (result.state === "manual") {
          say(result.message, "info");
        }
      }
      updateProvenance(selectedState, elements.audio.currentTime || 0);
    }

    function startTypingCapture() {
      if (typingStarted) return;
      elements.audio.pause();
      typingStarted = true;
      const currentTime = elements.audio.currentTime || 0;
      if (!selectedState || selectedState.mode === "uncertain") {
        captureState = null;
        say("Playback paused. Select a passage manually and confirm its time range.", "warning");
        return;
      }
      try {
        captureState = beginCapture(selectedState, currentTime);
        selectedState = captureState;
        say("Playback paused; the selected passage and audio position are retained.", "success");
        updateProvenance(captureState, captureState.capturePosition);
      } catch (error) {
        captureState = null;
        say(`Playback paused. ${error.message}`, "warning");
      }
    }

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      try {
        bookPath = elements.bookPath.value.trim();
        const audioPath = elements.audioPath.value.trim();
        const sidecarPath = elements.alignmentPath.value.trim();
        if (!bookPath.toLowerCase().endsWith(".md")) throw new Error("Book path must end in .md.");
        if (!audioPath.toLowerCase().endsWith(".mp3")) throw new Error("Audio path must end in .mp3.");
        const session = await request("/api/session");
        token = (await session.json()).token;
        const response = await request(`/api/book?path=${encodeURIComponent(bookPath)}`);
        const payload = await response.json();
        book = parseBook(payload.text);
        if (!book.chapters.length) throw new Error("No Markdown paragraphs were found.");
        sidecar = null;
        alignmentStatus = "unavailable";
        if (sidecarPath) {
          try {
            const statusQuery = new URLSearchParams({
              book: bookPath,
              audio: audioPath,
              path: sidecarPath,
            });
            const [statusResponse, sidecarResponse] = await Promise.all([
              fetch(`/api/alignment/status?${statusQuery.toString()}`),
              fetch(`/api/alignment?path=${encodeURIComponent(sidecarPath)}`),
            ]);
            if (statusResponse.ok && sidecarResponse.ok) {
              const status = await statusResponse.json();
              sidecar = await sidecarResponse.json();
              alignmentStatus = status.status === "current" && validSidecar(sidecar, book)
                ? "current"
                : "stale";
              if (alignmentStatus !== "current") {
                const reason = status.status === "current"
                  ? "Alignment anchors are invalid or do not match the source text."
                  : status.reason || "Alignment is stale; use manual capture.";
                say(reason, "warning");
              } else {
                say("Source fingerprints verified; automatic mapping is available.", "success");
              }
            } else {
              alignmentStatus = "stale";
              say("Alignment could not be verified; automatic mapping is disabled.", "warning");
            }
          } catch {
            alignmentStatus = "stale";
            say("Alignment could not be verified; automatic mapping is disabled.", "warning");
          }
        } else {
          say("Manual mode: no alignment sidecar selected. Confirm a time range for each passage.", "info");
        }
        elements.audio.src = `/api/audio?path=${encodeURIComponent(audioPath)}`;
        elements.audio.load();
        activeChapter = 0;
        selectedState = null;
        captureState = null;
        typingStarted = false;
        renderChapters();
        renderParagraphs();
        elements.mode.textContent = alignmentStatus === "current"
          ? "Automatic alignment verified"
          : "Manual capture";
        elements.mode.classList.toggle("warning", alignmentStatus === "stale");
      } catch (error) {
        say(error.message, "error");
      }
    });

    elements.audio.addEventListener("timeupdate", acceptMappedTime);
    elements.audio.addEventListener("seeked", acceptMappedTime);
    elements.thought.addEventListener("focus", startTypingCapture);
    elements.thought.addEventListener("input", () => {
      elements.saveThought.disabled = !elements.thought.value.trim() || !captureState;
    });

    elements.confirmRange.addEventListener("click", () => {
      if (!selectedState || !selectedState.passage) {
        say("Select a paragraph before confirming its manual time range.", "warning");
        return;
      }
      const start = Number(elements.rangeStart.value);
      const end = Number(elements.rangeEnd.value);
      try {
        selectedState = selectManualPassage(
          selectedState,
          selectedState.passage,
          { start, end, confirmed: true },
        );
        if (typingStarted) {
          captureState = beginCapture(selectedState, elements.audio.currentTime || 0);
          selectedState = captureState;
        }
        elements.mode.textContent = "Manual passage and time range confirmed.";
        updateProvenance(selectedState, elements.audio.currentTime || 0);
        say("Manual passage time range confirmed.", "success");
        elements.saveThought.disabled = !elements.thought.value.trim() || !captureState;
      } catch (error) {
        captureState = null;
        say(error.message, "warning");
      }
    });

    elements.saveThought.addEventListener("click", async () => {
      try {
        if (!captureState) throw new Error("Focus the thought field to pause and capture a passage.");
        const payload = buildAnnotationPayload(captureState, {
          body: elements.thought.value,
          bookPath,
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
        elements.thought.value = "";
        captureState = null;
        typingStarted = false;
        elements.thought.blur();
        elements.saveThought.disabled = true;
        say("Thought saved as its own annotation record.", "success");
      } catch (error) {
        say(error.message, "error");
      }
    });

    sessionId = globalThis.crypto.randomUUID();
    say("Enter vault-relative book and audio paths to begin.");
  }

  return {
    beginCapture,
    buildAnnotationPayload,
    mapPlaybackTime,
    mount,
    parseBook,
    selectManualPassage,
    validSidecar,
  };
});
