"""The site's side of a quick first read (E10 read-while-you-wait, step 2, 1 Dec 2026).

An answer about a kind the library holds too little about says so as before, and the page then follows the reading
(SiteReader.follow, engine.web's POST /api/reading): the first time, the request is marked for a quick first read and
the job started at once; then the page hears where the reading is (in line, searching, reading, checking). Once the
quick read's threads are in the bucket's bundle they are taken into the library folder, the page asks for the answer
again, and it is drawn with them while the rest of the kind's threads are read. A free limit reached, or no quick
read possible, is said honestly, with when to check back. The site remembers which request is which in its memory
only, as its remembered answers: the queue never holds a request as typed.

Every service is a made-up stand-in (engine/tests/fake_google.py, on_demand_fakes.py): no test reaches the network.
"""

import json
import re
from datetime import timedelta

from engine import on_demand, web
from engine.config import (ON_DEMAND_QUEUE_FRESH_SECONDS, QUICK_READ_EACH_MINUTES, QUICK_READ_MINUTES,
                           QUICK_READ_POLL_SECONDS, QUICK_READ_START_EVERY_SECONDS)
from engine.live_check import Bucket, LiveChecker
from engine.on_demand import QueueStore, quick_progress, run_job
from engine.tests.on_demand_fakes import NOW, FakeArchive, FakeEmbed, FakeGemini, Ticks, archive, gemini
from engine.tests.test_live_check import Clock
from engine.tests.test_on_demand_site import (JOB, NAME, QUEUE, TEAPOT, Site,  # noqa: F401 (fresh_answers: a fixture)
                                              fresh_answers)
from engine.tests.test_web import REQUEST

KETTLE = "stovetop kettle that whistles"


def quick_read_only(site: Site, quick_fake: FakeArchive | None = None) -> None:
    """One run of the job in which the quick read works and the normal read can't reach the archive: the request
    still waits, with its first threads in the bundle."""
    run_job(Bucket(NAME, request=site.google, clock=lambda: 0.0, prefix=on_demand.PREFIX), site.library,
            archive(site.tmp_path / "normal", FakeArchive(down=True)), gemini(FakeGemini()), now=lambda: site.now,
            clock=Ticks(), work_dir=site.tmp_path / "work", quick_archive=archive(site.tmp_path / "quick",
                                                                                 quick_fake or FakeArchive()))


def checked_live(tmp_path, monkeypatch) -> None:
    """As on the live site, every quote shown is checked on Reddit's embed page first (a stand-in showing each comment
    as written)."""
    clock = Clock()
    monkeypatch.setattr(web, "live", LiveChecker(cache_dir=tmp_path / "checks", fetch=FakeEmbed(), clock=clock,
                                                 sleep=clock.sleep))


def test_the_answer_says_we_are_reading_and_the_page_following_it_starts_a_quick_read(tmp_path, monkeypatch):
    site = Site(tmp_path, monkeypatch)
    data = site.ask(TEAPOT)
    assert "stage" not in data["on_demand"] and site.queue().entries[0].quick is None  # nothing marked by the answer
    followed = site.reader.follow(TEAPOT)
    assert followed["state"] == "reading" and followed["stage"] == "starting" and followed["ahead"] == 0
    assert followed["check_back_minutes"] == QUICK_READ_MINUTES
    assert followed["message"] == ("We haven’t read Reddit about teapots yet, so we’re reading it now. A first answer "
                                   f"should be ready here in about {QUICK_READ_MINUTES} minutes.")
    assert followed["steps"] == quick_progress("starting")["steps"] and followed["step"] == "Getting ready to read"
    assert site.queue().entries[0].quick == {"stage": "wanted"}
    assert TEAPOT not in json.dumps(site.google.read(NAME, QUEUE))  # never the request as typed
    # The answer started the job already: not again within a minute. A minute on, with no run holding the queue yet,
    # it is started again (a whole read waits ON_DEMAND_START_EVERY_SECONDS).
    assert site.google.jobs_started == [JOB]
    site.reader.follow(TEAPOT)
    assert site.google.jobs_started == [JOB]
    site.ticks.now += QUICK_READ_START_EVERY_SECONDS + 1
    site.reader.follow(TEAPOT)
    assert site.google.jobs_started == [JOB, JOB]


def test_a_second_visitor_hears_how_many_are_read_first(tmp_path, monkeypatch):
    site = Site(tmp_path, monkeypatch)
    site.ask(TEAPOT)
    site.reader.follow(TEAPOT)
    about = site.ask(KETTLE)["on_demand"]["about"]
    second = site.reader.follow(KETTLE)
    assert second["stage"] == "in_line" and second["ahead"] == 1 and second["step"] == "Waiting for its turn"
    assert second["check_back_minutes"] == QUICK_READ_MINUTES + QUICK_READ_EACH_MINUTES
    assert second["message"] == (f"We haven’t read Reddit about {about} yet. 1 other request is being read first, so a "
                                 f"first answer should be ready here in about "
                                 f"{QUICK_READ_MINUTES + QUICK_READ_EACH_MINUTES} minutes.")


