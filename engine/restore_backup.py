"""Putting back, from a backup and with no read on Reddit, what the old re-checks took out of the library (5 Dec 2026).

Why. Noemi's rule of 2 Dec 2026: "as long as a comment was posted, doesn't matter if it was deleted later. it gave a
recc when it existed and we should post it regardless". Until 5 Dec 2026 every deploy ran `apply-checks`
(engine/verify.py), which took out of the library each kept comment a re-check on Reddit had found deleted, removed,
edited or unreadable twice: its words and writer went (a "not_kept" shape, or a "[removed]" stub), and so did each item
of the extraction pointing to it (product mentions, notes, agreements, care tips). An edited comment that still held a
quote kept Reddit's edited text instead of its saved words, and only the items still found in it. A comment nothing
pointed to once those items went lost its words too ("not used"). On 1 Dec 2026 that took 2,633 comments' words and
4,156 items out of main's data/library. The backup made just before (1 Dec 2026, 14:50 UTC) still holds them.
`restore-words` (engine.verify.restore_words) reads each comment on Reddit again, the very re-check her rule ends; this
reads nothing anywhere but the two folders.

What comes back, thread by thread, from the backup's own files (threads/ and extracted/):
- each comment the backup keeps whole ("ok") that the library holds without its words for a check's reason: recorded
  in the thread's whole_thread.dropped ("changed", "expired", "unreadable"), or a "[removed]" or "[deleted]" stub;
  each the library holds with Reddit's edited text (its `edited` set) gets its saved words back; one that lost its words
  as "not used" (no reason is recorded for that) comes back only beside a comment a check took out in the same thread,
  since that is the only way a check makes one. The comment comes back exactly as the backup holds it: its words, its
  writer, its date of verification;
- each item the backup holds that the library lacks, when its comment comes back, or when it is a reply's mention
  taking its product from a comment that comes back (refers_to "parent" or "earlier": the check took it out with its
  source). The items stay in the backup's order, and any item the library holds that the backup doesn't stays after
  them;
- the thread's facts that hang on which comments are kept, worked out again as apply-checks and restore-words work them
  out: the comment comes off whole_thread.dropped and comment_names (it is kept whole again, so its own words name what
  it names), and first_seen (a kept writer's earlier comment that isn't kept) is worked out from the backup's comments.
Before a thread is written, every item that comes back is checked as the extraction's checks check it
(engine.extract.check_extraction): kept or rejected, and why, exactly as in the backup. A comment whose items would be
checked otherwise (a reply whose source stays out, say) stays out with them, and the rest of the thread is worked out
again without it. Each file is written whole under another name, then swapped in (engine.slim.write_file), the
extraction first, laid out as it was, then the thread: a run stopped between the two leaves items pointing to a comment
still without its words, which the checks reject, and the next run finishes it (written the other way round, the items
would look taken out by hand). Nothing else in the library changes: the library kept in memory
(engine.library_cache) and module 4's name index are worked out of these files and see the change by their size, date
and identity on disk; summaries.json is checked against each answer as it is made, and profiles.json holds writers,
neither of which a check had changed.

What never comes back, and what newer in the library is kept:
- a comment removed at its writer's request. Since 1 Dec 2026 a writer asks in the feedback box under an answer (the How
  page's promise, engine/how_page.py), the request reaches Noemi's private feedback dataset, and Claude takes the
  comment out at the next upkeep. The library records it in its own folder, WRITER_REMOVALS (writer_removals.json,
  data next to the threads, never committed): a JSON list of the comments taken out, each "thread:comment", a comment
  id, or {"thread": ..., "comment": ..., "asked_on": ...}. The command always reads it (none was recorded on 5 Dec
  2026), with any more files named with --keep-out; one that can't be read stops it before anything is written. Such a
  comment and its items stay out, and so does a reply's item taking its product from it;
- a thread the library holds a newer copy of than the backup: read again (any of its own fields, or a comment's id,
  place, date, score or link, differs, or a comment holds other words with no edit recorded), slimmed again (its
  whole-thread facts differ beyond the three a check changes) or extracted again (its extraction's version, date or
  extractor differ). It keeps its newer state whole and is named. A check changes none of these;
- a newer passing date on a comment kept all along (the checks stamped 81,206 of them on 1 Dec 2026): it stays;
- an item no check took out (its comment kept, not a reply to a comment that comes back: an ethics decision taken by
  hand, say): it stays out, and is counted;
- a thread the backup doesn't hold (threads read on demand since, say) or a whole thread (apply-checks never touched
  those): left as they are;
- a comment a check took out before the backup was made: the backup holds no words for it either. On main's library
  (5 Dec 2026) 3,200 of them, dropped before 30 Nov 2026 (722 found edited, 2,478 not verified in time), whose words
  neither the 1 Dec backup nor the frozen library of 30 Nov holds (the eval's snapshot of 12 Oct holds 468 of them:
  DECISIONS.md, 5 Dec 2026, the review of the restore).
Every comment with a check's reason recorded (whole_thread.dropped) that stays out is counted by that reason: the
backup holds no words for it either, its thread isn't in the backup, or its thread is newer in the library. So the
run says what it couldn't put back, and no report reads as if every drop came back (the review of 5 Dec 2026).
Running it again changes nothing: what came back is in the library as the backup holds it.

    python -m engine.library restore-from-backup --backup DIR [--keep-out FILE]... [--dry-run] [--library DIR]

Ids and counts only are printed, never anyone's words.
"""

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from engine.extract import Extraction, check_extraction, extracted_dir, extraction_bytes
from engine.models import Thread
from engine.slim import thread_json, write_file

