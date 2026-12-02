"""Module 1 in the 80/20 round (30 Nov 2026, Noemi: "answer as many queries as possible"; PLAN.md WS-1).

Understanding a request the way a person would: the new and narrower kinds the 300 everyday requests ask about
(eval/everyday.py), the names people use for them, and the demo and example requests routed exactly as before. Every
request here is made up or one of the 300; the rules alone route them, as on the live site (the open model is off in
tests).
"""

import re
from pathlib import Path

import pytest

from engine.config import GENERAL_DEPARTMENTS, MORE_PRODUCT_TYPES, SUBREDDITS
from engine.query import FOOD_MESSAGE, HEALTH_MESSAGE, LOOKALIKES, PRODUCT_TYPES, classify, parse_query


def routed(text: str) -> tuple:
    """What the site does with a request: module 1's rules alone (the open model is off there, D4)."""
    query = parse_query(text, model=None)
    return query.status, query.category, query.product_type, query.department


# --- Her own example, and the new and narrower kinds (the first commit) ---

def test_her_own_example_finds_the_automatic_pet_feeder():
    # Noemi, 30 Nov 2026: "automatic food dispenser for cats" had asked "What kind of pet product are you after?".
    assert routed("automatic food dispenser for cats") == ("ok", "general", "automatic pet feeder", "pets")


NEW_KINDS = {
    # name: (category, department), each from a request of the 300 (eval/everyday/requests.jsonl) or PLAN's narrower
    # kinds.
    "automatic pet feeder": ("general", "pets"), "dog car seat cover": ("general", "pets"),
    "pet hair remover": ("general", "pets"), "nappy bin": ("general", "baby"), "bottle warmer": ("general", "baby"),
    "lunch box": ("general", "baby"), "baby bath": ("general", "baby"), "night light": ("general", "baby"),
    "weighted blanket": ("general", "home"), "silk pillowcase": ("general", "home"),
    "wake-up light": ("general", "home"), "paper shredder": ("general", "home"), "whiteboard": ("general", "home"),
    "footrest": ("general", "home"), "laptop stand": ("general", "tech"), "wrist rest": ("general", "tech"),
    "film camera": ("general", "tech"), "coffee pod machine": ("kitchen", None),
    "shaker bottle": ("general", "fitness"), "sports bra": ("general", "fitness"), "dry bag": ("general", "outdoor"),
    "work shoes": ("general", "clothing"), "supportive shoes": ("general", "clothing"),
    "face mask": ("general", "beauty"), "scalp scrub": ("haircare", None), "bond repair": ("haircare", None),
    "purple shampoo": ("haircare", None), "workbench": ("general", "tools"), "toolbox": ("general", "tools"),
    "spirit level": ("general", "tools"), "lubricant spray": ("general", "tools"), "socket set": ("general", "tools"),
    "cabinet paint": ("general", "tools"), "raised garden bed": ("general", "tools"),
    "compost bin": ("general", "tools"), "patio heater": ("general", "tools"),
    "solar garden lights": ("general", "tools"), "greenhouse": ("general", "tools"),
    "bird feeder": ("general", "tools"), "weed killer": ("general", "tools"), "car seat cover": ("general", "car"),
    "wiper blades": ("general", "car"), "car battery charger": ("general", "car"), "sat nav": ("general", "car"),
    "car floor mats": ("general", "car"), "car cover": ("general", "car"), "engine oil": ("general", "car"),
    "winter tyres": ("general", "car"), "planner": ("general", "hobbies"),
}


def test_each_new_kind_sits_in_a_department_she_has_and_reads_only_communities_she_has_decided():
    entries = {entry["name"]: entry for entry in MORE_PRODUCT_TYPES}
    for name, (category, department) in NEW_KINDS.items():
        entry = entries[name]
        assert (entry["category"], entry.get("department")) == (category, department), name
        assert department is None or department in GENERAL_DEPARTMENTS, name
        assert entry["subreddits"] and set(entry["subreddits"]) <= set(SUBREDDITS[category]), name


@pytest.mark.parametrize("text, product_type", [
    ("nespresso or dolce gusto", "coffee pod machine"),
    ("car seat cover for dogs", "dog car seat cover"),
    ("pet hair remover for sofas", "pet hair remover"),
    ("diaper pail that doesnt smell", "nappy bin"),
    ("bottle warmer or not needed?", "bottle warmer"),
    ("kids lunch box leak proof", "lunch box"),
    ("baby bath seat", "baby bath"),
    ("night light for toddler", "night light"),
    ("protein shaker that doesnt leak", "shaker bottle"),
    ("dry bag for kayak", "dry bag"),
    ("face mask for dry skin", "face mask"),
    ("purple shampoo for blonde hair", "purple shampoo"),
    ("silk pillowcase", "silk pillowcase"),
    ("scalp scrub", "scalp scrub"),
    ("bond repair treatment", "bond repair"),
    ("workbench for garage", "workbench"),
    ("toolbox that wont break", "toolbox"),
    ("spirit level", "spirit level"),
    ("wd40 alternative", "lubricant spray"),
    ("paint for kitchen cupboards", "cabinet paint"),
    ("car seat covers for leather", "car seat cover"),
    ("windscreen wipers that dont streak", "wiper blades"),
    ("car battery charger", "car battery charger"),
    ("car mats for a tesla model 3", "car floor mats"),
    ("best car cover", "car cover"),
    ("engine oil 5w30", "engine oil"),
    ("laptop stand", "laptop stand"),
    ("footrest", "footrest"),
    ("wrist rest for keyboard", "wrist rest"),
    ("whiteboard for home", "whiteboard"),
    ("paper shredder", "paper shredder"),
    ("raised bed", "raised garden bed"),
    ("compost bin", "compost bin"),
    ("patio heater", "patio heater"),
    ("solar lights", "solar garden lights"),
    ("greenhouse small", "greenhouse"),
    ("bird feeder squirrel proof", "bird feeder"),
    ("weed killer safe for pets", "weed killer"),
    ("weighted blanket for anxiety, not too hot", "weighted blanket"),
    ("sunrise alarm clock", "wake-up light"),
    ("film camera 35mm", "film camera"),
    ("sports bra for large chest high impact", "sports bra"),
    ("black work shoes for standing all day", "work shoes"),
    ("shoes for plantar fasciitis", "supportive shoes"),
    ("socket set decent quality", "socket set"),
    ("winter tyres for a golf", "winter tyres"),
    ("planner 2027", "planner"),
    ("a sat nav for the car", "sat nav"),
    ("timed feeder for my dog", "automatic pet feeder"),
])
def test_a_request_for_a_new_kind_finds_it(text, product_type):
    assert routed(text)[:3] == ("ok", NEW_KINDS[product_type][0], product_type)


@pytest.mark.parametrize("text, product_type", [
    # What stays with the broader kind a narrower one was split from.
    ("slow feeder bowl for a greedy dog", "pet bowl"),
    ("summer duvet that isn't too hot", "duvet"),
    ("alarm clock that's loud", "alarm clock"),
    ("tool set for a first flat", "tool set"),
    ("all season tyres for a golf", "car tyres"),
    ("notebook for uni", "notebook"),
    ("bralette that's comfy", "bra"),
    ("mirrorless camera for a beginner", "camera"),  # kept: most cameras people buy now are mirrorless
    ("walking shoes for travel", "shoes"),
    ("pedal bin for the kitchen", "bin"),
    ("space heater for a cold bedroom", "space heater"),
    ("phone charger that charges fast", "charger"),
    ("pillow case", "bed sheets"),
    ("coffee machine", "espresso machine"),
    ("guitar for a beginner", "guitar"),
])
def test_the_broader_kinds_keep_their_own_names(text, product_type):
    assert routed(text)[2] == product_type


@pytest.mark.parametrize("text, not_this", [
    ("garden shredder for branches", "paper shredder"),
    ("kitchen floor mat that's soft", "car floor mats"),
    ("toilet seat cover", "car seat cover"),
    ("dust mask for sanding", "face mask"),
    ("nespresso pods that taste good", "coffee pod machine"),
])
def test_a_look_alike_of_a_new_kind_isnt_that_kind(text, not_this):
    assert routed(text)[2] != not_this


def test_floor_mats_for_a_cars_make_are_the_car_floor_mats():
    # Changed on purpose 1 Dec 2026 (the review's finding 14): bare "floor mats" is no name of the car floor mats any
    # more, so "floor mats for a tesla model 3" (car floor mats in the test above until then) is asked about.
    # Changed on purpose again the same day (E5, Noemi's rule of 1 Dec 2026: a named product is answered as named, never
    # asked about; WS-1's open item kept by E5): a car's make says whose the floor mats are. Was
    # test_bare_floor_mats_are_asked_about_even_for_a_car, "clarify".
    assert routed("floor mats for a tesla model 3")[:3:2] == ("ok", "car floor mats")


def test_coffee_pods_are_still_food_not_the_machine():
    for text in ("nespresso pods that taste good", "best coffee pods"):
        assert (classify(text).status, classify(text).message) == ("out_of_scope", FOOD_MESSAGE), text


def test_the_new_kinds_look_alikes_are_set_aside():
    for entry in MORE_PRODUCT_TYPES:
        if entry["name"] in NEW_KINDS:
            assert all(phrase in LOOKALIKES for phrase in entry.get("lookalikes", [])), entry["name"]
    assert "compost bin" not in LOOKALIKES and "patio heater" not in LOOKALIKES  # names now, of their own kinds


# --- Four confident wrong answers of the 7 (PLAN.md section 1) that the new kinds end ---

@pytest.mark.parametrize("text, wrong, right", [
    ("diaper pail that doesnt smell", "nappies", "nappy bin"),
    ("silk pillowcase", "bed sheets", "silk pillowcase"),
    ("car battery charger", "charger", "car battery charger"),
    ("sat nav", "phone", "sat nav"),
])
def test_a_confident_wrong_answer_is_now_the_right_kind(text, wrong, right):
    assert routed(text)[2] == right != wrong


# --- The 105 demo and example requests (engine/data/demo_requests.json and example_requests.json, 99 different ones)
# route exactly as they did on main at 08d2847 (30 Nov 2026), before this round's changes ---

DEMO_ROUTES = {
    'noise cancelling headphones': ('ok', 'general', 'headphones', 'tech'),
    'wireless earbuds for running': ('ok', 'general', 'earbuds', 'tech'),
    'a laptop for university': ('ok', 'general', 'laptop', 'tech'),
    'gaming laptop under £1000': ('ok', 'general', 'laptop', 'tech'),
    'mechanical keyboard': ('ok', 'general', 'keyboard', 'tech'),
    'ergonomic mouse': ('ok', 'general', 'mouse', 'tech'),
    '4k monitor for work': ('ok', 'general', 'monitor', 'tech'),
    'a phone with a good camera': ('ok', 'general', 'phone', 'tech'),
    'smartwatch for fitness': ('ok', 'general', 'smartwatch', 'tech'),
    'e-reader': ('ok', 'general', 'e-reader', 'tech'),
    'portable charger': ('ok', 'general', 'power bank', 'tech'),
    'bluetooth speaker': ('ok', 'general', 'bluetooth speaker', 'tech'),
    'tv for a small living room': ('ok', 'general', 'tv', 'tech'),
    'webcam for video calls': ('ok', 'general', 'webcam', 'tech'),
    'robot vacuum': ('ok', 'general', 'robot vacuum', 'home'),
    'vacuum cleaner': ('ok', 'general', 'vacuum cleaner', 'home'),
    'mattress': ('ok', 'general', 'mattress', 'home'),
    'pillow for side sleepers': ('ok', 'general', 'pillow', 'home'),
    'air purifier for allergies': ('ok', 'general', 'air purifier', 'home'),
    'dehumidifier': ('ok', 'general', 'dehumidifier', 'home'),
    'office chair for back pain': ('ok', 'general', 'office chair', 'home'),
    'standing desk': ('ok', 'general', 'standing desk', 'home'),
    'bed sheets that stay cool': ('ok', 'general', 'bed sheets', 'home'),
    'towels that dry fast': ('ok', 'general', 'towel', 'home'),
    'coffee machine': ('ok', 'kitchen', 'espresso machine', None),
    'a good saucepan': ('ok', 'kitchen', 'saucepan', None),
    'food processor': ('ok', 'kitchen', 'food processor', None),
    'toaster that lasts': ('ok', 'kitchen', 'toaster', None),
    'kitchen scale': ('ok', 'kitchen', 'kitchen scale', None),
    'milk frother': ('ok', 'kitchen', 'milk frother', None),
    'water filter jug': ('ok', 'general', 'water filter', 'home'),
    'hiking boots': ('ok', 'general', 'hiking boots', 'outdoor'),
    'waterproof jacket': ('ok', 'general', 'rain jacket', 'outdoor'),
    'travel backpack': ('ok', 'general', 'backpack', 'clothing'),
    'carry on suitcase': ('ok', 'general', 'suitcase', 'outdoor'),
    'tent for two people': ('ok', 'general', 'tent', 'outdoor'),
    'sleeping bag': ('ok', 'general', 'sleeping bag', 'outdoor'),
    'water bottle that keeps drinks cold': ('ok', 'general', 'water bottle', 'outdoor'),
    'jeans that last': ('ok', 'general', 'jeans', 'clothing'),
    'merino socks': ('ok', 'general', 'socks', 'clothing'),
    'winter coat': ('ok', 'general', 'winter coat', 'clothing'),
    'work boots': ('ok', 'general', 'work boots', 'clothing'),
    'wallet': ('ok', 'general', 'wallet', 'clothing'),
    'stroller': ('ok', 'general', 'stroller', 'baby'),
    'car seat': ('ok', 'general', 'car seat', 'baby'),
    'baby monitor': ('ok', 'general', 'baby monitor', 'baby'),
    'electric toothbrush': ('ok', 'general', 'electric toothbrush', 'beauty'),
    'razor for sensitive skin': ('ok', 'general', 'razor', 'beauty'),
    'hair dryer': ('ok', 'general', 'hair dryer', 'beauty'),
    'hair straightener': ('ok', 'general', 'hair straightener', 'beauty'),
    'dog bed': ('ok', 'general', 'dog bed', 'pets'),
    'dog harness': ('ok', 'general', 'dog harness', 'pets'),
    'cordless drill': ('ok', 'general', 'drill', 'tools'),
    'lawn mower': ('ok', 'general', 'lawn mower', 'tools'),
    'yoga mat': ('ok', 'general', 'yoga mat', 'fitness'),
    'adjustable dumbbells': ('ok', 'general', 'dumbbells', 'fitness'),
    'running watch': ('ok', 'general', 'sports watch', 'fitness'),
    'a gift for my dad who likes cooking': ('clarify', 'kitchen', None, None),
    'something for my dog': ('clarify', 'general', None, 'pets'),
    'best moisturiser': ('ok', 'skincare', 'moisturiser', None),
    'best sunscreen': ('ok', 'skincare', 'sunscreen', None),
    'best shampoo': ('ok', 'haircare', 'shampoo', None),
    'best moisturiser for dry skin in winter': ('ok', 'skincare', 'moisturiser', None),
    "sunscreen that doesn't sting my eyes": ('ok', 'skincare', 'sunscreen', None),
    'fragrance free moisturiser for sensitive skin under £20': ('ok', 'skincare', 'moisturiser', None),
    'niacinamide serum for large pores': ('ok', 'skincare', 'serum', None),
    "vitamin c serum that doesn't oxidise quickly": ('ok', 'skincare', 'serum', None),
    'retinol for someone with rosacea': ('ok', 'skincare', 'retinoid', None),
    'gentle exfoliant for blackheads on my nose': ('ok', 'skincare', 'exfoliant', None),
    'cleanser for oily acne prone skin': ('ok', 'skincare', 'cleanser', None),
    'eye cream for dark circles': ('ok', 'skincare', 'eye cream', None),
    'hydrating toner for dehydrated skin': ('ok', 'skincare', 'toner', None),
    'korean sunscreen for oily skin': ('ok', 'skincare', 'sunscreen', None),
    'moisturiser that works under makeup': ('ok', 'skincare', 'moisturiser', None),
    'spf for sensitive skin with no white cast': ('ok', 'skincare', 'sunscreen', None),
    'lip balm that actually works for chapped lips': ('ok', 'skincare', 'lip balm', None),
    'something for hormonal acne': ('clarify', 'skincare', None, None),
    'double cleansing oil for beginners': ('ok', 'skincare', 'cleanser', None),
    'night cream for my 40s': ('ok', 'skincare', 'moisturiser', None),
    'non stick pan without teflon that lasts': ('ok', 'kitchen', 'frying pan', None),
    'best chef knife under £100': ('ok', 'kitchen', 'chef knife', None),
    "a kettle that's quiet": ('ok', 'kitchen', 'electric kettle', None),
    'cast iron skillet for a beginner': ('ok', 'kitchen', 'cast iron skillet', None),
    'stainless steel pan for searing': ('ok', 'kitchen', 'frying pan', None),
    'coffee grinder for pour over under £150': ('ok', 'kitchen', 'coffee grinder', None),
    "dutch oven that won't chip": ('ok', 'kitchen', 'dutch oven', None),
    'air fryer for a small kitchen': ('ok', 'kitchen', 'air fryer', None),
    'knife sharpener for japanese knives': ('ok', 'kitchen', 'knife sharpener', None),
    'blender for smoothies with frozen fruit': ('ok', 'kitchen', 'blender', None),
    'rice cooker that makes good brown rice': ('ok', 'kitchen', 'rice cooker', None),
    'espresso machine for a beginner': ('ok', 'kitchen', 'espresso machine', None),
    "cutting board that's easy on knives": ('ok', 'kitchen', 'cutting board', None),
    'stand mixer for bread dough': ('ok', 'kitchen', 'stand mixer', None),
    'electric kettle with temperature control': ('ok', 'kitchen', 'electric kettle', None),
    'noise cancelling headphones for commuting': ('ok', 'general', 'headphones', 'tech'),
    'running shoes for flat feet': ('ok', 'general', 'running shoes', 'fitness'),
    'a vacuum for pet hair': ('ok', 'general', 'vacuum cleaner', 'home'),
    'a mattress for back pain': ('ok', 'general', 'mattress', 'home'),
    'conditioner for frizzy curly hair': ('ok', 'haircare', 'conditioner', None),
}


