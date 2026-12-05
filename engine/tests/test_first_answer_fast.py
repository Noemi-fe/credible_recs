"""No visitor waits past the deadline or sees an error page (F1, 1 Dec 2026, before the Show HN of 8 Dec).

On 1 Dec 2026 a visitor's "leather wallet" took 121.9 s on the live site and Firebase Hosting showed them its own error
page at 60 s, though ANSWER_DEADLINE_SECONDS is 45: the deadline only stopped new Reddit reads from starting, and
nothing bounded a read already under way or the engine's own work. These tests hold the answer to its deadline whatever
Reddit and the engine do.

Every page, clock and library here is made up: no test reaches the network.
"""

import json
import re
import threading
import time
import urllib.error
from types import SimpleNamespace

import pytest

from engine import pipeline, web
from engine.live_check import LiveChecker
from engine.read_ahead import ReadAhead
from engine.tests.test_live_check import QUOTE, URL, page
from engine.tests.test_live_check_pace import urls
from engine.tests.test_web import REQUEST, kettle_library
from engine.tests.test_web_busy import shown_links
from engine.tests.test_web_public import PUBLIC, function_body, public_send, script_of, start, stop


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


def test_a_read_waited_for_gives_way_as_soon_as_it_is_told_to(tmp_path):
    # An answer going on past its deadline gives way to a visitor waiting for their turn (mechanism 3): its read is
    # "later" at once, and goes on by itself as any read not waited for does.
    reddit = HangingReddit()
    live = real_checker(tmp_path, reddit)
    told = threading.Event()
    threading.Timer(0.2, told.set).start()
    began = time.monotonic()
    result = live.check(URL, QUOTE, wait_at_most=5, back_within=5, give_up=told.is_set)
    took = time.monotonic() - began
    reddit.release.set()
    assert result.status == "later" and 0.15 <= took < 0.6
    wait_until(lambda: live.checked_at(URL) is not None)  # its check is kept when Reddit answers


def test_a_read_with_no_thread_to_be_had_is_made_here_and_never_left_counted(tmp_path, monkeypatch):
    # The system can refuse a new thread (too many at once): the read is then made on the visitor's own thread, as
    # before 1 Dec 2026, and its turn is given back, never left counted as a read under way (Reddit's allowance would
    # look smaller for every read after it).
    class NoThread(threading.Thread):
        def start(self):
            raise RuntimeError("can't start new thread")

    from engine import live_check
    asked = []

    def quick(url, headers):
        asked.append(url)
        return 200, page(QUOTE), {}

    live = real_checker(tmp_path, quick)
    monkeypatch.setattr(live_check, "threading", SimpleNamespace(**(vars(threading) | {"Thread": NoThread})))
    assert live.check(URL, QUOTE, wait_at_most=5, back_within=5).show
    assert asked == [live_check.embed_url(URL)] and live._in_flight == 0

# --- A visitor's answer is held to its deadline, whatever Reddit does ---

def test_a_visitors_answer_is_not_held_by_a_read_that_hangs(tmp_path, monkeypatch):
    # Every read hangs (Reddit answers after 10 s): the visitor is replied to by their reply time (the deadline and its
    # slack, 0.6 + 0.3 s here), never at the reads' end. (Mechanism 1 alone gave up the reads at the deadline; since
    # mechanism 3 the picks' reads may go on after the reply while nobody else waits, the reply still on time.)
    library = kettle_library(tmp_path)
    reddit = HangingReddit()
    monkeypatch.setattr(web, "live", real_checker(tmp_path, reddit))
    monkeypatch.setattr(web, "ANSWER_DEADLINE_SECONDS", 0.6)
    monkeypatch.setattr(web, "ANSWER_REPLY_SLACK_SECONDS", 0.3)
    began = time.monotonic()
    response = web.answer_response(REQUEST, library, quiet=True, guarded=True)
    took = time.monotonic() - began
    reddit.release.set()
    assert reddit.asked  # its picks' comments were asked for
    assert took < 0.9 + 0.4  # never the reads' 10 s
    assert response[0] == 202 and code_of(response) == "checking"  # and no quote was shown without its check
    no_answer_under_way()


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


# --- The picks' checks carry on after the reply, and the visitor is told "checking", never "busy" (mechanism 3) ---

