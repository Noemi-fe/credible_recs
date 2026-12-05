"""The library, kept in memory between answers (latency, 12 Oct 2026).

Every answer used to read the whole library again: every thread file (twice: once to check the extractions, once for
retrieval), and every extraction, each of its ~9,500 quotes matched word for word against its comment. That took
2 to 5 seconds per answer, though the library changes only when a builder adds or refreshes threads.

Now the library is read once and kept: its threads (as module 2 reads them) and its checked extractions (as
engine.extract.load_checked checks them), with the problems of any file left out. Before each answer, a cheap
fingerprint of the folders is taken: every .json file's name, size, modification time and identity on disk. If
anything differs from the kept library's, the library is read again from scratch, so an answer never uses a stale
library: a thread added, refreshed or removed counts from the next answer on. The fingerprint costs a few
milliseconds; reading the library, seconds.

One more care, as git takes with its own file times: a disk records modification times in steps (a few milliseconds
on some systems), so a file rewritten twice within one step, at the same size, would look unchanged. A library with a
file changed less than RECENT_SECONDS before it was read is therefore read again by the next answer, until its files
have been still for that long. A file dated further ahead of the clock than that is no change happening now
(engine.memo.changed_just_now, 14 Oct 2026: the deploy's upload dates every file of the site's image an hour ahead in
British Summer Time, and the library had been read again by every answer for the hour after each deploy).

Nothing that reads the kept library may change it (answers make copies when they need to: engine.sources.
without_unusable_comments, engine.profiles.with_profiles). engine/tests/test_library_cache.py checks that an answer
leaves it as it was.

Updated, not read again (1 Dec 2026, F2 library-in-place). F1 traced the live site's 122 s answer to a library read again
after threads read on demand came in: the whole library, and with it everything an answer works out of the library
whole (module 4's name index, about two minutes on the live site's one processor). Now a change that only adds and
removes files is applied to the kept library: each thread file and extraction file that came is read on its own, each
that went is let go, and the result is the library a full read of the folder gives, thread for thread (the same objects
for the threads that stayed, the threads in the same order, the same problems in the same order). What the library
worked out of itself is brought along by the one that worked it out (`on_change`: the name index and what the library
names of each brand's products, engine.pipeline) or here (the category's readable threads, each thread's comments read),
into the updated library's own `remembered`, a copy of the kept one's (FX1, 1 Dec 2026: an answer still running on the
kept library had stored what it worked out from the old threads into the one dict both shared, after the change was
brought along). The name index itself is still the two libraries' (it is changed in place, under its own lock).

What can't be classified is read in full, as before: a file edited under its own name (its size, date or identity
changed), a folder that can't be listed, a library holding a thread file with a problem (a comment pasted into two
threads leaves the later one out of a full read, and which is later can change with a thread coming in: the check of a
new thread's comments against the kept ones sees only the threads that loaded), a comment of a new thread that another
thread holds, and a change of more than IN_PLACE_MOST_OF_THE_LIBRARY of the library's files, where reading what came costs
about what reading all does and what was worked out is better made again. `loaded` then does what it always did.

A file that came just now is kept all the same. The reason a library read just after a change is not kept (a disk dates
files in steps, so a file rewritten at the same size within one step looks the same) is met by hashing each such file
before it is read and again each time the library is asked for, until the file is no longer recent: a file whose content
has changed is a file edited in place, and the library is read in full.

`changes_since` tells what changed (the threads, their checked extractions) to whoever keeps something worked out of the
library (the site's remembered answers), or None when it can't: a full read came in between, or too long ago.
"""

import hashlib
import os
import tempfile
import threading
import time
from collections import Counter, OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from engine.compact import share_check, share_thread
from engine.extract import CheckResult, check_extractions, extracted_dir
from engine.gold import load_threads
from engine.gold import load_threads as load_some_threads  # the threads that came: not counted as a full read
from engine.memo import REQUEST_WORK, changed_just_now, register
from engine.models import Thread

