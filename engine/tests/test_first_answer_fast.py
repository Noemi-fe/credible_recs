"""No visitor waits past the deadline or sees an error page (F1, 1 Dec 2026, before the Show HN of 8 Dec).

On 1 Dec 2026 a visitor's "leather wallet" took 121.9 s on the live site and Firebase Hosting showed them its own error
page at 60 s, though ANSWER_DEADLINE_SECONDS is 45: the deadline only stopped new Reddit reads from starting, and
nothing bounded a read already under way or the engine's own work. These tests hold the answer to its deadline whatever
Reddit and the engine do.

Every page, clock and library here is made up: no test reaches the network.
"""

import threading
import time
import urllib.error

import pytest

from engine import web
from engine.live_check import LiveChecker
from engine.tests.test_live_check import QUOTE, URL, page
from engine.tests.test_live_check_pace import urls
from engine.tests.test_web import REQUEST, kettle_library


@pytest.fixture(autouse=True)
def nobody_waiting(monkeypatch):
    """Each test starts with no remembered answers and nobody queued, and leaves the answers' turn free."""
    web.clear_answer_cache()
    monkeypatch.setattr(web, "_visitors_waiting", 0)
    yield
    assert not web._answers_lock.locked(), "a test left the answers' turn taken"
    web.clear_answer_cache()


def wait_until(condition, seconds: float = 10.0) -> None:
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "waited too long for the test's own condition"
        time.sleep(0.005)


class HangingReddit:
    """Reddit that doesn't answer until `release` is set (a read hung on a quiet connection), then answers the page."""

    def __init__(self, body: str = QUOTE + " Still going strong."):
        self.release, self.body, self.asked = threading.Event(), body, []

    def __call__(self, url, headers):
        self.asked.append(url)
        self.release.wait(10)
        return 200, page(self.body), {}


def real_checker(tmp_path, fetch, **settings) -> LiveChecker:
    """A checker on the real clock (reads may really hang), with no spacing between reads unless asked."""
    return LiveChecker(cache_dir=tmp_path / "cache", fetch=fetch, **({"min_interval": 0} | settings))


# --- A read of Reddit is bounded by the time the answer has left ---

def test_a_visitors_read_that_hangs_is_given_up_when_the_answers_time_is_up(tmp_path):
    reddit = HangingReddit()
    live = real_checker(tmp_path, reddit)
    began = time.monotonic()
    result = live.check(URL, QUOTE, wait_at_most=0.3, back_within=0.3)
    took = time.monotonic() - began
    assert result.status == "later" and not result.show  # not read in time: never shown, never taken as gone
    assert 0.25 <= took < 0.8
    reddit.release.set()


def test_a_read_given_up_on_is_kept_when_reddit_answers_after_all(tmp_path):
    # The visitor's next try finds the check made: the read went on after the answer stopped waiting for it.
    reddit = HangingReddit()
    live = real_checker(tmp_path, reddit)
    assert live.check(URL, QUOTE, wait_at_most=0.2, back_within=0.2).status == "later"
    reddit.release.set()
    wait_until(lambda: live.checked_at(URL) is not None)
    again = live.check(URL, QUOTE, wait_at_most=0, back_within=0)
    assert again.show and len(reddit.asked) == 1  # from the kept check: Reddit was read once


def test_a_read_that_is_slow_and_then_fails_in_time_is_unknown_as_before(tmp_path):
    def slow_then_failing(url, headers):
        time.sleep(0.2)
        raise urllib.error.URLError("connection reset")

    live = real_checker(tmp_path, slow_then_failing)
    result = live.check(URL, QUOTE, wait_at_most=5, back_within=5)
    assert result.status == "unknown" and not result.show  # it came back in time, with nothing to show
    assert live.checked_at(URL) is None  # a failed read is never kept


def test_the_wait_for_reddits_turn_counts_toward_the_time_left(tmp_path):
    # Reads start at least 0.3 s apart. The second may start in time (0.3 s of 0.5 s left) but its page takes 0.4 s:
    # it would be back at 0.7 s, after the answer's time is up, so it is given up at 0.5 s.
    takes = iter([0.0, 0.4])

    def fetch(url, headers):
        time.sleep(next(takes))
        return 200, page(QUOTE), {}

    live = real_checker(tmp_path, fetch, min_interval=0.3)
    first, second = urls(2)
    assert live.check(first, QUOTE).show
    began = time.monotonic()
    result = live.check(second, QUOTE, wait_at_most=0.5, back_within=0.5)
    took = time.monotonic() - began
    assert result.status == "later" and 0.45 <= took < 1.0


def test_a_read_with_no_time_limit_is_waited_for_as_before(tmp_path):
    # The daily pre-check, this computer's own server and reading ahead give no time limit: a slow page is waited for.
    def slow(url, headers):
        time.sleep(0.3)
        return 200, page(QUOTE), {}

    live = real_checker(tmp_path, slow)
    began = time.monotonic()
    assert live.check(URL, QUOTE).show
    assert time.monotonic() - began >= 0.3


def test_a_read_back_in_time_is_used_at_once(tmp_path):
    def quick(url, headers):
        time.sleep(0.05)
        return 200, page(QUOTE), {}

    live = real_checker(tmp_path, quick)
    began = time.monotonic()
    assert live.check(URL, QUOTE, wait_at_most=5, back_within=5).show
    assert time.monotonic() - began < 1.0  # no waiting for the whole time left


# --- A visitor's answer is held to its deadline, whatever Reddit does ---

def test_a_visitors_answer_is_not_held_by_a_read_that_hangs(tmp_path, monkeypatch):
    # Every read hangs (Reddit answers after 10 s): the answer stops waiting at its deadline, never at the read's end.
    library = kettle_library(tmp_path)
    reddit = HangingReddit()
    monkeypatch.setattr(web, "live", real_checker(tmp_path, reddit))
    monkeypatch.setattr(web, "ANSWER_DEADLINE_SECONDS", 1.0)
    began = time.monotonic()
    response = web.answer_response(REQUEST, library, quiet=True, guarded=True)
    took = time.monotonic() - began
    reddit.release.set()
    assert reddit.asked  # its picks' comments were asked for
    assert took < 1.0 + 1.5  # its deadline and a little for the engine after it: never the reads' 10 s
    assert response[0] != 200  # and no quote was shown without its check