class SlowReddit:
    """Reddit answering each read with the comment's own words after `seconds` (and after `release`, when given)."""

    def __init__(self, library, seconds: float, release: threading.Event | None = None):
        self.bodies = {c["id"]: c["body"] for path in (library / "threads").glob("*.json")
                       for c in json.loads(path.read_text(encoding="utf-8"))["comments"]}
        self.seconds, self.release, self.read, self._lock = seconds, release, [], threading.Lock()

    def __call__(self, url, headers):
        comment_id = url.split("/comment/")[1].split("/")[0]
        if self.release is not None:
            self.release.wait(10)
        time.sleep(self.seconds)
        with self._lock:
            self.read.append(comment_id)
        return 200, page(self.bodies[comment_id]), {}


def slow_reddit(tmp_path, monkeypatch, library, seconds: float, release=None) -> tuple[SlowReddit, LiveChecker]:
    """The site's checker on a slow Reddit, one read at a time (the kettle answer's 9 comments take 9 reads in turn)."""
    reddit = SlowReddit(library, seconds, release)
    live = real_checker(tmp_path, reddit)
    monkeypatch.setattr(web, "live", live)
    monkeypatch.setattr(pipeline, "LIVE_CHECK_PARALLEL", 1)
    return reddit, live


def test_the_checks_may_go_on_after_the_reply_but_not_for_ever():
    assert web.ANSWER_DEADLINE_SECONDS + web.ANSWER_REPLY_SLACK_SECONDS < web.ANSWER_FINISH_SECONDS <= 180


def test_picks_not_checked_by_the_deadline_are_checked_on_and_the_visitor_is_told_checking(tmp_path, monkeypatch):
    library = kettle_library(tmp_path)
    short_deadline(monkeypatch)
    monkeypatch.setattr(web, "ANSWER_FINISH_SECONDS", 5.0)
    reddit, live = slow_reddit(tmp_path, monkeypatch, library, 0.15)  # 9 reads in turn: about 1.4 s
    response, took = visitor(REQUEST, library)
    assert response[0] == 202 and code_of(response) == "checking" and took < 0.9 + 0.4  # never "busy"
    no_answer_under_way()  # the picks' checks went on after the reply
    again, _ = visitor(REQUEST, library)
    data = json.loads(again[2])
    assert again[0] == 200 and len(data["answer"]["picks"]) == 3
    links = shown_links(data)
    assert links and all(live.checked_at(link) is not None for link in links)  # never a quote shown unchecked
    assert len(reddit.read) == len(set(reddit.read)) >= 9  # each comment read once


def test_an_answer_going_on_past_its_deadline_gives_way_to_a_visitor_waiting_for_their_turn(tmp_path, monkeypatch):
    library = kettle_library(tmp_path)
    short_deadline(monkeypatch)
    monkeypatch.setattr(web, "ANSWER_FINISH_SECONDS", 10.0)
    reddit, _ = slow_reddit(tmp_path, monkeypatch, library, 0.4)  # 9 reads in turn: 3.6 s
    assert visitor(REQUEST, library)[0][0] == 202  # at 0.9 s, its picks' checks going on
    other, took = visitor("what is the capital of France", library)  # needs no check: waits only for its turn
    assert other[0] == 200 and took < 1.0  # the answer under way gave way within a read, not after its 3.6 s
    no_answer_under_way()
    assert len(reddit.read) < 9  # its checks stopped there, those made kept for its visitor's next try


def test_the_checks_stop_at_the_finish_and_the_next_try_starts_afresh(tmp_path, monkeypatch):
    library = kettle_library(tmp_path)
    short_deadline(monkeypatch)
    monkeypatch.setattr(web, "ANSWER_FINISH_SECONDS", 1.5)
    release = threading.Event()
    reddit, live = slow_reddit(tmp_path, monkeypatch, library, 0.0, release)  # Reddit doesn't answer until released
    began = time.monotonic()
    assert visitor(REQUEST, library)[0][0] == 202
    no_answer_under_way()
    assert time.monotonic() - began < 1.5 + 0.6  # given up at the finish, not held by the reads
    release.set()  # Reddit answers: the read under way keeps its check
    wait_until(lambda: reddit.read)
    again = None
    for _ in range(20):  # each try reads what it can by its deadline and leaves the rest going on
        again, _ = visitor(REQUEST, library)
        if again[0] == 200:
            break
        no_answer_under_way()
    data = json.loads(again[2])
    assert again[0] == 200 and len(data["answer"]["picks"]) == 3
    assert all(live.checked_at(link) is not None for link in shown_links(data))


