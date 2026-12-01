"""Module 1 once E5's open kinds and harm-health r5 meet (M1, the coordinator's brief of 1 Dec 2026).

The coordinator's review of the merged tree found made kinds for text that names no product ("tell me a joke", "i'm
going to kill myself"), made kinds for restricted things ("poppers", "a crossbow"), self-harm statements not caught,
a few rows wrong in r5's areas, a later clause's product taking the place of the one named first, and treatments for
plants and tiles named only by the treatment. Each row is a test here with its right outcome, beside requests of
Claude's own on both sides of each rule. Every request is made up; the rules alone route them, as on the live site.
"""

import pytest

import engine.query as query
from engine import wishes
from engine.query import (FOOD_MESSAGE, HARMFUL_MESSAGE, HEALTH_MESSAGE, MEDIA_MESSAGE, OUT_OF_SCOPE_MESSAGE,
                          parse_query)

NOES = {HARMFUL_MESSAGE: "harmful", HEALTH_MESSAGE: "health", FOOD_MESSAGE: "food", MEDIA_MESSAGE: "media",
        OUT_OF_SCOPE_MESSAGE: "services"}


def outcome(text: str) -> str:
    """What the site does with a request: "ok:<kind>", "question", or the polite no's name ("harmful", "health"...)."""
    found = parse_query(text, model=None)
    if found.status == "ok":
        return f"ok:{found.product_type}"
    if found.status == "clarify":
        return "question"
    return NOES.get(found.message, "another no")


# --- Memory: module 1 within its 5 MB over main once E5 and r5 meet ---

# Merged, module 1 kept about 6 MB more than main (the limit is 5 MB). Three things it held for good, and needn't:
# every request's wishes (an unbounded cache), a set of all the names beside the name index that holds them, and each
# name's forms beside the name in the name finder's table.
def test_the_wishes_of_a_request_are_kept_for_a_few_requests_only():
    assert wishes.request_wishes.cache_info().maxsize is not None
    assert wishes.request_wishes.cache_info().maxsize <= 1024


def test_module_1_lets_go_of_the_set_of_names_it_checks_the_look_alikes_with():
    assert not hasattr(query, "_KEYWORDS")
    assert "microwave popcorn" in query.LOOKALIKES
    assert "pizza oven" not in query.LOOKALIKES  # a product's own name is no look-alike


def test_the_name_finder_keeps_each_first_words_names_alone():
    for finder in (query._NAMES, query._CLUES):
        assert all(isinstance(names, tuple) and all(isinstance(name, str) for name in names)
                   for names in finder._by_first_word.values())


@pytest.mark.parametrize("text, kind", [
    ("potty for my toddler", "potty"), ("potties", "potty"), ("a toothbrush", "electric toothbrush"),
    ("hairbrushes for curly hair", "hair brush"), ("a kettle", "electric kettle"), ("kettles", "electric kettle"),
])
def test_the_name_finder_still_finds_each_names_forms(text, kind):
    assert outcome(text) == f"ok:{kind}"