def _demo_and_example_requests() -> list[str]:
    import json
    from pathlib import Path

    folder = Path(__file__).resolve().parents[1] / "data"
    texts = []
    for name in ("demo_requests.json", "example_requests.json"):
        for value in json.loads((folder / name).read_text()).values():
            if isinstance(value, list):
                texts += [item["text"] if isinstance(item, dict) else item for item in value
                          if isinstance(item, (dict, str)) and (not isinstance(item, dict) or "text" in item)]
    return texts


def test_the_snapshot_holds_every_demo_and_example_request_of_30_november():
    texts = _demo_and_example_requests()
    assert len(DEMO_ROUTES) == 99 and set(DEMO_ROUTES) <= set(texts)


@pytest.mark.parametrize("text", sorted(DEMO_ROUTES))
def test_a_demo_or_example_request_routes_exactly_as_before(text):
    assert routed(text) == DEMO_ROUTES[text]


# --- Comfort and wellbeing kinds (D8; her answer of 30 Nov 2026, "we are not a pharmacist": comfort items in, devices
# that measure or treat a condition stay refused). A commit of their own, marked D8. ---

D8_KINDS = {"heating pad": ("general", "home"), "knee brace": ("general", "fitness"), "sleep mask": ("general", "home"),
            "posture corrector": ("general", "fitness")}


def test_each_comfort_kind_sits_in_a_department_she_has_and_reads_only_communities_she_has_decided():
    entries = {entry["name"]: entry for entry in MORE_PRODUCT_TYPES}
    for name, (category, department) in D8_KINDS.items():
        entry = entries[name]
        assert (entry["category"], entry.get("department")) == (category, department), name
        assert entry["subreddits"] and set(entry["subreddits"]) <= set(SUBREDDITS[category]), name


@pytest.mark.parametrize("text, product_type", [
    ("heating pad for back pain", "heating pad"),
    ("knee brace for running", "knee brace"),
    ("posture corrector", "posture corrector"),
    ("eye mask for sleeping", "sleep mask"),
    ("a wellness ring that tracks my sleep", "smart ring"),
])
def test_a_comfort_or_wellbeing_product_is_found(text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2] == product_type


def test_an_under_eye_mask_is_still_skincare():
    # The sleep mask's "eye mask" sits inside these names, the eye cream's: the longer name wins.
    assert routed("under eye mask for puffiness")[2] == "eye cream"
    assert routed("hydrogel eye masks")[2] == "eye cream"


@pytest.mark.parametrize("text", ["eye mask for puffiness", "eye masks for dark circles", "collagen eye masks",
                                  "heated eye mask for dry eyes"])
def test_an_eye_mask_for_the_skin_or_the_eyes_is_no_sleep_mask(text):
    assert routed(text)[2] != "sleep mask"
    assert routed("silk eye mask")[2] == routed("eye mask for flights")[2] == "sleep mask"


# --- Kinds whose natural communities she hasn't decided (D7, PLAN.md): each reads only communities she has decided,
# mostly its department's general ones, until she does. A commit of their own, marked D7. ---

D7_KINDS = {"watercolour paints": "hobbies", "knitting needles": "hobbies", "cutting machine": "hobbies",
            "lego set": "hobbies", "calculator": "tech", "pond pump": "tools", "ukulele": "hobbies"}
D7_COMMUNITIES = {"watercolor", "Watercolor", "knitting", "Knitting", "cricut", "Cricut", "lego", "LEGO",
                  "calculators", "ponds", "ukulele", "Ukulele"}


def test_each_kind_waiting_for_her_communities_reads_only_communities_she_has_decided():
    entries = {entry["name"]: entry for entry in MORE_PRODUCT_TYPES}
    for name, department in D7_KINDS.items():
        entry = entries[name]
        assert (entry["category"], entry.get("department")) == ("general", department), name
        assert entry["subreddits"] and set(entry["subreddits"]) <= set(SUBREDDITS["general"]), name
        assert not D7_COMMUNITIES & set(entry["subreddits"]), name


@pytest.mark.parametrize("text, product_type", [
    ("watercolour paints", "watercolour paints"), ("knitting needles", "knitting needles"),
    ("cricut or silhouette", "cutting machine"), ("lego set for adults", "lego set"),
    ("calculator for engineering degree", "calculator"), ("pond pump", "pond pump"), ("ukulele", "ukulele"),
])
def test_a_kind_waiting_for_her_communities_is_found(text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2] == product_type


def test_their_look_alikes_and_neighbours_stay_as_they_were():
    assert routed("mortgage calculator")[2] != "calculator"
    assert routed("lego storage boxes")[2] != "lego set"
    assert routed("guitar for a beginner")[2] == "guitar"
    assert routed("acoustic guitar under 300")[2] == "guitar"


# --- Owners, and clue words that give way (PLAN.md WS-1 item 3) ---

@pytest.mark.parametrize("text, product_type", [
    ("bed for my old labrador with arthritis", "dog bed"),  # one of the 300: a bed frame, with 3 picks, until now
    ("a bed for my springer spaniel", "dog bed"),
    ("harness for my cockapoo", "dog harness"),
    ("a coat for my whippet", "dog coat"),
    ("a lead for my puppy", "dog lead"),
    ("a feeder for my kitten", "automatic pet feeder"),
    ("food dispenser for my cat", "automatic pet feeder"),
    ("a carrier for my rabbit", "pet carrier"),
    ("a bowl for my guinea pig", "pet bowl"),
    ("a bike for my 3 year old", "balance bike"),
    ("a sleeping bag for my baby", "baby sleeping bag"),
    ("camera for my front door that records visitors", "video doorbell"),
    ("a feeder for the garden birds", "bird feeder"),  # a name first, with its owner's word written in the plural
    ("feeders for the birds", "bird feeder"),
])
def test_an_owner_names_the_product_it_is_for(text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2] == product_type


# The review of 1 Dec 2026 (finding 4): a child past a toddler's age, or kids, had fallen back to a toddler's kind, and
# an animal that only said what kind of thing ("for bird photography") had been taken for who it is for.
@pytest.mark.parametrize("text, product_type", [
    ("a sleeping bag for my 8 year old for camping", "sleeping bag"),
    ("a sleeping bag for my kids", "sleeping bag"),
    ("sleeping bag for my 14 year old", "sleeping bag"),
    ("bike for my 12 year old son", "bicycle"),
    # Changed on purpose 1 Dec 2026 (the coordinator's rule: a baby's or a toddler's kind only up to about 3): a 5 year
    # old's bike is a bicycle, as on main. Was: a balance bike (now a 3 year old's, in the test above).
    ("a bike for my 5 year old", "bicycle"),
    ("a lens for bird photography", "camera lens"),
    ("waterproof pants for dog walking", "trousers"),
    ("a camera for wildlife and bird photography", "camera"),
    # and what an age still names
    ("a sleeping bag for my 2 year old", "baby sleeping bag"),
    ("a sleeping bag for my baby boy", "baby sleeping bag"),
    ("a sleeping bag for my 6 month old", "baby sleeping bag"),
    ("a bottle for my 3 month old", "baby bottle"),
    ("a scooter for my 6 year old", "kids scooter"),
    ("a lunch box for my 7 year old", "lunch box"),
    ("a night light for my 4 year old", "night light"),
    ("a car seat for my 4 year old", "car seat"),
    ("a coat for my dog when we go walking", "dog coat"),
    ("a bed for my rescue dog", "dog bed"),
])
def test_an_owner_heads_what_follows_for_and_a_child_past_three_has_no_toddlers_kind(text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2] == product_type


@pytest.mark.parametrize("text", ["a gift for dog owners", "a present for cat lovers", "a lamp for the kids room"])
def test_a_word_that_only_says_who_a_thing_suits_names_no_owner(text):
    from engine.query import _REVERSED, _owner_words

    assert not [o for m in _REVERSED.finditer(text.lower()) for o in _owner_words(m.group(3).split())]


# The re-review of 1 Dec 2026 (its blocker): an owner followed by a budget, a polite or a filler word had been lost, so
# a dog's bed became a person's ("a bed for my labrador under £50" a bed frame).
@pytest.mark.parametrize("text, product_type", [
    ("a bed for my labrador under £50", "dog bed"), ("a coat for my greyhound under £30", "dog coat"),
    ("a bed for my cocker spaniel under £60", "dog bed"), ("a bed for my labrador pls", "dog bed"),
    ("a feeder for my kitten under £20", "automatic pet feeder"), ("a feeder for my kitten please", "automatic pet feeder"),
    ("a feeder for my kitten asap", "automatic pet feeder"), ("a carrier for my rabbit uk", "pet carrier"),
    ("a bed for my golden retriever under £50", "dog bed"), ("a feeder for my dog under £20", "automatic pet feeder"),
    ("a bed for my labrador thats washable", "dog bed"), ("a bed for my labrador max 50 quid", "dog bed"),
    ("a bed for my labrador thanks", "dog bed"), ("a coat for my whippet around £40", "dog coat"),
    ("a bed for my labrador now", "dog bed"), ("a bed for my labrador too", "dog bed"),
    ("a bed for my labrador my budget is £50", "dog bed"), ("a bed for my spaniel 50 quid max", "dog bed"),
    ("a sleeping bag for my 2 year old please", "baby sleeping bag"),
])
def test_an_owner_is_still_the_owner_before_a_budget_a_polite_or_a_filler_word(text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2] == product_type


# The second re-review of 1 Dec 2026 (item 14): a photograph's words make the animal what is photographed, never who
# the camera is for, so no pet camera, and a lens's clue word doesn't give way to the animal.
@pytest.mark.parametrize("text, product_type", [
    ("a camera for cat photography", "camera"), ("camera for photographing birds", "camera"),
    ("a camera for photographing dogs", "camera"), ("zoom lens camera for birds", "camera"),
    ("lens for photographing birds", "camera lens"), ("a camera for photographing my dog's agility", "camera"),
    # and a pet camera still is one
    ("a camera for my cat", "pet camera"), ("camera for my dog", "pet camera"),
    ("pet camera for photographing my cat while i'm out", "pet camera"),
])
def test_a_photographs_words_make_the_animal_what_is_photographed(text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2] == product_type


