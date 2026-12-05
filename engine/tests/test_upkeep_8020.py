"""The 80/20 round's upkeep (Noemi's decisions of 30 Nov 2026; the WS-2 builder, branch upkeep-8020).

Her decisions, built here:
1. No blanket re-read of the library's kept comments (config.LIBRARY_VERIFY_READS 0, no trickle) and no age lapse: a
   kept comment loses its words only when a check finds it deleted or removed, keeps only what it still says when one
   finds it edited, and goes when its page is unreadable twice a week apart. It is never dropped for not being re-read.
2. The check before a quote is shown stays (a pass on Reddit from the last 48 hours: its embed page, or a read through
   Bright Data when the embed page can't show the comment), and only the quotes answers show are read ahead: any other
   quote is checked as its answer is made.
3. Writers' profiles never expire (config.PROFILE_KEEP_DAYS None): each reading keeps its date, and `warm` asks only
   the writers never looked up, unless it is given a refresh time.
4. Her promise to take out a comment its writer asks about: one plain line on the How page, the address in plain text.
And Claude's calls: the plan worked out every other day (config.READ_AHEAD_PLAN_DAYS), the day between keeping the plan
and the verification record written so the bucket's 2-day rule never removes them; the site with the open model off;
on-demand reading's reserve for visitors at 15,000 seconds a month.

Made-up threads, pages, writers and Google: no test reads data/ or reaches the network.
"""

import re
from datetime import timedelta
from pathlib import Path

import pytest

from engine import config, how_page, library as library_module, precheck, verify
from engine.answer import quotes_to_check
from engine.credibility import score_voice
from engine.live_check import Bucket, LiveChecker
from engine.models import Thread
from engine.pipeline import answer_request
from engine.precheck import BRIGHT_DATA_MEMORY_NAME, BrightDataMemory, Trouble
from engine.profiles import CompactProfileStore, StoredProfiles, warm, with_profiles
from engine.read_ahead import PLAN_NAME, ReadAhead, plan_bytes, read_plan
from engine.tests.fake_google import FakeGoogle
from engine.tests.test_arctic_shift import FakeClock
from engine.tests.test_cloudrun import DEPLOY_SH, _command
from engine.tests.test_how_page import get_how, text_of
from engine.tests.test_live_check import Clock
from engine.tests.test_live_checks import FakeLiveParse
from engine.tests.test_pipeline import REQUEST
from engine.tests.test_precheck import FakeReddit, library, shown_ids
from engine.tests.test_precheck_bright_data import FakeBrightData, body_of, url_of
from engine.tests.test_precheck_plan import BUCKET, a_checker, never_read, site_read, the_plan
from engine.tests.test_precheck_plan import plan_run as a_plan_run
from engine.tests.test_profiles import WRITERS, FakeArchive, make_client, parse_thread, store_at
from engine.tests.test_profiles_refresh import many_writers, say, stored_days_ago
from engine.tests.test_read_ahead import Ticks
from engine.tests.test_slim import KEPT
from engine.tests.test_verify import comment, day, extraction_of, items_of, slimmed_library, thread_of
from engine.verify import LEDGER_NAME, Ledger, apply_checks

REPO = Path(__file__).resolve().parents[2]


def comment_id(url: str) -> str:
    return [part for part in url.split("/") if part][-1]


def a_site(tmp_path, google, clock, reddit):
    """The site's live checker, with the bucket: what reads ahead and what checks a visitor's answer."""
    bucket = Bucket(BUCKET, request=google, clock=lambda: clock.now.timestamp())
    return LiveChecker(cache_dir=tmp_path / "site", fetch=reddit, clock=clock, sleep=clock.sleep, min_interval=0,
                       bucket=bucket)


# --- 1. No blanket re-read, and no age lapse ---

def test_a_kept_comment_unread_for_200_days_keeps_its_words_at_apply_checks(tmp_path):
    root = slimmed_library(tmp_path)
    words = {c.id: c.body for c in thread_of(root).comments if c.status == "ok"}
    items = {cid: items_of(extraction_of(root), cid) for cid in KEPT}
    result = apply_checks(root, Ledger(), now=day(200))
    assert result.dropped == {} and result.items_removed == 0
    assert {c.id: c.body for c in thread_of(root).comments if c.status == "ok"} == words and set(words) == KEPT
    assert {cid: items_of(extraction_of(root), cid) for cid in KEPT} == items


