"""New threads join the loaded library without a rebuild (F2 library-in-place, 1 Dec 2026).

F1 traced the live site's 122 s answer of 1 Dec to module 4's name index being made again for a whole category after
the library changed (engine.group_products.LibraryNameIndex), and E10 makes the library change more often. Now the
index, what the library names of each brand's products, the kept library and the remembered answers follow a change
thread by thread. Every test here says the same thing in a different place: what is kept in place is what a full
rebuild gives.

Every library, name and request here is made up. Nothing reads data/ and nothing reaches the network.
"""

import random

import pytest

from engine import group_products as gp
from engine.group_products import ProductMention, library_name_index, library_ranges

# --- The name index grows and shrinks in place ---

BRANDS = ["soon", "jung", "soonjung", "cera", "ve", "cerave", "lodge", "lodgee", "tir", "tirtir", "black", "decker",
          "fellow", "stagg", "zojirushi", "zojurushi", "our", "place", "kitchenaid", "anker", "and", "max", "2", "pro"]
KINDS = ["kettle", "kettles", "electric kettle", "pan", "pans", "skillet", "shampoo", "wallet", "leather wallet",
         "cleanser", "sa cleanser", "mini", "line", "set", "bottle"]
TYPES = ["kettle", "electric kettle", "skillet", "shampoo", "wallet", "cleanser", "gooseneck kettle", "", None]
CATEGORIES = ["kitchen", "skincare", "general"]


def made_up_thread(rng: random.Random, tid: str) -> list[ProductMention]:
    """A thread's mentions: names of one to four words, brand-like and kind-like, as the AI types them."""
    found = []
    for i in range(rng.randint(2, 7)):
        words = [rng.choice(BRANDS) for _ in range(rng.randint(0, 2))] + ([rng.choice(KINDS)] if rng.random() < 0.8 else [])
        name = " ".join(words) or rng.choice(BRANDS)
        found.append(ProductMention(tid, f"{tid}c{i}", name.title() if rng.random() < 0.5 else name,
                                    rng.choice(CATEGORIES), rng.choice(["recommend", "warn", "neutral"]),
                                    rng.choice(TYPES), "a quote"))
    return found


def everything(library: dict[str, list[ProductMention]]) -> list[ProductMention]:
    return [m for tid in sorted(library) for m in library[tid]]


def what_an_index_says(index) -> dict:
    """Every category's names, and for them all the candidates and the pairs the quick look leaves: the whole of what a
    grouping can ask of a NameIndex (NameIndex.among, over every name it holds)."""
    said = {}
    for category in sorted(index):
        made = index[category]
        names = sorted(made.candidates)
        said[category] = (names, made.among(names))
    return said


def what_ranges_hold(ranges) -> tuple:
    """A LibraryRanges' tables, in the order they were made (a name is asked in that order)."""
    return ({c: {first: list(names) for first, names in firsts.items()} for c, firsts in ranges._names.items()},
            {c: list(every.items()) for c, every in ranges._every.items()})


def test_the_index_made_by_update_is_the_one_a_full_rebuild_makes():
    # Over random sequences of threads coming in and going out, the in-place index equals a fresh library_name_index of
    # the threads that are left: the same names, the same bases, the same pairs, in every category.
    for seed in range(6):
        rng = random.Random(seed)
        library: dict[str, list[ProductMention]] = {}
        kept = library_name_index([])
        for step in range(40):
            if library and (len(library) > 12 or rng.random() < 0.4):
                gone = rng.choice(sorted(library))
                kept.update([], library.pop(gone))
            else:
                tid = f"t{seed}x{step}"
                library[tid] = made_up_thread(rng, tid)
                kept.update(library[tid], [])
            if step % 3 == 0:
                for category in sorted(kept):
                    kept[category]  # some categories are made before later changes, some after
            fresh = library_name_index(everything(library))
            assert what_an_index_says(kept) == what_an_index_says(fresh), (seed, step)
            assert what_ranges_hold(gp.library_ranges_from(kept)) == what_ranges_hold(library_ranges(everything(library)))


