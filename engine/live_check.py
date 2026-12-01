"""The last check before a quote is shown: is the comment still on Reddit, saying what the quote says?

Saved threads can be days or weeks old, and Arctic Shift's archive keeps comments people later deleted. So before
an answer shows a quote, its comment must have been read live through Reddit's embed page (embed.reddit.com, what
Reddit's official oEmbed widget loads to show a comment on another site; approved by Noemi on 9 Oct 2026) in the last
48 hours, one comment at a time, and only for quotes answers show or would show: read as the answer is written, or
since 13 Oct 2026 the day before, by the daily pre-check (below). The result:

    ok        the comment is there and the quote is found in it word for word (engine.verify_quotes.find_quote)
    gone      the comment was deleted or removed: its text reads "[deleted]" or "[removed]"
    changed   the comment is there but no longer says this: it was edited
    unknown   the page couldn't be read (an error, a timeout, or a page whose layout has changed)
    later     not read: reading it now would have meant waiting for Reddit's allowance, and the check was asked not
              to wait (13 Oct 2026: what "Also worth a look" and summaries ask, so they never hold up an answer), or
              to wait no longer than the answer had left before its deadline (3 Nov 2026: wait_at_most, the public
              site's, engine.web._TimedChecker); or, since 1 Dec 2026, read but not back within that time: the read
              goes on by itself, and its check is kept when Reddit answers, so the visitor's next try finds it

Only "ok" is shown. Anything else drops the quote: strict by default, so a page Reddit redesigns makes quotes
disappear rather than show unchecked.

Being considerate, as with the other sources: calls are spaced out (each starts LIVE_CHECK_MIN_INTERVAL seconds after
the one before, even when the pipeline asks about several comments at once: latency, 12 Oct 2026), and never more than
Reddit allows: its embed pages answer about 200 reads in 10 minutes from one address (its rate-limit headers said so on
12 Oct 2026, after a test run read faster and got "429 Too Many Requests"). Since 13 Oct 2026 the pace follows what
Reddit says is left: each page it sends says how many reads the address has left in the current 10 minutes and when
they come back (x-ratelimit-remaining, x-ratelimit-reset), so reads go at once while LIVE_CHECK_SPREAD_BELOW or more
are left, spread out evenly over the rest of the 10 minutes when fewer are, and wait for the next 10 minutes when none
are, always keeping LIVE_CHECK_RESERVE for other reads from the same address. Until Reddit has said (a server's first
read, or 10 minutes that have ended), up to LIVE_CHECK_BURST reads go at once and then one every
LIVE_CHECK_REFILL_SECONDS, which can't reach the limit. What a comment page said is kept for 48 hours (the
deletion rule), so asking again about the same comment costs nothing. Only the
comment's own text is kept, never the page around it, and each is saved whole under its own name, so a check made at
the same time never reads half of one.

Checked ahead (Noemi's decision of 13 Oct 2026). A fresh answer needs 20 to 40 checks, and once Reddit's allowance is
used each one waits its turn, so a fresh answer could take a minute or two. So the quotes answers would show are also
read in advance, every day, within the same limits (engine/precheck.py, `python -m engine.precheck`): the comments of
every answer the library gives, the ones next in line for each place in them, and the products ranked just behind the
picks. The rule doesn't change: a quote is shown only when its comment passed a check made in the last 48 hours, by the
pre-check or at answer time; a failed check drops it, and an older one is read again before it is shown. The pre-check
reads again any comment last read over PRECHECK_FRESH_HOURS ago (check's `max_age`), so a check never runs out during
the next day's answers.

Where checks are kept. In this machine's folder (.cache/live_check): every check, whoever made it. Shared, when
CREDIBLE_RECS_LIVE_CACHE_BUCKET names one, through a private Google Cloud Storage bucket (Bucket), as one object
(free tiers only, Noemi's rule: a few calls a day, never one a comment): the daily pre-check runs on a machine of its
own whose disk starts empty, and the site's disk is wiped whenever it restarts. The pre-check reads the bundle into its
folder as it starts (so what it read yesterday and is still fresh isn't read again), and writes every check its folder
holds that is under 48 hours old back to the bucket as one bundle (save_bundle, mid-run and at the end). The site reads
the bundle into its folder as it gets ready and then at most once an hour, only when it has changed (load_bundle: one
small question about the object's generation, and a download only when that changed), keeping its own check of a
comment when it is newer; it never writes to the bucket. The 48-hour rule holds for every entry wherever it is read
from: one older than that is never written to the folder or the bundle and never used, whatever is asked, and the
bucket deletes objects 2 days old (deploy/cloudrun/DEPLOY.md). The bucket is reached with plain HTTPS calls to Cloud
Storage's JSON API, with the token Cloud Run's metadata server gives the service account; when it can't be reached,
checks go on with this folder and Reddit, and the bucket is left alone for BUCKET_REST_SECONDS.

On the public site on Cloud Run the "folder" is memory (5 Nov 2026). The disk there is memory and a file takes a whole 4
KiB page, where a check is about 300 bytes of words, so the site keeps its checks in memory instead (`in_memory`,
_MemoryChecks) and lets go of any over 48 hours old whenever it makes the bundle. Nothing else changes: the same checks
are kept for the same 48 hours, the bundle holds the same, and the daily job and Noemi's computer keep files as before.
"""

import hashlib
import html
import http.client
import json
import os
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from urllib.parse import quote as url_quote
from urllib.parse import urlparse

import certifi

from engine.config import (CACHE_MAX_AGE_HOURS, LIVE_CHECK_BURST, LIVE_CHECK_MIN_INTERVAL, LIVE_CHECK_REFILL_SECONDS,
                           LIVE_CHECK_MAX_WAIT_SECONDS, LIVE_CHECK_RESERVE, LIVE_CHECK_SPREAD_BELOW,
                           LIVE_CHECK_UNREADABLE_KEEP_HOURS)
