"""Thin answers keep being read (Noemi, 1 Dec 2026: "yes on the 8 plus threads (even more if possible)"), tests first.

1. A kind whose answer shows fewer than 3 picks is queued for a live read while it holds fewer than 8 threads (the
   library's and those read on demand), whatever ON_DEMAND_MIN_THREADS says, and the job reads it until it holds 8.
2. "Even more if possible": one still under 3 picks at 8 threads or more is read again, up to 8 more threads a read,
   while it holds fewer than 24 (PROPOSED), 7 days (PROPOSED) after a reading that found threads, never while another
   request of its kind waits or is inside its wait, and never ahead of a visitor's kind not read yet: in the job's
   order, Gemini's, the told waits and a full queue, and only while the day's calls leave room for 10 visitors' reads.
3. Backfill's first source, the kinds visitors asked about, follows the same rule: after those under 8 threads, the
   ones the daily pre-check still finds thin are read again while under 24, 7 days after a reading that added threads,
   each counted by the most of its records and the pre-check's count; the priority and plan lists keep their 30 days.

Every text is made up; every service is a stand-in (engine/tests/on_demand_fakes.py, fake_google.py): no test reaches
the network.
"""

import json
import types
from datetime import timedelta

import pytest

from engine import config, on_demand
from engine.live_check import Bucket
from engine.on_demand import Bundle, Entry, Item, JobStarter, Outcome, Queue, QueueStore, SiteReader, entry_for
from engine.pipeline import answer_request
from engine.query import parse_query
from engine.tests.fake_google import FakeGoogle
from engine.tests.on_demand_fakes import NOW, FakeArchive, FakeGemini, Ticks, archive, gemini
from engine.tests.test_on_demand_8020 import many_teapots, runs_started
from engine.tests.test_on_demand_backfill import FakeGuard, made_up, with_candidates
from engine.tests.test_on_demand_backfill import run as guarded
from engine.tests.test_on_demand_job import NAME, bucket, queued, run, the_library, the_queue
from engine.tests.test_on_demand_trigger import mixed_library
from engine.tests.test_pipeline import REQUEST

JOB = "projects/credible-picks/locations/europe-west1/jobs/credible-recs-reader"
TEAPOT = "teapot for loose leaf tea"
MORE = ("We've read only a little on Reddit about teapots so far, so we've started reading more: check back in about "
        "25 minutes.")
# A re-read's own words (8 to 23 threads). Changed on purpose 5 Dec 2026 (Noemi's yes to 2a, 2 Dec 2026): it was MORE.
REREAD = ("We’ve read some Reddit threads about teapots, but not enough to pick 3 yet, so we’ve started reading more: "
          "check back in about 25 minutes.")
FIRST, EACH = config.ON_DEMAND_FIRST_MINUTES, config.ON_DEMAND_EACH_MINUTES


def site(tmp_path, google: FakeGoogle, min_threads: int = config.ON_DEMAND_MIN_THREADS, now=lambda: NOW,
         clock: Ticks | None = None) -> SiteReader:
    store = Bucket(NAME, request=google, clock=lambda: 0.0, prefix=on_demand.PREFIX)
    return SiteReader(store, tmp_path / "site", job=JobStarter(JOB, store, request=google), clock=clock or Ticks(),
                      now=now, min_threads=min_threads)


def later(at: list, ticks: Ticks, when) -> None:
    """The site's clocks moved on to `when`, past the time it keeps the queue it last read."""
    at[0] = when
    ticks.now += config.ON_DEMAND_QUEUE_FRESH_SECONDS + 1


def answered(request: str, own: int, picks: int, newest=None):
    """What the pipeline hands the site: module 1's reading, the threads about the kind, and an answer of `picks`."""
    answer = types.SimpleNamespace(needs_more_threads=picks < config.PICKS_SHOWN)
    return types.SimpleNamespace(query=parse_query(request), threads_available=own, own_threads_available=own,
                                 newest_own_thread=newest, answer=answer)


def queue_thin(google, request: str = TEAPOT, had: int = 6, thin: bool = True, more: bool = False) -> Entry:
    entry = entry_for(parse_query(request), had=had, thin=thin, more=more)
    QueueStore(bucket(google)).change(lambda queue: queue.add(entry) and None)
    return entry