def test_an_answer_ended_without_its_picks_checked_says_checking_and_to_ask_again_in_20_seconds(tmp_path, monkeypatch):
    # Another visitor waits for a turn, so this answer stops at its deadline, its picks not all checked, before its
    # visitor's reply time: nothing goes on for them. They are told "checking" all the same, so the page asks again by
    # itself, but with a 503 and BUSY_RETRY_AFTER_SECONDS (20 s), not 5: each try is a whole answer worked out again, and
    # tries 5 s apart while Reddit's allowance is spent would keep the site's one processor busy for nothing.
    monkeypatch.setattr(web, "PUBLIC_HOST", "127.0.0.1")  # the tests never open a port to the network
    library = kettle_library(tmp_path)
    short_deadline(monkeypatch)
    reddit, _ = slow_reddit(tmp_path, monkeypatch, library, 1.0)  # a read is back after 1 s: past the 0.6 s deadline
    monkeypatch.setattr(web, "_visitors_waiting", 1)
    server = start(web.make_server(port=0, library_dir=library, site=PUBLIC))
    began = time.monotonic()
    try:
        status, headers, data = public_send(server, "/api/answer", {"request": REQUEST},
                                            headers={"Content-Type": "application/json"})
    finally:
        stop(server)
    assert time.monotonic() - began < 0.9 + 0.4
    assert status == 503 and data["code"] == "checking" and data["error"]
    assert headers["Retry-After"] == str(web.BUSY_RETRY_AFTER_SECONDS) == "20"
    no_answer_under_way()
    wait_until(lambda: reddit.read)  # the read given up on came back after all, and was kept


# --- Reading ahead gives way to visitors (mechanism 5) ---
# On the live site reading ahead runs at each keep-warm ping (engine/read_ahead.py): up to 48 reads in 6 s, never once
# Reddit says fewer than READ_AHEAD_KEEP (100) of its 200 are left in its 10 minutes. It holds no lock an answer needs
# for longer than a list update, but its reads took Reddit's allowance and turns from an answer under way.

def test_reading_ahead_reads_nothing_while_a_visitors_answer_is_worked_out(tmp_path):
    asked = []

    def fetch(url, headers):
        asked.append(url)
        return 200, page(QUOTE), {}

    live = real_checker(tmp_path, fetch)
    first, second = urls(2)
    with live.answering():
        assert live.read_if_free(first) == "later" and asked == []  # not read: still due at the next ping
        assert live.check(second, QUOTE).show  # the answer's own read goes as always
    assert live.read_if_free(first) == "read" and len(asked) == 2  # the answer done, reading ahead reads again


def test_a_saved_check_is_still_found_fresh_while_an_answer_is_worked_out(tmp_path):
    live = real_checker(tmp_path, lambda url, headers: (200, page(QUOTE), {}))
    assert live.check(URL, QUOTE).show
    with live.answering():
        assert live.read_if_free(URL) == "fresh"  # nothing to read, nothing taken from the answer


def visitors_reddit(library, hang: set[str] = frozenset()):
    """Reddit answering each read at once with the comment's words (the library's, or a made-up one for a comment
    outside it), except the comments in `hang`, which hang until `release` is set; and the comments read, in order."""
    bodies = {c["id"]: c["body"] for path in (library / "threads").glob("*.json")
              for c in json.loads(path.read_text(encoding="utf-8"))["comments"]}
    release, read = threading.Event(), []

    def fetch(url, headers):
        comment = url.split("/comment/")[1].split("/")[0]
        if comment in hang:
            release.wait(10)
        read.append(comment)
        return 200, page(bodies.get(comment, QUOTE)), {}

    return fetch, release, read


def ahead_link(comment: str) -> str:
    return f"https://www.reddit.com/r/BuyItForLife/comments/1other/x/{comment}/"


def test_a_ping_while_a_visitors_answer_is_worked_out_leaves_reddit_to_the_answer(tmp_path, monkeypatch):
    library = kettle_library(tmp_path)
    fetch, _, read = visitors_reddit(library)
    live = real_checker(tmp_path, fetch)
    monkeypatch.setattr(web, "live", live)
    ahead = ReadAhead(live)
    ahead.shown([ahead_link("ahead0")])  # due at the next ping
    monkeypatch.setattr(web, "read_ahead", ahead)
    slow_engine(monkeypatch, 0.6)  # the answer is being worked out when the ping comes
    answered = threading.Thread(target=visitor, args=(REQUEST, library))
    answered.start()
    wait_until(lambda: live.answers_under_way)
    reading = ahead.on_ping()
    assert reading.read == 0 and reading.put_off and reading.left == 1 and read == []  # gave way: still due
    answered.join(10)
    no_answer_under_way()
    assert read and "ahead0" not in read  # the answer's own reads
    assert ahead.on_ping().read == 1 and read[-1] == "ahead0"  # the next ping reads it


