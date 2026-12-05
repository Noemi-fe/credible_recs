"""The review of branch upkeep-8020 (30 Nov 2026, the 80/20 round): four reviewers read it, and a second reviewer
confirmed each finding. Each test here failed before its fix.

1. A run that couldn't read the verification record from the bucket (a failed call, a timeout, no access token) wrote
   back what it had: on the job's empty disk, next to nothing. With no blanket re-read of kept comments, nothing read
   them again, so the record's reads (a page unreadable once, a week before its second time) were lost. Now "there is
   none yet" is told apart from "it couldn't be read", a run that couldn't read it writes none back, and a run writes
   over the version it read only (another run's record is taken in first).
2. What visitors read promised more than the code does: the How page's test questions spoke of a "regular re-check"
   that no longer runs, its sentence on kept comments left out the page unreadable twice, and the README credited every
   shown quote's check to Reddit's embed page (a check through Bright Data counts too) and said a deleted comment is
   never quoted (until a check finds it gone, its last pass counts for 48 hours).
3. A comment that lost its words for a page unreadable twice was kept as "expired", so `extract check` said a reply's
   source "wasn't verified on Reddit within 30 days", a rule that no longer runs. It has its own reason now.
4. On the day between, Bright Data's capped records went to the cheapest threads, not to picks' own quotes first, as
   on a plan day: the plan now carries each link's rank (its tier, section and first-request flag) to the day between.
5. A trickle of kept comments' re-reads (LIBRARY_VERIFY_READS) or the fallback tiers (PLAN_FALLBACK_TIER_DAYS), both
   off now, make lists that are per day, which a day between would only repeat: with either on, the plan is worked out
   every day.
6. DEPLOY.md's by-hand command for the job left out CREDIBLE_RECS_DEPLOYED_AT, so a deploy made from it would keep a
   plan written before it.

Made-up threads, pages and Google: no test reads data/ or reaches the network.
"""

import json
import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote as url_quote

from engine import config, precheck
from engine.parse_reddit import parse_thread_url
from engine.tests.fake_google import FakeGoogle
from engine.tests.test_how_page import EXAMPLE, get_how, text_of
from engine.tests.test_cloudrun import DEPLOY_SH, _command
from engine.tests.test_live_check import Clock
from engine.read_ahead import PLAN_NAME, plan_bytes, read_plan
from engine.tests.test_pipeline import REQUEST
from engine.tests.test_precheck import library
from engine.tests.test_precheck_plan import BUCKET, a_checker, the_plan
from engine.tests.test_precheck_plan import plan_run as a_plan_run
from engine.tests.test_verify import day, extraction_of, slimmed_library, thread_of
from engine.extract import check_extraction
from engine.models import Thread
from engine.verify import LEDGER_NAME, Ledger, apply_checks

RECORD = f"live_check/{LEDGER_NAME}"
REPO = Path(__file__).resolve().parents[2]
THREADS = re.compile(r'<section class="step" aria-labelledby="threads">(.*?)</section>', re.DOTALL)


class ReadsFail:
    """Google as the job sees it while one object's reads fail (HTTP 503, as a timeout or a missing access token would
    fail them too): every other call goes to the made-up Google."""

    def __init__(self, google: FakeGoogle, name: str):
        self.google, self.path, self.failing = google, url_quote(f"live_check/{name}", safe=""), True

    def __call__(self, method, url, headers, body=None, timeout=None):
        if self.failing and method == "GET" and f"/o/{self.path}" in url:
            self.google.calls.append((method, url))
            return 503, b'{"error": "backend error"}'
        return self.google(method, url, headers, body, timeout)


def a_record(google: FakeGoogle, now) -> tuple[int, bytes]:
    """The bucket's record before the run: a pass, and a page unreadable once (its second time, a week on, makes the
    comment go). Its version and content, as the bucket holds them."""
    record = Ledger()
    record.record("s1kept", now - timedelta(days=1), "passing")
    record.record("s4source", now - timedelta(days=3), "unreadable")
    google.put(BUCKET, RECORD, record.dumps(now - timedelta(days=1)))
    return google.objects[(BUCKET, RECORD)]


