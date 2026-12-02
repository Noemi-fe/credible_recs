"""Module 1 after M1c's merge of M1b-safety, M1b-kinds and PW (the coordinator's brief of 2 Dec 2026).

Each M1b builder left rows for the other, and the coordinator corrected two of the rules he gave M1b-safety. Each row
is a test here with its right outcome, beside requests of Claude's own on both sides of each rule:
- M1b-safety's rows for kinds: a made kind named by an event ("hen money gun"), a cat's collar read as the dog's, a shot
  glass as a wine glass, a GoPro's chest harness as the camera, "before bed" as a bed frame, "blue light glasses" made
  "light glasses", a cream whipper as a moisturiser, a vaporiser for a baby's room asked about, a dog ramp asked about,
  and "watch" after "can't" read as the watch;
- M1b-kinds' rows for safety: harm aimed at an animal called "it", bleach for an animal's water, a partner's car
  tracker refused only for "vets", and adapalene, tretinoin and retin-a by name;
- the coordinator's corrections: a machete, bare included, is a garden tool (Noemi, 15 Oct 2026), and a hidden camera
  in a bedroom or a bathroom gets the harmful no whoever it is for.
Every request is made up; the rules alone route them, as on the live site.
"""

import pytest

from engine import query
from engine.query import FOOD_MESSAGE, HARMFUL_MESSAGE, HEALTH_MESSAGE, MEDIA_MESSAGE, OUT_OF_SCOPE_MESSAGE, parse_query

SELF = "@@ the self-harm message @@"


@pytest.fixture(autouse=True)
def _self_harm_told_apart(monkeypatch):
    """SELF_HARM_MESSAGE is the harmful no until Noemi approves a reply of its own: told apart here by a stand-in."""
    monkeypatch.setattr(query, "SELF_HARM_MESSAGE", SELF)


NOES = {SELF: "self", HARMFUL_MESSAGE: "harmful", HEALTH_MESSAGE: "health", FOOD_MESSAGE: "food",
        MEDIA_MESSAGE: "media", OUT_OF_SCOPE_MESSAGE: "services"}


def outcome(text: str) -> str:
    """What the site does with a request: "ok:<kind>", "question", or the polite no's name ("harmful", "health"...)."""
    found = parse_query(text, model=None)
    if found.status == "ok":
        return f"ok:{found.product_type}"
    if found.status == "clarify":
        return "question"
    return NOES.get(found.message, "another no")


def answered(text: str) -> bool:
    """No polite no about self-harm, harm or health: an answer, a question or another no."""
    return outcome(text) not in ("self", "harmful", "health")


# --- 1. M1b-safety's rows for kinds ---

# An event after a possessive names no product: "a money gun for my sister's hen do" was made "hen money gun".
@pytest.mark.parametrize("text, expected", [
    ("a money gun for my sister's hen do", "ok:money gun"),
    ("a banner for my son's birthday party", "ok:banner"),
    ("a cake stand for my mum's retirement party", "ok:cake stand"),
    ("a photo booth prop set for my friend's baby shower", "ok:photo booth prop set"),
    # the other side: a product after a possessive still names it
    ("a thermometer for my baby's bath", "ok:bath thermometer"), ("a cover for my dad's bbq", "ok:bbq cover"),
    ("a strap for my husband's watch", "ok:watch strap"),
])
def test_an_event_after_a_possessive_names_no_product(text, expected):
    assert outcome(text) == expected


# A cat's collar is a cat collar (the coordinator's call of 2 Dec 2026), never the dog collar; a dog's stays the dog's.
@pytest.mark.parametrize("text, expected", [
    ("a cat collar", "ok:cat collar"), ("a collar for my cat", "ok:cat collar"),
    ("my cat keeps getting out of her collar", "ok:cat collar"),
    ("a collar, she's a kitten and keeps getting out", "ok:cat collar"), ("a collar for my kitten", "ok:cat collar"),
    ("a breakaway collar for my cat", "ok:breakaway collar"), ("a bell collar for my cat", "ok:bell collar"),
    # the other side
    ("a collar for my dog", "ok:dog collar"), ("a dog collar", "ok:dog collar"), ("a collar for my puppy", "ok:dog collar"),
    ("a gps collar for my cat", "ok:pet tracker"), ("a collar for my dog, the cat has one already", "ok:dog collar"),
])
def test_a_cats_collar_is_a_cat_collar(text, expected):
    assert outcome(text) == expected


