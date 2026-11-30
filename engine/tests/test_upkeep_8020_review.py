"""The review of branch upkeep-8020 (30 Nov 2026, the 80/20 round): four reviewers read it, and a second reviewer
confirmed each finding. Each test here failed before its fix.

1. A run that couldn't read the verification record from the bucket (a failed call, a timeout, no access token) wrote
   back what it had: on the job's empty disk, next to nothing. With no blanket re-read of kept comments, nothing read
   them again, so the record's reads (a page unreadable once, a week before its second time) were lost. Now "there is
   none yet" is told apart from "it couldn't be read", a run that couldn't read it writes none back, and a run writes
   over the version it read only (another run's record is taken in first).

Made-up threads, pages and Google: no test reads data/ or reaches the network.
"""

from datetime import timedelta
from urllib.parse import quote as url_quote

from engine import precheck
from engine.tests.fake_google import FakeGoogle
from engine.tests.test_live_check import Clock
from engine.tests.test_precheck_plan import BUCKET, a_checker, the_plan
from engine.tests.test_precheck_plan import plan_run as a_plan_run
from engine.tests.test_verify import day, slimmed_library
from engine.verify import LEDGER_NAME, Ledger

RECORD = f"live_check/{LEDGER_NAME}"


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