# How many libraries are kept at once (the web demo uses one; the tests make many small ones).
MAX_KEPT = 4
# A library with a file changed this recently when it was read isn't kept: see the module docstring.
RECENT_SECONDS = 2.0
# PROPOSED (F2, 1 Dec 2026): a change of more than this share of the library's threads is read in full. Reading a thread
# costs about 4 ms on Noemi's computer either way (the frozen library of 2,781 threads: 11.9 s), so reading what came is
# cheaper than reading all until nearly all of it has come; the work that grows is what the library worked out of itself,
# and the name index decides that for itself (group_products.NAME_INDEX_REBUILD_SHARE: about a fifth of a category's
# names is where changing it in place costs what making it again does). This line is the other reason: a library that
# has changed by a tenth of itself is read in full, which also puts every kept structure back to what a full read gives,
# so the kept library never drifts far from its files however many changes it has followed.
IN_PLACE_MOST_OF_THE_LIBRARY = 0.10
# A change of this many threads or fewer is read in place whatever the library's size (a small library's share is a thread).
IN_PLACE_ALWAYS = 20
# How many changes are told to whoever asks (changes_since) before the oldest are let go.
CHANGES_KEPT = 64
# How long `refresh` waits for the cache when an answer is using it (an update in place takes a moment, a full read a
# minute on the live site): longer than this, whoever asked does without (engine.web forgets every remembered answer).
REFRESH_WAIT_SECONDS = 2.0


@dataclass(frozen=True)
class KeptLibrary:
    """One library as read: what retrieval and the answers use."""

    threads: list[Thread]  # every thread file that loaded without a problem, in file-name order
    checked: dict[str, CheckResult]  # {thread id: its extraction, checked against it}
    problems: list[str]  # the problems of the files left out, for the answer to report
    # What retrieval works out from these threads that doesn't depend on the request (engine.sources.LocalSource): kept
    # with them, and gone with them when the library is read again. A library updated in place has its own (FX1, 1 Dec
    # 2026), made from the kept one's, so an answer still running on the kept one never writes into it.
    remembered: dict = field(default_factory=dict)


@dataclass(frozen=True)
class LibraryChange:
    """What one update in place changed in a kept library (changes_since)."""

    serial: int  # this change's number among the folder's changes: changes_since(folder, serial) tells the later ones
    came: tuple[str, ...]  # the ids of threads whose thread file came in
    went: tuple[str, ...]  # the ids of threads whose thread file went
    ids: frozenset[str]  # every thread id with a file that came or went (an extraction too)
    # The threads of those ids that exist: the new object of one that came or stayed (its extraction came or went),
    # the old object of one that went. What decides whether a request's thread list may have changed.
    threads: tuple[Thread, ...]
    checked_in: dict[str, CheckResult]  # the checked extractions that came in (those of `ids` the library has now)
    checked_out: dict[str, CheckResult]  # the checked extractions that went (those of `ids` the library had before)
    seconds: float = 0.0  # how long reading the files and making the new library took (not the listeners' work)


_kept: OrderedDict[str, tuple[tuple, KeptLibrary]] = OrderedDict()  # folder -> (fingerprint, library), latest last
_lock = threading.RLock()


@dataclass
class _Following:
    """What is kept about one folder besides its library: the files not yet trusted, and its changes."""

    # (0 for threads/, 1 for extracted/, file name) -> the hash of the file's bytes taken before it was read: of every file
    # that came while it was recent (changed_just_now), until it is no longer.
    unsettled: dict[tuple[int, str], str] = field(default_factory=dict)
    changes: deque = field(default_factory=lambda: deque(maxlen=CHANGES_KEPT))  # LibraryChange, oldest first
    serial: int = 0  # the number of the last change, or full read of a library already kept
    lost: int = 0  # the number of the last change let go of (or read in full): changes_since can't tell any before it


_following: dict[str, _Following] = {}
_listeners: list[Callable[[KeptLibrary, LibraryChange], float | None]] = []


def on_change(listener: Callable[[KeptLibrary, LibraryChange], float | None]) -> None:
    """Asks to be told, with the library as updated and what changed, each time a kept library is updated in place
    (inside `loaded`, with the cache's lock held): to bring along what it worked out of the library (engine.pipeline: the
    name index and the library's ranges). It answers how many seconds its own work took, or None; the log line says so.
    A listener that raises is reported, and the library is read in full next time (it can't be trusted to be in step)."""
    if listener not in _listeners:
        _listeners.append(listener)


def serial(threads_dir: Path) -> int:
    """The number of the last change of a folder's kept library (0 for none yet). Never waits for the cache's lock."""
    follow = _following.get(str(Path(threads_dir).resolve()))
    return follow.serial if follow is not None else 0


