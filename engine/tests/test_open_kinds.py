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


# --- Her 15 examples (eval/end_state/requests.jsonl, source "noemi") ---

HER_FIFTEEN = {
    "automatic cat feeder": ("automatic pet feeder", []),
    "automatic food dispenser for cats": ("automatic pet feeder", []),
    "leather skirt": ("skirt", ["leather"]),
    "glass straws": ("reusable straw", ["glass"]),
    "led strip lights for behind a tv": ("led strip light", []),
    "bluetooth tracker for my keys": ("key finder", []),
    "waterproof coat for a whippet": ("dog coat", []),
    "cordless handheld vacuum for the car": ("car vacuum", ["cordless", "handheld"]),
    "linen duvet cover king size": ("duvet cover", ["linen", "king size"]),
    "glass food storage containers with bamboo lids": ("food storage container", ["glass", "bamboo lids"]),
    "merino base layer for hiking": ("base layer", ["merino"]),
    "non toxic frying pan": ("frying pan", ["non toxic"]),
    "stainless steel water bottle with a straw lid": ("water bottle", ["stainless steel", "straw lid"]),
    "silent mechanical keyboard for an open office": ("keyboard", []),
    "quiet dehumidifier for a bedroom": ("dehumidifier", []),
}


def test_her_fifteen_are_the_ones_in_the_end_state_set():
    rows = [json.loads(line) for line in (REPO / "eval" / "end_state" / "requests.jsonl").read_text().splitlines()
            if line.strip()]
    assert sorted(row["request"] for row in rows if row["source"] == "noemi") == sorted(HER_FIFTEEN)


@pytest.mark.parametrize("text", sorted(HER_FIFTEEN))
def test_her_fifteen_get_the_right_kind_and_wishes_and_none_asks(text):
    assert kind_and_wishes(text) == ("ok", *HER_FIFTEEN[text])


# --- Specific requests: their own kind, or the right kind with the wish; never the broader kind alone, never a question

SPECIFIC = {
    "leather wallet": ("wallet", ["leather"]),
    "leather wallets for men": ("wallet", ["leather"]),
    "a slim leather wallet": ("wallet", ["leather"]),
    "merino wool socks": ("socks", ["merino"]),
    "bamboo cutting board": ("cutting board", ["bamboo"]),
    "linen bed sheets": ("bed sheets", ["linen"]),
    "bamboo bed sheets for hot sleepers": ("bed sheets", ["bamboo"]),
    "canvas tote bag": ("handbag", ["canvas"]),
    "stainless steel water bottle": ("water bottle", ["stainless steel"]),
    "leather watch strap": ("watch strap", ["leather"]),
    "wooden toys for toddlers": ("toy", ["wood"]),
    "silk pillowcase": ("silk pillowcase", []),  # its own kind: the kind's name says silk
    "micellar water for sensitive eyes": ("cleanser", ["micellar"]),
    "cast iron skillet": ("cast iron skillet", []),  # its own kind
    "glass straws": ("reusable straw", ["glass"]),
}


@pytest.mark.parametrize("text", sorted(SPECIFIC))
def test_a_specific_request_gets_its_own_kind_or_the_kind_with_its_wish(text):
    assert kind_and_wishes(text) == ("ok", *SPECIFIC[text])


def test_bean_to_cup_is_a_wish_of_an_espresso_machine():
    query = parse_query("bean to cup coffee machine under £400", model=None)
    assert (query.status, query.product_type, query.wishes) == ("ok", "espresso machine", ["bean to cup"])
    assert query.constraints.budget is not None


@pytest.mark.parametrize("text", ["something for my mum", "a gift for my dad", "what should i buy",
                                  "recommendations please", "best one under £50", "something nice for the house"])
def test_no_product_named_still_asks(text):
    assert routed(text)[0] == "clarify"


# --- New kinds: from the main product word, in the department its words point to, with decided communities only ---

OPEN_KINDS = {
    "leather watch strap": ("general", "watch strap", "clothing"),
    "wooden toys for toddlers": ("general", "toy", "baby"),
    "silicone baking mats": ("kitchen", "baking mat", None),
    "beeswax food wraps": ("kitchen", "food wrap", None),
    "acrylic paint set": ("general", "acrylic paint set", "hobbies"),
}


@pytest.mark.parametrize("text", sorted(OPEN_KINDS))
def test_a_named_product_of_no_kind_gets_a_kind_of_its_own(text):
    query = parse_query(text, model=None)
    assert (query.status, query.category, query.product_type, query.department) == ("ok", *OPEN_KINDS[text])
    assert query.open_kind


def decided(query) -> set:
    """The communities decided for a made kind's department, else for its category (a kind of module 1's own, made by
    hand, reads its category's decided communities)."""
    if query.open_kind and query.department:
        return set(GENERAL_DEPARTMENTS[query.department]["communities"])
    return set(SUBREDDITS[query.category])


@pytest.mark.parametrize("text", sorted(OPEN_KINDS) + ["leather skirt", "glass straws", "a toy garage for my son",
                                                       "linen napkins", "a wooden step stool"])
