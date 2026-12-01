"""The reading job's quick first read (E10 read-while-you-wait, step 2, 1 Dec 2026).

A request the site marked for a quick read (a visitor waits on the page: Entry.quick) is read quickly before any other
step of the job: the aimed searches, the best few threads within a few Gemini calls, extracted together within the free
tier's minute, every quote checked word for word, and the threads put into the bundle in one write with their
extractions. Its stage is written to the queue as it goes, for the page. The normal read then reads the rest of the
request's threads, never one of the quick read's twice. A longer read gives way to a quick read that comes in, and
is taken up again without counting a try. The quick read keeps a visitor's read's limits: the month's time, the
free-tier guard past visitors' first seconds, Gemini's calls for the day, the bundle's size, a Gemini resting after a
busy spell.

Every service is a made-up stand-in (engine/tests/on_demand_fakes.py, fake_google.py): no test reaches the network.
"""

import json
import re
from datetime import timedelta

import pytest

from engine import on_demand
from engine.config import (
    ON_DEMAND_BUNDLE_MAX_THREADS, ON_DEMAND_GEMINI_BUSY_REST_MINUTES, ON_DEMAND_GEMINI_CALLS_A_DAY,
    ON_DEMAND_GEMINI_CALLS_A_MINUTE, ON_DEMAND_GUARD_FREE_SECONDS,
    QUICK_READ_ARCHIVE_PACE_SECONDS, QUICK_READ_BUSY_PAUSE_SECONDS, QUICK_READ_GEMINI_BUSY_PAUSES,
    QUICK_READ_GEMINI_PER_MINUTE, QUICK_READ_LOOK_SECONDS, QUICK_READ_TRIES,
)
from engine.live_check import Bucket
from engine.on_demand import (
    Bundle, Item, Queue, QueueStore, entry_for, quick_archive_client, quick_due, quick_pace, quick_wanted, reader_client,
    run_job,
)
from engine.query import parse_query
from engine.tests.fake_google import FakeGoogle
from engine.tests.on_demand_fakes import NOW, TEAPOT_THREADS, FakeArchive, FakeGemini, Ticks, archive, gemini
from engine.tests.test_on_demand_job import NAME, QUEUE, THREADS, TEAPOT, bucket, the_bundle, the_library, the_queue