def test_reading_ahead_never_holds_what_a_visitors_answer_needs(tmp_path, monkeypatch):
    # A ping's reads hang on Reddit while a visitor asks: the visitor's answer is worked out, checked and sent as if no
    # ping were under way (its own reads, the checker, the list of the comments it showed).
    library = kettle_library(tmp_path)
    ahead_comments = [f"ahead{n}" for n in range(8)]
    fetch, release, _ = visitors_reddit(library, set(ahead_comments))
    live = real_checker(tmp_path, fetch)
    monkeypatch.setattr(web, "live", live)
    ahead = ReadAhead(live)
    ahead.shown([ahead_link(comment) for comment in ahead_comments])
    monkeypatch.setattr(web, "read_ahead", ahead)
    pinged = threading.Thread(target=ahead.on_ping)
    pinged.start()
    wait_until(lambda: live.spare() is None and live._in_flight == 8)  # its eight reads under way, hanging
    response, took = visitor(REQUEST, library)
    assert response[0] == 200 and took < 1.0
    assert len(json.loads(response[2])["answer"]["picks"]) == 3
    release.set()
    pinged.join(10)
    no_answer_under_way()


# --- The page asks again by itself, with a quiet line, never an error (mechanism 4) ---

def page_script() -> str:
    return web.search_page(PUBLIC).decode("utf-8")


def test_the_page_has_a_quiet_line_for_an_answer_still_being_checked_and_says_who_proposed_it():
    lines = page_script().splitlines()
    at = next(n for n, line in enumerate(lines) if re.match(r'\s*checking: "', line))
    wording = re.match(r'\s*checking: "(.*?)"', lines[at]).group(1)
    # Changed on purpose 5 Dec 2026 (no re-checks, Noemi's rule of 2 Dec 2026): it was "Checking the quotes on Reddit…".
    assert wording == "Still working on your answer\u2026"
    nearby = " ".join(lines[at:at + 2])
    assert "5 Dec 2026" in nearby and "PROPOSED" in nearby
    assert not re.search("[\u2014\u2013;]", wording)  # the page's voice: no dashes, no semicolons


def test_the_page_asks_again_after_the_servers_retry_after_for_up_to_three_minutes():
    script = page_script()
    assert 'data.code === "checking"' in script  # the reply that means "still being worked out"
    assert 'response.headers.get("Retry-After")' in script  # asked again when the server says
    assert re.search(r"const CHECK_FOR_MS = 180000;", script)  # and for 3 minutes at most, then the busy notice
    assert "LABELS.checking" in script


def test_the_page_asks_again_when_hosting_gave_up_on_a_busy_site():
    # On 1 Dec 2026 Cloud Run held the site's other requests while one answer kept its one processor busy (a ping 56 s,
    # an answer 26 s) and Hosting gives up on a request after 60 s with its own error page, which isn't the site's JSON:
    # the page asks again quietly, as for "checking", instead of saying something went wrong. So too for a 429 from Cloud
    # Run itself, should it give up on a request it held (the site's own 429 says "too_many_requests" and is shown).
    script = page_script()
    assert "!data.code && response.status >= 429" in script


def test_a_first_busy_is_asked_again_quietly_as_checking_is():
    # FX1, 1 Dec 2026 (the review's second finding): when a reading was ready, the page asked for its answer while another
    # answer held the turn; the first reply was "busy", and the page showed the busy notice in place of the reading's
    # steps and never asked again, so the visitor didn't get the answer they had waited minutes for. Only a "busy" after
    # a "checking" was asked again. Now a first "busy" is asked again as "checking" is: after its Retry-After, with the
    # same quiet line, for 3 minutes at most, then the busy notice.
    fetching = function_body(script_of(page_script()), "async function fetchAnswer(request, signal)")
    asks_again = next(line for line in fetching.splitlines() if "break;" in line and '"checking"' in line)
    assert 'data.code === "busy"' in asks_again and "since &&" not in asks_again
    assert "since = since || Date.now();" in fetching  # the 3 minutes count from the first reply that is asked again
    assert "status.textContent = LABELS.checking;" in fetching  # the existing quiet line: no new words
    assert 'if (Date.now() - since + wait >= CHECK_FOR_MS) { data.code = data.code && "busy"; break; }' in fetching


