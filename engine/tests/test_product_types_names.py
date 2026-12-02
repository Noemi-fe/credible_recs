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
from engine.query import FIRST_PRODUCT_TYPES, NAMES_ADDED_30_NOV, PRODUCT_TYPES, TITLE_WORDS, parse_query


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
    # Changed on purpose 2 Dec 2026 (M1c, the coordinator's call on M1b-kinds' report: Retin-A gets the health no by
    # name, test_module1_merge.py): ("retin a", "retinoid") was here.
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
    # the review of 1 Dec 2026 (findings 3, 14 and 16): names that are mostly something else
    ("webcam", "zoom camera"), ("headphone amp", "portable amp"),
    ("cot", "cradle"), ("scarf", "stole"), ("scarf", "muffler"), ("scarf", "cowl"), ("car seat cover", "seat cover"),
    ("car seat cover", "seat covers"), ("car floor mats", "floor mat"), ("car floor mats", "floor mats"),
    ("baby bath", "bath seat"), ("paper shredder", "shredder"), ("paper shredder", "shredders"), ("perfume", "edc"),
    ("vacuum cleaner", "vac"),
    ("dog harness", "chest harness"),
    # and Claude's second look at every name added on 30 Nov for a common other meaning (1 Dec 2026): a bookshop, a
    # car, a pram, a yarn, a sanitary liner, an ear infection, a verb, a drug, a desk, a jump starter, a fish tank's
    # chiller, a planter, a living room stove, a storage crate, a mouse mat, futsal shoes, dinner plates, a cable, an
    # oil roller, a serving dish, a jigsaw mat, a shower seat, a 3d printer's first layer, a frame size, an exhaust
    # part.
    # Changed on purpose 1 Dec 2026 (the second re-review, item 7, the coordinator's call: main's reading was right as
    # built): "beginner keyboard", "vent clip", "training pants", "sports camera", "cordless grinder" and "battery
    # grinder" are names again, with their look-alikes (test_a_name_back_with_its_look_alikes_finds_its_kind).
    ("knife sharpener", "waterstone"), ("moka pot", "mokka"), ("moka pot", "cafetera"), ("duvet", "doona"),
    ("sofa", "davenport"), ("jumper", "aran"), ("underwear", "panty"), ("underwear", "smalls"),
    ("swimwear", "swimmers"), ("swimwear", "bathers"), ("swimwear", "togs"), ("sneakers", "kicks"),
    ("punching bag", "speedball"), ("car wax", "carnauba"), ("car wax", "carnauba wax"), ("car wax", "paint wax"),
    ("car wax", "nano coating"), ("car seat", "car booster"),
    ("air conditioner", "cooling unit"), ("camping cookware", "outdoor pot"), ("camping stove", "multifuel stove"),
    ("camping stove", "multi fuel stove"), ("camping stove", "outdoor cooker"), ("camping stove", "outdoor stove"),
    ("dog crate", "folding crate"), ("game controller", "gaming pad"), ("slippers", "indoor shoes"),
    ("slippers", "indoor footwear"), ("weight plates", "standard plates"),
    ("dog lead", "long lead"), ("dog lead", "short lead"), ("dog lead", "double ended lead"),
    ("fountain pen", "roller ball"), ("pet bowl", "food dish"),
    ("play mat", "puzzle mat"), ("action camera", "sports cam"),
    ("camping chair", "portable seat"), ("camping chair", "sports chair"), ("base layer", "first layer"),
    ("balance bike", "boys bike"),
    ("balance bike", "girls bike"), ("balance bike", "16 inch bike"), ("perfume", "fragrance spray"),
    ("perfume", "scent spray"), ("perfume", "spray fragrance"), ("car floor mats", "car mat"),
    ("camping water filter", "pump filter"), ("camping water filter", "gravity filter"),
    ("camping water filter", "gravity water filter"), ("printer", "inkjet"), ("printer", "ink jet"),
    ("printer", "ink-jet"), ("printer", "copier"), ("printer", "photocopier"),
    # a dated console's name comes mostly with its games and controllers ("ps4 games" is a game, as "ps3" and "wii"
    # were)
    ("gaming console", "ps4"),
    # a kids' bike is any child's bicycle, so a child's age says which (the third re-review of 1 Dec 2026, item 14)
    ("balance bike", "kids bike"), ("balance bike", "kids bikes"), ("balance bike", "children's bike"),
    ("balance bike", "childrens bike"), ("balance bike", "kids bicycle"), ("balance bike", "childrens bicycle"),
    ("balance bike", "child bike"), ("balance bike", "kids cycle"), ("balance bike", "junior bike"),
])
def test_a_name_for_another_product_was_left_out(kind, name):
    assert name not in _names(_kind(kind))


