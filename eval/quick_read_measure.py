"""Step 1 of E10 read-while-you-wait (1 Dec 2026): how fast can a first answer be, on free tiers?

    python eval/quick_read_measure.py read     --kinds K.json --work W [--only A,B] [--threads 5] [--calls 8] [--no-full]
    python eval/quick_read_measure.py full     --kinds K.json --work W --only A,B
    python eval/quick_read_measure.py more     --kinds K.json --work W --only A,B
    python eval/quick_read_measure.py discover --kinds K.json --work W --only A,B [--posts 10]
    python eval/quick_read_measure.py answer   --kinds K.json --work W --library FROZEN --libs L
    python eval/quick_read_measure.py reload   --kinds K.json --work W --library FROZEN --libs L --only A [--warm R]
    python eval/quick_read_measure.py simulate --library FROZEN --libs L --types TYPES.jsonl --work W
    python eval/quick_read_measure.py report   --kinds K.json --work W

For each kind of a kinds file (a JSON list: "request", and for a request module 1 can't read yet, the kind as E5's
hand-off would give it: "product_type", "category", "department", "subreddits", "wishes"):
- read: the quick read (engine/quick_read.py: the aimed searches, the best --threads threads within --calls Gemini
  calls, extracted in parallel within the free tier's per-minute limit, checked word for word), and the reading job's
  full search plan for comparison (engine.sources.ArchiveSource with ON_DEMAND_SEARCH_CALLS, as engine.on_demand reads
  today; with --no-full, left for the `full` step, a batch of its own). Every Arctic Shift call's own time is kept (a scratch cache each, so none is answered from a cache), and
  every Gemini call's, so the time at another pace can be worked out (at_pace, one_at_a_time);
- more: the normal 8-thread read that follows in the background (engine.on_demand.within_calls, the quick read's
  threads counted as the request's own), for the top-3 comparison;
- discover: Reddit's own search through Bright Data (engine.bright_data discover) against Arctic Shift's;
- answer: the first answers (the quick read's best 3, 4 and 5 threads, and the 8-thread read) from scratch libraries,
  each a clone of the frozen library with those threads added, answered as the site does (live checks off, the
  network blocked, writers' standing from the library's profiles only, as on the live site for threads read on demand);
- reload: the site's own time from a quick read's threads to the answer with them, warm, as on the live server (the
  library read again, the first answer after it, and another visitor's answer after it);
- simulate: the same comparison on kinds the frozen library already holds 6 to 12 threads about, without any call: a
  first answer from their best 3, 4 or 5 threads (the quick read's ranking) against the answer from all of them;
- report: the tables of report.md.

Never writes into data/library or a frozen library (scratch_only): the threads read go to W/threads and W/extracted.
Caps over all runs, kept in W: --gemini-cap Gemini calls (100) and --records-cap Bright Data records (150). What it
writes is counts, ids, product names and times, never a comment's words; W's thread files are a scratch library's.
Run the network steps under the fetch lock and the answer steps under the heavy lock (docs/bfs-2026-10-17/lock.sh).
"""

import argparse
import json
import os
import re
import shutil
import socket
import statistics
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))  # this checkout's engine, never another installed copy
os.environ.setdefault("CREDIBLE_RECS_QUERY_MODEL", "off")  # module 1's rules alone, as the live site reads requests

SETTINGS = ("q3", "q4", "q5", "q8")  # the first answer's threads: the quick read's best 3, 4, 5; with the 8-thread read


# --- Pure helpers (engine/tests/test_quick_read.py) ---

def scratch_only(path: Path) -> Path:
    """`path`, unless it is inside the repository's library or a frozen library: then SystemExit."""
    resolved = Path(path).resolve()
    library = REPO_ROOT / "data" / "library"
    for forbidden in {library, library.resolve()}:
        if resolved == forbidden or forbidden in resolved.parents:
            raise SystemExit(f"{path} is inside the library: the measurement writes only to a scratch folder")
    if any(part.startswith("credible-recs-frozen") for part in resolved.parts):
        raise SystemExit(f"{path} is inside a frozen library: the measurement writes only to a scratch folder")
    return Path(path)


def at_pace(latencies: list[float], pace: float) -> float:
    """Calls one after another, each `pace` seconds after the one before ended (the Arctic Shift client's pacing)."""
    return sum(latencies) + max(0, len(latencies) - 1) * pace


