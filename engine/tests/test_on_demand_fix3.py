"""The thin-answers round's review, fixed (third fix round, 1 Dec 2026), tests first: each from a reviewer's repro.

1. Holds. A request closed as "enough threads about it already" (another request of its kind had just been read), and
   every record written before this deploy (no "added"), hold a thin answer's kind 7 days after a reading that added
   threads, never 30.
2. A reading's own threads. A visitor's request queued again is closed by what this reading read: failed when its new
   threads were all let go (read again after a day), "no new threads" at once when it found none.

Every text is made up; every service is a stand-in (engine/tests/on_demand_fakes.py, fake_google.py): no test reaches
the network.
"""

import json
import re
from datetime import timedelta

from engine import config, on_demand
from engine.gemini_extract import GeminiError
from engine.on_demand import Entry, Queue, QueueStore, entry_for
from engine.query import parse_query
from engine.tests.fake_google import FakeGoogle
from engine.tests.on_demand_fakes import NOW, FakeArchive, FakeGemini, Ticks
from engine.tests.test_on_demand_8020 import many_teapots
from engine.tests.test_on_demand_backfill import with_candidates
from engine.tests.test_on_demand_job import bucket, run, the_queue
from engine.tests.test_on_demand_thin import MORE, answered, later, queue_thin, site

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
