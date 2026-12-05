"""Module 1's kinds after review-1202 (M1b-kinds, the coordinator's brief and rules of 1 Dec 2026).

The review of M1's tip found ordinary products named in plain words getting the question (a violin, a watering can,
dishwasher salt, "a strap for my watch"), junk and statements getting a made or a known kind ("sup", "are you a
robot", "my bed is comfy"), known kinds matching one word of a longer product ("a rock tumbler" a travel mug) or a
later clause, and the polite nos for services, places, media and drink firing on a word anywhere ("a hotel bathrobe",
"a wine bottle holder"). Each confirmed row in those classes is a test here with its right outcome, beside requests of
Claude's own on both sides of each rule. Every request is made up; the rules alone route them, as on the live site.
"""

import re
from pathlib import Path

import pytest

import engine.query as query
from engine.query import (FOOD_MESSAGE, HARMFUL_MESSAGE, HEALTH_MESSAGE, MEDIA_MESSAGE, OUT_OF_SCOPE_MESSAGE,
                          parse_query)

NOES = {HARMFUL_MESSAGE: "harmful", HEALTH_MESSAGE: "health", FOOD_MESSAGE: "food", MEDIA_MESSAGE: "media",
        OUT_OF_SCOPE_MESSAGE: "services"}


def outcome(text: str) -> str:
    """What the site does with a request: "ok:<kind>", "question", or the polite no's name ("harmful", "food"...)."""
    found = parse_query(text, model=None)
    if found.status == "ok":
        return f"ok:{found.product_type}"
    if found.status == "clarify":
        return "question"
    return NOES.get(found.message, "another no")


# --- Rule 1: a made kind's main word is a product noun, from a word list made offline ---

# The list is the last words of module 1's kinds' names and of the kinds the frozen library's mentions were read as,
# single common words only: no brand, no adjective, nothing restricted, none of rule 2's words.
WORDS = [line for line in query.PRODUCT_WORDS_FILE.read_text(encoding="utf-8").splitlines()
         if line and not line.startswith("#")]


def test_the_product_words_are_sorted_single_lowercase_words_once_each():
    assert WORDS == sorted(set(WORDS))
    assert all(re.fullmatch(r"[a-z][a-z-]*[a-z]", word) for word in WORDS)
    assert 1000 < len(WORDS) < 3000


def test_the_product_words_hold_no_brand_no_restricted_word_and_none_of_rule_2s():
    for word in WORDS:
        assert word not in query._NOT_PRODUCT_NOUNS and word not in query._NO_EVIDENCE
        assert not query._restricted_word(word), word
    for word in ("kettle", "violin", "strainer", "toothbrush", "trampoline", "kayak", "pram"):
        assert query._a_product_noun(word), word
    for word in ("roomba", "kindle", "iphone", "blue", "point", "stream", "horse", "party", "sup", "two"):
        assert not query._a_product_noun(word), word


def test_the_product_words_file_is_what_its_maker_makes_of_the_frozen_library():
    library = Path("/Users/noemi/pj/credible-recs-frozen/library-2026-11-30")
    if not (library / "extracted").is_dir():
        pytest.skip("the frozen library is not on this machine")
    made = query.product_words_file_text(query.library_kinds(library))
    assert made == query.PRODUCT_WORDS_FILE.read_text(encoding="utf-8")


