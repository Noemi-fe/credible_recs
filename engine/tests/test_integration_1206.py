"""The integration of 5 Dec 2026 (branch integration-1206): where two finished branches meet, each side's behaviour kept.

Merge of ondemand-8020 (FX2) and library-in-place (E10): FX2's `_state` tells a re-read that made way no wait (None),
and E10's `follow` (POST /api/reading) hands `_state`'s answer to the page. A page still following such a re-read is told
"unknown", as a request the server doesn't know, so it stops asking and keeps the library's answer.

Every text is made up; every service is a stand-in: no test reaches the network.
"""

import types
from datetime import timedelta

from engine import config, on_demand
from engine.on_demand import QueueStore, entry_for, kind_read_lately, quick_wanted, type_taken
from engine.pipeline import wished_threads
from engine.query import parse_query
from engine.tests.fake_google import FakeGoogle
from engine.tests.on_demand_fakes import NOW, Ticks
from engine.tests.test_on_demand_fix3 import TEAPOT
from engine.tests.test_on_demand_fx2 import at_the_line, tried_once
from engine.tests.test_on_demand_job import NAME, bucket, the_queue
from engine.tests.test_on_demand_thin import a_queue_with, answered, later, priority, site, visitors_kind  # noqa: F401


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


# --- To-do 1: finding 23, the thin rule keyed on the wish (integration 1206) ---
#
# A request that names wishes ("leather wallet", "bamboo cutting board") is judged by the wished product's own threads,
# the kind's threads whose titles show every wish (engine.wishes.thread_about), and a request with none by the kind's.

def answered_wished(request: str, own: int, wished: int, picks: int):
    """What the pipeline hands the site, with the wished product's threads counted apart from the kind's."""
    answer = types.SimpleNamespace(needs_more_threads=picks < config.PICKS_SHOWN)
    return types.SimpleNamespace(query=parse_query(request), threads_available=own, own_threads_available=own,
                                 own_thread_ids=[f"k{n}" for n in range(own)], wished_threads_available=wished,
                                 wished_thread_ids=[f"k{n}" for n in range(wished)], newest_own_thread=None,
                                 answer=answer)


def titled(*titles: str) -> list:
    return [types.SimpleNamespace(title=title) for title in titles]


def test_the_wished_threads_are_the_kinds_threads_whose_titles_show_the_wish():
    threads = titled("Looking for a slim leather wallet", "Best wallet for travel", "Faux leather wallet any good?",
                     "Full grain leather bifold, worth it?")
    assert [t.title for t in wished_threads(threads, parse_query("leather wallet"))] == [
        "Looking for a slim leather wallet", "Full grain leather bifold, worth it?"]
    assert wished_threads(threads, parse_query("wallet")) == threads  # no wishes: every thread of the kind


def test_a_bamboo_cutting_board_at_28_threads_and_1_pick_queues_one_entry(tmp_path):
    google = FakeGoogle()
    reader = site(tmp_path, google)
    told = reader.after_answer(answered_wished("bamboo cutting board", own=28, wished=3, picks=1))
    assert told.state is not None
    [entry] = the_queue(google).entries
    # Judged by its 3 bamboo threads: a kind barely read (not a re-read of 28), its `had` the wish's own.
    assert (entry.product_type, entry.wishes, entry.had, entry.more) == ("cutting board", ["bamboo"], 3, False)


def test_a_leather_wallet_is_judged_by_its_leather_wallet_threads_and_a_wallet_by_all_wallets():
    now = NOW
    # A full answer (3 picks) over 30 wallet threads, only 4 of them about leather wallets: the leather wallet is read.
    assert on_demand.wants_reading(answered_wished("leather wallet", own=30, wished=4, picks=3), now)
    assert not on_demand.wants_reading(answered_wished("wallet", own=30, wished=30, picks=3), now)
    # A thin answer over 30 wallet threads, 12 about leather wallets: a re-read of the wish (12 at least 8), whose `had`
    # is the wish's 12.
    assert on_demand.wants_reading(answered_wished("leather wallet", own=30, wished=12, picks=1), now)
    assert not on_demand.wants_reading(answered_wished("wallet", own=30, wished=30, picks=1), now)