def test_a_kind_read_only_a_little_says_a_fuller_answer_is_on_its_way(tmp_path, monkeypatch):
    site = Site(tmp_path, monkeypatch)
    site.reader.min_threads = 6  # the kettle library's 2 threads are now too few
    data = site.ask(REQUEST)
    followed = site.reader.follow(REQUEST)
    assert followed["stage"] == "starting" and followed["read_before"] is True
    assert followed["message"] == (f"We’ve read only a little on Reddit about {data['on_demand']['about']} so far, so "
                                   f"we’re reading more now. A fuller answer should be ready here in about "
                                   f"{QUICK_READ_MINUTES} minutes.")


def test_the_site_remembers_which_request_is_which_in_its_memory_only(tmp_path, monkeypatch):
    site = Site(tmp_path, monkeypatch)
    assert site.reader.follow("a request nobody asked") == {"state": "unknown"}
    site.ask(TEAPOT)
    assert site.reader.follow("  Teapot for LOOSE leaf tea ")["state"] == "reading"  # however spaced or capitalised
    monkeypatch.setattr(on_demand, "FOLLOWED_KEPT", 1)
    site.ask(KETTLE)
    assert site.reader.follow(TEAPOT) == {"state": "unknown"}  # the oldest let go
    assert site.reader.follow(KETTLE)["state"] == "reading"


def test_once_the_quick_read_is_in_the_page_asks_again_and_the_first_answer_is_drawn(tmp_path, monkeypatch):
    checked_live(tmp_path, monkeypatch)
    site = Site(tmp_path, monkeypatch)
    site.ask(TEAPOT)
    site.reader.follow(TEAPOT)
    quick_read_only(site)
    assert site.queue().entries[0].status == "waiting"  # its normal read is still to come
    site.ticks.now += QUICK_READ_POLL_SECONDS  # the page's next look
    ready = site.reader.follow(TEAPOT)
    assert ready == {"state": "reading", "stage": "ready", "written": 3}
    assert all((site.library / folder / "1tea001.json").is_file() for folder in ("threads", "extracted"))
    assert site.reader.follow(TEAPOT) == {"state": "reading", "stage": "ready", "written": 0}  # taken in once
    site.ticks.now += 5
    data = site.ask(TEAPOT)
    assert data["answer"]["picks"] and data["on_demand"]["stage"] == "done"
    assert data["on_demand"]["message"].startswith(
        "We’ve just read 3 Reddit threads about teapots for this answer, and we’re reading more in the background: "
        "check back ")
    assert data["on_demand"]["message"].endswith(" for a fuller answer.")


def test_the_first_answers_sentence_counts_only_the_threads_the_answer_finds_about_the_kind(tmp_path, monkeypatch):
    # Step 1 (1 Dec 2026): a search for a kind's bare word also finds threads about something else (for a cordless
    # steam iron, 4 of the 5 read were about ironing in general), and the answer leaves those out. The sentence counts
    # the ones the answer counts as about the kind (its threads about it, less those it had before), never more than
    # were just read; with none, there is no first answer yet and the reading's own sentence stays.
    site = Site(tmp_path, monkeypatch)
    site.ask(TEAPOT)
    site.reader.follow(TEAPOT)
    quick_read_only(site)  # 3 threads read and extracted
    queue = site.queue()
    key = queue.entries[0].key
    one = site.reader._state(queue, key, site.now, own=1)
    assert one["stage"] == "done" and one["message"].startswith(
        "We’ve just read 1 Reddit thread about teapots for this answer, and we’re reading more in the background: ")
    assert site.reader._state(queue, key, site.now, own=9)["message"].startswith("We’ve just read 3 Reddit threads ")
    none = site.reader._state(queue, key, site.now, own=0)
    assert none["stage"] == "done" and none["message"].startswith(
        "We haven't read Reddit about teapots yet, so we've started: check back ")


def test_the_answer_asked_before_the_page_hears_it_is_drawn_with_the_threads_too(tmp_path, monkeypatch):
    checked_live(tmp_path, monkeypatch)
    site = Site(tmp_path, monkeypatch)
    site.ask(TEAPOT)
    site.reader.follow(TEAPOT)
    quick_read_only(site)
    site.ticks.now += ON_DEMAND_QUEUE_FRESH_SECONDS + 1  # the queue is read again
    data = site.ask(TEAPOT)  # "Check again" before the page's next look
    assert data["answer"]["picks"] and data["on_demand"]["stage"] == "done"


def test_when_the_whole_reading_is_done_the_page_asks_again(tmp_path, monkeypatch):
    site = Site(tmp_path, monkeypatch)
    site.ask(TEAPOT)
    site.reader.follow(TEAPOT)
    site.job_reads()
    site.ticks.now += QUICK_READ_POLL_SECONDS
    assert site.reader.follow(TEAPOT) == {"state": "done", "stage": "ready", "written": 3}


