"""On-demand reading (Noemi's plan of 14 Oct 2026, part 3, after "I want recs regardless of the category"): a request
about a product the library hasn't read about yet is queued, the site says so honestly, and a Cloud Run job finds and
reads its threads, so the next ask gets an answer.

How it works, in four parts:

1. The site queues (SiteReader.after_answer). When module 1 understands a request but the library holds fewer than
   ON_DEMAND_MIN_THREADS extracted threads about its product (only the threads about the type count, never those titled
   as another type; and a fast-moving type whose newest thread is over ON_DEMAND_OLD_YEARS old is queued too, to be read
   again for newer ones: 25 Oct 2026), or since 1 Dec 2026 its answer shows fewer than 3 picks while the kind holds
   fewer than ON_DEMAND_THIN_MIN_THREADS (the library's threads and those read on demand, whatever
   ON_DEMAND_MIN_THREADS says: Noemi's "yes on the 8 plus threads"), or fewer than ON_DEMAND_THIN_MOST_THREADS (her
   "even more if possible": a re-read, ON_DEMAND_THIN_AGAIN_DAYS after the kind's last reading that added threads,
   read after every visitor's request for a kind under ON_DEMAND_THIN_MIN_THREADS and only while the day's Gemini
   calls leave room for ON_DEMAND_BACKFILL_VISITOR_REQUESTS visitors' reads), the site adds an entry to the queue, one
   small object in the private bucket CREDIBLE_RECS_ON_DEMAND_BUCKET (on_demand/queue.json), and starts the reading job
   at once (Cloud Run's jobs:run, with its service account's token). The answer says so in plain words ("We haven't read
   Reddit about teapots yet, so we've started: check back in about an hour."; the wait comes from the queue's length and
   the day's capacity, wait_for), and isn't remembered: the next ask works it out again. An entry holds only what
   finding threads needs (Noemi's rule of 11 Oct 2026: no access logs of visitors): the product type module 1
   understood, its category and subreddits, and at most ON_DEMAND_NEED_WORDS of the request's need words
   (engine.sources.need_words: its own words less the product's name, filler words and numbers); never the
   request as typed, never when it was asked (the job's own times say when it read), nothing about who asked. Requests
   with the same product and need words are one entry. The site and the job both write the queue, each only over the version it read (Bucket.put_if), so
   neither loses the other's change.
2. The job reads (run_job: `python -m engine.on_demand run`, the Cloud Run job credible-recs-reader). It holds the
   queue while it runs (a lease, so two runs never read the same request), and for each waiting request finds threads
   with Arctic Shift's free title search and reads them from its archive (engine.sources.ArchiveSource, the library's
   own archive reader, at its own polite pace: no Bright Data, no Parse), the library's mix of thread kinds, threads
   already saved left out; within what the visitor's wait is told to take (4 Nov 2026, Noemi's "Keep 25 min"): at most
   ON_DEMAND_SEARCH_CALLS searches, the advice searches before the title searches for a common word, and up to
   ON_DEMAND_READ_THREADS threads (8 since D5 (a), 1 Dec 2026; 6 until then) whose extraction fits
   ON_DEMAND_CALLS_PER_PRODUCT Gemini calls (within_calls: 30, 15 until then). Gemini extracts each, one at a time,
   within its free allowance (engine/gemini_extract.py, with the reader's short time limits: reader_client;
   at most ON_DEMAND_GEMINI_CALLS_A_DAY calls a day, and none more that day after its daily 429), and the extraction's
   own checks run: every quote word for word against its comment (engine.extract.check_extraction; a quote that fails
   is never used). Then, when engine.slim is there (the lean library, Noemi's "Keep only comments we use"), the thread
   keeps only the comments answers use, as long as it reads the same; without it, it is kept whole. Each thread and its
   extraction go into one bundle object (on_demand/threads.json), saved after every thread, so a run cut short loses
   nothing; the queue says a request is done only once its threads are in the bundle.
3. The site answers with them (SiteReader.load_threads): as it gets ready, and at the keep-warm ping (every 5 minutes
   while a request it knows of waits, at most hourly otherwise), it asks the bundle's version (one small read) and
   downloads it only when it changed, writing the new threads into its library folder next to the baked ones (a baked
   thread is never overwritten). Answers read them like any other, and every quote shown is checked live on Reddit. A
   thread taken from the bundle goes from the folder ARCHIVE_TEXT_KEPT_DAYS after the job read it from the archive,
   as archive text not read live does in the library, and the bundle lets go of it then too (unless
   ON_DEMAND_KEEP_UNTIL_BAKED, Noemi's D2, still open and off: then they stay until a deploy bakes them in). The daily
   pre-check loads them too, and checks ahead the answers about every product read on demand (precheck_types).
4. A deploy bakes them in (pull, forget_baked: `python -m engine.library pull-bucket` and `forget-baked`, run by
   deploy/cloudrun/deploy.sh): before the image is built, the bundle's threads come into data/library on Noemi's
   computer (a thread already there stays as it is), and once the site is deployed the bundle lets go of every thread
   the image now holds.

5. Backfill (6 Nov 2026, Noemi's doubling: "do it with random products if people don't research any"): when no
   request waits, the job reads a product nobody asked for, one whose answer the daily pre-check found thin, after
   every visitor's request and within backfill's own limits (see "Backfill" below). Since 1 Dec 2026 (the 80/20
   round): most of the month, the kinds visitors asked about still under 8 threads first, then (her "even more if
   possible") those the pre-check still finds thin, under ON_DEMAND_THIN_MOST_THREADS, then the everyday 300's thin
   kinds, then the daily plan's.

Free tiers only (the sums are in deploy/cloudrun/DEPLOY.md): no scheduler of its own (the site starts the job, and the
keep-warm ping starts it again when a start failed), the job's runs at most ON_DEMAND_MONTH_SECONDS a month (92,000
since the doubling of 6 Nov 2026: 73 requests at 21 minutes), Gemini's free allowance only, two small objects in the
bucket. A month is Google's billing month, which runs on US Pacific time: it turns at 08:00 UTC on the 1st, never
earlier than Google's (config.BILLING_MONTH_CUT_HOUR_UTC, midnight UTC until 6 Nov 2026). Google's free allowance is one
pot shared with the site, so every backfill read, and every visitor read past the month's first
ON_DEMAND_GUARD_FREE_SECONDS of visitors' reading, asks the free-tier guard first (engine/free_tier.py), which answers
no when the month is projected at 90% of either part or when it can't read Cloud Monitoring. Visitors' reservation
(twice what they read the month before, at least ON_DEMAND_GUARD_FREE_SECONDS: visitors_reservation, 1 Dec 2026) only
sizes backfill's share of the month and what backfill keeps aside for them when it asks the guard.

    python -m engine.on_demand run       the reading job (on Google Cloud: CREDIBLE_RECS_ON_DEMAND_BUCKET, GEM_API_KEY)
    python -m engine.on_demand status    the queue, in counts and product types (on Noemi's computer, through gcloud)
"""

import functools
import hashlib
import importlib
import io
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import http.client
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime, timedelta
from pathlib import Path

from engine.config import (
    ARCHIVE_TEXT_KEPT_DAYS,
    EXTRACT_MAX_COMMENTS,
    FAST_MOVING_TYPES,
    GEMINI_RESET_HOUR_UTC,
    LIBRARY_MIX,
    ON_DEMAND_BACKFILL_BUNDLE_THREADS,
    ON_DEMAND_BACKFILL_CANDIDATES,
    ON_DEMAND_BACKFILL_EVERY_SECONDS,
    ON_DEMAND_BACKFILL_TRIES,
    ON_DEMAND_BACKFILL_VISITOR_REQUESTS,
    ON_DEMAND_BUNDLE_MAX_THREADS,
    ON_DEMAND_CALLS_PER_PRODUCT,
    ON_DEMAND_EACH_MINUTES,
    ON_DEMAND_EXTRACT_TRIES,
    ON_DEMAND_FIRST_MINUTES,
    ON_DEMAND_GEMINI_CALLS_A_DAY,
    ON_DEMAND_GEMINI_BUSY_MAX_REST_MINUTES,
    ON_DEMAND_GEMINI_BUSY_PAUSES,
    ON_DEMAND_GEMINI_BUSY_REST_MINUTES,
    ON_DEMAND_GEMINI_BUSY_RUNS,
    ON_DEMAND_GEMINI_BUSY_SPELL_HOURS,
    ON_DEMAND_GEMINI_CALLS_A_MINUTE,
    ON_DEMAND_GEMINI_MODEL,
    ON_DEMAND_GEMINI_TIMEOUT_SECONDS,
    ON_DEMAND_GUARD_BACKFILL_REST_HOURS,
    ON_DEMAND_GUARD_FREE_SECONDS,
    ON_DEMAND_GUARD_REST_HOURS,
    ON_DEMAND_KEEP_UNTIL_BAKED,
    ON_DEMAND_LATE_MINUTES,
    ON_DEMAND_LEASE_MINUTES,
    ON_DEMAND_MAX_DONE,
    ON_DEMAND_MAX_TRIES,
    ON_DEMAND_MAX_WAITING,
    ON_DEMAND_MIN_THREADS,
    ON_DEMAND_MONTH_SECONDS,
    ON_DEMAND_NEED_WORDS,
    ON_DEMAND_NEW_READING_SECONDS,
    ON_DEMAND_OLD_YEARS,
    ON_DEMAND_PRODUCT_MINUTES,
    ON_DEMAND_QUEUE_FRESH_SECONDS,
    ON_DEMAND_READ_AGAIN_DAYS,
    ON_DEMAND_READ_THREADS,
    ON_DEMAND_RESERVATION_TIMES,
    ON_DEMAND_RETRY_DAYS,
    ON_DEMAND_RETRY_MINUTES,
    ON_DEMAND_RUN_BILLED_SECONDS,
    ON_DEMAND_RUN_LIMIT_SECONDS,
    ON_DEMAND_SEARCH_CALLS,
    ON_DEMAND_START_EVERY_SECONDS,
    ON_DEMAND_START_SECONDS,
    ON_DEMAND_THIN_AGAIN_DAYS,
    ON_DEMAND_THIN_MIN_THREADS,
    ON_DEMAND_THIN_MOST_THREADS,
    QUICK_READ_ARCHIVE_PACE_SECONDS,
    QUICK_READ_BUSY_PAUSE_SECONDS,
    QUICK_READ_CALLS,
    QUICK_READ_EACH_MINUTES,
    QUICK_READ_GEMINI_BUSY_PAUSES,
    QUICK_READ_GEMINI_PER_MINUTE,
    QUICK_READ_GEMINI_WORKERS,
    QUICK_READ_LOOK_SECONDS,
    QUICK_READ_MINUTES,
    QUICK_READ_ON,
    QUICK_READ_START_EVERY_SECONDS,
    QUICK_READ_STATUS_FRESH_SECONDS,
    QUICK_READ_THREADS,
    QUICK_READ_TRIES,
    REMOVED_THREADS,
)
from engine.free_tier import month_key, month_start, next_month
from engine.live_check import BUCKET_TIMEOUT, BUNDLE_RELOAD_SECONDS, Bucket, _http_request
from engine.query import ParsedQuery
from engine.sources import _posted_before, _years_before, need_words