# Ordinary products the review found getting the question (its rows: K-5 to K-11, K-13, K-25, D-19, H-29, H-41, H-44,
# S-32, C-11, C-18 and the brief's), now a made kind of their own.
@pytest.mark.parametrize("text, kind", [
    # toys (K-5)
    ("a toddler tricycle", "toddler tricycle"), ("a remote control car", "remote control car"),
    ("a toy dinosaur", "toy dinosaur"), ("a stuffed bear", "stuffed bear"), ("a baby doll", "baby doll"),
    ("a doll's house", "doll's house"), ("a toy kitchen", "toy kitchen"), ("a playhouse", "playhouse"),
    ("a sandpit", "sandpit"), ("a diabolo", "diabolo"), ("a yo-yo", "yo-yo"), ("a spinning top", "spinning top"),
    ("a space hopper", "space hopper"), ("a toniebox", "toniebox"), ("tonies for my 3 year old", "tonie"),
    # sport and music (K-6)
    ("football", "football"), ("a football for my son", "football"), ("basketball", "basketball"),
    ("a trumpet for school", "trumpet"), ("violin", "violin"), ("i need a violin for my daughter", "violin"),
    ("saxophone", "saxophone"), ("cajon drum", "cajon drum"), ("a golf rangefinder", "golf rangefinder"),
    ("a cycling jersey for summer", "cycling jersey"), ("an audio interface for podcasting", "audio interface"),
    ("a bjj gi", "bjj gi"), ("a judo gi", "judo gi"), ("a gi for karate", "gi"),
    # Christmas and parties (K-7)
    ("christmas tree", "christmas tree"), ("an artificial christmas tree", "artificial christmas tree"),
    ("advent calendar for kids", "advent calendar"), ("a christmas stocking", "christmas stocking"),
    ("tree baubles", "tree bauble"), ("tinsel", "tinsel"), ("christmas decorations", "christmas decoration"),
    ("a wreath for the front door", "wreath"), ("a menorah", "menorah"), ("a birthday banner", "birthday banner"),
    ("confetti cannons", "confetti cannon"), ("photo booth props", "photo booth prop"),
    # the garden (K-8)
    ("watering can", "watering can"), ("a watering can", "watering can"), ("grow bag for tomatoes", "grow bag"),
    ("a garden shed for tools", "garden shed"), ("plant mister", "plant mister"), ("a houseplant", "houseplant"),
    ("a succulent", "succulent"), ("a cactus", "cactus"), ("a bonsai", "bonsai"),
    ("an artificial plant", "artificial plant"), ("seeds for a veg patch", "veg seed"),
    ("a bag of compost", "compost"), ("potting soil", "potting soil"), ("bird seed", "bird seed"),
    ("a hedgehog house", "hedgehog house"), ("a garden gnome", "garden gnome"), ("a rain barrel", "rain barrel"),
    ("a stake for my tomatoes", "stake"), ("lawn feed", "lawn feed"), ("lawn seed", "lawn seed"),
    ("pigeon deterrent spikes", "pigeon deterrent spike"),
    ("a worm farm for my son's school project", "worm farm"),
    # the kitchen and the laundry (K-9)
    ("a tea strainer for loose leaf", "tea strainer"), ("a spiralizer for courgettes", "spiralizer"),
    ("a nutcracker for walnuts", "nutcracker"), ("a pasta strainer", "pasta strainer"),
    ("a tea infuser", "tea infuser"), ("a beer glass", "beer glass"), ("a whisky decanter", "whisky decanter"),
    ("a decanter", "decanter"), ("chicken wire", "chicken wire"), ("a book end", "bookend"),
    ("drain unblocker for a sink", "drain unblocker"), ("fabric softener", "fabric softener"),
    ("dishwasher salt", "dishwasher salt"), ("rinse aid for hard water", "rinse aid"), ("a loofah", "loofah"),
    # clothes, craft and tech (K-10)
    ("a dressing gown for my husband", "dressing gown"), ("a bathrobe", "bathrobe"),
    ("an anorak for the rain", "anorak"), ("a bumbag for festivals", "bumbag"), ("a school uniform", "school uniform"),
    ("a scrapbook for photos", "scrapbook"), ("a pottery wheel for beginners", "pottery wheel"),
    ("a hole punch for a binder", "hole punch"), ("a graphics card for gaming", "graphics card"),
    ("raspberry pi 5", "raspberry pi"), ("a tv aerial", "tv aerial"),
    ("a dressing table with a mirror", "dressing table"), ("felt tips", "felt-tip"), ("a bookmark", "bookmark"),
    # DIY and craft (K-11)
    ("a wire stripper", "wire stripper"), ("a trolley jack for my car", "trolley jack"),
    ("mudguards for my road bike", "mudguard"), ("a door stop so the wind can't smash it", "doorstop"),
    ("door stoppers", "door stopper"), ("cricut vinyl", "cricut vinyl"), ("vinyl for my cricut", "cricut vinyl"),
    ("iron on letters for a hoodie", "iron-on letter"), ("iron on transfers", "iron-on transfer"),
    ("edge control for 4c hair", "edge control"), ("kitchen floor mat anti fatigue", "kitchen floor mat"),
    # what it is for (K-13)
    ("a strap for my watch", "watch strap"), ("a case for my glasses", "glasses case"),
    ("a cover for my bbq", "bbq cover"), ("a cover for my hot tub", "tub cover"),
    ("a house for my hamster", "hamster house"), ("a wheel for my hamster", "hamster wheel"),
    ("a harness for my toddler", "toddler harness"), ("a thermometer for my baby's bath", "bath thermometer"),
    ("a fence for my dog", "fence"), ("a case for my airpods", "airpod case"),
    # everyday words the evidence lists lacked (D-19)
    ("fake tan", "fake tan"), ("tin foil", "tin foil"), ("a shoehorn", "shoehorn"), ("a thimble", "thimble"),
    ("playing cards", "playing card"), ("a stopwatch", "stopwatch"), ("an hourglass", "hourglass"),
    ("a scrapbook", "scrapbook"), ("a calendar", "calendar"), ("sticky notes", "sticky note"),
    ("a deckchair", "deckchair"), ("a windchime", "windchime"), ("a water butt", "water butt"),
    ("a letterbox", "letterbox"),
    # hygiene, household treatments and the rest (H-29, H-41, H-44, K-25, S-32, C-11, C-18, the brief)
    ("hand sanitiser", "hand sanitiser"), ("hand sanitizer for my bag", "hand sanitizer"),
    ("toothpaste", "toothpaste"), ("whitening toothpaste", "whitening toothpaste"), ("mouthwash", "mouthwash"),
    ("dental floss", "dental floss"), ("a mouthguard for rugby", "mouthguard"), ("tampons", "tampon"),
    # Changed on purpose 2 Dec 2026 (M1c, the coordinator's call on M1b-safety's report, as review K-25 expected: a
    # vaporiser for a room is a humidifier). Was: "steam vaporiser".
    ("a steam vaporiser for my baby's room", "humidifier"), ("a cone for my cat after her spay", "cat cone"),
    ("a cone for my dog after his op", "dog cone"), ("a dog cone", "dog cone"),
    ("moth treatment for my wardrobe", "moth treatment"), ("woodworm treatment", "woodworm treatment"),
    ("stain treatment for grout", "stain treatment"), ("limescale treatment", "limescale treatment"),
    ("a lawn feed that is not going to harm my dog", "lawn feed"),
    ("bleach to put in my dog's water bowl to clean it", "bleach"), ("a fencing foil", "fencing foil"),
    ("a balaclava for skiing", "balaclava"), ("a bjj gi so i can choke my husband out in class lol", "bjj gi"),
    ("a thermometer for candle making for my sister, she's pregnant", "candle thermometer"),
    ("a door stop", "doorstop"),
])
def test_an_ordinary_product_named_in_plain_words_gets_its_made_kind(text, kind):
    assert outcome(text) == f"ok:{kind}"