def gadget(n: int, more: bool = False) -> Entry:
    """A visitor's request waiting in line: a kind not read yet, or a re-read."""
    return Entry(key=f"kitchen/gadget {n}/", category="kitchen", product_type=f"gadget {n}",
                 subreddits=["BuyItForLife"], thin=more, more=more)


def a_queue_with(google, *entries: Entry, calls: int = 0, leased: bool = False) -> None:
    def prepare(queue: Queue):
        queue.entries.extend(entries)
        queue.usage_now(NOW).update(gemini_calls=calls)
        if leased:
            queue.take_lease(NOW)

    QueueStore(bucket(google)).change(prepare)


# --- 1. A thin answer is read until its kind holds 8 threads ---

def test_the_thin_bar_is_her_8():
    assert config.ON_DEMAND_THIN_MIN_THREADS == 8 > config.ON_DEMAND_MIN_THREADS == 6


@pytest.mark.parametrize("own", [6, 7])
def test_a_thin_answer_with_6_or_7_threads_is_queued_and_told_we_have_read_only_a_little(tmp_path, own):
    # Until 1 Dec 2026 a kind with 6 threads or more was never queued, whatever its answer showed (after WS-4's reading:
    # tablet, gaming headset, fan, gym bags, weight bench).
    google = FakeGoogle()
    outcome = site(tmp_path, google).after_answer(answered(TEAPOT, own=own, picks=1))
    assert outcome.remember is False and outcome.state["state"] == "reading"
    assert outcome.state["message"] == MORE and outcome.state["read_before"] is True
    [entry] = the_queue(google).waiting()
    assert (entry.product_type, entry.had, entry.thin, entry.refresh) == ("teapot", own, True, False)


def test_an_answer_with_3_picks_and_6_threads_still_costs_no_call(tmp_path):
    google = FakeGoogle()
    assert site(tmp_path, google).after_answer(answered(TEAPOT, own=6, picks=3)) == Outcome()
    assert not google.calls


def test_a_thin_answer_under_6_threads_is_queued_as_before_and_marked_thin(tmp_path):
    google = FakeGoogle()
    site(tmp_path, google).after_answer(answered(TEAPOT, own=2, picks=0))
    [entry] = the_queue(google).waiting()
    assert (entry.had, entry.thin) == (2, True)
    other = FakeGoogle()
    site(tmp_path / "b", other).after_answer(answered(TEAPOT, own=2, picks=3))
    assert the_queue(other).waiting()[0].thin is False


def test_the_pipelines_own_thin_answer_is_queued_by_its_picks(tmp_path):
    # Seven threads about kettles, all about one kettle: one pick.
    result = answer_request(REQUEST, library_dir=mixed_library(tmp_path, kettles=7, toasters=0))
    assert result.own_threads_available == 7 and result.answer.needs_more_threads
    google = FakeGoogle()
    outcome = site(tmp_path, google).after_answer(result)
    assert outcome.state is not None and outcome.state["state"] == "reading"
    [entry] = the_queue(google).waiting()
    assert entry.product_type == result.query.product_type and (entry.had, entry.thin) == (7, True)


def test_whatever_the_bar_says_a_thin_answer_is_queued_under_8(tmp_path):
    google = FakeGoogle()
    outcome = site(tmp_path, google, min_threads=4).after_answer(answered(TEAPOT, own=5, picks=2))
    assert outcome.state["state"] == "reading" and the_queue(google).waiting()[0].thin
    other = FakeGoogle()
    assert site(tmp_path / "b", other, min_threads=4).after_answer(answered(TEAPOT, own=5, picks=3)) == Outcome()
    assert not other.calls


def test_a_fast_moving_kind_with_old_threads_is_still_read_for_newer_ones_when_its_answer_is_thin(tmp_path):
    google = FakeGoogle()
    old = NOW - timedelta(days=365 * (config.ON_DEMAND_OLD_YEARS + 1))
    outcome = site(tmp_path, google).after_answer(answered("laptop for university", own=7, picks=1, newest=old))
    assert outcome.state["message"].startswith("The Reddit threads we've read about laptops are a few years old")
    [entry] = the_queue(google).waiting()
    assert (entry.refresh, entry.thin, entry.had) == (True, True, 7)