# --- Acceptance: no visitor's reply over 50 s, whatever the fakes do (1 Dec 2026, F1) ---
# Every reply comes within ANSWER_DEADLINE_SECONDS + ANSWER_REPLY_SLACK_SECONDS of the request coming in, queue included
# (a visitor waits at most BUSY_MAX_QUEUE_SECONDS for a turn, inside that). On the live site 45 + 5 = 50 s: run here with
# the same shape at a small scale (0.6 + 0.3 s, a 0.4 s queue), three visitors at once over HTTP, with the slowest fakes:
# an engine that takes far longer than the deadline (asleep, or busy on the processor as a cold product type is), Reddit
# that never answers, that answers slowly then fails, whose allowance is spent for 10 minutes, and a ping reading ahead
# with every read hanging. A reply may come up to 0.4 s late here for the test machine's threads; none may come later.

def test_no_reply_takes_longer_than_50_seconds_on_the_live_site():
    assert web.ANSWER_DEADLINE_SECONDS + web.ANSWER_REPLY_SLACK_SECONDS == 50
    assert web.BUSY_MAX_QUEUE_SECONDS < web.ANSWER_DEADLINE_SECONDS  # the queue counts inside the deadline


def comment_bodies(library) -> dict[str, str]:
    return {c["id"]: c["body"] for path in (library / "threads").glob("*.json")
            for c in json.loads(path.read_text(encoding="utf-8"))["comments"]}


def slowest(scenario: str, library, release: threading.Event):
    """The fake Reddit for `scenario` (each read's fetch), and the engine's own delay: (fetch, engine seconds, busy)."""
    bodies = comment_bodies(library)

    def words(url):
        return page(bodies.get(url.split("/comment/")[1].split("/")[0], QUOTE))

    def quick(url, headers):
        return 200, words(url), {}

    def hanging(url, headers):
        release.wait(10)
        return 200, words(url), {}

    def slow_then_failing(url, headers):
        time.sleep(1.0)
        raise urllib.error.URLError("connection reset")

    def spent(url, headers):  # Reddit says nothing is left until its 10 minutes end
        return 200, words(url), {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "600"}

    return {"engine asleep": (quick, 3.0, False), "engine on the processor": (quick, 3.0, True),
            "reads hang": (hanging, 0.0, False), "reads slow then failing": (slow_then_failing, 0.0, False),
            "allowance spent": (spent, 0.0, False), "reading ahead hanging": (hanging, 0.0, False)}[scenario]


@pytest.mark.parametrize("scenario", ["engine asleep", "engine on the processor", "reads hang",
                                      "reads slow then failing", "allowance spent", "reading ahead hanging"])
def test_every_visitor_is_replied_to_by_the_deadline_and_its_slack_with_the_slowest_fakes(tmp_path, monkeypatch,
                                                                                         scenario):
    monkeypatch.setattr(web, "PUBLIC_HOST", "127.0.0.1")  # the tests never open a port to the network
    library = kettle_library(tmp_path)
    short_deadline(monkeypatch)
    monkeypatch.setattr(web, "BUSY_MAX_QUEUE_SECONDS", 0.4)
    monkeypatch.setattr(web, "ANSWER_FINISH_SECONDS", 2.0)
    release = threading.Event()
    fetch, engine_seconds, on_the_processor = slowest(scenario, library, release)
    live = real_checker(tmp_path, fetch)
    monkeypatch.setattr(web, "live", live)
    real_engine = web.answer_request

    def engine(request, library_dir, **settings):
        end = time.monotonic() + engine_seconds
        while on_the_processor and time.monotonic() < end:
            sum(range(1000))  # Python's own work, holding the processor as a cold answer does
        time.sleep(max(0.0, end - time.monotonic()))
        return real_engine(request, library_dir, **settings)

    monkeypatch.setattr(web, "answer_request", engine)
    pinged = None
    if scenario == "reading ahead hanging":
        ahead = ReadAhead(live)
        ahead.shown([ahead_link(f"ahead{n}") for n in range(8)])
        monkeypatch.setattr(web, "read_ahead", ahead)
        pinged = threading.Thread(target=ahead.on_ping)
        pinged.start()
        wait_until(lambda: live._in_flight == 8)
    server = start(web.make_server(port=0, library_dir=library, site=PUBLIC))
    replies = {}

    def ask(n: int, request: str) -> None:
        began = time.monotonic()
        status, _, data = public_send(server, "/api/answer", {"request": request}, client=f"203.0.113.{n + 1}",
                                      headers={"Content-Type": "application/json"})
        replies[request] = (time.monotonic() - began, status, data.get("code"))

    try:
        visitors = [threading.Thread(target=ask, args=(n, request)) for n, request in
                    enumerate([REQUEST, REQUEST + " for tea", REQUEST + " for my mum"])]
        for each in visitors:
            each.start()
        for each in visitors:
            each.join(10)
    finally:
        stop(server)
        release.set()
    assert len(replies) == 3
    for took, status, code in replies.values():
        assert took < 0.6 + 0.3 + 0.4, (scenario, took, status, code)
        assert (status, code) in {(200, None), (202, "checking"), (503, "checking"), (503, "busy")}
    if pinged is not None:
        pinged.join(10)
    no_answer_under_way()