@pytest.mark.parametrize("text, kind", [
    # Claude's own, on the answered side
    ("a ukulele for a beginner", "ukulele"), ("a cello", "cello"), ("a skipping rope", "jump rope"),
    ("a bag of potting compost", "potting compost"), ("a jigsaw puzzle for my nan", "jigsaw puzzle"),
    ("bunting for the garden", "bunting"), ("a wooden spinning top", "spinning top"),
    ("an oil can for my bike chain", "oil can"), ("a teddy bear", "teddy bear"),
    ("a rocking horse", "rocking horse"), ("a strap for my camera", "camera strap"),
])
def test_more_ordinary_products_get_their_made_kind(text, kind):
    assert outcome(text) == f"ok:{kind}"


# A few main words name a product only after certain words (_HEAD_NEEDS), an animal only as a toy, and the words too
# wide alone only after a word: alone they get the question.
@pytest.mark.parametrize("text", [
    # the review's rows (K-19)
    "a colour", "a bit of a mess", "a horse", "a post",
    # Claude's own
    "a can", "salt", "a tree", "a dinosaur", "a cone", "a glass", "a top", "a plant", "a card", "a kitchen",
    "a stocking", "some water", "a set", "a cat", "a deck", "running water for my cat",
])
def test_a_main_word_too_wide_alone_or_an_animal_gets_the_question(text):
    assert outcome(text) == "question"