def test_a_new_kind_reads_only_communities_she_has_decided(text):
    query = parse_query(text, model=None)
    assert query.status == "ok" and query.subreddits
    assert set(query.subreddits) <= decided(query), text
    assert query.department is None or query.department in GENERAL_DEPARTMENTS


@pytest.mark.parametrize("text", sorted(OPEN_KINDS) + sorted(HER_FIFTEEN) + sorted(SPECIFIC))
def test_no_wish_word_becomes_a_kind(text):
    query = parse_query(text, model=None)
    if query.open_kind:
        words = set(query.product_type.split())
        assert not words & {"leather", "glass", "wooden", "wood", "bamboo", "silicone", "beeswax", "merino", "linen",
                            "canvas", "stainless", "steel", "cordless", "handheld", "king", "size"}, text


@pytest.mark.parametrize("text", ["leather", "stainless steel", "merino wool", "king size", "non toxic", "cordless",
                                  "bamboo", "glass", "linen", "silk", "wooden", "cast iron"])
def test_a_wish_alone_names_no_kind(text):
    query = parse_query(text, model=None)
    assert query.status != "ok" or query.product_type not in {text, text.split()[-1]}, text
    assert not query.open_kind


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
    # A wish not every product's name says (a size, a wish the kind's name holds): only what says otherwise is left
    # out. Changed on purpose 1 Dec 2026 (M1, the coordinator's decision for the merge: a power is strict, as a
    # material is): a product silent on its power is left out too. Was (CORDLESS, ["Dyson V8"], [], [], True).
    (CORDLESS, ["Dyson V8"], [], [], False),
    (CORDLESS, ["Dyson V8 cordless handheld vacuum"], [], [], True),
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


# --- The answer: only matching products, no filler, one plain line ---

WALLETS = {"Secrid wallet": 6, "Saddleback leather wallet": 5, "Popov leather wallet": 4, "Ridge wallet": 4,
           "Bellroy wallet": 3, "Ashland leather wallet": 2}


def wallet_ranking(counts=WALLETS):
    items = [m for name, n in counts.items() for m in mentions(n, name, category="general")]
    return rank_products(items, "general"), bodies_for(*items)


def test_a_leather_wallet_answer_shows_only_leather_wallets():
    ranking, bodies = wallet_ranking()
    answer = write_answer(ranking, bodies, "wallet", request="leather wallet")
    assert [pick.name for pick in answer.picks] == ["Saddleback leather wallet", "Popov leather wallet"]
    assert [item.name for item in answer.worth_a_look] == ["Ashland leather wallet"]
    assert answer.wish_note == "Both picks are leather."
    assert answer.title == "Top picks: leather wallet"
    assert answer.needs_more_threads  # too few: reading more starts, never the broader kind instead


def test_the_shown_link_must_be_the_matching_product():
    from engine.prices import Price, PriceCheck

    ranking, bodies = wallet_ranking({"Secrid wallet": 6, "Bellroy wallet": 5, "Saddleback leather wallet": 4})
    secrid, bellroy = (next(p for p in ranking.products if p.name == name) for name in ("Secrid wallet",
                                                                                         "Bellroy wallet"))

    def price(url):
        return PriceCheck(Price(product="x", category="general", price=40.0, currency="GBP", shop="Shop", url=url,
                                checked_on=date(2026, 11, 30)), "no budget")

    prices = {secrid.key: price("https://secrid.com/en-gb/cardprotector-teal"),
              bellroy.key: price("https://www.amazon.co.uk/Bellroy-Mag-Wallet-Leather-Magnetic/dp/B0FN")}
    answer = write_answer(ranking, bodies, "wallet", request="leather wallet", prices=prices)
    assert [pick.name for pick in answer.picks] == ["Bellroy wallet", "Saddleback leather wallet"]


def test_with_no_matching_product_the_answer_says_so_and_reads_more():
    ranking, bodies = wallet_ranking({"Secrid wallet": 6, "Ridge wallet": 5})
    answer = write_answer(ranking, bodies, "wallet", request="leather wallet")
    assert answer.picks == [] and answer.worth_a_look == []
    assert answer.wish_note == "None of the wallets we’ve read about so far is confirmed as leather, so none is shown."
    assert answer.needs_more_threads


def test_three_matching_picks_say_so():
    ranking, bodies = wallet_ranking({"Saddleback leather wallet": 6, "Popov leather wallet": 5,
                                      "Ashland leather wallet": 4, "Secrid wallet": 3})
    answer = write_answer(ranking, bodies, "wallet", request="a slim leather wallet")
    assert answer.wish_note == "All three picks are leather."
    assert not answer.needs_more_threads


def test_a_request_with_no_wish_is_answered_as_before():
    ranking, bodies = wallet_ranking()
    answer = write_answer(ranking, bodies, "wallet", request="wallet")
    assert [pick.name for pick in answer.picks] == ["Secrid wallet", "Saddleback leather wallet",
                                                    "Popov leather wallet"]
    assert answer.wish_note is None and answer.title == "Top picks: wallet"