def test_a_left_out_name_doesnt_take_over_a_longer_one():
    # "smart watch" stays the product asked for: "watch for running" isn't a name (see the module's note)
    assert routed("smart watch for running with gps") == ("ok", "smartwatch")
    assert routed("gym bags for women") == ("ok", "duffel bag")


@pytest.mark.parametrize("text, never", [
    # The review of 1 Dec 2026 (findings 3, 14 and 16), each as a reviewer typed it.
    ("best zoom camera for wildlife photography", "webcam"), ("travel zoom camera", "webcam"),
    ("portable amp for my guitar", "headphone amp"), ("keyboard for a beginner programmer", "digital piano"),
    ("a phone cradle for my desk", "cot"), ("greenhouse heater", "greenhouse"), ("car muffler", "scarf"),
    ("muffler for my exhaust", "scarf"), ("seat covers for my dining chairs", "car seat cover"),
    ("seat covers for my sofa", "car seat cover"), ("floor mats for my hallway", "car floor mats"),
    ("rubber floor mat for the gym", "car floor mats"), ("bath seat for my elderly mum", "baby bath"),
    ("cutting machine for tiles", "cutting machine"), ("hair cutting machine", "cutting machine"),
    ("tile cutting machine", "cutting machine"), ("metal cutting machine", "cutting machine"),
    ("garden shredder", "paper shredder"), ("edc pouch", "perfume"), ("edc kit", "perfume"), ("edc gear", "perfume"),
    ("edc keychain", "perfume"), ("best edc", "perfume"), ("window vac", "vacuum cleaner"),
    ("karcher window vac", "vacuum cleaner"), ("window vac for condensation", "vacuum cleaner"),
    ("pool vac", "vacuum cleaner"), ("gopro chest harness", "dog harness"),
    # and the look-alikes Claude found in the second look (1 Dec 2026)
    ("greenhouse staging", "greenhouse"), ("greenhouse shelving", "greenhouse"),
    ("greenhouse gas emissions", "greenhouse"), ("chimney cowl", "scarf"), ("car mat for my toddler", "car floor mats"),
    ("cricut vinyl", "cutting machine"), ("cricut supplies", "cutting machine"), ("window vacuum", "vacuum cleaner"),
    ("ps4 games", "gaming console"), ("lego display case", "lego set"), ("lego lights", "lego set"),
    ("inkjet cartridges", "printer"), ("copier paper", "printer"), ("wedding planner", "planner"),
    ("financial planner", "planner"), ("bmi calculator", "calculator"), ("calculator app", "calculator"),
    ("waterstones gift card", "knife sharpener"), ("vauxhall mokka roof bars", "moka pot"), ("cafetera", "moka pot"),
    ("aran yarn", "jumper"), ("swimmers ear drops", "swimwear"), ("football togs", "swimwear"),
    ("kicks for my baby", "sneakers"), ("speedball", "punching bag"), ("carnauba wax for furniture", "car wax"),
    ("cooling unit for my fish tank", "air conditioner"), ("outdoor pot for plants", "camping cookware"),
    ("multifuel stove for the living room", "camping stove"), ("outdoor cooker for the garden", "camping stove"),
    ("car booster for a flat battery", "car seat"), ("gaming pad for my mouse", "game controller"),
    ("indoor shoes for futsal", "slippers"), ("standard plates for dinner", "weight plates"),
    ("vent clip air freshener", "car phone mount"), ("long lead for my phone charger", "dog lead"),
    ("roller ball essential oil", "fountain pen"), ("training pants for the gym", "nappies"),
    ("food dish for a buffet", "pet bowl"), ("puzzle mat for jigsaws", "play mat"),
    ("sports camera for football photography", "action camera"), ("portable seat for the shower", "camping chair"),
    ("first layer adhesion 3d printer", "base layer"), ("paint wax for chalk painted furniture", "car wax"),
    ("nano coating for my phone screen", "car wax"),
])
def test_a_name_that_is_mostly_something_else_finds_no_kind_of_its_own(text, never):
    assert routed(text)[1] != never


