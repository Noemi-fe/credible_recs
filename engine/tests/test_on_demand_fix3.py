"""The thin-answers round's review, fixed (third fix round, 1 Dec 2026), tests first: each from a reviewer's repro.

1. Holds. A request closed as "enough threads about it already" (another request of its kind had just been read), and
   every record written before this deploy (no "added"), hold a thin answer's kind 7 days after a reading that added
   threads, never 30.
2. A reading's own threads. A visitor's request queued again is closed by what this reading read: failed when its new
   threads were all let go (read again after a day), "no new threads" at once when it found none.
3. Re-reads are paid from backfill's share (the coordinator's call, as DEPLOY.md says): a visitor's re-read starts only
   when a backfill read could (backfill_stop, the guard with visitors' seconds kept), its seconds are backfill's, it
   stops at backfill's 340-thread bundle line, and a no rests backfill, never visitors' reading.
4. At most 20 visitors' requests wait in all: a kind not read yet joining a full line takes the place of the newest
   re-read not begun, which goes back to its record, due again.
5. A Gemini rest, and the calls kept for visitors: no re-read starts while Gemini rests; backfill's room counts the
   calls of threads waiting for Gemini; a kind not read yet is read before others' waiting threads are extracted.
6. What a re-read's visitor is told: never anything false. A re-read under way is told a begun read's wait; one not
   begun, the day it is really read, in the existing sentence, "used up for now" only when the allowance is; "taking
   longer than usual" never follows a "check back tomorrow" that was right.
7. An answer short only because Reddit couldn't be read during the live check starts no paid read: its threads are
   there. Once Reddit reads again, a kind that is really thin is read.
8. eval/everyday.py counts an answer as one the site would queue by the site's own rule (on_demand.wants_reading), so
   a thin answer with no picks is "not read yet", as the site shows it.
9. A Gemini that can't be reached (a URLError that isn't a timeout: DNS, a refused connection) is waited out as a busy
   spell at first, and its requests close as failed 2 hours into it; it then doesn't rest as if busy.
10. A run's extraction asks the free-tier guard as reading does: runs started only for threads waiting for Gemini
    never asked it, and the reviewers' worst month of them billed 22,680 seconds, 24.7% of the month's 92,000.
11. The guard's projection never has the reader spend more than its month's time: visitors' first 15,000 seconds,
    spent in a day, had it project the rest of the month at that day's pace, past 90%, so it said no to visitors for
    days in a month that really ended near 76%.

Every text is made up; every service is a stand-in (engine/tests/on_demand_fakes.py, fake_google.py): no test reaches
the network.
"""

import importlib.util
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from engine import config, free_tier, gemini_extract, on_demand
from engine.free_tier import Use
from engine.gemini_extract import GeminiClient, GeminiError
from engine.on_demand import BundleStore, Entry, Item, Outcome, Queue, QueueStore, entry_for
from engine.query import parse_query
from engine.tests.fake_google import FakeGoogle
from engine.tests.on_demand_fakes import NOW, FakeArchive, FakeGemini, Ticks
from engine.tests.test_on_demand_8020 import a_run as gemini_run
from engine.tests.test_on_demand_8020 import READ_SECONDS, many_teapots, runs_started, simulate_month
from engine.tests.test_on_demand_backfill import PRODUCT_SECONDS, FakeGuard, with_candidates
from engine.tests.test_on_demand_backfill import run as guarded
from engine.tests.test_on_demand_job import (NAME, QUEUE, THREADS, bucket, more_teapots, queued, run, the_bundle,
                                             the_queue)
from engine.tests.test_on_demand_thin import REREAD as MORE, a_queue_with, answered, gadget, later, queue_thin, site

TEAPOT = "teapot for loose leaf tea"
POURS = "teapot that pours well"
WEEK = timedelta(days=config.ON_DEMAND_THIN_AGAIN_DAYS)


# --- 1. Holds ---

def test_two_requests_of_a_thin_kind_read_together_let_it_be_read_again_after_7_days(tmp_path, monkeypatch):
    # The review's finding 1: the job reads the first (it adds threads) and closes the second as "enough threads about
    # it already" with nothing found of its own; that record held the kind 30 days at the site and in backfill.
    every = many_teapots(monkeypatch, 10)  # 13 teapot threads in the archive
    google, at, ticks = FakeGoogle(), [NOW], Ticks()
    reader = site(tmp_path, google, now=lambda: at[0], clock=ticks)
    for request in (TEAPOT, POURS):
        assert reader.after_answer(answered(request, own=7, picks=1)).state is not None
    run(tmp_path, google, FakeArchive(threads=every))
    records = {entry.key.split("/")[-1]: entry for entry in the_queue(google).entries}
    assert records["leaf+loose"].added == 8 and records["pour"].note == "enough threads about it already"
    later(at, ticks, NOW + WEEK - timedelta(minutes=1))
    assert reader.after_answer(answered(TEAPOT, own=15, picks=2)).state is None  # inside the 7 days
    queue = the_queue(google)
    with_candidates(queue, [Entry.waiting_for(parse_query("teapot"), had=15, backfill=True)])
    due = on_demand.backfill_due(queue, NOW + WEEK + timedelta(hours=1))
    assert due is not None and (due.product_type, due.more) == ("teapot", True)
    later(at, ticks, NOW + WEEK + timedelta(hours=1))
    assert reader.after_answer(answered(TEAPOT, own=15, picks=2)).state["message"] == MORE


def test_a_request_closed_as_enough_holds_its_kind_7_days_like_the_reading_that_brought_the_threads():
    entry = entry_for(parse_query(POURS), had=7, thin=True)
    entry.finish(NOW, found=0, note="enough threads about it already")
    assert entry.added == 0 and not entry.thin_due(NOW + WEEK - timedelta(minutes=1)) and entry.thin_due(NOW + WEEK)
    nothing = entry_for(parse_query(POURS), had=7, thin=True)
    nothing.finish(NOW, found=0, note="no new threads in the archive")  # a reading that found nothing new: 30 days
    assert not nothing.thin_due(NOW + timedelta(days=29)) and nothing.thin_due(NOW + timedelta(days=30))


def record_before_this_deploy(found: int, note: str, days_ago: int) -> dict:
    """A done record as the live site's code (0837f29) writes it: no thin, more or added."""
    entry = entry_for(parse_query(TEAPOT), had=4)
    entry.finish(NOW - timedelta(days=days_ago), found=found, note=note)
    data = entry.as_json()
    for name in ("thin", "more", "added"):
        del data[name]
    return data