def test_deleted_removed_and_edited_comments_still_lose_their_words(tmp_path):
    root = slimmed_library(tmp_path)
    ledger = Ledger()
    ledger.record("s1kept", day(150), "deleted")
    ledger.record("s12note", day(160), "removed")
    ledger.record("s13care", day(170), "changed")  # edited, with no read of its current text at hand
    result = apply_checks(root, ledger, now=day(200))
    assert result.dropped == {"deleted": 1, "removed": 1, "changed": 1}
    assert (comment(root, "s1kept").status, comment(root, "s1kept").body) == ("deleted", "[deleted]")
    assert (comment(root, "s12note").status, comment(root, "s12note").body) == ("removed", "[removed]")
    assert (comment(root, "s13care").status, comment(root, "s13care").body) == ("not_kept", "")
    assert all(items_of(extraction_of(root), cid) == [] for cid in ("s1kept", "s12note", "s13care"))
    assert all(comment(root, cid).status == "ok" for cid in KEPT - {"s1kept", "s12note", "s13care", "s2agree"})


def test_a_page_unreadable_twice_a_week_apart_still_goes_and_one_unreadable_once_stays(tmp_path):
    root = slimmed_library(tmp_path)
    ledger = Ledger()
    ledger.record("s12note", day(100), "unreadable")
    ledger.record("s12note", day(100 + config.LIBRARY_UNREADABLE_LAPSE_DAYS), "unreadable")
    ledger.record("s13care", day(190), "unreadable")  # once proves nothing
    result = apply_checks(root, ledger, now=day(200))
    assert result.dropped == {"unreadable": 1}
    assert comment(root, "s12note").status == "not_kept" and items_of(extraction_of(root), "s12note") == []
    assert comment(root, "s13care").status == "ok" and items_of(extraction_of(root), "s13care")


def test_check_live_drops_no_kept_comment_for_age(tmp_path):
    root = slimmed_library(tmp_path)
    result = library_module.check_live(FakeLiveParse(now=day(200)), root, now=day(200))
    assert result.comments_expired == 0
    assert all(comment(root, cid).status == "ok" for cid in KEPT)


def test_the_age_lapse_is_off_and_turning_it_on_brings_it_back(tmp_path, monkeypatch):
    assert config.LIBRARY_VERIFY_AGE_LAPSE is False
    root = slimmed_library(tmp_path)
    past = day(config.LIBRARY_VERIFY_DAYS + 1)
    assert apply_checks(root, Ledger(), now=past, dry_run=True).dropped == {}
    monkeypatch.setattr(verify, "LIBRARY_VERIFY_AGE_LAPSE", True)
    assert apply_checks(root, Ledger(), now=past, dry_run=True).dropped == {"expired": len(KEPT)}


def test_the_apply_checks_report_says_no_comment_goes_for_age(tmp_path):
    said = verify.report(apply_checks(slimmed_library(tmp_path), Ledger(), now=day(200), dry_run=True))
    assert "none for age" in said and "not verified within" not in said


def test_with_re_reading_off_the_plan_asks_for_no_kept_comment_and_none_lapses(tmp_path, capsys):
    assert config.LIBRARY_VERIFY_READS == 0
    root = slimmed_library(tmp_path)
    google, clock = FakeGoogle(buckets=(BUCKET,)), Clock()
    clock.now = day(200)  # every kept comment long past the old 30 days
    a_plan_run(tmp_path, google, clock, root, requests=("electric kettle",))
    plan = the_plan(google)
    assert plan.answers and plan.verify == () and plan.fallback == ()
    said = capsys.readouterr().out
    assert "none lapses for age" in said and "would pass their" not in said


