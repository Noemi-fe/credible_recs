"""The free reader reads more and better (WS-3 of the 80/20 round, 1 Dec 2026: PLAN 2.2, Noemi's D2 and D5 of 30 Nov
2026, and the coordinator's two jobs of 1 Dec 2026), tests first.

1. D5 (a), measured first (November's reads, read only): a read takes up to 8 threads within 30 Gemini calls, and the
   told wait stays "about 25 minutes" by counting the half minute a call took at most (about 10 seconds in November,
   up to about 20), where it counted a whole minute; the day's line says "about 15 a day" (the day's 450 calls over 30).
   Each one ahead in line adds 27 minutes, where it added 21: each request now waits for a run of its own (the fix
   round of 1 Dec 2026).
2. Visitors' reservation: twice what visitors read the month before, at least 15,000 seconds, fixed for the month;
   backfill's share of the month is the rest of the 92,000 seconds, and backfill asks the free-tier guard with what is
   left of the reservation kept aside. Visitors' own reads ask the guard past the month's first 15,000 seconds,
   whatever the reservation (the fix round of 1 Dec 2026).
3. Backfill's order: the kinds visitors asked about that are still under 8 threads, then the everyday 300's thin kinds
   (engine/data/backfill_priority.json, kind names and need words only), then the daily plan's thin list as before.
4. A backfill read cut short by a busy archive is tried once more, an hour later, asking the guard again; the site never
   starts the job for a request that is only waiting for its next try.
5. Gemini's time limits for the reader: a call's timeout and the pauses after busy answers are short, and no Gemini step
   starts that could run the job into its 45-minute limit.
6. D2 (PROPOSED, off until Noemi says): threads read on demand keep their text past 37 days, until a deploy bakes them
   in.
7. The pre-check's on-demand threads are aged by the pre-check's day (the clock the tests give it).
8. The bundle's limits, from the site's and the jobs' measured memory with a full bundle; the reading job reads
   and writes the bundle a piece at a time, as the site reads it, so the whole of it is never held at once.
9. A simulated 31-day month, from November's measured use less the upkeep savings, reads about 60 to 70 kinds and never
   projects over 90% of either part of the free pot. With visitors' thin kinds (1 Dec 2026, Noemi's "yes on the 8 plus
   threads (even more if possible)"), backfill reads them to 24 threads or more, 7 days apart, in the same places: the
   same reads, the same projection.

Every text is made up; every service is a stand-in (engine/tests/on_demand_fakes.py, fake_google.py): no test reaches
the network.
"""

import json
import os
import subprocess
import tracemalloc
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from engine import config, free_tier, gemini_extract, on_demand
from engine.free_tier import Use
from engine.gemini_extract import GeminiClient, GeminiError
from engine.live_check import Bucket
from engine.on_demand import (Bundle, BundleStore, Entry, Item, JobStarter, Queue, QueueStore, SiteReader,
                              backfill_due, backfill_stop, entry_for, run_job)
from engine.query import parse_query
from engine.sources import rank_posts
from engine.tests.fake_google import FakeGoogle
from engine.tests.on_demand_fakes import NOW, FakeArchive, FakeGemini, Ticks, archive, gemini, without_priority_kinds
from engine.tests.test_on_demand_backfill import FakeGuard, made_up, with_candidates
from engine.tests.test_site_memory import TEXT_WITH_EVERYTHING, an_item, bundle_bytes
from engine.tests.test_on_demand_job import (NAME, MakeupArchive, SearchesFail, bucket, blush_world, makeup_post,
                                             more_teapots, queued, the_bundle, the_library, the_queue)

REPO = Path(__file__).resolve().parents[2]
JOB = "projects/credible-picks/locations/europe-west1/jobs/credible-recs-reader"
TEAPOT = "teapot for loose leaf tea"
PRODUCT_SECONDS = config.ON_DEMAND_PRODUCT_MINUTES * 60


# --- 1. D5 (a): 8 threads within 30 calls, the told wait unchanged ---

def test_a_read_takes_up_to_8_threads_within_30_calls_and_a_request_is_still_told_21_minutes_of_the_job():
    assert config.ON_DEMAND_READ_THREADS == 8 and config.ON_DEMAND_CALLS_PER_PRODUCT == 30
    # A call counted at half a minute (November's took about 10 seconds on average, 3 to 21 the 90% interval of that
    # average), where it was counted at a whole one: 6 minutes of Arctic Shift and 30 calls are still 21 minutes, 25
    # told to the first in line.
    assert config.ON_DEMAND_CALL_SECONDS == 30
    assert config.ON_DEMAND_PRODUCT_MINUTES == config.ON_DEMAND_ARCHIVE_MINUTES + 30 * 30 // 60 == 21
    # Each one ahead in line adds its 21 minutes and the 6 the next run may take to start (the fix round of 1 Dec 2026,
    # below): 27, where it added 21.
    assert (config.ON_DEMAND_FIRST_MINUTES, config.ON_DEMAND_EACH_MINUTES) == (25, 27)
    assert isinstance(config.ON_DEMAND_PRODUCT_MINUTES, int)  # "up to 73 a month", never "73.0"
    # The thin library's bar for queuing a visitor's request is the library's mix, as before.
    assert config.ON_DEMAND_MIN_THREADS == config.LIBRARY_THREADS_PER_PRODUCT == 6


def test_the_day_reads_about_15_by_gemini_calls_and_the_month_still_up_to_73():
    assert on_demand.products_a_day() == config.ON_DEMAND_GEMINI_CALLS_A_DAY // 30 == 15
    assert on_demand.products_a_month() == config.ON_DEMAND_MONTH_SECONDS // (21 * 60) == 73


def test_the_line_past_the_days_calls_says_about_15_a_day(tmp_path):
    # PLAN 3f, D5 (a): "...and our free reading allowance covers about 30 a day." becomes "...covers about 15 a day."
    google = FakeGoogle()
    site = SiteReader(bucket(google), tmp_path / "site", job=JobStarter(JOB, bucket(google), request=google),
                      clock=Ticks(), now=lambda: NOW)
    ahead = [Entry(key=f"kitchen/gadget {n}/", category="kitchen", product_type=f"gadget {n}",
                   subreddits=["BuyItForLife"]) for n in range(2)]

    def prepare(queue: Queue):
        queue.entries.extend(ahead)
        queue.usage_now(NOW).update(gemini_calls=config.ON_DEMAND_GEMINI_CALLS_A_DAY)

    QueueStore(bucket(google)).change(prepare)
    import types

    state = site.after_answer(types.SimpleNamespace(query=parse_query(TEAPOT), threads_available=0,
                                                    own_threads_available=0, newest_own_thread=None)).state
    assert state["message"] == ("We haven't read Reddit about teapots yet. It's in line: 2 products are ahead of it, "
                                "and our free reading allowance covers about 15 a day. Check back tomorrow.")


MORE_BIG_ADVICE = {"1adv08": 190, "1adv09": 175, "1adv10": 166, "1adv11": 158, "1adv12": 149, "1adv13": 142}


def crowded_blush_world() -> list[dict]:
    """The blush world of test_on_demand_job (four big advice threads, three small) with six more big advice threads, so
    a round finds more than 30 calls' worth of big threads: 4 calls each."""
    return blush_world() + [
        makeup_post("1adv08", "Makeup", "Blush recommendations for oily skin?", 190, "2025-03-02"),
        makeup_post("1adv09", "MakeupAddiction", "Favorite blush that lasts all day?", 175, "2024-08-19"),
        makeup_post("1adv10", "drugstoreMUA", "Blush recommendations under ten pounds?", 166, "2025-01-15"),
        makeup_post("1adv11", "Sephora", "Best blush you always rebuy?", 158, "2024-10-07"),
        makeup_post("1adv12", "drugstoreMUA", "Favorite cream blush for dry skin?", 149, "2025-05-23"),
        makeup_post("1adv13", "MakeupAddiction", "Blush recommendations for fair skin?", 142, "2024-06-30"),
    ]


def test_a_reads_threads_are_8_whose_calls_fit_30():
    query = parse_query("blush")
    ranked = rank_posts(query, [p for p in crowded_blush_world() if p["num_comments"] > 6])
    chosen = on_demand.within_calls(query, ranked)
    calls = sum(on_demand.estimated_calls(p) for p in chosen)
    assert len(chosen) == config.ON_DEMAND_READ_THREADS == 8 and calls <= 30
    assert calls > 30 - 4  # the budget binds: one more big thread (4 calls) would pass the 30
    assert len({p["id"] for p in chosen} & (set(MORE_BIG_ADVICE) | {"1adv01", "1adv02", "1adv03", "1adv04"})) == 7


@pytest.mark.parametrize("backfill", [False, True])
def test_a_visitors_read_and_a_backfill_read_take_up_to_8_threads_within_30_calls(tmp_path, backfill):
    google, fake_archive, fake_gemini = FakeGoogle(), MakeupArchive(crowded_blush_world()), FakeGemini()
    if backfill:
        QueueStore(bucket(google)).change(
            lambda queue: queue.add(Entry.waiting_for(parse_query("blush"), had=0, backfill=True)) and None)
    else:
        queued(google, "blush")
    report = run_job(bucket(google), the_library(tmp_path), archive(tmp_path, fake_archive), gemini(fake_gemini),
                     now=lambda: NOW, clock=Ticks(), work_dir=tmp_path / "work", guard=FakeGuard(yes=True))
    read = set(the_bundle(google).threads)
    assert 6 < len(read) <= 8 and report.threads_read == len(read)  # more than the 6 a read took until now
    assert fake_gemini.calls == report.gemini_calls <= 30
    [entry] = the_queue(google).entries
    assert entry.status == "done" and entry.found == len(read) and entry.backfill == backfill


class PacedArchive(MakeupArchive):
    """Arctic Shift at November's measured pace, on the job's clock: the round's searches 27 seconds each (7.2 minutes
    for 16, the fit's fixed part) and each thread's comments 31 seconds (0.52 minutes a thread)."""

    def __init__(self, posts, ticks):
        super().__init__(posts)
        self.ticks = ticks

    def __call__(self, url, headers):
        if "/posts/search" in url:
            self.ticks.now += 27
        elif "/comments/tree" in url:
            self.ticks.now += 31
        return super().__call__(url, headers)


class SlowGemini(FakeGemini):
    """Gemini at the slow end of what its calls took on 25 Oct 2026: 25 seconds a call, on the job's clock."""

    def __init__(self, ticks, seconds=25):
        super().__init__()
        self.ticks, self.seconds = ticks, seconds

    def __call__(self, url, headers, body):
        self.ticks.now += self.seconds
        return super().__call__(url, headers, body)


def test_a_visitors_read_on_a_slow_gemini_is_done_inside_its_told_wait(tmp_path):
    # The heaviest read D5 (a) allows, 8 big threads and nearly all 30 calls, with Gemini at 25 seconds a call the whole
    # time and Arctic Shift at November's pace: done, the job's start counted, before the 25 minutes the first in line
    # is told. (The visitor asking again then gets the answer: the site reads the queue and takes the threads in.)
    ticks = Ticks()
    google, slow = FakeGoogle(), SlowGemini(ticks)
    queued(google, "blush")
    client = GeminiClient(key="test-key", model="gemini-test", fetch=slow, sleep=lambda s: None, min_interval=0,
                          timeout=config.ON_DEMAND_GEMINI_TIMEOUT_SECONDS,
                          busy_pauses=config.ON_DEMAND_GEMINI_BUSY_PAUSES)
    report = run_job(bucket(google), the_library(tmp_path),
                     archive(tmp_path, PacedArchive(crowded_blush_world(), ticks)), client, now=lambda: NOW,
                     clock=ticks, work_dir=tmp_path / "work")
    assert report.threads_read == 8 and 26 <= report.gemini_calls <= 30
    assert the_queue(google).entries[0].status == "done"
    assert report.seconds + config.ON_DEMAND_START_SECONDS <= config.ON_DEMAND_FIRST_MINUTES * 60


def world_about(word: str, first: str) -> list[dict]:
    """The crowded blush world again, about `word`: the same communities, sizes and dates, new ids from `first`."""
    posts = []
    for post in crowded_blush_world():
        made = dict(post, id=first + post["id"][1:])
        made["title"] = (post["title"].replace("blushes", f"{word}s").replace("Blush", word.capitalize())
                         .replace("blush", word))
        made["permalink"] = post["permalink"].replace(post["id"], made["id"])
        posts.append(made)
    return posts


def three_in_line(tmp_path, seconds: float, gap: float = 300) -> tuple[list[int], list[float]]:
    """Three visitors' requests queued at once (blush, bronzer and highlighter, each the heaviest read above), Gemini at
    `seconds` a call and Arctic Shift at November's pace. The site starts the first run at once and each later one `gap`
    seconds after the last ended (its keep-warm ping, every 5 minutes: 300 at the worst); every start counted. The
    minutes each is told, and the minutes from queuing until the run that read it ended."""
    ticks, google = Ticks(), FakeGoogle()
    queued(google, "blush", "bronzer", "highlighter")
    told = [on_demand.wait_for(place, the_queue(google), NOW)[0] for place in range(3)]
    paced = PacedArchive(crowded_blush_world() + world_about("bronzer", "2") + world_about("highlighter", "3"), ticks)
    client = GeminiClient(key="test-key", model="gemini-test", fetch=SlowGemini(ticks, seconds), sleep=lambda s: None,
                          min_interval=0, timeout=config.ON_DEMAND_GEMINI_TIMEOUT_SECONDS,
                          busy_pauses=config.ON_DEMAND_GEMINI_BUSY_PAUSES)
    library, reader = the_library(tmp_path), archive(tmp_path, paced)
    done, elapsed = {}, 0.0
    for run in range(3):
        elapsed += gap if run else 0
        began = ticks.now
        report = run_job(bucket(google), library, reader, client, now=lambda: NOW, clock=ticks,
                         work_dir=tmp_path / f"work{run}")
        elapsed += config.ON_DEMAND_START_SECONDS + ticks.now - began
        assert report.threads_read == 8  # one request a run: each read ends past the run's 15 minutes for new readings
        for entry in the_queue(google).entries:
            if entry.status == "done":
                done.setdefault(entry.product_type, elapsed / 60)
    return told, [done[kind] for kind in ("blush", "bronzer", "highlighter")]


def test_the_first_three_in_line_are_read_inside_their_told_waits_at_21_seconds_a_call(tmp_path):
    # The review's tests-records finding (fix round, 1 Dec 2026): since D5 (a) a read of 8 threads ends past the run's
    # 15 minutes for new readings, so each request in line waits for a run of its own, which the site's keep-warm ping
    # starts up to 5 minutes after the last run ended. At 21 seconds a call, the top of the 90% interval of November's
    # fitted average (the WS-3 measurement), each of the first three in line is read inside the minutes it is told.
    told, done = three_in_line(tmp_path, seconds=21)
    assert told == [25, 52, 79]
    assert all(minutes <= limit for minutes, limit in zip(done, told))


# --- 2. Visitors' reservation and backfill's share ---

DECEMBER = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def last_month(visitors: float, backfill: float, month: str = "2026-11") -> Queue:
    queue = Queue()
    queue.usage.update(month=month, seconds=visitors + backfill, backfill_seconds=backfill, day="2026-11-30",
                       gemini_calls=3)
    return queue


def test_visitors_keep_twice_what_they_read_last_month_and_never_less_than_15000_seconds():
    assert config.ON_DEMAND_RESERVATION_TIMES == 2 and config.ON_DEMAND_GUARD_FREE_SECONDS == 15_000
    # November as the queue counted it: 27,400.8 seconds, 21,549.2 of them backfill's: visitors read 5,851.6.
    november = last_month(5_851.6, 21_549.2)
    november.usage_now(DECEMBER)
    assert november.usage["visitors_before"] == pytest.approx(5_851.6)
    assert on_demand.visitors_reservation(november, DECEMBER) == 15_000  # twice 5,851.6 is under the floor
    assert on_demand.backfill_share(november, DECEMBER) == 92_000 - 15_000 == config.ON_DEMAND_BACKFILL_SECONDS
    busy = last_month(20_000, 10_000)
    busy.usage_now(DECEMBER)
    assert on_demand.visitors_reservation(busy, DECEMBER) == 40_000
    assert on_demand.backfill_share(busy, DECEMBER) == 52_000


def test_the_reservation_is_fixed_for_the_month_whatever_visitors_read_in_it():
    # Counted from this month too, visitors' own reading would raise the seconds that never ask the guard as fast as
    # they read them, and they would never reach it.
    queue = last_month(10_000, 0)
    queue.usage_now(DECEMBER)
    queue.usage.update(seconds=19_000)  # visitors read 19,000 seconds this month
    assert on_demand.visitors_reservation(queue, DECEMBER) == 20_000
    queue.usage.update(seconds=45_000)
    assert on_demand.visitors_reservation(queue, DECEMBER + timedelta(days=20)) == 20_000