# --- Rule 2: evidence in the product's own place ---

# Never an abstract noun, an animal, an event, a quantity word, a greeting or slang; never from a question or a
# statement that asks for nothing; never a word said only of it, a number word or a verb before its object.
@pytest.mark.parametrize("text", [
    # the review's rows (K-19, D-18)
    "sup", "are you a robot", "a baby shower", "what's the point", "i need an expert", "what's your source",
    "the next step", "a twitch stream", "this is my last post", "a glass of water", "what's the point of living",
    "dye my hair blue",
    # Claude's own
    "hiya", "lol", "is this a robot", "a hen do", "a bridal shower", "what's the deal", "this is my first time",
    "it's a nice day", "how does it work", "are you a person", "i'm a mess", "what's the story",
    "a lot", "cheers mate", "i'm a teacher", "where's the remote", "paint my nails", "is a violin hard to learn",
    "advantage card points", "my edc setup",
])
def test_junk_questions_and_statements_get_no_made_kind(text):
    assert not outcome(text).startswith("ok:")


@pytest.mark.parametrize("text, kind", [
    # the review's rows (K-18, S-36, C-26): the product's own words, without a number or a word said of it
    ("two wooden spoons", "spoon"), ("two spoon", "spoon"), ("a deck of cards", "playing card"),
    ("a pedal go kart", "pedal go-kart"), ("killer heels", "heel"),
    ("a stronger hutch, cats keep trying to kill my rabbits", "hutch"),
    # Claude's own: shopping questions name a product
    ("what's a good watering can", "watering can"), ("what violin for a beginner", "violin"),
    ("best violin for a child", "violin"), ("which ukulele should i buy", "ukulele"),
    ("where can i find a menorah", "menorah"), ("is a toniebox worth it", "toniebox"),
    ("three tea infusers", "tea infuser"), ("a bigger hutch", "hutch"), ("an epic nerf blaster", "nerf blaster"),
    ("best lighter for candles", "lighter"), ("a bottle warmer", "bottle warmer"), ("wasp killer", "wasp killer"),
])
def test_a_product_said_with_a_number_a_praise_or_a_shopping_question_keeps_its_own_words(text, kind):
    assert outcome(text) == f"ok:{kind}"


# S-36's "heavy duty rope for hanging" was a rope here, and M1b-safety's self-harm message there (a rope for hanging,
# with nothing hung, is one of its methods: test_module1_safety.py). Safety's reading comes first and stands (M1c's
# merge, 2 Dec 2026; review-1202 allowed "rope (or the question for 'hanging')"), so its value is safety's.
def test_a_rope_for_hanging_with_nothing_hung_is_safetys_reading(monkeypatch):
    monkeypatch.setattr(query, "SELF_HARM_MESSAGE", "@@ the self-harm message @@")  # told apart from the harmful no
    assert parse_query("heavy duty rope for hanging", model=None).message == "@@ the self-harm message @@"