def test_a_comment_found_edited_is_still_read_again_until_a_deploy_keeps_what_it_still_says(tmp_path):
    # Her rule "one edited keeps only what it still says" needs Reddit's current text at the deploy: such a comment (a few
    # dozen in all) stays in the plan until a deploy has applied it, as before. It is no blanket re-read.
    root = slimmed_library(tmp_path)
    google, clock = FakeGoogle(buckets=(BUCKET,)), Clock()
    clock.now = day(200)
    links = {c.id: c.url for c in thread_of(root).comments}
    site_read(google, clock, {links["s13care"]: (timedelta(hours=3), "Descale it now and then.")})
    a_plan_run(tmp_path, google, clock, root, requests=())
    assert the_plan(google).edited == (links["s13care"],) and the_plan(google).verify == ()


# --- 2. Read ahead only the quotes answers show; the rest are checked as their answer is made ---

def test_the_plan_lists_only_the_comments_answers_show(tmp_path):
    assert config.READ_AHEAD_TIERS == 1 and config.PLAN_FALLBACK_TIER_DAYS is None
    lib, google, clock = library(tmp_path), FakeGoogle(buckets=(BUCKET,)), Clock()
    a_plan_run(tmp_path, google, clock, lib)
    plan = the_plan(google)
    every = precheck.comments_to_check([REQUEST], library_dir=lib,
                                       checker=LiveChecker(cache_dir=tmp_path / "empty", fetch=never_read))
    assert plan.answers == tuple(c.url for c in every if c.tier == 0) and plan.fallback == ()
    assert any(c.tier > 0 for c in every)  # quotes in line behind them exist: read only when their answer is made


def test_the_plan_report_gives_the_reads_a_day_of_the_shown_quotes(tmp_path, capsys):
    lib, google, clock = library(tmp_path), FakeGoogle(buckets=(BUCKET,)), Clock()
    a_plan_run(tmp_path, google, clock, lib)
    listed = len(the_plan(google).answers)
    said = capsys.readouterr().out
    reads = round(listed * 24 / config.READ_AHEAD_AGAIN_HOURS)
    assert f"{listed:,} comments answers show" in said and f"about {reads:,} reads a day" in said
    assert "checked as their answer is made" in said


def test_a_quote_next_in_line_is_checked_as_its_answer_is_made(tmp_path):
    lib, google, clock = library(tmp_path), FakeGoogle(buckets=(BUCKET,)), Clock()
    a_plan_run(tmp_path, google, clock, lib)
    plan = the_plan(google)
    leader = comment_id(plan.answers[0])  # a pick's own quote, the likeliest to be shown
    reddit = FakeReddit(gone={leader})
    site = a_site(tmp_path, google, clock, reddit)
    ReadAhead(site, clock=Ticks(), per_ping=1000).on_ping()  # the site reads the plan's comments ahead
    listed = {comment_id(url) for url in plan.answers}
    assert set(reddit.asked) == listed
    reddit.asked.clear()
    shown = shown_ids(answer_request(REQUEST, library_dir=lib, live_checker=site).answer)
    assert leader not in shown  # found deleted ahead: never shown
    newcomers = shown - listed  # what took its place, never read ahead
    assert newcomers and set(reddit.asked) == newcomers  # each read as the answer was made, and nothing else


def test_bright_data_reads_for_the_plan_only_the_quotes_answers_show(tmp_path):
    # Bright Data reads, for the plan, the comments Reddit's embed page can't show: only the quotes answers show, as the
    # embed page's reading ahead does. z2aaaa is next in line (tier 1); z1aaaa is a pick's own quote.
    lib, google, clock = library(tmp_path), FakeGoogle(buckets=(BUCKET,)), Clock()
    no_comment = (timedelta(hours=2), None)  # the embed page showed no comment, 2 hours ago
    site_read(google, clock, {url_of("z2aaaa"): no_comment})
    bright = FakeBrightData(clock)
    a_plan_run(tmp_path, google, clock, lib, bright_data=lambda: bright)
    assert bright.asked == []  # checked as its answer is made, should it come to be shown
    site_read(google, clock, {url_of("z1aaaa"): no_comment, url_of("z2aaaa"): no_comment})
    a_plan_run(tmp_path, google, clock, lib, bright_data=lambda: bright)
    assert bright.asked == ["1kett01"]