BUCKET_VAR = "CREDIBLE_RECS_ON_DEMAND_BUCKET"  # the private bucket of the queue and the bundle
MODEL_VAR = "CREDIBLE_RECS_ON_DEMAND_MODEL"  # the Gemini model the reading job asks (the job's settings; blank: config)
JOB_VAR = "CREDIBLE_RECS_ON_DEMAND_JOB"  # projects/<project>/locations/<region>/jobs/<job>: the site starts it
DEFAULT_BUCKET = "credible-picks-on-demand"  # its name in Noemi's project (deploy/cloudrun/deploy.sh)
# The everyday 300's thin kinds, backfill's second in line (1 Dec 2026): kind names and need words only.
PRIORITY_PATH = Path(__file__).resolve().parent / "data" / "backfill_priority.json"
PREFIX = "on_demand/"  # the bucket's objects are under this prefix
QUEUE_NAME = "queue.json"
THREADS_NAME = "threads.json"
RUN_API = "https://run.googleapis.com/v2/"
_JOB_NAME = re.compile(r"projects/[a-z][a-z0-9-]{4,28}[a-z0-9]/locations/[a-z0-9-]+"
                       r"/jobs/[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
CHANGE_TRIES = 5  # a write over a version another writer moved on is redone from a fresh read this many times at most
FOLLOWED_KEPT = 2000  # the requests whose readings pages may follow, kept in the site's memory (E10, SiteReader)
# The job's word on a request whose kind held enough threads when its turn came (another request of its kind had just
# been read): its kind is held as that reading holds it (Entry.thin_due).
ENOUGH_NOTE = "enough threads about it already"
# Its word on a visitor's re-read taken off the line before its reading began (Queue.make_way): due again at once.
MADE_WAY_NOTE = "made way before its reading began"
MONTH_KEY = re.compile(r"\d{4}-\d{2}")  # the queue's month, "2026-11" (engine.free_tier.month_key)

# --- E10 read-while-you-wait (1 Dec 2026): the wording visitors see while a quick first read runs (Claude's wording,
# PROPOSED: listed old and new for Noemi; the approved sentences below stay as they are and show whenever no quick read
# is under way) ---
# {about} as below; {minutes} is "4 minutes", {ahead_text} "1 other request is" or "3 other requests are", {threads} the
# threads just read that the answer counts as about the kind, {when} as below (check_back_in).
READING_QUICK = ("We haven’t read Reddit about {about} yet, so we’re reading it now. A first answer should be "
                 "ready here in about {minutes}.")
READING_QUICK_IN_LINE = ("We haven’t read Reddit about {about} yet. {ahead_text} being read first, so a first "
                         "answer should be ready here in about {minutes}.")
READING_QUICK_MORE = ("We’ve read only a little on Reddit about {about} so far, so we’re reading more now. A fuller "
                      "answer should be ready here in about {minutes}.")
READING_QUICK_MORE_IN_LINE = ("We’ve read only a little on Reddit about {about} so far. {ahead_text} being read "
                              "first, so a fuller answer should be ready here in about {minutes}.")
# A re-read's quick read (Entry.more: a wished product's, to-do 1 of the merge of 5 Dec 2026), whose first sentence was
# 2a's: approved 2a's words, then the quick read's as above (the review of 5 Dec 2026, findings 4 and 11: "only a
# little" over a strip of 8 or more threads read was what 2a took away). PROPOSED, for her yes with E10's.
READING_QUICK_REREAD = ("We’ve read some Reddit threads about {about}, but not enough to pick 3 yet, so we’re reading "
                        "more now. A fuller answer should be ready here in about {minutes}.")
READING_QUICK_REREAD_IN_LINE = ("We’ve read some Reddit threads about {about}, but not enough to pick 3 yet. "
                                "{ahead_text} being read first, so a fuller answer should be ready here in about "
                                "{minutes}.")
FIRST_ANSWER_MORE = ("We’ve just read {threads} about {about} for this answer, and we’re reading more in the "
                     "background: check back {when} for a fuller answer.")
QUICK_THREADS = ("1 Reddit thread", "{n} Reddit threads")  # FIRST_ANSWER_MORE's {threads}: one, or more
QUICK_MINUTES = "{n} minutes"
# The steps the page shows while it follows a quick read (quick_progress), in order, and the words for one under way
# before the first: it starts, or waits its turn.
QUICK_STEPS = (("searching", "Searching Reddit"), ("reading", "Reading the threads"),
               ("checking", "Checking every quote word for word"), ("loading", "Drawing your answer"))
QUICK_STEP_THREADS = ("Reading 1 thread", "Reading {n} threads")  # once the threads are chosen
QUICK_STEP_STARTING = "Getting ready to read"
QUICK_STEP_IN_LINE = "Waiting for its turn"

# --- Wording visitors see (Claude's wording of 14 and 25 Oct 2026, approved by Noemi, 25 Oct 2026) ---
# The answer says what is happening in the page's own style; {about} is the product type's plural ("teapots").
READING_NEW = "We haven't read Reddit about {about} yet, so we've started: check back {when}."
READING_MORE = ("We've read only a little on Reddit about {about} so far, so we've started reading more: check back "
                "{when}.")
WAITING_NEW = ("We haven't read Reddit about {about} yet. It's on our list, but our free reading allowance is used up "
               "for now: check back {when}.")
WAITING_MORE = ("We've read only a little on Reddit about {about} so far. Reading more is on our list, but our free "
                "reading allowance is used up for now: check back {when}.")
# A re-read (Entry.more: 8 to 23 threads, or a wished product's), whose answer sits above a strip saying how many
# threads were read, so "only a little" read as false (Noemi's yes, 2a of 2 Dec 2026). Under 8, "only a little" stays.
READING_REREAD = ("We’ve read some Reddit threads about {about}, but not enough to pick 3 yet, so we’ve started reading "
                  "more: check back {when}.")
WAITING_REREAD = ("We’ve read some Reddit threads about {about}, but not enough to pick 3 yet. Reading more is on our "
                  "list, but our free reading allowance is used up for now: check back {when}.")
LATE = "We're reading Reddit about {about}, but it's taking longer than usual: please check back later."
# For a type whose threads are all a few years old (a laptop library from 2019 to 2023; ON_DEMAND_OLD_YEARS):
READING_OLD = ("The Reddit threads we've read about {about} are a few years old, so we've started reading newer ones: "
               "check back {when}.")
WAITING_OLD = ("The Reddit threads we've read about {about} are a few years old. Reading newer ones is on our list, "
               "but our free reading allowance is used up for now: check back {when}.")
# In line behind other requests, past what the day's free allowance can read (25 Oct 2026): {ahead_text} is "1 product
# is" or "3 products are"; {capacity} is what the free allowance covers, "about 30 a day" while Gemini's calls limit the
# reading and "up to 73 a month" (39 until the doubling of 6 Nov 2026) once the job's time for the month does
# (capacity_text).
IN_LINE_NEW = ("We haven't read Reddit about {about} yet. It's in line: {ahead_text} ahead of it, and our free reading "
               "allowance covers {capacity}. Check back {when}.")
IN_LINE_MORE = ("We've read only a little on Reddit about {about} so far. Reading more is in line: {ahead_text} ahead of "
                "it, and our free reading allowance covers {capacity}. Check back {when}.")
IN_LINE_OLD = ("The Reddit threads we've read about {about} are a few years old. Reading newer ones is in line: "
               "{ahead_text} ahead of it, and our free reading allowance covers {capacity}. Check back "
               "{when}.")
IN_MINUTES = "in about {n} minutes"
IN_AN_HOUR = "in about an hour"
IN_HOURS = "in about {n} hours"
BACK_TODAY = "later today"
BACK_TOMORROW = "tomorrow"
BACK_ON = "on {date}"


def _now() -> datetime:
    return datetime.now(UTC)


def _time(text: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if text else None
    except (TypeError, ValueError):
        return None


def _number(value) -> float:
    """A count the queue keeps, as a number of 0 or more (0 when it isn't one)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) and number > 0 else 0.0


# --- The queue: one small object, written by the site and the job ---

def key_of(category: str, product_type: str, needs: list[str]) -> str:
    """One entry per product and need words, in any order: "kitchen/teapot/leaf+loose"."""
    return f"{category}/{product_type}/{'+'.join(sorted(needs))}"


@dataclass
class Entry:
    """One request the library can't answer yet, as the queue keeps it: what finding its threads needs, and how its
    reading went. Never the request as typed, never when it was asked (see the module's docstring)."""

    key: str
    category: str
    product_type: str
    subreddits: list[str]
    needs: list[str] = field(default_factory=list)  # at most ON_DEMAND_NEED_WORDS of its need words
    ingredient_led: bool = False  # an ingredient-led request ("salicylic acid product"): module 2 reads it so
    had: int = 0  # the extracted threads about it (not titled as another type) the library had when it was queued
    # True for a fast-moving type whose threads were all old (config.ON_DEMAND_OLD_YEARS): the job reads it although
    # the library has enough threads, and only threads posted since (25 Oct 2026).
    refresh: bool = False
    status: str = "waiting"  # "waiting", or "done" once its threads are read and extracted
    tries: int = 0  # readings that failed (Arctic Shift couldn't be reached), by the job
    tried_at: str | None = None  # when the job last tried and failed (UTC)
    read_at: str | None = None  # when the job read its threads from the archive (UTC): they wait for Gemini then
    done_at: str | None = None  # when it was done (UTC)
    read_again_after: str | None = None  # when it may be queued again, if its library is still thin then
    found: int = 0  # threads its reading added to the bundle
    note: str | None = None  # the job's last word on it, in a few words (counts only)
    # True for a product nobody asked for, read when nobody waits (backfill, 6 Nov 2026: Noemi's "do it with random
    # products if people don't research any"): visitors' requests are always read first.
    backfill: bool = False
    started_at: str | None = None  # when a run began reading it (UTC): a backfill read in progress counts in the wait
    # True once a visitor has asked for it (1 Dec 2026): it stays so when backfill reads it again, so backfill's order
    # still knows it as a kind visitors asked about (backfill_due). The same fact `backfill` held, kept longer.
    asked: bool = False
    # A done record backfill has queued again (fix round, 1 Dec 2026): the record as it was, so a backfill read refused
    # or stopped before it begins puts it back (_backfill_may_start), never deleting a record backfill didn't create.
    before: dict | None = None
    # Its readings in a row that ended failed (fix round, 1 Dec 2026): the archive couldn't be searched, or it no longer
    # fits module 1. Backfill leaves its kind alone twice as long after each (backfill_rests). A reading that ends any
    # other way sets it back to 0.
    failed_reads: int = 0
    # True when its answer showed fewer than 3 picks (1 Dec 2026, Noemi: "yes on the 8 plus threads (even more if
    # possible)"): it is read while its kind holds fewer than ON_DEMAND_THIN_MIN_THREADS threads, whatever
    # ON_DEMAND_MIN_THREADS says (SiteReader.after_answer, _read_entry).
    thin: bool = False
    # True for a thin answer's kind read again though it holds ON_DEMAND_THIN_MIN_THREADS threads or more, while under
    # ON_DEMAND_THIN_MOST_THREADS (1 Dec 2026, "even more if possible"): read after every visitor's request for a kind
    # under them (the job's order, Gemini's, the told waits, a full queue), and only while the day's Gemini calls leave
    # room for ON_DEMAND_BACKFILL_VISITOR_REQUESTS visitors' reads (keeps_visitors_reads).
    more: bool = False
    # The threads its last reading added (1 Dec 2026): a thin answer's kind may be read again ON_DEMAND_THIN_AGAIN_DAYS
    # after a reading that added some (thin_due). For a visitor's request queued again, `found` also counts its earlier
    # readings' threads still in the bundle (Queue.add), so it can't tell. A record written before this field has
    # none: its `found` stands for it (from_json, third fix round, 1 Dec 2026).
    added: int = 0
    # Its quick first read (E10, 1 Dec 2026), for a request a visitor waits for on the page: None when none is wanted;
    # else {"stage": "wanted"} as the site queues it, then as the job moves it on "searching", "reading", "checking",
    # and "done" (its threads in the bundle with their extractions) or "none" (no first answer quickly: nothing found,
    # or a limit; the normal read goes on), with "threads" (chosen), "read" (read so far), "found" (in the bundle),
    # "tries" (runs that began it) and "at" (when the job last moved it on, UTC: the job's own time, never the
    # visitor's).
    quick: dict | None = None
    # What defines the product asked for (E5, 1 Dec 2026, Noemi's rule "I'm meaning exactly leather wallet"), the
    # interface the queue's reading builds on (E10): its general department (config.GENERAL_DEPARTMENTS, None for the
    # other categories), the wishes that define it (engine/wishes.py: "leather" for a leather wallet, never its kind's
    # own words), and whether its kind is made from the request's own words (open_kind: no kind of module 1's, read in
    # its department's decided communities, `subreddits`). Its threads are found by its kind's words as any kind's,
    # those with its wishes counted first (its needs hold them); search_words() names it for any search. A queue
    # written before 1 Dec 2026 reads as no department, no wishes and module 1's kind.
    department: str | None = None
    wishes: list[str] = field(default_factory=list)
    open_kind: bool = False

    @classmethod
    def waiting_for(cls, query: ParsedQuery, had: int, refresh: bool = False, backfill: bool = False,
                    thin: bool = False, more: bool = False) -> "Entry":
        """The entry for an understood request (module 1's ParsedQuery), whose library has `had` extracted threads about
        it; `refresh`: its threads are old, so newer ones are wanted; `backfill`: nobody asked for it (a thin answer the
        daily pre-check found); `thin`: its answer showed fewer than 3 picks; `more`: and its kind is read again."""
        needs = need_words(query)[:ON_DEMAND_NEED_WORDS]
        return cls(key=key_of(query.category, query.product_type, needs), category=query.category,
                   product_type=query.product_type, subreddits=list(query.subreddits), needs=needs,
                   ingredient_led=query.ingredient_led, had=had, refresh=refresh, backfill=backfill,
                   asked=not backfill, thin=thin, more=more, department=query.department,
                   wishes=list(query.wishes), open_kind=query.open_kind)

    def query(self) -> ParsedQuery:
        """The request as module 2 reads it, made again from the entry: its product type, category and subreddits, and
        its need words as its text (raises ValueError when they no longer fit module 1's decided values)."""
        wishes = [wish for wish in self.wishes if wish not in self.needs]  # said before the kind, as a request does
        return ParsedQuery(text=" ".join([*wishes, self.product_type, *self.needs]), status="ok",
                           category=self.category, product_type=self.product_type, search_terms=[self.product_type],
                           subreddits=list(self.subreddits), ingredient_led=self.ingredient_led,
                           department=self.department if self.category == "general" else None,
                           wishes=list(self.wishes), open_kind=self.open_kind)

    def search_words(self) -> list[str]:
        """What to search for, for E10's reading: the product as wished ("leather watch strap"), then its kind; a part
        it comes with ("straw lid") is no part of its name."""
        wished = [wish for wish in self.wishes if not re.search(r"\b(?:lids?|caps?|tops?)$", wish)]
        return list(dict.fromkeys([" ".join([*wished, self.product_type]), self.product_type]))

    def finish(self, now: datetime, found: int, failed: bool = False, note: str | None = None,
               added: int | None = None) -> None:
        """Done: read again after ON_DEMAND_READ_AGAIN_DAYS if its library is still thin then, or after
        ON_DEMAND_RETRY_DAYS when its reading failed (backfill waits longer after failed readings in a row:
        backfill_rests); for a thin answer, ON_DEMAND_THIN_AGAIN_DAYS after a reading that added threads (thin_due:
        `added`, the threads read since it was queued, `found` when not given)."""
        wait = timedelta(days=ON_DEMAND_RETRY_DAYS if failed else ON_DEMAND_READ_AGAIN_DAYS)
        self.status, self.done_at, self.found = "done", now.isoformat(), found
        self.added = found if added is None else added
        self.read_again_after, self.note, self.before = (now + wait).isoformat(), note, None
        self.failed_reads = self.failed_reads + 1 if failed else 0

    def backfill_rests(self, now: datetime) -> bool:
        """Whether backfill leaves its kind alone after its readings failed in a row (fix round, 1 Dec 2026: a visitor's
        kind whose archive couldn't be searched came back each day, first in backfill's order, for two paid runs that
        found nothing): ON_DEMAND_RETRY_DAYS after the first, twice as long after each one more, at most
        ON_DEMAND_READ_AGAIN_DAYS (1, 2, 4, 8, 16, then 30 days). A visitor asking again is queued after
        ON_DEMAND_RETRY_DAYS all the same."""
        done = _time(self.done_at)
        if self.status != "done" or self.failed_reads < 1 or done is None:
            return False
        days = min(ON_DEMAND_READ_AGAIN_DAYS, ON_DEMAND_RETRY_DAYS * 2 ** min(self.failed_reads - 1, 10))
        return now < done + timedelta(days=days)

    def due_again(self, now: datetime) -> bool:
        """Whether a done entry may be queued again (its library still thin)."""
        after = _time(self.read_again_after)
        return self.status == "done" and (after is None or now >= after)

    def thin_due(self, now: datetime) -> bool:
        """Whether a done entry may be queued again for an answer with fewer than 3 picks (1 Dec 2026): as due_again,
        or ON_DEMAND_THIN_AGAIN_DAYS after a reading that added threads, whoever it was read for, so a visitor isn't
        held ON_DEMAND_READ_AGAIN_DAYS (a reading that added none still waits those). A request closed as
        ENOUGH_NOTE, its kind's threads brought by another request's reading, waits as that reading does (third fix
        round, 1 Dec 2026: it held its kind 30 days)."""
        done = _time(self.done_at)
        short = self.added > 0 or self.note == ENOUGH_NOTE
        return self.due_again(now) or (self.status == "done" and short and done is not None
                                       and now >= done + timedelta(days=ON_DEMAND_THIN_AGAIN_DAYS))

    def wait_again(self, had: int, refresh: bool = False, thin: bool = False, more: bool = False,
                   quick: dict | None = None) -> None:
        """Queued again, from the start, with the new request's marks (a quick first read's too: E10). Its done_at stays
        until its reading is done again: the threads read since then are this reading's (_since_queued)."""
        self.status, self.had, self.tries, self.tried_at, self.read_at, self.note = "waiting", had, 0, None, None, None
        self.refresh, self.started_at, self.thin, self.more = refresh, None, thin, more
        self.quick = dict(quick) if quick else None

    def tried_lately(self, now: datetime) -> bool:
        """Whether its last failed try was under ON_DEMAND_RETRY_MINUTES ago: the next run tries others first."""
        tried = _time(self.tried_at)
        return tried is not None and now - tried < timedelta(minutes=ON_DEMAND_RETRY_MINUTES)

    def waits_for_its_try(self, now: datetime) -> bool:
        """Whether it waits only for its next try (not read yet, its last try under an hour ago): no run reads more of
        it before then. Threads its try did read may still wait for Gemini (Queue.gemini_waiting)."""
        return self.status == "waiting" and self.read_at is None and self.tried_lately(now)

    def visitors(self) -> bool:
        """Whether a visitor asked for it (a queue written before 1 Dec 2026 knows only its visitors' entries)."""
        return self.asked or not self.backfill

    def as_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict) -> "Entry":
        """The entry the queue keeps. A record written before 1 Dec 2026 has no `added`: its `found` (the threads its
        reading added to the bundle) stands for it, so a kind read in November is held a thin answer's 7 days after a
        reading that added threads, not 30 (third fix round, 1 Dec 2026)."""
        known = {f.name for f in fields(cls)}
        entry = cls(**{name: value for name, value in data.items() if name in known})
        if "added" not in data:
            entry.added = int(_number(entry.found))
        return entry


entry_for = Entry.waiting_for

# A quick first read's stages (Entry.quick, E10): wanted (the site's mark), under way, then done or none.
QUICK_WANTED, QUICK_DONE, QUICK_NONE = "wanted", "done", "none"
QUICK_UNDER_WAY = ("searching", "reading", "checking")


def quick_due(entry: Entry) -> bool:
    """Whether a waiting request wants its quick first read now (E10): a visitor's, the site marked it (they wait on the
    page), and not read yet."""
    return (entry.status == "waiting" and not entry.backfill and entry.read_at is None
            and isinstance(entry.quick, dict) and entry.quick.get("stage") == QUICK_WANTED)


def quick_touched(entry: Entry) -> bool:
    """Whether a run began the request's quick read (E10's "tries"), so it may hold threads in the bundle (the merge of
    5 Dec 2026, for a wished re-read making way)."""
    return isinstance(entry.quick, dict) and bool(entry.quick.get("tries"))


def quick_wanted(entry: Entry) -> dict | None:
    """The mark the site gives a request it queues (E10, QUICK_READ_ON): a quick first read for a kind not read yet
    (never a re-read of a thin kind, Entry.more, nor newer threads for an old library, Entry.refresh: those have an
    answer already); None for the others. A product as wished queued as a re-read (its kind's threads counted are its
    own: finding 23) gets its quick read as a kind not read yet does (the coordinator's call of 2 Dec 2026, E10's open
    question: unread products are read in the same visit, her rule; the free-tier guard still decides)."""
    if not QUICK_READ_ON or entry.backfill or (entry.more and not entry.wishes) or entry.refresh:
        return None
    return {"stage": QUICK_WANTED}


def quick_progress(stage: str | None, threads: int | None = None) -> dict:
    """A quick read's steps as the page shows them (E10, 1 Dec 2026): "steps", each step's words and whether it is
    "done", under way ("now") or to come ("next"), and "step", the words of the one under way (read out by screen
    readers as it changes). Before the first step, while it starts or waits its turn, every step is to come."""
    names = [name for name, _ in QUICK_STEPS]
    at = names.index(stage) if stage in names else -1
    steps = []
    for n, (name, words) in enumerate(QUICK_STEPS):
        if name == "reading" and threads:
            words = QUICK_STEP_THREADS[0] if threads == 1 else QUICK_STEP_THREADS[1].format(n=threads)
        steps.append([words, "next" if at < 0 or n > at else "done" if n < at else "now"])
    step = steps[at][0] if at >= 0 else QUICK_STEP_IN_LINE if stage == "in_line" else QUICK_STEP_STARTING
    return {"steps": steps, "step": step}


def _plain_request(text: str) -> str:
    """A request as typed, the same however it is spaced or capitalised (the site's memory of followed requests)."""
    return " ".join(str(text or "").split()).casefold()


@dataclass
class Queue:
    """The queue object: its entries in the order they were queued, and the job's state."""

    entries: list[Entry] = field(default_factory=list)
    lease_until: str | None = None  # a run holds the queue until then (UTC)
    resting_until: str | None = None  # no reading until then: Gemini's daily allowance, or the month's time, used up
    resting_why: str | None = None  # "gemini", "month" or "full" (the bundle waits for a deploy)
    # {"month": "2026-10", "seconds": the job's runs this month, "day": Gemini's day, "gemini_calls": its calls that
    # day}
    usage: dict = field(default_factory=dict)
    last_run: dict | None = None  # the last run's report, in counts
    # Backfill (6 Nov 2026): the thin products the daily pre-check listed ({"day": the day it listed them, "candidates":
    # their entries}), whether backfill rests until a time and why ("pace", "share", "month", "gemini", "bundle" or
    # "guard"; "half" until 1 Dec 2026), and the threads the bundle held at the job's last look (not baked in yet).
    backfill: dict | None = None
    backfill_resting_until: str | None = None
    backfill_resting_why: str | None = None
    bundle_threads: int = 0
    # Gemini rests until then after a busy answer, a call that timed out or couldn't reach it (fix round, 1 Dec 2026):
    # no thread is extracted, and the site starts no run only for threads waiting for Gemini, before it (UTC).
    gemini_busy_until: str | None = None
    # The bundle's threads waiting for Gemini at the job's last look (fix round, 1 Dec 2026): the site starts the job
    # for them, outside Gemini's rest, even when their request waits for its next try.
    gemini_waiting: int = 0
    # Gemini's busy runs in a row, and when the first of them met it busy (UTC; second fix round, 1 Dec 2026): its rest
    # doubles after each (gemini_busy_rest), and once it has been busy ON_DEMAND_GEMINI_BUSY_SPELL_HOURS every thread
    # waiting for it is let go (_gemini_busy). A run Gemini answers in sets them back.
    gemini_busy_runs: int = 0
    gemini_busy_since: str | None = None

    def find(self, key: str) -> Entry | None:
        return next((entry for entry in self.entries if entry.key == key), None)

    def waiting(self) -> list[Entry]:
        return [entry for entry in self.entries if entry.status == "waiting"]

    def visitors_waiting(self) -> list[Entry]:
        """The waiting requests visitors asked for (backfill left out), in the order they were queued."""
        return [entry for entry in self.waiting() if not entry.backfill]

    def unread_waiting(self) -> list[Entry]:
        """Of those, the ones for a kind not read up to ON_DEMAND_THIN_MIN_THREADS yet (re-reads left out: 1 Dec
        2026), in the order they were queued."""
        return [entry for entry in self.visitors_waiting() if not entry.more]

    def rereads_not_begun(self, now: datetime) -> list[Entry]:
        """Visitors' re-reads waiting whose reading hasn't begun, in the order they were queued: none of their threads
        wait for Gemini, and no run holding the queue now has started them (reading_begun). They may make way
        (make_way). A start or a try by a run since gone doesn't count as begun (FX2, 1 Dec 2026, review 1201b: a
        re-read whose one try was cut short never made way at backfill's bundle line, and was told "about 25 minutes",
        then "taking longer than usual", for as long as the bundle stayed there)."""
        return [entry for entry in self.visitors_waiting()
                if entry.more and entry.read_at is None and not reading_begun(self, entry, now)]

    def make_way(self, entry: Entry, now: datetime) -> None:
        """Takes a visitor's re-read not begun off the line (third fix round, 1 Dec 2026): for a kind not read yet when
        ON_DEMAND_MAX_WAITING visitors' requests wait (place_for), and at backfill's bundle line, which only a deploy
        lowers, so its visitor is never told a wait it can't keep. One a run touched (it started it, or tried it) may
        hold threads its try read, which the queue can't see: it is marked read with them (MADE_WAY_NOTE), so the job
        reads no more of it, closes it once they are extracted, and lets it go as below when it has none
        (_finish_complete; FX2, 1 Dec 2026: taken off the queue, its threads would go on with no request to close).
        One never touched is let go (let_go). A quick read a run began counts as touched (the merge of 5 Dec 2026: a
        wished re-read gets one, and its threads must never be left without a request)."""
        if entry.tries or entry.started_at is not None or quick_touched(entry):
            entry.read_at, entry.note = now.isoformat(), MADE_WAY_NOTE
            return
        self.let_go(entry, now)

    def let_go(self, entry: Entry, now: datetime) -> None:
        """A re-read making way with no thread of its own reading: a request never read before is taken off the queue;
        a done record queued again goes back to done, due again at once, so its kind is queued again when it is next
        asked about (MADE_WAY_NOTE). Its threads, done_at, found and added stay as its last reading left them."""
        if entry.done_at is None:
            self.entries.remove(entry)
            return
        entry.status, entry.read_at, entry.started_at, entry.tries, entry.tried_at = "done", None, None, 0, None
        entry.read_again_after, entry.note = now.isoformat(), MADE_WAY_NOTE

    def add(self, entry: Entry) -> Entry:
        """Queues `entry`, or queues again a done entry of the same request (to the end of the line); the queue's
        entry. One already waiting stays as it is, unless it is a backfill a visitor now asks for: it is the visitor's
        then (read with visitors', first), at the end of the line."""
        found = self.find(entry.key)
        if found is None:
            self.entries.append(entry)
            done = [e for e in self.entries if e.status == "done"]
            for old in sorted(done, key=lambda e: e.done_at or "")[:max(0, len(done) - ON_DEMAND_MAX_DONE)]:
                self.entries.remove(old)
            return entry
        if found.status == "done":
            found.asked = found.visitors() or entry.asked
            # Queued again by backfill, it keeps the threads its record shows when the new entry knows fewer (fix
            # round, 1 Dec 2026: back at 0, a kind was retired only if one read found ON_DEMAND_READ_THREADS). A
            # visitor's request keeps the library's baked count: the job adds the bundle's threads to it itself
            # (_read_entry), so its record's found would be counted twice.
            had = max(entry.had, found.had + found.found) if entry.backfill else entry.had
            before = found.as_json() if entry.backfill else None
            found.wait_again(had, entry.refresh, entry.thin, entry.more, entry.quick)
            found.backfill, found.before = entry.backfill, before
            self.entries.remove(found)
            self.entries.append(found)
        elif found.backfill and not entry.backfill:
            found.backfill, found.had, found.refresh, found.asked = False, entry.had, entry.refresh, True
            found.thin, found.more = entry.thin, entry.more
            if found.read_at is None:  # not read yet: the visitor waiting on the page gets its quick read (E10)
                found.quick = dict(entry.quick) if entry.quick else None
            found.before = None  # the visitor's request now: never backfill's to put back
            self.entries.remove(found)
            self.entries.append(found)
        return found

    def leased(self, now: datetime) -> bool:
        until = _time(self.lease_until)
        return until is not None and now < until

    def take_lease(self, now: datetime, minutes: int = ON_DEMAND_LEASE_MINUTES) -> bool:
        """Holds the queue for one run, unless another run holds it; whether it was taken."""
        if self.leased(now):
            return False
        self.lease_until = (now + timedelta(minutes=minutes)).isoformat()
        return True

    def release_lease(self) -> None:
        self.lease_until = None

    def resting(self, now: datetime) -> bool:
        until = _time(self.resting_until)
        return until is not None and now < until

    def rest(self, until: datetime, why: str) -> None:
        self.resting_until, self.resting_why = until.isoformat(), why

    def backfill_resting(self, now: datetime) -> bool:
        until = _time(self.backfill_resting_until)
        return until is not None and now < until

    def rest_backfill(self, until: datetime, why: str) -> None:
        """No backfill until then (visitors' reading goes on)."""
        self.backfill_resting_until, self.backfill_resting_why = until.isoformat(), why

    def backfill_held(self, now: datetime) -> bool:
        """Whether backfill rests for the free-tier guard: then the threads of reads paid from its share wait for
        Gemini too (third fix round, 1 Dec 2026: an extraction asks the guard as reading does)."""
        return self.backfill_resting(now) and self.backfill_resting_why == "guard"

    def gemini_busy(self, now: datetime) -> bool:
        """Whether Gemini rests after a busy spell (gemini_busy_until): the archive can still be read meanwhile."""
        until = _time(self.gemini_busy_until)
        return until is not None and now < until

    def usage_now(self, now: datetime) -> dict:
        """This month's and Gemini's day's usage (a new month or day starts from nothing): the job's seconds this month,
        backfill's share of them, and Gemini's calls today. The month is Google's billing month, turning at 08:00 UTC
        on the 1st (engine.free_tier.month_start, 6 Nov 2026, midnight UTC until then). A month later than now's comes
        only from a queue written in the hours between midnight and 08:00 UTC on a 1st, before that change: its seconds
        are kept, never started afresh, and count in the month they were written for.
        A new month keeps what visitors read in the month just ended ("visitors_before", 1 Dec 2026: their reservation
        is twice that, visitors_reservation); 0 when the queue's month is older, or unknown."""
        month, day = month_key(now), gemini_day(now).isoformat()
        kept = self.usage.get("month")
        if not (isinstance(kept, str) and MONTH_KEY.fullmatch(kept)) or kept < month:
            before = 0.0
            if kept == month_key(month_start(now) - timedelta(seconds=1)):
                before = max(0.0, _number(self.usage.get("seconds")) - _number(self.usage.get("backfill_seconds")))
            self.usage.update(month=month, seconds=0.0, backfill_seconds=0.0, visitors_before=round(before, 1))
        if self.usage.get("day") != day:
            self.usage.update(day=day, gemini_calls=0)
        return self.usage

    def usage_today(self, now: datetime) -> tuple[float, int]:
        """The job's seconds this month and Gemini calls in Gemini's day, without changing the queue."""
        usage = Queue(usage=dict(self.usage)).usage_now(now)
        return float(usage.get("seconds", 0.0)), int(usage.get("gemini_calls", 0))

    def as_json(self) -> dict:
        return {"version": 1, "entries": [entry.as_json() for entry in self.entries], "lease_until": self.lease_until,
                "resting_until": self.resting_until, "resting_why": self.resting_why, "usage": self.usage,
                "last_run": self.last_run, "backfill": self.backfill,
                "backfill_resting_until": self.backfill_resting_until,
                "backfill_resting_why": self.backfill_resting_why, "bundle_threads": self.bundle_threads,
                "gemini_busy_until": self.gemini_busy_until, "gemini_waiting": self.gemini_waiting,
                "gemini_busy_runs": self.gemini_busy_runs, "gemini_busy_since": self.gemini_busy_since}

    @classmethod
    def from_json(cls, data: dict) -> "Queue":
        backfill = data.get("backfill")
        return cls(entries=[Entry.from_json(e) for e in data.get("entries") or [] if isinstance(e, dict)],
                   lease_until=data.get("lease_until"), resting_until=data.get("resting_until"),
                   resting_why=data.get("resting_why"), usage=dict(data.get("usage") or {}),
                   last_run=data.get("last_run"), backfill=backfill if isinstance(backfill, dict) else None,
                   backfill_resting_until=data.get("backfill_resting_until"),
                   backfill_resting_why=data.get("backfill_resting_why"),
                   bundle_threads=int(data.get("bundle_threads") or 0),
                   gemini_busy_until=data.get("gemini_busy_until"),
                   gemini_waiting=int(data.get("gemini_waiting") or 0),
                   gemini_busy_runs=int(data.get("gemini_busy_runs") or 0),
                   gemini_busy_since=data.get("gemini_busy_since"))


def reader_model() -> str:
    """The Gemini model the reading job asks: the one in the job's settings (CREDIBLE_RECS_ON_DEMAND_MODEL; a deploy may
    set it), else config.ON_DEMAND_GEMINI_MODEL. A cheaper reader (Noemi's decision (l) of 19 Oct 2026) is a change of
    that one value, with the daily cap and the timings beside it (config.py)."""
    return (os.environ.get(MODEL_VAR) or "").strip() or ON_DEMAND_GEMINI_MODEL


def reader_client():
    """The Gemini client the reading job asks: the reader's model, at most ON_DEMAND_GEMINI_CALLS_A_MINUTE calls a minute
    (Flash-Lite's free allowance is 15 a minute; 25 Oct 2026), each call waiting at most
    ON_DEMAND_GEMINI_TIMEOUT_SECONDS for its answer and a busy model asked again after ON_DEMAND_GEMINI_BUSY_PAUSES
    (1 Dec 2026: engine.gemini_extract's own 600 seconds and 30, 90 and 240 let a hung call run the job into its
    45-minute limit on 25 Nov). Built where it is used, so no test reaches Google.
    Since 1 Dec 2026 (E10) it also counts its calls in any 60 seconds (per_minute, the same 10): a quick first read
    sends its calls together, up to QUICK_READ_GEMINI_PER_MINUTE a minute (quick_pace), and the calls after it wait
    until the last minute's calls are under 10 again, so the free tier's 15 a minute holds across both."""
    from engine.gemini_extract import GeminiClient

    return GeminiClient(model=reader_model(), min_interval=60 / ON_DEMAND_GEMINI_CALLS_A_MINUTE,
                        per_minute=ON_DEMAND_GEMINI_CALLS_A_MINUTE, timeout=ON_DEMAND_GEMINI_TIMEOUT_SECONDS,
                        busy_pauses=ON_DEMAND_GEMINI_BUSY_PAUSES)


def quick_archive_client(cache_dir: Path | None = None, fetch=None, sleep=time.sleep, clock=None):
    """The archive client of a quick first read (E10, 1 Dec 2026): the reading job's own cache, a call every
    QUICK_READ_ARCHIVE_PACE_SECONDS (the job's normal reads keep the client's 10), and a busy search asked again once
    after QUICK_READ_BUSY_PAUSE_SECONDS instead of the client's RETRY_PAUSE (the visitor is waiting; a search still busy
    is left out, and the normal read asks it again later). Built where it is used, so no test reaches the archive."""
    from engine.arctic_shift import DEFAULT_CACHE_DIR, RETRY_PAUSE, ArcticShiftClient, _http_get

    def pause(seconds: float) -> None:
        sleep(QUICK_READ_BUSY_PAUSE_SECONDS if seconds == RETRY_PAUSE else seconds)

    return ArcticShiftClient(cache_dir=cache_dir or DEFAULT_CACHE_DIR, fetch=fetch or _http_get, clock=clock,
                             sleep=pause, min_interval=QUICK_READ_ARCHIVE_PACE_SECONDS)


class quick_pace:
    """While a quick first read runs (E10): Gemini's calls go together, at most QUICK_READ_GEMINI_PER_MINUTE starting in
    any 60 seconds (the reader's minute counts the calls before them), a busy answer asked again after
    QUICK_READ_GEMINI_BUSY_PAUSES, and the archive client, when it is the job's own, asks every
    QUICK_READ_ARCHIVE_PACE_SECONDS. All are as they were after it, but a per-minute limit a 429 lowered meanwhile
    stays lowered."""

    def __init__(self, archive, gemini):
        self.archive, self.gemini = archive, gemini

    def __enter__(self):
        self.pace = getattr(self.archive, "min_interval", None)
        self.interval, self.minute = self.gemini.min_interval, self.gemini.per_minute
        self.pauses = self.gemini.busy_pauses
        if self.pace is not None:
            self.archive.min_interval = min(self.pace, QUICK_READ_ARCHIVE_PACE_SECONDS)
        self.gemini.min_interval, self.gemini.per_minute = 0, QUICK_READ_GEMINI_PER_MINUTE
        self.gemini.busy_pauses = QUICK_READ_GEMINI_BUSY_PAUSES
        return self

    def __exit__(self, *exc):
        if self.pace is not None:
            self.archive.min_interval = self.pace
        lowered = self.gemini.per_minute if self.gemini.per_minute != QUICK_READ_GEMINI_PER_MINUTE else None
        self.gemini.min_interval, self.gemini.busy_pauses = self.interval, self.pauses
        limits = [limit for limit in (self.minute, lowered) if limit]
        self.gemini.per_minute = min(limits) if limits else None
        return False


def worst_call_seconds() -> float:
    """The longest one call of the reader's can take (1 Dec 2026): its wait for the pace, the busy pauses, and every try
    waiting its whole timeout. A run starts a thread's extraction only while its calls fit its time even so."""
    pauses = ON_DEMAND_GEMINI_BUSY_PAUSES
    return 60 / ON_DEMAND_GEMINI_CALLS_A_MINUTE + sum(pauses) + (1 + len(pauses)) * ON_DEMAND_GEMINI_TIMEOUT_SECONDS


SEARCH_COUNTED_CALLS = 2


def archive_thread_calls() -> int:
    """The most calls a thread's read from the archive makes (engine.arctic_shift.ArcticShiftClient.get_thread): its
    post, its comments, and the comments its tree left collapsed, asked for COLLAPSED_BATCH at a time and at most
    MAX_COLLAPSED of them: 4."""
    from engine.arctic_shift import COLLAPSED_BATCH, MAX_COLLAPSED

    return 2 + -(-MAX_COLLAPSED // COLLAPSED_BATCH)


def worst_archive_seconds(calls: int = 1) -> float:
    """The longest `calls` of the archive client's can take (fix round, 1 Dec 2026): each waits for the client's
    10-second pace, its 60-second timeout, and once busy the client's pause (RETRY_PAUSE) and its timeout again, 160
    seconds. A thread's read is counted at archive_thread_calls (second fix round, 1 Dec 2026: it was counted at two,
    320 seconds, so a read allowed at 2,079 seconds could end past Cloud Run's 45 minutes), and a search, one call, at
    two as before (SEARCH_COUNTED_CALLS: the timeout bounds each wait for an answer's bytes, not the whole answer, so a
    busy archive's answer trickling in can take longer). A read starts no search or thread's read that could end past
    ON_DEMAND_RUN_LIMIT_SECONDS even so."""
    from engine.arctic_shift import RETRY_PAUSE

    pace, timeout = 10.0, 60.0
    return calls * (pace + timeout + RETRY_PAUSE + timeout)


class _ArchiveWithinRun:
    """The archive client for one read, inside the run's time (fix round, 1 Dec 2026): a search or a thread's read that
    could end past ON_DEMAND_RUN_LIMIT_SECONDS at its worst (worst_archive_seconds of its calls: SEARCH_COUNTED_CALLS
    for a search, archive_thread_calls for a thread) is never asked; it fails as a busy archive's does
    (ArcticShiftError, never a timeout, so it is not asked again in halves), and `stopped` says so. Whatever needs no
    call (the 48-hour cache's answers) is the client's own.

    `give_way` (E10, 1 Dec 2026): asked at most every QUICK_READ_LOOK_SECONDS before a call, whether a visitor's quick
    first read waits; when it does, the call fails the same way and `yielded` says so: the read is taken up again after
    the quick read, without counting a try (_read_entry)."""

    def __init__(self, archive, clock, started: float, give_way: Callable[[], bool] | None = None):
        self.archive, self.clock, self.started, self.stopped = archive, clock, started, False
        self.give_way, self.yielded, self._looked = give_way, False, None

    def _within(self, calls: int) -> None:
        from engine.arctic_shift import ArcticShiftError

        if self.yielded:
            raise ArcticShiftError("a visitor's quick read comes first")
        if self.give_way is not None and (self._looked is None
                                          or self.clock() - self._looked >= QUICK_READ_LOOK_SECONDS):
            self._looked = self.clock()
            if self.give_way():
                self.yielded = True
                raise ArcticShiftError("a visitor's quick read comes first")
        if self.clock() - self.started + worst_archive_seconds(calls) > ON_DEMAND_RUN_LIMIT_SECONDS:
            self.stopped = True
            raise ArcticShiftError("the run's time for the archive is up")

    def search_posts(self, *args, **kwargs):
        self._within(SEARCH_COUNTED_CALLS)
        return self.archive.search_posts(*args, **kwargs)

    def get_thread(self, *args, **kwargs):
        self._within(archive_thread_calls())
        return self.archive.get_thread(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self.archive, name)


def products_a_day() -> int:
    """Requests a day's Gemini calls can read: the calls the job may make a day, over the calls one request takes."""
    return max(1, ON_DEMAND_GEMINI_CALLS_A_DAY // ON_DEMAND_CALLS_PER_PRODUCT)


def keeps_visitors_reads(calls: int) -> bool:
    """Whether one more read, at its most calls, leaves the day's Gemini calls (`calls` of them used) room for
    ON_DEMAND_BACKFILL_VISITOR_REQUESTS visitors' reads: a backfill read starts only then (6 Nov 2026), and since 1 Dec
    2026 a re-read of a thin kind too (Entry.more), so neither takes the room of a visitor's kind not read yet."""
    kept = ON_DEMAND_CALLS_PER_PRODUCT * (1 + ON_DEMAND_BACKFILL_VISITOR_REQUESTS)
    return calls + kept <= ON_DEMAND_GEMINI_CALLS_A_DAY


def products_a_month() -> int:
    """Requests a whole month's job time can read (ON_DEMAND_MONTH_SECONDS, at the time one request is told to take)."""
    return max(1, ON_DEMAND_MONTH_SECONDS // (ON_DEMAND_PRODUCT_MINUTES * 60))


def month_places_left(queue: Queue, now: datetime) -> int:
    """Requests the rest of this month's job time can still read."""
    seconds, _ = queue.usage_today(now)
    return max(0, int(ON_DEMAND_MONTH_SECONDS - seconds)) // (ON_DEMAND_PRODUCT_MINUTES * 60)


def capacity_text(place: int, queue: Queue, now: datetime) -> str:
    """What the free allowance covers, for the visitor at `place` in line (25 Oct 2026, Noemi's decision (l) of 19 Oct,
    on Gemini 3.1 Flash-Lite): "about 30 a day" while Gemini's calls decide when the place is reached, "up to 73 a
    month" (39 until the doubling of 6 Nov 2026) once the job's time for the month does. Flash-Lite's 450 calls a day
    could read 30 requests, but the month's job time reads about 73: "30 a day" beside "check back on 1 November" would
    not be true. "Up to" since 6 Nov 2026 (Noemi: "say up to 73"): past visitors' first seconds of the month
    (ON_DEMAND_GUARD_FREE_SECONDS, 50,000 until 30 Nov 2026) the free-tier guard may stop the reading sooner in a busy
    month (engine/free_tier.py).
    "About 15 a day" since 1 Dec 2026 (D5 (a): a read takes up to 30 calls, where it took 15)."""
    # A rest for the free-tier guard (6 Nov 2026) is the month's allowance too: Google's, shared with the site.
    month_limits = (queue.resting_why in ("month", "guard")) if queue.resting(now) \
        else place >= month_places_left(queue, now)
    return f"up to {products_a_month()} a month" if month_limits else f"about {products_a_day()} a day"


def wait_for(place: int, queue: Queue, now: datetime) -> tuple[int | None, datetime | None]:
    """When the request at `place` in line (0: the next one read) is read, from the queue's length and the day's
    capacity (25 Oct 2026; Noemi's decision (l) of 19 Oct): (minutes from now, None) when today's Gemini calls and the month's
    time can still read it, else (None, the time reading reaches it): after a rest, after the day's reset, or on the
    1st of the next month, a day later for each products_a_day() places. Counts and the clock only. A visitor's
    re-read not begun has its own (reread_wait, third fix round, 1 Dec 2026: this one's `kept` counted its day at 5
    places a day, whatever the kinds not read yet ahead of it used)."""
    _, calls = queue.usage_today(now)
    per_day = products_a_day()
    if queue.resting(now):  # no reading until then (Gemini's day, the month's time): the line starts again from it
        return None, _time(queue.resting_until) + timedelta(days=place // per_day)
    month_places = month_places_left(queue, now)
    if place >= month_places:  # the month's reading time runs out before this one
        return None, next_month(now) + timedelta(days=(place - month_places) // per_day)
    today_places = max(0, ON_DEMAND_GEMINI_CALLS_A_DAY - calls) // ON_DEMAND_CALLS_PER_PRODUCT
    if place < today_places:
        return ON_DEMAND_FIRST_MINUTES + ON_DEMAND_EACH_MINUTES * place, None
    return None, next_gemini_reset(now) + timedelta(days=(place - today_places) // per_day)


def reread_wait(queue: Queue, key: str, now: datetime) -> tuple[int | None, datetime | None, bool]:
    """When a visitor's re-read not begun (Entry.more) is read, at the rate that will really happen (third fix round,
    1 Dec 2026, the review's findings 11, 12, 15 and 22; the coordinator's call). Every kind not read yet waiting goes
    first, as many a day as the day's Gemini calls read; then the re-reads ahead of it and itself, one at a time, each
    only while the day's calls leave room for ON_DEMAND_BACKFILL_VISITOR_REQUESTS visitors' reads (keeps_visitors_reads)
    and within backfill's share, which pays for it (backfill_stop: the month's time, the share and its pace, the next
    month's share once they are past). The queue's rest, backfill's and Gemini's after a busy spell delay it.

    (minutes from now, None, False) when nothing delays it and it is read before the day's calls run out, counted as
    wait_for counts them; else (None, when its reading starts, whether its visitor may be told the free reading
    allowance is used up for now: it is so now, the day's Gemini calls left can't read one more request, the month's
    time is spent, the queue rests for either or for the free-tier guard, or backfill rests or stops for its share, its
    pace, the month or the guard). Never so when the day's calls are only held for visitors' reads, nor for the line
    ahead of it or a busy Gemini. Counts and the clock only."""
    usage = Queue(usage=dict(queue.usage)).usage_now(now)
    seconds, backfill = float(usage.get("seconds", 0.0)), float(usage.get("backfill_seconds", 0.0))
    calls = int(usage.get("gemini_calls", 0))
    one, longest, each = ON_DEMAND_PRODUCT_MINUTES * 60, ON_DEMAND_LEASE_MINUTES * 60, ON_DEMAND_CALLS_PER_PRODUCT
    share = backfill_share(queue, now)
    first, after = month_start(now), next_month(now)
    rereads = [entry.key for entry in queue.visitors_waiting() if entry.more]
    order = [False] * len(queue.unread_waiting()) + [True] * (rereads.index(key) if key in rereads else 0)
    stop = backfill_stop(queue, now)
    used_up = (calls + each > ON_DEMAND_GEMINI_CALLS_A_DAY
               or (stop is not None and stop[0] in ("month", "share", "pace"))
               or (queue.resting(now) and queue.resting_why in ("gemini", "month", "guard"))
               or (queue.backfill_resting(now) and queue.backfill_resting_why in ("month", "share", "pace", "guard")))
    at, delayed = now, False
    if queue.resting(now):
        at, delayed = _time(queue.resting_until), True
    rests = [_time(queue.backfill_resting_until) if queue.backfill_resting(now) else None,
             _time(queue.gemini_busy_until) if queue.gemini_busy(now) else None]
    again_from = max([at, *[until for until in rests if until is not None]])
    day_ends = next_gemini_reset(at)
    if gemini_day(at) != gemini_day(now):
        calls = 0
    for place, again in enumerate([*order, True]):  # the requests read before it, then itself
        for _ in range(400):  # when this one can start: a month's time and share always come back
            if at >= after:  # a new month: its time and backfill's share start again
                kept = min(ON_DEMAND_MONTH_SECONDS, ON_DEMAND_RESERVATION_TIMES * (seconds - backfill))
                share = ON_DEMAND_MONTH_SECONDS - max(ON_DEMAND_GUARD_FREE_SECONDS, kept)
                seconds = backfill = 0.0
                first, after = month_start(at), next_month(at)
            if at >= day_ends:  # Gemini's day turned: its calls start again
                calls, day_ends = 0, next_gemini_reset(at)
            if again and at < again_from:
                at, delayed = again_from, True
            elif calls + each > ON_DEMAND_GEMINI_CALLS_A_DAY or (again and not keeps_visitors_reads(calls)):
                at, delayed = day_ends, True
            elif seconds + one > ON_DEMAND_MONTH_SECONDS or (again and backfill + longest > share):
                at, delayed = after, True
            elif again and backfill + one > share * ((at - first) / (after - first)):
                paced = first + timedelta(days=(after - first).days * (backfill + one) / share)
                at, delayed = max(at, paced) + timedelta(seconds=1), True
            else:
                break
        if place == len(order):  # itself: it starts at `at`
            if not delayed:
                return ON_DEMAND_FIRST_MINUTES + ON_DEMAND_EACH_MINUTES * place, None, False
            return None, at, used_up
        calls, seconds = calls + each, seconds + one
        backfill += one if again else 0.0
        at += timedelta(minutes=ON_DEMAND_EACH_MINUTES)
    return None, at, used_up  # never reached: the last of the line is itself


def reading_begun(queue: Queue, entry: Entry, now: datetime) -> bool:
    """Whether a waiting request's reading has begun (third fix round, 1 Dec 2026): its threads were read from the
    archive and wait for Gemini, or the run holding the queue began it (as backfill_in_progress counts one)."""
    if entry.read_at is not None:
        return True
    started = _time(entry.started_at)
    if started is None or not queue.leased(now):
        return False
    return started >= _time(queue.lease_until) - timedelta(minutes=ON_DEMAND_LEASE_MINUTES)


def retry_minutes(entry: Entry, now: datetime) -> int:
    """For a request waiting for its next try (4 Nov 2026: a round of searches cut short by a busy archive, or an
    archive that couldn't be searched, is tried again ON_DEMAND_RETRY_MINUTES after the last try, and the job reads
    others first until then): the minutes until that try is due and read, the first in line's wait counted from it.
    0 for one not waiting for a try."""
    if not entry.tried_lately(now):
        return 0
    due = _time(entry.tried_at) + timedelta(minutes=ON_DEMAND_RETRY_MINUTES)
    return math.ceil((due - now).total_seconds() / 60) + ON_DEMAND_FIRST_MINUTES


def threads_are_old(product_type: str, newest: datetime | None, now: datetime) -> bool:
    """Whether a fast-moving type's newest thread about it is older than ON_DEMAND_OLD_YEARS (25 Oct 2026; the years are
    PROPOSED, the message's wording is approved):
    a library of 2019 laptop threads recommends laptops nobody sells. A type that isn't fast-moving, or has no thread
    at all (the thin library's bar catches that), is never old."""
    if product_type not in FAST_MOVING_TYPES or newest is None:
        return False
    return newest < _years_before(now, ON_DEMAND_OLD_YEARS)


def answer_is_thin(result) -> bool:
    """Whether an answer (engine.pipeline's PipelineResult) is short of picks in a way more threads mend (1 Dec 2026):
    fewer than 3 picks (its `answer`'s needs_more_threads), unless the live check dropped some of its comments because
    Reddit couldn't be read just then (third fix round, 1 Dec 2026, the review's finding 27: an outage left a kind at
    10 threads with 1 pick, and a paid read started though its threads were there; the next ask, once Reddit reads
    again, still finds a kind that is really thin). Comments deleted or edited on Reddit ("gone", "changed") are gone
    from the kind, so they don't stop it."""
    short = bool(getattr(getattr(result, "answer", None), "needs_more_threads", False))
    return short and not (getattr(result, "live_dropped", None) or {}).get("unknown")


def spared_for_unread_comments(result, now: datetime, min_threads: int = ON_DEMAND_MIN_THREADS) -> bool:
    """Whether an answer is spared a reading only because the live check couldn't read some of its comments
    (answer_is_thin): short of picks, under ON_DEMAND_THIN_MOST_THREADS, and not read for another reason
    (wants_reading). Such an answer isn't remembered (FX2, 1 Dec 2026, review 1201b: it was kept up to
    ANSWER_KEEP_HOURS, so the next asks never came back to decide again once Reddit read), and its kind is judged again
    at the next ask.
    Not bounded yet: a comment Reddit's embed page never reads (a lasting 403 or 404) spares its kind for ever. The
    bound, a comment unknown for 48 hours counting as gone, needs engine/live_check.py to keep when it first found a
    comment unreadable (WS-1's, at the merge)."""
    query = result.query
    if query.status != "ok" or not query.product_type or wants_reading(result, now, min_threads):
        return False
    short = bool(getattr(getattr(result, "answer", None), "needs_more_threads", False))
    unknown = (getattr(result, "live_dropped", None) or {}).get("unknown")
    return short and bool(unknown) and threads_counted(result)[0] < ON_DEMAND_THIN_MOST_THREADS


def threads_counted(result) -> tuple[int, list[str] | None]:
    """The threads the thin rule counts, and their ids (finding 23, the merge of 5 Dec 2026): for a request that names
    wishes the wished product's own (PipelineResult.wished_threads_available: "leather wallet" is judged by its
    leather-wallet threads), for any other the kind's ("wallet" by every wallet's). A result made before the field
    existed counts the kind's."""
    if getattr(result.query, "wishes", None) and hasattr(result, "wished_threads_available"):
        return result.wished_threads_available, getattr(result, "wished_thread_ids", None)
    return result.own_threads_available, getattr(result, "own_thread_ids", None)


def wants_reading(result, now: datetime, min_threads: int = ON_DEMAND_MIN_THREADS) -> bool:
    """Whether on-demand reading reads for an answer, the site's rule (SiteReader.after_answer) that eval/everyday.py
    counts too (third fix round, 1 Dec 2026, the review's finding 18): module 1 understood its kind, and the kind holds
    fewer than `min_threads` threads, its newest is old (threads_are_old), or the answer is thin (answer_is_thin) while
    the kind holds fewer than ON_DEMAND_THIN_MOST_THREADS, or whatever it holds when the request names wishes (E5, 1 Dec
    2026: the kind's threads say little of the wished product's). For a request that names wishes the threads counted
    are the wished product's own (threads_counted, finding 23). Whether it is then queued depends on the queue: a
    kind read lately waits out its hold, a full line takes no one more."""
    query = result.query
    if query.status != "ok" or not query.product_type:
        return False
    own, _ = threads_counted(result)  # the wished product's own when it names wishes (finding 23)
    if own < min_threads or threads_are_old(query.product_type, result.newest_own_thread, now):
        return True
    return answer_is_thin(result) and (own < ON_DEMAND_THIN_MOST_THREADS or bool(getattr(query, "wishes", None)))


def gemini_day(now: datetime):
    """Gemini's day (its free allowance resets at midnight Pacific time; GEMINI_RESET_HOUR_UTC is never before it)."""
    return (now - timedelta(hours=GEMINI_RESET_HOUR_UTC)).date()


def next_gemini_reset(now: datetime) -> datetime:
    """When Gemini's free allowance is surely back: the next GEMINI_RESET_HOUR_UTC o'clock UTC."""
    reset = now.replace(hour=GEMINI_RESET_HOUR_UTC, minute=0, second=0, microsecond=0)
    return reset if reset > now else reset + timedelta(days=1)


# --- Backfill: products nobody asked for, read when nobody waits (6 Nov 2026) ---
#
# Noemi, 5 Nov 2026: "You can double (do it with random products if people don't research any), but make sure my claude
# usage for this week and in general stays under control". The daily pre-check lists the products whose answers are thin
# (fewer than 3 picks) in the queue (precheck_backfill); when no request waits, the site's keep-warm ping (hourly at most)
# or the pre-check queues one of them (backfill_due), in an order seeded by the day they were listed, never one read in
# the last ON_DEMAND_READ_AGAIN_DAYS; and the job reads it as it reads a visitor's (Arctic Shift, Gemini's free
# allowance, every quote checked word for word), only after every visitor's request, and only within backfill's own
# limits (backfill_stop) and the free-tier guard's yes (engine/free_tier.py). No Claude at run time, no Bright Data, no
# Cloud Scheduler job of its own.
#
# 1 Dec 2026 (the 80/20 round, WS-3, PLAN 2.2): backfill gets most of the month (the month less visitors' reservation,
# which is twice what they read the month before, at least ON_DEMAND_GUARD_FREE_SECONDS; visitors' own reads still ask
# the guard past the month's first ON_DEMAND_GUARD_FREE_SECONDS, fix round, 1 Dec 2026), reads up to 8 threads within
# 30 calls like a visitor's read (D5 (a)), gets one more try when a busy archive cuts its round short, and reads in a
# new order: the kinds visitors asked about still under 8 threads, then the everyday 300's thin kinds
# (engine/data/backfill_priority.json), then the daily plan's thin list. The same day (Noemi: "yes on the 8 plus threads
# (even more if possible)"), the kinds visitors asked about follow the site's rule for thin answers: after those under 8
# threads, those the daily pre-check still finds thin are read again while under ON_DEMAND_THIN_MOST_THREADS, before the
# everyday 300's, and a kind it finds thin is read again ON_DEMAND_THIN_AGAIN_DAYS after a reading that added threads.

# A visitor's product as wished is backfilled as that product (the review of 5 Dec 2026, finding 3): its department,
# wishes and whether its kind is made from the request's own words (E5) go with it, so a "leather watch strap" is
# never read as a plain watch strap, and a leather wallet and a wallet are two products, as finding 23 has them.
_BACKFILL_FIELDS = ("key", "category", "product_type", "subreddits", "needs", "ingredient_led", "had", "department",
                    "wishes", "open_kind")


def _as_backfill(entry: Entry) -> Entry:
    """A fresh waiting backfill entry for the same product and need words."""
    return Entry(key=entry.key, category=entry.category, product_type=entry.product_type,
                 subreddits=list(entry.subreddits), needs=list(entry.needs), ingredient_led=entry.ingredient_led,
                 had=entry.had, backfill=True, department=entry.department, wishes=list(entry.wishes),
                 open_kind=entry.open_kind)


def visitors_reservation(queue: Queue, now: datetime) -> float:
    """Visitors' seconds this month that backfill keeps for them (1 Dec 2026): ON_DEMAND_RESERVATION_TIMES what they
    read the month before, never less than ON_DEMAND_GUARD_FREE_SECONDS nor more than the month. Backfill's share is the
    month less this (backfill_share), and backfill asks the guard with what is left of it kept aside. Fixed for the
    month (the queue keeps last month's count when its month turns, Queue.usage_now): counted from this month too, it
    would grow as fast as visitors read. It never spares visitors' own reads the guard: past the month's first
    ON_DEMAND_GUARD_FREE_SECONDS they ask it, whatever this is (fix round, 1 Dec 2026: a reservation grown to the whole
    month after a busy one had let visitors read a whole month without it)."""
    usage = Queue(usage=dict(queue.usage)).usage_now(now)
    twice = ON_DEMAND_RESERVATION_TIMES * _number(usage.get("visitors_before"))
    return float(max(ON_DEMAND_GUARD_FREE_SECONDS, min(ON_DEMAND_MONTH_SECONDS, twice)))


def backfill_share(queue: Queue, now: datetime) -> float:
    """Backfill's seconds this month at most: the month less visitors' reservation (ON_DEMAND_BACKFILL_SECONDS, 77,000,
    at the least reservation; half the month until 1 Dec 2026)."""
    return ON_DEMAND_MONTH_SECONDS - visitors_reservation(queue, now)


def priority_candidates() -> list[Entry]:
    """The everyday 300's thin kinds (engine/data/backfill_priority.json: kind names and need words only, the most asked
    first), as waiting backfill entries; [] when the file can't be read. Each kind is read as module 1's rules read its
    name (no open model: the same on the site, the job and the pre-check)."""
    return [_as_backfill(entry) for entry in _priority_entries()]


@functools.cache
def _priority_entries() -> tuple[Entry, ...]:
    """The priority list's entries, read once (tests clear it with _priority_entries.cache_clear())."""
    from engine.query import parse_query

    try:
        kinds = json.loads(PRIORITY_PATH.read_text(encoding="utf-8"))["kinds"]
    except (OSError, ValueError, KeyError, TypeError):
        return ()
    out = []
    for item in kinds:
        try:
            query = parse_query(str(item["kind"]), model=None)
            needs = [str(word) for word in item.get("needs") or []][:ON_DEMAND_NEED_WORDS]
        except (KeyError, TypeError, AttributeError, ValueError):
            continue
        if query.status != "ok" or not query.product_type:
            continue
        out.append(Entry(key=key_of(query.category, query.product_type, needs), category=query.category,
                         product_type=query.product_type, subreddits=list(query.subreddits), needs=needs,
                         ingredient_led=query.ingredient_led, backfill=True))
    return tuple(out)


def backfill_candidates(queue: Queue) -> list[Entry]:
    """The thin products the daily pre-check listed, as waiting backfill entries."""
    out = []
    for data in (queue.backfill or {}).get("candidates") or []:
        try:
            out.append(_as_backfill(Entry.from_json(data)))
        except (TypeError, ValueError, AttributeError):
            continue  # a candidate that can't be read is left out
    return out


def backfill_order(entries: list[Entry], day: str) -> list[Entry]:
    """The candidates in a random order seeded by the day (the same all that day, whatever order they came in)."""
    ordered = sorted(entries, key=lambda entry: entry.key)
    random.Random(f"backfill {day}").shuffle(ordered)
    return ordered


def backfill_stop(queue: Queue, now: datetime, run_seconds: float = 0.0, run_backfill: float = 0.0,
                  bundle_threads: int | None = None, calls: int | None = None) -> tuple[str, datetime] | None:
    """Why one more backfill read can't start now, and until when; None when it can. Each read is counted at the time
    a request is told to take (ON_DEMAND_PRODUCT_MINUTES). `run_seconds` and `run_backfill`: the running job's seconds
    and its backfill seconds not counted in the queue yet; `bundle_threads`: the bundle's count, when the job has it;
    `calls`: the day's Gemini calls spent and those its threads waiting for Gemini will take, when the job has them
    (third fix round, 1 Dec 2026: counted spent only, reads begun while Gemini rested took the calls kept for visitors).
    - "month": the month's reading time would run out;
    - "share": backfill's share of the month could be passed (backfill_share: the month less visitors' reservation;
      "half" until 1 Dec 2026, when it was half the month): the next read counted at the most one run can take (its
      lease, ON_DEMAND_LEASE_MINUTES, outlasts its 45-minute task timeout), not its told 21 minutes, so a slow last read
      never eats into visitors' reservation (fix round, 6 Nov 2026);
    - "pace": backfill would pass its share of the days gone (paced evenly through the month);
    - "gemini": the day's Gemini calls would leave less than ON_DEMAND_BACKFILL_VISITOR_REQUESTS visitors' requests;
    - "bundle": the bundle holds ON_DEMAND_BACKFILL_BUNDLE_THREADS threads or more not baked in yet."""
    usage = Queue(usage=dict(queue.usage)).usage_now(now)
    seconds = float(usage.get("seconds", 0.0)) + run_seconds
    backfill = float(usage.get("backfill_seconds", 0.0)) + run_backfill
    one, longest = ON_DEMAND_PRODUCT_MINUTES * 60, ON_DEMAND_LEASE_MINUTES * 60
    first, after = month_start(now), next_month(now)  # Google's billing month, from 08:00 UTC on the 1st
    share = backfill_share(queue, now)
    if seconds + one > ON_DEMAND_MONTH_SECONDS:
        return "month", after
    if backfill + longest > share:
        return "share", after
    if backfill + one > share * ((now - first) / (after - first)):
        return "pace", first + timedelta(days=(after - first).days * (backfill + one) / share)
    if not keeps_visitors_reads(int(usage.get("gemini_calls", 0)) if calls is None else calls):
        return "gemini", next_gemini_reset(now)
    if (queue.bundle_threads if bundle_threads is None else bundle_threads) >= ON_DEMAND_BACKFILL_BUNDLE_THREADS:
        return "bundle", now + timedelta(days=1)
    return None


def place_for(queue: Queue, more: bool, now: datetime) -> bool:
    """Whether a new visitor's request has a place in line, making one when it can (third fix round, 1 Dec 2026, the
    coordinator's call: at most ON_DEMAND_MAX_WAITING visitors' requests wait in all, kinds not read yet first; the
    review found 40 waiting, 20 re-reads and 20 kinds not read yet, against the bundle's room for 20 reads and the
    told waits). A re-read (`more`) joins only while a place is free; a kind not read yet takes the place of the
    newest re-read not begun, which makes way (Queue.make_way), while fewer than ON_DEMAND_MAX_WAITING kinds not read
    yet wait. A queue written with more waiting comes back to ON_DEMAND_MAX_WAITING so."""
    if more:
        return len(queue.visitors_waiting()) < ON_DEMAND_MAX_WAITING
    if len(queue.unread_waiting()) >= ON_DEMAND_MAX_WAITING:
        return False
    while len(queue.visitors_waiting()) >= ON_DEMAND_MAX_WAITING:
        # Only one never touched frees its place now: one a run touched is marked read and holds it until its threads
        # are in (Queue.make_way, FX2).
        way = [e for e in queue.rereads_not_begun(now) if not e.tries and e.started_at is None and not quick_touched(e)]
        if not way:
            return False
        queue.make_way(way[-1], now)
    return True


def rereads_may_start(queue: Queue, now: datetime) -> bool:
    """Whether a visitor's re-read (Entry.more) may start now (third fix round, 1 Dec 2026, the coordinator's call:
    re-reads are paid from backfill's share, as DEPLOY.md says): backfill doesn't rest, and its limits leave room
    (backfill_stop: the month, its share and pace, the day's Gemini calls kept for visitors' reads, its bundle line).
    The free-tier guard is the job's to ask (_reread_may_start). Nor while Gemini rests after a busy spell (the review's
    findings 2, 7 and 9): the day's calls don't grow then, so every re-read waiting passed at the same count, and
    their threads took the calls kept for visitors' reads after the rest."""
    return not queue.gemini_busy(now) and not queue.backfill_resting(now) and backfill_stop(queue, now) is None


def backfill_due(queue: Queue, now: datetime) -> Entry | None:
    """The backfill entry to queue now, or None: nothing waits, reading and backfill don't rest, backfill has room
    (backfill_stop), and a product hasn't been read (or queued) in the last ON_DEMAND_READ_AGAIN_DAYS: the first such in
    backfill's order (1 Dec 2026, WS-3): the kinds visitors asked about with fewer than ON_DEMAND_READ_THREADS threads
    (fewest first), then those the daily pre-check still finds thin with fewer than ON_DEMAND_THIN_MOST_THREADS (fewest
    first, re-reads: visitors_thin_kinds), then the everyday 300's thin kinds (priority_candidates) with fewer than
    ON_DEMAND_READ_THREADS, each starting from the threads it already has (priority_had: its records, or the pre-check's
    count of the library's, fix round, 1 Dec 2026), then the daily plan's thin list in the day's order, as before. A
    kind the pre-check finds thin may be read again ON_DEMAND_THIN_AGAIN_DAYS after a reading that added threads
    (type_taken). The queue is left as it is."""
    if queue.waiting() or queue.resting(now) or queue.backfill_resting(now) or backfill_stop(queue, now) is not None:
        return None
    day = str((queue.backfill or {}).get("day") or now.date().isoformat())
    listed = backfill_candidates(queue)
    priority = []
    for entry in priority_candidates():
        entry.had = priority_had(entry, queue, listed)
        if entry.had < ON_DEMAND_READ_THREADS:
            priority.append(entry)
    for entry in [*visitors_thin_kinds(queue, listed), *priority, *backfill_order(listed, day)]:
        if type_taken(queue, entry, now):
            continue
        return entry
    return None


def priority_had(entry: Entry, queue: Queue, listed: list[Entry] | None = None) -> int:
    """The threads a priority kind already has (fix round, 1 Dec 2026; it was queued with 0): the most of what the
    queue's records show (threads_shown) and the library's own threads about the kind as the daily pre-check counted
    them, when its plan found the kind thin (the candidates' "had", PipelineResult.own_threads_available)."""
    kind = (entry.category, entry.product_type)
    counted = [other.had for other in (backfill_candidates(queue) if listed is None else listed)
               if (other.category, other.product_type) == kind]
    return max([threads_shown(queue).get(kind, 0), *counted])


def threads_shown(queue: Queue) -> dict[tuple[str, str], int]:
    """Each kind's threads as the queue's records show them (category, product type -> the most any of its entries
    shows: the library's threads about it when it was queued and what its reading added). Counts only."""
    shown: dict[tuple[str, str], int] = {}
    for entry in queue.entries:
        if entry.status == "done":
            kind = (entry.category, entry.product_type)
            shown[kind] = max(shown.get(kind, 0), entry.had + entry.found)
    return shown


def visitors_thin_kinds(queue: Queue, listed: list[Entry] | None = None) -> list[Entry]:
    """The kinds visitors asked about that backfill reads, each as a backfill of its best-read request (its key and need
    words) counting the threads it has so far (the most of what its records show and the daily pre-check's count of
    the library's, when it finds the kind thin: `listed`, its list, the queue's by default): first those with fewer than
    ON_DEMAND_READ_THREADS, fewest first; then (1 Dec 2026, Noemi's "even more if possible") those the pre-check still
    finds thin with fewer than ON_DEMAND_THIN_MOST_THREADS, fewest first, as re-reads (Entry.more). A kind the
    pre-check finds thin is marked so (Entry.thin): backfill may read it again ON_DEMAND_THIN_AGAIN_DAYS after a reading
    that added threads (type_taken), as the site queues a visitor's thin answer. A product as wished is a kind of its own
    (the review of 5 Dec 2026, finding 3: a leather wallet and a wallet, as finding 23 counts them)."""
    counted: dict[tuple[str, str, tuple[str, ...]], int] = {}
    for other in backfill_candidates(queue) if listed is None else listed:
        kind = (other.category, other.product_type, tuple(other.wishes))
        counted[kind] = max(counted.get(kind, 0), other.had)
    best: dict[tuple[str, str, tuple[str, ...]], Entry] = {}
    for entry in queue.entries:
        if entry.status != "done" or not entry.visitors():
            continue
        kind = (entry.category, entry.product_type, tuple(entry.wishes))
        if kind not in best or entry.had + entry.found > best[kind].had + best[kind].found:
            best[kind] = entry
    under, more = [], []
    for kind, entry in best.items():
        again = _as_backfill(entry)
        again.had, again.thin = max(entry.had + entry.found, counted.get(kind, 0)), kind in counted
        if again.had < ON_DEMAND_READ_THREADS:
            under.append(again)
        elif again.thin and again.had < ON_DEMAND_THIN_MOST_THREADS:
            again.more = True
            more.append(again)
    return sorted(under, key=lambda e: e.had) + sorted(more, key=lambda e: e.had)


def type_taken(queue: Queue, entry: Entry, now: datetime) -> bool:
    """Whether another entry for the same product type (whatever its need words; the same request read before
    included) waits, or was read in the last ON_DEMAND_READ_AGAIN_DAYS, or its readings failed lately
    (Entry.backfill_rests): backfill leaves that type alone. For a visitors' kind the daily pre-check finds thin
    (Entry.thin, visitors_thin_kinds: 1 Dec 2026), a reading that added threads holds it ON_DEMAND_THIN_AGAIN_DAYS
    (Entry.thin_due), as the site holds a visitor's thin answer. Another product as wished of the type is another
    product (finding 23, the merge of 5 Dec 2026): its readings hold none of this one's."""
    def lately(other: Entry) -> bool:
        return not (other.thin_due(now) if entry.thin else other.due_again(now))

    return any(other is not entry and other.category == entry.category
               and other.product_type == entry.product_type and other.wishes == entry.wishes  # finding 23 (5 Dec 2026)
               and (other.status == "waiting" or lately(other) or other.backfill_rests(now))
               for other in queue.entries)


def backfill_in_progress(queue: Queue, now: datetime, rereads: bool = False) -> bool:
    """Whether the run holding the queue has begun a backfill read, or with `rereads` a backfill read or a visitor's
    re-read (Entry.more, 1 Dec 2026): it counts in a visitor's told wait, up to one request's minutes, when their line
    doesn't count it."""
    if not queue.leased(now):
        return False
    began = _time(queue.lease_until) - timedelta(minutes=ON_DEMAND_LEASE_MINUTES)  # when this run took the queue
    for entry in queue.waiting():
        started = _time(entry.started_at)
        if (entry.backfill or (rereads and entry.more)) and started is not None and started >= began:
            return True
    return False


def kind_read_lately(queue: Queue, entry: Entry, now: datetime) -> bool:
    """Whether another request for the same kind (other need words) waits, or was read inside a thin answer's wait
    (Entry.thin_due): a re-read (Entry.more) isn't queued then (1 Dec 2026), so two readings of a kind are
    ON_DEMAND_THIN_AGAIN_DAYS apart at least, and ON_DEMAND_READ_AGAIN_DAYS after one that added nothing. The same kind
    is the same product as wished too (finding 23, the merge of 5 Dec 2026): a plain wallet's reading never holds a
    leather wallet's, whose threads it doesn't count."""
    return any(other.key != entry.key and (other.category, other.product_type) == (entry.category, entry.product_type)
               and other.wishes == entry.wishes
               and (other.status == "waiting" or not other.thin_due(now)) for other in queue.entries)


def precheck_backfill(environ, entries: list[Entry], now: datetime, bucket: Bucket | None = None) -> Entry | None:
    """For the daily pre-check, with CREDIBLE_RECS_ON_DEMAND_BUCKET set: lists the thin products it found in the queue
    (one entry per product type, at most ON_DEMAND_BACKFILL_CANDIDATES), and queues one when it is due (backfill_due);
    the site's keep-warm ping starts the job. The entry queued, or None. `bucket` can be a fake (the tests). The kinds
    visitors asked about (an entry of theirs in the queue) are listed first, in the plan's order, then the rest, before
    the list is cut (finding 24, the merge of 5 Dec 2026: cut in module 1's order, a visitors' kind past the 200th was
    never found thin, so never re-read, and every kind E5 made came last)."""
    name = (environ.get(BUCKET_VAR) or "").strip()
    if not name:
        return None
    listed: dict[tuple[str, str, tuple[str, ...]], Entry] = {}
    for entry in entries:  # a product as wished is listed as a kind of its own (the review of 5 Dec 2026, finding 3)
        listed.setdefault((entry.category, entry.product_type, tuple(entry.wishes)), entry)
    queued: dict = {}

    def edit(queue: Queue):
        asked = {(entry.category, entry.product_type) for entry in queue.entries if entry.visitors()}
        first = sorted(listed.values(), key=lambda entry: (entry.category, entry.product_type) not in asked)  # stable
        candidates = [{name_: getattr(_as_backfill(entry), name_) for name_ in _BACKFILL_FIELDS}
                      for entry in first[:ON_DEMAND_BACKFILL_CANDIDATES]]
        queue.backfill = {"day": now.date().isoformat(), "candidates": candidates}
        entry = backfill_due(queue, now)
        queued["entry"] = None if entry is None else queue.add(entry)

    if QueueStore(bucket or Bucket(name, prefix=PREFIX)).change(edit) is None:
        print(f"The thin products couldn't be listed in {name}: backfill reads from the last list.", file=sys.stderr,
              flush=True)
        return None
    return queued.get("entry")


# --- The bundle: the threads read on demand, with their extractions ---

@dataclass
class Item:
    """One thread read on demand, as the bundle holds it: its file's text as the library saves it (slimmed or whole),
    and its extraction file's text, None while it waits for Gemini."""

    thread: str
    extraction: str | None
    entry: str  # the key of the request it was read for
    product_type: str
    added_at: str  # when it was read from the archive (UTC)
    tries: int = 0  # extractions that failed (not for the daily limit, nor a busy Gemini)
    slimmed: bool = False
    # Runs whose try at it met a busy Gemini, or one that didn't answer in time (fix round, 1 Dec 2026): none of its
    # tries, but it is let go at ON_DEMAND_GEMINI_BUSY_RUNS, and waits behind threads Gemini has been busy at less.
    busy: int = 0

    def as_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict) -> "Item":
        known = {f.name for f in fields(cls)}
        return cls(**{name: value for name, value in data.items() if name in known})


@dataclass
class Bundle:
    threads: dict[str, Item] = field(default_factory=dict)  # thread id -> its item

    def extracted(self, product_type: str | None = None) -> list[str]:
        return [tid for tid, item in self.threads.items() if item.extraction is not None
                and (product_type is None or item.product_type == product_type)]

    def as_json(self) -> dict:
        return {"version": 1, "threads": {tid: item.as_json() for tid, item in self.threads.items()}}

    @classmethod
    def from_json(cls, data: dict) -> "Bundle":
        return cls(threads={str(tid): Item.from_json(item) for tid, item in (data.get("threads") or {}).items()
                            if isinstance(item, dict)})


# --- Taking a bundle in one item at a time (5 Nov 2026, the review of the site-memory branch) ---
#
# json.loads on the whole bundle holds the file, its text decoded (2 to 4 bytes a letter once a curly quote or an emoji is
# in it) and every string parsed out of it, all at once: about 7.8 times the file for a moment, which the review measured
# as +414 MiB for the largest bundle (52.8 MB) on a site that has 2 GiB. The site needs one thread at a time. So it finds
# where each item lies in the file (a scan of the file's brackets and strings, with nothing parsed) and parses one item at
# a time. What it writes is what it always wrote, in the same order.

_SPACE = re.compile(rb"[ \t\n\r]*")
_PLAIN = re.compile(rb'[^ \t\n\r"{}\[\]:,]+')
_STRING_REST = re.compile(rb'[^"\\]*(?:\\.[^"\\]*)*"', re.S)  # what follows a string's opening quote, up to its closing one


def _tokens(data: bytes) -> Iterator[tuple[str, int, int]]:
    """The file's tokens as (kind, start, end): "s" a string, "v" any other value (a number, true, false, null), or the
    bracket, colon or comma itself. Nothing in them is parsed."""
    position, size = 0, len(data)
    while True:
        position = _SPACE.match(data, position).end()
        if position >= size:
            return
        first = data[position]
        if first == 0x22:  # a quote: a string, to its closing quote
            found = _STRING_REST.match(data, position + 1)
            if found is None:
                raise ValueError("a string in the bundle is never closed")
            yield "s", position, found.end()
            position = found.end()
        elif first in b"{}[]:,":
            yield chr(first), position, position + 1
            position += 1
        else:
            found = _PLAIN.match(data, position)
            yield "v", position, found.end()
            position = found.end()


def _next(tokens: Iterator[tuple[str, int, int]]) -> tuple[str, int, int]:
    try:
        return next(tokens)
    except StopIteration:
        raise ValueError("the bundle ends too early") from None


def _skip_value(tokens: Iterator[tuple[str, int, int]], first: tuple[str, int, int]) -> int:
    """Reads past the value that begins with the token `first`: where it ends."""
    kind, _, end = first
    if kind not in "{[":
        if kind in "}]:,":
            raise ValueError("a value is missing in the bundle")
        return end
    closing = ["}" if kind == "{" else "]"]
    for kind, _, end in tokens:
        if kind in "{[":
            closing.append("}" if kind == "{" else "]")
        elif kind in "}]":
            if kind != closing.pop():
                raise ValueError("the brackets of the bundle don't match")
            if not closing:
                return end
    raise ValueError("a bracket of the bundle is never closed")


def _members(data: bytes, tokens: Iterator[tuple[str, int, int]]) -> Iterator[tuple[str, tuple[str, int, int]]]:
    """The members of an object whose opening bracket was just read, as (name, the first token of its value). The caller
    reads each value from `tokens` (skips it or goes into it) before asking for the next member."""
    kind, start, end = _next(tokens)
    while kind != "}":
        if kind != "s":
            raise ValueError("a name is missing in the bundle")
        name = json.loads(data[start:end])
        if _next(tokens)[0] != ":":
            raise ValueError("a colon is missing in the bundle")
        yield name, _next(tokens)
        kind, start, end = _next(tokens)
        if kind == ",":
            kind, start, end = _next(tokens)
            if kind == "}":
                raise ValueError("a comma too many in the bundle")
        elif kind != "}":
            raise ValueError("a comma is missing in the bundle")


def bundle_spans(data: bytes) -> dict[str, tuple[int, int]]:
    """Where each thread's item lies in the bundle's file, by thread id: (start, end) of its JSON text. A thread named
    twice is its last copy, as in a parse. The file's whole shape is checked on the way, apart from the inside of the
    items (bundle_items parses those)."""
    tokens = _tokens(data)
    if _next(tokens)[0] != "{":
        raise ValueError("a bundle is an object")
    spans: dict[str, tuple[int, int]] = {}
    for name, first in _members(data, tokens):
        if name == "threads" and first[0] == "{":
            spans = {}  # the last "threads" of the file is the one that counts, as in a parse
            for tid, item in _members(data, tokens):
                spans[tid] = (item[1], _skip_value(tokens, item))
            continue
        value = json.loads(data[first[1]:_skip_value(tokens, first)])  # a value in the file is read whole, a small one
        if name == "threads":
            spans = {}
            if value:
                raise ValueError("the threads of a bundle are an object")
    if next(tokens, None) is not None:
        raise ValueError("there is more after the bundle")
    return spans


def bundle_items(data: bytes) -> Iterator[tuple[str, Item]]:
    """The bundle's items one at a time, in the order of their thread ids: what
    sorted(Bundle.from_json(json.loads(data)).threads.items()) holds, with one item parsed at a time. What makes a
    parse of the whole fail makes this fail too (a ValueError, TypeError or AttributeError), with one difference: a thread
    named twice is its last copy, and only that copy is parsed, so a broken earlier copy that a later one overrides is
    accepted here where json.loads of the whole file refuses it. That is harmless, since the reading job writes the bundle
    with json.dumps of a dict, which never names a thread twice. Nothing but a thread's item that is a plain object is
    taken (an item of another shape is left out, as Bundle.from_json does)."""
    spans = bundle_spans(data)
    for tid in sorted(spans):
        start, end = spans[tid]
        item = json.loads(data[start:end])
        if isinstance(item, dict):
            yield tid, Item.from_json(item)


class _Stored:
    """One JSON object in the bucket, read with its version and written only over that version."""

    name = ""
    shape = None  # the class: Queue or Bundle

    def __init__(self, bucket: Bucket):
        self.bucket = bucket

    def read(self):
        """(the object, its generation: None when there is none yet, and it reads as empty), or None when the bucket
        can't be read just now."""
        reached, generation = self.bucket.lookup(self.name)
        if not reached:
            return None
        if generation is None:
            return self.shape(), None
        data = self.bucket.get(self.name, generation)
        if data is None:
            return None  # can't be read just now, or written again meanwhile: tried again later
        try:
            return self._parse(data), generation
        except (ValueError, TypeError, AttributeError) as error:
            print(f"The bucket's {self.name} couldn't be read ({type(error).__name__}): it is started again empty.",
                  file=sys.stderr, flush=True)
            return self.shape(), generation

    def change(self, edit: Callable):
        """Reads the object, lets `edit` change it, and writes it over the version read; when another writer saved it
        first, again from a fresh read (CHANGE_TRIES times at most). `edit` returning False leaves it unwritten. The
        object as written (or as read, when left unwritten); None when the bucket couldn't be reached."""
        for _ in range(CHANGE_TRIES):
            found = self.read()
            if found is None:
                return None
            thing, generation = found
            if edit(thing) is False:
                return thing
            saved = self.bucket.put_if(self.name, self._encode(thing), generation)
            if saved is None:
                return None
            if saved != Bucket.CHANGED:
                return thing
        return None

    def _parse(self, data: bytes):
        return self.shape.from_json(json.loads(data))

    def _encode(self, thing) -> bytes:
        return json.dumps(thing.as_json(), ensure_ascii=False).encode("utf-8")


class QueueStore(_Stored):
    name, shape = QUEUE_NAME, Queue


class BundleStore(_Stored):
    """The bundle, read one item at a time and written a piece at a time (1 Dec 2026, WS-3 of the 80/20 round). Read
    with json.loads of the whole file, it held the file's whole text decoded (4 bytes a letter once an emoji is in it)
    while it parsed; written with json.dumps, it held the whole text as one string while it encoded. With the library's
    500 largest threads in it (73.9 MB) the reading job peaked at 836 MiB of its 1 GiB on Noemi's computer. The same
    items in the same order (the file's, as a whole parse keeps it), the same bytes."""

    name, shape = THREADS_NAME, Bundle

    def _parse(self, data: bytes) -> Bundle:
        threads: dict[str, Item] = {}
        for tid, (start, end) in bundle_spans(data).items():
            item = json.loads(data[start:end])
            if isinstance(item, dict):
                threads[tid] = Item.from_json(item)
        return Bundle(threads=threads)

    def _encode(self, bundle: Bundle) -> bytes:
        out = io.BytesIO()
        for piece in json.JSONEncoder(ensure_ascii=False).iterencode(bundle.as_json()):
            out.write(piece.encode("utf-8"))
        return out.getvalue()


# --- Starting the job (the site, and the keep-warm ping) ---

class JobStarter:
    """Starts the reading job through Cloud Run's Admin API (jobs:run), with the service account's token (the bucket's:
    the site and the job run as the same account, which may start it). A start that fails is said once in the server's
    window; the keep-warm ping tries again."""

    def __init__(self, job_name: str, bucket: Bucket, request=_http_request):
        if not _JOB_NAME.fullmatch(job_name or ""):
            raise ValueError(f"{JOB_VAR} must be projects/<project>/locations/<region>/jobs/<job>, not {job_name!r}")
        self.job_name, self.bucket, self._request = job_name, bucket, request
        self.started = 0
        self.problems = 0

    def start(self) -> bool:
        token = self.bucket.access_token()
        status = None
        if token is not None:
            try:
                status, _ = self._request("POST", f"{RUN_API}{self.job_name}:run",
                                          {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                                          b"{}", timeout=BUCKET_TIMEOUT)
            except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
                status = None
        if status == 200:
            self.started += 1
            return True
        self.problems += 1
        if self.problems == 1:
            print(f"The reading job couldn't be started ({'no answer' if status is None else f'HTTP {status}'}): the "
                  "keep-warm ping tries again.", file=sys.stderr, flush=True)
        return False


# --- The site's side ---

@dataclass(frozen=True)
class Outcome:
    """What on-demand reading adds to one answer."""

    state: dict | None = None  # the API's "on_demand" (engine/web.py), or None
    remember: bool = True  # whether the answer may be remembered (engine.web.ANSWER_KEEP_HOURS)
    again: bool = False  # new threads have just come in: work the answer out again


class SiteReader:
    """The site's side of on-demand reading (see the module's docstring): queues what the library can't answer yet,
    starts the job, and writes the threads it reads into the site's library folder. `clock` (seconds) and `now` can be
    swapped for fakes; `min_threads`, the thin library's bar."""

    def __init__(self, bucket: Bucket, library_dir: Path, job: JobStarter | None = None, clock=time.monotonic,
                 now=_now, min_threads: int = ON_DEMAND_MIN_THREADS):
        self.bucket = bucket
        self.store, self.bundles = QueueStore(bucket), BundleStore(bucket)
        self.library_dir = Path(library_dir)
        self.job, self._clock, self._now, self.min_threads = job, clock, now, min_threads
        self._queue: Queue | None = None  # the queue as last read or written here
        self._queue_at: float | None = None
        self._bundle_generation: str | None = None  # the bundle's version last written into the folder
        self._bundle_at: float | None = None
        self._written: dict[str, str] = {}  # thread id -> the fingerprint of the files written here from the bundle
        self._read_on: dict[str, datetime] = {}  # thread id -> when the job read it from the archive (the bundle's)
        self._first_seen: dict[str, float] = {}  # entry key -> when this server first saw it waiting (memory only)
        # Entry key -> when the day its visitor was last told to check back began (third fix round, 1 Dec 2026): it
        # is "taking longer than usual" only 150 minutes after that too (_late). Memory only.
        self._resumed: dict[str, datetime] = {}
        self._last_start: float | None = None
        self._backfill_at: float | None = None  # when the keep-warm ping last looked whether a backfill is due
        # Entry key -> what this server has taken into its folder for it (E10): "quick" once its quick read's threads,
        # "done" once its whole reading's (memory only).
        self._loaded_for: dict[str, str] = {}
        # A request as typed -> the key of the entry it was queued as (E10): in this server's memory only, as its
        # remembered answers are, never in the queue, at most FOLLOWED_KEPT of them, the oldest let go first. The page
        # names its request when it follows the reading (follow).
        self._followed: "OrderedDict[str, tuple[str, int]]" = OrderedDict()  # with the answer's threads about it
        self._lock = threading.RLock()

    # --- Answers ---

    def after_answer(self, result) -> Outcome:
        """What on-demand reading adds to an answer (engine.pipeline's PipelineResult). A request module 1 didn't
        understand, or whose library isn't thin, costs nothing: no call at all. Thin is fewer than `min_threads`
        threads about its kind, or since 1 Dec 2026 fewer than ON_DEMAND_THIN_MIN_THREADS for an answer with fewer than
        3 picks (its `answer`'s needs_more_threads), whatever `min_threads` says; and such an answer's kind is read
        again while it holds fewer than ON_DEMAND_THIN_MOST_THREADS (a re-read, Entry.more). The rule is wants_reading,
        which eval/everyday.py counts too; an answer short only because Reddit couldn't be read during the live check
        isn't thin (answer_is_thin, third fix round, 1 Dec 2026)."""
        query = result.query
        now = self._now()
        if not wants_reading(result, now, self.min_threads):
            # Spared only for comments the live check couldn't read: not remembered, judged again at the next ask.
            return Outcome(remember=not spared_for_unread_comments(result, now, self.min_threads))
        # Only the threads about the type count (25 Oct 2026): one titled as another product just names this one in its
        # post. And a fast-moving type whose newest thread is old is read again for newer ones.
        # For a request that names wishes, the wished product's own threads (finding 23, the merge of 5 Dec 2026).
        own, ids = threads_counted(result)
        old = threads_are_old(query.product_type, result.newest_own_thread, now)
        # An answer with fewer than 3 picks (1 Dec 2026, Noemi: "yes on the 8 plus threads (even more if possible)"):
        # its kind is read while it holds fewer than ON_DEMAND_THIN_MIN_THREADS threads, the library's and those read on
        # demand, and read again while it holds fewer than ON_DEMAND_THIN_MOST_THREADS. Not when it is short only
        # because Reddit couldn't be read during the live check (answer_is_thin, third fix round, 1 Dec 2026).
        thin = answer_is_thin(result)
        # A thin answer to a request that names wishes (E5, 1 Dec 2026, Noemi's rule: no filler, start reading more at
        # once) is read whatever its kind holds (wants_reading): the kind's threads say little of the wished product's
        # ("cork yoga mat" beside 30 yoga mat threads). Its entry counts the wished product's own threads (finding 23,
        # the merge of 5 Dec 2026), or none of the kind's (`had` 0, E5) when the result doesn't say how many are.
        wished = thin and bool(getattr(query, "wishes", None)) and not hasattr(result, "wished_threads_available")
        refresh = old and own >= self.min_threads
        more = thin and not refresh and own >= max(self.min_threads, ON_DEMAND_THIN_MIN_THREADS)
        with self._lock:
            # What the job counts as the library's (4 Nov 2026): the threads baked into the image only. The ones this
            # folder holds from the bundle are counted by the job as the bundle's; counted here too, a request with 4
            # threads read on demand counted 8 and was closed as "enough threads about it already", unread.
            baked = own if ids is None else sum(1 for tid in ids if tid not in self._written)
            entry = Entry.waiting_for(query, had=0 if wished else baked, refresh=refresh, thin=thin, more=more)
            queue = self._read_queue(ON_DEMAND_QUEUE_FRESH_SECONDS)
            if queue is None:
                return Outcome(remember=False)  # the bucket can't be read just now: asked again next time
            found = queue.find(entry.key)
            # Read already: asked again after its wait, a thin answer's the shorter one (1 Dec 2026, Entry.thin_due).
            due = found is not None and (found.thin_due(now) if thin else found.due_again(now))
            if found is not None and found.status == "done" and not due:
                if not found.found:
                    return Outcome()  # read already, and Reddit's archive had nothing new: what the library has
                written = self.load_threads()
                if written is None:
                    return Outcome(remember=False)
                return Outcome(remember=False, again=True) if written else Outcome()
            # A visitor's re-read not begun waiting at backfill's bundle line makes way (third fix round, 1 Dec 2026):
            # only a deploy lowers it, so no wait could be told. What the library has, asked about again later.
            # A try cut short doesn't count as begun (FX2, 1 Dec 2026): it makes way with the threads it read
            # (Queue.make_way), and its visitor is told no wait.
            if (found is not None and found in queue.rereads_not_begun(now)
                    and queue.bundle_threads >= ON_DEMAND_BACKFILL_BUNDLE_THREADS):
                def make_way(q: Queue):
                    mine = q.find(entry.key)
                    if mine is None or mine not in q.rereads_not_begun(now):
                        return False
                    q.make_way(mine, now)

                saved = self.store.change(make_way)
                if saved is not None:
                    self._queue, self._queue_at = saved, self._clock()
                    self._start_if_due(saved, now)  # one marked read: a run extracts its threads and closes it
                return Outcome(remember=False)
            # A backfill waiting for the same request becomes the visitor's (6 Nov 2026): read first, with visitors'.
            if found is None or found.status == "done" or found.backfill:
                new = found is None or found.status == "done"
                # A backfill becoming the visitor's takes a place in line as a new request does (FX2, 1 Dec 2026,
                # review 1201b: it skipped the checks below, so 21 visitors' requests could wait, and a re-read could
                # pass the bundle line). When no place can be made it stays backfill's: what the library has.
                joins = new or found.backfill
                # A re-read (1 Dec 2026) waits while another request of its kind waits or is inside its wait.
                if new and more and kind_read_lately(queue, entry, now):
                    return Outcome()  # what the library has; the kind's other reading brings its threads in
                # Nor at backfill's bundle line (third fix round, 1 Dec 2026: re-reads read on to the bundle's
                # ON_DEMAND_BUNDLE_MAX_THREADS, and a kind not read yet then waited for a deploy): only a deploy lowers
                # it, so no wait could be told. What the library has, asked about again later.
                if joins and more and queue.bundle_threads >= ON_DEMAND_BACKFILL_BUNDLE_THREADS:
                    return Outcome(remember=False)
                # A full queue counts visitors' requests only (a backfill never takes a visitor's place), and for a kind
                # not read yet only the others like it (1 Dec 2026): a re-read never takes its place, and joins only
                # while a place is free. At most ON_DEMAND_MAX_WAITING wait in all (third fix round, 1 Dec 2026): a
                # kind not read yet takes the place of the newest re-read not begun (place_for).
                line = queue.visitors_waiting() if more else queue.unread_waiting()
                if joins and len(line) >= ON_DEMAND_MAX_WAITING:
                    return Outcome(remember=False)  # a full queue: what the library has, asked about again later
                full: list[bool] = []

                def add(q: Queue):
                    mine = q.find(entry.key)  # as the queue is now: another server may have changed it
                    if mine is None or mine.status == "done" or mine.backfill:
                        at_line = more and q.bundle_threads >= ON_DEMAND_BACKFILL_BUNDLE_THREADS
                        if at_line or not place_for(q, more, now):
                            full.append(True)
                            return False
                    q.add(entry)

                queue = self.store.change(add)
                if queue is None or full:
                    return Outcome(remember=False)
                self._queue, self._queue_at = queue, self._clock()
                self._first_seen[entry.key] = self._clock()  # queued (again) now: its wait starts now
                self._resumed.pop(entry.key, None)
            self._first_seen.setdefault(entry.key, self._clock())
            self._remember(query.text, entry.key, own)  # E10: the page may follow this request's reading (follow)
            self._start_if_due(queue, now)
            # Its quick read is done but its threads aren't in this server's folder yet (E10: the page asked again
            # before asking how the reading went): taken in, and the answer worked out again with them.
            mine = queue.find(entry.key)
            if (mine is not None and isinstance(mine.quick, dict) and mine.quick.get("stage") == QUICK_DONE
                    and entry.key not in self._loaded_for):
                written = self.load_threads()
                if written is not None:
                    self._loaded_for[entry.key] = "quick"
                    if written:
                        return Outcome(self._state(queue, entry.key, now, own), remember=False, again=True)
            state = self._state(queue, entry.key, now, own)
            return Outcome(state, remember=False)  # no state: what the library has, asked about again later

    def _state(self, queue: Queue, key: str, now: datetime, own: int = 0) -> dict | None:
        """The API's "on_demand" for a waiting entry: where it stands, and the sentence the page shows. The wait comes
        from the queue's length and what the day can read (wait_for), so the tenth in line isn't promised the first's
        20 minutes (25 Oct 2026). `own`: the threads about it the answer had, read on demand ones included (4 Nov 2026:
        "we've read only a little" stays true when they were all read on demand)."""
        entry = queue.find(key)
        if entry.more and entry.read_at is not None and entry.note == MADE_WAY_NOTE:
            # A re-read that made way (Queue.make_way; FX2, 1 Dec 2026, review 1202 F-5): marked read, but nothing
            # more is read for it, the run only extracts its earlier try's threads and closes it. No wait is told:
            # the visitor gets the library's answer as it stands, as on the ask that made it way.
            return None
        from engine.group_products import plural  # here: grouping is a module answers load anyway

        about = plural(entry.search_words()[0])  # the product as wished: "cork yoga mats" (E5, 1 Dec 2026)
        kind = "old" if entry.refresh else "more" if entry.had > 0 or own > 0 else "new"
        # A re-read's own words (2a, Noemi's yes of 2 Dec 2026); a kind read under 8 threads keeps "only a little".
        reading_more, waiting_more = (READING_REREAD, WAITING_REREAD) if entry.more else (READING_MORE, WAITING_MORE)
        # Visitors' requests only are ahead of it (backfill is read after them), and a backfill read already begun
        # (6 Nov 2026): one request's minutes more. Since 1 Dec 2026 a re-read (Entry.more) waits behind every request
        # for a kind not read yet, and such a request counts no re-read but one already begun.
        unread = [e.key for e in queue.unread_waiting()]
        state = {"state": "reading", "product_type": entry.product_type, "about": about, "read_before": kind != "new",
                 "check_back_minutes": None}
        # A quick first read (E10), once a page follows the reading (follow).
        quick = entry.quick if isinstance(entry.quick, dict) else None
        stage = quick.get("stage") if quick else None
        # One not begun isn't promised while Gemini rests after a busy spell: the job won't read it quickly.
        pending = (stage == QUICK_WANTED and not queue.gemini_busy(now)) or stage in QUICK_UNDER_WAY
        if entry.more and not reading_begun(queue, entry, now):
            # Third fix round (1 Dec 2026): a re-read not begun is told the day it is really read (reread_wait), in
            # the existing sentences only, never the in-line one, whose capacity isn't its rate; "used up for now"
            # only when the allowance is, and "we've started reading more" when the day's calls are only held for
            # visitors' reads or kinds not read yet are ahead.
            minutes, until, allowance_used_up = reread_wait(queue, key, now)
            # A wished re-read's quick read (to-do 1, the merge of 5 Dec 2026) is told its minutes, as below.
            if minutes is None and not (pending and self._quick_can_run(queue, now)):
                self._resumed[key] = until
                message = (waiting_more if allowance_used_up else reading_more).format(about=about,
                                                                                       when=back_when(until, now))
                return state | {"state": "waiting", "message": message}
        else:
            # A re-read under way is told the wait of a read begun (third fix round, 1 Dec 2026): none ahead of it.
            ahead = 0 if entry.more else (unread.index(key) if key in unread else 0) + backfill_in_progress(
                queue, now, rereads=True)
            minutes, until = wait_for(ahead, queue, now)
            if entry.more and entry.read_at is not None and queue.backfill_held(now):
                # Its threads wait while backfill rests for the free-tier guard (Queue.backfill_held; FX2, 1 Dec 2026,
                # review 1201b): told the rest's end, as a guard rest is told, never "about 25 minutes" and then
                # "taking longer than usual" for the rest's day. The free reading allowance is used up for now then.
                held_until = _time(queue.backfill_resting_until)
                minutes, until = None, held_until if until is None else max(until, held_until)
        if pending and minutes is None and self._quick_can_run(queue, now):
            minutes = ON_DEMAND_FIRST_MINUTES  # its quick read needs far less than a whole read's calls and time
        if minutes is None:  # reading is for another day: the daily capacity, not a clock, says when
            self._resumed[key] = until
            when = back_when(until, now)
            if ahead == 0 or (queue.resting(now) and until == _time(queue.resting_until)):
                message = {"new": WAITING_NEW, "more": waiting_more, "old": WAITING_OLD}[kind].format(about=about,
                                                                                                        when=when)
            else:
                ahead_text = f"{ahead} product{' is' if ahead == 1 else 's are'}"
                message = {"new": IN_LINE_NEW, "more": IN_LINE_MORE, "old": IN_LINE_OLD}[kind].format(
                    about=about, ahead_text=ahead_text, capacity=capacity_text(ahead, queue, now),
                    when=when)
            return state | {"state": "waiting", "message": message}
        if self._late(key, now):
            return state | {"state": "late", "message": LATE.format(about=about)}
        minutes = max(minutes, retry_minutes(entry, now))
        if pending:  # E10: read quickly while the visitor waits, behind the quick reads queued before it
            line = [e.key for e in queue.waiting()
                    if quick_due(e) or (isinstance(e.quick, dict) and e.quick.get("stage") in QUICK_UNDER_WAY)]
            place = line.index(key) if key in line else 0
            quick_minutes = QUICK_READ_MINUTES + QUICK_READ_EACH_MINUTES * place
            told = QUICK_MINUTES.format(n=quick_minutes)
            alone, in_line = (READING_QUICK, READING_QUICK_IN_LINE) if kind == "new" else \
                (READING_QUICK_REREAD, READING_QUICK_REREAD_IN_LINE) if entry.more else \
                (READING_QUICK_MORE, READING_QUICK_MORE_IN_LINE)  # a re-read keeps 2a's words (review, 5 Dec 2026)
            message = in_line.format(
                about=about, minutes=told, ahead_text=f"{place} other request{' is' if place == 1 else 's are'}") \
                if place else alone.format(about=about, minutes=told)
            shown = "starting" if stage == QUICK_WANTED and place == 0 else "in_line" if stage == QUICK_WANTED else stage
            return state | {"check_back_minutes": quick_minutes, "message": message, "stage": shown, "ahead": place,
                            "threads": quick.get("threads"), "read": quick.get("read")} | quick_progress(
                shown, quick.get("threads"))
        # E10: its first answer is drawn; the rest of its threads are read meanwhile. The sentence counts the threads
        # just read that the answer counts as about the kind (its own, less those it had before; a search for a kind's
        # bare word also finds others: step 1's cordless steam iron, 1 of 5), never more than were read. None: no first
        # answer yet, and the reading's own sentence below.
        about_it = min(int(quick.get("found") or 0), max(own - entry.had, 0)) if stage == QUICK_DONE else 0
        if about_it:
            threads = QUICK_THREADS[0] if about_it == 1 else QUICK_THREADS[1].format(n=about_it)
            return state | {"check_back_minutes": minutes, "stage": QUICK_DONE, "message": FIRST_ANSWER_MORE.format(
                threads=threads, about=about, when=check_back_in(minutes))}
        return state | ({"stage": stage} if stage else {}) | {
            "check_back_minutes": minutes, "message": {"new": READING_NEW, "more": reading_more, "old": READING_OLD}[
                kind].format(about=about, when=check_back_in(minutes))}

    def _quick_can_run(self, queue: Queue, now: datetime) -> bool:
        """Whether a quick read can run now (E10): reading doesn't rest, Gemini has a call left today and the month a
        quick read's time (a whole read's, which wait_for counts, may not fit when a quick one still does)."""
        seconds, calls = queue.usage_today(now)
        return (not queue.resting(now) and calls < ON_DEMAND_GEMINI_CALLS_A_DAY
                and seconds + QUICK_READ_MINUTES * 60 < ON_DEMAND_MONTH_SECONDS)

    def _remember(self, request: str, key: str, own: int) -> None:
        """Remembers which entry a request was queued as (E10), and the threads about it its answer had, in memory only,
        the newest FOLLOWED_KEPT."""
        plain = _plain_request(request)
        self._followed.pop(plain, None)
        self._followed[plain] = key, own
        while len(self._followed) > FOLLOWED_KEPT:
            self._followed.popitem(last=False)

    def follow(self, request: str) -> dict:
        """How the reading of a request goes, for the page while the visitor waits (E10, 1 Dec 2026; engine.web's POST
        /api/reading): `request`, as typed and answered (after_answer remembers which entry it was queued as). The first
        time, a request the job hasn't read yet, about a kind not read yet, is marked for a quick first read
        (quick_wanted) and the job started at once (_start_if_due, at most every QUICK_READ_START_EVERY_SECONDS for a
        quick read). The queue is read at most every QUICK_READ_STATUS_FRESH_SECONDS (every visitor waiting shares the
        read). Once its quick read is done, or its whole reading, its threads are taken into the library folder here
        (load_threads, once) and the stage is "ready": the page asks for the answer again. "written" says how many
        files changed (for engine.web, which forgets remembered answers then, and tells the page its answer is being
        drawn until the answer can read them; never sent to the page).

        {"state": "unknown"} for a request this server didn't queue (or no longer remembers), {"state": "unreachable"}
        when the bucket can't be read just now; otherwise the answer's own "on_demand" fields (_state: "reading",
        "waiting" for a limit with when to check back, or "late"), with a quick read's "stage" ("starting", "in_line",
        "searching", "reading", "checking", "loading", "ready", or "none": no first answer quickly) and the threads
        chosen and read so far."""
        now = self._now()
        with self._lock:
            key, own = self._followed.get(_plain_request(request), (None, 0))
            if key is None:
                return {"state": "unknown"}
            queue = self._read_queue(QUICK_READ_STATUS_FRESH_SECONDS)
            if queue is None:
                return {"state": "unreachable"}
            entry = queue.find(key)
            if entry is None:
                return {"state": "unknown"}
            # Never while reading rests or Gemini rests after a busy spell: no quick read could run soon.
            if entry.status == "waiting" and entry.quick is None and entry.read_at is None \
                    and quick_wanted(entry) is not None and not queue.resting(now) and not queue.gemini_busy(now):
                def mark(q: Queue):
                    mine = q.find(key)
                    if mine is None or mine.status != "waiting" or mine.quick is not None or mine.read_at is not None:
                        return False
                    mine.quick = quick_wanted(mine)

                marked = self.store.change(mark)
                if marked is not None:
                    self._queue, self._queue_at, queue = marked, self._clock(), marked
                    entry = queue.find(key) or entry
            quick = entry.quick if isinstance(entry.quick, dict) else {}
            loaded = self._loaded_for.get(entry.key)
            if entry.status == "done" or quick.get("stage") == QUICK_DONE:
                wanted = "done" if entry.status == "done" else "quick"
                state = "done" if entry.status == "done" else "reading"
                if loaded == wanted or (loaded == "done" and wanted == "quick"):
                    return {"state": state, "stage": "ready", "written": 0}
                written = self.load_threads()
                if written is None:  # the bucket can't be read just now: its answer is being drawn, asked again
                    return {"state": state, "stage": "loading", **quick_progress("loading")}
                self._loaded_for[entry.key] = wanted
                return {"state": state, "stage": "ready", "written": written}
            if quick_due(entry):
                self._start_if_due(queue, now)
            self._first_seen.setdefault(entry.key, self._clock())
            # A re-read that made way has no wait to tell (FX2, _state gives None): followed no further, as one this
            # server doesn't know (the merge of 5 Dec 2026: the page then stops asking and keeps the library's answer).
            return self._state(queue, entry.key, now, own) or {"state": "unknown"}

    def _late(self, key: str, now: datetime) -> bool:
        """Whether a request told minutes is "taking longer than usual": ON_DEMAND_LATE_MINUTES since this server
        first saw it waiting, and since the day its visitor was last told to check back began (third fix round,
        1 Dec 2026, the review's finding 14: held overnight with a right "check back tomorrow", a re-read was late from
        the morning's first minutes, the minutes counted from the day before)."""
        if self._clock() - self._first_seen.get(key, self._clock()) <= ON_DEMAND_LATE_MINUTES * 60:
            return False
        resumed = self._resumed.get(key)
        return resumed is None or now - resumed > timedelta(minutes=ON_DEMAND_LATE_MINUTES)

    # --- Getting ready and the keep-warm ping ---

    def warm_up(self) -> int | None:
        """As the server gets ready: what waits (the queue), and the threads read on demand into the folder."""
        with self._lock:
            self._read_queue(0)
        return self.load_threads()

    def on_ping(self) -> int:
        """At the keep-warm ping: while a request this server knows of waits, the queue read again, the job started
        when it should be running and isn't, and the bundle's version asked; otherwise the bundle's version at most
        hourly (BUNDLE_RELOAD_SECONDS). How many threads were written into the folder or taken out of it (the caller
        forgets its remembered answers when there were any)."""
        with self._lock:
            self._offer_backfill()
            waiting = self._queue is not None and bool(self._queue.waiting())
            due = self._bundle_at is None or self._clock() - self._bundle_at >= BUNDLE_RELOAD_SECONDS
            if not (waiting or due):
                return 0
            if waiting:
                queue = self._read_queue(0)
                if queue is not None:
                    self._start_if_due(queue, self._now())
            return self.load_threads() or 0

    def _offer_backfill(self) -> None:
        """At most every ON_DEMAND_BACKFILL_EVERY_SECONDS (6 Nov 2026): the queue read, and a backfill queued when one
        is due (backfill_due: nothing waits, backfill has room); the ping then starts the job as for any request."""
        if self.job is None or (self._backfill_at is not None
                                and self._clock() - self._backfill_at < ON_DEMAND_BACKFILL_EVERY_SECONDS):
            return
        self._backfill_at = self._clock()
        now = self._now()
        queue = self._read_queue(0)
        if queue is None or backfill_due(queue, now) is None:
            return

        def add(q: Queue):
            entry = backfill_due(q, now)
            if entry is None:
                return False
            q.add(entry)

        saved = self.store.change(add)
        if saved is not None:
            self._queue, self._queue_at = saved, self._clock()

    def _read_queue(self, fresh_within: float) -> Queue | None:
        if self._queue is not None and self._queue_at is not None and self._clock() - self._queue_at < fresh_within:
            return self._queue
        found = self.store.read()
        if found is None:
            return None
        self._queue, self._queue_at = found[0], self._clock()
        waiting = {e.key for e in self._queue.waiting()}
        self._first_seen = {key: at for key, at in self._first_seen.items() if key in waiting}
        self._resumed = {key: at for key, at in self._resumed.items() if key in waiting}
        for key in waiting:
            self._first_seen.setdefault(key, self._clock())
        return self._queue

    def _start_if_due(self, queue: Queue, now: datetime) -> None:
        """Starts the job when something waits that a run can do now: a request to read, or threads waiting for Gemini
        at the job's last look (fix round, 1 Dec 2026: a try cut short can leave some). Never only for requests waiting
        for their next try with nothing for Gemini (1 Dec 2026: each start is a paid run of at least a minute, and a
        backfill cut short now waits for one too), never while a run holds the queue or reading rests, and at most every
        ON_DEMAND_START_EVERY_SECONDS."""
        if self.job is None or queue.leased(now) or queue.resting(now):
            return
        # Threads waiting for Gemini, and a request already read (it waits only for Gemini): never while Gemini rests
        # after a busy spell (fix round, 1 Dec 2026), so a spell costs a run as each of its rests ends
        # (gemini_busy_rest, doubling since the second fix round), not one at every ping. A request whose try is due
        # still starts one, which reads the archive meanwhile.
        gemini_rests = queue.gemini_busy(now)
        for_gemini = queue.gemini_waiting > 0 and not gemini_rests
        # Nor only for a visitor's re-read the day's calls have no room for (1 Dec 2026, keeps_visitors_reads), nor
        # since the third fix round (1 Dec 2026) one backfill can't read now: re-reads are paid from its share. Nor
        # for a read paid from backfill's share that waits only for Gemini while backfill rests for the guard: its
        # threads wait then (Queue.backfill_held), and the job doesn't count them as waiting for a run.
        # A wished re-read's quick read (to-do 1) is a visitor's read, not one paid from backfill's share: the job runs it
        # whatever room re-reads have (_read_until_done, the guard asked for visitors' share), so it starts one for it
        # too (the review of 5 Dec 2026, finding 1: its page was told "about 5 minutes" and no run came).
        room = rereads_may_start(queue, now)
        held = queue.backfill_held(now)
        if not for_gemini and not [entry for entry in queue.waiting()
                                   if not entry.waits_for_its_try(now)
                                   and not (gemini_rests and entry.read_at is not None)
                                   and not (held and (entry.backfill or entry.more) and entry.read_at is not None)
                                   and not (entry.more and not entry.backfill and entry.read_at is None and not room
                                            and not (quick_due(entry) and not gemini_rests))]:
            return
        # A visitor waiting on the page for a quick read (E10): started at once, at most every
        # QUICK_READ_START_EVERY_SECONDS (a run that finds nothing to do takes 12 to 58 seconds, from being started to
        # its end: the reading job's November logs).
        quick = not gemini_rests and any(quick_due(entry) for entry in queue.waiting())
        every = QUICK_READ_START_EVERY_SECONDS if quick else ON_DEMAND_START_EVERY_SECONDS
        if self._last_start is not None and self._clock() - self._last_start < every:
            return
        self._last_start = self._clock()
        self.job.start()

    # --- The threads read on demand, into the library folder ---

    def load_threads(self) -> int | None:
        """The bundle's threads, into the library folder: only when the bundle changed since it was last written here
        (one small question about its version first), only threads with their extraction, never over a baked thread,
        and only those whose files changed. Then the folder's threads taken from the bundle are let go
        ARCHIVE_TEXT_KEPT_DAYS after the job read them. How many threads were written or let go; None when the bucket
        can't be read just now."""
        with self._lock:
            self._bundle_at = self._clock()
            reached, generation = self.bucket.lookup(THREADS_NAME)
            if not reached:
                return None
            changed = 0
            if generation is not None and generation != self._bundle_generation:
                data = self.bucket.get(THREADS_NAME, generation)
                if data is None:
                    return None
                try:
                    for _ in bundle_items(data):  # read through once first: a bundle that can't be read writes nothing
                        pass
                except (ValueError, TypeError, AttributeError):
                    return None
                read_on: dict[str, datetime] = {}

                def items():  # 5 Nov 2026: one item parsed at a time (see bundle_items), never the whole bundle
                    for tid, item in bundle_items(data):
                        when = _time(item.added_at)
                        if when is not None:
                            read_on[tid] = when
                        yield tid, item

                changed += write_items(items(), self.library_dir, self._written)
                del data
                for tid in self._written:
                    if tid in read_on:
                        self._read_on[tid] = read_on[tid]
                self._bundle_generation = generation
            return changed + self._let_go_of_old()

    def _let_go_of_old(self) -> int:
        """Lets go of the threads taken from the bundle that the job read from the archive more than
        ARCHIVE_TEXT_KEPT_DAYS ago (none of them is ever read live as a whole thread: their quotes are checked one by
        one before they are shown); how many. None with ON_DEMAND_KEEP_UNTIL_BAKED (D2, PROPOSED, off): they stay until
        a deploy bakes them in."""
        if ON_DEMAND_KEEP_UNTIL_BAKED:
            return 0
        gone = 0
        for tid in list(self._written):
            read_on = self._read_on.get(tid)
            if read_on is not None and (self._now() - read_on).days > ARCHIVE_TEXT_KEPT_DAYS:
                for folder in ("extracted", "threads"):
                    (self.library_dir / folder / f"{tid}.json").unlink(missing_ok=True)
                del self._written[tid], self._read_on[tid]
                gone += 1
        return gone

    def product_types(self) -> list[str]:
        """Every product type in the queue, waiting or read (the daily pre-check checks their answers ahead)."""
        with self._lock:
            queue = self._read_queue(0)
        return list(dict.fromkeys(e.product_type for e in queue.entries)) if queue is not None else []


def check_back_in(minutes: int) -> str:
    """"in about 20 minutes", "in about an hour", "in about 2 hours"."""
    if minutes < 55:
        return IN_MINUTES.format(n=max(5, 5 * round(minutes / 5)))
    hours = round(minutes / 60)
    return IN_AN_HOUR if hours <= 1 else IN_HOURS.format(n=hours)


def back_when(until: datetime | None, now: datetime) -> str:
    """When reading starts again, in words: "later today", "tomorrow", "on 1 November"."""
    if until is None or until.date() <= now.date():
        return BACK_TODAY
    if until.date() == now.date() + timedelta(days=1):
        return BACK_TOMORROW
    return BACK_ON.format(date=f"{until.day} {until.strftime('%B')}")


def write_threads(bundle: Bundle, library_dir: Path, written: dict[str, str]) -> int:
    """Writes the bundle's extracted threads into a library folder (write_items), in the order of their ids."""
    return write_items(sorted(bundle.threads.items()), library_dir, written)


def write_items(items: Iterable[tuple[str, Item]], library_dir: Path, written: dict[str, str]) -> int:
    """Writes the extracted threads among `items` (thread id, item) into a library folder: threads/<id>.json first, then
    extracted/<id>.json, each whole under another name and then swapped in. A thread the folder already holds that wasn't
    written from the bundle (`written`: id -> fingerprint, kept by the caller) is a baked thread: never overwritten. How
    many were written. A thread Noemi said to remove (config.REMOVED_THREADS) is never written (fix 1 after the warm, 5
    Nov 2026: the bundle's own paths, the site's load_threads and Noemi's pull, had not checked it)."""
    count = 0
    for tid, item in items:
        if item.extraction is None or not re.fullmatch(r"[A-Za-z0-9]+", tid) or tid in REMOVED_THREADS:
            continue
        thread_path = Path(library_dir) / "threads" / f"{tid}.json"
        if thread_path.exists() and tid not in written:
            continue  # baked into the image (or saved on Noemi's computer): that copy stays
        print_ = _fingerprint(item)
        if written.get(tid) == print_:
            continue
        _write_file(thread_path, item.thread)
        _write_file(Path(library_dir) / "extracted" / f"{tid}.json", item.extraction)
        written[tid] = print_
        count += 1
    return count


def _fingerprint(item: Item) -> str:
    return hashlib.sha256((item.thread + "\0" + (item.extraction or "")).encode("utf-8")).hexdigest()


def _write_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    partial.write_text(text, encoding="utf-8")
    partial.replace(path)


def _past_keeping(item: Item, now: datetime) -> bool:
    """Whether a thread the job read from the archive was read more than ARCHIVE_TEXT_KEPT_DAYS ago (the library's
    keeping time for archive text not read live: engine.library). A thread whose date can't be read counts as past.
    Never with ON_DEMAND_KEEP_UNTIL_BAKED (D2, PROPOSED, off): a thread stays in the bundle until a deploy bakes it
    in."""
    if ON_DEMAND_KEEP_UNTIL_BAKED:
        return False
    read_on = _time(item.added_at)
    return read_on is None or (now - read_on).days > ARCHIVE_TEXT_KEPT_DAYS


def site_reader_from_env(environ, library_dir: Path) -> SiteReader | None:
    """The site's on-demand reading, when both its bucket (CREDIBLE_RECS_ON_DEMAND_BUCKET) and its job
    (CREDIBLE_RECS_ON_DEMAND_JOB) are set: without the job nothing would read what is queued, so nothing is queued."""
    name, job = (environ.get(BUCKET_VAR) or "").strip(), (environ.get(JOB_VAR) or "").strip()
    if not name:
        return None
    if not job:
        print(f"On-demand reading is off: {BUCKET_VAR} is set but {JOB_VAR} isn't, and nothing would read what is "
              "queued.", file=sys.stderr, flush=True)
        return None
    bucket = Bucket(name, prefix=PREFIX)
    return SiteReader(bucket, library_dir, job=JobStarter(job, bucket))


def _precheck_now() -> datetime:
    """The pre-check's now: the real one, unless its day (engine.pipeline._today, the day its answers are judged on)
    was fixed to another (the tests fix it): then noon UTC that day, so the threads read on demand are aged by the day
    it checks (1 Dec 2026: they were aged by the real clock, and two tests of a fixed day failed once the real one was
    37 days past it)."""
    from datetime import date

    from engine.pipeline import _today

    day = _today()
    return _now() if day == date.today() else datetime(day.year, day.month, day.day, 12, 0, tzinfo=UTC)


def precheck_types(environ, library_dir: Path, bucket: Bucket | None = None, now=None) -> list[str]:
    """For the daily pre-check, with CREDIBLE_RECS_ON_DEMAND_BUCKET set: the threads read on demand written into its
    library folder, and the product types of the queue (its answers about them are checked ahead). [] without it.
    `bucket` can be a fake (the tests); `now`, its clock (by default the pre-check's own day, _precheck_now)."""
    name = (environ.get(BUCKET_VAR) or "").strip()
    if not name:
        return []
    reader = SiteReader(bucket or Bucket(name, prefix=PREFIX), library_dir, now=now or _precheck_now)
    if reader.load_threads() is None:
        print(f"The threads read on demand couldn't be read from {name}: checked ahead without them.",
              file=sys.stderr, flush=True)
    return reader.product_types()


# --- The job ---

@dataclass
class RunReport:
    """One run of the reading job, in counts and product types (never a comment's words)."""

    ran: bool = False  # False: another run held the queue, the queue rests, or the bucket couldn't be reached
    why_not: str | None = None
    requests_read: list[str] = field(default_factory=list)  # product types whose threads were read now
    requests_done: list[str] = field(default_factory=list)  # product types done now
    threads_read: int = 0
    extracted: int = 0
    quotes_kept: int = 0  # mentions whose quote passed the word-for-word check
    quotes_dropped: int = 0  # and those that didn't (never used)
    slimmed: int = 0
    whole: int = 0
    failures: int = 0  # threads or searches that failed (the archive, or Gemini for a thread)
    gemini_calls: int = 0
    resting: str | None = None  # why the queue rests now, if it does
    notes: list[str] = field(default_factory=list)
    seconds: float = 0.0
    # Backfill (6 Nov 2026), logged as visitors' reads are: each product read for nobody, its seconds (its read and its
    # threads' extraction) and Gemini calls; their seconds in all; and whether the run did any work for a visitor (a
    # run that did backfill only counts wholly as backfill's, its start included).
    backfill: list[dict] = field(default_factory=list)
    backfill_seconds: float = 0.0
    visitor_work: bool = False
    backfill_work: bool = False  # any step for backfill, a read the guard refused included
    guard_asked: bool = False  # whether the run asked the free-tier guard (fix round, 6 Nov 2026)
    gemini_busy: bool = False  # whether Gemini was busy, or didn't answer in time, in this run (fix round, 1 Dec 2026)
    bundle_threads: int | None = None  # the bundle's threads at the run's last look
    gemini_waiting: int | None = None  # and those of them waiting for Gemini
    quick_reads: list[str] = field(default_factory=list)  # product types read quickly for a visitor waiting (E10)
    _lines: dict = field(default_factory=dict, repr=False)  # a backfill request's key -> its line in `backfill`

    def summary(self) -> dict:
        return {"quick_reads": len(self.quick_reads),
                "requests_read": len(self.requests_read), "requests_done": len(self.requests_done),
                "threads_read": self.threads_read, "extracted": self.extracted, "quotes_kept": self.quotes_kept,
                "quotes_dropped": self.quotes_dropped, "slimmed": self.slimmed, "whole": self.whole,
                "failures": self.failures, "gemini_calls": self.gemini_calls, "seconds": round(self.seconds),
                "resting": self.resting, "backfill": self.backfill, "backfill_seconds": round(self.backfill_seconds)}

    def log_backfill(self, key: str, product_type: str, seconds: float, calls: int = 0) -> None:
        """Adds a backfill step's seconds and Gemini calls to its product's line (one line a request read)."""
        line = self._lines.get(key)
        if line is None:
            line = self._lines[key] = {"product_type": product_type, "seconds": 0.0, "gemini_calls": 0}
            self.backfill.append(line)
        line["seconds"] = round(line["seconds"] + seconds, 1)
        line["gemini_calls"] += calls
        self.backfill_seconds += seconds
        self.backfill_work = True

    def text(self) -> str:
        if not self.ran:
            return f"Nothing read: {self.why_not}."
        lines = [f"Requests read now: {len(self.requests_read)} ({', '.join(self.requests_read) or 'none'}); done: "
                 f"{len(self.requests_done)} ({', '.join(self.requests_done) or 'none'}).",
                 f"Read quickly for a visitor waiting: {len(self.quick_reads)} "
                 f"({', '.join(self.quick_reads) or 'none'}).",
                 f"Threads read from the archive: {self.threads_read}; extracted by Gemini: {self.extracted} "
                 f"({self.gemini_calls} calls); quotes kept by the word-for-word check: {self.quotes_kept}, dropped: "
                 f"{self.quotes_dropped}.",
                 f"Kept only the comments answers use: {self.slimmed}; kept whole: {self.whole}.",
                 f"Failures: {self.failures}. Time: {self.seconds / 60:.1f} min."]
        if self.backfill:
            lines.append("Backfill read now: " + ", ".join(
                f"{line['product_type']} ({line['seconds'] / 60:.1f} min, {line['gemini_calls']} Gemini calls)"
                for line in self.backfill) + ".")
        if self.resting:
            lines.append(f"Resting: {self.resting}.")
        return "\n".join(lines + self.notes)


def run_job(bucket: Bucket, library_dir: Path, archive, gemini, now=_now, clock=time.monotonic,
            work_dir: Path | None = None, new_reading_seconds: float = ON_DEMAND_NEW_READING_SECONDS,
            guard=None, quick_archive=None, quick_reads: bool | None = None) -> RunReport:
    """One run of the reading job (see the module's docstring): holds the queue, extracts the threads waiting for
    Gemini, reads the next waiting request's threads from the archive, and so on, until nothing waits, the queue rests
    (Gemini's day, the month's time) or the run's time for new readings is up; then lets go of the queue and adds its
    time to the month's. `archive`: an engine.arctic_shift.ArcticShiftClient; `gemini`: an
    engine.gemini_extract.GeminiClient; `now` (datetimes) and `clock` (seconds) can be fakes.

    Visitors first (6 Nov 2026): their requests are read, and their threads extracted, before any backfill. `guard`, the
    free-tier guard (engine.free_tier.Guard), is asked before every read paid from backfill's share (a backfill read,
    and since the third fix round of 1 Dec 2026 a visitor's re-read: _reread_may_start) and before any other visitor's
    read past the month's first ON_DEMAND_GUARD_FREE_SECONDS of visitors' reading, whatever their reservation (fix
    round, 1 Dec 2026); without one, it is a no. No thread's extraction starts unless its calls, at the worst a call
    can take, end by ON_DEMAND_RUN_LIMIT_SECONDS (1 Dec 2026): the rest wait for the next run. Nor does any search or
    thread's read from the archive (fix round, 1 Dec 2026): the read is cut short, keeping what it read, and tried
    again later.

    A visitor waiting on the page comes first of all (E10, 1 Dec 2026; QUICK_READ_ON, or `quick_reads`): a request the
    site marked for a quick first read (Entry.quick) is read quickly (_quick_turn: engine/quick_read.py, through
    `quick_archive`, the quick read's own archive client, or `archive` at the quick read's pace), within the same limits
    as a visitor's read, before any other step; a longer read gives way to it (_ArchiveWithinRun's give_way)."""
    quick_reads = QUICK_READ_ON if quick_reads is None else quick_reads
    report = RunReport()
    started = clock()
    queues, bundles = QueueStore(bucket), BundleStore(bucket)
    took: dict = {}

    def take(queue: Queue):
        if not queue.waiting():
            took["why"] = "nothing waits"
            return False
        if queue.resting(now()):
            took["why"] = f"the queue rests until {queue.resting_until} ({queue.resting_why})"
            return False
        if not queue.take_lease(now()):
            took["why"] = "another run holds the queue"
            return False
        took["ok"] = True
        for entry in queue.waiting():  # a quick read a run that stopped left half way (E10): tried again, or let be
            if isinstance(entry.quick, dict) and entry.quick.get("stage") in QUICK_UNDER_WAY:
                tries = int(entry.quick.get("tries") or 0)
                entry.quick["stage"] = QUICK_WANTED if tries < QUICK_READ_TRIES else QUICK_NONE

    if queues.change(take) is None:
        report.why_not = "the bucket couldn't be reached"
        return report
    if not took.get("ok"):
        report.why_not = took["why"]
        return report
    report.ran = True
    work = Path(work_dir) if work_dir is not None else Path(tempfile.mkdtemp(prefix="on-demand-"))
    try:
        _let_go_of_old_threads(bundles, now(), report)
        _read_until_done(queues, bundles, Path(library_dir), archive, gemini, now, clock, started, work, report,
                         new_reading_seconds, guard, quick_archive if quick_reads else None, quick_reads)
    except Exception as error:  # reported, and the queue let go of all the same: the next run starts afresh
        report.failures += 1
        report.notes.append(f"The run stopped on an error ({type(error).__name__}).")
        print(f"The reading job stopped on an error ({type(error).__name__}: {error}).", file=sys.stderr, flush=True)
    finally:
        report.seconds = clock() - started

        def release(queue: Queue):
            queue.release_lease()
            usage = queue.usage_now(now())
            # Every run counts at least the minute Google bills a job's run (second fix round, 1 Dec 2026: a visitor's
            # run under a minute counted its own seconds, so a busy Gemini's short runs counted below what Google
            # bills; since the fix round of 6 Nov 2026 a run that asked the free-tier guard or did anything for
            # backfill did, as a start only to be refused is spent too).
            ran = max(report.seconds + ON_DEMAND_START_SECONDS, ON_DEMAND_RUN_BILLED_SECONDS)
            usage["seconds"] = round(float(usage.get("seconds", 0.0)) + ran, 1)
            # Backfill's share (6 Nov 2026): its own steps' seconds, or the whole run when it did nothing for a visitor.
            backfill = ran if report.backfill_work and not report.visitor_work else report.backfill_seconds
            usage["backfill_seconds"] = round(float(usage.get("backfill_seconds", 0.0)) + backfill, 1)
            if report.bundle_threads is not None:
                queue.bundle_threads = report.bundle_threads
            if report.gemini_waiting is not None:
                queue.gemini_waiting = report.gemini_waiting
            queue.last_run = report.summary() | {"at": now().isoformat()}

        if queues.change(release) is None:
            report.notes.append("The queue couldn't be let go of: its lease runs out by itself.")
        if work_dir is None:
            shutil.rmtree(work, ignore_errors=True)
    return report


def _read_until_done(queues: QueueStore, bundles: BundleStore, library_dir: Path, archive, gemini, now, clock,
                     started: float, work: Path, report: RunReport, new_reading_seconds: float, guard=None,
                     quick_archive=None, quick_reads: bool = False) -> None:
    refused: set[str] = set()  # backfill this run may not read (taken off the queue, or left there if it couldn't be)
    # A longer read gives way to a visitor's quick read (E10): one small read of the queue, at most every
    # QUICK_READ_LOOK_SECONDS (_ArchiveWithinRun).
    look = (lambda: _quick_waits(queues)) if quick_reads else None
    cleared: set[str] = set()  # the shares ("backfill", "visitors") the guard said yes to in this run
    while True:
        found_queue, found_bundle = queues.read(), bundles.read()
        if found_queue is None or found_bundle is None:
            report.notes.append("The bucket couldn't be read: the rest waits for the next run.")
            return
        queue, bundle = found_queue[0], found_bundle[0]
        moment = now()
        # Paid from backfill's share: backfill's reads and, since the third fix round (1 Dec 2026), visitors' re-reads.
        backfill_keys = {e.key for e in queue.entries if e.backfill or e.more}
        # Their threads waiting for Gemini wait while backfill rests for the free-tier guard (third fix round, 1 Dec
        # 2026: an extraction asks the guard as reading does, _extraction_may_start), and aren't counted as waiting
        # for a run then, so the site starts none only for them.
        held = backfill_keys if queue.backfill_held(moment) else set()
        report.bundle_threads = len(bundle.threads)
        report.gemini_waiting = sum(1 for item in bundle.threads.values()
                                    if item.extraction is None and item.entry not in held)
        if queue.resting(moment):
            report.resting = f"until {queue.resting_until} ({queue.resting_why})"
            return
        usage = queue.usage_now(moment)
        ran = (clock() - started) + ON_DEMAND_START_SECONDS  # this run's seconds, not in the queue yet
        if float(usage.get("seconds", 0.0)) + ran >= ON_DEMAND_MONTH_SECONDS:
            _rest(queues, next_month(moment), "month", report)
            return
        # While Gemini rests after a busy spell, or once it was busy in this run (fix round, 1 Dec 2026), its threads
        # wait for a later run; the archive is still read for the requests that wait.
        gemini_rests = report.gemini_busy or queue.gemini_busy(moment)
        # A visitor waiting on the page first of all (E10, 1 Dec 2026): their request's quick first read.
        quick = next((e for e in queue.waiting() if quick_due(e)), None) if quick_reads else None
        if quick is not None:
            if not _quick_turn(quick, bundle, queues, bundles, library_dir, quick_archive or archive, gemini, now,
                               clock, started, work, report, usage, ran, guard, gemini_rests):
                return
            continue
        waiting_items = [] if gemini_rests else [tid for tid in waiting_for_gemini(bundle, queue)
                                                 if bundle.threads[tid].entry not in held]
        ready = [e for e in queue.waiting() if e.read_at is None and not e.tried_lately(moment) and e.key not in refused]
        unread = next((e for e in ready if not e.backfill and not e.more), None)
        # A kind not read yet is read from the archive before the threads of re-reads and backfill waiting for Gemini
        # are extracted (third fix round, 1 Dec 2026, the review's gap (c): those a run left waiting were extracted at
        # the next before it, a wait its visitor wasn't told). Its own threads are then extracted first (lanes).
        if (waiting_items and unread is not None and _lanes(queue).get(bundle.threads[waiting_items[0]].entry, 0)
                and clock() - started < new_reading_seconds and len(bundle.threads) < ON_DEMAND_BUNDLE_MAX_THREADS):
            waiting_items = []
        if waiting_items:
            item = bundle.threads[waiting_items[0]]
            # 1 Dec 2026: a thread's calls at their worst (a hung call waits its whole timeout) must end inside the
            # run's time, or the job could run into its 45-minute limit, uncounted and holding the queue (25 Nov 2026).
            if clock() - started + max(1, _item_calls(item)) * worst_call_seconds() > ON_DEMAND_RUN_LIMIT_SECONDS:
                report.notes.append(f"This run's time is nearly up: {len(waiting_items)} thread(s) wait for Gemini in "
                                    "the next run.")
                return
            # The guard first, unless this run asked it for the thread's share already (third fix round, 1 Dec 2026).
            share = "backfill" if item.entry in backfill_keys else "visitors"
            if share not in cleared:
                may, said_yes = _extraction_may_start(share, queue, queues, moment, ran, guard, report)
                if said_yes:
                    cleared.add(share)
                if not may:
                    if share == "visitors":
                        return  # reading rests
                    continue  # backfill rests: its threads wait, visitors' are still extracted
            step, calls = clock(), report.gemini_calls
            going_on = _extract_one(waiting_items[0], bundle, queues, bundles, library_dir, gemini, now, work, report)
            _count_step(report, item.entry, item.product_type, item.entry in backfill_keys, clock() - step,
                        report.gemini_calls - calls)
            if not going_on:
                return
            if report.gemini_busy:
                continue  # Gemini's step ends here: a request whose threads were let go is done, others are read
            _finish_complete(queues, now, report)  # a request whose threads are all in is done at once
            continue
        if _finish_complete(queues, now, report):
            continue
        if clock() - started >= new_reading_seconds:
            report.notes.append("This run's time for new readings is up: the rest waits for the next run.")
            return
        # Visitors first (6 Nov 2026), and among them (1 Dec 2026) the kinds not read yet before re-reads, which start
        # only while the day's calls leave room for ON_DEMAND_BACKFILL_VISITOR_REQUESTS visitors' reads, and since the
        # third fix round (1 Dec 2026) while backfill doesn't rest (they are paid from its share) nor Gemini, the calls
        # counted with those the threads waiting for Gemini will take (_committed_calls).
        committed = _committed_calls(usage, bundle)
        room = not gemini_rests and keeps_visitors_reads(committed) and not queue.backfill_resting(moment)
        entry = (unread
                 or next((e for e in ready if not e.backfill and e.more and room), None)
                 or next((e for e in ready if e.backfill), None))
        if entry is None:
            return
        if len(bundle.threads) >= ON_DEMAND_BUNDLE_MAX_THREADS:
            _rest(queues, moment + timedelta(days=1), "full", report)
            report.notes.append(f"The bundle holds {len(bundle.threads)} threads not baked in yet: a deploy takes them "
                                "in (python -m engine.library pull-bucket).")
            return
        step = clock()
        if entry.backfill:
            # Its threads from an earlier try (since backfill queued it again: second fix round, 1 Dec 2026), and how
            # many of them still wait for Gemini.
            own = _threads_of(entry, bundle)
            unextracted = sum(1 for tid in own if bundle.threads[tid].extraction is None)
            if not _backfill_may_start(entry, queue, queues, moment, ran, len(bundle.threads), guard, report,
                                       len(own), unextracted, calls=committed):
                report.backfill_seconds += clock() - step  # backfill's time, but nothing read: no line in its log
                report.backfill_work = True
                refused.add(entry.key)
                continue
            cleared.add("backfill")
            _change_entry(queues, entry.key, lambda e: setattr(e, "started_at", moment.isoformat()))
        elif entry.more and not _holds_enough(entry, bundle):
            # A visitor's re-read: only when a backfill read could (third fix round, 1 Dec 2026). One its kind's other
            # readings filled needs no reading, nor the guard: _read_entry closes it.
            if not _reread_may_start(entry, queue, queues, moment, ran, len(bundle.threads), guard, report,
                                     calls=committed):
                report.backfill_seconds += clock() - step  # backfill's time, as a backfill read refused
                report.backfill_work = True
                refused.add(entry.key)
                continue
            cleared.add("backfill")
            # Begun: it counts in the told wait of a kind not read yet (backfill_in_progress).
            _change_entry(queues, entry.key, lambda e: setattr(e, "started_at", moment.isoformat()))
        elif not entry.more and _visitors_seconds(usage, ran, report) >= ON_DEMAND_GUARD_FREE_SECONDS:
            # Past the month's first 15,000 seconds of visitors' reading, the guard is asked (_guard_refuses_visitors,
            # E10's helper, which a quick read asks too); a no rests reading.
            if _guard_refuses_visitors(guard, moment, usage, ran, report, queues):
                return
            cleared.add("visitors")
        _read_entry(entry, queue, bundle, queues, bundles, library_dir,
                    _ArchiveWithinRun(archive, clock, started, give_way=look), now, work, report)
        _count_step(report, entry.key, entry.product_type, entry.backfill or entry.more, clock() - step)


def _quick_waits(queues: QueueStore) -> bool:
    """Whether a visitor's quick read waits (one small read of the queue): a longer read then gives way (E10)."""
    found = queues.read()
    return found is not None and any(quick_due(entry) for entry in found[0].waiting())


def _move_quick(entry: Entry, moment: datetime, **changes) -> bool | None:
    """Moves an entry's quick read on (E10): its stage and counts, and the job's time. False (no write) when it has
    none any more."""
    if not isinstance(entry.quick, dict):
        return False
    entry.quick.update(changes, at=moment.isoformat())
    return None


def quick_worst_seconds(calls: int) -> float:
    """The longest a quick read's Gemini calls can take together (E10): the minutes its calls need at
    QUICK_READ_GEMINI_PER_MINUTE, and one call at its worst (worst_call_seconds) after the last one starts. A run
    starts a quick read only while that ends inside ON_DEMAND_RUN_LIMIT_SECONDS; its archive calls are each held to the
    run's time as any read's (_ArchiveWithinRun)."""
    return 60 * (max(1, calls) // QUICK_READ_GEMINI_PER_MINUTE) + worst_call_seconds()


def _quick_turn(entry: Entry, bundle: "Bundle", queues: QueueStore, bundles: "BundleStore", library_dir: Path, archive,
                gemini, now, clock, started: float, work: Path, report: RunReport, usage: dict, ran: float, guard,
                gemini_rests: bool) -> bool:
    """A visitor's quick first read (E10, 1 Dec 2026; engine/quick_read.py): the aimed searches, the best
    QUICK_READ_THREADS threads within QUICK_READ_CALLS Gemini calls (fewer when the day has fewer left), read from the
    archive at the quick read's pace, extracted together within the free tier's minute (quick_pace), every quote
    checked word for word, slimmed as any thread read on demand, and put into the bundle in one write, with their
    extractions (a thread Gemini didn't extract waits for it there, as any). The request stays waiting: its normal read
    reads the rest of its threads after, counting these as its own. Its stage is written to the queue at each step,
    for the page (SiteReader.follow).

    Within a visitor's limits: the month's time and a resting queue are the loop's; past visitors' first
    ON_DEMAND_GUARD_FREE_SECONDS the free-tier guard is asked (a no rests reading); Gemini's calls for the day, the
    bundle's size, Gemini resting after a busy spell: no quick read (stage "none"), the normal read goes on; a run
    whose time is nearly up leaves it to the next run. Gemini busy at its threads after the quick pauses is a busy run
    (_gemini_busy): the threads wait in the bundle, and Gemini rests. Whether the run goes on."""
    from engine.extract import Extraction
    from engine.gold import unlabelled_gold_ids
    from engine.models import Thread
    from engine.quick_read import read_quickly

    moment = now()
    key = entry.key

    def none(why: str) -> bool:
        _change_entry(queues, key, lambda e: _move_quick(e, moment, stage=QUICK_NONE, why=why))
        report.notes.append(f"No quick read for {entry.product_type} ({why}): its normal read goes on.")
        return True

    if gemini_rests:
        return none("Gemini rests after a busy spell")
    if len(bundle.threads) >= ON_DEMAND_BUNDLE_MAX_THREADS:
        return none("the bundle is full")
    calls = min(QUICK_READ_CALLS, ON_DEMAND_GEMINI_CALLS_A_DAY - int(usage.get("gemini_calls", 0)))
    if calls < 1:
        return none("Gemini's calls for the day are used")
    if clock() - started + quick_worst_seconds(calls) > ON_DEMAND_RUN_LIMIT_SECONDS:
        report.notes.append(f"This run's time is nearly up: the quick read of {entry.product_type} waits for the next "
                            "run.")
        return False
    if _guard_refuses_visitors(guard, moment, usage, ran, report, queues, extra_seconds=QUICK_READ_MINUTES * 60):
        return False
    try:
        query = entry.query()
    except ValueError:
        return none("it no longer fits module 1")
    report.visitor_work = True
    tries = int(entry.quick.get("tries") or 0) + 1
    _change_entry(queues, key, lambda e: _move_quick(e, moment, stage="searching", tries=tries))
    saved = {path.stem for path in (library_dir / "threads").glob("*.json")}
    skip = saved | set(bundle.threads) | unlabelled_gold_ids() | set(REMOVED_THREADS)
    folder = work / "quick"
    shutil.rmtree(folder, ignore_errors=True)
    said: dict = {"stage": "searching"}

    def step(stage: str, **detail) -> None:
        """The page's progress: each stage, and while reading, the threads chosen and read so far (never a write that
        changes nothing). "done" waits for the bundle's write."""
        if stage == "done":
            return
        moved = {"stage": stage, **({k: detail[k] for k in ("threads", "read") if k in detail}
                                    if stage == "reading" else {})}
        if moved == said:
            return
        said.clear()
        said.update(moved)
        _change_entry(queues, key, lambda e: _move_quick(e, now(), **moved))

    wishes = getattr(entry, "wishes", None) or entry.needs  # the defining wishes, when module 1 hands them over (E5)
    within = _ArchiveWithinRun(archive, clock, started)
    with quick_pace(archive, gemini):
        read = read_quickly(query, within, gemini, work_dir=folder, skip=skip, threads=QUICK_READ_THREADS,
                            calls=calls, wishes=wishes, workers=QUICK_READ_GEMINI_WORKERS, clock=clock, on_step=step)
    report.quick_reads.append(entry.product_type)
    report.gemini_calls += read.gemini_calls
    report.threads_read += len(read.read)
    report.extracted += len(read.extracted)
    report.quotes_kept += read.quotes_kept
    report.quotes_dropped += read.quotes_dropped
    report.failures += sum(1 for why in read.failed.values() if why.startswith("not read"))

    def count(queue: Queue):
        queue_usage = queue.usage_now(now())
        queue_usage["gemini_calls"] = int(queue_usage.get("gemini_calls", 0)) + read.gemini_calls
        if read.extracted:  # Gemini answered: a busy spell is over
            queue.gemini_busy_runs, queue.gemini_busy_since = 0, None

    if read.gemini_calls:
        queues.change(count)
    items: dict[str, Item] = {}
    for tid in read.read:
        item = Item(thread=read.threads[tid], extraction=read.extractions.get(tid), entry=key,
                    product_type=entry.product_type, added_at=moment.isoformat())
        if item.extraction is not None:
            slim_text, why = slimmed(Thread.model_validate_json(item.thread),
                                     Extraction.model_validate_json(item.extraction), entry.product_type, library_dir,
                                     now(), entry.needs)
            if slim_text is None:
                report.whole += 1
                if why and why not in report.notes:
                    report.notes.append(why)
            else:
                item.thread, item.slimmed = slim_text, True
                report.slimmed += 1
        items[tid] = item
    if items and bundles.change(lambda b: b.threads.update(items)) is None:
        report.notes.append("The bundle couldn't be written: the quick read's threads are read again by the normal "
                            "read.")
        return none("the bundle couldn't be written")
    found = sum(1 for item in items.values() if item.extraction is not None)
    _change_entry(queues, key, lambda e: _move_quick(e, now(), stage=QUICK_DONE if found else QUICK_NONE,
                                                       threads=len(read.chosen), read=len(read.read), found=found))
    busy = [tid for tid in read.busy if tid in items]
    if busy:  # Gemini was busy after the quick pauses: a busy run, as for any thread (its threads wait in the bundle)
        _gemini_busy(busy[0], queues, bundles, now, report, read.failed.get(busy[0], ""))
    if read.stopped:  # Gemini's allowance for the day is used up: no more extraction today
        _rest(queues, next_gemini_reset(now()), "gemini", report)
        report.notes.append("Gemini's free allowance for the day is used up: the rest wait for tomorrow.")
        return False
    return True


def _guard_refuses_visitors(guard, moment: datetime, usage: dict, ran: float, report: RunReport, queues: QueueStore,
                            extra_seconds: float = ON_DEMAND_PRODUCT_MINUTES * 60) -> bool:
    """Before a visitor's read: past the month's first ON_DEMAND_GUARD_FREE_SECONDS of visitors' reading, whatever their
    reservation (fix round, 1 Dec 2026: a reservation grown to the whole month after a busy one never asked the guard
    all month), the free-tier guard is asked; when it says no (or can't read), reading rests 6 hours, never past the
    month's end (fix round, 6 Nov 2026: an hour after a failed reading started the paid job again every hour). Whether
    it said no. A quick first read asks it too (E10), for its own `extra_seconds`."""
    if _visitors_seconds(usage, ran, report) < ON_DEMAND_GUARD_FREE_SECONDS:
        return False
    verdict = _ask(guard, moment, float(usage.get("seconds", 0.0)) + ran, report, extra_seconds=extra_seconds)
    if verdict.yes:
        return False
    report.visitor_work = True
    _rest(queues, min(moment + timedelta(hours=ON_DEMAND_GUARD_REST_HOURS), next_month(moment)), "guard", report)
    report.notes.append(f"Past visitors' first {ON_DEMAND_GUARD_FREE_SECONDS:,} seconds this month, the free-tier "
                        f"guard said no ({verdict.why}): reading rests.")
    return True


def waiting_for_gemini(bundle: Bundle, queue: Queue) -> list[str]:
    """The bundle's threads waiting for Gemini, visitors' first (6 Nov 2026), theirs for a kind not read yet before a
    re-read's (1 Dec 2026), and among them those Gemini has been busy at fewer times first (fix round, 1 Dec 2026: a
    thread it always fails at never holds up the rest), each kind in the bundle's order."""
    lane = _lanes(queue)
    waiting = [tid for tid, item in bundle.threads.items() if item.extraction is None]
    return sorted(waiting, key=lambda tid: (lane.get(bundle.threads[tid].entry, 0), bundle.threads[tid].busy))


def _lanes(queue: Queue) -> dict[str, int]:
    """Each request's lane for Gemini, by its key: 0 for a visitor's kind not read yet (or a thread whose request is
    gone), 1 for a visitor's re-read, 2 for backfill."""
    return {entry.key: 2 if entry.backfill else 1 if entry.more else 0 for entry in queue.entries}


def _committed_calls(usage: dict, bundle: Bundle) -> int:
    """The day's Gemini calls spent, and those the bundle's threads waiting for Gemini will take (third fix round,
    1 Dec 2026): reads paid from backfill's share leave room for visitors' reads counted so."""
    return int(usage.get("gemini_calls", 0)) + sum(_item_calls(item) for item in bundle.threads.values()
                                                   if item.extraction is None)


def _count_step(report: RunReport, key: str, product_type: str, backfill: bool, seconds: float,
                calls: int = 0) -> None:
    """A step's time: backfill's (in its product's log line; a visitor's re-read's too since the third fix round,
    1 Dec 2026: it is paid from backfill's share), or a visitor's."""
    if backfill:
        report.log_backfill(key, product_type, seconds, calls)
    else:
        report.visitor_work = True


def _visitors_seconds(usage: dict, ran: float, report: RunReport) -> float:
    """Visitors' seconds this month: the month's less backfill's, this run's so far included."""
    return (float(usage.get("seconds", 0.0)) - float(usage.get("backfill_seconds", 0.0))
            + ran - report.backfill_seconds)


def _ask(guard, now: datetime, reader_seconds: float, report: RunReport | None = None,
         extra_seconds: float = ON_DEMAND_PRODUCT_MINUTES * 60):
    """The free-tier guard's verdict for a read of `extra_seconds` (one request's, unless more must be kept for
    visitors); no guard, or a guard that fails, is a no."""
    from engine.free_tier import Verdict

    if report is not None:
        report.guard_asked = True
    if guard is None:
        return Verdict(False, "no free-tier guard", None, None, failed=True)
    try:
        return guard.allows(now, extra_seconds=extra_seconds, reader_seconds=reader_seconds)
    except Exception as error:  # fail closed
        return Verdict(False, f"the guard failed ({type(error).__name__})", None, None, failed=True)


def _backfill_may_start(entry: Entry, queue: Queue, queues: QueueStore, moment: datetime, ran: float, threads: int,
                        guard, report: RunReport, read_before: int = 0, waiting_before: int = 0,
                        calls: int | None = None) -> bool:
    """Before a backfill read: its product type not read lately nor waiting for a visitor, backfill's own limits
    (backfill_stop, this run's seconds counted), then the free-tier guard. When any says no, the backfill is taken off
    the queue (a later hour queues one again) and, but for its type, backfill rests; visitors' reading goes on.

    Only what backfill created is taken off (fix round, 1 Dec 2026: the review's critic found a visitor's done record
    deleted with it). A request whose earlier try read threads (`read_before`, its threads in the bundle since it was
    queued, again if backfill queued a done record: a round cut short by a busy archive) is closed with them, so the
    30-day rule still holds its kind back; while some of them still wait for Gemini (`waiting_before`) it is marked
    read instead, and closed once they are extracted or let go (second fix round, 1 Dec 2026, the critic's finding 2:
    closed at once, it left them waiting with no record, and no run starts for those). A done record backfill had
    queued again whose tries read nothing since is put back exactly as it was (Entry.before), a visitor's with its
    asked mark, had, found and done_at (second fix round: the visitor's own threads, still in the bundle, had counted
    as read by the backfill).

    The guard is asked about the read and about the rest of visitors' reservation this month (fix round, 6 Nov 2026,
    from the code and cost reviews; visitors_reservation, at least ON_DEMAND_GUARD_FREE_SECONDS, since 1 Dec 2026), at
    the reader's size, so backfill never takes the room visitors' reads need later in the month: their first
    ON_DEMAND_GUARD_FREE_SECONDS never ask the guard, and past them their reads would find the room gone. A no, or a
    reading that failed, rests backfill for ON_DEMAND_GUARD_BACKFILL_REST_HOURS (a day: each try starts the paid
    job)."""
    if type_taken(queue, entry, moment):
        why, until = None, None
        report.notes.append(f"A backfill read of {entry.product_type} isn't needed: the type was read lately or a "
                            "visitor waits for it.")
    elif queue.backfill_resting(moment):
        why, until = queue.backfill_resting_why or "resting", _time(queue.backfill_resting_until)
    else:
        stop = backfill_stop(queue, moment, run_seconds=ran, run_backfill=report.backfill_seconds,
                             bundle_threads=threads, calls=calls)
        if stop is None:
            verdict, kept = _backfill_verdict(guard, queue, moment, ran, report)
            if verdict.yes:
                return True
            stop = "guard", moment + timedelta(hours=ON_DEMAND_GUARD_BACKFILL_REST_HOURS)
            report.notes.append(f"The free-tier guard said no to a backfill read, with {kept:,.0f} of visitors' "
                                f"seconds kept ({verdict.why}): backfill rests until {stop[1].isoformat()}.")
        else:
            report.notes.append(f"A backfill read of {entry.product_type} can't start ({stop[0]}): backfill rests "
                                f"until {stop[1].isoformat()}.")
        why, until = stop

    def drop(waiting: Queue):
        mine = waiting.find(entry.key)
        if mine is not None and mine.status == "waiting" and mine.backfill:
            if mine.tries and read_before:
                note = f"{read_before} threads read: its next try wasn't allowed"
                if waiting_before:  # read with what it has: it waits for their extraction (_finish_complete)
                    mine.read_at, mine.note = moment.isoformat(), note
                else:
                    mine.finish(moment, found=read_before, note=note)
            elif mine.before is not None:
                waiting.entries[waiting.entries.index(mine)] = Entry.from_json(mine.before)
            else:
                waiting.entries.remove(mine)
        if why is not None:
            waiting.rest_backfill(until, why)

    queues.change(drop)
    return False


def _extraction_may_start(share: str, queue: Queue, queues: QueueStore, moment: datetime, ran: float, guard,
                          report: RunReport) -> tuple[bool, bool]:
    """Before a run's first extraction of a share's threads waiting for Gemini, unless the run's reading asked the
    free-tier guard for that share already (third fix round, 1 Dec 2026, the coordinator's call on open item 1: runs
    started only for such threads never asked it, and the reviewers' worst month of them billed 22,680 seconds, 24.7%
    of ON_DEMAND_MONTH_SECONDS, over the 10% the coordinator set). Backfill's threads (a visitor's re-read's too: paid
    from backfill's share) are asked about as a backfill read is (_backfill_verdict, visitors' reservation kept), and a
    no rests backfill ON_DEMAND_GUARD_BACKFILL_REST_HOURS, its threads waiting meanwhile; a visitor's, past the month's
    first ON_DEMAND_GUARD_FREE_SECONDS of visitors' reading, as a visitor's read is, and a no rests reading
    ON_DEMAND_GUARD_REST_HOURS. (Whether the extraction may start, whether the guard said yes.)"""
    usage = queue.usage_now(moment)
    if share == "backfill":
        verdict, kept = _backfill_verdict(guard, queue, moment, ran, report)
        if verdict.yes:
            return True, True
        until = moment + timedelta(hours=ON_DEMAND_GUARD_BACKFILL_REST_HOURS)
        queues.change(lambda waiting: waiting.rest_backfill(until, "guard"))
        report.backfill_work = True
        report.notes.append(f"The free-tier guard said no to extracting backfill's threads waiting for Gemini, with "
                            f"{kept:,.0f} of visitors' seconds kept ({verdict.why}): they wait, and backfill rests "
                            f"until {until.isoformat()}.")
        return False, False
    if _visitors_seconds(usage, ran, report) < ON_DEMAND_GUARD_FREE_SECONDS:
        return True, False
    verdict = _ask(guard, moment, float(usage.get("seconds", 0.0)) + ran, report)
    if verdict.yes:
        return True, True
    report.visitor_work = True
    _rest(queues, min(moment + timedelta(hours=ON_DEMAND_GUARD_REST_HOURS), next_month(moment)), "guard", report)
    report.notes.append(f"Past visitors' first {ON_DEMAND_GUARD_FREE_SECONDS:,} seconds this month, the free-tier "
                        f"guard said no to extracting their threads waiting for Gemini ({verdict.why}): reading rests.")
    return False, False


def _backfill_verdict(guard, queue: Queue, moment: datetime, ran: float, report: RunReport):
    """The free-tier guard's verdict on a read paid from backfill's share, asked about the read and about the rest of
    visitors' reservation this month (_backfill_may_start); and those seconds kept for visitors."""
    usage = queue.usage_now(moment)
    kept = max(0.0, visitors_reservation(queue, moment) - _visitors_seconds(usage, ran, report))
    verdict = _ask(guard, moment, float(usage.get("seconds", 0.0)) + ran, report,
                   extra_seconds=ON_DEMAND_PRODUCT_MINUTES * 60 + kept)
    return verdict, kept


def _reread_may_start(entry: Entry, queue: Queue, queues: QueueStore, moment: datetime, ran: float, threads: int,
                      guard, report: RunReport, calls: int | None = None) -> bool:
    """Before a visitor's re-read (Entry.more; third fix round, 1 Dec 2026, the coordinator's call: re-reads are paid
    from backfill's share, as DEPLOY.md says; the review found them paid from visitors' first seconds, unguarded, past
    every limit of backfill's): backfill's own limits (backfill_stop, this run's seconds counted), then the free-tier
    guard with what is left of visitors' reservation kept, as before a backfill read. Its seconds are backfill's
    (_count_step). A no rests backfill as it would for a backfill read, never visitors' reading, and the re-read
    waits for its visitor; but at backfill's bundle line, which only a deploy lowers, every visitor's re-read not
    begun makes way (Queue.make_way), so none is told a wait it can't keep."""
    stop = backfill_stop(queue, moment, run_seconds=ran, run_backfill=report.backfill_seconds, bundle_threads=threads,
                         calls=calls)
    if stop is None:
        verdict, kept = _backfill_verdict(guard, queue, moment, ran, report)
        if verdict.yes:
            return True
        stop = "guard", moment + timedelta(hours=ON_DEMAND_GUARD_BACKFILL_REST_HOURS)
        report.notes.append(f"The free-tier guard said no to a re-read of {entry.product_type}, with {kept:,.0f} of "
                            f"visitors' seconds kept ({verdict.why}): backfill rests until {stop[1].isoformat()}.")
    elif stop[0] == "bundle":
        report.notes.append(f"A re-read of {entry.product_type} can't start (bundle): the re-reads not begun make way, "
                            f"and backfill rests until {stop[1].isoformat()}.")
    else:
        report.notes.append(f"A re-read of {entry.product_type} can't start ({stop[0]}): it waits, and backfill rests "
                            f"until {stop[1].isoformat()}.")
    why, until = stop

    def rest(waiting: Queue):
        if why == "bundle":
            for other in waiting.rereads_not_begun(moment):
                waiting.make_way(other, moment)
        waiting.rest_backfill(until, why)

    queues.change(rest)
    return False


def _let_go_of_old_threads(bundles: BundleStore, now: datetime, report: RunReport) -> None:
    """The bundle lets go of the threads read from the archive more than ARCHIVE_TEXT_KEPT_DAYS ago (a deploy has
    usually baked them in long before)."""
    gone: list[str] = []

    def drop(bundle: Bundle):
        gone[:] = [tid for tid, item in bundle.threads.items() if _past_keeping(item, now)]
        for tid in gone:
            del bundle.threads[tid]
        if not gone:
            return False

    bundles.change(drop)
    if gone:
        report.notes.append(f"Let go of {len(gone)} thread(s) read from the archive over {ARCHIVE_TEXT_KEPT_DAYS} days "
                            "ago.")


def _change_entry(queues: QueueStore, key: str, change: Callable[[Entry], object]) -> None:
    """Changes one entry of the queue, read afresh; nothing when it is gone."""
    def edit(queue: Queue):
        entry = queue.find(key)
        if entry is None:
            return False
        change(entry)

    queues.change(edit)


def _rest(queues: QueueStore, until: datetime, why: str, report: RunReport) -> None:
    queues.change(lambda queue: queue.rest(until, why))
    report.resting = f"until {until.isoformat()} ({why})"


def _threads_of(entry: Entry, bundle: Bundle) -> list[str]:
    """The bundle's threads read for `entry` (its key's, never one of Noemi's removed threads). For a done record that
    backfill queued again (Entry.before), only those read since then (second fix round, 1 Dec 2026): its record's had
    counts the earlier ones already, so when no deploy came between its two reads they were counted again as found."""
    since = _time((entry.before or {}).get("done_at"))
    return [tid for tid, item in bundle.threads.items()
            if item.entry == entry.key and tid not in REMOVED_THREADS
            and (since is None or (_time(item.added_at) or since) > since)]


def _since_queued(entry: Entry, bundle: Bundle, tids: Iterable[str]) -> list[str]:
    """Of `tids` (the bundle's threads read for `entry`), those read since it was queued (1 Dec 2026): all of them for
    a first reading, for one queued again those read after its last reading was done (Entry.wait_again keeps that
    time). A visitor's request queued again counts its earlier readings' threads still in the bundle among what it
    found (Queue.add), but they are not this reading's: they take none of its threads or Gemini calls, and a reading
    that adds none waits ON_DEMAND_READ_AGAIN_DAYS (Entry.thin_due)."""
    since = _time(entry.done_at)
    return [tid for tid in tids if since is None or (_time(bundle.threads[tid].added_at) or since) > since]


def _finish_complete(queues: QueueStore, now, report: RunReport) -> bool:
    """Marks done every waiting request whose threads were read and are all in the bundle with their extraction (a
    thread let go after failing counts for nothing, and so does one of Noemi's removed threads, config.REMOVED_THREADS:
    round 3's fixer, 6 Nov 2026), its threads since it was queued again if backfill did (_threads_of); whether any
    was. One whose threads were all let go before Gemini extracted any (a
    busy Gemini, or failed tries) closes as failed (second fix round, 1 Dec 2026: it closed as read with nothing found,
    held ON_DEMAND_READ_AGAIN_DAYS though only Gemini had failed): read again after ON_DEMAND_RETRY_DAYS. Judged by
    this reading's own threads (_since_queued; third fix round, 1 Dec 2026, the review's finding 4): a visitor's
    request queued again whose new threads were all let go closed as read, its earlier reading's still in the bundle.
    A re-read that made way after a run touched it (Queue.make_way, FX2, 1 Dec 2026) is closed so too when its threads
    are in, and let go (Queue.let_go) when it has none of this reading's."""
    bundle_found = BundleStore(queues.bucket).read()
    if bundle_found is None:
        return False
    bundle = bundle_found[0]
    done: list[str] = []
    gone: list[str] = []  # re-reads that made way with no thread of their own: let go, not done (FX2)

    def finish(queue: Queue):
        done.clear()
        gone.clear()
        for entry in queue.waiting():
            if entry.read_at is None:
                continue
            mine = _threads_of(entry, bundle)
            since = _since_queued(entry, bundle, mine)
            if not since and entry.note == MADE_WAY_NOTE:  # made way with no thread of its own (FX2)
                queue.let_go(entry, now())
                gone.append(entry.product_type)
            elif not since:  # it read threads (mark: none read closes it at once), all let go since
                entry.finish(now(), found=len(mine), failed=True, added=0,
                             note="its threads were let go before Gemini extracted any")
                done.append(entry.product_type)
            elif all(bundle.threads[tid].extraction is not None for tid in mine):
                entry.finish(now(), found=len(mine), note=f"{len(mine)} threads read and extracted",
                             added=len(since))
                done.append(entry.product_type)
        if not done and not gone:
            return False

    queues.change(finish)
    report.requests_done += done
    return bool(done or gone)


def _read_entry(entry: Entry, queue: Queue, bundle: Bundle, queues: QueueStore, bundles: BundleStore,
                library_dir: Path, archive, now, work: Path, report: RunReport) -> None:
    """Finds and reads one waiting request's threads from the archive, into the bundle (waiting for Gemini), then
    marks it read in the queue (or done, when the library has enough threads about it already or none were found).

    Within the wait the visitor is told (4 Nov 2026, Noemi's "Keep 25 min"): the searches are at most
    ON_DEMAND_SEARCH_CALLS calls (engine.sources.search_archive: the advice searches before the title searches for a
    common word), and the threads read are the mix's that fit ON_DEMAND_CALLS_PER_PRODUCT Gemini calls (within_calls),
    those read on an earlier try counted; a thread whose comments turn out more than its post counted, past the calls
    left, isn't kept.

    A round of searches cut short (some failed: Arctic Shift busy) that leaves the request with fewer than
    ON_DEMAND_READ_THREADS threads (the library's 6 until 1 Dec 2026), and calls to spare, keeps it waiting, one try
    more (4 Nov 2026: such rounds had closed requests with 2 threads): the next try reads the rest of the mix, never the
    threads read already, which keep their places in it when the searches find them again; after ON_DEMAND_MAX_TRIES it
    is closed with what it has. A backfill gets ON_DEMAND_BACKFILL_TRIES (1 Dec 2026, the coordinator's call: it had
    none), its next try asking backfill's limits and the free-tier guard again (_backfill_may_start); so does an
    archive that couldn't be searched at all. A read whose archive part reached the run's limit (`archive` an
    _ArchiveWithinRun that stopped: fix round, 1 Dec 2026) is cut short too, keeping what it read."""
    from engine.arctic_shift import ArcticShiftError
    from engine.gold import GoldThreadError, unlabelled_gold_ids
    from engine.library import _save
    from engine.sources import ArchiveSource, for_request

    moment = now()
    key = entry.key
    # Its threads from an earlier try (since backfill queued it again: _threads_of). While any of them waits for Gemini
    # it is never closed (second fix round, 1 Dec 2026, from the critic's finding 2: no run starts for a thread whose
    # request is done, as a run stops when nothing waits): it is marked read with what it has instead, and closed once
    # they are extracted or let go (_finish_complete).
    own = set(_threads_of(entry, bundle))
    own_waiting = any(bundle.threads[tid].extraction is None for tid in own)

    def close(mine: Entry, **how) -> None:
        if own_waiting:
            mine.read_at = moment.isoformat()
        else:
            mine.finish(moment, **how)

    try:
        query = entry.query()
    except ValueError:
        _change_entry(queues, key, lambda e: close(e, found=0, failed=True, note="no longer fits module 1"))
        return
    if _holds_enough(entry, bundle):
        _change_entry(queues, key, lambda e: close(e, found=0, note=ENOUGH_NOTE))
        if not own_waiting:
            report.requests_done.append(entry.product_type)
        return
    source = ArchiveSource(archive, max_calls=ON_DEMAND_SEARCH_CALLS)

    def gave_way() -> bool:
        """A visitor's quick read came first (E10): this read is taken up again after it, no try counted."""
        if not getattr(archive, "yielded", False):
            return False
        report.notes.append(f"The reading of {entry.product_type} gave way to a visitor's quick read: taken up again "
                            "after it.")
        return True

    try:
        ranked = source.rank_candidates(query)
    except ArcticShiftError:
        if gave_way():
            return
        report.failures += 1

        def failed(mine: Entry):
            mine.tries, mine.tried_at = mine.tries + 1, moment.isoformat()
            if mine.tries >= _tries(mine):  # a backfill's tries are fewer (1 Dec 2026: it had only one)
                close(mine, found=0, failed=True, note="the archive couldn't be searched")

        _change_entry(queues, key, failed)
        if getattr(archive, "stopped", False):
            report.notes.append(f"This run's time for the archive is up: {entry.product_type} is tried again later.")
        else:
            report.notes.append(f"Arctic Shift couldn't be searched for {entry.product_type}: tried again later.")
        return
    if gave_way():
        return
    saved = {path.stem for path in (library_dir / "threads").glob("*.json")}
    skip = saved | set(bundle.threads) | unlabelled_gold_ids() | set(REMOVED_THREADS)  # Noemi's removed two, 5 Nov 2026
    # Read on an earlier try (4 Nov 2026), never a removed thread: it takes no place among the request's own threads,
    # nor any of its Gemini calls (round 3, 6 Nov 2026, from the rules review of fix 2), and is never read again (fix 1).
    # Only this reading's tries count (1 Dec 2026, _since_queued): a request queued again reads up to
    # ON_DEMAND_READ_THREADS more, its earlier readings' threads never read again.
    mine = set(_since_queued(entry, bundle, [tid for tid, item in bundle.threads.items()
                                             if item.entry == key and tid not in REMOVED_THREADS]))
    fresh = [post for post in ranked if _plain_id(post) not in skip or _plain_id(post) in mine]
    if entry.refresh:  # the library's threads are old: only threads posted since count (an unknown date isn't old)
        oldest = _years_before(moment, ON_DEMAND_OLD_YEARS)
        fresh = [post for post in fresh if not _posted_before(post, oldest)]
    spent = sum(_item_calls(bundle.threads[tid]) for tid in mine)  # Gemini calls of the threads read on earlier tries
    chosen = within_calls(query, fresh, spent=spent, wanted=ON_DEMAND_READ_THREADS - len(mine), mine=mine)
    room = ON_DEMAND_CALLS_PER_PRODUCT - spent - sum(estimated_calls(post) for post in chosen)
    # Cut short: searches failed, and the request has fewer threads than a whole round reads, with Gemini calls to
    # spare for more. Tried again unless this was its last try (a backfill's tries are fewer: _tries).
    cut_short = bool(source.failed) and len(mine) + len(chosen) < ON_DEMAND_READ_THREADS and room > 0
    again = cut_short and entry.tries + 1 < _tries(entry)
    read: dict[str, Item] = {}
    for post in chosen:
        post_id = _plain_id(post)
        try:
            thread = _save(for_request(archive.get_thread(post_id, post["subreddit"]), query), work)
        except (ArcticShiftError, ValueError, GoldThreadError):
            if gave_way():
                return  # what it read is in the client's 48-hour cache: read again after the quick read, no call
            report.failures += 1
            continue
        calls = thread_calls(thread)
        if spent + calls > ON_DEMAND_CALLS_PER_PRODUCT:  # more comments than its post counted: past the calls left
            report.notes.append(f"A {entry.product_type} thread had more comments than its post said: left unread, "
                                "to keep the request inside its Gemini calls.")
            continue
        spent += calls
        text = (work / "threads" / f"{thread.id}.json").read_text(encoding="utf-8")
        read[thread.id] = Item(thread=text, extraction=None, entry=key, product_type=entry.product_type,
                               added_at=moment.isoformat())
    # The run's time for the archive ran out (fix round, 1 Dec 2026): cut short when it left the request with fewer
    # threads than a whole round reads and Gemini calls to spare, whatever the searches found.
    stopped = getattr(archive, "stopped", False)
    if stopped:
        cut_short = len(mine) + len(read) < ON_DEMAND_READ_THREADS and spent < ON_DEMAND_CALLS_PER_PRODUCT
        again = cut_short and entry.tries + 1 < _tries(entry)
    if read:
        if bundles.change(lambda b: b.threads.update(read)) is None:
            report.notes.append("The bundle couldn't be written: these threads are read again next time.")
            return
    report.threads_read += len(read)
    report.requests_read.append(entry.product_type)
    if cut_short:
        report.notes.append((f"This run's time for the archive is up: {entry.product_type} is " if stopped else
                             f"Arctic Shift's searches for {entry.product_type} were cut short: ")
                            + ("tried again later." if again else "closed with what it has."))

    # Nothing new: none read now, none on this reading's earlier tries (`mine`). A visitor's request queued again
    # counts its earlier readings' threads as found, but closes at once (third fix round, 1 Dec 2026: it waited for
    # _finish_complete and closed as "3 threads read and extracted").
    def mark(waiting: Entry):
        if cut_short:
            waiting.tries, waiting.tried_at = waiting.tries + 1, moment.isoformat()
        if again:
            return  # still waiting: the next try reads the rest
        waiting.read_at = moment.isoformat()
        if not read and not mine:
            waiting.finish(moment, found=len(own), added=0, note="no new threads in the archive")

    _change_entry(queues, key, mark)
    if not read and not mine and not again:
        report.requests_done.append(entry.product_type)


def _holds_enough(entry: Entry, bundle: Bundle) -> bool:
    """Whether a visitor's request needs no reading: its kind holds enough threads already, the library's when it was
    queued and those the bundle holds for its other requests. Noemi's removed threads never count among them (round 3,
    6 Nov 2026, from the rules review of fix 2), and neither do its own, read on an earlier try (fix round, 1 Dec 2026):
    since D5 (a) a read takes up to 8 threads, and a try cut short with 6 was closed at its next as ENOUGH_NOTE, unread
    and found 0. A backfill (6 Nov 2026) is for an answer with fewer than 3 picks, whatever its threads, and a
    fast-moving kind whose threads are old wants newer ones: they are read all the same. A visitor's thin answer
    (1 Dec 2026) is read until its kind holds ON_DEMAND_THIN_MIN_THREADS, whatever the bar, and a re-read until it holds
    ON_DEMAND_THIN_MOST_THREADS (closed so before the free-tier guard is asked: _read_until_done). A request that names
    wishes counts only the bundle's threads about the product as wished, as its `had` counts the library's (the review
    of 5 Dec 2026, finding 2: a plain wallet's reading closed a leather wallet waiting behind it, unread)."""
    if entry.refresh or entry.backfill:
        return False
    extracted = _wished_in_bundle(entry, [tid for tid in bundle.extracted(entry.product_type)
                                          if tid not in REMOVED_THREADS and bundle.threads[tid].entry != entry.key],
                                  bundle)
    if entry.more:
        enough = ON_DEMAND_THIN_MOST_THREADS
    elif entry.thin:
        enough = max(ON_DEMAND_MIN_THREADS, ON_DEMAND_THIN_MIN_THREADS)
    else:
        enough = ON_DEMAND_MIN_THREADS
    return entry.had + len(extracted) >= enough


def _wished_in_bundle(entry: Entry, ids: list[str], bundle: Bundle) -> list[str]:
    """Of the bundle's threads `ids`, those about the product as the entry wishes it: every thread for a request that
    names no wishes; else those whose titles show every wish (engine.wishes.thread_about, as the site counts the
    library's: pipeline.wished_threads, finding 23). The wishes are read again from the wished product's name ("leather
    wallet"), then as a part it comes with ("water bottle with a straw lid"); a name module 1 no longer reads a wish in
    counts every thread, as before the merge of 5 Dec 2026. A thread whose title can't be read doesn't count."""
    if not entry.wishes:
        return ids
    from engine.wishes import request_wishes, thread_about  # here: module 1's, read only for a request with wishes

    wishes = (request_wishes(" ".join([*entry.wishes, entry.product_type]), entry.product_type)
              or request_wishes(f"{entry.product_type} with a {' and '.join(entry.wishes)}", entry.product_type))
    if not wishes:
        return ids
    about = []
    for tid in ids:
        try:
            title = json.loads(bundle.threads[tid].thread).get("title")
        except (ValueError, TypeError, AttributeError):
            continue
        if isinstance(title, str) and thread_about(wishes, title):
            about.append(tid)
    return about


def _tries(entry: Entry) -> int:
    """The tries a request's reading gets when the archive is busy or can't be searched: ON_DEMAND_MAX_TRIES for a
    visitor's, ON_DEMAND_BACKFILL_TRIES for a backfill (1 Dec 2026; it had one until then)."""
    return ON_DEMAND_BACKFILL_TRIES if entry.backfill else ON_DEMAND_MAX_TRIES


def _plain_id(post: dict) -> str:
    return str(post["id"]).removeprefix("t3_")


def thread_calls(thread) -> int:
    """The Gemini calls a thread's extraction takes: one a part of PART_COMMENTS of the comments the extractor reads
    (engine.extract.shown_comment_ids: at most EXTRACT_MAX_COMMENTS), at least one (_extract_one counts them so too)."""
    from engine.extract import shown_comment_ids
    from engine.gemini_extract import PART_COMMENTS

    return max(1, math.ceil(len(shown_comment_ids(thread)) / PART_COMMENTS))


def estimated_calls(post: dict) -> int:
    """The Gemini calls a thread will take, from the comments its post counts, before it is read (4 Nov 2026): a thread
    of 150 comments or more (EXTRACT_MAX_COMMENTS) is 4 calls of 40, one of 40 or fewer is 1."""
    from engine.gemini_extract import PART_COMMENTS

    return max(1, math.ceil(min(int(post.get("num_comments") or 0), EXTRACT_MAX_COMMENTS) / PART_COMMENTS))


def _item_calls(item: "Item") -> int:
    """The Gemini calls of a thread already in the bundle (read on an earlier try)."""
    from engine.models import Thread

    try:
        return thread_calls(Thread.model_validate_json(item.thread))
    except ValueError:  # a thread file that doesn't load is let go of before Gemini sees it
        return 0


def within_calls(query: ParsedQuery, ranked: list[dict], spent: int = 0, wanted: int = ON_DEMAND_READ_THREADS,
                 mine: set[str] | frozenset[str] = frozenset(),
                 budget: int = ON_DEMAND_CALLS_PER_PRODUCT) -> list[dict]:
    """The threads to read for a request (4 Nov 2026, Noemi's "Keep 25 min"): the library's mix of the ranked posts
    (engine.sources.choose_mix: its shares of thread kinds, then the best of the rest, ON_DEMAND_READ_THREADS in all),
    best first, each taken while its extraction (estimated_calls) still fits the request's Gemini calls, `budget` less
    the `spent` on the threads read for it before (`mine`, never taken again); then, for the places left, the next best
    posts that fit, as many from each community as the mix allows. At most `wanted`.

    The told wait counted 15 calls a request until 1 Dec 2026, and six threads; since D5 (a) it is up to 8 threads
    within 30 calls (config.ON_DEMAND_CALLS_PER_PRODUCT). The advice searches find big threads, and eight of 150
    comments would be 32 calls: a request reads, say, its seven biggest advice threads (28 calls) and a small one."""
    from engine.config import MAX_THREADS_PER_SUBREDDIT
    from engine.sources import _subreddit, choose_mix

    mix = choose_mix(query, ranked, total=ON_DEMAND_READ_THREADS, mix=LIBRARY_MIX)
    in_mix = {_plain_id(post) for post in mix}
    communities = max(1, len(query.subreddits))
    per_subreddit = max(MAX_THREADS_PER_SUBREDDIT, math.ceil(ON_DEMAND_READ_THREADS / communities))
    taken = {_subreddit(post): 0 for post in ranked}
    for post in ranked:
        if _plain_id(post) in mine:
            taken[_subreddit(post)] += 1
    chosen: list[dict] = []
    room = budget - spent
    for post in mix + [post for post in ranked if _plain_id(post) not in in_mix]:
        if len(chosen) >= wanted:
            break
        if _plain_id(post) in mine or estimated_calls(post) > room:
            continue
        if _plain_id(post) not in in_mix and taken[_subreddit(post)] >= per_subreddit:
            continue
        chosen.append(post)
        taken[_subreddit(post)] += 1
        room -= estimated_calls(post)
    return chosen


def _extract_one(tid: str, bundle: Bundle, queues: QueueStore, bundles: BundleStore, library_dir: Path, gemini, now,
                 work: Path, report: RunReport) -> bool:
    """Extracts one thread waiting in the bundle, within Gemini's free allowance: checked word for word, slimmed when
    the lean library is here, and saved into the bundle. Whether the run goes on (False: Gemini rests for the day)."""
    from engine.extract import Extraction, check_extraction
    from engine.gemini_extract import extract_threads
    from engine.models import Thread

    item = bundle.threads[tid]
    try:
        thread = Thread.model_validate_json(item.thread)
    except ValueError:  # a thread file that doesn't load can never be extracted: let go, and the run goes on
        bundles.change(lambda b: b.threads.pop(tid, None) and None)
        report.failures += 1
        report.notes.append("A thread waiting for Gemini couldn't be read: let go.")
        return True
    parts = thread_calls(thread)
    queue_found = queues.read()
    if queue_found is None:
        return False
    usage = queue_found[0].usage_now(now())
    if int(usage.get("gemini_calls", 0)) + parts > ON_DEMAND_GEMINI_CALLS_A_DAY:
        _rest(queues, next_gemini_reset(now()), "gemini", report)
        report.notes.append(f"Today's {ON_DEMAND_GEMINI_CALLS_A_DAY} Gemini calls are used: the rest wait for "
                            "tomorrow.")
        return False
    for folder in ("threads", "extracted"):
        shutil.rmtree(work / folder, ignore_errors=True)
    _write_file(work / "threads" / f"{tid}.json", item.thread)
    before = gemini.calls
    result = extract_threads(work / "threads", work, gemini, ids=[tid])
    calls = gemini.calls - before
    report.gemini_calls += calls
    answered = tid in result.written or (tid in result.failed and tid not in result.busy)

    def count(queue: Queue):
        usage = queue.usage_now(now())
        usage["gemini_calls"] = int(usage.get("gemini_calls", 0)) + calls
        if answered:  # Gemini answered: a busy spell is over (second fix round, 1 Dec 2026)
            queue.gemini_busy_runs, queue.gemini_busy_since = 0, None

    queues.change(count)
    if result.stopped:
        _rest(queues, next_gemini_reset(now()), "gemini", report)
        report.notes.append("Gemini's free allowance for the day is used up: the rest wait for tomorrow.")
        return False
    if tid in result.written:
        extraction_text = (work / "extracted" / f"{tid}.json").read_text(encoding="utf-8")
        extraction = Extraction.model_validate_json(extraction_text)
        checked = check_extraction(extraction, thread)
        report.quotes_kept += len(checked.kept)
        report.quotes_dropped += len(checked.rejected)
        report.extracted += 1
        needs = [word for word in item.entry.rsplit("/", 1)[-1].split("+") if word]  # its request's (key_of)
        slim_text, why = slimmed(thread, extraction, item.product_type, library_dir, now(), needs)
        if slim_text is None:
            report.whole += 1
            if why and why not in report.notes:
                report.notes.append(why)
        else:
            report.slimmed += 1

        def save(b: Bundle):
            mine = b.threads.get(tid)
            if mine is None:
                return False
            mine.extraction = extraction_text
            if slim_text is not None:
                mine.thread, mine.slimmed = slim_text, True

        bundles.change(save)
        return True
    report.failures += 1
    if tid in result.busy:
        _gemini_busy(tid, queues, bundles, now, report, result.failed.get(tid, ""))
        return True

    def failed(b: Bundle):
        mine = b.threads.get(tid)
        if mine is None:
            return False
        mine.tries += 1
        if mine.tries >= ON_DEMAND_EXTRACT_TRIES:
            del b.threads[tid]

    bundles.change(failed)
    return True


def gemini_unreachable(why: str) -> bool:
    """Whether a Gemini call that failed as busy (engine.gemini_extract's GeminiError.busy) failed because Gemini
    couldn't be reached at all: a URLError that isn't a timeout, such as a name that doesn't resolve (DNS) or a refused
    connection (third fix round, 1 Dec 2026, the coordinator's call on the review's finding 8). gemini_extract counts
    every URLError as busy, and its message starts "couldn't reach Gemini"; a timeout's says "timed out"."""
    return why.startswith("couldn't reach Gemini") and "timed out" not in why.lower()


def gemini_busy_rest(runs: int) -> timedelta:
    """Gemini's rest after its `runs`-th busy run in a row (second fix round, 1 Dec 2026):
    ON_DEMAND_GEMINI_BUSY_REST_MINUTES after the first, twice as long after each one more, at most
    ON_DEMAND_GEMINI_BUSY_MAX_REST_MINUTES (15, 30, 60, 120, then 240 minutes)."""
    minutes = ON_DEMAND_GEMINI_BUSY_REST_MINUTES * 2 ** min(max(runs, 1) - 1, 10)
    return timedelta(minutes=min(minutes, ON_DEMAND_GEMINI_BUSY_MAX_REST_MINUTES))


def _gemini_busy(tid: str, queues: QueueStore, bundles: BundleStore, now, report: RunReport, why: str) -> None:
    """Gemini was busy at a thread, or didn't answer in time, after the client's pauses (fix round, 1 Dec 2026): none
    of the thread's tries is used, this run's Gemini step ends, and the thread waits for a later run, unless Gemini has
    now been busy at it in ON_DEMAND_GEMINI_BUSY_RUNS runs: let go.

    The limit covers the spell, not each thread (second fix round, 1 Dec 2026: a failure that didn't end started a paid
    run every 20 minutes or so, each trying one thread). The run is one more busy run in a row, and Gemini rests
    gemini_busy_rest of them: 15 minutes after the first, doubling up to 4 hours. Once the spell has lasted
    ON_DEMAND_GEMINI_BUSY_SPELL_HOURS since its first busy run, every thread waiting for Gemini is let go, and each
    waiting request it was read for is closed as failed, with the threads it has extracted (read again after
    ON_DEMAND_RETRY_DAYS when a visitor asks; backfill's back-off applies).

    Gemini that can't be reached (gemini_unreachable: DNS, a refused connection; third fix round, 1 Dec 2026, the
    coordinator's call on the review's finding 8) is waited out the same way at first, so a short network fault loses
    no thread, but its rests end by the spell's ON_DEMAND_GEMINI_BUSY_SPELL_HOURS, when its requests close as failed,
    and from then it doesn't rest as if busy: with Gemini unreachable for good, it rested 4 hours after each run for
    ever, every request waiting for the next rest to end."""
    moment = now()
    counted = report.gemini_busy  # one busy run a run
    report.gemini_busy = True
    unreachable = gemini_unreachable(why)
    spell: dict = {}

    def count_run(queue: Queue):
        if not counted:
            queue.gemini_busy_runs += 1
        since = _time(queue.gemini_busy_since)
        if since is None:
            since, queue.gemini_busy_since = moment, moment.isoformat()
        over = moment - since >= timedelta(hours=ON_DEMAND_GEMINI_BUSY_SPELL_HOURS)
        until = moment + gemini_busy_rest(queue.gemini_busy_runs)
        if unreachable:  # no rest once the spell is over, and none past its end before
            until = None if over else min(until, since + timedelta(hours=ON_DEMAND_GEMINI_BUSY_SPELL_HOURS))
        queue.gemini_busy_until = None if until is None else until.isoformat()
        spell.update(until=until, over=over)

    queues.change(count_run)
    over = spell.get("over", False)
    gone: dict[str, str] = {}  # the threads let go, each with the key of the request it was read for

    def let_go(b: Bundle):
        gone.clear()
        mine = b.threads.get(tid)
        if mine is not None:
            mine.busy += 1
            if mine.busy >= ON_DEMAND_GEMINI_BUSY_RUNS:
                gone[tid] = mine.entry
        if over:
            gone.update({other: item.entry for other, item in b.threads.items() if item.extraction is None})
        for other in gone:
            del b.threads[other]
        if mine is None and not gone:
            return False

    bundle = bundles.change(let_go)
    until = spell.get("until", moment + gemini_busy_rest(1))
    was = "couldn't be reached" if unreachable else "was busy"
    if over and bundle is not None and gone:
        keys, closed = set(gone.values()), []

        def close(queue: Queue):
            closed.clear()
            for entry in queue.waiting():
                if entry.key not in keys:
                    continue
                let = sum(1 for key in gone.values() if key == entry.key)
                entry.finish(moment, found=len(_threads_of(entry, bundle)), failed=True,
                             note=f"Gemini {was} for {ON_DEMAND_GEMINI_BUSY_SPELL_HOURS} hours or more: its {let} "
                                  "thread(s) waiting were let go")
                closed.append(entry.product_type)
            if not closed:
                return False

        queues.change(close)
        report.requests_done += closed
        if unreachable:
            report.notes.append(f"Gemini couldn't be reached for {ON_DEMAND_GEMINI_BUSY_SPELL_HOURS} hours or more "
                                f"({why.split(': ', 1)[-1][:120]}): the {len(gone)} thread(s) waiting for it are let "
                                "go and their request(s) closed as failed. It isn't busy, so it doesn't rest: look at "
                                "the reader's network and Gemini's address.")
            return
        report.notes.append(f"Gemini was busy or didn't answer in time ({why.split(':')[0][:60]}), and has been for "
                            f"{ON_DEMAND_GEMINI_BUSY_SPELL_HOURS} hours or more: the {len(gone)} thread(s) waiting for "
                            f"it are let go and their request(s) closed as failed; it rests until {until.isoformat()}.")
        return
    let_go_one = f"a thread it was busy at in {ON_DEMAND_GEMINI_BUSY_RUNS} runs is let go; " if gone else ""
    if until is None:  # unreachable past the spell's hours, with no thread waiting for it
        report.notes.append(f"Gemini couldn't be reached for {ON_DEMAND_GEMINI_BUSY_SPELL_HOURS} hours or more "
                            f"({why.split(': ', 1)[-1][:120]}): {let_go_one}it isn't busy, so it doesn't rest.")
        return
    report.notes.append(f"Gemini was busy or didn't answer in time ({why.split(':')[0][:60]}): {let_go_one}the threads "
                        f"waiting for it are extracted in a later run, from {until.isoformat()}.")


def slimmed(thread, extraction, product_type: str, library_dir: Path, now: datetime,
            needs: list[str] = ()) -> tuple[str | None, str | None]:
    """The thread file's text with only the comments answers use (Noemi, 13 Oct 2026: "Keep only comments we use"),
    through engine.slim (branch lean-library) when it is here and the slimmed copy reads the same as the whole one
    (its own guard, engine.slim.differences); else (None, why): the thread is kept whole. Its post is searched for the
    words the engine knows and the queued request's own (`needs`), as need-led reading will look for them."""
    try:
        slim = importlib.import_module("engine.slim")
    except ImportError:
        return None, "engine.slim isn't here yet (branch lean-library): threads are kept whole."
    try:
        types = tuple(dict.fromkeys((*slim.known_types(library_dir), product_type)))
        words = slim.known_words(library_dir) | slim.known_words_of(product_type, *needs)
        copy = slim.slim_thread(thread, extraction, types, now, words)
        if slim.differences(thread, copy, extraction, types, words):
            return None, "A thread would read differently slimmed: kept whole."
        return slim.thread_json(copy).decode("utf-8"), None
    except Exception as error:  # a thread the slimming refuses stays whole, as engine.slim leaves such threads
        return None, f"A thread couldn't be slimmed ({type(error).__name__}): kept whole."


# --- Baking them in: Noemi's computer, at each deploy ---

@dataclass
class PullReport:
    pulled: list[str] = field(default_factory=list)  # thread ids written into the library now
    kept_local: list[str] = field(default_factory=list)  # already in the library: that copy stays
    waiting: int = 0  # still waiting for Gemini: not pulled
    types: list[str] = field(default_factory=list)  # product types of the threads pulled


def pull(bucket: Bucket, library_dir: Path, now=_now) -> PullReport | None:
    """The bundle's extracted threads into a library folder (data/library on Noemi's computer), before a deploy builds
    the image: a thread the folder already holds stays as it is (a copy read live, or extracted by Claude, is the one
    to keep). Each product type pulled is added to the library's request log (requests.jsonl, without a request's words:
    the product type and the threads), so the daily pre-check and the slimming know it. None when the bucket can't be
    read."""
    found = BundleStore(bucket).read()
    if found is None:
        return None
    bundle = found[0]
    report = PullReport()
    by_type: dict[str, list[str]] = {}
    for tid, item in sorted(bundle.threads.items()):
        if tid in REMOVED_THREADS:
            continue  # Noemi said to remove it (fix 1 after the warm, 5 Nov 2026): never pulled
        if item.extraction is None:
            report.waiting += 1
            continue
        if (Path(library_dir) / "threads" / f"{tid}.json").exists():
            report.kept_local.append(tid)
            continue
        write_threads(Bundle({tid: item}), library_dir, {})
        report.pulled.append(tid)
        by_type.setdefault(item.product_type, []).append(tid)
    report.types = list(by_type)
    if by_type:
        log = Path(library_dir) / "requests.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as f:
            for product_type, ids in by_type.items():
                f.write(json.dumps({"at": now().isoformat(), "request": None, "via": "on-demand", "status": "ok",
                                    "product_type": product_type, "thread_ids": ids}, ensure_ascii=False) + "\n")
    return report


def forget_baked(bucket: Bucket, library_dir: Path) -> int | None:
    """Once a deploy has built the image from data/library: the bundle lets go of every thread the library holds with
    its extraction (the image has it now). Written only over the version read, so a thread the job adds meanwhile is
    never lost. How many it let go of; None when the bucket couldn't be reached. Then (6 Nov 2026) the queue learns the
    bundle's new count, and backfill resting for a full bundle starts again."""
    gone: list[str] = []
    left: list[int] = []

    def drop(bundle: Bundle):
        gone.clear()
        for tid in list(bundle.threads):
            here = all((Path(library_dir) / folder / f"{tid}.json").exists() for folder in ("threads", "extracted"))
            if here and bundle.threads[tid].extraction is not None:
                del bundle.threads[tid]
                gone.append(tid)
        left[:] = [len(bundle.threads)]
        if not gone:
            return False

    if BundleStore(bucket).change(drop) is None:
        return None

    def count(queue: Queue):
        resting = queue.backfill_resting_why == "bundle"
        if queue.bundle_threads == left[0] and not resting:
            return False
        queue.bundle_threads = left[0]
        if resting:
            queue.backfill_resting_until = queue.backfill_resting_why = None

    if gone and QueueStore(bucket).change(count) is None:
        print("The queue couldn't learn the bundle's new count: the reading job's next run tells it.", file=sys.stderr)
    return len(gone)


def gcloud_token() -> tuple[str, float]:
    """An access token from gcloud, as signed in on Noemi's computer (`gcloud auth login`), for an hour at most. Never
    printed. Raises OSError when gcloud can't give one."""
    try:
        done = subprocess.run([os.environ.get("GCLOUD") or "gcloud", "auth", "print-access-token"], capture_output=True,
                              text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        raise OSError(f"gcloud couldn't be run ({type(error).__name__})") from None
    token = done.stdout.strip()
    if done.returncode != 0 or not token:
        raise OSError("gcloud gave no access token: sign in with `gcloud auth login`")
    return token, 3000.0


def pull_command(command: str, argv: list[str], library_dir: Path, bucket: Bucket | None = None) -> int:
    """`python -m engine.library pull-bucket | forget-baked [--bucket NAME]` (deploy/cloudrun/deploy.sh runs both: the
    first before building the image, the second once the site is deployed)."""
    name = (os.environ.get(BUCKET_VAR) or "").strip() or DEFAULT_BUCKET
    if argv[:1] == ["--bucket"] and len(argv) == 2:
        name = argv[1]
    elif argv:
        print(f"python -m engine.library {command} [--bucket NAME]   (the bucket: {DEFAULT_BUCKET} by default)")
        return 2
    bucket = bucket or Bucket(name, prefix=PREFIX, token=gcloud_token)
    if command == "pull-bucket":
        report = pull(bucket, library_dir)
        if report is None:
            print(f"The bucket {name} couldn't be read: nothing pulled (the site still loads its threads from it).")
            return 1
        print(f"Pulled {len(report.pulled)} thread(s) read on demand into {library_dir}"
              f"{' (' + ', '.join(report.types) + ')' if report.types else ''}; already here, kept as they are: "
              f"{len(report.kept_local)}; still waiting for Gemini: {report.waiting}.")
        return 0
    gone = forget_baked(bucket, library_dir)
    if gone is None:
        print(f"The bucket {name} couldn't be written: its threads stay there until the next deploy.")
        return 1
    print(f"The bucket {name} let go of {gone} thread(s) the image now holds.")
    return 0


# --- Command line ---

def status_text(queue: Queue, now: datetime) -> str:
    """The queue in a few lines: counts and product types, never a request's words beyond its need words."""
    waiting = queue.waiting()
    done = [e for e in queue.entries if e.status == "done"]
    names = ", ".join(entry.product_type + (" (again)" if entry.more else "") for entry in waiting)
    lines = [f"Waiting: {len(waiting)} ({names or 'none'}).",
             f"Read: {len(done)} ({', '.join(f'{e.product_type} ({e.found})' for e in done[-10:]) or 'none'}"
             f"{', ...' if len(done) > 10 else ''})."]
    if queue.resting(now):
        lines.append(f"Resting until {queue.resting_until} ({queue.resting_why}).")
    if queue.gemini_busy(now):
        lines.append(f"Gemini was busy: its threads wait until {queue.gemini_busy_until}.")
    if queue.gemini_busy_runs:
        lines.append(f"Gemini has been busy in {queue.gemini_busy_runs} run(s) in a row since {queue.gemini_busy_since}"
                     f" (every thread waiting for it is let go at a busy run {ON_DEMAND_GEMINI_BUSY_SPELL_HOURS} hours "
                     "on).")
    if queue.leased(now):
        lines.append(f"A run holds the queue until {queue.lease_until}.")
    usage = queue.usage_now(now)
    hours = float(usage.get("seconds", 0)) / 3600
    backfill = float(usage.get("backfill_seconds", 0)) / 3600
    share, kept = backfill_share(queue, now) / 3600, visitors_reservation(queue, now) / 3600
    lines.append(f"This month: {hours:.1f} h of {ON_DEMAND_MONTH_SECONDS / 3600:.1f} h (backfill {backfill:.1f} h of "
                 f"{share:.1f} h; visitors keep {kept:.1f} h); Gemini today: {usage.get('gemini_calls', 0)} of "
                 f"{ON_DEMAND_GEMINI_CALLS_A_DAY} calls.")
    listed = (queue.backfill or {}).get("candidates") or []
    said = f"Backfill: {len(listed)} thin product(s) listed"
    if queue.backfill:
        said += f" on {queue.backfill.get('day')}"
    if queue.backfill_resting(now):
        said += f"; resting until {queue.backfill_resting_until} ({queue.backfill_resting_why})"
    lines.append(f"{said}; the bundle held {queue.bundle_threads} thread(s) not baked in at the job's last look, "
                 f"{queue.gemini_waiting} of them waiting for Gemini.")
    if queue.last_run:
        lines.append(f"Last run: {queue.last_run}.")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    if argv == ["run"]:
        name = (os.environ.get(BUCKET_VAR) or "").strip()
        if not name:
            print(f"Set {BUCKET_VAR} to the bucket of the queue and the bundle.")
            return 2
        from engine.arctic_shift import ArcticShiftClient
        from engine.library import DEFAULT_LIBRARY_DIR

        from engine.free_tier import guard_from_env

        bucket = Bucket(name, prefix=PREFIX)
        report = run_job(bucket, DEFAULT_LIBRARY_DIR, ArcticShiftClient(), reader_client(),
                         guard=guard_from_env(os.environ, bucket), quick_archive=quick_archive_client())
        print(report.text())
        return 0
    if argv[:1] == ["status"] and len(argv) in (1, 3):
        name = argv[2] if len(argv) == 3 and argv[1] == "--bucket" else (os.environ.get(BUCKET_VAR) or DEFAULT_BUCKET)
        found = QueueStore(Bucket(name, prefix=PREFIX, token=gcloud_token)).read()
        if found is None:
            print(f"The bucket {name} couldn't be read.")
            return 1
        print(status_text(found[0], _now()))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