# --- Visitors asking for an answer already under way never hold every place (FX1, 1 Dec 2026) ---
# The review of 1 Dec 2026 found that a visitor whose request was already being worked out waited for that answer as
# long as their own reply time (50 s on the live site) and was never counted in the queue: one slow request asked by many
# visitors held all 8 of Cloud Run's places, and the pages, the keep-warm ping and every other answer waited behind them.
# Now such a visitor (a follower) is held ANSWER_FOLLOW_SECONDS at most, then told "checking" (the page asks again), and
# the followers held count against BUSY_MAX_WAITING with the visitors waiting for a turn: past it, "checking" at once,
# to ask again in BUSY_RETRY_AFTER_SECONDS (a 503), so the page's three minutes of asking stay inside the rate limit.

def held_engine(monkeypatch) -> tuple[threading.Event, threading.Event]:
    """The engine held until `release` is set (the first answer after a library change: about 2 minutes on the live
    site); `started` is set once it runs."""
    started, release, real = threading.Event(), threading.Event(), web.answer_request

    def engine(request, library_dir, **settings):
        started.set()
        assert release.wait(30)
        return real(request, library_dir, **settings)

    monkeypatch.setattr(web, "answer_request", engine)
    return started, release


def asking(request: str, library, replies: dict, name) -> threading.Thread:
    """A visitor of the public site asking on a thread of their own; their reply lands in replies[name]."""
    def ask():
        replies[name] = web.answer_response(request, library, quiet=True, guarded=True)

    thread = threading.Thread(target=ask)
    thread.start()
    return thread


def test_the_follow_limit_is_about_two_of_the_pages_tries():
    assert web.ANSWER_FOLLOW_SECONDS == 2 * web.CHECKING_RETRY_SECONDS
    assert web.ANSWER_FOLLOW_SECONDS < web.ANSWER_DEADLINE_SECONDS + web.ANSWER_REPLY_SLACK_SECONDS


def test_a_visitor_asking_for_an_answer_under_way_is_held_a_short_while_then_told_checking(tmp_path, monkeypatch):
    library = kettle_library(tmp_path)
    monkeypatch.setattr(web, "ANSWER_DEADLINE_SECONDS", 30.0)  # the reply time is far off: only the follow limit replies
    monkeypatch.setattr(web, "ANSWER_FOLLOW_SECONDS", 0.2)
    started, release = held_engine(monkeypatch)
    replies = {}
    first = asking(REQUEST, library, replies, "first")
    try:
        assert started.wait(10)
        follower = asking(REQUEST, library, replies, "follower")
        follower.join(5)  # held 0.2 s; before FX1, until its reply time, 30 s
        assert not follower.is_alive()
        assert replies["follower"][0] == 202 and code_of(replies["follower"]) == "checking"
        assert web._answers_lock.locked() and not release.is_set()  # the answer is still under way
    finally:
        release.set()
    first.join(10)
    assert replies["first"][0] == 200  # the visitor who started it is answered as before
    no_answer_under_way()