def test_with_the_plan_47_hours_old_every_quote_shown_has_a_pass_from_the_last_48_hours(tmp_path):
    lib, google, clock = library(tmp_path), FakeGoogle(buckets=(BUCKET,)), Clock()
    a_plan_run(tmp_path, google, clock, lib)
    written = clock.now
    reddit = FakeReddit()
    site = a_site(tmp_path, google, clock, reddit)
    ahead = ReadAhead(site, clock=Ticks(), per_ping=1000)
    ahead.on_ping()  # read ahead as the plan comes in
    clock.now = written + timedelta(hours=24)
    precheck.keep_plan_run(lib, a_checker(tmp_path, google, clock), the_plan(google))  # the day between: kept as it was
    clock.now = written + timedelta(hours=47)
    plan = the_plan(google)
    assert plan.written_at == written  # 47 hours old: the next run works it out again
    reddit.asked.clear()
    ahead.on_ping()
    assert set(reddit.asked) == {comment_id(url) for url in plan.answers}  # read again at 40 hours, whatever the plan's age
    clock.now = written + timedelta(hours=49)
    answer = answer_request(REQUEST, library_dir=lib, live_checker=site).answer
    links = {quote.url for quote in quotes_to_check(answer)}
    assert links and all(clock.now - site.last_read(url)[0] < timedelta(hours=48) for url in links)


def test_a_quote_whose_check_ran_out_is_read_again_before_it_is_shown(tmp_path):
    lib, google, clock = library(tmp_path), FakeGoogle(buckets=(BUCKET,)), Clock()
    a_plan_run(tmp_path, google, clock, lib)
    written = clock.now
    reddit = FakeReddit()
    site = a_site(tmp_path, google, clock, reddit)
    ReadAhead(site, clock=Ticks(), per_ping=1000).on_ping()
    clock.now = written + timedelta(hours=49)  # no ping since: every read ahead has run out
    reddit.asked.clear()
    answer = answer_request(REQUEST, library_dir=lib, live_checker=site).answer
    shown = shown_ids(answer)
    assert shown and shown <= set(reddit.asked)  # each read again as the answer was made
    links = {quote.url for quote in quotes_to_check(answer)}
    assert all(clock.now - site.last_read(url)[0] < timedelta(hours=48) for url in links)


# --- The plan every other day (Claude's call), the day between keeping it ---

def a_plan_written(hours_ago: float, clock):
    return read_plan(plan_bytes([], [], {}, clock.now - timedelta(hours=hours_ago)))


@pytest.mark.parametrize("hours, due", [(12, False), (23, False), (24, False), (25, False), (35, False), (36, True),
                                        (47, True), (48, True), (49, True), (72, True)])
def test_the_plan_is_worked_out_again_every_other_day(hours, due):
    # The job starts at 4 am UK time every day: a day apart is 23 to 25 hours across the clock changes, two days 47 to 49.
    assert config.READ_AHEAD_PLAN_DAYS == 2
    clock = Clock()
    assert precheck.plan_due(a_plan_written(hours, clock), clock.now) is due


def test_no_plan_or_one_from_before_the_deploy_is_worked_out_again():
    clock = Clock()
    assert precheck.plan_due(None, clock.now)
    plan = a_plan_written(2, clock)
    assert not precheck.plan_due(plan, clock.now, deployed_at=clock.now - timedelta(hours=3))
    assert precheck.plan_due(plan, clock.now, deployed_at=clock.now - timedelta(hours=1))  # the library changed since


def test_the_deploy_time_is_read_from_the_jobs_setting():
    assert precheck.deployed_at({"CREDIBLE_RECS_DEPLOYED_AT": "2026-12-02T10:30:00Z"}).isoformat() == \
        "2026-12-02T10:30:00+00:00"
    assert precheck.deployed_at({}) is None and precheck.deployed_at({"CREDIBLE_RECS_DEPLOYED_AT": "soon"}) is None