from engine.verify_quotes import find_quote

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE_DIR = REPO_ROOT / ".cache" / "live_check"
USER_AGENT = "credible-recs research prototype (github.com/Noemi-fe/credible_recs)"
MAX_AGE = timedelta(hours=CACHE_MAX_AGE_HOURS)
UNREADABLE_MAX_AGE = timedelta(hours=LIVE_CHECK_UNREADABLE_KEEP_HOURS)

# The bucket (check ahead, 13 Oct 2026): its name, from the environment; unset, checks are kept on this machine only.
BUCKET_VAR = "CREDIBLE_RECS_LIVE_CACHE_BUCKET"
BUCKET_PREFIX = "live_check/"  # the bucket's objects are under this prefix
BUNDLE_NAME = "bundle.json"  # the one object: every check the pre-check holds that is under 48 hours old
BUNDLE_RELOAD_SECONDS = 3600  # the site reads the bundle again at most this often (only when it has changed)
_ENTRY_NAME = re.compile(r"^[0-9a-f]{32}\.json$")  # a check's name in the folder and the bundle (_entry_name)
BUCKET_TIMEOUT = 5  # seconds a call to the bucket may take: never long enough to hold up an answer for long
# An upload has a second more for each whole BUCKET_UPLOAD_BYTES_A_SECOND it sends (fix round of 1 Dec 2026, from the
# review): urllib's timeout bounds an HTTPS upload's whole body, so the reading job's bundle of 500 threads (26.6 MiB
# for a typical one, 73.9 MB for the library's 500 largest) had to go at 45 to 118 Mbit/s inside the 5 seconds; now
# 18 and 41 seconds, about 12 to 14 Mbit/s. A read's timeout bounds each piece of it only (both measured over a local
# connection): a read, and any small object, keeps BUCKET_TIMEOUT.
BUCKET_UPLOAD_BYTES_A_SECOND = 2_000_000
BUCKET_REST_SECONDS = 60  # after a failed call the bucket is left alone this long, so answers don't keep waiting on it
STORAGE_API = "https://storage.googleapis.com/storage/v1"
UPLOAD_API = "https://storage.googleapis.com/upload/storage/v1"
# Where a program on Google Cloud gets an access token for its service account (plain http: the metadata server is
# inside Google's machine, never on the internet).
METADATA_TOKEN_URL = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
TOKEN_MARGIN_SECONDS = 60  # a token is asked for again this long before it runs out

Status = Literal["ok", "gone", "changed", "unknown", "later"]
# Seconds past the end of Reddit's 10 minutes before the first read of the next (clocks differ a little), and how far
# apart two answers' ends may be and still be the same 10 minutes.
WINDOW_MARGIN_SECONDS = 1.0

# The comment's text on the embed page: <div class="text-14"><div ... class="inline-block ..."> text </div></div>.
_BODY = re.compile(r'<div class="text-14">\s*<div[^>]*class="inline-block[^"]*"[^>]*>(.*?)</div>\s*</div>', re.S)
_TAG = re.compile(r"<[^>]+>")
# The tags that separate words: paragraphs, line breaks, list items, quoted blocks, headings, code blocks, tables, rules.
# Every other tag only formats what is inside it (bold, italics, strikethrough, a link, a superscript, inline code), so
# it is taken out with nothing in its place (15 Oct 2026: read as a space, "<strong>Zojirushi</strong>: it" had become
# "Zojirushi : it", and a comment whose quote held "**Zojirushi**:" was taken as edited).
_BLOCK_TAG = re.compile(r"</?(?:p|br|div|li|ul|ol|blockquote|h[1-6]|pre|table|thead|tbody|tfoot|tr|td|th|hr|figure)"
                        r"\b[^>]*>", re.I)
_GONE = ("[deleted]", "[removed]")
_PUT_OFF = object()  # _comment_text: not read, since reading it would have waited (check's wait=False)
_NOT_BACK = object()  # _comment_text: read, but Reddit hadn't answered within the time the answer had left (1 Dec 2026)
GIVE_UP_LOOK_SECONDS = 0.1  # how often a read waited for asks its give_up whether to stop waiting (1 Dec 2026)


@dataclass(frozen=True)
class LiveResult:
    status: Status
    reason: str  # in words, for the logs

    @property
    def show(self) -> bool:
        return self.status == "ok"


def embed_url(comment_url: str) -> str:
    """The embed page of a comment, from its link: .../r/<sub>/comments/<post>/<slug>/<comment>/ or .../comment/<id>/."""
    parts = [p for p in urlparse(comment_url).path.split("/") if p]
    subreddit, post, comment = parts[1], parts[3], parts[-1]
    return f"https://embed.reddit.com/r/{subreddit}/comments/{post}/comment/{comment}/?embed=true&showmedia=false"


def _http_get(url: str, headers: dict) -> tuple[int, bytes, dict[str, str]]:
    """The page's status and body, and Reddit's rate-limit headers (named in lower case)."""
    request = urllib.request.Request(url, headers=headers)
    context = ssl.create_default_context(cafile=certifi.where())
    try:
        with urllib.request.urlopen(request, timeout=30, context=context) as response:
            return response.status, response.read(), _rate_limit(response.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), _rate_limit(e.headers)


def _rate_limit(headers) -> dict[str, str]:
    return {name.lower(): value for name, value in (headers or {}).items() if name.lower().startswith("x-ratelimit")}


@dataclass(frozen=True)
class _Window:
    """Reddit's current 10 minutes, as its answers said: how many reads are left, and when they come back."""

    left: float
    ends: datetime


