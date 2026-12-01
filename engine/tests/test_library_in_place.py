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


def test_a_category_most_of_whose_names_are_new_is_made_again_not_changed_in_place(monkeypatch):
    monkeypatch.setattr(gp, "NAME_INDEX_ALWAYS_IN_PLACE", 5)
    # Past NAME_INDEX_REBUILD_SHARE of the names it holds, making the index again is the cheaper work (and the certain one).
    rng = random.Random(17)
    small = {f"s{i}": made_up_thread(rng, f"s{i}") for i in range(3)}
    kept = library_name_index(everything(small))
    for category in sorted(kept):
        kept[category]
    made_before = dict(kept._made)
    big = {f"b{i}": made_up_thread(rng, f"b{i}") for i in range(30)}
    kept.update(everything(big), [])
    assert any(category not in kept._made or kept._made[category] is not made_before[category] for category in made_before) \
        and all(kept._made.get(category) is not made_before[category] for category in made_before)
    assert what_an_index_says(kept) == what_an_index_says(library_name_index(everything(small) + everything(big)))
    few = {"f0": made_up_thread(rng, "f0")}
    made_now = dict(kept._made)
    kept.update(everything(few), [])
    assert all(kept._made[category] is made_now[category] for category in made_now)  # a few: changed in place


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
                 with_extraction: bool = True, comment_id: str | None = None, title: str | None = None) -> None:
    """One more made-up thread in a library folder: a post and one comment, with its extraction. The comment's id is
    the thread's (so no two threads share one) unless it is given."""
    cid = comment_id or f"c{tid}"
    text = COMMENT_TEXTS[kind]
    thread = kettle_thread(tid, [comment(cid, tid, text)])
    thread["category"] = category
    if title is not None:
        thread["title"], thread["body"] = title, f"{title} Please say which one."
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


def test_a_file_edited_in_place_reads_the_whole_library_again(tmp_path, monkeypatch, capsys):
    # What can't be classified falls back to today's full read (a file edited under its own name), and says why.
    root = settled(library(tmp_path))
    library_cache.loaded(root / "threads")
    reads = counting_full_reads(monkeypatch)
    path = root / "extracted" / "1kett01.json"
    extraction = json.loads(path.read_text(encoding="utf-8"))
    extraction["mentions"] = extraction["mentions"][:1]
    path.write_text(json.dumps(extraction), encoding="utf-8")
    after = library_cache.loaded(root / "threads")
    assert reads == [1]
    assert "not updated in place (a file was edited under its own name)" in capsys.readouterr().out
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
    # Since FX1 (1 Dec 2026) the updated library has its own, made from the kept one's, which is left as it was for the
    # answers still running on it (it was the same dict, or an equal one, before).
    assert after.remembered is not kept.remembered and after.remembered[REQUEST_WORK] is not kept.remembered[REQUEST_WORK]
    assert ("comments read", "1kett02") in kept.remembered and len(kept.remembered[REQUEST_WORK]) == 2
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


# --- What an answer works out of the library follows the threads too ---

from engine import memo  # noqa: E402
from engine import pipeline  # noqa: E402
from engine.pipeline import answer_request  # noqa: E402

REQUESTS = ["electric kettle that lasts 10+ years", "Fellow Stagg kettle", "cast iron skillet", "leather wallet",
            "something nice for my mum"]


def whole(result) -> tuple:
    return (result.text() if result.answer is not None else None, tuple(result.threads_used),
            result.query.status, result.query.category, result.query.product_type)


def answers(root) -> list:
    return [whole(answer_request(request, library_dir=root)) for request in REQUESTS]


def test_answers_after_an_update_in_place_are_those_of_a_full_read(tmp_path, monkeypatch):
    root = settled(library(tmp_path))
    answers(root)  # warm: the library's name index and ranges are made for the categories asked
    made = []
    real = gp.NameIndex.__init__
    with monkeypatch.context() as counting:
        counting.setattr(gp.NameIndex, "__init__", lambda self, names: made.append(1) or real(self, names))
        reads = counting_full_reads(counting)
        write_thread(root, "1kett10", "fellow", "Fellow Stagg kettle")
        write_thread(root, "1kett11", "fellow", "Fellow Stagg kettle", comment_id="k11aaa")
        write_thread(root, "9wall01", "wallet", "Secrid wallet", category="general")
        (root / "extracted" / "1kett02.json").unlink()
        (root / "threads" / "1kett02.json").unlink()
        age(root, "1kett10.json", "1kett11.json", "9wall01.json")
        after = answers(root)
    assert reads == [] and made == []  # the library was updated and no name index was made again
    library_cache.forget()
    memo.forget_all()
    assert after == answers(root)  # every answer is what a library read from nothing gives
    assert any("Fellow Stagg kettle" in (a[0] or "") for a in after)