def test_the_job_works_the_plan_out_or_keeps_it_as_the_plans_age_says(tmp_path, monkeypatch):
    google, clock = FakeGoogle(buckets=(BUCKET,)), Clock()
    ran = []
    monkeypatch.setattr(precheck, "requests_to_check", lambda: [REQUEST])
    monkeypatch.setattr(precheck.on_demand, "precheck_types", lambda environ, library_dir: [])
    monkeypatch.setattr(precheck, "checker_from_env", lambda **settings: a_checker(tmp_path, google, clock))
    monkeypatch.setattr(precheck.pipeline, "cached_profiles", lambda: None)
    monkeypatch.setattr(precheck, "bright_data_from_env", lambda *args: None)
    monkeypatch.setattr(precheck, "plan_run", lambda *args, **kwargs: ran.append("worked out") or 0)
    monkeypatch.setattr(precheck, "keep_plan_run", lambda *args, **kwargs: ran.append("kept") or 0)
    monkeypatch.delenv("CREDIBLE_RECS_DEPLOYED_AT", raising=False)

    def a_plan(hours_ago):
        google.put(BUCKET, f"live_check/{PLAN_NAME}", plan_bytes([], [], {}, clock.now - timedelta(hours=hours_ago)))

    assert precheck.main(["--plan"]) == 0  # no plan yet
    a_plan(24)
    assert precheck.main(["--plan"]) == 0  # the day between
    precheck.main(["--plan", "--dry-run"])  # a dry run always works it out, and writes nothing
    a_plan(47)
    precheck.main(["--plan"])
    a_plan(3)
    monkeypatch.setenv("CREDIBLE_RECS_DEPLOYED_AT", (clock.now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    precheck.main(["--plan"])  # written before the deploy
    assert ran == ["worked out", "kept", "worked out", "worked out", "worked out"]


def test_the_day_between_keeps_the_plan_and_the_record_and_works_nothing_out(tmp_path, monkeypatch, capsys):
    root = slimmed_library(tmp_path)
    google, clock = FakeGoogle(buckets=(BUCKET,)), Clock()
    clock.now = day(10)
    a_plan_run(tmp_path, google, clock, root, requests=("electric kettle",))
    worked_out = the_plan(google)
    check = {"fetched_at": day(10).isoformat(), "text": "words read through Bright Data", "via": "bright_data"}
    google.put(BUCKET, f"live_check/{PLAN_NAME}", plan_bytes(worked_out.answers, worked_out.verify, {"made-up": check},
                                                             worked_out.written_at, worked_out.edited))
    first = the_plan(google)
    google.put(BUCKET, f"live_check/{BRIGHT_DATA_MEMORY_NAME}",
               BrightDataMemory({"1abc": Trouble(day(10), False, "failed", "no answer")}).dumps(day(10)))
    before = {name: google.objects[(BUCKET, f"live_check/{name}")][0]
              for name in (PLAN_NAME, LEDGER_NAME, BRIGHT_DATA_MEMORY_NAME)}
    clock.now = day(11)
    links = {c.id: c.url for c in thread_of(root).comments}
    site_read(google, clock, {links["s12note"]: (timedelta(hours=2), "[removed]")})

    def nothing_worked_out(*args, **kwargs):
        raise AssertionError("the day between works no answer out")

    monkeypatch.setattr(precheck, "_work_out", nothing_worked_out)
    no_reads = lambda: pytest.fail("nothing on the plan needs Bright Data")  # noqa: E731
    assert precheck.keep_plan_run(root, a_checker(tmp_path, google, clock), first, bright_data=no_reads) == 0
    kept = the_plan(google)
    assert (kept.written_at, kept.answers, kept.verify, kept.edited, kept.fallback) == (
        first.written_at, first.answers, first.verify, first.edited, first.fallback)
    assert first.checks and kept.checks == {}  # Bright Data's reads hold words: never kept past their 48 hours
    record = Ledger.loads(google.objects[(BUCKET, f"live_check/{LEDGER_NAME}")][1])
    assert record.get("s12note").outcome == "removed"  # the site's read is in the record
    assert all(google.objects[(BUCKET, f"live_check/{name}")][0] > generation for name, generation in before.items())
    said = capsys.readouterr().out
    assert "Plan for the site kept" in said


def test_the_day_between_still_reads_through_bright_data_what_the_embed_page_cant_show(tmp_path):
    # Bright Data's checks assume a run a day (config.PRECHECK_BRIGHT_DATA_FRESH_HOURS, 40: a check lasts 48 hours and is
    # read again at the run after 40 hours), and its records a run are capped: so its step still runs every day, the day
    # between included, on the plan's own links, likeliest first. A check it makes goes into the plan for the site.
    lib, google, clock = library(tmp_path), FakeGoogle(buckets=(BUCKET,)), Clock()
    a_plan_run(tmp_path, google, clock, lib)
    plan = the_plan(google)
    clock.now += timedelta(hours=24)
    leader = plan.answers[0]
    site_read(google, clock, {leader: (timedelta(hours=2), None)})  # the embed page showed no comment
    bright = FakeBrightData(clock)
    assert precheck.keep_plan_run(lib, a_checker(tmp_path, google, clock), plan, bright_data=lambda: bright) == 0
    kept = the_plan(google)
    assert (kept.written_at, kept.answers) == (plan.written_at, plan.answers)
    assert [entry["text"] for entry in kept.checks.values()] == [body_of(comment_id(leader))]
    assert all(entry["via"] == "bright_data" for entry in kept.checks.values())


def test_the_day_between_says_how_many_checks_it_kept_without_counting_quotes_it_doesnt_hold(tmp_path, capsys):
    lib, google, clock = library(tmp_path), FakeGoogle(buckets=(BUCKET,)), Clock()
    a_plan_run(tmp_path, google, clock, lib)
    plan = the_plan(google)
    clock.now += timedelta(hours=24)
    site_read(google, clock, {plan.answers[0]: (timedelta(hours=2), None)})
    capsys.readouterr()
    precheck.keep_plan_run(lib, a_checker(tmp_path, google, clock), plan, bright_data=lambda: FakeBrightData(clock))
    said = capsys.readouterr().out
    assert "1 check kept" in said and "0 passing" not in said


def test_the_day_between_lists_a_comment_found_edited_since_the_plan_for_reading_again(tmp_path):
    # Her rule "one edited keeps only what it still says" needs a read of Reddit's current text from the last 48 hours
    # when a deploy applies it. A comment the site finds edited the day after the plan was worked out is listed for
    # reading again that day, as a daily plan listed it, not the next plan day, when its read may have run out. The
    # plan's own quotes are read anyway, so they are not listed twice.
    root = slimmed_library(tmp_path)
    google, clock = FakeGoogle(buckets=(BUCKET,)), Clock()
    clock.now = day(10)
    a_plan_run(tmp_path, google, clock, root, requests=())
    first = the_plan(google)
    assert first.edited == ()
    clock.now = day(11)
    links = {c.id: c.url for c in thread_of(root).comments}
    site_read(google, clock, {links["s13care"]: (timedelta(hours=3), "Descale it now and then.")})
    no_reads = lambda: pytest.fail("nothing on the plan needs Bright Data")  # noqa: E731
    assert precheck.keep_plan_run(root, a_checker(tmp_path, google, clock), first, bright_data=no_reads) == 0
    kept = the_plan(google)
    assert kept.edited == (links["s13care"],)
    assert (kept.written_at, kept.answers, kept.verify) == (first.written_at, first.answers, first.verify)
    shown = plan_bytes([links["s13care"]], [], {}, first.written_at)
    assert precheck.keep_plan_run(root, a_checker(tmp_path, google, clock), read_plan(shown), bright_data=no_reads) == 0
    assert the_plan(google).edited == ()


# --- 3. Profiles never expire ---

def test_a_profile_read_400_days_ago_still_gives_the_writer_their_standing(tmp_path):
    assert config.PROFILE_KEEP_DAYS is None
    clock = FakeClock()
    store = store_at(tmp_path, clock)
    store.put_user("test_derm", WRITERS["test_derm"])
    store.put_flair("c1aaaa", "Dermatologist")
    store.save()
    read_on = clock.now
    clock.now += timedelta(days=400)
    assert store.user_stats("test_derm") == WRITERS["test_derm"] and store.flair("c1aaaa") == "Dermatologist"
    assert store.checked_at("test_derm") == read_on  # the reading keeps its date
    compact = CompactProfileStore(tmp_path / "profiles.json", clock=clock)  # the store as answers read it
    assert compact.user_stats("test_derm") == WRITERS["test_derm"] and compact.flair("c1aaaa") == "Dermatologist"
    thread = Thread.model_validate(parse_thread())
    voice = score_voice(with_profiles(thread, StoredProfiles(compact), ["c1aaaa"]).thread.comments[0], thread)
    assert "established member" in voice.tags


def test_warm_asks_no_writer_already_stored_unless_given_a_refresh_time(tmp_path):
    threads_dir, archive = many_writers(tmp_path, 3)
    clock = FakeClock()
    store = store_at(tmp_path, clock)
    stored_days_ago(store, clock, writer1=400, writer2=45)
    warm(threads_dir, make_client(tmp_path, archive), say=say(), store=store)
    assert archive.writers_asked == ["writer3"]  # never looked up: the only one asked
    assert store.checked_at("writer1") == clock.now - timedelta(days=400)  # each reading keeps its date
    again = FakeArchive(writers=archive.writers, flairs=archive.flairs)
    warm(threads_dir, make_client(tmp_path / "other", again), say=say(), store=store,
         refresh_before=clock.now - timedelta(days=30))
    assert again.writers_asked == ["writer1", "writer2"]  # asked again only for a refresh, the stalest first


def test_warm_says_the_readings_are_kept_with_their_dates(tmp_path):
    threads_dir, archive = many_writers(tmp_path, 1)
    lines = []
    warm(threads_dir, make_client(tmp_path, archive), say=say(lines), store=store_at(tmp_path))
    assert any("each with the date it was looked up" in line for line in lines)
    assert not any("days." in line and "Kept with the library for" in line for line in lines)


# --- 4. The How page and the README, as she decided ---

THREADS = re.compile(r'<section class="step" aria-labelledby="threads">(.*?)</section>', re.DOTALL)
VOICES = re.compile(r'<section class="step" aria-labelledby="voices">(.*?)</section>', re.DOTALL)


def test_the_how_page_says_only_the_comments_answers_use_are_kept(tmp_path, monkeypatch):
    # Changed on purpose 1 Dec 2026 (Noemi: the 30 Nov sentence was "way too detailed", too technical to share, so it
    # says what a visitor can trust in one plain sentence; her yes to this wording the same day). The rules it no
    # longer spells out (a page unreadable twice, an edited comment keeping only what it still says) are unchanged in
    # the code and in DECISIONS.md.
    html = get_how(tmp_path, monkeypatch)
    words = text_of(THREADS.search(html).group(1))
    # Changed on purpose again 5 Dec 2026 (Noemi's rule of 2 Dec 2026, no re-checks; her yes, "how page ok", 2 Dec
    # 2026): no kept comment is checked again, so the threads section says only where they come from and what is kept.
    assert ("We read the threads through third-party services that collect public Reddit posts, and we keep only the "
            "comments our answers use.") in words
    assert "check each one on Reddit again" not in words and "edited away" not in words
    assert "whenever an answer is about to show it" not in words and "twice at least" not in words
    assert "at least every" not in words and "couldn't check in that time" not in words
    assert 'data-config="LIBRARY_VERIFY_DAYS"' not in html


def test_the_how_page_no_longer_explains_offline_test_answers_in_the_threads_section(tmp_path, monkeypatch):
    # Noemi, 1 Dec 2026: the line on answers made without the live check "in our offline tests" comes off the page.
    words = text_of(THREADS.search(get_how(tmp_path, monkeypatch)).group(1))
    assert "offline tests" not in words and "re-read on Reddit in the last" not in words


def test_the_how_page_tells_a_writer_to_ask_in_the_feedback_box_to_have_a_comment_taken_out(tmp_path, monkeypatch):
    # Changed on purpose 1 Dec 2026 (Noemi: "no, ask them to put their request in the feedback section"): the request
    # goes through the feedback box under each answer, and no email address is on the page any more.
    html = get_how(tmp_path, monkeypatch)
    assert ("If you wrote a comment we quote and would like it taken out, tell us in the feedback box under the answer "
            "and we’ll remove it.") in text_of(THREADS.search(html).group(1))  # where the page says where threads come from
    assert "n.ferrarese20" not in html and "[at]" not in html and "mailto" not in html and "@gmail" not in html
    assert not hasattr(how_page, "REMOVAL_CONTACT")


def test_the_how_page_says_where_a_writers_account_age_and_karma_come_from(tmp_path, monkeypatch):
    words = text_of(VOICES.search(get_how(tmp_path, monkeypatch)).group(1))
    assert ("A writer’s account age and karma come from the same services’ record of public Reddit posts: we read them "
            "once and keep that reading, with its date.") in words


def test_the_readme_says_a_quote_is_shown_only_when_found_word_for_word_in_its_saved_comment():
    # Changed on purpose 5 Dec 2026 (Noemi's rule of 2 Dec 2026, no re-checks; the review of integration-1206, PROPOSED
    # for her yes with the deploy ask): it said "A quote is shown only with a passing check of its comment on Reddit
    # from the last 48 hours (...), so once a check finds the comment deleted or removed, or edited so the quote is
    # gone, the quote is never shown.", no longer true once the site has no live check.
    text = " ".join((REPO / "README.md").read_text(encoding="utf-8").split())
    assert ("A quote is shown only when it is found word for word in its comment as saved when the thread was read, "
            "with a link to that comment on Reddit. A comment that recommended a product when it was posted keeps "
            "counting even if it was later deleted or edited, so quotes aren’t checked on Reddit again before they are "
            "shown.") in text
    assert "at least every 30 days" not in text and "48 hours" not in text


# --- The deploy ---

def test_the_site_runs_with_the_open_model_off():
    service = _command(DEPLOY_SH.read_text(encoding="utf-8"), '$GCLOUD run deploy')
    assert "CREDIBLE_RECS_QUERY_MODEL=off" in service


def test_the_plan_job_still_starts_daily_and_knows_when_it_was_deployed():
    script = DEPLOY_SH.read_text(encoding="utf-8")
    job = _command(script, '$GCLOUD run jobs deploy')
    assert "CREDIBLE_RECS_DEPLOYED_AT=${DEPLOYED_AT}" in job
    assert 'DEPLOYED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"' in script
    assert '--schedule "0 4 * * *"' in _command(script, '$GCLOUD scheduler jobs "$VERB" http')


def test_visitors_keep_15000_seconds_of_on_demand_reading_and_backfill_keeps_the_rest_of_the_month():
    assert config.ON_DEMAND_GUARD_FREE_SECONDS == 15_000
    # WS-3, 1 Dec 2026 (PLAN 2.2): backfill's share is the month less visitors' 15,000 (their least reservation, twice
    # what they read the month before when that is more), where it was half the month.
    month, free = config.ON_DEMAND_MONTH_SECONDS, config.ON_DEMAND_GUARD_FREE_SECONDS
    assert config.ON_DEMAND_BACKFILL_SECONDS == month - free == 77_000


def test_the_image_holds_no_open_model_and_no_step_that_fails_quietly():
    # D4 (30 Nov 2026, for Noemi's answer; in its own last commit, so it can be dropped): the site runs with the open
    # model off (the test above), so the image no longer installs llama-cpp-python or downloads the model (a 1.1 GB file,
    # most of the image), and no step ends in a warning when it fails: a build has everything it lists, or it stops.
    docker = (REPO / "deploy" / "cloudrun" / "Dockerfile").read_text(encoding="utf-8")
    steps = "\n".join(line for line in docker.splitlines() if not line.lstrip().startswith("#"))
    assert "llama" not in steps and ".gguf" not in steps and "huggingface.co" not in steps
    assert "|| echo" not in steps and "|| true" not in steps
    assert "MALLOC_ARENA_MAX=2" in docker and 'CMD ["sh", "-c", "exec python -m engine.web --public' in docker
