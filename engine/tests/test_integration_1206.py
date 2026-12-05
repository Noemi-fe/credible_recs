"""The integration of 5 Dec 2026 (branch integration-1206): where two finished branches meet, each side's behaviour kept.

Merge of ondemand-8020 (FX2) and library-in-place (E10): FX2's `_state` tells a re-read that made way no wait (None),
and E10's `follow` (POST /api/reading) hands `_state`'s answer to the page. A page still following such a re-read is told
"unknown", as a request the server doesn't know, so it stops asking and keeps the library's answer.

Every text is made up; every service is a stand-in: no test reaches the network.
"""

import json
import types
from datetime import timedelta

import pytest

from engine import config, on_demand
from engine.on_demand import Entry, QueueStore, entry_for, kind_read_lately, quick_wanted, type_taken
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


# --- To-do 5: her wording answers of 2 Dec 2026 ("for everuthing else okay with your reccomendations") ---

def test_a_re_read_is_told_some_threads_were_read_but_not_enough_to_pick_3(tmp_path):
    # 2a, yes: a re-read (8 to 23 threads) had "We've read only a little", above a strip saying how many threads were read.
    google = FakeGoogle()
    a_queue_with(google, calls=121)
    state = site(tmp_path, google).after_answer(answered(TEAPOT, own=10, picks=1)).state
    assert state["message"] == ("We’ve read some Reddit threads about teapots, but not enough to pick 3 yet, so we’ve "
                                "started reading more: check back tomorrow.")
    assert on_demand.WAITING_REREAD.format(about="phones", when="tomorrow") == (
        "We’ve read some Reddit threads about phones, but not enough to pick 3 yet. Reading more is on our list, but "
        "our free reading allowance is used up for now: check back tomorrow.")


def test_a_kind_read_under_8_threads_is_still_told_we_have_read_only_a_little(tmp_path):
    google = FakeGoogle()
    state = site(tmp_path, google).after_answer(answered(TEAPOT, own=5, picks=0)).state
    assert state["message"].startswith("We've read only a little on Reddit about teapots so far")


def test_the_privacy_note_says_which_products_are_noted_for_reading(tmp_path):
    # 2b, yes: the note says what the code does (a product read little or not at all, one whose threads are old, one
    # whose answer is thin while under ON_DEMAND_THIN_MOST_THREADS threads; kept a month, or a week while thin).
    from engine import how_page
    from engine.tests.test_how_page import text_of, write

    words = text_of(how_page.page(write(tmp_path), public=True, on_demand=True))
    assert config.PICKS_SHOWN == 3 and config.ON_DEMAND_THIN_MOST_THREADS == 24
    assert config.ON_DEMAND_THIN_AGAIN_DAYS == 7  # "within a week"
    assert ("Products we haven’t read enough about yet. When you ask about one, we note the kind of product and up to "
            f"{config.ON_DEMAND_NEED_WORDS} words of what you asked for, nothing else: never your request as typed, and "
            "nothing about you. That is a product we’ve read little or nothing about, one whose threads are a few years "
            "old, or one whose answer shows fewer than 3 picks while we’ve saved fewer than 24 threads about it. A "
            "reading job uses the note to find Reddit threads about it, and it is kept so the same product isn’t read "
            "again within a month, or within a week while its answers show fewer than 3 picks and its last reading "
            "found new threads.") in words
    assert "and the short note about a product we haven’t read enough about yet" in words


def test_a_named_models_budget_note_says_no_price_for_this_model_was_checked():
    # "no price for this model checked yet", yes: under a named model only; elsewhere "no price checked yet" stays.
    from engine import answer

    assert answer.BUDGET_WHY_MODEL_UNKNOWN == "no price for this model checked yet"
    assert answer.BUDGET_WHY_UNKNOWN == "no price checked yet"
    line = answer.ShownPrice("From £25 at Made-up Cookshop, checked 14 Oct 2026", 25.0, "GBP", "Made-up Cookshop",
                             "https://shop.example/knives", "2026-10-14", "within",
                             "From £25, within your budget (up to £100).", True)
    shown = answer._without_from_price(line)
    assert shown.budget_note == "Not checked against your budget (up to £100): no price for this model checked yet."


