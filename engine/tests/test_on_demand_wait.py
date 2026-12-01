"""What a visitor is told about the wait (Noemi's decision (l) of 19 Oct 2026; the review of 16 Oct, R7: "check back in
about 20 minutes" was false, since Gemini's free allowance read about one product a day): the sentence comes from the
queue's length and what the day can read, so the second request in line isn't promised what the tenth can't have.

Wording approved by Noemi, 25 Oct 2026 (it was PROPOSED). Every service is a stand-in (engine/tests/fake_google.py): no test
reaches the network.
"""

import types
from datetime import timedelta

import pytest

from engine import config, on_demand
from engine.config import (
    ON_DEMAND_CALLS_PER_PRODUCT, ON_DEMAND_EACH_MINUTES, ON_DEMAND_FIRST_MINUTES, ON_DEMAND_LATE_MINUTES,
    ON_DEMAND_MONTH_SECONDS, ON_DEMAND_PRODUCT_MINUTES,
)
from engine.live_check import Bucket
from engine.on_demand import Entry, JobStarter, Queue, QueueStore, SiteReader, entry_for, wait_for
from engine.query import parse_query
from engine.tests.fake_google import FakeGoogle
from engine.tests.on_demand_fakes import NOW, Ticks

NAME = "credible-test-on-demand"
JOB = "projects/credible-picks/locations/europe-west1/jobs/credible-recs-reader"
# These tests take a reader whose free allowance reads 5 requests a day (150 calls; 10 a day at 15 calls a request,
# until D5 (a) of 1 Dec 2026 made it 30); the one config names today (Gemini 3.1 Flash-Lite: 450 calls a day) is tested
# on its own at the end.
CALLS_A_DAY = 150
PER_DAY = CALLS_A_DAY // ON_DEMAND_CALLS_PER_PRODUCT


@pytest.fixture(autouse=True)
def a_reader_with_ten_requests_a_day(monkeypatch):
    monkeypatch.setattr(on_demand, "ON_DEMAND_GEMINI_CALLS_A_DAY", CALLS_A_DAY)


class Line:
    """A site whose queue already holds some waiting requests and some usage; asks for the teapot and says what it's told."""

    def __init__(self, tmp_path, waiting=0, calls_used=0, seconds_used=0, resting=None):
        self.google, self.ticks = FakeGoogle(), Ticks()
        self.bucket = Bucket(NAME, request=self.google, clock=lambda: 0.0, prefix=on_demand.PREFIX)
        self.site = SiteReader(self.bucket, tmp_path / "site", job=JobStarter(JOB, self.bucket, request=self.google),
                               clock=self.ticks, now=lambda: NOW)
        ahead = [Entry(key=f"kitchen/gadget {n}/", category="kitchen", product_type=f"gadget {n}",
                       subreddits=["BuyItForLife"]) for n in range(waiting)]

        def prepare(queue: Queue):
            queue.entries.extend(ahead)
            queue.usage_now(NOW).update(gemini_calls=calls_used, seconds=seconds_used)
            if resting:
                queue.rest(*resting)

        QueueStore(self.bucket).change(prepare)

    def asked(self, request="teapot for loose leaf tea", threads=0, own=0, newest=None) -> dict:
        result = types.SimpleNamespace(query=parse_query(request), threads_available=threads,
                                       own_threads_available=own, newest_own_thread=newest)
        return self.site.after_answer(result).state


def test_the_first_request_with_the_days_calls_to_spare_is_told_when_the_reader_will_have_read_it(tmp_path):
    # Changed on purpose, 25 Oct 2026 (Noemi approved Gemini 3.1 Flash-Lite as the reader): each Gemini 3.8 Flash call
    # took about 4 minutes and a request 15 calls and 6 minutes of Arctic Shift, 66 minutes of the job ("in about an
    # hour", 70 with the site's next ping; it was "20 minutes" before it was timed); a Flash-Lite call is told to take
    # a minute, so a request is 21 minutes of the job and the first is told 25.
    state = Line(tmp_path).asked()
    assert state["check_back_minutes"] == ON_DEMAND_FIRST_MINUTES == 25
    assert state["message"] == "We haven't read Reddit about teapots yet, so we've started: check back in about 25 minutes."