def test_the_index_and_ranges_kept_in_place_are_those_of_the_threads_left(tmp_path):
    root = settled(library(tmp_path))
    answers(root)
    write_thread(root, "1kett10", "fellow", "Fellow Stagg kettle")
    write_thread(root, "9wall01", "wallet", "Secrid wallet", category="general")
    (root / "extracted" / "1kett01.json").unlink()
    (root / "threads" / "1kett01.json").unlink()
    age(root, "1kett10.json", "9wall01.json")
    answers(root)
    kept = library_cache.loaded(root / "threads")
    index, ranges = pipeline._name_index(kept), pipeline._library_ranges(kept)
    mentions = pipeline._product_mentions(kept.checked)
    assert what_an_index_says(index) == what_an_index_says(library_name_index(mentions))
    assert what_ranges_hold(ranges) == what_ranges_hold(library_ranges(mentions))


def test_an_index_that_does_not_hold_the_threads_the_library_holds_is_made_again(tmp_path):
    root = settled(library(tmp_path))
    answers(root)
    kept = library_cache.loaded(root / "threads")
    index = pipeline._name_index(kept)
    index._in_threads["1kett01"] += 3  # an index that has drifted from the library
    write_thread(root, "1kett10", "fellow", "Fellow Stagg kettle")
    age(root, "1kett10.json")
    after = library_cache.loaded(root / "threads")
    assert pipeline._NAME_INDEX not in after.remembered  # let go: made again, from the library, when next asked
    again = pipeline._name_index(after)
    assert again is not index
    assert what_an_index_says(again) == what_an_index_says(library_name_index(pipeline._product_mentions(after.checked)))


def test_one_line_tells_what_came_and_what_the_index_took(tmp_path, capsys):
    root = settled(library(tmp_path))
    answers(root)
    capsys.readouterr()
    write_thread(root, "1kett10", "fellow", "Fellow Stagg kettle")
    write_thread(root, "9wall01", "wallet", "Secrid wallet", category="general")
    age(root, "1kett10.json", "9wall01.json")
    library_cache.loaded(root / "threads")
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("Library changed")]
    assert len(lines) == 1
    assert "2 thread(s) in, 0 out" in lines[0] and "name index" in lines[0] and " s." in lines[0]
    assert "kinds: " in lines[0]


# --- The site's remembered answers: only those a change can alter are worked out again (engine/web.py) ---

import types  # noqa: E402

from engine import web  # noqa: E402

KETTLE = "electric kettle that lasts 10+ years"
WALLET = "leather wallet"
BIN = "a good bin"  # a request with no read thread behind it, in the general category


def the_site_hears_of_a_change(root) -> None:
    """The keep-warm ping, after threads read on demand were written into the library folder."""
    web.on_demand = types.SimpleNamespace(on_ping=lambda: 1, library_dir=root)
    try:
        web.reload_on_demand_if_due()
    finally:
        web.on_demand = None


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "on_demand", None)
    monkeypatch.setattr(web, "live", None)
    monkeypatch.setattr(web, "_answers_through", {})
    web.clear_answer_cache()
    root = settled(library(tmp_path))
    yield root
    web.clear_answer_cache()


def remembered(root, region: str = "uk") -> set[str]:
    """The requests whose answers the site still remembers."""
    return {key[0] for key in web._answers if key[1] == str(root) and key[2] == region}


def ask(root, *requests: str, region: str = "uk") -> None:
    for request in requests:
        status, _, body = web.answer_response(request, root, region=region)
        assert status == 200, body


def test_an_answer_a_change_cannot_alter_is_kept_and_one_it_can_is_worked_out_again(site):
    root = site
    ask(root, KETTLE, WALLET)
    assert remembered(root) == {KETTLE, WALLET}
    write_thread(root, "9wall01", "wallet", "Secrid wallet", category="general", title="Which leather wallet lasts?")
    age(root, "9wall01.json")
    the_site_hears_of_a_change(root)
    assert remembered(root) == {KETTLE}  # a general thread about wallets: no kettle answer can differ
    ask(root, WALLET)
    answer = json.loads(web.answer_response(WALLET, root)[2])
    assert "9wall01" in answer["threads_used"]  # worked out again, with the new thread