def test_an_unclear_name_alone_is_asked_what_it_is_for():
    # "What will you use it for?", yes, for M1b-safety's unclear names; "poppers for the party" keeps the general one.
    from engine.query import VAGUE_QUESTION

    for request in ("magic wand", "a wand massager", "a stash box", "cream chargers", "cream chargers for my siphon"):
        found = parse_query(request, model=None)
        assert (found.status, found.question) == ("clarify", "What will you use it for?"), request
    assert parse_query("poppers for the party", model=None).question == VAGUE_QUESTION
    assert parse_query("a wand massager for my back", model=None).status == "ok"


# --- To-do 7: FX1's serial check, an answer worked out across a library change ---

def test_an_answer_started_before_a_library_change_and_finished_after_it_is_not_remembered(tmp_path, monkeypatch):
    # FX1's race: an answer is worked out on the library as it was; meanwhile threads read on demand come in and the site
    # hears of it (the keep-warm ping, or a page following its reading), forgetting the answers the change can alter.
    # The answer finishing after that must not be remembered: it is the library's before the change. Asked again, it is
    # worked out on the library as it is now, and remembered.
    from engine import web
    from engine.tests.test_library_in_place import KETTLE, age, library, remembered, settled, the_site_hears_of_a_change
    from engine.tests.test_library_in_place import write_thread

    monkeypatch.setattr(web, "on_demand", None)
    monkeypatch.setattr(web, "live", None)
    monkeypatch.setattr(web, "_answers_through", {})
    web.clear_answer_cache()
    root = settled(library(tmp_path))
    real, calls = web._fresh_answer, []

    def worked_out_across_a_change(request, library_dir, quiet=False, **settings):
        made = real(request, library_dir, quiet, **settings)  # on the library as it was
        if not calls:
            write_thread(root, "1kett10", "fellow", "Fellow Stagg kettle")
            age(root, "1kett10.json")
            the_site_hears_of_a_change(root)
        calls.append(request)
        return made

    monkeypatch.setattr(web, "_fresh_answer", worked_out_across_a_change)
    try:
        assert web.answer_response(KETTLE, root)[0] == 200
        assert remembered(root) == set()
        status, _, body = web.answer_response(KETTLE, root)
        assert status == 200 and "1kett10" in json.loads(body)["threads_used"]
        assert remembered(root) == {KETTLE} and calls == [KETTLE, KETTLE]
    finally:
        web.clear_answer_cache()


# --- To-do 9: HexClad and "non toxic", in the facts ---

def test_hexclad_is_not_confirmed_non_toxic_since_most_of_its_reviews_are_of_its_ptfe_pans():
    # Its maker's pages call today's coating PFAS-free, but most reviews here are of its earlier PTFE-coated pans: the
    # facts entry no longer says pfas_free, so a "non toxic" (or PFAS-free) request never counts it as confirmed. Its
    # note and its other facts stay.
    from engine import pipeline
    from engine.group_products import ProductGroup, ProductMention
    from engine.product_facts import find_facts, load_product_facts

    facts = load_product_facts()
    entry = find_facts("HexClad", "kitchen", facts, "frying pan")
    assert entry.product == "HexClad" and "pfas_free" not in entry.facts
    assert entry.facts["non_stick"] is True and entry.facts["induction"] is True
    assert entry.shown_note == "most reviews here are of its earlier PTFE-coated pans"
    pan = ProductGroup(key="kitchen:hexclad", name="HexClad", category="kitchen",
                       mentions=[ProductMention("t1", "c1", "HexClad", "kitchen", "recommend")])
    query = parse_query("non toxic frying pan", model=None)
    result = pipeline.PipelineResult(query)
    kept, cautions, _ = pipeline._suited_to_request([pan], query, facts, result)
    assert result.unconfirmed.get(pan.key, 0) > 0
    assert "most reviews here are of its earlier PTFE-coated pans" in cautions[pan.key]


# --- To-do 11: a price line with no amount links its page ---

def test_a_price_line_with_no_amount_links_its_page_so_see_todays_price_is_never_a_dead_end(tmp_path):
    # A named model's "See today’s price at Victorinox" (no amount, E1b) comes with the range page's address; the web page
    # had drawn it as words only, where the Markdown linked it (E1c).
    from engine.tests.test_web_public import function_body, page_text

    body = function_body(page_text(tmp_path), "function priceLines(price)")
    no_amount = body[body.index("price.amount === null"):body.index(" : el(")]
    assert 'class: "fact price muted"' in no_amount
    assert 'price.text, link && " · ", link' in no_amount  # the same link, its words and check as a priced line's
    assert "const shop = shopUrl(price.url);" in body  # https only, no name or password in it