def minutes_go_by(monkeypatch, clock, name: str, minutes: float = 8):
    """The real library's work takes minutes (working the plan out takes about 8), so the bucket's rest after a failed
    call (BUCKET_REST_SECONDS, 60) is long over by the time the run writes: the made-up library is quick, so its clock
    is moved on as the real one would be."""
    work = getattr(precheck, name)

    def slow(*args, **kwargs):
        done = work(*args, **kwargs)
        clock.now += timedelta(minutes=minutes)
        return done

    monkeypatch.setattr(precheck, name, slow)


# --- 1. A record that couldn't be read is never written over ---

def test_a_plan_day_that_couldnt_read_the_record_leaves_the_buckets_record_as_it_was(tmp_path, monkeypatch, capsys):
    root = slimmed_library(tmp_path)
    google, clock = FakeGoogle(buckets=(BUCKET,)), Clock()
    clock.now = day(10)
    before = a_record(google, clock.now)
    minutes_go_by(monkeypatch, clock, "_work_out")
    assert a_plan_run(tmp_path, ReadsFail(google, LEDGER_NAME), clock, root, requests=("electric kettle",)) == 0
    assert google.objects[(BUCKET, RECORD)] == before  # the same version, every read it held still there
    assert the_plan(google) is not None  # the site still gets its plan
    assert "verification record couldn't be read" in capsys.readouterr().out


def test_the_day_between_that_couldnt_read_the_record_leaves_the_buckets_record_as_it_was(tmp_path, monkeypatch):
    root = slimmed_library(tmp_path)
    google, clock = FakeGoogle(buckets=(BUCKET,)), Clock()
    clock.now = day(10)
    a_plan_run(tmp_path, google, clock, root, requests=("electric kettle",))
    plan = the_plan(google)
    clock.now = day(11)
    before = a_record(google, clock.now)
    minutes_go_by(monkeypatch, clock, "record_saved_checks", minutes=2)
    no_reads = lambda: None  # noqa: E731 (nothing needs Bright Data: the step finds nothing to read)
    checker = a_checker(tmp_path, ReadsFail(google, LEDGER_NAME), clock)
    assert precheck.keep_plan_run(root, checker, plan, bright_data=no_reads) == 0
    assert google.objects[(BUCKET, RECORD)] == before
    assert the_plan(google).written_at == plan.written_at  # the plan is still written back


def test_a_hand_run_that_couldnt_read_the_record_leaves_the_buckets_record_as_it_was(tmp_path, monkeypatch):
    root = slimmed_library(tmp_path)
    google, clock = FakeGoogle(buckets=(BUCKET,)), Clock()
    clock.now = day(10)
    before = a_record(google, clock.now)
    minutes_go_by(monkeypatch, clock, "verify_kept")
    checker = a_checker(tmp_path, ReadsFail(google, LEDGER_NAME), clock)
    precheck.verify_step(root, checker, dry_run=False, limit=0, now=clock.now)
    assert google.objects[(BUCKET, RECORD)] == before


def test_with_no_record_yet_the_run_writes_the_first_one(tmp_path):
    root = slimmed_library(tmp_path)
    google, clock = FakeGoogle(buckets=(BUCKET,)), Clock()
    clock.now = day(10)
    assert (BUCKET, RECORD) not in google.objects  # the bucket answers that there is none: nothing to lose
    a_plan_run(tmp_path, google, clock, root, requests=("electric kettle",))
    assert (BUCKET, RECORD) in google.objects


