"""A quick first read (E10 read-while-you-wait, 1 Dec 2026; Noemi's rule of 1 Dec 2026: "we need to look for it at the
same time if we haven't checked it already, and provide a sufficient and satisfying answer").

The quick read finds a request's threads with a few aimed searches (the kind's words, then the kind's and its defining
wish's, in its first two communities), reads the best few within a Gemini budget, sends every part of them to Gemini
together inside the free tier's per-minute limit, and checks every quote word for word as for any other thread.

Every service is a made-up stand-in (engine/tests/on_demand_fakes.py): no test reaches the network.
"""

import importlib.util
import json
from pathlib import Path

import pytest

from engine import quick_read
from engine.extract import Extraction, check_extraction
from engine.gemini_extract import GeminiClient
from engine.models import Thread
from engine.on_demand import entry_for
from engine.query import parse_query
from engine.quick_read import aimed_searches, choose, read_quickly, search
from engine.tests.on_demand_fakes import MISQUOTED, TEAPOT_THREADS, FakeArchive, FakeGemini, archive

TEAPOT = "teapot for loose leaf tea"  # teapot in r/tea and r/BuyItForLife; wishes "loose", "leaf"
MEASURE = Path(__file__).resolve().parents[2] / "eval" / "quick_read_measure.py"