def test_a_thread_about_the_kind_asked_clears_its_answer_and_not_one_that_read_no_thread(site):
    root = site
    ask(root, KETTLE, WALLET, "cast iron skillet")  # no thread is about a skillet: its answer reads none
    write_thread(root, "1kett10", "fellow", "Fellow Stagg kettle")
    age(root, "1kett10.json")
    the_site_hears_of_a_change(root)
    assert remembered(root) == {WALLET, "cast iron skillet"}  # a kettle thread: no thread an answer used, no skillet one


def test_an_answer_that_read_threads_is_cleared_by_any_thread_with_mentions_in_the_categories_it_read(site):
    # The coarse rule, on purpose: what the library names of each brand's products is asked by category, and a name an
    # answer never shows can be what turns one of its names generic. A coffee thread has nothing to do with a skillet
    # request (it names no skillet), but its mentions are the kitchen's, as are the skillet answer's.
    root = site
    write_thread(root, "1skil01", "zoji", "Lodge cast iron skillet", title="Which cast iron skillet lasts?")
    age(root, "1skil01.json")
    ask(root, "cast iron skillet", WALLET)
    assert "1skil01" in json.loads(web.answer_response("cast iron skillet", root)[2])["threads_used"]
    write_thread(root, "1coff09", "fellow", "Fellow Stagg kettle", title="Which hand grinder should I get?")
    age(root, "1coff09.json")
    the_site_hears_of_a_change(root)
    assert remembered(root) == {WALLET}


def test_a_change_in_one_category_leaves_every_answer_of_the_others(site):
    root = site
    write_thread(root, "9wall01", "wallet", "Secrid wallet", category="general", title="Which leather wallet lasts?")
    age(root, "9wall01.json")
    ask(root, KETTLE, "cast iron skillet", WALLET)
    write_thread(root, "9wall02", "wallet", "Secrid wallet", category="general", title="Which bag lasts?")
    age(root, "9wall02.json")
    the_site_hears_of_a_change(root)
    assert remembered(root) == {KETTLE, "cast iron skillet"}  # the general thread's names: general answers only


def test_a_thread_that_goes_clears_the_answers_that_used_it(site):
    root = site
    ask(root, KETTLE)
    (root / "extracted" / "1kett02.json").unlink()
    (root / "threads" / "1kett02.json").unlink()
    the_site_hears_of_a_change(root)
    assert remembered(root) == set()
    assert "1kett02" not in json.loads(web.answer_response(KETTLE, root)[2])["threads_used"]


def test_every_region_follows_the_same_rule(site):
    root = site
    for region in ("uk", "us"):
        ask(root, KETTLE, WALLET, region=region)
    write_thread(root, "9wall01", "wallet", "Secrid wallet", category="general", title="Which leather wallet lasts?")
    age(root, "9wall01.json")
    the_site_hears_of_a_change(root)
    assert remembered(root, "uk") == {KETTLE} and remembered(root, "us") == {KETTLE}


def test_answers_that_never_read_the_library_are_kept(site):
    root = site
    ask(root, KETTLE, "something nice for my mum")  # a question: module 1 alone
    write_thread(root, "1kett10", "fellow", "Fellow Stagg kettle")
    age(root, "1kett10.json")
    the_site_hears_of_a_change(root)
    assert remembered(root) == {"something nice for my mum"}


def test_a_change_that_is_not_known_clears_every_answer(site):
    root = site
    ask(root, KETTLE, WALLET)
    path = root / "extracted" / "1kett01.json"
    path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")  # edited in place: the library would be read in full
    the_site_hears_of_a_change(root)
    assert remembered(root) == set()
    ask(root, KETTLE)  # and the answer after it reads the library in full, as before
    assert remembered(root) == {KETTLE}


def test_an_answer_with_no_reading_of_its_threads_is_cleared_not_guessed(site):
    root = site
    ask(root, KETTLE)
    key = next(key for key in web._answers if key[0] == KETTLE)
    web._answers[key] = (web._answers[key][0], (200, web.JSON, b"not json"))
    write_thread(root, "9wall01", "wallet", "Secrid wallet", category="general", title="Which leather wallet lasts?")
    age(root, "9wall01.json")
    the_site_hears_of_a_change(root)
    assert remembered(root) == set()