def test_a_thread_taken_out_and_put_back_leaves_the_index_as_it_was():
    rng = random.Random(3)
    library = {f"t{i}": made_up_thread(rng, f"t{i}") for i in range(10)}
    kept = library_name_index(everything(library))
    for category in sorted(kept):
        kept[category]
    before = what_an_index_says(kept)
    for tid in ("t2", "t5", "t7"):
        kept.update([], library[tid])
        kept.update(library[tid], [])
    assert what_an_index_says(kept) == before


def test_a_name_in_two_threads_stays_until_both_are_gone():
    # One name can come from several threads: it leaves the index with the last of them, not the first.
    one = [ProductMention("a", "a1", "Fellow Stagg kettle", "kitchen", "recommend", "kettle", "q")]
    two = [ProductMention("b", "b1", "Fellow Stagg kettle", "kitchen", "recommend", "kettle", "q"),
           ProductMention("b", "b2", "Zojirushi kettle", "kitchen", "recommend", "kettle", "q")]
    kept = library_name_index(one + two)
    kept["kitchen"]
    kept.update([], one)
    assert ("fellow", "stagg", "kettle") in kept["kitchen"].candidates
    kept.update([], two)
    assert "kitchen" not in kept  # no name is left in the category
    assert what_an_index_says(kept) == what_an_index_says(library_name_index([]))


def test_a_name_that_is_also_another_names_base_stays_while_either_holds_it():
    # "fellow" is a name of its own and the base of "fellow kettle" in the type kettle.
    bare = [ProductMention("a", "a1", "Fellow", "kitchen", "recommend", "kettle", "q")]
    full = [ProductMention("b", "b1", "Fellow kettle", "kitchen", "recommend", "kettle", "q")]
    kept = library_name_index(bare + full)
    kept["kitchen"]
    kept.update([], bare)
    assert ("fellow",) in kept["kitchen"].candidates  # still the base of "fellow kettle"
    assert what_an_index_says(kept) == what_an_index_says(library_name_index(full))
    kept.update(bare, [])
    kept.update([], full)
    assert what_an_index_says(kept) == what_an_index_says(library_name_index(bare))


def test_a_category_made_after_the_changes_is_made_from_what_is_left():
    rng = random.Random(8)
    library = {f"t{i}": made_up_thread(rng, f"t{i}") for i in range(8)}
    kept = library_name_index(everything(library))
    gone = library.pop("t3")
    kept.update([], gone)
    added = library["t99"] = made_up_thread(rng, "t99")
    kept.update(added, [])
    assert what_an_index_says(kept) == what_an_index_says(library_name_index(everything(library)))


def test_taking_out_what_was_never_put_in_is_refused_not_guessed():
    kept = library_name_index([ProductMention("a", "a1", "Fellow kettle", "kitchen", "recommend", "kettle", "q")])
    stranger = [ProductMention("z", "z1", "Zojirushi kettle", "kitchen", "recommend", "kettle", "q")]
    with pytest.raises(ValueError):
        kept.update([], stranger)


def test_the_names_pairs_are_the_same_whatever_order_the_index_was_made_in():
    # The pairs of a name are a function of the two names alone: the index made in one go, name by name, or in halves.
    rng = random.Random(21)
    library = {f"t{i}": made_up_thread(rng, f"t{i}") for i in range(14)}
    whole = library_name_index(everything(library))
    by_name = library_name_index([])
    for tid in sorted(library, reverse=True):
        by_name.update(library[tid], [])
    assert what_an_index_says(by_name) == what_an_index_says(whole)


# --- The pairs found for names that come in are the pairs the quick look leaves, whatever order they come in ---

from engine import match_products  # noqa: E402
from engine.tests.test_match_products import TRICKY_NAMES  # noqa: E402


def what_the_quick_look_leaves(names):
    """Every pair, looked at both ways round: the candidates, and the pairs in order. The reference, with no index."""
    candidates = {a: {b for b in names if b != a and (not match_products._cannot_match(a, b)
                                                       or not match_products._cannot_match(b, a))} for a in names}
    open_pairs = {(a, b) for a in names for b in candidates[a] if not match_products._cannot_match(a, b)}
    return candidates, open_pairs