def measure():
    """The step-1 measurement script (eval/quick_read_measure.py), loaded as eval/end_state.py's test loads its own."""
    spec = importlib.util.spec_from_file_location("quick_read_measure", MEASURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def teapot_query():
    return entry_for(parse_query(TEAPOT), had=0).query()  # the request as the reading job knows it


def parallel_gemini(fake: FakeGemini) -> GeminiClient:
    return GeminiClient(key="test-key", model="gemini-test", fetch=fake, sleep=lambda s: None, min_interval=0,
                        per_minute=15)


def test_the_aimed_searches_are_the_kinds_words_then_the_wishs_in_the_first_two_communities():
    query = teapot_query()
    assert query.subreddits[:2] == ["tea", "BuyItForLife"]
    assert aimed_searches(query) == [("tea", "teapot"), ("BuyItForLife", "teapot"),
                                     ("tea", "teapot loose"), ("BuyItForLife", "teapot loose")]
    # The wishes the hand-off names come first, when it names them (E5's defining wishes).
    assert aimed_searches(query, wishes=["leaf"])[2:] == [("tea", "teapot leaf"), ("BuyItForLife", "teapot leaf")]
    # No wish: the kind's words alone. One community: only there.
    plain = query.model_copy(update={"text": "teapot", "subreddits": ["tea"]})
    assert aimed_searches(plain, wishes=[]) == [("tea", "teapot")]


def test_the_searches_are_asked_once_each_and_a_failed_one_is_named_not_fatal(tmp_path):
    fake = FakeArchive()
    client = archive(tmp_path, fake)
    posts, log = search(client, aimed_searches(teapot_query()))
    assert sorted(p["id"] for p in posts) == sorted(TEAPOT_THREADS)  # each post once
    assert fake.searches() == 4 and [entry["found"] for entry in log] == [2, 1, 1, 0]
    assert all(entry["seconds"] >= 0 and entry["failed"] is None for entry in log)
    down = archive(tmp_path / "down", FakeArchive(down=True))
    posts, log = search(down, aimed_searches(teapot_query()))
    assert posts == [] and all(entry["failed"] for entry in log)


class BusyInTea(FakeArchive):
    """The archive answering its busy 422 ("Timeout. Maybe slow down a bit") to its first `times` searches in r/tea,
    then as usual."""

    def __init__(self, times: int):
        super().__init__()
        self.times = times

    def __call__(self, url, headers):
        from urllib.parse import parse_qs, urlparse

        query = parse_qs(urlparse(url).query)
        if "/posts/search" in url and query.get("subreddit") == ["tea"] and self.times:
            self.requests.append(url)
            self.times -= 1
            return 422, b'{"error": "Timeout. Maybe slow down a bit"}'
        return super().__call__(url, headers)


def test_a_search_still_busy_after_its_retry_is_asked_once_more_at_the_end_of_the_round(tmp_path):
    # Step 1 (1 Dec 2026): the archive's busy answers come and go within seconds.
    posts, log = search(archive(tmp_path, BusyInTea(times=2)), aimed_searches(teapot_query()))  # it, and its retry
    assert sorted(p["id"] for p in posts) == sorted(TEAPOT_THREADS)
    first = log[0]
    assert (first["subreddit"], first["term"], first["again"], first["failed"]) == ("tea", "teapot", True, None)
    assert first["calls"] == 3 and first["found"] == 2 and not any(entry["again"] for entry in log[1:])
    # Busy all along: each r/tea search is named as failed, and the rest of the round's posts are kept.
    posts, log = search(archive(tmp_path / "busy", BusyInTea(times=99)), aimed_searches(teapot_query()))
    assert [(entry["subreddit"], entry["again"], bool(entry["failed"])) for entry in log] == [
        ("tea", True, True), ("BuyItForLife", False, False), ("tea", True, True), ("BuyItForLife", False, False)]
    assert len(posts) == 1


def test_the_best_threads_are_chosen_within_the_calls_and_never_one_already_held(tmp_path):
    posts, _ = search(archive(tmp_path, FakeArchive()), aimed_searches(teapot_query()))
    query = teapot_query()
    best = choose(query, posts, skip=set(), threads=2, calls=10)
    assert len(best) == 2
    assert best[0]["id"] == "1tea003"  # it asks for advice, names the kind and the wish ("loose leaf")
    assert [p["id"] for p in choose(query, posts, skip={"1tea003"}, threads=5, calls=10)] == \
        [p["id"] for p in choose(query, posts, skip=set(), threads=5, calls=10) if p["id"] != "1tea003"]
    assert len(choose(query, posts, skip=set(), threads=5, calls=2)) == 2  # one call each: two fit


def test_a_quick_read_reads_extracts_in_parallel_and_checks_every_quote(tmp_path):
    fake_archive, fake_gemini = FakeArchive(), FakeGemini()
    steps = []
    read = read_quickly(teapot_query(), archive(tmp_path, fake_archive), parallel_gemini(fake_gemini),
                        work_dir=tmp_path / "work", skip=set(), threads=3, calls=10,
                        on_step=lambda stage, **detail: steps.append((stage, detail)))
    assert sorted(read.extracted) == sorted(TEAPOT_THREADS) and read.failed == {}
    assert read.gemini_calls == fake_gemini.calls == 3 and read.archive_calls == fake_archive.searches() + 3 * 2
    assert read.quotes_dropped == 1 and read.quotes_kept == 9  # the misquote is dropped, as everywhere
    for tid in read.extracted:
        thread = Thread.model_validate_json(read.threads[tid])
        extraction = Extraction.model_validate_json(read.extractions[tid])
        assert thread.read_from == "arctic_shift" and extraction.thread_id == tid
        assert all(m.comment_id != MISQUOTED[0] for m in check_extraction(extraction, thread).kept)
        assert (tmp_path / "work" / "threads" / f"{tid}.json").is_file()
        assert (tmp_path / "work" / "extracted" / f"{tid}.json").is_file()
    assert [stage for stage, _ in steps] == ["searching", "reading", "reading", "reading", "checking", "done"]
    assert steps[1][1] == {"threads": 3, "read": 0} and steps[-1][1]["threads"] == 3
    assert set(read.seconds) >= {"search", "read", "extract", "total"}
    assert len(read.searches) == 4 and len(read.read_seconds) == 3 and len(read.gemini_seconds) == 3


def test_nothing_found_reads_nothing_and_says_so(tmp_path):
    fake_gemini = FakeGemini()
    read = read_quickly(teapot_query(), archive(tmp_path, FakeArchive(threads=())), parallel_gemini(fake_gemini),
                        work_dir=tmp_path / "work", skip=set())
    assert read.chosen == [] and read.extracted == [] and fake_gemini.calls == 0 and read.candidates == 0


def test_the_days_gemini_limit_stops_the_read_with_what_it_has(tmp_path):
    fake_gemini = FakeGemini(daily_limit_after=1)
    read = read_quickly(teapot_query(), archive(tmp_path, FakeArchive()), parallel_gemini(fake_gemini),
                        work_dir=tmp_path / "work", skip=set(), threads=3, calls=10, workers=1)
    assert read.stopped and len(read.extracted) == 1 and len(read.not_sent) == 2


def test_the_measurement_never_writes_into_the_real_or_frozen_library(tmp_path):
    scratch_only = measure().scratch_only

    with pytest.raises(SystemExit):
        scratch_only(quick_read.REPO_ROOT / "data" / "library")
    with pytest.raises(SystemExit):
        scratch_only(quick_read.REPO_ROOT / "data" / "library" / "threads")
    with pytest.raises(SystemExit):
        scratch_only(tmp_path / "credible-recs-frozen" / "library-2026-11-30")
    assert scratch_only(tmp_path / "scratch") == tmp_path / "scratch"


def test_the_time_at_another_pace_is_worked_out_from_each_calls_own_time():
    at_pace, one_at_a_time = measure().at_pace, measure().one_at_a_time

    # Calls one after another, each `pace` seconds after the one before ended (Arctic Shift's client).
    assert at_pace([2.0, 3.0, 1.0], pace=10) == 2 + 3 + 1 + 2 * 10
    assert at_pace([], pace=10) == 0
    # Gemini one at a time: each call starts min_interval after the one before started.
    assert one_at_a_time([4.0, 9.0, 3.0], min_interval=6) == 6 + 9 + 3


def test_the_first_answers_top_three_that_survive_a_longer_read_are_counted():
    survivors = measure().survivors

    assert survivors(["A", "B", "C"], ["B", "D", "A"]) == 2
    assert survivors(["A"], ["A", "B", "C"]) == 1
    assert survivors([], ["A"]) == 0
    assert json.dumps(survivors(["A", "B", "C", "D"], ["D"])) == "0"  # only a first answer's top 3 count
