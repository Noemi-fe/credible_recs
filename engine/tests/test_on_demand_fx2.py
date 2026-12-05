"""The 80/20 round's review of WS-3's third fix round (review 1201b, section ws3-fix3), fixed tests first: each from
the finding's repro (FX2, 1 Dec 2026).

1. A visitor's re-read whose threads backfill's guard rest holds is told the rest's end, as a guard rest is told,
   never "about 25 minutes" and then "taking longer than usual" for a day.
2. At backfill's bundle line a re-read whose earlier try was cut short makes way too: "begun" is a run holding the
   queue now, never "a run once started it". Its earlier try's threads are never orphaned: it is marked read with
   them, closed once they are extracted, and let go as any re-read that made way when it has none.
3. A thin answer spared a paid read only because the live check couldn't read some comments isn't remembered, so the
   next ask decides again.
4. A waiting backfill a visitor asks for takes a place in line as any new request does (at most 20 wait in all), and a
   re-read the bundle line too: when no place can be made it stays backfill's, and the visitor gets the library's
   answer.

Every text is made up; every service is a stand-in (engine/tests/on_demand_fakes.py, fake_google.py): no test reaches
the network.
"""

from datetime import timedelta

from engine import config, on_demand
from engine.on_demand import BundleStore, Entry, Item, Outcome, QueueStore, entry_for
from engine.query import parse_query
from engine.tests.fake_google import FakeGoogle
from engine.tests.on_demand_fakes import NOW, FakeGemini, Ticks
from engine.tests.test_on_demand_8020 import runs_started
from engine.tests.test_on_demand_backfill import FakeGuard
from engine.tests.test_on_demand_backfill import run as guarded
from engine.tests.test_on_demand_fix3 import TEAPOT, TOMORROW, a_re_read, reddit_unreadable, with_seconds
from engine.tests.test_on_demand_job import NAME, QUEUE, bucket, the_bundle, the_queue
from engine.tests.test_on_demand_thin import a_queue_with, answered, gadget, later, queue_thin, site

LINE = config.ON_DEMAND_BACKFILL_BUNDLE_THREADS
MOST = config.ON_DEMAND_MAX_WAITING


# --- 1. A re-read held by backfill's guard rest is told the rest's end ---

def test_a_re_read_whose_threads_backfills_guard_rest_holds_is_told_when_the_rest_ends(tmp_path):
    # The finding's probe: read today, its threads left waiting for Gemini; tomorrow the guard says no to extracting
    # them, so backfill rests 24 hours and holds them. It was told "about 25 minutes", then "taking longer than usual".
    google = FakeGoogle()
    queue_thin(google, had=10, more=True)
    guarded(tmp_path / "today", google, FakeGuard(yes=True), fake_gemini=FakeGemini(daily_limit_after=0))
    with_seconds(google, visitors=1_000, backfill=5_000)
    guarded(tmp_path / "next", google, FakeGuard(yes=False), now=TOMORROW)
    queue = the_queue(google)
    assert queue.backfill_resting_why == "guard"
    until = on_demand._time(queue.backfill_resting_until)
    at, ticks = [TOMORROW + timedelta(minutes=10)], Ticks()
    reader = site(tmp_path, google, now=lambda: at[0], clock=ticks)
    told = reader.after_answer(answered(TEAPOT, own=10, picks=1)).state
    # Changed on purpose 5 Dec 2026 (Noemi's yes to 2a): a re-read's own words (WAITING_MORE until then).
    expected = on_demand.WAITING_REREAD.format(about="teapots", when=on_demand.back_when(until, at[0]))
    assert (told["state"], told["message"], told["check_back_minutes"]) == ("waiting", expected, None)
    later(at, ticks, TOMORROW + timedelta(hours=3))
    ticks.now += 3 * 3600
    told = reader.after_answer(answered(TEAPOT, own=10, picks=1)).state
    assert (told["state"], told["message"]) == ("waiting", expected)
    # Once the rest ends its threads are extracted: the wait of a read begun, and never "late" from the rest's first
    # minutes (the day it was told to check back is where the late minutes count from).
    later(at, ticks, until + timedelta(minutes=5))
    ticks.now += (until - TOMORROW).total_seconds()
    told = reader.after_answer(answered(TEAPOT, own=10, picks=1)).state
    assert told["state"] == "reading" and told["check_back_minutes"] is not None


# --- 2. At the bundle line a re-read tried once makes way, its threads handled ---

def at_the_line(google) -> None:
    QueueStore(bucket(google)).change(lambda queue: setattr(queue, "bundle_threads", LINE))


def tried_once(**marks) -> Entry:
    """A visitor's re-read whose one try was cut short (Arctic Shift busy, or the run's archive time up) 3 hours ago."""
    tried = (NOW - timedelta(hours=3)).isoformat()
    return a_re_read(tries=1, tried_at=tried, started_at=tried, **marks)