def test_names_coming_in_one_at_a_time_find_every_pair_the_quick_look_leaves():
    for order in range(5):
        names = sorted(set(TRICKY_NAMES))
        random.Random(order).shuffle(names)
        index = gp.NameIndex([])
        for name in names:
            index.change({name: 1}, {})
        assert index.among(sorted(names)) == what_the_quick_look_leaves(names), order


def test_names_coming_in_in_groups_and_going_find_every_pair_the_quick_look_leaves():
    rng = random.Random(33)
    stems = ["soon", "jung", "soonjung", "cera", "ve", "cerave", "kettle", "kettles", "kettel", "pan", "pans", "and",
             "creuset", "creseut", "lodge", "lodgee", "max", "jmax", "j", "2", "22", "bha", "bhas", "hur", "hurr", "a",
             "spf", "50", "spf50", "fab", "fabs", "tir", "tirtir", "black", "decker", "blackdecker"]
    names = sorted({tuple(rng.choice(stems) for _ in range(rng.randint(1, 4))) for _ in range(300)})
    names = [name for name in names if set(name) != {"and"}] + [("and",)]  # an "and" alone is a candidate of every name
    rng.shuffle(names)
    index, held = gp.NameIndex(names[:100]), set(names[:100])
    for start in range(100, 300, 25):
        group = names[start:start + 25]
        gone = rng.sample(sorted(held), 10)
        index.change({name: 1 for name in group}, {name: 1 for name in gone})
        held = (held | set(group)) - set(gone)
        assert index.among(sorted(held)) == what_the_quick_look_leaves(sorted(held)), start
    assert len(held) > 100


# --- The loaded library is updated, not read again (engine/library_cache.py) ---

import hashlib  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import time  # noqa: E402

from engine import library_cache  # noqa: E402
from engine.tests.test_library_cache import settled  # noqa: E402
from engine.tests.test_pipeline import ZOJI_1, comment, kettle_thread, library, mention  # noqa: E402

COMMENT_TEXTS = {
    "zoji": "My Zojirushi kettle has lasted 6 years and still boils perfectly.",
    "fellow": "The Fellow Stagg kettle has been great for 3 years, a lovely pour.",
    "chef": "The Chefman kettle died after 6 months of use.",
    "wallet": "My Secrid leather wallet has lasted 5 years and still looks new.",
}


def write_thread(root, tid: str, kind: str = "zoji", product: str = "Zojirushi kettle", category: str = "kitchen",
                 with_extraction: bool = True, comment_id: str | None = None) -> None:
    """One more made-up thread in a library folder: a post and one comment, with its extraction. The comment's id is
    the thread's (so no two threads share one) unless it is given."""
    cid = comment_id or f"c{tid}"
    text = COMMENT_TEXTS[kind]
    thread = kettle_thread(tid, [comment(cid, tid, text)])
    thread["category"] = category
    (root / "threads" / f"{tid}.json").write_text(json.dumps(thread), encoding="utf-8")
    if with_extraction:
        write_extraction(root, tid, [mention(cid, product, text, category=category)])


def write_extraction(root, tid: str, mentions: list[dict]) -> None:
    (root / "extracted" / f"{tid}.json").write_text(json.dumps({
        "thread_id": tid, "instructions_version": "extract-v5", "extracted_at": "2026-10-09T10:00:00Z",
        "extractor": "claude-code", "mentions": mentions}), encoding="utf-8")


def age(root, *names: str, folders: tuple[str, ...] = ("threads", "extracted")) -> None:
    """Dates these files a minute ago, as `settled` does for a whole library (in these folders: a file already seen is
    never dated again, which would be an edit)."""
    past = time.time_ns() - 60 * 10**9
    for name in names:
        for folder in folders:
            if (root / folder / name).exists():
                os.utime(root / folder / name, ns=(past, past))


READ_IN_FULL = library_cache._read  # what a full read gives, for the comparisons: never counted as the cache's own


def counting_full_reads(monkeypatch) -> list:
    reads = []
    real = READ_IN_FULL
    monkeypatch.setattr(library_cache, "_read", lambda *a, **k: reads.append(1) or real(*a, **k))
    return reads