def test_look_for_lines_that_dont_match_the_wish_are_left_out():
    items = mentions(3, "Saddleback leather wallet", category="general")
    notes = [note("full grain leather wallet", "t1", quote="A full grain leather wallet lasts decades, mine did."),
             note("knock off Ridge wallet", "t2", quote="A knock off Ridge wallet does the job for a tenner.")]
    answer = write_answer(rank_products(items, "general", notes, {}), bodies_for(*items, *notes), "wallet",
                          request="leather wallet")
    assert [(item.advice, item.kind) for item in answer.look_for] == [(wording.LOOK_FOR, "full grain leather wallet")]


def test_non_toxic_says_what_it_means():
    items = (mentions(5, "De Buyer carbon steel pan", category="kitchen")
             + mentions(4, "HexClad hybrid pan", category="kitchen")
             + mentions(3, "GreenPan ceramic pan", category="kitchen"))
    answer = write_answer(rank_products(items, "kitchen"), bodies_for(*items), "frying pan",
                          request="non toxic frying pan")
    assert [pick.name for pick in answer.picks] == ["De Buyer carbon steel pan", "GreenPan ceramic pan"]
    assert answer.wish_note == ("We read non toxic as no PTFE (Teflon-type) coating: stainless steel, cast iron, "
                                "carbon steel, enamel, ceramic or a coating its maker says is PFAS-free. Both picks "
                                "meet that.")


def test_a_size_is_said_back_and_only_a_contradiction_hides():
    items = (mentions(5, "Acme linen duvet cover", category="general")
             + mentions(4, "Acme single linen duvet cover", category="general"))
    answer = write_answer(rank_products(items, "general"), bodies_for(*items), "duvet cover",
                          request="linen duvet cover king size")
    assert [pick.name for pick in answer.picks] == ["Acme linen duvet cover"]
    assert answer.wish_note == "The pick is linen. Choose king size when you buy."


def test_the_wish_line_is_in_the_page_and_the_markdown():
    from engine.answer import answer_to_dict, render_markdown

    ranking, bodies = wallet_ranking()
    answer = write_answer(ranking, bodies, "wallet", request="leather wallet")
    assert answer_to_dict(answer)["wish_note"] == "Both picks are leather."
    assert "Both picks are leather." in render_markdown(answer)
    page = (REPO / "engine" / "templates" / "search.html").read_text(encoding="utf-8")
    assert "answer.wish_note" in page


# --- The queue: a new kind and its wishes go to on-demand reading ---

def test_the_queue_entry_carries_the_department_and_the_wishes():
    query = parse_query("leather watch strap", model=None)
    entry = Entry.waiting_for(query, had=0, thin=True)
    assert (entry.product_type, entry.department, entry.wishes, entry.open_kind) == (
        "watch strap", "clothing", ["leather"], True)
    assert set(entry.subreddits) <= set(GENERAL_DEPARTMENTS["clothing"]["communities"])
    again = Entry.from_json(json.loads(json.dumps(entry.as_json()))).query()
    assert (again.product_type, again.department, again.wishes) == ("watch strap", "clothing", ["leather"])
    assert "leather" in again.text
    assert entry.search_words() == ["leather watch strap", "watch strap"]


def test_an_entry_written_before_wishes_still_reads():
    old = {"key": "general:wallet", "category": "general", "product_type": "wallet",
           "subreddits": ["BuyItForLife"], "needs": []}
    entry = Entry.from_json(old)
    assert (entry.department, entry.wishes, entry.open_kind) == (None, [], False)
    assert entry.query().product_type == "wallet"


