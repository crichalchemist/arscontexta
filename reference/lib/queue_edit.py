#!/usr/bin/env python3
"""Surgical field editor for the bare-list YAML queue.

Ported 2026-08-15 from the field vault's ops/lib/queue_edit.py (v2), with the vault's
dialect reversed to canonical vocabulary per the backport rules: its `extract` is this
repo's `reduce`, and its concrete queue path is the caller's business — this file takes
whatever path it is handed.

WHY THIS EXISTS, AND WHY IT IS NOT A YAML ROUND-TRIP
----------------------------------------------------
The live queue file is a BARE LIST of task mappings — there is no `tasks:` key.
Two things follow, and missing either is why the queue write path was silently dead:

  1. jq cannot read it at all (it is YAML, not JSON), so `queue_edit` with a jq
     filter no-ops against the JSON tombstone the vault migrated away from.
  2. Every legacy filter said `.tasks[]`, which does not exist here even after a
     format fix. Format and schema drifted SEPARATELY; a path-only fix looks
     sufficient and is not.

A load+dump round-trip is not acceptable: measured 2026-08-11 in the field vault on
its live 439,861-byte queue, `yaml.safe_load` + `safe_dump` rewrote 277 lines across
43 hunks (6267 -> 6076 lines) purely by re-wrapping folded scalars. That is the defect
recorded in the vault's observation
`queue-yaml-python-round-trip-produces-non-surgical-full-file-reformat`.

So this edits LINES. Every byte outside a changed field is preserved exactly.

FILE SHAPE THIS RELIES ON
-------------------------
    - id: bird-pearls          <- block starts at column 0 with "- "
      type: reduce             <- fields at indent 2
      completed_phases:        <- list field
      - reduce                 <- items at indent 2, prefixed "- "
      note: 'long value that may
        fold onto continuation lines at indent 4+'

A field's lines run from its `  key:` line up to the next indent-2 key (a line
matching `^  [^ -]`), the next block (`^- `), or EOF. Folded continuations sit at
indent 4+ and are consumed with their key.

USAGE
    queue_edit.py FILE --where k=v [--where k2=v2] --set f=v [--set f2=v2]
    queue_edit.py FILE --where k=v --append listfield=value
    queue_edit.py FILE --add-task k=v [k2=v2 ...]
    queue_edit.py FILE --add-task-if-absent k=v [k2=v2 ...]

Exits non-zero and writes to stderr if a --where matches nothing: a queue write that
silently matches zero tasks is the failure mode this whole file exists to end.
Prints the number of blocks changed to stdout.
"""
import argparse
import json
import re
import sys
from pathlib import Path

import yaml

BLOCK_RE = re.compile(r"^- ")
KEY_RE = re.compile(r"^  ([^\s-][^:]*):")       # indent-2 key, never a "- " list item
BLOCK_KEY_RE = re.compile(r"^- ([^\s-][^:]*):")  # the block's FIRST field rides the "- " line
NEXT_KEY_RE = re.compile(r"^  [^\s-]")           # boundary: next indent-2 key
_CLAIM_MARKER_RE = re.compile(
    r"^(?:claim: |type: enrichment|# [Cc]laim[ -][0-9]+|# Enrichment [0-9]+)",
    re.MULTILINE,
)
_CLAIM_FILENAME_RE = re.compile(r"-([0-9]{3,})\.md$")
_QUEUE_FILENAME_RE = re.compile(r"-([0-9]{3,})\.md")
_RESERVATION_RE = re.compile(r"next_claim_start[\"']?\s*:\s*([0-9]+)")


def scalar(value):
    """Render one value the way PyYAML would, so quoting stays correct per-value.

    Dumped as a single-key mapping on purpose: `safe_dump` on a BARE scalar emits a
    `...` document-end marker ("TESTVALUE\\n...\\n"), which silently turns every write
    into two lines and corrupts the block. Measured 2026-08-12 — the first test caught it.
    """
    return yaml.safe_dump({"_": value}, default_flow_style=False,
                          width=10**6, allow_unicode=True).strip().split("_:", 1)[1].strip()