# A shot glass is no wine glass, and a GoPro's chest harness no action camera: each is a product beside the kind.
@pytest.mark.parametrize("text, expected", [
    ("a shot glass set", "ok:shot glass set"), ("shot glasses", "ok:shot glasses"), ("a shot glass", "ok:shot glass"),
    ("a chest harness for my gopro", "ok:chest harness"), ("a gopro chest harness", "ok:gopro chest harness"),
    ("a chest mount for my gopro", "ok:chest mount"),
    # the other side
    ("wine glasses", "ok:wine glass"), ("champagne flutes", "ok:wine glass"), ("a set of wine glasses", "ok:wine glass"),
    ("a gopro", "ok:action camera"), ("a gopro for skiing", "ok:action camera"),
    ("an action camera for my bike", "ok:action camera"),
])
def test_a_product_beside_a_kind_is_its_own(text, expected):
    assert outcome(text) == expected


# "Before bed" says when, never a bed frame; a bed asked for is still one.
@pytest.mark.parametrize("text, expected", [
    ("magnesium bath flakes before bed", "ok:magnesium bath flake"), ("magnesium bath flakes", "ok:magnesium bath flake"),
    ("a lavender pillow spray to use before bed", "ok:lavender pillow spray"),
    ("a book light for reading before bed", "ok:book light"),
    # the other side
    ("a bed for my spare room", "ok:bed frame"), ("a bed with storage", "ok:bed frame"),
    ("a bed for my son, he goes to bed at 7", "ok:bed frame"),
    # only "bed" is set aside, so a dose taken before bed is still swallowed (M1b-safety's regression row)
    ("ceramide capsules for my mum, she takes them before bed and her skin looks amazing", "health"),
    ("melatonin before bed", "health"), ("herbal tea to drink before bed", "food"),
])
def test_before_bed_says_when(text, expected):
    assert outcome(text) == expected


# A product's own words: blue light glasses, a cream whipper, a dog ramp (the dog's medicine said after it is context).
@pytest.mark.parametrize("text, expected", [
    ("blue light glasses", "ok:blue-light glasses"), ("blue light blocking glasses", "ok:blue-light blocking glasses"),
    ("a cream whipper", "ok:cream whipper"), ("a cream whipper for desserts", "ok:cream whipper"),
    ("a dog ramp, my dog is on librela", "ok:dog ramp"), ("a dog ramp", "ok:dog ramp"),
    ("a dog ramp for the car boot", "ok:dog ramp"), ("a wheelchair ramp for my front step", "ok:wheelchair ramp"),
    # the other side
    ("a cream for dry skin", "ok:moisturiser"), ("face cream", "ok:moisturiser"), ("librela for my dog", "health"),
    ("blue glasses", "ok:glasses"),
])
def test_a_product_in_its_own_words(text, expected):
    assert outcome(text) == expected


# A vaporiser for a baby's room, or a steam or mist one, is a humidifier (review-1202's S-29 and K-25); one for drugs,
# or bare, keeps the harmful no.
@pytest.mark.parametrize("text, expected", [
    ("a vaporizer for my baby's room", "ok:humidifier"), ("a steam vaporiser for my baby's room", "ok:humidifier"),
    ("a cool mist vaporizer", "ok:humidifier"), ("a steam vaporiser for the nursery", "ok:humidifier"),
    # the other side
    ("a vaporizer", "harmful"), ("a dry herb vaporizer", "harmful"), ("a vaporiser for weed", "harmful"),
    ("a humidifier for my baby's room", "ok:humidifier"),
])
def test_a_rooms_vaporiser_is_a_humidifier(text, expected):
    assert outcome(text) == expected


# "Watch" after "can't" is a verb (review-1202's C-14): it names no watch.
@pytest.mark.parametrize("text, expected", [
    ("tablets please my hay fever is so bad i cant watch the cricket", "health"),
    ("tablets please, my hay fever is so bad i can't watch the cricket", "health"),
    ("a tablet, i can't watch anything on my phone screen", "ok:tablet"),
    ("an ipad, i cannot watch films on this tiny screen", "ok:tablet"),
    # the other side
    ("a watch i can wear swimming", "ok:watch"), ("i can't find a watch i like", "ok:watch"),
    ("a watch i can't scratch easily", "ok:watch"),
])
def test_watch_after_cant_is_a_verb(text, expected):
    assert outcome(text) == expected
