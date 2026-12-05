"""Putting back, from a backup and with no read on Reddit, what the old re-checks took out of the library (5 Dec 2026;
engine/restore_backup.py, `python -m engine.library restore-from-backup`).

Noemi's rule of 2 Dec 2026: a comment that recommended a product when it was posted keeps counting and showing even if
it was later deleted, removed or edited, and quotes are checked word for word against the comment as saved, never read
again on Reddit. The old apply-checks step (engine/verify.py) had already taken out of the library the words and items
of the comments a re-check found edited, removed, deleted or unreadable twice (and of the comments nothing pointed to
once those went), and replaced an edited comment's words with Reddit's current text. This puts them back from a backup
made before the checks, as the backup holds them, and keeps what is newer in the library: a pass's newer date, a thread
read, extracted or slimmed again since the backup, items the backup doesn't hold. A comment taken out at its writer's
request (the site's removal route, recorded in the library's writer_removals.json) never comes back.

Made-up threads, comments and reads only: no test reads data/ or reaches the network.
"""

import json
import shutil
from datetime import timedelta

import pytest

from engine import library, restore_backup
from engine.extract import Extraction, check_extraction
from engine.models import Thread
from engine.restore_backup import WRITER_REMOVALS, RestoreError, restore_from_backup, writer_removals
from engine.slim import slim_library
from engine.tests.test_edited_comments import EDIT, GOOSE, library_with_two_items, link, reads_at
from engine.tests.test_slim import NOW, TID, ZOJI, a_library, extraction_dict, other_thread, whole_thread_dict
from engine.tests.test_verify import comment, day, extraction_of, thread_of
from engine.verify import Ledger, apply_checks, outcome, verification_quotes

KINDS = ("mentions", "notes", "agreements", "care")


def checked_library(tmp_path):
    """The edited-comments tests' kettle thread, slimmed, copied as the backup (backup/threads, backup/extracted), then
    the old checks applied as they ran until 5 Dec 2026, every way they took words out:
    s1kept   found edited with no read of its text at hand: its words and both its items (a mention, a care tip) go
    s12note  unreadable twice, a week apart: its words and its note go
    s13care  found removed on Reddit: a stub, its care tip goes
    s4source found edited, Reddit's text at hand: it keeps that text and its note, its mention of the product goes
    s5reply  takes its product from s4source, so its mention goes, and nothing points to it any more ("not used")
    s2agree  a newer passing read: its date is stamped, and stays after the restore."""
    root = library_with_two_items(tmp_path)
    backup = tmp_path / "backup"
    shutil.copytree(root, backup)
    now = day(15)
    shown = f"{GOOSE} {EDIT}"  # the product's sentence is gone, the note's is still there
    ledger = Ledger()
    ledger.record("s1kept", day(10), "changed")
    ledger.record("s12note", day(2), "unreadable")
    ledger.record("s12note", day(10), "unreadable")
    ledger.record("s13care", day(10), "removed")
    ledger.record("s2agree", day(10), "passing")
    quotes = verification_quotes(thread_of(root), extraction_of(root))["s4source"]
    ledger.record("s4source", now - timedelta(hours=3), outcome(shown, quotes))
    reads = reads_at(tmp_path, now, {link(root, "s4source"): (timedelta(hours=3), shown)})
    result = apply_checks(root, ledger, now=now, reads=[reads])
    assert result.dropped == {"changed": 1, "unreadable": 1, "removed": 1, "not used": 1} and result.edited == 1
    return root, backup


def backup_thread(backup) -> Thread:
    return Thread.model_validate_json((backup / "threads" / f"{TID}.json").read_text(encoding="utf-8"))


def backup_raw(backup) -> dict:
    return json.loads((backup / "extracted" / f"{TID}.json").read_text(encoding="utf-8"))


def raw_of(root) -> dict:
    return json.loads((root / "extracted" / f"{TID}.json").read_text(encoding="utf-8"))


def files(root) -> dict:
    return {p.relative_to(root): p.read_bytes() for p in sorted(root.rglob("*.json"))}


def kept_items(check) -> list:
    return sorted(i.model_dump_json() for group in (check.kept, check.kept_notes, check.kept_agreements,
                                                    check.kept_care) for i in group)


# --- What comes back ---