def test_another_librarys_answers_are_not_touched(site, tmp_path):
    root = site
    other = settled(library(tmp_path / "other"))
    ask(root, KETTLE)
    ask(other, KETTLE)
    write_thread(root, "9wall01", "wallet", "Secrid wallet", category="general", title="Which leather wallet lasts?")
    age(root, "9wall01.json")
    the_site_hears_of_a_change(root)
    assert remembered(other) == {KETTLE}


def test_changes_that_come_one_after_another_are_each_applied_once(site):
    root = site
    ask(root, KETTLE, WALLET)
    write_thread(root, "9wall01", "wallet", "Secrid wallet", category="general", title="Which leather wallet lasts?")
    age(root, "9wall01.json")
    the_site_hears_of_a_change(root)
    ask(root, WALLET)
    write_thread(root, "1kett10", "fellow", "Fellow Stagg kettle")
    age(root, "1kett10.json")
    the_site_hears_of_a_change(root)
    assert remembered(root) == {WALLET}  # the second change touched the kitchen's, not the wallet's, answers
    the_site_hears_of_a_change(root)  # told again with nothing new: nothing more is forgotten
    assert remembered(root) == {WALLET}


def test_an_answer_made_after_the_change_is_never_cleared_for_it(site):
    root = site
    write_thread(root, "9wall01", "wallet", "Secrid wallet", category="general", title="Which leather wallet lasts?")
    age(root, "9wall01.json")
    ask(root, WALLET)  # the library is brought up to date by this answer, before the site hears of the change
    the_site_hears_of_a_change(root)
    assert remembered(root) <= {WALLET}  # the answer already has the thread: forgotten or kept, it is right either way
    assert "9wall01" in json.loads(web.answer_response(WALLET, root)[2])["threads_used"]


def test_a_busy_cache_is_not_waited_for_by_refresh(tmp_path, monkeypatch):
    # An answer reading the library in full holds the cache for a minute on the live site: the ping that wants to know
    # what changed doesn't wait for it (and the site then forgets every remembered answer, as it did).
    import threading

    root = settled(library(tmp_path))
    library_cache.loaded(root / "threads")
    monkeypatch.setattr(library_cache, "REFRESH_WAIT_SECONDS", 0.05)
    held, release = threading.Event(), threading.Event()

    def hold():
        with library_cache._lock:
            held.set()
            release.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    held.wait(5)
    try:
        began = time.perf_counter()
        assert library_cache.refresh(root / "threads") is None
        assert time.perf_counter() - began < 1
        assert library_cache.serial(root / "threads") == 0 and library_cache.changes_since(root / "threads", 0) == []
    finally:
        release.set()
        holder.join()


def test_changes_let_go_of_are_told_as_not_known(tmp_path, monkeypatch):
    monkeypatch.setattr(library_cache, "CHANGES_KEPT", 2)
    root = settled(library(tmp_path))
    folder = root / "threads"
    library_cache.loaded(folder)
    for i in range(4):
        write_thread(root, f"1new00{i}")
        age(root, f"1new00{i}.json")
        library_cache.loaded(folder)
    assert library_cache.serial(folder) == 4
    assert library_cache.changes_since(folder, 0) is None  # the first two were let go of
    assert library_cache.changes_since(folder, 1) is None
    assert [c.serial for c in library_cache.changes_since(folder, 2)] == [3, 4]
    assert [c.serial for c in library_cache.changes_since(folder, 3)] == [4]


def test_a_folder_that_cannot_be_listed_reads_the_whole_library_again(tmp_path, monkeypatch, capsys):
    import shutil

    root = settled(library(tmp_path))
    library_cache.loaded(root / "threads")
    reads = counting_full_reads(monkeypatch)
    shutil.rmtree(root / "extracted")
    after = library_cache.loaded(root / "threads")
    assert reads == [1] and after.checked == {}
    assert "a folder couldn't be listed" in capsys.readouterr().out
    assert_it_is_what_a_full_read_gives(root, after)


def test_what_is_known_of_an_answer_is_kept_only_while_the_answer_is(site):
    root = site
    ask(root, KETTLE, WALLET, "something nice for my mum")
    write_thread(root, "9wall01", "wallet", "Secrid wallet", category="general", title="Which leather wallet lasts?")
    age(root, "9wall01.json")
    the_site_hears_of_a_change(root)
    assert web._footprints and set(web._footprints) <= set(web._answers)
    assert all(not isinstance(value[2], bytes) for value in web._footprints.values())  # never the answer itself
    web._answers.clear()
    write_thread(root, "9wall02", "wallet", "Secrid wallet", category="general", title="Which bag lasts?")
    age(root, "9wall02.json")
    the_site_hears_of_a_change(root)
    assert web._footprints == {}


