"""POST /api/reading (E10 read-while-you-wait, step 2, 1 Dec 2026): the page follows the reading of its request while
the visitor waits. The request travels in the body, never in the address, as an answer's does; the reply is how the
reading goes (engine.on_demand.SiteReader.follow). Once the first threads are in the library folder, every remembered
answer is forgotten and the page is told its answer is ready to ask for: the answer's own job works it out (F1's, since
the merge of 1 Dec 2026: one at a time, the visitor replied to with "checking" while it takes longer), reading the
library again with the threads. Following a reading never reads the library or takes the answers' turn itself. Only the
site's own page may ask, within a rate limit of its own.

No test reaches the network: servers listen on 127.0.0.1, and on-demand reading is a stand-in.
"""

import io
import json
import threading

import pytest

from engine import library_cache, web
from engine.on_demand import quick_progress
from engine.config import QUICK_READ_POLL_SECONDS, RATE_LIMIT_READING, RATE_LIMIT_WINDOW_SECONDS
from engine.tests.test_web_public import ASKED, HOST, own_origin, public_send, send, start, stop
from engine.tests.test_web import kettle_library


LOADING = {"state": "reading", "stage": "loading", **quick_progress("loading")}  # its answer being drawn


class Following:
    """On-demand reading's stand-in: says what `states` says, in turn, and keeps the requests followed."""

    def __init__(self, *states):
        self.states, self.asked = list(states), []

    def follow(self, request):
        self.asked.append(request)
        return dict(self.states.pop(0) if len(self.states) > 1 else self.states[0])


def post(body, content_type="application/json"):
    data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
    status, kind, response = web.handle_reading(content_type, str(len(data)), io.BytesIO(data).read, web.DEFAULT_LIBRARY_DIR)
    return status, json.loads(response)


@pytest.fixture
def reloads(monkeypatch):
    """Any reading of the library (engine.library_cache.loaded) and any answer worked out (engine.web.answer_request)
    noted instead of done, in `read` and `answered`, so a test can see that following a reading does neither; and the
    server's clock where the test sets it."""
    noted, clock = Noted(), {"now": 1_000.0}
    monkeypatch.setattr(library_cache, "loaded", lambda threads: noted.read.append(str(threads)))
    monkeypatch.setattr(web, "answer_request", lambda request, *args, **kwargs: noted.answered.append(request))
    monkeypatch.setattr(web, "_clock", lambda: clock["now"])
    monkeypatch.setattr(web, "_reading_due", None)
    noted.clock = clock
    return noted


class Noted:
    def __init__(self):
        self.read: list[str] = []
        self.answered: list[str] = []


def test_without_on_demand_reading_there_is_nothing_to_follow(monkeypatch):
    monkeypatch.setattr(web, "on_demand", None)
    status, data = post({"request": "teapot for loose leaf tea"})
    assert status == 404 and data["code"] == "not_reading"


@pytest.mark.parametrize("body, status, code", [({"request": ""}, 400, "bad_body"), ({"request": 3}, 400, "bad_body"),
                                                ({}, 400, "bad_body"), (b"not json", 400, "bad_json")])
def test_a_body_without_a_request_is_refused(monkeypatch, body, status, code):
    monkeypatch.setattr(web, "on_demand", Following({"state": "unknown"}))
    assert post(body)[0] == status and post(body)[1]["code"] == code
    monkeypatch.setattr(web, "on_demand", Following({"state": "unknown"}))
    assert post({"request": "teapot"}, content_type="text/plain")[1]["code"] == "not_json"


def test_a_queue_that_cant_be_read_just_now_is_a_moment_without_a_reply(monkeypatch):
    # As a busy answer: 503 with when to look again, so the page keeps looking (a 5xx is "no reply this time" to it).
    monkeypatch.setattr(web, "on_demand", Following({"state": "unreachable"}))
    status, data = post({"request": "teapot"})
    assert status == 503 and data["code"] == "unreachable"


def test_the_reply_is_how_the_reading_goes(monkeypatch, reloads):
    reading = {"state": "reading", "stage": "searching", "message": "made-up", "check_back_minutes": 4}
    following = Following(reading)
    monkeypatch.setattr(web, "on_demand", following)
    assert post({"request": "teapot for loose leaf tea", "region": "us"}) == (200, reading)
    assert following.asked == ["teapot for loose leaf tea"] and reloads.read == reloads.answered == []


def test_once_the_first_threads_are_in_the_page_hears_its_answer_is_being_drawn_then_that_it_is_ready(monkeypatch,
                                                                                                    reloads):
    monkeypatch.setattr(web, "on_demand", Following({"state": "reading", "stage": "ready", "written": 3},
                                                    {"state": "reading", "stage": "ready", "written": 0}))
    web._answers["made-up key"] = (0.0, (200, "application/json", b"{}"))
    # Written into the folder just now: every remembered answer is forgotten (as at a ping that takes threads in), and
    # the page shows its answer being drawn, at once ("written" stays here).
    assert post({"request": "teapot"}) == (200, LOADING)
    assert web._answers == {}
    # Its next look: ready. The answer it asks for then is worked out by the answer's own job, which reads the library
    # again with the threads (the first answer of a kind after that is the slow one: F1 measured about two minutes on
    # the live site, so its visitor is told "checking" meanwhile and the page asks again by itself), never here.
    reloads.clock["now"] += QUICK_READ_POLL_SECONDS
    assert post({"request": "teapot"}) == (200, {"state": "reading", "stage": "ready"})
    assert post({"request": "teapot"}) == (200, {"state": "reading", "stage": "ready"})
    assert reloads.read == reloads.answered == []