def test_at_the_bundle_line_a_re_read_tried_once_is_told_no_wait_and_stops_holding_its_place(tmp_path):
    # The finding's probe: told "about 25 minutes", no run started, then "taking longer than usual" at 3 and 30 hours,
    # still waiting, holding one of the 20 places.
    google = FakeGoogle()
    a_queue_with(google, tried_once())
    at_the_line(google)
    reader = site(tmp_path, google)
    assert reader.after_answer(answered(TEAPOT, own=10, picks=1)) == Outcome(remember=False)
    [entry] = the_queue(google).entries
    # Marked read with what its try read: never read on, closed once its threads are in (or let go when it has none).
    assert entry.read_at is not None and entry.note == on_demand.MADE_WAY_NOTE
    assert the_queue(google).rereads_not_begun(NOW) == []


def filled_to_the_line(google) -> None:
    """The bundle's threads of another kind, extracted, up to backfill's line."""
    filler = {f"1x{n:03d}": Item(thread="{}", extraction="{}", entry="kitchen/made-up/", product_type="made-up",
                                 added_at=NOW.isoformat()) for n in range(LINE)}
    BundleStore(bucket(google)).change(lambda bundle: bundle.threads.update(filler))


def test_at_the_bundle_line_the_job_never_orphans_a_tried_re_reads_threads(tmp_path):
    # The fix hint: made way by removing the entry, its earlier try's threads would go on in lane 0 with no request to
    # close. Marked read instead, it is closed once they are extracted. Its try: read today, its threads left waiting
    # for Gemini, then counted as a try cut short.
    google = FakeGoogle()
    entry = queue_thin(google, had=10, more=True)
    guarded(tmp_path / "today", google, FakeGuard(yes=True), fake_gemini=FakeGemini(daily_limit_after=0))
    tried = (NOW - timedelta(hours=3)).isoformat()

    def cut_short(queue):
        mine = queue.find(entry.key)
        mine.read_at, mine.tries, mine.tried_at, mine.started_at = None, 1, tried, tried

    QueueStore(bucket(google)).change(cut_short)
    waiting = [tid for tid, item in the_bundle(google).threads.items() if item.extraction is None]
    assert waiting
    filled_to_the_line(google)
    guarded(tmp_path / "next", google, FakeGuard(yes=True), now=TOMORROW)
    queue = the_queue(google)
    mine = queue.find(entry.key)
    assert mine is not None and mine.status == "done" and mine.found == len(waiting)
    assert all(the_bundle(google).threads[tid].extraction is not None for tid in waiting)
    assert queue.waiting() == [] and queue.backfill_resting_why == "bundle"


def test_at_the_bundle_line_a_tried_re_read_whose_try_read_nothing_is_let_go_as_any_that_made_way(tmp_path):
    for name, done_at in (("first", None), ("again", (NOW - timedelta(days=8)).isoformat())):
        google = FakeGoogle()
        entry = tried_once(done_at=done_at, found=3 if done_at else 0, added=3 if done_at else 0)
        a_queue_with(google, entry)
        filled_to_the_line(google)
        guarded(tmp_path / name, google, FakeGuard(yes=True))
        queue = the_queue(google)
        assert queue.waiting() == [], name
        mine = queue.find(entry.key)
        if done_at is None:
            assert mine is None  # never read before: taken off the queue
        else:  # back to its record, due again: asked about later, it is queued again
            assert (mine.status, mine.note, mine.done_at, mine.found) == ("done", on_demand.MADE_WAY_NOTE, done_at, 3)
            assert mine.thin_due(NOW)


def test_a_run_that_stopped_holding_the_queue_has_not_begun_a_re_read(tmp_path):
    # "Begun" for making way is a run holding the queue now: a start long ago by a run since gone isn't one.
    stale = a_re_read(started_at=(NOW - timedelta(hours=5)).isoformat())
    live = a_re_read(started_at=NOW.isoformat())
    queue = on_demand.Queue(entries=[stale])
    assert queue.rereads_not_begun(NOW) == [stale]
    queue = on_demand.Queue(entries=[live])
    queue.take_lease(NOW)
    assert queue.rereads_not_begun(NOW) == []


def test_a_full_line_makes_way_only_with_a_re_read_whose_place_it_frees(tmp_path):
    # A re-read a run touched is marked read when it makes way, and holds its place until its threads are in: a full
    # line takes the place of the newest re-read never touched.
    google = FakeGoogle()
    rereads = [gadget(n, more=True) for n in range(MOST)]
    rereads[-1].tries, rereads[-1].tried_at = 1, (NOW - timedelta(hours=3)).isoformat()
    a_queue_with(google, *rereads)
    assert site(tmp_path, google).after_answer(answered(TEAPOT, own=0, picks=0)).state is not None
    queue = the_queue(google)
    assert len(queue.visitors_waiting()) == MOST and queue.find(rereads[-2].key) is None
    assert queue.find(rereads[-1].key).read_at is None  # left as it was