WRITER_REMOVALS = "writer_removals.json"  # in the library's folder: the comments removed at their writer's request
KINDS = ("mentions", "notes", "agreements", "care")  # the extraction's items, each pointing to its comment
FACTS = {"dropped", "comment_names", "first_seen"}  # the whole-thread facts a check changes (engine.verify._applied)
CHECKS = ("unreadable", "changed", "expired", "removed", "deleted")  # why a check took a comment's words out
SHAPE = ("id", "parent_id", "created_at", "score", "url")  # what a read gives every comment, kept or not
# A check's recorded reason (whole_thread.dropped) in plain words, as the report gives it
REASON = {"changed": "found edited", "expired": "not verified in time", "unreadable": "unreadable twice"}


class RestoreError(ValueError):
    """A file the restore can't go on without: nothing is written."""


@dataclass
class RestoreResult:
    """What a restore did (a dry run: would do), in ids and counts only."""

    backup_threads: int = 0  # thread files in the backup
    library_threads: int = 0  # thread files in the library
    not_in_backup: list[str] = field(default_factory=list)  # library threads the backup doesn't hold: left as they are
    whole: int = 0  # whole threads (not slimmed) the backup holds too: apply-checks never touched them
    compared: int = 0  # slimmed threads held by both
    newer: dict[str, str] = field(default_factory=dict)  # thread: what the library's newer copy is (left as it is)
    changed_threads: list[str] = field(default_factory=list)
    comments: Counter = field(default_factory=Counter)  # put back, by why they had gone (CHECKS, "not used", "edited")
    items: Counter = field(default_factory=Counter)  # put back, by kind
    kept_out: int = 0  # comments removed at their writer's request, left out
    left: Counter = field(default_factory=Counter)  # other comments not put back, by why
    items_left: Counter = field(default_factory=Counter)  # items the backup holds and the library lacks, not put back
    problems: dict[str, str] = field(default_factory=dict)  # thread: a file that couldn't be read
    dry_run: bool = False


def writer_removals(paths) -> set[str]:
    """The comment ids of every file in `paths` (WRITER_REMOVALS' format, in the module's docstring). A file that isn't
    there names none; one that can't be read raises RestoreError, so nothing a writer asked to remove can come back
    through a typo."""
    found = set()
    for path in paths:
        path = Path(path)
        if not path.exists():
            continue
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise RestoreError(f"{path} can't be read ({type(error).__name__}): nothing was put back") from error
        if not isinstance(entries, list):
            raise RestoreError(f"{path} must hold a JSON list of comments: nothing was put back")
        for entry in entries:
            comment_id = (entry.rpartition(":")[2] if isinstance(entry, str)
                          else entry.get("comment") if isinstance(entry, dict) else None)
            if not isinstance(comment_id, str) or not comment_id.strip():
                raise RestoreError(f"{path} names a comment it doesn't give an id for: nothing was put back")
            found.add(comment_id.strip())
    return found