def blocks(lines):
    """Yield (start, end) line indices for each top-level task block."""
    starts = [i for i, l in enumerate(lines) if BLOCK_RE.match(l)]
    for n, s in enumerate(starts):
        yield s, (starts[n + 1] if n + 1 < len(starts) else len(lines))


def field_span(lines, start, end, key):
    """Return (first, last) line indices of `key` within a block, or None."""
    for i in range(start, end):
        m = (BLOCK_KEY_RE if i == start else KEY_RE).match(lines[i])
        if m and m.group(1).strip() == key:
            j = i + 1
            while j < end and not NEXT_KEY_RE.match(lines[j]) and not BLOCK_RE.match(lines[j]):
                j += 1
            return i, j
    return None


def get_field(lines, start, end, key):
    """Value of `key` in this block, or None. Dedents so PyYAML sees a bare mapping."""
    span = field_span(lines, start, end, key)
    if not span:
        return None
    chunk = list(lines[span[0]:span[1]])
    chunk[0] = "  " + chunk[0][2:]          # "- id: x" and "  id: x" both -> "  id: x"
    raw = "\n".join(l[2:] if l.startswith("  ") else l for l in chunk)
    try:
        loaded = yaml.safe_load(raw)
    except yaml.YAMLError:
        return None
    return loaded.get(key) if isinstance(loaded, dict) else None


def _ops_root(queue_file):
    resolved = Path(queue_file).resolve(strict=True)
    for parent in resolved.parents:
        if parent.name == "ops":
            return parent
    raise ValueError(f"queue file is not under an ops directory: {queue_file}")


def _queue_sources(ops):
    sources = []
    try:
        entries = list(ops.iterdir())
    except OSError as error:
        raise RuntimeError(f"cannot scan queue directory {ops}: {error}") from error
    for entry in entries:
        if entry.is_file() and not entry.is_symlink():
            candidates = [entry]
        elif entry.is_dir() and not entry.is_symlink():
            try:
                candidates = list(entry.iterdir())
            except OSError as error:
                raise RuntimeError(f"cannot scan queue directory {entry}: {error}") from error
        else:
            continue
        for candidate in candidates:
            if (
                candidate.is_file()
                and not candidate.is_symlink()
                and candidate.name.startswith("queue")
                and candidate.suffix.lower() in {".yaml", ".yml", ".json"}
            ):
                sources.append(candidate)
    return sources


def _next_claim_start(queue_file):
    ops = _ops_root(queue_file)
    queue_sources = set(_queue_sources(ops))
    queue_sources.add(Path(queue_file).resolve(strict=True))
    queue_max = 0
    reserved_max = 0
    for source in queue_sources:
        try:
            content = source.read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            raise RuntimeError(f"cannot read queue reservation source {source}: {error}") from error
        queue_max = max(
            [queue_max]
            + [int(match.group(1)) for match in _QUEUE_FILENAME_RE.finditer(content)]
        )
        reserved_max = max(
            [reserved_max]
            + [int(match.group(1)) for match in _RESERVATION_RE.finditer(content)]
        )

    file_max = 0
    issued_directory = ops / "queue"
    if issued_directory.is_dir():
        try:
            issued_files = issued_directory.rglob("*.md")
            for path in issued_files:
                if path.is_symlink() or not path.is_file():
                    continue
                match = _CLAIM_FILENAME_RE.search(path.name)
                if match is None:
                    continue
                try:
                    content = path.read_text(encoding="utf-8", errors="replace")
                except OSError as error:
                    raise RuntimeError(f"cannot read issued claim file {path}: {error}") from error
                if _CLAIM_MARKER_RE.search(content):
                    file_max = max(file_max, int(match.group(1)))
        except OSError as error:
            raise RuntimeError(f"cannot scan issued claim files under {issued_directory}: {error}") from error

    consumed_max = max(file_max, queue_max)
    reserved_floor = reserved_max + 51 if reserved_max else 1
    return max(consumed_max + 1, reserved_floor)