def test_everything_the_old_checks_took_out_comes_back_as_the_backup_holds_it(tmp_path):
    root, backup = checked_library(tmp_path)
    result = restore_from_backup(root, backup)
    assert result.changed_threads == [TID]
    assert dict(result.comments) == {"changed": 1, "unreadable": 1, "removed": 1, "not used": 1, "edited": 1}
    assert dict(result.items) == {"mentions": 3, "notes": 1, "care": 2}
    before, after = backup_thread(backup), thread_of(root)
    stamped = {"s2agree": day(10)}  # the newer pass stays: nothing newer in the library is undone
    assert [c.model_copy(update={"verified_at": stamped.get(c.id, c.verified_at)}) for c in before.comments] == \
        after.comments
    assert after.whole_thread == before.whole_thread  # its dropped list, the names and first comments worked out again
    restored = raw_of(root)
    assert {kind: restored[kind] for kind in KINDS} == {kind: backup_raw(backup)[kind] for kind in KINDS}
    assert kept_items(check_extraction(extraction_of(root), after)) == kept_items(
        check_extraction(Extraction.model_validate(backup_raw(backup)), before))


def test_an_edited_comment_gets_back_the_words_it_was_saved_with(tmp_path):
    root, backup = checked_library(tmp_path)
    assert comment(root, "s4source").edited == "embed"
    restore_from_backup(root, backup)
    edited = comment(root, "s4source")
    assert edited.edited is None and edited == next(c for c in backup_thread(backup).comments if c.id == "s4source")


def test_a_second_run_changes_nothing(tmp_path):
    root, backup = checked_library(tmp_path)
    restore_from_backup(root, backup)
    after_first = files(root)
    again = restore_from_backup(root, backup)
    assert files(root) == after_first
    assert (again.changed_threads, sum(again.comments.values()), sum(again.items.values())) == ([], 0, 0)


def test_a_run_stopped_between_a_threads_two_files_is_finished_by_the_next(tmp_path, monkeypatch):
    root, backup = checked_library(tmp_path)
    whole_run = tmp_path / "whole-run"
    shutil.copytree(root, whole_run)
    restore_from_backup(whole_run, backup)
    real_write = restore_backup.write_file
    written = []

    def stops_after_one(path, data):
        if written:
            raise KeyboardInterrupt  # the machine stopped after the first file
        written.append(path)
        real_write(path, data)

    monkeypatch.setattr(restore_backup, "write_file", stops_after_one)
    with pytest.raises(KeyboardInterrupt):
        restore_from_backup(root, backup)
    monkeypatch.setattr(restore_backup, "write_file", real_write)
    restore_from_backup(root, backup)
    assert files(root) == files(whole_run)


def test_a_dry_run_counts_the_same_and_writes_nothing(tmp_path):
    root, backup = checked_library(tmp_path)
    before = files(root)
    dry = restore_from_backup(root, backup, dry_run=True)
    assert files(root) == before and dry.dry_run
    real = restore_from_backup(root, backup)
    assert (dry.changed_threads, dry.comments, dry.items) == (real.changed_threads, real.comments, real.items)


def test_the_backup_is_only_read(tmp_path):
    root, backup = checked_library(tmp_path)
    before = files(backup)
    restore_from_backup(root, backup)
    assert files(backup) == before


def test_an_answer_shows_again_the_quotes_the_checks_took_out(tmp_path):
    from engine.tests.test_pipeline import REQUEST
    from engine.tests.test_slim import kettle_library
    from engine.answer import shown_quotes
    from engine.pipeline import answer_request
    from engine.web import answer_json

    root = kettle_library(tmp_path, "library")
    assert sorted(slim_library(root, now=NOW, gold_ids=set()).slimmed) == ["1kett01", "1kett02"]
    backup = tmp_path / "backup"
    shutil.copytree(root, backup)
    before = answer_request(REQUEST, library_dir=backup, live_check_required=False)
    quoted = sorted({q.comment_id for q in shown_quotes(before.answer)})
    assert len(quoted) >= 2
    ledger = Ledger()
    for comment_id in quoted[:2]:  # two quoted comments unreadable twice, a week apart
        ledger.record(comment_id, day(2), "unreadable")
        ledger.record(comment_id, day(10), "unreadable")
    apply_checks(root, ledger, now=day(15))
    checked = answer_request(REQUEST, library_dir=root, live_check_required=False)
    assert not {q.comment_id for q in shown_quotes(checked.answer)} & set(quoted[:2])
    result = restore_from_backup(root, backup)
    assert result.comments["unreadable"] == 2
    after = answer_request(REQUEST, library_dir=root, live_check_required=False)
    assert answer_json(after) == answer_json(before) and after.text() == before.text()


# --- What never comes back ---