@pytest.mark.parametrize("month", ["2026-10", None])
def test_without_last_months_count_the_reservation_is_the_floor(month):
    # A month with no run at all in between, a new queue, or a queue the code before this round wrote (it kept no count
    # of the month before): 15,000 seconds.
    queue = last_month(30_000, 0, month=month) if month else Queue()
    queue.usage_now(DECEMBER)
    assert queue.usage.get("visitors_before", 0) == 0
    assert on_demand.visitors_reservation(queue, DECEMBER) == 15_000
    older = Queue(usage={"month": "2026-12", "seconds": 4_000.0, "backfill_seconds": 1_000.0})  # no "visitors_before"
    assert on_demand.visitors_reservation(older, DECEMBER) == 15_000


def test_the_reservation_never_passes_the_month():
    queue = last_month(60_000, 0)
    queue.usage_now(DECEMBER)
    assert on_demand.visitors_reservation(queue, DECEMBER) == config.ON_DEMAND_MONTH_SECONDS
    assert on_demand.backfill_share(queue, DECEMBER) == 0
    assert backfill_stop(queue, DECEMBER)[0] == "share"


def test_backfill_takes_the_rest_of_the_month_and_stops_at_its_share():
    # Its share was half the month (46,000 seconds); now the month less visitors' reservation, 77,000 at the floor.
    assert config.ON_DEMAND_BACKFILL_SECONDS == config.ON_DEMAND_MONTH_SECONDS - config.ON_DEMAND_GUARD_FREE_SECONDS
    late = datetime(2026, 12, 31, 20, 0, tzinfo=UTC)
    longest = config.ON_DEMAND_LEASE_MINUTES * 60
    queue = with_candidates(Queue(), [made_up("made-up teapot")])
    queue.usage_now(late).update(seconds=77_000 - longest, backfill_seconds=77_000 - longest)
    assert backfill_stop(queue, late) is None
    queue.usage.update(seconds=77_000 - longest + 1, backfill_seconds=77_000 - longest + 1)
    assert backfill_stop(queue, late)[0] == "share"
    # A busy month before: visitors keep 40,000 seconds and backfill's share is 52,000.
    busy = last_month(20_000, 10_000)
    busy.usage_now(late).update(seconds=52_000 - longest + 1, backfill_seconds=52_000 - longest + 1)
    assert backfill_stop(busy, late)[0] == "share"


def test_backfill_keeps_the_days_calls_for_10_visitors_reads():
    # Each read now takes up to 30 calls: 20 visitors' reads kept (600 calls) would never let backfill start.
    assert config.ON_DEMAND_BACKFILL_VISITOR_REQUESTS == 10
    room = config.ON_DEMAND_GEMINI_CALLS_A_DAY - 30 * (1 + 10)
    assert room == 120  # backfill starts while 120 of the day's 450 are used: at most about 150 a day are backfill's
    queue = with_candidates(Queue(), [made_up("made-up teapot")])
    noon = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    queue.usage_now(noon).update(gemini_calls=room)
    assert backfill_stop(queue, noon) is None
    queue.usage.update(gemini_calls=room + 1)
    assert backfill_stop(queue, noon)[0] == "gemini"


def a_visitors_read_after(tmp_path, visitors_before: float, this_month: float, guard) -> tuple:
    """A visitor's request waits, visitors read `visitors_before` seconds in September (NOW is 9 Oct 2026) and
    `this_month` so far in October; one run with `guard`. Returns (the run's report, the queue after it)."""
    google = FakeGoogle()

    def setup(queue: Queue):
        queue.usage.update(month="2026-09", seconds=visitors_before, backfill_seconds=0.0)
        queue.usage_now(NOW).update(seconds=this_month, backfill_seconds=0.0)
        queue.add(entry_for(parse_query(TEAPOT), had=0))

    QueueStore(bucket(google)).change(lambda queue: setup(queue) and None)
    where = tmp_path / f"{visitors_before:.0f}-{this_month:.0f}"
    report = run_job(bucket(google), the_library(where), archive(where, FakeArchive()), gemini(FakeGemini()),
                     now=lambda: NOW, clock=Ticks(), work_dir=where / "work", guard=guard)
    return report, the_queue(google)


@pytest.mark.parametrize("cannot_read", [False, True])
def test_a_visitors_read_past_the_months_first_15000_seconds_asks_the_guard_whatever_the_reservation(tmp_path,
                                                                                                    cannot_read):
    # Fix round (1 Dec 2026, the review's free-tier finding 1): after a 46,000-second visitors' month the reservation
    # is the whole month, 92,000, and visitors' reads never asked the guard. The reservation only sizes backfill's room
    # and what backfill keeps aside: past the month's first 15,000 seconds of visitors' reading, a visitor's read asks
    # the guard as on main, and its no (or a guard that can't read Cloud Monitoring) rests reading.
    assert config.ON_DEMAND_GUARD_FREE_SECONDS == 15_000
    for this_month, asks in ((14_000.0, False), (15_000.0, True), (45_000.0, True), (85_000.0, True)):
        guard = FakeGuard(yes=False, failed=cannot_read)
        report, queue = a_visitors_read_after(tmp_path, 46_000.0, this_month, guard)
        assert on_demand.visitors_reservation(queue, NOW) == config.ON_DEMAND_MONTH_SECONDS
        assert on_demand.backfill_share(queue, NOW) == 0
        if asks:
            assert len(guard.asked) == 1 and report.threads_read == 0
            assert queue.resting_why == "guard" and queue.entries[0].status == "waiting"
            assert any("Past visitors' first 15,000 seconds this month" in note for note in report.notes)
        else:
            assert guard.asked == [] and report.threads_read == 3 and queue.resting_why is None


def test_after_a_quiet_month_visitors_reads_ask_the_guard_past_15000_seconds_as_before(tmp_path):
    # November's 5,852 seconds: the reservation is its least, 15,000, and nothing changes. A guard's yes reads.
    for this_month, asks in ((14_000.0, False), (15_000.0, True)):
        report, queue = a_visitors_read_after(tmp_path, 5_852.0, this_month, FakeGuard(yes=False))
        assert on_demand.visitors_reservation(queue, NOW) == 15_000
        assert (queue.resting_why == "guard", report.threads_read) == ((True, 0) if asks else (False, 3))
    guard = FakeGuard(yes=True)
    report, queue = a_visitors_read_after(tmp_path / "yes", 5_852.0, 20_000.0, guard)
    assert len(guard.asked) == 1 and report.threads_read == 3 and queue.entries[0].status == "done"


def test_a_backfill_asks_the_guard_to_keep_visitors_whole_reservation(tmp_path):
    # With visitors keeping 40,000 seconds (a busy month before) and 8,000 read this month, a backfill read is asked
    # about together with the 32,000 still theirs, at the reader's size.
    google, guard = FakeGoogle(), FakeGuard(yes=True)

    def setup(queue: Queue):
        queue.usage.update(month="2026-09", seconds=30_000.0, backfill_seconds=10_000.0)
        queue.usage_now(NOW).update(seconds=9_000.0, backfill_seconds=1_000.0)
        queue.add(Entry.waiting_for(parse_query(TEAPOT), had=0, backfill=True))

    QueueStore(bucket(google)).change(lambda queue: setup(queue) and None)
    run_job(bucket(google), the_library(tmp_path), archive(tmp_path, FakeArchive()), gemini(FakeGemini()),
            now=lambda: NOW, clock=Ticks(), work_dir=tmp_path / "work", guard=guard)
    visitors = 8_000 + config.ON_DEMAND_START_SECONDS  # this run's start counts as theirs so far
    assert guard.asked[0]["extra_seconds"] == PRODUCT_SECONDS + 40_000 - visitors


def test_the_real_guard_keeps_visitors_whole_reservation_out_of_backfills_room(tmp_path):
    # A made-up month (9 Oct at noon), Cloud Monitoring read by the real guard: one backfill read with visitors' least
    # 15,000 seconds kept projects the CPU part at 87.5%, under the 90% line, so backfill reads. After a busy month
    # (visitors read 20,000 seconds, so they keep 40,000 now) the same read with their 40,000 kept projects 98%: no
    # backfill, though visitors have read nothing yet this month (their own reads ask the guard only past their first
    # 15,000 seconds).
    from engine.free_tier import Guard
    from engine.tests.test_free_tier import PROJECT, FakeMonitoring

    site, precheck = ("cloud_run_revision", config.CLOUD_RUN_SITE), ("cloud_run_job", config.CLOUD_RUN_PRECHECK)

    def a_guard() -> Guard:
        monitoring = FakeMonitoring(month={site: (16_000, 24_000, 48_000), precheck: (16_000, 16_000, 32_000)},
                                    week={site: (14_000, 23_000, 42_000), precheck: (14_000, 14_000, 28_000)},
                                    starts=("2026-10-01T08:00:00Z", "2026-10-02T12:00:00Z"))
        return Guard(PROJECT, token=lambda: "token-1", request=monitoring, clock=lambda: 0.0)

    quiet = FakeGoogle()
    QueueStore(bucket(quiet)).change(
        lambda queue: queue.add(Entry.waiting_for(parse_query(TEAPOT), had=0, backfill=True)) and None)
    report = run_job(bucket(quiet), the_library(tmp_path), archive(tmp_path, FakeArchive()), gemini(FakeGemini()),
                     now=lambda: NOW, clock=Ticks(), work_dir=tmp_path / "work", guard=a_guard())
    assert report.threads_read == 3 and the_queue(quiet).entries[0].status == "done"
    busy, fake = FakeGoogle(), FakeArchive()

    def after_a_busy_month(queue: Queue):
        queue.usage.update(month="2026-09", seconds=30_000.0, backfill_seconds=10_000.0, day="2026-09-30")
        queue.add(Entry.waiting_for(parse_query(TEAPOT), had=0, backfill=True))

    QueueStore(bucket(busy)).change(lambda queue: after_a_busy_month(queue) and None)
    report = run_job(bucket(busy), the_library(tmp_path), archive(tmp_path / "busy", fake), gemini(FakeGemini()),
                     now=lambda: NOW, clock=Ticks(), work_dir=tmp_path / "work2", guard=a_guard())
    queue = the_queue(busy)
    assert fake.requests == [] and queue.entries == [] and queue.backfill_resting_why == "guard"
    assert any("39,970 of visitors' seconds kept" in note and "(98%" in note for note in report.notes)


# --- 3. Backfill's order ---

def visitors_kind(request: str, had: int, found: int, days_ago: int) -> Entry:
    entry = entry_for(parse_query(request), had=had)
    entry.finish(NOW - timedelta(days=days_ago), found=found)
    return entry


@pytest.fixture
def priority(monkeypatch, tmp_path):
    """A made-up priority list of two kinds the library's module 1 reads as their own."""
    path = tmp_path / "backfill_priority.json"
    path.write_text(json.dumps({"about": "made up", "kinds": [{"kind": "electric kettle", "needs": ["quiet"]},
                                                               {"kind": "toaster", "needs": []}]}), encoding="utf-8")
    monkeypatch.setattr(on_demand, "PRIORITY_PATH", path)
    on_demand._priority_entries.cache_clear()
    yield path
    on_demand._priority_entries.cache_clear()


def test_a_visitors_thin_kind_is_backfilled_first_then_the_priority_list_then_the_plans_thin_list(priority):
    queue = with_candidates(Queue(), [made_up("made-up thing")])  # the daily plan's thin list
    teapot = visitors_kind(TEAPOT, had=1, found=4, days_ago=31)  # a visitor's kind, 5 threads, its 30 days over
    queue.entries.append(teapot)
    first = backfill_due(queue, NOW)
    assert first.product_type == "teapot" and first.backfill and first.key == teapot.key
    assert first.had == 5  # what it has so far: the library's when it was asked for, and what its read found
    # Once its records show 8 threads, the priority list's first kind comes next.
    teapot.found = 7
    assert backfill_due(queue, NOW).product_type == "electric kettle"
    assert backfill_due(queue, NOW).needs == ["quiet"]
    # The priority list read in the last 30 days, or its records at 8 threads: the plan's thin list, as before.
    kettle = visitors_kind("electric kettle that is quiet", had=0, found=3, days_ago=2)
    kettle.backfill = True
    toaster = Entry(key="kitchen/toaster/", category="kitchen", product_type="toaster", subreddits=["BuyItForLife"],
                    had=2, backfill=True)
    toaster.finish(NOW - timedelta(days=40), found=6)  # its 30 days are over, but it has 8
    queue.entries += [kettle, toaster]
    assert backfill_due(queue, NOW).product_type == "made-up thing"


def test_a_visitors_kind_read_in_the_last_30_days_waits_for_its_30_days(priority):
    queue = with_candidates(Queue(), [])
    queue.entries.append(visitors_kind(TEAPOT, had=0, found=2, days_ago=10))
    assert backfill_due(queue, NOW).product_type == "electric kettle"


def test_a_visitors_kind_stays_one_after_backfill_reads_it():
    # Read again by backfill, it is still the kind a visitor asked about, first in line while it is under 8.
    queue = with_candidates(Queue(), [])
    teapot = visitors_kind(TEAPOT, had=1, found=2, days_ago=31)
    queue.entries.append(teapot)
    again = backfill_due(queue, NOW)
    queue.add(again)
    [entry] = queue.entries
    assert entry.backfill and entry.asked and entry.status == "waiting"
    entry.finish(NOW - timedelta(days=31), found=2)  # read again a month ago: 5 threads in all
    assert entry.had + entry.found == 5
    assert backfill_due(queue, NOW).key == teapot.key


# A visitor's kind whose archive search fails every time came back every day, first in backfill's order, each time two
# paid runs that found nothing (the review, fix round of 1 Dec 2026). Each reading in a row that ends with the archive
# unsearchable now doubles the days backfill leaves the kind alone: 1, 2, 4, 8, up to the 30 a kind read once waits.

@pytest.mark.parametrize("failed, days", [(1, 1), (2, 2), (3, 4), (4, 8), (5, 16), (6, 30), (9, 30)])
def test_backfill_leaves_a_kind_whose_archive_couldnt_be_searched_alone_twice_as_long_each_time(priority, failed,
                                                                                               days):
    entry = entry_for(parse_query(TEAPOT), had=1)
    for _ in range(failed):
        entry.finish(NOW, found=0, failed=True, note="the archive couldn't be searched")
    assert entry.failed_reads == failed
    queue = Queue(entries=[entry])
    assert backfill_due(queue, NOW + timedelta(days=days, hours=-1)).key != entry.key
    assert backfill_due(queue, NOW + timedelta(days=days, hours=1)).key == entry.key


def test_readings_that_find_the_archive_unsearchable_are_counted_in_a_row_until_one_reads(tmp_path, priority):
    google, guard = FakeGoogle(), FakeGuard(yes=True)

    def a_run(at, fake, name):
        run_job(bucket(google), the_library(tmp_path), archive(tmp_path / name, fake), gemini(FakeGemini()),
                now=lambda: at, clock=Ticks(), work_dir=tmp_path / f"work-{name}", guard=guard)

    def backfill_at(at):
        due = backfill_due(the_queue(google), at)
        QueueStore(bucket(google)).change(lambda queue: queue.add(due) and None)
        return due

    queued(google, TEAPOT)
    for n in range(config.ON_DEMAND_MAX_TRIES):  # a visitor's request, its archive down: 3 tries an hour apart
        a_run(NOW + timedelta(minutes=61 * n), FakeArchive(down=True), f"visitor{n}")
    [record] = the_queue(google).entries
    done = datetime.fromisoformat(record.done_at)
    assert record.failed_reads == 1 and record.read_again_after == (done + timedelta(days=1)).isoformat()
    assert backfill_at(done + timedelta(days=1, hours=1)).key == record.key  # first in backfill's order
    for n in range(config.ON_DEMAND_BACKFILL_TRIES):
        a_run(done + timedelta(days=1, hours=1, minutes=61 * n), FakeArchive(down=True), f"backfill{n}")
    record = the_queue(google).find(record.key)
    done = datetime.fromisoformat(record.done_at)
    assert record.status == "done" and record.failed_reads == 2
    assert backfill_due(the_queue(google), done + timedelta(days=1, hours=1)).key != record.key
    assert backfill_at(done + timedelta(days=2, hours=1)).key == record.key
    a_run(done + timedelta(days=2, hours=1), FakeArchive(), "answers")
    record = the_queue(google).find(record.key)
    assert record.status == "done" and record.found == 3 and record.failed_reads == 0