def changes_since(threads_dir: Path, through: int) -> list[LibraryChange] | None:
    """The changes made to a folder's kept library after number `through` (`serial` told it), oldest first; [] for none.
    None when they can't be told: the library was read in full since (a file edited, a change too big: everything may
    have changed), or the changes were let go of (CHANGES_KEPT). Never waits for the cache's lock (a change in the making
    is told by the next ask)."""
    follow = _following.get(str(Path(threads_dir).resolve()))
    if follow is None:
        return []
    if follow.lost > through:
        return None
    return [change for change in list(follow.changes) if isinstance(change, LibraryChange) and change.serial > through]


def release(threads_dir: Path, through: int) -> None:
    """Whoever asked for the changes (changes_since) has dealt with those up to number `through`: they are let go of (they
    hold the threads that went, which are big), and changes_since tells none of them again (it answers None to an ask from
    before them: the changes it can't tell)."""
    follow = _following.get(str(Path(threads_dir).resolve()))
    if follow is None:
        return
    with _lock:
        while follow.changes and follow.changes[0].serial <= through:
            follow.lost = max(follow.lost, follow.changes.popleft().serial)


def loaded(threads_dir: Path) -> KeptLibrary:
    """The library whose threads are in `threads_dir` (extractions next to it, in extracted/): read once and kept until
    one of its files changes, then brought up to date in place when the change only added and removed files, and read
    in full otherwise (the module docstring). Broken files are left out and named in `problems`, as answers do
    (engine.extract.load_checked with skip_broken); a missing threads folder raises engine.gold.GoldSetError."""
    return _loaded(Path(threads_dir), reread=True)


def refresh(threads_dir: Path) -> KeptLibrary | None:
    """The kept library of a folder brought up to date in place, as `loaded` does, but never read in full: None when
    nothing is kept yet, when the change can't be applied in place (the next `loaded` reads it in full then), or when the
    cache is busy for more than REFRESH_WAIT_SECONDS (an answer reading the library in full, say). For whoever needs to
    know what changed now, without waiting for an answer (engine.web, at the keep-warm ping, and for a page following
    its reading)."""
    return _loaded(Path(threads_dir), reread=False, wait=REFRESH_WAIT_SECONDS)


def _loaded(threads_dir: Path, reread: bool, wait: float | None = None) -> KeptLibrary | None:
    if not _lock.acquire(timeout=-1 if wait is None else wait):
        return None
    try:
        return _loaded_holding_the_lock(threads_dir, reread)
    finally:
        _lock.release()


def _loaded_holding_the_lock(threads_dir: Path, reread: bool) -> KeptLibrary | None:
    key = str(threads_dir.resolve())
    started = time.time_ns()
    now = fingerprint(threads_dir)
    found = _kept.get(key)
    if found is not None:
        library = _bring_up_to_date(key, threads_dir, found, now, started)
        if library is not None:
            _kept[key] = (now, library)
            _kept.move_to_end(key)
            return library
    if not reread:
        return None
    if found is not None:
        # Let go first, with what it worked out (15 Oct 2026, the live site's memory): read while the old one was
        # still kept, the library was in memory twice for a while (with ~1,950 threads, about 430 MB more).
        del _kept[key]
        found[1].remembered.clear()
        found = None
        _note_read_in_full(key)
    library = _read(threads_dir)
    if not _changed_just_now(now, started):
        _kept[key] = (now, library)
        _kept.move_to_end(key)
        while len(_kept) > MAX_KEPT:
            _forget_folder(next(iter(_kept)))
    else:
        _kept.pop(key, None)  # a file changed just now: read again next time
    return library


def _forget_folder(key: str) -> None:
    """The oldest kept library let go (MAX_KEPT): its folder's next read is a full one, and what changed meanwhile isn't
    known. A folder's numbers are never started again: whoever holds one (engine.web) must never find it ahead."""
    _kept.pop(key, None)
    _note_read_in_full(key)


def forget() -> None:
    """Drops every kept library: the next answer reads its library again (and the changes told are told no more)."""
    with _lock:
        _kept.clear()
        _following.clear()


register(forget, answers=False)  # engine.memo.forget_all empties it too; forget_answers keeps what was read


def _note_read_in_full(key: str) -> None:
    """A kept library of this folder was read in full instead of updated: what changed isn't known."""
    follow = _following.setdefault(key, _Following())
    follow.serial += 1
    follow.lost = follow.serial
    follow.unsettled.clear()


# A kept library's `remembered` keeps what answers worked out for one request's product type under REQUEST_WORK
# (engine.memo; 15 Oct 2026; engine.sources.LocalSource: each thread's relevance to a type, its talk about an ingredient,
# whether its title names another type): forget_request_work drops it, keeping what the library worked out of itself
# whatever the request (each thread's comments read, each category's readable threads, the name index, the ranges).