def _claim_number(value, task_id):
    try:
        number = int(value)
    except (TypeError, ValueError):
        sys.exit(f"error: queue_edit: task {task_id!r} has no valid next_claim_start")
    if isinstance(value, bool) or number < 1:
        sys.exit(f"error: queue_edit: task {task_id!r} has no valid next_claim_start")
    return number


def _handoff_report(task_id, task, added):
    return {
        "id": task_id,
        "file": task.get("file"),
        "created": task.get("created"),
        "next_claim_start": task.get("next_claim_start"),
        "added": added,
    }


def _add_json_task(queue_file, text, pairs):
    try:
        queue = json.loads(text)
    except json.JSONDecodeError as error:
        sys.exit(f"error: queue_edit: invalid JSON queue: {error}")
    if not isinstance(queue, dict) or not isinstance(queue.get("tasks"), list):
        sys.exit("error: queue_edit: JSON queue must contain a .tasks array")

    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        sys.exit("error: queue_edit: task fields must be unique")
    if "id" not in keys:
        sys.exit("error: queue_edit: --add-task-if-absent requires an id field")
    task_values = dict(pairs)
    task_id = task_values["id"]
    reservation_requested = task_values.get("next_claim_start") == "reserve"
    matching = [
        task for task in queue["tasks"]
        if isinstance(task, dict) and str(task.get("id")) == task_id
    ]
    if len(matching) > 1:
        sys.exit(f"error: queue_edit: task ID collision: {task_id!r} occurs more than once")

    if matching:
        task = matching[0]
        for key, expected in pairs:
            if key in {"status", "created"} or (
                key == "next_claim_start" and reservation_requested
            ):
                continue
            if str(task.get(key)) != str(expected):
                sys.exit(
                    f"error: queue_edit: task ID collision for {task_id!r}: "
                    f"field {key!r} differs"
                )
        if reservation_requested:
            task["next_claim_start"] = _claim_number(
                task.get("next_claim_start"), task_id
            )
        report = _handoff_report(task_id, task, False)
    else:
        if reservation_requested:
            task_values["next_claim_start"] = _next_claim_start(queue_file)
        task = task_values
        queue["tasks"].append(task)
        report = _handoff_report(task_id, task, True)

    return json.dumps(queue, ensure_ascii=False, indent=2) + "\n", report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--where", action="append", default=[], metavar="KEY=VALUE")
    ap.add_argument("--set", action="append", default=[], dest="sets", metavar="FIELD=VALUE")
    ap.add_argument("--append", action="append", default=[], dest="appends", metavar="FIELD=VALUE")
    ap.add_argument("--add-task", nargs="+", default=None, metavar="KEY=VALUE")
    ap.add_argument("--add-task-if-absent", nargs="+", default=None, metavar="KEY=VALUE")
    a = ap.parse_args()

    def kv(pairs):
        out = []
        for p in pairs:
            if "=" not in p:
                sys.exit(f"error: queue_edit: expected KEY=VALUE, got {p!r}")
            k, v = p.split("=", 1)
            out.append((k.strip(), v))
        return out

    text = open(a.file, encoding="utf-8").read()
    trailing_nl = text.endswith("\n")
    lines = text.splitlines()
    handoff_report = None

    if a.add_task and a.add_task_if_absent:
        sys.exit("error: queue_edit: choose only one add-task option")

    if a.add_task_if_absent is not None and Path(a.file).suffix.lower() == ".json":
        pairs = kv(a.add_task_if_absent)
        updated, report = _add_json_task(Path(a.file), text, pairs)
        sys.stdout.write(updated)
        if dict(pairs).get("next_claim_start") == "reserve":
            print(
                "queue_edit: handoff " + json.dumps(report, ensure_ascii=False),
                file=sys.stderr,
            )
        elif report["added"]:
            print("queue_edit: task added", file=sys.stderr)
        else:
            print("queue_edit: task already present", file=sys.stderr)
        return

    if a.add_task or a.add_task_if_absent:
        idempotent = a.add_task_if_absent is not None
        pairs = kv(a.add_task_if_absent if idempotent else a.add_task)
        keys = [key for key, _ in pairs]
        if len(keys) != len(set(keys)):
            sys.exit("error: queue_edit: task fields must be unique")
        if idempotent and "id" not in keys:
            sys.exit("error: queue_edit: --add-task-if-absent requires an id field")
        reservation_requested = (
            idempotent and dict(pairs).get("next_claim_start") == "reserve"
        )
        already_present = False
        if idempotent:
            task_id = dict(pairs)["id"]
            matching = [
                (start, end)
                for start, end in blocks(lines)
                if str(get_field(lines, start, end, "id")) == task_id
            ]
            if len(matching) > 1:
                sys.exit(
                    f"error: queue_edit: task ID collision: {task_id!r} "
                    "already occurs more than once"
                )
            if matching:
                start, end = matching[0]
                for key, expected in pairs:
                    if key in {"status", "created"} or (
                        key == "next_claim_start" and reservation_requested
                    ):
                        continue
                    actual = get_field(lines, start, end, key)
                    if str(actual) != expected:
                        sys.exit(
                            f"error: queue_edit: task ID collision for {task_id!r}: "
                            f"field {key!r} differs"
                        )
                already_present = True
                if reservation_requested:
                    existing_task = {
                        key: get_field(lines, start, end, key)
                        for key, _ in pairs
                    }
                    existing_task["next_claim_start"] = _claim_number(
                        existing_task.get("next_claim_start"), task_id
                    )
                    handoff_report = _handoff_report(task_id, existing_task, False)
            elif reservation_requested:
                reserved_start = _next_claim_start(Path(a.file))
                pairs = [
                    (key, reserved_start if key == "next_claim_start" else value)
                    for key, value in pairs
                ]
                task_values = dict(pairs)
                handoff_report = _handoff_report(
                    task_id, task_values, True
                )
        new = [
            f"- {pairs[0][0]}: "
            f"{pairs[0][1] if isinstance(pairs[0][1], int) else scalar(pairs[0][1])}"
        ]
        new += [
            f"  {k}: {v if isinstance(v, int) else scalar(v)}"
            for k, v in pairs[1:]
        ]
        if already_present:
            changed = 1
        else:
            lines += new
            changed = 1
    else:
        wants = kv(a.where)
        if not wants:
            sys.exit("error: queue_edit: --where is required (refusing to edit every task)")
        changed = 0
        # Work back-to-front so earlier spans stay valid as later ones resize.
        for start, end in reversed(list(blocks(lines))):
            if not all(str(get_field(lines, start, end, k)) == v for k, v in wants):
                continue
            changed += 1
            for k, v in kv(a.sets):
                span = field_span(lines, start, end, k)
                # A field sitting on the block's "- " line must keep that prefix, or the
                # block silently merges into its predecessor.
                prefix = "- " if span and span[0] == start else "  "
                new_line = f"{prefix}{k}: {scalar(v)}"
                if span:
                    lines[span[0]:span[1]] = [new_line]
                else:
                    lines.insert(end, new_line)
                end = end - ((span[1] - span[0]) if span else 0) + 1
            for k, v in kv(a.appends):
                span = field_span(lines, start, end, k)
                if span:
                    lines.insert(span[1], f"  - {scalar(v)}")
                else:
                    lines[end:end] = [f"  {k}:", f"  - {scalar(v)}"]
                end += 1 if span else 2

    if changed == 0:
        sys.exit(f"error: queue_edit: no task matched {a.where} in {a.file} — nothing written")

    sys.stdout.write("\n".join(lines) + ("\n" if trailing_nl else ""))
    # Report the match count: a write matching more tasks than intended is as much a
    # defect as one matching none, and only the caller knows which number is right.
    if handoff_report is not None:
        print(
            "queue_edit: handoff " + json.dumps(handoff_report, ensure_ascii=False),
            file=sys.stderr,
        )
    elif a.add_task_if_absent and already_present:
        print("queue_edit: task already present", file=sys.stderr)
    elif a.add_task_if_absent:
        print("queue_edit: task added", file=sys.stderr)
    else:
        print(f"queue_edit: {changed} task(s) updated", file=sys.stderr)


if __name__ == "__main__":
    main()