def one_at_a_time(latencies: list[float], min_interval: float) -> float:
    """Gemini calls one at a time, each starting `min_interval` seconds after the one before started (the reader's
    pace today: 6 seconds, 10 a minute)."""
    if not latencies:
        return 0.0
    return sum(max(seconds, min_interval) for seconds in latencies[:-1]) + latencies[-1]


def survivors(first: list[str], longer: list[str]) -> int:
    """How many of a first answer's top 3 picks are among a longer read's top 3."""
    return len(set(first[:3]) & set(longer[:3]))


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


# --- Kinds, as the reading job and the site see them ---

def queries(kind: dict):
    """(the site's ParsedQuery for the request, the job's from its queue entry, the defining wishes)."""
    from engine.on_demand import entry_for
    from engine.query import ParsedQuery, parse_query

    if kind.get("product_type"):  # a kind E5's hand-off makes ("leather watch strap" -> watch strap)
        site = ParsedQuery(text=kind["request"], status="ok", category=kind["category"],
                           product_type=kind["product_type"], search_terms=[kind["product_type"]],
                           subreddits=list(kind["subreddits"]), department=kind.get("department"))
    else:
        site = parse_query(kind["request"], model=None)
        if site.status != "ok":
            raise SystemExit(f"module 1 doesn't read {kind['request']!r}: give its kind in the kinds file")
    entry = entry_for(site, had=0)
    return site, entry.query(), list(kind.get("wishes") or entry.needs[:1])


def load_kinds(path: Path, only: str | None) -> list[dict]:
    kinds = json.loads(Path(path).read_text(encoding="utf-8"))
    if only:
        wanted = {slug(name) for name in only.split(",")}
        kinds = [kind for kind in kinds if slug(kind["request"]) in wanted]
    return kinds


def saved_ids(library: Path) -> set[str]:
    return {path.stem for path in (Path(library) / "threads").glob("*.json")}


# --- The services, timed and capped ---

class TimedArchive:
    """Arctic Shift's real answers, each call's own time kept: what it asked, seconds, status."""

    def __init__(self):
        self.calls: list[dict] = []

    def __call__(self, url: str, headers: dict):
        from engine.arctic_shift import _http_get

        what = urlparse(url).path.split("/api/")[-1]
        began = time.monotonic()
        try:
            status, body = _http_get(url, headers)
        except Exception:
            self.calls.append({"what": what, "seconds": round(time.monotonic() - began, 3), "status": None})
            raise
        self.calls.append({"what": what, "seconds": round(time.monotonic() - began, 3), "status": status})
        return status, body


class CappedGemini:
    """Gemini's real answers until the measurement's cap of calls over all its runs (counted in a file before each
    call is sent, so a failed call counts too)."""

    def __init__(self, path: Path, cap: int):
        self.path, self.cap, self.lock = Path(path), cap, threading.Lock()

    def used(self) -> int:
        return json.loads(self.path.read_text())["calls"] if self.path.exists() else 0

    def __call__(self, url: str, headers: dict, body: bytes) -> dict:
        from engine.config import ON_DEMAND_GEMINI_TIMEOUT_SECONDS
        from engine.gemini_extract import GeminiError, _post_json

        with self.lock:
            used = self.used()
            if used >= self.cap:
                raise GeminiError(f"the measurement's cap of {self.cap} Gemini calls is reached", busy=False)
            self.path.write_text(json.dumps({"calls": used + 1}))
        return _post_json(url, headers, body, timeout=ON_DEMAND_GEMINI_TIMEOUT_SECONDS)


def gemini_client(work: Path, cap: int, per_minute: int):
    from engine.config import ON_DEMAND_GEMINI_BUSY_PAUSES, ON_DEMAND_GEMINI_MODEL, ON_DEMAND_GEMINI_TIMEOUT_SECONDS
    from engine.gemini_extract import GeminiClient

    return GeminiClient(model=ON_DEMAND_GEMINI_MODEL, fetch=CappedGemini(work / "gemini_calls.json", cap),
                        min_interval=0, per_minute=per_minute, timeout=ON_DEMAND_GEMINI_TIMEOUT_SECONDS,
                        busy_pauses=ON_DEMAND_GEMINI_BUSY_PAUSES)


