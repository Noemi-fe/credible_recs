"""No visitor waits past the deadline or sees an error page (F1, 1 Dec 2026, before the Show HN of 8 Dec).

On 1 Dec 2026 a visitor's "leather wallet" took 121.9 s on the live site and Firebase Hosting showed them its own error
page at 60 s, though ANSWER_DEADLINE_SECONDS is 45: the deadline only stopped new Reddit reads from starting, and
nothing bounded a read already under way or the engine's own work. These tests hold the answer to its deadline whatever
Reddit and the engine do.

Every page, clock and library here is made up: no test reaches the network.
"""

import json
import threading
import time
import urllib.error

import pytest

from engine import web
from engine.live_check import LiveChecker
from engine.tests.test_live_check import QUOTE, URL, page
from engine.tests.test_live_check_pace import urls
from engine.tests.test_web import REQUEST, kettle_library
from engine.tests.test_web_public import PUBLIC, public_send, start, stop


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


# --- The visitor is answered by the deadline, however long the engine itself takes (mechanism 2) ---
# On 1 Dec 2026 the engine's own work was the long part: nothing bounded it. Here a made-up slow engine stands for it.

def short_deadline(monkeypatch, deadline: float = 0.6, slack: float = 0.3) -> None:
    monkeypatch.setattr(web, "ANSWER_DEADLINE_SECONDS", deadline)
    monkeypatch.setattr(web, "ANSWER_REPLY_SLACK_SECONDS", slack)


def slow_engine(monkeypatch, seconds: float) -> list[str]:
    """The engine taking `seconds` before its answer (a cold product type on the live site took over a minute); the
    requests it was asked, in order."""
    asked, real = [], web.answer_request

    def engine(request, library_dir, **settings):
        asked.append(request)
        time.sleep(seconds)
        return real(request, library_dir, **settings)

    monkeypatch.setattr(web, "answer_request", engine)
    return asked


def no_answer_under_way() -> None:
    """Waits for an answer still being worked out after its visitor was replied to."""
    wait_until(lambda: not web._answers_lock.locked())


def visitor(request: str, library) -> tuple[tuple[int, str, bytes], float]:
    began = time.monotonic()
    response = web.answer_response(request, library, quiet=True, guarded=True)
    return response, time.monotonic() - began


def code_of(response) -> str | None:
    return json.loads(response[2]).get("code")


def test_the_reply_time_fits_inside_hostings_sixty_seconds():
    # Firebase Hosting cuts a request at 60 s: the deadline and the slack after it come to 50 s at most.
    assert web.ANSWER_DEADLINE_SECONDS + web.ANSWER_REPLY_SLACK_SECONDS <= 50 < 60
    assert 1 <= web.CHECKING_RETRY_SECONDS <= 10


def test_a_visitor_is_answered_by_the_deadline_however_long_the_engine_takes(tmp_path, monkeypatch):
    library = kettle_library(tmp_path)
    short_deadline(monkeypatch)
    slow_engine(monkeypatch, 2.0)
    response, took = visitor(REQUEST, library)
    assert response[0] == 202 and code_of(response) == "checking"  # still being worked out: ask again shortly
    assert 0.85 <= took < 0.9 + 0.4  # the deadline and its slack, never the engine's 2 s
    no_answer_under_way()


def test_the_answer_worked_out_after_the_reply_is_there_for_the_next_try(tmp_path, monkeypatch):
    library = kettle_library(tmp_path)
    short_deadline(monkeypatch)
    asked = slow_engine(monkeypatch, 1.2)
    assert visitor(REQUEST, library)[0][0] == 202
    no_answer_under_way()  # it went on after the reply, and is remembered
    again, took = visitor(REQUEST, library)
    assert again[0] == 200 and json.loads(again[2])["answer"]["picks"] and took < 0.2
    assert asked == [REQUEST]  # worked out once


def test_asking_again_while_the_answer_is_worked_out_waits_for_that_answer(tmp_path, monkeypatch):
    library = kettle_library(tmp_path)
    short_deadline(monkeypatch)
    asked = slow_engine(monkeypatch, 1.5)
    assert visitor(REQUEST, library)[0][0] == 202  # at about 0.9 s
    again, took = visitor(REQUEST, library)  # at once: the answer under way is ready about 0.6 s later
    assert again[0] == 200 and took < 0.9
    assert asked == [REQUEST]  # never worked out twice, and the second visitor didn't queue for a turn of their own
    no_answer_under_way()


def test_an_answer_ready_in_time_is_sent_as_before(tmp_path, monkeypatch):
    library = kettle_library(tmp_path)
    short_deadline(monkeypatch, deadline=5.0)
    response, took = visitor(REQUEST, library)
    assert response[0] == 200 and json.loads(response[2])["answer"]["picks"]
    assert not web._answers_lock.locked()  # nothing left running


def test_an_answer_under_way_after_its_reply_still_takes_its_turn(tmp_path, monkeypatch):
    # One answer is worked out at a time, as before: a visitor with another request waits for it, within their limit.
    library = kettle_library(tmp_path)
    short_deadline(monkeypatch)
    monkeypatch.setattr(web, "BUSY_MAX_QUEUE_SECONDS", 0.2)
    slow_engine(monkeypatch, 2.0)
    assert visitor(REQUEST, library)[0][0] == 202
    other, took = visitor("a kettle for a small kitchen", library)
    assert other[0] == 503 and code_of(other) == "busy" and took < 1.0
    no_answer_under_way()


def test_local_mode_waits_for_a_slow_engine_as_before(tmp_path, monkeypatch):
    # This computer's own server: one visitor, nothing in front of it to cut a request.
    library = kettle_library(tmp_path)
    short_deadline(monkeypatch)
    slow_engine(monkeypatch, 1.2)
    began = time.monotonic()
    response = web.answer_response(REQUEST, library, quiet=True)
    assert response[0] == 200 and time.monotonic() - began >= 1.2


def test_a_checking_reply_over_http_says_when_to_ask_again(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "PUBLIC_HOST", "127.0.0.1")  # the tests never open a port to the network
    library = kettle_library(tmp_path)
    short_deadline(monkeypatch)
    slow_engine(monkeypatch, 1.5)
    server = start(web.make_server(port=0, library_dir=library, site=PUBLIC))
    try:
        status, headers, data = public_send(server, "/api/answer", {"request": REQUEST},
                                            headers={"Content-Type": "application/json"})
    finally:
        stop(server)
    assert status == 202 and data["code"] == "checking" and data["error"]
    assert headers["Retry-After"] == str(web.CHECKING_RETRY_SECONDS)
    no_answer_under_way()