def restore_from_backup(folder: Path, backup: Path, dry_run: bool = False,
                        keep_out: set[str] = frozenset()) -> RestoreResult:
    """Puts back into the library in `folder` what the old checks took out of it, from the backup in `backup` (a
    library folder, read only), leaving out the comments in `keep_out` (removed at their writer's request). See the
    module's docstring. With `dry_run`, counts and writes nothing."""
    folder, backup = Path(folder), Path(backup)
    if not (backup / "threads").is_dir():
        raise RestoreError(f"{backup} holds no threads folder: nothing was put back")
    result = RestoreResult(dry_run=dry_run)
    result.backup_threads = sum(1 for _ in (backup / "threads").glob("*.json"))
    paths = sorted((folder / "threads").glob("*.json"))
    result.library_threads = len(paths)
    for path in paths:
        backup_path = backup / "threads" / path.name
        if not backup_path.is_file():
            result.not_in_backup.append(path.stem)
            _count_left(result, _recorded_drops(path), "in threads the backup doesn't hold ({reason})")
            continue
        extraction_path = extracted_dir(path.parent) / path.name
        try:
            thread = Thread.model_validate_json(path.read_bytes())
        except (OSError, ValueError):
            result.problems[path.stem] = "the library's thread file doesn't load"
            continue
        if not thread.slimmed:
            result.whole += 1
            continue
        try:
            text = extraction_path.read_text(encoding="utf-8")
            raw = json.loads(text)
            old = Thread.model_validate_json(backup_path.read_bytes())
            old_raw = json.loads((backup / "extracted" / path.name).read_text(encoding="utf-8"))
            Extraction.model_validate(raw)
            Extraction.model_validate(old_raw)
        except (OSError, ValueError):
            result.problems[path.stem] = "an extraction, or the backup's thread, is missing or doesn't load"
            continue
        result.compared += 1
        if (newer := _newer(thread, old, raw, old_raw)) is not None:
            result.newer[thread.id] = newer
            _count_left(result, thread.whole_thread.dropped,
                        "in threads newer in the library than the backup ({reason})")
            continue
        saved = {c.id: c.status for c in old.comments}
        _count_left(result, {cid: why for cid, why in thread.whole_thread.dropped.items() if saved.get(cid) != "ok"},
                    "the backup holds no words for them either (dropped before it, {reason})")
        restored = _restore_thread(thread, raw, old, old_raw, keep_out, result)
        if restored is None:
            continue
        new_thread, new_raw = restored
        result.changed_threads.append(thread.id)
        if not dry_run:  # the extraction first: a run stopped before the thread is written is finished by the next
            if new_raw != raw:
                write_file(extraction_path, extraction_bytes(new_raw, like=text))
            if new_thread != thread:
                write_file(path, thread_json(new_thread))
    return result