def archive_client(work: Path, name: str, pace: float, busy_pause: float | None = None):
    """An Arctic Shift client of its own (a scratch cache, every call real and timed), at `pace` seconds between calls.
    `busy_pause`: the pause before the one retry of a busy answer (422 "Timeout. Maybe slow down a bit"), in place of the
    client's RETRY_PAUSE (30 seconds), to compare."""
    from engine.arctic_shift import RETRY_PAUSE, ArcticShiftClient

    timed = TimedArchive()

    def sleep(seconds: float) -> None:
        if busy_pause is not None and seconds == RETRY_PAUSE:
            timed.calls.append({"what": "busy pause", "seconds": busy_pause, "status": None})
            seconds = busy_pause
        elif seconds == RETRY_PAUSE:
            timed.calls.append({"what": "busy pause", "seconds": seconds, "status": None})
        time.sleep(seconds)

    return ArcticShiftClient(cache_dir=work / "arctic_cache" / name, fetch=timed, min_interval=pace,
                             sleep=sleep), timed


def _post_fields(post: dict) -> dict:
    return {key: post.get(key) for key in ("id", "subreddit", "title", "num_comments", "score", "created_utc",
                                           "permalink", "link_flair_text", "removed_by_category")}


# --- read: the quick read, and the full search plan beside it ---