def many_teapots(monkeypatch, more: int) -> tuple[str, ...]:
    """`more` made-up teapot threads besides the three, in the kind's two communities."""
    from engine.tests import on_demand_fakes

    for n in range(4, 4 + more):
        monkeypatch.setitem(on_demand_fakes.TEAPOT_THREADS, f"1tea{n:03d}", (
            "tea" if n % 2 else "BuyItForLife", f"Teapot number {n} worth it?",
            [(f"t{n}a", f"My Brown Betty teapot has lasted {n} years.", "Brown Betty teapot")]))
    return tuple(on_demand_fakes.TEAPOT_THREADS)


def test_a_priority_kind_read_baked_and_read_again_retires_once_its_reads_and_the_librarys_threads_reach_8(
        tmp_path, monkeypatch):
    # Fix round (1 Dec 2026, the review's visitors-d5 finding 2): a priority kind was queued with had=0, and queued
    # again its count went back to 0, so it was retired only if one read found 8: the 58 kinds came back every month,
    # ahead of the plan's list. Now it is queued again with what its record shows: read (6 threads), baked into the
    # library by a deploy, read again (the 7 the library hasn't got): 13, and it is left alone.
    from engine.on_demand import forget_baked, write_threads

    every = many_teapots(monkeypatch, 10)
    path = tmp_path / "priority.json"
    path.write_text(json.dumps({"about": "made up", "kinds": [{"kind": "teapot", "needs": []}]}), encoding="utf-8")
    monkeypatch.setattr(on_demand, "PRIORITY_PATH", path)
    on_demand._priority_entries.cache_clear()
    google, library = FakeGoogle(), the_library(tmp_path)
    QueueStore(bucket(google)).change(lambda queue: with_candidates(queue, [], NOW.date().isoformat()) and None)
    queued_with = []
    for n, (days, available) in enumerate([(0, every[:6]), (31, every)]):
        at = NOW + timedelta(days=days)
        due = backfill_due(the_queue(google), at)
        assert due is not None and due.product_type == "teapot"
        queued_with.append(due.had)
        QueueStore(bucket(google)).change(lambda queue, due=due: queue.add(due) and None)
        run_job(bucket(google), library, archive(tmp_path / f"archive{n}", FakeArchive(threads=available)),
                gemini(FakeGemini()), now=lambda at=at: at, clock=Ticks(), work_dir=tmp_path / f"work{n}",
                guard=FakeGuard(yes=True))
        write_threads(the_bundle(google), library, {})  # the deploy: pull-bucket, then the bundle lets go of them
        forget_baked(bucket(google), library)
    [teapot] = the_queue(google).entries
    assert queued_with == [0, 6] and (teapot.had, teapot.found) == (6, 7)
    assert len(list((library / "threads").glob("1tea*.json"))) == 13
    assert backfill_due(the_queue(google), NOW + timedelta(days=62)) is None
    on_demand._priority_entries.cache_clear()


def test_a_priority_kind_starts_from_the_threads_the_precheck_counted_and_is_left_alone_at_8(priority):
    # The pre-check lists the kinds its daily plan finds thin with the library's own threads about each
    # (own_threads_available): a priority kind starts from that count, and one with 8 or more is left alone.
    listed = Entry.waiting_for(parse_query("electric kettle"), had=5, backfill=True)
    due = backfill_due(with_candidates(Queue(), [listed]), NOW)
    assert (due.product_type, due.needs, due.had) == ("electric kettle", ["quiet"], 5)  # the priority list's entry
    listed.had = 8
    due = backfill_due(with_candidates(Queue(), [listed]), NOW)
    assert (due.product_type, due.had) == ("toaster", 0)


def test_a_done_kind_queued_again_by_backfill_keeps_its_records_threads_and_a_visitors_request_the_baked_count():
    # Fix round (1 Dec 2026): queued again by backfill, a done kind keeps the larger of the new entry's count and its
    # record's own threads plus what its reading found. A visitor's request queued again keeps the library's baked
    # count only: the job adds the bundle's threads to it itself, so its record's found would be counted twice.
    queue = Queue()
    record = Entry.waiting_for(parse_query(TEAPOT), had=2, backfill=True)
    record.finish(NOW - timedelta(days=31), found=4)
    queue.entries.append(record)
    assert queue.add(Entry.waiting_for(parse_query(TEAPOT), had=0, backfill=True)) is record
    assert (record.status, record.had) == ("waiting", 6)
    record.finish(NOW - timedelta(days=31), found=1)
    queue.add(Entry.waiting_for(parse_query(TEAPOT), had=9, backfill=True))
    assert record.had == 9
    record.finish(NOW - timedelta(days=31), found=3)
    queue.add(entry_for(parse_query(TEAPOT), had=4))
    assert (record.had, record.backfill, record.asked) == (4, False, True)


def test_the_priority_list_holds_kind_names_and_need_words_only_and_each_is_read_as_its_own_kind():
    on_demand._priority_entries.cache_clear()
    data = json.loads((REPO / "engine" / "data" / "backfill_priority.json").read_text(encoding="utf-8"))
    assert set(data) == {"about", "kinds"} and len(data["kinds"]) >= 50
    for item in data["kinds"]:
        assert set(item) == {"kind", "needs"} and len(item["needs"]) <= config.ON_DEMAND_NEED_WORDS
        assert all(isinstance(word, str) and word.islower() and " " not in word for word in item["needs"])
    entries = on_demand.priority_candidates()
    assert [e.product_type for e in entries] == [item["kind"] for item in data["kinds"]]
    for entry, item in zip(entries, data["kinds"]):
        assert entry.backfill and entry.needs == item["needs"] and entry.status == "waiting"
        query = parse_query(item["kind"], model=None)
        assert query.status == "ok" and query.product_type == item["kind"]  # module 1's rules read it as its own kind
        assert entry.category == query.category and entry.subreddits == list(query.subreddits)


# --- 4. A busy archive: one more try for backfill, politely ---

def queue_backfill_teapot(google) -> Entry:
    entry = Entry.waiting_for(parse_query(TEAPOT), had=0, backfill=True)
    QueueStore(bucket(google)).change(lambda queue: queue.add(entry) and None)
    return entry


def test_a_backfill_read_cut_short_by_a_busy_archive_is_tried_once_more_an_hour_later_asking_the_guard_again(
        tmp_path, monkeypatch):
    every = more_teapots(monkeypatch)
    google, guard = FakeGoogle(), FakeGuard(yes=True)
    queue_backfill_teapot(google)
    run_job(bucket(google), the_library(tmp_path), archive(tmp_path, SearchesFail(threads=every)),
            gemini(FakeGemini()), now=lambda: NOW, clock=Ticks(), work_dir=tmp_path / "work", guard=guard)
    [entry] = the_queue(google).entries
    assert entry.status == "waiting" and entry.backfill and entry.tries == 1 and entry.read_at is None
    assert sorted(the_bundle(google).threads) == ["1tea001", "1tea003"]  # what the first try read is kept
    # Within the hour nothing is read; an hour later the guard is asked again and the rest is read.
    soon = run_job(bucket(google), the_library(tmp_path), archive(tmp_path, FakeArchive(threads=every)),
                   gemini(FakeGemini()), now=lambda: NOW + timedelta(minutes=30), clock=Ticks(),
                   work_dir=tmp_path / "work2", guard=guard)
    assert soon.threads_read == 0 and len(guard.asked) == 1
    later = run_job(bucket(google), the_library(tmp_path), archive(tmp_path, FakeArchive(threads=every)),
                    gemini(FakeGemini()), now=lambda: NOW + timedelta(minutes=61), clock=Ticks(),
                    work_dir=tmp_path / "work3", guard=guard)
    assert len(guard.asked) == 2 and later.threads_read > 0
    [entry] = the_queue(google).entries
    assert entry.status == "done" and entry.found == len(the_bundle(google).threads) > 2


def test_a_backfill_cut_short_twice_is_closed_with_what_it_has(tmp_path, monkeypatch):
    every = more_teapots(monkeypatch)
    google, guard = FakeGoogle(), FakeGuard(yes=True)
    queue_backfill_teapot(google)
    for n, minutes in enumerate((0, 61)):
        run_job(bucket(google), the_library(tmp_path), archive(tmp_path / f"a{n}", SearchesFail(threads=every)),
                gemini(FakeGemini()), now=lambda: NOW + timedelta(minutes=minutes), clock=Ticks(),
                work_dir=tmp_path / f"work{n}", guard=guard)
    [entry] = the_queue(google).entries
    assert entry.status == "done" and entry.tries == config.ON_DEMAND_BACKFILL_TRIES == 2
    assert entry.found == 2


def test_an_archive_that_cant_be_searched_gives_a_backfill_one_more_try(tmp_path):
    google, guard = FakeGoogle(), FakeGuard(yes=True)
    queue_backfill_teapot(google)
    run_job(bucket(google), the_library(tmp_path), archive(tmp_path, FakeArchive(down=True)), gemini(FakeGemini()),
            now=lambda: NOW, clock=Ticks(), work_dir=tmp_path / "work", guard=guard)
    [entry] = the_queue(google).entries
    assert entry.status == "waiting" and entry.tries == 1
    run_job(bucket(google), the_library(tmp_path), archive(tmp_path / "b", FakeArchive(down=True)),
            gemini(FakeGemini()), now=lambda: NOW + timedelta(minutes=61), clock=Ticks(), work_dir=tmp_path / "work2",
            guard=guard)
    [entry] = the_queue(google).entries
    assert entry.status == "done" and entry.note == "the archive couldn't be searched"


# A backfill read that is refused or stopped before it begins (the guard's no, backfill's own limits, its type taken)
# was taken off the queue, whatever it was: a visitor's done record that backfill had queued again was deleted with it,
# and a second try's no deleted the record of what the first try read (the review's critic finding 1, fix round, 1 Dec
# 2026). Now backfill only takes off what it created.

def a_refused_backfill_of_a_visitors_kind(tmp_path, monkeypatch, guard, calls_meanwhile: int | None = None):
    """A visitor's teapot record (1 thread in the library, 4 read, 31 days ago) that backfill queues again, as the
    site's hourly look does; then a run with `guard`, after a visitor's read spent `calls_meanwhile` of the day's
    Gemini calls (if given). Returns (the record before, the queue after)."""
    path = tmp_path / "priority.json"
    path.write_text(json.dumps({"about": "made up", "kinds": [{"kind": "electric kettle", "needs": ["quiet"]}]}),
                    encoding="utf-8")
    monkeypatch.setattr(on_demand, "PRIORITY_PATH", path)
    on_demand._priority_entries.cache_clear()
    google = FakeGoogle()
    teapot = visitors_kind(TEAPOT, had=1, found=4, days_ago=31)

    def setup(queue: Queue):
        with_candidates(queue, [made_up("made-up thing")])
        queue.usage_now(NOW)
        queue.usage["gemini_calls"] = 0 if calls_meanwhile is None else 100
        queue.entries.append(Entry.from_json(teapot.as_json()))

    QueueStore(bucket(google)).change(lambda queue: setup(queue) and None)
    due = backfill_due(the_queue(google), NOW)
    assert due.key == teapot.key  # the visitor's kind, first in backfill's order
    QueueStore(bucket(google)).change(lambda queue: queue.add(due) and None)
    if calls_meanwhile is not None:
        QueueStore(bucket(google)).change(lambda queue: queue.usage.update(gemini_calls=calls_meanwhile) and None)
    run_job(bucket(google), the_library(tmp_path), archive(tmp_path, FakeArchive()), gemini(FakeGemini()),
            now=lambda: NOW, clock=Ticks(), work_dir=tmp_path / "work", guard=guard)
    after = the_queue(google)
    on_demand._priority_entries.cache_clear()
    return teapot, after


@pytest.mark.parametrize("guard, calls", [(FakeGuard(yes=False), None), (FakeGuard(yes=False, failed=True), None),
                                          (FakeGuard(yes=True), 130)])
def test_a_refused_backfill_puts_back_the_visitors_done_record_it_had_queued_again(tmp_path, monkeypatch, guard,
                                                                                    calls):
    # The guard's no, a guard that can't read Cloud Monitoring, or the day's Gemini calls spent by a visitor's read
    # between the hourly look and the run (backfill's own limit, "gemini").
    teapot, after = a_refused_backfill_of_a_visitors_kind(tmp_path, monkeypatch, guard, calls)
    record = after.find(teapot.key)
    assert record is not None and record.as_json() == teapot.as_json()  # done, asked, had 1, found 4, its done_at
    assert after.backfill_resting_why == ("gemini" if calls else "guard")
    later = backfill_due(after, NOW + timedelta(days=2))  # past backfill's rest: still first in its order
    assert later.key == teapot.key and later.had == 5


def test_a_backfill_with_the_guards_yes_still_reads_the_visitors_kind(tmp_path, monkeypatch):
    teapot, after = a_refused_backfill_of_a_visitors_kind(tmp_path, monkeypatch, FakeGuard(yes=True))
    record = after.find(teapot.key)
    assert record.status == "done" and record.asked and record.backfill and record.found == 3
    assert record.done_at == NOW.isoformat()


def test_a_refused_second_try_keeps_a_done_record_of_what_the_first_try_read(tmp_path, monkeypatch):
    # Job 5: a backfill cut short by a busy archive keeps its first try's threads and waits an hour; the guard says
    # no to its second try. Its record stays, done with those threads, so the 30-day rule still holds the kind back.
    every = more_teapots(monkeypatch)
    google = FakeGoogle()
    queue_backfill_teapot(google)
    run_job(bucket(google), the_library(tmp_path), archive(tmp_path, SearchesFail(threads=every)),
            gemini(FakeGemini()), now=lambda: NOW, clock=Ticks(), work_dir=tmp_path / "w1", guard=FakeGuard(yes=True))
    run_job(bucket(google), the_library(tmp_path), archive(tmp_path / "b", FakeArchive(threads=every)),
            gemini(FakeGemini()), now=lambda: NOW + timedelta(minutes=61), clock=Ticks(), work_dir=tmp_path / "w2",
            guard=FakeGuard(yes=False))
    after = the_queue(google)
    [record] = after.entries
    assert record.status == "done" and record.backfill and record.found == 2 == len(the_bundle(google).threads)
    assert after.backfill_resting_why == "guard"
    with_candidates(after, [Entry.waiting_for(parse_query(TEAPOT), had=0, backfill=True)])
    monkeypatch.setattr(on_demand, "PRIORITY_PATH", tmp_path / "none.json")  # no priority list: the plan's only
    on_demand._priority_entries.cache_clear()
    assert backfill_due(after, NOW + timedelta(days=2)) is None  # read 2 days ago: not again for 30 days
    on_demand._priority_entries.cache_clear()


# Records queued again before a deploy (the second fix round of 1 Dec 2026, the re-review's records findings 1 and 2):
# with no deploy in the 31 days between two reads of a kind, the first read's threads are still in the bundle under its
# key when backfill queues it again, and its record's had counts them already. They counted again as found, and a
# refused second try that read nothing closed a visitor's record with them, where it should have been put back.

def priority_teapot(tmp_path, monkeypatch, kinds=({"kind": "teapot", "needs": []},)):
    path = tmp_path / "priority.json"
    path.write_text(json.dumps({"about": "made up", "kinds": list(kinds)}), encoding="utf-8")
    monkeypatch.setattr(on_demand, "PRIORITY_PATH", path)
    on_demand._priority_entries.cache_clear()
    monkeypatch.setattr(on_demand, "_priority_entries", on_demand._priority_entries)  # cleared again after the test


def test_a_kind_queued_again_before_a_deploy_counts_as_found_only_the_threads_read_since(tmp_path, monkeypatch):
    from engine.tests import on_demand_fakes

    for n in (4, 5):  # five teapot threads in the archive in all
        monkeypatch.setitem(on_demand_fakes.TEAPOT_THREADS, f"1tea00{n}", ("tea", f"Teapot number {n} worth it?", [
            (f"t{n}a", f"My Brown Betty teapot has lasted {n} years.", "Brown Betty teapot")]))
    every = tuple(on_demand_fakes.TEAPOT_THREADS)
    priority_teapot(tmp_path, monkeypatch)
    google = FakeGoogle()
    QueueStore(bucket(google)).change(lambda queue: with_candidates(queue, []) and None)
    for n, (days, available) in enumerate(((0, every[:3]), (31, every))):
        at = NOW + timedelta(days=days)
        due = backfill_due(the_queue(google), at)
        assert due is not None and due.product_type == "teapot"
        QueueStore(bucket(google)).change(lambda queue, due=due: queue.add(due) and None)
        run_job(bucket(google), the_library(tmp_path), archive(tmp_path / f"a{n}", FakeArchive(threads=available)),
                gemini(FakeGemini()), now=lambda at=at: at, clock=Ticks(), work_dir=tmp_path / f"w{n}",
                guard=FakeGuard(yes=True))
    [record] = the_queue(google).entries
    assert len(the_bundle(google).threads) == 5  # the first read's 3, no deploy since, and 2 new
    assert (record.had, record.found) == (3, 2)  # 3 and 5 before: 8 shown for 5 threads, and the kind retired
    assert on_demand.threads_shown(the_queue(google))[("kitchen", "teapot")] == 5
    again = backfill_due(the_queue(google), NOW + timedelta(days=62))
    assert again is not None and again.product_type == "teapot" and again.had == 5  # still under 8: read again