def bucket_timeout(body: bytes | None) -> float:
    """The seconds a call to the bucket may take: BUCKET_TIMEOUT, and for an upload a second more for each whole
    BUCKET_UPLOAD_BYTES_A_SECOND of its body."""
    return BUCKET_TIMEOUT + len(body or b"") // BUCKET_UPLOAD_BYTES_A_SECOND


def _http_request(method: str, url: str, headers: dict, body: bytes | None = None,
                  timeout: float = BUCKET_TIMEOUT) -> tuple[int, bytes]:
    """One call to Google (the metadata server or Cloud Storage): its status and body."""
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    context = ssl.create_default_context(cafile=certifi.where())
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class Bucket:
    """A private Google Cloud Storage bucket, through which the daily pre-check shares its saved checks with the site
    (check ahead, 13 Oct 2026). Plain HTTPS calls to Cloud Storage's JSON API, with the access token Cloud Run's metadata
    server gives the service account, kept until shortly before it runs out. A problem never stops a check: it is said
    once in the server's window (never with the token), and the bucket is left alone for BUCKET_REST_SECONDS.
    `request` and `clock` (seconds) can be swapped for fakes, which is how the tests avoid the network.

    Since 14 Oct 2026 on-demand reading uses it too (engine/on_demand.py): `prefix` is the folder its objects are in
    (BUCKET_PREFIX for the live checks); `token`, where the access token comes from when it isn't Cloud Run's metadata
    server (Noemi's computer: gcloud), as a function giving the token and the seconds it lasts; and put_if saves an
    object only over the version a writer last read, so two writers never lose each other's changes."""

    CHANGED = "changed"  # put_if: another writer saved the object first (a generation is a number, never this)

    def __init__(self, name: str, request=_http_request, clock=time.monotonic, prefix: str = BUCKET_PREFIX,
                 token=None):
        self.name = name
        self.prefix = prefix
        self._request = request
        self._clock = clock
        self._token_source = token
        self._token: str | None = None
        self._token_until = 0.0
        self._resting_until = 0.0
        self.problems = 0  # how many calls failed, for reports
        self._lock = threading.Lock()

    def generation(self, name: str) -> str | None:
        """The object's generation (Cloud Storage's number for each version of it), from a small metadata read; None
        when there is none (or the bucket can't be read just now)."""
        return self.lookup(name)[1]

    def lookup(self, name: str) -> tuple[bool, str | None]:
        """Whether the bucket answered, and the object's generation (None when there is no such object): one small
        metadata read, as generation, telling "there is none yet" from "the bucket can't be read just now"."""
        path = url_quote(self.prefix + name, safe="")
        status, body = self._call("GET", f"{STORAGE_API}/b/{url_quote(self.name, safe='')}/o/{path}?fields=generation")
        if status == 404:
            return True, None
        if status != 200:
            return False, None
        try:
            return True, str(json.loads(body)["generation"])
        except (ValueError, KeyError, TypeError):
            return False, None

    def get(self, name: str, generation: str | None = None) -> bytes | None:
        """The object's content (that version of it, when `generation` is given), or None when there is none (or the
        bucket can't be read just now)."""
        path = url_quote(self.prefix + name, safe="")
        version = f"&generation={url_quote(generation, safe='')}" if generation else ""
        status, body = self._call("GET", f"{STORAGE_API}/b/{url_quote(self.name, safe='')}/o/{path}?alt=media{version}")
        return body if status == 200 else None

    def put(self, name: str, data: bytes) -> bool:
        """Saves the object whole (a new version replaces the old one); whether it was saved."""
        return self._upload(name, data)[0] == 200

    def put_if(self, name: str, data: bytes, generation: str | None) -> str | None:
        """Saves the object whole, only if it is still at `generation` (None: only if there is no such object yet), so
        a writer never overwrites a change it hasn't read (Cloud Storage's ifGenerationMatch). Its new generation; or
        Bucket.CHANGED when another writer saved it first (read it again and redo the change); or None when the
        bucket couldn't be reached."""
        status, body = self._upload(name, data, generation or "0")
        if status == 412:
            return self.CHANGED
        if status != 200:
            return None
        try:
            return str(json.loads(body)["generation"])
        except (ValueError, KeyError, TypeError):
            return None

    def _upload(self, name: str, data: bytes, if_generation: str | None = None) -> tuple[int | None, bytes]:
        path = url_quote(self.prefix + name, safe="")
        condition = f"&ifGenerationMatch={url_quote(if_generation, safe='')}" if if_generation is not None else ""
        return self._call("POST", f"{UPLOAD_API}/b/{url_quote(self.name, safe='')}/o?uploadType=media&name={path}"
                                  f"{condition}", data, {"Content-Type": "application/json; charset=utf-8"})

    def _call(self, method: str, url: str, body: bytes | None = None,
              headers: dict | None = None) -> tuple[int | None, bytes]:
        token = self._access_token()
        if token is None:
            return None, b""
        try:
            status, data = self._request(method, url, {"Authorization": f"Bearer {token}", **(headers or {})}, body,
                                         timeout=bucket_timeout(body))
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as error:
            self._failed(f"{type(error).__name__}")
            return None, b""
        if status == 401:
            with self._lock:
                self._token = None  # run out early: the next call asks for a new one
        if status not in (200, 404, 412):  # 412: a write over a version that moved on (put_if), an answer
            self._failed(f"HTTP {status}")
        return status, data

    def access_token(self) -> str | None:
        """The service account's access token, for other calls to Google from this program (on-demand reading starts
        its job with it); None when there is none just now."""
        return self._access_token()

    def _access_token(self) -> str | None:
        with self._lock:
            now = self._clock()
            if now < self._resting_until:
                return None
            if self._token is not None and now < self._token_until:
                return self._token
        try:
            if self._token_source is not None:
                token, lasts = self._token_source()
                status = 200
            else:
                status, data = self._request("GET", METADATA_TOKEN_URL, {"Metadata-Flavor": "Google"}, None,
                                             timeout=BUCKET_TIMEOUT)
                answer = json.loads(data) if status == 200 else None
                token, lasts = (answer["access_token"], float(answer["expires_in"])) if answer else (None, 0.0)
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException, ValueError, KeyError,
                TypeError) as error:
            self._failed(f"no access token ({type(error).__name__})")
            return None
        if token is None:
            self._failed(f"no access token (HTTP {status})")
            return None
        with self._lock:
            self._token, self._token_until = token, self._clock() + lasts - TOKEN_MARGIN_SECONDS
        return token

    def _failed(self, why: str) -> None:
        with self._lock:
            self.problems += 1
            self._resting_until = self._clock() + BUCKET_REST_SECONDS
            first = self.problems == 1
        if first:
            print(f"The live checks' bucket {self.name} couldn't be used ({why}): checks go on with this machine's "
                  f"folder and Reddit, and the bucket is tried again every {BUCKET_REST_SECONDS} s.", file=sys.stderr,
                  flush=True)