# --- To-do 12: buy-box's item 7, the page re-check's time inside the pre-check job's plan ---

def test_the_page_rechecks_minutes_count_inside_the_plans_30_minutes(monkeypatch):
    # The coordinator's call (5 Dec 2026): the plan's clock starts at the job's start, so the re-check's minutes are
    # inside the job's 30 (the 55-minute timeout and the free pot's numbers stay as they are).
    from engine import precheck
    from engine.tests.test_buy_box import FakeBucket

    ticks = [1_000.0]
    monkeypatch.setattr(precheck, "_clock", lambda: ticks[0])
    monkeypatch.setattr(precheck, "requests_to_check", lambda: ["electric kettle"])
    monkeypatch.setattr(precheck.on_demand, "precheck_types", lambda environ, library_dir: [])
    monkeypatch.setattr(precheck.pipeline, "cached_profiles", lambda: None)
    monkeypatch.setattr(precheck, "bright_data_from_env", lambda *args: None)
    monkeypatch.setattr(precheck, "checker_from_env", lambda **kw: type("C", (), {"bucket": FakeBucket()})())
    monkeypatch.setattr(precheck, "page_recheck",  # it ran (True), for its 4 minutes
                        lambda bucket, dry_run: ticks.__setitem__(0, ticks[0] + config.PAGE_RECHECK_MINUTES * 60) or True)
    seen = {}
    monkeypatch.setattr(precheck, "plan_run", lambda *args, **kwargs: seen.update(kwargs) or 0)
    assert precheck.main(["--plan"]) == 0
    assert seen["minutes"] == config.PRECHECK_PLAN_MINUTES - config.PAGE_RECHECK_MINUTES
    seen.clear()
    assert precheck.main(["--plan", "--minutes", "2"]) == 0  # never below nothing
    assert seen["minutes"] == 0


def test_the_free_tier_guard_counts_the_page_recheck_as_the_pre_check_jobs_time():
    # The re-check runs inside the pre-check job (engine.precheck.main), whose billed seconds the guard reads from Cloud
    # Monitoring by the job's name, at its deployed size.
    from engine.tests.test_cloudrun import DEPLOY_SH, _command

    assert config.CLOUD_RUN_PRECHECK == "credible-recs-precheck"
    assert config.CLOUD_RUN_SIZES[config.CLOUD_RUN_PRECHECK] == ("job", 1.0, 2.0)
    job = _command(DEPLOY_SH.read_text(encoding="utf-8"), "$GCLOUD run jobs deploy")
    assert "CREDIBLE_RECS_PAGE_RECHECK=on" in job and "--task-timeout 55m" in job


# --- To-do 3, found at gate 3: the evals and the command line answer as the site does ---
#
# eval/run_eval.py's end-to-end, needs and ingredients sections, `python -m engine.pipeline` and the blind test's
# capture built the real live checker (Reddit's embed page) by default, so after to-do 3 they still read Reddit
# before showing a quote, as the site no longer does, and spent rate-limited reads. They now take
# pipeline.answers_live_checker(): None while config.LIVE_CHECK_REQUIRED is off, the real checker when it is on.

def _no_reddit(monkeypatch):
    from engine import pipeline

    monkeypatch.setattr(pipeline, "live_checker", lambda **settings: pytest.fail("must not build the live checker"))
    return pipeline


def test_with_the_rule_off_answers_outside_the_site_get_no_live_checker(monkeypatch):
    pipeline = _no_reddit(monkeypatch)
    assert pipeline.LIVE_CHECK_REQUIRED is False
    assert pipeline.answers_live_checker() is None


def test_with_the_rule_on_they_get_the_real_checker_again(monkeypatch):
    from engine import pipeline

    made = object()
    monkeypatch.setattr(pipeline, "LIVE_CHECK_REQUIRED", True)
    monkeypatch.setattr(pipeline, "live_checker", lambda **settings: made)
    assert pipeline.answers_live_checker() is made