def _recorded_drops(path: Path) -> dict:
    """{comment id: a check's recorded reason} of a thread file (whole_thread.dropped), or {} when it can't be read."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        dropped = (data.get("whole_thread") or {}).get("dropped") or {}
    except (OSError, ValueError, AttributeError):
        return {}
    return dropped if isinstance(dropped, dict) else {}


def _count_left(result: RestoreResult, dropped: dict, label: str) -> None:
    """Counts in `result.left` the comments of `dropped` ({comment id: a check's recorded reason}) that stay out, under
    `label` with the reason in plain words in place of {reason}."""
    for why in dropped.values():
        result.left[label.format(reason=REASON.get(why, why))] += 1


def _newer(thread: Thread, old: Thread, raw: dict, old_raw: dict) -> str | None:
    """What makes the library's copy of a thread newer than the backup's, or None when the checks alone changed it."""
    if thread.model_dump(exclude={"comments", "whole_thread"}) != old.model_dump(exclude={"comments", "whole_thread"}):
        return "read again"
    if [c.model_dump(include=set(SHAPE)) for c in thread.comments] != [c.model_dump(include=set(SHAPE))
                                                                       for c in old.comments]:
        return "read again"
    saved = {c.id: c for c in old.comments}
    if any(c.status == "ok" and saved[c.id].status == "ok" and c.body != saved[c.id].body and c.edited is None
           for c in thread.comments):
        return "read again"  # other words, and no check's edit recorded
    if old.whole_thread is None or (thread.whole_thread.model_dump(exclude=FACTS)
                                    != old.whole_thread.model_dump(exclude=FACTS)):
        return "slimmed again"
    if {k: v for k, v in raw.items() if k not in KINDS} != {k: v for k, v in old_raw.items() if k not in KINDS}:
        return "extracted again"
    return None


def _why_gone(thread: Thread, old: Thread) -> dict[str, str]:
    """{comment id: why the checks took it out}, for each comment the backup keeps whole and the library holds without
    its saved words: a check's recorded reason, a stub's, "edited" (Reddit's text in place of its own) or "not used"."""
    saved = {c.id: c for c in old.comments}
    recorded = thread.whole_thread.dropped
    found = {}
    for comment in thread.comments:
        before = saved[comment.id]
        if before.status != "ok":
            continue
        if comment.status == "not_kept":
            found[comment.id] = recorded.get(comment.id, "not used")
        elif comment.status in ("removed", "deleted"):
            found[comment.id] = comment.status
        elif comment.edited is not None and (comment.body != before.body or comment.edited != before.edited):
            found[comment.id] = "edited"
    return found


def _restore_thread(thread: Thread, raw: dict, old: Thread, old_raw: dict, keep_out,
                    result: RestoreResult) -> tuple[Thread, dict] | None:
    """The thread and its extraction's data with what the checks took out put back, or None when nothing is (counted
    in `result`). A comment whose items would be checked otherwise than in the backup (a reply whose source stays out,
    say) stays out with its items, and the rest is worked out again without it, until nothing differs."""
    gone = _why_gone(thread, old)
    kept_out = {cid for cid in gone if cid in keep_out}
    for cid in kept_out:
        del gone[cid]
    left, no_items = Counter(), set()  # no_items: kept comments that get no item back (theirs would check otherwise)
    before = None  # the backup's checks, worked out once something is to come back
    while True:
        if gone and all(why == "not used" for why in gone.values()):
            left["not used, with no check's drop in its thread"] += len(gone)
            gone = {}
        restored, new_raw, items, items_left, touched = _put_back(thread, raw, old, old_raw, gone, kept_out, no_items)
        if not gone and not items:
            break
        before = _checked(Extraction.model_validate(old_raw), old) if before is None else before
        after = _checked(Extraction.model_validate(new_raw), restored)
        differ = {cid for cid in touched if before.get(cid) != after.get(cid)}
        if not differ:
            break
        for cid in differ:
            if gone.pop(cid, None) is not None:
                left["its items would be checked otherwise than in the backup"] += 1
            else:
                no_items.add(cid)
    result.kept_out += len(kept_out)
    result.left.update(left)
    result.items_left.update(items_left)
    if not gone and not items:
        return None
    result.comments.update(gone.values())
    result.items.update(items)
    return restored, new_raw


def _put_back(thread: Thread, raw: dict, old: Thread, old_raw: dict, gone: dict[str, str], kept_out: set[str],
              no_items: set[str]) -> tuple[Thread, dict, Counter, Counter, set[str]]:
    """The thread with the comments of `gone` as the backup holds them, its facts worked out again, the extraction's
    data with their items back, the items put back and those not (by kind, and by why), and the comments whose items
    changed (their checks must stay as in the backup)."""
    saved = {c.id: c for c in old.comments}
    comments = [saved[c.id] if c.id in gone else c for c in thread.comments]
    by_id = {c.id: c for c in comments}
    new_raw, items, items_left, touched = dict(raw), Counter(), Counter(), set(gone)
    for kind in KINDS:
        now_items = raw.get(kind) or []
        unmatched = Counter(_key(item) for item in now_items)
        merged = []
        for item in old_raw.get(kind) or []:
            key, cid, source = _key(item), item.get("comment_id"), _source_id(item, by_id)
            if unmatched[key]:
                unmatched[key] -= 1
                merged.append(item)
            elif cid in gone or (_kept(by_id, cid) and cid not in no_items and source in gone):
                merged.append(item)
                items[kind] += 1
                touched.add(cid)
            elif cid in kept_out or source in kept_out:
                items_left["removed at the writer's request"] += 1
            elif source in gone or (cid in saved and saved[cid].status == "ok" and not _kept(by_id, cid)):
                items_left["its comment stays out"] += 1
            else:
                items_left["no check took it out"] += 1
        for item in now_items:  # the library's own items the backup doesn't hold stay, after the backup's
            if unmatched[_key(item)]:
                unmatched[_key(item)] -= 1
                merged.append(item)
        if isinstance(raw.get(kind), list) or merged:
            new_raw[kind] = merged
    facts = thread.whole_thread
    restored = thread if not gone else Thread.model_validate(thread.model_copy(update={
        "comments": comments, "whole_thread": facts.model_copy(update={
            "comment_names": {k: v for k, v in facts.comment_names.items() if k not in gone},
            "dropped": {k: v for k, v in facts.dropped.items() if k not in gone},
            "first_seen": _first_seen(old, thread, comments)})}).model_dump())
    return restored, new_raw, items, items_left, touched


def _key(item) -> str:
    return json.dumps(item, sort_keys=True, ensure_ascii=False)


def _kept(by_id: dict, comment_id) -> bool:
    comment = by_id.get(comment_id)
    return comment is not None and comment.status == "ok"


def _source_id(item: dict, by_id: dict) -> str | None:
    """The comment a reply's mention takes its product from (refers_to "parent": the one above; "earlier": the one above
    that), as engine.slim._source_of finds it, or None."""
    refers = item.get("refers_to")
    comment = by_id.get(item.get("comment_id"))
    if refers not in ("parent", "earlier") or comment is None or not comment.parent_id:
        return None
    above = by_id.get(comment.parent_id)
    if refers == "earlier" and above is not None:
        above = by_id.get(above.parent_id) if above.parent_id else None
    return above.id if above is not None else None


def _first_seen(old: Thread, thread: Thread, comments) -> dict:
    """{writer of a kept comment: their first comment in the thread}, when that comment isn't kept (WholeThread.
    first_seen), for the comments kept after the restore: the earliest comment of each writer is known from the
    backup's kept comments and both copies' first_seen."""
    earliest = {}
    for facts in (old.whole_thread.first_seen, thread.whole_thread.first_seen):
        for name, when in facts.items():
            earliest[name] = min(earliest.get(name, when), when)
    for comment in old.comments:
        if comment.status == "ok" and comment.author is not None:
            name = comment.author.name
            earliest[name] = min(earliest.get(name, comment.created_at), comment.created_at)
    kept = {}
    for comment in comments:
        if comment.status == "ok" and comment.author is not None:
            name = comment.author.name
            kept[name] = min(kept.get(name, comment.created_at), comment.created_at)
    order = [*old.whole_thread.first_seen, *(name for name in kept if name not in old.whole_thread.first_seen)]
    return {name: earliest[name] for name in order if name in kept and earliest[name] < kept[name]}


def _checked(extraction: Extraction, thread: Thread) -> dict[str, tuple[list, list]]:
    """{comment id: (its items the extraction's checks keep, those they reject with why)}."""
    check = check_extraction(extraction, thread)
    found: dict[str, tuple[list, list]] = {}
    for group in (check.kept, check.kept_notes, check.kept_agreements, check.kept_care):
        for item in group:
            found.setdefault(item.comment_id, ([], []))[0].append(item.model_dump_json())
    for group in (check.rejected, check.rejected_notes, check.rejected_agreements, check.rejected_care):
        for item, why in group:
            found.setdefault(item.comment_id, ([], []))[1].append((item.model_dump_json(), why))
    return found


def report(result: RestoreResult) -> str:
    """The run in a few lines: counts and thread ids only."""
    c, i = result.comments, result.items
    verb = "Would put back" if result.dry_run else "Put back"
    lines = [
        f"Backup: {result.backup_threads:,} thread files. Library: {result.library_threads:,}, of which "
        f"{len(result.not_in_backup):,} not in the backup and {result.whole:,} whole (never checked): left as they "
        f"are; "
        f"{result.compared:,} slimmed threads compared.",
        f"{verb} the saved words of {_n(sum(c.values()), 'comment')} in {_n(len(result.changed_threads), 'thread')}: "
        f"unreadable twice {c['unreadable']:,}, found edited {c['changed']:,}, removed on Reddit {c['removed']:,}, "
        f"deleted on Reddit {c['deleted']:,}, not verified in time {c['expired']:,}, no longer used once those went "
        f"{c['not used']:,}, holding Reddit's edited text in place of their own {c['edited']:,}.",
        f"{verb} {_n(sum(i.values()), 'item')} in their extractions: mentions {i['mentions']:,}, notes "
        f"{i['notes']:,}, agreements {i['agreements']:,}, care tips {i['care']:,}.",
        f"Left as they are: {_n(result.kept_out, 'comment')} removed at their writer's request; "
        f"{_n(len(result.newer), 'thread')} newer in the library than in the backup; "
        f"{_n(len(result.problems), 'thread')} with a file that doesn't load.",
    ]
    for why, n in sorted(result.left.items()):
        lines.append(f"  comments not put back, {why}: {n:,}")
    for why, n in sorted(result.items_left.items()):
        lines.append(f"  items not put back, {why}: {n:,}")
    for label, found in (("newer in the library", result.newer), ("can't be read", result.problems)):
        for thread_id, why in sorted(found.items()):
            lines.append(f"  {label}, {why}: {thread_id}")
    if result.dry_run:
        lines.append("Dry run: nothing written.")
    return "\n".join(lines)


def _n(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 's'}"