def checker_from_env(environ=os.environ, **settings) -> "LiveChecker":
    """The live checker real answers and the pre-check use: with the bucket CREDIBLE_RECS_LIVE_CACHE_BUCKET names, or
    this machine's folder only when it is unset. `settings` go to LiveChecker (the tests give a folder)."""
    name = (environ.get(BUCKET_VAR) or "").strip()
    return LiveChecker(bucket=Bucket(name) if name else None, **settings)


class _FolderChecks:
    """Saved checks as files in a folder, each whole under another name and then renamed: a check reading one at the same
    moment sees all of it or none. This machine's folder, as it has always been (Noemi's computer, the daily jobs)."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def read(self, name: str) -> bytes | None:
        try:
            return (self.folder / name).read_bytes()
        except OSError:
            return None

    def write(self, name: str, data: bytes) -> None:
        cache_file = self.folder / name
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        partial = cache_file.with_name(f"{cache_file.stem}.{os.getpid()}.{threading.get_ident()}.tmp")
        partial.write_bytes(data)
        partial.replace(cache_file)

    def names(self) -> list[str]:
        return sorted(path.name for path in self.folder.glob("*.json")) if self.folder.is_dir() else []


class _MemoryChecks:
    """Saved checks held in memory (5 Nov 2026, the site's memory review). On Cloud Run the disk is memory and a file
    takes a whole 4 KiB page whatever its size, where a check is about 300 bytes of words: 18,400 files at the start (the
    bucket's bundle) and over 44,000 after a day's reading ahead were 70 to 200 MiB of a 2 GiB limit. Each check is its
    JSON text here, whole, put in with one assignment, so a check read at the same moment is all of it or none. A
    dictionary is safe to read and change from several threads at once for those two things."""

    def __init__(self):
        self._checks: dict[str, bytes] = {}

    def read(self, name: str) -> bytes | None:
        return self._checks.get(name)

    def write(self, name: str, data: bytes) -> None:
        self._checks[name] = bytes(data)

    def names(self) -> list[str]:
        return sorted(list(self._checks))

    def remove_if_unchanged(self, name: str, data: bytes) -> None:
        """Lets `name` go, unless it was written again since `data` was read from it."""
        if self._checks.get(name) is data:
            self._checks.pop(name, None)


class LiveChecker:
    """`fetch`, `clock` and `sleep` can be swapped for fakes, which is how the tests avoid the network (a fake `fetch`
    may leave out the rate-limit headers: then the burst and refill pace every read). Safe to ask from several threads
    at once (engine.pipeline checks the comments of an answer together). `bucket`: the bucket the pre-check's checks
    are shared through, as one bundle (see Bucket, load_bundle and save_bundle), or None. Checks never call it. `in_memory` (the
    public site on Cloud Run, 5 Nov 2026): the saved checks are kept in memory instead of in `cache_dir`, which is then
    never made or read (_MemoryChecks), and checks over 48 hours old, which nothing uses, are let go of whenever the
    bundle is made: in _bundle_data, through share_bundle, which the site calls at most hourly and only when reading ahead
    has read or taken in something new (engine.read_ahead, share_if_due). forget_old_checks does the same on its own, and
    nothing in production calls it."""

    def __init__(self, cache_dir: Path = DEFAULT_CACHE_DIR, fetch=_http_get, clock=None, sleep=time.sleep,
                 min_interval: float = LIVE_CHECK_MIN_INTERVAL, burst: int = LIVE_CHECK_BURST,
                 refill: float = LIVE_CHECK_REFILL_SECONDS, reserve: int = LIVE_CHECK_RESERVE,
                 spread_below: int = LIVE_CHECK_SPREAD_BELOW, max_wait: float = LIVE_CHECK_MAX_WAIT_SECONDS,
                 bucket: Bucket | None = None, in_memory: bool = False):
        self.cache_dir = Path(cache_dir)
        self._memory = in_memory
        self._store = _MemoryChecks() if in_memory else _FolderChecks(self.cache_dir)
        self.bucket = bucket
        self._fetch = fetch
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep
        self.min_interval = min_interval
        self.burst, self.refill = burst, refill  # reads allowed at once, and seconds for one more to be allowed
        self._last_call: datetime | None = None  # when the latest call started (or will start)
        self._allowed = float(burst)  # reads allowed at once when _last_call started
        self.reserve, self.spread_below = reserve, spread_below  # reads kept for others; fewer left spread out
        self.max_wait = max_wait  # seconds a read may wait for Reddit's next 10 minutes; longer, it isn't made
        self._window: _Window | None = None  # what Reddit last said is left, until its 10 minutes end
        self._in_flight = 0  # reads started that Reddit hasn't answered yet
        self._answers = 0  # visitors' answers being worked out (answering): reading ahead gives way meanwhile
        self._bundle_generation: str | None = None  # the version of the bucket's bundle last read into the folder
        self._lock = threading.Lock()

    def check(self, comment_url: str, quote: str, max_age: timedelta = MAX_AGE, wait: bool = True,
              wait_at_most: float | None = None, back_within: float | None = None, give_up=None) -> LiveResult:
        """Whether `quote` can be shown: its comment is still on Reddit and still says it, word for word. A saved check
        made within `max_age` answers (never one over 48 hours old, whatever is asked); else Reddit is read. With
        wait=False, Reddit is read only if that needs no wait for its allowance, else the check is "later". With
        `wait_at_most` (3 Nov 2026: the seconds an answer has left before its deadline, engine.web), Reddit is read only
        if the read can start within that many seconds, else the check is "later" too: not read, not counted, and the
        pace as if it had never been asked. It is decided before max_wait, which would take the page as unreadable.
        With `back_within` (1 Dec 2026, F1: the live site's 122-second answer; engine.web gives the same seconds) the
        read must also be back within that many seconds, its wait for Reddit's turn included, however Reddit behaves (a
        quiet connection, a slow page): one that isn't is "later" for this answer and goes on by itself on a thread of
        its own, its check kept when Reddit answers, so the visitor's next try finds it. Without it, a read is waited
        for as before (each step of the page bounded by its own 30-second timeout). `give_up` (with back_within; 1 Dec
        2026): a function of no arguments, asked while the read is waited for; once it says True the read is "later" at
        once, as one not back in time (engine.web: an answer going on past its deadline gives way to a visitor waiting
        for their turn)."""
        body = self._comment_text(comment_url, min(max_age, MAX_AGE), wait, wait_at_most, back_within, give_up)
        if body is _PUT_OFF:
            return LiveResult("later", "not read now: it would have waited for Reddit's allowance")
        if body is _NOT_BACK:
            return LiveResult("later", "not back in time: Reddit hadn't answered within the time the answer had left")
        return _outcome(body, quote)

    def saved_check(self, comment_url: str, quote: str) -> LiveResult | None:
        """What a saved check from the last 48 hours says about `quote`, without reading Reddit; None if there is none."""
        entry = self._saved(embed_url(comment_url), MAX_AGE)
        return None if entry is None else _outcome(entry["text"], quote)

    def now(self) -> datetime:
        """The checker's own time (what its 48 hours and its pacing count by)."""
        return self._clock()

    def saved_entry(self, comment_url: str) -> dict | None:
        """The comment's saved check as it was saved ({"fetched_at", "text"}, and "via" when it was made another way
        than through the embed page), while it may still be used (48 hours; an unreadable one, text None, 20); None
        otherwise. Reddit is never read for it."""
        return self._saved(embed_url(comment_url), MAX_AGE)

    def keep_check(self, comment_url: str, text: str, fetched_at: datetime, via: str) -> None:
        """Saves a check made another way than through the embed page (the pre-check's reads through Bright Data, 13 Oct
        2026): the comment's own text as Reddit showed it at `fetched_at`, never anything else of the page. It is used
        like any check (the quote found word for word, "[deleted]" or "[removed]" gone, else changed), for 48 hours
        from `fetched_at`, and goes into the bundle like any check."""
        data = {"fetched_at": fetched_at.isoformat(), "text": text, "via": via}
        self._keep(_entry_name(embed_url(comment_url)), json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def checked_at(self, comment_url: str, max_age: timedelta = MAX_AGE) -> datetime | None:
        """When the comment was last read on Reddit, if a saved check made within `max_age` (48 hours at most) says
        so; None otherwise. Reddit is never read for it."""
        entry = self._saved(embed_url(comment_url), min(max_age, MAX_AGE))
        return None if entry is None else datetime.fromisoformat(entry["fetched_at"])

    def saved_text(self, comment_url: str) -> tuple[datetime, str | None] | None:
        """When the comment was last read and its text as Reddit showed it then (None: the page had no comment on it),
        from a read saved in the last 48 hours, one that found no comment included (last_read); None when there is
        none. Reddit isn't read. What verifies a slimmed library's kept comments (engine/verify.py, 13 Oct 2026)."""
        last = self.last_read(comment_url)
        return None if last is None else last[:2]

    def last_read(self, comment_url: str) -> tuple[datetime, str | None, str | None] | None:
        """The comment's latest read saved here in the last 48 hours, whatever it found: when, its text as Reddit showed
        it (None: the page had no comment on it) and how it was made (None: the embed page; "bright_data"). A read that
        found no comment counts here for 48 hours, though a check uses it for LIVE_CHECK_UNREADABLE_KEEP_HOURS only:
        this says what was read when, for the reads ahead (engine/read_ahead.py) and the verification record
        (engine/verify.py, 14 Oct 2026), never whether a quote may be shown. Reddit isn't read."""
        entry = self._saved_here(_entry_name(embed_url(comment_url)))
        if not self._younger(entry, MAX_AGE):
            return None
        return datetime.fromisoformat(entry["fetched_at"]), entry["text"], entry.get("via")

    def read_text(self, comment_url: str, max_age: timedelta = MAX_AGE) -> tuple[datetime, str | None] | None:
        """The comment as Reddit's embed page shows it, and when it was read: a check saved within `max_age`, else read
        now (at the same pace as every read). None when it couldn't be read now (an error, or a wait over max_wait):
        nothing was saved, and it is asked again another time."""
        max_age = min(max_age, MAX_AGE)
        name = _entry_name(embed_url(comment_url))
        entry = self._saved(embed_url(comment_url), max_age)
        if entry is None:
            before = self._saved_here(name)
            self._comment_text(comment_url, max_age)
            entry = self._saved_here(name)
            if entry is None or entry == before:
                return None  # this read saved nothing: an older read isn't this one
        return datetime.fromisoformat(entry["fetched_at"]), entry["text"]

    def read_if_free(self, comment_url: str, max_age: timedelta = MAX_AGE) -> str:
        """One read ahead (engine/read_ahead.py, 14 Oct 2026), made only if Reddit's allowance lets it go at once: never
        a wait. "fresh": a check saved within `max_age` is there, nothing read; "read": read now and saved (a page with
        no comment on it included); "failed": an error or a refusal, nothing saved; "later": not read, since it would
        have waited for Reddit's allowance, or (1 Dec 2026, F1) since a visitor's answer is being worked out
        (answering)."""
        max_age = min(max_age, MAX_AGE)
        name = _entry_name(embed_url(comment_url))
        if self._saved(embed_url(comment_url), max_age) is not None:
            return "fresh"
        if self._answers:  # a visitor's answer goes first: this read waits for a ping after it
            return "later"
        before = self._saved_here(name)
        if self._comment_text(comment_url, max_age, wait=False) is _PUT_OFF:
            return "later"
        after = self._saved_here(name)
        return "read" if after is not None and after != before else "failed"

    @contextmanager
    def answering(self):
        """While a visitor's answer is worked out (engine.web; 1 Dec 2026, F1, "reading ahead yields to visitors"):
        reading ahead starts no read meanwhile (read_if_free says "later", so the ping stops and leaves the rest to the
        next), and the answer has Reddit's allowance, the reads' turns and the processor to itself. A read ahead already
        under way finishes (about a second). Answers are counted, so two under way at once are both waited for."""
        with self._lock:
            self._answers += 1
        try:
            yield self
        finally:
            with self._lock:
                self._answers -= 1

    @property
    def answers_under_way(self) -> int:
        """How many visitors' answers are being worked out just now (answering)."""
        return self._answers

    def spare(self) -> float | None:
        """The reads Reddit last said this address has left in its current 10 minutes, less those asked and not answered
        yet; None when it hasn't said in these 10 minutes (no read yet, or they are over: the allowance is back)."""
        with self._lock:
            window = self._window
            if window is None or self._clock() >= window.ends:
                return None
            return window.left - self._in_flight

    def _comment_text(self, comment_url: str, max_age: timedelta, wait: bool = True,
                      wait_at_most: float | None = None, back_within: float | None = None, give_up=None) -> str | None:
        """The comment's text as Reddit shows it now, from a check saved within `max_age` when there is one; None if
        unreadable; _PUT_OFF if there is none and reading it would wait (wait=False) or wait longer than `wait_at_most`;
        _NOT_BACK if it was read but not back within `back_within` seconds of being asked (_read_in_time)."""
        url = embed_url(comment_url)
        saved = self._saved(url, max_age)
        if saved is not None:
            return saved["text"]
        asked = time.monotonic()
        turn = self._turn(wait, wait_at_most)
        if turn is None or turn is _PUT_OFF:
            return turn  # None: it would have waited longer than max_wait, so it is unreadable now (not saved)
        if back_within is None:
            return self._read(url, *turn)
        return self._read_in_time(url, turn, back_within - (time.monotonic() - asked), give_up)

    def _read_in_time(self, url: str, turn: tuple, seconds: float, give_up=None):
        """A visitor's read (1 Dec 2026, F1): made on a thread of its own, and waited for `seconds` at most (the answer's
        time left, its wait for Reddit's turn included). Back in time, its text (None: unreadable). Not back, _NOT_BACK:
        the read goes on by itself and keeps its check when Reddit answers, as any read does (or nothing, when it fails),
        so nothing is lost and the visitor's next try finds it; Reddit counted it when it began, as always. On 1 Dec 2026
        a read already under way at the deadline could hold an answer for as long as Reddit took (up to the page's own
        30-second timeout per step: connecting, the page's first bytes, each later part)."""
        done, got = threading.Event(), []

        def read():
            try:
                got.append(self._read(url, *turn))
            finally:
                done.set()

        try:
            threading.Thread(target=read, name="live-check-read", daemon=True).start()
        except RuntimeError:  # no thread to be had just now: read here, as before, so its turn is never left counted
            return self._read(url, *turn)
        end = time.monotonic() + max(0.0, seconds)
        while True:
            left = max(0.0, end - time.monotonic())
            if done.wait(left if give_up is None else min(left, GIVE_UP_LOOK_SECONDS)):
                return got[0] if got else None
            if time.monotonic() >= end or give_up is not None and give_up():
                return _NOT_BACK

    def _read(self, url: str, start: datetime, now: datetime) -> str | None:
        """The page read at its turn (_turn): its comment's text, kept as a check; None when it couldn't be read."""
        try:
            status, page, fetched_at = self._fetch_at(url, start, now)
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
            return None  # not saved: the next answer asks again (HTTPException: a page cut off halfway, 12 Oct 2026)
        if status != 200:
            return None
        found = _BODY.search(page.decode("utf-8", "replace"))
        if not found:  # a page with no comment on it, or a new layout: never guessed, and kept as unreadable a while
            unreadable = {"fetched_at": fetched_at.isoformat(), "text": None}
            self._keep(_entry_name(url), json.dumps(unreadable).encode("utf-8"))
            return None
        text = html.unescape(" ".join(_TAG.sub("", _BLOCK_TAG.sub(" ", found.group(1))).split()))
        data = json.dumps({"fetched_at": fetched_at.isoformat(), "text": text}, ensure_ascii=False).encode("utf-8")
        self._keep(_entry_name(url), data)
        return text

    def load_bundle(self) -> int:
        """The pre-check's checks, from the bucket's bundle into this machine's folder: each one under 48 hours old,
        unless the folder's own check of that comment is as new or newer. Only when the bundle changed since the last
        load (its generation, from one small metadata read; then one download). How many checks it wrote here."""
        if self.bucket is None:
            return 0
        generation = self.bucket.generation(BUNDLE_NAME)
        if generation is None or generation == self._bundle_generation:
            return 0
        try:
            checks = json.loads(self.bucket.get(BUNDLE_NAME, generation) or b"")["checks"]
        except (ValueError, KeyError, TypeError):
            return 0  # a bundle that can't be read, or that changed again meanwhile: tried again next time
        written = self.take_checks(checks)
        self._bundle_generation = generation
        return written

    def take_checks(self, checks) -> int:
        """Reads made elsewhere ({name: {"fetched_at", "text", "via"}}: the bundle's, the daily plan's), each written
        into this machine's folder when its name and shape are a check's, it is under 48 hours old (a read that found no
        comment too: last_read) and it is newer than this folder's own read of that comment. Nothing else of an entry is
        kept. How many were written here."""
        written = 0
        for name, value in checks.items() if isinstance(checks, dict) else ():
            entry = _entry(json.dumps(value).encode("utf-8")) if _ENTRY_NAME.match(str(name)) else None
            if not self._younger(entry, MAX_AGE):
                continue
            here = self._saved_here(name)
            if here is not None and datetime.fromisoformat(here["fetched_at"]) >= datetime.fromisoformat(
                    entry["fetched_at"]):
                continue
            kept = {key: entry[key] for key in ("fetched_at", "text", "via") if key in entry}
            self._keep(name, json.dumps(kept, ensure_ascii=False).encode("utf-8"))
            written += 1
        return written

    def save_bundle(self) -> int | None:
        """Every read in this machine's folder from the last 48 hours (a page with no comment on it included, so the
        verification record learns of it: last_read), written to the bucket as one object, whatever version is there (a
        pre-check run on its own writes it so). How many it holds; None when it wasn't saved."""
        if self.bucket is None:
            return None
        data, count = self._bundle_data()
        return count if self.bucket.put(BUNDLE_NAME, data) else None

    def share_bundle(self) -> int | None:
        """The same bundle written only over the version this checker last read or wrote (Cloud Storage's
        ifGenerationMatch): how the site writes it, at most hourly (engine/read_ahead.py, 14 Oct 2026). When another
        writer saved one meanwhile (a second server during a deploy), it is read in first (load_bundle: the newer of
        each read) and written once more. How many reads it holds; None when it wasn't written."""
        if self.bucket is None:
            return None
        for _ in range(2):
            data, count = self._bundle_data()
            generation = self.bucket.put_if(BUNDLE_NAME, data, self._bundle_generation)
            if generation is None:
                return None
            if generation != Bucket.CHANGED:
                self._bundle_generation = generation
                return count
            self.load_bundle()
        return None

    def checks_made(self, via: str) -> dict[str, dict]:
        """The reads of the last 48 hours in this machine's folder made another way than the embed page (`via`:
        "bright_data"), by name, as the bundle holds them: what the daily plan passes to the site."""
        found = {}
        for name in self._store.names():
            entry = self._saved_here(name)
            if _ENTRY_NAME.match(name) and self._younger(entry, MAX_AGE) and entry.get("via") == via:
                found[name] = {key: entry[key] for key in ("fetched_at", "text", "via") if key in entry}
        return found

    def saved_count(self) -> int:
        """How many saved checks this checker holds (files in its folder, or entries in memory)."""
        return len(self._store.names())

    def forget_old_checks(self) -> int:
        """Lets go of the checks kept in memory that nothing can use any more: over 48 hours old (check, last_read and the
        bundle all stop at MAX_AGE), or no check at all. Checks kept as files are never deleted by the program: 0. How
        many were let go. Nothing in production calls this: _bundle_data lets the same checks go whenever the bundle is
        made."""
        if not self._memory:
            return 0
        gone = 0
        for name in self._store.names():
            data = self._store.read(name)
            entry = _entry(data)
            if data is not None and not (_ENTRY_NAME.match(name) and self._younger(entry, MAX_AGE)):
                self._store.remove_if_unchanged(name, data)
                gone += 1
        return gone

    def _bundle_data(self) -> tuple[bytes, int]:
        checks = {}
        for name in self._store.names():
            saved = self._store.read(name)
            entry = _entry(saved)
            if _ENTRY_NAME.match(name) and self._younger(entry, MAX_AGE):
                checks[name] = {key: entry[key] for key in ("fetched_at", "text", "via") if key in entry}
            elif self._memory and saved is not None:
                self._store.remove_if_unchanged(name, saved)  # over 48 hours old, or no check: nothing uses it again
        data = json.dumps({"written_at": self._clock().isoformat(), "checks": checks}, ensure_ascii=False)
        return data.encode("utf-8"), len(checks)

    def _saved(self, url: str, max_age: timedelta) -> dict | None:
        """The check of this page saved in this machine's folder within `max_age`; None when there is none."""
        here = self._saved_here(_entry_name(url))
        return here if self._within(here, max_age) else None

    def _saved_here(self, name: str) -> dict | None:
        return _entry(self._store.read(name))

    def _within(self, entry: dict | None, max_age: timedelta) -> bool:
        """Whether a saved check is younger than `max_age`; one that found no comment on the page (text None) counts
        for UNREADABLE_MAX_AGE at most."""
        if entry is None:
            return False
        if entry["text"] is None:
            max_age = min(max_age, UNREADABLE_MAX_AGE)
        return self._younger(entry, max_age)

    def _younger(self, entry: dict | None, max_age: timedelta) -> bool:
        """Whether a saved read is younger than `max_age`, whatever it found."""
        return entry is not None and self._clock() - datetime.fromisoformat(entry["fetched_at"]) < max_age

    def _keep(self, name: str, data: bytes) -> None:
        """Saves a check, whole: in this machine's folder (under another name and then renamed) or in memory. A check
        reading it at the same moment sees all of it or none."""
        self._store.write(name, data)

    def _get(self, url: str, wait: bool = True, wait_at_most: float | None = None):
        """The page, and when its call started: at least min_interval after the call before it started, whichever
        thread made that one, and when Reddit's allowance allows (what Reddit last said is left, spread out no slower
        than one every `refill` seconds; until it has said, a burst, then one every `refill` seconds). Nothing is read
        or counted when it would wait and wait=False, or wait longer than `wait_at_most` seconds (_PUT_OFF; 3 Nov 2026),
        or when it would wait longer than max_wait for Reddit's next 10 minutes (None)."""
        turn = self._turn(wait, wait_at_most)
        if turn is None or turn is _PUT_OFF:
            return turn
        return self._fetch_at(url, *turn)

    def _turn(self, wait: bool = True, wait_at_most: float | None = None):
        """When the next read may start, by the pace _get describes, and the checker's time when that was decided:
        (start, now), the read counted as under way from now on (_fetch_at makes it); or _PUT_OFF or None, as for
        _get, with nothing counted."""
        with self._lock:
            now = self._clock()
            spaced = now if self._last_call is None else max(now,
                                                             self._last_call + timedelta(seconds=self.min_interval))
            start, window, allowed = spaced, self._window, self._allowed
            if window is not None and spaced >= window.ends:
                window, allowed = None, float(self.burst)  # Reddit's 10 minutes are over: its allowance is back
            if window is not None:
                spare = window.left - self._in_flight - self.reserve
                if spare < 1:  # nothing left to spend: the first read of Reddit's next 10 minutes
                    start = window.ends + timedelta(seconds=WINDOW_MARGIN_SECONDS)
                    window, allowed = None, float(self.burst) - 1
                elif spare < self.spread_below and self._last_call is not None:
                    gap = min((window.ends - self._last_call) / spare, timedelta(seconds=self.refill))
                    start = max(spaced, self._last_call + gap)
            else:
                if self._last_call is not None:
                    allowed = min(self.burst, allowed + (spaced - self._last_call).total_seconds() / self.refill)
                if allowed < 1:  # the burst is spent: wait for the next read to be allowed
                    start = spaced + timedelta(seconds=(1 - allowed) * self.refill)
                    allowed = 1.0
                allowed -= 1
            if not wait and start > spaced:
                return _PUT_OFF
            if wait_at_most is not None and (start - now).total_seconds() > wait_at_most:
                return _PUT_OFF
            if (start - now).total_seconds() > self.max_wait:
                return None
            self._window, self._allowed, self._last_call = window, allowed, start
            self._in_flight += 1
        return start, now

    def _fetch_at(self, url: str, start: datetime, now: datetime):
        """The read whose turn _turn gave: waits for `start`, then reads the page; (status, page, start)."""
        try:
            if start > now:
                self._sleep((start - now).total_seconds())
            status, page, *headers = self._fetch(url, {"User-Agent": USER_AGENT})
        finally:
            with self._lock:
                self._in_flight -= 1
        if headers:
            self._learn(headers[0], self._clock())
        return status, page, start

    def _learn(self, headers: dict[str, str], at: datetime) -> None:
        """What a page Reddit sent `at` says is left of its 10 minutes. Answers can come back out of order, so within
        the same 10 minutes the count left only ever goes down."""
        try:
            left, reset = float(headers["x-ratelimit-remaining"]), float(headers["x-ratelimit-reset"])
        except (KeyError, TypeError, ValueError):
            return
        ends = at + timedelta(seconds=reset)
        with self._lock:
            now = self._window
            if now is None or at >= now.ends or ends > now.ends + timedelta(seconds=WINDOW_MARGIN_SECONDS):
                self._window = _Window(left, ends)
            else:
                self._window = _Window(min(now.left, left), now.ends)


def _outcome(body: str | None, quote: str) -> LiveResult:
    """What the comment's text as Reddit shows it now (None: it couldn't be read) says about showing `quote`."""
    if body is None:
        return LiveResult("unknown", "the comment's page couldn't be read")
    if body.strip() in _GONE:
        return LiveResult("gone", f"the comment now reads {body.strip()}")
    if find_quote(body, quote) is None:
        return LiveResult("changed", "the comment no longer says this: it was edited")
    return LiveResult("ok", "the comment still says this")


def _entry_name(url: str) -> str:
    """The name a check of this embed page is saved under, in the folder and in the bucket."""
    return f"{hashlib.sha256(url.encode()).hexdigest()[:32]}.json"


def _entry(data: bytes | None) -> dict | None:
    """A saved check ({"fetched_at", "text"}; text None: the page had no comment on it) read from its file or object;
    None when there is none or it can't be read (it is then read on Reddit again)."""
    if data is None:
        return None
    try:
        entry = json.loads(data)
        datetime.fromisoformat(entry["fetched_at"])
    except (ValueError, KeyError, TypeError):
        return None
    return entry if "text" in entry and (entry["text"] is None or isinstance(entry["text"], str)) else None