def test_a_record_written_before_this_deploy_takes_its_found_as_the_threads_its_reading_added():
    # The review's finding 25: every record the live queue holds (43 readings in November) loaded with added 0, so each
    # kind read in November was held 30 days, not 7.
    old = Entry.from_json(record_before_this_deploy(found=4, note="4 threads read and extracted", days_ago=8))
    assert old.added == 4 and old.thin_due(NOW) and not old.due_again(NOW)
    early = Entry.from_json(record_before_this_deploy(found=4, note="4 threads read and extracted", days_ago=6))
    assert not early.thin_due(NOW)
    none = Entry.from_json(record_before_this_deploy(found=0, note="no new threads in the archive", days_ago=8))
    assert none.added == 0 and not none.thin_due(NOW) and none.thin_due(NOW + timedelta(days=22))
    enough = Entry.from_json(record_before_this_deploy(found=0, note="enough threads about it already", days_ago=8))
    assert enough.thin_due(NOW)
    written = entry_for(parse_query(TEAPOT), had=4, thin=True)
    written.finish(NOW, found=5, added=0)  # this round's: added stays what it says
    assert Entry.from_json(written.as_json()).added == 0


def test_a_kind_read_in_november_is_queued_again_7_days_on_at_the_site_and_in_backfill(tmp_path):
    google, at, ticks = FakeGoogle(), [NOW], Ticks()

    def november(queue: Queue):
        queue.entries.append(Entry.from_json(record_before_this_deploy(found=4, note="4 threads read and extracted",
                                                                      days_ago=8)))
    QueueStore(bucket(google)).change(november)
    reader = site(tmp_path, google, now=lambda: at[0], clock=ticks)
    assert reader.after_answer(answered("teapot that pours well", own=10, picks=1)).state["message"] == MORE
    queue = the_queue(google)
    queue.entries = [entry for entry in queue.entries if entry.status == "done"]
    with_candidates(queue, [Entry.waiting_for(parse_query("teapot"), had=10, backfill=True)])
    due = on_demand.backfill_due(queue, NOW)
    assert due is not None and (due.product_type, due.more) == ("teapot", True)


# --- 2. A reading's own threads ---

def test_a_request_queued_again_whose_new_threads_are_all_let_go_is_closed_as_failed(tmp_path, monkeypatch):
    # The review's finding 4: its earlier reading's 3 threads, still in the bundle, made it close as "3 threads read and
    # extracted", held 30 days, where a first reading with the same refusals closes as failed and is read again after
    # a day.
    every = many_teapots(monkeypatch, 10)
    google = FakeGoogle()
    queue_thin(google, had=6)
    run(tmp_path, google, FakeArchive(threads=every[:3]))
    assert the_queue(google).entries[0].added == 3
    at = NOW + WEEK + timedelta(hours=1)
    queue_thin(google, had=6)  # asked again: the same request, queued again

    class RefusesNew(FakeGemini):  # Gemini refuses every thread the first reading hadn't read
        def __call__(self, url, headers, body):
            text = json.loads(body)["contents"][0]["parts"][0]["text"]
            if any(int(n) > 3 for n in re.findall(r"^\[t([0-9]+)[a-z]\] score", text, re.M)):
                raise GeminiError("Gemini answered 400: made-up refusal", status=400)
            return super().__call__(url, headers, body)

    run(tmp_path / "again", google, FakeArchive(threads=every), RefusesNew(), now=at)  # a fresh archive cache
    [entry] = the_queue(google).entries
    assert entry.status == "done" and entry.failed_reads == 1 and entry.added == 0
    assert entry.read_again_after == (at + timedelta(days=config.ON_DEMAND_RETRY_DAYS)).isoformat()
    assert entry.found == 3  # the earlier reading's threads, as a visitor's request queued again counts them


def test_a_request_queued_again_that_finds_nothing_new_is_closed_at_once_and_waits_30_days(tmp_path):
    google = FakeGoogle()
    queue_thin(google, had=6)
    run(tmp_path, google)  # the archive's 3 threads
    at = NOW + WEEK + timedelta(hours=1)
    queue_thin(google, had=6)
    report = run(tmp_path, google, now=at)  # the same 3: nothing new
    [entry] = the_queue(google).entries
    assert report.threads_read == 0 and report.requests_done == ["teapot"]
    assert (entry.status, entry.found, entry.added, entry.failed_reads) == ("done", 3, 0, 0)
    assert entry.note == "no new threads in the archive"
    assert entry.read_again_after == (at + timedelta(days=config.ON_DEMAND_READ_AGAIN_DAYS)).isoformat()


# --- 3. Re-reads are paid from backfill's share ---

def with_usage(google, seconds: float, backfill: float = 0.0, at=NOW) -> None:
    def edit(queue: Queue):
        queue.usage_now(at).update(seconds=seconds, backfill_seconds=backfill)

    QueueStore(bucket(google)).change(edit)


def test_a_visitors_re_read_starts_only_when_a_backfill_read_could_and_waits_for_its_visitor(tmp_path):
    # The review's finding 5: backfill past its pace (70,000 s by 9 Oct), the guard never asked, a visitor's re-read
    # read 8 threads all the same, its seconds counted as visitors'.
    google, guard = FakeGoogle(), FakeGuard(yes=True)
    with_usage(google, seconds=70_000, backfill=70_000)
    queue_thin(google, had=10, more=True)
    report = guarded(tmp_path, google, guard)
    queue = the_queue(google)
    assert report.threads_read == 0 and guard.asked == [] and queue.backfill_resting_why == "pace"
    [entry] = queue.waiting()  # still waiting for its visitor, never taken off as backfill's would be
    assert entry.more and not entry.backfill and queue.resting_until is None  # visitors' reading doesn't rest


def test_a_visitors_re_read_asks_the_guard_with_visitors_seconds_kept_and_a_no_rests_backfill_only(tmp_path):
    # The review's finding 5, repro 1b: visitors at 14,000 s, the guard near its line. The re-read took the month's last
    # room unasked, and a visitor's kind not read yet asked 30 minutes later was refused and rested 6 hours.
    google, guard = FakeGoogle(), FakeGuard(yes=False)
    with_usage(google, seconds=14_000)
    queue_thin(google, had=10, more=True)
    assert guarded(tmp_path, google, guard).threads_read == 0
    [asked] = guard.asked  # the read's seconds and the rest of visitors' first 15,000 kept for them
    assert asked["reader_seconds"] + asked["extra_seconds"] == pytest.approx(
        14_000 + PRODUCT_SECONDS + config.ON_DEMAND_GUARD_FREE_SECONDS - 14_000)
    queue = the_queue(google)
    assert queue.backfill_resting_why == "guard" and queue.resting_until is None and queue.waiting()[0].more
    usage = queue.usage_now(NOW)
    assert usage["backfill_seconds"] == pytest.approx(usage["seconds"] - 14_000, abs=0.1)  # the run is backfill's
    queued(google, "electric kettle that lasts")
    report = guarded(tmp_path, google, guard, now=NOW + timedelta(minutes=30))
    assert report.requests_read == ["electric kettle"] and len(guard.asked) == 1  # under 15,000: never asked


