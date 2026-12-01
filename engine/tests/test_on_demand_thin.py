"""Thin answers keep being read (Noemi, 1 Dec 2026: "yes on the 8 plus threads (even more if possible)"), tests first.

1. A kind whose answer shows fewer than 3 picks is queued for a live read while it holds fewer than 8 threads (the
   library's and those read on demand), whatever ON_DEMAND_MIN_THREADS says, and the job reads it until it holds 8.

Every text is made up; every service is a stand-in (engine/tests/on_demand_fakes.py, fake_google.py): no test reaches
the network.
"""

import types
from datetime import timedelta

import pytest

from engine import config, on_demand
from engine.live_check import Bucket
from engine.on_demand import Entry, JobStarter, Outcome, Queue, QueueStore, SiteReader, entry_for
from engine.pipeline import answer_request
from engine.query import parse_query
from engine.tests.fake_google import FakeGoogle
from engine.tests.on_demand_fakes import NOW, Ticks
from engine.tests.test_on_demand_job import NAME, bucket, queued, run, the_queue
from engine.tests.test_on_demand_trigger import mixed_library
from engine.tests.test_pipeline import REQUEST

JOB = "projects/credible-picks/locations/europe-west1/jobs/credible-recs-reader"
TEAPOT = "teapot for loose leaf tea"
MORE = ("We've read only a little on Reddit about teapots so far, so we've started reading more: check back in about "
        "25 minutes.")


def site(tmp_path, google: FakeGoogle, min_threads: int = config.ON_DEMAND_MIN_THREADS, now=lambda: NOW) -> SiteReader:
    store = Bucket(NAME, request=google, clock=lambda: 0.0, prefix=on_demand.PREFIX)
    return SiteReader(store, tmp_path / "site", job=JobStarter(JOB, store, request=google), clock=Ticks(), now=now,
                      min_threads=min_threads)


def answered(request: str, own: int, picks: int, newest=None):
    """What the pipeline hands the site: module 1's reading, the threads about the kind, and an answer of `picks`."""
    answer = types.SimpleNamespace(needs_more_threads=picks < config.PICKS_SHOWN)
    return types.SimpleNamespace(query=parse_query(request), threads_available=own, own_threads_available=own,
                                 newest_own_thread=newest, answer=answer)


def queue_thin(google, request: str = TEAPOT, had: int = 6, thin: bool = True) -> Entry:
    entry = entry_for(parse_query(request), had=had, thin=thin)
    QueueStore(bucket(google)).change(lambda queue: queue.add(entry) and None)
    return entry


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