def test_followers_hold_at_most_the_queues_places_and_the_rest_are_told_checking_at_once(tmp_path, monkeypatch):
    # Changed for FX1b (finding X-1 of the review of 1 Dec 2026): followers may hold at most BUSY_MAX_WAITING - 1 places,
    # not all BUSY_MAX_WAITING, so one place stays for a visitor waiting for a turn (see the next test). The cap here,
    # the visitors turned away and the final replies are asserted at that new value; the refused "busy" visitor of FX1
    # is now a visitor waiting for a turn, tested below.
    library = kettle_library(tmp_path)
    monkeypatch.setattr(web, "ANSWER_DEADLINE_SECONDS", 30.0)
    monkeypatch.setattr(web, "ANSWER_FOLLOW_SECONDS", 30.0)  # the followers held stay held while the test looks
    monkeypatch.setattr(web, "_followers_held", 0, raising=False)
    started, release = held_engine(monkeypatch)
    replies = {}
    first = asking(REQUEST, library, replies, "first")
    held, more = [], []
    cap = web.BUSY_MAX_WAITING - 1
    try:
        assert started.wait(10)
        held = [asking(REQUEST, library, replies, n) for n in range(cap)]
        wait_until(lambda: web._followers_held == cap)
        more = [asking(REQUEST, library, replies, n) for n in range(10, 30)]  # the probe's crowd: 20 more
        for each in more:
            each.join(5)
        assert not any(each.is_alive() for each in more)  # none held: told at once, to ask again in 20 s
        assert all(replies[n][0] == 503 and code_of(replies[n]) == "checking" for n in range(10, 30))
        assert "20 seconds" in json.loads(replies[10][2])["error"]
        assert web._followers_held == cap  # never more
    finally:
        release.set()
    for each in [first, *held]:
        each.join(10)
    assert all(replies[n][0] == 200 for n in ["first", *range(cap)])  # the answer, when it came
    assert web._followers_held == 0
    no_answer_under_way()


def test_followers_hold_at_most_one_place_fewer_than_the_queue_so_a_visitor_waiting_for_a_turn_can_join(tmp_path,
                                                                                                          monkeypatch):
    # FX1b (finding X-1): followers held in all of the queue's places refused every other visitor "busy" before it was
    # counted as waiting, so an answer past its deadline never saw it and never gave way. One place always stays free.
    library = kettle_library(tmp_path)
    monkeypatch.setattr(web, "ANSWER_DEADLINE_SECONDS", 30.0)
    monkeypatch.setattr(web, "ANSWER_FOLLOW_SECONDS", 30.0)
    monkeypatch.setattr(web, "BUSY_MAX_QUEUE_SECONDS", 30.0)
    monkeypatch.setattr(web, "_followers_held", 0, raising=False)
    started, release = held_engine(monkeypatch)
    replies = {}
    first = asking(REQUEST, library, replies, "first")
    threads = []
    try:
        assert started.wait(10)
        threads = [asking(REQUEST, library, replies, n) for n in range(web.BUSY_MAX_WAITING + 2)]  # more than the places
        # each is either held or already told "checking": none is left unplaced (events, not sleeps)
        wait_until(lambda: web._followers_held + len(replies) == web.BUSY_MAX_WAITING + 2)
        assert web._followers_held == web.BUSY_MAX_WAITING - 1  # never all of the places
        waiting = asking("a kettle for a small kitchen", library, replies, "waiting")
        threads.append(waiting)
        wait_until(lambda: web._visitors_waiting == 1)  # counted at once, not refused "busy"
        assert "waiting" not in replies
    finally:
        release.set()
    for each in [first, *threads]:
        each.join(20)
    assert replies["waiting"][0] == 200  # its turn came
    assert web._followers_held == 0 and web._visitors_waiting == 0
    no_answer_under_way()


def test_followers_never_hold_a_place_when_the_queue_has_only_one(tmp_path, monkeypatch):
    # The cap never goes below 0: with a queue of one place, a follower is told "checking" at once.
    library = kettle_library(tmp_path)
    monkeypatch.setattr(web, "BUSY_MAX_WAITING", 1)
    monkeypatch.setattr(web, "ANSWER_DEADLINE_SECONDS", 30.0)
    monkeypatch.setattr(web, "ANSWER_FOLLOW_SECONDS", 30.0)
    monkeypatch.setattr(web, "_followers_held", 0, raising=False)
    started, release = held_engine(monkeypatch)
    replies = {}
    first = asking(REQUEST, library, replies, "first")
    try:
        assert started.wait(10)
        follower = asking(REQUEST, library, replies, "follower")
        follower.join(5)
        assert not follower.is_alive()
        assert replies["follower"][0] == 503 and code_of(replies["follower"]) == "checking"
        assert web._followers_held == 0
    finally:
        release.set()
    first.join(10)
    no_answer_under_way()