# --- A category's index being made does not hold up a change (the ping), and misses none ---

def test_a_change_does_not_wait_for_an_index_being_made_and_the_index_made_has_it(monkeypatch):
    # On the live site an answer makes the general category's index for two minutes. The keep-warm ping brings a change
    # into the same index: it must not wait those minutes, and the index the answer finishes holds the change.
    import threading

    rng = random.Random(41)
    library = {f"t{i}": made_up_thread(rng, f"t{i}") for i in range(12)}
    kept = library_name_index(everything(library))
    started, go = threading.Event(), threading.Event()
    real = gp.NameIndex.__init__

    def slow(self, names):
        started.set()
        assert go.wait(20)
        real(self, names)

    monkeypatch.setattr(gp.NameIndex, "__init__", slow)
    made = {}
    builder = threading.Thread(target=lambda: made.update(index=kept["kitchen"]))
    builder.start()
    assert started.wait(20)
    added = library["new"] = made_up_thread(rng, "new")
    gone = library.pop("t3")
    began = time.perf_counter()
    kept.update(added, gone)  # while the index is being made
    assert time.perf_counter() - began < 5
    go.set()
    builder.join(20)
    monkeypatch.undo()
    assert what_an_index_says(kept) == what_an_index_says(library_name_index(everything(library)))


def test_an_index_made_while_its_last_names_went_is_not_kept(monkeypatch):
    import threading

    one = [ProductMention("a", "a1", "Fellow Stagg kettle", "kitchen", "recommend", "kettle", "q")]
    kept = library_name_index(one)
    started, go = threading.Event(), threading.Event()
    real = gp.NameIndex.__init__
    monkeypatch.setattr(gp.NameIndex, "__init__", lambda self, names: (started.set(), go.wait(20), real(self, names))[2])
    found = {}

    def ask():
        try:
            found["index"] = kept["kitchen"]
        except KeyError:
            found["index"] = None

    builder = threading.Thread(target=ask)
    builder.start()
    assert started.wait(20)
    kept.update([], one)
    go.set()
    builder.join(20)
    assert found["index"] is None and "kitchen" not in kept and kept.get("kitchen") is None


def test_changes_dealt_with_are_let_go_of_and_not_told_again(tmp_path):
    root = settled(library(tmp_path))
    folder = root / "threads"
    library_cache.loaded(folder)
    for i in range(3):
        write_thread(root, f"1new00{i}")
        age(root, f"1new00{i}.json")
        library_cache.loaded(folder)
    first = library_cache.changes_since(folder, 0)
    assert [c.serial for c in first] == [1, 2, 3]
    library_cache.release(folder, 2)
    assert [c.serial for c in library_cache.changes_since(folder, 2)] == [3]
    assert library_cache.changes_since(folder, 1) is None  # asked from before what was let go of: not known
    assert library_cache.changes_since(folder, 0) is None
    library_cache.release(folder, 3)
    assert library_cache.changes_since(folder, 3) == [] and library_cache.serial(folder) == 3


def test_the_site_lets_go_of_the_changes_it_has_dealt_with(site):
    root = site
    ask(root, KETTLE, WALLET)
    write_thread(root, "9wall01", "wallet", "Secrid wallet", category="general", title="Which leather wallet lasts?")
    age(root, "9wall01.json")
    the_site_hears_of_a_change(root)
    follow = library_cache._following[str((root / "threads").resolve())]
    assert len(follow.changes) == 0 and follow.serial == 1


# --- What is looked at while answers run on other threads is looked at as a copy (FX1, 1 Dec 2026, bug 4) ---
# The review of 1 Dec 2026: a thread going made the update look through what answers worked out per thread and type
# (tens of thousands of entries on the live site) while an answer on another thread added to it, and the update failed
# ("dictionary changed size during iteration"): the library was read in full and its name index dropped, the two
# minutes F2 removed. The site's look at what it knows of its answers had the same flaw. Here another thread adds its
# work at the very moment of the look: an id in the work, when its hash is asked for, waits for that thread to write.

import threading  # noqa: E402

from engine.memo import REQUEST_WORK  # noqa: E402