def assert_it_is_what_a_full_read_gives(root, kept) -> None:
    fresh = READ_IN_FULL(root / "threads")
    assert [t.model_dump() for t in kept.threads] == [t.model_dump() for t in fresh.threads]  # in the same order
    assert list(kept.checked) == list(fresh.checked)
    assert {tid: r.model_dump() if hasattr(r, "model_dump") else r for tid, r in kept.checked.items()} == {
        tid: r.model_dump() if hasattr(r, "model_dump") else r for tid, r in fresh.checked.items()}
    assert kept.problems == fresh.problems


def test_a_thread_that_comes_in_is_added_to_the_kept_library_not_read_again(tmp_path, monkeypatch):
    root = settled(library(tmp_path))
    before = library_cache.loaded(root / "threads")
    reads = counting_full_reads(monkeypatch)
    write_thread(root, "1kett09", "fellow", "Fellow Stagg kettle")
    age(root, "1kett09.json")
    after = library_cache.loaded(root / "threads")
    assert reads == []
    assert "1kett09" in [t.id for t in after.threads] and "1kett09" in after.checked
    assert "1kett09" not in [t.id for t in before.threads]  # the library the answer held before is as it was
    assert_it_is_what_a_full_read_gives(root, after)


def test_a_thread_that_goes_out_leaves_the_kept_library_not_read_again(tmp_path, monkeypatch):
    root = settled(library(tmp_path))
    library_cache.loaded(root / "threads")
    reads = counting_full_reads(monkeypatch)
    (root / "extracted" / "1kett02.json").unlink()
    (root / "threads" / "1kett02.json").unlink()
    after = library_cache.loaded(root / "threads")
    assert reads == []
    assert "1kett02" not in [t.id for t in after.threads] and "1kett02" not in after.checked
    assert_it_is_what_a_full_read_gives(root, after)


def test_threads_that_come_in_and_go_out_together_in_any_order_are_what_a_full_read_gives(tmp_path, monkeypatch):
    rng = random.Random(4)
    root = settled(library(tmp_path))
    library_cache.loaded(root / "threads")
    reads = counting_full_reads(monkeypatch)
    ids = [f"{rng.choice('abXYz9')}{rng.randint(10, 99)}{rng.choice('Qbc')}" for _ in range(40)]
    for step, tid in enumerate(dict.fromkeys(ids)):
        if (root / "threads" / f"{tid}.json").exists():
            (root / "extracted" / f"{tid}.json").unlink(missing_ok=True)
            (root / "threads" / f"{tid}.json").unlink()
        else:
            write_thread(root, tid, rng.choice(["zoji", "fellow", "chef", "wallet"]), rng.choice(
                ["Zojirushi kettle", "Fellow Stagg kettle", "Chefman kettle", "Secrid wallet"]),
                category=rng.choice(["kitchen", "general"]), with_extraction=rng.random() < 0.8)
        age(root, f"{tid}.json")
        assert_it_is_what_a_full_read_gives(root, library_cache.loaded(root / "threads"))
    assert reads == []


def test_an_extraction_that_comes_after_its_thread_is_added_to_its_thread(tmp_path, monkeypatch):
    root = settled(library(tmp_path))
    library_cache.loaded(root / "threads")
    reads = counting_full_reads(monkeypatch)
    write_thread(root, "1kett08", with_extraction=False)
    age(root, "1kett08.json", folders=("threads",))
    first = library_cache.loaded(root / "threads")
    assert "1kett08" in [t.id for t in first.threads] and "1kett08" not in first.checked
    assert_it_is_what_a_full_read_gives(root, first)
    write_extraction(root, "1kett08", [mention("c1kett08", "Zojirushi kettle", COMMENT_TEXTS["zoji"])])
    age(root, "1kett08.json", folders=("extracted",))
    second = library_cache.loaded(root / "threads")
    assert "1kett08" in second.checked
    assert_it_is_what_a_full_read_gives(root, second)
    assert reads == []