def test_a_wished_re_read_counts_its_own_threads(tmp_path):
    google = FakeGoogle()
    reader = site(tmp_path, google)
    reader.after_answer(answered_wished("leather wallet", own=30, wished=12, picks=1))
    [entry] = the_queue(google).entries
    assert (entry.wishes, entry.had, entry.more) == (["leather"], 12, True)


def test_another_wish_of_the_kind_holds_neither_the_site_nor_backfill():
    plain = entry_for(parse_query("wallet"), had=30, thin=True, more=True)
    leather = entry_for(parse_query("leather wallet"), had=12, thin=True, more=True)
    queue = on_demand.Queue(entries=[plain])
    assert not kind_read_lately(queue, leather, NOW) and not type_taken(queue, leather, NOW)
    other_leather = entry_for(parse_query("leather wallet slim"), had=12, thin=True, more=True)
    queue = on_demand.Queue(entries=[other_leather])
    assert other_leather.key != leather.key and other_leather.wishes == leather.wishes
    assert kind_read_lately(queue, leather, NOW) and type_taken(queue, leather, NOW)


def test_a_leather_wallet_re_read_is_queued_while_a_plain_wallet_waits(tmp_path):
    google = FakeGoogle()
    plain = entry_for(parse_query("wallet"), had=30, thin=True, more=True)
    QueueStore(bucket(google)).change(lambda queue: queue.add(plain) and None)
    reader = site(tmp_path, google)
    reader.after_answer(answered_wished("leather wallet", own=30, wished=12, picks=1))
    assert sorted(e.wishes for e in the_queue(google).entries) == [[], ["leather"]]


def test_a_wish_queued_as_a_re_read_gets_its_quick_read_and_a_plain_re_read_does_not():
    # The coordinator's call of 2 Dec 2026 (E10's open question): unread products are read in the same visit.
    leather = entry_for(parse_query("leather wallet"), had=12, thin=True, more=True)
    plain = entry_for(parse_query("wallet"), had=12, thin=True, more=True)
    assert quick_wanted(leather) == {"stage": on_demand.QUICK_WANTED}
    assert quick_wanted(plain) is None


def test_a_wished_re_read_whose_quick_read_began_never_leaves_its_threads_without_a_request():
    # Making way, one a run's quick read touched is marked read (its threads are closed by the job), never let go.
    leather = entry_for(parse_query("leather wallet"), had=12, thin=True, more=True)
    leather.quick = {"stage": on_demand.QUICK_DONE, "tries": 1, "found": 3}
    queue = on_demand.Queue(entries=[leather])
    queue.make_way(leather, NOW)
    assert queue.entries == [leather] and leather.note == on_demand.MADE_WAY_NOTE and leather.read_at is not None


def test_a_page_waiting_for_a_wished_re_reads_quick_read_is_told_its_minutes(tmp_path):
    google = FakeGoogle()
    at, ticks = [NOW], Ticks()
    reader = site(tmp_path, google, now=lambda: at[0], clock=ticks)
    reader.after_answer(answered_wished("leather wallet", own=30, wished=12, picks=1))
    later(at, ticks, NOW + timedelta(seconds=30))
    told = reader.follow("leather wallet")
    assert told.get("stage") in ("starting", "in_line") and told["check_back_minutes"] == config.QUICK_READ_MINUTES
    [entry] = the_queue(google).entries
    assert entry.quick == {"stage": on_demand.QUICK_WANTED}


# --- To-do 2: finding 24, the pre-check's 200 thin kinds put the visitors' kinds first ---