@pytest.mark.parametrize("section", ["slice", "need", "ingredient"])
def test_run_evals_sections_build_no_live_checker_by_default(monkeypatch, tmp_path, section):
    from engine import ingredient_eval, need_eval, slice_eval

    pipeline = _no_reddit(monkeypatch)
    seen = []
    module = {"slice": slice_eval, "need": need_eval, "ingredient": ingredient_eval}[section]
    monkeypatch.setattr(module, "score_questions" if section == "slice" else "score_cases",
                        lambda path, library_dir, profiles, live_checker, *rest: seen.append(live_checker) or [])
    for name in ("slice_lines", "need_lines", "ingredient_lines", "report_lines"):
        if hasattr(module, name):
            monkeypatch.setattr(module, name, lambda results, *rest: [])
    (tmp_path / "threads").mkdir()
    run = {"slice": lambda: slice_eval.slice_section(library_dir=tmp_path, profiles=None),
           "need": lambda: need_eval.need_section(library_dir=tmp_path, profiles=None),
           "ingredient": lambda: ingredient_eval.ingredient_section(library_dir=tmp_path, profiles=None)}[section]
    run()
    assert seen == [None]


def test_the_command_line_answers_with_no_live_checker(monkeypatch, capsys):
    pipeline = _no_reddit(monkeypatch)
    seen = {}

    class Result:
        answer = None
        skipped_files = []

        def text(self):
            return "an answer"

    monkeypatch.setattr(pipeline, "cached_profiles", lambda: None)
    monkeypatch.setattr(pipeline, "answer_request", lambda request, **kwargs: seen.update(kwargs) or Result())
    pipeline.main(["leather", "wallet"])
    assert seen["live_checker"] is None


# --- The review of the integration (5 Dec 2026): where to-do 1 met FX2's queue and backfill ---

def _resting_backfill(google, why: str) -> None:
    QueueStore(bucket(google)).change(lambda queue: queue.rest_backfill(NOW + timedelta(days=2), why))


@pytest.mark.parametrize("why", ["pace", "guard"])
def test_a_wished_re_reads_quick_read_starts_the_job_while_re_reads_have_no_room(tmp_path, why):
    # The review's finding 1: the page told "about 5 minutes", but the site never started the job while re-reads had no
    # room (backfill resting for its pace, its share or the free-tier guard), so it waited until it gave up. A quick
    # read is a visitor's read (the coordinator's call of 2 Dec 2026: unread products are read in the same visit), and
    # the job reads it so, asking the guard for visitors' share: the site starts the job for it too. Its whole re-read
    # still waits for backfill's room.
    from engine.tests.test_on_demand_8020 import runs_started

    google = FakeGoogle()
    _resting_backfill(google, why)
    at, ticks = [NOW], Ticks()
    reader = site(tmp_path, google, now=lambda: at[0], clock=ticks)
    reader.after_answer(answered_wished("leather wallet", own=30, wished=12, picks=1))
    assert runs_started(google) == 0
    later(at, ticks, NOW + timedelta(seconds=30))
    told = reader.follow("leather wallet")
    assert told["check_back_minutes"] == config.QUICK_READ_MINUTES and runs_started(google) == 1


def test_a_wished_re_reads_quick_read_is_told_some_threads_were_read_not_only_a_little(tmp_path):
    # The review's findings 4 and 11: first told the approved 2a sentence, the page then said E10's "We’ve read only a
    # little", over a strip of 12 threads read. A re-read's quick read keeps 2a's words (PROPOSED 5 Dec 2026, for her
    # yes with E10's); under 8 threads "only a little" stays.
    google = FakeGoogle()
    at, ticks = [NOW], Ticks()
    reader = site(tmp_path, google, now=lambda: at[0], clock=ticks)
    first = reader.after_answer(answered_wished("leather wallet", own=30, wished=12, picks=1)).state["message"]
    assert first.startswith("We’ve read some Reddit threads about leather wallets, but not enough to pick 3 yet, so ")
    later(at, ticks, NOW + timedelta(seconds=30))
    assert reader.follow("leather wallet")["message"] == (
        "We’ve read some Reddit threads about leather wallets, but not enough to pick 3 yet, so we’re reading more now. "
        "A fuller answer should be ready here in about 5 minutes.")
    assert on_demand.READING_QUICK_REREAD_IN_LINE.format(about="phones", ahead_text="1 other request is",
                                                         minutes="7 minutes") == (
        "We’ve read some Reddit threads about phones, but not enough to pick 3 yet. 1 other request is being read "
        "first, so a fuller answer should be ready here in about 7 minutes.")
    few = site(tmp_path / "few", FakeGoogle(), now=lambda: at[0], clock=ticks)
    few.after_answer(answered_wished("leather wallet", own=30, wished=4, picks=1))
    assert few.follow("leather wallet")["message"].startswith("We’ve read only a little on Reddit about leather wallets")