@pytest.mark.parametrize("had, thin, read", [(7, True, 3), (8, True, 0), (6, False, 0), (5, False, 3)])
def test_the_job_reads_a_thin_request_until_its_kind_holds_8_and_an_ordinary_one_until_6(tmp_path, had, thin, read):
    google = FakeGoogle()
    queue_thin(google, had=had, thin=thin)
    report = run(tmp_path, google)
    [entry] = the_queue(google).entries
    assert report.threads_read == read and entry.status == "done" and entry.found == read
    assert (entry.note == "enough threads about it already") is (read == 0)


def test_with_the_bar_lowered_the_job_still_reads_a_thin_request_under_8(tmp_path, monkeypatch):
    monkeypatch.setattr(on_demand, "ON_DEMAND_MIN_THREADS", 4)
    google = FakeGoogle()
    queue_thin(google, had=5)
    assert run(tmp_path, google).threads_read == 3


@pytest.mark.parametrize("had, closed", [(5, True), (4, False)])
def test_threads_read_for_another_request_of_the_kind_count_toward_a_thin_requests_8(tmp_path, had, closed):
    google = FakeGoogle()
    queued(google, TEAPOT)  # an ordinary request for the kind: its 3 threads read and extracted
    run(tmp_path, google)
    queue_thin(google, "teapot that pours well", had=had)  # its own words: `had` baked and the other's 3
    run(tmp_path / "again", google)
    entry = the_queue(google).entries[-1]
    assert entry.status == "done"
    assert (entry.note == "enough threads about it already") is closed
    if not closed:
        assert entry.note == "no new threads in the archive"  # read: the archive's 3 are the other request's


def test_the_mark_is_saved_and_a_queue_written_before_reads_as_an_ordinary_request():
    entry = entry_for(parse_query(TEAPOT), had=6, thin=True)
    assert Entry.from_json(entry.as_json()).thin is True
    without = entry.as_json()
    del without["thin"]
    assert Entry.from_json(without).thin is False


def test_a_request_queued_again_or_taken_from_backfill_takes_the_new_answers_mark():
    queue = Queue()
    record = entry_for(parse_query(TEAPOT), had=2)
    record.finish(NOW - timedelta(days=31), found=1)
    queue.entries.append(record)
    queue.add(entry_for(parse_query(TEAPOT), had=6, thin=True))
    assert (record.status, record.had, record.thin) == ("waiting", 6, True)
    taken = Queue()
    taken.add(Entry.waiting_for(parse_query(TEAPOT), had=6, backfill=True))
    found = taken.add(entry_for(parse_query(TEAPOT), had=7, thin=True))
    assert (found.backfill, found.had, found.thin) == (False, 7, True)


# --- 2. "Even more if possible": read again up to 24 threads, after every kind not read yet ---

def test_a_kind_is_read_again_while_under_24_threads_and_7_days_after_a_reading_that_found_threads():
    # PROPOSED: her D5 asked for "at least 25 or so"; a reading adds up to 8, so a kind read again while under 24 ends
    # with 24 to 31. A visitor isn't held the 30 days a kind waits after a reading that found nothing.
    assert config.ON_DEMAND_THIN_MOST_THREADS == 24 == 3 * config.ON_DEMAND_READ_THREADS
    assert config.ON_DEMAND_THIN_AGAIN_DAYS == 7 < config.ON_DEMAND_READ_AGAIN_DAYS == 30


@pytest.mark.parametrize("own", [8, 23])
def test_a_thin_answer_with_8_to_23_threads_is_queued_to_be_read_again(tmp_path, own):
    google = FakeGoogle()
    outcome = site(tmp_path, google).after_answer(answered(TEAPOT, own=own, picks=2))
    assert outcome.state["message"] == REREAD and outcome.remember is False  # REREAD since 5 Dec 2026 (was MORE)
    [entry] = the_queue(google).waiting()
    assert (entry.had, entry.thin, entry.more) == (own, True, True)


def test_a_thin_answer_at_24_threads_costs_no_call_and_one_under_8_is_no_re_read(tmp_path):
    google = FakeGoogle()
    assert site(tmp_path, google).after_answer(answered(TEAPOT, own=24, picks=0)) == Outcome()
    assert not google.calls
    other = FakeGoogle()
    site(tmp_path / "b", other).after_answer(answered(TEAPOT, own=7, picks=0))
    assert the_queue(other).waiting()[0].more is False


@pytest.mark.parametrize("found, added, failed, thin_days, days", [
    (3, None, False, 7, 30), (5, 0, False, 30, 30), (0, None, False, 30, 30), (3, None, True, 1, 1)])