def written_while_looked_at(target: dict, key) -> tuple[type, threading.Event, threading.Thread]:
    """A str whose hash, asked for once `armed` is set, has another thread write `key` into `target` before it answers;
    and that thread, started."""
    armed, looked, wrote = threading.Event(), threading.Event(), threading.Event()

    class LookedAt(str):
        def __hash__(self):
            if armed.is_set() and not looked.is_set():
                looked.set()
                assert wrote.wait(10)
            return str.__hash__(self)

    def another_answer():
        if looked.wait(10):
            target[key] = (0, 0, ("none",)) if target is web._footprints else 1.0
        wrote.set()

    writer = threading.Thread(target=another_answer)
    writer.start()
    LookedAt.armed, LookedAt.writer = armed, writer
    return LookedAt, armed, writer


def test_a_thread_going_while_an_answer_adds_its_work_is_still_updated_in_place(tmp_path, capsys):
    root = settled(library(tmp_path))
    answers(root)  # the name index made, and work kept per thread and type
    kept = library_cache.loaded(root / "threads")
    work = kept.remembered.setdefault(REQUEST_WORK, {})
    looked_at, armed, writer = written_while_looked_at(work, ("relevance", "1new01", "electric kettle"))
    work[("relevance", looked_at("1coff99"), "electric kettle")] = 0.0  # a key of its own: an equal one keeps the old
    work[("relevance", "1kett02", "electric kettle")] = 3.0
    (root / "extracted" / "1kett02.json").unlink()
    (root / "threads" / "1kett02.json").unlink()
    armed.set()
    try:
        got = library_cache.refresh(root / "threads")  # the keep-warm ping, while the answer adds its work
    finally:
        writer.join(10)
    assert "failed" not in capsys.readouterr().out
    assert got is not None and pipeline._NAME_INDEX in got.remembered  # updated in place: the index kept
    assert ("relevance", "1kett02", "electric kettle") not in got.remembered[REQUEST_WORK]  # what went took its own
    assert_it_is_what_a_full_read_gives(root, got)


def test_the_site_looks_at_what_it_knows_of_its_answers_while_another_look_adds_to_it(site):
    root = site
    ask(root, KETTLE, WALLET)
    looked_at, armed, writer = written_while_looked_at(web._footprints, ("another request", str(root), "uk"))
    web._footprints[(looked_at("an answer let go of"), str(root), "uk")] = (0, 0, ("none",))
    write_thread(root, "9wall01", "wallet", "Secrid wallet", category="general", title="Which leather wallet lasts?")
    age(root, "9wall01.json")
    armed.set()
    try:
        the_site_hears_of_a_change(root)
    finally:
        writer.join(10)
    assert remembered(root) == {KETTLE}  # the rule as without the other look, never every answer forgotten


# --- An answer still running on the library before a change keeps what it works out to that library (FX1, bug 3) ---
# The review of 1 Dec 2026: an update in place handed the kept library's `remembered` to the updated one, and answers
# still running on the old library stored into it what they had worked out from the old threads (a category's readable
# threads, the name index, the ranges, a thread's relevance), after the change was brought along: the updated library
# then held them, stale, until the next full read. Here the keep-warm ping lands on the main thread while an answer, on
# a thread of its own, is between working something out and keeping it.

def ping_lands_while(monkeypatch, module, name: str) -> tuple[threading.Event, threading.Event]:
    """`module.name` made to stop, on its first call, after its work and before it returns (so before the answer keeps
    what it worked out), until the ping has landed: `reached` is set when it stops, and it goes on once `landed` is."""
    real, reached, landed = getattr(module, name), threading.Event(), threading.Event()

    def stops_once(*args, **kwargs):
        made = real(*args, **kwargs)
        if not reached.is_set():
            reached.set()
            assert landed.wait(10)
        return made

    monkeypatch.setattr(module, name, stops_once)
    return reached, landed


def the_ping_lands(root, reached, landed, change) -> None:
    assert reached.wait(10)
    try:
        change()
        assert library_cache.refresh(root / "threads") is not None  # brought up to date in place
    finally:
        landed.set()


def an_answer(work) -> threading.Thread:
    thread = threading.Thread(target=work)
    thread.start()
    return thread


def a_kettle_comes(root, tid: str = "1kett10", kind: str = "fellow", product: str = "Fellow Stagg kettle", **more):
    def change():
        write_thread(root, tid, kind, product, **more)
        age(root, f"{tid}.json")
    return change