def test_a_run_never_writes_over_a_record_another_run_saved_after_its_read(tmp_path):
    root = slimmed_library(tmp_path)
    google, clock = FakeGoogle(buckets=(BUCKET,)), Clock()
    clock.now = day(10)
    a_record(google, clock.now)

    def another_run_saves_first():  # say, a run by hand on Noemi's computer, between this run's read and its write
        theirs = Ledger.loads(google.objects[(BUCKET, RECORD)][1])
        theirs.record("s2agree", clock.now - timedelta(hours=1), "passing")
        google.put(BUCKET, RECORD, theirs.dumps(clock.now))

    google.before_writing[RECORD] = another_run_saves_first
    a_plan_run(tmp_path, google, clock, root, requests=("electric kettle",))
    record = Ledger.loads(google.objects[(BUCKET, RECORD)][1])
    assert record.get("s2agree") is not None and record.get("s2agree").outcome == "passing"  # theirs, taken in
    assert record.get("s4source").outcome == "unreadable" and record.get("s1kept").outcome == "passing"


# --- 2. What the How page and the README say is what the code does ---

def test_the_test_questions_line_says_what_offline_answers_check_not_a_regular_re_check(tmp_path, monkeypatch):
    # No kept comment is read again on a schedule since 30 Nov 2026, so "waiting for their regular re-check" promised
    # something that no longer happens: offline answers use only threads checked on Reddit in the last
    # LIVE_CHECK_SHOWN_DAYS days, and the line says that, with the days from config.
    data = json.loads(json.dumps(EXAMPLE))
    data["end_to_end"]["threads_waiting_live_check"] = 56
    monkeypatch.setattr(config, "LIVE_CHECK_SHOWN_DAYS", 10)
    words = text_of(get_how(tmp_path, monkeypatch, data))
    assert "56 saved threads hadn’t been checked on Reddit in the last 10 days" in words
    assert "re-check" not in words and "waiting for their" not in words


def test_the_how_page_keeps_the_unreadable_twice_rule_out_of_its_plain_sentence(tmp_path, monkeypatch):
    # Changed on purpose 1 Dec 2026 (Noemi: the kept-comments sentence was "way too detailed"): the page no longer
    # names a page unreadable twice or its days; the rule itself is unchanged (engine/library.py, DECISIONS.md), and a
    # changed LIBRARY_UNREADABLE_LAPSE_DAYS must not bring a number back into the sentence.
    html = get_how(tmp_path, monkeypatch)
    threads = THREADS.search(html).group(1)
    assert 'data-config="LIBRARY_UNREADABLE_LAPSE_DAYS"' not in threads
    monkeypatch.setattr(config, "LIBRARY_UNREADABLE_LAPSE_DAYS", 9)
    words = text_of(THREADS.search(get_how(tmp_path, monkeypatch)).group(1))
    assert "9 days" not in words and "twice" not in words
    # Changed on purpose 5 Dec 2026 (Noemi's rule of 2 Dec 2026, no re-checks; her yes, "how page ok"): the sentence was
    # "...so we never quote words that have since been deleted, removed or edited away."
    assert "and we keep only the comments our answers use." in words


def test_the_readme_claims_no_more_than_the_checks_do():
    # Changed on purpose 5 Dec 2026 (Noemi's rule of 2 Dec 2026, no re-checks; the review of integration-1206): the
    # sentence named Bright Data's checks and the 48 hours of the live check, which the site no longer runs. It now
    # claims the word-for-word check against the saved comment, which every answer still makes, and nothing more.
    text = " ".join((REPO / "README.md").read_text(encoding="utf-8").split())
    sentence = text[text.index("A quote is shown only"):]
    sentence = sentence[:sentence.index(".") + 1]
    assert "word for word" in sentence and "as saved" in sentence and "48 hours" not in sentence
    assert "own embed page from the last 48 hours" not in text and "is never quoted" not in text


# --- 3. A page unreadable twice is its own reason ---

def rejected(root) -> dict[str, str]:
    return {m.comment_id: why for m, why in check_extraction(extraction_of(root), thread_of(root)).rejected}