def test_an_extraction_that_comes_before_its_thread_is_reported_until_the_thread_comes(tmp_path, monkeypatch):
    root = settled(library(tmp_path))
    library_cache.loaded(root / "threads")
    write_extraction(root, "1kett07", [mention("c1kett07", "Zojirushi kettle", COMMENT_TEXTS["zoji"])])
    age(root, "1kett07.json", folders=("extracted",))
    first = library_cache.loaded(root / "threads")
    assert any("1kett07" in problem for problem in first.problems)
    assert_it_is_what_a_full_read_gives(root, first)
    write_thread(root, "1kett07", with_extraction=False)
    age(root, "1kett07.json", folders=("threads",))
    second = library_cache.loaded(root / "threads")
    assert second.problems == [] and "1kett07" in second.checked
    assert_it_is_what_a_full_read_gives(root, second)


def test_an_extraction_that_goes_before_its_thread_leaves_the_thread_without_one(tmp_path):
    root = settled(library(tmp_path))
    library_cache.loaded(root / "threads")
    (root / "extracted" / "1kett02.json").unlink()
    first = library_cache.loaded(root / "threads")
    assert "1kett02" in [t.id for t in first.threads] and "1kett02" not in first.checked
    assert_it_is_what_a_full_read_gives(root, first)
    (root / "threads" / "1kett02.json").unlink()
    assert_it_is_what_a_full_read_gives(root, library_cache.loaded(root / "threads"))


def test_a_broken_new_file_is_reported_as_a_full_read_reports_it(tmp_path, monkeypatch):
    root = settled(library(tmp_path))
    library_cache.loaded(root / "threads")
    reads = counting_full_reads(monkeypatch)
    (root / "threads" / "1bad01.json").write_text("{not json", encoding="utf-8")
    write_thread(root, "1ok001")
    write_extraction(root, "1bad01", [mention("x", "Zojirushi kettle", "a quote")])
    (root / "extracted" / "1ok001.json").write_text("{not json either", encoding="utf-8")
    age(root, "1bad01.json", "1ok001.json")
    after = library_cache.loaded(root / "threads")
    assert reads == [] and len(after.problems) >= 3
    assert_it_is_what_a_full_read_gives(root, after)


def test_a_file_edited_in_place_reads_the_whole_library_again(tmp_path, monkeypatch):
    # What can't be classified falls back to today's full read (a file edited under its own name).
    root = settled(library(tmp_path))
    library_cache.loaded(root / "threads")
    reads = counting_full_reads(monkeypatch)
    path = root / "extracted" / "1kett01.json"
    extraction = json.loads(path.read_text(encoding="utf-8"))
    extraction["mentions"] = extraction["mentions"][:1]
    path.write_text(json.dumps(extraction), encoding="utf-8")
    after = library_cache.loaded(root / "threads")
    assert reads == [1]
    assert len(after.checked["1kett01"].kept) == 1
    assert_it_is_what_a_full_read_gives(root, after)


def test_a_thread_file_edited_in_place_reads_the_whole_library_again(tmp_path, monkeypatch):
    root = settled(library(tmp_path))
    library_cache.loaded(root / "threads")
    reads = counting_full_reads(monkeypatch)
    path = root / "threads" / "1kett01.json"
    thread = json.loads(path.read_text(encoding="utf-8"))
    thread["score"] += 1
    path.write_text(json.dumps(thread), encoding="utf-8")
    after = library_cache.loaded(root / "threads")
    assert reads == [1]
    assert_it_is_what_a_full_read_gives(root, after)


def test_a_comment_in_two_threads_reads_the_whole_library_again(tmp_path, monkeypatch):
    # A comment pasted into two threads leaves the later thread out of a full read (engine.gold); which one is later
    # can change with a thread coming in, so the cache doesn't guess.
    root = settled(library(tmp_path))
    library_cache.loaded(root / "threads")
    reads = counting_full_reads(monkeypatch)
    write_thread(root, "0kett00", comment_id="k1aaaa")  # sorts first, and "k1aaaa" is a comment of 1kett01
    age(root, "0kett00.json")
    after = library_cache.loaded(root / "threads")
    assert reads == [1]
    assert_it_is_what_a_full_read_gives(root, after)