def test_each_request_ahead_adds_its_reading_while_the_days_calls_last(tmp_path):
    state = Line(tmp_path, waiting=3).asked()
    assert state["check_back_minutes"] == ON_DEMAND_FIRST_MINUTES + 3 * ON_DEMAND_EACH_MINUTES
    assert "in about" in state["message"] and state["state"] == "reading"


def test_a_place_past_what_the_days_calls_read_is_told_tomorrow_with_the_line_and_the_daily_capacity(tmp_path):
    left = 2  # products the rest of today's calls can still read
    used = CALLS_A_DAY - left * ON_DEMAND_CALLS_PER_PRODUCT
    state = Line(tmp_path, waiting=left + 1, calls_used=used).asked()
    assert state["state"] == "waiting" and state["check_back_minutes"] is None
    assert state["message"] == (
        f"We haven't read Reddit about teapots yet. It's in line: {left + 1} products are ahead of it, and our free "
        f"reading allowance covers about {PER_DAY} a day. Check back tomorrow.")


def test_one_request_ahead_is_said_in_the_singular(tmp_path):
    used = CALLS_A_DAY  # nothing left today
    state = Line(tmp_path, waiting=1, calls_used=used).asked()
    assert "1 product is ahead of it" in state["message"]


def test_the_day_with_no_calls_left_and_nobody_ahead_says_the_allowance_is_used_up(tmp_path):
    state = Line(tmp_path, waiting=0, calls_used=CALLS_A_DAY).asked()
    assert state["message"] == ("We haven't read Reddit about teapots yet. It's on our list, but our free reading "
                                "allowance is used up for now: check back tomorrow.")


def test_a_line_longer_than_a_day_reads_is_told_the_day_it_will_be_reached(tmp_path, monkeypatch):
    # A small allowance of 2 products a day, all used today: the places 0 and 1 are read on the first day after the
    # reset (10 October, at 8 am UTC), 2 and 3 on the next. It is 9 October at noon. (30 calls until D5 (a), 1 Dec
    # 2026, at 15 calls a product: 60 at its 30.)
    small = 2 * ON_DEMAND_CALLS_PER_PRODUCT
    monkeypatch.setattr(on_demand, "ON_DEMAND_GEMINI_CALLS_A_DAY", small)
    tomorrow = Line(tmp_path / "one", waiting=1, calls_used=small).asked()
    assert tomorrow["message"].endswith("Check back tomorrow.")
    later = Line(tmp_path / "two", waiting=2, calls_used=small).asked()
    assert "2 products are ahead of it" in later["message"] and "about 2 a day" in later["message"]
    assert later["message"].endswith("Check back on 11 October.")


def test_when_the_months_time_runs_out_before_its_turn_it_says_the_first_of_next_month(tmp_path):
    product_seconds = ON_DEMAND_PRODUCT_MINUTES * 60
    state = Line(tmp_path, waiting=2, seconds_used=ON_DEMAND_MONTH_SECONDS - product_seconds).asked()  # 1 product left
    assert state["state"] == "waiting" and "on 1 November" in state["message"]


def test_a_wait_that_is_days_long_is_never_called_late(tmp_path):
    line = Line(tmp_path, waiting=1, calls_used=CALLS_A_DAY)
    line.asked()
    line.ticks.now += (ON_DEMAND_LATE_MINUTES + 1) * 60
    assert line.asked()["state"] == "waiting"


def test_a_wait_of_minutes_that_runs_late_still_says_so(tmp_path):
    line = Line(tmp_path)
    line.asked()
    line.ticks.now += (ON_DEMAND_LATE_MINUTES + 1) * 60
    assert line.asked()["state"] == "late"


def test_a_resting_queue_counts_the_place_from_when_it_starts_again(tmp_path):
    reset = on_demand.next_gemini_reset(NOW)
    state = Line(tmp_path, waiting=0, resting=(reset, "gemini")).asked()
    assert state["state"] == "waiting" and state["message"].endswith("check back tomorrow.")
    far = Line(tmp_path / "far", waiting=PER_DAY + 1, resting=(reset, "gemini")).asked()
    assert "ahead of it" in far["message"] and far["state"] == "waiting"