def test_a_look_just_after_the_write_is_told_to_wait_until_the_library_can_be_kept(monkeypatch, reloads):
    monkeypatch.setattr(web, "on_demand", Following({"state": "reading", "stage": "ready", "written": 3},
                                                    {"state": "reading", "stage": "ready", "written": 0}))
    post({"request": "another visitor's request"})  # their threads were written just now
    # A library read within RECENT_SECONDS of a write isn't kept (engine.library_cache), so an answer asked for so soon
    # would read it twice: a page looking then hears its answer is being drawn, and looks again.
    reloads.clock["now"] += 0.5
    assert post({"request": "teapot"}) == (200, LOADING)
    reloads.clock["now"] += library_cache.RECENT_SECONDS
    assert post({"request": "teapot"}) == (200, {"state": "reading", "stage": "ready"})
    assert reloads.read == reloads.answered == []


def test_following_a_reading_never_waits_for_the_answers_turn(monkeypatch, reloads):
    # The answers' turn (_answers_lock) is held by a visitor's answer job for as long as the answer takes (F1, 1 Dec
    # 2026: about two minutes on the live site for the first answer of a kind after the library changes). Following a
    # reading never takes it, so the page hears how its reading goes at once, whoever is being answered.
    monkeypatch.setattr(web, "on_demand", Following({"state": "reading", "stage": "ready", "written": 3},
                                                    {"state": "reading", "stage": "ready", "written": 0}))
    replies = []

    def look_twice():
        replies.append(post({"request": "teapot"}))
        reloads.clock["now"] += QUICK_READ_POLL_SECONDS
        replies.append(post({"request": "teapot"}))

    with web._answers_lock:  # a visitor's answer is being worked out
        looking = threading.Thread(target=look_twice, daemon=True)
        looking.start()
        looking.join(timeout=5)
        assert not looking.is_alive(), "following a reading waited for the answers' turn"
    looking.join()
    assert replies == [(200, LOADING), (200, {"state": "reading", "stage": "ready"})]


def test_nothing_new_reads_nothing(monkeypatch, reloads):
    monkeypatch.setattr(web, "on_demand", Following({"state": "done", "stage": "ready", "written": 0}))
    assert post({"request": "teapot"}) == (200, {"state": "done", "stage": "ready"})
    assert reloads.read == reloads.answered == []


def test_the_page_knows_how_often_to_look():
    settings = json.loads(web.search_page().decode("utf-8").split('id="settings">', 1)[1].split("</script>", 1)[0])
    assert settings["readingPollSeconds"] == QUICK_READ_POLL_SECONDS


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "on_demand", Following({"state": "reading", "stage": "reading"}))
    served = start(web.make_server(port=0, library_dir=kettle_library(tmp_path)))
    yield served
    stop(served)


def test_only_the_sites_own_page_may_follow_a_reading(server):
    status, _, data = send(server, "/api/reading", {"request": "teapot"}, ASKED)
    assert status == 403 and data["code"] == "cross_site"
    status, _, data = send(server, "/api/reading", {"request": "teapot"}, {**ASKED, "Origin": own_origin(server)})
    assert status == 200 and data == {"state": "reading", "stage": "reading"}


def test_a_moment_without_a_reply_says_when_to_look_again(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "on_demand", Following({"state": "unreachable"}))
    served = start(web.make_server(port=0, library_dir=kettle_library(tmp_path)))
    try:
        status, headers, data = send(served, "/api/reading", {"request": "teapot"}, {**ASKED, "Origin": own_origin(served)})
    finally:
        stop(served)
    assert status == 503 and headers["Retry-After"] == str(QUICK_READ_POLL_SECONDS)


def test_a_reading_is_followed_with_post_only(server):
    status, headers, data = send(server, "/api/reading")
    assert status == 405 and headers["Allow"] == "POST" and data["code"] == "method_not_allowed"


@pytest.fixture
def public_server(tmp_path, monkeypatch):
    from engine.tests.test_web_public import PUBLIC

    monkeypatch.setattr(web, "PUBLIC_HOST", "127.0.0.1")
    monkeypatch.setattr(web, "on_demand", Following({"state": "reading", "stage": "reading"}))
    served = start(web.make_server(port=0, library_dir=kettle_library(tmp_path), site=PUBLIC))
    yield served
    stop(served)


def test_the_public_site_has_a_rate_limit_for_following_readings_of_its_own(public_server):
    limit = public_server.limits["reading"]
    assert (limit.limit, limit.window) == (RATE_LIMIT_READING, RATE_LIMIT_WINDOW_SECONDS)
    public_server.limits["reading"] = web.RateLimiter(1, 600)
    origin = {**ASKED, "Origin": f"https://{HOST}"}
    assert public_send(public_server, "/api/reading", {"request": "teapot"}, headers=origin)[0] == 200
    status, headers, data = public_send(public_server, "/api/reading", {"request": "teapot"}, headers=origin)
    assert status == 429 and data["code"] == "too_many_requests" and "Retry-After" in headers
    # Answers keep their own limit.
    assert public_server.limits["answers"].wait("203.0.113.7") == 0