def test_a_comment_removed_at_its_writers_request_never_comes_back(tmp_path):
    root, backup = checked_library(tmp_path)
    (root / WRITER_REMOVALS).write_text(json.dumps([f"{TID}:s13care"]), encoding="utf-8")
    result = restore_from_backup(root, backup, keep_out=writer_removals([root / WRITER_REMOVALS]))
    removed = comment(root, "s13care")
    assert (removed.status, removed.body, removed.author) == ("removed", "[removed]", None)
    assert not [item for kind in KINDS for item in raw_of(root)[kind] if item["comment_id"] == "s13care"]
    assert result.kept_out == 1 and result.comments["removed"] == 0 and result.comments["unreadable"] == 1
    assert result.items_left["removed at the writer's request"] == 1  # its care tip


def test_writer_removals_name_comments_by_id_in_any_of_three_forms(tmp_path):
    path = tmp_path / WRITER_REMOVALS
    path.write_text(json.dumps(["1abc:c1one", "c2two", {"thread": "1abc", "comment": "c3three",
                                                      "asked_on": "2026-12-04"}]), encoding="utf-8")
    assert writer_removals([path]) == {"c1one", "c2two", "c3three"}
    assert writer_removals([tmp_path / "none.json"]) == set()  # no file: no removal asked for


@pytest.mark.parametrize("text", ["{not json", json.dumps({"comments": "c1one"}), json.dumps([3])])
def test_a_writer_removals_file_that_cant_be_read_stops_the_run_before_anything_is_written(tmp_path, text):
    root, backup = checked_library(tmp_path)
    (root / WRITER_REMOVALS).write_text(text, encoding="utf-8")
    before = files(root)
    with pytest.raises(RestoreError):
        writer_removals([root / WRITER_REMOVALS])
    assert library.main(["restore-from-backup", "--backup", str(backup), "--library", str(root)]) == 1
    assert files(root) == before


def test_a_thread_read_again_since_the_backup_keeps_its_newer_state(tmp_path):
    root, backup = checked_library(tmp_path)
    data = json.loads((root / "threads" / f"{TID}.json").read_text(encoding="utf-8"))
    data["checked_live_at"] = "2026-12-03T10:00:00Z"  # read on Reddit again after the backup
    (root / "threads" / f"{TID}.json").write_text(json.dumps(data), encoding="utf-8")
    before = files(root)
    result = restore_from_backup(root, backup)
    assert files(root) == before and result.newer == {TID: "read again"} and not result.changed_threads


def test_a_comment_read_again_with_new_words_marks_its_thread_newer(tmp_path):
    root, backup = checked_library(tmp_path)
    data = json.loads((root / "threads" / f"{TID}.json").read_text(encoding="utf-8"))
    for cm in data["comments"]:
        if cm["id"] == "s7copy":
            cm["score"] = 40  # its score as a later read showed it
    (root / "threads" / f"{TID}.json").write_text(json.dumps(data), encoding="utf-8")
    result = restore_from_backup(root, backup)
    assert result.newer == {TID: "read again"} and comment(root, "s1kept").status == "not_kept"


def test_a_thread_extracted_again_since_the_backup_keeps_its_newer_state(tmp_path):
    root, backup = checked_library(tmp_path)
    raw = raw_of(root)
    raw["extracted_at"] = "2026-12-03T10:00:00Z"
    (root / "extracted" / f"{TID}.json").write_text(json.dumps(raw), encoding="utf-8")
    before = files(root)
    result = restore_from_backup(root, backup)
    assert files(root) == before and result.newer == {TID: "extracted again"}


def test_items_no_check_took_out_stay_out(tmp_path):
    """An item taken out by hand since the backup (an ethics decision, say), its comment still kept: no check took it
    out, so it isn't put back, and is counted."""
    root, backup = checked_library(tmp_path)
    raw = raw_of(root)
    raw["mentions"] = [m for m in raw["mentions"] if m["comment_id"] != "s7copy"]
    (root / "extracted" / f"{TID}.json").write_text(json.dumps(raw), encoding="utf-8")
    result = restore_from_backup(root, backup)
    assert not [m for m in raw_of(root)["mentions"] if m["comment_id"] == "s7copy"]
    assert result.items_left["no check took it out"] == 1 and result.comments["unreadable"] == 1