def test_past_visitors_first_15000_seconds_a_re_read_asks_as_backfill_does_and_never_rests_visitors_reading(
        tmp_path):
    google, guard = FakeGoogle(), FakeGuard(yes=False)
    with_usage(google, seconds=20_000)
    queue_thin(google, had=10, more=True)
    guarded(tmp_path, google, guard)
    assert [asked["extra_seconds"] for asked in guard.asked] == [PRODUCT_SECONDS]  # nothing left to keep for them
    queue = the_queue(google)
    assert queue.backfill_resting_why == "guard" and queue.resting_until is None


def test_a_visitors_re_read_is_paid_from_backfills_seconds(tmp_path):
    google, guard = FakeGoogle(), FakeGuard(yes=True)
    queue_thin(google, had=10, more=True)
    report = guarded(tmp_path, google, guard)
    assert report.threads_read == 3 and len(guard.asked) == 1
    assert [line["product_type"] for line in report.backfill] == ["teapot"]
    usage = the_queue(google).usage_now(NOW)
    assert usage["backfill_seconds"] == usage["seconds"]  # its read, its threads' extraction and the run's start


def test_at_backfills_bundle_line_a_visitors_re_read_makes_way_and_a_kind_not_read_yet_is_read(tmp_path):
    # The review's findings 3, 6 and 16: re-reads read on to the bundle's 500, and the next kind not read yet rested
    # "full" a day at a time until a deploy.
    google, guard = FakeGoogle(), FakeGuard(yes=True)
    before = entry_for(parse_query(TEAPOT), had=6, thin=True)
    before.finish(NOW - timedelta(days=8), found=3)
    QueueStore(bucket(google)).change(lambda queue: queue.entries.append(before))
    queue_thin(google, had=10, more=True)  # asked again: its record queued again as a re-read
    queued(google, "electric kettle that lasts")
    filler = {f"1x{n:03d}": Item(thread="{}", extraction="{}", entry="kitchen/made-up/", product_type="made-up",
                                 added_at=NOW.isoformat()).as_json()
              for n in range(config.ON_DEMAND_BACKFILL_BUNDLE_THREADS)}
    google.put(NAME, THREADS, json.dumps({"version": 1, "threads": filler}).encode())
    report = guarded(tmp_path, google, guard)
    queue = the_queue(google)
    assert report.requests_read == ["electric kettle"] and guard.asked == []
    assert queue.waiting() == [] and queue.backfill_resting_why == "bundle"
    teapot = queue.find(before.key)  # its record as it was, due again: asked about later, it is queued again
    assert (teapot.status, teapot.done_at, teapot.found) == ("done", before.done_at, 3)
    assert teapot.thin_due(NOW) and teapot.note == on_demand.MADE_WAY_NOTE


def test_at_backfills_bundle_line_the_site_queues_no_re_read(tmp_path):
    for threads, queued_ in ((config.ON_DEMAND_BACKFILL_BUNDLE_THREADS, False),
                             (config.ON_DEMAND_BACKFILL_BUNDLE_THREADS - 1, True)):
        google = FakeGoogle()
        QueueStore(bucket(google)).change(lambda queue: setattr(queue, "bundle_threads", threads))
        outcome = site(tmp_path / str(threads), google).after_answer(answered(TEAPOT, own=10, picks=1))
        assert (outcome.state is not None) is queued_ and bool(the_queue(google).waiting()) is queued_
        if not queued_:
            assert outcome == Outcome(remember=False)  # what the library has, asked about again later


def test_the_site_starts_no_run_only_for_a_re_read_backfill_cant_read_now(tmp_path):
    def resting(queue: Queue):
        queue.rest_backfill(NOW + timedelta(hours=24), "guard")

    for name, edit, starts in (("pace", lambda q: q.usage_now(NOW).update(seconds=70_000, backfill_seconds=70_000),
                                False),
                               ("resting", resting, False), ("free", lambda q: None, True)):
        google = FakeGoogle()
        QueueStore(bucket(google)).change(lambda queue: edit(queue) and None)
        site(tmp_path / name, google).after_answer(answered(TEAPOT, own=10, picks=1))
        assert (runs_started(google) == 1) is starts, name
    google = FakeGoogle()  # a kind not read yet starts one whatever backfill's limits say
    QueueStore(bucket(google)).change(lambda q: q.usage_now(NOW).update(seconds=70_000, backfill_seconds=70_000)
                                      and None)
    site(tmp_path / "unread", google).after_answer(answered(TEAPOT, own=0, picks=0))
    assert runs_started(google) == 1


def test_a_re_read_its_kinds_other_readings_filled_is_closed_without_asking_the_guard(tmp_path):
    google, guard = FakeGoogle(), FakeGuard(yes=False)
    queue_thin(google, had=config.ON_DEMAND_THIN_MOST_THREADS, more=True)
    assert guarded(tmp_path, google, guard).threads_read == 0 and guard.asked == []
    [entry] = the_queue(google).entries
    assert (entry.status, entry.note) == ("done", on_demand.ENOUGH_NOTE)


# --- 4. At most 20 visitors' requests wait in all, kinds not read yet first ---

def test_a_kind_not_read_yet_joining_a_full_line_takes_the_place_of_the_newest_re_read_not_begun(tmp_path):
    # The review's finding 17: with 20 re-reads waiting, 20 kinds not read yet still joined: 40 waited, against the
    # 20 that the bundle's room (340 + 20 x 8 = 500) and the told waits assume.
    most = config.ON_DEMAND_MAX_WAITING
    google = FakeGoogle()
    rereads = [gadget(n, more=True) for n in range(most)]
    rereads[0].started_at = NOW.isoformat()  # begun by a run: it never makes way
    newest = rereads[-1]  # a done record queued again: read 8 days ago, its reading added 8 threads
    newest.done_at, newest.found, newest.added = (NOW - timedelta(days=8)).isoformat(), 8, 8
    a_queue_with(google, *rereads)
    reader = site(tmp_path, google)
    assert reader.after_answer(answered(TEAPOT, own=0, picks=0)).state is not None
    queue = the_queue(google)
    assert len(queue.visitors_waiting()) == most and queue.visitors_waiting()[-1].product_type == "teapot"
    made_way = queue.find(newest.key)  # back to done, due again: asked about later, it is queued again
    assert (made_way.status, made_way.note, made_way.done_at) == ("done", on_demand.MADE_WAY_NOTE, newest.done_at)
    assert made_way.thin_due(NOW) and made_way.added == 8
    assert reader.after_answer(answered("electric kettle", own=0, picks=0)).state is not None
    queue = the_queue(google)
    assert queue.find(rereads[-2].key) is None  # never read before: taken off the queue
    assert len(queue.visitors_waiting()) == most and len(queue.unread_waiting()) == 2
    # A re-read joins only while a place is free, as before.
    assert reader.after_answer(answered("toaster", own=10, picks=1)) == Outcome(remember=False)