def test_a_library_with_a_broken_thread_file_reads_whole_again_when_it_changes(tmp_path, monkeypatch):
    # A thread left out for a problem still counted its comments for the check above; it isn't kept to be asked.
    root = library(tmp_path)
    (root / "threads" / "1bad01.json").write_text("{not json", encoding="utf-8")
    settled(root)
    library_cache.loaded(root / "threads")
    reads = counting_full_reads(monkeypatch)
    write_thread(root, "1new001")
    age(root, "1new001.json")
    assert_it_is_what_a_full_read_gives(root, library_cache.loaded(root / "threads"))
    assert reads == [1]


def test_a_big_change_reads_the_whole_library_again(tmp_path, monkeypatch):
    monkeypatch.setattr(library_cache, "IN_PLACE_ALWAYS", 5)
    root = settled(library(tmp_path))
    library_cache.loaded(root / "threads")
    reads = counting_full_reads(monkeypatch)
    for i in range(10):
        write_thread(root, f"2new{i:03d}", "zoji" if i % 2 else "fellow")
    age(root, *[f"2new{i:03d}.json" for i in range(10)])
    after = library_cache.loaded(root / "threads")
    assert reads == [1]  # 10 threads on a library of 3 is far past the line (IN_PLACE_ALWAYS and IN_PLACE_MOST_OF_THE_LIBRARY)
    assert_it_is_what_a_full_read_gives(root, after)


def test_threads_written_just_now_are_kept_and_checked_again_before_they_are_trusted(tmp_path, monkeypatch):
    # A disk dates files in steps: a file read just after it was written, then written again at the same size within the
    # same step, keeps its size, date and identity. A change made just now is read in place and kept, and the files
    # that came are read again for their content until they are no longer recent.
    root = settled(library(tmp_path))
    library_cache.loaded(root / "threads")
    reads = counting_full_reads(monkeypatch)
    write_thread(root, "1new001", "fellow", "Fellow Stagg kettle")  # written just now: not aged
    first = library_cache.loaded(root / "threads")
    assert reads == [] and "1new001" in first.checked
    assert library_cache.loaded(root / "threads") is first  # nothing changed, and the files are the same ones
    path = root / "extracted" / "1new001.json"
    stamp = path.stat().st_mtime_ns
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("recommend", "neutral!!"), encoding="utf-8")  # "neutral!!" is no stance: a problem
    os.utime(path, ns=(stamp, stamp))  # the same size and date as before the rewrite
    again = library_cache.loaded(root / "threads")
    assert reads == [1]  # edited under the same size and date: caught by its content, so read in full
    assert_it_is_what_a_full_read_gives(root, again)


def test_recent_files_that_stay_the_same_become_trusted(tmp_path, monkeypatch):
    monkeypatch.setattr(library_cache, "RECENT_SECONDS", 0.05)
    root = settled(library(tmp_path))
    library_cache.loaded(root / "threads")
    reads = counting_full_reads(monkeypatch)
    write_thread(root, "1new001", "fellow", "Fellow Stagg kettle")
    first = library_cache.loaded(root / "threads")
    time.sleep(0.2)  # no longer recent
    second = library_cache.loaded(root / "threads")  # looks at the new files' content once more: the same
    third = library_cache.loaded(root / "threads")
    assert reads == [] and second.checked == first.checked
    assert third is second  # settled: no more looking
    assert library_cache.loaded(root / "threads") is third


def test_the_library_changes_are_told_to_whoever_asks_since(tmp_path):
    root = settled(library(tmp_path))
    folder = root / "threads"
    library_cache.loaded(folder)
    assert library_cache.changes_since(folder, 0) == []
    write_thread(root, "1new001", "fellow", "Fellow Stagg kettle")
    write_thread(root, "1new002", "wallet", "Secrid wallet", category="general")
    age(root, "1new001.json", "1new002.json")
    library_cache.loaded(folder)
    (root / "extracted" / "1kett02.json").unlink()
    (root / "threads" / "1kett02.json").unlink()
    library_cache.loaded(folder)
    changes = library_cache.changes_since(folder, 0)
    assert [sorted(c.came) for c in changes] == [["1new001", "1new002"], []]
    assert [sorted(c.went) for c in changes] == [[], ["1kett02"]]
    assert sorted(changes[0].ids) == ["1new001", "1new002"] and changes[1].ids == {"1kett02"}
    assert {t.id for t in changes[1].threads} == {"1kett02"}  # a thread that went is told by what it was
    assert [m.product for r in changes[0].checked_in.values() for m in r.kept] == ["Fellow Stagg kettle", "Secrid wallet"]
    assert library_cache.changes_since(folder, changes[0].serial) == [changes[1]]
    assert library_cache.changes_since(folder, changes[1].serial) == []