def test_no_quick_read_says_when_to_check_back(tmp_path, monkeypatch):
    site = Site(tmp_path, monkeypatch)
    site.ask(TEAPOT)
    site.reader.follow(TEAPOT)
    quick_read_only(site, FakeArchive(threads=()))  # nothing found quickly: its normal read goes on later
    site.ticks.now += QUICK_READ_POLL_SECONDS
    followed = site.reader.follow(TEAPOT)
    assert followed["state"] == "reading" and followed["stage"] == "none"
    assert followed["message"].startswith("We haven't read Reddit about teapots yet, so we've started: check back ")


def test_a_free_limit_reached_says_so_and_when_to_check_back(tmp_path, monkeypatch):
    site = Site(tmp_path, monkeypatch)
    site.ask(TEAPOT)
    QueueStore(site.bucket).change(lambda queue: queue.rest(NOW + timedelta(hours=20), "gemini"))
    site.ticks.now += 5
    followed = site.reader.follow(TEAPOT)
    assert followed["state"] == "waiting" and "stage" not in followed and site.queue().entries[0].quick is None
    assert followed["message"].endswith("check back tomorrow.")
    assert site.google.jobs_started == [JOB]  # nothing started while reading rests


def test_while_gemini_rests_after_a_busy_spell_no_quick_read_is_promised(tmp_path, monkeypatch):
    site = Site(tmp_path, monkeypatch)
    site.ask(TEAPOT)
    QueueStore(site.bucket).change(lambda queue: setattr(
        queue, "gemini_busy_until", (NOW + timedelta(minutes=30)).isoformat()) or None)
    site.ticks.now += 5
    followed = site.reader.follow(TEAPOT)
    assert "stage" not in followed and site.queue().entries[0].quick is None
    assert followed["message"].startswith("We haven't read Reddit about teapots yet, so we've started: check back ")


def test_without_quick_reads_the_page_is_told_as_before(tmp_path, monkeypatch):
    monkeypatch.setattr(on_demand, "QUICK_READ_ON", False)
    site = Site(tmp_path, monkeypatch)
    site.ask(TEAPOT)
    followed = site.reader.follow(TEAPOT)
    assert "stage" not in followed and site.queue().entries[0].quick is None


def test_a_bucket_that_cant_be_read_just_now_is_said(tmp_path, monkeypatch):
    site = Site(tmp_path, monkeypatch)
    site.ask(TEAPOT)
    site.google.down = True
    site.ticks.now += 5
    assert site.reader.follow(TEAPOT) == {"state": "unreachable"}


def test_threads_that_cant_be_taken_in_just_now_keep_the_page_looking(tmp_path, monkeypatch):
    # The page keeps looking only while a reply has steps (or none came): its answer is being drawn, and asked again.
    site = Site(tmp_path, monkeypatch)
    site.ask(TEAPOT)
    site.reader.follow(TEAPOT)
    quick_read_only(site)
    site.ticks.now += QUICK_READ_POLL_SECONDS
    monkeypatch.setattr(site.reader, "load_threads", lambda: None)  # the bucket's bundle can't be read just now
    assert site.reader.follow(TEAPOT) == {"state": "reading", "stage": "loading", **quick_progress("loading")}


def test_the_steps_say_where_the_quick_read_is():
    assert quick_progress("starting") == {
        "steps": [["Searching Reddit", "next"], ["Reading the threads", "next"],
                  ["Checking every quote word for word", "next"], ["Drawing your answer", "next"]],
        "step": "Getting ready to read"}
    assert quick_progress("in_line")["step"] == "Waiting for its turn"
    reading = quick_progress("reading", threads=4)
    assert reading["steps"][:3] == [["Searching Reddit", "done"], ["Reading 4 threads", "now"],
                                    ["Checking every quote word for word", "next"]]
    assert reading["step"] == "Reading 4 threads" and quick_progress("reading", threads=1)["step"] == "Reading 1 thread"
    assert [at for _, at in quick_progress("loading")["steps"]] == ["done", "done", "done", "now"]
    for words, _ in quick_progress("reading", 4)["steps"]:  # the site's style: no dashes, no semicolons
        assert not re.search("[\u2013\u2014;']", words)


def test_the_quick_reads_stages_reach_the_page_as_steps(tmp_path, monkeypatch):
    site = Site(tmp_path, monkeypatch)
    site.ask(TEAPOT)
    site.reader.follow(TEAPOT)
    QueueStore(site.bucket).change(lambda queue: queue.entries[0].quick.update(stage="reading", threads=4, read=1))
    site.ticks.now += QUICK_READ_POLL_SECONDS
    followed = site.reader.follow(TEAPOT)
    assert (followed["stage"], followed["threads"], followed["read"]) == ("reading", 4, 1)
    assert followed["steps"] == quick_progress("reading", 4)["steps"] and followed["step"] == "Reading 4 threads"