def _bundle_titled(titles, read_for: str, product_type: str) -> on_demand.Bundle:
    return on_demand.Bundle(threads={f"1pot{n:03d}": on_demand.Item(
        thread=json.dumps({"title": title}), extraction="{}", entry=read_for, product_type=product_type,
        added_at=NOW.isoformat()) for n, title in enumerate(titles)})


def test_the_job_counts_a_wished_requests_bundle_threads_by_their_titles():
    # The review's finding 2: the job's "enough threads already" counted every thread of the kind another request's
    # reading had put in the bundle, so a leather wallet waiting behind a plain wallet's reading was closed unread.
    plain = entry_for(parse_query("wallet"), had=2, thin=True)
    leather = entry_for(parse_query("leather wallet"), had=3, thin=True)
    assert not on_demand._holds_enough(leather, _bundle_titled([f"Best wallet for travel ({n})" for n in range(8)],
                                                                plain.key, "wallet"))
    assert on_demand._holds_enough(leather, _bundle_titled([f"Leather wallet worth it? ({n})" for n in range(8)],
                                                            plain.key, "wallet"))
    travel = entry_for(parse_query("wallet for travel"), had=3, thin=True)  # no wishes: every wallet thread counts
    assert on_demand._holds_enough(travel, _bundle_titled([f"Best wallet for travel ({n})" for n in range(8)],
                                                           plain.key, "wallet"))


def test_a_plain_teapots_reading_in_the_bundle_never_closes_a_glass_teapot_unread(tmp_path):
    from engine.on_demand import BundleStore
    from engine.tests.test_on_demand_job import queued, run

    google = FakeGoogle()
    plain = entry_for(parse_query("teapot"), had=0)
    filler = _bundle_titled([f"Which teapot lasts for years? ({n})" for n in range(8)], plain.key, "teapot").threads
    BundleStore(bucket(google)).change(lambda bundle: bundle.threads.update(filler))
    queued(google, "glass teapot", had=3)
    report = run(tmp_path, google)
    [entry] = [e for e in the_queue(google).entries if e.wishes == ["glass"]]
    assert entry.note != on_demand.ENOUGH_NOTE and report.threads_read > 0


def test_a_visitors_wished_kind_is_backfilled_as_the_product_they_asked_for(tmp_path):
    # The review's finding 3: backfill read a visitor's "leather watch strap" as a plain watch strap, with no department
    # and no wishes, and a leather wallet and a wallet as one kind.
    strap = Entry.waiting_for(parse_query("leather watch strap", model=None), had=2, thin=True)
    again = on_demand._as_backfill(strap)
    assert again.backfill and (again.department, again.wishes, again.open_kind) == (
        strap.department, ["leather"], strap.open_kind)
    assert again.search_words()[0] == "leather watch strap"
    records = []
    for text in ("leather wallet", "wallet"):
        record = Entry.waiting_for(parse_query(text), had=2, thin=True)
        record.status, record.done_at, record.found = "done", (NOW - timedelta(days=40)).isoformat(), 1
        records.append(record)
    kinds = on_demand.visitors_thin_kinds(on_demand.Queue(entries=records), listed=[])
    assert sorted((k.product_type, k.wishes, k.department) for k in kinds) == [
        ("wallet", [], records[1].department), ("wallet", ["leather"], records[0].department)]
    google = FakeGoogle()
    thin = [Entry.waiting_for(parse_query(text), had=3, backfill=True) for text in ("leather wallet", "wallet")]
    on_demand.precheck_backfill({on_demand.BUCKET_VAR: NAME}, thin, NOW, bucket=bucket(google))
    listed = the_queue(google).backfill["candidates"]
    assert sorted((c["product_type"], c["wishes"]) for c in listed) == [("wallet", []), ("wallet", ["leather"])]
