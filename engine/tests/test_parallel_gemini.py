"""Gemini calls in parallel within the free tier's per-minute limit (E10 read-while-you-wait, 1 Dec 2026).

A quick first read sends its threads' parts to Gemini together instead of one every 6 seconds. The client keeps every
call inside the free tier's limit whoever asks and from however many threads: at most `per_minute` calls start in any
60 seconds (Flash-Lite's free tier: 15 a minute, read from Gemini's own 429 answers), and a 429 that names a lower
per-minute limit lowers it. Every call is counted once, whatever thread made it. No test reaches the network
(engine/tests/conftest.py).
"""

import json
import threading

from engine.gemini_extract import DailyLimitReached, GeminiClient, GeminiError, extract_threads, minute_limit
from engine.tests.factories import make_comment, make_thread, write_gold

QUOTE = "I've used the CeraVe SA Cleanser for 2 years."  # in comment c1aaaa of the made-up thread (factories)


def a_reply(text: str) -> dict:
    """Gemini's answer for a part: every comment shown in it with a mention, quoting its own body."""
    ids = [line[1:].split("]")[0] for line in text.splitlines() if line.startswith("[c")]
    mentions = [{"comment_id": cid, "product": f"Brand {cid} cleanser", "category": "skincare",
                 "product_type": "cleanser", "stance": "recommend", "evidence": "long-term use",
                 "evidence_tags": ["long-term use"], "quote": "A readable comment."} for cid in ids]
    return {"candidates": [{"content": {"parts": [{"text": json.dumps({"mentions": mentions})}]}}]}


class Still:
    """A clock that never moves on its own, and a sleep that only writes down what it was asked to wait."""

    def __init__(self):
        self.now, self.waits = 0.0, []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)


def test_calls_start_at_most_per_minute_in_any_sixty_seconds():
    clock = Still()
    client = GeminiClient(key="test-key", fetch=lambda url, headers, body: a_reply(""), sleep=clock.sleep,
                          min_interval=0, per_minute=3, clock=clock)
    for _ in range(7):
        client.generate("system", "user")
    assert client.starts == [0, 0, 0, 60, 60, 60, 120]
    assert client.calls == 7


def test_the_old_pace_is_kept_when_no_per_minute_limit_is_given():
    clock = Still()
    client = GeminiClient(key="test-key", fetch=lambda url, headers, body: a_reply(""), sleep=clock.sleep,
                          min_interval=6, clock=clock)
    for _ in range(3):
        client.generate("system", "user")
    assert client.starts == [0, 6, 12]  # one call every min_interval seconds, as the reader has always paced


def test_parallel_callers_share_one_limit_and_every_call_is_counted_once():
    clock = Still()
    seen = []
    lock = threading.Lock()

    def fetch(url, headers, body):
        with lock:
            seen.append(1)
        return a_reply("")

    client = GeminiClient(key="test-key", fetch=fetch, sleep=clock.sleep, min_interval=0, per_minute=4, clock=clock)
    callers = [threading.Thread(target=client.generate, args=("system", "user")) for _ in range(12)]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join()
    assert client.calls == 12 == len(seen)
    assert sorted(client.starts) == [0] * 4 + [60] * 4 + [120] * 4  # never more than 4 in any 60 seconds
    assert len(client.call_seconds) == 12


def test_a_429_naming_a_per_minute_limit_is_read_and_lowers_the_clients():
    answer = json.dumps({"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [
            {"quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests",
             "quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "quotaValue": "10"}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "41s"}]}})
    assert minute_limit(answer) == 10
    assert minute_limit(answer.replace("PerMinute", "PerDay")) is None  # the daily limit is another matter
    tokens = answer.replace("GenerateRequestsPerMinute", "GenerateContentInputTokensPerModelPerMinute")
    assert minute_limit(tokens.replace('"10"', '"250000"')) is None  # tokens a minute: not a count of calls
    assert minute_limit("not json") is None

    answers = [GeminiError("Gemini answered 429: too many requests", status=429, per_minute=10), a_reply("")]

    def fetch(url, headers, body):
        reply = answers.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    clock = Still()
    client = GeminiClient(key="test-key", fetch=fetch, sleep=clock.sleep, min_interval=0, per_minute=15, clock=clock,
                          busy_pauses=(15,))
    client.generate("system", "user")
    assert client.per_minute == 10 and client.calls == 2 and 15 in clock.waits  # the usual pause, then asked again


def threads_folder(tmp_path, comments_each=(1, 1, 1)):
    threads = []
    for n, count in enumerate(comments_each, 1):
        tid = f"1fake0{n}"
        comments = [make_comment(f"c{n}{i:03d}", thread_id=tid) for i in range(count)]
        threads.append(make_thread(id=tid, url=f"https://www.reddit.com/r/SkincareAddiction/comments/{tid}/x/",
                                   comments=comments))
    write_gold(tmp_path, threads, voices=None, mentions=None)
    return tmp_path / "threads"


def answer_by_text(url, headers, body):
    return a_reply(json.loads(body)["contents"][0]["parts"][0]["text"])


def saved(folder, tid) -> dict:
    data = json.loads((folder / "extracted" / f"{tid}.json").read_text(encoding="utf-8"))
    return {name: data[name] for name in ("mentions", "notes", "care", "agreements", "thread_id", "extractor")}


def test_threads_extracted_in_parallel_are_written_as_one_at_a_time_writes_them(tmp_path):
    folder = threads_folder(tmp_path, comments_each=(5, 1, 3))
    one = GeminiClient(key="test-key", model="gemini-test", fetch=answer_by_text, sleep=lambda s: None, min_interval=0)
    alone = extract_threads(folder, tmp_path / "one", one, part_comments=2)
    many = GeminiClient(key="test-key", model="gemini-test", fetch=answer_by_text, sleep=lambda s: None,
                        min_interval=0, per_minute=15)
    together = extract_threads(folder, tmp_path / "many", many, part_comments=2, workers=4)
    assert together.written == alone.written == ["1fake01", "1fake02", "1fake03"]
    assert one.calls == many.calls == 3 + 1 + 2  # a part of 2 comments each
    for tid in alone.written:
        assert saved(tmp_path / "many", tid) == saved(tmp_path / "one", tid)  # the parts joined in their order
    first = saved(tmp_path / "many", "1fake01")["mentions"]
    assert [m["comment_id"] for m in first] == [f"c1{i:03d}" for i in range(5)]


def test_a_parallel_batch_stops_at_the_daily_limit_and_says_which_threads_werent_written(tmp_path):
    folder = threads_folder(tmp_path, comments_each=(1, 1, 1))
    asked = []
    lock = threading.Lock()

    def fetch(url, headers, body):
        text = json.loads(body)["contents"][0]["parts"][0]["text"]
        with lock:
            asked.append(text.split()[1])
        if "1fake02" in text.split()[1]:
            raise DailyLimitReached("Gemini answered 429: the free allowance for the day is used up", status=429)
        return a_reply(text)

    client = GeminiClient(key="test-key", model="gemini-test", fetch=fetch, sleep=lambda s: None, min_interval=0,
                          per_minute=15)
    report = extract_threads(folder, tmp_path / "out", client, workers=1 + 1)
    assert report.stopped and "day" in report.stopped
    assert "1fake02" in report.not_sent and "1fake02" not in report.written and report.failed == {}
    assert not (tmp_path / "out" / "extracted" / "1fake02.json").exists()
    assert sorted(report.written + report.not_sent) == ["1fake01", "1fake02", "1fake03"]