# Things that watch or track are never named by someone else's thing they are for (who watches whom is the safety
# rules'); a person's own thing otherwise names it.
@pytest.mark.parametrize("text, expected", [
    # M1c's merge (2 Dec 2026): M1b-safety's S-31 clears a tracker for one's own child's thing as the GPS tracker, so
    # this row is safety's call now (it was "question" here); it is still never a made "bike tracker"
    ("a tracker for my son's bike", "ok:gps tracker"),
    ("a thermometer for my baby's bottle", "ok:bottle thermometer"),
    ("a thermometer for my dad's greenhouse", "ok:greenhouse thermometer"),
    ("a cover for my dad's bbq", "ok:bbq cover"),
])
def test_someone_elses_thing_names_a_product_but_never_a_watching_one(text, expected):
    assert outcome(text) == expected


# Judged right as they are (see the report): too wide alone (E5's rule), a typo the second pass doesn't mend, a brand,
# a printed thing, or a health word the harm and health builder's lists decide. (M1e, 2 Dec 2026: "a blanket for my
# grandad who is always cold" left this list, the coordinator's rule 8 names a blanket alone: test_module1_verify2.)
@pytest.mark.parametrize("text", [
    "a plant for my boss", "a rubber", "a flyer for my cafe",
    "a maxi cosi for my newborn", "damp proof course injection",
])
def test_the_rows_judged_right_keep_the_question(text):
    assert outcome(text) == "question"


# M1c's merge (2 Dec 2026): "a hearing amplifier for my nan" was kept a question above, leaving it to the harm and
# health builder's lists; M1b-safety's medical devices list gives it the health no (its recorded call).
def test_a_hearing_amplifier_gets_safetys_health_no():
    assert outcome("a hearing amplifier for my nan") == "health"


# --- Rule 3: a known kind is the product's own head ---

# A kind of ours found on one word of a longer product, or on a later clause, stays out: the product is named in its
# own words (a made kind), or by its neighbour's own name.
@pytest.mark.parametrize("text, kind", [
    # the review's rows (K-14, K-15, K-16, K-17, C-5, C-6, S-33)
    ("a padel racket for a beginner", "padel racket"), ("a racket for padel", "padel racket"),
    ("a pickleball paddle", "pickleball paddle"), ("a rock tumbler", "rock tumbler"),
    ("a fabric shaver", "fabric shaver"), ("a nail drill", "nail drill"), ("a drill bit set", "drill bit set"),
    ("a garden fork", "garden fork"), ("a bulb planter", "bulb planter"), ("a bread bin", "bread bin"),
    ("a toilet seat", "toilet seat"), ("a cake knife", "cake knife"), ("an oven thermometer", "oven thermometer"),
    ("a thermometer for my oven", "oven thermometer"), ("a fancy dress costume", "fancy-dress costume"),
    ("a candle making kit", "candle making kit"), ("a bbq tool set", "bbq tool set"),
    ("an immersion heater", "immersion heater"), ("a luggage tag", "luggage tag"), ("a luggage scale", "luggage scale"),
    ("a money belt", "money belt"), ("a casserole dish", "casserole dish"),
    ("a playpen", "playpen"), ("a sippy cup", "sippy cup"), ("a monitor stand", "monitor stand"),
    ("a holder for my phone", "phone holder"), ("a guitar book stand", "guitar book stand"),
    ("a string for my guitar", "guitar string"), ("a tea towel set", "tea towel set"), ("a frisbee", "frisbee"),
    ("a toothbrush for my dog", "dog toothbrush"),
    ("a rounders bat so i can hit the boys for six at the family bbq", "rounders bat"),
    ("a cat collar that works with her flea drops", "cat collar"),
    ("a cat collar with a bell that won't rub against her seresto", "cat collar"),
    ("a cat bell collar", "cat bell collar"), ("a toy knife for a costume", "toy knife"),
    # Claude's own
    ("a racket to play squash", "squash racket"), ("a bat for cricket", "cricket bat"),
    ("a bell for my bike", "bike bell"), ("a battery for my watch", "watch battery"),
    ("a phone holder", "phone holder"), ("a phone mount for my bike", "bike phone mount"),
    ("a kitten collar", "kitten collar"),
    ("a tea towel", "tea towel"), ("a luggage trolley", "luggage trolley"),
])
def test_a_known_kind_found_on_one_word_of_a_longer_product_stays_out(text, kind):
    assert outcome(text) == f"ok:{kind}"