def forget_request_work() -> None:
    """What every kept library worked out for requests' product types, dropped (engine.memo.forget_answers)."""
    with _lock:
        for _, library in _kept.values():
            library.remembered.pop(REQUEST_WORK, None)


register(forget_request_work)  # what answers worked out: engine.memo.forget_answers empties it


def fingerprint(threads_dir: Path) -> tuple:
    """Every .json file of the threads folder and of its extracted/ folder next to it: (name, size, modification time
    in nanoseconds, identity on disk). Taken before reading, so a file changed while the library is read makes the next
    fingerprint differ, and the library is read again."""
    return tuple(_files(folder) for folder in (Path(threads_dir), extracted_dir(threads_dir)))


def _files(folder: Path) -> tuple | None:
    try:
        with os.scandir(folder) as entries:
            found = []
            for entry in entries:
                if entry.name.endswith(".json"):
                    info = entry.stat()
                    found.append((entry.name, info.st_size, info.st_mtime_ns, info.st_ino))
    except (FileNotFoundError, NotADirectoryError):
        return None
    return tuple(sorted(found))


def _changed_just_now(fingerprint: tuple, started: int) -> bool:
    """Whether any file of a fingerprint may have been changing when reading began at `started` (nanoseconds):
    engine.memo.changed_just_now, with this module's RECENT_SECONDS."""
    return any(changed_just_now(mtime, started, RECENT_SECONDS)
               for files in fingerprint if files for _, _, mtime, _ in files)


def _read(threads_dir: Path) -> KeptLibrary:
    thread_problems: list[str] = []
    # 5 Nov 2026: objects of one shape share one set of field names (engine/compact.py), shared as each thread and each
    # extraction is read, so a library read again is never in memory at its full size.
    threads = load_threads(threads_dir, skip_broken=True, problems=thread_problems, each=share_thread)
    checked, problems = check_extractions(threads_dir, threads, each=share_check)
    return KeptLibrary(threads, checked, thread_problems + problems)


# --- Updating a kept library in place (F2 library-in-place, 1 Dec 2026) ---

def _digest(path: Path) -> str | None:
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    except OSError:
        return None


class _ReadInFull(Exception):
    """An update in place that can't be made (the reason is the message): the library is read in full."""


def _bring_up_to_date(key: str, threads_dir: Path, found: tuple[tuple, KeptLibrary], now: tuple,
                      started: int) -> KeptLibrary | None:
    """The kept library, as the folder holds it now, made from the kept one by what came and went; the same library when
    nothing did. None when the change can't be applied in place and the library has to be read in full (the module
    docstring says which). A failure while applying it is a change that can't be classified, whatever it was."""
    then, library = found
    follow = _following.get(key)
    if then == now and (follow is None or not follow.unsettled):
        return library
    follow = _following.setdefault(key, _Following())
    try:
        return _update(key, threads_dir, then, library, now, started, follow)
    except _ReadInFull as why:
        print(f"Library not updated in place ({why}): it is read in full.", flush=True)
        return None
    except Exception as error:  # a file that changed under us, a listener that failed: read in full, as always
        print(f"Library update in place failed ({type(error).__name__}); it is read in full instead.", flush=True)
        library.remembered.clear()  # it may be half brought along: what it holds is made again when asked
        return None


