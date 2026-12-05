"""A quick first read, while the visitor waits (E10 read-while-you-wait, 1 Dec 2026).

Noemi's rule of 1 Dec 2026: "we need to look for it at the same time if we haven't checked it already, and provide a
sufficient and satisfying answer." Until now a request whose kind the library held too little about was queued for a
normal read (engine.on_demand: the full search plan, up to 8 threads within 30 Gemini calls, one call every 6 seconds),
14 to 17 minutes, and the visitor was told to check back. A quick read gets a first answer's threads in a few minutes:

1. aimed searches (aimed_searches): the kind's words, then the kind's and its defining wish's words, in the first
   QUICK_READ_COMMUNITIES communities decided for it, the newest QUICK_READ_POSTS_EACH posts each over the whole
   history; no warning or advice searches, no halves of a search that timed out (it is named and left out);
2. the best QUICK_READ_THREADS threads (choose: engine.sources.usable_posts' ranking, buying advice and the wish first,
   then comments), within QUICK_READ_CALLS Gemini calls, never a thread the library or the bundle already holds;
3. each thread read from the archive in turn, and its parts sent to Gemini as soon as it is read, together with the
   other threads' parts (QUICK_READ_GEMINI_WORKERS at a time; the client's per-minute limit holds across them:
   engine.gemini_extract), so the extraction runs while the next thread is read;
4. every quote checked word for word (engine.extract.check_extraction), as for every other thread.

The normal read then carries on in the background as before, counting the quick read's threads among its own.
read_quickly returns the threads and their extractions as text, for the caller to put where it keeps them (the reading
job's bundle; a measurement's scratch library), with each step's time and each call's: the measurement of step 1
(eval/quick_read_measure.py) and the progress the page shows (`on_step`: "searching", "reading", "checking", "done").
"""

import json
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from engine.config import (
    QUICK_READ_CALLS,
    QUICK_READ_COMMUNITIES,
    QUICK_READ_GEMINI_WORKERS,
    QUICK_READ_MIN_COMMENTS,
    QUICK_READ_POSTS_EACH,
    QUICK_READ_THREADS,
    QUICK_READ_WISH_WORDS,
    REMOVED_THREADS,
)
from engine.query import ParsedQuery

REPO_ROOT = Path(__file__).resolve().parents[1]


def plain_id(post: dict) -> str:
    return str(post["id"]).removeprefix("t3_")


def aimed_searches(query: ParsedQuery, wishes: Iterable[str] | None = None,
                   communities: int = QUICK_READ_COMMUNITIES, wish_words: int = QUICK_READ_WISH_WORDS
                   ) -> list[tuple[str, str]]:
    """The quick read's searches, (community, words) in order: the kind's title words (engine.sources.finder_terms'
    first) in each of the request's first `communities` communities, then the same with each of its first `wish_words`
    wishes added ("watch strap leather"). `wishes`: the defining wishes the request was handed over with, when it was;
    else its need words (engine.sources.need_words). A wish the kind's words already hold adds no search."""
    from engine.sources import finder_terms, need_words

    term = finder_terms(query.product_type)[0]
    places = list(query.subreddits)[:communities]
    wished = [w for w in (need_words(query) if wishes is None else list(wishes)) if w and w not in term.split()]
    plan = [(place, term) for place in places]
    plan += [(place, f"{term} {wish}") for wish in wished[:wish_words] for place in places]
    return list(dict.fromkeys(plan))


def search(archive, plan: list[tuple[str, str]], posts_each: int = QUICK_READ_POSTS_EACH,
           clock: Callable[[], float] = time.monotonic) -> tuple[list[dict], list[dict]]:
    """Asks the archive each search of `plan` (the newest `posts_each` posts, any year), and each that failed once more
    at the end of the round: the archive's busy answers (422, "Timeout. Maybe slow down a bit") come and go within
    seconds (step 1, 1 Dec 2026: the same search failed and then answered in 5 seconds a few minutes later). Never
    asked again in halves: the visitor is waiting. The posts found, each once, and what each search did: its community
    and words, seconds, posts found, calls, whether it was asked again, and why it failed."""
    from engine.arctic_shift import ArcticShiftError

    posts: dict[str, dict] = {}
    log = []

    def ask(entry: dict) -> None:
        began, before = clock(), getattr(archive, "calls", 0)
        try:
            found = archive.search_posts(entry["subreddit"], entry["term"], limit=posts_each)
            entry["failed"] = None
        except ArcticShiftError as error:
            found, entry["failed"] = [], str(error)[:200]
        entry["seconds"] = round(entry.get("seconds", 0.0) + clock() - began, 3)
        entry["calls"] = entry.get("calls", 0) + getattr(archive, "calls", 0) - before
        entry["found"] = len(found)
        for post in found:
            posts.setdefault(plain_id(post), post)

    for subreddit, term in plan:
        log.append({"subreddit": subreddit, "term": term, "again": False})
        ask(log[-1])
    for entry in [entry for entry in log if entry["failed"]]:
        entry["again"] = True
        ask(entry)
    return list(posts.values()), log