def test_a_visitors_kind_placed_201st_in_the_pre_checks_thin_list_is_still_listed_and_re_read(priority):
    google = FakeGoogle()
    teapot = visitors_kind(TEAPOT, had=6, found=4, days_ago=8)  # a visitor's kind, 10 threads, read 8 days ago
    a_queue_with(google, teapot)
    made_up = [on_demand.Entry(key=f"kitchen/made-up thing {n}/", category="kitchen", product_type=f"made-up thing {n}",
                               subreddits=["BuyItForLife"], had=3, backfill=True)
               for n in range(config.ON_DEMAND_BACKFILL_CANDIDATES)]
    thin = [*made_up, on_demand.Entry.waiting_for(parse_query("teapot"), had=10, backfill=True)]  # the teapot 201st
    queued = on_demand.precheck_backfill({on_demand.BUCKET_VAR: NAME}, thin, NOW, bucket=bucket(google))
    candidates = the_queue(google).backfill["candidates"]
    assert len(candidates) == config.ON_DEMAND_BACKFILL_CANDIDATES
    assert candidates[0]["product_type"] == "teapot"  # the visitors' kinds first, then the plan's order
    assert [c["product_type"] for c in candidates[1:]] == [e.product_type for e in made_up[:-1]]
    assert (queued.product_type, queued.more, queued.thin, queued.had) == ("teapot", True, True, 10)


# --- To-do 3: the re-checks removed (Noemi's rule of 2 Dec 2026: "as long as a comment was posted, doesn't matter if it
# was deleted later") ---

def test_the_site_starts_with_no_live_checker_and_no_reading_ahead(tmp_path, monkeypatch):
    from engine import feedback, pipeline, web

    def never(*args, **kwargs):
        raise AssertionError("the site must not build a live checker")

    monkeypatch.setattr(web, "site_live_checker", never)
    monkeypatch.setattr(web, "serve", lambda *args, **kwargs: None)
    monkeypatch.setattr(web, "site_from_env", lambda environ, public: (web.Site(public=True, hosts=("demo.example",)),
                                                                        []))
    monkeypatch.setattr(feedback, "store_from_env", lambda: types.SimpleNamespace(describe=lambda: "made up"))
    monkeypatch.setattr(pipeline, "cached_profiles", lambda: None)
    for name in ("profiles", "live", "store", "on_demand", "read_ahead"):
        monkeypatch.setattr(web, name, None)
    monkeypatch.delenv("CREDIBLE_RECS_ON_DEMAND_BUCKET", raising=False)
    (tmp_path / "threads").mkdir()
    assert web.main(["--public", "--library", str(tmp_path)]) == 0
    assert web.live is None and web.read_ahead is None


def test_answers_use_every_extracted_thread_whatever_its_last_live_check():
    assert config.LIVE_CHECK_REQUIRED is False


# --- To-do 4: the wording that goes with taking the re-checks off ---

def page_label(key: str) -> str:
    from engine import web

    html = web.search_page(web.Site(public=True, hosts=("demo.example",))).decode("utf-8")
    import re

    found = re.search(rf'^\s*{key}: "(.*?)",', html, re.MULTILINE)
    assert found, key
    return found.group(1)


def test_the_page_says_a_slow_answer_is_taking_a_few_more_seconds_without_a_check_on_reddit():
    # PROPOSED 5 Dec 2026, for her yes with the deploy ask: it had said a quote not checked lately is read again on
    # Reddit before it's shown.
    assert page_label("loadingSlow") == "Your answer is taking a few more seconds than usual."
    assert page_label("checking") == "Still working on your answer…"


def test_the_sites_words_for_programs_no_longer_speak_of_checks_on_reddit():
    # PROPOSED 5 Dec 2026 (words for programs): the answer still being worked out, and one that couldn't be finished.
    from engine import web

    assert web.CHECKING == ("checking", "Your answer is still being worked out. Please ask again in {seconds} seconds.")
    assert web.CHECKING_LATER == ("checking", "Your answer couldn’t be finished in time. Please ask again in "
                                              "{seconds} seconds.")