def cmd_read(args) -> int:
    from engine.arctic_shift import ArcticShiftError
    from engine.config import ON_DEMAND_SEARCH_CALLS
    from engine.quick_read import aimed_searches, read_quickly, search
    from engine.sources import ArchiveSource

    work = scratch_only(args.work)
    saved = saved_ids(args.library)
    gemini = gemini_client(work, args.gemini_cap, args.per_minute)
    for kind in load_kinds(args.kinds, args.only):
        folder = work / "kinds" / slug(kind["request"])
        if (folder / "read.json").exists() and not args.again:
            print(f"{kind['request']}: read already", flush=True)
            continue
        folder.mkdir(parents=True, exist_ok=True)
        site, job, wishes = queries(kind)
        left = args.gemini_cap - gemini._fetch.used()
        if left < args.calls:
            print(f"{kind['request']}: {left} Gemini calls left of the cap, fewer than a read's {args.calls}: stopped")
            return 1
        # 1. The quick read: aimed searches, then the best threads read and extracted as they come.
        aimed, aimed_calls = archive_client(work, f"{slug(kind['request'])}-aimed", args.pace, args.busy_pause)
        plan = aimed_searches(job, wishes)
        started = time.monotonic()
        posts, log = search(aimed, plan)
        search_seconds = round(time.monotonic() - started, 3)
        read = read_quickly(job, aimed, gemini, work_dir=work, skip=saved, threads=args.threads, calls=args.calls,
                            posts=posts, workers=args.workers)
        read.searches = log
        (folder / "aimed_posts.json").write_text(json.dumps([_post_fields(p) for p in posts]), encoding="utf-8")
        row = {"request": kind["request"], "kind": job.product_type, "category": job.category,
               "department": site.department, "subreddits": list(job.subreddits), "wishes": wishes,
               "at": datetime.now(UTC).isoformat(timespec="seconds"), "pace": args.pace,
               "per_minute": args.per_minute, "threads_wanted": args.threads, "calls_budget": args.calls,
               "busy_pause": args.busy_pause,
               "plan": [list(search) for search in plan], "search_seconds": search_seconds,
               "aimed_calls": aimed_calls.calls, "quick": read.summary(), "full": None}
        # 2. The reading job's full plan, for comparison, unless left for the `full` step (a batch of its own under
        # the fetch lock: it takes minutes a kind on a busy archive).
        if not args.no_full:
            row["full"] = full_plan(work, kind, job, saved, args.pace, folder)
        (folder / "read.json").write_text(json.dumps(row, indent=1), encoding="utf-8")
        with (work / "reads.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(row) + "\n")
        q = read
        full = row["full"]
        print(f"{kind['request']}: searches {search_seconds:.0f}s ({len(plan)}, {len(posts)} posts, "
              f"{q.candidates} candidates), chosen {len(q.chosen)}, extracted {len(q.extracted)} in "
              f"{q.seconds.get('total', 0):.0f}s ({q.gemini_calls} Gemini calls, {q.archive_calls} archive calls)"
              + (f"; full plan {full['seconds']:.0f}s, {len(full['calls'])} calls, {full['candidates']} candidates"
                 if full else ""), flush=True)
    print(f"Gemini calls used in all: {gemini._fetch.used()} of {args.gemini_cap}")
    return 0


def full_plan(work: Path, kind: dict, job, saved: set[str], pace: float, folder: Path) -> dict:
    """The reading job's full search plan for one kind (engine.sources.ArchiveSource with ON_DEMAND_SEARCH_CALLS, as
    engine.on_demand reads today), in its own scratch cache so every call is real; its candidates go to
    full_ranked.json."""
    from engine.arctic_shift import ArcticShiftError
    from engine.config import ON_DEMAND_SEARCH_CALLS
    from engine.sources import ArchiveSource

    full, full_calls = archive_client(work, f"{slug(kind['request'])}-full", pace)
    source = ArchiveSource(full, max_calls=ON_DEMAND_SEARCH_CALLS, skip_ids=saved)
    started = time.monotonic()
    try:
        ranked = source.rank_candidates(job)
        failed = list(source.failed)
    except ArcticShiftError as error:
        ranked, failed = [], [str(error)[:200]]
    seconds = round(time.monotonic() - started, 3)
    (folder / "full_ranked.json").write_text(json.dumps([_post_fields(p) for p in ranked]), encoding="utf-8")
    return {"seconds": seconds, "calls": full_calls.calls, "failed": failed, "candidates": len(ranked),
            "top": [p["id"] for p in ranked[:10]]}


def cmd_full(args) -> int:
    """The full search plan, for kinds read already whose row has none yet (a batch of its own)."""
    work = scratch_only(args.work)
    saved = saved_ids(args.library)
    for kind in load_kinds(args.kinds, args.only):
        folder = work / "kinds" / slug(kind["request"])
        path = folder / "read.json"
        if not path.exists():
            print(f"{kind['request']}: not read yet", flush=True)
            continue
        row = json.loads(path.read_text(encoding="utf-8"))
        if row.get("full") and not args.again:
            print(f"{kind['request']}: full plan already", flush=True)
            continue
        _, job, _ = queries(kind)
        row["full"] = full_plan(work, kind, job, saved, args.pace, folder)
        path.write_text(json.dumps(row, indent=1), encoding="utf-8")
        print(f"{kind['request']}: full plan {row['full']['seconds']:.0f}s, {len(row['full']['calls'])} calls, "
              f"{row['full']['candidates']} candidates", flush=True)
    return 0


# --- more: the normal 8-thread read that follows ---

def cmd_more(args) -> int:
    from engine.config import ON_DEMAND_CALLS_PER_PRODUCT, ON_DEMAND_READ_THREADS
    from engine.models import Thread
    from engine.on_demand import estimated_calls, thread_calls, within_calls
    from engine.quick_read import plain_id, read_quickly

    work = scratch_only(args.work)
    saved = saved_ids(args.library)
    gemini = gemini_client(work, args.gemini_cap, args.per_minute)
    for kind in load_kinds(args.kinds, args.only):
        folder = work / "kinds" / slug(kind["request"])
        if (folder / "more.json").exists() and not args.again:
            print(f"{kind['request']}: read more already", flush=True)
            continue
        site, job, wishes = queries(kind)
        first = json.loads((folder / "read.json").read_text(encoding="utf-8"))
        mine = set(first["quick"]["extracted"])
        spent = sum(thread_calls(Thread.model_validate_json((work / "threads" / f"{tid}.json").read_text()))
                    for tid in mine)
        ranked = json.loads((folder / "full_ranked.json").read_text(encoding="utf-8"))
        chosen = within_calls(job, ranked, spent=spent, wanted=ON_DEMAND_READ_THREADS - len(mine), mine=mine)
        left = args.gemini_cap - gemini._fetch.used()
        fits, room = [], left
        for post in chosen:
            if estimated_calls(post) <= room:
                fits.append(post)
                room -= estimated_calls(post)
        print(f"{kind['request']}: the 8-thread read adds {len(chosen)} threads "
              f"({sum(estimated_calls(p) for p in chosen)} calls counted); {len(fits)} fit the cap's {left} left",
              flush=True)
        client, calls = archive_client(work, f"{slug(kind['request'])}-more", args.pace)
        more = read_quickly(job, client, gemini, work_dir=work, skip=saved | mine, threads=len(fits),
                            calls=ON_DEMAND_CALLS_PER_PRODUCT, posts=fits, workers=args.workers)
        row = {"request": kind["request"], "wanted": len(chosen), "fitted": len(fits),
               "chosen": [plain_id(p) for p in chosen], "more": more.summary(), "archive_calls": calls.calls}
        (folder / "more.json").write_text(json.dumps(row, indent=1), encoding="utf-8")
        print(f"  extracted {len(more.extracted)} more ({more.gemini_calls} calls) in {more.seconds['total']:.0f}s",
              flush=True)
    print(f"Gemini calls used in all: {gemini._fetch.used()} of {args.gemini_cap}")
    return 0


# --- discover: Reddit's own search through Bright Data ---

def cmd_discover(args) -> int:
    from engine.bright_data import BrightDataClient, BrightDataError
    from engine.quick_read import ranked
    from engine.sources import finder_terms

    work = scratch_only(args.work)
    saved = saved_ids(args.library)
    spent_file = work / "bright_data_records.json"
    client = BrightDataClient()
    for kind in load_kinds(args.kinds, args.only):
        folder = work / "kinds" / slug(kind["request"])
        if (folder / "discover.json").exists() and not args.again:
            print(f"{kind['request']}: discovered already", flush=True)
            continue
        site, job, wishes = queries(kind)
        term = finder_terms(job.product_type)[0]
        searches = [(job.subreddits[0], term)]
        searches.append((job.subreddits[0], f"{term} {wishes[0]}") if wishes else (job.subreddits[1], term))
        spent = json.loads(spent_file.read_text())["records"] if spent_file.exists() else 0
        if spent + args.posts * len(searches) > args.records_cap:
            print(f"{kind['request']}: the cap of {args.records_cap} Bright Data records would be passed: stopped")
            return 1
        before = client.records_used_this_month()
        started = time.monotonic()
        try:
            found = client.discover(searches, posts_each=args.posts)
            error = None
        except BrightDataError as e:
            found, error = [], str(e)[:200]
        seconds = round(time.monotonic() - started, 3)
        used = client.records_used_this_month() - before
        spent_file.write_text(json.dumps({"records": spent + max(used, 0)}))
        posts = [{"id": p.id, "subreddit": p.subreddit, "title": p.title, "num_comments": p.num_comments,
                  "created_utc": int(p.created_at.timestamp()) if p.created_at else None} for p in found]
        best = [p["id"] for p in ranked(job, posts, saved)]
        first = json.loads((folder / "read.json").read_text(encoding="utf-8"))
        aimed = {p["id"] for p in json.loads((folder / "aimed_posts.json").read_text(encoding="utf-8"))}
        quick_top = [c["id"] for c in first["quick"]["chosen"]]
        row = {"request": kind["request"], "searches": [list(s) for s in searches], "seconds": seconds,
               "records": used, "found": len(posts), "error": error, "top": best[:10],
               "found_by_archive_too": sum(p["id"] in aimed for p in posts),
               "quick_top_found": sum(tid in best for tid in quick_top),
               "top5_overlap_with_quick": len(set(best[:5]) & set(quick_top))}
        (folder / "discover.json").write_text(json.dumps(row, indent=1), encoding="utf-8")
        print(f"{kind['request']}: Bright Data discover {seconds:.0f}s, {used} records, {len(posts)} posts; "
              f"{row['found_by_archive_too']} found by the archive's aimed searches too; top-5 overlap with the "
              f"quick read's {row['top5_overlap_with_quick']}", flush=True)
    return 0


# --- answer: first answers from scratch libraries ---

class NetworkBlocked(RuntimeError):
    pass


def block_network() -> None:
    def refuse(*args, **kwargs):
        raise NetworkBlocked("the network is blocked inside the measurement's answers")

    socket.socket.connect = refuse
    socket.create_connection = refuse


def clone_library(frozen: Path, into: Path) -> None:
    """A copy of the frozen library that costs no disk (APFS clones: cp -c), made fresh."""
    scratch_only(into)
    if into.exists():
        shutil.rmtree(into)
    into.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cp", "-c", "-R", str(Path(frozen).resolve()), str(into)], check=True)


def add_threads(work: Path, library: Path, ids: list[str]) -> None:
    for tid in ids:
        for folder in ("threads", "extracted"):
            shutil.copyfile((work / folder / f"{tid}.json").resolve(), library / folder / f"{tid}.json")


def setting_threads(work: Path, kind: dict) -> dict[str, list[str]]:
    """Each setting's threads for a kind: the quick read's extracted threads in the order they were chosen (best
    first), its best 3, 4 and 5; and with the 8-thread read's when there is one."""
    folder = work / "kinds" / slug(kind["request"])
    first = json.loads((folder / "read.json").read_text(encoding="utf-8"))
    extracted = set(first["quick"]["extracted"])
    order = [c["id"] for c in first["quick"]["chosen"] if c["id"] in extracted]
    threads = {f"q{n}": order[:n] for n in (3, 4, 5)}
    if (folder / "more.json").exists():
        more = json.loads((folder / "more.json").read_text(encoding="utf-8"))
        threads["q8"] = order + list(more["more"]["extracted"])
    return threads


def answer_with(site, library: Path, profiles) -> dict:
    """The site's answer to one request (live checks off), its picks and how much it read."""
    from engine import pipeline
    from engine.web import answer_json

    original = pipeline.parse_query
    pipeline.parse_query = lambda request, *a, **k: site if request == site.text else original(request, *a, **k)
    try:
        started = time.monotonic()
        result = pipeline.answer_request(site.text, library, profiles=profiles, live_check_required=False)
        seconds = round(time.monotonic() - started, 2)
    finally:
        pipeline.parse_query = original
    answer = answer_json(result)["answer"] or {}
    return {"picks": [p["name"] for p in answer.get("picks") or []],
            "worth": [w["name"] for w in answer.get("worth_a_look") or []],
            "look_for": len(answer.get("look_for") or []), "message": answer.get("message"),
            "threads_used": len(result.threads_used), "own_threads": result.own_threads_available,
            "threads_available": result.threads_available, "seconds": seconds}


def profiles_for(library: Path, work: Path):
    """Writers' standing as the live site has it for threads read on demand: the library's profiles only (an empty
    48-hour cache: the site never looks a writer up at answer time)."""
    from engine.arctic_shift import ArcticShiftClient
    from engine.profiles import CompactProfileStore, StoredProfiles

    return StoredProfiles(CompactProfileStore(library / "profiles.json"),
                          ArcticShiftClient(cache_dir=work / "empty_cache"))


def cmd_answer(args) -> int:
    from engine import library_cache

    work, libs = scratch_only(args.work), scratch_only(args.libs)
    kinds = load_kinds(args.kinds, args.only)
    block_network()
    rows = []
    for setting in args.settings.split(","):
        library = libs / setting
        clone_library(args.library, library)
        wanted = {}
        for kind in kinds:
            ids = setting_threads(work, kind).get(setting)
            if ids is not None:
                wanted[kind["request"]] = ids
                add_threads(work, library, ids)
        if not wanted:
            continue
        library_cache.forget()
        started = time.monotonic()
        library_cache.loaded(library / "threads")
        load_seconds = round(time.monotonic() - started, 1)
        profiles = profiles_for(library, work)
        for kind in kinds:
            if kind["request"] not in wanted:
                continue
            site, _, _ = queries(kind)
            row = {"setting": setting, "request": kind["request"], "threads_added": len(wanted[kind["request"]]),
                   "library_load_seconds": load_seconds} | answer_with(site, library, profiles)
            rows.append(row)
            print(f"{setting} {kind['request']}: {len(row['picks'])} picks {row['picks']} "
                  f"(own threads {row['own_threads']}, {row['seconds']}s)", flush=True)
        library_cache.forget()
        shutil.rmtree(library)
    with (work / "answers.jsonl").open("a", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps(row) + "\n")
    return 0


# --- reload: the site's time from a quick read's threads to the answer with them ---

def cmd_reload(args) -> int:
    """As on the live server, warm: the library read and the kind's request answered first (the visitor's first ask,
    before its threads), and another request (another visitor's); then the kind's quick-read threads added, the library
    read again (what engine.web does inside POST /api/reading, after library_cache.RECENT_SECONDS), the kind answered
    (the first answer after the reload, what the page asks for next), again, and the other request again (another
    visitor's answer after the reload). Live checks off, the network blocked."""
    from engine import library_cache
    from engine.query import parse_query

    work, libs = scratch_only(args.work), scratch_only(args.libs)
    block_network()
    library = libs / "reload"
    clone_library(args.library, library)
    library_cache.forget()
    profiles = profiles_for(library, work)
    rows = []

    def timed(what: str, work_out) -> None:
        started = time.monotonic()
        out = work_out()
        rows.append({"what": what, "seconds": round(time.monotonic() - started, 2),
                     "picks": len(out["picks"]) if isinstance(out, dict) else None})
        print(f"{what}: {rows[-1]['seconds']}s", flush=True)

    timed("library read (the server's start)", lambda: library_cache.loaded(library / "threads") and None)
    other = parse_query(args.warm, model=None)
    for kind in load_kinds(args.kinds, args.only):
        site, _, _ = queries(kind)
        timed(f"{kind['request']}: answered before its threads", lambda: answer_with(site, library, profiles))
        timed(f"{other.text}: answered (another visitor)", lambda: answer_with(other, library, profiles))
        add_threads(work, library, setting_threads(work, kind)[args.setting])
        time.sleep(library_cache.RECENT_SECONDS + 0.5)
        timed(f"{kind['request']}: library read again with its {args.setting} threads",
              lambda: library_cache.loaded(library / "threads") and None)
        timed(f"{kind['request']}: first answer after the reload", lambda: answer_with(site, library, profiles))
        timed(f"{kind['request']}: answered again", lambda: answer_with(site, library, profiles))
        timed(f"{other.text}: answered after the reload", lambda: answer_with(other, library, profiles))
    library_cache.forget()
    shutil.rmtree(library)
    with (work / "reload.jsonl").open("a", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps(row) + "\n")
    return 0


# --- simulate: first answers from the best few of the threads the library holds ---

def cmd_simulate(args) -> int:
    from engine import library_cache
    from engine.library_cache import loaded
    from engine.pipeline import _about_the_request
    from engine.query import parse_query
    from engine.sources import LocalSource, _thread_as_post, post_score

    work, libs = scratch_only(args.work), scratch_only(args.libs)
    block_network()
    types = [json.loads(line) for line in Path(args.types).read_text(encoding="utf-8").splitlines() if line.strip()]
    picked = [t for t in types if t.get("status") == "ok" and t.get("picks") == 3
              and args.min_own <= t.get("own", 0) <= args.max_own and t.get("avail", 0) <= args.max_avail]
    frozen = Path(args.library)
    threads_dir = frozen / "threads"
    library = loaded(threads_dir)
    profiles = profiles_for(frozen, work)
    plans = {}
    for item in picked:
        query = parse_query(item["kind"], model=None)
        if query.status != "ok" or query.product_type != item["kind"]:
            continue
        candidates = LocalSource(threads_dir, skip_broken=True, threads=library.threads,
                                 remembered=library.remembered).find_threads(query, limit=sys.maxsize)
        usable = [t for t in candidates if _about_the_request(t, query) and t.id in library.checked]
        scored = sorted(usable, key=lambda t: post_score(query, _thread_as_post(t)) or -99, reverse=True)
        plans[item["kind"]] = {"query": query, "usable": [t.id for t in scored]}
    # The reference: each kind's answer from all its threads, on the frozen library as it is.
    for kind, plan in plans.items():
        plan["all"] = answer_with(plan["query"], frozen, profiles)
        print(f"all {kind}: {plan['all']['picks']} ({len(plan['usable'])} threads)", flush=True)
    library_cache.forget()
    rows = []
    for n in (3, 4, 5):
        library_dir = libs / f"sim{n}"
        clone_library(frozen, library_dir)
        kept = {tid for plan in plans.values() for tid in plan["usable"][:n]}
        gone = {tid for plan in plans.values() for tid in plan["usable"][n:]} - kept
        for tid in gone:
            for folder in ("threads", "extracted"):
                (library_dir / folder / f"{tid}.json").unlink(missing_ok=True)
        library_cache.forget()
        sim_profiles = profiles_for(library_dir, work)
        for kind, plan in plans.items():
            # A kind sharing a removed thread with another kind's kept ones can't be read as alone: named.
            shared = len(set(plan["usable"][n:]) & kept)
            row = {"setting": f"sim{n}", "kind": kind, "threads": len(plan["usable"]), "shared": shared,
                   "all_picks": plan["all"]["picks"]} | answer_with(plan["query"], library_dir, sim_profiles)
            row["survive"] = survivors(row["picks"], plan["all"]["picks"])
            rows.append(row)
            print(f"sim{n} {kind}: {row['picks']} survive {row['survive']} (shared {shared})", flush=True)
        library_cache.forget()
        shutil.rmtree(library_dir)
    with (work / "simulate.jsonl").open("a", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps(row) + "\n")
    return 0


# --- report: the tables ---

def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 1) if values else None