def test_a_reply_whose_source_was_unreadable_twice_says_so_not_a_30_day_rule(tmp_path):
    root = slimmed_library(tmp_path)
    ledger = Ledger()
    ledger.record("s4source", day(3), "unreadable")  # the comment s5reply takes its product from
    ledger.record("s4source", day(11), "unreadable")  # a week on: it goes at the next deploy
    assert apply_checks(root, ledger, now=day(12)).dropped == {"unreadable": 1}
    assert thread_of(root).whole_thread.dropped == {"s4source": "unreadable"}
    why = rejected(root)["s5reply"]
    assert "s4source" in why and f"twice, at least {config.LIBRARY_UNREADABLE_LAPSE_DAYS} days apart" in why
    assert "within" not in why and "30 days" not in why


def test_a_source_dropped_as_expired_before_30_nov_still_says_the_30_days(tmp_path):
    # Drops made before the change (an "expired" source: unread too long, or unreadable twice from 25 Oct) keep the
    # message they had: the library's threads aren't rewritten.
    root = slimmed_library(tmp_path)
    ledger = Ledger()
    ledger.record("s4source", day(3), "unreadable")
    ledger.record("s4source", day(11), "unreadable")
    apply_checks(root, ledger, now=day(12))
    path = root / "threads" / f"{thread_of(root).id}.json"
    thread = thread_of(root)
    older = thread.model_copy(update={"whole_thread": thread.whole_thread.model_copy(update={
        "dropped": {"s4source": "expired"}})})
    path.write_text(Thread.model_validate(older.model_dump()).model_dump_json(), encoding="utf-8")
    assert f"wasn't verified on Reddit within {config.LIBRARY_VERIFY_DAYS} days" in rejected(root)["s5reply"]


# --- 4. The day between ranks Bright Data's reads as the plan day does ---

def bright_data_given(monkeypatch) -> list[list]:
    """The candidates each run gives Bright Data's step, in order (the step itself does nothing here)."""
    given = []

    def step(candidates, *args, **kwargs):
        given.append(list(candidates))
        return precheck.BrightDataReading(off=True)

    monkeypatch.setattr(precheck, "verify_through_bright_data", step)
    return given


def thread_order(candidates, lib) -> list[str]:
    """The order Bright Data's step reads their threads in (precheck._value_order, with each thread's cost)."""
    by_thread = {}
    for candidate in candidates:
        by_thread.setdefault(parse_thread_url(candidate.url)[1], []).append(candidate)
    costs = {post_id: precheck._records_estimate(lib, post_id) for post_id in by_thread}
    return sorted(by_thread, key=lambda post_id: precheck._value_order(by_thread[post_id], costs[post_id]))


def test_the_day_between_gives_bright_data_the_plans_ranking_picks_own_quotes_first(tmp_path, monkeypatch):
    lib, google, clock = library(tmp_path), FakeGoogle(buckets=(BUCKET,)), Clock()
    given = bright_data_given(monkeypatch)
    a_plan_run(tmp_path, google, clock, lib)
    plan = the_plan(google)
    clock.now += timedelta(hours=24)
    assert precheck.keep_plan_run(lib, a_checker(tmp_path, google, clock), plan, bright_data=lambda: None) == 0
    plan_day, day_between = given
    rank = lambda c: (c.url, c.tier, c.section, c.first)  # noqa: E731
    assert {c.section for c in plan_day} == {0, 1}  # a pick's own quotes, and the answer's other quotes
    assert [rank(c) for c in day_between] == [rank(c) for c in plan_day]
    assert thread_order(day_between, lib) == thread_order(plan_day, lib)
    assert the_plan(google).ranks == plan.ranks  # written back with the plan, for the site's next plan read


