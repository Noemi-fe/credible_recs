"""The names and slang of the kinds of product (30 Nov 2026, the 80/20 round, PLAN.md WS-1).

A helper proposed 3,942 names for the 446 kinds; Claude reviewed them before use and left out every name for a
different product (a padel bat isn't a tennis racket: padel is a sport of its own; a hot comb isn't a straightener),
dated or brand-like names that could mislead ("ps3", "wii"), and names written "X for Y", which module 1 already reads
in the other order ("a watch for running" is a running watch). Every name points to one kind only, and the 105 demo and
example requests route exactly as before (engine/tests/test_query_8020.py).

They are each kind's request_names, read by module 1 only: the reader, the grouping and the answer read the kinds'
long-standing names (keywords), because a name people use may hold what tells one of the kind apart from another
("cleansing milk" is a cleanser, but milk against gel is what a cleanser answer compares)."""

import re

import pytest

from engine.answer import _type_words
from engine.query import FIRST_PRODUCT_TYPES, NAMES_ADDED_30_NOV, PRODUCT_TYPES, parse_query


def routed(text):
    query = parse_query(text, model=None)
    return query.status, query.product_type


def _forms(name):
    """A name with its plural, as module 1 reads it (engine.query.name_pattern)."""
    if re.search(r"[^aeiou]y$", name):
        return {name, name[:-1] + "ies"}
    if re.search(r"(?:s|x|z|ch|sh)$", name):
        return {name, name + "es"}
    return {name, name + "s"}


def _kind(name):
    return next(product for product in PRODUCT_TYPES if product.name == name)


def _names(product):
    return product.keywords + product.request_names


def test_no_name_points_to_two_kinds():
    kinds_of = {}
    for product in PRODUCT_TYPES:
        for name in _names(product):
            for form in _forms(name):
                kinds_of.setdefault(form, set()).add(product.name)
    assert {form: kinds for form, kinds in kinds_of.items() if len(kinds) > 1} == {}


def test_no_kind_lists_a_name_twice():
    assert [p.name for p in PRODUCT_TYPES if len(set(_names(p))) != len(_names(p))] == []


def test_the_first_types_new_names_are_their_request_names():
    first = {product.name: product for product in FIRST_PRODUCT_TYPES}
    assert set(NAMES_ADDED_30_NOV) <= set(first)
    for kind, names in NAMES_ADDED_30_NOV.items():
        assert first[kind].request_names == names, kind


def test_the_names_people_use_are_read_in_requests_only():
    laptop, cleanser = _kind("laptop"), _kind("cleanser")
    assert "lappy" in laptop.request_names and "lappy" not in laptop.keywords
    assert routed("cleansing milk for dry skin") == ("ok", "cleanser")
    # what the answer compares a cleanser's kinds by is left as it was: a milk cleanser isn't a gel one
    assert not {"milk", "gel", "foam"} & _type_words("skincare", "cleanser")
    assert not {"laser", "tank"} & _type_words("general", "printer")


@pytest.mark.parametrize("text, kind", [
    # the plan's examples (PLAN.md WS-1)
    ("a lappy for uni", "laptop"),
    ("new tellie for the lounge", "tv"),
    ("robot hoover for pet hair", "robot vacuum"),
    ("sit stand table for my home office", "standing desk"),
    # three of the 300 everyday requests that were questions
    ("tumble drier that wont shrink clothes", "tumble dryer"),
    ("wet and dry vac", "shop vac"),
    ("sleep tracker ring", "smart ring"),
    # across the categories and departments
    ("sun lotion for kids", "sunscreen"),
    ("face scrub for oily skin", "exfoliant"),
    ("cleansing milk", "cleanser"),
    ("retin a", "retinoid"),
    ("eye gel for puffiness", "eye cream"),
    ("lip salve", "lip balm"),
    ("whistling kettle", "stovetop kettle"),
    ("a bench saw for my garage", "table saw"),
    ("whipper snipper", "string trimmer"),
    ("punchbag for the garage", "punching bag"),
    ("chin up bar", "pull-up bar"),
    ("static bike", "exercise bike"),
    ("row machine", "rowing machine"),
    ("hr strap", "heart rate monitor"),
    ("lippy that lasts", "lipstick"),
    ("kajal", "eyeliner"),
    ("nail enamel", "nail polish"),
    ("jotter", "notebook"),
    ("biro", "fountain pen"),
    ("car vac", "car vacuum"),
    ("roofbox", "roof box"),
    ("percussive massager", "massage gun"),
    # names that move to a kind of this round's, or that the helper held back for one
    ("dawn simulator", "wake-up light"),
    ("k cup machine", "coffee pod machine"),
    ("socket kit", "socket set"),
    ("personal organiser for 2027", "planner"),
    ("mirrorless for a beginner", "camera"),
    # look-alikes of this round's kinds that are another kind's names
    ("cheese shredder", "grater"),
    ("baby floor mat", "play mat"),
])
def test_a_name_people_use_finds_its_kind(text, kind):
    assert routed(text) == ("ok", kind)


@pytest.mark.parametrize("kind, name", [
    ("tennis racket", "padel bat"), ("tennis racket", "pickleball racket"),
    ("gaming console", "ps3"), ("gaming console", "wii"),
    ("exfoliant", "glycolic acid"), ("serum", "hyaluronic acid serum"), ("hair oil", "hair growth serum"),
    ("espresso machine", "capsule machine"), ("coffee maker", "k cup machine"),
    ("carving knife", "sushi knife"), ("toilet", "loo"), ("security camera", "hidden camera"),
    ("camera", "camcorder"), ("external hard drive", "memory stick"), ("trekking poles", "walking stick"),
    ("baby bottle", "toddler cup"), ("angle grinder", "disc cutter"), ("hair dryer", "hood dryer"),
    ("hair straightener", "hot comb"), ("curling iron", "velcro rollers"), ("hair brush", "wide-tooth comb"),
    ("shaving cream", "after shave"), ("mascara", "lash enhancer"), ("nail polish", "fake nails"),
    ("board game", "game night"), ("jump starter", "jump lead"), ("sports watch", "watch for running"),
    ("handbag", "bags for women"),
    # the second look: a foot file, an injectable, a medicine, a razor's blade, an electric wet shaver, a car's
    # insurance box
    ("exfoliant", "dead skin remover"), ("serum", "skin booster"), ("eye cream", "eye treatment"),
    ("lip balm", "lip treatment"), ("razor", "shaving blade"), ("razor", "wet shaver"), ("dash cam", "car black box"),
])
def test_a_name_for_another_product_was_left_out(kind, name):
    assert name not in _names(_kind(kind))


def test_a_left_out_name_doesnt_take_over_a_longer_one():
    # "smart watch" stays the product asked for: "watch for running" isn't a name (see the module's note)
    assert routed("smart watch for running with gps") == ("ok", "smartwatch")
    assert routed("gym bags for women") == ("ok", "duffel bag")