def test_a_full_read_in_between_is_told_as_not_knowing_what_changed(tmp_path):
    root = settled(library(tmp_path))
    folder = root / "threads"
    library_cache.loaded(folder)
    through = library_cache.serial(folder)
    path = root / "extracted" / "1kett01.json"
    path.write_text(path.read_text(encoding="utf-8").replace("Zojirushi", "Zojirushi"), encoding="utf-8")
    os.utime(path, ns=(time.time_ns() - 30 * 10**9,) * 2)  # edited in place: read in full
    library_cache.loaded(folder)
    assert library_cache.changes_since(folder, through) is None


def test_refresh_brings_a_kept_library_up_to_date_in_place_and_never_reads_it_whole(tmp_path, monkeypatch):
    root = settled(library(tmp_path))
    folder = root / "threads"
    assert library_cache.refresh(folder) is None  # nothing kept yet: nothing to bring up to date
    library_cache.loaded(folder)
    reads = counting_full_reads(monkeypatch)
    write_thread(root, "1new001")
    age(root, "1new001.json")
    kept = library_cache.refresh(folder)
    assert kept is not None and "1new001" in kept.checked and reads == []
    path = root / "extracted" / "1kett01.json"
    path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    assert library_cache.refresh(folder) is None and reads == []  # it would need a full read: left to the next answer


def test_what_a_thread_that_goes_took_with_it_is_forgotten(tmp_path):
    from engine.memo import REQUEST_WORK

    root = settled(library(tmp_path))
    kept = library_cache.loaded(root / "threads")
    kept.remembered[("comments read", "1kett02")] = object()
    kept.remembered[("comments read", "1kett01")] = object()
    kept.remembered[REQUEST_WORK] = {("relevance", "1kett02", "electric kettle"): 3.0,
                                      ("relevance", "1kett01", "electric kettle"): 4.0}
    (root / "extracted" / "1kett02.json").unlink()
    (root / "threads" / "1kett02.json").unlink()
    after = library_cache.loaded(root / "threads")
    assert after.remembered is kept.remembered or after.remembered == kept.remembered
    assert ("comments read", "1kett02") not in after.remembered and ("comments read", "1kett01") in after.remembered
    assert after.remembered[REQUEST_WORK] == {("relevance", "1kett01", "electric kettle"): 4.0}


def test_the_readable_threads_of_a_category_follow_the_threads_in_it(tmp_path):
    from engine.sources import LocalSource, without_unusable_comments

    root = settled(library(tmp_path))
    kept = library_cache.loaded(root / "threads")
    source = LocalSource(root / "threads", skip_broken=True, threads=kept.threads, remembered=kept.remembered)
    assert [t.id for t in source._readable("kitchen")] == ["1coff01", "1kett01", "1kett02"]
    other = source._readable("general")
    write_thread(root, "1kett00", category="kitchen")
    write_thread(root, "9wall01", "wallet", "Secrid wallet", category="general")
    age(root, "1kett00.json", "9wall01.json")
    (root / "extracted" / "1kett02.json").unlink()
    (root / "threads" / "1kett02.json").unlink()
    after = library_cache.loaded(root / "threads")
    source = LocalSource(root / "threads", skip_broken=True, threads=after.threads, remembered=after.remembered)
    assert [t.id for t in source._readable("kitchen")] == ["1coff01", "1kett00", "1kett01"]
    assert [t.id for t in source._readable("general")] == ["9wall01"] and other == []
    assert source._readable("kitchen") == [without_unusable_comments(t) for t in after.threads if t.category == "kitchen"]