def test_followers_in_every_place_stop_the_answer_past_its_deadline_giving_way(tmp_path, monkeypatch):
    # The review's probe for X-1 (fx1-result.json), kept as a test: a crowd following one answer going on past its
    # deadline must not stop it giving way to a visitor waiting for a turn (F1's rule).
    library = kettle_library(tmp_path)
    short_deadline(monkeypatch)  # deadline 0.6 s, reply at 0.9 s
    monkeypatch.setattr(web, "ANSWER_FINISH_SECONDS", 10.0)
    monkeypatch.setattr(web, "_followers_held", 0, raising=False)
    reddit, _ = slow_reddit(tmp_path, monkeypatch, library, 0.4)  # 9 reads in turn: 3.6 s
    assert visitor(REQUEST, library)[0][0] == 202  # at 0.9 s, its picks' checks going on past the deadline
    monkeypatch.setattr(web, "ANSWER_DEADLINE_SECONDS", 30.0)  # the followers' own reply time is far off
    replies, followers = {}, []
    for n in range(web.BUSY_MAX_WAITING):  # the crowd asking the same popular request (the page's tries)
        def ask(n=n):
            replies[n] = web.answer_response(REQUEST, library, quiet=True, guarded=True)
        followers.append(threading.Thread(target=ask))
        followers[-1].start()
    # each follower is held or already told "checking" (no sleeps): the crowd has taken all the places it may
    wait_until(lambda: web._followers_held + len(replies) == web.BUSY_MAX_WAITING)
    read_before = len(reddit.read)
    other, took = visitor("what is the capital of France", library)  # needs no check: waits only for its turn
    for each in followers:
        each.join(10)
    no_answer_under_way()
    # F1's rule: an answer past its deadline gives way at once to a visitor who waits for a turn
    assert other[0] == 200 and took < 1.0
    assert len(reddit.read) < 9, (read_before, len(reddit.read))


def test_a_visitor_waiting_for_a_turn_and_the_followers_share_the_queue(tmp_path, monkeypatch):
    # The other way round: a visitor waits for their turn behind the answer under way, so one place fewer is left for
    # those following it.
    library = kettle_library(tmp_path)
    monkeypatch.setattr(web, "ANSWER_DEADLINE_SECONDS", 30.0)
    monkeypatch.setattr(web, "ANSWER_FOLLOW_SECONDS", 30.0)
    monkeypatch.setattr(web, "BUSY_MAX_QUEUE_SECONDS", 30.0)
    monkeypatch.setattr(web, "_followers_held", 0, raising=False)
    started, release = held_engine(monkeypatch)
    replies = {}
    first = asking(REQUEST, library, replies, "first")
    threads = []
    try:
        assert started.wait(10)
        threads.append(asking("a kettle for a small kitchen", library, replies, "waiting"))
        wait_until(lambda: web._visitors_waiting == 1)
        threads += [asking(REQUEST, library, replies, n) for n in range(web.BUSY_MAX_WAITING - 1)]
        wait_until(lambda: web._followers_held == web.BUSY_MAX_WAITING - 1)
        late = asking(REQUEST, library, replies, "late")
        late.join(5)
        assert not late.is_alive() and replies["late"][0] == 503 and code_of(replies["late"]) == "checking"
    finally:
        release.set()
    for each in [first, *threads]:
        each.join(20)
    assert replies["waiting"][0] == 200  # their turn came, as before
    no_answer_under_way()


def test_three_minutes_of_the_pages_asking_stay_inside_the_rate_limit():
    # A follower never held asks again after BUSY_RETRY_AFTER_SECONDS, one held after ANSWER_FOLLOW_SECONDS and
    # CHECKING_RETRY_SECONDS: either way the page's CHECK_FOR_MS of asking is well under RATE_LIMIT_ANSWERS.
    check_for = int(re.search(r"const CHECK_FOR_MS = (\d+);", page_script()).group(1)) / 1000
    shortest_cycle = min(web.BUSY_RETRY_AFTER_SECONDS, web.ANSWER_FOLLOW_SECONDS + web.CHECKING_RETRY_SECONDS)
    assert check_for / shortest_cycle + 1 <= web.RATE_LIMIT_ANSWERS * 0.5