# --- 3. A thin answer spared reading only for comments Reddit couldn't read isn't remembered ---

def test_a_thin_answer_spared_only_for_unreadable_comments_is_not_remembered(tmp_path):
    # The finding: such an answer was remembered up to ANSWER_KEEP_HOURS (24 hours), so the next asks never came back
    # to decide again once Reddit read.
    google = FakeGoogle()
    reader = site(tmp_path, google)
    assert reader.after_answer(reddit_unreadable(answered(TEAPOT, own=10, picks=1))) == Outcome(remember=False)
    assert runs_started(google) == 0 and (NAME, QUEUE) not in google.objects


def test_an_answer_not_thin_or_with_enough_threads_is_remembered_whatever_reddit_read(tmp_path):
    google = FakeGoogle()
    reader = site(tmp_path, google)
    assert reader.after_answer(reddit_unreadable(answered(TEAPOT, own=10, picks=3))) == Outcome()
    most = config.ON_DEMAND_THIN_MOST_THREADS
    assert reader.after_answer(reddit_unreadable(answered(TEAPOT, own=most, picks=1))) == Outcome()


# --- 4. A backfill a visitor asks for takes a place in line ---

def a_waiting_backfill(google, *visitors: Entry, request: str = TEAPOT, had: int = 0) -> Entry:
    backfill = entry_for(parse_query(request), had=had, backfill=True)
    a_queue_with(google, backfill, *visitors)
    return backfill


def test_a_backfill_turned_into_a_visitors_request_never_makes_21_wait(tmp_path):
    # The finding: 20 visitors' requests joined while a backfill waited; a visitor asking for its kind made 21 wait.
    google = FakeGoogle()
    backfill = a_waiting_backfill(google, *[gadget(n) for n in range(MOST)])
    assert site(tmp_path, google).after_answer(answered(TEAPOT, own=0, picks=0)) == Outcome(remember=False)
    queue = the_queue(google)
    assert len(queue.visitors_waiting()) == MOST and queue.find(backfill.key).backfill  # still backfill's


def test_a_backfill_turned_into_a_visitors_kind_not_read_yet_takes_a_re_reads_place(tmp_path):
    google = FakeGoogle()
    rereads = [gadget(n, more=True) for n in range(MOST)]
    backfill = a_waiting_backfill(google, *rereads)
    assert site(tmp_path, google).after_answer(answered(TEAPOT, own=0, picks=0)).state is not None
    queue = the_queue(google)
    assert len(queue.visitors_waiting()) == MOST and not queue.find(backfill.key).backfill
    assert queue.find(rereads[-1].key) is None


def test_a_backfill_turned_into_a_re_read_stops_at_the_bundle_line(tmp_path):
    google = FakeGoogle()
    backfill = a_waiting_backfill(google, had=10)
    at_the_line(google)
    assert site(tmp_path, google).after_answer(answered(TEAPOT, own=10, picks=1)) == Outcome(remember=False)
    assert the_queue(google).find(backfill.key).backfill


def test_a_backfill_a_visitor_asks_for_with_a_place_free_is_the_visitors_as_before(tmp_path):
    google = FakeGoogle()
    backfill = a_waiting_backfill(google, *[gadget(n) for n in range(MOST - 1)])
    assert site(tmp_path, google).after_answer(answered(TEAPOT, own=0, picks=0)).state is not None
    queue = the_queue(google)
    assert len(queue.visitors_waiting()) == MOST and not queue.find(backfill.key).backfill


# --- 2b. A re-read that made way isn't told a wait on the next ask (review 1202, F-5) ---

def test_a_re_read_that_made_way_is_told_no_wait_when_asked_again_before_the_run_closes_it(tmp_path):
    # The finding's probe: the first ask made it way at the bundle line (marked read, MADE_WAY_NOTE), and the second ask
    # two minutes later was told "we've started reading more: check back in about 25 minutes", though nothing is read
    # for it: the run only extracts its earlier try's threads and closes it.
    google = FakeGoogle()
    a_queue_with(google, tried_once())
    at_the_line(google)
    at, ticks = [NOW], Ticks()
    reader = site(tmp_path, google, now=lambda: at[0], clock=ticks)
    assert reader.after_answer(answered(TEAPOT, own=10, picks=1)) == Outcome(remember=False)
    later(at, ticks, NOW + timedelta(minutes=2))
    assert reader.after_answer(answered(TEAPOT, own=10, picks=1)) == Outcome(remember=False)
    [entry] = the_queue(google).entries
    assert entry.read_at is not None and entry.note == on_demand.MADE_WAY_NOTE  # still the run's to close