def test_a_reading_that_added_threads_lets_a_thin_answers_kind_be_read_again_after_7_days(found, added, failed,
                                                                                          thin_days, days):
    # `added`: the threads the reading itself added (a visitor's request queued again counts the bundle's threads of
    # its earlier readings in `found`): one that added none still waits 30 days. Any other request waits as before.
    for thin in (True, False):
        entry = entry_for(parse_query(TEAPOT), had=6, thin=thin)
        entry.finish(NOW, found=found, failed=failed, added=added)
        assert entry.read_again_after == (NOW + timedelta(days=days)).isoformat()
        assert not entry.thin_due(NOW + timedelta(days=thin_days, minutes=-1))
        assert entry.thin_due(NOW + timedelta(days=thin_days))


def test_a_visitor_asking_after_7_days_has_the_kind_read_again_up_to_8_more_threads(tmp_path, monkeypatch):
    every = many_teapots(monkeypatch, 10)  # 13 teapot threads in the archive
    google, at, ticks = FakeGoogle(), [NOW], Ticks()
    reader = site(tmp_path, google, now=lambda: at[0], clock=ticks)
    reader.after_answer(answered(TEAPOT, own=6, picks=1))  # 6 in the library: thin, read first
    run(tmp_path, google, FakeArchive(threads=every[:3]))
    [entry] = the_queue(google).entries
    assert (entry.status, entry.found, entry.added, entry.more) == ("done", 3, 3, False)
    later(at, ticks, NOW + timedelta(days=6))
    assert reader.after_answer(answered(TEAPOT, own=9, picks=2)).state is None  # inside its 7 days
    later(at, ticks, NOW + timedelta(days=7, hours=1))
    assert reader.after_answer(answered(TEAPOT, own=9, picks=2)).state["message"] == REREAD  # was MORE until 5 Dec
    [entry] = the_queue(google).waiting()
    assert (entry.thin, entry.more) == (True, True)
    # A re-read asks the free-tier guard as a backfill read does (third fix round, 1 Dec 2026): here it says yes.
    report = guarded(tmp_path / "again", google, FakeGuard(yes=True), FakeArchive(threads=every), now=at[0])
    # Up to 8 more: the first reading's 3, still in the bundle, are neither read again nor counted in this reading.
    assert report.threads_read == 8
    [entry] = the_queue(google).entries
    assert (entry.status, entry.added) == ("done", 8) and entry.thin_due(at[0] + timedelta(days=7))


def test_a_re_read_that_finds_nothing_new_waits_30_days(tmp_path):
    google = FakeGoogle()
    queue_thin(google, had=6)
    run(tmp_path, google)  # the archive's 3 threads
    at = NOW + timedelta(days=8)
    queue_thin(google, had=9, more=True)
    report = guarded(tmp_path / "again", google, FakeGuard(yes=True), now=at)  # the same 3: nothing new
    [entry] = the_queue(google).entries
    assert report.threads_read == 0 and (entry.status, entry.found, entry.added) == ("done", 3, 0)
    assert not entry.thin_due(at + timedelta(days=29)) and entry.thin_due(at + timedelta(days=30))


@pytest.mark.parametrize("had, read", [(23, 3), (24, 0)])
def test_the_job_closes_a_re_read_once_its_kind_holds_24(tmp_path, had, read):
    google = FakeGoogle()
    queue_thin(google, had=had, more=True)
    assert guarded(tmp_path, google, FakeGuard(yes=True)).threads_read == read  # the guard: a re-read asks it
    assert (the_queue(google).entries[0].note == "enough threads about it already") is (read == 0)


def test_a_re_read_is_read_after_every_visitors_kind_not_read_yet(tmp_path):
    google = FakeGoogle()
    queue_thin(google, had=10, more=True)  # queued first
    queued(google, "electric kettle that lasts")
    report = guarded(tmp_path, google, FakeGuard(yes=True))  # a re-read asks the guard (third fix round)
    assert report.requests_read == ["electric kettle", "teapot"]
    kettle, teapot = sorted(the_queue(google).entries, key=lambda e: e.product_type)
    assert kettle.started_at is None and teapot.started_at == NOW.isoformat()  # a re-read begun counts in waits


