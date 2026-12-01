"""Specific requests answered as written (E5, 1 Dec 2026; Noemi's rule of 1 Dec 2026: "I'm meaning exactly leather
wallet, I don't mean wallet").

A request that names a product is answered as named: every named product gets a kind (module 1's own, or one made
from the request's main product word in the department its words point to), the words that define it (material, form,
size, power: "leather", "micellar", "king size", "cordless") are read from a short table and never become a kind, and
an answer shows no pick, "Also worth a look" item or "Look for" line that doesn't match them, saying in one line what it
did with them. Every request here is made up or one of Noemi's; the rules alone route them, as on the live site (the
open model is off in tests). Product names and links are made up after the kinds of products the frozen library holds.
"""

import json
from datetime import date
from pathlib import Path

import pytest

from engine import answer as wording
from engine.answer import write_answer
from engine.config import GENERAL_DEPARTMENTS, SUBREDDITS
from engine.on_demand import Entry
from engine.query import PRODUCT_TYPES, parse_query
from engine.rank import rank_products
from engine.tests.ranking_factories import bodies_for, mentions, note

REPO = Path(__file__).resolve().parents[2]


def routed(text: str) -> tuple:
    """What the site does with a request: module 1's rules alone (the open model is off there, D4)."""
    query = parse_query(text, model=None)
    return query.status, query.category, query.product_type, query.department


def kind_and_wishes(text: str) -> tuple:
    query = parse_query(text, model=None)
    return query.status, query.product_type, query.wishes


# --- Her four missing kinds, by hand ---

@pytest.mark.parametrize("name, department", [("skirt", "clothing"), ("reusable straw", "home"),
                                              ("led strip light", "home"), ("key finder", "tech")])
def test_her_four_missing_kinds_are_kinds_with_decided_communities(name, department):
    kind = next(k for k in PRODUCT_TYPES if k.name == name)
    assert (kind.category, kind.department) == ("general", department)
    assert kind.subreddits and set(kind.subreddits) <= set(SUBREDDITS["general"])  # as any kind made by hand


@pytest.mark.parametrize("text, product_type", [
    ("a midi skirt for work", "skirt"), ("pleated skirts", "skirt"), ("metal straws", "reusable straw"),
    ("reusable straws for smoothies", "reusable straw"), ("led strip for my bedroom", "led strip light"),
    ("light strip for a gaming desk", "led strip light"), ("key finder", "key finder"),
    ("a tile tracker for my wallet", "key finder"), ("bluetooth tracker", "key finder"),
])
def test_her_four_kinds_by_the_names_people_use(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


@pytest.mark.parametrize("text", ["skirting board paint", "skirt steak recipe", "a gps tracker for my dog",
                                  "fitness tracker", "an airtag holder for my dog's collar"])
def test_her_four_kinds_never_take_what_shares_their_words(text):
    assert routed(text)[2] not in {"skirt", "key finder"}