def ranked(query: ParsedQuery, posts: list[dict], skip: set[str] | frozenset[str],
           min_comments: int = QUICK_READ_MIN_COMMENTS) -> list[dict]:
    """The candidates, best first (engine.sources.usable_posts: the request's communities, `min_comments` comments or
    more, ranked by rank_posts), without the threads in `skip` (held already), Noemi's removed ones and the gold
    threads she hasn't labelled (never sent anywhere)."""
    from engine.gold import unlabelled_gold_ids
    from engine.sources import usable_posts

    never = set(skip) | set(REMOVED_THREADS) | unlabelled_gold_ids()
    return [post for post in usable_posts(query, posts, min_comments) if plain_id(post) not in never]


def choose(query: ParsedQuery, posts: list[dict], skip: set[str] | frozenset[str], threads: int = QUICK_READ_THREADS,
           calls: int = QUICK_READ_CALLS) -> list[dict]:
    """The best `threads` candidates (ranked) whose extractions fit `calls` Gemini calls together, each counted from
    the comments its post says it has (engine.on_demand.estimated_calls); one that doesn't fit is passed over for the
    next."""
    from engine.on_demand import estimated_calls

    chosen, room = [], calls
    for post in ranked(query, posts, skip):
        if len(chosen) >= threads:
            break
        need = estimated_calls(post)
        if need > room:
            continue
        chosen.append(post)
        room -= need
    return chosen


@dataclass
class QuickRead:
    """What a quick read did: the threads it read and extracted (as their files' text), and where its time went."""

    product_type: str
    searches: list[dict] = field(default_factory=list)  # search's log, one entry a search
    candidates: int = 0  # the usable posts the searches found (ranked), the held ones left out
    chosen: list[dict] = field(default_factory=list)  # the threads chosen: id, community, comments, calls counted
    read: list[str] = field(default_factory=list)  # thread ids read from the archive
    extracted: list[str] = field(default_factory=list)  # thread ids extracted (and checked)
    threads: dict[str, str] = field(default_factory=dict)  # thread id -> the thread file's text
    extractions: dict[str, str] = field(default_factory=dict)  # thread id -> the extraction file's text
    failed: dict[str, str] = field(default_factory=dict)  # thread id -> why it wasn't read or extracted
    busy: list[str] = field(default_factory=list)  # of `failed`, those Gemini was busy at, or didn't answer in time
    not_sent: list[str] = field(default_factory=list)  # read, but left for another day at Gemini's daily limit
    stopped: str | None = None  # why extraction stopped (Gemini's daily limit), or None
    quotes_kept: int = 0
    quotes_dropped: int = 0
    archive_calls: int = 0
    gemini_calls: int = 0
    seconds: dict[str, float] = field(default_factory=dict)  # since the start: search, read, extract, check, total
    read_seconds: list[float] = field(default_factory=list)  # each thread's read from the archive
    gemini_seconds: list[float] = field(default_factory=list)  # each Gemini call's
    # thread id -> seconds since the start when it was read, and when its last part's extraction answered: the time a
    # first answer from the first few threads alone would have waited
    timeline: dict[str, dict] = field(default_factory=dict)

    def summary(self) -> dict:
        """What a measurement keeps: everything but the threads' and extractions' text."""
        return {name: value for name, value in self.__dict__.items() if name not in ("threads", "extractions")}