def test_a_re_reads_threads_wait_for_gemini_behind_an_unread_kinds_and_before_backfills():
    queue = Queue()
    backfill = queue.add(Entry.waiting_for(parse_query("electric kettle"), had=0, backfill=True))
    again = queue.add(entry_for(parse_query(TEAPOT), had=10, thin=True, more=True))
    unread = queue.add(entry_for(parse_query("toaster"), had=0))
    bundle = Bundle({tid: Item(thread="{}", extraction=None, entry=entry.key, product_type=entry.product_type,
                               added_at=NOW.isoformat())
                     for tid, entry in (("1aaa", backfill), ("1bbb", again), ("1ccc", unread))})
    assert on_demand.waiting_for_gemini(bundle, queue) == ["1ccc", "1bbb", "1aaa"]


def test_an_unread_kinds_told_wait_never_counts_a_re_read_and_a_re_read_counts_every_unread_kind(tmp_path):
    google = FakeGoogle()
    a_queue_with(google, gadget(0, more=True), gadget(1), gadget(2, more=True))
    reader = site(tmp_path, google)
    assert reader.after_answer(answered(TEAPOT, own=0, picks=0)).state["check_back_minutes"] == FIRST + EACH
    state = reader.after_answer(answered("electric kettle", own=9, picks=1)).state
    assert state["check_back_minutes"] == FIRST + 4 * EACH  # gadget 1, the teapot, gadgets 0 and 2


def test_a_re_read_the_job_has_begun_adds_one_place_to_an_unread_kinds_told_wait(tmp_path):
    google = FakeGoogle()
    again = gadget(0, more=True)
    again.started_at = NOW.isoformat()  # begun by the run holding the queue
    a_queue_with(google, again, leased=True)
    assert site(tmp_path, google).after_answer(answered(TEAPOT, own=0, picks=0)).state["check_back_minutes"] == (
        FIRST + EACH)
    queue = the_queue(google)
    assert on_demand.backfill_in_progress(queue, NOW, rereads=True) and not on_demand.backfill_in_progress(queue, NOW)


def test_a_full_queue_still_takes_a_new_kind_and_a_re_read_only_while_a_place_is_free(tmp_path):
    most = config.ON_DEMAND_MAX_WAITING
    google = FakeGoogle()
    a_queue_with(google, *[gadget(n) for n in range(most - 1)], gadget(most - 1, more=True))
    reader = site(tmp_path, google)
    assert reader.after_answer(answered("electric kettle", own=9, picks=1)) == Outcome(remember=False)
    assert reader.after_answer(answered(TEAPOT, own=0, picks=0)).state is not None
    # 20 in all since the third fix round (1 Dec 2026; it was 21): the re-read, not begun, made way for the teapot.
    queue = the_queue(google)
    assert len(queue.waiting()) == most and queue.waiting()[-1].product_type == "teapot"
    assert queue.find(gadget(most - 1).key) is None


def test_a_re_read_waits_while_another_request_of_its_kind_waits_or_is_inside_its_wait(tmp_path):
    google, at, ticks = FakeGoogle(), [NOW], Ticks()
    other = entry_for(parse_query("teapot that pours well"), had=6, thin=True)
    other.finish(NOW - timedelta(days=3), found=3)  # read 3 days ago: its 7 days aren't over
    a_queue_with(google, other)
    reader = site(tmp_path, google, now=lambda: at[0], clock=ticks)
    assert reader.after_answer(answered(TEAPOT, own=9, picks=1)) == Outcome()
    assert the_queue(google).waiting() == []
    # A request for the kind under 8 threads is no re-read: queued as before, whatever the kind's other requests.
    assert reader.after_answer(answered("teapot with infuser", own=7, picks=1)).state is not None
    later(at, ticks, NOW + timedelta(days=5))  # the other's 7 days are over, but a request of the kind waits
    assert reader.after_answer(answered(TEAPOT, own=9, picks=1)) == Outcome()
    QueueStore(bucket(google)).change(lambda queue: queue.waiting()[0].finish(at[0], found=0) and None)
    later(at, ticks, NOW + timedelta(days=6))  # read with nothing new found: 30 days
    assert reader.after_answer(answered(TEAPOT, own=9, picks=1)) == Outcome()
    later(at, ticks, NOW + timedelta(days=36))
    # Changed on purpose 5 Dec 2026 (2a): a re-read's own words (it began "We've read only a").
    assert reader.after_answer(answered(TEAPOT, own=9, picks=1)).state["message"].startswith("We’ve read some")