def test_a_comment_no_longer_used_comes_back_only_beside_a_comment_a_check_took_out(tmp_path):
    """"Not used" leaves no reason in the thread: a comment loses its words that way only when a check took out the
    items pointing to it. Alone in its thread, such a comment was taken out by something else, and stays out."""
    root = a_library(tmp_path, [whole_thread_dict()], {TID: extraction_dict()})
    assert slim_library(root, now=NOW, gold_ids=set()).slimmed == [TID]
    backup = tmp_path / "backup"
    shutil.copytree(root, backup)
    data = json.loads((root / "threads" / f"{TID}.json").read_text(encoding="utf-8"))
    for cm in data["comments"]:
        if cm["id"] == "s7copy":
            cm.update(status="not_kept", body="", author=None)
            cm.pop("verified_at", None)
    (root / "threads" / f"{TID}.json").write_text(json.dumps(data), encoding="utf-8")
    raw = raw_of(root)
    raw["mentions"] = [m for m in raw["mentions"] if m["comment_id"] != "s7copy"]
    (root / "extracted" / f"{TID}.json").write_text(json.dumps(raw), encoding="utf-8")
    before = files(root)
    result = restore_from_backup(root, backup)
    assert files(root) == before and result.left["not used, with no check's drop in its thread"] == 1


def test_threads_the_backup_doesnt_hold_and_whole_threads_are_left_as_they_are(tmp_path):
    root, backup = checked_library(tmp_path)
    for name in ("1later1", "1whole1"):
        (root / "threads" / f"{name}.json").write_text(json.dumps(other_thread(name)), encoding="utf-8")
    shutil.copy(root / "threads" / "1whole1.json", backup / "threads" / "1whole1.json")
    before = {p: b for p, b in files(root).items() if TID not in str(p)}
    result = restore_from_backup(root, backup)
    assert {p: b for p, b in files(root).items() if TID not in str(p)} == before
    assert result.not_in_backup == ["1later1"] and result.changed_threads == [TID]


def test_a_comment_whose_items_would_check_otherwise_stays_out_and_the_rest_comes_back(tmp_path):
    """s5reply takes its product from s4source. Once s4source is taken out at its writer's request (its words, writer
    and items gone), s5reply's mention would be rejected (its source unreadable) where the backup's check kept it:
    s5reply stays out, and the rest of the thread comes back."""
    root, backup = checked_library(tmp_path)
    data = json.loads((root / "threads" / f"{TID}.json").read_text(encoding="utf-8"))
    for cm in data["comments"]:
        if cm["id"] == "s4source":  # taken out at its writer's request, as Claude does it at an upkeep
            cm.update(status="not_kept", body="", author=None)
            cm.pop("verified_at", None)
            cm.pop("edited", None)
    (root / "threads" / f"{TID}.json").write_text(json.dumps(data), encoding="utf-8")
    raw = raw_of(root)
    for kind in KINDS:
        raw[kind] = [item for item in raw[kind] if item["comment_id"] != "s4source"]
    (root / "extracted" / f"{TID}.json").write_text(json.dumps(raw), encoding="utf-8")
    result = restore_from_backup(root, backup, keep_out={"s4source"})
    assert comment(root, "s4source").status == "not_kept" and comment(root, "s5reply").status == "not_kept"
    assert not [item for kind in KINDS for item in raw_of(root)[kind] if item["comment_id"] in ("s4source", "s5reply")]
    assert result.left["its items would be checked otherwise than in the backup"] == 1
    assert dict(result.comments) == {"changed": 1, "unreadable": 1, "removed": 1} and result.kept_out == 1
    assert result.changed_threads == [TID]
    check = check_extraction(extraction_of(root), thread_of(root))
    assert {m.comment_id for m in check.kept} >= {"s1kept"} and not check.rejected_care


def test_comments_a_check_took_out_before_the_backup_stay_out_and_are_counted_by_reason(tmp_path):
    """Review of the restore, 5 Dec 2026: a backup holds no words for a comment a check took out before it was made (on
    main's library, 3,200 found edited or not verified in time before 30 Nov 2026). Such a comment can't come back from
    it, and the run counts it by the reason recorded, so a report can't read as if every drop came back."""
    root, backup = checked_library(tmp_path)
    for kind in ("threads", "extracted"):  # the checks had run before this backup was made
        shutil.copy(root / kind / f"{TID}.json", backup / kind / f"{TID}.json")
    before = files(root)
    result = restore_from_backup(root, backup)
    assert files(root) == before and not result.changed_threads and not result.comments
    assert dict(result.left) == {"the backup holds no words for them either (dropped before it, found edited)": 1,
                                 "the backup holds no words for them either (dropped before it, unreadable twice)": 1}
    said = restore_backup.report(result)
    assert ("comments not put back, the backup holds no words for them either (dropped before it, found edited): 1"
            in said)


