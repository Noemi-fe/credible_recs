"""The integration of 5 Dec 2026 (branch integration-1206): where two finished branches meet, each side's behaviour kept.

Merge of ondemand-8020 (FX2) and library-in-place (E10): FX2's `_state` tells a re-read that made way no wait (None),
and E10's `follow` (POST /api/reading) hands `_state`'s answer to the page. A page still following such a re-read is told
"unknown", as a request the server doesn't know, so it stops asking and keeps the library's answer.

Every text is made up; every service is a stand-in: no test reaches the network.
"""

from datetime import timedelta

from engine import on_demand
from engine.tests.fake_google import FakeGoogle
from engine.tests.on_demand_fakes import NOW, Ticks
from engine.tests.test_on_demand_fix3 import TEAPOT
from engine.tests.test_on_demand_fx2 import at_the_line, tried_once
from engine.tests.test_on_demand_job import the_queue
from engine.tests.test_on_demand_thin import a_queue_with, answered, later, site


def test_a_page_following_a_re_read_that_made_way_is_told_unknown(tmp_path):
    google = FakeGoogle()
    a_queue_with(google, tried_once())
    at, ticks = [NOW], Ticks()
    reader = site(tmp_path, google, now=lambda: at[0], clock=ticks)
    told = reader.after_answer(answered(TEAPOT, own=10, picks=1)).state
    assert told is not None and told["state"] in ("reading", "waiting")  # queued: the page may follow it
    at_the_line(google)
    later(at, ticks, NOW + timedelta(minutes=2))
    reader.after_answer(answered(TEAPOT, own=10, picks=1))
    [entry] = the_queue(google).entries
    assert entry.note == on_demand.MADE_WAY_NOTE
    later(at, ticks, NOW + timedelta(minutes=3))
    assert reader.follow(TEAPOT) == {"state": "unknown"}