def cmd_report(args) -> int:
    work = Path(args.work)
    # Every try, in the order run (a kind tried again keeps its first try's row in reads.jsonl).
    reads = [json.loads(line) for line in (work / "reads.jsonl").read_text().splitlines() if line.strip()]
    answers = [json.loads(line) for line in (work / "answers.jsonl").read_text().splitlines()
               if line.strip()] if (work / "answers.jsonl").exists() else []
    print("| kind | busy pause s | searches | candidates | threads read | Gemini calls | archive calls | paused s |"
          " search s | quick read s | 3 threads s | 4 | 5 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for row in reads:
        quick = row["quick"]
        order = [c["id"] for c in quick["chosen"] if c["id"] in quick["extracted"]]
        done = [quick["timeline"][tid]["extracted"] for tid in order if quick["timeline"].get(tid)]
        at = [round(row["search_seconds"] + max(done[:n]) + (quick["seconds"]["check"] - quick["seconds"]["extract"]),
                    1) if len(done) >= n else None for n in (3, 4, 5)]
        calls = [call for call in row["aimed_calls"] if call["what"] != "busy pause"]  # a pause isn't a call
        paused = sum(call["seconds"] for call in row["aimed_calls"] if call["what"] == "busy pause")
        print(f"| {row['request']} | {row.get('busy_pause') or 30} | {len(row['plan'])} | {quick['candidates']} | "
              f"{len(quick['read'])} | {quick['gemini_calls']} | {len(calls)} | {paused:.0f} | "
              f"{row['search_seconds']:.0f} | {row['search_seconds'] + quick['seconds']['total']:.0f} | "
              f"{at[0]} | {at[1]} | {at[2]} |")
    if answers:
        print()
        print("| setting | kind | picks | survive of q8 |")
        print("|---|---|---|---|")
        by = {(a["setting"], a["request"]): a for a in answers}
        for a in answers:
            longer = by.get(("q8", a["request"]))
            survive = survivors(a["picks"], longer["picks"]) if longer and a["setting"] != "q8" else ""
            print(f"| {a['setting']} | {a['request']} | {len(a['picks'])} | {survive} |")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("step", choices=("read", "full", "more", "discover", "answer", "reload", "simulate", "report"))
    parser.add_argument("--kinds", type=Path)
    parser.add_argument("--work", type=Path, required=True, help="the scratch folder for threads, extractions, rows")
    parser.add_argument("--library", type=Path, default=REPO_ROOT / "data" / "library",
                        help="the frozen library (only read)")
    parser.add_argument("--libs", type=Path, help="where the scratch libraries are made (answer, simulate)")
    parser.add_argument("--only", help="the kinds' requests to run, comma separated")
    parser.add_argument("--threads", type=int, default=5)
    parser.add_argument("--calls", type=int, default=8, help="a quick read's Gemini calls")
    parser.add_argument("--pace", type=float, default=1.0, help="seconds between archive calls")
    parser.add_argument("--per-minute", type=int, default=12, help="Gemini calls starting in any 60 seconds")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--gemini-cap", type=int, default=100)
    parser.add_argument("--records-cap", type=int, default=150)
    parser.add_argument("--posts", type=int, default=10, help="Bright Data posts a search")
    parser.add_argument("--settings", default=",".join(SETTINGS))
    parser.add_argument("--setting", default="q4", help="reload: the setting whose threads are added")
    parser.add_argument("--warm", default="electric kettle", help="reload: another visitor's request")
    parser.add_argument("--types", type=Path, help="simulate: one JSON a line with kind, status, picks, own, avail")
    parser.add_argument("--min-own", type=int, default=6)
    parser.add_argument("--max-own", type=int, default=10)
    parser.add_argument("--max-avail", type=int, default=12)
    parser.add_argument("--again", action="store_true", help="measure a kind again")
    parser.add_argument("--no-full", action="store_true", help="read: leave the full search plan for the full step")
    parser.add_argument("--busy-pause", type=float, help="read: seconds before a busy search's one retry (30 if not given)")
    args = parser.parse_args(argv)
    return {"read": cmd_read, "full": cmd_full, "more": cmd_more, "discover": cmd_discover, "answer": cmd_answer,
            "reload": cmd_reload, "simulate": cmd_simulate, "report": cmd_report}[args.step](args)


if __name__ == "__main__":
    sys.exit(main())