def test_threads_that_are_old_say_newer_ones_are_being_read(tmp_path):
    state = Line(tmp_path).asked("laptop for university", threads=14, own=8, newest=NOW - timedelta(days=3 * 365))
    assert state["read_before"] is True and state["state"] == "reading"
    # Changed on purpose, 25 Oct 2026: "in about an hour" with Gemini 3.8 Flash, 25 minutes with Flash-Lite.
    assert state["message"] == ("The Reddit threads we've read about laptops are a few years old, so we've started "
                                "reading newer ones: check back in about 25 minutes.")


def test_the_wait_is_worked_out_by_wait_for(tmp_path):
    line = Line(tmp_path, waiting=2)
    queue = line.site.store.read()[0]
    assert wait_for(0, queue, NOW) == (ON_DEMAND_FIRST_MINUTES, None)
    assert wait_for(2, queue, NOW) == (ON_DEMAND_FIRST_MINUTES + 2 * ON_DEMAND_EACH_MINUTES, None)
    minutes, until = wait_for(PER_DAY + 5, queue, NOW)
    assert minutes is None and until > NOW


def test_with_the_reader_config_names_today_the_second_request_in_line_is_told_when_its_turn_comes(tmp_path, monkeypatch):
    # Changed on purpose, 25 Oct 2026. Gemini 3.8 Flash's free allowance was 20 requests a day (Google's own 429 answer):
    # the job's 18 calls read one request of 15 calls a day, so "in about 35 minutes" for the second would have been
    # false and it was told "Check back tomorrow" ("about 1 a day"). Noemi approved Gemini 3.1 Flash-Lite the same day
    # (500 a day; 450 used): 30 requests by Gemini's calls, so the second is read 21 minutes after the first, and
    # "tomorrow" comes only when the day's calls are used up.
    # D5 (a), 1 Dec 2026 (Noemi's decision of 30 Nov): a request takes up to 30 calls, so the day's 450 read 15 ("about
    # 30 a day" until then).
    monkeypatch.setattr(on_demand, "ON_DEMAND_GEMINI_CALLS_A_DAY", config.ON_DEMAND_GEMINI_CALLS_A_DAY)
    assert config.ON_DEMAND_GEMINI_MODEL == "gemini-3.1-flash-lite" and on_demand.products_a_day() == 15
    first = Line(tmp_path / "first").asked()
    assert first["check_back_minutes"] == ON_DEMAND_FIRST_MINUTES
    second = Line(tmp_path / "second", waiting=1).asked("stovetop kettle that whistles")
    assert second["state"] == "reading" and second["check_back_minutes"] == ON_DEMAND_FIRST_MINUTES + ON_DEMAND_EACH_MINUTES
    spent = Line(tmp_path / "spent", waiting=1, calls_used=config.ON_DEMAND_GEMINI_CALLS_A_DAY).asked("stovetop kettle that whistles")
    assert spent["state"] == "waiting" and spent["message"].endswith("Check back tomorrow.")
    assert "1 product is ahead of it" in spent["message"] and "about 15 a day" in spent["message"]


def test_a_request_waiting_to_be_tried_again_is_told_the_wait_for_its_next_try(tmp_path):
    # 4 Nov 2026 (the makeup threads work): a round of searches cut short by a busy archive leaves its request waiting
    # for another try, ON_DEMAND_RETRY_MINUTES after this one; telling it the first in line's 25 minutes would not be
    # true. Its wait counts from its next try.
    line = Line(tmp_path)
    entry = entry_for(parse_query("teapot for loose leaf tea"), had=0)
    entry.tries, entry.tried_at = 1, (NOW - timedelta(minutes=10)).isoformat()
    QueueStore(line.bucket).change(lambda queue: queue.add(entry) and None)
    state = line.asked()
    assert state["state"] == "reading"
    assert state["check_back_minutes"] == config.ON_DEMAND_RETRY_MINUTES - 10 + ON_DEMAND_FIRST_MINUTES == 75
    assert state["message"] == ("We haven't read Reddit about teapots yet, so we've started: check back in about an"
                                " hour.")
    fresh = Line(tmp_path / "fresh").asked()  # one never tried: the first in line's wait, as before
    assert fresh["check_back_minutes"] == ON_DEMAND_FIRST_MINUTES == 25