def test_a_full_line_of_re_reads_already_begun_or_of_kinds_not_read_yet_takes_no_one_more(tmp_path):
    most = config.ON_DEMAND_MAX_WAITING
    for name, entries in (("begun", [gadget(n, more=True) for n in range(most)]),
                          ("unread", [gadget(n) for n in range(most)])):
        for entry in entries:
            entry.started_at = NOW.isoformat()
        google = FakeGoogle()
        a_queue_with(google, *entries)
        assert site(tmp_path / name, google).after_answer(answered(TEAPOT, own=0, picks=0)) == Outcome(
            remember=False), name
        assert len(the_queue(google).waiting()) == most


def test_a_queue_written_with_more_than_20_waiting_comes_back_to_20_as_kinds_not_read_yet_join(tmp_path):
    most = config.ON_DEMAND_MAX_WAITING
    google = FakeGoogle()
    a_queue_with(google, *[gadget(n, more=True) for n in range(most)], *[gadget(most + n) for n in range(most - 1)])
    assert site(tmp_path, google).after_answer(answered(TEAPOT, own=0, picks=0)).state is not None
    queue = the_queue(google)
    assert len(queue.visitors_waiting()) == most and queue.rereads_not_begun(NOW) == []


# --- 5. A Gemini rest, and the calls kept for visitors ---

def gemini_resting(minutes: int = 60):
    def edit(queue: Queue):
        queue.gemini_busy_until = (NOW + timedelta(minutes=minutes)).isoformat()

    return edit


def test_while_gemini_rests_no_re_read_starts_and_a_kind_not_read_yet_is_still_read_from_the_archive(tmp_path):
    # The review's findings 2, 7 and 9: the day's calls don't grow while Gemini rests, so every waiting re-read passed
    # the room check at the same count and was read; their threads then took the calls kept for visitors' reads, and
    # were extracted ahead of a kind not read yet asked about after the rest.
    google, guard = FakeGoogle(), FakeGuard(yes=True)
    queue_thin(google, had=10, more=True)
    queued(google, "electric kettle that lasts")
    QueueStore(bucket(google)).change(gemini_resting())
    report = guarded(tmp_path, google, guard)
    assert report.requests_read == ["electric kettle"] and guard.asked == []
    [teapot] = the_queue(google).waiting()
    assert (teapot.product_type, teapot.started_at, teapot.read_at) == ("teapot", None, None)


def test_while_gemini_rests_the_site_starts_no_run_only_for_a_re_read(tmp_path):
    google = FakeGoogle()
    QueueStore(bucket(google)).change(gemini_resting())
    site(tmp_path, google).after_answer(answered(TEAPOT, own=10, picks=1))
    assert runs_started(google) == 0
    site(tmp_path / "unread", google).after_answer(answered("electric kettle", own=0, picks=0))
    assert runs_started(google) == 1  # a kind not read yet: its archive is read meanwhile


class BusyGemini(FakeGemini):
    def __call__(self, url, headers, body):
        self.calls += 1
        raise GeminiError("Gemini answered 503: made-up high demand", status=503)


def test_backfills_room_counts_the_calls_the_threads_waiting_for_gemini_will_take(tmp_path):
    # The review's finding 7 (its backfill part predates this round): calls spent only, not calls committed.
    google, guard = FakeGoogle(), FakeGuard(yes=True)
    queued(google, TEAPOT)  # a visitor's kind not read yet: read, its 3 threads left waiting by a busy Gemini
    run(tmp_path, google, fake_gemini=BusyGemini())
    queue = the_queue(google)
    assert queue.gemini_busy(NOW + timedelta(minutes=1)) and queue.gemini_waiting == 3
    waiting = sum(on_demand._item_calls(item) for item in the_bundle(google).threads.values())
    spent = config.ON_DEMAND_GEMINI_CALLS_A_DAY - config.ON_DEMAND_CALLS_PER_PRODUCT * (
        1 + config.ON_DEMAND_BACKFILL_VISITOR_REQUESTS) - waiting + 1  # spent alone leaves room; with them, none

    def edit(queue: Queue):
        queue.usage_now(NOW).update(gemini_calls=spent)
        queue.add(Entry.waiting_for(parse_query("electric kettle"), had=0, backfill=True))

    QueueStore(bucket(google)).change(edit)
    report = guarded(tmp_path / "backfill", google, guard, now=NOW + timedelta(minutes=1))
    assert report.requests_read == [] and guard.asked == [] and the_queue(google).backfill_resting_why == "gemini"
    assert on_demand.backfill_stop(Queue(), NOW, calls=spent) is None
    assert on_demand.backfill_stop(Queue(), NOW, calls=spent + waiting)[0] == "gemini"


def test_a_re_reads_threads_left_waiting_wait_behind_the_reading_of_a_kind_not_read_yet(tmp_path):
    # The review's gap (c): threads a re-read left waiting for Gemini (the day's allowance ran out) were extracted at
    # the next run before a kind not read yet was read from the archive, a wait its visitor wasn't told.
    google, guard = FakeGoogle(), FakeGuard(yes=True)
    queue_thin(google, had=10, more=True)
    guarded(tmp_path, google, guard, fake_gemini=FakeGemini(daily_limit_after=0))
    [teapot] = the_queue(google).waiting()
    assert teapot.read_at is not None and the_queue(google).gemini_waiting == 3
    queued(google, "electric kettle that lasts")
    events: list[str] = []

    class Archive(FakeArchive):
        def __call__(self, url, headers):
            events.append("archive")
            return super().__call__(url, headers)

    class Gemini(FakeGemini):
        def __call__(self, url, headers, body):
            events.append("gemini")
            return super().__call__(url, headers, body)

    tomorrow = on_demand.next_gemini_reset(NOW) + timedelta(minutes=1)
    report = guarded(tmp_path / "next", google, guard, Archive(), Gemini(), now=tomorrow)
    assert report.requests_read == ["electric kettle"] and report.extracted == 3
    assert "gemini" in events and events.index("archive") < events.index("gemini")


# --- 6. What a re-read's visitor is told ---

# A re-read's own words. Changed on purpose 5 Dec 2026 (Noemi's yes to 2a, 2 Dec 2026): READING_MORE and WAITING_MORE
# were its sentences, and MORE (imported as the re-read's, test_on_demand_thin.REREAD) was the first.
def more_told(when: str) -> str:
    return on_demand.READING_REREAD.format(about="teapots", when=when)


HELD = more_told("tomorrow")  # the existing sentence, reused for a re-read held for visitors' reads


def used_up(when: str) -> str:
    return on_demand.WAITING_REREAD.format(about="teapots", when=when)


def told_now(tmp_path, google, at=NOW) -> dict:
    return site(tmp_path, google, now=lambda: at).after_answer(answered(TEAPOT, own=10, picks=1)).state


def a_re_read(**marks) -> Entry:
    entry = entry_for(parse_query(TEAPOT), had=10, thin=True, more=True)
    for name, value in marks.items():
        setattr(entry, name, value)
    return entry