class RecordingGoogle(FakeGoogle):
    """Google's stand-in, keeping the quick read's stage of every queue it is sent (one list per request key)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stages: dict[str, list[str]] = {}

    def __call__(self, method, url, headers, body=None, timeout=None):
        answer = super().__call__(method, url, headers, body, timeout)
        if method == "POST" and "queue.json" in url and answer[0] == 200:
            for entry in json.loads(body).get("entries", []):
                stage = (entry.get("quick") or {}).get("stage")
                said = self.stages.setdefault(entry["key"], [])
                if stage and (not said or said[-1] != stage):
                    said.append(stage)
        return answer


class GeminiNoting(FakeGemini):
    """FakeGemini, noting which thread each call was about (its comments' ids name it)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.threads: list[str] = []

    def __call__(self, url, headers, body):
        text = json.loads(body)["contents"][0]["parts"][0]["text"]
        ids = re.findall(r"^\[([a-z0-9]+)\] score", text, re.M)
        self.threads.append(next((tid for tid, (_, _, cs) in TEAPOT_THREADS.items()
                                  for cid, _, _ in cs if ids and cid == ids[0]), "?"))
        return super().__call__(url, headers, body)


def waiting_on_page(google, request=TEAPOT, had=0, **marks):
    """The site has queued a visitor's request and marked it for a quick read (the visitor waits on the page)."""
    entry = entry_for(parse_query(request), had=had, **marks)
    entry.quick = quick_wanted(entry)
    QueueStore(bucket(google)).change(lambda queue: queue.add(entry) and None)
    return entry


def queued_plain(google, request=TEAPOT, had=0, **marks):
    """Queued without the mark (a queue written before quick reads, or a request nobody waits for on the page)."""
    entry = entry_for(parse_query(request), had=had, **marks)
    QueueStore(bucket(google)).change(lambda queue: queue.add(entry) and None)
    return entry


def run(tmp_path, google, fake_archive=None, fake_gemini=None, ticks=None, **options):
    return run_job(bucket(google), the_library(tmp_path), archive(tmp_path, fake_archive or FakeArchive()),
                   gemini(fake_gemini or FakeGemini()), now=lambda: NOW, clock=ticks or Ticks(),
                   work_dir=tmp_path / "work", **options)


def aimed(fake: FakeArchive) -> list[tuple[str, str]]:
    """The searches the archive was asked, in order: (community, title words)."""
    from urllib.parse import parse_qs, urlparse

    asked = []
    for url in fake.requests:
        if "/posts/search" in url:
            query = parse_qs(urlparse(url).query)
            asked.append((query["subreddit"][0], query["title"][0]))
    return asked


def test_a_visitor_waiting_on_the_page_gets_a_quick_read_first_then_the_normal_read(tmp_path):
    google, fake_archive, fake_gemini = RecordingGoogle(), FakeArchive(), FakeGemini()
    entry = waiting_on_page(google)
    report = run(tmp_path, google, fake_archive, fake_gemini)
    # The aimed searches came first: the kind's words, then with its first wish, in its first two communities.
    assert aimed(fake_archive)[:4] == [("tea", "teapot"), ("BuyItForLife", "teapot"), ("tea", "teapot loose"),
                                       ("BuyItForLife", "teapot loose")]
    # Its stages, as the page saw them in the queue, in order.
    assert google.stages[entry.key] == ["wanted", "searching", "reading", "checking", "done"]
    queued = the_queue(google).find(entry.key)
    assert (queued.quick["stage"], queued.quick["threads"], queued.quick["read"], queued.quick["found"]) == \
        ("done", 3, 3, 3)
    # All three teapot threads went into the bundle with their extractions, in one write, for this request.
    bundle = the_bundle(google)
    assert sorted(bundle.threads) == sorted(TEAPOT_THREADS)
    assert all(item.extraction is not None and item.entry == entry.key for item in bundle.threads.values())
    # The normal read then found nothing more, never reading a thread twice; the request is done with the three.
    assert all(sum(f"ids={tid}" in url for url in fake_archive.requests) == 1 for tid in TEAPOT_THREADS)
    assert (queued.status, queued.found) == ("done", 3)
    assert report.quick_reads == ["teapot"] and report.threads_read == 3 and report.extracted == 3
    assert (report.quotes_kept, report.quotes_dropped) == (9, 1)  # the misquote dropped, as everywhere
    assert fake_gemini.calls == report.gemini_calls == 3 == the_queue(google).usage["gemini_calls"]


def test_the_quick_read_comes_before_threads_waiting_for_gemini_and_before_backfill(tmp_path):
    google, fake_gemini = FakeGoogle(), GeminiNoting()
    # A thread read earlier for another request of the kind waits for Gemini in the bundle, and a backfill waits.
    other = queued_plain(google, "teapot", backfill=True)
    thread = FakeArchive()
    from engine.tests.on_demand_fakes import archive as archive_client
    text = archive_client(tmp_path / "earlier", thread).get_thread("1tea001", "tea").model_dump_json()
    google.put(NAME, THREADS, json.dumps({"version": 1, "threads": {"1tea001": Item(
        thread=text, extraction=None, entry=other.key, product_type="teapot",
        added_at=NOW.isoformat()).as_json()}}).encode())
    waiting_on_page(google)
    run(tmp_path, google, FakeArchive(), fake_gemini)
    # The quick read's threads (the two the bundle doesn't hold) were extracted first, then the waiting one.
    assert set(fake_gemini.threads[:2]) == {"1tea002", "1tea003"} and fake_gemini.threads[2:] == ["1tea001"]


def test_a_longer_read_gives_way_to_a_quick_read_and_is_taken_up_again_without_counting_a_try(tmp_path):
    google = RecordingGoogle()
    first = queued_plain(google, "teapot")  # read normally: nobody waits on the page for it
    ticks = Ticks()
    later = {}

    class ArrivingMidRead(FakeArchive):
        """A visitor's request for a quick read comes in once the first read has made its first search."""

        def __call__(self, url, headers):
            ticks.now += QUICK_READ_LOOK_SECONDS  # each call takes a while
            if "/posts/search" in url and not later:
                later["entry"] = waiting_on_page(google, TEAPOT)
            return super().__call__(url, headers)

    fake = ArrivingMidRead()
    report = run(tmp_path, google, fake, ticks=ticks)
    quick = later["entry"]
    queue = the_queue(google)
    assert google.stages[quick.key][-1] == "done" and report.quick_reads == ["teapot"]
    assert any("gave way to a visitor's quick read" in note for note in report.notes)
    taken_up = queue.find(first.key)
    assert taken_up.status == "done" and taken_up.tries == 0 and taken_up.tried_at is None  # no try counted
    # The quick read's searches came between the first read's first search and its others.
    asked = aimed(fake)
    assert asked[1:5] == [("tea", "teapot"), ("BuyItForLife", "teapot"), ("tea", "teapot loose"),
                          ("BuyItForLife", "teapot loose")]


@pytest.mark.parametrize("calls_used, threads", [(ON_DEMAND_GEMINI_CALLS_A_DAY - 2, 2), (ON_DEMAND_GEMINI_CALLS_A_DAY, 0)])
def test_the_quick_read_takes_only_the_calls_the_day_has_left(tmp_path, calls_used, threads):
    google, fake_gemini = FakeGoogle(), FakeGemini()
    entry = waiting_on_page(google)
    QueueStore(bucket(google)).change(lambda queue: queue.usage_now(NOW).update(gemini_calls=calls_used))
    run(tmp_path, google, FakeArchive(), fake_gemini)
    quick = the_queue(google).find(entry.key).quick
    if threads:
        assert (quick["stage"], quick["found"]) == ("done", threads) and fake_gemini.calls == threads
    else:  # no call left today: no quick read; the normal read reads the archive, and reading rests for Gemini
        assert quick["stage"] == "none" and fake_gemini.calls == 0
    assert the_queue(google).resting_why == "gemini"


def test_past_visitors_free_seconds_the_guard_is_asked_and_its_no_rests_reading(tmp_path):
    from engine.free_tier import Verdict

    class Guard:
        def __init__(self):
            self.asked = []

        def allows(self, now, extra_seconds, reader_seconds):
            self.asked.append(extra_seconds)
            return Verdict(False, "projected past 90%", None, None)

    google, fake_gemini, guard = FakeGoogle(), FakeGemini(), Guard()
    entry = waiting_on_page(google)
    QueueStore(bucket(google)).change(
        lambda queue: queue.usage_now(NOW).update(seconds=ON_DEMAND_GUARD_FREE_SECONDS + 60))
    run(tmp_path, google, FakeArchive(), fake_gemini, guard=guard)
    queue = the_queue(google)
    assert len(guard.asked) == 1 and queue.resting_why == "guard" and fake_gemini.calls == 0
    assert queue.find(entry.key).quick["stage"] == "wanted"  # read quickly once reading starts again


def test_a_full_bundle_or_a_resting_gemini_leaves_the_request_to_its_normal_read(tmp_path):
    google = FakeGoogle()
    entry = waiting_on_page(google)
    QueueStore(bucket(google)).change(lambda queue: setattr(
        queue, "gemini_busy_until", (NOW + timedelta(minutes=10)).isoformat()) or None)
    fake_gemini = FakeGemini()
    report = run(tmp_path, google, FakeArchive(), fake_gemini)
    assert the_queue(google).find(entry.key).quick["stage"] == "none" and fake_gemini.calls == 0
    assert report.threads_read == 3  # the normal read read the archive meanwhile; Gemini's turn comes later

    full = FakeGoogle()
    later = waiting_on_page(full)
    threads = {f"1full{n:03d}": Item(thread="{}", extraction="{}", entry="other", product_type="kettle",
                                     added_at=NOW.isoformat()).as_json() for n in range(ON_DEMAND_BUNDLE_MAX_THREADS)}
    full.put(NAME, THREADS, json.dumps({"version": 1, "threads": threads}).encode())
    run(tmp_path / "full", full, FakeArchive(), FakeGemini())
    queue = the_queue(full)
    assert queue.find(later.key).quick["stage"] == "none" and queue.resting_why == "full"


@pytest.mark.parametrize("marks", [{"backfill": True}, {"more": True, "thin": True}, {"refresh": True}, {}])
def test_only_a_kind_not_read_yet_that_a_visitor_waits_for_gets_a_quick_read(tmp_path, marks):
    google, fake_archive = FakeGoogle(), FakeArchive()
    entry = entry_for(parse_query(TEAPOT), had=6 if marks.get("more") or marks.get("refresh") else 0, **marks)
    assert quick_wanted(entry) == (None if marks else {"stage": "wanted"})
    entry.quick = quick_wanted(entry)
    QueueStore(bucket(google)).change(lambda queue: queue.add(entry) and None)
    report = run(tmp_path, google, fake_archive, FakeGemini())
    assert report.quick_reads == ([] if marks else ["teapot"])


def test_a_request_queued_again_gets_its_quick_read_afresh_and_a_backfill_a_visitor_asks_for_gets_one():
    queue = Queue()
    first = entry_for(parse_query(TEAPOT), had=0)
    first.quick = {"stage": "done", "threads": 3, "read": 3, "found": 3, "tries": 1}
    queue.add(first)
    first.finish(NOW, found=3)
    again = entry_for(parse_query(TEAPOT), had=0)
    again.quick = quick_wanted(again)
    queued = queue.add(again)
    assert queued is first and queued.status == "waiting" and queued.quick == {"stage": "wanted"}

    backfill = entry_for(parse_query("teapot"), had=0, backfill=True)
    queue.add(backfill)
    assert backfill.quick is None and not quick_due(backfill)
    visitor = entry_for(parse_query("teapot"), had=0)
    visitor.quick = quick_wanted(visitor)
    mine = queue.add(visitor)
    assert mine is backfill and not mine.backfill and quick_due(mine)


@pytest.mark.parametrize("tries, read_quickly", [(QUICK_READ_TRIES - 1, True), (QUICK_READ_TRIES, False)])
def test_a_quick_read_a_stopped_run_left_half_way_is_tried_again_once(tmp_path, tries, read_quickly):
    google = FakeGoogle()
    entry = waiting_on_page(google)
    QueueStore(bucket(google)).change(
        lambda queue: queue.find(entry.key).quick.update(stage="reading", tries=tries, threads=3, read=1) or None)
    report = run(tmp_path, google, FakeArchive(), FakeGemini())
    quick = the_queue(google).find(entry.key).quick
    assert (report.quick_reads == ["teapot"]) is read_quickly
    assert quick["stage"] == ("done" if read_quickly else "none")
    assert the_queue(google).find(entry.key).status == "done"  # read either way


def test_nothing_found_quickly_leaves_the_normal_read_to_go_on(tmp_path):
    google = FakeGoogle()
    entry = waiting_on_page(google)
    report = run(tmp_path, google, FakeArchive(threads=()), FakeGemini())
    queued = the_queue(google).find(entry.key)
    assert queued.quick["stage"] == "none" and queued.quick["found"] == 0
    assert queued.status == "done" and queued.note == "no new threads in the archive"
    assert report.quick_reads == ["teapot"]


def test_the_reader_keeps_its_pace_and_a_quick_read_its_own_inside_the_free_tiers_minute(tmp_path):
    reader = reader_client()
    assert reader.min_interval == 60 / ON_DEMAND_GEMINI_CALLS_A_MINUTE
    assert reader.per_minute == ON_DEMAND_GEMINI_CALLS_A_MINUTE  # the quick read's calls count in its minute
    client = archive(tmp_path, FakeArchive())
    client.min_interval = 10.0  # the job's own archive client's pace
    before = reader.busy_pauses
    with quick_pace(client, reader):
        assert (reader.min_interval, reader.per_minute) == (0, QUICK_READ_GEMINI_PER_MINUTE)
        assert reader.busy_pauses == QUICK_READ_GEMINI_BUSY_PAUSES
        assert client.min_interval == QUICK_READ_ARCHIVE_PACE_SECONDS
        reader.per_minute = 9  # a 429 named a lower limit meanwhile
    assert client.min_interval == 10.0 and reader.min_interval == 60 / ON_DEMAND_GEMINI_CALLS_A_MINUTE
    assert reader.per_minute == 9 and reader.busy_pauses == before  # the lower limit stays


def test_the_quick_reads_archive_client_asks_a_busy_search_again_after_a_short_pause(tmp_path):
    from engine.arctic_shift import RETRY_PAUSE

    answers = [(422, b'{"error": "Timeout. Maybe slow down a bit"}'), (200, json.dumps({"data": []}).encode())]
    slept = []
    client = quick_archive_client(tmp_path / "cache", fetch=lambda url, headers: answers.pop(0), sleep=slept.append,
                                  clock=lambda: NOW)
    assert client.min_interval == QUICK_READ_ARCHIVE_PACE_SECONDS
    assert client.search_posts("tea", "teapot") == []
    assert QUICK_READ_BUSY_PAUSE_SECONDS in slept and RETRY_PAUSE not in slept


def test_a_busy_gemini_at_the_quick_read_is_a_busy_run_and_its_threads_wait_in_the_bundle(tmp_path):
    from engine.gemini_extract import GeminiClient, GeminiError

    google, asked = FakeGoogle(), []
    entry = waiting_on_page(google)

    def busy(url, headers, body):
        asked.append(url)
        raise GeminiError("Gemini answered 503: made-up high demand", status=503)

    client = GeminiClient(key="test-key", model="gemini-test", fetch=busy, sleep=lambda s: None, min_interval=0)
    report = run_job(bucket(google), the_library(tmp_path), archive(tmp_path, FakeArchive()), client, now=lambda: NOW,
                     clock=Ticks(), work_dir=tmp_path / "work")
    queue, items = the_queue(google), the_bundle(google).threads
    assert report.quick_reads == ["teapot"] and report.gemini_busy
    assert queue.find(entry.key).quick["stage"] == "none" and queue.find(entry.key).quick["found"] == 0
    # Its threads wait in the bundle for Gemini, none of their tries used, as any thread Gemini was busy at.
    assert sorted(items) == sorted(TEAPOT_THREADS)
    assert all(item.extraction is None and item.tries == 0 for item in items.values())
    assert sorted(item.busy for item in items.values()) == [0, 0, 1]
    assert queue.gemini_busy_runs == 1
    assert queue.gemini_busy_until == (NOW + timedelta(minutes=ON_DEMAND_GEMINI_BUSY_REST_MINUTES)).isoformat()
    # Each quick call was asked after the quick pauses only, and Gemini wasn't asked again in this run.
    assert len(asked) == len(TEAPOT_THREADS) * (1 + len(QUICK_READ_GEMINI_BUSY_PAUSES))
