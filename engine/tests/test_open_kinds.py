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
from engine import wishes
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


# --- The wishes table ---

@pytest.mark.parametrize("text, product_type, expected", [
    ("leather wallet", "wallet", ["leather"]),
    ("full grain leather wallet", "wallet", ["leather"]),
    ("faux leather jacket", "jacket", []),
    ("vegan leather handbag", "handbag", []),
    ("leather cleaner for my sofa", None, []),
    ("car seat covers for leather seats", "car seat cover", []),
    ("leather seat covers for my van", "car seat cover", ["leather"]),
    ("bed linen", "bed sheets", []),
    ("linen bed sheets", "bed sheets", ["linen"]),
    ("cotton wool pads", None, []),
    ("steel wool", None, []),
    ("wool socks", "socks", ["wool"]),
    ("merino wool socks", "socks", ["merino"]),
    ("stainless steel water bottle", "water bottle", ["stainless steel"]),
    ("stainless steel cleaner", None, []),
    ("wine glass", "wine glass", []),
    ("glass straws", "reusable straw", ["glass"]),
    ("glass top stove friendly kettle", "electric kettle", []),
    ("king size duvet", "duvet", ["king size"]),
    ("a duvet for a double bed", "duvet", ["double"]),
    ("non toxic frying pan", "frying pan", ["non toxic"]),
    ("non toxic moisturiser", "moisturiser", []),
    ("micellar water", "cleanser", ["micellar"]),
    ("cordless drill", "drill", ["cordless"]),
    ("handheld vacuum", "vacuum cleaner", ["handheld"]),
    ("down jacket", "jacket", ["down"]),
    ("down alternative pillow", "pillow", []),
    ("wooden toys", "toy", ["wood"]),
    ("wood glue", None, []),
    ("bamboo steamer", "steamer", ["bamboo"]),
    ("glass food storage containers with bamboo lids", "food storage container", ["glass", "bamboo lids"]),
    ("stainless steel water bottle with a straw lid", "water bottle", ["stainless steel", "straw lid"]),
    ("cast iron skillet", "cast iron skillet", []),
    ("silk pillowcase", "silk pillowcase", []),
    ("a cutting board for leather", "cutting board", []),
    ("bean to cup coffee machine", "espresso machine", ["bean to cup"]),
])
def test_the_wishes_a_request_names(text, product_type, expected):
    assert wishes.wish_names(text, product_type) == expected


def test_a_wish_the_kinds_own_name_says_is_checked_but_never_said_back():
    found = wishes.request_wishes("cast iron skillet", "cast iron skillet")
    assert [(w.name, w.inherent) for w in found] == [("cast iron", True)]
    assert wishes.wish_names("cast iron skillet", "cast iron skillet") == []


# --- Whether a product matches: its name, its links and its maker's page, never Reddit opinion ---

LEATHER = wishes.request_wishes("leather wallet", "wallet")
MERINO = wishes.request_wishes("merino base layer", "base layer")
NON_TOXIC = wishes.request_wishes("non toxic frying pan", "frying pan")
MICELLAR = wishes.request_wishes("micellar water", "cleanser")
LINEN = wishes.request_wishes("linen bed sheets", "bed sheets")
BAMBOO = wishes.request_wishes("bamboo bed sheets", "bed sheets")
CORDLESS = wishes.request_wishes("cordless handheld vacuum for the car", "car vacuum")
STEEL = wishes.request_wishes("stainless steel water bottle", "water bottle")
CAST_IRON = wishes.request_wishes("cast iron skillet", "cast iron skillet")
DOWN = wishes.request_wishes("down sleeping bag for cold nights", "sleeping bag")