def test_comments_a_check_took_out_in_a_thread_the_backup_doesnt_hold_are_counted_by_reason(tmp_path):
    """The threads read on demand on 1 Dec 2026 came after the backup: what the checks took out of them stays out
    (13 comments on main's library), and the run counts it, by the reason recorded."""
    root, backup = checked_library(tmp_path)
    for kind in ("threads", "extracted"):
        (backup / kind / f"{TID}.json").unlink()
    result = restore_from_backup(root, backup)
    assert result.not_in_backup == [TID] and not result.changed_threads
    assert dict(result.left) == {"in threads the backup doesn't hold (found edited)": 1,
                                 "in threads the backup doesn't hold (unreadable twice)": 1}


def test_comments_a_check_took_out_in_a_thread_newer_in_the_library_are_counted_by_reason(tmp_path):
    root, backup = checked_library(tmp_path)
    data = json.loads((root / "threads" / f"{TID}.json").read_text(encoding="utf-8"))
    data["checked_live_at"] = "2026-12-03T10:00:00Z"  # read on Reddit again after the backup
    (root / "threads" / f"{TID}.json").write_text(json.dumps(data), encoding="utf-8")
    result = restore_from_backup(root, backup)
    assert result.newer == {TID: "read again"}
    assert dict(result.left) == {"in threads newer in the library than the backup (found edited)": 1,
                                 "in threads newer in the library than the backup (unreadable twice)": 1}


# --- The command ---

def test_the_command_prints_ids_and_counts_only_and_reads_nothing_on_reddit(tmp_path, monkeypatch, capsys):
    from engine import live_check

    def no_reads(*args, **kwargs):
        raise AssertionError("restore-from-backup read something on Reddit")

    root, backup = checked_library(tmp_path)  # made with the old checks' reads, before Reddit is closed off
    monkeypatch.setattr(live_check, "LiveChecker", no_reads)
    monkeypatch.setattr(live_check, "_http_get", no_reads)
    before = files(root)
    assert library.main(["restore-from-backup", "--backup", str(backup), "--library", str(root), "--dry-run"]) == 0
    said = capsys.readouterr().out
    assert files(root) == before and "Dry run: nothing written." in said
    assert "5 comments" in said and "6 items" in said
    assert library.main(["restore-from-backup", "--backup", str(backup), "--library", str(root)]) == 0
    said += capsys.readouterr().out
    assert comment(root, "s1kept").status == "ok"
    words = [ZOJI, GOOSE, EDIT, "alice_t", "Zojirushi", "Fellow Stagg"]
    assert not [w for w in words if w in said]
    assert library.main(["restore-from-backup", "--library", str(root)]) == 2  # no backup named
    assert library.main(["restore-from-backup", "--backup", str(tmp_path / "nowhere"), "--library", str(root)]) == 1


def test_the_command_reads_the_librarys_writer_removals_and_more_named_with_keep_out(tmp_path, capsys):
    root, backup = checked_library(tmp_path)
    (root / WRITER_REMOVALS).write_text(json.dumps(["s13care"]), encoding="utf-8")
    more = tmp_path / "more.json"
    more.write_text(json.dumps(["s12note"]), encoding="utf-8")
    assert library.main(["restore-from-backup", "--backup", str(backup), "--library", str(root),
                         "--keep-out", str(more)]) == 0
    assert comment(root, "s13care").status == "removed" and comment(root, "s12note").status == "not_kept"
    assert comment(root, "s1kept").status == "ok"
    assert "2 comments removed at their writer's request" in capsys.readouterr().out


def test_the_module_never_imports_a_reddit_reader():
    source = open(restore_backup.__file__, encoding="utf-8").read()
    assert not [name for name in ("live_check", "parse_reddit", "bright_data", "arctic_shift", "requests", "urllib",
                                  "socket") if f"import {name}" in source or f"from engine.{name}" in source]


# --- The notes ---

def test_deploy_md_says_where_the_next_deploy_must_come_from_and_what_stays_out():
    """Review of the restore, 5 Dec 2026: main at 991fc4b still runs apply-checks with the bucket's record before
    bundling, so a deploy from it would take out again what the restore put back. DEPLOY.md says the next deploy comes
    from a checkout holding ae12341 (the integration merge), the way back if it doesn't, and what no backup here
    holds."""
    from pathlib import Path

    deploy_md = (Path(restore_backup.__file__).resolve().parents[1] / "deploy" / "cloudrun" / "DEPLOY.md").read_text(
        encoding="utf-8")
    top = " ".join(deploy_md.split("## What lives where", 1)[0].split())
    assert "ae12341" in top and "991fc4b" in top and "would take the 2,691 comments" in top
    assert "run `restore-from-backup` again from the 1 Dec backup" in top
    assert "3,200 comments" in top and "722 found edited" in top and "2,478 not verified in time" in top