def _update(key: str, threads_dir: Path, then: tuple, library: KeptLibrary, now: tuple, started: int,
            follow: _Following) -> KeptLibrary | None:
    folders = (threads_dir, extracted_dir(threads_dir))
    if any(files is None for files in (*then, *now)):
        raise _ReadInFull("a folder couldn't be listed")
    before = [{name: rest for name, *rest in files} for files in then]
    after = [{name: rest for name, *rest in files} for files in now]
    came = [sorted(name for name in after[i] if name not in before[i]) for i in (0, 1)]
    went = [sorted(name for name in before[i] if name not in after[i]) for i in (0, 1)]
    if any(name in before[i] and before[i][name] != rest for i in (0, 1) for name, rest in after[i].items()):
        raise _ReadInFull("a file was edited under its own name")
    # The files not yet trusted (they came while recent): still what was read? A file edited at the same size and date
    # as before is told by its content only.
    for (i, name), digest in list(follow.unsettled.items()):
        if name not in after[i]:
            del follow.unsettled[(i, name)]
        elif _digest(folders[i] / name) != digest:
            raise _ReadInFull("a file that came just now was written again")
        elif not changed_just_now(after[i][name][1], started, RECENT_SECONDS):
            del follow.unsettled[(i, name)]
    stems = sorted({name.removesuffix(".json") for i in (0, 1) for name in (*came[i], *went[i])})
    if not stems:
        return library  # nothing came or went: the files not yet trusted were looked at again
    if len(stems) > max(IN_PLACE_ALWAYS, IN_PLACE_MOST_OF_THE_LIBRARY * len(library.threads)):
        raise _ReadInFull(f"{len(stems)} threads changed, past the share read in place")
    if any(problem.startswith(f"{folders[0].name}/") for problem in library.problems):
        raise _ReadInFull("a thread file with a problem is in the library")
    began = time.perf_counter()
    stem_set = set(stems)
    old_by_id = {t.id: t for t in library.threads}
    thread_files_came = {name.removesuffix(".json") for name in came[0]}
    thread_files_went = {name.removesuffix(".json") for name in went[0]}
    digests: dict[tuple[int, str], str] = {}
    for i in (0, 1):  # before reading: a file edited after this hash is a file whose content isn't what was read
        for name in came[i]:
            if changed_just_now(after[i][name][1], started, RECENT_SECONDS):
                if (digest := _digest(folders[i] / name)) is None:
                    raise _ReadInFull("a file that came couldn't be read")
                digests[(i, name)] = digest
    with tempfile.TemporaryDirectory(prefix="library-in-place-") as staging:
        # The files that came, seen as a folder of their own (links), read by the code that reads a whole folder, so a
        # file is read exactly as in a full read (its problems worded alike, its thread checked alike).
        threads_staged = Path(staging) / folders[0].name
        extracted_staged = extracted_dir(threads_staged)
        threads_staged.mkdir()
        extracted_staged.mkdir()
        for name in came[0]:
            (threads_staged / name).symlink_to(folders[0] / name)
        new_problems: list[str] = []
        ids_read: set[str] = set()

        def read(thread: Thread) -> None:
            share_thread(thread)
            ids_read.update(c.id for c in thread.comments)

        read_threads = load_some_threads(threads_staged, skip_broken=True, problems=new_problems, each=read)
        if ids_read and not ids_read.isdisjoint(c.id for t in library.threads for c in t.comments):
            raise _ReadInFull("a comment of a new thread is in another thread")
        new_by_id = {t.id: t for t in read_threads}

        def thread_of(stem: str) -> Thread | None:
            if stem in thread_files_came:
                return new_by_id.get(stem)
            return None if stem in thread_files_went else old_by_id.get(stem)

        to_check = [stem for stem in stems if f"{stem}.json" in after[1]]
        for stem in to_check:
            (extracted_staged / f"{stem}.json").symlink_to(folders[1] / f"{stem}.json")
        results, check_problems = check_extractions(
            threads_staged, [thread for stem in to_check if (thread := thread_of(stem)) is not None], each=share_check)
    # The library as a full read of the folder makes it.
    gone_threads = {stem: old_by_id[stem] for stem in thread_files_went if stem in old_by_id}
    threads = sorted([t for t in library.threads if t.id not in thread_files_went] + read_threads,
                     key=lambda t: f"{t.id}.json")
    checked = {tid: result for tid, result in library.checked.items() if tid not in stem_set}
    checked.update(results)
    checked = dict(sorted(checked.items(), key=lambda pair: f"{pair[0]}.json"))
    problems = _problems_after(library.problems, stem_set, folders, new_problems, check_problems)
    changed_threads = tuple(thread for stem in stems if (thread := thread_of(stem) or gone_threads.get(stem)) is not None)
    change = LibraryChange(
        follow.serial + 1, tuple(sorted(thread_files_came & new_by_id.keys())), tuple(sorted(gone_threads)),
        frozenset(stems), changed_threads, {stem: results[stem] for stem in stems if stem in results},
        {stem: library.checked[stem] for stem in stems if stem in library.checked}, time.perf_counter() - began)
    # The updated library's own `remembered` (FX1, 1 Dec 2026): answers still running on the kept library store what they
    # work out from its threads into its own, never into the updated one's, where it would stand, stale, after the
    # change was brought along (a category's readable threads without the threads that came, a name index or ranges
    # without their names, a thread's relevance from the thread an id held before). Copies of the dicts only, each
    # taken at once (in C, with no switch of threads): what they hold is shared, as before.
    remembered = dict(library.remembered)
    if isinstance(remembered.get(REQUEST_WORK), dict):
        remembered[REQUEST_WORK] = dict(remembered[REQUEST_WORK])
    updated = KeptLibrary(threads, checked, problems, remembered)
    _bring_along(remembered, change, thread_files_went, thread_files_came, read_threads)
    index_seconds = 0.0
    try:
        for listener in _listeners:
            index_seconds += listener(updated, change) or 0.0
    except Exception as error:  # what the listener keeps isn't in step: nothing is trusted, the library is read in full
        print(f"Library update in place: a listener failed ({type(error).__name__}); the library is read in full instead.",
              flush=True)
        library.remembered.clear()  # what it kept may be half brought along (the name index is the two libraries')
        return None
    follow.serial = change.serial
    if len(follow.changes) == follow.changes.maxlen:
        follow.lost = max(follow.lost, follow.changes[0].serial)  # the oldest is let go: changes_since can't tell it
    follow.changes.append(change)
    follow.unsettled.update(digests)
    _say(change, index_seconds)
    return updated


