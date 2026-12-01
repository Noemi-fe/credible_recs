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
    expected = on_demand.WAITING_MORE.format(about="teapots", when=on_demand.back_when(until, at[0]))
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