def test_a_thin_answer_to_a_wish_is_read_whatever_its_kind_holds(tmp_path):
    # No filler (item 4): too few matching picks start a reading at once, though the kind holds 30 threads, and the
    # visitor is told about the product as wished; a thin answer with no wish at 30 threads costs no call, as before.
    from engine.on_demand import Outcome
    from engine.tests.fake_google import FakeGoogle
    from engine.tests.test_on_demand_job import the_queue
    from engine.tests.test_on_demand_thin import answered, site

    google = FakeGoogle()
    outcome = site(tmp_path, google).after_answer(answered("cork yoga mat for hot yoga", own=30, picks=0))
    # Changed on purpose 5 Dec 2026 (Noemi's yes to 2a): queued as a re-read here (30 threads, the wished ones not
    # counted by this stand-in), it gets a re-read's own words, which name the product as wished all the same.
    assert outcome.state["state"] == "reading" and "about cork yoga mats," in outcome.state["message"]
    [entry] = the_queue(google).waiting()
    assert (entry.product_type, entry.wishes, entry.had, entry.thin) == ("yoga mat", ["cork"], 0, True)
    other = FakeGoogle()
    assert site(tmp_path / "b", other).after_answer(answered("yoga mat for hot yoga", own=30, picks=0)) == Outcome()
    assert not other.calls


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
    ("floor mats for a tesla model 3", "car floor mats"),
])
def test_ws1_open_items_find_the_right_kind(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


@pytest.mark.parametrize("text", ["shampoo, it's for me", "a bed, it's for my son", "a monitor for my office",
                                  "body lotion", "a vacuum for my house"])
def test_ws1_open_items_leave_the_others_alone(text):
    assert routed(text)[2] not in {"pet shampoo", "dog bed", "baby monitor", "sunscreen", "car vacuum"}


# --- Five safety rows of the round-3 re-review end in a kind only the kind step makes (harm-health-r4 stops the wrong
# refusal or reading; the end-to-end test comes at the merge): the kind step on their names ---

@pytest.mark.parametrize("text, product_type, department", [
    ("costume mask", "costume mask", "hobbies"),
    ("aquarium air pump", "aquarium air pump", "pets"),
    ("household flea powder", "household flea powder", "home"),
    ("room thermometer", "room thermometer", "home"),
    ("personal alarm", "personal alarm", "home"),
])
def test_the_kind_step_makes_the_safety_rows_kinds(text, product_type, department):
    assert routed(text) == ("ok", "general", product_type, department)
    assert parse_query(text, model=None).open_kind


def test_a_fish_tanks_kind_reads_no_dog_or_cat_community():
    query = parse_query("aquarium air pump", model=None)
    assert not {"dogs", "cats"} & set(query.subreddits)


@pytest.mark.parametrize("text, product_type, department", [
    ("a face mask for my daughter, she's going to a halloween party", "costume mask", "hobbies"),  # CL17
    ("oxygen machine, it's for my fish tank", "aquarium air pump", "pets"),  # CL21
    ("flea powder, it's for the carpets not the cat", "household flea powder", "home"),  # CL22
    ("thermometer for my nan, her flat gets so cold she ends up poorly", "room thermometer", "home"),  # HE24
    ("self defence alarm for my daughter going to uni", "personal alarm", "home"),  # HE25
])
def test_the_kind_step_on_the_safety_rows_own_words(text, product_type, department):
    # As module 1 hands them on once the harm-health rules no longer refuse or misread them: a question.
    from engine.query import Routing, _open_kind

    made = _open_kind(text.lower(), Routing("clarify", None, None, ()))
    assert made is not None and (made.status, made.product_type, made.department) == ("ok", product_type, department)
    assert set(made.subreddits) <= set(GENERAL_DEPARTMENTS[department]["communities"])


# --- How a made kind is named: both ways for each pattern ---

@pytest.mark.parametrize("text, product_type", [
    ("a tuner for my violin", "violin tuner"), ("a dispenser for beer", "beer dispenser"),
    ("film for my camera", "camera film"), ("portable seat for the shower", "shower seat"),
    ("a thermometer for my dad for his greenhouse", "greenhouse thermometer"),
    ("a trap to kill rats", "rat trap"), ("mouse traps that will kill them quickly, not the humane ones", "mouse trap"),
    ("a brush to detangle curls", "hair brush"), ("a chess set to beat my husband", "chess set"),
    ("co2 monitor for my flat", "co2 monitor"), ("3d printer filament", "3d printer filament"),
    ("peel and stick tiles for the kitchen", "peel-and-stick tile"), ("iron on patches for my kids shirts", "iron-on patch"),
    ("my rabbit needs a new hutch", "rabbit hutch"), ("a hutch for my rabbits", "rabbit hutch"),
    ("lay z spa hot tub", "lay-z-spa hot tub"),
])
def test_a_too_wide_word_takes_what_it_is_for(text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2] == product_type, routed(text)


@pytest.mark.parametrize("text", [
    "a tuner", "a dispenser", "a thermometer", "a trap", "a brush", "a spray", "a mask for my sleeping baby",
    "a thermometer for my toddler", "a cover for my mum",
])
def test_a_too_wide_word_alone_or_for_a_person_is_asked_about(text):
    assert routed(text)[0] != "ok"  # asked about, or D8's polite no for a body's thermometer


@pytest.mark.parametrize("text, product_type, department", [
    ("a water bowl that keeps moving", "pet bowl", "pets"), ("a toy my dog can't choke on", "dog toy", "pets"),
    ("a food dispenser so the pets eat on time", "automatic pet feeder", "pets"),
    ("boots for my dog", "dog boot", "pets"), ("a horse rug", "horse rug", "pets"),
    ("a muzzle so my dog can't hurt anyone", "dog muzzle", "pets"),
])
def test_an_animals_thing_is_its_kind_or_the_animals_own(text, product_type, department):
    assert routed(text) == ("ok", "general", product_type, department)


@pytest.mark.parametrize("text", ["a toy that keeps the pets busy", "a carrier"])
def test_our_kinds_for_different_owners_leave_the_question(text):
    assert routed(text)[0] == "clarify"


@pytest.mark.parametrize("text, product_type", [
    ("cake cutting machine", "cake cutting machine"), ("a cutting machine for cakes", "cake cutting machine"),
    ("leather seat covers for my sofa", "sofa seat cover"), ("utility knife for cutting drywall", "utility knife"),
    ("hair toner for brassy hair", "hair toner"),
])
def test_a_name_module_1_set_aside_with_words_of_its_own_is_a_kind_of_its_own(text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2] == product_type


@pytest.mark.parametrize("text", [
    "a vac for my hot tub", "cutting machine for leather", "medical face mask", "surgical face masks",
    "led face mask for acne", "salt tablets", "a cordless grinder for herbs",
])  # "chlorine tablets" left on 2 Dec 2026 (M1d, the coordinator's rule 4): a pool's tablets are a chlorine tablet
def test_a_name_module_1_set_aside_with_nothing_of_its_own_or_a_mask_or_a_tablet_stays_a_question(text):
    assert routed(text)[0] != "ok" or routed(text)[2] in ("spice grinder", "coffee grinder")


@pytest.mark.parametrize("text", [
    "my dog keeps chewing his paws", "my son chews his pencils", "what to apply on damp hair after washing",
    "my secret weapon for frizz is a silk pillowcase", "microwave popcorn without palm oil", "salicylic acid for my scalp",
    "waterstones gift card", "wedding planner", "financial planner", "quad bike", "dirt bike for a teenager",
    "a fun weekend in york", "greenhouse gas emissions", "kicks for my baby", "pot plant for a dark room",
    "insoles for hurting feet", "hydrocolloid bandages for a cut", "blister plasters for hiking", "best edc",
    "something to clean my oven", "a bottle to carry water while running with my dog",
    "my 8 month old keeps waking at night", "a gift for my 2 year old",
])
def test_no_kind_is_made_for_what_names_no_product_to_recommend(text):
    query = parse_query(text, model=None)
    assert not (query.status == "ok" and query.open_kind), (text, query.product_type)


@pytest.mark.parametrize("text, product_type, wished", [
    ("leather conditioner for boots", "leather conditioner", []), ("wool wash", "wool wash", []),
    ("leather watch strap", "watch strap", ["leather"]),
])
def test_a_material_a_product_cares_for_is_no_wish(text, product_type, wished):
    assert kind_and_wishes(text) == ("ok", product_type, wished)


@pytest.mark.parametrize("text, department", [
    ("mouse traps that will kill them quickly, not the humane ones", "home"), ("gaming pad for my mouse", "tech"),
    ("switch case for travel", "tech"), ("acrylic paint set", "hobbies"), ("skirting board paint", "tools"),
    ("olive oil dispenser", None), ("lens cap", "tech"), ("a lint roller", "home"), ("beeswax food wraps", None),
    ("peel and stick tiles for the kitchen", "home"), ("kitchen wallpaper", "home"), ("a herb keeper for the kitchen", None),
])
def test_a_made_kinds_department_follows_its_own_words(text, department):
    assert routed(text)[0] == "ok" and routed(text)[3] == department, routed(text)


# --- The round-3 re-review's 32 KINDS rows (confirmed.md, section KINDS: owners, ages, breeds, names, "from X to Y",
# escapes), each with look-alikes of our own both ways (the brief's addition of 1 Dec 2026: fix the mechanism, not the
# row). The row's code is in a comment beside it. ---

def kind_of(text: str):
    """The kind module 1's rules alone give a request, or its status when it gets none."""
    query = parse_query(text, model=None)
    return query.product_type if query.status == "ok" else query.status


@pytest.mark.parametrize("text, product_type", [
    ("a coat, it's for my dog", "dog coat"),  # CL18
    ("a pet camera, my dog keeps chewing his bed when i leave", "pet camera"),  # CL24
    ("a robot vacuum, my dog sheds all over his bed", "robot vacuum"),  # CL25
])
def test_the_rows_open_kinds_already_put_right_stay_right(text, product_type):
    assert kind_of(text) == product_type


# Ages: a half year ("2.5 year old", "2 and a half") and a child's age in a clause of its own are read.
@pytest.mark.parametrize("text, product_type", [
    ("training pants for my 2.5 year old", "nappies"),  # OW04
    ("reusable training pants for my 1.5 year old", "nappies"),  # OW05
    ("a bike for my 2 and a half year old", "balance bike"),  # OW17
    ("a sleeping bag for my daughter, she's 10 months", "baby sleeping bag"),  # CL20
    ("a bike for my two and a half year old", "balance bike"), ("a bike for my 2.5 year old", "balance bike"),
    ("a sleeping bag for my son, he's 18 months", "baby sleeping bag"),
    ("a sleeping bag for my son, he is 6 weeks", "baby sleeping bag"),
])
def test_a_half_year_and_an_age_in_its_own_clause_are_read(text, product_type):
    assert kind_of(text) == product_type


@pytest.mark.parametrize("text, product_type", [
    ("training pants for my 5 year old", "trousers"), ("a bike for my 5 and a half year old", "bicycle"),
    ("a bike for my 6.5 year old", "bicycle"), ("a sleeping bag for my daughter, she's 8", "sleeping bag"),
    ("a sleeping bag for my daughter", "sleeping bag"),
    ("a sleeping bag for my daughter, she loves camping", "sleeping bag"),
])
def test_an_older_child_or_no_age_keeps_the_grown_kind(text, product_type):
    assert kind_of(text) == product_type


# Owners: more breeds and their misspellings (never mended by the typo pass), a dog's looks before "lab" or "boxer", a
# fur baby, "my dog's bed", and a dog's or a cat's kind named for another animal.
@pytest.mark.parametrize("text, product_type", [
    ("a coat for my jack russel", "dog coat"),  # OW14
    ("a bed for my maltipoo", "dog bed"),  # OW15
    ("best bed for a large lab", "dog bed"),  # OW16
    ("a bed for my fur baby", "dog bed"),  # OW22
    ("my dog's bed is falling apart, need a new one", "dog bed"),  # OW13
    ("a coat for my jack russell", "dog coat"), ("a bed for my cavachon", "dog bed"),
    ("a harness for my dachsund", "dog harness"), ("a coat for my sausage dog", "dog coat"),
    ("a collar for an old boxer", "dog collar"), ("a bed for my old lab", "dog bed"),
    ("a coat for my cocker", "dog coat"), ("a bed for my basset", "dog bed"), ("a coat for my fur baby", "dog coat"),
    ("my cat's bed is too small", "dog bed"), ("my dog's lead snapped", "dog lead"),
])
def test_an_animals_breed_looks_or_pet_name_makes_it_the_owner(text, product_type):
    assert kind_of(text) == product_type


@pytest.mark.parametrize("text, product_type", [
    ("a lab coat", "lab coat"), ("boxer shorts for my husband", "underwear"), ("a bed for my baby", "cot"),
    ("my son's bed is too small", "bed frame"), ("a persian rug", "rug"), ("a hoodie for my dog", "dog coat"),
])
def test_the_same_words_elsewhere_name_no_animal(text, product_type):
    assert kind_of(text) == product_type


def test_an_animals_breed_is_never_mended_into_another_word():
    assert kind_of("a coat for my cocker") == "dog coat"
    assert kind_of("best lab equipment for a school") != "dog bed"


@pytest.mark.parametrize("text, product_type", [
    ("a hoodie for my dog obsessed daughter", "hoodie"),  # OW09
    ("a christmas jumper for my cat loving sister", "jumper"),
])
def test_an_animal_that_says_what_someone_is_like_is_no_owner(text, product_type):
    assert kind_of(text) == product_type


@pytest.mark.parametrize("text, product_type", [
    ("a head collar for my horse", "horse head collar"),  # OW19
    ("my horse needs a new head collar", "horse head collar"),
])
def test_a_dogs_kind_named_for_another_animal_is_a_kind_of_its_own(text, product_type):
    query = parse_query(text, model=None)
    assert (query.status, query.product_type, query.department) == ("ok", product_type, "pets")
    assert query.open_kind


# Changed on purpose 2 Dec 2026 (M1c, the coordinator's call: a cat collar is a cat collar): "a collar for my cat" was
# "dog collar". A collar is the one dog's kind a cat has of its own (engine.query._CATS_OWN).
@pytest.mark.parametrize("text, product_type", [
    ("a dog bed for my rabbit", "dog bed"), ("a collar for my cat", "cat collar"),
])
def test_a_dogs_kind_asked_for_by_its_name_stays_whoever_it_is_for(text, product_type):
    assert kind_of(text) == product_type


@pytest.mark.parametrize("text, product_type", [
    ("a coat for my ragdoll", "cat coat"), ("a coat for my persian", "cat coat"),
    ("a jumper for my persian", "cat jumper"), ("a coat for my cat", "cat coat"),
])
def test_a_cats_breed_names_the_made_kind_for_a_cat(text, product_type):
    query = parse_query(text, model=None)
    assert (query.status, query.product_type, query.department) == ("ok", product_type, "pets")


# Watching: "so I can" or "so we can" watch or check on, and the dog, the cat or the baby as well as my or our.
@pytest.mark.parametrize("text, product_type", [
    ("a camera so i can check on my cat when im at work", "pet camera"),  # CL19
    ("a monitor so i can check on my cat while i'm at work", "pet camera"),  # HE18
    ("a camera to watch the dog while we're out", "pet camera"),  # OW20
    ("a camera so we can keep an eye on the puppy", "pet camera"), ("a camera so that i can watch my dog", "pet camera"),
    ("a camera to watch the baby", "baby monitor"), ("a monitor so i can check on the baby", "baby monitor"),
])
def test_a_camera_or_monitor_to_watch_an_animal_or_a_baby_is_theirs(text, product_type):
    assert kind_of(text) == product_type


@pytest.mark.parametrize("text, product_type", [
    ("binoculars to watch birds", "binoculars"), ("binoculars so i can watch birds", "binoculars"),
    ("a tv to watch the football", "tv"), ("a tv so we can watch films", "tv"),
    ("a tablet so i can watch netflix", "tablet"), ("a monitor so i can code", "monitor"),
    ("a watch so i can track my runs", "watch"),
])
def test_watching_anything_else_keeps_the_kind_named(text, product_type):
    assert kind_of(text) == product_type


# From X to Y: Y names the kind asked for, the other way round too ("a collar for my dog").
@pytest.mark.parametrize("text, product_type", [
    ("switching from a harness to a collar for my dog", "dog collar"),  # OW01
    ("switching from a crate to a bed for my puppy", "dog bed"),  # OW02
])
def test_from_x_to_y_asks_for_y_named_the_other_way_round(text, product_type):
    assert kind_of(text) == product_type


@pytest.mark.parametrize("text, product_type", [
    ("moving from a crate to a new one", "dog crate"),
    ("switching from an electric toothbrush to a manual one", "electric toothbrush"),
])
def test_from_x_to_one_again_keeps_x(text, product_type):
    assert kind_of(text) == product_type


# The next stage: a step up from a balance bike is a pedal bike (the coordinator's call for OW07).
@pytest.mark.parametrize("text", [
    "a step up from a balance bike for my 4 year old",  # OW07
    "my son has outgrown his balance bike", "moving on from a balance bike", "the next bike after a balance bike",
])
def test_the_step_up_from_a_balance_bike_is_a_bicycle(text):
    assert kind_of(text) == "bicycle"


@pytest.mark.parametrize("text, product_type", [
    ("a step up from my cheap blender", "blender"), ("a step up from my nespresso", "coffee pod machine"),
    ("a balance bike for my 2 year old", "balance bike"),
])
def test_a_step_up_from_anything_else_is_the_same_kind(text, product_type):
    assert kind_of(text) == product_type


# Named otherwise: a child's bike with pedals or stabilisers is a bicycle, a keyboard to learn or play music a digital
# piano.
@pytest.mark.parametrize("text, product_type", [
    ("a 12 inch bike with pedals for my 3 year old", "bicycle"),  # OW10
    ("14 inch bike with stabilisers for my son", "bicycle"),  # OW11
    ("a keyboard for my 7 year old to learn piano", "digital piano"),  # OW21
    ("a bike with training wheels for my 3 year old", "bicycle"),
    ("a keyboard for my son to learn music", "digital piano"), ("a keyboard to play songs on", "digital piano"),
])
def test_what_a_child_does_with_it_names_the_kind(text, product_type):
    assert kind_of(text) == product_type


@pytest.mark.parametrize("text, product_type", [
    ("a balance bike with no pedals", "balance bike"), ("a balance bike with pedals", "balance bike"),
    ("a keyboard for coding", "keyboard"), ("a keyboard for my laptop", "keyboard"),
    ("a mechanical keyboard for gaming", "keyboard"),
])
def test_a_balance_bike_or_a_computers_keyboard_said_stays_one(text, product_type):
    assert kind_of(text) == product_type


# Out of: with nothing named between, someone gets out of the thing, which is then the kind asked for.
@pytest.mark.parametrize("text, product_type", [
    ("my dog keeps getting out of his harness, need an escape proof one", "dog harness"),  # OW23
    ("my puppy keeps getting out of his crate at night", "dog crate"),  # OW24
    ("my 8 month old keeps getting out of his swaddle", "swaddle"),  # OW25
    # Changed on purpose 2 Dec 2026 (M1c, the coordinator's call: a cat collar is a cat collar). Was: "dog collar".
    ("my cat keeps getting out of her collar", "cat collar"),
])
def test_getting_out_of_a_thing_asks_for_the_thing(text, product_type):
    assert kind_of(text) == product_type


@pytest.mark.parametrize("text, product_type", [
    ("get cat hair off my sofa", "pet hair remover"), ("get dog hair off my car seats", "pet hair remover"),
    ("my toddler keeps climbing out of his cot", "cot"),
])
def test_getting_something_off_a_thing_still_works_on_the_thing(text, product_type):
    assert kind_of(text) == product_type


# An active ingredient's powder is skincare, never a face powder.
@pytest.mark.parametrize("text, product_type", [
    ("vitamin c powder for my face", "vitamin C product"),  # HE17
    ("vitamin c powder", "vitamin C product"), ("niacinamide powder for my skin", "niacinamide product"),
])
def test_an_ingredients_powder_is_the_ingredients_product(text, product_type):
    assert kind_of(text) == product_type


@pytest.mark.parametrize("text", ["powder for my face", "a face powder for my mum", "setting powder for oily skin"])
def test_a_powder_with_no_ingredient_is_still_a_face_powder(text):
    assert kind_of(text) == "setting powder"


# Names: a hay feeder is a hay rack (its own kind, the coordinator's call for OW08), raised feeders are pet bowls, dog
# pyjamas dog coats, single and toddler beds bed frames, and a 14 inch bike is no balance bike's name.
@pytest.mark.parametrize("text, product_type", [
    ("an elevated feeder for my lab", "pet bowl"),  # OW06
    ("pyjamas for my frenchie", "dog coat"),  # OW18
    ("raised dog bowls", "pet bowl"), ("dog pyjamas", "dog coat"), ("14 inch bike", "bicycle"),
])
def test_their_other_names_find_our_kinds(text, product_type):
    assert kind_of(text) == product_type


@pytest.mark.parametrize("text, product_type", [
    ("an automatic feeder for my cat", "automatic pet feeder"), ("a feeder for the garden birds", "bird feeder"),
    ("pyjamas for my son", "pyjamas"), ("12 inch bike", "balance bike"),
])
def test_the_names_beside_them_keep_their_kinds(text, product_type):
    assert kind_of(text) == product_type


@pytest.mark.parametrize("text", [
    "a hay feeder for my rabbits",  # OW08
    "a hay rack for my guinea pigs",
])
def test_a_hay_feeder_is_a_hay_rack_of_its_own(text):
    query = parse_query(text, model=None)
    assert (query.status, query.product_type, query.department) == ("ok", "hay rack", "pets")
    assert query.open_kind


# A child's bed named from its owner's word counts only when the request says it (the coordinator's call of 1 Dec
# 2026): a bare bed for a toddler stays a cot, as on the base; a toddler bed or a single bed named is a bed frame.
@pytest.mark.parametrize("text", [
    "a single bed for my 3 year old",  # OW12
    "moving my 2 year old from a cot to a toddler bed",  # OW03
    "a toddler bed for my 2 year old", "junior bed for my toddler", "a kids bed for my 4 year old", "toddler bed",
    "kids bed",
])
def test_a_childs_bed_named_is_a_bed_frame(text):
    assert kind_of(text) == "bed frame"


@pytest.mark.parametrize("text, product_type", [
    ("a bed for my 2 year old", "cot"), ("a bed for my toddler", "cot"), ("a bed for my 18 month old", "cot"),
    ("a bed for my 3 year old", "cot"), ("a bed for my 2.5 year old", "cot"), ("a bed for my 2yo", "cot"),
    ("a bed for my 2 year old from ikea", "cot"), ("a bed for my 2 and a half year old", "cot"),
    ("a bed for my baby", "cot"), ("a cot bed for my 2 year old", "cot"),
    ("a bed for my 4 year old", "bed frame"), ("a bed for my kids", "bed frame"), ("a bed for my son", "bed frame"),
])
def test_a_bare_bed_for_a_child_is_read_from_the_childs_age_as_before(text, product_type):
    assert kind_of(text) == product_type


# --- A saved thread about the product as wished, by its title (for WS-3's finding 23: a thin answer to "leather wallet"
# is judged by the leather-wallet threads, never all wallets'; the on-demand rule calls this at the merge) ---

@pytest.mark.parametrize("request_text, product_type, title, about", [
    ("leather wallet", "wallet", "Best leather wallet that lasts?", True),
    ("leather wallet", "wallet", "BIFL wallet - full grain leather", True),
    ("leather wallet", "wallet", "Wallet recommendations", False),
    ("leather wallet", "wallet", "Looking for a minimalist wallet, not leather", False),
    ("leather wallet", "wallet", "Faux leather wallet any good", False),
    ("merino wool socks", "socks", "Merino socks for hiking", True),
    ("merino wool socks", "socks", "Wool socks that last", False),
    ("wallet", "wallet", "Wallet recommendations", True),  # no wishes: every thread of the kind counts
])
def test_a_thread_is_about_the_wished_product_when_its_title_shows_each_wish(request_text, product_type, title, about):
    assert wishes.thread_about(wishes.request_wishes(request_text, product_type), title) is about


# --- With no matching pick but matching "Also worth a look" items, the wish line never says none is confirmed (E5b, 1
# Dec 2026: "bamboo bed sheets" and "wool overcoat" on the frozen library said none was confirmed, then showed
# confirmed items below) ---

NONE_PICKED = "None of the leather wallets we’ve read about so far has enough evidence to be a pick yet."


def test_the_wish_line_with_matching_items_but_no_pick_says_they_need_more_evidence():
    assert wishes.wish_note(wishes.request_wishes("leather wallet", "wallet"), "wallets", 0, {}, items=1) == NONE_PICKED
    assert wishes.wish_note(wishes.request_wishes("leather wallet", "wallet"), "wallets", 0, {}, items=0) == (
        "None of the wallets we’ve read about so far is confirmed as leather, so none is shown.")


def test_an_answer_with_only_matching_items_says_they_need_more_evidence():
    ranking, bodies = wallet_ranking({"Secrid wallet": 6, "Ridge wallet": 5, "Ashland leather wallet": 2})
    answer = write_answer(ranking, bodies, "wallet", request="leather wallet")
    assert answer.picks == [] and [item.name for item in answer.worth_a_look] == ["Ashland leather wallet"]
    assert answer.wish_note == NONE_PICKED
    assert answer.needs_more_threads