def test_a_re_read_already_under_way_is_told_the_wait_of_a_read_begun(tmp_path):
    # The review's finding 10: begun at 100 calls with two kinds not read yet asked about after it, it was told "2
    # products are ahead of it ... Check back tomorrow", and done 26 minutes later; past 120 calls with nobody else,
    # "our free reading allowance is used up for now: check back tomorrow", a minute and a half before it was done.
    google = FakeGoogle()
    a_queue_with(google, a_re_read(started_at=NOW.isoformat()), gadget(1), gadget(2), calls=100, leased=True)
    assert told_now(tmp_path, google)["message"] == MORE
    google = FakeGoogle()
    a_queue_with(google, a_re_read(read_at=NOW.isoformat()), calls=124)  # its threads wait for Gemini
    assert told_now(tmp_path / "read", google)["message"] == MORE


@pytest.mark.parametrize("calls, message", [(120, MORE), (121, HELD), (300, HELD), (420, HELD),
                                            (421, used_up("tomorrow"))])
def test_a_re_read_held_for_visitors_reads_is_never_told_the_allowance_is_used_up(tmp_path, calls, message):
    # The review's finding 11: "our free reading allowance is used up for now" from 121 calls, with 329 left.
    google = FakeGoogle()
    a_queue_with(google, calls=calls)
    assert told_now(tmp_path, google)["message"] == message


MIDNIGHT = NOW.replace(hour=0) + timedelta(days=1)  # 00:00 UTC on 10 October: Gemini's day turns at 08:00


@pytest.mark.parametrize("at, unread, ahead, message", [
    (NOW, 10, 0, HELD),  # the 10 are read today; it is held past 120 calls, read from 08:00 tomorrow ("on 12 October")
    (NOW, 19, 0, HELD),  # 15 today, 4 tomorrow, then it ("on 13 October")
    (NOW, 0, 6, HELD),  # 5 re-reads a day: the 7th is read tomorrow
    (NOW, 0, 4, more_told("in about 2 hours")),  # the 5th today, at 120 calls
    (NOW, 2, 0, more_told("in about an hour")),
    (MIDNIGHT, 10, 0, more_told("later today")),  # read from 08:00 the same day ("tomorrow")
])
def test_a_re_reads_told_day_is_worked_out_at_the_rate_that_will_really_happen(tmp_path, at, unread, ahead, message):
    # The review's findings 12 and 22: kinds not read yet ahead of it were counted at 5 a day, and its sentence said the
    # allowance "covers about 15 a day", neither the rate it is read at.
    google = FakeGoogle()
    a_queue_with(google, *[gadget(n) for n in range(unread)], *[gadget(50 + n, more=True) for n in range(ahead)])
    assert told_now(tmp_path, google, at)["message"] == message


def test_a_re_read_waiting_out_a_rest_is_told_when_the_rest_lets_it_start(tmp_path):
    # The review's finding 15 (1): in a rest it was told the in-line sentence with a day counted at 5 a day.
    def busy(queue: Queue):
        queue.gemini_busy_until = (NOW + timedelta(minutes=60)).isoformat()

    def guard(queue: Queue):
        queue.rest(NOW + timedelta(hours=6), "guard")

    def pace(queue: Queue):
        queue.rest_backfill(NOW + timedelta(days=3), "pace")

    def share(queue: Queue):
        queue.usage_now(NOW).update(seconds=77_000, backfill_seconds=77_000)

    for edit, message in ((busy, more_told("later today")), (guard, used_up("later today")),
                          (pace, used_up("on 12 October")), (share, used_up("on 1 November"))):
        google = FakeGoogle()
        QueueStore(bucket(google)).change(edit)
        assert told_now(tmp_path / edit.__name__, google)["message"] == message, edit.__name__


def test_taking_longer_than_usual_never_follows_a_check_back_tomorrow_that_was_right(tmp_path):
    # The review's finding 14: held overnight with "check back tomorrow", it was "taking longer than usual" from the
    # morning's first minutes, the 150 minutes counted from the day before.
    google, at, ticks = FakeGoogle(), [NOW], Ticks()
    a_queue_with(google, calls=121)
    reader = site(tmp_path, google, now=lambda: at[0], clock=ticks)
    assert reader.after_answer(answered(TEAPOT, own=10, picks=1)).state["message"] == HELD
    morning = on_demand.next_gemini_reset(NOW) + timedelta(minutes=5)
    later(at, ticks, morning)
    ticks.now += (morning - NOW).total_seconds()
    assert reader.after_answer(answered(TEAPOT, own=10, picks=1)).state["message"] == MORE
    late = morning + timedelta(minutes=config.ON_DEMAND_LATE_MINUTES)
    later(at, ticks, late)
    ticks.now += (late - morning).total_seconds()
    assert reader.after_answer(answered(TEAPOT, own=10, picks=1)).state["state"] == "late"


def test_at_backfills_bundle_line_a_waiting_re_read_not_begun_makes_way_at_the_site_too(tmp_path):
    google = FakeGoogle()
    a_queue_with(google, a_re_read())
    QueueStore(bucket(google)).change(lambda queue: setattr(queue, "bundle_threads",
                                                            config.ON_DEMAND_BACKFILL_BUNDLE_THREADS))
    assert site(tmp_path, google).after_answer(answered(TEAPOT, own=10, picks=1)) == Outcome(remember=False)
    assert the_queue(google).waiting() == []


# --- 7. An answer short only because Reddit couldn't be read during the live check ---

def reddit_unreadable(result, comments: int = 2):
    """The live check couldn't read the comments' pages on Reddit (an outage, a 5xx, a timeout): it dropped them as
    "unknown" (engine.pipeline's live_dropped, by status) and ranked again without them."""
    result.live_dropped = {"unknown": comments}
    return result


def test_an_answer_short_only_because_reddit_couldnt_be_read_starts_no_paid_read(tmp_path):
    # The review's finding 27: a kind at 10 threads whose answer shows 3 picks shows 1 while Reddit can't be read, and
    # its visitor was told "We've read only a little" and a paid read started, though the threads were there.
    google = FakeGoogle()
    reader = site(tmp_path, google)
    # Not remembered (FX2, 1 Dec 2026, review 1201b): the next ask decides again.
    assert reader.after_answer(reddit_unreadable(answered(TEAPOT, own=10, picks=1))) == Outcome(remember=False)
    assert runs_started(google) == 0 and google.asked("POST") == []
    assert (NAME, QUEUE) not in google.objects
    # Once Reddit reads again, a kind that is really thin is still read.
    told = reader.after_answer(answered(TEAPOT, own=10, picks=1)).state
    # Changed on purpose 5 Dec 2026 (2a): a re-read's own words (it began "We've read only a little").
    assert told["message"].startswith("We’ve read some Reddit threads about teapots")
    assert runs_started(google) == 1