def test_a_categorys_threads_listed_from_the_library_before_a_change_never_reach_the_one_after(tmp_path, monkeypatch):
    from engine import sources

    root = settled(library(tmp_path))
    old = library_cache.loaded(root / "threads")
    reached, landed = ping_lands_while(monkeypatch, sources, "without_unusable_comments")
    source = sources.LocalSource(root / "threads", skip_broken=True, threads=old.threads, remembered=old.remembered)
    answer = an_answer(lambda: source._readable("kitchen"))
    the_ping_lands(root, reached, landed, a_kettle_comes(root))
    answer.join(10)
    monkeypatch.undo()
    now = library_cache.loaded(root / "threads")
    listed = sources.LocalSource(root / "threads", skip_broken=True, threads=now.threads,
                                 remembered=now.remembered)._readable("kitchen")
    assert [t.id for t in listed] == [t.id for t in now.threads if t.category == "kitchen"]  # 1kett10 among them
    in_place = whole(answer_request(KETTLE, library_dir=root))
    library_cache.forget()
    memo.forget_all()
    assert in_place == whole(answer_request(KETTLE, library_dir=root))


def test_ranges_made_from_the_library_before_a_change_never_reach_the_one_after(tmp_path, monkeypatch):
    root = settled(library(tmp_path))
    answers(root)  # the index and ranges made
    a_kettle_comes(root)()
    first = library_cache.loaded(root / "threads")  # a first change: the ranges made again when next asked
    reached, landed = ping_lands_while(monkeypatch, pipeline, "library_ranges_from")
    answer = an_answer(lambda: pipeline._library_ranges(first))
    the_ping_lands(root, reached, landed, a_kettle_comes(root, "1kett11", "chef", "Breville Smart kettle",
                                                       comment_id="k11zzz"))
    answer.join(10)
    monkeypatch.undo()
    now = library_cache.loaded(root / "threads")
    assert "1kett11" in now.checked
    fresh = library_ranges(pipeline._product_mentions(now.checked))
    assert what_ranges_hold(pipeline._library_ranges(now)) == what_ranges_hold(fresh)


def test_an_index_made_from_the_library_before_a_change_never_reaches_the_one_after(tmp_path, monkeypatch):
    root = settled(library(tmp_path))
    old = library_cache.loaded(root / "threads")  # read in full: no index made yet
    reached, landed = ping_lands_while(monkeypatch, pipeline, "library_name_index")
    answer = an_answer(lambda: pipeline._name_index(old))
    the_ping_lands(root, reached, landed, a_kettle_comes(root, "1kett11", "chef", "Breville Smart kettle",
                                                       comment_id="k11zzz"))
    answer.join(10)
    monkeypatch.undo()
    now = library_cache.loaded(root / "threads")
    index = pipeline._name_index(now)
    assert index.threads == {tid: len(r.kept) for tid, r in now.checked.items() if r.kept}  # 1kett11 among them
    fresh = library_ranges(pipeline._product_mentions(now.checked))
    assert what_ranges_hold(pipeline._library_ranges(now)) == what_ranges_hold(fresh)


def test_work_an_old_answer_keeps_for_a_thread_that_went_never_reaches_the_library_after(tmp_path):
    from engine import sources

    root = settled(library(tmp_path))
    old = library_cache.loaded(root / "threads")
    went = next(sources.without_unusable_comments(t) for t in old.threads if t.id == "1kett02")
    (root / "extracted" / "1kett02.json").unlink()
    (root / "threads" / "1kett02.json").unlink()
    assert library_cache.refresh(root / "threads") is not None  # the ping: 1kett02 goes
    # The answer still running on the old library works out the thread that went, after the change was brought along.
    sources.LocalSource(root / "threads", skip_broken=True, threads=old.threads,
                        remembered=old.remembered)._relevance(went, "electric kettle")
    # The id comes back, now a thread about something else: what the old answer worked out must not stand for it.
    write_thread(root, "1kett02", "wallet", "Secrid wallet", title="Which leather wallet lasts?")
    age(root, "1kett02.json")
    now = library_cache.loaded(root / "threads")
    back = next(sources.without_unusable_comments(t) for t in now.threads if t.id == "1kett02")
    kept = sources.LocalSource(root / "threads", skip_broken=True, threads=now.threads, remembered=now.remembered)
    assert kept._relevance(back, "electric kettle") == sources.relevance(back, "electric kettle")
    assert old.remembered is not now.remembered  # each library keeps its own