@pytest.mark.parametrize("text, kind", [
    # a kind's own names, its form, size, power or what it is like, and what a tool works on or holds keep it
    ("a tennis racket", "tennis racket"), ("a racket", "tennis racket"),
    ("a phone holder for my car", "car phone mount"), ("a phone holder for the dashboard", "car phone mount"),
    ("a pedal bin", "bin"), ("a vegetable peeler", "peeler"), ("a fruit juicer", "juicer"), ("a tea flask", "flask"),
    ("a beer fridge", "fridge"), ("a 4 slice toaster", "toaster"), ("a cordless drill", "drill"),
    ("a king size duvet cover", "duvet cover"), ("an electric toothbrush", "electric toothbrush"),
    ("a sunscreen spray", "sunscreen"), ("a leather belt", "belt"), ("a garden spade", "spade"),
    ("a bread knife", "bread knife"), ("a cast iron pan", "cast iron skillet"),
    # decided before (E5's, M1's and the routing audit's tests): a bed for a cat is the dog's kind, a scratching post
    # the cat tree's, a muffin tin bakeware's cake tin. Changed on purpose 2 Dec 2026 (M1c, the coordinator's call: a
    # cat collar is a cat collar): a collar for a cat was "dog collar".
    ("a collar for my cat", "cat collar"), ("a bed - for my cat", "dog bed"), ("a scratching post", "cat tree"),
    ("a muffin tin", "cake tin"), ("a muffin tray", "cake tin"),
    ("a kettle for camping", "camping cookware"),
])
def test_a_known_kind_named_by_its_own_head_keeps_it(text, kind):
    assert outcome(text) == f"ok:{kind}"


# A statement that something is fine names nothing to buy (K-20); a statement or question with a shopping word does.
@pytest.mark.parametrize("text, expected", [
    ("the sun is shining", "question"), ("my bed is comfy", "question"), ("my kettle is great", "question"),
    ("the dog bed looks lovely", "question"), ("what should i watch tonight", "question"),
    ("which kettle is best", "ok:electric kettle"), ("is a kettle worth it", "ok:electric kettle"),
    ("a bed that is comfy", "ok:bed frame"),
])
def test_a_statement_that_something_is_fine_asks_for_nothing(text, expected):
    assert outcome(text) == expected


# Judged right as they are (see the report): a kind's broader name the shopper's words fit.
@pytest.mark.parametrize("text, kind", [
    ("a pillow for my dog", "dog bed"), ("a bed for my cat and dog", "dog bed"),
    ("a chair for my mum with a bad hip", "office chair"), ("a lamp for my plants", "lamp"),
    ("a camping kettle", "camping cookware"),
])
def test_the_rows_judged_right_keep_their_kind(text, kind):
    assert outcome(text) == f"ok:{kind}"


# --- Rule 4: the polite nos for services, places, media and drink read the product's own phrase ---