def test_an_answer_whose_live_check_dropped_only_gone_or_changed_comments_is_still_read(tmp_path):
    # Comments deleted or edited on Reddit really are gone from the kind: the answer is thin, so its kind is read.
    google = FakeGoogle()
    result = answered(TEAPOT, own=10, picks=1)
    result.live_dropped = {"gone": 1, "changed": 1}
    assert site(tmp_path, google).after_answer(result).state["state"] == "reading"
    assert runs_started(google) == 1


def test_under_6_threads_a_kind_is_read_whatever_the_live_check_could_read(tmp_path):
    # The under-6 path stays as it was: so few threads are read whatever Reddit's pages said.
    google = FakeGoogle()
    assert site(tmp_path, google).after_answer(reddit_unreadable(answered(TEAPOT, own=3, picks=0))).state is not None
    assert runs_started(google) == 1


# --- 8. eval/everyday.py labels thin answers the way the site shows them ---

EVERYDAY = Path(__file__).resolve().parents[2] / "eval" / "everyday.py"


@pytest.fixture(scope="module")
def everyday():
    spec = importlib.util.spec_from_file_location("everyday_eval_fix3", EVERYDAY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def everyday_row(everyday, monkeypatch, tmp_path, result) -> dict:
    """eval/everyday.py's row for one answer, the pipeline and the page's JSON stood in (nothing is read)."""
    result.threads_used = []
    names = [{"name": f"Teapot {n}"} for n in range(3 - int(result.answer.needs_more_threads) * 3)]
    monkeypatch.setattr("engine.pipeline.answer_request", lambda *args, **kwargs: result)
    monkeypatch.setattr("engine.web.answer_json", lambda got, *args: {
        "query": {"status": got.query.status, "product_type": got.query.product_type,
                  "department": got.query.department},
        "answer": {"picks": names[:getattr(got, "picks", len(names))]}})
    return everyday.answer_one(TEAPOT, tmp_path, None, NOW)


def an_answer(own: int, picks: int):
    result = answered(TEAPOT, own=own, picks=picks)
    result.picks = picks
    return result


@pytest.mark.parametrize("own, picks, seen", [
    (7, 0, "not_read_yet"),    # the review's finding 18: shoes at 7 threads, no picks, "only a little" on the site
    (16, 0, "not_read_yet"),   # camera at 16
    (23, 0, "not_read_yet"),
    (24, 0, "no_picks"),       # past ON_DEMAND_THIN_MOST_THREADS: no reading, no picks though threads exist
    (3, 0, "not_read_yet"),    # under 6, as before
])
def test_everyday_labels_an_answer_with_no_picks_as_the_site_shows_it(everyday, monkeypatch, tmp_path, own, picks,
                                                                      seen):
    row = everyday_row(everyday, monkeypatch, tmp_path, an_answer(own, picks))
    assert everyday.visible(row) == seen


@pytest.mark.parametrize("own", [0, 3, 5, 6, 7, 8, 16, 23, 24, 30])
@pytest.mark.parametrize("picks", [0, 1, 2, 3])
def test_everydays_would_be_queued_is_the_sites_rule(everyday, monkeypatch, tmp_path, own, picks):
    # The review's finding 18: everyday.py queued only under 6 threads (or an old kind), the site also an answer with
    # fewer than 3 picks while its kind holds fewer than 24. Now both use on_demand.wants_reading.
    row = everyday_row(everyday, monkeypatch, tmp_path, an_answer(own, picks))
    told = site(tmp_path, FakeGoogle()).after_answer(an_answer(own, picks)).state
    assert row["on_demand_would_queue"] is (told is not None)


# --- 9. A Gemini that can't be reached closes as failed after its 2 hours, not busy forever ---
#
# The review's finding 8 and the coordinator's call: engine.gemini_extract counts every URLError as busy, so with
# Gemini's name not resolving or its connection refused for good, the job behaved as if Gemini were briefly busy, for
# ever: 4-hour rests, each request held until the next one ended. A URLError that isn't a timeout is still waited out
# as a busy spell at first (a short network fault loses no thread), but its requests close as failed 2 hours into the
# spell, and Gemini then doesn't rest as if busy.

DNS = "<urlopen error [Errno 8] nodename nor servname provided, or not known>"
REFUSED = "<urlopen error [Errno 111] Connection refused>"


class Unreachable(FakeGemini):
    """Gemini that can't be reached until `until` on the day's clock (`moment`), or always: what engine.gemini_extract
    raises for a URLError that isn't a timeout."""

    def __init__(self, moment: dict, until=None, why: str = DNS):
        super().__init__()
        self.moment, self.until, self.why = moment, until, why

    def __call__(self, url, headers, body):
        if self.until is None or self.moment["now"] < self.until:
            raise GeminiError(f"couldn't reach Gemini: {self.why}", busy=True)
        return super().__call__(url, headers, body)


def test_a_url_error_that_isnt_a_timeout_is_told_apart_from_a_timeout_and_a_busy_answer(monkeypatch):
    import socket
    import urllib.error

    cases = [(urllib.error.URLError(socket.gaierror(8, "nodename nor servname provided, or not known")), True),
             (urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")), True),
             (urllib.error.URLError(TimeoutError("timed out")), False),
             (TimeoutError("The read operation timed out"), False)]
    for error, unreachable in cases:
        def urlopen(request, timeout=None, context=None, error=error):
            raise error

        monkeypatch.setattr(gemini_extract.urllib.request, "urlopen", urlopen)
        with pytest.raises(GeminiError) as caught:
            GeminiClient(key="made-up", timeout=60, min_interval=0, busy_pauses=()).generate("system", "user")
        assert caught.value.busy and on_demand.gemini_unreachable(str(caught.value)) is unreachable
    assert not on_demand.gemini_unreachable("Gemini answered 503: made-up high demand")


@pytest.mark.parametrize("why", [DNS, REFUSED])
def test_a_gemini_that_cant_be_reached_closes_its_requests_as_failed_after_2_hours_and_rests_no_more(
        tmp_path, monkeypatch, why):
    every = more_teapots(monkeypatch)
    google, moment = FakeGoogle(), {"now": NOW}
    queued(google, TEAPOT)
    fake = Unreachable(moment, why=why)
    # Waited out as a busy spell, 15, 30 and 60 minutes, the last rest ending 2 hours into it (it was 120 minutes).
    for minutes, rest in ((0, 15), (15, 30), (45, 60), (105, 15)):
        moment["now"] = NOW + timedelta(minutes=minutes)
        report = gemini_run(tmp_path, google, moment, fake, every, f"run{minutes}")
        assert report.gemini_busy and report.extracted == 0
        assert the_queue(google).gemini_busy_until == (moment["now"] + timedelta(minutes=rest)).isoformat()
    items = the_bundle(google).threads.values()
    assert len(items) >= 6 and all(item.extraction is None and item.tries == 0 for item in items)
    moment["now"] = NOW + timedelta(hours=2)
    last = gemini_run(tmp_path, google, moment, fake, every, "run120")
    [entry], queue = the_queue(google).entries, the_queue(google)
    assert the_bundle(google).threads == {} and last.requests_done == ["teapot"]
    assert entry.status == "done" and entry.found == 0 and entry.failed_reads == 1
    assert entry.note == (f"Gemini couldn't be reached for 2 hours or more: its {len(items)} thread(s) waiting were "
                          "let go")
    assert entry.read_again_after == (moment["now"] + timedelta(days=config.ON_DEMAND_RETRY_DAYS)).isoformat()
    assert queue.gemini_busy_until is None and not queue.gemini_busy(moment["now"])  # not busy: no rest
    assert any("couldn't be reached" in note and "doesn't rest" in note for note in last.notes)


def test_a_request_read_while_gemini_still_cant_be_reached_closes_as_failed_at_its_first_failed_call(tmp_path,
                                                                                                    monkeypatch):
    every = more_teapots(monkeypatch)
    google, moment = FakeGoogle(), {"now": NOW}
    QueueStore(bucket(google)).change(lambda queue: setattr(queue, "gemini_busy_since",
                                                            (NOW - timedelta(hours=3)).isoformat()) or None)
    queued(google, TEAPOT)
    report = gemini_run(tmp_path, google, moment, Unreachable(moment), every, "late")
    [entry], queue = the_queue(google).entries, the_queue(google)
    assert report.requests_read == ["teapot"] and report.requests_done == ["teapot"]
    assert entry.status == "done" and entry.failed_reads == 1 and the_bundle(google).threads == {}
    assert queue.gemini_busy_until is None


def test_a_gemini_that_timed_out_or_was_busy_still_rests_past_2_hours(tmp_path):
    for why in ("couldn't reach Gemini: The read operation timed out", "Gemini answered 503: made-up high demand"):
        google = FakeGoogle()
        QueueStore(bucket(google)).change(lambda queue: setattr(queue, "gemini_busy_since",
                                                                (NOW - timedelta(hours=3)).isoformat()) or None)
        on_demand._gemini_busy("1tea001", QueueStore(bucket(google)), BundleStore(bucket(google)), lambda: NOW,
                               on_demand.RunReport(), why)
        queue = the_queue(google)
        assert queue.gemini_busy_until == (NOW + on_demand.gemini_busy_rest(queue.gemini_busy_runs)).isoformat()


def test_a_short_fault_reaching_gemini_loses_no_thread(tmp_path, monkeypatch):
    every = more_teapots(monkeypatch)
    google, moment = FakeGoogle(), {"now": NOW}
    queued(google, TEAPOT)
    fake = Unreachable(moment, until=NOW + timedelta(minutes=10))
    gemini_run(tmp_path, google, moment, fake, every, "first")
    read = len(the_bundle(google).threads)
    moment["now"] = NOW + timedelta(minutes=15)
    later = gemini_run(tmp_path, google, moment, fake, every, "after")
    [entry], queue = the_queue(google).entries, the_queue(google)
    assert later.extracted == read >= 6 and entry.status == "done" and entry.found == read
    assert (queue.gemini_busy_runs, queue.gemini_busy_since) == (0, None)  # a run Gemini answers in ends the spell


# --- 10. A run's extraction asks the free-tier guard as reading does ---
#
# The coordinator's call on open item 1: runs started only for threads waiting for Gemini never asked the guard. The
# reviewers' worst month of them (Gemini always answering 503 slowly, a visitor every 3 hours, no backfill) billed
# 22,680 seconds, 24.7% of the month's 92,000, over the 10% the coordinator set, so they ask it now: before a run's
# first extraction of a share's threads, unless the run's reading asked it already. Backfill's threads (a visitor's
# re-read's too: paid from backfill's share) as a backfill read does; a visitor's past the month's first 15,000 seconds
# as a visitor's read does.

TOMORROW = on_demand.next_gemini_reset(NOW) + timedelta(minutes=1)


def left_for_tomorrow(tmp_path, google, entry: Entry | None = None) -> None:
    """A request read today, its threads left waiting for Gemini (the day's allowance ran out at its first call)."""
    if entry is None:
        queued(google, TEAPOT)
    else:
        QueueStore(bucket(google)).change(lambda queue: queue.add(entry) and None)
    guarded(tmp_path / "today", google, FakeGuard(yes=True), fake_gemini=FakeGemini(daily_limit_after=0))
    assert the_queue(google).gemini_waiting == 3 and the_queue(google).waiting()[0].read_at is not None


def with_seconds(google, visitors: float, backfill: float = 0.0) -> None:
    def edit(queue: Queue):
        queue.usage_now(TOMORROW).update(seconds=visitors + backfill, backfill_seconds=backfill)

    QueueStore(bucket(google)).change(edit)


def test_a_run_only_for_a_visitors_threads_past_15000_seconds_asks_the_guard_and_a_no_rests_reading(tmp_path):
    google = FakeGoogle()
    left_for_tomorrow(tmp_path, google)
    with_seconds(google, visitors=config.ON_DEMAND_GUARD_FREE_SECONDS)
    guard = FakeGuard(yes=False)
    report = guarded(tmp_path / "next", google, guard, now=TOMORROW)
    queue = the_queue(google)
    assert len(guard.asked) == 1 and report.extracted == 0
    assert queue.resting_why == "guard"
    assert queue.resting_until == (TOMORROW + timedelta(hours=config.ON_DEMAND_GUARD_REST_HOURS)).isoformat()
    assert all(item.extraction is None for item in the_bundle(google).threads.values())
    yes = FakeGuard(yes=True)
    QueueStore(bucket(google)).change(lambda q: setattr(q, "resting_until", None) or setattr(q, "resting_why", None))
    assert guarded(tmp_path / "after", google, yes, now=TOMORROW).extracted == 3 and len(yes.asked) == 1


def test_under_visitors_first_15000_seconds_their_threads_extraction_asks_nothing(tmp_path):
    google = FakeGoogle()
    left_for_tomorrow(tmp_path, google)
    with_seconds(google, visitors=config.ON_DEMAND_GUARD_FREE_SECONDS - 2_000)
    guard = FakeGuard(yes=False)
    assert guarded(tmp_path / "next", google, guard, now=TOMORROW).extracted == 3 and guard.asked == []


@pytest.mark.parametrize("share", ["backfill", "re-read"])
def test_a_run_only_for_backfills_threads_asks_the_guard_as_a_backfill_read_does_and_a_no_rests_backfill(tmp_path,
                                                                                                        share):
    google = FakeGoogle()
    if share == "backfill":
        left_for_tomorrow(tmp_path, google, Entry.waiting_for(parse_query(TEAPOT), had=0, backfill=True))
    else:
        queue_thin(google, had=10, more=True)
        guarded(tmp_path / "today", google, FakeGuard(yes=True), fake_gemini=FakeGemini(daily_limit_after=0))
        assert the_queue(google).gemini_waiting == 3
    with_seconds(google, visitors=1_000, backfill=5_000)
    guard = FakeGuard(yes=False)
    report = guarded(tmp_path / "next", google, guard, now=TOMORROW)
    queue = the_queue(google)
    kept = on_demand.visitors_reservation(queue, TOMORROW) - 1_000
    assert len(guard.asked) == 1 and report.extracted == 0
    assert guard.asked[0]["extra_seconds"] == pytest.approx(config.ON_DEMAND_PRODUCT_MINUTES * 60 + kept, abs=200)
    assert queue.backfill_resting_why == "guard" and not queue.resting(TOMORROW)
    assert queue.backfill_resting_until == (
        TOMORROW + timedelta(hours=config.ON_DEMAND_GUARD_BACKFILL_REST_HOURS)).isoformat()
    # Held while backfill rests: they don't count as waiting for a run, so the site starts none only for them.
    assert queue.gemini_waiting == 0 and len(the_bundle(google).threads) == 3
    at, ticks = [TOMORROW + timedelta(minutes=10)], Ticks()
    reader = site(tmp_path, google, now=lambda: at[0], clock=ticks)
    reader.on_ping()
    assert runs_started(google) == 0
    # Once backfill's rest is over, its request waiting for them starts a run again.
    later(at, ticks, TOMORROW + timedelta(hours=config.ON_DEMAND_GUARD_BACKFILL_REST_HOURS, minutes=1))
    reader.on_ping()
    assert runs_started(google) == 1


def test_a_run_whose_reading_asked_the_guard_extracts_its_threads_without_asking_again(tmp_path):
    google, guard = FakeGoogle(), FakeGuard(yes=True)
    queue_thin(google, had=10, more=True)  # a visitor's re-read: its read asks the guard, as backfill's does
    report = guarded(tmp_path, google, guard)
    assert report.extracted == 3 and len(guard.asked) == 1


# --- 11. The guard's projection never has the reader spend more than its month's time ---
#
# The reviewers' harsh month (60 thin kinds asked every 3 days, two bursts of 20 new kinds, a 2-day Gemini outage,
# Arctic Shift busy half the time) was projected at 95% to 100.4% at its highest in every variant, with re-reads or
# without, and really ended near 76.5%: visitors' first 15,000 seconds, which never ask the guard, went in about a day,
# and the guard projected the days left at that week's pace, far past the 92,000 seconds the reading job may run in a
# month, so it said no to visitors' reads for up to 19.5 days in all. The reader's days left are now projected at most
# at what is left of its month's time, plus any seconds Cloud Monitoring billed that the queue never counted (a run that
# stopped before writing its seconds, say) at their own pace so far. The site's and the pre-check's are as before.

READER = ("cloud_run_job", config.CLOUD_RUN_READER)
DECEMBER_4 = datetime(2026, 12, 4, 8, 0, tzinfo=UTC)  # 3 days into December's billing month, 28 left


def reader_dollars(seconds: float) -> tuple[float, float]:
    """`seconds` of the reading job at its size, in dollars of each part (CPU, memory)."""
    job = config.CLOUD_RUN_PRICES["job"]
    _, vcpus, gib = config.CLOUD_RUN_SIZES[config.CLOUD_RUN_READER]
    return seconds * vcpus * job["cpu"], seconds * gib * job["memory"]


@pytest.mark.parametrize("week, billed, month", [
    (30_000, 30_000, 92_000),  # a burst: 28 days at its pace would be 120,000 more, and only 62,000 are left
    (7_000, 30_000, 30_000 + 28_000),  # a steady week: 28,000 more, inside what is left, as before
    (30_000, 33_000, 33_000 + 62_000 + 28_000),  # 3,000 billed in 3 days that the queue never counted: 1,000 a day
])
def test_the_readers_projected_month_never_passes_what_is_left_of_its_months_time(week, billed, month):
    so_far, lately = {READER: Use(billed, billed, billed)}, {READER: Use(week, week, week)}
    projected = free_tier.project(so_far, lately, DECEMBER_4, 0.0, reader_seconds=30_000)
    assert projected == pytest.approx(reader_dollars(month))


def test_with_its_months_time_used_the_reader_is_projected_at_what_it_spent():
    so_far, lately = {READER: Use(92_500, 92_500, 92_500)}, {READER: Use(40_000, 40_000, 40_000)}
    projected = free_tier.project(so_far, lately, datetime(2026, 12, 20, 8, 0, tzinfo=UTC), 0.0, reader_seconds=92_500)
    assert projected == pytest.approx(reader_dollars(92_500))


def test_only_the_reader_is_held_to_its_month_the_site_and_the_pre_check_keep_their_weeks_pace():
    site, plan = ("cloud_run_revision", config.CLOUD_RUN_SITE), ("cloud_run_job", config.CLOUD_RUN_PRECHECK)
    so_far = {site: Use(20_000, 21_000, 60_000), plan: Use(9_000, 9_000, 18_000)}
    lately = {site: Use(40_000, 42_000, 120_000), plan: Use(14_000, 14_000, 28_000)}  # a busy week for both
    alone = free_tier.project(so_far, lately, DECEMBER_4, 0.0)
    with_reader = free_tier.project({**so_far, READER: Use(30_000, 30_000, 30_000)},
                                    {**lately, READER: Use(30_000, 30_000, 30_000)}, DECEMBER_4, 0.0,
                                    reader_seconds=30_000)
    assert with_reader == pytest.approx(tuple(a + r for a, r in zip(alone, reader_dollars(92_000))))


def burst(day: int, hours: int) -> range:
    return range(day * 24, day * 24 + hours)


def test_a_month_whose_visitors_spend_their_first_15000_seconds_on_its_first_day_stays_under_90_percent():
    # The harsh month's visitors in the suite's simulated month (engine/tests/test_on_demand_8020.py): one asks every
    # hour of the month's first day and of two bursts of 20 hours (days 9 and 26), and one every 8 hours in between.
    # Before, the guard projected 101.4% at its highest and said no 74 times, while the month ended at 76.2%.
    due = sorted({*burst(0, 24), *burst(9, 20), *burst(26, 20), *range(0, 31 * 24, 8)})
    kinds, highest, actual, visitors = simulate_month(visitors_due=tuple(due))
    assert highest["cpu"] < config.FREE_TIER_SHARE and highest["memory"] < config.FREE_TIER_SHARE
    assert actual["cpu"] < config.FREE_TIER_SHARE and actual["memory"] < config.FREE_TIER_SHARE
    assert visitors["asked"] > 0 and visitors["refused"] == 0  # no only for a month that would pass 90%
    ran = READ_SECONDS + config.ON_DEMAND_START_SECONDS
    assert visitors["read"] + kinds == config.ON_DEMAND_MONTH_SECONDS // ran  # the month's time, all of it read
