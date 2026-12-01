"""POST /api/reading (E10 read-while-you-wait, step 2, 1 Dec 2026): the page follows the reading of its request while
the visitor waits. The request travels in the body, never in the address, as an answer's does; the reply is how the
reading goes (engine.on_demand.SiteReader.follow), and once the first threads are in, the library is read again with
them here, inside the request (Cloud Run gives the server its processor only while it answers one), so the answer the
page asks for next is quick. Only the site's own page may ask, within a rate limit of its own.

No test reaches the network: servers listen on 127.0.0.1, and on-demand reading is a stand-in.
"""

import io
import json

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
    """The library's reading (engine.library_cache.loaded), and the server's pauses, noted instead of done; the
    server's clock where the test sets it; and the answers worked out ahead (engine.web.warm_answer), in `warmed`."""
    noted, clock = Noted(), {"now": 1_000.0}
    monkeypatch.setattr(library_cache, "loaded", lambda threads: noted.append(("read", str(threads))))
    monkeypatch.setattr(web, "_reading_pause", lambda seconds: noted.append(("pause", seconds)))
    monkeypatch.setattr(web, "warm_answer", lambda request, library_dir: noted.warmed.append(request))
    monkeypatch.setattr(web, "_clock", lambda: clock["now"])
    monkeypatch.setattr(web, "_reading_due", None)
    noted.clock = clock
    return noted


class Noted(list):
    def __init__(self):
        super().__init__()
        self.warmed: list[str] = []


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
    assert following.asked == ["teapot for loose leaf tea"] and reloads == []


def test_once_the_first_threads_are_in_the_page_hears_its_answer_is_being_drawn_and_its_next_look_reads_them(
        monkeypatch, reloads):
    monkeypatch.setattr(web, "on_demand", Following({"state": "reading", "stage": "ready", "written": 3},
                                                    {"state": "reading", "stage": "ready", "written": 0}))
    web._answers["made-up key"] = (0.0, (200, "application/json", b"{}"))
    # Written into the folder just now: the page shows its answer being drawn, at once ("written" stays here).
    assert post({"request": "teapot"}) == (200, LOADING)
    assert reloads == [] and web._answers == {}
    # Its next look reads the library again with them, here, then says the answer is ready.
    reloads.clock["now"] += QUICK_READ_POLL_SECONDS
    web._answers["made-up key"] = (0.0, (200, "application/json", b"{}"))
    assert post({"request": "teapot"}) == (200, {"state": "reading", "stage": "ready"})
    assert [what for what, _ in reloads] == ["read"] and reloads[0][1].endswith("threads") and web._answers == {}
    assert post({"request": "teapot"}) == (200, {"state": "reading", "stage": "ready"}) and len(reloads) == 1


def test_once_read_again_the_requests_answer_is_worked_out_ahead_so_the_pages_next_ask_is_quick(monkeypatch, reloads):
    # Measured on 1 Dec 2026 (eval/quick_read_measure.py reload, on Noemi's computer): the library read again took 9
    # seconds, and the kind's first answer after it 10 and 44 (0.1 and 0.2 the next time), the slow work retrieval keeps
    # until the next reload; the answer the page asks for next has a deadline for its live checks
    # (ANSWER_DEADLINE_SECONDS). Worked out here, with no live check and thrown away (warm_answer, as getting ready
    # does), the answer the page asks for is quick.
    monkeypatch.setattr(web, "on_demand", Following({"state": "reading", "stage": "ready", "written": 3},
                                                    {"state": "reading", "stage": "ready", "written": 0}))
    post({"request": "teapot for loose leaf tea"})
    assert reloads.warmed == []  # not before the library is read again
    reloads.clock["now"] += QUICK_READ_POLL_SECONDS
    assert post({"request": "teapot for loose leaf tea"}) == (200, {"state": "reading", "stage": "ready"})
    assert reloads.warmed == ["teapot for loose leaf tea"] and [what for what, _ in reloads] == ["read"]
    # Once: the next looks find it ready.
    assert post({"request": "teapot for loose leaf tea"})[1]["stage"] == "ready" and len(reloads.warmed) == 1


def test_an_answer_that_cant_be_worked_out_ahead_is_reported_and_the_page_still_asks_for_it(monkeypatch, reloads,
                                                                                            capsys):
    def broken(request, library_dir):
        raise ValueError("made-up: a broken extraction file")

    monkeypatch.setattr(web, "warm_answer", broken)
    monkeypatch.setattr(web, "on_demand", Following({"state": "reading", "stage": "ready", "written": 2},
                                                    {"state": "reading", "stage": "ready", "written": 0}))
    post({"request": "teapot for loose leaf tea"})
    reloads.clock["now"] += QUICK_READ_POLL_SECONDS
    assert post({"request": "teapot for loose leaf tea"}) == (200, {"state": "reading", "stage": "ready"})
    printed = capsys.readouterr().err
    # The request's own words never go to the server's window (the public site's rule).
    assert "ValueError" in printed and "teapot" not in printed and web._reading_due is None


def test_a_look_just_after_the_write_waits_until_the_library_can_be_kept(monkeypatch, reloads):
    monkeypatch.setattr(web, "on_demand", Following({"state": "reading", "stage": "ready", "written": 3},
                                                    {"state": "reading", "stage": "ready", "written": 0}))
    post({"request": "teapot"})
    reloads.clock["now"] += 0.5
    assert post({"request": "teapot"})[1]["stage"] == "ready"
    # A library read within RECENT_SECONDS of a write isn't kept (engine.library_cache): it waits the rest first.
    assert [what for what, _ in reloads] == ["pause", "read"]
    assert reloads[0][1] == pytest.approx(library_cache.RECENT_SECONDS + 0.5 - 0.5)


def test_nothing_new_reads_nothing(monkeypatch, reloads):
    monkeypatch.setattr(web, "on_demand", Following({"state": "done", "stage": "ready", "written": 0}))
    assert post({"request": "teapot"}) == (200, {"state": "done", "stage": "ready"}) and reloads == []


def test_while_another_visitors_look_reads_the_library_the_page_is_told_to_wait(monkeypatch, reloads):
    monkeypatch.setattr(web, "on_demand", Following({"state": "reading", "stage": "ready", "written": 2},
                                                    {"state": "reading", "stage": "ready", "written": 0}))
    post({"request": "another visitor's request"})  # their threads were written just now
    reloads.clock["now"] += QUICK_READ_POLL_SECONDS
    with web._reading_load:  # another request is reading the library just now
        assert post({"request": "teapot"}) == (200, LOADING)
    assert post({"request": "teapot"}) == (200, {"state": "reading", "stage": "ready"})


def test_a_problem_reading_the_library_is_reported_and_the_answer_reads_it_instead(monkeypatch, capsys):
    def broken(threads):
        raise OSError("made-up: the disk is full")

    monkeypatch.setattr(library_cache, "loaded", broken)
    monkeypatch.setattr(web, "_reading_pause", lambda seconds: None)
    monkeypatch.setattr(web, "_reading_due", None)
    monkeypatch.setattr(web, "on_demand", Following({"state": "reading", "stage": "ready", "written": 2},
                                                    {"state": "reading", "stage": "ready", "written": 0}))
    assert post({"request": "teapot"})[1]["stage"] == "loading"
    assert post({"request": "teapot"}) == (200, {"state": "reading", "stage": "ready"})
    assert "OSError" in capsys.readouterr().err and web._reading_due is None  # never tried again and again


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