def read_quickly(query: ParsedQuery, archive, gemini, work_dir: Path, skip: set[str] | frozenset[str],
                 threads: int = QUICK_READ_THREADS, calls: int = QUICK_READ_CALLS,
                 wishes: Iterable[str] | None = None, plan: list[tuple[str, str]] | None = None,
                 posts: list[dict] | None = None, workers: int = QUICK_READ_GEMINI_WORKERS,
                 clock: Callable[[], float] = time.monotonic, on_step: Callable[..., None] | None = None) -> QuickRead:
    """A quick read of one request (see the module's docstring): searched (`plan`, the aimed searches by default; or
    `posts` already found), chosen, read from `archive` into `work_dir`/threads, extracted by `gemini` as each thread
    is read (up to `workers` calls at once, at the client's pace) into `work_dir`/extracted, and checked word for word.
    A thread whose comments turn out to need more calls than are left isn't extracted (as engine.on_demand reads).
    `on_step(stage, **detail)` hears each step as it starts: "searching"; "reading" before each thread's read
    (threads=chosen, read=read so far); "checking" once every extraction has answered; "done" (threads=extracted)."""
    from pydantic import ValidationError

    from engine.arctic_shift import ArcticShiftError
    from engine.extract import DEFAULT_INSTRUCTIONS, Extraction, check_extraction, current_instructions_version
    from engine.gemini_extract import (
        STOPPED,
        DailyLimitReached,
        GeminiError,
        ask_part,
        joined,
        thread_parts,
    )
    from engine.gold import GoldThreadError
    from engine.library import _save
    from engine.on_demand import estimated_calls, thread_calls
    from engine.sources import for_request

    step = on_step or (lambda stage, **detail: None)
    began = clock()
    report = QuickRead(product_type=query.product_type)
    archive_before = getattr(archive, "calls", 0)
    gemini_before, seconds_before = gemini.calls, len(gemini.call_seconds)
    step("searching")
    if posts is None:
        posts, report.searches = search(archive, plan if plan is not None else aimed_searches(query, wishes),
                                        clock=clock)
    report.seconds["search"] = round(clock() - began, 3)
    report.candidates = len(ranked(query, posts, skip))
    chosen = choose(query, posts, skip, threads, calls)
    report.chosen = [{"id": plain_id(post), "subreddit": post.get("subreddit"),
                      "num_comments": post.get("num_comments"), "calls": estimated_calls(post)} for post in chosen]

    system = Path(DEFAULT_INSTRUCTIONS).read_text(encoding="utf-8")
    version = current_instructions_version(DEFAULT_INSTRUCTIONS)
    stop = threading.Event()  # Gemini's daily limit was met: no part is sent any more

    def send(thread, part: list[str], number: int, parts: int) -> dict:
        if stop.is_set():
            raise DailyLimitReached(STOPPED)
        try:
            return ask_part(gemini, system, thread, part, number, parts)
        except DailyLimitReached:
            stop.set()
            raise

    read: dict[str, object] = {}
    futures: dict[str, list[Future]] = {}
    room = calls
    noting = threading.Lock()

    def answered(tid: str) -> Callable[[Future], None]:
        def note(_future: Future) -> None:
            with noting:
                report.timeline[tid]["extracted"] = max(report.timeline[tid].get("extracted") or 0.0,
                                                        round(clock() - began, 3))
        return note

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for number, post in enumerate(chosen):
            step("reading", threads=len(chosen), read=number)
            started = clock()
            try:
                thread = _save(for_request(archive.get_thread(plain_id(post), post["subreddit"]), query), work_dir)
            except (ArcticShiftError, ValueError, GoldThreadError) as error:
                report.failed[plain_id(post)] = f"not read: {error}"[:200]
                continue
            finally:
                report.read_seconds.append(round(clock() - started, 3))
            report.read.append(thread.id)
            report.threads[thread.id] = (Path(work_dir) / "threads" / f"{thread.id}.json").read_text(encoding="utf-8")
            need = thread_calls(thread)
            if need > room:  # more comments than its post counted: past the calls left
                report.failed[thread.id] = f"not extracted: {need} calls, {room} left"
                continue
            room -= need
            read[thread.id] = thread
            with noting:
                report.timeline[thread.id] = {"read": round(clock() - began, 3), "extracted": None}
            parts = thread_parts(thread)
            futures[thread.id] = [pool.submit(send, thread, part, n, len(parts)) for n, part in enumerate(parts, 1)]
            for future in futures[thread.id]:
                future.add_done_callback(answered(thread.id))
        report.seconds["read"] = round(clock() - began, 3)
    report.seconds["extract"] = round(clock() - began, 3)
    step("checking", threads=len(read))
    (Path(work_dir) / "extracted").mkdir(parents=True, exist_ok=True)
    for tid, thread in read.items():
        try:
            data = joined(thread, [future.result() for future in futures[tid]], version, gemini.model)
        except DailyLimitReached:
            report.stopped = STOPPED
            report.not_sent.append(tid)
            continue
        except (GeminiError, ValueError, ValidationError) as error:
            report.failed[tid] = f"not extracted: {str(error).splitlines()[0][:200]}"
            if isinstance(error, GeminiError) and error.busy:  # after the client's pauses (engine.on_demand's spell)
                report.busy.append(tid)
            continue
        text = json.dumps(data, ensure_ascii=False, indent=1) + "\n"
        (Path(work_dir) / "extracted" / f"{tid}.json").write_text(text, encoding="utf-8")
        checked = check_extraction(Extraction.model_validate(data), thread)
        report.quotes_kept += len(checked.kept)
        report.quotes_dropped += len(checked.rejected)
        report.extracted.append(tid)
        report.extractions[tid] = text
    report.seconds["check"] = round(clock() - began, 3)
    report.archive_calls = getattr(archive, "calls", 0) - archive_before
    report.gemini_calls = gemini.calls - gemini_before
    report.gemini_seconds = [round(s, 3) for s in gemini.call_seconds[seconds_before:]]
    report.seconds["total"] = round(clock() - began, 3)
    step("done", threads=len(report.extracted))
    return report