def test_a_plan_keeps_each_links_rank_and_an_older_plan_reads_without_them():
    when = Clock().now
    ranked = read_plan(plan_bytes(["https://www.reddit.com/r/Coffee/comments/1kett01/k/c1/",
                                   "https://www.reddit.com/r/Coffee/comments/1kett01/k/c2/"], [], {}, when,
                                  ranks=[(0, 0, True), (0, 1, False)]))
    assert ranked.ranks == ((0, 0, True), (0, 1, False))
    older = read_plan(plan_bytes(["https://www.reddit.com/r/Coffee/comments/1kett01/k/c1/"], [], {}, when))
    assert older.ranks == ()
    mismatched = read_plan(plan_bytes(["https://www.reddit.com/r/Coffee/comments/1kett01/k/c1/"], [], {}, when,
                                      ranks=[(0, 0, True), (0, 1, False)]))
    assert mismatched.ranks == () and len(mismatched.answers) == 1  # ranks that don't fit the links are left out


# --- 5. A list that is per day needs a plan every day ---

def a_plan_of(hours_ago: float, clock):
    return read_plan(plan_bytes([], [], {}, clock.now - timedelta(hours=hours_ago)))


def test_with_the_fallback_tiers_or_a_trickle_on_the_plan_is_worked_out_every_day(monkeypatch):
    clock = Clock()
    yesterdays = a_plan_of(24, clock)
    assert not precheck.plan_due(yesterdays, clock.now)  # as built: every other day
    assert precheck.plan_due(yesterdays, clock.now, verify_limit=1_000)  # the trickle she was offered
    monkeypatch.setattr(precheck, "PLAN_FALLBACK_TIER_DAYS", 5)
    assert precheck.plan_due(yesterdays, clock.now)


def test_the_job_asked_for_a_trickle_works_the_plan_out_on_what_would_be_the_day_between(tmp_path, monkeypatch):
    google, clock = FakeGoogle(buckets=(BUCKET,)), Clock()
    ran = []
    monkeypatch.setattr(precheck, "requests_to_check", lambda: [REQUEST])
    monkeypatch.setattr(precheck.on_demand, "precheck_types", lambda environ, library_dir: [])
    monkeypatch.setattr(precheck, "checker_from_env", lambda **settings: a_checker(tmp_path, google, clock))
    monkeypatch.setattr(precheck.pipeline, "cached_profiles", lambda: None)
    monkeypatch.setattr(precheck, "bright_data_from_env", lambda *args: None)
    monkeypatch.setattr(precheck, "plan_run", lambda *args, **kwargs: ran.append(kwargs.get("verify_limit")) or 0)
    monkeypatch.setattr(precheck, "keep_plan_run", lambda *args, **kwargs: ran.append("kept") or 0)
    monkeypatch.delenv("CREDIBLE_RECS_DEPLOYED_AT", raising=False)
    google.put(BUCKET, f"live_check/{PLAN_NAME}", plan_bytes([], [], {}, clock.now - timedelta(hours=24)))
    precheck.main(["--plan"])
    precheck.main(["--plan", "--verify", "1000"])
    assert ran == ["kept", 1000]


# --- 6. The deploy by hand sets what deploy.sh sets ---

def settings_of(command: str) -> set[str]:
    """The names a `gcloud ... --set-env-vars` command sets."""
    values = command.split("--set-env-vars", 1)[1].split()[0]
    return set(re.findall(r"(CREDIBLE_RECS_[A-Z_]+)=", values))


def test_deploy_md_sets_the_job_every_setting_deploy_sh_sets_the_deploy_time_included():
    script = DEPLOY_SH.read_text(encoding="utf-8")
    by_script = settings_of(_command(script, '$GCLOUD run jobs deploy "$JOB"'))
    on_demand = script.split("ON_DEMAND_PRECHECK_VARS=", 1)[1].split("\n")[0]  # added to the job's when it is on
    by_script |= set(re.findall(r"(CREDIBLE_RECS_[A-Z_]+)=", on_demand))
    by_hand = settings_of(_command((DEPLOY_SH.parent / "DEPLOY.md").read_text(encoding="utf-8"),
                                   "gcloud run jobs deploy credible-recs-precheck"))
    assert "CREDIBLE_RECS_DEPLOYED_AT" in by_script
    assert by_script <= by_hand, by_script - by_hand