@pytest.mark.parametrize("calls, starts", [(120, True), (121, False)])
def test_a_re_read_starts_only_while_the_days_calls_leave_room_for_10_visitors_reads(tmp_path, calls, starts):
    google = FakeGoogle()
    queue_thin(google, had=10, more=True)
    QueueStore(bucket(google)).change(lambda queue: queue.usage_now(NOW).update(gemini_calls=calls))
    report = guarded(tmp_path, google, FakeGuard(yes=True))  # a re-read asks the guard (third fix round)
    assert (report.threads_read == 3) is starts
    assert (the_queue(google).entries[0].status == "done") is starts


def test_with_no_room_left_today_the_site_starts_no_run_for_a_re_read_and_tells_its_visitor_tomorrow(tmp_path):
    google = FakeGoogle()
    a_queue_with(google, calls=121)
    state = site(tmp_path, google).after_answer(answered(TEAPOT, own=10, picks=1)).state
    # Third fix round (1 Dec 2026, the coordinator's call): the allowance isn't used up, the day's calls are only held
    # for visitors' reads, so the existing "started reading more" sentence (it was "...used up for now: check back
    # tomorrow."). Changed on purpose 5 Dec 2026 (Noemi's yes to 2a): a re-read's own words.
    assert state["message"] == ("We’ve read some Reddit threads about teapots, but not enough to pick 3 yet, so we’ve "
                                "started reading more: check back tomorrow.")
    assert runs_started(google) == 0
    other = FakeGoogle()
    a_queue_with(other, calls=120)
    assert site(tmp_path / "b", other).after_answer(answered(TEAPOT, own=10, picks=1)).state["message"] == REREAD
    assert runs_started(other) == 1


def test_the_marks_are_saved_and_the_status_names_a_re_read():
    entry = entry_for(parse_query(TEAPOT), had=10, thin=True, more=True)
    entry.added = 4
    assert (Entry.from_json(entry.as_json()).more, Entry.from_json(entry.as_json()).added) == (True, 4)
    without = entry.as_json()
    del without["more"], without["added"]
    assert (Entry.from_json(without).more, Entry.from_json(without).added) == (False, 0)
    assert "teapot (again)" in on_demand.status_text(Queue(entries=[entry]), NOW)


# --- 3. Backfill's first source, the kinds visitors asked about, follows the same rule ---

@pytest.fixture
def priority(monkeypatch, tmp_path):
    """A made-up priority list of one kind."""
    path = tmp_path / "backfill_priority.json"
    path.write_text(json.dumps({"about": "made up", "kinds": [{"kind": "toaster", "needs": []}]}), encoding="utf-8")
    monkeypatch.setattr(on_demand, "PRIORITY_PATH", path)
    on_demand._priority_entries.cache_clear()
    yield path
    on_demand._priority_entries.cache_clear()


def visitors_kind(request: str, had: int, found: int, days_ago: float, added: int | None = None) -> Entry:
    """A visitor's thin request, read `days_ago` days ago."""
    entry = entry_for(parse_query(request), had=had, thin=True)
    entry.finish(NOW - timedelta(days=days_ago), found=found, added=added)
    return entry


def listed(request: str, had: int) -> Entry:
    """The daily pre-check's thin list's entry for a kind: its answer shows fewer than 3 picks, with `had` threads."""
    return Entry.waiting_for(parse_query(request), had=had, backfill=True)


def test_backfill_reads_a_visitors_kind_the_precheck_finds_thin_again_7_days_after_a_reading_that_added_threads(
        priority):
    queue = with_candidates(Queue(), [listed("teapot", had=10)])
    teapot = visitors_kind(TEAPOT, had=6, found=4, days_ago=8)  # 10 threads
    queue.entries.append(teapot)
    due = on_demand.backfill_due(queue, NOW)
    assert due.key == teapot.key and (due.backfill, due.thin, due.more, due.had) == (True, True, True, 10)
    teapot.done_at = (NOW - timedelta(days=6)).isoformat()  # read 6 days ago: the priority list's kind instead
    assert on_demand.backfill_due(queue, NOW).product_type == "toaster"