def test_a_kind_queued_again_that_finds_nothing_new_closes_as_read_with_none_found(tmp_path, monkeypatch):
    priority_teapot(tmp_path, monkeypatch)
    google = FakeGoogle()
    QueueStore(bucket(google)).change(lambda queue: with_candidates(queue, []) and None)
    for n, days in enumerate((0, 31)):  # the same 3 threads both times: nothing new the second
        at = NOW + timedelta(days=days)
        QueueStore(bucket(google)).change(lambda queue, at=at: queue.add(backfill_due(queue, at)) and None)
        run_job(bucket(google), the_library(tmp_path), archive(tmp_path / f"a{n}", FakeArchive()),
                gemini(FakeGemini()), now=lambda at=at: at, clock=Ticks(), work_dir=tmp_path / f"w{n}",
                guard=FakeGuard(yes=True))
    [record] = the_queue(google).entries
    assert (record.status, record.had, record.found, record.failed_reads) == ("done", 3, 0, 0)
    assert record.note == "no new threads in the archive"


def test_a_refused_second_try_that_read_nothing_puts_back_the_visitors_record_exactly(tmp_path, monkeypatch):
    priority_teapot(tmp_path, monkeypatch, kinds=())
    google = FakeGoogle()
    queued(google, TEAPOT)
    run_job(bucket(google), the_library(tmp_path), archive(tmp_path / "a0", FakeArchive()), gemini(FakeGemini()),
            now=lambda: NOW, clock=Ticks(), work_dir=tmp_path / "w0")
    [visit] = the_queue(google).entries
    original = visit.as_json()
    assert (visit.status, visit.had, visit.found) == ("done", 0, 3) and len(the_bundle(google).threads) == 3
    at = NOW + timedelta(days=31)  # no deploy since: the visitor's 3 threads are still in the bundle
    QueueStore(bucket(google)).change(lambda queue: with_candidates(queue, []) and None)
    due = backfill_due(the_queue(google), at)
    assert due.key == visit.key and due.had == 3
    QueueStore(bucket(google)).change(lambda queue: queue.add(due) and None)
    run_job(bucket(google), the_library(tmp_path), archive(tmp_path / "a1", FakeArchive(down=True)),
            gemini(FakeGemini()), now=lambda: at, clock=Ticks(), work_dir=tmp_path / "w1", guard=FakeGuard(yes=True))
    assert the_queue(google).entries[0].tries == 1  # the archive couldn't be searched: nothing read
    run_job(bucket(google), the_library(tmp_path), archive(tmp_path / "a2", FakeArchive()), gemini(FakeGemini()),
            now=lambda: at + timedelta(minutes=61), clock=Ticks(), work_dir=tmp_path / "w2",
            guard=FakeGuard(yes=False))
    [record] = the_queue(google).entries
    # It was closed with the visitor's 3 old threads as this backfill's: had 3, found 3, shown 6 for 3 threads.
    assert record.as_json() == original


def a_busy_gemini_cut_short_backfill(tmp_path, monkeypatch, google, moment, fake):
    """A backfill of teapots whose first try, at NOW, meets a busy archive (only r/tea's searches answer) and a busy
    Gemini: its 2 threads read wait for Gemini, and it waits an hour for its next try."""
    every = more_teapots(monkeypatch)
    QueueStore(bucket(google)).change(lambda queue: queue.add(Entry.waiting_for(parse_query(TEAPOT), had=0,
                                                                                 backfill=True)) and None)
    a_run_with(tmp_path, google, moment, fake, SearchesFail(threads=every), "first", FakeGuard(yes=True))
    [entry] = the_queue(google).entries
    assert entry.status == "waiting" and entry.tries == 1 and entry.read_at is None
    assert sorted(the_bundle(google).threads) == ["1tea001", "1tea003"]
    assert all(item.extraction is None for item in the_bundle(google).threads.values())
    return every


def a_run_with(tmp_path, google, moment, fake, fake_archive, name, guard):
    client = GeminiClient(key="test-key", model="gemini-test", fetch=fake, sleep=lambda s: None, min_interval=0,
                          timeout=config.ON_DEMAND_GEMINI_TIMEOUT_SECONDS,
                          busy_pauses=config.ON_DEMAND_GEMINI_BUSY_PAUSES)
    return run_job(bucket(google), the_library(tmp_path), archive(tmp_path / name, fake_archive), client,
                   now=lambda: moment["now"], clock=Ticks(), work_dir=tmp_path / name, guard=guard)


def test_a_refused_second_try_whose_threads_wait_for_gemini_keeps_its_record_until_they_are_extracted(tmp_path,
                                                                                                    monkeypatch):
    # The critic's finding 2: the record was closed with found 2 while its 2 threads still waited for Gemini. With
    # nothing waiting, every later run stopped before its Gemini step ("nothing waits") and the site started none for
    # them; let go later, the record still counted them.
    google, moment = FakeGoogle(), {"now": NOW}
    fake = BusyUntil(moment, NOW + timedelta(minutes=70))
    every = a_busy_gemini_cut_short_backfill(tmp_path, monkeypatch, google, moment, fake)
    moment["now"] = NOW + timedelta(minutes=61)  # its next try: Gemini still busy, and the guard says no
    a_run_with(tmp_path, google, moment, fake, FakeArchive(threads=every), "second", FakeGuard(yes=False))
    [entry], queue = the_queue(google).entries, the_queue(google)
    assert entry.status == "waiting" and entry.read_at == moment["now"].isoformat()  # read: it waits for Gemini
    # Third fix round (1 Dec 2026, the coordinator's call on open item 1): an extraction asks the free-tier guard as
    # reading does, so while backfill rests for the guard its threads wait, and they aren't counted as waiting for a
    # run (2 before), nor extracted at 91 minutes (they were, with the guard saying no).
    assert queue.gemini_waiting == 0 and queue.backfill_resting_why == "guard"
    moment["now"] = NOW + timedelta(minutes=91)  # Gemini's rest after its second busy run is over, and it answers
    held = a_run_with(tmp_path, google, moment, fake, FakeArchive(threads=every), "third", FakeGuard(yes=False))
    [entry] = the_queue(google).entries
    assert held.extracted == 0 and entry.status == "waiting"  # its record kept while they wait
    # Backfill's rest over, the guard says yes: they are extracted, and the record closed with them.
    moment["now"] = NOW + timedelta(minutes=62, hours=config.ON_DEMAND_GUARD_BACKFILL_REST_HOURS)
    later = a_run_with(tmp_path, google, moment, fake, FakeArchive(threads=every), "fourth", FakeGuard(yes=True))
    [entry] = the_queue(google).entries
    assert later.extracted == 2 and entry.status == "done" and entry.found == 2
    assert entry.note == "2 threads read and extracted"


def test_a_last_try_that_cant_search_the_archive_waits_while_its_earlier_threads_wait_for_gemini(tmp_path,
                                                                                               monkeypatch):
    # The same for a request closed by its own reading: the archive couldn't be searched at its last try (a
    # backfill's second), closing it with found 0 while the 2 threads of its first try waited for Gemini.
    google, moment = FakeGoogle(), {"now": NOW}
    fake = BusyUntil(moment, NOW + timedelta(minutes=70))
    every = a_busy_gemini_cut_short_backfill(tmp_path, monkeypatch, google, moment, fake)
    moment["now"] = NOW + timedelta(minutes=61)
    a_run_with(tmp_path, google, moment, fake, FakeArchive(threads=every, down=True), "second", FakeGuard(yes=True))
    [entry] = the_queue(google).entries
    assert entry.status == "waiting" and entry.tries == 2 and entry.read_at == moment["now"].isoformat()
    moment["now"] = NOW + timedelta(minutes=91)
    later = a_run_with(tmp_path, google, moment, fake, FakeArchive(threads=every), "third", FakeGuard(yes=True))
    [entry] = the_queue(google).entries
    assert later.extracted == 2 and entry.status == "done" and entry.found == 2


def test_a_refused_backfill_it_created_is_still_taken_off_the_queue(tmp_path):
    google = FakeGoogle()
    queue_backfill_teapot(google)
    run_job(bucket(google), the_library(tmp_path), archive(tmp_path, FakeArchive()), gemini(FakeGemini()),
            now=lambda: NOW, clock=Ticks(), work_dir=tmp_path / "work", guard=FakeGuard(yes=False))
    assert the_queue(google).entries == []


def test_the_site_never_starts_the_job_for_a_request_only_waiting_for_its_next_try(tmp_path):
    # Each start is a paid run of at least a minute: a request waiting for its try an hour later has nothing to read
    # yet.
    google = FakeGoogle()
    ticks = Ticks()
    entry = Entry.waiting_for(parse_query(TEAPOT), had=0, backfill=True)
    entry.tries, entry.tried_at = 1, (NOW - timedelta(minutes=10)).isoformat()
    QueueStore(bucket(google)).change(lambda queue: queue.add(entry) and None)
    moment = {"now": NOW}
    site = SiteReader(bucket(google), tmp_path / "site", job=JobStarter(JOB, bucket(google), request=google),
                      clock=ticks, now=lambda: moment["now"])
    site.on_ping()
    assert not [url for url in google.asked("POST") if url.endswith(":run")]
    moment["now"] = NOW + timedelta(minutes=51)  # its try is due
    ticks.now += config.ON_DEMAND_START_EVERY_SECONDS
    site.on_ping()
    assert [url for url in google.asked("POST") if url.endswith(":run")]


class SlowSearchesFail(SearchesFail):
    """A busy archive (most searches fail) whose threads take `per_thread` seconds each to read, on the job's clock."""

    def __init__(self, ticks, per_thread, **kwargs):
        super().__init__(**kwargs)
        self.ticks, self.per_thread = ticks, per_thread

    def __call__(self, url, headers):
        if "/comments/tree" in url:
            self.ticks.now += self.per_thread
        return super().__call__(url, headers)


def runs_started(google) -> int:
    return len([url for url in google.asked("POST") if url.endswith(":run")])


def test_threads_a_cut_short_try_left_waiting_for_gemini_start_the_job_at_the_next_ping(tmp_path, monkeypatch):
    # The review's free-tier finding 2 (fix round, 1 Dec 2026): a visitor's try cut short by a busy archive, its threads
    # read so slowly that the run's time was up before Gemini saw them. The request waits an hour for its next try, but
    # its threads wait only for Gemini: the job counts them as it lets go of the queue, and the site starts it at its
    # next ping. Once nothing waits for Gemini, the request starts no run until its try is due.
    every = more_teapots(monkeypatch)
    google, ticks = FakeGoogle(), Ticks()
    queued(google, TEAPOT)
    first = run_job(bucket(google), the_library(tmp_path),
                    archive(tmp_path / "a", SlowSearchesFail(ticks, 1_100, threads=every)), gemini(FakeGemini()),
                    now=lambda: NOW, clock=ticks, work_dir=tmp_path / "w1")
    [entry] = the_queue(google).entries
    waiting = [item for item in the_bundle(google).threads.values() if item.extraction is None]
    assert entry.status == "waiting" and entry.read_at is None and entry.tries == 1 and len(waiting) == 2
    assert any(note.startswith("This run's time is nearly up") for note in first.notes)
    assert the_queue(google).gemini_waiting == 2
    assert "2 of them waiting for Gemini." in on_demand.status_text(the_queue(google), NOW)
    moment, site_ticks = {"now": NOW + timedelta(minutes=5)}, Ticks()
    site = SiteReader(bucket(google), tmp_path / "site", job=JobStarter(JOB, bucket(google), request=google),
                      clock=site_ticks, now=lambda: moment["now"])
    site.on_ping()
    assert runs_started(google) == 1
    later = run_job(bucket(google), the_library(tmp_path), archive(tmp_path / "b", FakeArchive(threads=every)),
                    gemini(FakeGemini()), now=lambda: moment["now"], clock=Ticks(), work_dir=tmp_path / "w2")
    assert later.extracted == 2 and later.threads_read == 0 and the_queue(google).gemini_waiting == 0
    moment["now"] = NOW + timedelta(minutes=30)
    site_ticks.now += config.ON_DEMAND_START_EVERY_SECONDS
    site.on_ping()
    assert runs_started(google) == 1  # nothing for Gemini, and the request's try not due: no paid run for it
    moment["now"] = NOW + timedelta(minutes=61)
    site_ticks.now += config.ON_DEMAND_START_EVERY_SECONDS
    site.on_ping()
    assert runs_started(google) == 2


def test_threads_waiting_for_gemini_start_no_run_while_gemini_rests(tmp_path):
    google, ticks = FakeGoogle(), Ticks()
    entry = Entry.waiting_for(parse_query(TEAPOT), had=0)
    entry.tries, entry.tried_at = 1, (NOW - timedelta(minutes=10)).isoformat()

    def setup(queue: Queue):
        queue.add(entry)
        queue.gemini_waiting, queue.gemini_busy_until = 2, (NOW + timedelta(minutes=5)).isoformat()

    QueueStore(bucket(google)).change(lambda queue: setup(queue) and None)
    moment = {"now": NOW}
    site = SiteReader(bucket(google), tmp_path / "site", job=JobStarter(JOB, bucket(google), request=google),
                      clock=ticks, now=lambda: moment["now"])
    site.on_ping()
    assert runs_started(google) == 0
    moment["now"] = NOW + timedelta(minutes=5)  # Gemini's rest is over
    ticks.now += config.ON_DEMAND_START_EVERY_SECONDS
    site.on_ping()
    assert runs_started(google) == 1


# The archive part of a read had no limit of its own (the builder's open item, fix round of 1 Dec 2026): a read starts
# up to 15 minutes into a run, and a busy Arctic Shift could keep it searching and reading until Cloud Run stops the
# task at 45 minutes, its seconds uncounted and the queue held. Now no search or thread's read starts that could end
# past the run's limit at the worst one can take, and the read is cut short and tried again later, keeping what it read.

class BusyArchive(PacedArchive):
    """Arctic Shift busy, on the job's clock: with `failing`, two in three searches fail after that many seconds each (a
    busy archive's answers trickling in until they time out); each thread's read takes `reading` seconds; the rest at
    November's pace."""

    def __init__(self, posts, ticks, failing: float = 0, reading: float = 31):
        super().__init__(posts, ticks)
        self.failing, self.reading, self.searches = failing, reading, 0

    def __call__(self, url, headers):
        if "/posts/search" in url and self.failing:
            self.searches += 1
            if self.searches % 3:
                self.ticks.now += self.failing
                return 522, b"Cloudflare: the origin didn't answer"
        if "/comments/tree" in url:
            self.ticks.now += self.reading - 31  # PacedArchive adds its own 31
        return super().__call__(url, headers)


def a_busy_read(tmp_path, google, fake, ticks, name):
    return run_job(bucket(google), the_library(tmp_path), archive(tmp_path / name, fake), gemini(FakeGemini()),
                   now=lambda: NOW, clock=ticks, work_dir=tmp_path / f"work-{name}")


def test_slow_failed_searches_stop_at_the_runs_limit_and_the_read_is_tried_again_an_hour_later(tmp_path):
    # The worst one archive call can take: the client's 10-second pace, its 60-second timeout, its 30-second pause when
    # busy and its timeout again. A search is counted at two calls, as before; a thread's read at four since the second
    # fix round of 1 Dec 2026 (two until then, so a read allowed at 2,079 seconds could end past 45 minutes).
    from engine.arctic_shift import RETRY_PAUSE, ArcticShiftClient

    assert ArcticShiftClient(cache_dir=tmp_path / "pace").min_interval == 10 and RETRY_PAUSE == 30
    assert on_demand.worst_archive_seconds() == 10 + 60 + 30 + 60 == 160
    assert on_demand.worst_archive_seconds(on_demand.SEARCH_COUNTED_CALLS) == 2 * 160 == 320
    assert on_demand.worst_archive_seconds(on_demand.archive_thread_calls()) == 4 * 160 == 640
    ticks, google = Ticks(), FakeGoogle()
    queued(google, "blush")
    report = a_busy_read(tmp_path, google, BusyArchive(crowded_blush_world(), ticks, failing=300), ticks, "busy")
    assert report.seconds <= config.ON_DEMAND_RUN_LIMIT_SECONDS  # 58.8 minutes before the fix round
    assert "This run's time for the archive is up: blush is tried again later." in report.notes
    [entry] = the_queue(google).entries
    assert entry.status == "waiting" and entry.tries == 1 and entry.read_at is None
    later = run_job(bucket(google), the_library(tmp_path), archive(tmp_path / "calm", MakeupArchive(
        crowded_blush_world())), gemini(FakeGemini()), now=lambda: NOW + timedelta(minutes=61), clock=Ticks(),
                    work_dir=tmp_path / "work-calm")
    [entry] = the_queue(google).entries
    assert later.threads_read == 8 and entry.status == "done" and entry.found == 8