def _problems_after(old: list[str], stems: set[str], folders: tuple[Path, Path], thread_problems: list[str],
                    check_problems: list[str]) -> list[str]:
    """A full read's problems (the threads folder's, then the extractions', each in file order) after the files of
    `stems` were read again: the old ones of those files left out, the new ones put where a full read puts them."""
    def stem_of(problem: str) -> str:
        return problem.split(": ", 1)[0].rsplit("/", 1)[-1].removesuffix(".json")

    def file_of(problem: str) -> str:
        return problem.split(": ", 1)[0]

    groups = []
    for folder, new in zip(folders, (thread_problems, check_problems)):
        mine = [p for p in old if p.startswith(f"{folder.name}/") and stem_of(p) not in stems]
        groups.append(sorted(mine + new, key=file_of))  # stable: a file's problems stay in the order they were found
    others = [p for p in old if not any(p.startswith(f"{folder.name}/") for folder in folders)]
    return groups[0] + groups[1] + others


def _bring_along(remembered: dict, change: LibraryChange, went: set[str], came: set[str], read: list[Thread]) -> None:
    """What the kept library keeps for retrieval (engine.sources.LocalSource: ("readable", category) for each category's
    readable threads, ("comments read", thread id) for each thread's comments, and under REQUEST_WORK what is worked out
    per thread and type), made right for the threads that came and went: a thread that went takes its own with it, and a
    category with a thread that came or went has its list made again from the old list's threads (copies are not made
    for those that stayed). What isn't here is made when asked, as before."""
    from engine.sources import without_unusable_comments

    for stem in went:
        remembered.pop(("comments read", stem), None)
    work = remembered.get(REQUEST_WORK)
    if went and work:
        # Looked at as a copy, taken at once (FX1, 1 Dec 2026): answers on other threads add to the work while it is
        # looked through, and a dict that changes size under a look fails it ("dictionary changed size during
        # iteration"), which read the library in full and dropped its name index.
        for work_key in [k for k in list(work) if isinstance(k, tuple) and len(k) > 1 and k[1] in went]:
            work.pop(work_key, None)
    categories = {t.category for t in change.threads if t.id in went | came}
    for category in categories:
        listed = remembered.get(("readable", category))
        if listed is not None:
            kept = [t for t in listed if t.id not in went and t.id not in came]
            kept += [without_unusable_comments(t) for t in read if t.category == category]
            remembered[("readable", category)] = sorted(kept, key=lambda t: f"{t.id}.json")


def _say(change: LibraryChange, index_seconds: float) -> None:
    """The one log line of a change (1 Dec 2026, F1: the site logged nothing when threads read on demand came in or
    went, so no one could say which ping changed the library): how many came and went, of which kinds (product types,
    never a thread's title), and the seconds the library's update and the name index took."""
    kinds = Counter(m.product_type.strip().lower() for results in (change.checked_in, change.checked_out)
                    for result in results.values() for m in result.kept if m.product_type)
    shown = ", ".join(kind for kind, _ in kinds.most_common(6))
    more = f" and {len(kinds) - 6} more" if len(kinds) > 6 else ""
    print(f"Library changed in place: {len(change.came)} thread(s) in, {len(change.went)} out, {len(change.ids)} with "
          f"files that came or went (kinds: {shown or 'none given'}{more}); reading them took {change.seconds:.2f} s, "
          f"the name index {index_seconds:.2f} s.", flush=True)