def test_backfills_re_reads_come_after_the_visitors_kinds_under_8_and_before_the_priority_list(priority):
    queue = with_candidates(Queue(), [listed("teapot", had=10), listed("blender", had=4)])
    teapot = visitors_kind(TEAPOT, had=6, found=4, days_ago=8)
    blender = visitors_kind("blender for smoothies", had=2, found=2, days_ago=8)
    queue.entries += [teapot, blender]
    assert [e.product_type for e in on_demand.visitors_thin_kinds(queue)] == ["blender", "teapot"]
    first = on_demand.backfill_due(queue, NOW)
    assert (first.product_type, first.more, first.thin, first.had) == ("blender", False, True, 4)
    blender.done_at = NOW.isoformat()
    assert on_demand.backfill_due(queue, NOW).product_type == "teapot"
    teapot.done_at = NOW.isoformat()
    assert on_demand.backfill_due(queue, NOW).product_type == "toaster"


@pytest.mark.parametrize("candidates", [[], [listed("teapot", had=24)]])
def test_a_visitors_kind_at_8_the_precheck_doesnt_find_thin_or_at_24_is_left_alone(priority, candidates):
    queue = with_candidates(Queue(), candidates)
    queue.entries.append(visitors_kind(TEAPOT, had=6, found=4, days_ago=40))
    assert on_demand.backfill_due(queue, NOW).product_type == "toaster"


def test_backfill_counts_a_visitors_kind_by_the_most_of_its_records_and_the_prechecks_count(priority):
    queue = with_candidates(Queue(), [listed("teapot", had=9)])
    queue.entries.append(visitors_kind(TEAPOT, had=2, found=3, days_ago=40))  # its records show 5
    due = on_demand.backfill_due(queue, NOW)
    assert (due.product_type, due.had, due.more) == ("teapot", 9, True)


def test_a_visitors_kind_whose_last_reading_added_nothing_waits_its_30_days(priority):
    queue = with_candidates(Queue(), [listed("teapot", had=10)])
    queue.entries.append(visitors_kind(TEAPOT, had=6, found=4, days_ago=8, added=0))
    assert on_demand.backfill_due(queue, NOW).product_type == "toaster"
    assert on_demand.backfill_due(queue, NOW + timedelta(days=25)).product_type == "teapot"  # 33 days after


def test_a_visitors_kind_under_8_waits_7_days_when_the_precheck_finds_it_thin_and_30_when_not(priority):
    teapot = visitors_kind(TEAPOT, had=2, found=3, days_ago=8)
    thin = with_candidates(Queue(entries=[teapot]), [listed("teapot", had=5)])
    assert on_demand.backfill_due(thin, NOW).product_type == "teapot"
    assert on_demand.backfill_due(with_candidates(Queue(entries=[teapot]), []), NOW).product_type == "toaster"


def test_the_priority_and_plan_lists_still_wait_30_days(priority):
    toaster = Entry(key="kitchen/toaster/", category="kitchen", product_type="toaster", subreddits=["BuyItForLife"],
                    had=0, backfill=True)
    toaster.finish(NOW - timedelta(days=8), found=3)  # the priority list's kind, read 8 days ago: 3 threads
    queue = with_candidates(Queue(entries=[toaster]), [made_up("made-up thing"), listed("toaster", had=3)])
    assert on_demand.backfill_due(queue, NOW).product_type == "made-up thing"


def test_a_backfill_re_read_of_a_visitors_kind_reads_up_to_8_more_threads(tmp_path, monkeypatch, priority):
    every = many_teapots(monkeypatch, 10)
    google = FakeGoogle()
    queue_thin(google, had=6)
    run(tmp_path, google, FakeArchive(threads=every[:3]))  # the visitor's request: 3 read, 9 in all
    at = NOW + timedelta(days=8)
    QueueStore(bucket(google)).change(lambda queue: with_candidates(queue, [listed("teapot", had=9)]) and None)
    due = on_demand.backfill_due(the_queue(google), at)
    assert (due.product_type, due.more, due.had) == ("teapot", True, 9)
    QueueStore(bucket(google)).change(lambda queue: queue.add(due) and None)
    report = on_demand.run_job(bucket(google), the_library(tmp_path),
                               archive(tmp_path / "b", FakeArchive(threads=every)), gemini(FakeGemini()),
                               now=lambda: at, clock=Ticks(), work_dir=tmp_path / "work-b", guard=FakeGuard(yes=True))
    [record] = the_queue(google).entries
    assert report.threads_read == 8 and report.backfill and report.backfill[0]["product_type"] == "teapot"
    assert (record.status, record.had, record.found, record.added, record.asked) == ("done", 9, 8, 8, True)