def test_slow_thread_reads_stop_at_the_runs_limit_and_the_read_keeps_what_it_read_for_its_next_try(tmp_path):
    ticks, google = Ticks(), FakeGoogle()
    queued(google, "blush")
    report = a_busy_read(tmp_path, google, BusyArchive(crowded_blush_world(), ticks, reading=300), ticks, "busy")
    assert report.seconds <= config.ON_DEMAND_RUN_LIMIT_SECONDS  # 47.2 minutes before the fix round
    # 5 threads read: a thread's read counts at its worst four calls since the second fix round of 1 Dec 2026, so the
    # last one starts by 1,760 seconds (6 until then, the last starting by 2,080 at two calls).
    assert report.threads_read == 5 and len(the_bundle(google).threads) == 5
    assert "This run's time for the archive is up: blush is tried again later." in report.notes
    [entry] = the_queue(google).entries
    assert entry.status == "waiting" and entry.tries == 1 and entry.read_at is None


def a_slow_busy_archive(tmp_path, clock: list[float], collapsed: int = 600):
    """A real Arctic Shift client over a made-up archive on `clock` (seconds of the run), every call answered after its
    whole 60-second timeout and "busy" (429) once before its answer; a thread whose tree leaves `collapsed` comments
    collapsed, asked for by id in batches of 500. The client and the archive's requests (seconds, kind)."""
    from engine.arctic_shift import ArcticShiftClient

    asked, requests = {}, []

    def comment(cid):
        return {"id": cid, "parent_id": "t3_1slow01", "link_id": "t3_1slow01", "author": "made_up", "score": 1,
                "body": "Made-up words.", "created_utc": 1.7e9, "permalink": f"/r/tea/comments/1slow01/x/{cid}/"}

    def fetch(url, headers):
        clock[0] += 60
        kind = url.split("/api/")[1].split("?")[0]
        asked[url] = asked.get(url, 0) + 1
        requests.append((clock[0], kind))
        if asked[url] == 1:
            return 429, json.dumps({"error": "made-up: slow down"}).encode()
        if kind == "posts/search":
            data = []
        elif kind == "posts/ids":
            data = [{"id": "1slow01", "title": "Made-up teapot question", "selftext": "", "author": "made_up_op",
                     "created_utc": 1.7e9, "score": 5, "num_comments": collapsed + 1, "subreddit": "tea",
                     "permalink": "/r/tea/comments/1slow01/x/"}]
        elif kind == "comments/tree":
            data = [{"kind": "t1", "data": comment("c1") | {"replies": ""}},
                    {"kind": "more", "data": {"children": [f"m{n}" for n in range(collapsed)]}}]
        else:
            data = [comment(cid) for cid in url.split("ids=")[1].split("&")[0].replace("%2C", ",").split(",")]
        return 200, json.dumps({"data": data}).encode()

    def sleep(seconds):
        clock[0] += seconds

    client = ArcticShiftClient(cache_dir=tmp_path / "cache", fetch=fetch, sleep=sleep,
                               clock=lambda: NOW + timedelta(seconds=clock[0]))
    return client, requests


def test_a_threads_read_counts_at_its_worst_four_calls_so_one_allowed_ends_inside_the_runs_limit(tmp_path):
    # The re-review's money finding 2 (the second fix round of 1 Dec 2026): a thread's read was counted at two calls,
    # but get_thread makes up to four (its post, its comments, and two batches of the comments its tree left
    # collapsed), so a read allowed at 2,079 seconds ended at about 2,710: 45.6 minutes of the task with its start,
    # past Cloud Run's 45, and the run's release never ran.
    from engine.arctic_shift import COLLAPSED_BATCH, MAX_COLLAPSED, ArcticShiftError

    assert on_demand.archive_thread_calls() == 2 + MAX_COLLAPSED // COLLAPSED_BATCH == 4
    limit, worst = config.ON_DEMAND_RUN_LIMIT_SECONDS, on_demand.worst_archive_seconds(4)
    clock = [limit - worst]  # the last moment a thread's read may start
    client, requests = a_slow_busy_archive(tmp_path, clock)
    thread = on_demand._ArchiveWithinRun(client, lambda: clock[0], 0.0).get_thread("1slow01", "tea")
    assert [kind for _, kind in requests] == ["posts/ids"] * 2 + ["comments/tree"] * 2 + ["comments/ids"] * 4
    assert len(thread.comments) == 601 and clock[0] <= limit
    clock[0] = limit - worst + 1  # a second later it doesn't start: it fails as a busy archive's does
    late = on_demand._ArchiveWithinRun(a_slow_busy_archive(tmp_path / "late", clock)[0], lambda: clock[0], 0.0)
    with pytest.raises(ArcticShiftError):
        late.get_thread("1slow01", "tea")
    assert late.stopped
    # A search is one call, counted at two as before: it may start up to 320 seconds before the run's limit.
    clock[0] = limit - on_demand.worst_archive_seconds(2)
    search, requests = a_slow_busy_archive(tmp_path / "search", clock)
    on_demand._ArchiveWithinRun(search, lambda: clock[0], 0.0).search_posts("tea", "teapot")
    assert len(requests) == 2 and clock[0] <= limit
    clock[0] = limit - on_demand.worst_archive_seconds(2) + 1  # a second later it doesn't start
    with pytest.raises(ArcticShiftError):
        on_demand._ArchiveWithinRun(search, lambda: clock[0], 0.0).search_posts("tea", "teapot")


def test_a_try_cut_short_with_6_of_a_reads_8_threads_reads_the_rest_at_its_next_try(tmp_path):
    # Found with the test above (fix round, 1 Dec 2026): a visitor's request is queued under the library's 6 threads,
    # and since D5 (a) a read takes up to 8. A try cut short with 6 of its own waited an hour for its next try, which
    # closed it as "enough threads about it already", its own threads counted as the library's: nothing more read, and
    # its record said it found none. Only threads read for other requests count so now: the next try reads the rest.
    # Each thread's read takes 250 seconds, so the try is still cut short with 6 (300 until the second fix round of 1
    # Dec 2026 counted a thread's read at four calls, which cuts 300-second reads at 5).
    ticks, google = Ticks(), FakeGoogle()
    queued(google, "blush")
    a_busy_read(tmp_path, google, BusyArchive(crowded_blush_world(), ticks, reading=250), ticks, "busy")
    first = set(the_bundle(google).threads)
    later = run_job(bucket(google), the_library(tmp_path), archive(tmp_path / "calm", MakeupArchive(
        crowded_blush_world())), gemini(FakeGemini()), now=lambda: NOW + timedelta(minutes=61), clock=Ticks(),
                    work_dir=tmp_path / "work-calm")
    [entry] = the_queue(google).entries
    assert len(first) == 6 and later.threads_read == 2
    assert entry.status == "done" and entry.found == 8 and first < set(the_bundle(google).threads)


def test_threads_read_for_another_request_of_the_kind_still_close_a_request_as_enough(tmp_path):
    google = FakeGoogle()
    queued(google, TEAPOT)
    run_job(bucket(google), the_library(tmp_path), archive(tmp_path, FakeArchive()), gemini(FakeGemini()),
            now=lambda: NOW, clock=Ticks(), work_dir=tmp_path / "work")
    assert the_queue(google).entries[0].found == 3
    queued(google, "teapot that pours well", had=3)  # the same kind, its own words: 3 baked and 3 read for the other
    report = run_job(bucket(google), the_library(tmp_path), archive(tmp_path / "b", FakeArchive()),
                     gemini(FakeGemini()), now=lambda: NOW, clock=Ticks(), work_dir=tmp_path / "work2")
    entry = the_queue(google).entries[-1]
    assert report.threads_read == 0 and entry.status == "done" and entry.note == "enough threads about it already"


# --- 5. Gemini's time limits for the reader ---

def test_the_readers_client_has_short_time_limits_and_the_command_lines_keep_theirs(monkeypatch):
    monkeypatch.delenv(on_demand.MODEL_VAR, raising=False)
    client = on_demand.reader_client()
    assert client.timeout == config.ON_DEMAND_GEMINI_TIMEOUT_SECONDS == 60
    assert client.busy_pauses == config.ON_DEMAND_GEMINI_BUSY_PAUSES == (15, 45)
    plain = GeminiClient(key="made-up")  # python -m engine.gemini_extract, Noemi's quality tests: as before
    assert plain.timeout == gemini_extract.TIMEOUT == 600
    assert plain.busy_pauses == gemini_extract.BUSY_PAUSES == (30, 90, 240)