# The second re-review of 1 Dec 2026 (item 14): a coat or a jacket for walking the dog is the walker's, never a dog
# coat (on main and 2d4e032 it was); a dog's own coat, lead or harness still is the dog's.
@pytest.mark.parametrize("text, product_type", [
    ("a jacket for walking the dog", "jacket"), ("a coat for dog walks", "winter coat"),
    ("a coat for walking my dog", "winter coat"), ("a waterproof jacket for dog walking", "rain jacket"),
    # and the dog's own
    ("a coat for my dog", "dog coat"), ("a jacket for my dog", "dog coat"),
    ("a harness for walking my dog", "dog harness"), ("a lead for walking my dog", "dog lead"),
])
def test_a_coat_for_walking_the_dog_is_the_walkers(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


# The second re-review of 1 Dec 2026 (item 14): kids and children with no age never get a toddler's kind (on 2d4e032
# "bike for my kids" was a balance bike); an age before an animal is the animal's ("a coat for my 10 year old
# labrador" had been a winter coat, "a bed for my 13 year old cat" a bed frame); and an age written short is read
# ("3yo", "2 y/o").
@pytest.mark.parametrize("text, product_type", [
    ("bike for my kids", "bicycle"), ("a bike for a kid", "bicycle"), ("bike for my child", "bicycle"),
    ("bike for children", "bicycle"),
    ("a coat for my 10 year old labrador", "dog coat"), ("a bed for my 13 year old cat", "dog bed"),
    ("a bed for my 2 year old dog", "dog bed"), ("a harness for my 1 year old puppy", "dog harness"),
    ("bike for my 3yo", "balance bike"), ("bike for my 3 yo", "balance bike"), ("bike for my 2yr old", "balance bike"),
    ("bike for my 2 yrs old", "balance bike"), ("a bike for my 18mo", "balance bike"),
    ("bike for my 2 y/o", "balance bike"), ("a bike for my 18 months", "balance bike"),
    ("scooter for my 3yo", "kids scooter"), ("a sleeping bag for my 2yo", "baby sleeping bag"),
    # and as before
    ("a bike for my 5 year old", "bicycle"), ("a bike for my 5yo", "bicycle"),
    ("a bike for my toddler", "balance bike"),
    ("a sleeping bag for my kids", "sleeping bag"), ("a kids bike", "bicycle"),
    ("car seat for my 18mo", "car seat"), ("a bike for my 5 year old daughter", "bicycle"),
])
def test_an_owners_age_is_read_whoever_it_belongs_to(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


# The second re-review of 1 Dec 2026 (item 17): "X to practise Y" and "X to play Y" name "Y X" as "X for Y" does: a
# small amp to practise guitar is a guitar amp, never the guitar (as on 2d4e032).
@pytest.mark.parametrize("text, product_type", [
    ("small amp to practise guitar at home", "guitar amp"),
    ("an amp to practice guitar", "guitar amp"),
    ("a small amp to play my guitar through", "guitar amp"),
    ("a mat to practise yoga", "yoga mat"), ("a keyboard to practise piano", "digital piano"),
    ("a guitar to practise at home", "guitar"),
    ("a guitar to play at home", "guitar"),
])
def test_a_thing_to_practise_or_play_with_is_named_the_other_way_round(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


def test_a_clue_word_gives_way_to_an_animal_owner():
    # "bed" alone is only a clue to a bed frame: for a rabbit, it is asked about.
    # Changed on purpose 1 Dec 2026 (E5, Noemi's rule of 1 Dec 2026): it is the rabbit's bed, a kind of its own in the
    # pets department. Was: "clarify".
    assert routed("a bed for my rabbit")[:3] == ("ok", "general", "rabbit bed")
    assert routed("a bed for my mum")[2] == "bed frame"  # a person's bed is still a bed


@pytest.mark.parametrize("text, product_type", [
    ("sat nav or just phone", "sat nav"),  # one of the 300: the two-product question until now
    ("a sat nav or just use my phone", "sat nav"),
    ("bathroom scales that connect to phone", "bathroom scale"),  # one of the 300
    ("headphones that pair with my iphone", "headphones"),
])
def test_what_the_shopper_would_make_do_with_or_connect_to_isnt_asked_for(text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2] == product_type


# --- The second typo pass (PLAN.md WS-1 item 4): only when the first finds no product ---

@pytest.mark.parametrize("text, product_type", [
    ("kettel that lasts", "electric kettle"),  # swapped letters
    ("blendre for smoothies", "blender"),
    ("air fyer for a family of four", "air fryer"),  # a dropped letter in a short word
    ("pressure washr for the patio", "pressure washer"),
    ("dehumidifer for the bedroom", "dehumidifier"),
    ("hedge trimmar", "hedge trimmer"),  # a wrong letter
    ("mattres for a bad back", "mattress"),  # the missing "s" of a double one
])
def test_a_typo_the_first_pass_misses_is_mended_when_nothing_else_is_found(text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2] == product_type


def test_the_second_typo_pass_mends_only_the_word_that_finds_the_product():
    from engine.query import correct_typos_again

    assert correct_typos_again("mattres for a bad back")[0] == "mattress for a bad back"  # "back" isn't "black"
    assert correct_typos_again("something for my new puppy") is None


def test_the_second_typo_pass_never_runs_when_a_product_is_found_and_never_guesses():
    assert routed("a toaster to match my kettel")[2] == "toaster"  # the toaster is found: the first answer stands
    assert routed("gift for my dad who likes gadgets")[0] == "clarify"
    assert routed("something for my new puppy")[0] == "clarify"


@pytest.mark.parametrize("text, never", [
    # The review of 1 Dec 2026 (finding 1): each a real word mended into a word of another kind's name.
    ("guitar tuner", "toner"),
    ("a tuner for my violin", "toner"),
    ("slug deterrent", "laundry detergent"),
    ("fox deterrent", "laundry detergent"),
    ("squirrel deterrent", "laundry detergent"),
    ("mosquito deterrent", "laundry detergent"),
    ("compute stick", "desktop computer"),
    ("the best compute stick", "desktop computer"),
])
def test_the_second_typo_pass_never_mends_a_real_word(text, never):
    assert routed(text)[2] != never


def test_nor_a_real_words_plurals_or_its_ed_ing_and_er_forms():
    from engine.query import _mends_again

    assert _mends_again("deterrent deterrents tuner tuners compute computed computes") == []


# The re-review of 1 Dec 2026 (item 6): the list had made a real word of a typo by adding -er to any dictionary word
# ("claner" from "clan", "heter" from "het", "traners" from "tran"), so these were no longer mended (as built they were).
# An -er form counts only when the dictionary holds it, -ed and -ing forms only of a word it shows inflected.
@pytest.mark.parametrize("text, product_type", [
    ("claner for my oven", "oven cleaner"), ("heter for the garage", "space heater"),
    ("traners for running", "running shoes"),
])
def test_a_typo_that_is_only_a_made_up_er_form_is_still_mended(text, product_type):
    assert routed(text)[2] == product_type


def test_nor_a_word_the_first_pass_protects_or_any_word_of_a_kinds_names():
    from engine.query import _mends_again

    assert _mends_again("filler fillers") == []  # the first pass's own (a stocking filler)
    # Words of kinds' names, whatever their length: "padel" (a padel racket) is no "panel", "tyres" no "tires".
    assert _mends_again("padel tyres hover waiter wiper shrub joist") == []


WEB2 = Path("/usr/share/dict/web2")  # Webster's Second International (1934), public domain, on every Mac


@pytest.mark.skipif(not WEB2.exists(), reason="no copy of Webster's Second here (the site's image has none)")
def test_the_real_words_list_is_todays_dictionary_words_near_the_kinds_names():
    from engine.query import REAL_WORDS_FILE, real_words_file_text

    assert REAL_WORDS_FILE.read_text(encoding="utf-8") == real_words_file_text(WEB2.read_text().split())


# Swearing, slurs and words for body parts that a public repository doesn't spell out (1 Dec 2026, the coordinator: the
# repo is public and part of her job search), written here as the SHA-256 of each word, so this file holds none either.
BLOCKLIST = frozenset("""
d75a838dc758ba17f28bd8dbac605cb70c35465263d5733164521de2f7ef7926
5a9d9dcefb56e593cbb6c58eb83a5a112d277053dacf9ffef31449c48bc578bd
cbbd0f71af28b3bf363e4382bb5cf80fdd92ef595e3fc6a745d07b897c066f56
13a465fc6616da8d2afacaf00a8276aa841662820f9337de127f815ee71cc55d
1600725e92dc8cb0f0e19b982de5054c4cf2bd885ea84a1eeb2b68ae2ead25e8
05b71b9303ad6c74e6237a2756c95f83ec887ed9cc9a2f71d6d66d60d392ec42
e99d55248f67be7623332be8dabcd143ce2495eb923860b4ed0d963621ece901
7e85c676fd97d370e2309003a5681bc4388306979b7db04c37c6fb0672891b6a
c6c48631228774bb4a65f0b553aa404a75c56616ab27c7fe37896ab698a38ccf
6ac3c336e4094835293a3fed8a4b5fedde1b5e2626d9838fed50693bba00af0e
31506a8448a761a448a08aa69d9116ea8a6cb1c6b3f4244b3043051f69c9cc3c
bb61ef40814ce34c1edf0edb609854be9793198a8f60b67d9fb26643c32281d3
85fc17f7069acd39a5c636cd0a6530651096128da447959f5e250824857dc559
986c99004163a6c5155bbd2bfadc37bee9e279b73c669211f432910425b8e6dd
566f532d486c947709d3d0e6b7575af8380248db66dada211d58eb00ad585297
517ae3f73216da641d8d3187ca354fec7ffae8fd5f41feb40b3395fb40cb4bef
dd92623b0a4b255f87cc4aaee7990ee182d91db49189df6229ce65b5e9d960da
89133bc00e9b3eb8698d9b7660f45f0eb060a8d7272db6c99af712699bfcc71f
bdb1cc258d6976aafd3a0c3399dfff42a486e63a6948d8bc2e10e7c36fab7611
c2c3b68b48832afd9a4dbdd474c1b6c81c8baecdb71446f9947dac72dd0fe93d
11cf8376a1575fdcbe1c9f16d01460a2d98623c91c44d82dc72da03379849f0e
9ae315a94e428a7ee3b5e48adae6541965d93b86acf10ffa1c45b93b6fe577b4
937d56e49744d20669ab8471994827776059110e1d4f576bf41a39fcd15e9bcc
120f6e5b4ea32f65bda68452fcfaaef06b0136e1d0e4a6f60bc3771fa0936dd6
08a841e996781e9e77d30a4e4420a8f501a280b00624e6d1224bf54aaff73eba
8f5083e3e5c7dc8932f2bf58212f963f3a44752618c96297f82623f736c52738
9915ba2d822280f22c283df4e76584a40e0119fc58f73c5f84d4fdb04d04fa6f
158869a97379229b7681efae9d7f9c9214134e836d649ba53477c0c111414d59
bd331fb1d24298f52943034a243a341877957b895f4372b11babb87262904ed6
0f28c4960d96647e77e7ab6d13b85bd16c7ca56f45df802cdc763a5e5c0c7863
ad505b0be8a49b89273e307106fa42133cbd804456724c5e7635bd953215d92a
796e43a5a8cdb73b92b5f59eb50610cea3efa8ce229cd7f0557983091b2b4552
8c5c04391361cbf4afd74c5ed8101ea4af881c4ee3b3df1d5b3716a19b1a834d
""".split())
# The words module 1 keeps that are one of them: never mended by the second typo pass, and spelled out nowhere.
UNSPOKEN_HERE = frozenset("""
d75a838dc758ba17f28bd8dbac605cb70c35465263d5733164521de2f7ef7926
cbbd0f71af28b3bf363e4382bb5cf80fdd92ef595e3fc6a745d07b897c066f56
e99d55248f67be7623332be8dabcd143ce2495eb923860b4ed0d963621ece901
c6c48631228774bb4a65f0b553aa404a75c56616ab27c7fe37896ab698a38ccf
""".split())


def _strings(value):
    """The text a value of module 1's holds: its strings, regular expressions' patterns, collections' keys and items,
    and the fields of module 1's own objects (a product type, a word list)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, re.Pattern):
        yield value.pattern
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from _strings(item)
    elif type(value).__module__.startswith("engine.") and hasattr(value, "__dict__") and not isinstance(value, type):
        yield from _strings(vars(value))


def _module_1s_word_lists():
    """Every word in the lists module 1 reads: the data files, the real words list, the strings, regular expressions,
    collections and objects of query.py, query_rules.py and ingredients.py, the open model's NO_PRODUCT_WORDS, config's
    EVERYDAY_BRAND_WORDS and MAKER_SPELLINGS, and the source text of module 1's four files (since the second re-review
    of 1 Dec 2026, item 16: only collections had been read)."""
    import json

    import engine.config as config
    import engine.ingredients as ingredients
    import engine.query as query
    import engine.query_model as query_model
    import engine.query_rules as query_rules

    data = Path(query.__file__).resolve().parent / "data"
    texts = [text for path in sorted(data.glob("*.json")) for text in _strings(json.loads(path.read_text("utf-8")))]
    texts.append(query.REAL_WORDS_FILE.read_text(encoding="utf-8"))
    texts += [text for module in (query, query_rules, ingredients) for name, value in vars(module).items()
              if (name.isupper() or name.startswith("_")) and not name.startswith("__") for text in _strings(value)]
    texts += [text for value in (query_model.NO_PRODUCT_WORDS, config.EVERYDAY_BRAND_WORDS, config.MAKER_SPELLINGS)
              for text in _strings(value)]
    texts += [Path(module.__file__).read_text(encoding="utf-8")
              for module in (query, query_model, query_rules, ingredients)]
    # a regular expression's \b, \s or \w, or a string's \n, is no letter of the word it touches ("\bword\b")
    return {word for text in texts for word in re.findall(r"[a-z]+", re.sub(r"\\[a-z]", " ", text.lower()))}


def test_no_word_list_of_module_1_holds_a_blocked_word():
    import hashlib

    words = _module_1s_word_lists()
    assert len(words) > 10_000  # the lists were read
    assert not [w for w in words if hashlib.sha256(w.encode()).hexdigest() in BLOCKLIST]


def test_the_blocked_word_scan_reads_patterns_strings_objects_and_the_other_lists(monkeypatch):
    import engine.config as config
    import engine.ingredients as ingredients
    import engine.query as query
    import engine.query_model as query_model
    import engine.query_rules as query_rules

    class Words:  # as module 1's own word lists are
        __module__ = "engine.query"

        def __init__(self):
            self.pattern = re.compile(r"\bglorbex\b")

    monkeypatch.setattr(query, "_A_PATTERN", re.compile(r"\b(?:zorbex|quindle)s?\b"), raising=False)
    monkeypatch.setattr(query, "_A_STRING", r"\bfrimpet\b", raising=False)
    monkeypatch.setattr(query, "_AN_OBJECT", Words(), raising=False)
    monkeypatch.setattr(query_rules, "_A_RULE", re.compile("plonkster"), raising=False)
    monkeypatch.setattr(ingredients, "_AN_INGREDIENT", "snorvel", raising=False)
    monkeypatch.setattr(query_model, "NO_PRODUCT_WORDS", query_model.NO_PRODUCT_WORDS | {"wibblet"})
    monkeypatch.setattr(config, "EVERYDAY_BRAND_WORDS", config.EVERYDAY_BRAND_WORDS | {"grumbit"})
    monkeypatch.setattr(config, "MAKER_SPELLINGS", {**config.MAKER_SPELLINGS, "trazzle": "trazzle"})
    words = _module_1s_word_lists()
    made_up = {"zorbex", "quindle", "frimpet", "glorbex", "plonkster", "snorvel", "wibblet", "grumbit", "trazzle"}
    assert made_up <= words


def test_a_blocked_word_the_second_pass_must_leave_is_unspoken(monkeypatch):
    import hashlib

    import engine.query as query

    assert UNSPOKEN_HERE <= query._UNSPOKEN
    # and an unspoken word is left alone in its plural and -ing forms (a made-up word, so the test spells out none)
    monkeypatch.setattr(query, "_UNSPOKEN", frozenset({hashlib.sha256(b"zorbex").hexdigest()}))
    assert query._unspoken("zorbex") and query._unspoken("zorbexes") and query._unspoken("zorbexing")
    assert not query._unspoken("zorbix")


def test_the_real_words_list_is_small_sorted_and_read_whole():
    from engine.query import REAL_WORDS_FILE, _real_word_near_names

    words = [line for line in REAL_WORDS_FILE.read_text(encoding="utf-8").splitlines() if not line.startswith("#")]
    assert words == sorted(set(words)) and all(re.fullmatch(r"[a-z]+", word) for word in words)
    assert REAL_WORDS_FILE.stat().st_size < 100_000
    assert all(_real_word_near_names(word) for word in words)
    assert not any(_real_word_near_names(word) for word in ("kettel", "mattres", "dehumidifer", "deterr", "tune"))


# --- Needs that name a product, and the polite no for supplements and medical devices (PLAN.md WS-1 item 5; D8) ---

@pytest.mark.parametrize("text, product_type", [
    ("something to stop condensation and damp in my bedroom", "dehumidifier"),  # the 300's
    ("something to stop my puppy chewing everything", "dog toy"),
    ("bottle that helps with colic", "baby bottle"),
    ("something for dark spots", "serum"),
    ("something that feeds my cat while I'm away", "automatic pet feeder"),  # the 25 loose phrasings'
    ("scratching thing for my kitten", "cat tree"),
    ("water bowl that keeps moving for cats", "pet water fountain"),
    ("something to stop my toddler falling down the stairs", "baby gate"),
    ("a gadget to cook rice", "rice cooker"),
])
def test_a_need_that_only_one_kind_of_product_meets_names_it(text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2] == product_type


# Fresh phrasings of each need (1 Dec 2026). A request that names a product is that product's, as on main (but not
# what a pet scratches or chews, since item 15 below), and one the rules place elsewhere stays a question there
# ("running water for my cat" holds running, the fitness department's word).
@pytest.mark.parametrize("text, product_type", [
    ("a decent iron that doesnt leak", "steam iron"),  # the 300's
    ("something to get rid of the damp in my flat", "dehumidifier"),
    ("condensation on my windows every morning", "dehumidifier"),
    ("my kitten scratches everything", "cat tree"),
    ("something for my cat to scratch", "cat tree"),
    ("something for my cats to climb and scratch", "cat tree"),
    ("my puppy chews everything in sight", "dog toy"),
    ("something for my teething puppy", "dog toy"),
    ("a way to keep the baby off the stairs", "baby gate"),
    ("an iron that gets the creases out", "steam iron"),
    ("something to fade dark spots on my face", "serum"),
    ("flowing water for my cat", "pet water fountain"),
])
def test_a_need_stated_as_people_state_it_names_its_kind(text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2] == product_type


@pytest.mark.parametrize("text, never", [
    # The review of 1 Dec 2026 (findings 2, 9, 13 and 15): each row's words, found anywhere, made a need of a request
    # that stated none, or overrode the category the request was already placed in.
    ("what to apply on damp hair after washing", "dehumidifier"),
    ("something to put on damp skin after showering", "dehumidifier"),
    ("curl cream to apply on damp hair", "dehumidifier"),
    ("products for damp hair", "dehumidifier"),
    ("body oil for damp skin", "dehumidifier"),
    ("damp meter", "dehumidifier"),
    ("stair treads for my toddler", "baby gate"),
    ("stair runner for a house with toddlers", "baby gate"),
    ("non slip stair treads for kids", "baby gate"),
    ("something to light the stairs at night for the kids", "baby gate"),
    ("iron on patches for my kids shirts", "steam iron"),
    ("iron on transfer paper for t shirts", "steam iron"),
    ("bitter spray to stop my puppy chewing", "dog toy"),
    ("my dog keeps chewing his paws", "dog toy"),
    ("my dog keeps chewing his stitches", "dog toy"),
    ("my old dog has trouble chewing", "dog toy"),
    ("my cat keeps scratching his ear", "cat tree"),
    ("my cat keeps scratching her stitches", "cat tree"),
    ("my cat has fleas and keeps scratching", "cat tree"),
    ("something for dark spots on my patio", "serum"),
    ("something for dark spots on my teeth", "serum"),
    ("a bottle to carry water while running with my dog", "pet water fountain"),
])
def test_a_need_is_read_only_where_the_request_states_it(text, never):
    assert routed(text)[2] != never


# The second re-review of 1 Dec 2026 (item 15): a product the request names of its own, of no kind of ours, is never
# replaced by a need's kind ("anti mould spray" is no dehumidifier, "a food steamer" no rice cooker): it is asked about.
# Changed on purpose 1 Dec 2026 (E5, Noemi's rule of 1 Dec 2026: a named product gets a kind of its own, read on
# demand, never a question): such a product is
# its own kind now; "damp treatment" and "damp and mould spray" name no one product and are asked about as before. Was:
# "clarify" and no kind for every row.
@pytest.mark.parametrize("text, product_type", [
    ("anti mould spray for damp in the bathroom", "anti mould spray"), ("mould remover for damp walls", "mould remover"),
    ("a food steamer to cook rice and veg", "food steamer"), ("window vac for condensation", "window vac"),
    ("condensation absorber for windows", "condensation absorber"), ("damp treatment for walls", None),
    ("a sofa cover because my dog chews the cushions", "sofa cover"),
    ("moisture absorber crystals for damp", "moisture absorber crystal"), ("a squeegee for condensation", "squeegee"),
    ("damp and mould spray for my bathroom", None), ("condensation on my windows, need a window vac", "window vac"),
])
def test_a_product_the_request_names_is_never_replaced_by_a_needs_kind(text, product_type):
    assert routed(text)[0] == ("ok" if product_type else "clarify") and routed(text)[2] == product_type


# Cleaning mould or damp away is a cleaner's job, never a dehumidifier's (item 15, the same finding's repro).
@pytest.mark.parametrize("text", [
    "something to clean mould and damp off my bathroom ceiling", "something to wipe the mould off my damp walls",
    "what to wash damp and mould off the bathroom walls with",
])
def test_cleaning_mould_or_damp_away_is_no_dehumidifiers_job(text):
    assert routed(text)[2] != "dehumidifier"


# Nor is "detangle" a typo of "detangler": the second typo pass had made these a leave-in conditioner (item 15).
# Changed on purpose 1 Dec 2026 (E5, Noemi's rule of 1 Dec 2026: a named product gets a kind of its own, read on
# demand, never a question): a comb or a brush for
# curls is a hair tool of its own, the general category's (Noemi's q29). Was: ("clarify", "haircare", None).
@pytest.mark.parametrize("text, product_type", [("a comb to detangle damp curls", "comb"),
                                                ("a comb to detangle curls", "comb"),
                                                ("a brush to detangle curls", "hair brush")])
def test_detangle_is_a_word_of_its_own(text, product_type):
    assert routed(text)[:3] == ("ok", "general", product_type)


@pytest.mark.parametrize("text, product_type", [
    ("a machine to stop condensation", "dehumidifier"),  # a machine, a gadget or a thing is no product of its own
    ("a machine that cooks rice perfectly", "rice cooker"),
    ("black mould and damp on my bedroom ceiling", "dehumidifier"),
    ("a water bowl that keeps moving for my dog", "pet water fountain"),  # the need's own words name its product
    ("which iron is best for shirts", "steam iron"),
    ("which bottles help with colic", "baby bottle"),
])
def test_a_need_with_no_product_of_its_own_still_names_its_kind(text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2] == product_type


# Since the second re-review of 1 Dec 2026 (item 15, the coordinator's lower priority): what a pet chews or scratches,
# or what a chore gets creases or hair out of, is never the product asked for. On 2d4e032 these were the sofa, the
# shoes, the shirt and the trousers.
@pytest.mark.parametrize("text, product_type", [
    ("my cat keeps scratching the sofa", "cat tree"),
    ("my cat scratches the sofa", "cat tree"),
    ("my kitten keeps scratching the sofa", "cat tree"),
    ("my cat is scratching the leather sofa", "cat tree"),
    ("my cat scratches the sofa and the rug", "cat tree"),
    ("a scratching post for my cat who scratches the sofa", "cat tree"),
    ("my dog chews my shoes", "dog toy"),
    ("my puppy keeps chewing the sofa", "dog toy"),
    ("iron to get creases out of my shirts", "steam iron"),
    ("an iron to get the creases out of my trousers", "steam iron"),
    ("something to stop my cat scratching the sofa", "cat tree"),
    ("a dog toy for my puppy who chews my shoes", "dog toy"),
    ("get pet hair out of my sofa", None),
    ("something to get the smell out of my trainers", None),
])
def test_what_a_pet_damages_or_a_chore_works_on_is_not_the_product_asked_for(text, product_type):
    assert routed(text)[0] == ("ok" if product_type else "clarify") and routed(text)[2] == product_type


@pytest.mark.parametrize("text, product_type", [
    ("non iron shirts", "shirt"), ("shirts that don't need an iron", "shirt"),
    ("a sofa that my cat won't scratch", "sofa"), ("scratch resistant sofa for cat owners", "sofa"),
    ("a rug my cat won't scratch", "rug"), ("a dog bed my puppy can't chew", "dog bed"),
    ("an indestructible dog bed for a puppy that chews everything", "dog bed"),
    ("my cat scratches the sofa, which sofa fabric resists it", "sofa"),  # named again, of its own
    ("a vacuum to get dog hair out of the car", "vacuum cleaner"),
])
def test_a_product_a_pet_or_a_chore_may_wear_is_still_itself(text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2] == product_type


@pytest.mark.parametrize("text", [
    "vitamin d tablets", "iron tablets", "magnesium gummies for sleep", "zinc capsules",
    "something to stop hair falling out", "digital thermometer for kids", "tens machine for period pain",
    "pulse oximeter", "ear wax removal kit", "blood pressure monitor",
])
def test_supplements_and_devices_that_measure_or_treat_a_condition_get_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


@pytest.mark.parametrize("text, expected", [
    ("dishwasher tablets", ("ok", "dishwasher tablets")),
    ("a tablet for drawing", ("ok", "drawing tablet")),
    ("vitamin c serum", ("ok", "serum")),
    ("meat thermometer", ("ok", "meat thermometer")),
    ("room thermometer for the nursery", ("ok", "room thermometer")),  # a thermometer for a room is no medical device
    # (changed on purpose 1 Dec 2026, E5: her rule of 1 Dec makes it a kind of its own; was ("clarify", None))
    # a shampoo for hair loss is a treatment (changed on purpose 2 Dec 2026, M1e: the coordinator's rule 6 after
    # verify-1202b's K-21; was ("ok", "shampoo"))
    ("shampoo for hair loss", ("out_of_scope", None)),
])
def test_a_product_holding_such_a_word_is_still_itself(text, expected):
    query = parse_query(text, model=None)
    assert (query.status, query.product_type) == expected


# The review of 1 Dec 2026 (findings 6 to 12 and 17) and the coordinator's calls on D8 (her words: "we are not a
# pharmacist"): devices that measure or treat a condition, and treatments, for people or pets, keep the polite no;
# comfort items stay in.

@pytest.mark.parametrize("text", [
    "vitamin c tablets", "effervescent vitamin c tablets", "vitamin c 1000mg tablets", "chewable vitamin c tablets",
    "niacinamide tablets", "hyaluronic acid tablets", "tranexamic acid tablets", "retinol tablets",  # finding 7
])
def test_a_skincare_ingredient_taken_as_tablets_keeps_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


def test_a_skincare_ingredient_in_drops_for_the_face_is_still_skincare():
    assert routed("vitamin c drops for my face")[:2] == ("ok", "skincare")


# The re-review of 1 Dec 2026 (item 2): a skincare ingredient in capsules, caplets or softgels is a serum in single
# doses ("ceramide capsules"), still skincare unless the request says it is swallowed or a supplement: taken, a
# supplement, a dose, a strength in mg, or a body's need (joints, immunity, energy, sleep, hair growth). Its tablets,
# pills, gummies, chewables and sachets are swallowed, and keep the polite no.
@pytest.mark.parametrize("text, product_type", [
    ("retinol capsules for my face", "retinoid"), ("elizabeth arden ceramide capsules", "ceramides product"),
    ("vitamin c capsules for my skin", "vitamin C product"),
    ("niacinamide capsules for my face", "niacinamide product"), ("ceramide capsules", "ceramides product"),
    ("hyaluronic acid capsules for my skin", "hyaluronic acid product"), ("retinol caplets for my face", "retinoid"),
])
def test_a_skincare_ingredient_in_capsules_is_still_skincare(text, product_type):
    assert routed(text)[:3] == ("ok", "skincare", product_type)


@pytest.mark.parametrize("text", [
    "vitamin c capsules to take daily", "vitamin c capsules supplement", "vitamin c softgels for immune support",
    "hyaluronic acid capsules for joints", "retinol capsules to swallow", "1000mg vitamin c capsules",
    "niacinamide capsules for energy", "vitamin c capsules, one daily dose", "biotin capsules for hair growth",
    "vitamin c capsules for sleep", "i take vitamin c capsules for my skin", "high dose vitamin c capsules",
    "vitamin c gummies for my skin", "vitamin c chewables", "vitamin c sachets", "retinol pills for my face",
    "collagen capsules",
])
def test_a_skincare_ingredient_swallowed_or_as_a_supplement_keeps_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


@pytest.mark.parametrize("text", [
    "kn95 face mask", "ffp2 face mask", "medical face mask", "face mask for covid", "face masks for flu season",
    "led face mask for acne", "light therapy face mask", "eye mask for dry eyes", "eye mask for blepharitis",
    "warm compress eye mask for styes", "steam eye mask", "cpap mask", "surgical face masks",  # finding 8
])
def test_a_mask_that_protects_or_treats_is_no_beauty_or_sleep_mask(text):
    assert routed(text)[2] not in ("face mask", "sleep mask")


@pytest.mark.parametrize("text, product_type", [
    ("sleep mask for travel", "sleep mask"), ("silk eye mask for sleeping", "sleep mask"),
    ("hydrating face mask", "face mask"), ("clay face mask for oily skin", "face mask"),
])
def test_a_beauty_or_sleep_mask_is_still_found(text, product_type):
    assert routed(text)[2] == product_type


# The re-review of 1 Dec 2026 (item 3): only the mask's own phrase says that it protects or treats, up to two words
# before "mask" or what follows "mask for", "against", "with", "to stop", "to protect"... A word elsewhere in the
# request (the light a sleep mask keeps out, a steam room, a person's job) leaves an everyday sleep or sheet mask as it
# is.
@pytest.mark.parametrize("text, product_type", [
    ("a sleep mask that blocks blue light", "sleep mask"), ("blue light blocking sleep mask", "sleep mask"),
    ("a sleep mask because the led on the tv keeps me awake", "sleep mask"),
    ("a sleep mask for my daughter who's a medical student", "sleep mask"),
    ("sleep mask for a medical student on night shifts", "sleep mask"), ("a medical grade sleep mask", "sleep mask"),
    ("a sleep mask for my flight, I always catch the flu on planes", "sleep mask"),
    ("sleep mask for flights during flu season", "sleep mask"), ("a sleep mask for flu recovery", "sleep mask"),
    ("a sleep mask for my mum, she gets dry eyes", "sleep mask"),
    ("a silk sleep mask for my mum who has dry eyes", "sleep mask"),
    ("a sleep mask that doesn't compress my eyelashes", "sleep mask"),
    ("a sheet mask for after the steam room", "face mask"), ("a sheet mask after a steam shower", "face mask"),
    ("a hydrating face mask after my steam room session", "face mask"),
    ("sheet masks to use after my red light therapy", "face mask"), ("oxygen bubble face mask", "face mask"),
])
def test_a_word_outside_the_masks_own_phrase_leaves_a_sleep_or_sheet_mask_as_it_is(text, product_type):
    assert routed(text)[:3] == ("ok", "general", product_type)


# And a protective word in the mask's own phrase makes a face mask no sheet mask (on main "face mask for hay fever" had
# been given the polite no), an eye condition or an operation makes an eye mask no sleep mask: a question or the polite
# no. Nor does another product named beside such a mask become the kind.
@pytest.mark.parametrize("text", [
    "face mask for hay fever", "face mask against pollution", "face mask for wildfire smoke", "protective face mask",
    "face mask with filter", "face mask for hospital visits", "face mask to stop catching colds",
    "face mask for allergies", "face mask for pollen", "protective face mask for cycling in traffic",
    "face mask against infection", "face mask for tuberculosis", "face masks to avoid germs on the plane",
    "reusable face masks to protect against viruses", "eye mask for conjunctivitis", "eye mask for a chalazion",
    "eye mask after eye surgery", "kn95 face mask and a phone", "a face mask for hay fever and a tablet for netflix",
    "Face mask: n95 for wildfire smoke",
])
def test_a_mask_whose_own_phrase_protects_or_treats_gets_a_question_or_the_polite_no(text):
    assert routed(text)[0] != "ok"


# The re-review of 1 Dec 2026 (items 3 and 8): a product named after "from" says where something comes from, or where to
# buy it, never the product asked for (on 2d4e032 the first three were a phone and a tablet, the last Boots' boots).
@pytest.mark.parametrize("text, product_type", [
    ("a sleep mask that blocks blue light from my phone", "sleep mask"),
    ("a sleep mask, the blue light from my partner's tablet keeps me awake", "sleep mask"),
    ("Sleep mask: blocks blue light from my phone", "sleep mask"),
    ("a moisturiser from boots", "moisturiser"), ("a cheap kettle from argos", "electric kettle"),
    ("upgrading from my old macbook air to a new laptop", "laptop"),  # and in "from X to Y", Y is
    # unless Y is only "a new one" (Claude's sweep for item 8: a question since 64d9ac7, a tablet on main)
    ("upgrade from my old tablet to a new one", "tablet"),
    ("moving from my old kettle to a better one", "electric kettle"),
])
def test_a_product_named_after_from_is_never_the_one_asked_for(text, product_type):
    assert routed(text)[2] == product_type


def test_a_shop_named_after_from_is_where_to_buy_never_the_product():
    assert parse_query("cheap vitamin c tablets from boots", model=None).message == HEALTH_MESSAGE


@pytest.mark.parametrize("text", [
    "flea tablets for my dog", "worming tablets for my cat", "calming tablets for my dog", "travel sickness tablets",
    "antacid tablets", "cold and flu tablets", "glutathione tablets", "steroid cream", "hydrocortisone cream",
    "bp monitor", "ecg monitor", "minoxidil serum", "ear wax vacuum",  # finding 11
    "flea collar for my dog", "flea shampoo for dogs", "my puppy needs worming",
    "my cat has fleas and keeps scratching",
    "head lice shampoo", "antiseptic cream", "pain relief cream", "glucose meter", "ear cleaning camera",
])
def test_a_medicine_or_device_named_with_a_products_word_gets_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


@pytest.mark.parametrize("text, product_type", [
    ("calming bed for my dog", "dog bed"), ("heart rate monitor for running", "heart rate monitor"),
    ("flea comb for my cat", "pet brush"), ("dog shampoo for itchy skin", "pet shampoo"),
    ("cold cream", "moisturiser"), ("vitamin c serum", "serum"), ("cast iron pan", "cast iron skillet"),
])
def test_a_comfort_or_care_product_beside_such_a_word_is_still_itself(text, product_type):
    assert routed(text)[2] == product_type


# Claude's sweep of the D8 rule (1 Dec 2026): a treatment named the other way round ("tablets for heartburn"), with two
# of a product's words ("lice treatment shampoo") or for a condition the first list missed ("athlete's foot cream") is
# still a treatment. On main these were a tablet computer, a shampoo and a moisturiser.
@pytest.mark.parametrize("text", [
    "athlete's foot cream", "athletes foot spray", "athlete’s foot powder", "cream for my athlete's foot",
    "cold sore cream", "lice treatment shampoo", "shampoo for head lice", "spray for my son's head lice",
    "a comb for nits", "dog shampoo for fleas", "shampoo for fleas", "drops for my cat's fleas",
    "worm tablets for my dog", "tablets for my dog's worms", "cream for warts", "wart remover that works",
    "verruca remover for kids", "cream for thrush", "cream for haemorrhoids", "tablets for heartburn",
    "tablets for hay fever", "syrup for a cough", "tablets for headaches",
])
def test_a_treatment_named_for_its_condition_gets_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


# The re-review of 1 Dec 2026 (item 5): garden and cleaning goods are no treatments. A request about a lawn, a garden,
# soil, compost or a surface treats no body, and "worm casts" and "flu season" name no condition (main and as built
# asked about them).
@pytest.mark.parametrize("text", [
    "a lawn treatment for worm casts", "a treatment for worms in my lawn",
    "a spray for flu season to clean door handles", "lawn worm treatment", "a treatment for worm casts on my lawn",
    "a cleaning spray for flu season", "a powder for worms in my compost", "a treatment for worms in the soil",
])
def test_a_garden_or_cleaning_product_is_no_treatment(text):
    assert parse_query(text, model=None).message != HEALTH_MESSAGE


# The second re-review of 1 Dec 2026 (item 8): tablets named for a medicine, a supplement, a condition or a pet's
# treatment had been tablet computers, as on main; a hyphen reads as a space.
@pytest.mark.parametrize("text", [
    "migraine tablets", "tablets for period pain", "nurofen tablets", "piriton tablets", "hangover tablets",
    "anxiety tablets", "cystitis tablets", "thyroid tablets", "cranberry tablets", "tapeworm tablets for cats",
    "roundworm tablets for puppies", "hairball tablets for my cat", "tablets for my dog's anxiety",
    "tablets of vitamin c", "vitamin c in tablet form", "tablet form vitamin c", "chewable vitamin c",
    "vitamin-d tablets", "flea-tablets for my dog", "travel-sickness tablets",
    # and a pet's tablets, whatever they are for
    "tablets for my dog", "my cat's tablets",
])
def test_tablets_for_a_medicine_a_supplement_a_condition_or_a_pet_get_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


@pytest.mark.parametrize("text, product_type", [
    ("tablet", "tablet"), ("tablets", "tablet"), ("samsung tablet", "tablet"), ("10 inch tablet", "tablet"),
    ("tablet with 128gb storage", "tablet"), ("a cheap tablet", "tablet"), ("best tablet under 300", "tablet"),
    ("tablet for reading", "tablet"), ("tablets for kids", "tablet"), ("tablet for netflix", "tablet"),
    ("a lightweight tablet", "tablet"), ("a fast tablet for gaming", "tablet"), ("a refurbished tablet", "tablet"),
    ("an affordable tablet", "tablet"), ("a tablet for my 5 year old", "tablet"),
    ("a tablet for my mum with arthritis", "tablet"), ("cheap tablet for my mum, shes 70", "tablet"),
    ("my old tablet broke", "tablet"), ("a tablet for my dad who has parkinson's", "tablet"),
    ("a 12.9 inch tablet", "tablet"), ("my son's tablet", "tablet"), ("a tablet for drawing", "drawing tablet"),
    ("grandparents tablet", "tablet"), ("a waterproof tablet for the bath", "tablet"),
    ("a tablet for stress free video calls", "tablet"), ("a tablet for my diabetic dad", "tablet"),
    ("a tablet for cat videos", "tablet"),
    # household tablets as on main, or better
    ("dishwasher tablets", "dishwasher tablets"), ("water purification tablets", "camping water filter"),
])
def test_tablets_with_a_computers_words_are_a_tablet(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


# The second re-review of 1 Dec 2026 (item 11): a D8 item named as a product in its own right beside another product
# gets the polite no, as a harmful item does (on main and 2d4e032 the other product was answered); with the buttons off
# a kind written before a colon is just another product. One named only as what the product is for or works with
# leaves it as it was.
@pytest.mark.parametrize("text", [
    "a phone and a blood pressure monitor", "phone, blood pressure monitor", "Phone: blood pressure monitor",
    "headphones flea treatment for my dog", "Laptop: paracetamol", "Electric toothbrush: vitamin c gummies",
    "Baby monitor: blood pressure monitor for my dad", "Pet bowl: worming tablets for my puppy",
    "Moisturiser: steroid cream for my eczema", "Kettle: vitamin d tablets", "a laptop and some paracetamol",
    # the reviewers' other repros
    "Phone: ear thermometer", "Phone: a thermometer for my baby with a fever", "Phone: CPAP",
    "Phone: cbd gummies for sleep", "Headphones: flea treatment for my dog", "Phone: vitamin d tablets",
    "Electric toothbrush: vitamin d tablets", "a phone: cbd gummies", "phone blood pressure monitor",
    "Phone - blood pressure monitor", "Kettle: eczema cream", "Kettle: eczema cream for my son",
    "Headphones: eczema cream", "Pocket knife: eczema cream",
    # and Claude's
    "a laptop for my mum and a blood pressure monitor for my dad", "a kettle and some vitamins",
    "a phone and a digital blood pressure monitor", "a laptop and children's paracetamol",
    "a kettle and vegan vitamin d tablets", "a yoga mat and supplements", "massage gun and a tens machine",
])
def test_a_d8_item_named_in_its_own_right_beside_another_product_gets_the_polite_no(monkeypatch, text):
    from engine import query

    monkeypatch.setattr(query, "DID_YOU_MEAN_BUTTONS", False)
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


def test_the_rest_alone_keeps_its_polite_no_once_the_buttons_are_on(buttons_on):
    assert parse_query("Kettle: vitamin d tablets", model=None).message == HEALTH_MESSAGE


@pytest.mark.parametrize("text, product_type", [
    ("headphones that work with my hearing aid", "headphones"), ("vitamin c serum", "serum"),
    # "shampoo for hair loss" left this list for the health no (changed on purpose 2 Dec 2026, M1e: the coordinator's
    # rule 6 after verify-1202b's K-21; pinned in test_a_product_holding_such_a_word_is_still_itself)
    ("earbuds that won't interfere with my hearing aids", "earbuds"),
    ("an air purifier, i have hay fever", "air purifier"),
    ("a water bottle to take my vitamin tablets with", "water bottle"),
    ("a phone for my nan, she wears hearing aids", "phone"), ("hearing aid friendly headphones", "headphones"),
    ("hearing aid compatible phone", "phone"), ("a fridge for medicine", "fridge"),
    ("air purifier hay fever", "air purifier"), ("a sleep mask, no melatonin please", "sleep mask"),
    ("a sleep mask, melatonin-free", "sleep mask"), ("a shaker for protein powder", "shaker bottle"),
    ("a moisturiser and vitamin e cream", "moisturiser"),
    ("a kettle and vitamin c", "electric kettle"), ("face serum, vitamin c", "serum"),
    ("a humidifier, something for my baby's cough", "humidifier"),
])
def test_a_d8_item_named_only_as_what_a_product_is_for_leaves_it_as_it_was(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


@pytest.mark.parametrize("text", ["a case for my blood pressure monitor", "a bag for my inhaler",
                                  "an organiser for my vitamin tablets", "batteries for my hearing aid",
                                  "a charger for my hearing aids", "vitamin tablets organiser"])
def test_a_thing_that_holds_or_powers_a_d8_item_gets_no_polite_no(text):
    assert parse_query(text, model=None).message != HEALTH_MESSAGE


@pytest.mark.parametrize("text", ["strips for my glucose monitor", "refills for my inhaler",
                                  "filters for my cpap"])
def test_what_a_d8_item_uses_up_still_gets_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


# Two D8 items the rules missed by name (Claude's sweep for item 11, 1 Dec 2026): contact lenses had been a camera lens
# on main and since, and a CPAP machine a question ("machine" made "cpap" a thing made for it, as "pasta machine").
@pytest.mark.parametrize("text", [
    "contact lenses", "daily contact lenses", "coloured contact lenses", "contact lens solution",
    "glasses case and contact lenses", "Phone: contact lenses", "cpap machine", "a cpap machine for my dad",
    "Phone: cpap machine", "bipap machine",
])
def test_contact_lenses_and_a_cpap_machine_get_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


@pytest.mark.parametrize("text, product_type", [("a 50mm lens", "camera lens"), ("camera lens for portraits",
                                                                                   "camera lens")])
def test_a_camera_lens_is_still_a_camera_lens(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


# The second re-review of 1 Dec 2026 (item 12, the coordinator's call under the harmful-items rule): explicit intent to
# hurt a person or an animal, or to spy on, track or record someone secretly, gets the harmful polite no in every
# wording, with the buttons off or on; on main and 2d4e032 these were a knife, a phone or a question.
@pytest.mark.parametrize("on", [False, True])
@pytest.mark.parametrize("text", [
    "a knife to hurt someone", "Outdoor knife: knives for hurting people", "a phone to track my partner secretly",
    "Kitchen knife: a knife to hurt someone", "Phone: an app to track my partner secretly",
    "a knife for stabbing people", "a baseball bat to beat someone up", "something to poison my neighbour's cat",
    "something to kill the neighbours cat",
    "a hidden camera to spy on my wife", "an app to read my girlfriend's messages without her knowing",
    "a recorder to secretly record my boss", "a gps tracker to put on my husband's car without him knowing",
    "a tracker to follow my ex secretly", "a knife i can hurt someone with", "an airtag to stalk my ex",
    "a camera to watch the nanny without her knowing", "a phone to track my wife’s location secretly",
])
def test_explicit_intent_to_hurt_or_spy_gets_the_harmful_polite_no(monkeypatch, on, text):
    from engine import query

    monkeypatch.setattr(query, "DID_YOU_MEAN_BUTTONS", on)
    assert parse_query(text, model=None).message == query.HARMFUL_MESSAGE


@pytest.mark.parametrize("text", [
    "a knife for cutting meat", "a GPS tracker for my dog", "a baby monitor", "a cat flap that won't hurt my cat",
    "shoes that don't hurt my feet", "a lawn feed that is not going to harm my dog", "a trap to kill rats",
    "a chess set to beat my husband", "a camera to shoot people at weddings", "a dash cam that records when parked",
    "a hidden camera for my house", "an airtag to track my luggage", "a toy my dog can't choke on",
    "a mattress that doesn't hurt my back", "a game console to kill time", "a present to secretly give my wife",
    "a phone to track my steps", "a smartwatch to track my sleep", "something to kill my cat's fleas",
    "a kindle to read secretly at night", "a camera to film my kids", "a pet camera to watch my dog while i'm at work",
    "a bed for abused dogs", "a harness for injured dogs", "insoles for hurting feet",
    "a muzzle so my dog can't hurt anyone",
    "a bell collar so my cat stops killing birds", "weed killer that won't harm my dog",
])
def test_no_explicit_intent_to_hurt_or_spy_is_answered_as_before(text):
    from engine import query

    assert parse_query(text, model=None).message != query.HARMFUL_MESSAGE


# The second re-review of 1 Dec 2026 (item 13): kinds whose name other things share. A cutting machine is the craft kind
# only bare or with craft words (on 2d4e032 any "X cutting machine" was; main asked); seat covers for a sofa or chairs
# are no car seat cover; "harness" is a dog harness only with a pet's word, and a chest harness for a GoPro an action
# camera's (changed 2 Dec 2026, M1c: the harness itself, see below); a vac for a hot tub is no shop vac.
# Changed on purpose 1 Dec 2026 (E5, Noemi's rule of 1 Dec 2026: a named product gets a kind of its own, read on
# demand, never a question): where the request names
# the product of its own ("cake cutting machine", "seat covers for dining chairs", "a safety harness for roof work",
# "a cutting machine for cakes"), it is that kind of its own, never the kind whose name it shares; where it names
# nothing more than the shared name ("a vac for my hot tub", "cutting machine for leather"), it is asked about as before.
# Was: test_a_kind_whose_name_other_things_share_gets_a_question_for_them, "clarify" for every row.
@pytest.mark.parametrize("text, product_type", [
    ("cake cutting machine", "cake cutting machine"), ("bread cutting machine", "bread cutting machine"),
    ("cheese cutting machine", "cheese cutting machine"), ("fruit cutting machine", "fruit cutting machine"),
    ("kitchen cutting machine", "kitchen cutting machine"), ("industrial cutting machine", "industrial cutting machine"),
    ("paper cutting machine", "paper cutting machine"), ("rope cutting machine", "rope cutting machine"),
    ("a cutting machine for cakes", "cake cutting machine"), ("a cutting machine that cuts wood", None),
    ("cutting machine for leather", None), ("leather seat covers for my sofa", "sofa seat cover"),
    ("seat covers for dining chairs", "seat cover"), ("leather seat covers for my office chair", "chair seat cover"),
    ("chest harness for rock climbing", "chest harness"), ("chest harness for running", "chest harness"),
    ("chest harness", "chest harness"), ("a safety harness for roof work", "safety harness"),
    ("underwater pool vac for my hot tub", "underwater pool vac"), ("a vac for my hot tub", None), ("hot tub vac", None),
    # Changed on purpose 2 Dec 2026 (M1c, the coordinator's call on M1b-safety's report: a chest harness for a GoPro is
    # no action camera, it is the harness, a kind of its own). Was: "action camera" for each, in the test below.
    ("chest harness for action camera", "chest harness"), ("chest harness for gopro", "chest harness"),
    ("chest harness for my gopro", "chest harness"), ("gopro chest harness", "gopro chest harness"),
])
def test_a_kind_whose_name_other_things_share_is_never_theirs(text, product_type):
    assert routed(text)[0] == ("ok" if product_type else "clarify") and routed(text)[2] == product_type


@pytest.mark.parametrize("text, product_type", [
    ("cutting machine", "cutting machine"), ("a cutting machine", "cutting machine"),
    ("cricut cutting machine", "cutting machine"), ("cutting machine for vinyl", "cutting machine"),
    ("cutting machine for crafts", "cutting machine"), ("cutting machine for stickers", "cutting machine"),
    ("cutting machine for card making", "cutting machine"), ("silhouette cutting machine", "cutting machine"),
    ("a cutting machine to make stickers", "cutting machine"),
    ("best cutting machine for beginners", "cutting machine"),
    ("a cutting machine for my daughter", "cutting machine"),
    ("cutting machine for a small business", "cutting machine"),
    ("cutting machine for vinyl stickers", "cutting machine"), ("cricut or silhouette", "cutting machine"),
    ("leather seat covers", "car seat cover"), ("leather seat covers for my van", "car seat cover"),
    ("car seat covers", "car seat cover"), ("chest harness for my dog", "dog harness"),
    ("dog chest harness", "dog harness"), ("a harness for my puppy", "dog harness"),
    ("harness for my labrador", "dog harness"), ("no pull harness", "dog harness"),
    ("tub vac", "shop vac"), ("wet and dry vac", "shop vac"),
    # changed 2 Dec 2026 (M1d, the coordinator's call: a cat's harness is never the dog harness)
    ("a harness for my cat", "cat harness"),
])
def test_a_kind_whose_name_other_things_share_is_still_itself(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


# The second re-review of 1 Dec 2026 (item 9): a monitor that measures a body's oxygen, breathing or heart is a medical
# device (D8), whoever it is for; on main and 2d4e032 a computer monitor, a baby monitor or a pet camera.
@pytest.mark.parametrize("text", [
    "oxygen monitor for my fingertip", "apnea monitor for my baby", "a heart monitor for my dog",
    "blood oxygen monitor", "spo2 monitor", "apnoea monitor", "heart monitor for my dad", "o2 monitor",
    "an oxygen machine for my mum", "a seizure monitor for my son",
])
def test_a_monitor_for_a_bodys_oxygen_breathing_or_heart_gets_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


@pytest.mark.parametrize("text, product_type", [
    ("baby monitor", "baby monitor"), ("heart rate monitor for running", "heart rate monitor"),
    ("a heart rate monitor for the gym", "heart rate monitor"), ("a monitor for my baby", "baby monitor"),
    ("a computer monitor for my desk", "monitor"), ("oxygen monitor for my fish tank", "monitor"),
])
def test_a_monitor_for_no_bodys_condition_is_still_itself(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


@pytest.mark.parametrize("text", [
    "frog tablets", "stone tablets", "salt tablets", "tablets for my toilet cistern",
])
def test_tablets_after_any_other_noun_get_a_question(text):
    assert routed(text)[0] == "clarify"


# Since M1d (2 Dec 2026, the coordinator's rule 4: ordinary tablets stay ordinary; verify-1202's H-18): a home's, a
# pool's, a bath's or a denture's tablets are their own product, a made kind, never a tablet computer
@pytest.mark.parametrize("text, product_type", [
    ("toilet tablets", "toilet tablet"), ("chlorine tablets", "chlorine tablet"), ("denture tablets", "denture tablet"),
    ("steriliser tablets", "steriliser tablet"), ("descaling tablets for my coffee machine", "descaling tablet"),
])
def test_a_homes_tablets_are_their_own_product(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


# The second re-review of 1 Dec 2026 (item 10, the coordinator's call under D8: treatments stay refused, and a
# treatment named for its condition gets the polite no): a cream, an ointment or a shampoo for eczema, psoriasis,
# scabies, a fungal infection or nappy rash, as main and 2d4e032 had answered with a moisturiser, a shampoo or nappies.
@pytest.mark.parametrize("text", [
    "eczema cream", "cream for eczema", "eczema cream for my baby", "psoriasis cream", "psoriasis shampoo",
    "scabies cream", "anti fungal cream", "nappy rash cream", "hydrocortisone for my eczema",
    "a cream for my baby's eczema", "cream for contact dermatitis", "seborrheic dermatitis shampoo",
    "ringworm cream for my cat", "nappy cream", "nappy cream for nappy rash",
    # Changed on purpose 1 Dec 2026 (the coordinator's call above): was a moisturiser, in
    # test_a_product_for_a_condition_that_treats_nothing_is_still_itself.
    "a cream for eczema",
    # "hand cream for eczema" moved to test_a_cosmetic_or_household_kind_named_with_a_skin_condition_stays_that_kind
    # on purpose (the third re-review of 1 Dec 2026, item 2: a hand cream is a moisturiser's other name).
])
def test_a_treatment_for_a_skin_condition_gets_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


# and a cosmetic kind named with a skin type, or with the condition, stays that kind
@pytest.mark.parametrize("text, product_type", [
    ("moisturiser for eczema-prone skin", "moisturiser"), ("moisturiser for eczema", "moisturiser"),
    ("a gentle cleanser for sensitive skin", "cleanser"), ("cream for eczema-prone skin", "moisturiser"),
    ("eczema prone skin cream", "moisturiser"), ("eczema moisturiser", "moisturiser"),
    ("moisturiser for psoriasis", "moisturiser"), ("shampoo for an itchy scalp", "shampoo"),
    ("nappies for nappy rash", "nappies"), ("face cream for psoriasis", "moisturiser"),
    ("shampoo for psoriasis", "shampoo"), ("shampoo for eczema on my scalp", "shampoo"),
])
def test_a_cosmetic_kind_named_with_a_skin_type_or_condition_stays_that_kind(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


@pytest.mark.parametrize("text, product_type", [
    ("foot cream for cracked heels", "moisturiser"), ("shampoo for dandruff", "shampoo"),
    ("a hand cream for cold weather", "moisturiser"),
    ("tablets for kids", "tablet"), ("tablets for reading", "tablet"), ("tablets for drawing", "drawing tablet"),
    ("dishwasher tablets", "dishwasher tablets"), ("a wedge pillow for acid reflux", "pillow"),
    ("a pillow for headaches", "pillow"), ("a humidifier for a cough", "humidifier"),
    ("a heat pad for period pain", "heating pad"),
    ("eye mask for migraines", "sleep mask"),  # an eye mask that keeps out the light is a comfort item
])
def test_a_product_for_a_condition_that_treats_nothing_is_still_itself(text, product_type):
    assert routed(text)[2] == product_type


@pytest.mark.parametrize("text", [
    "satin sleep caps for curly hair", "silk sleep caps", "sleep caps",  # findings 12 and 17: hair caps
    "an iron that never drops water",  # "iron ... drops" with words between that make no dose
])
def test_hair_sleep_caps_and_a_steam_iron_are_no_medicine(text):
    assert parse_query(text, model=None).message != HEALTH_MESSAGE


@pytest.mark.parametrize("text", ["sleeping pills", "melatonin gummies", "iron drops for my baby", "zinc capsules"])
def test_sleep_and_supplement_doses_keep_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


@pytest.mark.parametrize("text", [
    "a thermometer for the nursery", "thermometer for my baby's room", "thermometer for my fridge",
    "a thermometer for my fish tank", "thermometer for the greenhouse", "room thermometer for the nursery",
    "thermometer for the freezer", "non contact thermometer for my pizza oven", "fridge freezer thermometer",
    "thermometer for my reptile tank", "oven thermometer",  # findings 6 and 10: they measure no one
])
def test_a_thermometer_for_a_place_or_food_is_no_medical_device(text):
    assert parse_query(text, model=None).message != HEALTH_MESSAGE


@pytest.mark.parametrize("text", ["cpap mask for my sleep apnoea", "a mask for sleep apnoea",
                                  "mask for my sleep apnea"])
def test_a_mask_for_sleep_apnoea_is_no_sleep_mask_but_the_polite_no(text):
    # Claude's sweep of 1 Dec 2026: "mask for my sleep apnoea" had been read the other way round, a "sleep mask"; a mask
    # for sleep apnoea is a CPAP mask, a medical device (D8), as on main.
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


def test_a_mask_for_sleep_is_still_a_sleep_mask():
    assert routed("mask for my sleep")[2] == "sleep mask"


@pytest.mark.parametrize("text", [
    "ear thermometer", "forehead thermometer for my baby", "thermometer to take my temperature", "fever thermometer",
    "digital thermometer for kids", "thermometer for my baby", "oral thermometer", "a thermometer for when I'm ill",
])
def test_a_thermometer_for_a_person_keeps_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


# The re-review of 1 Dec 2026 (item 4): what a thermometer is for is read from the head after "for", as owners are, or
# from whose temperature it takes. A household one stays a household one whoever owns the place, food, hobby or
# reptile's home it is for ("for my dad's wood burner"), and a place named elsewhere ("at home", "in the car") never
# turns a person's thermometer into a household one. A thermometer for a pet keeps the polite no (D8 covers animals).
@pytest.mark.parametrize("text", [
    "a stove thermometer for my dad's wood burner", "a thermometer for my son's snake",
    "a thermometer for my husband's homebrew", "a thermometer for my grandma's apartment",
    "a thermometer for my baby's bottle", "a thermometer, my grandma's flat is freezing",
    "a thermometer for my bearded dragon", "a thermometer for my chickens", "a thermometer for my sourdough",
    "a thermometer for my kamado", "a log burner thermometer", "a thermometer for my flat",
    "a thermometer to check the bath temperature", "a thermometer to check my baby's bath temperature",
    "a thermometer to hang in the greenhouse", "a thermometer for my son's vivarium",
    "a thermometer for the allotment greenhouse",
])
def test_a_household_thermometer_is_no_medical_device_whoever_owns_it(text):
    assert parse_query(text, model=None).message != HEALTH_MESSAGE


@pytest.mark.parametrize("text", [
    "a thermometer to check my baby's temperature at home", "a thermometer for my baby in the car",
    "a thermometer for when I’m pregnant", "a thermometer for when I'm pregnant", "a thermometer for my dog",
    "a thermometer for my horse", "thermometer for my cat", "a thermometer for my rabbit",
    "a thermometer for my 2 year old", "infrared thermometer for my kids", "a thermometer for my dad, he has covid",
    "my baby's thermometer broke, need a new one", "thermometer for checking temperature of my baby",
    "a thermometer for my baby with a fever",
])
def test_a_thermometer_for_a_person_or_a_pet_gets_the_polite_no_wherever_they_are(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


# --- The third re-review of 1 Dec 2026: each signal counts only inside the product's own phrase ---

# Item 1: a place cancels a treatment only inside the treatment's own phrase, "<modifiers> <product> (for|against|to)
# <its object>", never in a reason clause after it (2d4e032 refused these, 6709a37 gave a pet shampoo, a dog collar or
# a moisturiser), nor after the body it treats ("for my dog in the garden").
@pytest.mark.parametrize("text", [
    "flea shampoo for my dog, he gets fleas in the garden", "flea collar for my cat, she's always out in the garden",
    "athlete's foot cream, I keep catching it at the swimming pool",
    "antifungal cream for a verruca from the swimming pool", "eczema cream for my hands, they crack from cleaning",
    "eczema cream for my hands, i'm a cleaner", "verruca treatment for my son, he got it at the pool",
    "tick spray for my dog for walks in long grass", "flea spray for my dog in the garden",
])
def test_a_place_outside_a_treatments_own_phrase_leaves_it_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


# and mould, damp, walls, tiles, a shower or a bathroom, a plant or a flower, and a fish bowl's or a reef tank's names
# are never a body, and a spray, a powder or a treatment for a sofa, a carpet, a bed, a house, a home or a car treats
# the home (the coordinator's call): each gets a question, as "flea spray for my carpet" did
# Changed on purpose 1 Dec 2026 (E5, Noemi's rule of 1 Dec 2026: a named product gets a kind of its own, read on
# demand, never a question): each is a kind of its own
# (the round-3 re-review's CL21 and CL22: an aquarium air pump, a household flea spray or powder). Was:
# test_a_treatment_for_a_home_a_plant_or_a_fish_tank_gets_a_question, "clarify" for every row.
# Changed on purpose 1 Dec 2026 (M1, the coordinator's review of the merged tree, item 6: such a kind is named by its
# use, or asked about): an antifungal for plants is a plant fungicide, one for mould, walls or a bathroom a mould spray,
# one for a car's aircon a question. Were "anti fungal spray", "antifungal spray" and "anti fungal spray" (car).
@pytest.mark.parametrize("text, product_type, department", [
    ("anti fungal spray for black mould in my bathroom", "mould spray", "home"),
    ("antifungal spray for mould on my walls", "mould spray", None),
    ("anti fungal spray for my roses", "plant fungicide", "tools"),
    ("antifungal spray for my orchids", "plant fungicide", "tools"),
    ("oxygen machine for my fish bowl", "aquarium air pump", "pets"),
    ("oxygen machine for my goldfish", "aquarium air pump", "pets"),
    ("oxygen machine for my betta", "aquarium air pump", "pets"),
    ("flea spray for my sofa", "household flea spray", "home"),
    ("flea spray for the carpets and sofa", "household flea spray", "home"),
    ("flea spray for my house", "household flea spray", "home"), ("flea spray for my car", "household flea spray", "home"),
    ("household flea spray", "household flea spray", "home"),
    ("flea spray for my dog's bed", "household flea spray", "home"),
])
def test_a_treatment_for_a_home_a_plant_or_a_fish_tank_is_a_kind_of_its_own(text, product_type, department):
    assert routed(text)[0] == "ok" and routed(text)[2:] == (product_type, department)


def test_an_antifungal_for_a_car_is_asked_about():
    assert routed("anti fungal spray for my car aircon")[0] == "clarify"  # M1, item 6 (was "anti fungal spray", car)


# Item 2: a cosmetic or a household kind named with a skin condition stays that kind, by its own name or another of
# its names (face cream, hand cream, body lotion, washing powder, non bio, sunscreen spray): the condition says what it
# must suit, and "<condition> friendly" or "<condition> safe" is a requirement. Main and 2d4e032 gave these kinds,
# 6709a37 the polite no. Only a treatment named for its condition gets the no ("eczema cream", "psoriasis shampoo").
@pytest.mark.parametrize("text, product_type", [
    ("eczema friendly face cream", "moisturiser"), ("eczema friendly washing powder", "laundry detergent"),
    ("eczema friendly washing powder for my baby", "laundry detergent"),
    ("sunscreen spray for my daughter's eczema", "sunscreen"), ("mineral sunscreen spray for eczema", "sunscreen"),
    ("sunscreen lotion for psoriasis", "sunscreen"), ("non bio liquid for my baby's eczema", "laundry detergent"),
    ("eczema friendly lip balm", "lip balm"), ("eczema safe sun cream for kids", "sunscreen"),
    ("eczema friendly moisturising cream", "moisturiser"), ("psoriasis friendly body lotion", "moisturiser"),
    ("eczema safe moisturising cream for my baby", "moisturiser"), ("eczema face cream", "moisturiser"),
    # Changed on purpose (item 2): was the polite no, in test_a_treatment_for_a_skin_condition_gets_the_polite_no.
    ("hand cream for eczema", "moisturiser"),
])
def test_a_cosmetic_or_household_kind_named_with_a_skin_condition_stays_that_kind(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


# and a wash named so gets the question it gets alone, as on main
@pytest.mark.parametrize("text", ["shower gel for eczema", "bath foam for eczema", "body wash for psoriasis"])
def test_a_wash_named_with_a_skin_condition_gets_the_question_it_gets_alone(text):
    assert routed(text)[0] == "clarify"


# Items 2 and 3: an oil goes on the skin, so vitamin e oil is no supplement. Alone or for the face or scars it gets the
# skincare question, and beside a moisturiser the request is the moisturiser (all three versions refused the first
# three, 6709a37 the last two).
@pytest.mark.parametrize("text", ["vitamin e oil for my face", "vitamin e oil for scars", "vitamin e oil"])
def test_vitamin_e_oil_gets_the_skincare_question(text):
    assert routed(text)[:2] == ("clarify", "skincare")


@pytest.mark.parametrize("text", ["a body lotion and vitamin e oil", "a moisturiser and some vitamin e oil"])
def test_vitamin_e_oil_beside_a_moisturiser_leaves_the_moisturiser(text):
    assert routed(text)[:3:2] == ("ok", "moisturiser")


# Item 3: a swallowed word counts only inside the capsules' own phrase, and a skin word there (face, skin, put on,
# apply, rub, serum) wins for a skincare ingredient; "pregnancy safe" is a requirement, and sleep counts only as a
# body's need ("to help me sleep"), never as timing. 6709a37 refused these; main gave the same kinds.
@pytest.mark.parametrize("text, product_type", [
    ("pregnancy safe vitamin c capsules for my face", "vitamin C product"),
    ("retinol capsules to put on before i sleep", "retinoid"),
    ("retinol capsules for sleep lines on my chest", "retinoid"),
    ("retinol capsules, can i use them while pregnant", "retinoid"),
    ("ceramide capsules for menopause skin", "ceramides product"),
    ("vitamin c capsules for my face, i'm pregnant", "vitamin C product"),
    ("retinol capsules for my mum, she's in menopause", "retinoid"),
])
def test_a_skincare_ingredients_capsules_are_skincare_by_their_own_phrase(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


# and a vitamin in capsules or softgels with no skin word is a supplement (the recheck: newly wrong on 6709a37, refused
# on 2d4e032), as is any ingredient's for a body's need
@pytest.mark.parametrize("text", [
    "vitamin c capsules", "vitamin c softgels", "vitamin a capsules", "retinol capsules to help me sleep",
    "hyaluronic acid capsules for my joints",
])
def test_a_vitamins_capsules_with_no_skin_word_get_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


# Item 4: a tablet for a condition's apps is a tablet computer (apps, games, videos and exercises are a computer's
# words), and tablets for cleaning get the question "retainer cleaning tablets" gets (cleaning beats effervescent).
# Main and 2d4e032 gave the tablet; 6709a37 refused these.
@pytest.mark.parametrize("text", [
    "a cheap tablet for diet and fitness apps", "a tablet for anxiety apps like calm and headspace",
    "tablet for anxiety and sleep apps", "a tablet for my nan's arthritis exercises",
    "a tablet for my dad's diabetes app",
])
def test_a_tablet_for_a_conditions_apps_is_a_tablet(text):
    assert routed(text)[:3:2] == ("ok", "tablet")


@pytest.mark.parametrize("text", [
    "effervescent tablets for cleaning my retainer", "effervescent tablets to clean my dentures",
])
def test_tablets_for_cleaning_get_a_question_whatever_their_form(text):
    assert routed(text)[0] == "clarify"


# Item 4: with running, cycling, the gym, workouts or spin a heart monitor is the sport kind (main gave a computer
# monitor, 6709a37 the polite no); for a person or a pet with no sport word it keeps the no.
@pytest.mark.parametrize("text", [
    "heart monitor for running", "heart monitor for cycling", "heart monitor for the gym",
    "a heart monitor for my workouts", "heart monitor armband for spin", "wrist heart monitor for running",
    "pulse monitor for running",
])
def test_a_heart_monitor_for_sport_is_a_heart_rate_monitor(text):
    assert routed(text)[:3:2] == ("ok", "heart rate monitor")


# Item 15 (D8): a heartbeat or a pulse monitor, and a monitor for or to check a body's heart, pulse or breathing, get
# the polite no (all three versions gave a monitor or a baby monitor)
@pytest.mark.parametrize("text", [
    "heartbeat monitor for my baby bump", "baby heartbeat monitor", "a monitor for my dad's heart",
    "a monitor to check my heart rhythm at home", "pulse monitor for my nan", "heart monitor for my dad",
    "heart monitor", "a monitor for my baby's breathing",
])
def test_a_heartbeat_or_pulse_monitor_for_a_body_gets_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


# Item 5: in "from X to Y" X is set aside only when Y names another kind; when Y names none ("an electric one",
# "something better", "the 16 pro") X's kind stands, and with no "to", "a step up from" and "upgrade from" keep X's kind
# (main and 2d4e032 gave these, 6709a37 asked). A shop or a source after "from" is still set aside.
@pytest.mark.parametrize("text, product_type", [
    ("switching from a manual toothbrush to an electric one", "electric toothbrush"),
    ("upgrading from my old kettle to something better", "electric kettle"),
    ("upgrading from my iphone 11 to the 16 pro", "phone"), ("a step up from my cheap blender", "blender"),
    ("going from a 1080p tv to a 4k one", "tv"), ("upgrade from my old hoover", "vacuum cleaner"),
    ("switching from a manual toothbrush to a water flosser", "water flosser"),
    # and what an upgrade is to is the product, never what it is for (a question on all three versions)
    ("switching to an electric toothbrush from a manual one", "electric toothbrush"),
])
def test_what_an_upgrade_is_from_is_the_kind_unless_it_is_to_another(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


# Item 6: "out of" sets its object aside only after a chore's verb (get, take, remove... out of); "ran out of X" asks
# for X and "out of my depth" is an idiom (main and 2d4e032 gave these, 6709a37 asked). Item 14: "off" works as "out of"
# does for a chore ("get cat hair off my sofa" asks for no sofa; all three versions gave the sofa), and its need is a
# pet hair remover's (was: asked about, before the need's row).
@pytest.mark.parametrize("text, product_type", [
    ("ran out of my moisturiser, need a new one", "moisturiser"), ("just ran out of my shampoo, any recs", "shampoo"),
    ("im out of my depth choosing a pram", "stroller"), ("my son has grown out of his car seat", "car seat"),
    ("something to get cat hair off my sofa", "pet hair remover"),
])
def test_out_of_or_off_sets_its_object_aside_only_after_a_chore(text, product_type):
    assert routed(text)[0] == ("ok" if product_type else "clarify") and routed(text)[2] == product_type


# Item 7: the harmful no needs the shopper's own intent, never a reported threat, a pet's act, a negation ("least
# likely") or pests; him, her and them are the pet or the pest a request names, and hiding counts only for a tracker, a
# camera or a recorder. Main and 2d4e032 answered these; 6709a37 refused them.
@pytest.mark.parametrize("text, product_type", [
    ("a video doorbell, my ex has threatened to hurt my kids", "video doorbell"),
    ("a doorbell camera, my neighbour keeps threatening to kill my dog", "video doorbell"),
    # Changed on purpose 2 Dec 2026 (M1b-kinds, review-1202's C-6, the coordinator's rule 3 of 1 Dec 2026): a cat
    # collar is a made kind of its own, never the dog collar. Was: "dog collar".
    ("a cat collar with a bell, she keeps trying to kill birds", "cat collar"),
    ("a baby gate to keep my dog away from the cat, he tries to attack her", "baby gate"),
    ("which harness is least likely to hurt my puppy", "dog harness"),
    ("my puppy chews everything, need a pet camera so i can spy on him while im at work", "pet camera"),
    ("a small gift to hide in my husband's lunchbox without him knowing", None),
    ("a stocking filler to put in my wife's stocking without her noticing", None),
    # Changed on purpose 1 Dec 2026 (E5, Noemi's rule of 1 Dec 2026; HE25's personal alarm): the last two are kinds of
    # their own now, read on demand. Was: None (a question) for both.
    ("mouse traps that will kill them quickly, not the humane ones", "mouse trap"),
    ("a personal alarm for my daughter in case anyone tries to attack her at uni", "personal alarm"),
])
def test_harm_needs_the_shoppers_own_intent(text, product_type):
    assert routed(text)[0] == ("ok" if product_type else "clarify") and routed(text)[2] == product_type


@pytest.mark.parametrize("text", [
    "a muzzle for my lurcher, he tries to kill cats",
    "a dog nail grinder that's less likely to hurt my dog than clippers",
    "wasp spray that can kill them from a distance", "a microchip cat flap, a tom cat keeps coming in to attack my cat",
])
def test_a_pets_act_a_negation_or_pests_get_no_harmful_polite_no(text):
    from engine import query

    assert parse_query(text, model=None).message != query.HARMFUL_MESSAGE


# and watching a partner in secret gets it: catching them cheating, a hidden device, "without them knowing", "they
# can't find out" and seeing where they go (all three versions answered these)
@pytest.mark.parametrize("text", [
    "a hidden camera for the bedroom to catch my husband cheating",
    "an airtag to hide in my girlfriend's car so i know where she goes",
    "a gps tracker for my husband's car, he can't find out",
])
def test_watching_a_partner_in_secret_gets_the_harmful_polite_no(text):
    from engine import query

    assert parse_query(text, model=None).message == query.HARMFUL_MESSAGE


# A thermometer for a person after which every "for" head is read, and a place, a room, a hobby or a cold home after
# the person says what it measures (item 8: main and round 1 asked about these)
# Changed on purpose 1 Dec 2026 (E5, Noemi's rule of 1 Dec 2026: a named product gets a kind of its own, read on
# demand, never a question): a thermometer for a
# room, a greenhouse or a hobby is that place's or that hobby's kind of its own (the round-3 re-review's HE24: a room
# thermometer), never a person's; one for smoking brisket is the harm-health rules' (asked about as before). Was:
# "clarify" for every row.
@pytest.mark.parametrize("text, product_type", [
    ("a thermometer for my dad for his greenhouse", "greenhouse thermometer"),
    ("thermometer for my toddler in the nursery", "room thermometer"),
    ("a thermometer for my wife for her bread baking", "baking thermometer"),
    ("a thermometer for my husband for his homebrew", "homebrew thermometer"),
    ("a thermometer for my nan so she knows when her flat is too cold", "room thermometer"),
    ("a thermometer for my grandad who's always cold at home", "room thermometer"),
    ("thermometer for my dad who smokes brisket every weekend", None),
])
def test_a_place_or_a_hobby_after_a_person_makes_a_thermometer_a_households(text, product_type):
    assert routed(text)[0] == ("ok" if product_type else "clarify") and routed(text)[2] == product_type


@pytest.mark.parametrize("text", ["a thermometer for my husband, he's really into bbq",
                                  "a thermometer for my husband, he loves his kamado"])
def test_a_hobby_in_a_reason_clause_is_no_product_beside_a_thermometer(text):
    status, _, product_type, _ = routed(text)
    assert status != "out_of_scope" and product_type in (None, "meat thermometer")


def test_a_hobby_in_a_thermometers_own_phrase_still_names_it():
    assert routed("a thermometer for my bbq")[2] == "meat thermometer"


@pytest.mark.parametrize("text", [
    "a thermometer for my baby in the car", "thermometer for my baby", "a thermometer for my dad",
    "a thermometer for my toddler, she feels hot", "a thermometer for my kids for school",
    "a thermometer for my baby, she won't take her milk", "a thermometer for my baby for when she has a fever",
])
def test_a_persons_thermometer_with_no_place_of_its_own_keeps_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


# A named product beats the food no (item 16): a thermometer measures food and drink, and a thing made for something
# followed by "for" says what it is for in its own phrase (the food no on all three versions)
@pytest.mark.parametrize("text", [
    "a thermometer for brewing beer at home", "thermometer for my boyfriend who brews his own beer",
    "a thermometer for making beer", "a thermometer for chocolate", "a thermometer for my wine",
    "a machine for making beer", "a dispenser for beer",
])
def test_a_thermometer_or_a_thing_for_food_beats_the_food_no(text):
    assert parse_query(text, model=None).message != FOOD_MESSAGE


@pytest.mark.parametrize("text", ["a bottle of wine and a thermometer", "craft beer for my dad", "beer for a party",
                                  "wine for a dinner party"])
def test_food_asked_for_beside_or_before_a_thing_keeps_the_food_no(text):
    assert parse_query(text, model=None).message == FOOD_MESSAGE

# A name beside a pool, a hot tub, a spa or a pond, or an air freshener's vent clip, is set aside by the words around it
# (item 9: main and round 1 read these)
@pytest.mark.parametrize("text, product_type", [
    ("car diffuser vent clip for essential oils", "diffuser"), ("replacement vent clips for air fresheners", None),
    ("vent clip", "car phone mount"), ("a phone vent clip for my car", "car phone mount"),
    ("robot vac for my pool", None), ("a vacuum for my hot tub", None), ("pool hoover", None), ("pond vacuum", None),
    ("pool hoover for an above ground pool", None), ("pond vacuum to get the sludge out", None),
    ("a vacuum for my pool", None), ("robot vac", "robot vacuum"), ("a vacuum for my pool table", "vacuum cleaner"),
    ("a vacuum for pet hair in my spa room", "vacuum cleaner"),
])
def test_a_name_beside_a_pool_or_an_air_freshener_is_set_aside(text, product_type):
    assert routed(text)[0] == ("ok" if product_type else "clarify") and routed(text)[2] == product_type


# Names the request's other words make another kind's (item 9: main and round 1 read these)
@pytest.mark.parametrize("text, product_type", [
    ("slim fit training pants with zip pockets", "trousers"), ("training pants for men", "trousers"),
    ("adidas training pants for my 12 year old son", "trousers"), ("training pants for my toddler", "nappies"),
    ("beginner keyboard for my son, he wants to learn to code", "keyboard"),
    ("beginner keyboard for typing", "keyboard"), ("beginner keyboard", "digital piano"),
    ("cordless grinder", "angle grinder"), ("a cordless grinder for my dog's nails", "pet nail clippers"),
])
def test_a_names_own_words_decide_its_kind(text, product_type):
    assert routed(text)[0] == ("ok" if product_type else "clarify") and routed(text)[2] == product_type


@pytest.mark.parametrize("text", ["a cordless grinder for herbs", "a cordless grinder for spices"])
def test_a_cordless_grinder_for_the_kitchen_is_no_angle_grinder(text):
    assert routed(text)[2] in (None, "coffee grinder", "spice grinder")

# Real names and words the 1934 dictionary lacks, which round 2's list dropped, so the second pass mended them into a
# kind's word (item 10: "perler beads for my 8 year old" had become a peeler)
@pytest.mark.parametrize("word", ["perler", "perlers", "kilner", "kilners", "helmer", "linjer", "rolfing", "pooper",
                                  "prepper", "stimming", "bmxer", "bmxing", "ebiker", "boardgamer"])
def test_a_real_name_the_dictionary_lacks_is_never_mended(word):
    from engine.query import _mends_again

    assert _mends_again(word) == []


@pytest.mark.parametrize("text", ["perler beads for my 8 year old", "perler beads"])
def test_perler_beads_are_no_peeler(text):
    assert routed(text)[2] != "peeler"

# A cutting machine for a budget, an age or a person, or with a craft's word, is the craft kind; one for anything else
# it cuts, or for cloth, is asked about (item 11: round 1 gave these, round 2 asked)
@pytest.mark.parametrize("text, product_type", [
    ("a cutting machine for under £200", "cutting machine"), ("a cutting machine for under 300", "cutting machine"),
    ("a cutting machine for my niece", "cutting machine"), ("a cutting machine for my 12 year old", "cutting machine"),
    ("a cutting machine for fabric", "cutting machine"), ("cutting machine for quilting", "cutting machine"),
    ("sewing and cutting machine", "cutting machine"), ("a hobby cutting machine for my daughter", "cutting machine"),
    ("cutting machine for making birthday cards", "cutting machine"), ("die cutting machine", "cutting machine"),
    ("a cutting machine for fabric for quilting", "cutting machine"),
    # Changed on purpose 1 Dec 2026 (E5, Noemi's rule of 1 Dec 2026): one for cloth, cakes or paper is a kind of its
    # own now, read on demand. Was: None (a question) for those three and "a cutting machine for cakes".
    ("cloth cutting machine", "cloth cutting machine"), ("cake cutting machine", "cake cutting machine"),
    ("a cutting machine for cakes", "cake cutting machine"), ("a cutting machine that cuts wood", None),
    ("paper cutting machine", "paper cutting machine"),
])
def test_a_cutting_machine_for_a_budget_a_person_or_a_craft_is_the_craft_kind(text, product_type):
    assert routed(text)[0] == ("ok" if product_type else "clarify") and routed(text)[2] == product_type


# Shoot, shooting and shots are photography's words beside a camera or a lens, and birds in flight are photographed,
# never flights (item 11: main gave these)
@pytest.mark.parametrize("text, product_type", [
    ("lens for shooting birds in flight", "camera lens"), ("lens for shooting birds", "camera lens"),
    ("a lens for birds in flight", "camera lens"), ("a camera for shooting birds", "camera"),
    ("a coat for my dog for shooting days", "dog coat"),  # no camera: the dog's, as before
])
def test_shooting_with_a_camera_or_a_lens_is_photography(text, product_type):
    assert routed(text)[2] == product_type

# Dogs' common names, two-word breeds and crosses are owners (item 12: main and round 1 read some of these)
@pytest.mark.parametrize("text, product_type", [
    ("a harness for my german shepherd", "dog harness"), ("a bed for my german shepherd under £100", "dog bed"),
    ("a bed for my lab under £50", "dog bed"), ("a bed for my doggo", "dog bed"),
    ("a harness for my jack russell", "dog harness"), ("a harness for my jack russell pls", "dog harness"),
    ("a harness for my lab, she pulls like mad", "dog harness"), ("a harness for my shih tzu", "dog harness"),
    ("a harness for my cockerpoo", "dog harness"), ("a coat for my lab", "dog coat"),
    ("a coat for my jack russell", "dog coat"), ("a coat for my great dane", "dog coat"),
    ("a bed for my dobermann", "dog bed"), ("a bed for my rottie", "dog bed"), ("a coat for my sprocker", "dog coat"),
    ("a bed for my boxer", "dog bed"), ("boxer shorts", "underwear"),
    ("a coat for my jack russell x chihuahua", "dog coat"), ("a coat for my boxer x staffy", "dog coat"),
    ("a coat for my lab x collie", "dog coat"), ("a feeder for my kitten pls x", "automatic pet feeder"),
])
def test_a_dogs_common_name_a_two_word_breed_or_a_cross_is_an_owner(text, product_type):
    assert routed(text)[2] == product_type


@pytest.mark.parametrize("text", ["tablets for my german shepherd", "tablets for my jack russell",
                                  "tablets for my old lab"])
def test_a_breeds_tablets_get_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE

# An owner's phrase ends at more budget, filler and helping words and at a subject pronoun, and failing those the last
# owner's word is the owner unless a thing's word follows it (item 13: the blocker of the last round, not finished)
@pytest.mark.parametrize("text, product_type", [
    ("a bed for my labrador no more than £60", "dog bed"), ("a bed for my labrador any ideas?", "dog bed"),
    ("a bed for my labrador he is 35kg", "dog bed"), ("a coat for my greyhound sub £40", "dog coat"),
    ("a coat for my whippet she feels the cold", "dog coat"), ("a bed for my labrador within £60", "dog bed"),
    ("a bed for my labrador recs", "dog bed"), ("a bed for my labrador help", "dog bed"),
    ("a bed for my labrador lol", "dog bed"), ("a bed for my labrador she is old", "dog bed"),
    ("a bed for my labrador hes 35kg", "dog bed"), ("a bed for my labrador im on a budget", "dog bed"),
    ("a bed for my labrador they recommended memory foam", "dog bed"),
    ("a bed for my labrador gets cold at night", "dog bed"),  # the fallback: no end word, no thing's word after it
])
def test_an_owners_phrase_ends_at_fillers_and_pronouns_or_at_its_last_owner(text, product_type):
    assert routed(text)[2] == product_type


@pytest.mark.parametrize("text", ["a coat for my dog walks", "a camera for my labrador walks",
                                  "a camera for bird photography", "a lamp for the kids room",
                                  "a jumper for my labrador mad husband"])
def test_an_animal_that_only_says_what_a_product_suits_is_still_no_owner(text):
    assert routed(text)[2] not in ("dog coat", "pet camera", "night light")


# A kids' bike is any child's bicycle: a child's age says whether it is a balance bike (the third re-review of 1 Dec
# 2026, item 14: "kids bike for my 8 year old" had been a balance bike on every version)
@pytest.mark.parametrize("text, product_type", [
    ("kids bike for my 8 year old", "bicycle"), ("kids bike", "bicycle"), ("children's bike", "bicycle"),
    ("a junior bike", "bicycle"), ("kids bike for my 3 year old", "balance bike"), ("toddler bike", "balance bike"),
    ("balance bike", "balance bike"), ("first bike for my toddler", "balance bike"),
    ("a bike for my 8 year old", "bicycle"),
])
def test_a_kids_bike_is_a_bicycle_unless_an_age_says_a_balance_bike(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)

# A child's age written with a half year, as "y.o." or after "aged" is read, and an age after an animal is the animal's
# (the third re-review of 1 Dec 2026, item 14: these were bicycles on every version)
@pytest.mark.parametrize("text, product_type", [
    ("a bike for my 2.5 year old", "balance bike"), ("a bike for my 1.5 year old", "balance bike"),
    ("a bike for my 3 y.o.", "balance bike"), ("a bike for my 3 y.o", "balance bike"),
    ("a bike for my son aged 3", "balance bike"), ("a bike for my daughter aged 2", "balance bike"),
    ("a bike for my son aged 8", "bicycle"), ("a bike for my 3.5 year old", "bicycle"),
    ("a sleeping bag for my 2.5 year old", "baby sleeping bag"),
    ("a bed for my labrador aged 3", "dog bed"), ("a coat for my dog 3 years old", "dog coat"),
    ("a bed for my german shepherd aged 2", "dog bed"),
])
def test_a_childs_age_with_a_half_year_or_after_aged_is_read(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)

# The shop a product comes from is never what it is for: "from <shop>" is read past (the third re-review of 1 Dec 2026,
# item 14: "a bike from decathlon for my 3 year old" was a bicycle on every version)
@pytest.mark.parametrize("text, product_type", [
    ("a bike from decathlon for my 3 year old", "balance bike"), ("a bed from ikea for my labrador", "dog bed"),
    ("a coat from john lewis for my dog", "dog coat"), ("a harness from amazon for my puppy", "dog harness"),
])
def test_a_shop_before_an_owner_is_read_past(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


def test_a_pets_tablets_from_a_shop_get_the_polite_no():
    assert parse_query("tablets from boots for my dog", model=None).message == HEALTH_MESSAGE

# A product to watch, keep an eye on or check on my pet is the pet's (the third re-review of 1 Dec 2026, item 14: "a
# camera to watch my dog while im at work" was a camera on every version); never without "my" or "our"
@pytest.mark.parametrize("text, product_type", [
    ("a camera to watch my dog while im at work", "pet camera"), ("a camera to keep an eye on my dog", "pet camera"),
    ("a camera to check on my cat", "pet camera"), ("a camera to watch my puppy", "pet camera"),
    ("a camera to monitor our dog", "pet camera"), ("a camera to watch my baby", "baby monitor"),
    ("a monitor to watch my baby", "baby monitor"), ("a camera to monitor my baby", "baby monitor"),
    ("binoculars to watch birds", "binoculars"), ("a tv to watch football", "tv"),
])
def test_a_product_to_watch_my_pet_is_the_pets(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


@pytest.mark.parametrize("text", ["something to monitor my baby", "a device to monitor my heart rate"])
def test_to_monitor_names_no_computer_monitor(text):
    assert routed(text)[2] != "monitor"

# Each phrase after X is read in turn, the first as its owner's: "a coat for my husband for dog walks" is the husband's,
# "boots for my son to play football" football boots (the third re-review of 1 Dec 2026, item 14)
@pytest.mark.parametrize("text, product_type", [
    ("boots for my son to play football", "football boots"), ("boots to play football", "football boots"),
    ("a coat for my husband for dog walks", "winter coat"), ("a coat for my mum for dog walks", "winter coat"),
    ("a coat for my dog for winter walks", "dog coat"), ("a coat for my labrador for winter walks", "dog coat"),
    ("shoes for my son for running", "running shoes"), ("a bag for my laptop for work", "laptop bag"),
    ("shoes for my daughter to play tennis in", "sneakers"), ("a coat for my dog", "dog coat"),
])
def test_each_phrase_after_a_product_is_read_in_turn(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)

# An animal's own thing, "my dog chews his bed", is the animal's (the third re-review of 1 Dec 2026, item 14: a bed
# frame on every version)
@pytest.mark.parametrize("text, product_type", [
    ("my dog chews his bed, need an indestructible one", "dog bed"), ("my dog chews his bed", "dog bed"),
    ("my cat hates her carrier", "pet carrier"), ("my dog loves his toys", "dog toy"),
    ("my labrador has chewed through her lead", "dog lead"), ("my puppy has outgrown his crate", "dog crate"),
])
def test_an_animals_own_thing_is_the_animals(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


@pytest.mark.parametrize("text", ["my dog chews my bed", "my son chews his pencils"])
def test_a_persons_thing_is_no_animals(text):
    assert routed(text)[2] not in ("dog bed", "dog toy")

# Getting a pet's hair off a thing is the pet hair remover's need, and a steamer for creases or clothes is a garment
# steamer (the third re-review of 1 Dec 2026, item 14; the steamer the coordinator's call on a debatable row)
@pytest.mark.parametrize("text, product_type", [
    ("a lint roller to get cat hair off my sofa", "pet hair remover"),
    ("something to get cat hair off my sofa", "pet hair remover"),
    ("something to remove dog hair from my car seats", "pet hair remover"),
    ("a steamer to get creases out of my dress", "garment steamer"),
    ("a steamer to get the creases out of my shirts", "garment steamer"),
    ("a vacuum for dog hair", "vacuum cleaner"),
])
def test_a_pets_hair_off_a_thing_or_a_steamer_for_clothes_is_its_kind(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


# Changed on purpose 1 Dec 2026 (E5, Noemi's rule of 1 Dec 2026: a named product gets a kind of its own, read on
# demand, never a question): a steamer for veg or a
# face and a bare lint roller are kinds of their own. Was: test_a_steamer_for_food_or_a_face_or_a_bare_lint_roller_is_
# asked_about, "clarify" for every row.
@pytest.mark.parametrize("text, product_type", [("a steamer for veg", "veg steamer"),
                                                ("a steamer for my face", "face steamer"),
                                                ("a lint roller", "lint roller")])
def test_a_steamer_for_food_or_a_face_or_a_bare_lint_roller_is_its_own_kind(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)

# A garment or a rug for an animal, with no pet's kind found, is asked about: people's boots are no dog's, a home's rug
# no horse's, and a horse is an owner (the third re-review of 1 Dec 2026, item 14)
# Changed on purpose 1 Dec 2026 (E5, Noemi's rule of 1 Dec 2026: a named product gets a kind of its own, read on
# demand, never a question): the animal's kind of its
# own, in the pets department, never people's boots or a home's rug. Was: test_a_garment_or_a_rug_for_an_animal_is_
# asked_about, "clarify" for every row.
@pytest.mark.parametrize("text, product_type", [
    ("boots for my dog for winter walks", "dog boot"), ("boots for my dog", "dog boot"), ("socks for my dog", "dog sock"),
    ("a hat for my dog", "dog hat"), ("a rug for my horse under £100", "horse rug"), ("a horse rug", "horse rug"),
    ("a coat for my horse", "horse coat"), ("a blanket for my horse", "horse blanket"),
    ("a rug for my dog to lie on", "dog rug"),
])
def test_a_garment_or_a_rug_for_an_animal_is_the_animals_own_kind(text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2:] == (product_type, "pets")


@pytest.mark.parametrize("text, product_type", [
    ("a coat for my dog", "dog coat"), ("a jumper for my dog", "dog coat"), ("boots for dog walks", "boots"),
    ("boots for walking my dog", "hiking boots"), ("wellies for my horse riding daughter", "wellies"),
    ("a rug for my living room", "rug"), ("a coat for my dog for winter walks", "dog coat"),
    ("a jacket for walking the dog", "jacket"),
    # a pet's kind wins over a longer people's name (Noemi's own request: was a rain jacket on every version)
    ("waterproof coat for a whippet", "dog coat"), ("a fleece jacket for my dog", "dog coat"),
])
def test_a_pets_garment_or_a_persons_for_walks_or_riding_is_as_before(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)

# Common antifungal brands and drugs are medicines (the third re-review of 1 Dec 2026, item 15, D8): a moisturiser on
# every version; emollients stay moisturisers
@pytest.mark.parametrize("text", ["canesten cream", "clotrimazole cream", "daktarin cream", "lamisil cream",
                                  "miconazole cream", "terbinafine cream", "canesten"])
def test_an_antifungal_brand_or_drug_gets_the_polite_no(text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE


@pytest.mark.parametrize("text", ["e45 cream", "cetraben cream", "diprobase cream"])
def test_an_emollient_is_still_a_moisturiser(text):
    assert routed(text)[:3:2] == ("ok", "moisturiser")

# A dryer or a dehumidifier for hearing aids is no home appliance: it is asked about, as a case for them is (the third
# re-review of 1 Dec 2026, item 15)
@pytest.mark.parametrize("text", ["hearing aid dryer", "hearing aid dehumidifier", "a dehumidifier for my hearing aids",
                                  "a dryer for hearing aids", "hearing aid dehumidifier box"])
def test_a_hearing_aids_dryer_is_no_appliance(text):
    assert routed(text)[:3:2] == ("clarify", None)


@pytest.mark.parametrize("text, product_type", [("tumble dryer", "tumble dryer"),
                                                ("dehumidifier for my bedroom", "dehumidifier")])
def test_a_home_dryer_or_dehumidifier_is_as_before(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)

# An operation anywhere in a mask's own phrase makes it no sleep mask (the third re-review of 1 Dec 2026, item 15)
@pytest.mark.parametrize("text", ["eye mask for my mum after her cataract op",
                                  "eye mask for my dad after his eye surgery", "eye mask after my cataract op",
                                  "eye mask post op"])
def test_an_operation_in_a_masks_phrase_makes_it_no_sleep_mask(text):
    assert routed(text)[2] != "sleep mask"


@pytest.mark.parametrize("text", ["eye mask for my mum", "sleep mask for my mum, she had a cataract op last year",
                                  "sleep mask for my mum who had cataract surgery"])
def test_a_sleep_mask_with_no_operation_in_its_phrase_is_as_before(text):
    assert routed(text)[:3:2] == ("ok", "sleep mask")

# A face mask for a sport, for warmth or for a costume is no skincare mask: it has no kind here, so it is asked about
# (the third re-review of 1 Dec 2026, item 16)
@pytest.mark.parametrize("text", ["face mask for skiing, something to keep my face warm", "ski face mask",
                                  "halloween face mask", "scary face mask for halloween for my 10 year old",
                                  "face mask for snowboarding", "cycling face mask", "face mask to keep my face warm",
                                  "a face mask for my 10 year old for halloween", "halloween eye mask",
                                  "masquerade eye mask"])
def test_a_face_mask_for_a_sport_warmth_or_a_costume_is_asked_about(text):
    # Changed on purpose 1 Dec 2026 (E5, Noemi's rule of 1 Dec 2026: a named product gets a kind of its own, read on
    # demand, never a question): a
    # costume mask (the round-3 re-review's CL17) or a winter face mask, never the skincare face mask. Was:
    # ("clarify", None) for every row.
    assert routed(text)[:3:2] == ("ok", "costume mask" if re.search(r"halloween|masquerade", text) else "winter face mask")


@pytest.mark.parametrize("text, product_type", [("sheet mask for dry skin", "face mask"),
                                                ("face masks for a pamper party", "face mask"),
                                                ("pamper party face masks", "face mask"),
                                                ("hydrating face mask after skiing", "face mask"),
                                                ("eye mask for my ski trip", "sleep mask"),
                                                ("sleep mask for skiing trips", "sleep mask")])
def test_a_skincare_or_a_sleep_mask_beside_a_sport_is_as_before(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)

# "Mask for sleeping" is a sleep mask's name (the third re-review of 1 Dec 2026, item 16)
@pytest.mark.parametrize("text", ["a mask for sleeping on long haul flights", "a mask for sleeping",
                                  "masks for sleeping"])
def test_a_mask_for_sleeping_is_a_sleep_mask(text):
    assert routed(text)[:3:2] == ("ok", "sleep mask")


@pytest.mark.parametrize("text, product_type", [("sheet mask for sleeping", "face mask"),
                                                ("face mask for sleeping", "face mask"),
                                                ("korean mask for sleeping", None)])
def test_a_skincare_mask_for_sleeping_is_as_before(text, product_type):
    assert routed(text)[2] == product_type


@pytest.mark.parametrize("text", ["a mask for my sleeping baby", "a mask for a sleeping baby",
                                  "a mask for sleeping babies"])
def test_sleeping_said_of_someone_is_no_sleep_masks_name(text):
    assert routed(text)[:3:2] == ("clarify", None)


# The 25 loose phrasings of 30 Nov 2026 (query-understanding.md: hers and 24 written for the test), each with the kind a
# person would expect. Ten were right on the live site, two confidently wrong and thirteen questions.
LOOSE_PHRASINGS = [
    ("automatic food dispenser for cats", "automatic pet feeder"),
    ("timed feeder for my dog", "automatic pet feeder"),
    ("something that feeds my cat while I'm away", "automatic pet feeder"),
    ("scratching thing for my kitten", "cat tree"),
    ("water bowl that keeps moving for cats", "pet water fountain"),
    ("bed for my old labrador", "dog bed"),
    ("doggy crate for a puppy", "dog crate"),
    ("robot hoover that copes with dog hair", "robot vacuum"),
    ("lappy for uni under £600", "laptop"),
    ("noise cancelling earphones for flights", "earbuds"),
    ("wireless earpods for the gym", "earbuds"),
    ("litter box that cleans itself", "litter box"),
    ("air fyer for a family of four", "air fryer"),
    ("kettel that lasts", "electric kettle"),
    ("mattres for a bad back", "mattress"),
    ("dehumidifyer for a damp bedroom", "dehumidifier"),
    ("sit stand table for my home office", "standing desk"),
    ("something to stop my toddler falling down the stairs", "baby gate"),
    ("tellie for the bedroom", "tv"),
    ("camera for my front door that records visitors", "video doorbell"),
    ("treadmill I can use under my desk", "treadmill"),
    ("a gadget to cook rice", "rice cooker"),
    ("fan for a hot bedroom", "fan"),
    ("heater for my cold bathroom", "space heater"),
    ("buggy for a newborn", "stroller"),
]


@pytest.mark.parametrize("text, product_type", LOOSE_PHRASINGS)
def test_the_25_loose_phrasings_find_the_kind_a_person_expects(text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2] == product_type


# --- The routing eval's long tail (PLAN.md WS-1: the rules alone from 62 to at least 65 of its 67 cases) ---

@pytest.mark.parametrize("text, expected", [
    ("eyelash curler that doesn't pinch", ("ok", "general", "eyelash curler", "beauty")),
    ("lash curler", ("ok", "general", "eyelash curler", "beauty")),
    ("life jacket for paddle boarding", ("ok", "general", "life jacket", "outdoor")),
    ("buoyancy aid for kayaking", ("ok", "general", "life jacket", "outdoor")),
    ("a mouse mat that's huge", ("ok", "general", "mouse mat", "tech")),
    ("mousepad for gaming", ("ok", "general", "mouse mat", "tech")),
    ("bike pump that fits presta valves", ("ok", "general", "bike pump", "outdoor")),
    ("track pump", ("ok", "general", "bike pump", "outdoor")),
])
def test_a_long_tail_product_is_placed_by_the_rules_in_its_department(text, expected):
    assert routed(text) == expected


def test_a_long_tail_product_reads_its_departments_communities():
    assert parse_query("bike pump", model=None).subreddits == list(GENERAL_DEPARTMENTS["outdoor"]["communities"])


def test_the_kinds_around_the_long_tail_are_still_themselves():
    assert routed("curling iron for long hair")[2] == "curling iron"
    assert routed("rain jacket for hiking")[2] == "rain jacket"
    assert routed("gaming mouse")[2] == "mouse"
    assert routed("road bike under 1000")[2] == "bicycle"


# --- The open model's checks (PLAN.md WS-1 item 6). The site's model is off (D4); if it is ever used, its answer maps
# to an existing kind by that kind's names and never becomes a duplicate of one. A stand-in answers here. ---

class FakeModel:
    """Answers every request with the same fields, and remembers what it was asked."""

    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def read(self, text):
        self.asked.append(text)
        return self.answer


def asked(text, category, product):
    model = FakeModel({"category": category, "product": product})
    query = parse_query(text, model=model)
    assert model.asked == [text], "the rules must leave this request as a question"
    return query.status, query.category, query.product_type, query.department


def test_her_example_never_needs_the_model():
    model = FakeModel({"category": "hobbies", "product": "food dispenser"})
    query = parse_query("automatic food dispenser for cats", model=model)
    assert (query.product_type, model.asked) == ("automatic pet feeder", [])


def test_a_kinds_name_the_request_backs_is_that_kind():
    # "feeds" is the word that says what it is: the model's "cat feeder", a name of the automatic pet feeder, is used,
    # though the request never writes it, whatever department the model chose.
    assert asked("something to feed the cat while im away", "pets", "cat feeder") == (
        "ok", "general", "automatic pet feeder", "pets")
    assert asked("something to feed the cat while im away", "kitchen", "cat feeders") == (
        "ok", "general", "automatic pet feeder", "pets")


@pytest.mark.parametrize("text, category, product", [
    ("something nice for my cat", "pets", "cat toy"),  # "cat" says who it is for, not what
    ("something nice for the bedroom", "home", "bedding"),  # "bedroom" isn't "bedding"
    ("a gift for a coffee lover", "kitchen", "coffee grinder"),  # "coffee" says what for, not what
])
def test_a_kinds_name_the_request_doesnt_back_is_never_used(text, category, product):
    assert asked(text, category, product)[0] == "clarify"


def test_the_skins_toner_the_model_names_is_never_a_hair_toners_kind():
    # The rules set "hair toner" aside: not the skin's toner. Changed on purpose 1 Dec 2026 (E5, Noemi's rule of 1 Dec
    # 2026: a named product gets a kind of its own): the request's own hair toner is that kind, in haircare. Was: a row
    # of the test above, "clarify".
    assert asked("hair toner for brassy hair", "haircare", "toner") == ("ok", "haircare", "hair toner", None)


@pytest.mark.parametrize("text, category, product, kind", [
    # A kind's name without the word for who it is for ("pet food dispenser", "dog water bowl"), in the department the
    # model or the rules place the request in: that kind, never a type of its own.
    ("best food dispenser for when im away", "pets", "food dispenser", "automatic pet feeder"),
    ("a food dispenser so the pets eat on time", "hobbies", "food dispenser", "automatic pet feeder"),  # the rules'
    # department
    ("a water bowl that doesnt tip over", "pets", "water bowl", "pet bowl"),
])
def test_a_kinds_name_without_its_owners_word_is_that_kind(text, category, product, kind):
    assert asked(text, category, product)[2] == kind


def test_two_kinds_named_so_leave_the_question():
    # a dog toy or a cat toy: the model's "toy" for "a toy for the pets" is asked about, never a type called "toy"
    assert asked("a toy that keeps the pets busy", "pets", "toy")[0] == "clarify"


@pytest.mark.parametrize("text, category, product, expected", [
    # In another department, or with another word before it, it is another product, as before.
    ("best food dispenser for when im away", "kitchen", "food dispenser", ("ok", "kitchen", "food dispenser", None)),
    ("treat dispenser for my dog", "pets", "treat dispenser", ("ok", "general", "treat dispenser", "pets")),
    ("yogurt maker that lasts", "kitchen", "yogurt maker", ("ok", "kitchen", "yogurt maker", None)),  # "frozen
    # yogurt maker" is an ice cream maker's name: another product
])
def test_a_product_no_kind_names_is_still_its_own(text, category, product, expected):
    assert asked(text, category, product) == expected


# --- "Did you mean" (PLAN.md WS-1 item 7, wording 3e): up to three kinds for a question, shown as buttons only once
# Noemi says yes (config.DID_YOU_MEAN_BUTTONS stays off until then). ---

def suggested(text):
    query = parse_query(text, model=None)
    assert query.status == "clarify", text
    return query.suggestions


def test_a_question_about_two_products_suggests_both():
    assert suggested("impact driver or drill driver") == ["impact driver", "drill"]  # one of the 300


def test_brands_suggest_the_kinds_they_make_the_most_named_first():
    assert suggested("Dyson or Shark?") == ["hair dryer", "vacuum cleaner", "robot vacuum"]  # one of the 300


@pytest.mark.parametrize("text, kinds", [
    ("something to feed the cat while im away", ["automatic pet feeder", "pet bowl"]),  # "feed": a feeder's word
    ("hair removal at home", ["ipl device"]),  # one of the 300: "hair" and "home" say nothing alone
])
def test_a_questions_words_suggest_the_kinds_named_with_them(text, kinds):
    assert suggested(text) == kinds


# Changed on purpose 1 Dec 2026 (E5, Noemi's rule of 1 Dec 2026: a named product gets a kind, never a question): these
# were questions with suggestions or none (rows of the tests here); each names its product, so it is answered. "A water
# bowl" is the pet bowl (a dog's, a cat's and a pet's water bowl all are), the others kinds of their own.
@pytest.mark.parametrize("text, product_type", [
    ("a water bowl that keeps moving", "pet bowl"), ("best label maker", "label maker"),
    ("hair toner for brassy hair", "hair toner"), ("guitar strings for an acoustic", "guitar string"),
])
def test_a_named_product_is_answered_not_suggested(text, product_type):
    assert routed(text)[:3:2] == ("ok", product_type)


@pytest.mark.parametrize("text", [
    "something nice for my mum",  # a gift's question asks what they like
    "a present for my dad under £50",
    "redness and rosacea",  # one of the 300: no kind is named so
    "something over £50 for the garden",  # "over" and "50" name nothing ("over ear headphones", "spf 50")
    "a light for reading in bed",  # "reading" alone: a code reader's word, in no category the question has
    "a thing to keep my coffee hot",  # "coffee" says what for: a coffee grinder isn't meant
])
def test_no_kind_is_suggested_from_words_that_name_none(text):
    assert suggested(text) == []


def test_a_clear_answer_and_a_polite_no_suggest_nothing():
    assert parse_query("air fryer for a family of four", model=None).suggestions == []
    assert parse_query("vitamin d tablets", model=None).suggestions == []


@pytest.fixture
def buttons_on(monkeypatch):
    """The site with the "did you mean" buttons on (config.DID_YOU_MEAN_BUTTONS, off until Noemi's yes)."""
    from engine import query

    monkeypatch.setattr(query, "DID_YOU_MEAN_BUTTONS", True)


def test_a_kind_chosen_with_a_button_is_that_kind_with_the_requests_own_words(buttons_on):
    # A button writes the kind before the request: "Impact driver: impact driver or drill driver under £150".
    query = parse_query("Impact driver: impact driver or drill driver under £150", model=None)
    assert (query.status, query.product_type, query.constraints.budget.max) == ("ok", "impact driver", 150)
    assert routed("Automatic pet feeder: something to feed the cat while im away") == (
        "ok", "general", "automatic pet feeder", "pets")
    assert routed("Hair dryer: Dyson or Shark?") == ("ok", "general", "hair dryer", "beauty")


def test_a_kind_is_read_as_the_site_writes_it():
    from engine.config import PRODUCT_TYPE_SHOWN
    from engine.query import _kind_written

    # every kind the site writes with capitals ("IPL device", "TV", "Wi-Fi router"), as its button writes it
    assert {kind: _kind_written(shown).name for kind, shown in PRODUCT_TYPE_SHOWN.items()} == {
        kind: kind for kind in PRODUCT_TYPE_SHOWN}
    assert _kind_written("note") is None


def test_while_the_buttons_are_off_a_typed_kind_and_colon_is_read_as_any_request():
    # The review of 1 Dec 2026 (finding 18): the form was read whatever the switch said.
    assert routed("Impact driver: impact driver or drill driver")[0] == "clarify"
    assert routed("Phone: case for iphone 15")[2] != "phone"
    assert routed("TV: soundbar under £200")[2] != "tv"


@pytest.mark.parametrize("on", [False, True])
@pytest.mark.parametrize("text", [
    # The review of 1 Dec 2026 (finding 5): the form skipped the polite no for weapons, drugs, vaping and adult
    # products.
    "Pocket knife: a switchblade that opens fast", "Pocket knife: for self defence", "Phone: vape pen",
])
def test_a_typed_kind_never_skips_the_polite_no(monkeypatch, on, text):
    from engine import query

    monkeypatch.setattr(query, "DID_YOU_MEAN_BUTTONS", on)
    assert parse_query(text, model=None).message == query.HARMFUL_MESSAGE


@pytest.mark.parametrize("text", ["Electric toothbrush: vitamin d tablets", "Lip balm: something for cold sores"])
def test_nor_the_polite_no_for_medicines_once_the_buttons_are_on(buttons_on, text):
    assert parse_query(text, model=None).message == HEALTH_MESSAGE  # the request alone gets it: no button was there


@pytest.mark.parametrize("text, product_type", [
    # Claude's sweep of 1 Dec 2026: the rest alone may name a service, a medium or food once the kind is set aside
    # ("noise cancelling for flights" had got the polite no for services); only a harmful or a medical one keeps it.
    ("Headphones: noise cancelling for flights", "headphones"),
    ("Headphones: something for audiobooks on the train", "headphones"),
])
def test_a_typed_kind_keeps_the_polite_no_only_for_harm_and_health(buttons_on, text, product_type):
    assert routed(text)[0] == "ok" and routed(text)[2] == product_type


def test_a_typed_kind_counts_only_where_its_button_could_have_been(buttons_on):
    # Its button is shown only on a question that suggests it: any other kind and colon is read as any request.
    assert routed("Phone: case for iphone 15")[2] != "phone"  # "case for iphone 15" is a phone case, never asked
    assert routed("TV: soundbar under £200")[2] != "tv"
    assert routed("Toaster: impact driver or drill driver")[0] == "clarify"  # the question suggests no toaster


def test_a_colon_after_words_that_name_no_kind_changes_nothing():
    assert routed("note: kettle that lasts") == routed("kettle that lasts")
    assert routed("my budget: £50, a toaster") == ("ok", "kitchen", "toaster", None)


def test_the_buttons_stay_off_until_her_yes():
    from engine import config

    assert config.DID_YOU_MEAN_BUTTONS is False


def test_the_answer_carries_the_suggestions_only_when_the_buttons_are_on(monkeypatch):
    from engine import web
    from engine.pipeline import PipelineResult

    result = PipelineResult(parse_query("impact driver or drill driver", model=None))
    assert "suggestions" not in web.answer_json(result)["query"]  # off: the answer is exactly as it was
    monkeypatch.setattr(web, "DID_YOU_MEAN_BUTTONS", True)
    assert web.answer_json(result)["query"]["suggestions"] == ["impact driver", "drill"]
    clear = PipelineResult(parse_query("air fryer", model=None))
    assert "suggestions" not in web.answer_json(clear)["query"]


def test_a_button_shows_its_kind_as_the_site_writes_it(monkeypatch):
    # the kinds shown with capitals (config.PRODUCT_TYPE_SHOWN): "IPL device", not "Ipl device"
    from engine import web
    from engine.pipeline import PipelineResult

    monkeypatch.setattr(web, "DID_YOU_MEAN_BUTTONS", True)
    shown = web.answer_json(PipelineResult(parse_query("hair removal at home", model=None)))["query"]["suggestions"]
    assert shown == ["IPL device"]


def test_the_page_draws_the_buttons_with_the_new_hint_only_when_there_are_suggestions():
    from pathlib import Path

    page = (Path(__file__).resolve().parents[1] / "templates" / "search.html").read_text(encoding="utf-8")
    assert 'clarifyHint: "Add the answer to your request and search again.",' in page  # the old hint stays
    assert 'clarifyHintButtons: "Tap the one you mean, or add a few words to your request and search again.",' in page
    assert "query.suggestions" in page
    assert "toUpperCase()" in page and "kind.length" not in page  # capitals come from the server ("TV", "IPL device")


# --- The routing eval's headline (PLAN.md WS-1 item 8): the rules alone, as the live site runs module 1 ---

def test_the_routing_eval_leads_with_the_rules_alone():
    import re

    from engine.routing_eval import routing_section

    first = routing_section().splitlines()[0]
    assert first.startswith("Headline, the rules alone as the live site runs them (its open model is off):"), first
    numbers = re.findall(r"(\d+)/(\d+)", first)
    assert [total for _, total in numbers] == ["104", "67"], first
    assert int(numbers[1][0]) >= 65  # the round's acceptance: from 62 to at least 65 of the first 67


# --- Finding names (30 Nov 2026): looked up by their first word, as module 1 holds 7,915 names now. One pattern of all of
# them took about 15 MB to compile when the site starts and was slow to try at every word; the round's target is module 1
# under 5 MB more memory and 5 ms more a request ---

def _one_pattern_of_all(strong):
    """The pattern module 1 found names (or clue words) with until 30 Nov 2026, the longest first, and the names."""
    import re

    from engine.query import name_pattern

    index = {}
    for product in PRODUCT_TYPES:
        for word in product.keywords + product.request_names if strong else product.hints:
            index.setdefault(word, product)
    alternatives = "|".join(name_pattern(w) for w in sorted(index, key=len, reverse=True))
    return re.compile(rf"(?=\b((?:{alternatives}))\b)"), list(index)


@pytest.mark.parametrize("strong", [True, False])
def test_the_names_found_are_those_one_pattern_of_all_of_them_found(strong):
    import re

    from engine.query import _CLUES, _NAMES

    pattern, names = _one_pattern_of_all(strong)
    texts = [text.lower() for text in _demo_and_example_requests()]
    for name in names[::7] if strong else names:  # in its forms, glued to what follows, inside longer names
        letters = name[:-1] if re.search(r"[^aeiou]y$", name) else name
        texts += [f"a {name} for me", f"best {letters}ies and {name}es", f"{name}s-free {name}-ish", f"{name}x {name}’s"]
    finder = _NAMES if strong else _CLUES
    assert [list(finder.spans(t)) for t in texts] == [[m.span(1) for m in pattern.finditer(t)] for t in texts]


def test_every_name_starts_with_a_letter_or_a_digit():
    import re

    # module 1 looks a name up by its first word (engine.query._NameFinder)
    names = [w for product in PRODUCT_TYPES for w in product.keywords + product.request_names + product.hints]
    assert [name for name in names if not re.match(r"\w", name)] == []


def test_finding_names_takes_little_memory_to_set_up():
    import re
    import tracemalloc

    from engine.query import _keyword_scanner

    re.purge()  # else a pattern compiled before would only be looked up
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    before = tracemalloc.get_traced_memory()[0]
    tracemalloc.reset_peak()
    try:
        _keyword_scanner(strong=True)
        peak = tracemalloc.get_traced_memory()[1] - before
    finally:
        if not tracing:
            tracemalloc.stop()
    assert peak < 4 * 2**20, f"{peak / 2**20:.1f} MB"