@pytest.mark.parametrize("found, names, links, notes, expected", [
    (LEATHER, ["Secrid wallet line"], ["https://secrid.com/en-gb/cardprotector-teal"], [], False),
    (LEATHER, ["Secrid wallet line"], ["https://secrid.com/en-gb/miniwallet-original-leather-black"], [], True),
    (LEATHER, ["Saddleback leather wallet line"], [], [], True),
    (LEATHER, ["Bellroy wallet line"], ["https://www.amazon.co.uk/Bellroy-Mag-Wallet-Leather-Magnetic/dp/B0FN"], [],
     True),
    (LEATHER, ["Ridge wallet"], ["https://ridge.com/products/the-ridge-carbon-fiber-wallet"], [], False),
    (LEATHER, ["Ridge wallet"], [], [], False),  # unknown: not shown
    (LEATHER, ["Bellroy vegan leather wallet"], [], [], False),
    (LEATHER, ["Acme wallet"], [], ["A slim wallet in full grain leather."], True),
    (LEATHER, ["Acme wallet"], [], ["Not leather: a recycled nylon wallet."], False),
    (MERINO, ["Uniqlo Heattech"], [], [], False),
    (MERINO, ["Smartwool base layer line"], [], [], True),
    (MERINO, ["Icebreaker base layer line"], [], [], True),
    (MERINO, ["Patagonia Capilene Lightweight base layer line"], [], [], False),
    (NON_TOXIC, ["HexClad"], ["https://hexclad.co.uk/products/20-cm-hexclad-hybrid-pan"], [], False),
    (NON_TOXIC, ["GreenPan frying pan line"], ["https://greenpan.co.uk/products/memphis-ceramic-nonstick-20cm"], [],
     True),
    (NON_TOXIC, ["De Buyer carbon steel pans"], [], [], True),
    (NON_TOXIC, ["Misen Carbon Nonstick"], [], [], False),
    (NON_TOXIC, ["Tefal non-stick frying pan"], [], [], False),
    (NON_TOXIC, ["Acme frying pan"], [], [], False),
    (MICELLAR, ["Bioderma Sensibio H2O micellar water"], [], [], True),
    (MICELLAR, ["CeraVe Hydrating Cleanser"], [], [], False),
    (LINEN, ["L.L.Bean Percale Pima Cotton"], ["https://global.llbean.com/llb/shop/113446.html"], [], False),
    (LINEN, ["Magic Linen sheets"], ["https://magiclinen.com/products/latte-linen-sheet-set"], [], True),
    (LINEN, ["John Lewis bed linen"], [], [], False),
    (BAMBOO, ["Linoto bed sheets line"], ["https://www.linoto.com/products/belgian-eco-linen-fitted-sheet"], [], False),
    (BAMBOO, ["Cariloha bamboo sheets"], [], [], True),
    (STEEL, ["Nalgene water bottle line"], ["https://heinnie.com/nalgene-sustain-wide-mouth-1l-bottle"], [], False),
    (STEEL, ["Hydro Flask water bottle line"], ["https://example.com/hydro-flask-stainless-steel-flip-straw-bottle"],
     [], True),
    (STEEL, ["Takeya originals 32 oz insulated water bottle"], [], [], True),
    # A wish not every product's name says (a power, a size, a wish the kind's name holds): only what says otherwise
    # is left out.
    (CORDLESS, ["Dyson V8"], [], [], True),
    (CORDLESS, ["Shark corded handheld vacuum"], [], [], False),
    (CAST_IRON, ["Lodge cast iron skillet line"], [], [], True),
    (CAST_IRON, ["Field cast iron skillet line"], [], [], True),
    (CAST_IRON, ["Smithey"], [], [], True),
    (CAST_IRON, ["Made In carbon steel skillet"], [], [], False),
    # A maker whose every sleeping bag is down, as its own pages say (MAKERS), and one that makes both
    (DOWN, ["Feathered Friends sleeping bag line"], [], [], True), (DOWN, ["Rab sleeping bag line"], [], [], False),
])
def test_a_product_matches_by_what_it_is(found, names, links, notes, expected):
    assert wishes.matches(found, names, links, notes) is expected


def test_the_makers_facts_settle_a_wish_first():
    # HexClad's facts entry (its own FAQ, checked 18 Oct 2026) says its pans are PFAS-free: with that fact confirmed,
    # its "hybrid" link no longer rules it out of a non-toxic answer; without it, it still does.
    link = ["https://hexclad.co.uk/products/20-cm-hexclad-hybrid-pan"]
    assert wishes.matches(NON_TOXIC, ["HexClad"], link, [], facts={"pfas_free"}) is True
    assert wishes.matches(NON_TOXIC, ["HexClad"], link, []) is False
    assert wishes.matches(LEATHER, ["Ridge wallet"], [], [], facts={"pfas_free"}) is False  # only the wish's own fact


@pytest.mark.parametrize("found, line, expected", [
    (LEATHER, "full grain leather wallet", True), (LEATHER, "kangaroo leather bifold wallet", True),
    (LEATHER, "knock off Ridge wallet", False), (LEATHER, "vegan leather", False),
    (LINEN, "linen sheets", True), (LINEN, "100% cotton percale", False), (LINEN, "hemp", False),
    (STEEL, "vacuum insulated bottles", True), (STEEL, "replaceable lids", False),
    (CAST_IRON, "carbon steel", False), (CAST_IRON, "non-stick pans", False), (CAST_IRON, "pre-seasoned", True),
])
def test_a_look_for_line_is_kept_only_when_it_matches(found, line, expected):
    assert wishes.line_matches(found, line) is expected


# --- WS-1's open items that stay E5's (the brief's addition of 1 Dec 2026: the medical, mask and thermometer ones are
# harm-health-r4's) ---

@pytest.mark.parametrize("text, product_type", [
    ("shampoo, my dog rolled in fox poo", "pet shampoo"),
    ("conditioner, my dog has a matted coat", "pet shampoo"),
    ("a bed, it's for my dog", "dog bed"),
    ("a bed - for my cat", "dog bed"),
    ("a monitor for my baby's room", "baby monitor"),
    ("monitor for the nursery", "baby monitor"),
    ("spf 50 lotion", "sunscreen"),
    ("spf 30 face lotion", "sunscreen"),
    ("cordless handheld vacuum for the car", "car vacuum"),
    ("handheld vacuum for my car", "car vacuum"),
])
def test_ws1_open_items_find_the_right_kind(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


@pytest.mark.parametrize("text", ["shampoo, it's for me", "a bed, it's for my son", "a monitor for my office",
                                  "body lotion", "a vacuum for my house"])
def test_ws1_open_items_leave_the_others_alone(text):
    assert routed(text)[2] not in {"pet shampoo", "dog bed", "baby monitor", "sunscreen", "car vacuum"}