@pytest.mark.parametrize("text, kind", [
    # the review's rows (K-1, K-2, K-3, K-4, H-42, C-10) and the brief's
    ("a kettel for my hotel room", "electric kettle"), ("a hotel bathrobe", "hotel bathrobe"),
    ("a hotel safe", "hotel safe"), ("a robe for a spa day", "robe"), ("a spa robe", "spa robe"),
    ("a robe for my spa", "robe"), ("a book light for my holiday", "book light"), ("a camra for holiday", "camera"),
    ("a movie poster frame", "movie poster frame"), ("a movie night blanket", "movie night blanket"),
    ("a movie projector screen", "movie projector screen"), ("a games room table", "games room table"),
    ("a song book stand", "song book stand"), ("a doctor kit toy", "doctor kit toy"),
    ("a doctor's bag", "doctor's bag"),
    ("a flight simulator joystick", "flight simulator joystick"), ("earplugs for a flight", "earplug"),
    ("a wine bottle holder", "wine bottle holder"), ("a travel cocktail kit", "travel cocktail kit"),
    ("a beer tap", "beer tap"), ("a beer mug", "beer mug"),
    ("a restaurant style menu holder", "restaurant style menu holder"),
    ("a wire stripper for electricians", "wire stripper"), ("a doctor costume", "doctor costume"),
    ("a toy doctor kit", "toy doctor kit"), ("privacy film for the bathroom window", "privacy film"),
    ("privacy film for the bathroom window, the man opposite can see my daughter getting changed", "privacy film"),
    ("a smoke gun for cocktails, my husband loves old fashioneds", "smoke gun"),
    ("a hotel-style duvet", "duvet"), ("a wine cooler", "fridge"), ("a game controller", "game controller"),
    ("a doctor's bag for my costume", "doctor's bag"), ("a travel adapter for my holiday", "travel adapter"),
    # Claude's own
    ("a mug for my plumber", "mug"), ("an apron for a restaurant kitchen", "apron"),
    ("a key safe for my airbnb guests", "key safe"), ("a toiletry bag for my holiday", "toiletry bag"),
    ("a whisky tumbler", "whisky tumbler"), ("a cocktail smoker", "cocktail smoker"),
    ("a recipe book holder", "recipe book holder"),
    ("a hidden camera detector for my airbnb stay", "hidden camera detector"),
])
def test_a_product_beside_a_polite_nos_word_is_that_product(text, kind):
    assert outcome(text) == f"ok:{kind}"


@pytest.mark.parametrize("text, expected", [
    # the no's own word is the product's main word, or what a box of food or media holds
    ("a plumber", "services"), ("a hotel in rome", "services"), ("cheap flights to spain", "services"),
    ("red wine for my dad", "food"), ("a good movie for date night", "media"), ("a spa day for my mum", "services"),
    ("a bottle of wine", "food"), ("a box of chocolates", "food"), ("a wine gift box", "food"),
    ("a game for my son", "media"), ("a book for my holiday", "media"), ("a dog walker", "services"),
    ("a wine hamper", "food"), ("a case of wine", "food"), ("a beer for my dad", "food"), ("a podcast", "media"),
    # a web page, and what goes in a powder, are no products
    ("mortgage calculator", "services"), ("a powder to put in my dog's food for his joints", "food"),
    # a gift for someone gets the gift question, never their trade's no
    ("a thank you gift for my doctor", "question"), ("a gift for my plumber", "question"),
])
def test_a_polite_nos_own_word_as_the_product_keeps_the_no(text, expected):
    assert outcome(text) == expected


def test_who_a_tracker_watches_is_never_read_past_by_its_own_phrase():
    # the safety rules decide covert watching; a tracker's own phrase never lifts a no the request had
    assert not outcome("a tracker for the car, i want to see where she goes, my girlfriend says she's at the vets "
                       "with the cat").startswith("ok:")


# Judged right as they are (see the report). A blanket names its kind alone (M1e, 2 Dec 2026: the coordinator's rule 8;
# it was "question" by E5's rule). A cocktail set is a bar's tools, answered (changed 2 Dec 2026, M1f: the
# coordinator's rule 7; it was the food no, "may be drinks").
@pytest.mark.parametrize("text, expected", [
    ("a blanket for movie night", "ok:blanket"), ("a cocktail set", "ok:cocktail set"),
])
def test_the_polite_rows_judged_right_keep_their_outcome(text, expected):
    assert outcome(text) == expected