def test_a_call_is_sent_with_the_clients_timeout(monkeypatch):
    seen = {}

    class Answer:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, *args):
            return json.dumps({"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}).encode()

    def urlopen(request, timeout=None, context=None):
        seen["timeout"] = timeout
        return Answer()

    monkeypatch.setattr(gemini_extract.urllib.request, "urlopen", urlopen)
    GeminiClient(key="made-up", timeout=60, min_interval=0).generate("system", "user")
    assert seen["timeout"] == 60
    GeminiClient(key="made-up", min_interval=0).generate("system", "user")
    assert seen["timeout"] == 600


def test_a_busy_gemini_is_asked_again_after_the_readers_pauses_only():
    pauses, calls = [], []

    def busy(url, headers, body):
        calls.append(url)
        raise GeminiError("Gemini answered 503: made-up high demand", status=503)

    client = GeminiClient(key="made-up", fetch=busy, sleep=pauses.append, min_interval=0, busy_pauses=(15, 45))
    with pytest.raises(GeminiError):
        client.generate("system", "user")
    assert pauses == [15, 45] and len(calls) == 3


# Busy spells (fix round, 1 Dec 2026, the review's bundle-memory finding): with the reader's short pauses, each busy
# failure used one of a thread's 3 extraction tries back to back, so a 10-minute spell of 503s let threads go that the
# old pauses rode out, and an hour-long one closed a request with nothing for 30 days. A busy (429, 500, 503) or
# timed-out Gemini now uses none of a thread's tries: the run's Gemini step ends, the thread waits for a later run, and
# Gemini rests 15 minutes so the site doesn't start a paid run at every ping for it. A thread is still let go once
# Gemini has been busy at it in 3 runs.

@pytest.mark.parametrize("status, busy", [(429, True), (500, True), (503, True), (400, False), (404, False)])
def test_a_busy_gemini_is_told_apart_from_an_answer_that_fails_for_the_thread_itself(status, busy):
    assert GeminiError("Gemini answered: made-up", status=status).busy is busy
    assert not gemini_extract.DailyLimitReached("Gemini answered 429: made-up per day", status=429).busy
    assert not GeminiError("Gemini's answer held no text (made-up)").busy


def test_a_call_that_times_out_or_cant_reach_gemini_counts_as_busy(monkeypatch, tmp_path):
    import urllib.error

    for error in (TimeoutError("The read operation timed out"), urllib.error.URLError("made-up: no route")):
        def urlopen(request, timeout=None, context=None, error=error):
            raise error

        monkeypatch.setattr(gemini_extract.urllib.request, "urlopen", urlopen)
        with pytest.raises(GeminiError) as caught:
            GeminiClient(key="made-up", timeout=60, min_interval=0, busy_pauses=()).generate("system", "user")
        assert caught.value.busy and "couldn't reach Gemini" in str(caught.value)


def test_an_extraction_that_met_a_busy_gemini_is_reported_as_busy_as_well_as_failed(tmp_path):
    google = FakeGoogle()
    queued(google, TEAPOT)
    run_job(bucket(google), the_library(tmp_path), archive(tmp_path, FakeArchive(threads=("1tea001",))),
            gemini(FakeGemini(daily_limit_after=0)), now=lambda: NOW, clock=Ticks(), work_dir=tmp_path / "work")
    folder = tmp_path / "one"
    (folder / "threads").mkdir(parents=True)
    (folder / "threads" / "1tea001.json").write_text(the_bundle(google).threads["1tea001"].thread, encoding="utf-8")

    def busy(url, headers, body):
        raise GeminiError("Gemini answered 503: made-up high demand", status=503)

    report = gemini_extract.extract_threads(folder / "threads", folder, GeminiClient(
        key="made-up", fetch=busy, sleep=lambda s: None, min_interval=0, busy_pauses=(15, 45)), ids=["1tea001"])
    assert report.busy == ["1tea001"] and "1tea001" in report.failed


class BusyUntil(FakeGemini):
    """Gemini answers `status` (a made-up busy answer) until `until` on the day's clock (`moment`), or always."""

    def __init__(self, moment: dict, until: datetime | None, status: int = 503):
        super().__init__()
        self.moment, self.until, self.status, self.busy_answers = moment, until, status, 0

    def __call__(self, url, headers, body):
        if self.until is None or self.moment["now"] < self.until:
            self.busy_answers += 1
            raise GeminiError(f"Gemini answered {self.status}: made-up high demand", status=self.status)
        return super().__call__(url, headers, body)


def a_run(tmp_path, google, moment, fake, threads, name):
    """One run at `moment`, with the reader's own time limits (60 s a call, busy pauses of 15 and 45 s)."""
    client = GeminiClient(key="test-key", model="gemini-test", fetch=fake, sleep=lambda s: None, min_interval=0,
                          timeout=config.ON_DEMAND_GEMINI_TIMEOUT_SECONDS,
                          busy_pauses=config.ON_DEMAND_GEMINI_BUSY_PAUSES)
    return run_job(bucket(google), the_library(tmp_path), archive(tmp_path / name, FakeArchive(threads=threads)),
                   client, now=lambda: moment["now"], clock=Ticks(), work_dir=tmp_path / name)


def test_a_ten_minute_busy_spell_costs_no_thread_and_a_run_after_geminis_rest_extracts_them_all(tmp_path, monkeypatch):
    every = more_teapots(monkeypatch)
    google, moment = FakeGoogle(), {"now": NOW}
    queued(google, TEAPOT)
    fake = BusyUntil(moment, NOW + timedelta(seconds=600))
    first = a_run(tmp_path, google, moment, fake, every, "first")
    queue, items, read = the_queue(google), the_bundle(google).threads, first.threads_read
    assert read >= 6 and first.extracted == 0 and fake.busy_answers == 3  # one thread's call, asked 3 times
    assert len(items) == read and all(item.tries == 0 and item.extraction is None for item in items.values())
    assert sorted(item.busy for item in items.values()) == [0] * (read - 1) + [1]
    assert queue.gemini_busy_until == (NOW + timedelta(minutes=config.ON_DEMAND_GEMINI_BUSY_REST_MINUTES)).isoformat()
    assert config.ON_DEMAND_GEMINI_BUSY_REST_MINUTES == 15
    assert f"Gemini was busy: its threads wait until {queue.gemini_busy_until}." in on_demand.status_text(queue, NOW)
    moment["now"] = NOW + timedelta(minutes=5)  # a run within Gemini's rest leaves them waiting
    assert a_run(tmp_path, google, moment, fake, every, "within").gemini_calls == 0
    moment["now"] = NOW + timedelta(minutes=15)
    later = a_run(tmp_path, google, moment, fake, every, "later")
    [entry] = the_queue(google).entries
    assert later.extracted == read and entry.status == "done" and entry.found == read


def test_a_gemini_that_always_answers_500_lets_the_thread_go_after_3_runs_without_using_its_tries(tmp_path):
    assert config.ON_DEMAND_GEMINI_BUSY_RUNS == 3
    google, moment = FakeGoogle(), {"now": NOW}
    queued(google, TEAPOT)
    fake = BusyUntil(moment, None, status=500)
    # Each run as Gemini's rest ends: 15 minutes after the first busy run, 30 after the second in a row (the second fix
    # round of 1 Dec 2026: 15 after each until then, so these runs were at 0, 15 and 30 minutes).
    for n, minutes in enumerate((0, 15, 45)):
        moment["now"] = NOW + timedelta(minutes=minutes)
        a_run(tmp_path, google, moment, fake, ("1tea001",), f"run{n}")
        items = the_bundle(google).threads
        if n < 2:
            assert (items["1tea001"].busy, items["1tea001"].tries) == (n + 1, 0)
    assert the_bundle(google).threads == {}
    [entry] = the_queue(google).entries
    assert entry.status == "done" and entry.found == 0


def test_during_an_hours_busy_spell_the_site_starts_a_run_only_as_each_of_geminis_doubling_rests_ends(tmp_path,
                                                                                                      monkeypatch):
    every = more_teapots(monkeypatch)
    google, moment, ticks = FakeGoogle(), {"now": NOW}, Ticks()
    queued(google, TEAPOT)
    fake = BusyUntil(moment, NOW + timedelta(minutes=60))
    site = SiteReader(bucket(google), tmp_path / "site", job=JobStarter(JOB, bucket(google), request=google),
                      clock=ticks, now=lambda: moment["now"])
    starts = []
    for minute in range(0, 110, 5):  # the keep-warm ping every 5 minutes, until the last rest has ended
        moment["now"], ticks.now = NOW + timedelta(minutes=minute), 1_000.0 + 60 * minute
        before = len([url for url in google.asked("POST") if url.endswith(":run")])
        site.on_ping()
        if len([url for url in google.asked("POST") if url.endswith(":run")]) > before:
            starts.append(minute)
            a_run(tmp_path, google, moment, fake, every, f"run{minute}")
    # Rests of 15, 30 and 60 minutes, Gemini answering again at the fourth run (the second fix round of 1 Dec 2026: a
    # run every 15 minutes until then, at 0, 15, 30, 45 and 60).
    assert starts == [0, 15, 45, 105]
    [entry] = the_queue(google).entries
    assert entry.status == "done" and entry.found == len(the_bundle(google).threads) >= 6  # no thread lost


# A Gemini failure that doesn't end (the second fix round of 1 Dec 2026, the re-review's money finding): each run tried
# one thread and rested Gemini 15 minutes, and a thread was let go only at its 3rd busy run, so one request's 8 threads
# took 24 paid runs, and with a visitor every 3 hours the site started about 72 a day that extracted nothing, none of
# them asking the free-tier guard. The limit now covers the spell, not each thread: Gemini's rest doubles after each
# busy run in a row (15, 30, 60, 120 minutes, at most 4 hours), a run Gemini answers in ends the spell, and once Gemini
# has been busy for 2 hours every thread waiting for it is let go and its request closed as failed, read again after a
# day. And every run counts at least the minute Google bills.

def test_geminis_rest_doubles_after_each_busy_run_in_a_row_up_to_4_hours():
    assert config.ON_DEMAND_GEMINI_BUSY_MAX_REST_MINUTES == 240 and config.ON_DEMAND_GEMINI_BUSY_SPELL_HOURS == 2
    rests = [on_demand.gemini_busy_rest(runs) for runs in range(1, 9)]
    assert rests == [timedelta(minutes=minutes) for minutes in (15, 30, 60, 120, 240, 240, 240, 240)]


def test_a_busy_spell_rests_gemini_15_30_60_then_120_minutes_and_a_run_it_answers_in_ends_it(tmp_path, monkeypatch):
    every = more_teapots(monkeypatch)
    google, moment = FakeGoogle(), {"now": NOW}
    queued(google, TEAPOT)
    fake = BusyUntil(moment, NOW + timedelta(minutes=110), status=500)
    for runs, (minutes, rest) in enumerate(((0, 15), (15, 30), (45, 60), (105, 120)), start=1):
        moment["now"] = NOW + timedelta(minutes=minutes)
        report = a_run(tmp_path, google, moment, fake, every, f"run{minutes}")
        queue = the_queue(google)
        assert report.gemini_busy and report.extracted == 0
        assert queue.gemini_busy_until == (moment["now"] + timedelta(minutes=rest)).isoformat()
        assert (queue.gemini_busy_runs, queue.gemini_busy_since) == (runs, NOW.isoformat())
    read = len(the_bundle(google).threads)
    items = the_bundle(google).threads.values()
    assert read >= 6 and all(item.extraction is None and item.tries == 0 for item in items)
    moment["now"] = NOW + timedelta(minutes=200)  # a run within the rest leaves them waiting
    assert a_run(tmp_path, google, moment, fake, every, "within").gemini_calls == 0
    moment["now"] = NOW + timedelta(minutes=225)  # Gemini has answered again since 110 minutes
    later = a_run(tmp_path, google, moment, fake, every, "later")
    [entry], queue = the_queue(google).entries, the_queue(google)
    assert later.extracted == read and entry.status == "done" and entry.found == read  # no thread lost
    assert (queue.gemini_busy_runs, queue.gemini_busy_since) == (0, None)
    later = NOW + timedelta(hours=6)  # a later spell starts again at 15 minutes
    on_demand._gemini_busy(next(iter(the_bundle(google).threads)), QueueStore(bucket(google)),
                           BundleStore(bucket(google)), lambda: later, on_demand.RunReport(), "made-up: busy")
    queue = the_queue(google)
    assert queue.gemini_busy_until == (later + timedelta(minutes=15)).isoformat()
    assert (queue.gemini_busy_runs, queue.gemini_busy_since) == (1, later.isoformat())


def test_once_gemini_has_been_busy_2_hours_its_waiting_threads_are_let_go_and_their_requests_closed_as_failed(
        tmp_path, monkeypatch):
    every = more_teapots(monkeypatch)
    google, moment = FakeGoogle(), {"now": NOW}
    queued(google, TEAPOT)
    fake = BusyUntil(moment, None, status=500)
    for minutes in (0, 15, 45, 105):  # busy 1 hour 45 minutes at the fourth run: its threads still wait
        moment["now"] = NOW + timedelta(minutes=minutes)
        a_run(tmp_path, google, moment, fake, every, f"run{minutes}")
    read = len(the_bundle(google).threads)
    assert read >= 6 and the_queue(google).entries[0].status == "waiting"
    moment["now"] = NOW + timedelta(minutes=225)  # the fifth busy run in a row, 3 hours 45 minutes into the spell
    last = a_run(tmp_path, google, moment, fake, every, "run225")
    [entry], queue = the_queue(google).entries, the_queue(google)
    assert the_bundle(google).threads == {} and queue.gemini_waiting == 0 and last.requests_done == ["teapot"]
    assert entry.status == "done" and entry.found == 0 and entry.failed_reads == 1
    assert entry.note == f"Gemini was busy for 2 hours or more: its {read} thread(s) waiting were let go"
    # Failed, so read again after a day if a visitor asks (it was held 30 days), and backfill's back-off applies.
    assert entry.read_again_after == (moment["now"] + timedelta(days=config.ON_DEMAND_RETRY_DAYS)).isoformat()
    assert not entry.due_again(moment["now"] + timedelta(hours=23))
    assert entry.due_again(moment["now"] + timedelta(days=1))
    assert queue.gemini_busy_until == (moment["now"] + timedelta(minutes=240)).isoformat()


def test_a_request_whose_threads_were_all_let_go_closes_as_failed_and_a_visitor_asking_a_day_later_is_queued(
        tmp_path):
    # The re-review's money finding 3 (the second fix round of 1 Dec 2026): all([]) is true, so a request whose threads
    # were all let go before Gemini extracted any closed as read with nothing found, held 30 days, though only Gemini
    # had failed. It closes as failed now: read again after a day when a visitor asks, and backfill's back-off applies.
    import types

    google, moment = FakeGoogle(), {"now": NOW}
    queued(google, TEAPOT)
    fake = BusyUntil(moment, None, status=500)
    for minutes in (0, 15, 45):  # Gemini busy at its one thread in 3 runs: let go
        moment["now"] = NOW + timedelta(minutes=minutes)
        report = a_run(tmp_path, google, moment, fake, ("1tea001",), f"run{minutes}")
    [entry] = the_queue(google).entries
    assert the_bundle(google).threads == {} and report.requests_done == ["teapot"]
    assert entry.status == "done" and entry.found == 0 and entry.failed_reads == 1
    assert entry.note == "its threads were let go before Gemini extracted any"
    assert entry.read_again_after == (moment["now"] + timedelta(days=config.ON_DEMAND_RETRY_DAYS)).isoformat()
    site = SiteReader(bucket(google), tmp_path / "site", job=JobStarter(JOB, bucket(google), request=google),
                      clock=Ticks(), now=lambda: moment["now"])
    answer = types.SimpleNamespace(query=parse_query(TEAPOT), threads_available=0, own_threads_available=0,
                                   newest_own_thread=None)
    moment["now"] += timedelta(hours=23)
    site.after_answer(answer)
    assert the_queue(google).entries[0].status == "done"  # within the day: the library's answer, nothing queued
    moment["now"] += timedelta(hours=1)
    site.after_answer(answer)
    assert the_queue(google).entries[0].status == "waiting"  # held 30 days before


MAKEUP = ("blush", "bronzer", "highlighter", "eyeliner", "concealer", "mascara", "lipstick", "foundation")
EVERY_3_HOURS = tuple((n * 3 * 3600, kind) for n, kind in enumerate(MAKEUP))


class FailingFor(FakeGemini):
    """Gemini answering 500 for `length` seconds from its first call (None: always), on the job's clock (a second an
    answer); healthy otherwise, at 10 seconds a call."""

    def __init__(self, ticks, length: float | None):
        super().__init__()
        self.ticks, self.length, self.began, self.failed = ticks, length, None, 0

    def __call__(self, url, headers, body):
        self.began = self.ticks.now if self.began is None else self.began
        if self.length is None or self.ticks.now < self.began + self.length:
            self.failed += 1
            self.ticks.now += 1
            raise GeminiError("Gemini answered 500: made-up internal error", status=500)
        self.ticks.now += 10
        return super().__call__(url, headers, body)


def a_failing_gemini_day(tmp_path, monkeypatch, length: float | None, visitors=((0, "blush"),), hours: float = 30):
    """The site and the job on one timeline (the re-review's harness): the keep-warm ping every 5 minutes, a visitor's
    request at each (seconds, kind) of `visitors`, queued and the job started as after_answer starts it, and each run
    the site starts run at once, 30 seconds after its start, Arctic Shift at November's pace and Gemini answering 500
    for `length` seconds from its first call. Each run's (start, seconds billed: at least the minute), the queue, the
    bundle and the fake Gemini."""
    import types

    without_priority_kinds(monkeypatch)
    ticks, google = Ticks(start=0.0), FakeGoogle()
    monkeypatch.setattr(gemini_extract, "time", types.SimpleNamespace(monotonic=lambda: ticks.now,
                                                                      sleep=lambda seconds: None))
    posts = crowded_blush_world()
    for n, kind in enumerate(MAKEUP[1:], start=2):
        posts += world_about(kind, str(n))
    fake = FailingFor(ticks, length)

    def sleep(seconds):
        ticks.now += seconds

    client = GeminiClient(key="test-key", model="gemini-test", fetch=fake, sleep=sleep, min_interval=6,
                          timeout=config.ON_DEMAND_GEMINI_TIMEOUT_SECONDS,
                          busy_pauses=config.ON_DEMAND_GEMINI_BUSY_PAUSES)
    reader, library = archive(tmp_path, PacedArchive(posts, ticks)), the_library(tmp_path)

    def now():
        return NOW + timedelta(seconds=ticks.now)

    site = SiteReader(bucket(google), tmp_path / "site", job=JobStarter(JOB, bucket(google), request=google),
                      clock=ticks, now=now)
    pending, runs, ping = sorted(visitors), [], 0.0

    def run_if_started(before):
        if runs_started(google) > before:
            began = ticks.now
            ticks.now += config.ON_DEMAND_START_SECONDS
            run_job(bucket(google), library, reader, client, now=now, clock=ticks, work_dir=tmp_path / f"w{len(runs)}")
            runs.append((began, max(config.ON_DEMAND_RUN_BILLED_SECONDS, ticks.now - began)))

    while ping < hours * 3600:
        ticks.now = max(ticks.now, ping)
        while pending and pending[0][0] <= ticks.now:
            queued(google, pending.pop(0)[1])
            before = runs_started(google)
            site._start_if_due(site._read_queue(0), now())
            run_if_started(before)
        before = runs_started(google)
        site.on_ping()
        run_if_started(before)
        ping = (ticks.now // 300 + 1) * 300
    return runs, the_queue(google), the_bundle(google), fake


# 814ed08's runs on the same timeline: one visitor, 2 for a spell of 1, 6 or 24 hours; a visitor every 3 hours, 9, 10
# and 16. The first fix round (fd77f73) started 5, 20 and 24, and 12, 25 and 75. The spells of 1 and 6 hours with a
# visitor every 3 hours take about 20 seconds each here, so they are measured in the round's table only.
@pytest.mark.parametrize("hours, visitors, before", [(1, "one", 2), (6, "one", 2), (24, "one", 2),
                                                     (24, "every 3 hours", 16)])
def test_a_long_gemini_failure_starts_about_as_many_paid_runs_as_before_the_fix_round(tmp_path, monkeypatch, hours,
                                                                                    visitors, before):
    arrivals = ((0, "blush"),) if visitors == "one" else EVERY_3_HOURS
    runs, queue, bundle, fake = a_failing_gemini_day(tmp_path, monkeypatch, hours * 3600, arrivals,
                                                     hours=max(hours, 21) + 5)
    assert len(runs) <= before + 3
    # Every run counted at the minute Google bills at least (a visitor's run under a minute counted its own seconds).
    assert queue.usage["seconds"] == pytest.approx(sum(billed for _, billed in runs), abs=len(runs))
    assert not [item for item in bundle.threads.values() if item.extraction is None]  # nothing waits at the end
    assert not queue.waiting()


def test_a_ten_minute_gemini_failure_still_loses_no_thread_on_the_sites_timeline(tmp_path, monkeypatch):
    runs, queue, bundle, fake = a_failing_gemini_day(tmp_path, monkeypatch, 600, hours=6)
    [entry] = queue.entries
    assert fake.failed and entry.status == "done" and entry.found == len(bundle.threads) == 8 and len(runs) == 2
    assert all(item.extraction is not None for item in bundle.threads.values())


def test_a_visitors_run_under_a_minute_counts_the_minute_google_bills(tmp_path):
    # Read already, its threads waiting for Gemini, which rests: the run does nothing and ends at once. It counted its
    # own 30 seconds of starting until the second fix round of 1 Dec 2026, though Google bills a minute at least.
    google = FakeGoogle()
    queued(google, TEAPOT)

    def read_and_resting(queue: Queue):
        queue.entries[0].read_at = NOW.isoformat()
        queue.gemini_busy_until = (NOW + timedelta(minutes=15)).isoformat()

    QueueStore(bucket(google)).change(read_and_resting)
    report = run_job(bucket(google), the_library(tmp_path), archive(tmp_path, FakeArchive()), gemini(FakeGemini()),
                     now=lambda: NOW, clock=Ticks(), work_dir=tmp_path / "work")
    usage = the_queue(google).usage
    assert report.ran and not report.guard_asked and not report.backfill_work and report.seconds == 0
    assert usage["seconds"] == config.ON_DEMAND_RUN_BILLED_SECONDS == 60 and usage["backfill_seconds"] == 0


def test_the_worst_a_call_can_take_lets_any_thread_start_a_run_and_the_run_end_inside_its_45_minutes():
    timeout, pauses = config.ON_DEMAND_GEMINI_TIMEOUT_SECONDS, config.ON_DEMAND_GEMINI_BUSY_PAUSES
    worst = 60 / config.ON_DEMAND_GEMINI_CALLS_A_MINUTE + sum(pauses) + (1 + len(pauses)) * timeout
    assert on_demand.worst_call_seconds() == worst == 246
    most_calls = -(-config.EXTRACT_MAX_COMMENTS // gemini_extract.PART_COMMENTS)  # a thread of 150 comments or more: 4
    assert most_calls * worst <= config.ON_DEMAND_RUN_LIMIT_SECONDS == 40 * 60
    script = (REPO / "deploy" / "cloudrun" / "on_demand.sh").read_text(encoding="utf-8")
    assert "--task-timeout 45m" in script
    # 5 minutes left of the 45: the job's start, its last writes, and a refused reply schema's one more call (Gemini's
    # 400 to a schema, once a client: engine.gemini_extract.GeminiClient.generate asks again without it).
    assert config.ON_DEMAND_RUN_LIMIT_SECONDS + worst + 54 <= 45 * 60


class BusyThenHung:
    """Gemini busy twice, then hung until the call's timeout, for every call, on the job's clock. The hung call fails
    as engine.gemini_extract._post_json fails a call that times out (busy since the fix round of 1 Dec 2026)."""

    def __init__(self, ticks, timeout):
        self.ticks, self.timeout, self.calls = ticks, timeout, 0

    def __call__(self, url, headers, body):
        self.calls += 1
        if self.calls % 3:
            raise GeminiError("Gemini answered 503: made-up high demand", status=503)
        self.ticks.now += self.timeout
        raise GeminiError("couldn't reach Gemini: The read operation timed out", busy=True)


def test_a_hung_gemini_never_runs_the_job_into_its_45_minute_limit(tmp_path):
    # 25 Nov 2026: two runs hung until Cloud Run stopped them at 45 minutes, their seconds never counted and the queue
    # held until its lease ran out. Now each call waits a minute at most, a busy Gemini is asked again after 15 and 45
    # seconds, and no thread's extraction starts unless its calls fit the run's time even at their worst. Since the fix
    # round (1 Dec 2026) a call that times out ends the run's Gemini step at once, none of the thread's tries used, and
    # Gemini rests 15 minutes (until then the run went on asking it, and failed threads used their tries).
    ticks = Ticks()
    google = FakeGoogle()
    queued(google, "blush")
    hung = BusyThenHung(ticks, config.ON_DEMAND_GEMINI_TIMEOUT_SECONDS)

    def sleep(seconds):
        ticks.now += seconds

    client = GeminiClient(key="test-key", model="gemini-test", fetch=hung, sleep=sleep, min_interval=0,
                          timeout=config.ON_DEMAND_GEMINI_TIMEOUT_SECONDS,
                          busy_pauses=config.ON_DEMAND_GEMINI_BUSY_PAUSES)
    report = run_job(bucket(google), the_library(tmp_path),
                     archive(tmp_path, PacedArchive(crowded_blush_world(), ticks)), client, now=lambda: NOW,
                     clock=ticks, work_dir=tmp_path / "work")
    assert report.seconds <= config.ON_DEMAND_RUN_LIMIT_SECONDS
    assert report.gemini_busy and hung.calls == 3  # busy twice, then hung: one thread's call, and Gemini's step ends
    assert any(note.startswith("Gemini was busy or didn't answer in time") for note in report.notes)
    bundle = the_bundle(google)
    waiting = [item for item in bundle.threads.values() if item.extraction is None]
    assert len(waiting) == report.threads_read and all(item.tries == 0 for item in waiting)  # left for a later run
    queue = the_queue(google)
    assert queue.gemini_busy_until == (NOW + timedelta(minutes=15)).isoformat()
    assert queue.lease_until is None and queue.usage["seconds"] == pytest.approx(
        report.seconds + config.ON_DEMAND_START_SECONDS, abs=1)


def test_no_threads_extraction_starts_that_could_end_past_the_runs_limit(tmp_path):
    # A slow but healthy Gemini (55 seconds a call, inside its 60) after a read at November's archive pace: the run
    # extracts threads while their calls at their worst still end inside its 40 minutes, and leaves the rest for the
    # next run, their tries untouched.
    ticks = Ticks()
    google = FakeGoogle()
    queued(google, "blush")
    client = GeminiClient(key="test-key", model="gemini-test", fetch=SlowGemini(ticks, seconds=55),
                          sleep=lambda s: None, min_interval=0, timeout=config.ON_DEMAND_GEMINI_TIMEOUT_SECONDS,
                          busy_pauses=config.ON_DEMAND_GEMINI_BUSY_PAUSES)
    report = run_job(bucket(google), the_library(tmp_path),
                     archive(tmp_path, PacedArchive(crowded_blush_world(), ticks)), client, now=lambda: NOW,
                     clock=ticks, work_dir=tmp_path / "work")
    assert report.seconds <= config.ON_DEMAND_RUN_LIMIT_SECONDS and report.extracted > 0
    assert any(note.startswith("This run's time is nearly up") for note in report.notes)
    waiting = [item for item in the_bundle(google).threads.values() if item.extraction is None]
    assert waiting and all(item.tries == 0 and item.busy == 0 for item in waiting)


# --- 6. D2: threads read on demand kept past 37 days, behind a switch that is off ---

def test_the_switch_is_off_until_noemi_says():
    assert config.ON_DEMAND_KEEP_UNTIL_BAKED is False


@pytest.mark.parametrize("keep", [False, True])
def test_the_job_lets_go_of_old_threads_only_when_the_switch_is_off(tmp_path, monkeypatch, keep):
    monkeypatch.setattr(on_demand, "ON_DEMAND_KEEP_UNTIL_BAKED", keep)
    google = FakeGoogle()
    old = (NOW - timedelta(days=config.ARCHIVE_TEXT_KEPT_DAYS + 1)).isoformat()
    google.put(NAME, on_demand.PREFIX + on_demand.THREADS_NAME, json.dumps(Bundle({
        "1old001": Item(thread="{}", extraction="{}", entry="kitchen/teapot/", product_type="teapot", added_at=old),
    }).as_json()).encode())
    queued(google, "stovetop kettle that whistles")
    run_job(bucket(google), the_library(tmp_path), archive(tmp_path, FakeArchive(threads=())), gemini(FakeGemini()),
            now=lambda: NOW, clock=Ticks(), work_dir=tmp_path / "work")
    assert ("1old001" in the_bundle(google).threads) == keep


@pytest.mark.parametrize("keep", [False, True])
def test_the_site_lets_go_of_old_threads_only_when_the_switch_is_off(tmp_path, monkeypatch, keep):
    monkeypatch.setattr(on_demand, "ON_DEMAND_KEEP_UNTIL_BAKED", keep)
    google = FakeGoogle()
    queued(google, TEAPOT)
    run_job(bucket(google), the_library(tmp_path), archive(tmp_path, FakeArchive()), gemini(FakeGemini()),
            now=lambda: NOW, clock=Ticks(), work_dir=tmp_path / "work")
    moment = {"now": NOW}
    ticks = Ticks()
    site = SiteReader(bucket(google), tmp_path / "site", clock=ticks, now=lambda: moment["now"])
    site.load_threads()
    assert (tmp_path / "site" / "threads" / "1tea001.json").is_file()
    moment["now"] = NOW + timedelta(days=config.ARCHIVE_TEXT_KEPT_DAYS + 1)
    site.load_threads()
    assert (tmp_path / "site" / "threads" / "1tea001.json").is_file() == keep


def lifecycle_args(tmp_path, keep: bool) -> str:
    """on_demand.sh's lifecycle choice on its own, as deploy.sh sources it, with a stand-in for the repository's python
    that answers the switch."""
    fake = tmp_path / "python"
    fake.write_text(f"#!/bin/sh\necho {'on' if keep else 'off'}\n", encoding="utf-8")
    fake.chmod(0o755)
    command = ". deploy/cloudrun/on_demand.sh; on_demand_lifecycle"
    env = {**os.environ, "ON_DEMAND_PYTHON": str(fake), "PROJECT": "made-up", "REGION": "europe-west1"}
    return subprocess.run(["sh", "-c", command], cwd=REPO, env=env, capture_output=True, text=True,
                          check=True).stdout.strip()


def test_the_buckets_lifecycle_follows_the_switch(tmp_path):
    # Off: every object goes at 37 days, as before (a bundle the job stopped rewriting goes with its text). On: the
    # bundle has its own rule (below), so one nobody rewrote for 37 days keeps its threads until a deploy bakes them in.
    # Changed in the fix round (1 Dec 2026, the review): on, the bucket's rule was cleared, the queue's 37 days too.
    assert lifecycle_args(tmp_path, keep=False) == "--lifecycle-file deploy/cloudrun/on_demand_lifecycle.json"
    assert lifecycle_args(tmp_path, keep=True) == "--lifecycle-file deploy/cloudrun/on_demand_lifecycle_keep.json"
    script = (REPO / "deploy" / "cloudrun" / "on_demand.sh").read_text(encoding="utf-8")
    assert "$(on_demand_lifecycle)" in script and "ON_DEMAND_KEEP_UNTIL_BAKED" in script
    assert "--clear-lifecycle" not in script


def test_with_d2_on_the_queue_still_goes_at_37_days_and_the_bundle_at_120():
    # The review (fix round, 1 Dec 2026): a deploy with reading off leaves the bucket's rules as the last deploy set
    # them, so with D2 on the bundle needs an age too, or its threads would stay forever once reading is off. Each of
    # the bucket's objects has one rule: the queue the archive's 37 days, the bundle ON_DEMAND_KEPT_BUNDLE_DAYS.
    rules = json.loads((REPO / "deploy" / "cloudrun" / "on_demand_lifecycle_keep.json").read_text(encoding="utf-8"))
    ages = {}
    for rule in rules["rule"]:
        assert rule["action"] == {"type": "Delete"} and set(rule["condition"]) == {"age", "matchesPrefix"}
        for prefix in rule["condition"]["matchesPrefix"]:
            ages[prefix] = rule["condition"]["age"]
    assert ages == {on_demand.PREFIX + on_demand.QUEUE_NAME: config.ARCHIVE_TEXT_KEPT_DAYS,
                    on_demand.PREFIX + on_demand.THREADS_NAME: config.ON_DEMAND_KEPT_BUNDLE_DAYS}
    assert (config.ARCHIVE_TEXT_KEPT_DAYS, config.ON_DEMAND_KEPT_BUNDLE_DAYS) == (37, 120)


# --- 7. The pre-check's day ---

def test_the_precheck_ages_its_on_demand_threads_by_its_own_day(monkeypatch):
    import engine.pipeline as pipeline

    monkeypatch.setattr(pipeline, "_today", lambda: date(2026, 10, 9))
    assert on_demand._precheck_now() == datetime(2026, 10, 9, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(pipeline, "_today", date.today)  # as on Google Cloud: the real day
    assert abs((on_demand._precheck_now() - datetime.now(UTC)).total_seconds()) < 60  # the real now


# --- 8. The bundle's limits ---

def test_the_bundle_has_room_for_a_month_of_backfill_between_deploys_and_for_every_waiting_visitor():
    # Sized by the site's and both jobs' memory with a full bundle of the library's 500 largest threads (eval/site_memory,
    # 1 Dec 2026): each stays under 80% of its memory with Linux's 10% and the bundle's files on the memory disk.
    most, backfill = config.ON_DEMAND_BUNDLE_MAX_THREADS, config.ON_DEMAND_BACKFILL_BUNDLE_THREADS
    assert most >= 300 and backfill >= 250
    assert backfill + config.ON_DEMAND_MAX_WAITING * config.ON_DEMAND_READ_THREADS <= most


def test_an_upload_has_a_second_more_for_each_2_mb_and_small_objects_and_reads_keep_5_seconds():
    # The review's critic finding 2 (fix round, 1 Dec 2026), reproduced on Noemi's computer over a local connection:
    # urllib's timeout bounds an HTTPS upload's whole body (8 MB at 2 MB a second with a 2-second timeout: timed out at
    # 2.0 s), so a bundle of 500 threads had to go at about 45 Mbit/s inside the bucket's 5 seconds. A download's
    # timeout bounds each piece only (the same 8 MB came down in 4.6 s with it): a read keeps 5 seconds.
    asked = []

    def request(method, url, headers, body=None, timeout=None):
        asked.append((method, len(body or b""), timeout))
        return 200, b'{"generation": "8"}'

    store = Bucket("made-up", request=request, prefix="on_demand/", token=lambda: ("made-up token", 3600.0))
    assert store.put_if("queue.json", b"{}" * 1000, None) == "8"
    assert store.put_if("threads.json", b" " * 27_900_000, "7") == "8"  # 26.6 MiB: about 500 threads' bundle
    assert store.get("threads.json", "8") == b'{"generation": "8"}'
    assert [timeout for _, _, timeout in asked] == [5, 5 + 13, 5]



# The reading job's memory (Cloud Run gives it 1 GiB). It read the bundle with json.loads of the whole file, which holds
# the file's whole text decoded (4 bytes a letter once an emoji is in it) while it parses, and wrote it with json.dumps,
# which holds the whole text as one string while it encodes. With the library's 500 largest threads in the bundle (73.9
# MB) it peaked at 836 MiB on Noemi's computer, past 80% of its 1 GiB once Linux's 10% is added (1 Dec 2026). It now
# reads the bundle one item at a time, as the site does, and writes it a piece at a time: the same items in the same
# order, the same bytes.

class OneBundle:
    """A made-up bucket that holds the bundle alone (nothing leaves the test)."""

    def __init__(self, data: bytes | None = None):
        self.data, self.generation = data, None if data is None else "1"

    def lookup(self, name):
        return True, self.generation

    def get(self, name, generation=None):
        return self.data

    def put_if(self, name, data, generation):
        if generation != self.generation:
            return Bucket.CHANGED
        self.data, self.generation = data, str(int(generation or 0) + 1)
        return self.generation


def odd_items() -> dict[str, Item]:
    return {f"t{n}": an_item(n, extraction=None if n == 3 else TEXT_WITH_EVERYTHING) for n in (5, 3, 9, 1, 12)}


@pytest.mark.parametrize("style", [{}, {"separators": (",", ":")}, {"indent": 2}, {"ensure_ascii": True}])
def test_the_job_reads_a_bundle_item_by_item_into_what_a_whole_parse_gives_in_the_files_order(style):
    data = bundle_bytes(odd_items(), **style)
    bundle, generation = BundleStore(OneBundle(data)).read()
    assert list(bundle.threads.items()) == list(Bundle.from_json(json.loads(data)).threads.items())
    assert list(bundle.threads.items()) == list(odd_items().items()) and generation == "1"


def test_a_bundle_with_other_keys_a_thread_named_twice_and_odd_items_reads_as_a_whole_parse_reads_it():
    one, two = an_item(1), an_item(2)
    text = ('{"note": {"threads": {"decoy": {"thread": "x"}}, "list": [1, {"threads": 2}, "}"]}, "version": 1, '
            f'"threads": {{"b": {json.dumps(two.as_json())}, "skipped": 5, "also": [1, 2], "a": '
            f'{json.dumps(one.as_json() | {"future_field": {"nested": [1, 2]}})}, "b": {json.dumps(one.as_json())}}}, '
            '"after": {"threads": 3}}')
    data = text.encode("utf-8")
    bundle, _ = BundleStore(OneBundle(data)).read()
    assert list(bundle.threads.items()) == list(Bundle.from_json(json.loads(data)).threads.items())
    assert list(bundle.threads.items()) == [("b", one), ("a", one)]  # a thread named twice: first place, last copy


@pytest.mark.parametrize("text", ['{"version": 1}', '{"version": 1, "threads": null}', '{"threads": {}}',
                                  '{"threads": []}', '{"threads": 0}',
                                  '{"threads": {"a": 5, "b": [1], "c": "text", "d": null}}'])
def test_a_bundle_with_no_threads_reads_as_an_empty_one(text):
    assert BundleStore(OneBundle(text.encode())).read() == (Bundle(), "1")
    assert Bundle.from_json(json.loads(text)) == Bundle()


@pytest.mark.parametrize("broken", [b"", b"not json", b"[]", b"5", b"null", b'{"threads": [1]}', b'{"threads": "a"}',
                                    b'{"threads": {"a": {"thread": "x"', b'{"threads": {"a": {"nope": 1}}}',
                                    b'{"threads": {"a": 1,}}', b'{"threads": {}} junk', b'\xff\xfe{"threads": {}}'])
def test_a_bundle_that_cannot_be_read_is_still_started_again_empty_with_a_line_in_the_log(broken, capsys):
    with pytest.raises((ValueError, TypeError, AttributeError)):
        Bundle.from_json(json.loads(broken))
    assert BundleStore(OneBundle(broken)).read() == (Bundle(), "1")
    assert "The bucket's threads.json couldn't be read" in capsys.readouterr().err


def test_the_job_writes_a_bundle_byte_for_byte_as_it_always_wrote_it():
    bucket = OneBundle(bundle_bytes(odd_items()))
    added = an_item(7, thread='{"id": "t7", "body": "\\u escapes, \x00 \x1f \x7f \u2028 \u00e9 \U0001f600 \\\\ \\" \r\n\t"}')

    def add(bundle: Bundle):
        bundle.threads["t7"] = added

    written = BundleStore(bucket).change(add)
    assert bucket.data == json.dumps(written.as_json(), ensure_ascii=False).encode("utf-8")
    assert bucket.data == bundle_bytes(odd_items() | {"t7": added}) and bucket.generation == "2"
    assert BundleStore(bucket).read() == (Bundle(odd_items() | {"t7": added}), "2")


# Thin kinds visitors asked about, with their own threads: the five WS-4's reading of the everyday 300 left with fewer
# than 3 picks at 6 or more threads (1 Dec 2026, the brief's: gym bags are module 1's duffel bag), never read again
# until then, and every kind of the everyday 300 whose answer showed fewer than 3 picks at 6 to 23 threads (its last run
# that day).
FIVE_THIN = {"tablet": 7, "gaming headset": 7, "fan": 7, "duffel bag": 6, "weight bench": 7}
EVERYDAY_THIN = {"fan": 7, "smart plug": 6, "slow cooker": 12, "tablet": 7, "phone": 21, "gaming headset": 7,
                 "dog lead": 6, "shoes": 7, "duffel bag": 6, "weight bench": 7, "sleeping bag": 8, "travel pillow": 9,
                 "hair gel": 7, "heat protectant": 13, "hair oil": 18, "hair brush": 7, "charger": 8,
                 "sewing machine": 7, "camera": 16, "desk": 8, "humidifier": 7, "garden furniture": 6}


@pytest.mark.parametrize("thin_kinds, first, again", [(FIVE_THIN, 5, 10), (EVERYDAY_THIN, 13, 41)])
def test_a_simulated_month_reads_thin_kinds_to_24_threads_7_days_apart_in_the_same_reads(monkeypatch, thin_kinds,
                                                                                          first, again):
    # Noemi, 1 Dec 2026: "yes on the 8 plus threads (even more if possible)". Kinds visitors asked about whose answers
    # stay thin whatever they read: backfill reads each under 8 first, then again under 24, 7 days after a reading that
    # added threads, before the plan's list. They take places backfill had: the month's reads (66), its time, the day's
    # calls and its projection are the plain month's, under the 90% line; visitors' reads are the same.
    without_priority_kinds(monkeypatch)
    plain = simulate_month()
    counts: dict = {}
    kinds, highest, actual, visitors = simulate_month(thin_kinds=thin_kinds, counts=counts)
    assert (kinds, highest, actual, visitors) == plain and kinds == 66
    assert highest["cpu"] < config.FREE_TIER_SHARE and highest["memory"] < config.FREE_TIER_SHARE
    assert (counts["first"], counts["again"], counts["plan"]) == (first, again, kinds - first - again)
    assert min(counts["threads"].values()) >= config.ON_DEMAND_THIN_MOST_THREADS  # every one read to 24 or more
    gaps = [b - a for hours in counts["hours"].values() for a, b in zip(hours, hours[1:])]
    assert min(gaps) >= config.ON_DEMAND_THIN_AGAIN_DAYS * 24


def momentary_memory(work):
    """What `work` holds for a moment beyond what it leaves behind (its result included), traced, and its result."""
    tracemalloc.reset_peak()
    result = work()
    current, peak = tracemalloc.get_traced_memory()
    return peak - current, result


def test_the_job_never_holds_a_bundles_whole_text_while_it_reads_or_writes_it():
    big = ("A “curly” 😀 sentence, with a comma and {braces} and \"quotes\". " * 40)[:2400]
    items = {f"t{n:03d}": an_item(n, extraction=json.dumps({"mentions": [big] * 25}, ensure_ascii=False),
                                  thread=json.dumps({"c": [big] * 25}, ensure_ascii=False)) for n in range(60)}
    data = bundle_bytes(items)
    assert len(data) > 3_000_000
    store = BundleStore(OneBundle(data))

    def add(bundle: Bundle):
        bundle.threads["t999"] = an_item(999)

    tracemalloc.start()
    try:
        reading, read = momentary_memory(store.read)
        writing, written = momentary_memory(lambda: store.change(add))
        whole_parse, _ = momentary_memory(lambda: Bundle.from_json(json.loads(data)))
        whole_dumps, _ = momentary_memory(lambda: json.dumps(written.as_json(), ensure_ascii=False).encode("utf-8"))
    finally:
        tracemalloc.stop()
    assert len(read[0].threads) == 60 and len(written.threads) == 61
    assert whole_parse > 3 * len(data) and whole_dumps > 3 * len(data)  # what the old way took (the yardstick)
    assert reading < 0.25 * len(data)
    # 0.07 and 0.07 times the file on Noemi's computer, where the whole parse took 3.6 and json.dumps 6.3 (1 Dec 2026)
    assert writing < 0.5 * len(data)  # the read before the write included

# --- 9. A simulated month ---

# November as Cloud Monitoring counted it (the upkeep audit of 30 Nov 2026: the billing month so far, 29.3 days): the
# site 55,401 vCPU-seconds and 159,539 GiB-seconds (at 3 GiB), the plan job a run of about 2,170 vCPU-seconds and 4,200
# GiB-seconds a day (at 2 GiB), visitors' reading 5,852 seconds (the queue's count).
SITE_CPU_A_DAY, SITE_MEMORY_A_DAY = 55_401 / 29.3, 159_539 / 29.3
PLAN_CPU_A_RUN, PLAN_MEMORY_A_RUN = 2_170, 4_200
# The upkeep savings of the first deploy (PLAN 2.3), a month in dollars: the site no longer re-reads every kept comment
# ($0.47 CPU, $0.15 memory) and reads ahead only the quotes answers show ($0.13, $0.04); the plan runs every other day
# (half its runs) with a light run between (6.4 seconds of work on the frozen library, billed a minute and its start).
SITE_SAVED = {"cpu": 0.47 + 0.13, "memory": 0.15 + 0.04}
DAY_BETWEEN_SECONDS = 90
# The grown library: the frozen 2,781 threads, Tier 1's about 203 and a full bundle's 500 in the plan's library, the
# plan's time growing with them (about 1.25 times), rounded up.
PLAN_GROWTH = 1.3
# A read: an 8-thread kind about 1,100 seconds of the job (PLAN 2.2; November's fit predicts 14 to 17 minutes), 30
# Gemini calls at most, 8 threads into the bundle; visitors' reads as many as November's that were read (6).
READ_SECONDS, READ_CALLS, READ_THREADS, VISITOR_READS = 1_100, 30, 8, 6
DEPLOY_EVERY_DAYS = 14  # a data-only deploy every two weeks takes the bundle in (D6)


def simulate_month(start=datetime(2026, 12, 1, 8, 0, tzinfo=UTC), visitors_before: float = 0.0,
                   visitors_due: tuple[int, ...] = tuple(n * 5 * 24 + 15 for n in range(VISITOR_READS)),
                   thin_kinds: dict[str, int] | None = None, counts: dict | None = None):
    """December 2026 (31 days of Google's billing month), hour by hour: the site, the plan job and the reader in Cloud
    Monitoring's sums, visitors' reads, and a backfill read whenever the job's own rules (backfill_stop) and the
    free-tier guard's projection (engine.free_tier.project, visitors' reservation kept) allow one. A visitor asks at
    each hour of `visitors_due` (a visitor's read every five days, by default) and is read in the first hour the queue
    doesn't rest; past the month's first ON_DEMAND_GUARD_FREE_SECONDS of visitors' reading the read asks the guard,
    whose no rests all reading ON_DEMAND_GUARD_REST_HOURS (fix round, 1 Dec 2026). `visitors_before`: what visitors
    read in November (their reservation is twice that, at least 15,000). Returns the kinds backfill read, the highest
    share of each part the month was projected at, its actual share at the end, and visitors' reads, the guard's
    questions about them and its noes.

    With `thin_kinds` (1 Dec 2026, Noemi's "yes on the 8 plus threads (even more if possible)"): kinds visitors asked
    about, each with its threads at the month's start, whose answers the daily pre-check finds thin however many
    threads they get (the most reads the rule can ask for; one stand-in category, only names and threads matter). Each
    backfill read is then the one the job's own order picks (backfill_due: the visitors' kinds under 8 threads, then
    their re-reads under 24, 7 days after a reading that added threads, then the daily plan's thin list, made-up kinds
    here), adding READ_THREADS threads to its kind. `counts` gets the reads of each ("first": a visitors' kind under 8,
    "again": a re-read, "plan": the plan's list), each thin kind's threads at the month's end and the hours it was
    read."""
    prices = config.CLOUD_RUN_PRICES
    site_cpu = SITE_CPU_A_DAY - SITE_SAVED["cpu"] / 31 / prices["service"]["cpu"]
    site_memory = SITE_MEMORY_A_DAY - SITE_SAVED["memory"] / 31 / prices["service"]["memory"]
    site_key = ("cloud_run_revision", config.CLOUD_RUN_SITE)
    plan_key = ("cloud_run_job", config.CLOUD_RUN_PRECHECK)
    reader_key = ("cloud_run_job", config.CLOUD_RUN_READER)
    hours: list[dict] = []  # each hour's use, (billable, cpu, memory) per key

    def site_hour():
        return {site_key: (site_memory / 3 / 24, site_cpu / 24, site_memory / 24)}

    def plan_run(day: int):
        if day % 2 == 0:
            cpu = PLAN_CPU_A_RUN * PLAN_GROWTH
            return {plan_key: (cpu, cpu, PLAN_MEMORY_A_RUN * PLAN_GROWTH)}
        return {plan_key: (DAY_BETWEEN_SECONDS, DAY_BETWEEN_SECONDS, 2 * DAY_BETWEEN_SECONDS)}

    def read(seconds):
        return {reader_key: (seconds, seconds, seconds)}

    def add(into: dict, use: dict):
        for key, (billable, cpu, memory) in use.items():
            old = into.get(key, (0.0, 0.0, 0.0))
            into[key] = (old[0] + billable, old[1] + cpu, old[2] + memory)

    def reading(window: list[dict]) -> dict:
        sums: dict = {}
        for hour in window:
            add(sums, hour)
        return {key: Use(*values) for key, values in sums.items()}

    # The week before the month, at the same pace (backfill reading about two kinds a day, visitors their share).
    for h in range(7 * 24):
        hour = site_hour()
        if h % 24 == 20:
            add(hour, plan_run(h // 24))
        if h % 12 == 6:
            add(hour, read(READ_SECONDS + config.ON_DEMAND_START_SECONDS))
        hours.append(hour)
    before = len(hours)
    queue = Queue()
    queue.usage.update(month="2026-11", seconds=visitors_before, backfill_seconds=0.0, day="2026-11-30",
                       gemini_calls=0)
    queue.usage_now(start)
    counts = {} if counts is None else counts
    if thin_kinds is not None:
        for kind, threads in thin_kinds.items():
            record = Entry(key=f"everyday/{kind}/", category="everyday", product_type=kind,
                           subreddits=["BuyItForLife"], had=threads, asked=True, thin=True)
            record.finish(start - timedelta(days=31), found=0)  # read for a visitor before the month
            queue.entries.append(record)
        listed = [Entry(key=e.key, category=e.category, product_type=e.product_type, subreddits=list(e.subreddits),
                        had=e.had, backfill=True) for e in queue.entries]
        with_candidates(queue, listed + [made_up(f"made-up thing {n}") for n in range(100)], start.date().isoformat())
        counts.update(first=0, again=0, plan=0, threads={}, hours={kind: [] for kind in thin_kinds})
    bundle, kinds, waiting = 0, 0, 0
    visitors = {"read": 0, "asked": 0, "refused": 0}
    highest = {"cpu": 0.0, "memory": 0.0}
    resting_until = backfill_resting_until = None
    limit = free_tier.limits()
    for h in range(31 * 24):
        now = start + timedelta(hours=h)
        day = h // 24
        hour = site_hour()
        if h % 24 == 20:  # 04:00 in London, the plan job
            add(hour, plan_run(day))
        if day and day % DEPLOY_EVERY_DAYS == 0 and h % 24 == 0:
            bundle = 0
        usage = queue.usage_now(now)
        if h % 24 == 2:
            usage["gemini_calls"] = 0  # Gemini's day (8 am UTC, two hours after the month's cut at 6 am... as counted)
        hours.append(hour)
        month = reading(hours[before:])
        week = reading(hours[-7 * 24:])
        cpu, memory = free_tier.project(month, week, now, 0.0, float(usage.get("seconds", 0.0)))
        highest = {"cpu": max(highest["cpu"], cpu / config.FREE_TIER_DOLLARS["cpu"]),
                   "memory": max(highest["memory"], memory / config.FREE_TIER_DOLLARS["memory"])}
        ran = READ_SECONDS + config.ON_DEMAND_START_SECONDS
        waiting += h in visitors_due
        if resting_until is not None and now < resting_until:
            continue
        if float(usage["seconds"]) + ran >= config.ON_DEMAND_MONTH_SECONDS:
            continue  # the month's time is up
        visitors_seconds = float(usage["seconds"]) - float(usage["backfill_seconds"])
        if waiting and usage["gemini_calls"] + READ_CALLS <= config.ON_DEMAND_GEMINI_CALLS_A_DAY:
            if visitors_seconds + config.ON_DEMAND_START_SECONDS >= config.ON_DEMAND_GUARD_FREE_SECONDS:
                visitors["asked"] += 1
                cpu, memory = free_tier.project(month, week, now, PRODUCT_SECONDS, float(usage["seconds"]))
                if cpu >= limit["cpu"] or memory >= limit["memory"]:
                    visitors["refused"] += 1
                    resting_until = min(now + timedelta(hours=config.ON_DEMAND_GUARD_REST_HOURS),
                                        free_tier.next_month(now))
                    continue
            waiting -= 1
            visitors["read"] += 1
            usage["seconds"] += ran
            usage["gemini_calls"] += READ_CALLS
            bundle += READ_THREADS
            add(hour, read(ran))
            continue
        if backfill_resting_until is not None and now < backfill_resting_until:
            continue
        if backfill_stop(queue, now, bundle_threads=bundle) is not None:
            continue
        kept = max(0.0, on_demand.visitors_reservation(queue, now) - visitors_seconds)
        cpu, memory = free_tier.project(month, week, now, PRODUCT_SECONDS + kept, float(usage["seconds"]))
        if cpu >= limit["cpu"] or memory >= limit["memory"]:
            backfill_resting_until = now + timedelta(hours=config.ON_DEMAND_GUARD_BACKFILL_REST_HOURS)
            continue
        if thin_kinds is not None:
            queue.bundle_threads = bundle
            entry = backfill_due(queue, now)
            if entry is None:
                continue  # nothing to read
            record = queue.add(entry)
            record.finish(now, found=READ_THREADS)
            counts["again" if record.more else "first" if record.asked else "plan"] += 1
            if record.product_type in thin_kinds:
                counts["hours"][record.product_type].append(h)
        kinds += 1
        usage["seconds"] += ran
        usage["backfill_seconds"] += ran
        usage["gemini_calls"] += READ_CALLS
        bundle += READ_THREADS
        add(hour, read(ran))
    if thin_kinds is not None:
        shown = on_demand.threads_shown(queue)
        counts["threads"] = {kind: shown[("everyday", kind)] for kind in thin_kinds}
    month = reading(hours[before:])
    end = start + timedelta(days=31) - timedelta(seconds=1)
    actual = free_tier.project(month, reading(hours[-7 * 24:]), end, 0.0, 0.0)
    return kinds, highest, {"cpu": actual[0] / config.FREE_TIER_DOLLARS["cpu"],
                            "memory": actual[1] / config.FREE_TIER_DOLLARS["memory"]}, visitors


def test_a_simulated_month_reads_about_60_to_70_kinds_and_never_projects_over_90_percent():
    kinds, highest, actual, visitors = simulate_month()
    assert 60 <= kinds <= 70
    assert highest["cpu"] < config.FREE_TIER_SHARE and highest["memory"] < config.FREE_TIER_SHARE
    assert actual["cpu"] < config.FREE_TIER_SHARE and actual["memory"] < config.FREE_TIER_SHARE
    assert visitors == {"read": VISITOR_READS, "asked": 0, "refused": 0}


def test_a_simulated_month_after_a_46000_second_visitors_month_asks_the_guard_past_their_first_15000_seconds():
    # Fix round (1 Dec 2026, the review's free-tier finding 1): visitors read 46,000 seconds in November and ask for 3
    # kinds a day in December. They keep the whole month, so backfill reads nothing, and every read past their first
    # 15,000 seconds asks the guard (here 67 of 81 reads, at November's pace, all of them yes, till the month's time is
    # used); the month stays under the 90% line.
    kinds, highest, actual, visitors = simulate_month(visitors_before=46_000, visitors_due=tuple(range(3, 31 * 24, 8)))
    ran = READ_SECONDS + config.ON_DEMAND_START_SECONDS
    free = -(-config.ON_DEMAND_GUARD_FREE_SECONDS // ran)  # the reads that start under 15,000 seconds: 14
    assert kinds == 0 and visitors["read"] == config.ON_DEMAND_MONTH_SECONDS // ran == 81
    assert visitors["asked"] == visitors["read"] - free == 67 and visitors["refused"] == 0
    assert highest["cpu"] < config.FREE_TIER_SHARE and highest["memory"] < config.FREE_TIER_SHARE
    assert actual["cpu"] < config.FREE_TIER_SHARE and actual["memory"] < config.FREE_TIER_SHARE