# --- A request naming an ingredient: retrieval offers threads on the ingredient too (FX1, 1 Dec 2026, bug 5) ---
# The review of 1 Dec 2026: for a request such as "salicylic acid cleanser" (module 1: not ingredient-led, with an
# ingredient), retrieval also offers a thread of the category whose comments talk about the ingredient, though it names
# no cleanser. The site's rule 2 asked only whether a changed thread named the product type, and the answer's footprint
# didn't hold the ingredients: a new thread about the ingredient left the answer remembered, with a thread too few.

SA = "salicylic acid cleanser"


def skincare_thread(root, tid: str, title: str, text: str, mentions: list[dict]) -> None:
    cid = f"c{tid}"
    thread = kettle_thread(tid, [comment(cid, tid, text)])
    thread.update(category="skincare", community="SkincareAddiction", title=title, body=f"{title} Please say which one.")
    (root / "threads" / f"{tid}.json").write_text(json.dumps(thread), encoding="utf-8")
    write_extraction(root, tid, [dict(m, comment_id=cid) for m in mentions])
    age(root, f"{tid}.json")


def an_sa_answer(root) -> dict:
    text = "The CeraVe SA cleanser cleared my pores in 3 weeks."
    skincare_thread(root, "2sa0001", "Which salicylic acid cleanser for blackheads?", text,
                    [{"product": "CeraVe SA cleanser", "category": "skincare", "stance": "recommend", "quote": text}])
    status, _, body = web.answer_response(SA, root)
    answer = json.loads(body)
    assert status == 200 and answer["query"]["ingredients"] and not answer["query"]["ingredient_led"]
    assert answer["threads_used"] == ["2sa0001"]
    return answer


def test_a_thread_about_the_requests_ingredient_clears_its_answer(site):
    root = site
    an_sa_answer(root)
    # About the ingredient, never naming a cleanser, and with no mentions kept (so rule 3 can't see it).
    skincare_thread(root, "2sa0002", "Is salicylic acid worth it?", "Salicylic acid every night cleared my pores.", [])
    the_site_hears_of_a_change(root)
    assert SA not in remembered(root)
    shown = json.loads(web.answer_response(SA, root)[2])
    web.clear_answer_cache()
    fresh = json.loads(web.answer_response(SA, root)[2])
    assert shown["threads_used"] == fresh["threads_used"] == ["2sa0001", "2sa0002"]
    assert shown["reading"] == fresh["reading"]


def test_an_answer_naming_an_ingredient_is_kept_through_a_change_in_another_category(site):
    root = site
    an_sa_answer(root)
    ask(root, KETTLE)
    write_thread(root, "9wall01", "wallet", "Secrid wallet", category="general", title="Which leather wallet lasts?")
    age(root, "9wall01.json")
    the_site_hears_of_a_change(root)
    assert remembered(root) == {SA, KETTLE}


# --- The cheap rules first, and each changed thread's readable copy made once (FX1, 1 Dec 2026, bug 6) ---
# The review of 1 Dec 2026 measured rule 2 on the frozen library at 0.9 to 2.6 s for 8 changed general threads asked
# against 347 remembered types, on the ping and inside a visitor's answer: each changed thread was copied without its
# unusable comments once per type, and rule 2 ran before rule 3, the set lookup that decides most answers.

def counting(monkeypatch, name: str) -> list:
    calls, real = [], getattr(web, name)
    monkeypatch.setattr(web, name, lambda *args: calls.append(args) or real(*args))
    return calls


def test_an_answer_the_cheap_rules_decide_never_reads_the_changed_threads(site, monkeypatch):
    root = site
    ask(root, KETTLE)  # its threads' mentions are the kitchen's
    write_thread(root, "1kett10", "fellow", "Fellow Stagg kettle")  # a kitchen thread with a kitchen mention: rule 3
    age(root, "1kett10.json")
    read = counting(monkeypatch, "relevance")
    the_site_hears_of_a_change(root)
    assert remembered(root) == set() and read == []


def test_each_changed_thread_is_made_readable_once_whatever_the_types_asked(site, monkeypatch):
    root = site
    ask(root, KETTLE, "cast iron skillet")  # two types of the kitchen
    write_thread(root, "1kett10", "fellow", with_extraction=False)  # no mentions: only rule 2 can tell
    age(root, "1kett10.json")
    copied = counting(monkeypatch, "without_unusable_comments")
    the_site_hears_of_a_change(root)
    assert remembered(root) == {"cast iron skillet"}  # it names a kettle, not a skillet
    assert len(copied) == 1  # once for the thread, not once for each type