@pytest.mark.parametrize("text, kind", [
    ("someone stole my phone so i need a new one", "phone"), ("they stole my bike, need a new one", "bicycle"),
    ("cowl neck jumper", "jumper"), ("silk stole for a wedding", "scarf"), ("greenhouse heater", "space heater"),
    ("zoom webcam for my laptop", "webcam"), ("portable headphone amp for my iems", "headphone amp"),
    ("beginner piano keyboard", "digital piano"), ("baby cradle", "cot"),
    ("car mats for a tesla model 3", "car floor mats"),
    ("baby bath seat", "baby bath"), ("cross cut shredder for home", "paper shredder"),
    ("stick vac for pet hair", "vacuum cleaner"), ("chest harness for my dog", "dog harness"),
    # Changed on purpose 2 Dec 2026 (M1c, the coordinator's call on M1b-safety's report: a GoPro chest harness is the
    # harness, a kind of its own, never an action camera; its names left action camera's). Was: "action camera".
    ("gopro chest harness", "gopro chest harness"), ("cricut or silhouette", "cutting machine"),
    ("cutting machine for vinyl stickers", "cutting machine"),
])
def test_a_lengthened_name_still_finds_its_kind(text, kind):
    assert routed(text) == ("ok", kind)


# The second re-review of 1 Dec 2026 (item 7, the coordinator's call): names the fix round had left out, whose reading
# on main was right as built, are back, each as a reviewer typed it, and "robot vac" is new.
@pytest.mark.parametrize("text, kind", [
    ("training pants for my toddler", "nappies"), ("potty training pants", "nappies"),
    ("a cordless grinder for my garage", "angle grinder"), ("a battery grinder for my dewalt", "angle grinder"),
    ("a beginner keyboard for my daughter who wants piano lessons", "digital piano"),
    ("a phone vent clip for my car", "car phone mount"), ("sports camera", "action camera"),
    ("robot vac", "robot vacuum"), ("robot vac for pet hair", "robot vacuum"), ("robot vac and mop", "robot vacuum"),
    # and their look-alikes: a gym's or a runner's training pants are trousers
    ("training pants for the gym", "trousers"), ("gym training pants", "trousers"),
    ("running training pants", "trousers"), ("training pants for running", "trousers"),
    ("mens training pants", "trousers"), ("women's training pants", "trousers"),
])
def test_a_name_back_with_its_look_alikes_finds_its_kind(text, kind):
    assert routed(text) == ("ok", kind)


@pytest.mark.parametrize("text, never", [
    ("vent clip air freshener", "car phone mount"), ("air freshener vent clip", "car phone mount"),
    ("vent clip air fresheners for my car", "car phone mount"),
    ("a vent clip for my car air freshener", "car phone mount"),
])
def test_an_air_fresheners_vent_clip_is_no_phone_mount(text, never):
    assert routed(text)[1] != never


# A name that only says what a product is like, beside a word a product of another kind shares ("cordless grinder",
# "beginner keyboard", "sports camera"), is found only as written, and a name the request makes the other way round
# inside it wins ("a cordless grinder for coffee" is a coffee grinder).
@pytest.mark.parametrize("text, kind", [
    ("a cordless grinder for coffee", "coffee grinder"), ("a cordless grinder for spices", "spice grinder"),
    ("a battery grinder for salt and pepper", "pepper grinder"),
    ("a battery grinder for coffee beans", "coffee grinder"),
    ("keyboard for a beginner programmer", "keyboard"),
    ("camera for sports photography", "camera"), ("a camera for sports", "camera"),
    ("sports camera for football photography", "camera"), ("action camera for underwater photography", "action camera"),
    ("gopro for underwater photography", "action camera"), ("beginner keyboard for programming", "keyboard"),
    ("a beginner keyboard for typing", "keyboard"), ("beginner keyboard for my laptop", "keyboard"),
    ("beginner keyboard for kids", "digital piano"),
])
def test_a_name_that_only_says_what_a_product_is_like_gives_way(text, kind):
    assert routed(text) == ("ok", kind)


@pytest.mark.parametrize("kind, word", [
    ("car seat cover", "seat cover"), ("car seat cover", "seat covers"), ("dog car seat cover", "seat cover"),
    ("car floor mats", "floor mats"), ("baby bath", "bath seat"), ("cutting machine", "cutting machine"),
    ("paper shredder", "shredder"),
])
def test_a_title_word_that_is_mostly_something_else_was_left_out(kind, word):
    # The reader and the grouping find a kind's threads by these words, in communities as broad as BuyItForLife.
    assert word not in TITLE_WORDS[kind]
