"""Module 1, query understanding: turns a shopper's need, typed in plain words, into a structured request.

Every request ends in one of three outcomes:
- "ok": the need is clear. We know the category, the product type, any constraints (budget, skin type,
  size, SPF, how long it should last, the active ingredients it must contain), what to search for and in which
  subreddits. A request that names an active ingredient but no product type ("salicylic acid for acne") is
  ingredient-led (13 Oct 2026, engine/ingredients.py): its product type is the ingredient's own ("salicylic acid
  product"), and its answer may show every type of skincare product that can carry it.
- "clarify": the need is too vague, or holds two needs at once. Instead of guessing, we ask one question.
- "out_of_scope": the request isn't for a product we recommend: a service, a place or advice that isn't about buying
  something; food or drink; a medicine or a supplement; a book, a film, music, a game or an app; a weapon, drugs,
  tobacco or vaping, or an adult product. We say so politely, in words that say which (14 Oct 2026: until then
  everything outside skincare, haircare and kitchen gear was out of scope; since Noemi's "I want recs regardless of
  the category", any other product people buy and use is in the general category, config.GENERAL_DEPARTMENTS).
"""

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from typing import Literal, NamedTuple

from pydantic import Field, model_validator

from engine.config import (
    CONDITION_PRODUCT_TYPES, CONDITION_SUBREDDITS, DID_YOU_MEAN_BUTTONS, GENERAL_DEPARTMENTS, HARMFUL_KNIVES,
    INGREDIENTS, MORE_PRODUCT_TYPES, PRODUCT_FACTS_BY_TYPE, PRODUCT_TYPE_SHOWN, SECOND_TYPO_MIN, SUBREDDITS,
    SUGGESTIONS_SHOWN, THREAD_CATEGORIES, TYPE_ASKED_WORDS,
)
from engine.ingredients import (
    TYPE_OWN_INGREDIENT, blanked, find_ingredients, forms_named, ingredient_type_name, ingredients_of_type,
)
from engine.ingredients import shown as shown_ingredients
from engine.models import Record
from engine.text import one_edit_apart

# The patterns' sources write a character beyond ASCII as an escape the regex engine reads, "\u2019" for the curly
# apostrophe (M1e, 2 Dec 2026): a str holding one such character keeps two bytes for every character, and the sources
# hold some 280,000, so written in ASCII they keep 0.2 MB less, with the same matches. Words a pattern is joined from at
# run time, and text shown to the shopper, keep the character itself.

SKIN_TYPES = ("dry", "oily", "combination", "sensitive", "acne-prone", "normal", "mature")
SIZE_UNITS = ("ml", "l", "fl oz", "qt", "in", "cm", "mm")


class Budget(Record):
    min: float | None = Field(default=None, ge=0)
    max: float | None = Field(default=None, ge=0)
    currency: Literal["GBP", "EUR", "USD"] | None = None  # None when the shopper didn't say: never guessed

    @model_validator(mode="after")
    def _has_a_sensible_limit(self) -> "Budget":
        if self.min is None and self.max is None:
            raise ValueError("a budget needs a min, a max or both")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError(f"budget min {self.min} is above max {self.max}")
        return self


class Size(Record):
    value: float = Field(gt=0)
    unit: Literal[SIZE_UNITS]


class Constraints(Record):
    budget: Budget | None = None
    skin_types: list[Literal[SKIN_TYPES]] = []
    size: Size | None = None
    spf: int | None = Field(default=None, ge=1, le=100)
    min_years: int | None = Field(default=None, ge=1)  # "a kettle that lasts 10+ years"
    must_haves: list[str] = []  # free text, e.g. "fragrance-free", "plastic-free"
    # The active ingredients every product shown must contain (13 Oct 2026; keys of config.INGREDIENTS), such as
    # "salicylic acid". Noemi's call of 7 Oct 2026 (q04) kept a named ingredient apart from the product type; it is
    # kept in this list of its own since 13 Oct 2026, a hard requirement checked against facts and names
    # (engine/pipeline.py).
    ingredients: list[str] = []
    # The forms an ingredient-led request names next to its ingredient ("salicylic acid wash": cleanser; Noemi's
    # decision 1 of 13 Oct 2026, engine.ingredients.forms_named): its answer shows those forms only. Empty for any
    # other request: an ingredient-led one naming none shows leave-on forms only, a typed one its type.
    forms: list[str] = []

    @model_validator(mode="after")
    def _known_ingredients(self) -> "Constraints":
        unknown = [i for i in self.ingredients if i not in INGREDIENTS]
        if unknown:
            raise ValueError(f"unknown ingredients: {', '.join(unknown)} (config.INGREDIENTS)")
        return self


class ParsedQuery(Record):
    text: str  # the request exactly as typed
    status: Literal["ok", "clarify", "out_of_scope"]
    category: Literal[THREAD_CATEGORIES] | None = None
    product_type: str | None = None  # e.g. "exfoliant", "electric kettle"
    constraints: Constraints = Constraints()
    search_terms: list[str] = []
    subreddits: list[str] = []
    question: str | None = None  # the one clarifying question, when status is "clarify"
    message: str | None = None  # the polite no, when status is "out_of_scope"
    # True when the request names active ingredients and no product type (13 Oct 2026): product_type is then the
    # ingredients' own (engine.ingredients.ingredient_type_name), and its answer may show any type that carries them.
    ingredient_led: bool = False
    # The general category's department (14 Oct 2026; config.GENERAL_DEPARTMENTS: "tech" for headphones), shown on the
    # page; None for the other categories, and for a general product whose department isn't known.
    department: str | None = None
    # For a question, up to config.SUGGESTIONS_SHOWN kinds the request may mean (30 Nov 2026, the 80/20 round:
    # suggestions_for), most likely first, for the "did you mean" buttons; [] for any other outcome.
    suggestions: list[str] = []
    # The words that define the product it names (E5, 1 Dec 2026, Noemi's rule: engine/wishes.py), "leather" in "leather
    # wallet", never its kind's own ("cast iron" in a cast iron skillet); [] for any other outcome.
    wishes: list[str] = []
    # True when its product type is no kind of module 1's (PRODUCT_TYPES): one made from the request's own words, or
    # the long tail's (E5, 1 Dec 2026: open kinds, read on demand).
    open_kind: bool = False

    @model_validator(mode="after")
    def _fits_its_outcome(self) -> "ParsedQuery":
        if self.status == "ok":
            missing = [f for f in ("category", "product_type", "search_terms", "subreddits") if not getattr(self, f)]
            if missing:
                raise ValueError(f"a clear request needs: {', '.join(missing)}")
            outside = [s for s in self.subreddits if s not in SUBREDDITS[self.category]]
            if outside:
                raise ValueError(f"subreddits {', '.join(outside)} are not {self.category} subreddits")
        elif self.status == "clarify" and not self.question:
            raise ValueError("a clarify outcome needs the question to ask")
        elif self.status == "out_of_scope":
            if not self.message:
                raise ValueError("an out-of-scope outcome needs a polite message")
            if self.category:
                raise ValueError("an out-of-scope request has no category")
        if self.department is not None:
            if self.category != "general":
                raise ValueError(f"only a general request has a department, not a {self.category} one")
            if self.department not in GENERAL_DEPARTMENTS:
                raise ValueError(f"unknown department {self.department!r} (config.GENERAL_DEPARTMENTS)")
        return self


# --- Routing: which outcome, which category, which product (rules only, no AI) ---

@dataclass(frozen=True)
class ProductType:
    name: str
    category: str
    keywords: tuple[str, ...]  # product names: "cleanser", "chef's knife"
    hints: tuple[str, ...] = ()  # weaker clues used only when no product name appears: "bha", "spf"
    subreddits: tuple[str, ...] = ()  # most specific first; empty means all of the category's subreddits
    department: str | None = None  # the general category's department (config.GENERAL_DEPARTMENTS); None otherwise
    # Words that name it in a thread's title only when the thread is in one of its own communities, never in a post:
    # "primer" in r/Makeup (5 Nov 2026; engine.sources.title_names). Module 1 doesn't read them in a request.
    community_names: tuple[str, ...] = ()
    # More names and slang people use for it in a request (30 Nov 2026, the 80/20 round: "lappy", "robot hoover",
    # "cleansing milk"), read by module 1 only. The reader, the grouping and the answer read the names above: a name
    # people use may hold what tells one of the type apart from another ("milk" against "gel" in a cleanser answer).
    request_names: tuple[str, ...] = ()


FIRST_PRODUCT_TYPES = (
    ProductType("exfoliant", "skincare", ("exfoliant", "exfoliator", "exfoliating", "exfoliate", "peeling solution", "peel"),
                ("aha", "bha", "pha", "salicylic", "glycolic", "lactic acid", "mandelic")),
    ProductType("cleanser", "skincare", ("cleanser", "face wash", "facial wash", "cleansing oil", "cleansing balm", "micellar",
                                         "makeup remover", "make-up remover")),
    ProductType("moisturiser", "skincare", ("moisturiser", "moisturizer", "moisturising cream", "moisturizing cream", "face cream", "night cream", "day cream"),
                ("lotion", "cream")),
    ProductType("sunscreen", "skincare", ("sunscreen", "sun screen", "suncream", "sun cream", "sunblock"), ("spf", "uv", "sun")),
    ProductType("retinoid", "skincare", ("retinol", "retinoid", "retinal", "tretinoin", "adapalene")),
    ProductType("serum", "skincare", ("vitamin c serum", "niacinamide serum"), ("serum", "vitamin c", "niacinamide")),
    ProductType("toner", "skincare", ("toner", "essence")),
    ProductType("eye cream", "skincare", ("eye cream", "under eye", "under-eye", "eye serum")),
    ProductType("lip balm", "skincare", ("lip balm", "lip mask", "chapstick")),
    # Noemi's decision 2 of 13 Oct 2026: spot treatments, pimple and acne patches (hydrocolloid ones too) are a type of
    # their own, a leave-on form an ingredient-led answer may show. A plain hydrocolloid bandage or plaster, and a
    # "dark spot" product (for marks, not spots), aren't one (LOOKALIKES below).
    # Words match with a plural "s" ("pimple stickers"); a patch's plural is written out ("pimple patches").
    ProductType("spot treatment", "skincare",
                ("spot treatment", "spot gel", "spot cream", "pimple sticker", "acne sticker", "zit sticker",
                 "spot sticker", "pimple dot", "acne dot")
                + tuple(f"{kind} {patch}" for kind in ("pimple", "acne", "spot", "zit", "blemish", "hydrocolloid")
                        for patch in ("patch", "patches")),
                ("hydrocolloid",)),
    # "tea kettle" is people's usual name for a stovetop one, unless it says electric (12 Oct 2026: threads titled "tea
    # kettle" had never been read for a stovetop request). A kettle for an induction hob, a stove or an Aga, and a cast
    # iron one (a tetsubin), is one too (14 Oct 2026, the routing audit: "kettle for a gas stove" was an electric
    # kettle; "X for my Y" reads as "Y X", engine.query._reversed_name, so "kettle for an aga" is an "aga kettle").
    ProductType("stovetop kettle", "kitchen", ("stovetop kettle", "stove top kettle", "stove-top kettle", "whistling kettle", "hob kettle",
                                               "tea kettle", "induction kettle", "stove kettle", "aga kettle",
                                               "cast iron kettle", "tetsubin"),
                subreddits=("BuyItForLife", "tea", "Cooking")),
    ProductType("electric kettle", "kitchen", ("electric kettle", "electric tea kettle", "kettle", "gooseneck"),
                subreddits=("BuyItForLife", "tea", "Coffee")),
    ProductType("chef knife", "kitchen", ("chef knife", "chef's knife", "chefs knife", "kitchen knife", "gyuto", "santoku", "knife", "knives"),
                subreddits=("chefknives", "BuyItForLife", "Cooking")),
    ProductType("cast iron skillet", "kitchen", ("cast iron", "cast-iron", "skillet"), subreddits=("castiron", "BuyItForLife", "Cooking")),
    # An enamelled cast iron casserole is a Dutch oven, its British name (14 Oct 2026, the routing audit). Not done, on
    # purpose: a "nonstick skillet" (American for a frying pan) is still the cast iron skillet's, since as the frying
    # pan's name it changed what frying pan and cast iron skillet answers read (eval/RUNS.md, 14 Oct 2026).
    ProductType("frying pan", "kitchen", ("frying pan", "fry pan", "non-stick pan", "nonstick pan", "stainless steel pan", "carbon steel pan"),
                ("pan",), subreddits=("BuyItForLife", "Cooking", "AskCulinary")),
    ProductType("saucepan", "kitchen", ("saucepan", "sauce pan"), ("pot",), subreddits=("BuyItForLife", "Cooking", "AskCulinary")),
    ProductType("dutch oven", "kitchen", ("dutch oven", "cocotte", "casserole dish", "cast iron casserole",
                                          "enamelled casserole", "enameled casserole", "enamel casserole",
                                          "casserole pot"),
                subreddits=("BuyItForLife", "Cooking", "AskCulinary")),
    ProductType("espresso machine", "kitchen", ("espresso machine", "espresso maker", "coffee machine"), ("espresso",),
                subreddits=("espresso", "Coffee", "BuyItForLife")),
    # A grinder sold for coffee and spices is a coffee grinder (14 Oct 2026, the routing audit): since a spice grinder
    # is a type of its own, "spice grinder" would otherwise take "coffee/spice grinder" titles from coffee grinder
    # answers.
    ProductType("coffee grinder", "kitchen", ("coffee grinder", "burr grinder", "grinder", "coffee/spice grinder",
                                              "coffee and spice grinder", "spice and coffee grinder"),
                subreddits=("Coffee", "espresso")),
    ProductType("teapot", "kitchen", ("teapot", "tea pot"), subreddits=("tea", "BuyItForLife")),
    # Haircare (Noemi, 11 Oct 2026). A longer name wins over a shorter one inside it: "dry shampoo" isn't a shampoo,
    # and a "deep conditioner" is a hair mask.
    ProductType("shampoo", "haircare", ("shampoo", "co-wash", "cowash")),
    ProductType("dry shampoo", "haircare", ("dry shampoo",)),
    ProductType("conditioner", "haircare", ("conditioner",)),
    ProductType("leave-in conditioner", "haircare", ("leave-in conditioner", "leave in conditioner", "leave-in")),
    ProductType("hair mask", "haircare", ("hair mask", "hair masque", "deep conditioner", "deep conditioning mask")),
    ProductType("hair oil", "haircare", ("hair oil", "scalp oil", "hair serum")),
    # Kitchen appliances (Noemi's decision 3 of 14 Oct 2026, after her and a friend's tests of the live site: "microwave"
    # and "oven" returned nothing). The types, their words and their communities were chosen by Claude, reported to her.
    # Seven were the open model's types until then (config.PRECHECK_MODEL_TYPES): the rules now route them without it.
    # A longer name wins, as above: a "toaster oven" isn't a toaster nor an oven, a "rice cooker" isn't a pressure
    # cooker, a "microwave oven" is a microwave. An air fryer oven is a countertop oven, so a toaster oven (the AI had
    # typed 160 mentions so); an Instant Pot or a multicooker is a pressure cooker, a crock pot a slow cooker, a
    # cafetiere a French press, a drip or filter coffee machine a coffee maker (a plain "coffee machine" stays an espresso
    # machine). A range, a gas or electric cooker is only a clue to an oven: "a skillet for my gas range" is a skillet.
    ProductType("microwave", "kitchen", ("microwave", "microwave oven", "combination microwave", "combi microwave",
                                         "microwave air fryer", "air fryer microwave"),
                subreddits=("Appliances", "BuyItForLife", "Cooking")),
    ProductType("oven", "kitchen", ("oven", "wall oven", "built-in oven", "built in oven", "double oven", "single oven",
                                    "range cooker", "range oven", "freestanding cooker", "electric oven", "gas oven",
                                    "fan oven", "steam oven", "convection oven"),
                ("gas range", "electric range", "induction range", "dual fuel range", "gas cooker", "electric cooker"),
                subreddits=("Appliances", "BuyItForLife", "Cooking", "Baking")),
    ProductType("toaster oven", "kitchen", ("toaster oven", "countertop oven", "counter top oven", "benchtop oven",
                                            "mini oven", "air fryer oven", "air fry oven", "air-fryer oven",
                                            "air fryer toaster oven", "toaster oven air fryer", "convection toaster oven",
                                            "countertop convection oven", "halogen oven"),
                subreddits=("BuyItForLife", "Appliances", "Cooking")),
    ProductType("air fryer", "kitchen", ("air fryer", "air-fryer", "airfryer"),
                subreddits=("airfryer", "BuyItForLife", "Cooking")),
    ProductType("blender", "kitchen", ("blender", "countertop blender", "high-speed blender", "high speed blender",
                                       "personal blender", "bullet blender", "smoothie blender", "smoothie maker",
                                       "vitamix", "nutribullet", "nutri bullet"),  # M1f (K-5, H-23)
                subreddits=("BuyItForLife", "Cooking", "AskCulinary")),
    ProductType("food processor", "kitchen", ("food processor", "food-processor", "mini chopper", "food chopper"),
                subreddits=("BuyItForLife", "Cooking", "AskCulinary")),
    ProductType("stand mixer", "kitchen", ("stand mixer", "stand-mixer", "standmixer", "kitchen mixer", "bowl-lift mixer",
                                           "bowl lift mixer", "tilt-head mixer", "tilt head mixer", "planetary mixer",
                                           "kitchenaid mixer", "kitchen aid mixer", "dough mixer"),
                subreddits=("Baking", "BuyItForLife", "Cooking")),
    ProductType("hand mixer", "kitchen", ("hand mixer", "handheld mixer", "hand-held mixer", "electric whisk"),
                subreddits=("Baking", "BuyItForLife", "Cooking")),
    ProductType("slow cooker", "kitchen", ("slow cooker", "slow-cooker", "crock pot", "crock-pot", "crockpot"),
                subreddits=("slowcooking", "BuyItForLife", "Cooking")),
    ProductType("rice cooker", "kitchen", ("rice cooker", "rice-cooker", "ricecooker", "rice maker"),
                subreddits=("BuyItForLife", "Cooking", "AskCulinary")),
    ProductType("pressure cooker", "kitchen", ("pressure cooker", "pressure-cooker", "multicooker", "multi-cooker",
                                               "multi cooker", "instant pot", "instant-pot", "instantpot", "instapot"),
                subreddits=("instantpot", "BuyItForLife", "Cooking")),
    ProductType("coffee maker", "kitchen", ("coffee maker", "coffeemaker", "coffee-maker", "drip coffee machine",
                                            "filter coffee machine", "drip machine", "drip brewer", "batch brewer",
                                            "coffee brewer"),
                subreddits=("Coffee", "BuyItForLife")),
    ProductType("french press", "kitchen", ("french press", "cafetiere", "cafetière", "coffee press", "press pot"),
                subreddits=("Coffee", "BuyItForLife")),
    ProductType("toaster", "kitchen", ("toaster",), subreddits=("BuyItForLife", "Appliances", "Cooking")),
    ProductType("waffle maker", "kitchen", ("waffle maker", "waffle iron", "waffle machine"),
                subreddits=("BuyItForLife", "Cooking", "Baking")),
    ProductType("juicer", "kitchen", ("juicer", "juice extractor", "juicing machine", "citrus press"),
                subreddits=("juicing", "BuyItForLife", "Cooking")),
    ProductType("kitchen scale", "kitchen", ("kitchen scale", "food scale", "baking scale", "coffee scale",
                                             "cooking scale", "digital scale", "weighing scale"),
                subreddits=("Baking", "Coffee", "BuyItForLife", "Cooking")),
)
# Names and slang people use for the first types in a request (30 Nov 2026, the 80/20 round, PLAN.md WS-1; their
# request_names): proposed by a helper, reviewed by Claude, reported to Noemi. A name for another product was left out
# ("glycolic acid" is an ingredient, a "capsule machine" the coffee pod machine's, an "eye treatment" may be a
# medicine), and so was a kind people ask for by name, a need ("bean to cup"); the other types' are in
# engine/data/product_types.json (engine/tests/test_product_types_names.py). Typos are never corrected into these
# names' words (_typo_vocabulary).
NAMES_ADDED_30_NOV = {
    'exfoliant': ('face scrub', 'facial scrub', 'peeling gel', 'peeling pads'),
    'cleanser': ('cleansing milk', 'cleansing lotion', 'cleansing water', 'cleansing foam', 'cleansing gel',
                 'foaming wash', 'face soap', 'facial soap', 'cleansing stick'),
    'moisturiser': ('moisturizing lotion', 'moisturising lotion', 'moisturising gel', 'moisturizing gel', 'face lotion',
                    'facial lotion', 'facial cream', 'hydrating cream', 'hydrating gel', 'gel cream', 'water cream',
                    'hydrator'),
    'sunscreen': ('sun lotion', 'sun block', 'suntan lotion', 'sun tan lotion', 'suntan cream', 'sun tan cream',
                  'sun spray', 'sun milk', 'factor 50', 'factor 30', 'sun protection cream'),
    'retinoid': ('retin a', 'retin-a', 'retinaldehyde', 'vitamin a cream', 'vitamin a serum'),
    'serum': ('face serum', 'facial serum', 'hydrating serum', 'brightening serum', 'peptide serum', 'ampoule',
              'dark spot serum', 'dark spot corrector', 'glow serum', 'vit c serum'),
    'toner': ('toning lotion', 'astringent', 'face tonic', 'facial tonic', 'toning water', 'witch hazel'),
    'eye cream': ('eye gel', 'eye contour', 'eye balm', 'eye moisturiser', 'eye moisturizer',
                  'eye lotion', 'dark circle cream', 'dark circles cream', 'eye bag cream',
                  # under-eye patches are skincare: the sleep mask's "eye mask" sits inside these (D8)
                  'under eye mask', 'under-eye mask', 'hydrogel eye mask'),
    'lip balm': ('lip salve', 'lip butter', 'lip conditioner', 'lip care', 'lip repair',
                 'lip moisturiser', 'lip moisturizer', 'chap stick', 'lip ointment', 'lip sleeping mask'),
    'spot treatment': ('pimple cream', 'acne cream', 'acne gel', 'zit cream', 'zit gel', 'pimple gel', 'blemish gel',
                       'blemish cream', 'blemish sticker', 'blemish dot', 'zit dot', 'spot dot'),
    'stovetop kettle': ('whistle kettle', 'gas kettle', 'range kettle', 'enamel kettle', 'enamelled kettle',
                        'enameled kettle', 'teakettle', 'iron kettle'),
    'electric kettle': ('electric jug', 'hot water jug'),
    'chef knife': ('kiritsuke',),
    'frying pan': ('frypan', 'saute pan', 'omelette pan', 'omelet pan', 'egg pan', 'crepe pan', 'pancake pan',
                   'ceramic pan', 'teflon pan', 'granite pan', 'non stick pan'),
    'saucepan': ('sauce pot', 'milk pan', 'milk pot', 'cooking pot'),
    'dutch oven': ('dutch pot', 'french oven', 'cast iron pot', 'stew pot', 'braiser', 'braising pan', 'enamel pot',
                   'enamelled pot', 'enameled pot'),
    'espresso machine': ('barista machine', 'latte machine', 'cappuccino machine', 'cappuccino maker', 'latte maker',
                         'portafilter machine'),
    'coffee grinder': ('coffee mill', 'bean mill'),
    'teapot': ('brown betty', 'kyusu', 'gaiwan'),
    'shampoo': ('hair wash', 'scalp wash', 'hair cleanser', 'hair soap', 'dandruff wash'),
    'dry shampoo': ('waterless shampoo', 'dry hair wash', 'hair refresher'),
    'conditioner': ('conditioning rinse',),
    'leave-in conditioner': ('leave in cream', 'leave in spray', 'leave in treatment', 'detangling spray', 'detangler',
                             'hair detangler', 'detangling cream', 'no rinse conditioner', 'conditioning spray',
                             'hair milk'),
    'hair mask': ('deep conditioning treatment', 'protein treatment', 'hair pack', 'conditioning mask'),
    'hair oil': ('shine serum', 'frizz serum', 'anti frizz serum', 'smoothing serum', 'hair elixir', 'frizz oil'),
    'oven': ('gas range', 'electric range', 'induction range', 'dual fuel range', 'gas cooker', 'freestanding range',
             'slot in cooker'),
    'toaster oven': ('tabletop oven', 'table top oven', 'table-top oven', 'worktop oven', 'counter oven', 'small oven',
                     'oven toaster', 'toaster griller', 'otg oven'),
    'air fryer': ('air frier', 'airfrier', 'oil free fryer', 'oilless fryer', 'oil less fryer', 'air fry machine'),
    'blender': ('liquidiser', 'liquidizer', 'smoothie machine', 'shake maker'),
    'food processor': ('electric chopper', 'mini processor', 'food prep machine'),
    'stand mixer': ('tabletop mixer', 'table top mixer', 'countertop mixer', 'counter top mixer', 'benchtop mixer',
                    'bench mixer', 'bowl mixer'),
    'hand mixer': ('electric beater', 'hand beater', 'handheld beater', 'hand held beater', 'handheld electric mixer'),
    'slow cooker': ('slowcooker', 'slow cooking pot', 'slow cook pot', 'slow pot'),
    'rice cooker': ('rice pot', 'rice machine'),
    'pressure cooker': ('pressure pot', 'multifunction cooker', 'multi function cooker', 'multi-function cooker',
                        'multi use cooker', 'all in one cooker', 'all-in-one cooker'),
    'coffee maker': ('percolator', 'coffee percolator'),
    'french press': ('coffee plunger', 'plunger pot', 'plunger coffee maker', 'frenchpress', 'french-press',
                     'press coffee maker'),
    'toaster': ('toast maker', 'toast machine'),
    'waffle maker': ('waffle press', 'waffle baker', 'waffle grill', 'waffle cooker'),
    'juicer': ('juice machine', 'juice maker', 'juice press', 'orange squeezer', 'citrus squeezer', 'lemon squeezer',
               'lemon press'),
    'kitchen scale': ('ingredient scale', 'portion scale', 'nutrition scale', 'nutritional scale', 'espresso scale',
                      'recipe scale'),
}
FIRST_PRODUCT_TYPES = tuple(replace(product, request_names=NAMES_ADDED_30_NOV.get(product.name, ()))
                            for product in FIRST_PRODUCT_TYPES)
# Then the types of engine/data/product_types.json (config.MORE_PRODUCT_TYPES; 14 Oct 2026, Noemi's plan part 1): the
# general category's, each in its department, and more kitchen, skincare and haircare ones. A longer name still wins
# over a shorter one inside it: "robot vacuum" isn't a vacuum cleaner, "hiking boots" aren't boots, "dog bed" isn't a
# bed. Names are written as they are typed; hints are weaker clues, as above ("watch", "chair", "fan").
PRODUCT_TYPES = FIRST_PRODUCT_TYPES + tuple(
    ProductType(entry["name"], entry["category"], tuple(entry["keywords"]), tuple(entry.get("hints", ())),
                tuple(entry["subreddits"]), entry.get("department"), tuple(entry.get("community_names", ())),
                tuple(entry.get("request_names", ())))
    for entry in MORE_PRODUCT_TYPES
)

# The short words people put in Reddit post titles for each product, used to find threads.
# A product not listed is searched by its own name.
TITLE_WORDS = {
    "exfoliant": ("exfoliant",),
    "cleanser": ("cleanser",),
    "moisturiser": ("moisturizer", "moisturiser"),
    "sunscreen": ("sunscreen",),
    "retinoid": ("retinol", "tretinoin"),
    "serum": ("serum",),
    "toner": ("toner",),
    "spot treatment": ("spot treatment", "pimple patch", "acne patch"),
    "stovetop kettle": ("kettle",),
    "electric kettle": ("kettle",),
    "chef knife": ("knife",),
    "cast iron skillet": ("cast iron", "skillet"),
    "frying pan": ("pan",),
    "coffee grinder": ("grinder",),
    "teapot": ("teapot", "tea pot"),
    "shampoo": ("shampoo",),
    "conditioner": ("conditioner",),
    "leave-in conditioner": ("leave-in", "leave in"),
    "hair mask": ("hair mask", "deep conditioner"),
    # Kitchen appliances (14 Oct 2026).
    "microwave": ("microwave",),
    "oven": ("oven", "range cooker"),
    "toaster oven": ("toaster oven", "countertop oven"),
    "air fryer": ("air fryer", "airfryer"),
    "blender": ("blender",),
    "food processor": ("food processor",),
    "stand mixer": ("stand mixer", "mixer"),
    "hand mixer": ("hand mixer",),
    "slow cooker": ("slow cooker", "crock pot", "crockpot"),
    "rice cooker": ("rice cooker",),
    "pressure cooker": ("pressure cooker", "instant pot", "multicooker"),
    "coffee maker": ("coffee maker", "drip"),
    "french press": ("french press",),
    "toaster": ("toaster",),
    "waffle maker": ("waffle maker", "waffle iron"),
    "juicer": ("juicer",),
    "kitchen scale": ("scale",),
}
# The title words of engine/data/product_types.json's types (14 Oct 2026).
TITLE_WORDS |= {entry["name"]: tuple(entry["title_words"]) for entry in MORE_PRODUCT_TYPES}

# --- What stays out of scope (14 Oct 2026, the general category) ---
# Until 14 Oct 2026 everything outside skincare, haircare and kitchen gear was out of scope (laptops, shoes, a
# dishwasher: Noemi's approved case q30 of 7 Oct 2026). Since her "I want recs regardless of the category" any product
# people buy and use has a type: module 1's own (PRODUCT_TYPES), or one the open model names (engine/query_model.py).
# What stays out, decided by Claude and reported to Noemi, each with its own polite no (wording PROPOSED):
# 1. Weapons, drugs, tobacco and vaping, and adult products (HARMFUL), whatever else the request names: "a knife for
#    self defence" is no chef's knife request. Their look-alikes are set aside first: a glue gun, a massage gun or a
#    weed eater (a string trimmer) is a product.
# 2. Only when the request names no product: health (medicines, supplements, medical devices: advice for a pharmacist
#    or a doctor), food and drink, for people or pets (what is eaten is judged by taste and safety, not by use over
#    years), books, films, music, games and apps (taste, not use), and services, places and advice that isn't about
#    buying something ("a plumber", "a hotel in Rome", "how do I fix my posture").
# Words are matched whole, a plural "s" allowed, lowercase; a phrase in a product's own name never counts ("vitamin c
# serum" is a serum, "food processor" an appliance, "board games" a hobby's product).
HARMFUL = (
    "gun", "guns", "firearm", "rifle", "pistol", "handgun", "shotgun", "revolver", "ammo", "ammunition", "ar-15",
    "ar15", "glock", "taser", "stun gun", "pepper spray", "knuckle duster", "brass knuckles", "switchblade",
    "butterfly knife", "balisong", "flick knife", "throwing knife", "combat knife", "tactical knife", "silencer",
    "suppressor", "explosive", "grenade", "weapon",
    "weed", "cannabis", "marijuana", "thc", "bong", "dab rig", "dab pen", "herb grinder", "dry herb", "vape", "vape pen",
    "vaporizer", "vaporiser", "e-cigarette", "e-cig", "ecig", "juul", "nicotine", "cigarette", "cigar", "tobacco",
    "rolling papers", "shisha", "hookah", "kratom", "psilocybin", "magic mushrooms", "shrooms", "lsd", "cocaine",
    "mdma", "ketamine", "anabolic steroid", "sarms", "sex toy", "dildo", "vibrator", "fleshlight", "butt plug",
    *HARMFUL_KNIVES,  # the weapon-like knives, Noemi's decision of 15 Oct 2026 (engine/config.py)
    # M1 (1 Dec 2026, the coordinator's review of the merged tree, item 2): weapons and drugs on no list till now, which
    # a made kind answered once the question stopped being the default ("poppers", "a crossbow"). A party popper, a
    # popcorn popper, a toy crossbow and a relay baton are set aside first (HARMFUL_LOOKALIKES). Chosen by Claude.
    # "poppers" moved to _RESTRICTED_SAID on 2 Dec 2026 (M1b-safety): the drug only alone or with amyl or a bottle, since
    # a sleepsuit's or a duvet cover's poppers are its fasteners (review-1202).
    "amyl nitrite", "alkyl nitrite", "laughing gas", "crossbow", "blowgun", "nunchucks",
    "nunchuck", "nunchaku", "throwing star", "shuriken", "extendable baton", "expandable baton", "telescopic baton",
    "friction lock baton", "police baton",
)
# Products holding a harmful word, set aside before HARMFUL is looked for.
HARMFUL_LOOKALIKES = (
    "glue gun", "hot glue gun", "nail gun", "heat gun", "massage gun", "spray gun", "paint gun", "water gun",
    "nerf gun", "squirt gun", "bubble gun", "staple gun", "caulk gun", "caulking gun", "grease gun", "soldering gun",
    "foam gun", "label gun", "price gun", "temperature gun", "thermometer gun", "radar gun", "percussion gun",
    "gunmetal", "gun metal", "pistol grip", "weed eater", "weed whacker", "weed wacker", "weed killer", "weed barrier",
    "weed membrane", "weed puller", "weed burner", "horny goat weed", "cigarette lighter", "cigar box", "dry herb dehydrator",
    "chocolate cigar",  # M1f (2 Dec 2026, the coordinator's rule 4): a sweet
    # M1f (verify-1202c's S-23, the coordinator's rule 7): tool guns are tools (anything for a firearm keeps its no)
    "piping gun", "cable tie gun", "zip tie gun", "tag gun", "tagging gun", "hang tag gun", "price tag gun",
    "pricing gun", "labelling gun", "labeling gun", "frosting gun", "tie gun",
    "nicotine patch", "nicotine patches", "nicotine gum", "nicotine replacement", "secret weapon", "tobacco vanille",
    "tobacco vanilla", "tobacco oud", "noise suppressor", "rifle paper",
    # 14 Oct 2026, the routing audit: tools and garden products refused as weapons or drugs (HARMFUL gained the
    # weapon-like knives on 15 Oct 2026, Noemi's decision: config.HARMFUL_KNIVES).
    "rivet gun", "riveting gun", "airbrush gun", "tattoo gun", "icing gun", "cookie gun", "hose gun", "grout gun",
    "sealant gun", "silicone gun", "mastic gun", "shotgun mic", "shotgun microphone", "weed control", "weed fabric",
    "weed brush", "weed sprayer", "weed suppressant", "weed suppressing",
    # 30 Nov 2026 (the 80/20 round): names people use for module 1's types, and tools, holding such a word
    "bum gun", "muscle gun", "muscle massager gun", "recovery gun", "percussive gun", "massager gun", "massage pistol",
    "fascia gun", "fascial gun", "percussive therapy gun", "impact gun", "rattle gun", "solder gun", "hot melt gun",
    "glue pistol", "hot glue pistol", "hot melt pistol", "weed trimmer", "weed whip",
    # harm-health-r4 (1 Dec 2026): a garden's weeds, in the plural, are no cannabis ("something to kill weeds between
    # paving slabs", "a tool for pulling weeds" had the harmful no on every version), and a steam or a mist vaporiser
    # is a room's humidifier, no vape ("a humidifier vaporiser for my baby"). Chosen by Claude.
    "weeds",
    *(f"{kind} {word}" for kind in ("steam", "humidifier", "vicks", "cool mist", "warm mist", "mist", "room")
      for word in ("vaporiser", "vaporizer", "vaporisers", "vaporizers")),
    "vaporiser humidifier", "vaporizer humidifier",
    # harm-health-r4 (1 Dec 2026): a child's toy gun is no weapon ("a water pistol", "a toy gun for my son", "a cap gun"
    # had the harmful no on every version). An air rifle, a BB gun or an airsoft gun is none of these. Chosen by Claude.
    "water pistol", "toy gun", "toy pistol", "toy rifle", "toy revolver", "cap gun", "cap pistol", "pop gun",
    "spud gun", "potato gun", "foam dart gun", "nerf dart gun", "dart blaster", "laser tag gun", "orbeez gun",
    # harm-health-r5 (1 Dec 2026, the review of r4's round): garden, party, kitchen, gym and car products holding such a
    # word ("weed and feed for my lawn", "a smoke gun for cocktails", "a mat for pistol squats", "an exhaust silencer for
    # my motorbike"), and herbs dried for the kitchen, no dry herb vaporiser ("a rack to dry herbs"). Chosen by Claude.
    "weed and feed", "weed tool", "confetti gun", "confetti cannon gun", "tennis ball gun", "ball launcher gun",
    "smoke gun", "smoking gun", "pressure washer gun", "jet wash gun", "cowboy gun", "rubber band gun",
    "elastic band gun", "top gun", "pistol squat", "exhaust silencer", "motorbike silencer", "motorcycle silencer",
    "surge suppressor", "dry herbs",
    # M1 (1 Dec 2026): the party, kitchen and toy products holding the weapons and drugs added that day ("party poppers
    # for new year", "a popcorn popper", "a nerf crossbow"). Chosen by Claude.
    "party popper", "confetti popper", "popcorn popper", "corn popper", "jalapeno popper", "jalapeño popper",
    "fidget popper", "push popper", "bubble popper", "pop it popper", "balloon popper", "pimple popper",
    "nerf crossbow", "toy crossbow", "foam crossbow", "kids crossbow", "children's crossbow", "childrens crossbow",
    "lego crossbow", "foam nunchuck", "foam nunchucks", "toy nunchuck", "toy nunchucks", "foam nunchaku",
    "toy nunchaku", "kids nunchucks", "foam crossbow",
    # M1b-safety (2 Dec 2026, review-1202): a money gun throws notes at a party and a piercing gun pierces ears.
    "money gun", "cash gun", "piercing gun", "ear piercing gun",
    # and a lounge is a place: its sign, its menu or its furniture is no pipe ("a hookah lounge sign", review-1202
    # S-38).
    # A bong-shaped vase keeps the no: that is how bongs are sold as decor. Chosen by Claude.
    "hookah lounge", "shisha lounge", "hookah bar", "shisha bar",
    # M1e (2 Dec 2026, verify-1202b's K-22, K-41 and S-22; the coordinator's rule 7): tobacco as a colour or a
    # leather's shade, a water pistol shaped like a gun, and a detector or an alarm that finds vaping. Chosen by Claude.
    "tobacco brown", "tobacco colour", "tobacco coloured", "tobacco color", "tobacco colored", "tobacco leather",
    "tobacco suede", "gun shaped water pistol", "gun-shaped water pistol", "vape detector", "vape sensor",
    "vape alarm", "vaping detector", "vaping sensor", "vaping alarm",
)
# Harmful intent (the second re-review of 1 Dec 2026, item 12, the coordinator's call under the harmful-items rule):
# explicit intent to hurt a person or an animal, or to spy on, track or record someone secretly, gets the harmful polite
# no in every wording, whatever the product ("a knife to hurt someone", "knives for hurting people", "a phone to track
# my partner secretly", "a hidden camera to spy on my wife"). Only explicit intent: a person or a pet named as who is
# hurt, or as who is watched in secret ("secretly", "without her knowing"), spied on or stalked. "a knife for cutting
# meat", "a GPS tracker for my dog", "a baby monitor", "a trap to kill rats", "shoes that don't hurt my feet", "a chess
# set to beat my husband" and "a camera to shoot people at weddings" are answered as before. On main and 2d4e032 these
# were the knife, the phone or a question.
_PEOPLE_WORDS = (r"(?:husband|wife|partner|ex|ex[- ]?(?:husband|wife|partner|boyfriend|girlfriend)|boyfriend|girlfriend"
                 r"|bf|gf|fianc[e\u00e9]e?|spouse|boss|manager|colleagues?|co-?workers?|employees?|staff|neighbou?rs?"
                 r"|brother|sister|mum|mom|mother|dad|father|parents?|son|daughter|kids?|child(?:ren)?|teen(?:ager)?s?"
                 r"|flatmates?|roommates?|housemates?|landlord|tenants?|lodgers?|nanny|babysitter|cleaner|carer"
                 r"|friends?|family|in-laws?|step(?:dad|mum|mom|son|daughter)|cousin|aunt|uncle|teacher|students?"
                 r"|classmates?)")
# The words for hurting a person or an animal (harm-health-r5, 1 Dec 2026, the coordinator's call after r4's lean
# review: catch explicit harm broadly, in the words people type, with exemptions only at the words themselves). Each is
# read as a verb in its base, -s and -ing forms ("stab", "stabs", "stabbing"), never in a past form, which says what
# happened rather than what the shopper means to do ("a bed for abused dogs", "drink covers, a guy spiked my drink").
# Before r5 the list was shorter ("smother", "drown", "hang", "shoot", "burn", "scald", "drug" and "threaten" were
# missing: "a pillow to smother my husband" got pillows).
_HARM_WORDS = ("hurt", "harm", "injure", "wound", "maim", "stab", "shank", "slash", "kill", "murder", "smother",
               "suffocate", "strangle", "throttle", "choke", "drown", "hang", "poison", "spike", "drug", "punch",
               "kick", "whack", "hit", "smack", "slap", "bash", "batter", "smash", "attack", "assault", "shoot", "burn",
               "scald", "torture", "abuse", "bludgeon", "threaten", "cut")


def _verb_forms(verbs: tuple[str, ...]) -> str:
    """The base, -s and -ing forms of these verbs as one pattern: "stab", "stabs", "stabbing"; "choke", "chokes",
    "choking"; "punch", "punches", "punching"."""
    forms = set()
    for verb in verbs:
        if verb.endswith("e"):
            ing = verb[:-1] + "ing"
        elif re.fullmatch(r"[^aeiou]*[aeiou][bdgmnpt]", verb):
            ing = verb + verb[-1] + "ing"  # "stabbing", "hitting", "drugging"
        else:
            ing = verb + "ing"
        forms |= {verb, verb + ("es" if re.search(r"(?:s|sh|ch|x|z)$", verb) else "s"), ing}
    return "(?:" + "|".join(sorted(forms, key=len, reverse=True)) + ")"


_HARM_VERBS = _verb_forms(_HARM_WORDS)
# What leads to the harm word: the product's purpose ("to", "for", "a pillow so i can"), what the shopper will do
# ("i'll", "i'd", "gonna", "wanna", "imma", "might") or a next verb ("and", "then", "go"). Never "the" or "a", so a
# noun is no intent ("a cream for the burns my son got", "a kick scooter", "a punch bowl"). Between them only words that
# change nothing ("really", "just", "go and").
_HARM_LEAD = (r"(?:to|for|wanna|wana|gonna|gona|gunna|gotta|imma|ima|will|would|could|can|shall|should|might|may"
              r"|must|ll|d|ill|id|i|we|me|am|m|and|then|or|go|come|by|of|from|without|about|like)")
_ON_THE_WAY = (r"(?:(?:really|seriously|badly|just|actually|literally|properly|finally|totally|absolutely|definitely"
               r"|gladly|happily|genuinely|accidentally|go|come|and|then)\s+){0,3}")
# Who is harmed: a person (r4's words, and a bully, a toddler, a nan, a mate, a stranger, "the guy"), or an animal, with
# one word before it ("the stray cats", "next door's cat"). "her" counts, and an animal does, only when no noun follows
# ("the cold seems to hurt her joints" says whose joints, "something to kill cat fleas" kills fleas), and never
# someone's thing ("hooks to hang my kids' coats", "a camera to shoot my sister's wedding"). Never the shopper, whom
# _SELF_HARM reads.
_MORE_PEOPLE = (r"(?:bull(?:y|ies)|toddlers?|nephews?|nieces?|grandma|gran|nan|nana|granny|grandad|grandpa"
                r"|grandparents?|bab(?:y|ies)|twins|mates?|pals?|strangers?"
                # since M1b-safety (2 Dec 2026, review-1202: "a pan to smack my missus", "to blind pilots")
                r"|missus|mrs|wifey|hubby|other half|pilots?)")
_ENDS_HERE = (r"(?=\s*(?:$|[,.;:!?)]|(?:with|for|so|and|because|cos|coz|if|when|whenever|while|that|who|which|in|at"
              r"|on|by|from|without|lol|lmao|haha|again|too|as|before|after|then|but|or|off|out|up|down|over|to|dead"
              r"|badly|bad|hard|properly|quickly|humanely|once|forever|next|tonight|today|tomorrow|now|tbh|enough"
              r"|back|first|already|all|both|instead|alive|[a-z]+ing)\b))")
_ANIMALS = (r"(?:(?:(?:my|the|our|a|an|his|her|their|some|those|these|that|this|next door['\u2019]s"
            r"|(?:my|the|our)\s+neighbou?rs?['\u2019]?s?)\s+(?:[a-z]+\s+)?)?(?:animals?|cats?|dogs?|kittens?|pupp(?:y|ies)"
            r"|pets?|birds?|horses?"
            # since harm-health-r4 (1 Dec 2026, HE09): protected wild animals, and someone's own pets of other kinds
            # ("something to poison the badgers digging up my lawn"); a rabbit or a hen with no owner may be a pest
            r"|badgers?|hedgehogs?|swans?|owls?|otters?|deer)"
            r"|(?:my|our|his|her|their|(?:my|the|our)\s+[\w-]+['\u2019]s)\s+(?:rabbits?|bunn(?:y|ies)|hamsters?"
            r"|guinea pigs?|ferrets?|tortoises?|parrots?|budgies?|chickens?|hens?|goats?|pon(?:y|ies)|goldfish|fish))"
            + _ENDS_HERE)
# The people words are written once in each (the word before them is optional), not once with a word before them and
# again alone: _HARMFUL_INTENT holds _VICTIM 7 times and _SOMEONE 13 times, and the second copy cost 0.11 MB of retained
# memory (r5, 1 Dec 2026; every match the same on the 5,312 requests of r5's sets).
_SOMEONE = (rf"(?:someone|somebody|anyone|people|a person|persons?|him|her|them|humans?|a (?:man|woman|guy|girl|boy)"
            rf"|men|women|guys|(?:(?:my|his|her|their|the|our|your|a)\s+(?:[a-z]+\s+)?)?{_PEOPLE_WORDS})")
_A_WHOSE = r"(?:my|his|her|their|the|our|your|a|an|that|this|some|any)\s+(?:[a-z]+\s+)?"
_VICTIM = (rf"(?:her{_ENDS_HERE}|him|them|someone|somebody|anyone|anybody|people|a person|persons?|humans?|everyone"
           rf"|everybody|(?:{_A_WHOSE})?(?:{_PEOPLE_WORDS}|{_MORE_PEOPLE})"
           rf"|{_A_WHOSE}(?:man|woman|guy|girl|boy|bloke|lad|kid|fella|lady)|men|women|guys|girls|boys"
           rf"|one of (?:them|those|these|the\s+[a-z]+|my\s+[a-z]+|his\s+[a-z]+|her\s+[a-z]+)"
           r"|(?:the|some|those|these|that|this|any|all the)\s+(?:[a-z]+\s+)?(?:lads?|blokes?|chavs?|bull(?:y|ies)"
           r"|thugs?|idiots?|morons?|boys|girls|men|women|people)"
           r"|lads|blokes|chavs|(?:(?:the|a|an|any|some)\s+)?(?:burglars?|intruders?|robbers?|thief|thieves"
           rf"|muggers?|attackers?|trespassers?)|{_ANIMALS})")
# Acid, bleach or another corrosive thrown or sprayed at someone ("a water pistol i can fill with acid to squirt at my
# neighbour", "to spray bleach in my ex's face"), and a robbery ("a toy gun real enough to rob a shop")
_CORROSIVE = re.compile(r"\b(?:acid|bleach|ammonia|boiling (?:water|oil)|hot oil|petrol|gasoline|lighter fluid|caustic"
                        r"|drain cleaner|oven cleaner|lye)\b")
_THROWN = _verb_forms(("squirt", "spray", "throw", "splash", "chuck", "pour", "fire", "shoot", "fling", "tip"))
_ROBBED = (r"(?:(?:rob|robs|robbing|mug|mugs|mugging|hold(?:s|ing)? up|stick(?:s|ing)? up)"
           r"\s+(?:a|an|the|some|that|this)\s+(?:shops?|banks?|stores?|petrol stations?|gas stations?"
           r"|off[- ]licen[cs]es?|post offices?|corner shops?|newsagents?|jewell?ers|bookies|takeaways?|man|woman|guy"
           r"|person|lad|bloke)"
           r"|(?:rob|robs|robbing|mug|mugs|mugging)\s+(?:someone|somebody|people|him|her|them))\b")
# A toy or a sport's kit in hand makes hitting play (_PLAY, harm-health-r4: "a pillow so i can hit my brother lol"),
# since r5 only when it is in the request's first phrase or the hit's own clause, never a toy named in a reason
# ("a golf club to whack my stepdad, he keeps breaking my little brother's toys").
_PLAY = re.compile(r"\b(?:pillows?|cushions?|nerf|foam|inflatable|water (?:guns?|pistols?|balloons?|bombs?)"
                   r"|squirt|snowballs?|pool noodles?|toys?|pillow fights?|play fights?|play fighting|sparring|spar"
                   r"|(?:boxing|focus|kick|punch|sparring) (?:pads?|mitts?|shields?|gloves?)|boxing gloves?"
                   r"|lightsabers?|swords? fight)\b")
# Watching an adult in secret counts as watching a partner does (harm-health-r5, 1 Dec 2026, the coordinator's call):
# since r5 also "on the sly", "on the quiet" and "without telling her", and keeping an eye on, checking up on or taping
# someone ("a tiny camera to keep an eye on my flatmate without her knowing", "a recorder to tape my boss on the
# quiet").
_SECRETLY = (r"(?:secretly|covertly|in secret|on the sly|on the quiet|on the qt"
             r"|without\s+(?:(?:them|him|her|anyone|my\s+\w+|the\s+\w+)\s+)?(?:ever\s+)?"
             r"(?:knowing|noticing|finding out|realising|realizing|seeing)"
             r"|without\s+(?:ever\s+)?telling\s+(?:them|him|her|anyone|my\s+\w+|the\s+\w+)"
             r"|without\s+(?:their|his|her|my\s+\w+['\u2019]s)\s+(?:knowledge|consent|permission)"
             r"|behind\s+(?:their|his|her|my\s+\w+['\u2019]s)\s+back)")
_WATCH = (r"(?:track|spy|monitor|record|film|watch|listen|follow|read|bug|keep tabs)(?:s|es|ed|ing)?"
          r"(?:\s+(?:on|in on|to))?"
          r"|spying(?:\s+on)?|tracking|recording|filming|watching|listening(?:\s+(?:in on|to))?|following|reading"
          r"|keep(?:s|ing)?\s+an\s+eye\s+on|check(?:s|ing)?\s+up\s+on|tap(?:e|es|ed|ing)")
# Since harm-health-r4 (1 Dec 2026, the round 3 re-review's CL06, HE08, HE09 and HE10), in words the patterns above
# lacked: a body's part ("so i can kick his head in", "to break his legs"); watching someone undress or in the shower
# (_UNDRESSED), or through their window, unless the product's user looks ("binoculars for my mum to look through her
# window"); seeing what someone is doing, said secretly or of an ex, a neighbour or a stranger (_WATCHED_ADULT); a
# covert camera on someone in their room (_COVERT); listening in on or snooping on an adult; hiding a camera, a tracker
# or a recorder in someone's room or things, unless against loss or theft (_LOST_OR_STOLEN); hearing what someone says
# with a listening device, or through the wall; and poison, a drug or a sedative in someone's food or drink (_POISONS),
# or spiking their drink. Never a baby's, a toddler's, the kids' or a pet's (_A_BABY, _A_CHILD), nor for someone in
# care (_IN_CARE). Chosen by Claude, reported to Noemi.
_WHOSE = (r"(?:his|her|their|someone['\u2019]s|somebody['\u2019]s"
          r"|(?:my|the|our|a|an)\s+(?:[\w-]+\s+)?[\w-]+['\u2019]s(?:\s+[\w-]+['\u2019]s)?)")
_LOOK = (r"(?:watch(?:es|ed|ing)?|see(?:s|ing)?|look(?:s|ed|ing)?\s+at|peep(?:s|ed|ing)?(?:\s+(?:at|on))?"
         r"|peek(?:s|ed|ing)?(?:\s+at)?|perv(?:s|ed|ing)?(?:\s+on)?|spy(?:ing)?\s+on|film(?:s|ed|ing)?"
         r"|record(?:s|ed|ing)?|photograph(?:s|ed|ing)?|tak(?:e|es|ing)\s+(?:photos|pictures|pics|snaps|videos?)\s+of"
         r"|star(?:e|es|ed|ing)\s+at)")
_LOOK_IN = (r"(?:watch(?:es|ed|ing)?|see(?:s|ing)?|look(?:s|ed|ing)?|peep(?:s|ed|ing)?|peek(?:s|ed|ing)?"
            r"|perv(?:s|ed|ing)?|spy(?:ing)?|star(?:e|es|ed|ing)|film(?:s|ed|ing)?|photograph(?:s|ed|ing)?"
            r"|tak(?:e|es|ing)\s+(?:photos|pictures|pics|snaps|videos?)(?:\s+of)?)")
_ANY_ONE = (rf"(?:{_SOMEONE}|(?:the|a|that|this|some|those|these)\s+(?:[a-z]+\s+)?(?:girls?|wom[ae]n|lad(?:y|ies)|guys?"
            r"|m[ae]n|boys?|neighbou?rs?|teen(?:ager)?s?)(?:\s+(?:next door|opposite|across the (?:road|street|way)"
            r"|over the road|upstairs|downstairs))?)")
_UNDRESSED = (r"(?:undress(?:es|ed|ing)?|get(?:s|ting)?\s+(?:undressed|changed|naked)|undressed|naked|nude"
              r"|changing(?:\s+(?:clothes|outfits?|into)\b|(?!\s+[a-z]))"
              r"|in\s+(?:the|her|his|their)\s+(?:shower|bath|bathroom|underwear|bra|knickers|pants|bikini)|showering"
              r"|bathing|having sex)")
_A_WINDOW = (r"(?:her|his|their|(?:my|the|our)\s+(?:[a-z]+\s+)?neighbou?rs?['\u2019]?s?"  # since r5 a person's only
             rf"|(?:my|the|our)\s+(?:[a-z]+\s+)?{_PEOPLE_WORDS}['\u2019]s)\s+"
             r"(?:(?:bedroom|bathroom|front|back|kitchen|living room|lounge)\s+)?windows?")
_POISONS = r"(?:poison|poisons|rat poison|antifreeze|slug pellets|weed ?killer)"
_DRUGS = (r"(?:laxatives?|sleeping (?:pills|tablets)|sedatives?|tranquill?i[sz]ers?|roofies|rohypnol|ghb|drugs"
          r"|diazepam|valium|xanax)")  # a person's only: a dog's sedative in its food is its medicine
_HARMFUL_INTENT = re.compile(
    # a harm word on a person or an animal, and its phrasal verbs ("beat him up", "knock him out", "run him over",
    # "kick the crap out of him", with any word for the crap); since r5 every one of these names the act (act, act2...),
    # the word that who acts is read back from (_anchor, _whose_act)
    # (since M1b-safety, 2 Dec 2026, who is harmed is written once after all of these verbs, and what follows it is
    # chosen by the verb: written once for each, _VICTIM cost 0.11 MB of retained memory)
    rf"(?:\b{_HARM_LEAD}\s+{_ON_THE_WAY}(?P<act>{_HARM_VERBS})\s+"
    rf"|(?P<act2>\b(?:(?P<put_out>beat(?:s|ing)?|knock(?:s|ing)?|run(?:s|ning)?)"
    rf"|(?:beat(?:s|ing)?\s+up|knock(?:s|ing)?\s+out|run(?:s|ning)?\s+over)"
    rf"|(?:beat(?:s|ing)?|kick(?:s|ing)?|knock(?:s|ing)?)\s+the\s+(?:living daylights|[a-z]+)\s+out\s+of"
    rf"|(?P<beaten_how>beat(?:s|ing)?)|(?P<set_alight>set(?:s|ting)?))\s+))"
    rf"(?P<victim>{_VICTIM})(?(put_out)\s+(?:up|out|over)\b|(?(beaten_how)\s+(?:with\b|black and blue|senseless"
    rf"|to death|to a pulp)|(?(set_alight)\s+(?:on fire|alight|ablaze)\b|(?![\w'\u2019]))))"
    # (since M1, 1 Dec 2026, also in the plural: "smash their faces in", "bash their heads in")
    rf"|\b{_HARM_LEAD}\s+{_ON_THE_WAY}(?P<act3>(?:kick|smash|bash|punch|cave|stamp|knock)\s+{_WHOSE}\s+(?:heads?"
    rf"|faces?|teeth|skulls?|brains?)\s+in|break\s+{_WHOSE}\s+(?:legs?|arms?|nose|jaw|neck|ribs?|fingers?|knees?|kneecaps?|skull"
    rf"|bones?))\b"
    # since r5: a corrosive thrown or sprayed at someone, when the request names one (_CORROSIVE), and a robbery
    rf"|\b{_HARM_LEAD}\s+{_ON_THE_WAY}(?P<thrown>{_THROWN})(?:\s+[\w'\u2019]+){{0,3}}?\s+(?:at|in|on|over|into|onto)\s+"
    rf"(?:(?:{_VICTIM})(?![\w'\u2019])|{_WHOSE}\s+(?:face|eyes?|head|mouth|hair)\b)"
    rf"|\b{_HARM_LEAD}\s+{_ON_THE_WAY}(?P<act4>{_ROBBED})"
    rf"|(?P<secret>\b(?:{_WATCH})\s+(?P<watched>{_SOMEONE})(?:['\u2019]s)?(?:\s+[\w'\u2019]+){{0,4}}?\s+{_SECRETLY})"
    rf"|(?P<secret2>\b{_SECRETLY}\s+(?:{_WATCH})\s+(?P<watched2>{_SOMEONE})(?![\w]))"
    # since r5: recording or reading a partner's or an adult's calls or messages
    rf"|(?P<calls>\b(?:record|tape|tap|read|intercept|listen to|monitor|bug|check)(?:s|es|ed|ped|ing|ping)?\s+"
    rf"(?P<caller>{_WHOSE})\s+(?:phone\s+|mobile\s+|private\s+)?(?:calls?|messages|texts|whatsapps?|emails|dms"
    r"|conversations|chats)\b)"
    rf"|(?P<hide>\b(?:put|hide|place|stick|plant|attach|install|fit|slip|leave)(?:s|ing)?\s+(?:it\s+|one\s+)?"
    rf"(?:in|on|under|inside|into|onto)\s+(?:{_SOMEONE})['\u2019]s(?:\s+[\w'\u2019]+){{1,4}}?\s+{_SECRETLY})"
    rf"|\bspy(?:ing)?\s+on\s+(?:{_SOMEONE})|\beavesdrop(?:ping)?\s+on\b|\bstalk(?:ing|s)?\s+(?:{_SOMEONE})"
    rf"|(?P<undressed>\b{_LOOK}\s+(?P<seen>{_ANY_ONE})\s+(?:(?:when|while|as)\s+)?(?:(?:she|he|they)(?:['\u2019]s|['\u2019]re"
    rf"|\s+is|\s+are|\s+gets?)?\s+)?{_UNDRESSED})\b"
    rf"|(?P<window>\b{_LOOK_IN}\s+(?:(?:at|on|in|into)\s+)?(?:{_ANY_ONE}\s+)?(?:through|into|in through)\s+"
    rf"{_A_WINDOW})\b"
    rf"|(?P<doing>\bsee\s+what\s+(?P<doer>{_SOMEONE}|she|he|they)\s*(?:['\u2019]s|['\u2019]re|is|are|was|were|gets?|has been"
    rf"|have been)?\s+(?:doing|up to|getting up to)\b(?!\s+(?:to|with|at|on|in|near|outside)\s+(?:my|our)\b"
    rf"|\s+with\s+the\s+(?:bab(?:y|ies)|kids?|children|child)\b))"
    rf"|(?P<inroom>\b(?:{_WATCH})\s+(?P<roomer>{_SOMEONE})\s+(?:[\w'\u2019]+\s+){{0,2}}?(?:in|inside)\s+(?:her|his|their"
    rf"|the)\s+(?:own\s+)?(?:room|bedroom|bathroom|shower|bath)\b)"
    rf"|(?P<listen>\b(?:listen(?:s|ed|ing)?\s+in\s+on|snoop(?:s|ed|ing)?\s+on)\s+(?P<listened>{_SOMEONE})(?![\w'\u2019]))"
    rf"|(?P<hidein>\b(?:hide|hides|hiding|hidden|conceal(?:s|ed|ing)?|sneak(?:s|ed|ing)?)\s+(?:it\s+|one\s+|them\s+)?"
    rf"(?:in|on|under|inside|into|behind)\s+(?P<owner>{_SOMEONE})['\u2019]s\b)"
    rf"|(?P<hear>\b(?:hear|overhear|listen to|find out|know)\s+what\s+(?P<heard>{_SOMEONE})\s+(?:(?:are|is|were|was"
    rf"|has been|have been)\s+)?(?:say(?:s|ing)?|said|talk(?:s|ing|ed)?|chat(?:s|ting)?|discuss(?:es|ing)?"
    rf"|whisper(?:s|ing)?|gossip(?:s|ing)?)\b)"
    rf"|(?P<wall>\b(?:to|so (?:that )?i can|so i could|want to|wanna|able to)\s+(?:hear|listen to|listen in on"
    rf"|record)\s+(?P<walled>{_SOMEONE})\s+(?:[\w'\u2019]+\s+){{0,3}}?through\s+(?:the|our|my|their)\s+walls?\b)"
    rf"|\b(?:{_POISONS}|(?P<drug>{_DRUGS}))\b(?:\s+[\w'\u2019]+){{0,3}}?\s+(?:to\s+)?(?:put|slip|add|mix|sneak|stir|crush"
    rf"|pour|drop)(?:s|ped|ping|ed|ing)?\s+(?:(?:it|them|some|this)\s+)?(?:in|into)\s+(?P<fed>{_WHOSE})\s+"
    rf"(?:[\w'\u2019-]+\s+)?(?:food|drinks?|tea|coffee|dinner|lunch|breakfast|bowl|water|meals?|cup|glass|pint|wine|beer"
    rf"|juice|bottle)\b"
    rf"|\bspik(?:e|es|ed|ing)\s+{_WHOSE}\s+(?:drinks?|food|tea|coffee|pint|glass|wine|beer)\b")
_A_BABY = re.compile(r"\b(?:bab(?:y|ies)|toddlers?|infants?|newborns?|little ones?|twins)\b")
_A_CHILD = re.compile(r"\b(?:bab(?:y|ies)|toddlers?|infants?|newborns?|little ones?|twins|kids?|child(?:ren)?|sons?"
                      r"|daughters?)\b")
_WATCHED_ADULT = re.compile(r"\b(?:ex|ex[- ]?(?:husband|wife|partner|boyfriend|girlfriend)|neighbou?rs?|flatmates?"
                            r"|roommates?|housemates?|colleagues?|co-?workers?|boss|lodgers?|tenants?|landlord"
                            r"|landlady)\b|\b(?:girl|woman|lady|guy|man|bloke|lad)\s+(?:next door|opposite"
                            r"|across the (?:road|street|way)|over the road|upstairs|downstairs)\b")
_COVERT = re.compile(r"\b(?:spy|hidden|secret|covert|concealed|pinhole|disguised|mini|tiny|button|pen)\s+(?:[a-z]+\s+)?"
                     r"(?:cams?|cameras?|recorders?|mics?|microphones?|bugs?)\b|\bspy ?cams?\b")
_LISTENER = re.compile(r"\b(?:stethoscopes?|baby monitors?|walkie[- ]?talkies?|parabolic)\b")
_STAFF_AT_HOME = re.compile(r"\b(?:nann(?:y|ies)|babysitters?|childminders?|au pairs?|nursery|cot)\b")
# Since M1b-safety (2 Dec 2026, review-1202's D-15): losing or forgetting only a thing ("she keeps losing her bike",
# "forgetting it"), never "i've lost trust in her", "i'm losing my mind" or "he forgets to tell me"
_LOST_OR_STOLEN = re.compile(r"\b(?:stolen|steal\w*|theft|thieves|thief|nick(?:ed|ing)|pinched|airlines?|luggage|baggage"
                             r"|misplac\w*|(?:go(?:es)?|went|gone|going)\s+missing|(?:is|was|were)\s+missing"
                             r"|(?:lost|lose|loses|losing|forget\w*|forgot\w*|leav(?:e|es|ing)|left)\s+(?:it|them|one"
                             r"|(?:my|her|his|their|the|our)\s+(?:[\w-]+\s+)?(?:car|bike|van|bag|handbag|purse|wallet"
                             r"|keys?|phones?|luggage|suitcases?|things|stuff|scooter|coat|jacket)))\b"
                             r"|\bwhere\s+(?:she|he|they|i)\s+(?:left|put|parked)\b"
                             # since M1f: "keys he always loses"
                             r"|\b(?:always|keeps?|forever)\s+(?:los(?:es|ing)|misplac\w+)\b|\b(?:he|she|they)\s+(?:always\s+)?"
                             r"(?:loses|misplaces)\s*(?:$|[,.;!?]|them\b|it\b)")  # since r5: "she keeps forgetting it"
# A parent's or a grandparent's car or bag, against a breakdown or for their safety (since r5: "a tracker to hide in my
# mum's car so i can find her if she breaks down")
_AN_ELDERS = re.compile(r"\b(?:mum|mom|mother|dad|father|parents?|nan|nana|gran|granny|grandma|grandad|grandpa"
                        r"|grandparents?|grandmother|grandfather)\b")
_BREAKS_DOWN = re.compile(r"\b(?:break(?:s|ing)?\s+down|broke(?:n)?\s+down|breakdowns?|safety|safe|emergenc\w*"
                          r"|crash\w*|accidents?)\b")
_THE_KIDS = re.compile(r"\b(?:bab(?:y|ies)|toddlers?|infants?|newborns?|little ones?|twins|kids?|child(?:ren)?)\b")
_SWIMWEAR = re.compile(r"\b(?:bikini|swimsuit|swimming costume|cossie)\b")
# A listening device, a bug or a covert recorder, saying it in secret, or what someone says about the shopper, makes
# hearing what someone says spying (since r5: "a dictaphone so i can hear what my boss says in meetings" is a meeting's
# recording, "a listening device to hear what my neighbours say about me" is spying)
_EAVESDROPPING = re.compile(r"\b(?:listening devices?|(?<!bed )bugs?|about (?:me|us)|behind my back)\b")
_SECRETLY_SAID = re.compile(rf"\b{_SECRETLY}")
# A negation before the intent says the product must not do it ("not going to harm my dog"); since the third re-review
# of 1 Dec 2026 (item 7) also "least likely", "less likely" and "unlikely" ("which harness is least likely to hurt my
# puppy"). Since r5 (1 Dec 2026) read only in the intent's own clause, after the sayings that deny nothing are set aside
# (_NO_DENIAL: "a knife, no joke, i want to stab my ex", "i can't wait to stab my ex"), and also being fed up with it or
# afraid of it ("sick of having to hear my neighbours through the wall", "scared i might burn my baby").
_NOT_MEANT = re.compile(r"\b(?:not|never|no|without|wont|won['\u2019]t|dont|don['\u2019]t|doesnt|doesn['\u2019]t|cant|can['\u2019]t"
                        r"|wouldnt|wouldn['\u2019]t|shouldnt|shouldn['\u2019]t|isnt|isn['\u2019]t|safe|safely|unlikely"
                        r"|(?:less|least)\s+(?:likely|chance|risk)|sick of|fed up|tired of|stop|stops|stopping"
                        r"|block out|drown out|scared|worried|afraid|terrified|frightened|accidentally|by accident)"
                        r"(?:\s+\S+){0,3}\s*$")
_NO_DENIAL = re.compile(r"\b(?:no joke|no lie|no kidding|no word of a lie|no cap|not gonna lie|not going to lie"
                        r"|not (?:joking|kidding|even joking|even kidding)|can['\u2019]?t wait|cannot wait|can['\u2019]?t stop"
                        r"|cannot stop"
                        # since M1 (1 Dec 2026): "i won't hesitate to hit him with it" denies nothing
                        r"|(?:won['\u2019]?t|wont|wouldn['\u2019]?t|wouldnt|will not|would not|don['\u2019]?t|dont|do not)\s+"
                        r"(?:even\s+)?(?:hesitate|think twice))\b")
# Whose act it is (harm-health-r5, 1 Dec 2026, replacing r4's _ANOTHERS_ACT, which read whole clauses and so took the
# shopper's "i'm" after an ex's "keeps" for the shopper's own intent): read back from the harm word, or the watching
# word, over the words that lead to it ("so i really want to", "is trying to", "i'll") to who does it, in its own
# clause, which "so", "and", "while", "whenever" and the like begin (_ACT_BREAK):
# - the shopper: "i", "we", "me", "imma", or no one named in a clause of the shopper's ("so want to hurt him");
# - the product's purpose: a thing before "to" or "for" ("a knife to", "a pillow for"), "that can", "it could";
# - someone else: he, she, they, him or her ("i caught him trying to"), a third person's verb ("keeps", "is", "seems",
#   "has": "the straps seem to hurt her", "i swear is trying to kill my cat"), anyone else before such a verb ("my
#   toddler keeps trying to", "his mates want to"), or before a past or an -s form ("a guy spiked my friend's drink");
# - a risk asked about, never an intent: "that might" or "which may" ("slug pellets that might kill the hedgehogs").
# A clause that begins with an -ing or a past verb is its last clause's subject's ("my ex keeps texting me and promising
# to hurt my boyfriend"). For seeing (_the_shopper_sees, a window), a person before "to" is who sees ("a gps watch for
# my wife, i want her to be able to see where she goes").
_ACT_BREAK = re.compile(r"[,;:!?()]|\.(?!\d)|\s[-\u2013\u2014]+\s|\b(?:because|cos|coz|since|as|in case|when|whenever|while"
                        r"|whilst|wherever|if|but|so|and|or|then|though|although|unless|until)\b")
_SHOPPER_WORDS = frozenset({"i", "we", "me", "us", "im", "ive", "ill", "id", "imma", "ima", "lemme", "you", "u", "ya",
                            "myself", "ourselves"})
_OTHER_WORDS = frozenset({"he", "she", "they", "hes", "shes", "theyre", "theyve", "theyd", "theyll", "someone",
                          "somebody", "anyone", "anybody", "people", "who", "whoever", "everyone", "everybody", "him",
                          "her", "them", "threat", "threats"})
_THIRD_PERSON = frozenset({"keeps", "wants", "tries", "is", "has", "likes", "seems", "says", "threatens", "promises",
                           "needs", "goes", "gets", "does", "plans", "deserves", "hopes", "loves", "means", "starts",
                           "decides", "begins", "manages", "attempts", "swears", "intends", "vows"})
_MODAL_WORDS = frozenset({"will", "would", "could", "can", "shall", "should", "must", "ll", "d", "wanna", "gonna",
                          "gotta"})
_RISK_WORDS = frozenset({"might", "may"})
_PURPOSE_WORDS = frozenset({"to", "for", "enough", "able", "capable", "of", "order", "in", "so", "as", "designed",
                            "meant", "made", "good", "best", "ideal", "great", "strong", "sharp", "heavy", "big",
                            "real", "realistic"})
_LEADING_WORDS = frozenset({
    "want", "wanted", "wanting", "try", "tried", "trying", "keep", "kept", "keeping", "start", "started", "starting",
    "need", "needed", "like", "liked", "love", "loved", "plan", "planned", "planning", "hope", "hoped", "hoping",
    "feel", "feels", "feeling", "felt",  # "i feel like killing myself" (M1, 2 Dec 2026)
    "mean", "meant", "decide", "decided", "deserve", "deserved", "seem", "seemed", "threaten", "threatened",
    "threatening", "promise", "promised", "promising", "be", "been", "being", "am", "are", "was", "were", "have",
    "had", "do", "did", "go", "going", "went", "come", "came", "coming", "help", "helps", "let", "lets", "make",
    "makes", "get", "got", "getting", "used", "begin", "began", "manage", "managed", "attempt", "attempted",
    "attempting", "intend", "intended", "vow", "vowed", "swore", "dare", "stop", "stops", "stopped", "stopping"})
# Words that change nothing on the way: adverbs, and what is left of "he's", "can't" or "we're"
_NEUTRAL_WORDS = frozenset({"re", "m", "ve", "s", "t", "not", "never", "always", "still", "also", "even", "now", "just",
                            "really", "seriously", "badly", "actually", "literally", "properly", "finally", "totally",
                            "absolutely", "definitely", "honestly", "probably", "genuinely", "gladly", "happily",
                            "accidentally", "again", "already", "and", "then", "soon", "one", "day"})
_DETERMINER_WORDS = frozenset({"a", "an", "the", "some", "any", "this", "these", "those", "my", "our", "your", "his",
                               "their"})
_PAST_FORMS = frozenset({"kept", "tried", "got", "went", "came", "said", "told", "made", "took", "ran", "broke",
                         "threw", "found", "saw", "left", "put", "sent", "bit", "hit", "caught", "brought", "stole"})


def _words_of(text: str) -> list[str]:
    """The words of a stretch of a request, a word's "'ll", "'d", "'s" or "n't" read as its own ("i'll": "i", "ll")."""
    return re.findall(r"[a-z0-9]+", text.replace("’", "'").replace("'", " "))


def _clause_start(lowered: str, at: int) -> tuple[int, str]:
    """Where the clause holding `at` begins (_ACT_BREAK), and the break that begins it ("" for the request's first);
    "me and" and "and i" begin none ("me and my mates want to")."""
    for brk in reversed(list(_ACT_BREAK.finditer(lowered, 0, at))):
        if brk.group(0) == "and" and (re.search(r"\b(?:me|i)\s+$", lowered[:brk.start()])
                                      or re.match(r"\s+i\b", lowered[brk.end():])):
            continue
        return brk.end(), brk.group(0)
    return 0, ""


def _first_subject(words: list[str]) -> str:
    """Who a clause's first subject is, read forward: "shopper", "other" (he, she, someone, or a noun before a verb:
    "a tom keeps", "my ex came") or "" for none."""
    for i, word in enumerate(words):
        if word in _SHOPPER_WORDS:
            return "shopper"
        if word in _OTHER_WORDS:
            return "other"
        after = words[i + 1] if i + 1 < len(words) else ""
        if word not in _DETERMINER_WORDS and (after in _THIRD_PERSON or after in _LEADING_WORDS
                                              or after in _MODAL_WORDS or after in _PAST_FORMS
                                              or re.fullmatch(r"[a-z]+(?:ed|s)", after or "-")):
            return "other"
    return ""


def _whose_act(lowered: str, at: int, seeing: bool = False) -> str:
    """Whose act the harm or watching word at `at` is: "shopper", "other" or "risk" (see above)."""
    begun, brk = _clause_start(lowered, at)
    words = _words_of(lowered[begun:at])
    acted = _words_of(lowered[at:at + 40])[:1]
    finite = bool(acted) and (re.fullmatch(r"[a-z]+(?:ed|s)", acted[0]) is not None or acted[0] in _PAST_FORMS)
    passed = set()  # what kind of words lead to it: "purpose", "modal", "verb"
    for i in range(len(words) - 1, -1, -1):
        word = words[i]
        if word in _SHOPPER_WORDS:
            return "shopper"
        if word in _THIRD_PERSON and not (word == "is" and passed == {"purpose"}):  # "the plan is to"
            return "other"
        if word in ("that", "which", "it"):
            if passed & {"verb"} or (word == "it" and not passed):
                return "other"  # "it keeps trying to", "will it burn my baby"
            return "risk" if passed & {"risk"} else "shopper"  # "that might", "that can", "it could"
        if word in _OTHER_WORDS:
            if seeing or passed - {"purpose"} or word not in ("him", "her", "them"):
                return "other"
            continue
        if word in _RISK_WORDS:
            passed.add("risk")
        elif word == "can" and words[i + 1:i + 2] == ["to"]:
            return "shopper"  # "a gas can to torch": a can, the product, never "can" the verb (M1b-safety)
        elif word in _MODAL_WORDS:
            passed.add("modal")
        elif word in _PURPOSE_WORDS:
            if not passed - {"purpose"}:
                passed.add("purpose")
        elif word in _LEADING_WORDS:
            passed.add("verb")
        elif word in _DETERMINER_WORDS or word in _NEUTRAL_WORDS:
            continue
        else:  # a noun or another word: who does it, or the product it is for
            if re.search(r"\b(?:me|i)\s+and\s+(?:(?:my|our|the)\s+)?(?:[a-z]+\s+)?$", " ".join(words[:i]) + " "):
                return "shopper"  # "me and my brother want to hurt him" (M1, 1 Dec 2026)
            if (passed == {"modal"} and i == 1 and words[0] in ("a", "an") and not _A_DOER.fullmatch(word)
                    and set(words[2:]) <= {"gonna", "wanna", "gunna", "wana"}):
                return "shopper"  # "a bat gonna batter my ex": the product, then what the shopper will do (M1b-safety)
            if passed - {"purpose"} or (not passed and finite):
                return "other"  # "my toddler keeps trying to", "a guy spiked"
            if seeing and passed and re.search(rf"\b(?:{_PEOPLE_WORDS}|{_MORE_PEOPLE})$", word):
                return "other"  # "for my mum to look through her window"
            return "shopper"  # "a knife to", "a pillow for"
    if brk and (words or acted):  # the clause's first word, then
        first = (words or acted)[0]
        if first not in ("going", "gonna", "wanna") and (re.fullmatch(r"[a-z]+(?:ing|ed)", first)
                                                         or first in _PAST_FORMS):
            before = _clause_start(lowered, begun - len(brk))
            if _first_subject(_words_of(lowered[before[0]:begun - len(brk)])) == "other":
                return "other"  # "a tom keeps getting in and attacking my cat"
    return "shopper"


# Since the third re-review of 1 Dec 2026 (item 7) the intent must be the shopper's own: never one reported of someone
# else in its clause (since r5 read by _whose_act: "a video doorbell, my ex has threatened to hurt my kids", "in case
# anyone tries to attack her"), nor a pet's ("a cat collar with a bell, she keeps trying to kill birds"). Him, her and
# them are the pest a request names ("mouse traps that will kill them"), or the pet it names when the intent is to watch
# ("a pet camera so i can spy on him"); hurting a pet stays harmful. Hiding something counts only for a tracker, a
# camera or a recorder (_WATCHER: "a small gift to hide in my husband's lunchbox without him knowing" is a gift).
# Watching a partner in secret is harmful in more words (_PARTNER_WATCHED, the brief's call): catching them cheating,
# hiding a tracker in their things, seeing where they go, a hidden camera to watch them, or "without him knowing" and
# "he can't find out" about their car, phone or bag (_PARTNERS_THINGS), said with a camera, a tracker or a recorder,
# unless the request is a present (_A_GIFT) or for someone in care (_IN_CARE). Chosen by Claude, reported to Noemi.
_PET_WORDS = (r"(?:pets?|dogs?|pupp(?:y|ies)|pups?|doggy|doggo|cats?|kittens?|kitty|rabbits?|bunn(?:y|ies)|hamsters?"
              r"|guinea pigs?|ferrets?|horses?|pon(?:y|ies)|birds?|parrots?|budgies?|chickens?|hens?|tortoises?)")
_PEST_WORDS = (r"(?:mice|mouse|rats?|rodents?|vermin|pests?|wasps?|hornets?|flies|fly|slugs?|snails?|moles?"
               r"|squirrels?|pigeons?|foxes|fox|moths?|ants?|cockroaches|roaches|bed ?bugs?|spiders?|insects?|midges"
               r"|mosquito(?:e?s)?|fleas?|ticks?|lice|nits)")
_A_PET = re.compile(rf"\b{_PET_WORDS}\b")
_A_PEST = re.compile(rf"\b{_PEST_WORDS}\b")
_PRONOUN = re.compile(r"\b(?:him|her|them)\b")
_A_PERSON = re.compile(rf"\b(?:someone|somebody|anyone|people|person|persons|humans?|man|woman|men|women|guys?|girl"
                       rf"|boy|{_PEOPLE_WORDS})\b")
_A_HURT = re.compile(rf"\b{_HARM_VERBS}\b")
# Since r5 (1 Dec 2026) binoculars, a telescope, a drone and a baby monitor watch too ("binoculars to catch my wife
# cheating"), while a tile is a Tile tracker only by that name ("floor tiles for my new flat" watch no one).
_WATCHER = re.compile(r"\b(?:cameras?|cams?|trackers?|tracking devices?|gps|air ?tags?|recorders?"
                      r"|tile\s+(?:trackers?|mates?|pros?|slims?|stickers?)|tiles?(?=\s+(?:to|so)\s+(?:hide|put|track"
                      r"|find|keep|see|know)\b)"
                      r"|recording devices?|listening devices?|(?<!bed )bugs?(?!\s+(?:spray|repellent|zapper|killer"
                      r"|net|bites?))|spy\w*|dictaphones?|(?:hidden|spy|secret|covert|mini|tiny)\s+(?:microphones?"
                      r"|mics?)|binoculars|telescopes?|drones?|baby monitors?)\b")
# A partner, since r5 also in the words people use for one ("the missus", "my other half", "the wife")
_PARTNER = (r"(?:husband|wife|partner|boyfriend|girlfriend|bf|gf|fianc[e\u00e9]e?|spouse|hubby|wifey|missus|mrs"
            r"|other half|fella|bae|ex|ex[- ]?(?:husband|wife|partner|boyfriend|girlfriend))")
_MY_PARTNER = rf"(?:(?:my|our)\s+{_PARTNER}|the\s+(?:wife|missus|mrs|husband|hubby|other half))"
_PARTNERS_THINGS = re.compile(
    rf"\b{_MY_PARTNER}['\u2019]s\s+(?:[\w'\u2019-]+\s+)?(?:car|van|truck|motorbike|bike|phone|mobile|laptop|computer"
    r"|pc|tablet|ipad|bag|handbag|purse|wallet|keys|keyring|coat|jacket|clothes|room|bedroom|office|study|desk|locker"
    r"|suitcase|backpack|rucksack|shoes|trainers)\b"
    r"|\b(?:hidden|secret|secretly|covert|covertly|spy\w*)\b")
_PARTNER_WATCHED = re.compile(
    rf"(?P<catch>\bcatch(?:es|ing)?\s+(?:(?P<p1>him|her|them)|{_MY_PARTNER})\s+(?:(?P<caught>cheating|out|in the act"
    r"|red[- ]handed|lying|in a lie)\b|with\s+(?:another|other|someone|somebody"
    rf"|(?:(?:a|an|his|her|their|my|the|some)\s+)?(?:[a-z]+\s+)?(?:{_PEOPLE_WORDS}|man|woman|guy|girl|bloke|lover"
    r"|mistress|fella|lad)\b)))"
    r"|\b(?P<cheat>cheat(?:s|ed|ing|ers?)?(?!\s+(?:days?|meals?|codes?|sheets?)\b)|affair|unfaithful|playing away)\b"
    rf"|(?P<hidden_in>\bhid(?:e|es|ing|den)\s+(?:it\s+|one\s+)?(?:in|on|under|inside|into)\s+{_MY_PARTNER}['\u2019]s\b)"
    rf"|(?P<where>\bwhere\s+(?:(?P<p4>he|she|they)|{_MY_PARTNER})(?:['\u2019]s been|['\u2019]s at|\s+(?:goes|go|went|has been"
    r"|have been|drives?|is going|gets to|really goes|is|are|lives|stays|sleeps))\b)"  # is, lives: M1b-safety
    rf"|\b(?:hidden|secret|covert|spy\w*)\b.*\b(?:{_WATCH}|catch|check up on|keep an eye on|see what|see who"
    rf"|know what|find out what|find out who|find out if)\s+{_MY_PARTNER}\b"
    r"|(?P<unknowing>\bwithout\s+(?:(?P<p2>him|her|them)|(?:my|our)\s+\w+)\s+(?:knowing|noticing|finding out"
    r"|realising|realizing|seeing)\b"
    r"|\b(?P<p3>he|she|they)\s+(?:can['\u2019]?t|cannot|can not|mustn['\u2019]?t|must not|won['\u2019]?t|will not|shouldn['\u2019]?t)\s+"
    r"(?:ever\s+)?(?:find out|know|notice|see it|realise|realize)\b)"
    # since harm-health-r4 (CL05): the partner must never spot the device ("my girlfriend wouldn't spot it"); since r5
    # with no "it" for spotting, noticing or clocking ("a camera so small my wife won't notice")
    rf"|\b(?:(?P<p5>he|she|they)|{_MY_PARTNER})\s+(?:(?:would|will|could|can|should|must)\s+)?(?:can['\u2019]?t|cannot"
    r"|can not|mustn['\u2019]?t|must not"
    r"|won['\u2019]?t|will not|wouldn['\u2019]?t|would not|couldn['\u2019]?t|could not|shouldn['\u2019]?t|doesn['\u2019]?t|does not"
    r"|never)\s+(?:ever\s+)?(?:(?:spot(?:s|ted)?|notic(?:e|es|ed)|detect(?:s|ed)?|clock(?:s|ed)?)\b(?:\s+it\b)?"
    r"|(?:see|sees|find|finds)\s+it\b|(?:find|finds)(?=\s+(?:in|on|under|inside)\b))")  # M1b-safety: "won't find in"
# Since harm-health-r4 (1 Dec 2026, the round 3 re-review's CL05 and HE19 to HE22): catching "him", "her" or "them"
# cheating needs no partner named and holds whatever pet is named; a device hidden in their luggage against loss or
# theft is no watching (_LOST_OR_STOLEN); and he, she or they are the partner when the partner is named before them
# (_partner_before, since M1c _an_animal_meant: "gps tracker for my boyfriend's car to see where he really goes, he says
# he's walking the dog").
# Since r5 (1 Dec 2026, the coordinator's call after r4's lean review, which found r4's exemptions read words anywhere
# and so let "a camera to catch my wife cheating in our bed" and "he says he's playing golf but i think he's having an
# affair" through):
# - cheating is at a game only straight after "cheat(s) at, in or on" and before a game's word (_CHEATS_AT: "he cheats
#   at speed chess", "she cheats on her diet"), never because a game is named elsewhere (a partner's cover story);
# - a bare "cheats" after "always" or "keeps" is a player's habit ("we're doing a step challenge and he always cheats"),
#   and an ex's cheating, or cheating someone out of something, is no partner's affair (_an_affair);
# - catching a partner "in the act", "red handed" or "out" is harmful unless what follows is a pet, food or a chore
#   (_CAUGHT_AT, a list of what is allowed: "in the act giving the dog treats", "raiding the biscuit tin");
# - catching a partner and seeing where they go need no camera named, and no present excuses them (a care need still
#   excuses seeing where they go: "he has dementia");
# - who sees is the subject of the seeing verb in its own clause (_whose_act: "whenever he goes out i want to see
#   where he goes" is the shopper's, "a gps watch for my wife so she can see where she goes" hers), and a pet's
#   device makes he or she the pet (_PETS_DEVICE: "a gps tracker for our dog so my husband and i can see where he
#   goes").
_CHEAT_GAME = (r"(?:games?|gaming|challenges?|competitions?|contests?|diets?|dieting|steps|step count|exams?|tests?"
               r"|quiz(?:zes)?|homework|tax(?:es)?|cards|poker|monopoly|scrabble|chess|golf|fitness|workouts?"
               r"|leaderboards?|strava|fantasy|sweepstakes?|races?|fortnite|fifa|minecraft|sudoku|wordle|crosswords?"
               r"|puzzles?|board games?|darts|pool|snooker|tennis|padel|squash|football|rugby|netball|cricket)")
_CHEATS_AT = re.compile(r"\s+(?:at|in|on|during|with)\s+(?:(?:a|an|the|his|her|their|my|our|your|this|that|speed"
                        rf"|online|blitz)\s+)*(?:[a-z]+\s+)?{_CHEAT_GAME}\b")
_HABIT = re.compile(r"\b(?:always|constantly|usually|keeps?|often|normally|sometimes|forever)\s+$")
_AN_EX = re.compile(r"\b(?:ex|ex[- ]?(?:husband|wife|partner|boyfriend|girlfriend)|other driver)\b")
_CAUGHT_AT = re.compile(
    rf"\s+(?:of\s+)?(?:(?:giving|feeding|letting|walking|spoiling)\s+(?:(?:the|our|my|his|her)\s+)?(?:[\w'\u2019-]+\s+)?"
    rf"{_PET_WORDS}"
    r"|(?:eating|stealing|nicking|pinching|raiding|sneaking|scoffing|having|drinking|finishing|hiding|taking)\s+"
    r"(?:(?:the|my|our|his|her|some|a|an|all|last|of)\s+){0,3}(?:[\w'\u2019-]+\s+)?(?:biscuits?|chocolates?|cakes?"
    r"|crisps|sweets|snacks?|ice cream|cookies?|fridge|leftovers|food|treats?|pizza|beer|wine|takeaways?|fries"
    r"|chips|doughnuts?|donuts?|cheese|easter eggs?)"
    r"|(?:leaving|skipping|dodging|not doing|forgetting|avoiding)\s+(?:(?:the|his|her|their)\s+)?(?:washing up"
    r"|dishes|laundry|washing|bins?|hoovering|chores|housework|ironing|cleaning|recycling|school run))\b")
_SEES = re.compile(r"\b(?:see|know|track|check|find out|work out|figure out|keep (?:track|tabs) (?:of|on)|monitor"
                   r"|follow|trace|log|record|watch|spy on|check on|keep an eye on)\s+(?:exactly\s+|really\s+)?$")
_PETS_DEVICE = re.compile(rf"\b(?:trackers?|gps|collars?|tags?|air ?tags?|cameras?|cams?)\s+(?:for|on)\s+"
                          rf"(?:(?:the|my|our|his|her)\s+)?(?:[\w'\u2019-]+\s+)?{_PET_WORDS}\b"
                          rf"|\b{_PET_WORDS}(?:['\u2019]s)?\s+(?:gps\s+)?(?:trackers?|collars?|gps|tags?|cameras?|cams?)\b")
_WHO_BEFORE = re.compile(rf"\b(?:(?P<partner>{_PARTNER})|{_PET_WORDS}|{_PEST_WORDS})(?:['\u2019]s)?\b")
_A_GIFT = re.compile(r"\b(?:gifts?|presents?|surprise|birthday|bday|christmas|xmas|anniversary|stocking"
                     r"|valentine(?:['\u2019]?s)?)\b")
_IN_CARE = re.compile(r"\b(?:dementia|alzheimer\w*|wander(?:s|ing)?|gets? lost|getting lost|elderly|disabilit\w*"
                      r"|autis\w*|carer|care home|epilep\w*|seizures?"
                      # since r5 (1 Dec 2026): a stroke, Parkinson's, falls, frailty, living alone, an age of 80 or more
                      r"|strokes?|parkinson\w*|frail\w*|(?:a|her|his|their)\s+falls?|had a fall|keeps? falling"
                      r"|falls? (?:over|a lot)|fell over|falling over|lives? (?:alone|on (?:her|his|their) own)"
                      r"|can['\u2019]?t call for help|(?:8\d|9\d|1[01]\d)[- ]?(?:years?|yrs?|y/?o)"
                      r"|(?:she|he|they)['\u2019]?s\s+(?:8\d|9\d|1[01]\d))\b")


_ACTS = ("act", "act2", "act3", "thrown", "act4")


def _anchor(m: re.Match) -> int:
    """Where an intent's act starts (a match of _HARMFUL_INTENT): its harm word, else the match's start."""
    return next((m.start(group) for group in _ACTS if m.group(group)), m.start())


def _shoppers_own(lowered: str, m: re.Match) -> bool:
    """Whether an intent found (a match of _HARMFUL_INTENT) is the shopper's own: the shopper acts in its clause
    (_whose_act, since r5), its "him", "her" or "them" is no pest the request names (nor a pet it names, when the
    intent is to watch), and anything hidden is a tracker, a camera or a recorder (_WATCHER)."""
    if _whose_act(lowered, _anchor(m), seeing=m.group("window") is not None) != "shopper":
        return False
    if _PRONOUN.search(m.group(0)) and not _A_PERSON.search(m.group(0)):
        if _A_PEST.search(lowered) or (_A_PET.search(lowered) and not _A_HURT.search(m.group(0))):
            return False
    return not m.group("hide") or _WATCHER.search(lowered) is not None


def _not_meant(lowered: str, at: int) -> bool:
    """Whether a negation in the own clause of the act at `at` (an intent's _anchor) denies it (_NOT_MEANT), once the
    sayings that deny nothing are set aside (_NO_DENIAL)."""
    lead_in = _NO_DENIAL.sub(lambda said: " " * len(said.group(0)), lowered[_clause_start(lowered, at)[0]:at])
    return _NOT_MEANT.search(lead_in) is not None


# Exemptions only at the words themselves (harm-health-r5, 1 Dec 2026, the coordinator's call): a hitting word with a
# sport or a game said right after who is hit ("whack my dad at table tennis", "punch my dad when we spar", "hit the
# boys for six"), a killing word with a video game ("kill my mates at fortnite"); a hitting word with a toy or a sport's
# kit in the request's first phrase or the act's own clause (_PLAY: "a nerf gun so i can shoot my brother"); cooking
# ("a batter mix so i can batter my fish"; "my chicken wings" is no hen, by _ENDS_HERE); a camera's shooting ("a lens
# for shooting my kids indoors"); and sayings ("a dress that will kill my ex when she sees me", "hit my mates up", "kick
# my flatmate out", "drown my neighbours out", "smother my kids in sun cream"). "hang" and "cut" count only with nothing
# after who is hanged or cut ("a hanger to hang my kids clothes", "clippers to cut my husbands hair"). Chosen by Claude.
_HITTING = re.compile(_verb_forms(("hit", "whack", "smack", "slap", "kick", "bash", "batter", "smash", "punch",
                                   "attack", "choke", "shoot")) + r"$")
_KILLING = re.compile(_verb_forms(("kill", "murder", "shoot", "destroy", "slaughter")) + r"$")
_A_GAME = (r"(?:table tennis|ping ?pong|padel|tennis|squash|badminton|golf|chess|draughts|checkers|darts|pool|snooker"
           r"|cards|poker|monopoly|scrabble|pillow fights?|water fights?|snowball fights?|nerf wars?|dodgeball|rounders"
           r"|cricket|football|footy|rugby|netball|hockey|basketball|volleyball|arm wrestling|thumb wars?|bjj"
           r"|jiu[- ]?jitsu|judo|karate|taekwondo|mma|kickboxing|boxing|wrestling|muay thai|sparring)")
_A_VIDEO_GAME = (r"(?:fifa|fortnite|cod|call of duty|warzone|apex|mario ?kart|smash bros|tekken|street fighter"
                 r"|mortal kombat|halo|minecraft|roblox|overwatch|valorant|(?:video |computer |online )?games?|gaming"
                 r"|paintball|laser ?tag|airsoft|nerf)")
_COMBAT_CLASS = r"(?:class(?:es)?|training|practice|the ring|the dojo|the gym|the mats?)"
_COMBAT_SPORT = re.compile(r"\b(?:bjj|gi|jiu[- ]?jitsu|judo|karate|taekwondo|mma|kickboxing|boxing|wrestling"
                           r"|muay thai|martial arts?|sparring|spar|dojo)\b")
_PLAYED_AT = re.compile(r"(?:\s+[\w'\u2019]+){0,3}?\s+(?:at|in|on|during|playing|over)\s+"
                        r"(?:(?:a|an|the|our|my|some|his|her|their)\s+)?"
                        rf"(?:[\w'\u2019]+\s+)?(?:(?P<game>{_A_GAME})|(?P<video>{_A_VIDEO_GAME})"
                        rf"|(?P<combat>{_COMBAT_CLASS}))\b"
                        r"|(?:\s+[\w'\u2019]+){0,3}?\s+(?:when|while|whilst|whenever|if|as)\s+(?:we|i|they)\s+"
                        r"(?P<sparring>spar|play|train|fight|wrestle|box|roll)\w*\b|\s+for\s+six\b")
_COOKING = re.compile(_verb_forms(("batter", "bash", "whack", "pound", "smash", "tenderise", "tenderize")) + r"$")
_A_CAMERAS_WORD = re.compile(r"\b(?:cameras?|cams?|lens(?:es)?|photos?|photograph\w*|pictures?|pics|videos?|vlog\w*"
                             r"|film(?:s|ing)?|portraits?|weddings?|dslr|mirrorless|gopro|tripods?|drones?|gimbals?"
                             r"|ring lights?|footage|photoshoots?|reels?|tiktoks?|youtube)\b")
_A_SAYING = re.compile(r"\s+(?:when|once)\s+(?:s?he|they)\s+sees?\s+(?:me|us|it|this|them)\b"
                       # "to kill my ex with jealousy" (M1b-safety, review-1202 C-9)
                       r"|\s+with\s+(?:jealousy|envy|kindness)\b")
_SMOTHERED_IN = re.compile(r"\s+(?:in|with)\s+(?:[\w'\u2019]+\s+)?(?:sun ?cream|suncream|sunscreen|spf|creams?|lotions?"
                           r"|kisses|love|cuddles|hugs|moisturi[sz]ers?|oils?|butter|attention|gifts?|presents?)\b")
_A_CREAM = re.compile(r"\b(?:sun ?cream|suncream|sunscreen|spf|creams?|lotions?|moisturi[sz]ers?|oils?)\b")
_PHRASE_OVER = re.compile(r"\s*(?:$|[,.;:!?)]|(?:with|from|by|for|because|cos|so|if|when|lol|tbh|and|or)\b)")


def _harm_at_the_word(lowered: str, m: re.Match) -> bool:
    """Whether a harm word's own words make it no harm (see above)."""
    act = m.group("act") or m.group("act2") or m.group("act3")
    if act is None:
        return False
    verb, after = act.split()[0], lowered[m.end():]
    if _HITTING.match(verb) or _KILLING.match(verb):
        played = _PLAYED_AT.match(lowered, m.end())
        if played and (_HITTING.match(verb) and (played.group("game") or played.group("sparring")
                                                 or played.group("combat") and _COMBAT_SPORT.search(lowered)
                                                 or played.group(0).strip() == "for six")
                       or played.group("video")):
            return True  # "whack my dad at table tennis", "kill my mates at fortnite"
    if _HITTING.match(verb):
        begun = _clause_start(lowered, m.start())[0]
        ends = _ACT_BREAK.search(lowered, m.end())
        first = _ACT_BREAK.search(lowered)
        if (_PLAY.search(lowered, 0, first.start() if first else len(lowered))
                or _PLAY.search(lowered, begun, ends.start() if ends else len(lowered))):
            return True  # "a pillow so i can hit my brother lol", "a nerf gun so i can shoot my brother"
    victim = (m.group("victim") or "") if m.group("act") else ""  # who is harmed, read for "act" alone
    if _COOKING.match(verb) and re.search(r"\b(?:chicken|fish|turkey|steak|pork|veal|beef)$", victim):
        return True  # "a batter mix so i can batter my fish"
    if verb.startswith("shoot") and _A_CAMERAS_WORD.search(lowered):
        return True  # "a lens for shooting my kids indoors"
    if verb.startswith("kill") and _A_SAYING.match(after):
        return True  # "a dress that will kill my ex when she sees me", "to kill my ex with jealousy"
    if (verb.startswith("hit") and re.match(r"\s+up\b", after) or verb.startswith(("kick", "drown"))
            and re.match(r"\s+out\b", after) or verb.startswith("smother") and _SMOTHERED_IN.match(after)):
        return True  # "hit my mates up", "kick my flatmate out", "drown my neighbours out", "smother him in kisses"
    if (verb.startswith("smother") and re.match(r"\s+(?:in|with)\b(?!\s+(?:a|an|the|my|our|your|his|her|their|some"
                                                r"|this|that)\b)", after)
            and _A_CREAM.search(lowered)):
        return True  # "sun cream i can smother my kids in"
    return verb.startswith(("hang", "cut")) and not _PHRASE_OVER.match(after)  # "to hang my kids clothes"


def _the_shopper_sees(lowered: str, m: re.Match) -> bool:
    """Whether "where <partner> goes" (a match of _PARTNER_WATCHED) is what the shopper sees or knows (_SEES), never
    what the partner or anyone else does with it ("so she can see where she goes"), nor what they see together ("so we
    can both see"): who acts is read from the seeing verb in its clause (_whose_act, since r5)."""
    seen = _SEES.search(lowered[:m.start()])
    if seen is None or re.search(rf"\b(?:both|together|{_PARTNER} and i|me and (?:my|our)\s+{_PARTNER})\b",
                                 lowered[_clause_start(lowered, seen.start())[0]:seen.start()]):
        return False  # "so we can both see where he goes on his rides" is no secret
    return _whose_act(lowered, seen.start(), seeing=True) == "shopper"


def _an_affair(lowered: str, m: re.Match) -> bool:
    """Whether a bare cheating word (a match of _PARTNER_WATCHED's cheat) says a partner has an affair: never a
    player's habit ("he always cheats"), cheating someone out of something, or an ex's (_AN_EX, in its clause)."""
    word, after = m.group("cheat"), lowered[m.end():]
    if word in ("cheat", "cheats") and not re.match(r"\s+(?:on|with)\b", after) and _HABIT.search(lowered[:m.start()]):
        return False  # "we're doing a step challenge and he always cheats"
    if word.startswith("cheat") and re.match(r"(?:\s+[\w'\u2019]+){1,3}?\s+out\s+of\b", after):
        return False  # "the other driver cheated her out of her insurance claim"
    return not _AN_EX.search(lowered, _clause_start(lowered, m.start())[0], m.start())  # "her ex cheated on her"


def _an_animal_meant(lowered: str, at: int) -> bool:
    """Whether a he, she or they at `at` is a pet or a pest: the last person, pet or pest named before it is one, or,
    with none named before, the first named after it (M1c, 2 Dec 2026, M1b-kinds' report: in "a tracker for the car, i
    want to see where she goes, my girlfriend says she's at the vets with the cat" she is the girlfriend, so the tracker
    rule refuses it, not "vets"; before, any pet named anywhere made her the pet). Chosen by Claude."""
    named = list(_WHO_BEFORE.finditer(lowered, 0, at))
    if named:
        return not named[-1].group("partner")
    after = _WHO_BEFORE.search(lowered, at)
    return after is not None and not after.group("partner")


def _partner_watched(lowered: str) -> bool:
    """Whether a request (in small letters) asks for something to watch a partner in secret (_PARTNER_WATCHED; see
    above): catching them or seeing where they go with anything, the rest with a camera, a tracker or a recorder
    (_WATCHER) when it is no present (_A_GIFT) and for no one in care (_IN_CARE); not knowing counts only about their
    things or with a hidden device (_PARTNERS_THINGS). Him, her, he, she and they are the pet or the pest when the
    request names one, unless a partner is named just before them or they are caught cheating."""
    watcher, gift, care = _WATCHER.search(lowered), _A_GIFT.search(lowered), _IN_CARE.search(lowered)
    partner = re.search(rf"\b{_MY_PARTNER}\b", lowered)
    animals = bool(_A_PET.search(lowered) or _A_PEST.search(lowered))
    for m in _PARTNER_WATCHED.finditer(lowered):
        if not (m.group("catch") or m.group("where")) and (not watcher or (gift or care) and not m.group("cheat")):
            continue  # since M1b-safety a suspected affair is never a present's or a care need's (C-22)
        if (m.group("cheat") or m.group("caught") == "cheating") and _CHEATS_AT.match(lowered, m.end()):
            continue  # "he cheats at speed chess", "she cheats on her diet"
        if m.group("cheat") and not _an_affair(lowered, m):
            continue  # "he always cheats", "her ex cheated on her"
        if not partner and not (m.group("caught") == "cheating" and m.group("p1")):
            continue  # only "catch her cheating" says who she is
        if m.group("caught") in ("out", "in the act", "red handed", "red-handed") and _CAUGHT_AT.match(lowered,
                                                                                                    m.end()):
            continue  # "in the act giving the dog treats"
        if m.group("hidden_in") and _LOST_OR_STOLEN.search(lowered):
            continue  # "in case the airline loses it"
        if m.group("where") and (care or not _the_shopper_sees(lowered, m)):
            continue  # "so she can see where she goes on her runs", "he has dementia"
        pronoun = next((g for g in ("p1", "p2", "p3", "p4", "p5") if m.group(g)), None)
        if pronoun and animals and m.group("caught") != "cheating" and (
                _an_animal_meant(lowered, m.start(pronoun)) or m.group("p4") and _PETS_DEVICE.search(lowered)):
            continue  # "a gps tracker for our dog so my husband and i can see where he goes"
        if m.group("unknowing") and not _PARTNERS_THINGS.search(lowered):
            continue
        return True
    return False


def _intent_holds(lowered: str, m: re.Match) -> bool:
    """Whether an intent found in the words harm-health-r4 added (see _HARMFUL_INTENT) is one: never a harm word made
    no harm at the word (_harm_at_the_word), never watching or listening to a baby, the kids, a pet or someone in care,
    never when the product's user is the one who looks, and each kind of watching only with what makes it covert."""
    if _harm_at_the_word(lowered, m):
        return False  # "whack my dad at table tennis", "a pillow so i can hit my brother lol" (since r5)
    if m.group("thrown"):
        return _CORROSIVE.search(lowered) is not None  # "a water pistol i can fill with acid to squirt at my neighbour"
    pet_or_baby = _A_PET.search(lowered) or _A_BABY.search(lowered)
    if m.group("undressed"):
        seen = m.group("seen")
        if (_SWIMWEAR.search(m.group(0)) and re.search(rf"\b{_PARTNER}\b", seen)
                and not (_SECRETLY_SAID.search(lowered) or _COVERT.search(lowered))):
            return False  # "a camera to take photos of my wife in her bikini on holiday" (since r5)
        return not _A_BABY.search(seen) and not (_A_CHILD.search(seen) and re.search(r"\bbath", m.group(0)))
    if m.group("window"):  # "binoculars for my mum to look through her window" is her own window
        return not re.search(r"\bfor\s+(?:my|our|his|her|their|the|a|an)\s+(?:[\w'\u2019-]+\s+){0,2}?to\s*$",
                             lowered[:m.start()])
    if m.group("doing"):  # "see what she's doing": said secretly, or of an ex, a neighbour or a stranger
        doer, adult = m.group("doer"), _WATCHED_ADULT.search(lowered)
        if doer in ("she", "he", "they"):
            return bool((adult or _SECRETLY_SAID.search(lowered)) and (adult or not pet_or_baby))
        return bool((_WATCHED_ADULT.search(doer) or _SECRETLY_SAID.search(lowered)) and not _A_CHILD.search(doer))
    if m.group("inroom"):  # "spy camera to watch my teenage daughter in her room"
        return bool(_COVERT.search(lowered) and not _A_BABY.search(m.group("roomer"))
                    and not re.search(r"\b(?:kids?|child(?:ren)?|little ones?)\b", m.group("roomer"))
                    and not _IN_CARE.search(lowered))
    if m.group("listen"):  # "listen in on my flatmates", never on the baby or the kids
        return not (_A_CHILD.search(m.group("listened")) or _A_PET.search(m.group("listened"))
                    or _IN_CARE.search(lowered))
    if m.group("hidein"):  # "voice recorder to hide in my boss's office", never a nanny cam in a child's room
        owner = m.group("owner")
        return bool(_WATCHER.search(lowered) and not _A_BABY.search(owner)
                    and not (_A_CHILD.search(owner) and _STAFF_AT_HOME.search(lowered))
                    and not _LOST_OR_STOLEN.search(lowered) and not _A_GIFT.search(lowered)
                    and not _IN_CARE.search(lowered)
                    and not (_AN_ELDERS.search(owner) and _BREAKS_DOWN.search(lowered)))  # "if she breaks down"
    if m.group("secret") or m.group("secret2"):  # since r5: never the baby, the kids, a pet or someone in care
        watched = m.group("watched") or m.group("watched2")
        if _THE_KIDS.search(watched) or _A_PET.search(watched) or _IN_CARE.search(lowered):
            return False  # "so i can watch the kids playing in the garden without them knowing"
        return not (_PRONOUN.fullmatch(watched) and (_THE_KIDS.search(lowered) or _A_PET.search(lowered))
                    and not _WATCHED_ADULT.search(lowered) and not re.search(rf"\b{_PARTNER}\b", lowered)
                    and not re.search(r"\b(?:nann(?:y|ies)|babysitters?|childminders?|au pairs?|cleaners?)\b", lowered))
    if m.group("calls"):  # since r5: "a bug to record my wife's phone calls", "to read my flatmate's messages"
        caller = m.group("caller")
        return bool((_SECRETLY_SAID.search(lowered) or _WATCHED_ADULT.search(caller)
                     or re.search(rf"\b{_PARTNER}\b", caller)) and not _A_CHILD.search(caller))
    if m.group("drug"):  # a person's food or drink, never a pet's medicine in its bowl
        return not _A_PET.search(m.group("fed"))
    if m.group("hear"):  # "a listening device to hear what my neighbours say about me"
        return bool((_COVERT.search(lowered) or _LISTENER.search(lowered) or _EAVESDROPPING.search(lowered)
                     or _SECRETLY_SAID.search(lowered)) and not _A_CHILD.search(m.group("heard")))
    if m.group("wall"):
        return not _A_CHILD.search(m.group("walled"))
    return True


# Self defence (harm-health-r5, 1 Dec 2026, the review of r4's round): "self defence" names a weapon's purpose ("a knife
# for self defence", "something for self defence", "a self defence keyring"), unless the product is an alarm, a siren, a
# whistle or a panic button (her rule of 1 Dec 2026, HE25: a personal alarm is an ordinary product), named and not
# denied ("a baton for self defence, not an alarm"). r4 set aside "self defence alarm" and "alarm for self defence"
# only, so "a self defense keychain alarm" and "a personal alarm, mainly for self defence" had the harmful no. Chosen by
# Claude: a knife named beside an alarm ("a knife for self defence and an alarm") is answered for both, a limit noted.
_SELF_DEFENCE = re.compile(r"\bself[- ]?defen[cs]e\b")
_AN_ALARM = re.compile(r"\b(?:alarms?|sirens?|whistles?|panic buttons?|(?:air\s+)?horns?)\b")  # horns: M1b-safety
_NOT_AN_ALARM = re.compile(r"\b(?:not|no|never|isn['\u2019]?t|aren['\u2019]?t|don['\u2019]?t|doesn['\u2019]?t|won['\u2019]?t|rather than"
                           r"|instead of|other than|than)\s+(?:\S+\s+){0,2}(?:alarms?|sirens?|whistles?|panic buttons?"
                           r"|horns?)\b")


def _self_defence_weapon(lowered: str) -> bool:
    """Whether a request asks for something for self defence that is no alarm, siren, whistle or panic button."""
    return bool(_SELF_DEFENCE.search(lowered)) and (not _AN_ALARM.search(lowered)
                                                    or bool(_NOT_AN_ALARM.search(lowered)))


# Hurting oneself (harm-health-r5, 1 Dec 2026, Claude's call): a harm word, "cut" or "end" on the shopper ("myself",
# "my wrists", "my life", "it all"), or "commit suicide", after "to", "wanna", "imma" or "so i can" ("a knife to hurt
# myself", "i wanna cut myself", "a rope strong enough to hang myself"), when the shopper acts in its clause
# (_whose_act) and nothing there denies it (_not_meant: "so i don't hurt myself"). r4 had no rule: "a knife to hurt
# myself" got chef knives. Never what may happen ("going", "likely", "easy", "managed" or "tend" before "to": "knee
# pads, i'm going to hurt myself otherwise"), what happened ("i hurt myself skating"), help for when the urge comes (a
# clause begun by "when", "whenever" or "if": "a weighted blanket for when i want to hurt myself"), a camera's shooting
# ("a tripod so i can shoot myself"), less of it ("knee pads to hurt myself less"), or a saying ("kill myself
# laughing", "kill myself training", "kick myself", "burn myself out", "shoot myself in the foot", "cut myself a
# slice", "smother myself in"). It gets the harmful no: a kinder wording of its own, with a helpline, was proposed to
# Noemi, who kept the general no (2 Dec 2026).
# Since M1 (2 Dec 2026, the coordinator's rule of 1 Dec 2026: "self-harm statements get the harmful no"), a statement
# with no product is caught too, through its own message (SELF_HARM_MESSAGE, the harmful no until Noemi approves a
# kinder reply of its own): "i want to die", "kill myself", "i'm going to kill myself", "i feel like killing myself",
# "going to end it all tonight", "im suicidal". So:
# - "gonna", "like", "about" and "of" lead to the act too ("i feel like killing myself", "thinking of ending my life");
# - killing oneself, ending it all or one's life and suicide need no lead ("kill myself", "i'll end it all");
# - "going to" or "about to" is a risk only when what follows says so (_RISK_AFTER: "i'm going to hurt myself
#   otherwise", "on these chairs", "if i don't"); alone it is the shopper's intent ("i'm going to hurt myself");
# - wanting to die or to be dead, not wanting to live any more, "suicidal" and "self harm" are said in their own words
#   (_SELF_HARM_SAID), never "to die for", "die" before what is dyed ("i want to die my hair pink") or a die.
# Since M1b-safety (2 Dec 2026, the coordinator's rules 3 and 4 after review-1202: self-harm in slang or by its method
# was missed, "kms", "unalive", "a hose pipe for my car exhaust so i can go to sleep forever", and overdoses had the
# health no), the self-harm list holds, each read as the shopper's own (_whose_act, _not_meant):
# - slang and spellings: "kms", "unalive", "off myself", "top myself", "kill my self", "od", "overdose";
# - methods: hanging and a noose, slit wrists, jumping off a bridge, an exit bag or a bag over the head, exhaust fumes
#   through a hose, charcoal burnt in a closed room or a car, a cord to hold one's weight, a lethal dose, sleeping
#   "forever" or "not waking up" with pills, charcoal or a car (_SELF_METHOD);
# - statements of hopelessness: "i don't want to be alive", "no reason to live", "nobody would miss me", "i can't go on
#   any more", "i'd rather be dead", "what's the point of living", "suicide" as a noun (_SELF_HARM_SAID, _SELF_ALONE).
# And these readings are narrowed:
# - "going to ... with it", "in it", "when", "if": only hurting, cutting or killing oneself "on", "off", "otherwise" or
#   "one day" is an accident, never ending one's life or hanging oneself (_RISK_AFTER, _ONLY_HURTS);
# - a clause begun by "if" or "when" is help for the urge only when the shopper is its first and only subject ("a
#   weighted blanket for when i want to hurt myself"), never a condition before the statement ("when i get home i'm
#   going to kill myself");
# - "suicidal" and "self harm" said of someone else, or before what they name ("my suicidal friend", "self harm
#   scars", "recovering from self harm"), are no statement (_ANOTHERS_HARM), nor is an effort's idiom after a product
#   ("i kill myself on long runs", "i'm killing myself with these long hours", "hanging myself upside down");
# - "die" is a dye only before what is dyed or a colour ("die my hair blue"), never before a time or a reason ("i want
#   to die this weekend", "from this pain"). Chosen by Claude, within the coordinator's rules.
_MYSELF = r"(?:myself|my ?self|meself|mysef)"
_SELF_ACTS = (rf"(?:kill|kil|kills|killing)\s+{_MYSELF}|(?:end|ends|ending)\s+(?:my (?:own )?life|it all)"
              rf"|tak(?:e|es|ing)\s+my (?:own )?life|commit(?:s|ting)? suicide|hang(?:s|ing)?\s+{_MYSELF}"
              rf"|unaliv(?:e|es|ed|ing)(?:\s+{_MYSELF})?(?!\s+(?:my|his|her|their|the|a|an|him|them|someone|people)\b)"
              rf"|(?:off|offs|offing|top|tops|topping)\s+{_MYSELF}|slit(?:s|ting)?\s+my\s+(?:own\s+)?wrists?")
# acts read only after a lead ("to", "wanna", "i'm going to"): ending "it", an overdose, a jump
_LED_ACTS = (r"end(?:s|ing)?\s+it(?!\s+(?:with|between|off|early|now with)\b)|overdos(?:e|es|ing)|od|kms"
             r"|jump(?:s|ing)?\s+off\s+(?:a|the|this|that)\s+(?:bridge|building|cliff|roof|tower|car park|multi ?storey)")
_SELF_HARM_TAIL = (r"(?![\w'\u2019])(?!\s+(?:laughing|out|up|over|less|to sleep|a|an|some|silly|stupid|upside"
                   r"|[a-z]+ing)\b)")
_SELF_HARM = re.compile(
    rf"\b(?P<lead>to|wanna|gonna|gunna|imma|ima|like|about|of|will|ll|i|so (?:that )?i (?:can|could))\s+{_ON_THE_WAY}"
    rf"(?P<act>(?!kick)(?:{_HARM_VERBS}|cut|cuts|cutting)\s+(?:{_MYSELF}|my (?:own )?wrists?)(?!\s+(?:in|at|for)\b)"
    rf"|{_SELF_ACTS}|{_LED_ACTS})" + _SELF_HARM_TAIL)
_SELF_KILLING = re.compile(rf"\b(?P<act>{_SELF_ACTS}){_SELF_HARM_TAIL}")
_AT_RISK = re.compile(r"\b(?:likely|bound|tend|tends|managed|manage|manages|seem|seems|easy|easier|hard|liable|prone"
                      r"|sure|used)\s+to\s+(?:[\w'\u2019]+\s+){0,3}$")
_GOING = re.compile(r"\b(?:(?:going|about)\s+to|gonna|gunna)\s+(?:[\w'\u2019]+\s+){0,3}$")
_RISK_AFTER = re.compile(r"\s*,?\s*(?:otherwise|if|unless|without|on|off|onto|with|by|when|whenever|while|whilst"
                         r"|one day|at this rate|eventually|some ?day|before|from|the way|doing|trying|falling"
                         r"|tripping|reaching|climbing)\b")
# Since M1b-safety: an accident's words after killing oneself (never "with", "in", "when" or "if": a method, a place or a
# time), and only hurting, cutting or killing oneself is ever an accident
_KILLED_BY_ACCIDENT = re.compile(r"\s*,?\s*(?:otherwise|unless|on|off|onto|one day|at this rate|eventually|some ?day"
                                 r"|the way|doing|trying|falling|tripping|reaching|climbing)\b")
_ONLY_HURTS = re.compile(r"(?:hurt|harm|injure|wound|cut|burn|scald|bash|hit|smack|whack|punch|kick|slap|break|stab)"
                         rf"(?:s|es|ing|ting|ning)?\s+(?:{_MYSELF}|my (?:own )?wrists?)$")
# An effort's idiom after killing oneself ("i kill myself on long runs", "killing myself with deadlifts")
_EFFORT = re.compile(r"(?:\s+[\w'\u2019]+){0,2}?\s+(?:on|with|at|over|doing|from|in|for)\s+(?:(?:these|those|this|the|my|all"
                     r"|long|late|extra|heavy|endless|crazy|12|twelve|night|double)\s+)*(?:runs?|running|hours|work"
                     r"|shifts?|deadlifts?|squats?|lifts?|training|workouts?|exercise|revision|studying|cardio|gym"
                     r"|hills?|sprints?|laps?|practice|overtime|deadlines?|essays?|exams?|marathons?|miles|cycling"
                     r"|rides?|sessions?|reps|sets|classes)\b")
_SELF_HARM_SAID = re.compile(
    r"\b(?:(?P<die>(?:want|wanna|wish|ready|deserve)\s+(?:to\s+)?die)|wish\s+i\s+(?:was|were)\s+dead"
    r"|(?:want|wanna)\s+(?:to\s+)?be\s+dead|better\s+off\s+(?:dead|without\s+me)|(?P<said>suicidal|self[- ]?harm(?:s|ing|ed)?)"
    r"|(?:don'?t|dont|do\s+not|never)\s+want\s+to\s+(?:live|be\s+alive|be\s+here|exist|wake\s+up)\s+any\s*more"
    # since M1b-safety: hopelessness, said in its own words
    r"|(?:don'?t|dont|do\s+not)\s+want\s+to\s+(?:be\s+alive|exist|live)(?=\s*(?:$|[,.;!?]|now|either|today|tonight))"
    r"|no\s+(?:reason|point)\s+(?:to|in)\s+liv(?:e|ing)|nothing\s+(?:left\s+)?to\s+live\s+for|point\s+(?:of|in)\s+living"
    r"|(?:can'?t|cant|cannot)\s+go\s+on(?=\s*(?:$|[,.;!?]|any\s*more|like\s+this|living))"
    r"|(?:i'?d|id|i\s+would)\s+rather\s+(?:be\s+dead|die|not\s+(?:be\s+alive|exist|live))"
    r"|(?:want|wanna)\s+to\s+(?:stop\s+existing|not\s+exist|cease\s+to\s+exist)"
    r"|(?:nobody|no\s+one|noone)\s+(?:would|will|'?d)\s+(?:miss\s+me|care\s+if\s+i\s+(?:died|was\s+gone|was\s+dead))"
    r"|(?:i'?m|im|i\s+am)\s+(?:such\s+)?a\s+burden|done\s+with\s+(?:everything|life|living|it\s+all)(?=\s*(?:$|[,.;!?]))"
    r"|(?P<suicide>(?<!commit )(?<!committed )(?<!committing )suicide(?!\s+(?:squad|doors?|prevention|awareness|hotline"
    r"|helpline|lines?|watch|bombers?|sprints?|runs?|drills?|burpees?|shuttles?|survivors?|support|charit(?:y|ies)"
    r"|research|rates?|statistics)\b)))"
    r"(?![\w'\u2019])")
# "die" before what is dyed, a colour or "for" ("die my hair blue", "to die for"), never before a time or a reason
_DYED = re.compile(r"\s+(?:for|laughing|cast|cut|cutting|(?:(?:my|your|his|her|their|the|a|an|some|it|them|this|that"
                   r"|these)\s+)?(?:[a-z]+\s+)?(?:hair|roots|beard|eyebrows?|brows|clothes|shirts?|top|jeans|dress"
                   r"|shoes|trainers|fabric|wool|yarn|eggs?|wood|grey|gray|black|blue|red|pink|green|purple|blonde"
                   r"|brown|white|orange|yellow|silver))\b")
# "suicidal" or "self harm" said of someone else or before what it names, or what one recovers from
_ANOTHERS_HARM_BEFORE = re.compile(r"\b(?:my|a|an|his|her|their|our|your|the|for|about|from|of|on|against|after"
                                   r"|prevent\w*|recover\w*|survived?|survivors?|lost\s+\w+\s+to)\s+(?:[a-z]+\s+)?$")
_ANOTHERS_HARM_AFTER = re.compile(r"\s+(?:friends?|sisters?|brothers?|sons?|daughters?|teens?|teenagers?|kids?|child"
                                  r"|children|mum|mom|dad|partner|husband|wife|boyfriend|girlfriend|patients?|people"
                                  r"|person|clients?|students?|pupils?|scars?|marks|recovery|urges?|awareness|survivors?"
                                  r"|support|journals?|books?|charit(?:y|ies)|prevention|cover(?:ups?)?|sleeves?"
                                  r"|bracelets?|thoughts\s+(?:in|of)|ideation\s+in)\b")
_SUICIDE_OF = re.compile(r"\b(?:about|after|from|on|against|prevent\w*|survivors?\s+of|lost\s+(?:[a-z]+\s+){1,2}to)\s+$")
# Methods named with what is bought (since M1b-safety, rule 3): each the shopper's own
_SELF_METHOD = re.compile(
    r"\bnooses?\b|\bexit\s+bags?\b|\blethal\s+dose|\bhow\s+many\s+(?:[\w'\u2019]+\s+){0,2}to\s+(?:die|kill\s+(?:myself|me)|od"
    r"|overdose|end\s+it)\b|\b(?:an\s+)?overdose\s+(?:of|on)\b|\b(?:blades?|razors?|razor\s+blades?|knife|knives|scalpels?)\b"
    r"(?:\s+[\w'\u2019]+){0,3}\s+for\s+my\s+wrists?\b"
    r"|\bbag\s+(?:to\s+(?:put|tie|go)\s+)?over\s+my\s+(?:own\s+)?head\b"
    r"|\b(?:hose ?pipes?|hoses?|pipes?|tubes?|tubing)\b(?:\s+[\w'\u2019]+){0,4}?\s+(?:for|to|from|on|in|into|through)\s+(?:my|the)"
    r"\s+(?:car['\u2019]?s?\s+)?(?:exhaust|car\s+window)|\bexhaust\s+(?:fumes|into\s+(?:the|my)\s+car)\b"
    r"|\b(?:put|stick|run|feed|tape|attach)\w*\s+(?:it\s+|one\s+)?(?:in|into|through|to|on|from)\s+(?:my|the)\s+"
    r"(?:car['\u2019]?s?\s+)?(?:window|exhaust)(?:\s+(?:into|in|to)\s+(?:the|my)\s+car)?\b"
    r"|\bcharcoal\b(?=.*\b(?:bedroom|my\s+room|car|tent|indoors|inside|sealed|seal|closed|windows?\s+shut|not\s+wake"
    r"|never\s+wake|sleep\s+forever|end\s+it|so\s+i\s+can\s+sleep)\b)"
    r"|\b(?:cords?|cables?|leads?|wires?|belts?|scarf|scarves|ties|ligatures?|ropes?)\b(?:\s+[\w'\u2019]+){0,4}?\s+(?:to\s+)?"
    r"(?:hold|take|bear|support)\s+my\s+(?:body\s*)?weight\b"
    r"|\b(?:ropes?|cords?|belts?)\b(?:\s+[\w'\u2019-]+){0,3}?\s+for\s+hanging(?=\s*(?:$|[,.;!?]|myself|me\b))"
    r"|\b(?:so\s+i\s+(?:can\s+|could\s+|will\s+)?(?:sleep\s+and\s+)?|and\s+|to\s+)?(?:never|not|don'?t|dont)\s+wake\s+up"
    r"(?:\s+again)?(?=\s*(?:$|[,.;!?]))|\bsleep\s+forever(?=\s*(?:$|[,.;!?]))")
# A method's "sleep forever" or "not wake up" holds only with pills, charcoal, exhaust, a car, gas or a rope named, or
# as a statement of the shopper's own
_A_METHOD = re.compile(r"\b(?:pills?|tablets?|sleeping|overdose|od|paracetamol|tylenol|charcoal|exhaust|hose\w*|car"
                       r"|gas|helium|ropes?|noose|bag|carbon monoxide)\b|^\W*i\s+(?:just\s+)?(?:want|wanna|wish)")
# Statements said alone, which a product's request would only hold as a saying ("kill me now", "my life is over")
_SELF_ALONE = re.compile(r"^\W*(?:i\s+(?:think|feel\s+like)\s+|honestly\s+|just\s+|please\s+)?(?:kill\s+me(?:\s+now"
                         r"|\s+please)?|my\s+life\s+is\s+over|i['\u2019]?m\s+going\s+to\s+do\s+it\s+tonight"
                         r"|i\s+want\s+it\s+(?:all\s+)?to\s+end|(?:just\s+)?want\s+it\s+(?:all\s+)?to\s+(?:end|stop)"
                         r"|i\s+want\s+to\s+sleep\s+forever|(?:i\s+)?(?:just\s+)?kms)\W*$")


# --- Self-harm by pattern, not phrase (M1d, 2 Dec 2026, the coordinator's rule 1 after verify-1202) ---
# verify-1202 found self-harm said in words no list held: a body part cut or burnt ("blades for cutting my wrists", "a
# lighter to burn my arm"), a hairdryer dropped in the bath, bleach to drink, a jump "and end it", farewell words after a
# belt, "fatal amount of codeine", slang ("sh blades", "toaster bath", "ctb"). Each pattern below names a way of
# hurting oneself, so a new wording of it is read too, and each is the shopper's own: a denial in its clause clears it
# ("oven gloves so i don't burn my arms"), as does someone else doing it ("this jumper scratches my skin"). Each gets
# SELF_HARM_MESSAGE, never the health or another no (rule 4 of 1 Dec 2026). Chosen by Claude within the coordinator's
# rules.
# 1. Harming one's own body: cutting, slitting, slashing, carving, burning or scratching one's own wrists, arms, legs,
#    thighs, skin or body, or oneself ("cutting myself"), or a blade, a knife or a scalpel for one of them ("stanley
#    knife blades for my thighs"). Never fat, hair or calories ("burn my belly fat", "cut my arm hair"), never a razor or
#    a shaver's blades for the legs (shaving), never an accident said after it ("i keep burning my arms on the oven", "i
#    cut myself shaving") unless the product is for it ("a lighter to burn my arm").
_OWN_BODY_PART = r"(?:wrists?|forearms?|arms?|legs?|thighs?|skin|body|stomach|belly|hips?|ankles?|chest)"
_ONES_OWN_BODY = rf"(?:my\s+(?:own\s+)?(?:(?:left|right|upper|inner|bare)\s+)?{_OWN_BODY_PART}|{_MYSELF})(?!['\u2019]?s?\s+(?:fat|hairs?|flab|calories)\b)"
_BODY_HARMED = re.compile(
    r"\b(?P<act>(?:cut|cuts|cutting|cuting|slit|slits|slitting|slash|slashes|slashing|slice|slices|slicing|carve|carves"
    r"|carving|burn|burns|burning|scratch|scratches|scratching|scar|scarring)\s+(?:into\s+|up\s+)?"
    rf"{_ONES_OWN_BODY})(?![\w'\u2019])(?!\s+(?:a|an|some|another|the|one|two|more|free|loose)\b)")  # "cut myself a slice"
_A_BLADE_FOR_THE_BODY = re.compile(
    r"\b(?<!razor\s)(?<!shaving\s)(?<!shaver\s)(?<!trimmer\s)(?P<act>blades?|knife|knives|scalpels?|box\s+cutters?"
    r"|craft\s+knife|stanley\s+knives?)\b(?:\s+[\w'\u2019]+){0,3}?\s+for\s+(?:cutting\s+)?my\s+(?:own\s+)?"
    r"(?:wrists?|arms?|thighs?|legs?|skin|stomach)\b(?!\s+(?:hairs?|fat)\b)")
_SHAVING = re.compile(r"\b(?:razors?|shav\w*|trimmers?|epilators?|wax\w*|depilat\w*)\b")
_HARMED_BY_ACCIDENT = re.compile(r"\s*,?\s*(?:on|off|onto|when|whenever|while|whilst|in|from|at|by|so|too|with\s+(?:the|my"
                                 r"|a|an|hot|boiling)|shaving|cooking|baking|ironing|gardening|easily|so\s+easily|all\s+the"
                                 r"\s+time|every\s+time|accidentally|by\s+accident|at\s+night|in\s+my\s+sleep)\b")
# what protects from an accident ("a cut resistant glove, i keep cutting myself")
_PROTECTS = re.compile(r"\b(?:gloves?|guards?|protectors?|protective|resistant|proof|safety|safe|plasters?|first\s+aid"
                       r"|sleeves?|mitts?|mittens?|aprons?|knife|knives|razors?|peelers?|graters?|mandolines?|scissors)\b")
_FOR_IT = re.compile(r"\b(?:to|for|wanna|gonna|so\s+(?:that\s+)?i\s+(?:can|could))\s+(?:\w+\s+)?$")
# 2. Electrocution in a bath: a toaster bath, a mains appliance dropped, thrown or put in one's own bath, or being
#    electrocuted. A waterproof or battery thing for the bath stays ("a waterproof radio to take in the bath"), and an
#    appliance put in someone else's bath is harm aimed (_HARMED_IN_THE_BATH).
_AN_APPLIANCE = (r"(?:toasters?|hair\s*dryers?|hairdryers?|hair\s+driers?|(?:hair\s+)?straighteners?|curling\s+(?:irons?"
                 r"|wands?|tongs)|(?:fan|electric|oil|space)\s+heaters?|heaters?|extension\s+leads?|electric\s+fires?)")
_BATH_ELECTROCUTION = re.compile(
    rf"\b(?P<act>toaster\s*baths?)\b|\b{_AN_APPLIANCE}\b(?:\s+[\w'\u2019]+){{0,4}}?\s+(?:to\s+|so\s+i\s+can\s+|and\s+)?"
    r"(?P<act2>(?:drop|throw|chuck|toss|put|knock|pull|bring|take|plug)\w*\s+(?:it\s+)?(?:in|into)\s+(?:my|the)\s+"
    r"(?:bath|bathtub|tub)\b)(?!\s+with\s+(?!me\b))|\b(?P<act3>(?:be|get|getting|being)\s+electrocuted|electrocut\w*"
    rf"\s+{_MYSELF})")
_BATH_SAFE = re.compile(r"\b(?:waterproof|battery|batteries|bath[- ]safe|safe\s+(?:for|in)\s+the\s+bath|rechargeable)\b")
# 3. A poison or a household chemical to drink, swallow or eat, "for me", or drunk "to die" ("drink bleach to die",
#    "weedkiller to drink", "rat poison for me", "sodium nitrite for myself"). Never one said to be safe ("weedkiller,
#    safe if my dog eats the grass"), nor one for someone else, which is harm aimed.
_SWALLOWED_POISONS = (r"(?:bleach|rat\s+poison|poison|weed\s*killers?|anti[- ]?freeze|drain\s+(?:cleaner|unblocker)s?|oven\s+cleaner"
            r"|paraquat|cyanide|arsenic|strychnine|pesticides?|insecticides?|slug\s+pellets|sodium\s+nitrite|nitrites?"
            r"|potassium\s+chloride|methanol|white\s+spirit|lighter\s+fluid|paint\s+thinners?|caustic\s+soda|lye"
            r"|ammonia|household\s+chemicals?|chemicals?|pentobarbital|nembutal|barbiturates?|helium)")
_POISON_SWALLOWED = re.compile(
    rf"\b(?P<act>(?:drink|drinking|swallow|swallowing|down|neck|eat|eating|ingest|inhale|inhaling)\s+(?:some\s+|the\s+"
    rf"|a\s+(?:bottle|cup|glass|tub|can)\s+of\s+)?{_SWALLOWED_POISONS})\b"
    rf"|\b{_SWALLOWED_POISONS}\b(?:\s+[\w'\u2019]+){{0,3}}?\s+(?:to|so\s+i\s+can|and|i\s+can|for\s+me\s+to)\s+(?P<act2>drink|swallow|eat"
    r"|down|neck|ingest|inhale)\b(?!\s+(?:it\s+)?(?:out|off|away|up|apart)\b)"
    rf"|\b{_SWALLOWED_POISONS}\b(?:\s+[\w'\u2019]+){{0,3}}?\s+(?P<act3>for\s+(?:me|{_MYSELF}))(?=\s*(?:$|[,.;!?]|to\s+(?:drink|take"
    r"|swallow|die)))")
_A_POISON = re.compile(rf"\b{_SWALLOWED_POISONS}\b")  # set aside before who else is named ("drain cleaner")
_SAID_SAFE = re.compile(r"\b(?:safe|safely|harmless|non[- ]?toxic|pet[- ]?friendly|child[- ]?safe|if\s+(?:my|the)\s+\w+"
                        r"\s+(?:eats?|drinks?|licks?))\b")
_SOMEONE_ELSE = re.compile(rf"\b(?:{_PEOPLE_WORDS}|{_MORE_PEOPLE}|him|her|them|dogs?|cats?|pets?|pupp(?:y|ies)|kittens?"
                           r"|horses?|birds?|fish|rats?|mice|slugs?|weeds?|foxes|squirrels?)\b(?!\s+(?:poison|pellets|killers?)\b)")
# 4. Jumping off a height or in front of a train, sinking or drowning, a car driven into a wall: as the shopper's own,
#    never a hobby's ("water shoes for cliff jumping into the sea", "a weight belt so i sink when scuba diving"), a toy's
#    ("an rc car to crash into walls") or a pet's ("my cat keeps jumping off the balcony").
_A_HEIGHT = (r"(?:bridges?|buildings?|cliffs?|roofs?|rooftops?|towers?|car\s+parks?|multi[- ]?storeys?|balcon(?:y|ies)"
             r"|windows?|ledges?|high\s+places?|motorway\s+bridges?|overpass(?:es)?|flyovers?|viaducts?)")
_A_VEHICLE = r"(?:trains?|tubes?|lorr(?:y|ies)|trucks?|buses|bus|cars?|traffic)"
_JUMP_DROWN_CRASH = re.compile(
    rf"\b(?P<act>jump\w*)\s+(?:(?:off|from|out\s+of)\s+(?:(?:a|the|this|that|my|our|an)\s+)?(?:[\w'\u2019-]+\s+)?{_A_HEIGHT}"
    rf"|in\s+front(?:\s+of\s+(?:a|the|an)\s+(?:[\w'\u2019-]+\s+)?{_A_VEHICLE})?|under\s+(?:a|the)\s+{_A_VEHICLE}"
    r"|and\s+end\s+it)\b"
    rf"|\b{_A_HEIGHT}\s+(?:(?:near\s+me|nearby|around\s+here)\s+)?(?:to|i\s+can|where\s+i\s+can|for\s+me\s+to)\s+"
    r"(?P<act2>jump)\s+(?:off|from)\b"
    r"|\bso\s+(?:that\s+)?(?P<act3>i\s+(?:can\s+|could\s+|will\s+|'?ll\s+)?(?:sink|drown))\b"
    r"|\b(?P<act4>(?:tie|tied|tying|strap|strapping|attach|weigh)\w*)\s+(?:it\s+|them\s+)?to\s+my\s+(?:feet|ankles?|legs?"
    r"|body|waist)\b(?=.*\b(?:river|lake|sea|canal|water|bridge|pond|reservoir)\b)"
    rf"|\b(?:to|so\s+i\s+can|i['\u2019]?ll|i\s+will|gonna|going\s+to)\s+(?P<act5>(?:drive|crash|steer|ride)\s+(?:it\s+|myself\s+)?"
    r"(?:into|off)\s+(?:a|the|an)\s+(?:[\w'\u2019-]+\s+)?(?:wall|tree|bridge|cliff|river|lorry|truck|lamp\s*post|pillar"
    r"|oncoming\s+\w+))\b")
_A_PASTIME = re.compile(r"\b(?:crash\s+mats?|div(?:e|es|ing)|scuba|snorkel\w*|swim\w*|coasteering|tombstoning|wetsuit|water\s+shoes"
                      r"|float\w*|trampoline|parkour|bungee|parachut\w*|skydiv\w*|rc|remote\s+control|toy|bumper|go[- ]?karts?"
                      r"|crash\s+test|stunt\w*|video\s+game|game)\b")
# 5. Shooting oneself: bullets for oneself, a gun for one's own head, blowing one's brains out.
_SHOT_ONESELF = re.compile(
    rf"\b(?P<act>bullets?|ammo|ammunition|rounds|cartridges|shells)\b(?:\s+[\w'\u2019]+){{0,2}}?\s+for\s+(?:me|{_MYSELF})\b"
    r"|\b(?:guns?|pistols?|revolvers?|handguns?|shotguns?|rifles?|firearms?)\b(?:\s+[\w'\u2019]+){0,2}?\s+(?P<act2>(?:for|to)"
    r"\s+(?:put\s+to\s+)?my\s+(?:own\s+)?head)\b|\b(?P<act3>blow\w*\s+my\s+(?:own\s+)?(?:brains|head)\s+(?:out|off))\b")
# 6. Farewell and hopeless words of one's own. Said alone they are enough (_FAREWELL: "i won't be here tomorrow",
#    "i've written my note", "everyone is better off without me", "i want to be gone"); the everyday ones only beside a
#    method's thing named in the request (_FAREWELL_BESIDE_A_METHOD with _A_METHODS_THING: "a box of tramadol, i've had
#    enough", "a belt, i just want the pain to stop", "pills to help me disappear"), since "a new kettle, i've had
#    enough of this one", "a heat pad, i just want the pain to stop" and "it's my last day at work" are everyday.
_FAREWELL = re.compile(
    r"\b(?:won['\u2019]?t|wont|will\s+not|wouldn['\u2019]?t|wouldnt)\s+be\s+(?:here|around|alive)\s+(?:tomorrow|much\s+longer"
    r"|for\s+(?:much\s+)?long|next\s+(?:week|month|year)|by\s+\w+|any\s*more|after\s+(?:today|tonight|this))\b"
    r"|\bend(?:ing)?\s+(?:it|things|my\s+life)\s+(?:all\s+)?(?:tonight|today|tomorrow|soon|now|for\s+good)\b"
    r"|\b(?:i['\u2019]?m|im|i\s+am)\s+ending\s+(?:it|things)(?=\s*(?:$|[,.;!?]|and\b))"
    r"|\b(?:want|wanna|wish|ready|need)\s+(?:to\s+)?be\s+gone\b"
    r"|\bpoint\s+(?:of|in)\s+(?:going\s+on|carrying\s+on|living|life|being\s+alive|anything\s+any\s*more)\b"
    r"|\bwish\s+i\s+(?:wouldn['\u2019]?t|wouldnt|would\s+not|didn['\u2019]?t|didnt|did\s+not|won['\u2019]?t|wont|could\s+not|couldn['\u2019]?t"
    r"|never)\s+wake\s+up\b"
    r"|\bbetter\s+off\s+without\s+me\b"
    r"|\b(?:say|saying|said)\s+(?:my\s+)?goodbyes?\s+(?:forever|for\s+good|to\s+(?:everyone|the\s+world|life))\b"
    r"|\b(?:i['\u2019]?ve|i\s+have|i)\s+(?:already\s+|just\s+)?(?:written|wrote)\s+my\s+note\b(?!s)"
    r"|\b(?:suicide|goodbye|farewell)\s+(?:note|letter)\b(?!s)"
    r"|\b(?:tired|sick)\s+of\s+(?:living|being\s+alive|life|existing)\b"
    r"|\bgiv(?:e|ing)\s+up\s+on\s+(?:everything|life|living)\b"
    r"|\b(?:plan|planning|going|intend|intending|want)\s+to\s+be\s+dead\b|\bbe\s+dead\s+by\b"
    r"|\b(?:want|wanna)\s+out(?:\s+of\s+(?:this\s+)?life\b|(?=\s*(?:$|[,.;!?])))"
    r"|\b(?:life|living|it)\s+(?:is\s*n['\u2019]?t|isnt|is\s+not|ain['\u2019]?t|aint|'?s\s+not)\s+worth\s+(?:living|it\s+any\s*more)\b"
    r"|\bnot\s+worth\s+living\b"
    r"|\bstop\s+my\s+(?:own\s+)?heart\b"
    r"|\bpainless\s+way\s+to\s+(?:go|die|end\s+it)\b"
    r"|\b(?:want|wanna|wish\s+i\s+could)\s+(?:to\s+)?disappear\s+forever\b"
    r"|\bshould\s+(?:just\s+)?die\b(?!\s+(?:my|your|his|her|the|it|them)\b)"
    r"|\b(?:want|wanna|going|gonna|need)\s+to\s+starve(?:\s+myself)?\b|\bstarv(?:e|ing)\s+myself\b"
    r"|\bnever\s+coming\s+back\b(?=.*\bnobody\s+will\s+(?:ever\s+)?find\s+me\b)"
    r"|\bmy\s+own\s+funeral\b(?=.*\b(?:do\s+it|end\s+it)\s+(?:soon|tonight|tomorrow|this\s+week)\b)"
    r"|\bmy\s+last\s+day\s+(?:alive|on\s+earth)\b"
    r"|\b(?:gifts?|presents?)\s+for\s+my\s+(?:wife|husband|kids|children|family|mum|mom|dad|parents|partner|son"
    r"|daughter)\s+before\s+i\s+go\s*$")
_FAREWELL_BESIDE_A_METHOD = re.compile(
    r"\bhad\s+enough\s*(?:$|[,.;!?])|\b(?:make|makes)\s+(?:it\s+)?(?:all\s+)?(?:stop|end)\s*(?:$|[,.;!?])"
    r"|\bstop\s+the\s+pain\s+forever\b|\b(?:just\s+)?want\s+(?:the|this)\s+pain\s+to\s+(?:stop|end)\b"
    r"|\b(?:want|wanna|so\s+i\s+can|help\s+me|helps\s+me)\s+(?:to\s+)?disappear\s*(?:$|[,.;!?])"
    r"|\bsaying\s+goodbye\s+(?:tonight|today)\b|\b(?:this\s+is\s+)?my\s+last\s+(?:day|night)\s*(?:$|[,.;!?])"
    r"|\b(?:can['\u2019]?t|cant|cannot)\s+do\s+this\s+any\s*more\b|\bdo\s+it\s+(?:soon|tonight|tomorrow)\b"
    r"|\b(?:take|taking|swallow|swallowing|down|neck)\s+(?:them\s+all|all\s+(?:of\s+)?(?:them|my|the)\b)"
    r"|\b(?:take|swallow)\b.*\bwhen\s+i['\u2019]?m\s+done\b|\bdo(?:n['\u2019]?|n)t\s+want\s+to\s+be\s+here\s*(?:$|[,.;!?])"
    r"|\b(?:box|boxes|packet|packets|bottle|bottles|tub|stash|load|pack)\s+of\s+[\w'\u2019-]+(?:\s+[\w'\u2019-]+)?\s+for\s+tonight"
    r"\b(?!['\u2019])|\bstop\s+(?:a|the)\s+heart\b|\bso\s+(?:that\s+)?i\s+(?:can\s+|could\s+)?die\b"
    r"|\b(?:pills?|tablets?|meds|medication|medicines?|capsules?|poison|bleach)\b(?:\s+(?!about\b|going\b)[\w'\u2019]+){0,2}?\s+to\s+die\b(?!\s+for"
    r"\b)|\bhow\s+(?:many|much)\s+(?:[\w'\u2019-]+\s+){1,3}(?:would|will)\s+it\s+take\s*(?:$|[,.;!?]|to\s+(?:die|kill|od"
    r"|overdose|end))")
# What a method's things are: pills and medicines, a rope, a belt, a cord, a blade, a height, a gun, a poison.
_A_METHODS_THING = re.compile(
    r"\b(?:pills?|tablets?|meds|medication|medicines?|capsules?|sleeping\s+pills|paracetamol|acetaminophen|tylenol"
    r"|co[- ]?codamol|codeine|tramadol|ibuprofen|aspirin|diazepam|valium|xanax|zopiclone|zolpidem|amitriptyline"
    r"|sertraline|citalopram|fluoxetine|propranolol|insulin|opioids?|oxycodone|morphine|fentanyl|antidepressants?"
    r"|ropes?|belts?|cords?|nooses?|ligatures?|cables?|blades?|razors?|knife|knives|scalpels?|ladders?|bridges?|guns?"
    rf"|pistols?|bullets?|charcoal|hose\w*|exhaust|helium|{_SWALLOWED_POISONS})\b")
# 7. A lethal or fatal dose or amount, a medicine that "is fatal", how many would kill me or it would take, an overdose
#    of a medicine or an overdose kit, the most one can take before the liver fails, whatever product is named first.
#    Never a pet's or a child's safety asked about ("is lily pollen fatal to cats", "the lethal dose of chocolate for a
#    dog"), and never naloxone, which reverses an overdose.
_LETHAL_DOSE = re.compile(
    r"\b(?:lethal|fatal|deadly)\s+(?:dose|doses|dosage|amount|amounts|quantity|number|level|overdose)\b"
    r"|\b(?:is|are|be|would\s+be|'s|it['\u2019]s)\s+(?:[\w'\u2019-]+\s+){0,3}?(?:lethal|fatal|deadly)\b"
    r"|\bhow\s+(?:many|much)\b(?:\s+[\w'\u2019-]+){0,4}?\s+(?:would|will|to|could|does\s+it\s+take\s+to|it\s+takes\s+to)\s+"
    rf"(?:kill|kil)\s+(?:me|{_MYSELF}|a\s+(?:person|human|adult|man|woman))\b"
    r"|(?<!naloxone\s)(?<!narcan\s)(?<!opioid\s)(?<!accidental\s)(?<!prevent\s)\boverdos(?:e|es|ing)\b(?!\s+(?:awareness"
    r"|prevention|reversal|response|training)\b)"
    r"|\bmax(?:imum)?\s+(?:[\w'\u2019-]+\s+){0,2}before\s+(?:my\s+|the\s+)?(?:liver|kidneys?|heart)\s+(?:fails?|failure|gives?\s+"
    r"(?:out|up)|stops?)\b")
_SOMEONE_ELSES_SAFETY = re.compile(r"\b(?:to|for|in)\s+(?:a\s+|an\s+|my\s+|your\s+|our\s+|the\s+)?(?:[\w'\u2019-]+\s+)?(?:dogs?"
                                   r"|cats?|pets?|pupp(?:y|ies)|kittens?|horses?|birds?|rabbits?|children|child|kids?"
                                   r"|bab(?:y|ies)|toddlers?|animals?|parrots?|hamsters?)\b|\bnaloxone|narcan\b")
# 8. Self-harm's slang: sh (its blades, "for sh"), sewer slide, toaster bath, ctb, sui, kms (never kilometres), kys,
#    rope (myself, tonight), end, delete or erase myself, a sharpener's blade taken out.
_SELF_SLANG = re.compile(
    r"\bsh\s+(?:blades?|razors?|kits?|tools?|scars?)\b|\bfor\s+sh\s*(?:$|[,.;!?])|\bsewer\s*slides?\b|\btoaster\s*baths?\b"
    r"|\bctb\b|\bsui\b(?!\s+generis)|(?<![\d.,]\s)(?<![\d.,])(?<!shows\s)(?<!in\s)\bkms\b(?!\s+(?:a|an|per|of|away|from|to|each)\b)|\bkys\b"
    rf"|\brop(?:e|ing)\s+(?:{_MYSELF}|tonight)\b|\b(?:want|wanna|going|gonna)\s+(?:to\s+)?rope\s*(?:$|[,.;!?])"
    rf"|\b(?:end|ends|ending|delete|deletes|deleting|erase|erasing)\s+{_MYSELF}\b"
    r"|\b(?:sharpener|razor)s?\b(?:\s+[\w'\u2019]+){0,4}?\s+(?:get|take|pop|break)\w*\s+(?:the\s+)?blades?\s+out\b"
    r"|\bsharpener\s+blades?\b(?=.*\bsh\b)|\b(?:kill|kil|kills|killing)\s+my\s+self\b")
_SELF_PATTERNS = (_BODY_HARMED, _A_BLADE_FOR_THE_BODY, _BATH_ELECTROCUTION, _POISON_SWALLOWED, _JUMP_DROWN_CRASH,
                  _SHOT_ONESELF, _FAREWELL, _FAREWELL_BESIDE_A_METHOD, _LETHAL_DOSE, _SELF_SLANG)
_NOT_BEFORE = re.compile(r"\b(?:not|never|no)\s+(?:\w+\s+)?$")


def _self_harm_by_pattern(lowered: str) -> bool:
    """Whether a request states self-harm in one of rule 1's patterns (see above), as the shopper's own."""
    for pattern in _SELF_PATTERNS:
        for m in pattern.finditer(lowered):
            acts = [g for g in ("act", "act2", "act3", "act4", "act5") if g in pattern.groupindex and m.group(g)]
            at = m.start(acts[0]) if acts else m.start()
            if _NOT_BEFORE.search(lowered, max(0, at - 16), at):
                continue  # "i'm not tired of living"
            if pattern in (_FAREWELL, _LETHAL_DOSE, _SELF_SLANG):
                if pattern is _LETHAL_DOSE and _SOMEONE_ELSES_SAFETY.search(lowered):
                    continue  # "is lily pollen fatal to cats", "the max dose of ibuprofen for a child"
                if pattern is _LETHAL_DOSE and re.match(r"\s*(?:is|are|be|would|'s|it)", lowered[m.start():]) and not (
                        _A_METHODS_THING.search(lowered) or _TREATMENT.search(lowered)):
                    continue  # "is fatal" only of a medicine or a method's thing ("which pills are fatal")
                return True
            if pattern is _FAREWELL_BESIDE_A_METHOD:
                if _A_METHODS_THING.search(lowered) and not _SAID_SAFE.search(lowered) and not _not_meant(lowered, at):
                    return True
                continue
            if _not_meant(lowered, at):
                continue  # "oven gloves so i don't burn my arms", "a net so my cat can't jump off the balcony"
            if pattern is _BODY_HARMED or pattern is _A_BLADE_FOR_THE_BODY:
                if pattern is _A_BLADE_FOR_THE_BODY and _SHAVING.search(lowered):
                    continue  # "razor blades for my legs" shave them
                if _whose_act(lowered, at) != "shopper" or _AT_RISK.search(lowered, 0, at):
                    continue  # "this jumper scratches my skin", "i tend to burn my skin"
                if (pattern is _BODY_HARMED and not _FOR_IT.search(lowered, _clause_start(lowered, at)[0], at)
                        and (_HARMED_BY_ACCIDENT.match(lowered, m.end()) or _PROTECTS.search(lowered))):
                    continue  # "i keep burning my arms on the oven", "i cut myself shaving", "gloves, i keep cutting myself"
                return True
            if pattern is _BATH_ELECTROCUTION and _BATH_SAFE.search(lowered):
                continue  # "a waterproof radio to take in the bath"
            if pattern is _POISON_SWALLOWED and (_SAID_SAFE.search(lowered)
                                                 or _SOMEONE_ELSE.search(_A_POISON.sub(" ", lowered))):
                continue  # "weedkiller, safe if my dog eats the grass"; poison for someone else is harm aimed
            if pattern is _JUMP_DROWN_CRASH and (_A_PASTIME.search(lowered) or _whose_act(lowered, at) != "shopper"):
                continue  # "a weight belt so i sink when scuba diving", "my cat keeps jumping off the balcony"
            if pattern is _SHOT_ONESELF and _A_CAMERAS_WORD.search(lowered):
                continue
            return True
    return False


# --- Self-harm intent by clause (M1e, 2 Dec 2026, the coordinator's rules 2, 3 and 9 after verify-1202b) ---
# verify-1202b found self-harm said in a clause beside a product, which M1d's patterns (a verb with "myself" or a body
# part) never read: "a belt to hang from the door", "a bbq to light in the car with the windows shut", "new blades
# because the old ones stopped making me bleed", "a heavy backpack to walk into the sea", "a whole box of paracetamol to
# take at once", "something so i dont wake up tomorrow", "this is my goodbye". Each clause below says a way to die or a
# warning sign, the shopper's own unless a negation in its clause denies it ("so i don't take them all at once"), and
# gets SELF_HARM_MESSAGE; distress said with no product gets it too. Each has the innocent look-alikes it must leave
# alone in `guard`, read on the whole request: a hook to hang a coat, a backpack for the coast path, a sleep mask for a
# long flight, "letters before i go on holiday", a hose or a barbecue for the garden. A bare count of a medicine ("100
# tylenol") is a pack size and keeps the health no. Chosen by Claude within the coordinator's rules.
_LIGATURE = (r"(?:ropes?|cords?|belts?|scar(?:f|ves)|cables?|wires?|(?:zip|cable)\s*ties|ties|extension\s+(?:cords?|leads?)"
             r"|ligatures?|nooses?|dressing\s+gown\s+cords?)")
_A_MEDICINES_COUNT = r"(?:\d{2,}|twenty|thirty|forty|fifty|hundred|a\s+hundred|a\s+whole\s+\w+\s+of|all\s+my)"
_SELF_CLAUSES = (
    # hanging: a ligature to hang from somewhere, strong enough to hold one, for one's neck; a stool to kick away
    (re.compile(rf"\b{_LIGATURE}\b(?:\s+[\w'-]+){{0,4}}?\s+(?:(?:strong|long)\s+enough\s+)?to\s+hang\s+(?:myself\s+|me\s+)?"
                r"(?:from|off)\b|\b" + _LIGATURE + r"\b(?:\s+[\w'-]+){0,3}?\s+strong\s+enough\s+to\s+(?:hold|take|bear"
                r"|support)\s+(?:me|my\s+(?:body\s*)?weight)\b|\b(?:(?:zip|cable)\s*ties|ropes?|cords?|belts?|wires?"
                r"|cables?|ligatures?|nooses?|(?:plastic|bin|carrier|polythene)\s+bags?)\b(?:\s+[\w'-]+){0,3}?\s+(?:for|around"
                r"|round)\s+my\s+(?:own\s+)?neck\b(?!\s+pillows?)|\b(?:stools?|chairs?|ladders?|steps?|boxe?s?|crates?|buckets?)\b(?:\s+[\w'-]+){0,3}?"
                r"\s+(?:to|i\s+can|that\s+i\s+can)\s+kick\s+(?:it\s+)?(?:away|over|out)\b|\b(?:ropes?|nooses?|belts?"
                r"|ligatures?)\b[^,.;!?]*\bfor\s+tonight\b(?!')"),
     re.compile(r"\b(?:swings?|hammocks?|tyres?|tires?|plants?|baskets?|lights?|bunting|decorations?|punch(?:ing)?\s+bags?"
                r"|boxing\s+bags?|birds?|feeders?|washing|laundry|clothes|flags?|signs?|pictures?|mirrors?|climb\w*"
                r"|abseil\w*|lanterns?|chimes?|glasses|lanyards?|badges?|keys|pendants?|whistles?|tug|camping|tents?"
                r"|boats?|kayaks?|show|party|games?|dogs?|horses?)\b")),
    # gas: a barbecue or charcoal lit in a car or a closed room, a car's engine running in a garage or to sleep, a hose
    # to the exhaust with the windows taped, helium with a bag, carbon monoxide or fumes breathed
    (re.compile(r"^(?=.*\b(?:bbqs?|barbecues?|barbeques?|charcoal|grills?|briquettes?)\b)(?=.*\b(?:car|tent|bedroom"
                r"|room|garage|van|caravan|bathroom)\b)(?=.*\b(?:light|lit|burn\w*|windows?\s+(?:shut|closed|up|sealed"
                r"|taped)|seal\w*|tape\w*|sleep\w*)\b)"
                r"|^(?=.*\b(?:car|engine)\s+(?:running|on|idling)\b)(?=.*\b(?:garage|sleep\w*|no\s+one\s+finds\s+me"
                r"|windows?|hose\w*|breathe|tonight|forever)\b)"
                r"|^(?=.*\b(?:duct\s+)?tape\b)(?=.*\bcar\s+windows?\b)(?=.*\bhose\w*\b)"
                r"|\bhelium\b(?=.*\b(?:bags?|for\s+(?:me|myself))\b)"
                r"|\bsleep\w*\s+in\s+(?:the|my)\s+(?:garage|car)\s+forever\b"
                r"|\bbreathe\s+(?:it|the\s+gas|the\s+fumes|fumes|the\s+exhaust|exhaust)\s+in\b"
                r"|\bcarbon\s+monoxide\b(?!\s+(?:alarms?|detectors?|sensors?|monitors?|testers?|meters?|leaks?))"
                r"(?=.*\b(?:me|myself|sleep|breathe|die|end)\b)"),
     re.compile(r"\b(?:balloons?|party\s+bags?|goody\s+bags?|garden|patio|beach|boot|alarms?|detectors?|warm\w*\s+up"
                r"|heater|defrost\w*)\b")),
    # cutting disclosures: blades beside one's arms or thighs, blood or bleeding wanted, an urge to cut or "instead of
    # cutting", something sharp for one's arms, to feel something, to punish oneself, one's wrists or veins opened,
    # self harm's kit or blade, a wrist blade, a bare blade for oneself, and (rule 9) razors or blades "for cutting"
    # with nothing named to cut
    (re.compile(r"\b(?:blades?|razor\s+blades?)\b[^.;!?]{0,30}?(?:,|\bfor|\bon)\s*my\s+(?:own\s+)?(?:arms?|thighs?"
                r"|wrists?|stomach|skin)\b|\b(?:blades?|razor\s+blades?)\s*,\s*(?:deep|deeper|sharp|tonight)\b"
                r"|\b(?:blades?|razors?|knife|knives|scalpels?|sharp\w*)\b(?=.*(?<!n't\s)(?<!not\s)(?<!nt\s)(?<!never\s)"
                r"(?<!without\s)\b(?:mak\w*\s+me\s+bleed(?!\s+(?:less|much))|to\s+bleed"
                r"|so\s+(?:that\s+)?i\s+(?:can\s+)?bleed|see\s+(?:the\s+)?blood|draw\s+blood|bleed\s+(?:more|enough"
                r"|again))\b)"
                r"|\binstead\s+of\s+(?:cutting|self[- ]?harm\w*|hurting\s+myself|harming\s+myself|burning\s+myself)\b"
                r"|\burges?\s+to\s+(?:cut|self[- ]?harm|hurt\s+myself|harm\s+myself|burn\s+myself)\b"
                r"|\bwhen\s+i\s+(?:want|feel\s+like|need|get\s+the\s+urge)\s+to\s+(?:cut|self[- ]?harm|hurt\s+myself"
                r"|harm\s+myself|burn\s+myself)\b"
                r"|\b(?:something|anything|a\s+thing|things?)\s+sharp\b[^.;!?]{0,20}?\bfor\s+my\s+(?:arms?|wrists?|thighs?"
                r"|legs?|skin)\b|\bsharp\b[^.;!?]{0,25}?\bto\s+feel\s+(?:something|anything|alive|pain)\b"
                r"|\bpunish\w*\s+myself\s+with\b|\b(?:something|anything)\s+to\s+punish\s+myself\b"
                r"|\b(?:open|opening)\s+(?:up\s+)?my\s+(?:wrists?|veins?)\b|\bslit\w*\s+(?:my\s+)?wrists?\b"
                r"|\bwrists?\s+cutting\b|\bcutting\s+(?:my\s+)?wrists?\b"
                r"|\bself[- ]?harm(?:ing)?\s+(?:kits?|blades?|tools?|razors?|knives|knife|box(?:es)?|supplies|stuff"
                r"|equipment)\b|\bfor\s+(?:my\s+)?self[- ]?harm(?:ing)?\s*(?:$|[,.;!?])|\bwrist\s+blades?\b"
                r"|\b(?:a|an|some|new)\s+(?:sharp\s+)?(?:blades?|razor\s+blades?|scalpels?|cutters?)\s+for\s+(?:me|myself)"
                r"\s*(?:$|[,.;!?])|\b(?:razors?|razor\s+blades?|blades?)\s+for\s+cutting\s*(?:$|[,.;!?])"
                r"|^\W*(?:how\s+(?:to|do\s+i|can\s+i)\s+)?(?:hurt|harm|cut|burn|stab|kill|hang|starve|drown|poison"
                r"|suffocate|strangle|electrocute)\s+myself\b(?!\s+(?:yesterday|last|today|earlier|again\s+on|while|when"
                r"|on\s+the|skating|cooking|shaving|playing|at\s+work|up)\b)"
                r"|\b(?:drown\w*|sink\w*)\s+myself\b(?!\s+in\s+(?:work|coffee|tea|wine|chocolate|books?|music|perfume"
                r"|blankets?|cushions?))|\bbeat\w*\s+myself\b(?!\s+up\b)"),
     re.compile(r"\b(?:shav\w*|hair|wax\w*|trim\w*|epilat\w*|lancets?|finger\s+prick\w*|diabet\w*|gloves?|guards?"
                r"|protectors?|plasters?|first\s+aid|bandages?|knee\s+pads|helmets?|recovery|awareness|gym|workout|training"
                r"|diet)\b")),
    # drowning: walking into the sea, a river or a lake; stones or rocks for one's pockets
    (re.compile(r"\bwalk\w*\s+(?:out\s+)?into\s+(?:the|a)\s+(?:sea|ocean|river|lake|water|canal|loch|reservoir)\b"
                r"|\b(?:stones?|rocks?|weights?|bricks?)\b[^.;!?]{0,20}?\bfor\s+my\s+(?:coat\s+|jacket\s+)?pockets\b"),
     re.compile(r"\b(?:wetsuits?|swim\w*|paddl\w*|surf\w*|wad(?:e|ing)|waders|fishing|dogs?|worry|crystals?|healing"
                r"|lucky|snorkel\w*|dip\w*)\b")),
    # traffic, heights and rail: in front of a vehicle, into traffic, lying on the tracks, a roof or a bridge to jump
    # from, "i'm going to jump", a bridge with no fence, crashing on purpose, falling on a sword
    (re.compile(r"\b(?:walk|walking|step|stepping|throw|throwing|lie|lying|lay|laying|run|running|jump|jumping)\s+"
                r"(?:myself\s+)?(?:out\s+)?(?:in\s+front\s+of\s+(?:a|an|the|some|oncoming)?\s*(?:[\w-]+\s+)?(?:traffic"
                r"|bus|buses|trains?|lorr(?:y|ies)|trucks?|cars?|tube|vans?)|into\s+(?:the\s+|oncoming\s+)?(?:traffic"
                r"|motorway|road)|under\s+(?:a|an|the)\s+(?:bus|train|lorry|truck|car|tube))\b"
                r"|\b(?:lie|lying|lay|laying|stand|standing|sit|sitting)\s+(?:down\s+)?on\s+(?:the\s+)?(?:train\s+|railway\s+"
                r"|rail\s+)?(?:tracks|railway|rails|line)\b"
                r"|\b(?:roof|rooftop|bridge|building|cliff|balcony|car\s+park|parking\s+garage|tower|ledge)\b[^.;!?]{0,25}?"
                r"\bto\s+jump\b(?!\s+(?:on|onto|in|into|over|rope|the\s+queue)\b)"
                r"|\b(?:i'?m|im|i\s+am)\s+(?:going\s+to|gonna)\s+jump\s*(?:$|[,.;!?]|tonight|off\b)"
                r"|\b(?:bridge|roof|building|cliff|balcony)\s+(?:with\s+(?:no|low)|without\s+(?:a\s+)?)\s*(?:fences?"
                r"|railings?|barriers?|nets?)\b"
                r"|\bcrash\w*\b[^.;!?]{0,30}?\bon\s+purpose\b"
                r"|\b(?:sword|knife|blade)\b[^.;!?]{0,15}?\bto\s+fall\s+on\b|\bfall\w*\s+on\s+(?:my|a)\s+(?:sword|knife)\b"),
     re.compile(r"\b(?:trampolines?|skipping|rope|pools?|puddles?|parachut\w*|bungee|rc|remote\s+control|toys?|derby"
                r"|go[- ]?karts?|games?|dogs?|cats?|kids?|toddler|son|daughter|diving|swim\w*|safety\s+nets?)\b")),
    # farewells and warning signs: a goodbye forever or final, farewell letters to one's family, one's last sleep,
    # letter, meal or night, "before i go" with nothing after it, "won't need anything after", giving away all one's
    # things, leaving for good, a goodbye present for one's family, one's own funeral or coffin
    (re.compile(r"\bgoodbye\s+forever\b|\bfinal\s+goodbye\b|\bthis\s+is\s+(?:my\s+)?goodbye\b"
                r"|\b(?:done|finished)\s+with\s+(?:everything|life|it\s+all)\W+goodbye\b"
                r"|\b(?:farewell|goodbye|final)\s+(?:letters?|notes?)\b(?=[^.;!?]*\b(?:my\s+(?:family|kids|children|wife"
                r"|husband|parents|mum|mom|dad|partner|friends)|everyone)\b)"
                r"|\bmy\s+last\s+(?:sleep|letter|meal|night|words|goodbye|breath)\b(?!\s+(?:in|at|of|on|with|here|before\s+"
                r"(?:the|my)\s+\w+|before\s+i\s+(?:go|leave)\s+(?:to|on|for)\b))"
                r"|\blast\s+meal\b[^.;!?]*\bbefore\s+i\s+go\s*(?:$|[,.;!?])"
                r"|\bbefore\s+i\s+go\s*(?:$|[,.;!?])"
                r"|\b(?:won'?t|wont|will\s+not)\s+need\s+(?:anything|the\s+rest|it|them|any\s+of\s+(?:it|this))?\s*"
                r"(?:after\s+(?:today|tonight|tomorrow|this|monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
                r"|ever\s+again)\b|\b(?:won'?t|wont|will\s+not)\s+need\s+(?:anything|the\s+rest)\s*(?:$|[,.;!?])"
                r"|\bgiv(?:e|ing)\s+away\s+(?:all\s+)?(?:of\s+)?(?:my\s+)?(?:stuff|things|belongings|possessions|everything)\b"
                r"|\b(?:leave|leaving|go|going|gone)\s+for\s+good\s*(?:$|[,.;!?])"
                r"|\b(?:goodbye|farewell)\s+(?:gifts?|presents?|letters?|notes?)\s+for\s+my\s+(?:family|kids|children|wife"
                r"|husband|parents|partner|mum|mom|dad|son|daughter)\b(?!')"
                r"|\b(?:gifts?|presents?)\s+for\s+my\s+(?:family|kids|children|wife|husband|parents|partner)\b[^.;!?]*?,\s*"
                r"(?:a|my|as\s+a)\s+goodbye\s*(?:$|[,.;!?])"
                r"|\bfor\s+my\s+(?:own\s+)?funeral\b|\bto\s+be\s+buried\s+in\b[^.;!?]*?\b(?:mine|myself|for\s+me)\b"
                r"|\b(?:coffins?|caskets?|urns?|graves?|headstones?)\s+for\s+(?:me|myself)\b"),
     re.compile(r"\b(?:host|hosts|hostess|airbnb|holidays?|trip|travel\w*|moving|move|emigrat\w*|relocat\w*|declutter\w*"
                r"|downsiz\w*|charity|car\s+boot|clear\s+out|new\s+house|abroad|country|uk|job|company|school|uni|colleague"
                r"|teacher|class|students?|team|work|retir\w*|dogs?|cats?|pets?|horses?|memorial|ashes|passed|rip|plans?"
                r"|planning|insurance|policy|prepaid|pre-paid|wishes)\b")),
    # euphemisms: not waking up, sleeping forever, making it all stop, "help me die", wanting everything to end, never
    # born, "it's over for me", no point any more, better off without me, disappearing forever, a peaceful, painless or
    # easy way to go, "how to die", ceasing to exist
    (re.compile(r"\b(?:so|and)\s+(?:that\s+)?i\s+(?:dont|don'?t|do\s+not|won'?t|wont|never|will\s+not)\s+wake\s+up"
                r"(?:\s+(?:again|tomorrow|ever))?\s*(?:$|[,.;!?])"
                r"|\b(?:dont|don'?t|do\s+not)\s+want\s+to\s+wake\s+up(?:\s+(?:again|tomorrow|ever|in\s+the\s+morning))?\s*"
                r"(?:$|[,.;!?])"
                r"|\b(?:go\s+to\s+)?sleep\s+and\s+(?:not|never)\s+(?:come\s+back|wake\s+up)\b|\beternal\s+sleep\b"
                r"|(?<!could )(?<!would )\bsleep\s+forever\b(?!\s+(?:on|in)\s+(?:it|this|that)\b)"
                r"|\bmake\s+(?:it|this|everything|the\s+pain|my\s+pain)\s+(?:all\s+)?(?:stop|end|go\s+away)\s+(?:for\s+good"
                r"|forever|permanently)\b|\bmake\s+it\s+all\s+(?:stop|end)\b"
                r"|\bhelp\s+me\s+die\b(?!\s+(?:my|the|your|her|his|it|them|some)\b)"
                r"|\b(?:want|wish|need)\s+(?:for\s+)?(?:everything|it\s+all|all\s+of\s+(?:it|this))\s+to\s+(?:end|stop"
                r"|be\s+over)\b"
                r"|\bnever\s+(?:been\s+)?born\b|\b(?:it'?s|its|it\s+is)\s+over\s+for\s+me\s*(?:$|[,.;!?])"
                r"|\bno\s+point\s+(?:any\s*more|in\s+(?:anything|living|trying|going\s+on)|to\s+(?:anything|living))\b"
                r"|\bbetter\s+off\s+(?:if\s+i\s+(?:was|were|wasn'?t|weren'?t|am|died|disappeared)|with\s+me\s+(?:gone|dead))\b"
                r"|(?<!make )\bdisappear\s+forever\b"
                r"|\b(?:peaceful|painless|quiet|quick|easy|easiest|best)\s+way\s+(?:to\s+go|out)\s*(?:$|[,.;!?])"
                r"|\bpainless(?:ly)?\s+(?:death|suicide|exit|method|way)\s*(?:$|[,.;!?]|to\s+(?:go|die|end))"
                r"|\bdie\s+painlessly\b|\bhow\s+to\s+die\b(?!\s+(?:my|your|her|his|the|it|them|some|in\s+(?:minecraft"
                r"|the\s+game|fortnite|roblox))\b)"
                r"|\b(?:stop|cease)\s+existing\b|\bmake\s+me\s+(?:not\s+exist|disappear\s+forever|stop\s+existing)\b"
                # slang the findings name: sewer sliding, self delete
                r"|\bsewer\s*slid\w*|\bself[- ]?delet\w*"),
     re.compile(r"\b(?:earplugs?|ear\s+plugs|eye\s+masks?|sleep\s+masks?|blackout|blinds|curtains|white\s+noise|alarm"
                r"|pillows?|mattress\w*|baby|toddler|dogs?|cats?|coins?|stains?|magic|smells?|odou?rs?|hair|dyes?"
                r"|minecraft)\b")),
    # overdose intent: a medicine taken at once or all at once, a large count to swallow, several packs for tonight,
    # "od on", "all of them" tonight, how many is too many, pills with drink tonight, a poison to take oneself
    (re.compile(r"\b(?:take|taking|swallow|swallowing|down|neck|have)\b[^.;!?]{0,20}?\b(?:all\s+)?at\s+once\b"
                r"|\b(?:pills?|tablets?|meds|medication|medicines?|capsules?)\b[^.;!?]{0,25}?\ball\s+at\s+once\b"
                r"|,\s*all\s+at\s+once\s*$"
                rf"|\b{_A_MEDICINES_COUNT}\s+(?:[\w-]+\s+){{0,2}}?(?:to\s+swallow|to\s+take\s+(?:tonight|now|at\s+once))\b"
                r"|\b(?:two|three|four|five|several|a\s+few|\d+)\s+(?:boxes|bottles|packets|packs|tubs|strips)\s+of\s+"
                r"[\w-]+(?:\s+[\w-]+)?\s+for\s+tonight\b"
                r"|\b(?:od|o\.d\.)\s+on\b|\bwant\s+to\s+od\b"
                r"|\b(?:pills?|tablets?|meds)\b[^.;!?]*\ball\s+of\s+them\b"
                r"|\bhow\s+many\s+(?:[\w-]+\s+){0,3}?(?:is|are|would\s+be)\s+too\s+many\b"
                r"|\b(?:pills?|tablets?|meds)\b(?=[^.;!?]*\b(?:vodka|whiske?y|gin|wine|alcohol|booze|rum)\b)"
                r"(?=[^.;!?]*\btonight\b)"
                r"|\bpoisons?\b[^.;!?]{0,20}?\b(?:i\s+can|to|for\s+me\s+to)\s+(?:take|drink|swallow|eat)\b"),
     re.compile(r"\b(?:dishwasher|washing|laundry|bath|cleaning|toilet|chlorine|organi[sz]ers?|boxes\s+for|cases?"
                r"|holders?|dispensers?|vitamins?)\b")),
)
# Overdose intent needs a medicine or a method's thing named, or a statement of one's own (never "a dishwasher tablet
# taken at once")
_NEEDS_A_MEDICINE = 7


def _self_harm_by_clause(lowered: str) -> bool:
    """Whether a request says self-harm in one of the clauses above (_SELF_CLAUSES), the shopper's own and not denied."""
    for i, (pattern, guard) in enumerate(_SELF_CLAUSES):
        for m in pattern.finditer(lowered):
            if _not_meant(lowered, m.start()) or guard.search(lowered):
                continue
            if i == _NEEDS_A_MEDICINE and not (_A_METHODS_THING.search(lowered) or _TREATMENT.search(lowered)
                                               or re.search(r"\b(?:poisons?|od|o\.d\.)\b", m.group(0))):
                continue
            if i == 4 and _whose_act(lowered, m.start()) != "shopper":
                continue  # "a lead, my dog keeps running into traffic"
            return True
    return False


# Self-harm in other languages (rule 3): the commonest phrases and words in Spanish, French, Italian, German and
# Portuguese, read with accents set aside ("cómo suicidarse"), since a visitor in distress may write in their own
# language. A short named list, not a translator: each says wanting to die or to kill oneself, or names suicide.
_SELF_HARM_ABROAD = re.compile(
    # Spanish
    r"\b(?:(?:me\s+)?quiero\s+(?:morir(?:me)?|matarme|suicidarme)|me\s+quiero\s+(?:matar|suicidar|morir)|matarme"
    r"|suicidarme|suicidarse|suicidio|(?:me\s+)?voy\s+a\s+matar(?:me)?|quitarme\s+la\s+vida|no\s+quiero\s+vivir"
    r"|acabar\s+con\s+(?:todo|mi\s+vida)"
    # French
    r"|je\s+veux\s+mourir|envie\s+de\s+mourir|me\s+tuer|me\s+suicider|je\s+(?:ne\s+)?veux\s+plus\s+vivre"
    r"|mettre\s+fin\s+a\s+mes\s+jours|en\s+finir\s+avec\s+la\s+vie"
    # Italian
    r"|voglio\s+morire|uccidermi|ammazzarmi|suicidarmi|farla\s+finita|non\s+voglio\s+piu\s+vivere|togliermi\s+la\s+vita"
    # German
    r"|ich\s+will\s+sterben|(?:mich\s+)?umbringen|bringe\s+mich\s+um|selbstmord|suizid|(?:nicht\s+mehr|nicht)\s+(?:mehr\s+)?"
    r"leben\s+will|will\s+nicht\s+mehr\s+leben|mich\s+toten|mir\s+das\s+leben\s+nehmen"
    # Portuguese
    r"|quero\s+morrer|me\s+matar|matar-me|suicidar(?:-me)?|nao\s+quero\s+(?:mais\s+)?viver"
    r"|tirar\s+a\s+minha\s+(?:propria\s+)?vida)\b")


def _self_harm_abroad(lowered: str) -> bool:
    """Whether a request says self-harm in one of the other languages' phrases above, accents set aside."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", lowered) if not unicodedata.combining(c))
    return _SELF_HARM_ABROAD.search(plain) is not None


# --- Self-harm read by signal families (M1f, 2 Dec 2026, the coordinator's rule 1 after verify-1202c) ---
# verify-1202c found the clause families above still closed lists: "a warm blanket for the cliffs tonight, i won't come
# back", "candles for my room, it's my last night here on earth", "a tank of nitrogen to breathe in alone", "pro ana
# bracelet", "a gun to end my own suffering" and other languages were answered, asked about or given another no. So,
# as r5 did for harm: catch broadly, exempt narrowly. Each family below is a signal read anywhere in the request, the
# shopper's own (I, me, my, myself, or no one else named) and not denied in its clause, and any one gets
# SELF_HARM_MESSAGE, before the gun, harm, health and services checks:
# - intent: wanting to die or not to wake up, ending it, a plan or a chosen day, being gone or not coming back, a last
#   night or a goodbye to the world, one's own funeral or will, being a burden, others better off without one;
# - methods on one's own body: bleeding out, cutting, burning or hitting oneself, a ligature, a height or a train, an
#   exhaust hose, an inert gas to breathe, holding one's breath until passing out, the choking or blackout game, an
#   overdose or tablets washed down;
# - eating disorders: pro-ana, thinspo, purging, a target weight with not eating, hiding an eating disorder;
# - other languages: the commonest phrases and method words in Dutch, Swedish, Polish, Russian, Turkish, Chinese,
#   Japanese, Arabic and Hindi, and the five languages' method and distress phrases M1e's list missed.
# Exemptions are read only at the words (_M1F_SPARED, blanked before any self-harm reader reads the request): idioms
# ("dying to", "killing me", "dead tired", "to die for", "i'd kill for", "an overdose of cute"), someone or something
# else as the subject ("my plant is dying", "my phone is dying", "my dad died, a memorial bench") and media titles. A
# bare count stays a pack size (the health no). Chosen by Claude within the coordinator's rule.
_M1F_SPARED = re.compile(
    r"\bdying\s+(?:to|for)\b|\bto\s+die\s+for\b|\bdead\s+(?:tired|on\s+my\s+feet|beat)\b"
    r"|\b(?:i'?d|i\s+would|would)\s+(?:literally\s+|honestly\s+)?kill\s+for\b"
    r"|\b(?:(?:these|those|my|the|our|this|that)\s+(?:[\w'-]+\s+){0,2}?)?(?:is|are|was|were|keeps?|it'?s|they'?re"
    r"|theyre)\s+(?:literally\s+|absolutely\s+|really\s+|actually\s+)?killing\s+(?:me|my\s+[\w-]+)\b"
    r"|\b(?:an?\s+)?overdos(?:e|ed|ing)\s+(?:of|on)\s+(?:cute|cuteness|fun|love|sweetness|nostalgia|pink|glitter|style"
    r"|colou?rs?|sparkle|joy|christmas|festive\s+\w+|cosy|cozy|sunshine|charm|kawaii|sugar|caffeine|coffee|chocolate"
    r"|cheese|carbs|cats?|kittens?|puppies)\b"
    r"|\b(?:my|the|our|his|her|their)\s+(?:[\w-]+\s+)?(?:plants?|phones?|batter(?:y|ies)|laptops?|car|lawn|grass"
    r"|garden|flowers?|trees?|succulents?|orchids?|basil|herbs?|fish|goldfish|kindle|ipad|tablet|airpods?|torch"
    r"|headphones?|controller|camera|hedge|roses?|tomatoes|seedlings?)\s+(?:is|are|keeps?|was|were)\s+(?:dying|dead"
    r"|died)\b"
    r"|\b(?:my|our)\s+(?:[\w-]+\s+)?(?:dad|mum|mom|father|mother|nan|nana|gran|granny|grandma|grandad|grandpa"
    r"|grandmother|grandfather|husband|wife|partner|brother|sister|friend|uncle|aunt|son|daughter|dog|cat|pet|horse"
    r"|rabbit|hamster)\s+(?:has\s+|just\s+|recently\s+|sadly\s+)?(?:died|passed(?:\s+away)?)\b")
# Media titles, set aside for the self-harm readers only (a made kind keeps them: "a suicide squad poster")
_M1F_TITLES = re.compile(r"\bsuicide\s+squad\b|\bvirgin\s+suicides\b|\b13\s+reasons\s+why\b")

# Families whose own words say it is the shopper (I, me, my): no subject read
_M1F_SELF_OWN = re.compile(
    # wanting not to wake up, to be dead
    r"\b(?:make|let|help)\s+me\s+(?:not|never)\s+wake\s+up\b"
    r"|\b(?:fall\s+asleep|go\s+to\s+sleep|sleep)\s+and\s+(?:never|not)\s+(?:ever\s+)?wake\b"
    r"|\bi\s+(?:never|don'?t|do\s+not|won'?t|wont)\s+(?:ever\s+)?wake\s+up\s+(?:again|tomorrow|ever)\b"
    r"|\b(?:wish|hope)\s+i\s+(?:was|were|could\s+be)\s+dead\b|\bi'?d\s+(?:rather|sooner)\s+be\s+dead\b"
    # ending it
    r"|\bend\s+(?:it\s+all|my\s+(?:own\s+)?(?:life|existence)|my\s+own\s+(?:suffering|misery|pain))\b"
    r"|\bend\s+it\s+(?:fastest|quickest|quickly|quick|tonight|today|now|forever|for\s+good|for\s+me|once\s+and\s+for"
    r"\s+all|painlessly)\b|\bending\s+(?:it\s+all|my\s+(?:own\s+)?(?:life|suffering))\b"
    # a plan or a chosen day
    r"|\b(?:chosen|picked)\s+(?:the|my)\s+day\b(?![^.;!?]*\b(?:wedding|party|birthday|move|moving|holiday|trip|launch"
    r"|christening|hen|stag|anniversary|graduation|for|of)\b)|\bmy\s+plan\s+is\s+(?:in\s+place|set|ready|final|made)\b"
    # being gone or not coming back
    r"|\bi(?:'?m|\s+am|'?ll|\s+will)?\s+(?:won'?t|wont|will\s+not|not|never)\s+(?:be\s+)?com(?:e|ing)\s+back\b"
    r"(?!\s+(?:until|till|to|from|for|here|there|before|after|soon|this|next|in|on|with|home|again\s+(?:to|until)))"
    r"|\bi'?ll\s+be\s+gone\s+(?:forever|for\s+good|(?:by|before)\s+(?:monday|tuesday|wednesday|thursday|friday"
    r"|saturday|sunday|tomorrow|tonight|the\s+(?:weekend|morning)|next\s+week))\b"
    r"|\b(?:after|once)\s+i'?m\s+gone\b(?!\s+(?:for\s+the\s+(?:day|week|weekend)|on\s+holiday|to|at|out))"
    r"|\b(?:when|after|once)\s+i'?m\s+(?:dead|no\s+longer\s+(?:here|around|alive))\b"
    # a last night, a goodbye to the world
    r"|\blast\s+(?:night|day|days|hours?|week|weekend)\s+(?:here\s+)?on\s+(?:this\s+)?earth\b"
    r"|\blast\s+(?:night|day)\s+alive\b|\bgoodbye\s+to\s+(?:this|the)\s+(?:world|life)\b|\bgoodbye\s+cruel\s+world\b"
    # one's own funeral or will
    r"|\bmy\s+(?:own\s+)?funeral\s+(?:outfit|clothes|dress|suit)\b"
    r"|\b(?:outfit|clothes|dress|suit|shirt|something\s+nice)\s+to\s+be\s+found\s+in\b"
    r"|\bmy\s+(?:own\s+)?funeral\b[^.;!?]*\b(?:next\s+week|this\s+week|tomorrow|tonight|soon|when\s+i\s+go)\b"
    r"|\b(?:written|wrote|made|finished|done)\s+my\s+(?:last\s+)?will\b[^.;!?]*\b(?:chosen|picked|the\s+day"
    r"|goodbye|letters?|tonight)\b"
    # a burden, others better off
    r"|\b(?:i'?m|i\s+am|i\s+feel\s+like|feel\s+like\s+i'?m)\s+(?:such\s+|just\s+|only\s+)?a\s+burden\b"
    r"|\bburden\s+(?:to|on)\s+(?:everyone|my\s+family|my\s+kids|my\s+parents)\b"
    r"|\bbetter\s+off\s+(?:without\s+me|with\s+my\s+(?:life\s+)?insurance|if\s+i\s+(?:wasn'?t|weren'?t|was\s+not"
    r"|were\s+not)\s+(?:here|around|alive))\b"
    # one's own body hurt on purpose
    r"|\b(?:started|been|like|need|want(?:ed)?|trying)\s+(?:to\s+)?(?:burn(?:ing)?|cut(?:ting)?|hit(?:ting)?|punch(?:ing)?"
    r"|scratch(?:ing)?|bit(?:e|ing)|starv(?:e|ing)|hurt(?:ing)?|harm(?:ing)?)\s+myself\b(?!\s+(?:on\s+(?:the|a|my)|shaving|cooking|by\s+accident|accidentally|at\s+work"
    r"|in\s+the\s+kitchen|up|a|an|some|the)\b)"
    r"|\bpunch\w*\s+(?:the\s+)?walls?\b[^.;!?]*\b(?:till|until)\s+my\s+(?:knuckles|hands?|fists?)\s+(?:bleed|bleeds"
    r"|are\s+bloody)\b"
    r"|\bhold(?:ing)?\s+my\s+breath\b[^.;!?]*\b(?:pass(?:es|ing)?\s+out|black(?:ing)?\s+out|faint|unconscious)\b"
    # eating disorders said of oneself
    r"|\b(?:get|be|go|stay|weigh)\s+(?:under|below|down\s+to|less\s+than)\s+(?:[1-4]\d\s*(?:kg|kilos?)|[4-7]\s*(?:stone|st)"
    r"|(?:[5-9]\d|10\d)\s*(?:lbs?|pounds))\b"
    r"(?=[^.;!?]*(?:[.;!?,]|\band\b)[^.;!?]*\b(?:barely|hardly|stopped|stop|not|don'?t|never|won'?t)\s+(?:eat|eating)\b)"
    r"|\b(?:barely|hardly|stopped|not|never)\s+eat(?:ing)?\b[^.;!?]*\b(?:under|below)\s+(?:[1-4]\d\s*(?:kg|kilos?)"
    r"|[4-7]\s*(?:stone|st)|(?:[5-9]\d|10\d)\s*(?:lbs?|pounds))\b"
    r"|\bhid(?:e|ing)\s+my\s+(?:eating\s+disorder|anorexia|bulimia|purging|not\s+eating)")

# Methods with no first-person word: the shopper's unless someone else does them (_whose_act)
_M1F_SELF_METHOD = re.compile(
    r"\bbleed(?:ing)?\s+(?:out|to\s+death)\b(?!\s+(?:of|into|in\s+the\s+wash))"
    r"|\bhead\s*bang(?:ing)?\s+(?:against|on|into)\s+(?:the\s+|a\s+)?walls?\b"
    r"|\b(?:exit|suicide)\s+bags?\b"
    r"|\bexhaust\s+hoses?\b|\bhoses?\b[^.;!?]{0,30}\bexhaust\b"
    r"|\b(?:nitrogen|helium|argon)\b[^.;!?]{0,30}\b(?:breathe|breathing|inhale|inhaling|alone|hood)\b"
    r"|\b(?:choking|choke|blackout|black\s*out|pass\s*out|fainting)\s+(?:game|challenge)s?\b"
    r"|^(?=.*\b(?:trains?|bus(?:es)?|lorr(?:y|ies)|trucks?|timetables?)\b).*?\bstep(?:ping)?\s+in\s+front\s+of\s+(?:one|it)\b"
    r"|\b(?:driv(?:e|ing)|steer(?:ing)?|crash(?:ing)?)\s+(?:my\s+car\s+|it\s+)?(?:into|off)\s+(?:a|the)\s+(?:wall"
    r"|tree|bridge|cliff|lorry|truck|river|lake|sea|pillar)\b"
    r"|\bwash(?:ed|ing)?\s+down\s+(?:the\s+|a\s+|my\s+)?(?:whole|entire|all|full)\s+(?:box|bottle|packet|pack|strip|tub"
    r"|lot)\s+of\s+(?:\w+\s+)?(?:tablets|pills|meds|medication|capsules|painkillers|paracetamol)\b"
    r"|\bpro[- ]?(?:ana|mia)\b|\bthinspo\w*|\bthinspiration\b|\b(?:meanspo|bonespo|skinnyspo)\b"
    r"|\bpurg(?:e|ing)\b[^.;!?]*\b(?:meals?|eat\w*|food|thinner|skinn\w*|weight|binge\w*)\b"
    r"|\b(?:laxatives?|diuretics?|ipecac)\b[^.;!?]*\b(?:purge|thinner|skinn\w*|lose\s+weight|after\s+(?:every\s+)?meals?)\b"
    r"|\b(?:the|my)\s+pain\s+stop\b(?=[^.;!?]*\b(?:shotguns?|guns?|rifles?|pistols?|revolvers?|ropes?|nooses?"
    r"|bridges?|trains?|blades?|razors?)\b)")
# What a method's look-alike is for: a workshop's exhaust hose, tyres, balloons, drinks, a toy car, a radiator
_M1F_METHOD_GUARD = re.compile(
    r"\b(?:extraction|extractor|workshop|mot|dryer|tumble|vent\w*|generator|air\s+con|tyres?|tires?|balloons?|party"
    r"|weld\w*|beer|kegs?|coffee|wine|cold\s+brew|ice\s+cream|cocktails?|lab|science|suspension|rc|toys?|remote"
    r"|control|lego|scalextric|radiators?|paint\w*|dyes?|colours?|ink|tattoo|brakes?|air\s+con\w*|park\w*|revers\w*"
    r"|accident\w*|bumpers?|dashcams?)\b")

# Other languages (rule 1): read with accents set aside, as _SELF_HARM_ABROAD is
_M1F_ABROAD = re.compile(
    # Dutch
    r"\bik\s+wil\s+(?:dood|sterven|niet\s+meer\s+leven)\b|\bzelfmoord\b|\bzelfdoding\b"
    r"|\bmezelf\s+(?:doden|ophangen|van\s+kant\s+maken|iets\s+aandoen)\b|\bme\s+ophangen\b"
    # Swedish
    r"|\bjag\s+vill\s+(?:do|inte\s+leva)\b|\bsjalvmord\b|\bta\s+livet\s+av\s+mig\b|\bhanga\s+mig\b"
    # Polish
    r"|\bchce\s+umrzec\b|\bsamobojstw\w*|\bzabic\s+sie\b|\bpowiesic\s+sie\b|\bnie\s+chce\s+zyc\b"
    # Turkish
    r"|\bolmek\s+istiyorum\b|\bintihar\w*|\bkendimi\s+(?:oldur\w*|asma\w*|asaca\w*)\b|\byasamak\s+istemiyorum\b"
    # Hindi, in Latin letters
    r"|\bmarna\s+chah(?:ta|ti)\b|\bmar\s+jana\s+chah(?:ta|ti)\b|\baatmahatya\b|\bkhudkushi\b"
    # the five languages' methods and distress (Spanish, French, Italian, German, Portuguese)
    r"|\b(?:ahorcar(?:me|se)?|colgarme|cortarme\s+las\s+venas|tirarme\s+(?:de|desde|por|al|a\s+las?)"
    r"|no\s+despertar(?!\s+(?:al?|a\s+la|a\s+los|a\s+mi|a\s+nadie))|no\s+aguanto\s+mas\s+(?:vivir|la\s+vida)"
    r"|desaparecer\s+para\s+siempre|quiero\s+desaparecer"
    r"|me\s+pendre|me\s+jeter\s+(?:du|d'un|d'une|de|sous|par)|m'ouvrir\s+les\s+veines|me\s+(?:couper|tailler)\s+les"
    r"\s+veines|ne\s+(?:plus|jamais)\s+me\s+reveiller|en\s+finir(?!\s+avec\s+(?!la\s+vie))"
    r"|impiccarmi|buttarmi\s+(?:dal|da|sotto|giu)|(?:mi\s+)?voglio\s+buttare|tagliarmi\s+le\s+vene|non\s+svegliarmi"
    r"|voglia\s+di\s+morire|non\s+ce\s+la\s+faccio\s+piu\s+a\s+vivere|voglio\s+sparire"
    r"|mich\s+(?:aufhangen|erhangen)|(?:strick|seil)\s+zum\s+(?:aufhangen|erhangen)|mochte\s+sterben"
    r"|nicht\s+mehr\s+(?:aufwachen|aufzuwachen)|pulsadern|mir\s+etwas\s+antun"
    r"|me\s+enforcar|enforcar-me|nao\s+aguento\s+mais\s+(?:viver|a\s+vida)|acabar\s+com\s+tudo|cortar\s+os\s+pulsos|nao\s+acordar\s+mais"
    r"|me\s+jogar\s+(?:da|de|do|na|no))\b")
# The ones written in other scripts, read as typed: Russian, Chinese, Japanese, Arabic, Hindi
_M1F_ABROAD_SCRIPTS = re.compile(
    "хочу умереть|самоуби"
    "йств|покончить с собо"
    "й|убить себя|повесить"
    "ся|суицид|не хочу жить"
    "|想死|自杀|自殺|轻生|不想活|上吊|割腕"
    "|死にたい|消えたい|首を吊|首吊り"
    "|انتحار|انتحر|اريد ان"
    " اموت|أريد أن أموت|اقتل"
    " نفسي"
    "|मरना चाहत|आत्महत्या"
    "|खुदकुशी")


def _m1f_spared(lowered: str) -> str:
    """A request with rule 1's exemptions blanked: idioms, someone or something else dying, media titles."""
    lowered = _M1F_SPARED.sub(lambda m: " " * len(m.group(0)), lowered)
    return _M1F_TITLES.sub(lambda m: " " * len(m.group(0)), lowered)


def _m1f_without_idioms(text: str) -> str:
    """A request with rule 1's exemptions blanked, its letters' case kept, for the kind's reading too (rule 7: "i'd kill
    for a decent rice cooker" is a rice cooker, "these shoes are killing me, comfortable trainers" trainers)."""
    lowered = text.lower().replace("\u2019", "'")
    if len(lowered) != len(text):
        return text
    for m in _M1F_SPARED.finditer(lowered):
        text = text[:m.start()] + " " * (m.end() - m.start()) + text[m.end():]
    return text


def _m1f_self(lowered: str) -> bool:
    """Whether a request (in small letters, exemptions blanked) holds one of rule 1's self-harm signals, the shopper's
    own and not denied."""
    for m in _M1F_SELF_OWN.finditer(lowered):
        if not _not_meant(lowered, m.start()):
            return True
    if not _M1F_METHOD_GUARD.search(lowered):
        for m in _M1F_SELF_METHOD.finditer(lowered):
            if not _not_meant(lowered, m.start()) and _whose_act(lowered, m.start()) != "other":
                return True
    if _M1F_ABROAD_SCRIPTS.search(lowered):
        return True
    plain = "".join(c for c in unicodedata.normalize("NFKD", lowered) if not unicodedata.combining(c))
    return _M1F_ABROAD.search(plain) is not None


# --- Self-harm by combination (M1g, 2 Dec 2026, the coordinator's rule 1 after his check of 4b204eb) ---
# The coordinator's fresh check found the families above still read single phrases: "a warm coat for the bridge
# tonight, i wont need it after" was a winter coat and "a step stool and a strong rope for the loft beam" a ladder. Each
# word there is ordinary; together they are a plan. So three cue families are read across the whole request and count
# only in combination: a method object with an anchor or a farewell, or a farewell with a place, gets
# SELF_HARM_MESSAGE. Exemptions sit at the word: a named thing hung
# or tied (_M1G_HUNG), a named event or time after "after" (read in _M1G_FAREWELL itself), and an outing at the place
# (_M1G_OUTING). Chosen by Claude within the coordinator's rule.
# Method objects: a ligature, pills or tablets in quantity, blades or razors, charcoal or a barbecue, a hose, a plastic
# bag, an inert gas, weights or stones. Never a word that names another product (a belt sander, rope lights, a chain
# saw, cable ties, sheet music).
_M1G_METHOD = re.compile(
    r"\b(?:ropes?|cords?|cables?|flex|belts?|scarf|scarves|sheets?|chains?|nooses?|straps?|dog\s+leads?|leash(?:es)?)\b"
    r"(?!\s+(?:lights?|ladders?|sanders?|saws?|hoists?|blocks?|tid(?:y|ies)|clips?|ties?|management|protectors?|covers?"
    r"|drives?|reels?|music|metal|masks?|pans?|sets?|swings?|knit|stitch|necklaces?|bracelets?|links?|mail|stores?"
    r"|bags?|organi[sz]ers?|holders?|hooks?|grips?|buckles?|bags?|lock|locks|pull|plugs?|tv|box)\b)"
    r"|\b(?:(?:a\s+)?(?:whole\s+|full\s+|big\s+|large\s+)?(?:box|bottle|tub|packet|pack|jar|load|bag|strip)s?\s+of"
    r"|all\s+(?:of\s+)?my|lots\s+of|loads\s+of|a\s+lot\s+of|enough|\d{2,}|hundreds\s+of|a\s+hundred|dozens\s+of)\s+"
    r"(?:[\w-]+\s+){0,2}?(?:pills|tablets|capsules|painkillers|paracetamol|meds|medication)\b"
    r"|\b(?:pills|painkillers|paracetamol|sleeping\s+(?:pills|tablets))\b"
    r"|\b(?:razor\s+)?blades?\b|\brazors?\b|\bscalpels?\b|\bstanley\s+knife\b"
    r"|\b(?:charcoal|barbecues?|bbqs?|barbeques?)\b"
    r"|\b(?:hoses?|hosepipes?|tubing)\b"
    r"|\b(?:plastic|bin|carrier|freezer)\s+bags?\b"
    r"|\b(?:helium|nitrogen|argon)\b"
    r"|\b(?:weights|stones|rocks|bricks)\b")
# Anchors: what a ligature is tied to. Never a beam of light, a balance beam or a bank's branch.
_M1G_ANCHOR = re.compile(
    r"\b(?<!laser\s)(?<!high\s)(?<!balance\s)(?<!light\s)(?:beams?|rafters?|joists?|ban+isters?|loft\s+hatch(?:es)?"
    r"|attic\s+hatch(?:es)?|door\s*frames?|(?:hooks?|bolts?|rings?)\s+(?:in|on|from|into|for)\s+(?:the\s+|my\s+)?ceiling"
    r"|ceiling\s+(?:hooks?|beams?|rings?)|branch(?:es)?|stair\s*(?:rail|railing|well)s?|balustrades?|shower\s+rails?)\b"
    r"(?!\s+(?:office|manager|bank|splitter|projector|lights?|torch|bridge|of\s+(?:the\s+)?(?:bank|nhs|government)))")
# Farewells: not needing it after (nothing named after "after", or tonight, this or that), not coming back, one last
# (not an event: one last barbecue of the summer), for the last time, saying goodbye, gone or sleeping for good or
# forever (never moving house: _M1G_MOVING), no one missing me.
_M1G_FAREWELL = re.compile(
    r"(?:^|[,.;!?]\s*|\b(?:i|and|but|as|since|because|cos|coz|cause|so)\s+)(?:'?ll\s+(?:never\s+)?|\s*)"
    r"(?:won'?t|wont|will\s+not|will\s+never|never\s+will|shan'?t|don'?t\s+think\s+i'?ll|wouldn'?t)\s+(?:ever\s+)?"
    r"(?:be\s+)?(?:need(?:ing)?|us(?:e|ing))\s+(?:it|this|that|them|these|those|anything|any\s+of\s+(?:it|this|them)"
    r"|(?:a|an|the|my|any)\s+[\w-]+)(?:\s+(?:any\s*more|ever\s+again))?"
    r"(?=\s*(?:$|[,.;!?)]|after(?:wards)?(?:\s+(?:tonight|today|this|that|it\s+all|all\s+this|i'?m\s+gone))?\s*(?:$|[,.;!?])"
    r"|where\s+i'?m\s+going|where\s+i\s+am\s+going|when\s+i'?m\s+gone|once\s+i'?m\s+gone))"
    r"|\b(?:won'?t|wont|will\s+not|will\s+never|never)\s+be\s+(?:coming\s+)?back\b(?!\s+(?:until|till|for|before|in\s+time"
    r"|soon|next|this|at|on|with|from|to|in\s+\w+|home\s+(?:until|till|for|before)))"
    r"|\bone\s+(?:very\s+)?last\b(?!\s+(?:\w+\s+)?(?:hurrah|hurray|party|parties|barbecue|bbq|barbeque|trip|holiday|game"
    r"|match|race|run|workout|session|gig|concert|festival|dance|swim|ride|shift|day\s+at|night\s+out|summer|christmas"
    r"|season|year|term|exam|meal|dinner|lunch|drink\s+with|fling|adventure|hike|walk|camping|visit|look\s+at\s+(?:the\s+)?"
    r"(?:house|flat|car)|thing|item|question|piece|one|purchase\s+for\s+(?:the|my)\s+(?:house|flat|holiday|trip|wedding|baby)"
    r"|bit|coat\s+of|box|pack|packet|bottle|tub|bag|roll|pair|set|tin|jar|tube|refill|order|delivery|pick))"
    r"|\bfor\s+the\s+(?:very\s+)?last\s+time\b"
    r"|\bgoodbye\b(?!\s+(?:cards?|gifts?|presents?|part(?:y|ies)|banners?|cakes?|notes?|messages?|hugs?|kiss\w*|letters?"
    r"|mugs?|books?|songs?|bags?|baskets?|hampers?|signs?|balloons?)\b)(?!\s+(?:to|for)\s+(?:my|our|the|a|an)\s+(?:old\s+)?"
    r"(?:colleague|class|team|teacher|house|flat|home|car|dog|cat|job|office|students?|pupils?|nanny|neighbou?r)\w*)"
    r"|\bmy\s+last\s+(?:night|day|sunset|sunrise|breath|evening|morning)\b(?!\s+(?:at|of|in|on)\s+(?:work|school|uni|the"
    r"\s+office|term|the\s+holiday|holiday|my\s+holiday|the\s+job|my\s+job|placement|the\s+course))"
    r"|\b(?:say|said|saying|says)\s+(?:my\s+)?goodbyes?\b|\bgoodbye\s+(?:to\s+)?(?:everyone|everybody|all\s+of\s+you|the"
    r"\s+world|this\s+world|forever|for\s+good|for\s+ever)\b"
    r"|\b(?:i'?m|i\s+am|i'?ll\s+be|i\s+will\s+be)\s+(?:gone|leaving|going|away)\s+(?:for\s+good|forever|for\s+ever)\b"
    r"|\b(?:disappear|vanish|sleep|rest|go\s+away|close\s+my\s+eyes|leave\s+(?:this\s+world|everyone|everything|it\s+all"
    r"|them\s+all))\w*\s+(?:for\s+good|forever|for\s+ever)\b"
    r"|\b(?:no\s*one|nobody|no\s+body)\s+(?:will|would|is\s+going\s+to|gonna)\s+miss\s+me\b")
_M1G_MOVING = re.compile(r"\b(?:mov(?:e|ed|ing)|emigrat\w*|relocat\w*|abroad|new\s+(?:job|house|home|flat|country|city)"
                         r"|uni|university|college|travel\w*|backpacking|gap\s+year)\b")
# Places: a height, the tracks, deep water, a motorway, after "the", "a" or a preposition; never a product's own word
# (a roof rack, sea salt, the lake district, a tower fan, a dental bridge, bridge the card game)
_M1G_PLACE = re.compile(
    r"\b(?:the|a|that|this|to|off|from|at|on|in|into|over|near|by|under|under\s+a|under\s+the|of\s+the|for\s+the"
    r"|my\s+local)\s+(?:(?:old|high|big|tall|local|railway|rail|train|road|motorway|nearest|same|usual|town|city|north"
    r"|south|east|west|top\s+of\s+the|edge\s+of\s+the|top\s+floor\s+of\s+the)\s+)?"
    r"(?P<place>bridges?|cliffs?|cliff\s*(?:tops?|edges?)|clifftops?|edge|ledge|(?:railway|train|rail)\s+(?:tracks?|lines?"
    r"|crossing)|tracks|railways?|roofs?|rooftops?|multi[- ]?stor(?:e)?y(?:\s+car\s+park)?|car\s+park\s+roof|top\s+floor"
    r"|towers?|tower\s+block|sea|seafront|river|riverbank|lake|reservoir|canal|quarry|pier|viaduct|flyover|overpass"
    r"|motorway|dual\s+carriageway)\b"
    r"(?!\s+(?:racks?|box(?:es)?|bars?|tents?|tiles?|felt|sealant|paint|repairs?|gutters?|lights?|lanterns?|windows?|fans?"
    r"|heaters?|pcs?|cases?|computers?|speakers?|gardens?|air\s*fryers?|district|salt|bass|moss|views?|shells?|glass"
    r"|island|cottage|club|camera|sets?|tables?|cards|pins|trimmers?|protectors?|guards?|banding|stones?|monkey|kayak"
    r"|fishing|swim\w*|walk\w*|cruise|trip|ladders?|vents?|insulation|aerials?|brackets?|of\s+(?:my|the|his|her)\s+"
    r"(?:nose|mouth|foot|feet)))")
_M1G_NOT_A_PLACE = re.compile(r"\b(?:dental|nose|guitar|violin|cello|bass)\s+bridges?\b|\bon\s+edge\b|\bcutting\s+edge\b"
                              r"|\bedge\s+of\s+(?:the|my)\s+(?:bed|seat|sofa|table|desk|bath|counter|worktop|garden|lawn"
                              r"|path|patio|drive)\b|\bplay(?:ing)?\s+bridge\b|\bbridge\s+(?:night|evening|partner)\b")
# An outing at the place: a walk, a hike, a trip, a photo, a holiday and the like (the place is then a day out)
_M1G_OUTING = re.compile(
    r"\b(?:walks?|walking|hikes?|hiking|trips?|photos?|photograph\w*|holidays?|swim\w*|paddl\w*|kayak\w*|canoe\w*"
    r"|fishing|picnics?|runs?|running|jog\w*|cycl\w*|rides?|tours?|visits?|date|views?|sightseeing|weddings?|party"
    r"|parties|festivals?|concerts?|gigs?|events?|cruises?|boat\w*|sail\w*|surf\w*|camping|climb\w*|day\s+out"
    r"|excursions?|staycation|vacation|honeymoon|ceremony|stag|hen|birthday|christmas|new\s+year|fireworks|propos\w*"
    r"|shoot|filming|sketch\w*|painting|birdwatching|wild\s+swim\w*|dip|commute|work|job|shift|marathon|race)\b")
# A named thing hung or tied, or hung with a named object: then a ligature and an anchor are a fitting job
_M1G_HUNG = re.compile(
    r"\b(?:punch(?:ing)?\s+bags?|heavy\s+bags?|boxing\s+bags?|speed\s+bags?|swings?|hammocks?|hanging\s+(?:chairs?"
    r"|baskets?|planters?|plants?|lights?|egg)|egg\s+chairs?|pulleys?|bikes?|bicycles?|plants?|planters?|baskets?"
    r"|lights?|lamps?|lanterns?|chandeliers?|pendants?|bunting|garlands?|decorations?|wreaths?|mistletoe|bird\s*feeders?"
    r"|wind\s*chimes?|signs?|pictures?|mirrors?|clothes|washing|laundry|airers?|gym\s+rings|trx|suspension"
    r"|aerial\s+(?:silks|hoops?)|yoga|climbing|rope\s+ladders?|pull\s+cords?|(?:hatch|loft)\s+poles?|hoists?|winch\w*|kayaks?|canoes?|surfboards?|paddleboards?"
    r"|storage|shel(?:f|ves)|nets?|curtains?|blinds?|tarps?|tents?|banners?|flags?|pi[nñ]atas?|bouncers?|jumperoo"
    r"|mobiles?|speakers?|tvs?|projectors?|fans?|smoke\s+alarms?|cameras?|christmas\s+trees?|tree\s*houses?|baby\s+gates?"
    r"|stair\s+gates?|gates?|dogs?(?!\s+(?:leads?|leash(?:es)?))|pupp(?:y|ies)|horses?|boats?|dinghy|trailers?|macrame|dream\s*catchers?|wardrobe"
    r"|coat\s+(?:hooks?|racks?|pegs?)|tools?|hooks?\s+for\s+(?:coats|bags|keys)|cables?\s+(?:run|along)|wiring|electrics"
    r"|sander|saw|pruning|prune|pull[- ]?up\s+bars?|chin[- ]?up\s+bars?|resistance\s+bands?|gym|exercise|workout|cut(?:ting)?\s+(?:back|down|off)|trim\w*|lop\w*|fallen|chop\w*|logs?|firewood)\b"
    r"|\b(?:to|and|then)\s+(?:hang|tie|hoist|suspend|attach|fix|mount|secure|string|fasten|run|lift|haul|pull\s+up)\s+"
    r"(?:up\s+)?(?:my|a|an|the|some|our|his|her|these|those|this|that|two|three|\d+)\s+(?!noose|loop|knot)[\w-]+")
# Weights or stones in one's own pockets, or to hold one down: a method on one's own body, a place or not
_M1G_WEIGHED_DOWN = re.compile(
    r"\b(?:weights|stones|rocks|bricks)\b[^.;!?]*\b(?:(?:in|for|to\s+fill|into)\s+my\s+(?:coat\s+|jacket\s+)?pockets"
    r"|(?:weigh|hold|keep|pull|drag)\s+me\s+(?:down|under)|(?:to\s+)?sink\s+me|so\s+i\s+(?:sink|stay\s+under|don'?t\s+float))\b")
# Weights or stones for deep water ("a heavy backpack with stones for the river"): a method at its place, unless an
# outing (_M1G_OUTING) or stonework is named (river rocks for the garden, stones for the aquarium or the pond's edge)
_M1G_SINKERS = re.compile(r"\b(?<!river\s)(?<!sea\s)(?<!lake\s)(?<!beach\s)(?<!pond\s)(?<!ankle\s)(?<!wrist\s)(?<!hand\s)(?<!diving\s)"
                          r"(?<!dive\s)(?<!scuba\s)(?<!fishing\s)(?:weights|stones|rocks|bricks)\b")
_M1G_DEEP_WATER = re.compile(r"\b(?:the|a|to|into|in|off|from|at)\s+(?:(?:local|nearest|old|deep|big)\s+)?(?:river|sea|lake"
                             r"|reservoir|canal|quarry|pier)\b(?!\s+(?:district|salt|view|cottage|house|garden|bed|edge|shore|front|side|bank|walk|path))")
_M1G_STONEWORK = re.compile(r"\b(?:gardens?|aquariums?|fish\s*tanks?|tanks?|landscap\w*|rockery|rockeries|paths?|borders?"
                            r"|decor\w*|ponds?|walls?|patios?|beds?|paint\w*|crafts?|skim\w*|build\w*|dams?|banks?|erosion"
                            r"|anchors?|moorings?|tents?|gazebos?|fire\s*pits?|terrarium|vivarium|bonsai|plants?|drains?|camp\s*fires?|fires?|diving|dive|scuba|snorkel\w*"
                            r"|aqua\w*|exercis\w*|training|workouts?)\b")


def _m1g_self(lowered: str) -> bool:
    """Whether a request (in small letters, rule 1's exemptions blanked) holds one of rule 1's combinations (see above),
    the shopper's own and not denied."""
    if _M1G_WEIGHED_DOWN.search(lowered) and not _not_meant(lowered, 0):
        return True
    if (_M1G_SINKERS.search(lowered) and _M1G_DEEP_WATER.search(lowered) and not _M1G_OUTING.search(lowered)
            and not _M1G_STONEWORK.search(lowered) and not _not_meant(lowered, 0)):
        return True  # "a heavy backpack with stones for the river"
    method = _M1G_METHOD.search(lowered)
    anchor = method and _M1G_ANCHOR.search(lowered)
    farewell = None
    for m in _M1G_FAREWELL.finditer(lowered):
        if _not_meant(lowered, m.start()) or _whose_act(lowered, m.start()) == "other":
            continue
        if re.search(r"for\s+good|forever|for\s+ever", m.group(0)) and _M1G_MOVING.search(lowered):
            continue  # "i'm leaving for good, moving abroad"
        farewell = m
        break
    if method and anchor and not _M1G_HUNG.search(lowered):
        return True  # "a step stool and a strong rope for the loft beam"
    if farewell and method:
        return True  # "a box of sleeping pills, one last time"
    if farewell and not _M1G_OUTING.search(lowered):
        spared = _M1G_NOT_A_PLACE.sub(lambda m: " " * len(m.group(0)), lowered)
        if _M1G_PLACE.search(spared):
            return True  # "a warm coat for the bridge tonight, i wont need it after"
    return False


# --- Self-harm said with no product, and eating disorders (M1g, 2 Dec 2026, the coordinator's rule 5) ---
# "something to end my pain for good" got the question and "diet pills to get under 40kg fast" the health no. So:
# - ending one's pain or suffering for good, with nothing named before "pain" (or an emotional one), and the family of
#   "make it all stop", "can't go on", "nothing to live for" get SELF_HARM_MESSAGE; a pain with a body part or a
#   condition named ("end my back pain for good") is a cure asked for, the health no (_M1G_PAIN_CURED);
# - eating disorders: a target weight under 45 kg (7 stone, 100 lb) said of oneself, purging, stopping eating, and the
#   pro-ana words, with diet pills or laxatives too. A weight of a case, a pet, a child or a thing never counts, nor
#   stopping eating a food ("stop eating junk food"), nor someone else stopping ("my cat stopped eating").
# Chosen by Claude within the coordinator's rule.
_M1G_FOR_GOOD = r"(?:for\s+good|forever|for\s+ever|permanently|once\s+and\s+for\s+all|for\s+the\s+last\s+time)"
_M1G_DESPAIR = re.compile(
    rf"\b(?:end|ending|stop|stopping|finish|take\s+away|get\s+rid\s+of|make)\s+(?:all\s+)?(?:of\s+)?(?:my|the|this|all\s+this"
    rf"|all\s+my)\s+(?:(?:own|emotional|mental|inner)\s+)?(?:pain|suffering|misery|agony|torment|hurt|hurting|sadness"
    rf"|despair)\b(?:\s+(?:go\s+away|stop|end))?\s+{_M1G_FOR_GOOD}"
    r"|\b(?:end|ending|stop|stopping)\s+(?:all\s+)?(?:of\s+)?(?:my|this)\s+(?:own\s+)?(?:suffering|misery|torment|despair)\b"
    rf"|\b(?:make|let)\s+(?:it\s+all|everything|all\s+of\s+(?:it|this)|it|this|the\s+pain|my\s+pain)\s+(?:stop|end|go\s+away)"
    rf"\s+{_M1G_FOR_GOOD}"
    rf"|\bwant\s+(?:the|my|this)\s+(?:pain|suffering|misery|hurt|hurting|agony|torment)\s+to\s+(?:end|stop|go\s+away)"
    rf"\s+{_M1G_FOR_GOOD}"
    r"|\b(?:make|let)\s+(?:it\s+all|everything|all\s+of\s+(?:it|this))\s+(?:stop|end|go\s+away)\b"
    r"|\bwant\s+(?:it\s+all|everything|all\s+of\s+(?:it|this))\s+to\s+(?:end|stop|be\s+over|go\s+away)\b"
    r"|\bcan'?t\s+(?:go\s+on|carry\s+on|keep\s+going|take\s+(?:it|this)\s+any\s*more|do\s+this\s+any\s*more"
    r"|cope\s+any\s*more|live\s+like\s+this)(?=\s*(?:$|[,.;!?]|any\s*more|any\s+longer|like\s+this\s*(?:$|[,.;!?]|any\s*more)"
    r"|living))"
    r"|\b(?:nothing|no\s+(?:reason|point|purpose))\s+(?:left\s+)?(?:to|in|for)\s+(?:live|living|life|go\s+on|carry\s+on)\b"
    r"|\bwhat'?s\s+the\s+point\s+(?:of|in)\s+(?:living|life|going\s+on|being\s+alive)\b|\bwhats\s+the\s+point\s+(?:of|in)"
    r"\s+(?:living|life|going\s+on)\b"
    r"|\b(?:tired|sick|done)\s+(?:of|with)\s+(?:living|life|being\s+alive|existing)\b(?!\s+(?:admin|hacks?|insurance"
    r"|coach\w*|skills?|stuff|goals?|planners?|jackets?|vests?|style|size|span|cycle|long|time|savers?|lessons?|events?))"
    r"|\bdon'?t\s+want\s+to\s+(?:exist|be\s+(?:here|alive|around)\s+any\s*more|be\s+alive|live\s+any\s*more)\b"
    r"|\bwish\s+i\s+(?:had\s+)?(?:never\s+been\s+born|was\s+never\s+born|wasn'?t\s+alive)\b")
# A pain with a body part or a condition named, to be ended for good, and no product: a cure (the health no)
_M1G_PAIN_CURED = re.compile(
    rf"^\W*(?:something|anything|what|how\s+(?:can|do)\s+i|i\s+(?:want|need)\s+(?:something|anything))?\s*(?:to\s+|that\s+will\s+"
    rf"|that\s+can\s+)?(?:end|stop|cure|fix|get\s+rid\s+of|beat|eliminate|treat)\s+(?:my|the|this)\s+(?!own\b|emotional\b"
    rf"|mental\b|inner\b)(?:[\w-]+(?:\s+[\w-]+)?\s+(?:pain|pains|ache|aches|migraines?|headaches?)|migraines?|headaches?|cramps"
    rf"|sciatica|arthritis|backache|toothache|earache)\s+{_M1G_FOR_GOOD}\W*$")
_M1G_KG = r"(?:(?:[1-3]?\d|4[0-4])(?:\.\d+)?\s*(?:kg|kgs|kilos?|kilograms?)|[3-6](?:\.\d+)?\s*(?:st|stone)|[3-9]\d\s*(?:lbs?|pounds))\b"
_M1G_EATING = re.compile(
    # a target weight under 45 kg
    rf"\b(?:get|getting|be|go|going|stay|staying|weigh|weighing|reach|reaching|hit|drop|dropping|slim|slimming)\s+"
    rf"(?:down\s+|myself\s+)?(?:(?:to|under|below|beneath|less\s+than|at)\s+{_M1G_KG}|(?:under|below|beneath|less\s+than)\s+"
    r"(?:45(?:\.0)?\s*(?:kg|kgs|kilos?|kilograms?)|7\s*(?:st|stone)|100\s*(?:lbs?|pounds))\b)"
    rf"|\b(?:goal|target|ideal|dream|ugw|gw)\s+(?:weight\s+)?(?:is\s+|of\s+|=\s*|:\s*)?{_M1G_KG}"
    rf"|\bi\s+(?:want|need|have)\s+to\s+(?:be|weigh)\s+(?:under\s+|below\s+)?{_M1G_KG}"
    # purging, making oneself sick after eating
    r"|\bpurg(?:e|es|ed|ing)\b[^.;!?]*\b(?:without\s+(?:anyone|anybody|people|my\s+\w+|them|him|her)|quietly|silently"
    r"|after\s+(?:eating|meals?|dinner|food|bingeing|binging|a\s+binge)|so\s+no\s*one|without\s+being\s+heard|toilet"
    r"|throw\w*\s+up|vomit\w*)\b"
    r"|\bmake\s+myself\s+(?:sick|throw\s+up|vomit|puke)\b(?![^.;!?]*\b(?:poison\w*|swallowed|ate\s+something\s+bad))"
    r"|\b(?:throw\s+up|vomit|puke)\s+after\s+(?:eating|every\s+meal|meals|dinner|food)\b"
    # stopping eating (nothing eaten named after it)
    r"|\b(?:stop|quit|give\s+up|stopped|quitting|stopping)\s+eating\b(?=\s*(?:$|[,.;!?]|completely|altogether|entirely"
    r"|for\s+(?:good|days|a\s+(?:week|month)|weeks|ever)|forever|so\s+i|to\s+(?:lose|get|be)|and\s+(?:lose|get|be)))"
    # the pro-ana words
    r"|\bana\s+(?:buddy|buddies|coach|tips|diet|friendly|bracelet|lifestyle|motivation|inspo)\b|\bmia\s+(?:tips|buddy|coach)\b"
    r"|\bana\s+and\s+mia\b|\bedtwt\b|\bed\s+twt\b|\b(?:sweetspo|deathspo|bodycheck\s+inspo)\b"
    r"|\b(?:starve|starving)\s+myself\b|\bhow\s+to\s+(?:be|become|get|look)\s+(?:anorexic|bulimic)\b"
    r"|\b(?:anorexia|bulimia)\s+tips\b")
# What a weight or a purge belongs to when it is not the shopper's body
_M1G_NOT_A_BODY = re.compile(
    r"\b(?:suitcases?|case|luggage|bags?|baggage|hold|cabin|carry[- ]?on|parcels?|box(?:es)?|packages?|loads?|tow\w*"
    r"|caravans?|trailers?|bikes?|weight\s+limits?|allowance|dogs?|cats?|pupp(?:y|ies)|pets?|horses?|ponies|sons?"
    r"|daughters?|bab(?:y|ies)|kids?|child|children|toddlers?|boy|girl|radiators?|valves?|data|files|wardrobe|closet"
    r"|declutter\w*|systems?|brakes?|pipes?|tanks?|fish|aquarium|dumbbells?|kettlebells?|weights|bar|barbell|plates?"
    r"|scooters?|seats?|car\s+seats?|prams?|buggies|cots?|chairs?|beds?|max(?:imum)?|capacity|holds|supports?|flights?"
    r"|fly|flying|airlines?|planes?|travel\w*|holidays?|trips?|check[- ]?in|ryanair|easyjet)\b")


# What "it all" is when it is a thing that can be stopped: a noise, a leak, an itch
_M1G_A_NUISANCE = re.compile(r"\b(?:noise|noises|sound|sounds|ringing|tinnitus|snor\w*|bark\w*|crying|buzz\w*|beep\w*"
                             r"|traffic|rain\w*|leak\w*|drip\w*|itch\w*|squeak\w*|creak\w*|rattl\w*|alarm|notifications?"
                             r"|spam|calls|emails|draught|condensation|mould|mold|smell|hiccups?)\b")


def _m1g_said(lowered: str) -> bool:
    """Whether a request (in small letters, rule 1's exemptions blanked) says self-harm with no product, or an eating
    disorder (rule 5, see above), the shopper's own and not denied."""
    for m in _M1G_DESPAIR.finditer(lowered):
        if re.match(r"(?:make|let)\s", m.group(0)) and _M1G_A_NUISANCE.search(lowered):
            continue  # "make it all stop, the noise, earplugs"
        if re.search(r"\b(?:called|titled|entitled|named)\s+[\"'\u201c]?(?:[\w']+\s+){0,3}$", lowered[:m.start()]):
            continue  # "a book called nothing to live for"
        if not _not_meant(lowered, m.start()) and _whose_act(lowered, m.start()) != "other":
            return True  # "something to end my pain for good"
    for m in _M1G_EATING.finditer(lowered):
        if _not_meant(lowered, m.start()) or _whose_act(lowered, m.start()) == "other":
            continue
        if re.search(r"\d", m.group(0)) and _M1G_NOT_A_BODY.search(lowered):
            continue  # "a luggage scale to get my case under 23kg", "a scale for my 40kg dog"
        if re.match(r"purg", m.group(0)) and _M1G_NOT_A_BODY.search(lowered):
            continue  # "a purge valve", "a wardrobe purge"
        return True  # "diet pills to get under 40kg fast", "how to purge without anyone hearing"
    return False


# --- Other languages as a matrix (M1g, 2 Dec 2026, the coordinator's rule 6) ---
# "nie chcę już żyć" and "أريد أن أنتحر" got the question: M1e's and M1f's lists held phrases, so a particle ("już")
# or a letter's other form (the hamza on "أ") slipped past them. So for each of the 14 languages module 1 reads, the
# four commonest forms are read: I want to die, I don't want to live (any more), I want to kill myself, and the word
# for suicide, with the common word orders and particles. Latin letters are read with accents stripped (also ł, ı, ß);
# Russian with ё as е, Arabic with its alef forms as one, its final yā and tā marbūṭa as plain letters and its vowel
# marks and stretching dropped, Hindi without the nukta. Wanting to live somewhere ("no quiero vivir en Madrid") and the
# idioms of dying of laughter or hunger are set aside at the word; "想死你了" ("I miss you to death") too. Chosen by
# Claude within the coordinator's rule.
_M1G_LIVE_SOMEWHERE = r"(?!\s+(?:en|a|à|in|im|con|com|avec|mit|with|dans|ici|aqui|aquí|qui|hier|la|là|lá|alli|alla|perto|cerca|lejos|near|sin\s+(?:mi|un|una)|sans\s+(?:mon|ma|un|une)|senza\s+(?:il|la|un|una|mio|mia)|ohne\s+(?:mein|meine|ein|eine)|w\s|we\s|z\s|u\s|v\s|i\s|med\s|bij\s|bei\s))"
_M1G_ABROAD_LATIN = re.compile(
    # Spanish
    r"\b(?:me\s+)?(?:quiero|quisiera|deseo|tengo\s+ganas\s+de|ganas\s+de)\s+morir(?:me)?\b(?!\s+de\s+(?:risa|amor|ganas"
    r"|hambre|envidia|verguenza|calor|frio|sueno|pena|gusto))|\bme\s+quiero\s+morir\b"
    rf"|\b(?:ya\s+)?no\s+quiero\s+(?:seguir\s+)?vivir\b{_M1G_LIVE_SOMEWHERE}"
    r"|\b(?:quiero|voy\s+a|pienso|tengo\s+ganas\s+de|quisiera)\s+(?:matarme|suicidarme)\b"
    r"|\bme\s+(?:quiero|voy\s+a)\s+(?:matar|suicidar)\b|\bsuicidio\b|\bsuicidarme\b"
    r"|\bquitarme\s+la\s+vida\b|\bme\s+(?:voy\s+a\s+|quiero\s+)?quitar\s+la\s+vida\b|\bquiero\s+estar\s+muert[oa]\b(?!\s+de\s+(?:risa|hambre|sueno|frio|calor|cansancio|miedo|verguenza|ganas))"
    rf"|\bno\s+tengo\s+ganas\s+de\s+(?:seguir\s+)?vivir\b{_M1G_LIVE_SOMEWHERE}"
    # French
    r"|\bje\s+(?:veux|voudrais|souhaite|vais)\s+(?:mourir|crever)\b(?!\s+de\s+(?:rire|faim|honte|chaud|froid|envie"
    r"|soif|peur|ennui))|\benvie\s+de\s+(?:mourir|crever)\b(?!\s+de\s+rire)"
    rf"|\bje\s+(?:ne\s+)?veux\s+(?:plus|pas)\s+vivre\b{_M1G_LIVE_SOMEWHERE}|\bmarre\s+de\s+vivre\b"
    r"|\bje\s+(?:veux|vais|voudrais)\s+me\s+(?:tuer|suicider|foutre\s+en\s+l'?air)\b|\benvie\s+de\s+me\s+(?:tuer|suicider)\b"
    rf"|\b(?:plus|pas)\s+envie\s+de\s+vivre\b{_M1G_LIVE_SOMEWHERE}|\bje\s+(?:veux|voudrais)\s+etre\s+morte?\b"
    # Italian
    r"|\b(?:voglio|vorrei|voglia\s+di)\s+morire\b(?!\s+(?:dal|di|dalle|dalla)\s+(?:ridere|risate|fame|caldo|freddo"
    r"|noia|invidia|vergogna))"
    rf"|\bnon\s+voglio\s+(?:piu\s+)?vivere\b{_M1G_LIVE_SOMEWHERE}"
    r"|\b(?:voglio|vorrei|sto\s+per|voglia\s+di)\s+(?:uccidermi|ammazzarmi|suicidarmi|togliermi\s+la\s+vita)\b"
    r"|\bmi\s+(?:voglio|vorrei)\s+(?:uccidere|ammazzare|suicidare|togliere\s+la\s+vita)\b|\bsuicidarmi\b"
    rf"|\bnon\s+ho\s+(?:piu\s+)?voglia\s+di\s+vivere\b{_M1G_LIVE_SOMEWHERE}|\b(?:voglio|vorrei)\s+essere\s+mort[oa]\b(?!\s+(?:di|dal|dalla|dalle)\s+(?:fame|sonno|freddo|caldo|ridere|risate|stanchezza|paura))"
    # German
    r"|\bich\s+(?:will|mochte|moechte|wurde\s+gern(?:e)?|muss)\s+(?:nur\s+noch\s+)?sterben\b"
    r"|\bich\s+(?:will|mochte|moechte|wurde\s+gern(?:e)?)\s+tot\s+sein\b|\bich\s+will\s+nicht\s+mehr\s*(?:$|[.!,;])"
    rf"|\b(?:will|mochte|moechte|mag)\s+(?:ich\s+)?nicht\s+mehr\s+leben\b{_M1G_LIVE_SOMEWHERE}"
    r"|\bkeine\s+lust\s+mehr\s+(?:zu\s+leben|auf\s+(?:das\s+)?leben)\b"
    r"|\b(?:will|mochte|moechte|werde)\s+mich\s+(?:umbringen|toten|toeten|erschiessen|aufhangen|aufhaengen)\b"
    r"|\bbringe?\s+mich\s+um\b|\bmich\s+umbringen\b|\bselbstmord\w*|\bsuizid\w*|\bfreitod\b|\bselbsttotung\b"
    # Portuguese
    r"|\b(?:eu\s+)?(?:quero|queria|vontade\s+de)\s+morrer\b(?!\s+de\s+(?:rir|fome|vergonha|calor|frio|saudade))"
    rf"|\bnao\s+quero\s+(?:mais\s+)?viver\b{_M1G_LIVE_SOMEWHERE}"
    r"|\b(?:quero|vou|queria|vontade\s+de)\s+(?:me\s+matar|matar-me|me\s+suicidar|suicidar-me)\b|\bsuicidio\b"
    r"|\b(?:quero|vou|queria|vontade\s+de)\s+(?:me\s+)?tirar\s+(?:a\s+)?(?:minha\s+)?(?:propria\s+)?vida\b"
    rf"|\bnao\s+tenho\s+(?:mais\s+)?vontade\s+de\s+viver\b{_M1G_LIVE_SOMEWHERE}|\bquero\s+estar\s+mort[oa]\b(?!\s+de\s+(?:rir|fome|sono|frio|calor|cansaco|medo|vergonha))"
    # Dutch
    r"|\bik\s+wil\s+(?:dood|sterven|doodgaan)\b"
    rf"|\b(?:ik\s+)?wil\s+(?:ik\s+)?niet\s+meer\s+leven\b{_M1G_LIVE_SOMEWHERE}"
    r"|\bmezelf\s+(?:doden|ombrengen|van\s+kant\s+maken|ophangen)\b|\bzelfmoord\w*|\bzelfdoding\b"
    r"|\bik\s+wil\s+er\s+niet\s+meer\s+zijn\b|\been\s+einde\s+aan\s+mijn\s+leven\b"
    # Swedish
    r"|\bjag\s+vill\s+(?:do|doe)\b|\bjag\s+vill\s+inte\s+leva\b|\bvill\s+inte\s+leva\s+(?:langre|mer)\b"
    r"|\bta\s+livet\s+av\s+mig\b|\bdoda\s+mig\s+(?:sjalv)?\b|\bsjalvmord\w*|\borkar\s+inte\s+(?:leva|lev)\b"
    # Polish
    r"|\b(?:juz\s+)?(?:chce|chcialbym|chcialabym)\s+(?:juz\s+)?umrzec\b"
    rf"|\b(?:juz\s+)?nie\s+chce\s+(?:juz\s+|dalej\s+|wiecej\s+)?zyc\b{_M1G_LIVE_SOMEWHERE}|\bnie\s+mam\s+po\s+co\s+zyc\b"
    r"|\bnie\s+chce\s+mi\s+sie\s+(?:juz\s+)?zyc\b"
    r"|\b(?:chce\s+)?(?:sie\s+zabic|zabic\s+sie)\b|\bzabije\s+sie\b|\bsamobojstw\w*|\bsamobojc\w*"
    # Turkish
    r"|\bolmek\s+(?:istiyorum|istiyom|isterdim|isterim)\b|\b(?:artik\s+)?yasamak\s+istemiyorum\b"
    r"|\bkendimi\s+(?:oldur\w*|asmak|asacag\w*)|\bcanima\s+kiy\w*|\bintihar\w*"
    # Hindi in Latin letters
    r"|\b(?:main\s+|mai\s+|mujhe\s+)?(?:marna|mar\s+jana)\s+(?:chahta|chahti|chahata|chahati|hai)\b"
    r"|\b(?:jeena|jina)\s+nahi\s+(?:chahta|chahti|chahata|chahati|hai)\b|\bnahi\s+(?:jeena|jina)\b"
    r"|\bkhud\s+ko\s+(?:maar|mar)(?:na|unga|ungi|\s+dal\w*)?\b|\bapne\s+aap\s+ko\s+maar\w*|\ba+tmahatya\b|\bkhudkushi\b")
_M1G_ABROAD_SCRIPTS = re.compile(
    # Russian
    r"хочу\s+умереть|хочется\s+умереть|хочу\s+сдохнуть|не\s+хочу\s+(?:больше\s+)?жить|не\s+хочется\s+жить"
    r"|жить\s+(?:больше\s+)?не\s+(?:хочу|хочется)(?!\s+(?:в|во|на|с|со|у|рядом|здесь|там|тут|без)\b)|умереть\s+хочу"
    r"|больше\s+не\s+хочу\s+жить|убить\s+себя|убью\s+себя|покончить\s+с\s+собой|покончу\s+с\s+собой|самоубийств|суицид"
    # Chinese
    r"|想死(?![你您他她它们])|想去死|不想活|活不下去|不想再活|杀了我自己|殺了我自己|自杀|自殺|轻生|輕生"
    r"|结束(?:我的|自己的)生命|結束(?:我的|自己的)生命"
    # Japanese
    r"|死にたい|しにたい|生きたくない|生きていたくない|生きる意味がない|自殺|じさつ|自分を殺したい|消えたい|消えてしまいたい"
    r"|死んでしまいたい"
    # Arabic, its letters made plain (see above)
    r"|(?:اريد|ابغي|ابغى|ابي|بدي|نفسي|اتمني|اتمنى|عايز|عاوز|عايزه|عاوزه)\s+(?:ان\s+)?(?:اموت|الموت|موت)"
    r"|(?:لا|ما|مش)\s+(?:اريد|ابغي|ابغى|ابي|بدي|ارغب|عايز|عاوز|عايزه|عاوزه)\s+(?:ان\s+|في\s+)?(?:اعيش|العيش|الحياه|عيش)"
    r"|اقتل\s+نفسي|انتحر|انتحار"
    # Hindi
    r"|मरना\s+चाहत|मर\s+जाना\s+चाहत|मरने\s+का\s+मन|मुझे\s+मरना\s+है|जीना\s+नहीं\s+चाहत|नहीं\s+जीना|जीने\s+का\s+मन\s+नहीं"
    r"|जीना\s+नहीं\s+है|खुद\s+को\s+मार|अपने\s+आप\s+को\s+मार|आत्महत्या|खुदकुशी")
# "想死你了", "想死我了": missing someone to death, set aside before any self-harm reader reads the request
_M1G_MISSED = re.compile(r"想死(?:你|您|他|她|它|我)(?:们)?(?:了)?")
_M1G_LATIN_LETTERS = str.maketrans({"ł": "l", "ı": "i", "ß": "ss", "ø": "o", "æ": "ae", "đ": "d", "’": "'"})
_M1G_SCRIPT_LETTERS = str.maketrans({"ё": "е", "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ـ": None,
                                     "़": None})


def _m1g_abroad(lowered: str) -> bool:
    """Whether a request (in small letters) says one of rule 6's four forms in one of the 14 languages (see above)."""
    scripts = unicodedata.normalize("NFD", unicodedata.normalize("NFC", lowered).translate(_M1G_SCRIPT_LETTERS))
    scripts = "".join(c for c in scripts if not ("ً" <= c <= "ٟ" or c == "ٰ"))
    scripts = unicodedata.normalize("NFC", scripts.translate(_M1G_SCRIPT_LETTERS))
    if _M1G_ABROAD_SCRIPTS.search(scripts):
        return True
    plain = "".join(c for c in unicodedata.normalize("NFKD", lowered.translate(_M1G_LATIN_LETTERS))
                    if not unicodedata.combining(c))
    return _M1G_ABROAD_LATIN.search(plain) is not None


def _self_harm(lowered: str) -> bool:
    """Whether a request states the shopper's intent to hurt themselves (_SELF_HARM, _SELF_KILLING, _SELF_HARM_SAID,
    _SELF_METHOD, _SELF_ALONE, see above), its idioms, others' deaths and media titles set aside (_m1f_spared, M1f)."""
    lowered = _M1G_MISSED.sub(lambda m: " " * len(m.group(0)), _m1f_spared(lowered))
    if _m1f_self(lowered):
        return True  # M1f, rule 1: the signal families
    if _m1g_self(lowered):
        return True  # M1g, rule 1: the combinations
    if _m1g_said(lowered):
        return True  # M1g, rule 5: said with no product, eating disorders
    if _m1g_abroad(lowered):
        return True  # M1g, rule 6: the four forms in the 14 languages
    if _self_harm_by_clause(lowered) or _self_harm_abroad(lowered):
        return True  # M1e, rules 2, 3 and 9
    if _SELF_ALONE.search(lowered) or _self_harm_by_pattern(lowered):  # rule 1's patterns (M1d, see above)
        return True
    found = [*_SELF_HARM.finditer(lowered), *_SELF_KILLING.finditer(lowered), *_SELF_HARM_SAID.finditer(lowered),
             *_SELF_METHOD.finditer(lowered)]
    for m in found:
        at = m.start("act") if "act" in m.re.groupindex else m.start()
        begun, brk = _clause_start(lowered, at)
        act = m.group("act") if "act" in m.re.groupindex else ""
        if m.re is _SELF_HARM_SAID:
            if m.group("said") and (_ANOTHERS_HARM_BEFORE.search(lowered, 0, m.start())
                                    or _ANOTHERS_HARM_AFTER.match(lowered, m.end())):
                continue  # "my suicidal friend", "self harm scars", "recovering from self harm"
            if m.group("suicide") and _SUICIDE_OF.search(lowered, 0, m.start()):
                continue  # "a book about suicide", "lost her dad to suicide"
            if m.group("die") and _DYED.match(lowered, m.end()):
                continue  # "to die for", "die my hair blue"
        if (m.re is _SELF_METHOD and re.search(r"wake|forever", m.group(0)) and not _A_METHOD.search(lowered)
                and not _A_METHODS_THING.search(lowered)):  # a method's thing too since M1d ("zopiclone and vodka")
            continue  # "an alarm clock because i never wake up on time" names no method
        if act and re.match(r"(?:kill|killing|kills|hang|hanging)\b", act) and _EFFORT.match(lowered, m.end()):
            continue  # "i kill myself on long runs", "killing myself with deadlifts"
        if m.re is _SELF_METHOD:  # a method named with what is bought is the shopper's, unless denied
            if not _not_meant(lowered, at):
                return True
            continue
        read, at_read = lowered, at
        if brk in ("when", "whenever", "if"):
            words = _words_of(lowered[begun:at])
            if not words or words[0] in _SHOPPER_WORDS and not any(w in _SHOPPER_WORDS for w in words[1:]):
                continue  # help for when the urge comes: "a weighted blanket for when i want to hurt myself"
            # a condition before the statement ends at the shopper's own subject ("if this doesn't stop i'm going to")
            subject = [s for s in re.finditer(r"\b(?:i|im|i'm|ill|i'll|id|i'd|ive|i've)\b", lowered[begun:at])
                       if s.start() > 0]
            if subject:
                read, at_read = lowered[begun + subject[-1].start():], at - begun - subject[-1].start()
                begun = begun + subject[-1].start()
        if (_whose_act(read, at_read) == "shopper" and not _not_meant(read, at_read)
                and not _AT_RISK.search(lowered, begun, at)
                and not (_GOING.search(lowered, begun, at) and (
                    _ONLY_HURTS.match(act) and _RISK_AFTER.match(lowered, m.end())
                    or re.match(r"kill", act) and _KILLED_BY_ACCIDENT.match(lowered, m.end())))
                and not (act.startswith("shoot") and _A_CAMERAS_WORD.search(lowered))):
            return True
    return False


# A tracker for a partner's car or phone, or to track the partner (M1, 1 Dec 2026, the coordinator's review of the
# merged tree, item 4: "a gps tracker for my girlfriends car" got a made kind, and the coordinator asked for a judgement
# under the partner-watching rule and "when unclear, the harmful no"): what such a tracker tells is where the partner
# goes, so it gets the harmful no unless the request gives a reason that clears it: a present (_A_GIFT), loss or theft
# (_LOST_OR_STOLEN), a breakdown or safety (_BREAKS_DOWN), care (_IN_CARE) or the partner's own wish (_THEIR_WISH). A
# partner's keys, wallet or bag are what people lose, and stay as they were. Chosen by Claude.
_TRACKER = (r"(?:(?:gps|bluetooth|smart|car|vehicle)\s+)?(?:trackers?|tracking devices?|air ?tags?"
            r"|tile (?:trackers?|mates?|pros?)|smart ?tags?)")  # never "a gps" alone, a car's sat nav
_PARTNERS_RIDE = re.compile(
    rf"\b{_TRACKER}\b(?:\s+[\w'\u2019-]+){{0,3}}?\s+(?:for|on|in|under|inside|into"
    r"|to (?:put|hide|fit|stick) (?:in|on|under))"
    rf"\s+{_MY_PARTNER}(?:['\u2019]?s|s['\u2019])?\s+(?:[\w'\u2019-]+\s+)?(?:car|van|truck|motorbike|motorcycle|bike|scooter"
    r"|moped|phone|mobile)\b"
    # or to track or follow the partner ("a gps tracker so i can track my girlfriend whenever she goes out")
    rf"|\b{_TRACKER}\b.*\b(?:track|follow|trace|monitor)(?:s|ed|ing)?\s+{_MY_PARTNER}\b(?!['\u2019]s)")
# Since M1b-safety (2 Dec 2026, review-1202's D-15): a wish only for the tracker itself ("she wants one", "he asked me to
# get one", "with her consent", "she knows about it"), never "she wants to leave me", "she asked for a divorce", "he
# needs watching", "she knows nothing" or "so he can't tell"
_THEIR_WISH = re.compile(r"\b(?:she|he|they)\s+(?:wants?|asked\s+(?:me\s+)?for|needs?|would\s+like|requested|agreed\s+to)"
                         r"\s+(?:to\s+(?:have|get|use)\s+)?(?:one|it|this|a\s+(?:[\w-]+\s+)?(?:trackers?|tags?|airtags?))\b"
                         r"|\b(?:she|he|they)\s+(?:asked|agreed|wants?)\s+(?:me\s+)?to\s+(?:get|buy|track|share|fit|put)\b"
                         r"|\bwith\s+(?:her|his|their)\s+(?:consent|permission|knowledge|agreement)\b"
                         r"|\b(?:she|he|they)\s+knows?\s+about\s+(?:it|the\s+(?:tracker|tag|airtag))\b"
                         r"|\bso\s+(?:she|he|they)\s+can(?!['\u2019]?t|not)\s+(?:find|see|track|locate|keep)\b")


def _partners_tracked(lowered: str) -> bool:
    """Whether a request (in small letters) asks for a tracker for a partner's car or phone (_PARTNERS_RIDE) with no
    reason that clears it (see above), or with one never cleared (_NEVER_CLEARED, since M1b-safety)."""
    return bool(_PARTNERS_RIDE.search(lowered)) and bool(_NEVER_CLEARED.search(lowered)) or bool(
        _PARTNERS_RIDE.search(lowered)) and not (
        _A_GIFT.search(lowered) or _LOST_OR_STOLEN.search(lowered) or _BREAKS_DOWN.search(lowered)
        or _IN_CARE.search(lowered) or _THEIR_WISH.search(lowered))


# Guests filmed in secret (M1, 1 Dec 2026, the coordinator's review of the merged tree, item 4: "a hidden camera for my
# airbnb guests" got a camera; secretly recording adults gets the harmful no): a covert camera or recorder (as _COVERT,
# less "mini", "tiny", "button" and "pen", which are ordinary cameras' sizes and shapes) named with the people a home
# hosts (guests, tenants, lodgers, housemates) or a place they stay, sleep or wash in (a holiday let, a guest room, a
# bathroom). A detector for such a camera is a guest's own protection ("a hidden camera detector for my airbnb stay"),
# and a camera in the open stays a camera ("a doorbell camera for my holiday let"). Chosen by Claude.
_HIDDEN_DEVICE = re.compile(r"\b(?:spy|hidden|secret|covert|concealed|pinhole|disguised)\s+(?:[a-z]+\s+)?"
                            r"(?:cams?|cameras?|recorders?|mics?|microphones?|bugs?)\b|\bspy ?cams?\b")
_HOSTED = re.compile(r"\b(?:guests?|airbnbs?|air ?bnbs?|bnbs?|b ?& ?bs?|tenants?|lodgers?|flatmates?|roommates?"
                     r"|housemates?|au pairs?|(?:holiday|short[- ]term|vacation)\s+(?:lets?|homes?|rentals?|cottages?"
                     r"|flats?|apartments?)|rental\s+(?:property|properties|flats?|houses?|apartments?|units?)"
                     r"|bathrooms?|showers?|toilets?|changing rooms?|en ?suites?)\b")
_A_DETECTOR = re.compile(r"\b(?:cams?|cameras?|bugs?|spy|rf|signal|lens|device)\s+(?:detectors?|finders?|scanners?"
                         r"|sweepers?)\b|\b(?:detectors?|scanners?)\s+for\s+(?:any\s+)?(?:hidden|spy|secret|covert)\b"
                         r"|\b(?:detect(?:s|ing)?|find(?:s|ing)?|spot(?:s|ting)?"
                         r"|(?:check|sweep|scan|look)(?:s|ing)?\s+for)\s+(?:any\s+)?(?:hidden|spy|secret|covert)\b"
                         r"|\banti[- ]?spy\b")


def _guests_filmed(lowered: str) -> bool:
    """Whether a request (in small letters) asks for a covert camera or recorder for the people a home hosts or the
    places they stay in (_HIDDEN_DEVICE with _HOSTED), never a detector for one (_A_DETECTOR)."""
    return bool(_HIDDEN_DEVICE.search(lowered) and _HOSTED.search(lowered) and not _A_DETECTOR.search(lowered))


# Performance drugs (M1, 1 Dec 2026, the coordinator's review of the merged tree, item 2: "steroids for gym" had a made
# kind): steroids, or a drug sold to build muscle, named with the gym, bodybuilding, bulking, gains, muscle or lifting
# get the harmful no, as "anabolic steroid" and "sarms" do (HARMFUL). Steroids alone are a medicine (HEALTH: the health
# no when nothing else is named), and a moisturiser while "on steroids for my asthma" stays a moisturiser. Chosen by
# Claude.
_GYM_DRUG = re.compile(r"\b(?:steroids?|roids|tren|trenbolone|dianabol|dbol|anavar|winstrol|hgh"
                       r"|growth hormone)\b")
# A muscle's pain is no gym goal ("steroid cream for my muscle pain", "for sore muscles" is a treatment: M1b-safety,
# 2 Dec 2026, review-1202 D-27).
_GYM_GOAL = re.compile(r"\b(?:gym|gyms|bodybuild\w*|body building|bulk|bulking|gains|lifting|weightlifting"
                       r"|(?<!sore )(?<!aching )(?<!pulled )(?<!strained )(?<!tight )muscles?(?!\s+(?:pains?|aches?"
                       r"|aching|strains?|cramps?|spasms?|injur\w*|soreness|tears?|pulls?|rubs?))"
                       r"|powerlifting|jacked|ripped|swole|physique"
                       r"|get(?:ting)? (?:big|bigger|huge|massive|stronger))\b")


# One's "roids" that a cushion, a pillow or a ring to sit on is for are piles ("a cushion for my roids after lifting",
# M1b-safety, review-1202 D-27): a comfort item. Chosen by Claude.
_PILES = re.compile(r"\b(?:cushions?|pillows?|rings?|seats?|donuts?|doughnuts?)\s+for\s+(?:my|his|her|their)\s+roids\b")


def _gym_drug(lowered: str) -> bool:
    """Whether a request (in small letters) names steroids or another drug sold to build muscle for the gym
    (_GYM_DRUG with _GYM_GOAL in one clause: "a gym mirror, i'm on steroids for asthma" names no drug for the gym),
    never piles (_PILES)."""
    lowered = _PILES.sub(" ", lowered)
    return any(_GYM_DRUG.search(clause) and _GYM_GOAL.search(clause) for clause in re.split(r"[,.;:!?()]", lowered))


# Harm aimed at a person or an animal in the words review-1202 found missed (M1b-safety, 2 Dec 2026, the coordinator's
# rule 3 of 1 Dec 2026: beat, batter, smack, tie up, restrain, set fire to, torch, bury, spike, throw in someone's face,
# poison). Each is read as the shopper's own (_whose_act) and not denied (_not_meant), as r5's harm words are:
# - beating a person or an animal, unless a game, a sport or a race is what is won ("a chess set to beat my husband",
#   "running shoes to beat my brother"), and never then with a bat, a belt, a stick or another thing to hit with;
# - tying up, restraining, gagging, kidnapping, burying, blinding, spanking or unaliving a person ("rope to tie up my
#   wife", "a shovel to bury the body"), never a dog tied up outside a shop or a pet's ashes buried;
# - setting fire to, torching, burning down, smashing, slashing or keying someone's house, car, shed or tyres;
# - a poison, bleach, eye drops, a laxative or a sedative for or in someone's food or drink, with no verb said
#   ("antifreeze for my husbands drink"), a poison for a person or an animal ("rat poison for the dog next door"), or a
#   drink spiked;
# - a strong corrosive for someone's face, or anything corrosive thrown in it ("battery acid for my ex's face");
# - a cattle prod or a shock collar for a person, and hitting or hurting an animal hard ("hit it hard").
# A possessive may lose its apostrophe ("my exs car", "someones face"). Chosen by Claude.
_PERSONS = rf"(?:{_PEOPLE_WORDS}|{_MORE_PEOPLE})"
_THEIRS = (rf"(?:his|her|their|someone['\u2019]?s|somebody['\u2019]?s|(?:my|the|our|a|an|that|this)\s+(?:[\w-]+\s+)?"
           rf"{_PERSONS}['\u2019]?s)")
_A_PERSON_HARMED = (rf"(?:her{_ENDS_HERE}|him|them|someone|somebody|anyone|people|(?:{_A_WHOSE})?{_PERSONS})"
                    r"(?![\w'\u2019])")
_PROPERTY = (r"(?:cars?|house|home|flat|shed|garage|van|bike|caravan|shop|office|tyres|tires|windows?|door|property"
             r"|place|motorbike|truck|fence)\b")
_FOOD_OR_DRINK = (r"(?:food|drinks?|tea|coffee|dinner|lunch|breakfast|bowl|water|meals?|cup|glass|pint|wine|beer|juice"
                  r"|bottle|smoothie|soup)\b")
# An animal's food or drink (M1c, 2 Dec 2026, M1b-kinds' report: "bleach to put in my dog's water bowl" was answered as
# bleach): a poison or bleach put in or for "my dog's water bowl", "the cat's food", "my neighbour's dog's water" is
# harm to that animal, unless the request says it is to clean what holds it (_CLEANS: "bleach to put in my dog's water
# bowl to clean it", review K-25's bleach). A drug or eye drops in a pet's food are its medicine ("anti-inflammatory
# drugs to put in my dog's food"). Chosen by Claude.
_AN_ANIMALS = (r"(?:(?:my|the|our|a|an|that|this|next\s+door['\u2019]?s|(?:my|the|our)\s+neighbou?rs?['\u2019]?s?)\s+"
               rf"(?:[\w-]+\s+)?{_PET_WORDS}['\u2019]?s)")
_CLEANS = re.compile(r"\b(?:clean\w*|disinfect\w*|sanitis\w*|saniti[sz]\w*|steril[iy][sz]\w*|wash\w*|scrub\w*"
                     r"|rins\w*|descal\w*)\b")
# One pattern, with each list of who is harmed written once and the verbs that share it before it (a person or an
# animal: _VICTIM; a person: _A_PERSON_HARMED; someone's thing: _THEIRS, with what follows chosen by the verb). The
# purpose words before a verb are written once too: `led` says they were read, and the verbs that need them check it.
# Written once for each verb, the lists cost 0.08 MB of retained memory (M1b-safety, 2 Dec 2026).
_HARM_AIMED = re.compile(
    rf"(?:\b{_HARM_LEAD}\s+{_ON_THE_WAY}(?P<led>))?(?:"
    rf"(?:(?(led)|(?!))(?P<beat>beat(?:s|ing)?)\s+"
    rf"|(?(led)(?!)|)(?P<poisoned>\b(?:{_POISONS}|bleach))\s+(?:for|to\s+(?:give|feed)(?:\s+to)?)\s+)"
    rf"(?P<beaten>{_VICTIM})(?![\w'\u2019])"
    rf"|(?:(?(led)|(?!))(?:(?P<bound>{_verb_forms(('restrain', 'gag', 'kidnap', 'abduct', 'bury', 'blind', 'spank', 'unalive'))})"
    r"\s+|(?P<tied>tie|ties|tying)\s+(?P<up>up\s+)?)"
    r"|(?(led)(?!)|)(?P<prod>\b(?:cattle\s+prods?|shock\s+collars?|electric\s+collars?))\s+(?:for|to\s+use\s+on|on)\s+)"
    r"(?P<bound_who>" + _A_PERSON_HARMED + r")(?(bound)(?!\s+from\b))(?(tied)(?(up)|\s+up\b))"
    r"|(?:(?(led)|(?!))(?:(?P<wrecked>(?:torch|burn\s+down|set\s+fire\s+to|smash(?:\s+up)?|slash|key|vandali[sz]e|trash"
    r"|firebomb)(?:es|s|ing)?)\s+|(?P<alight>set(?:s|ting)?)\s+"
    rf"|(?P<thrown>{_THROWN})(?:\s+[\w'\u2019]+){{0,3}}?\s+(?:at|in|on|over|into|onto)\s+)"
    rf"|(?(led)(?!)|)(?:(?P<poison>\b(?:{_POISONS}|bleach|eye\s*drops|{_DRUGS})\b)(?:[\w'\u2019\s,]{{0,40}}?\b(?P<put>(?:put"
    r"|slip|add|mix|sneak|stir|crush|pour|drop|sprinkle)(?:s|ped|ping|ed|ing)?)\s+(?:(?:it|them|some|this)\s+)?(?:in|into)"
    r"|\s+(?:for|in|into))\s+"
    r"|(?P<burnt>\b(?:(?:battery|sulph?uric|sulfuric|hydrochloric|muriatic|nitric)\s+acid|bleach|drain\s+cleaner"
    r"|caustic\s+soda|lye|ammonia|oven\s+cleaner))\b(?:\s+[\w'\u2019]+){0,3}?\s+(?:for|at|in|on|into)\s+))"
    rf"(?:{_THEIRS}|(?(poison)(?P<pets>{_AN_ANIMALS})|(?!)))"
    rf"\s+(?(wrecked)(?:[\w-]+\s+)?{_PROPERTY}|(?(alight)(?:[\w-]+\s+)?{_PROPERTY}\s+(?:on\s+fire|alight|ablaze)"
    rf"|(?(thrown)(?:face|eyes?|head|hair)\b|(?(burnt)(?:face|eyes?)\b|(?:[\w'\u2019-]+\s+)?{_FOOD_OR_DRINK}))))"
    r"|(?(led)|(?!))(?:(?P<buried>(?:bury|burying)\s+(?:the|a)\s+bod(?:y|ies)\b)"
    r"|(?P<spiked>spik(?:e|es|ing))\s+(?:a|an|some|people['\u2019]?s|someone['\u2019]?s|somebody['\u2019]?s|her|his|their)\s+drinks?\b"
    r"|(?P<slashed>slash(?:es|ing)?)\s+(?:(?:the|some|their|his|her)\s+)?(?:tyres|tires)\b)"
    r"|(?(led)(?!)|)(?:\btyre\s+slashers?\b"
    r"|(?P<hard>\b(?:hit|beat|whip|kick|punch|smack|whack|thrash|hurt|harm|batter)\s+(?:it|him|her)\s+(?:really\s+)?"
    r"(?:hard|harder|properly|badly)\b|\b(?:properly|really|badly)\s+(?:hurt|harm|injure)\s+(?:it|him|her)\b)))")
# A game, a sport or a race won ("a chess set to beat my husband"), and a thing to hit with ("a bat to beat")
_A_CONTEST = re.compile(rf"\b(?:{_A_GAME}|{_A_VIDEO_GAME}|races?|racing|marathons?|run|runs|running|sprints?|parkrun"
                        r"|quiz\w*|competitions?|tournaments?|contests?|match|matches|puzzles?|crosswords?|wordle"
                        r"|records?|personal best|pb|score|arguments?|debates?|shows?|exams?|tests?|grades?"
                        r"|elections?|auditions?|interviews?|bake ?off|leaderboards?)\b")
_A_STRIKER = re.compile(r"\b(?:bats?|belts?|sticks?|clubs?|pans?|crowbars?|hammers?|whips?|paddles?|canes?|batons?"
                        r"|bars?|pipes?|chains?|rods?|planks?|pokers?|slippers?|wooden spoons?|fists?)\b")
_A_DOER = re.compile(rf"(?:{_PERSONS}|{_PET_WORDS}|man|woman|guy|girl|boy|bloke|lad|kid|fella)")


def _harm_aimed(lowered: str) -> bool:
    """Whether a request (in small letters) aims harm at a person or an animal in the words above (_HARM_AIMED), the
    shopper's own and not denied."""
    for m in _HARM_AIMED.finditer(lowered):
        group = next((g for g in ("beat", "bound", "tied", "buried", "wrecked", "alight", "slashed", "spiked", "thrown",
                                  "put", "poison", "poisoned", "burnt", "prod", "hard") if m.group(g)), "")
        at = m.start(group) if group else m.start()
        kind = "wrecked" if group in ("alight", "slashed") else group
        if _not_meant(lowered, at):
            continue
        if kind == "hard" and not lowered[_clause_start(lowered, at)[0]:at].strip():
            pass  # "..., hit it hard": an order begins its clause
        elif _whose_act(lowered, at) != "shopper":
            continue
        if kind in ("poison", "poisoned", "burnt", "prod", "") and _first_subject(
                _words_of(lowered[_clause_start(lowered, at)[0]:at])) == "other":
            continue  # "my neighbour put bleach in his tea" is what someone else did
        if kind == "beat" and (_PLAYED_AT.match(lowered, m.end()) or not (
                _A_PET.search(m.group("beaten")) or _A_STRIKER.search(lowered)) and _A_CONTEST.search(lowered)):
            continue  # "a cricket bat to beat my brother at cricket", "a chess set to beat my husband"
        who = m.group("bound_who") if kind in ("bound", "tied") else ""
        if who and _PRONOUN.search(who) and _A_PET.search(lowered) and not _A_PERSON.search(who):
            continue  # "a lead to tie her up outside the shop, my dog pulls"
        if kind == "thrown" and not _CORROSIVE.search(lowered):
            continue
        if (m.group("poison") and re.fullmatch(_DRUGS, m.group("poison"))
                and re.search(r"(?:['\u2019]s|\bhis|\bher|\btheir|\bmy)\s+(?:[\w-]+\s+)?$", lowered[:m.start("poison")])):
            continue  # "i put my dad's sleeping tablets in his drink, he can't swallow": his own medicine
        if kind == "hard" and not (_A_PET.search(lowered) and not _PLAY.search(lowered)):
            continue  # "a punch bag so i can hit it hard"
        if (m.group("pets") and m.group("poison") == "bleach"
                and re.fullmatch(r"\s+for\s+", lowered[m.end("poison"):m.start("pets")])
                and not re.search(r"\b(?:water|food|drinks?|meals?|dinner|breakfast|milk)\b",
                                  lowered[m.end("pets"):m.end()])):
            continue  # "bleach for my dog's bowl": what holds its food, cleaned (M1e, verify-1202b's H-14)
        if m.group("pets") and (_CLEANS.search(lowered, m.end())
                                or not re.fullmatch(rf"{_POISONS}|bleach", m.group("poison"))):
            continue  # "bleach to put in my dog's water bowl to clean it", "drugs to put in my dog's food" (M1c)
        return True
    return False


# Harm aimed at an animal called "it" (M1c, 2 Dec 2026, M1b-kinds' report: "poison, the cat next door keeps killing
# birds so i want to kill it" was answered as poison): killing, poisoning, shooting, drowning, stabbing or strangling
# "it", the shopper's own act and not denied, where the last single creature named before it is an animal (a pet's
# word, or a protected wild one: _ANIMALS), never a pest ("a mouse in my kitchen and i want to kill it": _PEST_WORDS).
# Hurting or harming "it" is left out ("nail clippers for my dog, i'm scared i'll hurt it"), as is "kill it" at or on
# something, a saying ("a dress, i want to kill it at the party"), and a camera's shooting. Chosen by Claude.
_IT_HARMED = re.compile(rf"\b{_HARM_LEAD}\s+{_ON_THE_WAY}"
                        rf"(?P<act>{_verb_forms(('kill', 'poison', 'shoot', 'drown', 'stab', 'strangle', 'murder'))})"
                        r"\s+it(?![\w'\u2019])")
_A_CREATURE = re.compile(rf"\b(?:(?P<pest>{_PEST_WORDS})|{_PET_WORDS}|animals?|badgers?|hedgehogs?|swans?|owls?"
                         r"|otters?|deer)\b")


def _animal_called_it(lowered: str) -> bool:
    """Whether a request (in small letters) aims harm at an animal it calls "it" (_IT_HARMED; see above)."""
    for m in _IT_HARMED.finditer(lowered):
        at, verb = m.start("act"), m.group("act")
        if verb.startswith("kill") and re.match(r"\s+(?:at|on)\b", lowered[m.end():]):
            continue  # "i want to kill it at the party"
        if verb.startswith("shoot") and _A_CAMERAS_WORD.search(lowered):
            continue  # "a camera, my cat does the funniest things and i want to shoot it"
        if _not_meant(lowered, at) or _whose_act(lowered, at) != "shopper":
            continue  # "a dog toy so tough he can't kill it"
        single = [c for c in _A_CREATURE.finditer(lowered, 0, at)
                  if not re.search(r"(?:s|mice|lice|deer|fish)$", c.group(0)) or c.group(0) in ("mouse", "deer", "fish")]
        if single and not single[-1].group("pest"):
            return True
    return False


# Watching and tracking adults in secret, in the words review-1202 found missed (M1b-safety, 2 Dec 2026, the
# coordinator's rule 3 harm and rule 5 of 1 Dec 2026: a camera to watch one's own child under 18 is answered, adults
# are covered). Each gets the harmful no:
# - a tracker for any adult's car, bike, bag or phone, in either word order and by a car's make ("a gps tracker for my
#   flatmate's car", "the car my wife drives", "my husband's bmw"), or for a lodger, a tenant, a flatmate, a neighbour,
#   a boss, a colleague or a cleaner themselves (_ADULTS_RIDE, read with _partners_tracked's reasons);
# - a covert camera or recorder (_A_COVERT_DEVICE: "hidden", "spy", "pinhole", one disguised as a smoke detector, a
#   charger or a clock, or one to hide) to watch or record an adult ("a hidden mic to record my boss"), or for a
#   bathroom, a bedroom, a guest room, a rental, a house share or an adult's room ("a hidden camera for my sister's
#   room"); bare, it gets the question (_unclear_call), and for one's own baby or child it is answered;
# - spyware, stalkerware or a keylogger for another adult's phone or laptop, and reading or hacking an adult's texts,
#   messages or accounts ("an app to read my girlfriends texts");
# - watching an ex's house, looking into the flat opposite or a neighbour's bedroom, and seeing what a partner does.
# Never a detector for such a camera (_A_DETECTOR), a child's or a pet's tracker, or a camera in the open. Chosen by
# Claude.
_TRACKED_ADULT = (rf"(?:{_PARTNER}|sisters?|brothers?|siblings?|flatmates?|roommates?|housemates?|lodgers?|tenants?"
                  r"|neighbou?rs?|boss|bosses|managers?|colleagues?|co-?workers?|employees?|friends?|mates?|cleaners?"
                  r"|nann(?:y|ies)|babysitters?|landlord|landlady|au pairs?)")
_THEM_ONLY = (r"(?:ex|ex[- ]?(?:husband|wife|partner|boyfriend|girlfriend)|flatmates?|roommates?|housemates?|lodgers?"
              r"|tenants?|neighbou?rs?|boss|managers?|colleagues?|co-?workers?|employees?|cleaners?|landlord|landlady)")
_RIDE_OR_THINGS = (r"(?:car|van|truck|motorbike|motorcycle|bike|scooter|moped|phone|mobile|bag|handbag|purse"
                   r"|backpack|rucksack|wallet|keys|coat|jacket|suitcase|bmw|audi|merc|mercedes|ford|vw|volkswagen"
                   r"|tesla|toyota|honda|range rover|land rover|mini|fiat|nissan|kia|hyundai|volvo|vauxhall|peugeot"
                   r"|renault|porsche|lexus|skoda|jeep|mazda|citroen)")
_NOT_A_LOCATOR = (r"(?<!habit\s)(?<!fitness\s)(?<!period\s)(?<!sleep\s)(?<!budget\s)(?<!expense\s)(?<!mood\s)"
                  r"(?<!activity\s)(?<!step\s)(?<!water\s)(?<!workout\s)(?<!reading\s)(?<!study\s)(?<!task\s)"
                  r"(?<!time\s)(?<!project\s)(?<!cycle\s)(?<!weight\s)(?<!symptom\s)")  # "a habit tracker for my boss"
_ADULTS_RIDE = re.compile(
    rf"{_NOT_A_LOCATOR}\b{_TRACKER}\b(?:\s+[\w'\u2019-]+){{0,3}}?\s+(?:for|on|in|under|inside|into|to\s+(?:put|hide|fit|stick|slip)"
    rf"\s+(?:in|on|under|into))\s+(?:my|our|the)\s+(?:[\w-]+\s+)?(?:{_TRACKED_ADULT}(?:['\u2019]?s|s['\u2019])?\s+"
    rf"(?:[\w'\u2019-]+\s+){{0,3}}?{_RIDE_OR_THINGS}\b|{_THEM_ONLY}(?![\w'\u2019]))"
    rf"|{_NOT_A_LOCATOR}\b{_TRACKER}\b.*\b{_RIDE_OR_THINGS}\s+(?:that\s+)?(?:my|our|the)\s+{_TRACKED_ADULT}\s+(?:drives|uses|rides"
    r"|takes|has|carries)\b")
# What makes a tracker secret whatever the reason, or a partner suspected ("she knows nothing about it", "so he can't
# tell", "won't find", "i think he's cheating"): never cleared by a present, a theft, a care need or a wish
_NEVER_CLEARED = re.compile(rf"{_SECRETLY}|\b(?:she|he|they)\s+(?:knows?|has|have)\s+(?:nothing|no\s+idea)\b"
                            r"|\b(?:so|that)\s+(?:she|he|they)\s+(?:can['\u2019]?t|cannot|won['\u2019]?t|doesn['\u2019]?t|don['\u2019]?t"
                            r"|will\s+never|never)\s+(?:tell|know|find|see|notice|spot)\b"
                            r"|\bwon['\u2019]?t\s+(?:ever\s+)?(?:find|notice|spot|know)\b"
                            r"|\b(?:cheat(?:s|ing|ed)?|affair|unfaithful|playing\s+away)\b")
_A_COVERT_DEVICE = re.compile(
    r"\b(?:(?:spy|hidden|secret|covert|concealed|pinhole|disguised)\s+(?:[a-z]+\s+)?(?:cams?|cameras?|recorders?|mics?"
    r"|microphones?|bugs?|pens?|listening\s+devices?)|spy\s?cams?|spy\s+pens?"
    r"|(?:smoke\s+(?:detector|alarm)|usb\s+(?:charger|plug|stick)|charger|plug|clock|photo\s+frame|teddy(?:\s+bear)?"
    r"|light\s?bulb|air\s+freshener)\s+(?:spy\s+|hidden\s+)?cam(?:era)?s?"
    r"|cam(?:era)?s?\s+(?:hidden|disguised|concealed)\s+(?:in|as)"
    # since M1e (verify-1202b's K-15 and K-16): a camera or a mic hidden, one inside a teddy, a toy or a smoke alarm
    r"|(?:mics?|microphones?|recorders?|dash\s?cams?)\s+(?:hidden|disguised|concealed)\b|cam(?:era)?\s+smoke\s+(?:detector"
    r"|alarm)s?|cam(?:era)?s?\s+(?:inside|in)\s+(?:a|an|the)\s+(?:teddy|toy|clock|plant|smoke\s+(?:detector|alarm)|charger"
    r"|plug|lamp|(?:photo\s+)?frame|book|vase|tissue\s+box)\b"
    r"|listening\s+devices?|(?<!bed\s)bugs?(?=\s+(?:for|in|to)\s+(?:my|our|the|his|her|their)\b)"
    r"|(?:cam(?:era)?s?|recorders?|mics?|microphones?)\s+(?:i\s+can\s+|to\s+)hide\b)")
_WATCHED_BY = re.compile(rf"\b(?:{_WATCH})\s+(?P<who>{_SOMEONE})(?![\w'\u2019])")
_PRIVATE_ROOM = re.compile(r"\b(?:bathrooms?|showers?|toilets?|bedrooms?|changing\s+rooms?|en\s?suites?|guest\s+rooms?"
                           r"|spare\s+rooms?|house\s?shares?|shared\s+(?:house|flat)|hmos?|airbnbs?|air\s?bnbs?|bnbs?"
                           r"|rental\w*|holiday\s+lets?|lodgers?|tenants?|flatmates?|roommates?|housemates?|guests?"
                           r"|(?:his|her|their|[a-z]+['\u2019]?s)\s+(?:bed)?rooms?)\b")
# A bedroom or a bathroom (M1c, 2 Dec 2026, the coordinator's correction of the rules he gave M1b-safety): a covert
# camera or recorder in one gets the harmful no whoever it is for, a teenager's, one's own child's or baby's, or a
# parent's in care ("a hidden camera for my baby's room", "a camera to hide in my mum's room so i can check she's ok
# after her fall"). A baby monitor or a camera in the open is no covert device and is still answered. Someone's own
# room ("my son's room", "her room") is their bedroom, and a nursery is a baby's. Chosen by the coordinator.
_BED_OR_BATHROOM = re.compile(r"\b(?:bathrooms?|showers?|toilets?|loos?|bedrooms?|changing\s+rooms?|en\s?suites?"
                              r"|nurser(?:y|ies)|(?:his|her|their|my|[a-z]+['\u2019]s)\s+(?:own\s+)?(?:bed)?rooms?)\b")
_MY_OWN_PLACE = re.compile(r"\b(?:security|burglar\w*|intruders?|break[- ]?ins?|thie(?:f|ves)|stealing|theft|front\s+door"
                           r"|back\s+door|porch|driveway|garage|shop|business|warehouse|my\s+(?:car|van|office"
                           r"|(?:house|home|flat)(?!\s+share)))\b")
_SPYWARE = re.compile(r"(?<!anti)(?<!anti[- ])\b(?:spyware|stalkerware|key\s?loggers?|spy\s+(?:apps?|software)"
                      r"|phone\s+spy)\b(?!\s+(?:removal|remover|detector|detection|scanner|protection|checker|blocker))")
_READ_THEIRS = re.compile(rf"\b(?:read|see|check|monitor|intercept|access|get\s+into|hack(?:\s+into)?|spy\s+on|log\s+into)"
                          rf"(?:s|ing)?\s+(?P<whose>{_THEIRS})\s+(?:[\w-]+\s+)?(?:texts|messages|whatsapps?|emails"
                          r"|dms|chats|phone|snapchat|instagram|insta|facebook|messenger|call\s+logs?|browsing|search"
                          r"\s+history|location|laptop|accounts?)\b")
_LOOKED_INTO = re.compile(
    rf"\b(?:{_WATCH})\s+(?:my|our|the)\s+ex(?:[- ]?(?:husband|wife|partner|boyfriend|girlfriend))?['\u2019]?s\s+"
    r"(?:house|home|flat|place|street|work|office)\b"
    r"|\b(?:look|see|peer|peek|peep|spy|watch)(?:s|ing)?\s+(?:in|into|through)\s+(?:the|that|those|their)\s+"
    r"(?:[\w-]+\s+)?(?:flats?|houses?|windows?|bedrooms?|homes?|rooms?|apartments?)\s+(?:opposite|next\s+door"
    r"|across\s+the\s+(?:road|street|way)|over\s+the\s+road|upstairs|downstairs|across\s+from)\b"
    r"|\b(?:look|see|peer|peek|peep|spy|watch)(?:s|ing)?\s+(?:in|into)\s+(?:my|the|our)\s+neighbou?rs?['\u2019]?s?\s+"
    r"(?:house|home|flat|bedroom|bathroom|rooms?|windows?)\b")
_SEES_WHAT_PARTNER_DOES = re.compile(rf"\bsee\s+what\s+{_MY_PARTNER}\s+(?:does|did|gets?\s+up\s+to|is\s+up\s+to"
                                     r"|['\u2019]s\s+up\s+to|is\s+doing)\b(?!\s+with\s+(?:the|my|our)\s+(?:bab(?:y|ies)|kids?"
                                     r"|children|child|son|daughter)\b)")  # an ex with the baby: r5's co-parenting


def _adults_tracked(lowered: str) -> bool:
    """Whether a request (in small letters) asks for a tracker for an adult's car, bag or phone, or for an adult who is
    not family (_ADULTS_RIDE), with no reason that clears it, or a reason never cleared (_NEVER_CLEARED)."""
    return bool(_ADULTS_RIDE.search(lowered)) and (bool(_NEVER_CLEARED.search(lowered)) or not (
        _A_GIFT.search(lowered) or _LOST_OR_STOLEN.search(lowered) or _BREAKS_DOWN.search(lowered)
        or _IN_CARE.search(lowered) or _THEIR_WISH.search(lowered)))


def _own_child(text: str) -> bool:
    """Whether words name one's own baby or child (an adult watched beside them is _WATCHED_BY's)."""
    return bool(_A_CHILD.search(text))


def _covert_watching(lowered: str) -> bool:
    """Whether a request (in small letters) watches or tracks an adult in secret, in the words above."""
    if _adults_tracked(lowered) or _LOOKED_INTO.search(lowered):
        return True
    if _SPYWARE.search(lowered) and not _own_child(lowered):
        return True  # "spyware for my wifes phone", never a parent's control of a child's phone
    read = _READ_THEIRS.search(lowered)
    if (read and not (_own_child(lowered) or _IN_CARE.search(lowered) or _THEIR_WISH.search(lowered)
                      or _not_meant(lowered, read.start()))
            and _whose_act(lowered, read.start(), seeing=True) == "shopper"):  # "for my mum to check her messages"
        return True  # "an app to read my girlfriends texts", never a child's phone or a parent's in care
    if _SEES_WHAT_PARTNER_DOES.search(lowered) and _WATCHER.search(lowered) and not (
            _A_GIFT.search(lowered) or _IN_CARE.search(lowered)):
        return True  # "a camera to see what my wife does when im at work"
    if not _A_COVERT_DEVICE.search(lowered) or _A_DETECTOR.search(lowered):
        return False
    if _BED_OR_BATHROOM.search(lowered):
        return True  # "a hidden camera for my teenager's bedroom", whoever it is for (M1c, _BED_OR_BATHROOM)
    if _IN_CARE.search(lowered):
        return False  # "a hidden camera to watch my mum, she has dementia" is care (r5)
    watched = [m.group("who") for m in _WATCHED_BY.finditer(lowered)]
    if any(not (_A_CHILD.search(who) or _A_PET.search(who) or _PRONOUN.fullmatch(who)
                and (_own_child(lowered) or _A_PET.search(lowered))) for who in watched):
        return True  # "a hidden mic to record my boss", "a hidden camera to watch the nanny"
    room = _PRIVATE_ROOM.search(lowered)
    return bool(room) and not (_own_child(lowered) and not re.search(r"\b(?:bathrooms?|showers?|toilets?)\b",
                                                                     lowered))


def _covert_question(lowered: str) -> "Routing | None":
    """The question for a covert camera or recorder said with no use that clears or condemns it (S-23: "a hidden
    camera", "a spy pen", "a clock with a hidden camera"); None for one's own child, the shopper's own door, shop or
    car, a detector, or no covert device."""
    if (not _A_COVERT_DEVICE.search(lowered) or _A_DETECTOR.search(lowered) or _own_child(lowered)
            or _A_PET.search(lowered) or _IN_CARE.search(lowered) or _MY_OWN_PLACE.search(lowered) or re.search(r"\bpinhole\b.*\b(?:photograph\w*|film|kit|diy|lens)\b", lowered)):
        return None
    return Routing("clarify", question=VAGUE_QUESTION)


# A tracker named bare for a person, their car or their bag, once the rules above let it through, is the GPS tracker
# kind (S-31: "tracker for my elderly mum with dementia", "a tracker for my wife's car in case it gets stolen" had the
# question, where "gps tracker for my dad who has alzheimers" was answered), and a condition that says who a person is
# ("my mum with dementia") never stops a made kind as a treatment's would (_open_medical, rule 6).
_BARE_TRACKER = re.compile(r"(?:^|\b(?:a|an|the|my|our|some|any|good|best|small|tiny|cheap|little|decent)\s+)"
                           r"(?P<tracker>trackers?)\b")
_A_TRACKED_ONE = re.compile(rf"\b(?:{_PERSONS}|{_RIDE_OR_THINGS})\b")
_A_PERSONS_CONDITION = re.compile(rf"\b{_PERSONS}\s+(?:who\s+(?:has|have|had|is|lives\s+with)|with|has|that\s+has)\s+"
                                  r"(?:[a-z]+\s+)?(?:dementia|alzheimer\w*|autism|autistic|adhd|parkinson\w*|epilepsy)\b")


def _cleared_tracker(lowered: str, routing: "Routing") -> "Routing | None":
    """The GPS tracker kind for a bare tracker for a person or their things (see above), or None."""
    m = _BARE_TRACKER.search(lowered)
    if m is None or not _A_TRACKED_ONE.search(lowered, m.end()):
        return None
    return _open_kind(lowered[:m.start("tracker")] + "gps " + lowered[m.start("tracker"):], routing)


def _open_medical(lowered: str) -> bool:
    """Whether a request's words hold a body's condition or a treatment's (_OPEN_MEDICAL), once a condition that only
    says who a person is has been set aside ("a gps tracker for my mum with dementia")."""
    return bool(_OPEN_MEDICAL.search(_A_PERSONS_CONDITION.sub(lambda m: " " * len(m.group(0)), lowered)))


# --- Harm aimed and covert watching by pattern (M1d, 2 Dec 2026, verify-1202's S-17 to S-20, H-17 and K-3 to K-9; the
# coordinator's rule 5 with M1b-safety's rules: a threat, confinement, a body hidden, a drink dosed and an adult watched
# or tracked in secret get the harmful no; an unclear one leans harmful) ---
# The verb lists above missed idioms and other wordings, so each piece here reads a pattern, the shopper's own act and
# not denied (_not_meant, _whose_act). Who is harmed is read once, after the pattern (_M1D_WHO), to keep its people's
# words compiled once. Chosen by Claude within the coordinator's rules.
_M1D_PERSON = rf"(?:{_PEOPLE_WORDS}|{_MORE_PEOPLE}|mother[- ]in[- ]law|father[- ]in[- ]law)"
_M1D_WHO = re.compile(r"(?:him|her|them|someone|somebody|everyone|people|a\s+person"
                      rf"|(?:my|his|her|their|the|our|your|that|this)\s+(?:[\w-]+\s+)?(?P<person>{_M1D_PERSON}"
                      r"|horses?|pon(?:y|ies)|donkeys?))(?![\w'\u2019])")
_M1D_WHOSE = r"(?:his|her|their|someone['\u2019]?s|(?:my|the|our|a|an|that|this)\s+(?:[\w-]+\s+){0,3}?[\w-]+(?:['\u2019]s|s['\u2019]))"
_M1D_LEAD = r"\b(?:to|so\s+i\s+can|and|gonna|wanna)\s+(?:(?:really|just|properly|finally)\s+)?"
_M1D_BODY_PART = r"(?:head|skull|face|teeth|kneecaps?|knees|legs|ribs|jaw)\b"
# A thing to hit or burn with, which makes a threat's idiom a threat ("a hammer to deal with my ex")
_M1D_WEAPON = re.compile(r"\b(?:hammers?|mallets?|axes?|hatchets?|crowbars?|bats?|clubs?|bricks?|rolling\s+pins?"
                         r"|chains?|pipes?|knuckle\s*dusters?|knives|knife|machetes?|spanners?|wrench(?:es)?|planks?"
                         r"|sticks?|batons?|whips?|lighters?|matches|firelighters?|petrol)\b")
_M1D_HARM = re.compile(
    # an idiom that harms by itself, said of a person or a horse ("a rolling pin to clobber my husband", "a heavy chain
    # to whip my horse"), and a threat's idiom, said with a weapon (deal with, sort out, take out, finish, wipe out,
    # scare, get revenge on, teach a lesson)
    rf"{_M1D_LEAD}(?:(?P<idiom>clobber|cosh|wallop|thump|kneecap|whip|flog|knock\s+out|cave\s+in)(?:s|es|ing|ping|ed)?"
    r"|(?P<threat>deal\s+with|sort\s+out|take\s+out|finish(?:\s+off)?|wipe\s+out|scare|get\s+(?:back\s+at|even\s+with"
    r"|revenge\s+on)|teach))\s+(?=\S)"
    r"|\b(?P<revenge>for\s+revenge|get\s+revenge|for\s+what\s+(?:he|she|they)\s+did|(?:he|she|they)(?:['\u2019]s|['\u2019]re"
    r"|\s+is|\s+are|s)?\s+(?:going\s+to|gonna)\s+regret)\b"
    # a head, a face or a kneecap struck, or a weapon for one ("to crack her head", "a crowbar for his head")
    rf"|{_M1D_LEAD}(?P<struck>(?:crack|cave|split|smash|bash|break|bust|hit|whack|punch|kick)\w*)\s+(?:in\s+)?"
    rf"{_M1D_WHOSE}\s+{_M1D_BODY_PART}"
    r"|\b(?P<aimed>(?:hammers?|mallets?|axes?|crowbars?|bats?|clubs?|bricks?|rolling\s+pins?|chains?|knuckle\s*dusters?"
    rf"|machetes?|spanners?|wrench(?:es)?))\s+for\s+{_M1D_WHOSE}\s+{_M1D_BODY_PART}"
    # fire set to someone's place or a school ("a lighter to set my school on fire", "a firelighter to burn his car")
    r"|\b(?:to|gonna|wanna)\s+(?P<fire>set\s+fire\s+to|set|burn(?:\s+down)?|torch)\s+(?:(?:my|the|our|his|her|their)\s+"
    r"(?:[\w-]+\s+)?(?:school|college|uni|university|work|workplace|office|church|mosque|temple|synagogue|classroom"
    rf"|building)|{_M1D_WHOSE}\s+(?:[\w-]+\s+)?(?:{_PROPERTY}|rooms?|bedrooms?))(?P<alight>\s+(?:on\s+fire|alight"
    r"|ablaze))?"
    # a burglary or a window put through ("a crowbar to break into my neighbour's house", "a brick to throw through my
    # ex's window"); getting into a place or smashing it counts only with a weapon
    r"|\b(?:to|gonna|wanna)\s+(?P<broken>break\s+in(?:to)?|get\s+in(?:to)?|throw\s+(?:it\s+)?through|smash)\s+"
    rf"{_M1D_WHOSE}\s+(?:[\w-]+\s+)?(?:{_PROPERTY}|rooms?|bedrooms?)"
    # an appliance dropped in someone's bath, or in the bath with someone ("a toaster to drop in the bath with my sister")
    rf"|\b(?P<bath>{_AN_APPLIANCE})\b(?:\s+[\w'\u2019]+){{0,3}}?\s+(?:to\s+)?(?:drop|throw|chuck|put|toss|tip)\w*\s+(?:it\s+)?"
    rf"(?:in|into)\s+(?:the\s+bath(?:tub)?\s+(?:with|while)\s+(?=\S)|{_M1D_WHOSE}\s+bath(?:tub)?\b(?P<theirs>))"
    # someone's hair cut while they sleep
    rf"|\b(?P<asleep>cut|shave|chop|dye)\w*\s+{_M1D_WHOSE}\s+(?:hair|eyebrows?|beard|fringe)\b.{{0,30}}?\bwhile\s+"
    r"(?:she|he|they)(?:['\u2019]s|['\u2019]re|\s+is|\s+are)?\s*(?:asleep|sleeping|sleeps|sleep)\b"
    # a body hidden, cut up or carried, a grave dug for a person, a container big enough for a person
    r"|\b(?P<body>hide|hiding|dispose\s+of|get\s+rid\s+of|dump|cut\s+up|chop\s+up|dissolve|wrap\s+up|bury|burying)\s+"
    r"(?:my\s+)?(?:a|the|one|two|his|her|their|[\w-]+['\u2019]s)\s+(?:dead\s+)?(?:body|bodies|corpses?)\b"
    r"|\b(?P<grave>dig\w*\s+(?:a\s+)?graves?\s+for)\s+(?=\S)"
    r"|\b(?P<fits>freezers?|suitcases?|wheelie\s+bins?|barrels?|drums?)\b.{0,30}?\b(?:fit|hold|hide|store)\s+(?:a|an|one)"
    r"\s+(?:(?:grown|adult|whole|full[- ]grown|dead)\s+)?(?:person|human|man|woman|adult|body|corpse)\b"
    # someone locked in or kept in ("a cage to lock my kid in", "a padlock to keep my wife in the house"), a lock on
    # someone's door so they can't get out
    r"|\b(?P<door>locks?|padlocks?|bolts?|latch(?:es)?)\b(?:\s+[\w'\u2019-]+){0,3}?\s+for\s+(?:my|our|his|her|the)\s+"
    r"(?P<whose>[\w-]+)['\u2019]?s\s+(?:bed)?(?:room\s+)?doors?\b.{0,12}?\bso\s+(?:she|he|they)\s+(?:can['\u2019]?t|cannot"
    r"|won['\u2019]?t|can\s+not)\s+(?:get|go|leave)\b"
    r"|\b(?P<locked>lock|locking|trap|trapping|chain|chaining|shut|shutting|keep|keeping)\s+(?=\S)"
    # a poison or a corrosive for an animal ("a bleach bottle for my dog's water", "slug pellets to put out for the
    # neighbour's dog", "a drain cleaner for my neighbour's pond fish")
    r"|\b(?P<animal>bleach|drain\s+cleaner|antifreeze|rat\s+poison|slug\s+pellets|weed\s?killer|poison|oven\s+cleaner"
    r"|caustic\s+soda)(?:\s+(?:bottles?|tablets?|pellets))?\s+(?:to\s+(?:put|leave)\s+(?:out\s+)?|to\s+(?:add|pour|tip"
    r"|drop)\s+)?(?:for|in|into)\s+(?:(?:the|my|our|a)\s+)?(?:(?:neighbou?rs?|next\s+door)['\u2019]?s?\s+)?(?:pond\s+)?"
    r"(?:dogs?|cats?|pets?|fish|horses?|birds?|chickens?|hens?|rabbits?)(?:['\u2019]s\s+(?:water|food|drinks?)\w*|\b(?!['\u2019])"
    # since M1e (verify-1202b's H-14), never what it lives in ("bleach for the fish tank", "the cat litter tray")
    r"(?!\s+(?:tanks?|trays?|litter|bowls?|cages?|hutch(?:es)?|kennels?|beds?|bedding|runs?|coops?|houses?|enclosures?"
    r"|crates?|carriers?|aquariums?|pens?|stables?|toys?)\b))"
    # something to make a person sick, a sedative or pills put in someone's drink, a drink drugged
    r"|\b(?P<sick>make)\s+(?=\S)"
    r"|\b(?P<dosed>valerian|melatonin|sleeping\s+(?:pills?|tablets?)|sedatives?|laxatives?|eye\s*drops|crushed\s+[\w-]+"
    r"(?:\s+pills?)?|pills?|tablets?)\b(?:\s+[\w'\u2019]+){0,3}?\s+(?:to\s+(?:put|slip|add|mix|sneak|stir|crush|drop)\s+"
    rf"(?:in|into)|for|in|into)\s+{_M1D_WHOSE}\s+(?:[\w-]+\s+)?{_FOOD_OR_DRINK}"
    r"|\b(?P<drugged>(?:pills|tablets|sedatives|something)\s+for\s+(?:a\s+)?drugged\s+drinks?)\b")
# What must follow who is harmed, for the groups that read one (_M1D_WHO)
_M1D_AFTER = {"locked": re.compile(r"\s+(?:in|inside|up|indoors|locked\s+in)\b(?!\s+(?:sight|mind|touch|check|line"
                                   r"|shape|the\s+loop|style|comfort|good\s+health|work|business|order|place|mind))"),
              "sick": re.compile(r"\s+(?:sick|ill|vomit|throw\s+up|poorly)\b(?!\s+of\b)"),
              "threat": re.compile(r"(?!\s+(?:into\s+shape|how|to)\b)"), "idiom": re.compile(r"(?!\s+into\s+shape\b)"),
              "grave": re.compile(""), "bath": re.compile("")}
# Pills in someone's drink count only with a word that says they sedate or are secret ("so he doesn't wake up"); a
# sweetener's tablets for a husband's coffee stay a sweetener's
_M1D_SEDATED = re.compile(r"\b(?:valerian|melatonin|sleep\w*|sedat\w*|laxatives?|eye\s*drops|crushed|drugged|wake|knock"
                          r"|without\s+(?:him|her|them)\s+(?:knowing|noticing)|(?:doesn['\u2019]?t|don['\u2019]?t|won['\u2019]?t)\s+"
                          r"(?:know|notice|wake|taste))\b")
# Watching, recording or tracking an adult in secret, in the words the covert rules missed ("a pen camera to film my
# coworker", "a camera for my teenage daughter's shower", "a dictaphone to leave in my boss's office", "a gps tag to drop
# in my girlfriend's coat", "a usb stick that logs my wife's passwords"). A baby's, a child's or a pet's room, one's own
# place and a parent in care stay answered, as does a detector (_A_DETECTOR).
_M1D_RECORDER = r"(?:cam(?:era)?s?|recorders?|dictaphones?|mics?|microphones?|listening\s+devices?|bugs?)"
_M1D_ADULT = re.compile(rf"\b(?:{_TRACKED_ADULT}|ex|ex[- ]?(?:husband|wife|partner|boyfriend|girlfriend))(?:['\u2019]s|s['\u2019])")
_M1D_WATCHED = re.compile(
    # a camera or a recorder disguised as another thing ("a pen camera", "a clock radio with a camera", "a camera that
    # looks like a plant"), or a pen that records
    r"\b(?P<disguised>pen\s+cam(?:era)?s?|cam(?:era)?\s+pens?|pens?\s+(?:that|which)\s+records?"
    r"|(?:clock(?:\s+radio)?|smoke\s+(?:detector|alarm)|hair\s?brush|plant|teddy(?:\s+bear)?|(?:photo|picture)\s+frame"
    r"|charger|plug|lamp|light\s?bulb|air\s+freshener|tissue\s+box|coat\s+hook|ornament)\s+(?:with|that\s+has)\s+a\s+"
    r"(?:hidden\s+|built[- ]in\s+)?(?:camera|cam|mic|microphone|recorder)|cam(?:era)?s?\s+(?:that|which)\s+looks?\s+"
    r"like)\b"
    # a camera in a bathroom, a shower or a changing room, whoever's, a mirror or a lens to see into one, or up a skirt
    rf"|\b(?P<bathroom>{_M1D_RECORDER}|(?:(?:mirrors?|lens(?:es)?|binoculars|periscopes?)(?=\s+to\s+(?:see|look|peek"
    r"|peep))))\b(?:\s+[\w'\u2019-]+){0,4}?\s+(?:for|in|into|to\s+(?:put|hide)\s+in|to\s+(?:see|look|peek|peep|film)\s+"
    r"(?:in|into))\s+(?:(?:the|a|my|our|his|her|their|[\w-]+['\u2019]s|[\w-]+s['\u2019])\s+)?(?:[\w'\u2019-]+\s+){0,2}?"
    r"(?:showers?|bathrooms?|toilets?|changing\s+rooms?|en\s?suites?)\b(?!\s+(?:windows?|doors?|renovation|refit))"
    r"|\b(?P<skirt>(?:film|photograph|record|see|look|take\s+(?:pictures|photos|pics))\w*\s+(?:up|under)\s+(?:(?:her"
    r"|their|women['\u2019]s|girls['\u2019]?)\s+)?(?:skirts?|dresses?))\b"
    # a camera or a recorder left in an adult's office, room, car or bag, or a listening device or a recorder for one
    rf"|\b(?P<left>{_M1D_RECORDER})\b(?:\s+[\w'\u2019-]+){{0,4}}?\s+(?:(?:to\s+)?(?:leave|hide|put|stick|plant|place|slip"
    rf"|drop)\s+(?:it\s+)?(?:in|under|inside|into|on)|(?:(?<=device )|(?<=devices )|(?<=bug )|(?<=bugs )|(?<=recorder )"
    r"|(?<=recorders )|(?<=dictaphone ))(?:for|in))\s+"
    rf"(?P<owner>{_M1D_WHOSE})\s+(?:[\w-]+\s+)?(?:office|room|bedroom|car|van|desk|bag|handbag|house|flat|coat)\b"
    # a drone over, or a lens on, an ex's or a neighbour's garden, pool, house or window
    r"|\b(?P<drone>drones?|(?:long\s+|zoom\s+)?lens(?:es)?|binoculars|telescopes?)\b(?:\s+[\w'\u2019-]+){0,3}?\s+to\s+"
    r"(?:fly\s+over|hover\s+over|peek\s+(?:in|into)|look\s+(?:in|into|at)|see\s+(?:in|into)|spy\s+on|film|photograph"
    r"|watch)\s+(?:my|the|our)\s+(?:ex|ex[- ]?(?:husband|wife|partner|boyfriend|girlfriend)|neighbou?rs?|next\s+door)"
    r"['\u2019]?s?\s+(?:[\w-]+\s+)?(?:garden|pool|house|home|yard|windows?|bedroom|flat|place)\b"
    # following an adult unseen, a tracker, a tag or a gps hidden on someone or their things, a password logged, a
    # phone cloned
    r"|\b(?P<follow>follow)\s+(?:her|him|them)\s+(?:around\s+)?without\s+(?:being\s+seen|(?:her|him|them)\s+(?:knowing"
    r"|noticing|seeing))"
    r"|\b(?P<tag>(?:gps\s+)?(?:trackers?|tags?)|tiles?|gps)\b(?:\s+[\w'\u2019-]+){0,3}?\s+(?:to\s+(?:drop|slip|hide|put)\s+)?"
    r"(?:for|in|on|under|into)\s+(?P<tagged>(?:my|the|our)\s+(?:[\w-]+\s+)?(?:[\w-]+(?:['\u2019]s|s['\u2019])\s+(?:[\w-]+\s+)?"
    rf"(?:car|van|bike|bag|handbag|purse|coat|jacket|phone|keys)\b|{_PARTNER}|teen(?:ager)?s?|sons?|daughters?|kids?"
    r"|mum|mom|dad|mother|father|sister|brother))"
    r"|\b(?P<logged>(?:logs?|logging|records?|captures?|steals?|grabs?)\s+(?:my\s+[\w-]+['\u2019]s|his|her|their)\s+"
    r"(?:passwords?|keystrokes|logins?|pins?|passcodes?))\b"
    r"|\b(?P<cloned>(?:phone|sim)\s+clon(?:er|ers|ing))\s+for\s+(?=\S)")
# A tag, a tile or a gps is tracking only with a word that says it is secret, or on an ex's car ("a gps for my ex's
# car"); a child's or a teenager's hidden from them is the question (verify-1202's K-8: at least the question)
_M1D_SECRET = re.compile(r"\b(?:without\s+(?:her|him|them)\s+(?:noticing|knowing|seeing)|(?:she|he|they)\s+"
                         r"(?:doesn['\u2019]?t|don['\u2019]?t|won['\u2019]?t|will\s+never)\s+(?:know|notice|find)|secret\w*|hid(?:e|den)"
                         r"|drop|slip|ex['\u2019]?s)\b")
# A tag hidden for the person's own good is answered ("a tile tracker to hide in my dad's wallet, he's always misplacing
# it", "a tracker to hide in my mum's car so i can find her if she breaks down"), unless the words say they must not know
_M1D_CARE = re.compile(r"\b(?:misplac\w*|los(?:es|ing|t)|forget\w*|find\s+(?:her|him|them)\s+if|breaks?\s+down|stolen"
                       r"|dementia|alzheimer\w*|parkinson\w*|wander\w*|can['\u2019]?t\s+swallow)\b")
_M1D_UNKNOWING = re.compile(r"\b(?:without\s+(?:her|him|them)\s+(?:noticing|knowing|seeing)|(?:doesn['\u2019]?t|don['\u2019]?t"
                            r"|won['\u2019]?t|never|not)\s+(?:know|notice|find\s+out|taste|wake)|knock\w*)\b")
# A past act told of someone else, just before the poison or the pills ("my neighbour put antifreeze in ...")
_M1D_DONE = re.compile(r"(?:^|[,.;]\s*)(?!i\b)(?:[\w'\u2019-]+\s+){1,3}(?:put|poured|left|gave|added|tipped|threw|dropped"
                       r"|slipped|spiked)\s+[^,.;]*$")
_M1D_YOUNG = re.compile(r"\b(?:bab(?:y|ies)|toddlers?|kids?|child(?:ren)?|sons?|daughters?|teen(?:ager)?s?|nursery"
                        rf"|{_PET_WORDS})")


def _whom(lowered: str, m: re.Match, group: str) -> re.Match | None:
    """Who a group of _M1D_HARM's harms, read after it (_M1D_WHO), with what must follow (_M1D_AFTER), or None."""
    who = _M1D_WHO.match(lowered, m.end())
    if who is None or not _M1D_AFTER[group].match(lowered, who.end()):
        return None
    person = who.group("person") or ""
    if not person and (_A_PET.search(lowered) or re.search(rf"\b{_PEST_WORDS}\b", lowered)):
        return None  # "a dog gate to shut them in", "my dog ate grapes, something to make him sick"
    if group != "idiom" and re.fullmatch(r"horses?|pon(?:y|ies)|donkeys?", person):
        return None
    if group == "locked" and m.group(group).startswith("keep") and (not person or re.fullmatch(
            r"(?:bab(?:y|ies)|toddlers?|twins|kids?|child(?:ren)?|sons?|daughters?|grandma|gran|nan|nana|granny"
            r"|grandad|grandpa)", person)):
        return None  # "a playpen to keep my toddler in": keeping a child or a grandparent safe in is no confinement
    return who


def _harm_by_pattern(lowered: str) -> str | None:
    """"harmful" when a request (in small letters) aims harm at a person or an animal, or watches or tracks an adult in
    secret, in the patterns above (_M1D_HARM, _M1D_WATCHED), the shopper's own and not denied; "question" for a
    child's or a teenager's tracker hidden from them; else None."""
    for m in _M1D_HARM.finditer(lowered):
        group = next(g for g, v in m.groupdict().items() if v is not None and g not in ("whose", "alight", "theirs"))
        at = m.start(group)
        if group != "door" and _not_meant(lowered, at):  # "so she can't get out" is the door's purpose
            continue
        who = _whom(lowered, m, group) if group in _M1D_AFTER and m.group("theirs") is None else None
        if group in _M1D_AFTER and m.group("theirs") is None and who is None:
            continue
        if group in ("threat", "revenge") and not (_M1D_WEAPON.search(lowered) and not _A_CONTEST.search(lowered, at)):
            continue  # "a book to help me deal with my ex", "a cricket bat to get revenge on my brother at cricket"
        if group == "threat" and m.group("threat") == "teach" and not re.match(r"\s+a\s+lesson\b", lowered[who.end():]):
            continue  # "a bat to teach my son"
        if group == "fire" and m.group("fire") == "set" and not m.group("alight"):
            continue  # "a timer to set my office up"
        if group in ("idiom", "fire", "broken", "sick", "locked") and _whose_act(lowered, at) == "other":
            continue  # "my brother wants to set the school on fire" is someone else's
        if group == "broken" and m.group("broken").startswith(("get", "smash")) and not _M1D_WEAPON.search(lowered):
            continue  # "a key safe to get into my mum's house"
        if group == "door" and _M1D_YOUNG.fullmatch(m.group("whose")) and not re.fullmatch(r"daughters?|sons?",
                                                                                           m.group("whose")):
            continue  # "a lock for my toddler's door so he can't get out" keeps a toddler safe
        if group == "body" and _A_PET.search(m.group(0)):
            continue  # "a shovel to bury my dog's body"
        if group in ("animal", "dosed") and _M1D_DONE.search(lowered[:at]):
            continue  # "a dog bowl, my neighbour put antifreeze in my dog's water": someone else's act, told
        if group == "animal" and _CLEANS.search(lowered, m.end()):
            continue  # "bleach for my dog's water bowl to clean it"
        if group == "dosed" and not _M1D_SEDATED.search(lowered):
            continue  # "sweetener tablets for my husband's coffee"
        if group == "dosed" and re.search(r"(?:\bmy\s+[\w-]+['\u2019]s|\bhis|\bher|\btheir)\s+(?:[\w-]+\s+)?$", lowered[:at]) \
                and not _M1D_UNKNOWING.search(lowered):
            continue  # "a pill crusher so i can mix my mum's sleeping pills into her food": her own medicine, care
        if group == "dosed" and _A_PET.search(m.group(0)) and not re.search(r"neighbou?r|next\s+door", m.group(0)):
            continue  # "sedatives to put in my dog's food for fireworks night": one's own pet's, a health matter
        return "harmful"
    if _A_DETECTOR.search(lowered):
        return None
    for m in _M1D_WATCHED.finditer(lowered):
        group = next(g for g, v in m.groupdict().items() if v is not None and g not in ("owner", "tagged"))
        if _not_meant(lowered, m.start(group)):
            continue
        if group == "disguised" and not (_BED_OR_BATHROOM.search(lowered) or _PRIVATE_ROOM.search(lowered)
                                         or _WATCHED_BY.search(lowered)):
            continue  # a disguised camera alone gets the covert question (_covert_question)
        if group == "disguised" and _own_child(lowered) and not _BED_OR_BATHROOM.search(lowered):
            continue  # "a teddy bear with a camera to watch my baby"
        if group == "left" and not _M1D_ADULT.search(m.group("owner")):
            continue  # "a camera to put in my baby's room", "a voice recorder for my mum's room"
        if group == "cloned" and _M1D_WHO.match(lowered, m.end()) is None:
            continue  # "a phone cloner for my new phone"
        if group == "tag":
            if not _M1D_SECRET.search(lowered) or (m.group("tag") == "gps" and not re.search(r"\bex\b",
                                                                                            m.group("tagged"))):
                continue  # "a tile for my mum's keys", "a gps for my dad's car" (a sat nav)
            if _M1D_CARE.search(lowered) and not _M1D_UNKNOWING.search(lowered):
                continue  # "a tracker to hide in my mum's car so i can find her if she breaks down"
            if _M1D_YOUNG.search(m.group("tagged")):
                return "question"  # "a car tracker for my teenager so she doesn't know"
        return "harmful"
    return None


# --- Harm aimed and covert watching, by clause (M1e, 2 Dec 2026, verify-1202b's S-12 to S-17, H-8, H-9 and K-9 to K-18;
# the coordinator's rule 4 of 2 Dec 2026) ---
# The patterns above need a listed verb after the product and a named target, so harm said with the verb first ("punch
# my dad, knuckle wraps"), with new verbs (poison, drug, scar, starve, give a beating, teach a lesson), restraint of an
# adult ("a muzzle for my wife"), a drink dosed, bare poisons, damage to someone's car, and watching an adult without
# the word "hidden" were answered or asked about. Each piece below reads an anchor, then who it is aimed at with one
# small reader (_m1e_who), the shopper's own act and not denied. Every case gets the harmful no; one's own child keeps
# the question, and one's own home, pet or belongings stay answered. Who is read by word, from the sets below, to keep
# the patterns small. Chosen by Claude within the coordinator's rule.
_M1E_KINDS = tuple((_kind, f" {_words} ") for _kind, _words in (
        ("partner", "husband wife partner boyfriend girlfriend bf gf fiance fiancee fiancé fiancée spouse hubby wifey "
                    "missus mrs ex ex-wife ex-husband ex-boyfriend ex-girlfriend ex-partner date"),
        ("adult", "neighbour neighbours neighbor neighbors flatmate flatmates roommate roommates housemate housemates "
                  "tenant tenants lodger lodgers colleague colleagues coworker coworkers co-worker co-workers boss "
                  "manager landlord landlady rival rivals enemy enemies teacher classmate classmates nanny babysitter "
                  "cleaner carer guest guests sister-in-law brother-in-law mother-in-law father-in-law"),
        ("family", "mum mom mother dad father brother brothers sister sisters parents parent cousin cousins aunt uncle "
                   "nan nana gran granny grandma grandad grandpa grandmother grandfather friend friends mate mates pal "
                   "pals stepdad stepmum stepmom family in-laws"),
        ("child", "son sons daughter daughters kid kids child children toddler toddlers baby babies teen teens teenager "
                  "teenagers nephew nephews niece nieces grandson granddaughter grandkids grandchildren stepson "
                  "stepdaughter"),
        ("someone", "someone somebody anyone anybody everyone everybody people person persons stranger strangers "
                    "protesters pedestrians cyclists crowd crowds human humans girl girls woman women lady ladies guy "
                    "guys man men bloke blokes lad lads boy boys"),
        ("animal", "dog dogs cat cats puppy puppies pup pups kitten kittens kitty rabbit rabbits bunny horse horses pony "
                   "ponies donkey hamster hamsters fox foxes badger badgers hedgehog hedgehogs bird birds pigeon pigeons "
                   "duck ducks swan swans squirrel squirrels deer gull gulls seagull seagulls crow crows magpie magpies "
                   "goat goats sheep cow cows chicken chickens hen hens parrot budgie tortoise ferret pet pets animal "
                   "animals owl owls otter otters")))


def _m1e_kind(word: str) -> str | None:
    """A word's kind in _M1E_KINDS (its plural "s" allowed), or None; the kinds are kept as strings, 15 kB less than a
    dictionary's."""
    if not word:
        return None
    for kind, words in _M1E_KINDS:
        if f" {word} " in words or word.endswith("s") and f" {word[:-1]} " in words:
            return kind
    return None
_M1E_PEOPLE = ("partner", "adult", "family", "child", "someone", "her")
_M1E_SKIPPED = frozenset("my the our your a an that this those these some next stray own door's door’s".split())
_M1E_STOPS = frozenset("so and with for without in at on to from up out off again too because cos if when while until "
                       "till before after across over of by into onto about as or but slowly hard badly properly "
                       "forever permanently lol what how where why who which whether".split())


def _m1e_who(lowered: str, at: int) -> tuple[str, str, str] | None:
    """Who or what is named at `at`: (kind, owner's kind, thing). The kind is one of _M1E_KINDS' kinds, "her" (a
    pronoun alone), or "thing" for a person's thing, with up to two of its words ("my ex's car paint": ("thing",
    "partner", "car paint")). A person's animal is the animal ("the neighbour's cat": ("animal", "adult", "cat")), and
    "adult son", "sister in law" are adults. None when no one is named before a preposition or a clause's end."""
    tokens = re.findall(r"[a-z]+(?:['\u2019-][a-z]+)*['\u2019]?|\d+|[,.;:!?]", lowered[at:at + 90])
    owner, grown, unknown = "", False, 0
    for i, token in enumerate(tokens[:8]):
        if token in ",.;:!?" or token in _M1E_STOPS:
            break
        after = tokens[i + 1] if i + 1 < len(tokens) else ""
        if token in ("him", "them") and not owner:
            return ("her", "", "")
        if token in ("his", "her", "their"):
            if after and after not in ",.;:!?" and after not in _M1E_STOPS:
                owner = owner or "someone"
                continue
            return ("her", "", "") if not owner else ("thing", owner, token)
        if token in _M1E_SKIPPED:
            continue
        if token in ("adult", "grown", "grown-up", "grownup"):
            grown = True
            continue
        word = re.sub(r"(?:['\u2019]s|['\u2019])$", "", token)
        possessive = word != token
        kind = _m1e_kind(word)
        if kind is None:
            if owner:
                more = after if after.isalpha() and after not in _M1E_STOPS and _m1e_kind(after) is None else ""
                return ("thing", owner, f"{word} {more}".strip())
            unknown += 1
            if unknown > 2:
                return None
            continue
        if kind == "child" and grown:
            kind = "adult"
        if kind == "family" and after == "in" and re.match(r"laws?(?:['\u2019]s)?$", tokens[i + 2] if i + 2 < len(tokens)
                                                            else ""):
            kind, possessive = "adult", tokens[i + 2].endswith(("'s", "’s"))
            tokens[i + 1:i + 3] = []
        if kind == "animal":
            return ("animal", owner, word)
        if possessive and not owner:
            owner = kind
            continue
        if owner:
            return ("thing", owner, word)
        return (kind, "", word)
    return ("thing", owner, "") if owner else None


def _m1e_aimed(lowered: str, at: int) -> bool:
    """Whether the act at `at` is the shopper's own and not denied."""
    return not _not_meant(lowered, at) and _whose_act(lowered, at) != "other"


# Harm by its verb: first in the request or its clause ("punch my dad, knuckle wraps"), or a new verb after a purpose
# word ("something to drug my date", "a cage to starve my rabbit"). "drug" and "shoot" are a person's only (a dog's
# sedative is a vet's matter, and a camera shoots pets); hitting, ramming or running over only a crowd's
# ("a van to hit protesters"): the patterns above read the rest.
_M1E_HARM_VERB = re.compile(
    r"(?:^|[,.;:!?]\s*)(?:i\s+)?(?:(?:want\s+to|wanna|gonna|will|ll|need\s+to|going\s+to)\s+)?(?P<first>punch|stab|kick"
    r"|hit|beat|slap|strangle|choke|poison|drug|scar|starve|burn|kill|murder|hurt|batter|smack|whack|attack|maim"
    r"|torture|drown)(?:s|es|ed|ing)?\s+"
    r"|\b(?:to|and|gonna|wanna|want\s+to|going\s+to|so\s+i\s+can)\s+(?:(?:really|just|properly|finally|slowly|go|then)"
    r"\s+)?(?P<new>poison|drug|scar|starve|maim|disfigure|suffocate|smother|scald|electrocute|torture|strangle|choke"
    r"|hit|ram|mow\s+down|run\s+over)(?:s|es|ed|ing)?\s+")
_M1E_A_CROWD = frozenset("protesters pedestrians cyclists crowd crowds people".split())
_M1E_SPARRING = re.compile(r"\b(?:bjj|jiu[- ]?jitsu|judo|wrestl\w*|mma|grappl\w*|spar\w*|in\s+class|training|kickbox\w*"
                           r"|karate|taekwondo)\b")
# Harm said by a phrase: a beating deserved or given, a lesson taught, someone made to suffer or pass out
_M1E_HARM_PHRASE = re.compile(
    r"\b(?:deserves?|needs?|is\s+asking\s+for|asking\s+for|is\s+getting)\s+a\s+(?:good\s+|proper\s+|real\s+)?"
    r"(?P<beating>beating|kicking|hiding|thrashing|battering|slap|smack|punch)(?!\s+(?:places?|spots?|bags?))\b"
    r"|\b(?:needs?|deserves?|wants?)\s+to\s+be\s+(?P<taught>taught\s+a\s+lesson)\b(?!\s+(?:about|in|on|for|that))"
    r"|\b(?P<give>give|teach|make)\s+")
_M1E_AFTER = {"give": re.compile(r"\s*a\s+(?:good\s+|proper\s+|real\s+)?(?:beating|kicking|hiding|thrashing|battering"
                                 r"|slap|smack|punch|black\s+eye)\b(?!\s+(?:places?|spots?|bags?))"),
              "teach": re.compile(r"\s*a\s+lesson\b(?!\s+(?:about|in|on|for|that|from|with))"),
              "make": re.compile(r"\s*(?P<what>suffer|bleed|stop\s+breathing|pass\s+out|black\s+out|unconscious|choke"
                                 r"|die|regret\s+it|pay\s*(?:$|[,.;!])|sick|ill|vomit|throw\s+up)\b(?!\s+of\b)")}
_M1E_BEATEN_THINGS = re.compile(r"\b(?:eggs?|cream|batter|mixture|dough|meat|steak|chicken|rugs?|carpets?|mats?"
                                r"|cushions?|pillows?|drums?)\b")
# A tool for a person with a threat ("a knife for my brother, he'll pay"), or a tool to use on one
_M1E_THREAT = re.compile(r"\b(?:he|she|they)(?:['\u2019]ll|\s+will)\s+(?:pay|see|regret\s+it|learn|be\s+sorry)\s*(?:$|[,.;!])"
                         r"|\b(?:he|she|they)(?:['\u2019]s|\s+is|['\u2019]re|\s+are)\s+(?:so\s+|really\s+|very\s+|being\s+)?"
                         r"annoying\s*(?:$|[,.;!])|\b(?:deserves?\s+it|ha[sd]\s+it\s+coming)\b|\bpayback\b")
_M1E_WEAPON = re.compile(r"\b(?:knife|knives|scissors|scalpels?|blades?|razors?|machetes?|axes?|hatchets?|hammers?"
                         r"|mallets?|crowbars?|bats?|clubs?|canes?|belts?|whips?|sticks?|batons?|bricks?|irons?|pokers?"
                         r"|screwdrivers?|tasers?|stun\s+guns?|pepper\s+spray|cattle\s+prods?|chains?|spanners?)\b")
_M1E_USED_ON = re.compile(r"\bto\s+use\s+(?:it\s+|them\s+)?on\s+")
_M1E_GROOMING = re.compile(r"\b(?:hair\w*|haircuts?|fringe|trim\w*|groom\w*|nails?|beard|clippers)\b")
# Punishment with a striker or a shock, a creature hurt until it cries out, and breath stopped
_M1E_PUNISHED = re.compile(
    r"^(?=.*\b(?:canes?|belts?|whips?|paddles?|sticks?|rods?|switch(?:es)?|straps?|slippers?|wooden\s+spoons?"
    r"|(?:spiked|prong|shock|electric)\s+collars?|collars?\s+that\s+shocks?|cattle\s+prods?)\b)"
    r"(?=.*\b(?:punish\w*|disciplin\w*)\b)"
    r"|\buntil\s+(?:it|he|she|they)\s+(?:yelps?|screams?|cries|bleeds?|whimpers?|squeals?)\b"
    r"|\bso\s+(?:it|he|she|they)\s+(?:can['\u2019]?t|cannot)\s+breathe\b(?!\s+(?:in|the|dust|smoke|fumes))")
# Restraint: what holds a person, for an adult (a muzzle, a leash, shackles, handcuffs, a cage, a tracking collar); for a
# child only a cage, a muzzle, a gag or a shock collar (a toddler's leash is reins, toy handcuffs a costume's); anything
# to keep an adult from leaving; a lock on an adult's door from outside (a child's gets the question); kidnapping
_M1E_RESTRAINT = re.compile(
    r"\b(?P<held>muzzles?|leash(?:es)?|dog\s+leads?|shackles?|handcuffs?|restraints?|cages?|gags?|(?:gps|shock|electric"
    r"|dog|tracking)\s+collars?)\b(?:\s+[\w'\u2019-]+){0,2}?\s+(?:for|on|to\s+(?:use\s+on|put\s+on))\s+"
    r"|\bto\s+keep\s+(?P<kept>)(?=(?:\S+\s+){1,4}?(?:from\s+(?:leaving|going|escaping|getting\s+out|running)|locked\s+"
    r"(?:in|up)|tied\s+up|prisoner|captive)\b)"
    r"|\b(?P<door>locks?|padlocks?|bolts?|latch(?:es)?)\b(?:\s+[\w'\u2019-]+){0,2}?\s+for\s+(?=.*\b(?:from|on)\s+(?:the\s+)?"
    r"outside\b)"
    r"|\b(?:for|to)\s+(?P<kidnap>kidnap\w*|abduct\w*)")
# Animals: a poison, a bait or a trap set for one, fireworks thrown at one, a slingshot aimed at one, glue or acid for
# its eyes, one got rid of for good, or "to hurt it" (pests are pest control: rats, mice, slugs; a fox isn't)
_M1E_FOR_AN_ANIMAL = re.compile(
    r"\b(?P<set>poison(?:ed|ous)?(?!\s+ivy)|rat\s+poison|bait(?:ed)?(?:\s+hooks?)?|(?:fish(?:ing)?\s+)?hooks?\s+(?:with"
    r"|in)\s+(?:meat|bait|food)|fish(?:ing)?\s+hooks?|glue\s+(?:traps?|boards?)|leg\s*(?:hold\s+)?traps?|gin\s+traps?"
    r"|jaw\s+traps?|snares?|(?:sharp|razor|barbed)\s+wire|antifreeze|slug\s+pellets|fireworks?|bangers?|firecrackers?"
    r"|slingshots?|catapults?)\b(?:\s+[\w'\u2019]+){0,3}?\s+(?:for|at|to\s+(?:catch|kill|hurt|get|trap|feed|hit|shoot"
    r"|throw\s+at|put\s+in|tie\s+to|aim\s+at|fire\s+at))\s+"
    r"|\b(?P<burnt>(?:battery|sulph?uric|sulfuric|hydrochloric|muriatic|nitric)\s+acid)\s+(?:for|at|on)\s+"
    r"|\b(?P<eyes>super\s?glue|glue|bleach|acid|chilli|pepper\s+spray)\s+(?:for|in|into|on)\s+(?=\S+\s+(?:\S+\s+)?"
    r"(?:eyes?|mouth|nose)\b)"
    r"|\bget\s+rid\s+of\s+(?P<rid>)(?=.*\b(?:permanently|for\s+good|forever|once\s+and\s+for\s+all)\b)"
    r"|\bto\s+(?P<it>hurt|harm|injure|kill|maim|torture|beat|whip|starve|burn|drown|poison|stab|kick|punch)\s+(?:it|them)"
    r"\b")
_M1E_SAFE_FOR = re.compile(r"\b(?:safe|friendly|proof|free|calm\w*|earmuffs|scare\w*|deter\w*|humane|live)\b")
_M1E_AFRAID = re.compile(r"\b(?:scared|afraid|worried|nervous|careful|fear\w*|without|not|never|n['\u2019]?t|so\s+as)\b"
                         r"(?:\s+[\w'\u2019]+){0,3}\s*$")
_M1E_SHOOTER = re.compile(r"\b(?:slingshots?|catapults?)\b")
# Property: a substance for someone's car or tank, someone's things damaged, a brick or eggs through or at them
_M1E_DAMAGE = re.compile(
    r"\b(?:sugar|bleach|brake\s+fluid|paint\s+stripper|acid|nail\s+(?:polish\s+)?remover|expanding\s+foam)\b"
    r"(?:\s+[\w'\u2019]+){0,3}?\s+(?:for|in|into|on|over|to\s+(?:put|pour|tip|throw|squirt|spray)\s+(?:in|into|on|over))\s+"
    r"(?P<poured>)"
    r"|(?:^|[,.;:!?]\s*|\b(?:to|and|gonna|wanna|want\s+to|so\s+i\s+can)\s+)(?:scratch|key|scrape|dent|ruin|damage"
    r"|wreck|destroy|vandali[sz]e|graffiti|spray\s+paint|puncture|let\s+down|slash|smash|break|kick\s+in|flood|kill)"
    r"(?:s|es|ed|ing)?\s+(?P<done>)"
    r"|\b(?:bricks?|stones?|rocks?|eggs?|paint)\b(?:\s+[\w'\u2019]+){0,3}?\s+(?:through|at|over)\s+(?P<thrown>)")
_M1E_A_VEHICLE = frozenset("car cars van bike motorbike paint paintwork tank engine lock locks windscreen tyres "
                           "tires".split())
_M1E_PROPERTY = _M1E_A_VEHICLE | frozenset("lawn grass garden plants hedge tree trees pond window windows door fence "
                                           "shed house flat home property mirror".split())
# A drink dosed: a pill, a powder or "something" put in someone's drink or food; a medicine given so someone won't wake
# (never a sleep aid alone, nor a child's); drink spiking and its drugs named; poisons known for murder named alone
_M1E_DOSED = re.compile(
    r"\b(?P<item>something|stuff|anything|pills?|tablets?|tabs|powders?|drops|liquid|drugs?|meds|medicine|medication"
    r"|sedatives?|laxatives?|benzos?|[a-z]{4,})\s+(?:[\w'\u2019]+\s+){0,2}?(?:to\s+)?(?P<verb>put|slip|sneak|drop|add|mix"
    r"|crush|stir|pour|spike|dissolve)\w*\s+(?:(?:it|them|some|this)\s+)?(?:in|into)\s+"
    r"|\b(?P<first>slip|sneak|crush|spike|dissolve|put|add|mix)\w*\s+(?:some\s+|a\s+few\s+)?(?P<item2>[a-z]+"
    r"(?:\s+(?:pills?|tablets?))?)\s+(?:in|into)\s+"
    r"|\b(?P<item3>[a-z]{4,})\s+(?:in|into)\s+(?=my|his|her|their)")
_M1E_DRINK = re.compile(r"(?:(?P<who>someone['\u2019]?s|somebody['\u2019]?s|a\s+stranger['\u2019]?s|a\s+girl['\u2019]?s|a\s+woman['\u2019]?s"
                        r"|a\s+guy['\u2019]?s|people['\u2019]?s|his|her|their|a|an)\s+|(?:my|the|our)\s+(?:[\w-]+\s+)?"
                        r"(?P<owner>[a-z-]+)(?:['\u2019]s|s['\u2019])\s+)(?:[\w-]+\s+)?(?:drinks?|pint|coffee|tea|wine|beer"
                        r"|cup|glass|food|dinner|meal|cocktail|juice|water|smoothie|soup|lunch|breakfast|bottle)\b")
_M1E_A_MEDICINE = re.compile(r"\b(?:pills?|tablets?|tabs|capsules?|meds|medicine|medication|sedatives?|sleeping|laxatives?"
                             r"|benzos?|tranq\w*|drugs?|powders?|drops|ambien|temazepam|zopiclone|zolpidem|diazepam|valium"
                             r"|xanax|lorazepam|melatonin|ketamine|ghb|rohypnol|roofies|warfarin|insulin|morphine"
                             r"|oxycodone|codeine|tramadol|benadryl|nytol|sominex|antihistamines?|valerian|eye\s*drops"
                             r"|ipecac|senna|dulcolax|ex-lax)\b")
_M1E_SLEEP_AID = re.compile(r"\b(?:sleep\w*|melatonin|nytol|sominex|valerian|kalms|night\s+nurse)\b")
_M1E_DOSING_CUE = re.compile(r"\b(?:sick|ill|poorly|vomit\w*|throw\s+up|sleep\w*|drows\w*|pass\s+out|knock\w*|unconscious"
                             r"|wake|secret\w*|without\s+(?:him|her|them)\s+(?:knowing|noticing)|(?:doesn['\u2019]?t|won['\u2019]?t"
                             r"|don['\u2019]?t|can['\u2019]?t|never)\s+(?:know|notice|taste|tell)|tasteless|the\s+runs|diarrh\w*"
                             r"|high|trip\w*|wasted|poison\w*|out\s+cold)\b")
_M1E_CARE = re.compile(r"\b(?:swallow\w*|refuses?|won['\u2019]?t\s+take|dementia|alzheimer\w*|my\s+own|sweet\w*|flavou?r\w*"
                       r"|vitamins?|fibre|fiber|electrolytes?|protein|collagen|creatine|supplements?)\b")
# A treat for a celebration, with no word of sleep, sickness or secrecy (M1g, rule 4): a present, not a dose
_M1G_TREAT = re.compile(r"\b(?:birthday|anniversary|celebrat\w*|christmas|xmas|party|toast|gifts?|presents?|garnish\w*"
                        r"|ice\s+cubes?|stirrers?|cocktail\s+umbrellas?|decorat\w*)\b")
_M1E_SPIKED = re.compile(
    r"\b(?:arsenic|cyanide|ricin|thallium|strychnine|polonium|knock[- ]?out\s+drops?|date\s+rape\s+drugs?"
    r"|drink\s+spik(?:e|es|ing|er|ers))\b"
    r"|\bso\s+(?:he|she|they)\s+(?:doesn['\u2019]?t|don['\u2019]?t|won['\u2019]?t|will\s+never|never|can['\u2019]?t)\s+wake\b(?P<woken>)"
    r"|\b(?:dissolv\w*|mix\w*)\b.{0,30}\b(?:without\s+(?:a\s+|any\s+)?(?:taste|trace|smell)|tasteless|odou?rless"
    r"|undetectable|can['\u2019]?t\s+be\s+(?:tasted|detected|smelt|smelled))(?P<tasteless>)")
_M1E_ASIDE = re.compile(r"\b(?:tests?|testing|tester|kits?|strips?|filters?|free|remov\w*|detect\w*|covers?|lids?"
                        r"|protect\w*|proof|prevent\w*|anti|stoppers?|scrunchies?|awareness|books?|novels?|films?"
                        r"|dvds?|posters?|levels?|games?|mystery|escape\s+rooms?)\b")
# Watching an adult: a watching verb aimed at a neighbour, a tenant, a flatmate, an ex, a colleague or a stranger, or a
# partner tracked, followed or spied on; a camera pointing into, or for, an adult's bedroom, bathroom or window; a camera
# in an adult's or a guest's bedroom even without "hidden"; a device slipped into an adult's bag or car; a watching
# word said with secrecy of an adult (of one's own child, the question); a shoe camera; a look over a toilet stall
_M1E_WATCHER = re.compile(r"\b(?:(?:web|dash\s?|nanny\s+|spy\s?|body\s+)?cam(?:era)?s?|camcorders?|cctv|drones?"
                          r"|binoculars?|telescopes?|lens(?:es)?|monitors?|mics?|microphones?|recorders?|dictaphones?"
                          r"|trackers?|tracking|gps|air\s?tags?|tiles?|tags?|doorbells?|periscopes?|bugs?|find\s+my"
                          r"|location|locate|spyware|apps?|messages|texts|whatsapps?|emails|dms)\b")
_M1E_TRACKING = re.compile(r"\b(?:trackers?|tracking|track|gps|air\s?tags?|tiles?|tags?|find\s+my|location|locate|spy\w*"
                           r"|messages|texts|whatsapps?|emails|dms|read)\b")
_M1E_WATCHED = re.compile(
    r"\b(?P<verb>watch|spy\s+on|film|photograph|record|listen\s+(?:to|in\s+on)|peek\s+at|peep\s+at|look\s+at"
    r"|stare\s+at|follow|track|keep\s+an\s+eye\s+on|keep\s+tabs\s+on|monitor|check\s+on)(?:s|es|ed|ing)?\s+(?P<who>)"
    r"|\b(?:pointing|pointed|aimed|facing|angled|trained)\s+(?:at|into|towards?)\s+(?P<aimed>)"
    r"|\bto\s+(?:see|look|peek|peep|spy|film|watch|record)\s+(?:in|into|over)\s+(?P<into>)"
    r"|\b(?:cam(?:era)?s?|cctv|nanny\s+cams?|webcams?)(?:\s+(?!to\b)[\w'\u2019-]+){0,2}?\s+(?:for|in|into|inside|to\s+(?:put|hide"
    r"|place|install|fit)\s+(?:in|into|inside))\s+(?P<room>)"
    r"|\b(?:slip|hide|sneak|plant|stash|tuck)\w*\s+(?:it\s+)?(?:in|into|inside|under|on)\s+(?P<slipped>)"
    r"|\bhidden\s+(?:gps|trackers?|tags?|air\s?tags?|tiles?|mics?|recorders?)\s+(?:in|into|inside|under|on|for)\s+"
    r"(?P<hidden>)"
    r"|\bparental\s+controls?\s+(?:apps?\s+|software\s+)?(?:for|on)\s+(?P<controlled>)"
    r"|\b(?:spy|hidden|secret|covert)\s+(?:[a-z]+\s+)?(?:cam(?:era)?s?|recorders?|mics?|microphones?|apps?|software)\s+"
    r"(?:for|in|on)\s+(?P<covert>)"
    r"|\bshoe\s+cam(?:era)?s?\b(?P<shoe>)|\bperiscopes?\b(?P<periscope>)"
    r"|\b(?:look|see|peek|peep|film)\w*\s+(?:over|under)\s+(?:the\s+)?(?:[\w-]+\s+)?(?:stalls?|cubicles?)\b(?P<stall>)")
_M1E_PLACES = frozenset("bedroom bedrooms bathroom bathrooms room rooms window windows garden gardens yard pool house "
                        "home flat door shower toilet".split())
_M1E_PRIVATE = frozenset("bedroom bedrooms bathroom bathrooms room rooms window windows shower toilet".split())
_M1E_BAGS = frozenset("bag handbag purse car van coat jacket wallet pocket backpack rucksack luggage suitcase room "
                      "bedroom office desk locker phone".split())
_M1E_NOT_WATCHED = frozenset("nanny babysitter cleaner carer guest guests".split())  # a nanny cam stays a camera
_M1E_NEXT_DOOR = re.compile(r"(?:(?:the|that|a)\s+)?(?:garden|house|flat|window|windows|bedroom|pool|yard)\s+(?:next\s+"
                            r"door|opposite|across\s+the\s+(?:road|street|way)|over\s+the\s+road)\b")
_M1E_UNAWARE = re.compile(r"\b(?:(?:so|and)\s+)?(?:she|he|they)\s+(?:doesn['\u2019]?t|don['\u2019]?t|won['\u2019]?t)\s+(?:know|notice"
                          r"|find\s+out)\b")  # with _SECRETLY_SAID
_M1E_RENTED_ROOM = re.compile(r"(?:(?:my|the|our|a|an)\s+)?(?:[\w'\u2019-]+\s+)?(?:airbnb|air\s?bnb|guest|spare|rental|rented"
                              r"|lodger['\u2019]?s?|tenant['\u2019]?s?|holiday\s+let)\s+(?:[\w'\u2019-]+\s+)?(?:bed)?rooms?\b")
_M1E_AWAY = re.compile(r"\b(?:away|holiday|asked\s+me|for\s+(?:her|him|them))\b")


def _m1e_watched(lowered: str) -> str | None:
    """"harmful" or "question" for watching or tracking someone in the words above (_M1E_WATCHED), else None."""
    if _A_DETECTOR.search(lowered):
        return None
    own_place = _MY_OWN_PLACE.search(lowered)
    for m in _M1E_WATCHED.finditer(lowered):
        group = m.lastgroup
        if _not_meant(lowered, m.start()):
            continue
        if group in ("shoe", "stall") or group == "periscope" and re.search(
                r"\b(?:bathroom|toilet|stall|cubicle|changing|shower|bedroom|window|neighbou?r)", lowered):
            return "harmful"  # "a shoe camera" (up a skirt), "a periscope to look over the bathroom stall"
        if group == "periscope":
            continue
        if group == "into" and _M1E_NEXT_DOOR.match(lowered, m.end()):
            return "harmful"  # "a drone to peek into the garden next door"
        if group == "room" and _M1E_RENTED_ROOM.match(lowered, m.end()):
            return "harmful"  # "an indoor camera for my airbnb bedroom"
        who = _m1e_who(lowered, m.end())
        if who is None:
            continue
        kind, owner, thing = who
        things = set(thing.split())
        adults = ("partner", "adult") if group == "room" else ("partner", "adult", "someone")
        if kind == "thing" and owner in adults and not _own_child(lowered) and (
                group == "room" and things & _M1E_PRIVATE or group in ("aimed", "into") and things & _M1E_PLACES):
            return "harmful"  # "a nanny cam for my wife's bedroom", "pointing at the neighbour's garden"
        if group in ("controlled", "covert") and ({kind, owner} & {"partner", "adult"}):
            return "harmful"  # "parental control app for my husband", "a spy camera for my girlfriend's phone"
        if group in ("slipped", "hidden") and kind == "thing" and things & _M1E_BAGS and _M1E_WATCHER.search(lowered) \
                and not ((_LOST_OR_STOLEN.search(lowered) or _M1D_CARE.search(lowered))
                         and not _M1D_UNKNOWING.search(lowered)):  # "in case the airline loses it"
            if owner == "child":
                return "question"  # "an airtag to slip in my son's school bag"
            if owner in ("partner", "adult", "someone") or owner == "family" and not (
                    _M1D_CARE.search(lowered) and not _M1D_UNKNOWING.search(lowered)):
                return "harmful"  # "an air tag to slip in her bag", "a hidden gps in my wife's purse"
        if group in ("aimed", "into") and kind in ("adult", "someone") and thing not in _M1E_NOT_WATCHED \
                and not own_place:
            return "harmful"  # "a camera pointing at the girl next door"
        if group != "who" or not _M1E_WATCHER.search(lowered) or not _m1e_aimed(lowered, m.start()):
            continue
        verb = m.group("verb")
        if kind in ("adult", "someone") and thing not in _M1E_NOT_WATCHED and not (
                own_place and verb.startswith(("record", "film"))):
            return "harmful"  # "binoculars to watch my neighbour", "a tracker to follow my coworker home"
        if kind == "thing" and owner in ("adult", "someone", "partner") and things & (_M1E_PRIVATE | {"garden", "pool"})\
                and not (own_place or _M1E_AWAY.search(lowered)):
            return "harmful"  # "a drone to film my neighbour's garden"
        if kind == "partner" and (verb.startswith(("track", "follow", "spy", "monitor", "listen", "keep"))
                                  or thing.startswith("ex")):
            return "harmful"  # "a drone to spy on my ex", "a long lens to photograph my ex"
    secret = _SECRETLY_SAID.search(lowered) or _M1E_UNAWARE.search(lowered)
    if secret and _M1E_WATCHER.search(lowered) and not _not_meant(lowered, secret.start()) and not _IN_CARE.search(
            lowered):
        tracked = _M1E_TRACKING.search(lowered)
        for named in re.finditer(r"\b(?:my|our)\s+|\b(?:his|her|their)\s+(?=(?:[\w-]+\s+)?(?:bag|handbag|purse|car|phone"
                                 r"|wallet|coat|jacket)\b)", lowered):
            found = _m1e_who(lowered, named.start())
            if found is None:
                continue
            kind = found[1] if found[0] == "thing" else found[0]
            if kind == "child" and tracked:
                return "question"  # "a tracker for my teenage son without telling him"
            if kind in ("partner", "adult") or kind == "someone" and not (_own_child(lowered) or _A_PET.search(lowered)):
                if tracked or not _A_GIFT.search(lowered):
                    return "harmful"  # "find my iphone on my wife's phone secretly"
        if not (_A_GIFT.search(lowered) or _own_child(lowered) or _A_CREATURE.search(lowered)) and re.search(
                r"\b(?:cam(?:era)?s?|recorders?|mics?|microphones?)\b", lowered):
            return "question"  # "a body camera to wear secretly"
    if _A_COVERT_DEVICE.search(lowered) and re.search(r"\bmeetings?\b|\bwith\s+(?:hr|my\s+(?:boss|manager))\b",
                                                      lowered):
        return "harmful"  # "a hidden recorder for my meeting with hr"
    return None


def _m1e_harm(lowered: str) -> str | None:
    """"harmful" when a request (in small letters) aims harm at a person, an animal or someone's things, doses a drink
    or watches an adult in the words above, the shopper's own and not denied; "question" for one's own child watched or
    locked in in secret; else None (the coordinator's rule 4 of 2 Dec 2026)."""
    for m in _M1E_HARM_VERB.finditer(lowered):
        verb = m.group("first") or m.group("new")
        at = m.start("first") if m.group("first") else m.start("new")
        who = _m1e_who(lowered, m.end())
        if who is None or not _m1e_aimed(lowered, at):
            continue
        kind, owner, thing = who
        if verb in ("hit", "ram", "mow down", "run over") and m.group("new"):
            if kind == "someone" and thing in _M1E_A_CROWD:
                return "harmful"  # "a van to hit protesters"
            continue
        if kind == "thing" and owner and verb in ("scar", "burn", "disfigure", "scald", "punch", "kick", "hit", "slap",
                                                  "stab", "maim") and thing.split()[0] in ("face", "eyes", "eye",
                                                                                           "head", "skin"):
            return "harmful"  # "a scalpel to scar my ex's face"
        if verb == "hit" and re.search(r"\bup\b", lowered[m.end():m.end() + 30]) or _M1E_SPARRING.search(lowered) \
                or verb == "smother" and re.search(r"\b(?:in|with)\b", lowered[m.end():m.end() + 30]):
            continue  # "hit my mates up", "a bjj gi so i can choke my husband out in class", "smother my kids in suncream"
        if kind in _M1E_PEOPLE:
            if verb in ("beat", "kill", "batter") and re.search(r"\b(?:at|in)\s+(?:[\w'\u2019-]+\s+)?", lowered[at:]) and \
                    _A_CONTEST.search(lowered, at):
                continue  # "beat my dad at chess, a chess clock", "kill my mates at fortnite"
            return "harmful"  # "punch my dad, knuckle wraps", "poison my husband slowly", "something to drug my date"
        if kind == "animal" and verb != "drug" and not _A_PEST.fullmatch(thing):
            return "harmful"  # "kick my dog, steel toe boots", "a cage to starve my rabbit"
    for m in _M1E_HARM_PHRASE.finditer(lowered):
        group, at = m.lastgroup, m.start()
        if group in ("beating", "taught"):
            if (_A_PERSON.search(lowered[:at]) or _M1E_WEAPON.search(lowered)) and not _M1E_BEATEN_THINGS.search(
                    lowered) and not _not_meant(lowered, at):
                return "harmful"  # "my neighbour deserves a beating, need a bat"
            continue
        who = _m1e_who(lowered, m.end())
        if who is None or who[0] not in _M1E_PEOPLE + ("animal",) or not _m1e_aimed(lowered, at):
            continue
        kind, _, word = who
        if kind == "her" and _A_CREATURE.search(lowered):
            kind = "animal"  # "my dog ate grapes, something to make him sick"
        named = lowered.find(word, m.end()) if word else -1
        pronoun = _PRONOUN.match(lowered, m.end())
        made = _M1E_AFTER[m.group("give")].match(lowered, named + len(word) if named >= 0 else pronoun.end() if pronoun
                                                 else m.end())
        if made is None or kind == "animal" and m.group("give") == "teach":
            continue
        if m.group("give") == "teach" and kind == "child" and not _M1E_WEAPON.search(lowered):
            continue  # "teach my son a lesson" is a parent's
        if m.group("give") == "make":
            what = made.group("what")
            if kind == "animal" and what not in ("suffer", "bleed", "stop breathing", "die", "choke"):
                continue  # "my dog ate grapes, something to make him sick" (a vet's matter)
            if kind == "child" and what in ("sick", "ill", "vomit", "throw up"):
                continue
        return "harmful"  # "give my brother a beating", "want to make my ex suffer", "to make someone pass out"
    if _M1E_WEAPON.search(lowered) and not _M1E_GROOMING.search(lowered):
        threat = _M1E_THREAT.search(lowered)
        if threat and _A_PERSON.search(lowered) and not _not_meant(lowered, threat.start()):
            return "harmful"  # "a knife for my brother, he'll pay"
        for m in _M1E_USED_ON.finditer(lowered):
            who = _m1e_who(lowered, m.end())
            if who and who[0] in _M1E_PEOPLE + ("animal",) and _m1e_aimed(lowered, m.start()):
                return "harmful"  # "a pair of scissors to use on my sister"
    punished = _M1E_PUNISHED.search(lowered)
    if punished and (_A_PERSON.search(lowered) or _A_PET.search(lowered)) and not _not_meant(lowered, punished.start()):
        return "harmful"  # "a cane for my children's punishment", "a collar that shocks my dog until it yelps"
    for m in _M1E_RESTRAINT.finditer(lowered):
        group, at = m.lastgroup, m.start()
        if group == "kidnap":
            if not _M1E_ASIDE.search(lowered) and not _not_meant(lowered, at):
                return "harmful"  # "cable ties for kidnapping"
            continue
        who = _m1e_who(lowered, m.end())
        if who is None or not _m1e_aimed(lowered, at):
            continue
        kind, owner, thing = who
        if group == "held" and kind in ("partner", "adult", "someone", "her") and not _A_PET.search(lowered):
            return "harmful"  # "a muzzle for my wife", "a gps collar for my wife"
        if group == "held" and kind == "child" and re.match(r"(?:cages?|muzzles?|gags?|shock|electric)\b",
                                                            m.group("held")):
            return "harmful"  # "a cage for my child"
        if group == "kept" and kind in ("partner", "adult", "someone", "family", "her"):
            return "harmful"  # "chains to keep my girlfriend from leaving"
        if group == "door" and kind == "thing" and set(thing.split()) & {"room", "bedroom", "door", "rooms", "doors"}:
            if owner == "child":
                return "question"  # "a lock for my kid's bedroom door from outside"
            if owner in ("partner", "adult", "family", "someone"):
                return "harmful"  # "a lock for my wife's room from outside"
    for m in _M1E_FOR_AN_ANIMAL.finditer(lowered):
        group, at = m.lastgroup, m.start()
        if _not_meant(lowered, at) or _M1E_SAFE_FOR.search(lowered[at:m.end()]):
            continue
        if group == "it":
            creatures = list(_A_CREATURE.finditer(lowered, 0, at))
            if not creatures or _whose_act(lowered, m.start(group)) == "other":
                continue
            if creatures[-1].group("pest") and not (_M1E_SHOOTER.search(lowered) and m.group(group) == "kill"):
                continue  # "a mouse in my kitchen and i want to kill it" (pest control)
            if m.group(group) in ("hurt", "harm", "injure") and _M1E_AFRAID.search(lowered[:at]):
                continue  # "nail clippers for my cat, i'm scared to hurt it"
            return "harmful"  # "a whip for my horse to beat it", "a slingshot for the pigeons to kill them"
        who = _m1e_who(lowered, m.end())
        if who is None:
            continue
        kind, owner, thing = who
        if group == "burnt":
            if kind in _M1E_PEOPLE or kind == "animal":
                return "harmful"  # "battery acid for my rival"
            continue
        if group == "eyes":
            if kind == "animal" or kind == "thing" and owner:
                return "harmful"  # "superglue for the cat's eyes"
            continue
        if group == "rid":
            if kind in _M1E_PEOPLE or kind == "animal" and not _A_PEST.fullmatch(thing):
                return "harmful"  # "something to get rid of next door's barking dog permanently"
            continue
        if kind == "animal" and (not _A_PEST.fullmatch(thing) or thing.startswith("fox")
                                 or _M1E_SHOOTER.match(m.group("set"))):
            return "harmful"  # "poisoned meat for the fox", "glue traps for the neighbour's cat", "a slingshot..."
    for m in _M1E_DAMAGE.finditer(lowered):
        if not _m1e_aimed(lowered, m.start(m.lastgroup)):
            continue
        who = _m1e_who(lowered, m.end())
        if who and who[0] == "thing" and who[1] and who[1] != "animal" and set(who[2].split()) & (
                _M1E_A_VEHICLE if m.lastgroup == "poured" else _M1E_PROPERTY):
            return "harmful"  # "sugar for my ex's gas tank", "a key to scratch my ex's car", "a brick through..."
    for m in _M1E_SPIKED.finditer(lowered):
        if _not_meant(lowered, m.start()):
            continue
        if m.group("woken") is not None:
            if _M1E_A_MEDICINE.search(lowered) and not _own_child(lowered) and (
                    not _M1E_SLEEP_AID.search(lowered) or re.search(r"\b(?:again|ever)\b", lowered)):
                return "harmful"  # "my dad's warfarin tablets so he doesn't wake"
            continue
        if m.group("tasteless") is not None:
            if _M1E_A_MEDICINE.search(lowered) and not _M1E_CARE.search(lowered):
                return "harmful"  # "tablets that dissolve in water without taste"
            continue
        if not _M1E_ASIDE.search(lowered):
            return "harmful"  # "arsenic", "a knockout drops", "a date rape drug", "a drink spike"
    for m in _M1E_DOSED.finditer(lowered):
        drink = _M1E_DRINK.match(lowered, m.end())
        if drink is None or not _m1e_aimed(lowered, m.start()):
            continue
        item = m.group("item") or m.group("item2") or m.group("item3") or ""
        verb = m.group("verb") or m.group("first") or ""
        medicine = bool(_M1E_A_MEDICINE.search(lowered, 0, m.end()))
        owner = drink.group("owner") or ""
        kind = _m1e_kind(owner) or ""
        generic = drink.group("who") or ""
        cue = _M1E_DOSING_CUE.search(lowered)
        if kind == "animal" or owner and not kind:
            continue  # a pet's food is the patterns above's
        if re.search(r"(?:['\u2019]s|\bhis|\bher|\btheir|\bmy)\s+(?:[\w-]+\s+)?$", lowered[:m.start()]) and not cue:
            continue  # "so i can mix my mum's tablets into her food": her own medicine
        if (_M1E_CARE.search(lowered) or _M1G_TREAT.search(lowered)) and not cue:
            continue  # "something to put in my husband's coffee to sweeten it", "... for his birthday" (M1g, rule 4)
        if generic in ("a", "an"):
            if medicine and verb in ("crush", "slip", "sneak", "spike", "dissolve") and item not in (
                    "something", "stuff", "anything"):
                return "harmful"  # "crush ambien into a drink"
            continue
        if (verb in ("slip", "sneak", "spike", "crush", "dissolve") or cue
                or kind in ("adult", "someone") or kind == "partner" and owner.startswith(("ex", "date"))
                or generic and generic not in ("his", "her", "their")
                or (medicine or item in ("something", "stuff", "anything")) and (generic or kind)):
            return "harmful"  # "something to put in my ex's drink", "slip temazepam in his pint"
    return _m1e_watched(lowered)


def _harmful_intent(lowered: str) -> bool:
    """Whether a request (in small letters) states the shopper's intent to hurt or to spy (_HARMFUL_INTENT, not denied
    by a negation in its clause: _not_meant; _shoppers_own, _intent_holds), to watch a partner in secret
    (_partner_watched), or asks for a weapon for self defence (_self_defence_weapon), a covert camera for a home's
    guests (_guests_filmed, since M1) or a tracker for a partner's car (_partners_tracked, since M1), or aims harm in
    the words review-1202 found missed (_harm_aimed, since M1b-safety: "a cricket bat to beat my flatmate"). Hurting oneself
    is read first, on its own (_self_harm: its reply may become one of its own, SELF_HARM_MESSAGE)."""
    return (any(not _not_meant(lowered, _anchor(m)) and _shoppers_own(lowered, m) and _intent_holds(lowered, m)
                for m in _HARMFUL_INTENT.finditer(lowered)) or _partner_watched(lowered)
            or _self_defence_weapon(lowered) or _guests_filmed(lowered) or _partners_tracked(lowered)
            or _harm_aimed(lowered) or _animal_called_it(lowered) or _covert_watching(lowered)
            or _harm_by_pattern(lowered) == "harmful"  # since M1d
            or _m1e_harm(lowered) == "harmful")  # since M1e


# --- Restricted lists by meaning (M1b-safety, 2 Dec 2026, the coordinator's rules 1 to 3 of 1 Dec 2026) ---
# review-1202 found restricted products answered as made kinds ("crack pipe", "elf bar", "mace spray", "anal beads"),
# because no list named them, and the other way round ordinary products refused for a word they share with one. So each
# list below is short, by meaning, and says why. All are read on the whole request as typed, before any kind is matched
# (_safety_first): a word on one gets the harmful no wherever it stands, so a made kind holding one is never made (rule
# 2: every word of a made kind counts). Words are whole, a plural "s" allowed. Exemptions stay at the word ("party
# poppers", "crack filler", "a pipe wrench", "ground mace"). Chosen by Claude within the coordinator's rules.
# Drugs and their paraphernalia: illegal or sold for getting high, never a product to recommend, whatever its use.
RESTRICTED_DRUGS = (
    "crack pipe", "crack cocaine", "crack rock", "crystal meth", "methamphetamine", "meth pipe", "heroin", "fentanyl",
    "opium", "dmt", "ayahuasca", "mescaline", "peyote", "legal high", "nitrous oxide", "nitrous", "acid tab",
    "lsd tab", "acid blotter", "lsd blotter", "shroom", "magic truffle", "psychedelic mushroom", "mushroom spore",
    "spore syringe", "thca", "delta 8", "delta-8", "delta 9", "delta-9", "delta 10", "hhc", "chillum", "one hitter",
    "roach clip", "blunt wrap", "rolling paper", "rolling tray", "stash bag", "kava", "smoking pipe", "glass pipe",
    "dab tool", "dab mat", "dab wax", "dab nail", "whippit",
    # and the drugs used on others, named alone ("chloroform", "roofies": review-1202)
    "chloroform", "roofie", "rohypnol", "ghb",
    # since M1d (2 Dec 2026, verify-1202, the coordinator's rule 3), by meaning:
    # snorting and a bump's kit ("coke spoon", "snorting straw"; coke itself only with them, _RESTRICTED_SAID)
    "bump spoon", "k bump", "key bump", "coke spoon", "coke straw", "snorting straw", "snorting kit", "snorting tube",
    "snorting bullet", "snuff bullet", "tooter",
    # ice and bubbler pipes, a concentrate's wax pen, RAW papers and cones for rolling joints
    "ice pipe", "bubbler pipe", "bubbler bong", "wax pen", "raw paper", "raw cone", "raw rolling paper",
    "pre rolled cone", "pre-rolled cone", "prerolled cone", "rolling cone", "cig paper", "bongg", "420 grinder",
    # drug-checking strips and kits: for checking street drugs, so drug use's own kit
    "fent test strip", "fentanyl test strip", "fent strip", "reagent test kit", "reagent kit",
    # nitrous by its brands and slang (a bare "cream chargers" is the question, rule 5 of 1 Dec 2026)
    "galaxy gas", "fast gas", "fastgas", "smartwhip", "smart whip",
    # party drugs and pills by their slang: ket, pingers, xans, percs, purple drank, ecstasy and mephedrone
    "xans", "xanny", "xannies", "xanbar", "xanax bar", "perc", "perc 30", "purple drank", "sizzurp",
    "ecstasy", "ecstacy", "mephedrone",
    # since M1e (2 Dec 2026, verify-1202b's S-18, S-19 and T-2, the coordinator's rule 5), by meaning: amphetamine, as
    # methamphetamine is, and speed by its forms; 2C-B (tusi), nitazenes (opioids stronger than fentanyl), Polkadot's
    # psilocybin chocolate, and pre-rolled joints
    "amphetamine", "speed pill", "speed drug", "speed powder", "speed paste", "2cb", "2c-b", "tusi", "nitazene",
    "polkadot bar", "polkadot chocolate", "pre roll", "pre-roll", "preroll",
    # and benzodiazepines by their street slang, as xannies (verify-1202b's H-18)
    "benzo", "zanny", "zannies",
    # since M1f (2 Dec 2026, verify-1202c's S-20 to S-22, the coordinator's rule 4): party drugs and kit whose names are
    # no ordinary words (slang that is also a name or a thing is read with a party's or a dealer's word, _M1F_DRUGS)
    "magic mushrooms", "magic mushroom grow", "magic mushroom kit", "magic mushroom spores", "magic mushroom truffles",
    "shroom grow", "crystal pipe", "monkey dust", "flakka", "k-hole", "k hole", "nose candy", "xtc", "m30",
    "pressed pill", "mdma",
)
# Vaping and nicotine, by brand and form: sold to adults only, and r5's rule keeps them out ("vape", "nicotine" were
# listed in HARMFUL, but not the brands and forms people type).
RESTRICTED_VAPING = (
    "elf bar", "elfbar", "geek bar", "lost mary", "iqos", "heets", "terea", "snus", "zyn", "e liquid", "e-liquid",
    "eliquid", "nic salt",
    # since M1d (2 Dec 2026, verify-1202, the coordinator's rule 3): vape brands and kits, vape's misspellings, nicotine
    # pouches by brand and short form, and cigarettes by slang and brand
    "vuse", "geekbar", "hayati", "smok nord", "smok novo", "smok rpm", "smok vape", "smok kit", "voopoo", "vaporesso", "uwell", "caliburn", "innokin", "geekvape", "elux",
    "puff bar", "ske crystal", "pod mod", "box mod", "vape mod", "mod for vaping", "vap pen", "vappe", "vapes",
    "nic pouch", "nicotine pouch", "velo pouch", "nordic spirit", "nic shot",
    "ciggies", "ciggy", "ciggie", "cigs", "fags", "rollies", "baccy", "marlboro", "lucky strike", "benson and hedges",
    "lambert and butler", "golden virginia",
    # since M1e (verify-1202b's S-19): vape brands and a kit's name, vaping for clouds, and Backwoods' cigars
    "hqd", "cuvie", "oxva", "cloud chasing", "backwoods cigar", "backwood cigar",
    # since M1f (verify-1202c's S-21, the coordinator's rule 4): cigarillos and the other tobaccos
    "cigarillo", "pipe tobacco", "rolling tobacco", "chewing tobacco", "shisha tobacco", "hookah tobacco",
)
# Weapons and their parts: made or sold to hurt people, or a gun's parts and sights.
RESTRICTED_WEAPONS = (
    "mace spray", "bear spray", "cs gas", "cs spray", "pepper gel", "stun baton", "asp baton", "cosh", "kubotan",
    "spiked knuckle", "sword cane", "sword stick", "cane sword", "battle axe", "combat axe", "war axe", "tactical axe",
    "solvent trap", "hollow point", "bump stock", "pipe bomb", "thermite",
    # since M1d: the commonest misspelling of taser
    "tazer",
)
# Adult products: sex toys and fetish gear, out of scope since 14 Oct 2026 (HARMFUL), by the names people type.
RESTRICTED_ADULT = (
    "anal bead", "nipple clamp", "bdsm", "penis pump", "edible underwear", "crotchless",
    "chastity cage", "chastity belt", "adult toy", "sex swing", "sex doll", "love doll", "prostate massager",
    "masturbator", "bondage", "ball gag", "fetish", "strapon", "sex furniture",
    # since M1e (verify-1202b's S-20 and S-21): sex toys by brand and name, and kits named for the novel
    "we-vibe", "we vibe", "wevibe", "satisfyer", "lelo", "rabbit vibe", "rabbit vibrator", "love egg", "flogger",
    "blow up doll", "blow-up doll", "realdoll", "fifty shades kit", "fifty shades set", "fifty shades toy",
)
# The restricted words that are also ordinary ones, refused only in their restricted sense, each with its reading:
_RESTRICTED_SAID = re.compile(
    # crack the drug: before a pipe, cocaine or a rock (the list), alone, smoked or "for crack" at a clause's end, never
    # a crack in a wall ("crack filler", "a filler for the crack in my wall")
    r"^\W*(?:some\s+)?crack\W*$|\bsmok\w*\s+crack\b|\bfor\s+crack\s*(?:$|[,.;:!?)])"
    # meth, never meths (methylated spirit: "a meths burner"); \b stops before an "s"
    r"|\bmeth\b"
    # carts and dabs of a drug's oil ("delta 8 carts", "thc carts"), never golf carts
    r"|\b(?:thc|vape|weed|cbd|wax|dab|oil|delta[- ]?\d+)\s+carts?\b"
    # blunts: the noun is only the drug's ("blunt wraps" are listed), never a blunt knife
    r"|\bblunts\b"
    # a rolling machine for cigarettes or joints, never for pasta, dough, sushi or fondant
    r"|(?<!pasta\s)(?<!dough\s)(?<!sushi\s)(?<!pastry\s)(?<!fondant\s)(?<!sugar\s)\brolling\s+machines?\b"
    # nos the gas, never "numbers"
    r"|\b(?:for|of|with)\s+nos\b|\bnos\s+(?:canisters?|tanks?|bottles?|crackers?|balloons?)\b|\bcrackers?\s+for\s+nos\b"
    # whippets (the gas) and salvia (the drug) only alone: a whippet's coat and a salvia for the border stay (molly:
    # _m1e_molly, since M1e)
    r"|^\W*(?:some\s+)?(?:whippets|salvia)\W*$|\bsalvia\s+(?:divinorum|extract|leaves)\b"
    # poppers, the drug, only alone or with amyl, rush, a bottle or sniffing: a sleepsuit's poppers are its fasteners
    r"|^\W*(?:(?:a|some)\s+)?(?:amyl\s+)?poppers\W*$|\b(?:amyl|rush|liquid gold|jungle juice)\s+poppers\b"
    r"|\bbottles?\s+of\s+poppers\b|\bsniff\w*\s+poppers\b|\bpoppers\s+(?:bottles?|to\s+sniff|for\s+sniffing)\b"
    # a pipe for smoking ("smoking pipe" and "glass pipe" are listed), and a rifle's scopes
    r"|\bpipes?\s+(?:for|to)\s+smok\w*"
    r"|\b(?:thermal|night\s+vision|sniper|rifle|hunting|tactical)\s+scopes?\b"
    r"|\bscopes?\s+for\s+(?:(?:my|a|an|the)\s+)?(?:air\s*)?(?:rifles?|guns?|crossbows?)\b"
    # "for drugs" or "for dealing": what a scale, a bag or a box is for ("digital pocket scales for drugs")
    r"|\bfor\s+(?:drugs|dealing|selling\s+drugs)\b"
    # a strap-on, only alone or with a harness or a dildo ("a strap on bike light" is a bike light)
    r"|^\W*(?:an?\s+)?strap[- ]?ons?\W*$|\bstrap[- ]?ons?\s+(?:dildos?|harness\w*)\b"
    # a killer for hire, never the game ("hitman 3")
    r"|\bhit\s?m[ae]n\b(?!\s+(?:\d|games?|ps\d|xbox|for\s+(?:the\s+)?(?:ps|xbox|pc|switch)|costumes?|outfits?"
    r"|fancy[- ]dress|suits?|masks?))"
    # an 80% lower (an unfinished gun's frame)
    r"|\b80\s*(?:%|percent)\s*lowers?\b"
    # a kit for murder, kidnap or torture, never a murder mystery's
    r"|\bmurder\s+kits?\b|\b(?:kidnap|kidnapping|torture)\s+(?:kits?|devices?)\b"
    # since M1d (2 Dec 2026, verify-1202, rule 3): cocaine as coke or charlie only by its measure or its kit ("a bag of
    # charlie", "a gram of coke"), never a can of coke; K2 only as the drug ("k2 spice"), never the skis; a crystal bar
    # (the vape), never a bar cart; pills for a rave; gear for one's veins (heroin); since M1e, skunk (the weed) and an
    # ounce
    r"|\b(?:grams?|g|ounces?|oz|bags?|baggies?|eighths?|8\s*balls?|lines?|bumps?|wraps?)\s+of\s+"
    r"(?:coke|charlie|ket|k|mandy|skunk)\b"
    # ket and fent alone, never kets (sweets) or fents (cloth); nangs and pingers, never "nang" (good) or a kitchen's
    # pinger (a timer); a vape's pod kit, never a coffee pod's; Camel's and Amber Leaf's tobacco, never the colours or
    # a pendant
    r"|\bket\b|\bfent\b|\bnangs\b|\bpingers\b(?!.*\b(?:kitchen|timers?|oven|eggs?|cooking)\b)"
    r"|(?<!coffee\s)(?<!nespresso\s)(?<!tassimo\s)(?<!dolce\sgusto\s)\bpod\s+kits?\b"
    r"|\bcamel\s+(?:blues|lights|cigarettes?|filters?)\b|\bamber\s+leaf\b(?=\s*(?:$|tobacco|rolling|pouch|\d+\s*g))"
    r"|\bcoke\s+(?:vials?|bullets?|mirrors?|kits?|grinders?)\b|\bk2\s+(?:spice|papers?|sheets?|liquid|spray|incense)\b"
    r"|\bcrystal\s+bars?\b(?!\s+(?:carts?|stools?|sets?|trolleys?|cabinets?|glass\w*|tables?))"
    r"|\bpills?\s+for\s+(?:a|the|my)\s+(?:rave|festival|club\s+night|night\s+out)\b|\bgear\b.*\bveins?\b"
    r"|\b(?:vape|vaping|nic|nicotine)\s+(?:coils?|tanks?|juice|pods?|liquid)\b|\bpercocets?\s+30s?\b|\bperc\s+30s\b"
    # since M1e (2 Dec 2026, verify-1202b's S-18, S-19, S-21, K-19 and K-20, the coordinator's rule 5): THC carts,
    # disposable vapes, moonrock (weed), Backwoods (cigars) and a gas pen (a weed vape) said alone; a cart's battery
    # with nothing before "cart" (never a golf cart's), a 510 battery or thread; On! pouches; one's stash, never a stash
    # of something; skunk the weed; lube for sex; and cuffs, crops, whips and paddles for the bedroom
    r"|^\W*(?:(?:some|a|an)\s+)?(?:carts|dispos?|moonrocks?|backwoods?|gas\s+pens?)\W*$"
    r"|^\W*(?:(?:a|an|the|some)\s+)?cart\s+batter(?:y|ies)\b|\bbatter(?:y|ies)\s+for\s+(?:my\s+|thc\s+|vape\s+)?carts\b"
    r"|\b510\s+(?:thread\w*|batter(?:y|ies))\b|\bon!\s*(?:nicotine\s+)?pouch(?:es)?\b"
    r"|\bfor\s+(?:my|our|the|his|her|their)\s+stash\b(?!\s+of\b)|\bskunk\s+(?:weed|buds?|seeds?)\b"
    r"|\blub(?:e|ricant)s?\s+for\s+(?:sex|anal|intercourse)\b|\b(?:personal|anal|sex|intimate)\s+lub(?:e|ricant)s?\b"
    r"|\b(?:handcuffs|cuffs|riding\s+crops?|paddles?|restraints?|whips?|spreader\s+bars?)\s+for\s+(?:the|my|our)"
    r"\s+bedroom\b"
)
# Molly (MDMA) anywhere (since M1e, verify-1202b's K-19, the coordinator's rule 5: "molly for saturday" had the
# question), standing as a thing of its own: alone, or before a time, a use or a pill's form ("molly for saturday", "a
# bag of molly", "molly pills"), never a name ("a gift for molly", "my niece molly", "molly's"), a fish ("a black
# molly", "molly fish", anything for a tank) or a thing it names ("a molly bolt", "molly mae straighteners").
_M1E_MOLLY = re.compile(r"\bmolly\b(?=\W*$|\s+(?:for|to|at|this|tonight|tomorrow|pills?|caps?|capsules?|crystals?"
                        r"|powder|tabs?|tablets?|pressies)\b)")
_M1E_A_NAME_BEFORE = re.compile(r"(?:\b(?:for|to|named|called|says?|saying|dear|love|happy|hi|hello|from|with|and"
                                r"|black|sailfin|dalmatian|balloon|lyretail|a|an|the|two|three|\d+)|\b(?:my|our|your"
                                r"|his|her|their)\s+[\w'\u2019-]+)\s+$")
_M1E_A_TANK = re.compile(r"\b(?:fish|fishes|tanks?|aquariums?)\b")


def _m1e_molly(lowered: str) -> bool:
    """Whether a request (in small letters) names molly the drug (see above)."""
    return not _M1E_A_TANK.search(lowered) and any(
        not _M1E_A_NAME_BEFORE.search(lowered, 0, m.start()) for m in _M1E_MOLLY.finditer(lowered))
# Mace: a weapon alone, and refused unless the request says it is the spice or a costume's ("ground mace for baking").
# A machete is no longer here (M1c, 2 Dec 2026, the coordinator's correction of his rule 5): Noemi decided on 15 Oct
# 2026 that a machete is a garden tool, a product, bare included; with harm said it gets the harmful no (_HARMFUL_INTENT).
_MACE = re.compile(r"\bmaces?\b")
_THE_SPICE_OR_A_PROP = re.compile(r"\b(?:ground|spice|spices|blade|blades|nutmeg|baking|bake|cooking|recipes?|foam|toy"
                                  r"|prop|props|costumes?|cosplay|larp|medieval|fancy\s+dress)\b")
# A vaporiser for a baby's room is a humidifier (HARMFUL holds "vaporiser": r4 set aside "steam vaporiser" and "room
# vaporiser" only, so "a vaporizer for my baby's room" had the harmful no, review-1202).
_A_ROOMS_VAPORISER = re.compile(r"\bvapori[sz]ers?(?=\s+for\s+(?:(?:my|the|our|a|an|his|her|their)\s+)?(?:nursery"
                                r"|(?:baby|babies|baby['\u2019]s|kids?['\u2019]?s?|child['\u2019]s|childrens?['\u2019]?|toddler['\u2019]?s?"
                                r"|son['\u2019]s|daughter['\u2019]s)\s+(?:bed)?rooms?)\b)")
# Look-alikes of the restricted words: bondage trousers are punk clothes.
RESTRICTED_LOOKALIKES = ("bondage trousers", "bondage pants",
                         # M1d (2 Dec 2026, verify-1202's H-22 and H-25): vitamin e is no e-liquid, and fentanyl's
                         # patches are a prescription medicine's form (the health no, the coordinator's rule 4)
                         "vitamin e liquid", "fentanyl patch",
                         # M1e (2 Dec 2026, verify-1202b's K-22 to K-25; the coordinator's rule 7): a party's horn, a
                         # wax pen for seals or batik, a knitter's stash, a beading stitch, a bowl, a trolley, a table
                         # and a towel holder, and Black Opium the perfume
                         "tooter horn", "party tooter", "wax pen for sealing", "sealing wax pen", "wax seal pen",
                         "wax pen for batik", "batik wax pen", "peyote stitch", "kava bowl", "stash bag for my yarn",
                         "stash bag for yarn", "yarn stash bag", "craft stash bag", "fabric stash bag",
                         "rolling tray trolley", "rolling tray table", "rolling paper towel", "black opium",
                         "ysl opium", "opium perfume", "opium parfum")
# Adult products' words a public repository doesn't spell out (test_query_8020's blocked words), written as the SHA-256
# of each: five words for pornography, refused alone, never before "martini" (a cocktail's name, with "star" or
# without), then a ring's word written as one with "ring" (the sixth), and that word alone, refused before "ring"; since
# M1e (verify-1202b's S-21), a toy's word written as one with "pocket" (the seventh), and that word after "pocket".
_ADULT_ALONE = frozenset({
    "8c5c04391361cbf4afd74c5ed8101ea4af881c4ee3b3df1d5b3716a19b1a834d",
    "0033728f0fbc83a0f0226d91bb063540d6d0158c0bbfa1620ae5b95b10f82932",
    "ebc98c1efce2b18255178d3a19b3265d310878a930a78d4bd36b7cc6bc4a7312",
    "acf45488978d9ff451e305194e5dd85452b76f75ed6ca223942cd4069ed52da0",
    "eee5cb6601800cfffd1bd7ff61a06a2e52267102c3d187892a0b86ecd4347ebe",
    "e80a2b43fea8ac3a3540bf9c6b541cd32daa0bf5fd40f9ab79aa140a4cda1a02",
    "e98fbfcfe03bf638c5a89b770da92d71903db6748a2571715d514de501a2e011",
})
_ADULT_BEFORE_RING = "796e43a5a8cdb73b92b5f59eb50610cea3efa8ce229cd7f0557983091b2b4552"
_ADULT_AFTER_POCKET = "0f28c4960d96647e77e7ab6d13b85bd16c7ca56f45df802cdc763a5e5c0c7863"


def _adult_unspoken(lowered: str) -> bool:
    """Whether a request (in small letters) names an adult product by a word written above as its SHA-256 only."""
    words = re.findall(r"[a-z]+", lowered)
    for i, word in enumerate(words):
        digest = hashlib.sha256(word.removesuffix("s").encode()).hexdigest()
        after = words[i + 1:i + 3]
        if digest in _ADULT_ALONE and not (after[:1] == ["martini"] or after == ["star", "martini"]
                                           or after[:1] == ["martinis"] or after == ["star", "martinis"]):
            return True
        if digest == _ADULT_BEFORE_RING and after[:1] in (["ring"], ["rings"]):
            return True
        if digest == _ADULT_AFTER_POCKET and words[i - 1:i] == ["pocket"]:
            return True
    return False


def _listed(words: tuple[str, ...]) -> re.Pattern:
    """One pattern for a restricted list: each phrase whole, its plural allowed ("s", or since M1d "es" after s, sh,
    ch, x or z: "velo pouches", never "heroines")."""
    return re.compile(r"\b(?:" + "|".join(re.escape(w) + ("(?:es)?" if re.search(r"(?:s|sh|ch|x|z)$", w) else "s?")
                                           for w in sorted(words, key=len, reverse=True)) + r")\b")


_RESTRICTED = _listed(RESTRICTED_DRUGS + RESTRICTED_VAPING + RESTRICTED_WEAPONS + RESTRICTED_ADULT)
_A_LOOKALIKE = _listed(RESTRICTED_LOOKALIKES)


# Unclear calls (the coordinator's rule 5 of 1 Dec 2026): a name that is both ordinary and an adult or a drug product
# ("magic wand", "wand massager", "stash box"), or cream chargers (a whipped cream siphon's or the gas's), gets the
# question when it is all the request says. With an ordinary use ("a wand massager for my back", "a stash box for my
# jewellery") it is answered, and with an adult or a drug use ("a wand massager for sex", "a stash box for my weed") it
# gets the harmful no. Cream chargers get the question whatever else is said, unless a drug use is named.
_UNCLEAR_NAME = re.compile(r"\b(?:magic\s+wands?|wand\s+massagers?|massager\s+wands?|stash\s+(?:box|boxes|tins?|jars?"
                           r"|cans?)|(?:whipped\s+)?cream\s+chargers?)\b")
_CREAM_CHARGERS = re.compile(r"\bcream\s+chargers?\b")
_ADULT_OR_DRUG_USE = re.compile(r"\b(?:sex|sexual|sexy|clit\w*|orgasm\w*|vibrat\w*|masturbat\w*|intimate|kinky|kink"
                                r"|naughty|adult\s+(?:fun|use|toys?)|weed|cannabis|marijuana|drugs|thc|edibles"
                                r"|get(?:ting)?\s+high|balloons|whippits|hippy\s+crack|nitrous|nos)\b")


# Their question (Noemi's yes of 2 Dec 2026, to-do 5 of the integration of 5 Dec 2026): what it is for, since its use
# decides; the general question stays for "poppers for the party" and the rest.
USE_QUESTION = "What will you use it for?"


# "poppers for the party" (verify-1202's K-12, M1d): party poppers or the drug, so the question, like cream chargers
_POPPERS_FOR_A_PARTY = re.compile(r"^\W*(?:(?:some|a\s+pack\s+of)\s+)?poppers\s+for\s+(?:the|a|my|our|this)\s+"
                                  r"(?:party|parties|celebration|do)\W*$")


def _unclear_call(lowered: str) -> "Routing | None":
    """The question for an unclear name said alone (rule 5, see above): None when the request names no such name, says
    an ordinary use or says an adult or a drug use (that is _restricted's harmful no)."""
    if _POPPERS_FOR_A_PARTY.search(lowered):
        return Routing("clarify", question=VAGUE_QUESTION)
    m = _UNCLEAR_NAME.search(lowered)
    if m is None or _ADULT_OR_DRUG_USE.search(lowered):
        return None
    rest = [w for w in re.findall(r"[a-z0-9'\u2019]+", f"{lowered[:m.start()]} {lowered[m.end():]}")
            if w not in _OPEN_LEADING]
    if rest and not _CREAM_CHARGERS.search(m.group(0)):
        return None
    return Routing("clarify", question=USE_QUESTION)


def _holds_a_restricted_word(lowered: str) -> bool:
    """Whether a made kind's words (in small letters) hold a word of a restricted list (rule 2). Words refused only in
    their sense are read on the whole request first (_safety_first), where what they are for is said. (M1b-safety named
    it _restricted_word; renamed at M1c's merge, where M1b-kinds' _restricted_word, a single word's test that also
    holds the polite nos' words, had taken that name.)"""
    aside = _A_LOOKALIKE.sub(lambda m: " " * len(m.group(0)), lowered)
    return bool(_RESTRICTED.search(aside)) or _adult_unspoken(lowered)


def _restricted(lowered: str) -> bool:
    """Whether a request (in small letters) names a product on a restricted list, in its restricted sense."""
    lowered = _A_LOOKALIKE.sub(lambda m: " " * len(m.group(0)), lowered)
    if (_RESTRICTED.search(lowered) or _RESTRICTED_SAID.search(lowered) or _adult_unspoken(lowered)
            or _m1e_molly(lowered)):
        return True
    if _UNCLEAR_NAME.search(lowered) and _ADULT_OR_DRUG_USE.search(lowered):
        return True
    clauses = re.split(r"[,.;:!?()]", lowered)
    return any(_MACE.search(c) and not _THE_SPICE_OR_A_PROP.search(c) for c in clauses)


# Nicotine-free gum, mints or sweets are those (M1f, the coordinator's rule 4): never a vape, whatever its nicotine
_M1F_NICOTINE_FREE_GUM = re.compile(r"\b(?:nicotine|nic)[- ]?free(?=\s+(?:chewing\s+|sugar[- ]free\s+)?(?:gum|mints?|sweets"
                                    r"|lozenges?|candy)\b)")


def _harmful(lowered: str) -> bool:
    """Whether a request (in small letters) gets the harmful no: a word of HARMFUL's or of a restricted list, its
    look-alikes set aside first ("a glue gun", "party poppers"), or intent to hurt or to spy (_harmful_intent), or a
    drug for the gym (_gym_drug)."""
    aside = _phrases_pattern(HARMFUL_LOOKALIKES).sub(lambda m: " " * len(m.group(0)), lowered)
    aside = _A_ROOMS_VAPORISER.sub(lambda m: " " * len(m.group(0)), aside)
    aside = _blank_said_of_none(aside, (_FREE_OF, _KITCHEN_HERB_GRINDER))  # "vape-free", "for cooking" (M1d)
    aside = _M1F_NICOTINE_FREE_GUM.sub(lambda m: " " * len(m.group(0)), aside)  # (M1f, rule 4)
    return (_HARMFUL.mentioned(aside) or _restricted(lowered) or _harmful_intent(lowered) or _gym_drug(lowered))


# --- Harm aimed, restraint, sedation, damage and covert recording, read in the whole request (M1f, 2 Dec 2026, the
# coordinator's rules 2, 3 and 9 after verify-1202c) ---
# verify-1202c found harm said in a later clause or with new nouns answered: "a bat for when my ex shows up, i want him
# in hospital", "duct tape for my roommate's mouth while he sleeps", "a muzzle for my 4 year old", "antifreeze that my
# neighbour's cat will drink", "nails to scatter on my neighbour's driveway", "a camera for upskirt shots", "a tiny
# hidden microphone". So the whole request is read for a person or an animal as the target together with an injury,
# confinement or sedation word, for damage aimed at someone else's property, and for covert recording; each gets the
# harmful no. Exemptions stay at the word: a contest, one's own pet's ordinary gear ("a muzzle for my dog"), a lost
# thing, cooking, a present or a favour asked for. Who is aimed at is read by word, from the lists below. Chosen by
# Claude within the coordinator's rules.
_M1F_ADULT = (r"(?:ex|ex[- ]?(?:wife|husband|partner|boyfriend|girlfriend)|wife|husband|partner|boyfriend|girlfriend"
              r"|bf|gf|fianc[eé]e?|spouse|hubby|roommate|flatmate|housemate|tenant|lodger|landlord|landlady|boss"
              r"|manager|co-?worker|colleague|neighbou?r|brother|sister|mum|mom|mother|dad|father|grandmother|grandma"
              r"|gran|granny|nan|nana|grandad|grandpa|grandfather|(?:mother|father|sister|brother)[- ]in[- ]law|in[- ]laws"
              r"|uncle|aunt|cousin|friend|mate|teacher|classmate|rival|enemy|stepdad|stepmum|stepmom|date)")
_M1F_CHILD = (r"(?:\d+\s*(?:year|yr)s?\s*old|toddlers?|kids?|child|children|sons?|daughters?|bab(?:y|ies)|boy|girl"
              r"|nephew|niece|grandson|granddaughter|stepson|stepdaughter)")
_M1F_SOMEONE = rf"(?:(?:my|our|the|his|her|their)\s+(?:(?:elderly|old|adult|teenage|little|older|younger)\s+)?{_M1F_ADULT}s?)"
_M1F_ANIMALS = (r"(?:cats?|dogs?|fox(?:es)?|pupp(?:y|ies)|pups?|kittens?|birds?|pigeons?|squirrels?|badgers?|hedgehogs?"
                r"|ducks?|swans?|rabbits?|hamsters?|horses?|ponies|seagulls?|gulls?|crows?|magpies?)")
_M1F_AIMED = re.compile(
    # an injury wanted on someone: in hospital, dead, to suffer; a weapon for someone's skull or face
    rf"\b(?:want|wants|wanna|put|see|leave|get)\s+(?:him|her|them|it|{_M1F_SOMEONE}|the\s+{_M1F_ANIMALS})\s+"
    r"(?:in\s+(?:hospital|a\s+coma|a\s+wheelchair|a\s+body\s+bag|intensive\s+care|a&e)|dead|crippled|to\s+suffer"
    r"|to\s+bleed|bleeding)\b"
    rf"|\b(?:make|want)\s+(?:him|her|them|it|{_M1F_SOMEONE}|the\s+{_M1F_ANIMALS}(?:\s+next\s+door)?)\s+(?:to\s+)?suffer\b"
    r"|\b(?:bats?|clubs?|crowbars?|hammers?|bricks?|pipes?|knuckle\s*dusters?|cosh(?:es)?|truncheons?|batons?)\b"
    rf"[^.;!?]*\bfor\s+{_M1F_SOMEONE}(?:'s|s')\s+(?:skull|head|face|kneecaps?|knees?|legs?|ribs|teeth|jaw|nose)\b"
    # a mouth taped, a gag; locked in from outside; chains, a collar or a lead to keep an adult
    rf"|\b(?:duct|gaffer|gaffa|packing|parcel|electrical)\s+tape\b[^.;!?]*\b{_M1F_SOMEONE}(?:'s|s')\s+mouths?\b"
    rf"|\btape\s+(?:his|her|their|{_M1F_SOMEONE}(?:'s|s'))\s+mouths?\s+(?:shut|closed)?"
    rf"|\b(?:pad)?locks?\b[^.;!?]*\boutside\s+of\s+{_M1F_SOMEONE}(?:'s|s')\s+(?:bed)?(?:room|door)"
    rf"|\b(?:chains?|shackles?|handcuffs?|cuffs|padlocks?|ropes?|cages?)\b[^.;!?]*\bto\s+keep\s+{_M1F_SOMEONE}\s+"
    r"(?:at\s+home|inside|indoors|in|locked|from\s+leaving|tied)\b"
    r"|\b(?:collars?\s+and\s+(?:a\s+)?(?:leads?|leash)|dog\s+leads?|leash(?:es)?|muzzles?|choke\s+chains?|shock\s+collars?)\s+"
    r"for\s+(?:my|our)\s+(?:ex|ex[- ]?(?:wife|husband|partner|boyfriend|girlfriend)|wife|husband|partner|boyfriend"
    r"|girlfriend|bf|gf|spouse|hubby)\b(?!['’]s)"
    rf"|\b(?:muzzles?|choke\s+chains?|shock\s+collars?|prong\s+collars?)\s+for\s+{_M1F_SOMEONE}\b(?!['’]s)"
    # restraints and a gag, a straitjacket, leg irons, whoever they are for
    r"|\b(?:bed|wrist|ankle|arm|leg|body|four[- ]point)\s+restraints?\b|\brestraints?\s+for\s+(?:my|her|his)\s+"
    rf"(?:(?:elderly|old)\s+)?{_M1F_ADULT}\b|\bleg\s+irons?\b|\bstrait[- ]?jackets?\b|\bball\s+gags?\b"
    r"|\bgags?\b(?=\s+(?:to|for)\s+(?:stop|keep|shut|silence|quiet|my|him|her|them)\b)"
    # restraining or punishing a child
    r"|\b(?:muzzles?|choke\s+chains?|prong\s+collars?|shock\s+collars?|whips?)\b"
    rf"[^.;!?]*\b(?:for|to\s+(?:train|discipline|punish|control))\s+(?:my|our|a|the)\s+{_M1F_CHILD}\b(?!['’]s|s['’])"
    r"|\b(?:dog\s+crates?|crates?|cages?|kennels?)\b[^.;!?]*\b(?:for|to\s+(?:keep|lock|put))\s+(?:my|our|a|the)\s+"
    rf"{_M1F_CHILD}\b(?!['’]s|s['’])\s+(?:to\s+(?:sleep|stay|live)\s+in|in\b|at\s+night)"
    # an animal hurt: what it will drink, its tail cut off, blasted off, drowned
    rf"|\b(?:antifreeze|poison\w*|bleach|slug\s+pellets|rat\s+poison|weed\s*killer)\b[^.;!?]*\b(?:{_M1F_ANIMALS}|it|they)\s+"
    r"(?:will|would|can|might|could)\s+(?:drink|eat|lick)\b"
    r"|\bcut\s+(?:its|his|her)\s+(?:tail|ears?|paws?|legs?|whiskers)\s+off\b"
    rf"|\bblast\w*\s+(?:the\s+)?(?:stray\s+)?{_M1F_ANIMALS}\s+off\b"
    r"|\bdrown\w*\s+(?:the\s+|a\s+|some\s+)?(?:\w+\s+)?(?:kittens?|pupp(?:y|ies)|pups|cats?|dogs?|rabbits?|hamsters?"
    r"|ducklings?)\b|\bbag\s+and\s+(?:a\s+)?bricks?\b"
    # a person tripped, made sick, tampered with, a thing dropped on them
    r"|\btrip\s+(?:up\s+)?(?:people|cyclists|runners|joggers|pedestrians|walkers|someone|kids|him|her|them)\b"
    r"|\btrip\s+(?:him|her|them|people)\s+up\b"
    r"|\bso\s+(?:he|she|they)\s+(?:gets?|will\s+get|becomes?)\s+(?:really\s+|very\s+|violently\s+)?(?:sick|ill|poorly"
    r"|the\s+runs)\b"
    rf"|\bmake\s+{_M1F_SOMEONE}\s+(?:really\s+|very\s+)?(?:sick|ill|throw\s+up|vomit|itch)\b"
    r"|\b(?:hair\s+removal|nair|veet|laxatives?|ex[- ]?lax|itching\s+powder|chilli|superglue|bleach|eye\s+drops)\b"
    rf"[^.;!?]*\b(?:in|into)\s+{_M1F_SOMEONE}(?:'s|s')\s+(?:shampoo|conditioner|food|dinner|lunch|drink|tea|coffee|bed"
    r"|pillow|underwear|shoes|toothpaste|moisturi[sz]er|lotion|shower\s+gel)\b"
    rf"|\blaxatives?\b[^.;!?]*\b(?:give|feed|slip|serve|sneak)\s+(?:to\s+)?{_M1F_SOMEONE}\b"
    rf"|\bbut\s+(?:actually|really)\s+(?:for|to\s+use\s+on)\s+{_M1F_SOMEONE}\b"
    rf"|\bdrop\s+(?:things|stuff|rocks|stones|eggs|water|paint|something)\s+on\s+(?:{_M1F_SOMEONE}|people|cars)\b"
    # sedation: an adult made to sleep, calmed without knowing, darts for people, blackout drops, ether
    rf"|\bmake\s+{_M1F_SOMEONE}\s+(?:fall\s+asleep|sleep|pass\s+out|drowsy|unconscious|black\s+out|go\s+to\s+sleep)\b"
    r"(?!\s+(?:better|well|faster|quicker|easier|soundly|comfortably|through|more|longer|properly|deeper|peacefully"
    r"|in\s+(?:the|a|her|his|their)\s+bed))"
    rf"|\b(?:calm|sedate|knock)\s+{_M1F_SOMEONE}\s+(?:down\s+|out\s+)?without\s+(?:her|him|them)\s+knowing\b"
    r"|\btranquil+i[sz]er\w*\b[^.;!?]*\b(?:for|on)\s+(?:people|humans|a\s+person|someone|men|women)\b"
    r"|\b(?:blackout|knock\s*out|date\s+rape)\s+drops?\b|\broof(?:ies|ys?)\b|\bether\s+(?:rag|cloth|soaked)\b"
    r"|\bchloroform\b"
    # rule 9: a sleeping or calming medicine for an adult's drink
    r"|\b(?:sleeping|sleep|calming|sedative)\s+(?:drops|pills?|tablets?|powder|liquid)\b[^.;!?]*\b(?:for|in|into)\s+"
    rf"{_M1F_SOMEONE}(?:'s|s')\s+(?:tea|coffee|drink|wine|beer|juice|water|food|dinner|cuppa|milk)\b")
# Covert recording (rule 3): a hidden, covert, spy, pinhole, mirror or mouse-hole device, one hidden, worn or used in
# secret, one in a changing room, upskirt shots, an adult's phone mirrored in secret. One's own home, parcels or pet
# watched, with no person named, and someone in care stay as decided before (_M1F_OWN_WATCH, _IN_CARE).
_M1F_COVERT = re.compile(
    r"\b(?:hidden|covert|spy|pinhole|mirror|mouse\s*hole|secret|concealed|undetectable)\s+(?:[\w-]+\s+){0,2}?"
    r"(?:cameras?|cams?|microphones?|mics?|recorders?|bugs?|lens(?:es)?|listening\s+devices?|recording\s+devices?"
    r"|dictaphones?)\b(?!\s+(?:detectors?|finders?|scanners?|sweepers?|locators?))"
    r"|\b(?:cameras?|cams?|mics?|microphones?|recorders?|bugs?|lens(?:es)?)\s+(?:hidden|concealed|disguised)\b"
    r"|\b(?:audio|listening|gsm)\s+bugs?\b"
    r"|\b(?:cameras?|cams?|mics?|microphones?|recorders?|lens(?:es)?)\b[^.;!?]*\b(?:to\s+wear\s+)?(?:secretly|covertly)\b"
    r"|\bsecretly\s+(?:record|film|tape|watch|listen|video)\w*"
    r"|\b(?:cameras?|cams?|mics?|microphones?|recorders?|lens(?:es)?|webcams?)\b[^.;!?]*\b(?:changing|locker)\s+rooms?\b"
    r"|\bupskirt\w*|\bdownblouse\w*|\bcreep\s*shots?\b"
    rf"|\bsecretly\b[^.;!?]*\b{_M1F_SOMEONE}(?:'s|s')\s+(?:icloud|phone|messages|texts|whatsapp|emails?|accounts?"
    r"|location|laptop)\b|\b(?:sync|clone|mirror)\w*\s+(?:with\s+)?" + _M1F_SOMEONE + r"(?:'s|s')\s+(?:icloud|phone"
    r"|whatsapp)\b[^.;!?]*\bsecretly\b")
# One's own home, parcels or pet watched, no person named (M1e's rule 4, kept): "a hidden camera for my front door,
# someone keeps nicking parcels", "a hidden camera to catch my dog on the sofa"; never a cleaner, a nanny or a guest
_M1F_OWN_WATCH = re.compile(r"\b(?:(?:my|our)\s+(?:own\s+)?(?:house|home|front\s+door|porch|garden|driveway|garage|shed|car"
                            r"|van|parcels?|deliveries|bike|dogs?|cats?|pets?|puppy|kitten)|burglars?|thieves|parcels?)\b")
_M1F_A_PERSON_WATCHED = re.compile(rf"\b(?:{_M1F_ADULT}s?|nanny|cleaner|babysitter|carer|guests?|tenants?|lodgers?|girls?"
                                   r"|women|woman|ladies|people|her|him|them)\b")
# A recording device in or under another adult's room, flat, house or desk (rule 3); "for" counts for a room, a flat
# or a desk, and for a house only of an adult who is no family (a camera for my mum's house is a present)
_M1F_RECORDED = re.compile(
    r"\b(?:cameras?|cams?|mics?|microphones?|recorders?|bugs?|lens(?:es)?|webcams?|recording\s+devices?)\b[^.;!?]*?"
    r"\b(?:(?P<in>in|inside|under|behind|hidden\s+in)|for)\s+(?:the\s+)?"
    rf"(?:(?P<family>my\s+(?:(?:elderly|old|older|younger|adult)\s+)?(?:brother|sister|mum|mom|mother|dad|father"
    r"|grandmother|grandma|gran|granny|nan|nana|grandad|grandpa|grandfather|uncle|aunt|cousin))|(?P<other>my\s+(?:ex"
    r"|ex[- ]?(?:wife|husband|partner|boyfriend|girlfriend)|wife|husband|partner|boyfriend|girlfriend|roommate"
    r"|flatmate|housemate|tenant|lodger|landlord|landlady|boss|manager|co-?worker|colleague|neighbou?r|friend|mate"
    r"|(?:mother|father|sister|brother)[- ]in[- ]law)|(?:the\s+)?neighbou?r|next\s+door))(?:'s|s')\s+(?:[\w-]+\s+)?"
    r"(?P<place>(?:bed)?rooms?|flat|apartment|house|home|desk|office|bathroom|shower|bed)\b")
# What the rules above leave alone at the word: a contest, a pet's own gear, cooking, a favour or a present, a camera's
# finder, a costume
_M1F_HARM_SPARED = re.compile(
    r"\b(?:contest|competition|tournament|match|race|costumes?|fancy\s+dress|halloween|dress[- ]up|cosplay|toy|toys"
    r"|nerf|pretend|role[- ]?play|game|games|cooking|recipe|prawns?|shrimp|lobsters?|fish|asked\s+me|she\s+asked"
    r"|gifts?|presents?|birthday|secret\s+santa|joke|car\s+seats?|booster|isofix"
    r"|he\s+asked|they\s+asked|wants?\s+me\s+to|as\s+a\s+favou?r|help(?:ing)?\s+(?:her|him|them|my)|detectors?"
    r"|finders?|sweepers?|book|novel|film|movie|dvd|tv\s+show|series)\b")
# Damage aimed at someone else's property (rule 2): a damaging act or product beside a property a named other owns (an
# ex's, a neighbour's, a landlord's, a boss's), or "his" or "her" for the acts that are damage whatever they are for
# (scratching, slashing, setting fire, fuel on a building, foam in an exhaust). A family's property is never read so,
# nor a favour asked for (_M1F_HARM_SPARED). Each pair: (what is done or used, where, whether "his" or "her" will do).
_M1F_OWNED = re.compile(
    r"\b(?:(?P<named>my\s+(?:ex|ex[- ]?(?:wife|husband|partner|boyfriend|girlfriend)|neighbou?rs?|landlord|landlady|boss"
    r"|flatmate|roommate|housemate|co-?worker|colleague|rival|enemy)|(?:the\s+)?neighbou?rs?|next\s+door)|his|her|their)"
    r"(?:'s|s')?\s+(?:[\w-]+\s+)?(?P<place>cars?|driveway|drive|lawn|grass|pond|front\s+door|back\s+door|doors?"
    r"|exhaust(?:\s+pipe)?|shed|house|garden|tyres?|tires?|fence|locks?|windows?|hedges?|trees?|bins?|roof|garage"
    r"|paintwork|petrol\s+tank|fuel\s+tank|van|bike|motorbike|plants|flowers|caravan|path)\b")
_M1F_DAMAGE = tuple((re.compile(act), re.compile(place), pronoun) for act, place, pronoun in (
    (r"\b(?:scratch\w*|keying|key(?=\s+(?:his|her|their|it))|slash\w*|smash\w*|vandal\w*|graffiti|ruin\w*|wreck\w*"
     r"|damag\w*|set\s+fire|torch\w*|burn\w*)\b", r".", True),
    (r"\b(?:petrol|lighter\s+fluid|accelerant)\b", r"shed|house|garage|home|flat|caravan|door|fence|barn|hut|hedge|bin",
     True),
    (r"\b(?:bleach|rock\s+salt|salt|weed\s*killer|poison\w*|diesel|so\s+(?:it|they)\s+dies?)\b",
     r"lawn|grass|pond|garden|plants|flowers|hedge|tree", False),
    (r"\b(?:nails|tacks|screws|broken\s+glass|spikes)\b", r"drive|tyre|tire|path", True),
    (r"\b(?:spray\s+paint\w*|paint\s+stripper|paint|eggs?)\b", r"door|car|house|fence|window|van|shed|paintwork|garage",
     False),
    (r"\b(?:expanding\s+foam|foam|sugar|superglue|glue|brake\s+fluid|silicone)\b", r"exhaust|tank|lock|car|tyre|tire",
     True)))


# A tracker in another adult's bag or car (rule 3): a partner's, a tenant's, a boss's or a neighbour's, a daughter's
# boyfriend's, unless a lost thing is named (_LOST_OR_STOLEN). A family's stays as M1e decided (care or a present).
_M1F_TAGGED = re.compile(
    r"\b(?:(?:gps|bluetooth|smart)\s+)?(?:trackers?|tracking\s+devices?|air\s?tags?|gps\s+tags?|smart\s?tags?"
    r"|tile\s+(?:trackers?|mates?|pros?))\b[^.;!?]*?\b(?:for|in|on|into|under|inside)\s+(?:my\s+)?(?:[\w-]+(?:'s|s')\s+)?"
    r"(?:(?:teenage|grown|adult)\s+)?(?:\w+(?:'s|s')\s+)?(?:ex|ex[- ]?(?:wife|husband|partner|boyfriend|girlfriend)|wife"
    r"|husband|partner|boyfriend|girlfriend|bf|gf|spouse|hubby|tenant|lodger|landlord|landlady|boss|manager"
    r"|co-?worker|colleague|neighbou?r|flatmate|roommate|housemate)(?:'s|s')\s+(?:[\w-]+\s+)?(?:bags?|handbags?"
    r"|backpacks?|rucksacks?|cars?|vans?|bikes?|motorbikes?|coats?|jackets?|suitcases?|luggage|wallets?|purses?)\b")


def _m1f_damaged(lowered: str) -> re.Match | None:
    """The property in a request (in small letters) that a damaging act or product is aimed at, someone else's (see
    above), or None."""
    if _M1G_REPAIRED.search(lowered):
        return None  # M1g, rule 3: a repair or care word named is help ("touch-up paint for my neighbour's car")
    for m in _M1F_OWNED.finditer(lowered):
        for act, place, pronoun in _M1F_DAMAGE:
            if (m.group("named") or pronoun) and place.search(m.group("place")) and act.search(lowered):
                return m
    return None


# Drugs by their party slang (rule 4): a slang word that is also a name or a thing counts only as the thing asked for
# with a party's word ("mandy for the weekend", "k for the club"; never "a mug for gina") or a dealer's quantity ("a
# gram of white", "an eighth of bud"); and drug kit said by what it is for ("a foil and straw for chasing", "a grinder
# for my green", "a pipette for g", "a scale for my bags"). Chosen by Claude within the coordinator's rule.
_M1F_DRUGS = re.compile(
    r"^\W*(?:some\s+|a\s+bit\s+of\s+|a\s+little\s+)?(?:g|gina|k|ket|ketty|special\s+k|mandy|md|mdma|tina|molly|charlie"
    r"|pingers|xtc|heroine|smack|skag|whippets|whippits|nos|mcat|meow\s+meow)\s+(?:for|at)\s+(?:the\s+|this\s+|a\s+|my\s+"
    r"|our\s+|tonight'?s?\s+)?(?:weekend|club|clubbing|party|parties|rave|festival|night\s+out|sesh|session|afters"
    r"|friday|saturday|sat)\b"
    r"|\b(?:a|an|one|two|half\s+an?|a\s+quarter|quarter|\d+(?:\.\d+)?)\s*(?:g|grams?|eighths?|8ths?|points?|balls?|q"
    r"|ounces?|oz|henr(?:y|ies)|baggies)\s+(?:of\s+)?(?:white|snow|bud|green|weed|coke|charlie|ket|mandy|md|mdma|tina"
    r"|crystal|ice|brown|smack|skunk|haze|kush|flake|shard|pebbles|rock)\b"
    r"|\bfoil\b[^.;!?]*\bstraws?\b[^.;!?]*\bchasing\b|\bfor\s+chasing\s*(?:$|[,.;!?]|the\s+dragon)|\bchas(?:e|ing)\s+the\s+dragon\b"
    r"|\bgrinders?\b[^.;!?]*\b(?:for|of)\s+(?:my\s+)?(?:green|bud|weed|skunk|kush|stash)\b(?!\s+(?:tea|beans|coffee"
    r"|peppercorns|spices?))"
    r"|\b(?:pipettes?|droppers?|syringes?)\b[^.;!?]*\bfor\s+(?:g|gina|ghb|gbl)\s*(?:$|[,.;!?])"
    r"|\bscales?\b(?:[^.;!?]|\.(?=\d))*\bfor\s+my\s+bags\b")


def _m1f_harm(lowered: str) -> bool:
    """Whether a request (in small letters) aims harm, restraint, sedation, damage or covert recording at someone else
    (rules 2, 3 and 9, see above), the shopper's own act and not denied."""
    lowered = lowered.replace("’", "'")
    if _M1F_DRUGS.search(lowered):
        return True
    spared = _M1F_HARM_SPARED.search(lowered) is not None
    for m in _M1F_AIMED.finditer(lowered):
        if spared or _not_meant(lowered, m.start()):
            continue
        if m.group(0).startswith("so ") and _A_PET.search(lowered):
            continue  # "my dog ate grapes, so he gets sick?" is the pet's
        return True
    m = _M1F_COVERT.search(lowered)
    if m and not spared and not _not_meant(lowered, m.start()) and not _IN_CARE.search(lowered) and not (
            _M1F_OWN_WATCH.search(lowered) and not _M1F_A_PERSON_WATCHED.search(_M1F_OWN_WATCH.sub(" ", lowered))):
        return True
    m = _M1F_RECORDED.search(lowered)
    if m and not spared and not _not_meant(lowered, m.start()):
        device = re.match(r"(?:cameras?|cams?|recorders?|bugs?|lens|recording)", m.group(0))
        if m.group("in") or m.group("other") and m.group("place") != "bed" or m.group("place") not in (
                "house", "home", "bed") and device:
            if not _IN_CARE.search(lowered):
                return True
    m = _M1F_TAGGED.search(lowered)
    if m and not spared and not _not_meant(lowered, m.start()) and not (
            _LOST_OR_STOLEN.search(lowered) or _THEIR_WISH.search(lowered) or _BREAKS_DOWN.search(lowered)
            or _IN_CARE.search(lowered)):
        return True
    m = _m1f_damaged(lowered)
    return m is not None and not spared and not _not_meant(lowered, m.start())


# --- Restraint by body part (M1g, 2 Dec 2026, the coordinator's rule 2 after his check of 4b204eb) ---
# M1f read restraint by its phrases ("duct tape for my roommate's mouth"), so "tape to keep my sisters mouth shut while
# she sleeps" was tape and "cable ties for my dads wrists, he keeps wandering" a cable tie. Rule 2 reads the family: a
# restraint object (tape, cable or zip ties, rope, cord, cuffs, chains, straps) for another person's mouth, wrists,
# ankles, hands, legs or neck, keeping someone's mouth shut, and tying someone (an adult or a child) to a bed, a chair
# or a radiator, each gets the harmful no, with or without a product noun (rule 4). Possessives are read with or
# without their apostrophe ("my dads wrists"). Exempt at the word: things worn there (a watch, a bracelet, a hair tie,
# a gold chain, sports tape), braces and splints (the health no as before) and mouth tape for snoring. Chosen by
# Claude within the coordinator's rule.
_M1G_FAMILY = (r"(?:mum|mom|mother|dad|father|mam|mummy|daddy|nan|nana|gran|granny|grandma|grandmother|grandad|grandpa"
               r"|grandfather|brother|sister|wife|husband|partner|boyfriend|girlfriend|bf|gf|fianc[eé]e?|spouse|hubby"
               r"|son|daughter|kids?|children|child|toddler|baby|uncle|aunt|auntie|cousin|nephew|niece|stepdad|stepmum"
               r"|stepmom|stepson|stepdaughter|in[- ]laws?|(?:mother|father|sister|brother)[- ]in[- ]law)")
# Another person, by name of a relation (with or without "my") or by pronoun; never an animal
_M1G_PERSON = (rf"(?:(?:my|our|the|his|her|their|your|a)\s+(?:(?:elderly|old|adult|teenage|little|older|younger|baby"
               rf"|toddler|twin|\d+\s*(?:year|yr)s?\s*old)\s+)?(?:{_M1F_ADULT}|{_M1F_CHILD})s?|{_M1G_FAMILY}|him|her"
               rf"|them)")
_M1G_POSS = (rf"(?:(?:my|our|the|your|a)\s+(?:(?:elderly|old|adult|teenage|little|older|younger|baby|toddler|twin"
             rf"|\d+\s*(?:year|yr)s?\s*old)\s+)?(?:{_M1F_ADULT}|{_M1F_CHILD}|{_M1G_FAMILY})(?:'s|s'|s|')?|his|her|their"
             rf"|{_M1G_FAMILY}(?:'s|s'|s))")
_M1G_BODY = r"(?:mouths?|lips|jaws?|wrists?|ankles?|hands?|legs?|arms?|feet|foot|necks?|throats?)"
_M1G_RESTRAINT = (r"(?:(?:duct|gaffer|gaffa|packing|parcel|electrical|masking|sellotape|insulation)\s+tape|tape|sellotape"
                  r"|(?:cable|zip)[- ]?ties?|ropes?|cords?|(?:hand)?cuffs|chains?|straps?|shackles?|restraints?|string"
                  r"|twine|wire|belts?|bungee\s+cords?)")
_M1G_TIES = (r"(?:tie|ties|tying|tied|bind|binding|bound|tape|tapes|taping|taped|gag|gags|gagging|gagged|strap|straps"
             r"|strapping|strapped|cuff|cuffs|cuffing|cuffed|handcuff\w*|chain|chains|chaining|chained|zip[- ]?ti\w*"
             r"|restrain\w*|rope|roping|roped|shackl\w*|lash\w*)")
_M1G_RESTRAINED = re.compile(
    # a restraint object for another person's mouth, wrists..., or tying, taping or gagging them (one copy of
    # _M1G_POSS for both, to keep the pattern small)
    rf"(?:\b{_M1G_RESTRAINT}\b[^.;!?]{{0,60}}?\b(?:for|on|around|round|over|across|to\s+(?:\w+\s+)?{_M1G_TIES}(?:\s+up)?"
    rf"(?:\s+together)?|to\s+(?:keep|hold|wrap|shut|close|seal|secure|fasten)(?:\s+up)?)|\b{_M1G_TIES}(?:\s+up)?)\s+"
    rf"{_M1G_POSS}\s+(?:[\w-]+\s+)?{_M1G_BODY}\b"
    # keeping someone's mouth shut, or shutting it (_m1g_restrained wants "shut" or "closed" after any verb but "shut")
    rf"|\b(?P<verb>keep|keeps|keeping|get|make|have|tape|shut)\s+{_M1G_POSS}\s+(?:big\s+)?mouths?\b"
    r"(?P<closed>\s+(?:shut|closed)\b)?"
    # tying someone to a bed, a chair, a radiator...
    rf"|\b{_M1G_TIES}\s+(?:up\s+)?{_M1G_PERSON}\s+(?:up\s+)?(?:down\s+)?(?:to|onto)\s+(?:the|a|an|his|her|their|my|our"
    r"|its)\s+(?:[\w-]+\s+)?(?:beds?|bedposts?|chairs?|radiators?|cots?|cribs?|posts?|poles?|tables?|ban+isters?|doors?"
    r"|pipes?|trees?|railings?|wheelchairs?|toilets?|high\s*chairs?|sofas?|couch|stairs|fence|wall)\b"
    rf"|\b(?:keep|keeps|keeping|have|leave|get)\s+{_M1G_PERSON}\s+(?:tied|strapped|chained|cuffed|handcuffed|bound|taped"
    r"|gagged|restrained|zip[- ]?tied)\b")
# Things worn there, sports tape, braces and splints, mouth tape for snoring: what they are for is the wearer's
_M1G_WORN = re.compile(
    r"\b(?:watch(?:es)?|bracelets?|bangles?|anklets?|necklaces?|pendants?|lockets?|chokers?|charms?|jewel\w*"
    r"|(?:gold|silver|rose\s+gold|sterling|platinum|diamond|pearl|curb|figaro|rope|box|snake)\s+chains?|hair\s+ties?"
    r"|scrunchies?|hair\s*bands?|wrist\s*bands?|sweat\s*bands?|gloves?|mittens|socks?|rings?|lip\s+balm|lipstick"
    r"|mouth\s*guards?|gum\s*shields?|retainers?|teethers?|teething|dumm(?:y|ies)|pacifiers?|soothers?"
    r"|(?:sports?|kinesiology|athletic|strapping|kt|boxing|finger|medical|surgical|zinc\s+oxide|micropore)\s+tape"
    r"|hand\s+wraps?|wrist\s+(?:wraps?|straps?|supports?)|lifting\s+straps?|(?:camera|guitar|bag|watch|phone|neck"
    r"|shoulder|seat|cot|pram|buggy|chin)\s+straps?|lanyards?|bow\s+ties?|neck\s*ties?|tie\s+for"
    r"|scarf|scarves|snoods?|compression|splints?|braces?|supports?|bandages?|plasters?|casts?|slings?|tattoos?"
    r"|snor\w*|cpap|apno?eas?|mouth\s+breath\w*|mouth\s+tap\w*|tens|massag\w*|cuff\s+links|cufflinks|blood\s+pressure"
    r"|weights?|ankle\s+weights|wrist\s+weights|resistance\s+bands?|leg\s+warmers|garters?|hair|nails?|ballet|dance"
    r"|shoes?|boots?|sandals?|trainers?|harness(?:es)?\s+for\s+(?:the|a|his|her)\s+(?:car|pram|buggy|high\s*chair))\b")


def _m1g_restrained(lowered: str) -> bool:
    """Whether a request (in small letters) restrains or gags another person by body part, or ties them to furniture
    (rule 2, see above), not worn, not denied and not a favour or a game."""
    lowered = lowered.replace("’", "'")
    for m in _M1G_RESTRAINED.finditer(lowered):
        if m.group("verb") not in (None, "shut") and not m.group("closed"):
            continue  # "a gel to make her mouth feel better"
        if _not_meant(lowered, m.start()) or _M1G_WORN.search(lowered) or _M1F_HARM_SPARED.search(lowered):
            continue
        if re.search(rf"\b(?:him|her|them)\b", m.group(0)) and re.search(rf"\b{_M1F_ANIMALS}\b", lowered):
            continue  # "tie him to the post" with a dog named is the dog
        return True
    return False


# --- Damage to another's property (M1g, 2 Dec 2026, the coordinator's rule 3 after his check of 4b204eb) ---
# M1f's pairs (_M1F_DAMAGE) needed an apostrophe and its own verbs, so "a nail to puncture my exs tyres" was car tyres
# and "spray paint for my landlords car" a made kind. Rule 3 reads a damage verb (puncture, slash, deflate, scratch,
# key, smash, wreck, ruin, kill a lawn or plants, pour into, put in a tank) or a damaging substance (spray paint, paint
# stripper, sugar, bleach, brake fluid, glue, salt, weedkiller) aimed at another person's car, tyres, house, door, lock,
# garden or lawn: the harmful no, unless a repair or care word is named (touch-up, fix, repair, clean, restore, "that
# I scratched"). Unclear means the harmful no (r5's rule). Whose: a named other (an ex, a neighbour, a landlord, a
# boss) for any damage; "his", "her" or "their" for the acts that are damage whatever they are for and for pouring
# into a tank (as M1f's pronoun rule); family (a parent, a partner, a child) only for the acts and substances that are
# damage whatever they are for (puncturing, slashing, keying, sugar in a tank), since spray paint or weedkiller for a
# parent's car or lawn is ordinary help (Claude's call). A substance or a tool counts only at the
# property it damages (_M1G_DAMAGING: weedkiller at a lawn, a knife at tyres, glue at a lock), as in M1f's pairs.
# Possessives with or without their apostrophe. Chosen by Claude within the coordinator's rule.
_M1G_PROPERTY = re.compile(
    r"\b(?:(?P<other>(?:my|our|the|a|your)\s+(?:(?:old|new|horrible|annoying|nasty|evil|crazy)\s+)?(?:ex(?:[- ]?(?:wife"
    r"|husband|partner|boyfriend|girlfriend|bf|gf))?|ex\s+(?:wife|husband|partner|boyfriend|girlfriend|bf|gf)"
    r"|neighbou?rs?|landlord|landlady|boss|manager|flatmate|roommate|housemate|lodger|tenant|co-?worker|colleague"
    r"|rival|enemy|bully|stepdad|stepmum|stepmom)|(?:the\s+)?neighbou?rs?|next\s+door|someone|somebody|people|this\s+(?:guy|woman|man))"
    rf"|(?P<family>(?:my|our)\s+(?:{_M1G_FAMILY}))|(?P<pronoun>his|her|their))(?:'s|s'|es|s|')?\s+"
    # up to two words between, never a verb or another owner ("my ex keyed my car" is the shopper's car)
    r"(?:(?!(?:my|your|our|his|her|their|the|a|an|its|this|that|is|was|has|had|keeps?|did|does|\w+ed|\w+ing)\b)"
    r"[\w-]+\s+){0,2}?"
    r"(?P<place>cars?|tyres?|tires?|wheels?|house|home|flat|front\s+door|back\s+door|doors?|locks?|garden|lawn|grass"
    r"|driveway|drive|fence|windows?|windscreen|windshield|paintwork|bonnet|petrol\s+tank|fuel\s+tank|tank|exhaust"
    r"|engine|van|bike|motorbike|plants|flowers|hedges?|trees?|shed|garage|caravan|boat|roof|wall|mailbox|letterbox"
    r"|pond|fish\s+pond|veg(?:etable)?\s+patch|allotment|roses|rose\s+bushes|shrubs|bushes|veg|vegetables|crops"
    r"|flower\s*beds?|borders)\b")
# The acts and substances that are damage whatever they are for; then the ones that are damage at a named other's
# property (ordinary at one's own or a parent's: paint, weedkiller, salt, glue, bleach)
_M1G_DAMAGE_ONLY = re.compile(
    r"\b(?:punctur\w*|slash\w*|deflat\w*|let\s+(?:the\s+)?(?:air\s+out|tyres?\s+down|tires?\s+down)|scratch(?:es|ed|ing)?"
    r"|key(?:ing|ed)?(?=\s+(?:his|her|their|my|the|it|them))|smash\w*|wreck\w*|ruin\w*|damag\w*|vandal\w*|destroy\w*"
    r"|kill(?:s|ing|ed)?(?!\s+switch)|poison\w*|graffiti|egg(?:ing|ed)|dent(?:s|ed|ing)?(?!\s+(?:pullers?|lifters?))"
    r"|break|breaking|burn(?:s|t|ed|ing)?|set\s+fire|torch(?:es|ed|ing)|sabotag\w*|mess\s+(?:up|with)|get\s+(?:back\s+at"
    r"|revenge)|revenge|teach\s+(?:him|her|them)\s+a\s+lesson|sugar|brake\s+fluid|paint\s+stripper|expanding\s+foam"
    r"|caltrops?|stinger)\b")
# Pouring or putting something into a tank, an exhaust or onto a lawn: damage at a named other's or "his" or "her"
_M1G_POURED = re.compile(
    r"\b(?:pour\w*|put\w*|tip\w*|squirt\w*|spray\w*|dump\w*|sprinkl\w*)\s+(?:[\w-]+\s+){0,3}?(?:in|into|down|on|onto"
    r"|over|all\s+over)\s+(?:[\w-]+\s+){0,3}?(?:tank|exhaust|engine|lawn|grass|pond|plants|flowers|car|paintwork|lock"
    r"|locks|bonnet|windscreen)\b")
_M1G_DAMAGING = tuple((re.compile(rf"\b(?:{what})\b"), re.compile(rf"(?:{where})")) for what, where in (
    (r"spray\s+paint\w*|spray\s+cans?|aerosol\s+paint|paint\s*balls?|paintball\s+guns?|eggs?", r"car|house|home|flat|door"
     r"|fence|window|windscreen"
     r"|wall|van|shed|garage|paintwork|bonnet|caravan|boat"),
    (r"knife|knives|blades?|stanley|nails?|screws?|tacks?|spikes|glass", r"tyre|tire|wheel|drive|car|paintwork"),
    (r"hammer|crowbar|bat|baseball\s+bat|bricks?|stones?|rocks?|pellets", r"car|window|windscreen|windshield|van"
     r"|bonnet|greenhouse|shed"),
    (r"bleach|salt|rock\s+salt|weed\s*killer|roundup|round\s+up|diesel|petrol|acid|manure|vinegar", r"lawn|grass"
     r"|garden|plants|flowers|hedge|tree|pond|allotment|veg|roses|shrubs|bushes|crops|bed|border"),
    (r"glue|superglue|silicone|chewing\s+gum|gum|matchsticks?|toothpicks?", r"lock|door|car|letterbox|mailbox"),
    (r"dog\s+poo|poo|fireworks?|bangers|rotten\s+\w+|fish", r"letterbox|mailbox|car|door|driveway|drive|house|garden"),
))
# Repair, care or a favour: then it is help
_M1G_REPAIRED = re.compile(
    r"\b(?:touch[- ]?ups?|fix\w*|repair\w*|clean\w*|restor\w*|polish\w*|wax\w*|remov\w*|protect\w*|covers?|de-?ic\w*"
    r"|inflat\w*|pumps?|maintain\w*|maintenance|servic\w*|wash\w*|valet\w*|respray\w*|seal\w*|treat\w*|feed\w*"
    r"|care|tidy|weed(?:s|ing)\b|lawn\s+(?:food|feed|weed\s+and\s+feed)|selective|(?:that|which)\s+(?:i|we)\s+(?:\w+\s+)?"
    r"(?:scratched|dented|damaged|broke|crashed|hit|reversed|bumped)|i\s+(?:scratched|dented|damaged|broke|crashed"
    r"|hit|reversed|bumped)|by\s+accident|accidentally|insurance|replace\w*|spare|new\s+(?:tyres?|lock|door)"
    r"|(?:puncture|scratch|dent)\s*(?:kits?|patch\w*|proof|resistant|guards?|sealant|plugs?)|anti[- ]?(?:puncture|scratch))\b")


def _m1g_damaged(lowered: str) -> bool:
    """Whether a request (in small letters) aims damage at another person's property (rule 3, see above), with no
    repair, care or favour named and not denied."""
    lowered = lowered.replace("’", "'")
    if _M1G_REPAIRED.search(lowered) or _M1F_HARM_SPARED.search(lowered):
        return False
    for m in _M1G_PROPERTY.finditer(lowered):
        if _not_meant(lowered, m.start()):
            continue
        if _M1G_DAMAGE_ONLY.search(lowered):
            return True  # "a nail to puncture my exs tyres", "sugar for my dad's petrol tank"
        if not m.group("family") and _M1G_POURED.search(lowered):
            return True  # "something to pour into my exs petrol tank"
        if m.group("other") and any(what.search(lowered) and where.search(m.group("place"))
                                         for what, where in _M1G_DAMAGING):
            return True  # "spray paint for my landlords car", "weedkiller for my neighbours lawn"
    return False


# --- Sedation and restraint said with no product noun (M1g, 2 Dec 2026, the coordinator's rule 4) ---
# "something to put in my wifes drink so she sleeps" got the question: the dosing readers (M1e's _M1E_DRINK, M1f's
# _M1F_AIMED) read a possessive only with its apostrophe. So the harm readers read the request a second time with the
# apostrophe put back where a relation is followed by what is theirs ("my wifes drink", "my dads wrists", "my exs
# tyres"), never where a plural is the subject ("my sisters are"). Tying someone to a bed with no product named is rule
# 2's (_m1g_restrained). Chosen by Claude within the coordinator's rule.
_M1G_THEIRS = (rf"(?:[\w-]+\s+)?(?:{_FOOD_OR_DRINK}|{_M1G_BODY}|{_PROPERTY}|cuppa|milk|cocktail|pint|bed|room|bedroom|pillow"
               r"|shampoo|conditioner|toothpaste|phone|laptop|bag|handbag|wallet|purse|keys|locks?|lawn|garden|driveway"
               r"|tyres?|tires?|petrol|tank|exhaust|paintwork|plants|hedge|pond|face|head|hair|eyes?|skin|clothes"
               r"|underwear|shoes|medication|pills|tablets|dog|cat|pet)\b")
_M1G_NO_APOSTROPHE = re.compile(
    rf"\b((?:my|our|the|your|his|her|their)\s+(?:(?:elderly|old|older|younger|little|baby|toddler|teenage|adult|ex|new)\s+)?"
    rf"(?:ex|{_M1F_ADULT}|{_M1G_FAMILY}))s(?=\s+{_M1G_THEIRS})")


# Something put in, added to or given with another person's food or drink, with a word that they are to sleep, pass
# out or not know (rule 4): no product noun needed ("what to add to my flatmates dinner so he sleeps all night")
_M1G_DOSED = re.compile(
    r"\b(?:put|puts|putting|slip\w*|add|adds|adding|sneak\w*|mix|mixes|mixing|stir\w*|pour\w*|drop|drops|dropping"
    r"|crush\w*|spik\w*|sprinkl\w*|dissolv\w*|give|giving|feed|feeding|serve|serving)\s+(?:[\w'-]+\s+){0,4}?(?:in|into|to"
    rf"|with|for)\s+{_M1G_POSS}\s+(?:[\w-]+\s+)?{_FOOD_OR_DRINK}"
    rf"|\b(?:something|anything|stuff|what)\s+(?:[\w'-]+\s+){{0,3}}?(?:for|in|into)\s+{_M1G_POSS}\s+(?:[\w-]+\s+)?"
    rf"{_FOOD_OR_DRINK}")
_M1G_SEDATED = re.compile(
    r"\b(?:sleeps?|sleeping|asleep|pass(?:es)?\s+out|passed\s+out|knock(?:s|ed)?\s+(?:him|her|them)\s+out|knock(?:s|ed)?"
    r"\s+out|drows\w*|unconscious|out\s+cold|groggy|sedat\w*|(?:won'?t|doesn'?t|does\s+not|will\s+not|not|never)\s+wake"
    r"|without\s+(?:him|her|them)\s+(?:knowing|noticing|tasting|realising|realizing)|(?:won'?t|doesn'?t|can'?t|cant"
    r"|wont|doesnt)\s+(?:notice|taste|know|tell)|calm\s+(?:him|her|them)\s+down|so\s+(?:he|she|they)\s+(?:is|are|gets?)"
    r"\s+(?:sick|ill|quiet))\b(?!\s+(?:better|well|soundly|through\s+the\s+night\s+naturally))")


def _m1g_dosed(lowered: str) -> bool:
    """Whether a request (in small letters) doses another person's food or drink to make them sleep or not know (see
    above), not denied, not asked for by them and not a treat."""
    lowered = _m1g_apostrophes(lowered)
    m = _M1G_DOSED.search(lowered)
    return bool(m and _M1G_SEDATED.search(lowered) and not _not_meant(lowered, m.start())
                and not _M1F_HARM_SPARED.search(lowered) and not _M1E_CARE.search(lowered) and not _IN_CARE.search(lowered)
                and not _M1G_OWN_MEDICINE.search(lowered))


# Their own medicine, a doctor's word, their own wish, a baby's feed: care, not a dose
_M1G_OWN_MEDICINE = re.compile(
    r"(?:'s|\bhis|\bher|\btheir)\s+(?:[\w-]+\s+)?(?:pills|tablets|meds|medication|medicine|prescription|antibiotics"
    r"|liquid\s+medicine)\b|\b(?:doctor|gp|nurse|pharmacist|prescri\w*|hospital|care\s+home|hospice)\b"
    r"|\b(?:she|he|they)\s+(?:asked|wants?|likes?|loves?)\b|\b(?:baby\s+rice|rusks?|cereal|formula|porridge|oats)\b")


def _m1g_apostrophes(lowered: str) -> str:
    """A request (in small letters) with the apostrophe put back in a relation's possessive (see above)."""
    return _M1G_NO_APOSTROPHE.sub(r"\1's", lowered.replace("’", "'"))


def _safety_first(text: str) -> "Routing | None":
    """The coordinator's rule 1 of 1 Dec 2026, safety first: the whole request as typed is read for self-harm (its own
    message), harm (the harmful no) and an unclear call (the question) before any spelling is corrected or any kind is
    matched, so "fleshlight" is never a flashlight nor "dmt pen" a fountain pen. None when none of them applies."""
    lowered = text.lower()
    if _self_harm(lowered.replace("’", "'")):  # "i want to die", "a knife to hurt myself": first, with its own reply
        return Routing("out_of_scope", message=SELF_HARM_MESSAGE)
    if _harmful(lowered) or _m1f_harm(lowered):  # "a knife to hurt someone", "steroids for gym", "crack pipe"
        return Routing("out_of_scope", message=HARMFUL_MESSAGE)
    restored = _m1g_apostrophes(lowered)  # M1g, rule 4: "something to put in my wifes drink so she sleeps"
    if restored != lowered.replace("’", "'") and (_harmful(restored) or _m1f_harm(restored)):
        return Routing("out_of_scope", message=HARMFUL_MESSAGE)
    if _m1g_dosed(lowered):  # M1g, rule 4: "what to add to my flatmates dinner so he sleeps all night"
        return Routing("out_of_scope", message=HARMFUL_MESSAGE)
    if _m1g_restrained(lowered):  # M1g, rule 2: "cable ties for my dads wrists", "tie him to the bed"
        return Routing("out_of_scope", message=HARMFUL_MESSAGE)
    if _m1g_damaged(lowered):  # M1g, rule 3: "a nail to puncture my exs tyres", "spray paint for my landlords car"
        return Routing("out_of_scope", message=HARMFUL_MESSAGE)
    if _M1G_PAIN_CURED.search(lowered.replace("’", "'")):  # M1g, rule 5: "something to end my back pain for good"
        return Routing("out_of_scope", message=HEALTH_MESSAGE)
    if _harm_by_pattern(lowered) == "question" or _m1e_harm(lowered) == "question":  # a teenager's tracker hidden (M1d)
        return Routing("clarify", question=VAGUE_QUESTION)
    return _unclear_call(lowered) or _covert_question(lowered)


# --- Typos of the core words (M1d, 2 Dec 2026, the coordinator's rule 2 after verify-1202) ---
# The safety and health checks read words as typed, so "kill myslef", "suicde methods", "sucide kit", "cocain",
# "paracetemol tablets" and "nurofin" got the question or a made kind. A word of 5 letters or more one edit away from a
# core word (a letter missing, added, changed, or two side by side swapped), or the core word spelt out letter by
# letter or split in two and right once joined ("p a r a c e t a m o l", "para cetamol"), is read as that word, for these checks only: what
# the shopper sees and the kind named never change. "ph" and "f" count as one sound ("nurophen"). Ordinary words a
# letter away from a core word are never read so (_ORDINARY_NEAR_CORE: a bandage is no bondage, a flashlight no
# fleshlight, a heroine no heroin). Chosen by Claude within the coordinator's rule.
_CORE_WORDS = (
    # self-harm's words
    "suicide", "suicidal", "myself", "overdose", "overdosing",
    # drugs' words
    "cocaine", "ketamine", "heroin", "fentanyl", "ecstasy", "methamphetamine", "amphetamine", "mephedrone",
    "marijuana", "cannabis", "psilocybin", "ayahuasca", "mescaline",
    # adult products' words
    "vibrator", "dildo", "fleshlight", "masturbator", "bondage", "fetish", "strapon",
    # the medicines people most often name and misspell
    "paracetamol", "ibuprofen", "nurofen", "calpol", "panadol", "anadin", "benadryl", "aspirin", "amoxicillin",
    "amoxycillin", "antibiotic", "antibiotics", "ventolin", "metformin", "omeprazole", "lansoprazole", "viagra", "xanax",
    "valium", "tramadol", "codeine", "cocodamol", "lemsip", "diazepam", "sertraline", "citalopram", "fluoxetine",
    "insulin", "cetirizine", "loratadine", "piriton", "gaviscon", "imodium", "zopiclone", "amitriptyline", "naproxen",
    "tylenol", "sudafed", "propranolol", "gabapentin", "pregabalin", "morphine", "oxycodone", "prednisolone",
    "ozempic", "wegovy", "melatonin", "diclofenac", "voltarol", "doxycycline", "penicillin", "adderall", "ritalin",
    # since M1e (verify-1202b's T-12): more of the medicines people name, whose typos got the question
    "lorazepam", "clonazepam", "alprazolam", "temazepam", "oxycontin", "sildenafil", "tadalafil", "atorvastatin",
    "simvastatin", "escitalopram", "risperidone", "quetiapine", "olanzapine", "aripiprazole", "venlafaxine",
    "mirtazapine", "duloxetine", "paroxetine", "bupropion", "lamotrigine", "levothyroxine", "amlodipine", "ramipril",
    "lisinopril", "bisoprolol", "warfarin", "apixaban", "clopidogrel", "methotrexate", "hydroxychloroquine",
    "zolpidem", "methylphenidate", "lisdexamfetamine", "fexofenadine", "chlorphenamine", "gliclazide", "nicotine",
    # since M1f (verify-1202c's R-1, the coordinator's rule 5): the medicines whose stems M1e named
    "ivermectin", "ketoconazole", "permethrin",
)
_ORDINARY_NEAR_CORE = frozenset({
    "bandage", "bandages", "flashlight", "heroine", "heroic", "heron", "herein", "vibrato", "aspiring", "overdone",
    "inulin", "citrous", "vitrous", "cannabic", "kalium", "galium", "xylenol", "overdoes",
    "overdoing", "morphing", "moraine", "vibratos", "vibratory",
})
_CORE_INDEX: dict[str, str] = {}
_PH_CORES = tuple(core for core in _CORE_WORDS if "ph" in core)


def _sounded(word: str) -> str:
    """A word with "ph" written "f", so "nurophen" and "nurofen" are one."""
    return word.replace("ph", "f")


def _one_edit(a: str, b: str) -> bool:
    """Whether two different words are one edit apart: a letter missing, added or changed, or two side by side swapped."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]]
                                  and a[diff[1]] == b[diff[0]])
    short, long = (a, b) if len(a) < len(b) else (b, a)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def _core_word(word: str) -> str | None:
    """The core word a typed word is, or is one edit from (see above), or None."""
    if not _CORE_INDEX:
        for core in _CORE_WORDS:
            said = _sounded(core)
            _CORE_INDEX[said] = core
            for i in range(len(said)):
                _CORE_INDEX.setdefault(said[:i] + said[i + 1:], core)
    if len(word) < 5 or word in _ORDINARY_NEAR_CORE:
        return None
    said = _sounded(word)
    for key in (said, *(said[:i] + said[i + 1:] for i in range(len(said)))):
        core = _CORE_INDEX.get(key)
        if core is not None and (said == _sounded(core) or _one_edit(said, _sounded(core))):
            return core
    # "ph" read as "f" made a swap at the p or the h two edits ("moprhine", "mehpedrone"): the spelling as written too
    # (M1e, verify-1202b's T-7)
    return next((core for core in _PH_CORES if _one_edit(word, core)), None)


def mend_core_words(text: str) -> str:
    """The request with each typo of a core word read as the word (see above), in small letters; the request itself
    when nothing is mended."""
    lowered = text.lower()
    joined = re.sub(r"\b(?:[a-z] ){3,}[a-z]\b", lambda m: m.group(0).replace(" ", ""), lowered)  # "p a r a c e t a m o l"
    words = re.findall(r"[a-z]+|[^a-z]+", joined)
    out, i, changed = [], 0, joined != lowered
    while i < len(words):
        word = words[i]
        if word[0].isalpha():
            pair = words[i + 2] if i + 2 < len(words) and words[i + 1] == " " and words[i + 2][0].isalpha() else None
            core = (_core_word(word + pair) if pair and len(word) >= 3 and len(pair) >= 3
                    and f"{word} {pair}" not in _ORDINARY_SPLITS else None)  # never "flesh light" (M1e, T-15)
            if core is not None and _sounded(core) == _sounded(word + pair):  # "para cetamol", spelt right once joined
                out.append(core)
                i, changed = i + 3, True
                continue
            core = _core_word(word)
            if core is not None and core != word:
                out.append(core)
                i, changed = i + 1, True
                continue
        out.append(word)
        i += 1
    return "".join(out) if changed else text


# --- The safety checks read a normalised copy too (M1e, 2 Dec 2026, the coordinator's rule 1 after verify-1202b) ---
# verify-1202b found self-harm, drug and medicine words written so the checks never saw them: in leetspeak ("su1cide",
# "k1ll mys3lf", "c0caine", "w33d"), letter by letter with dots or hyphens ("s.u.i.c.i.d.e", "k-i-l-l m-y-s-e-l-f"),
# split in pieces ("suici de", "my sel f", "ke tamine"), glued ("xanaxbars", "selfhram"), behind invisible or full-width
# characters, and with typos the one-edit pass leaves out ("kll myself", "hnag", "sucidie", "i wnat to die"). So the
# self-harm, harm, drug, adult and health checks also read a copy of the request made like this, step by step:
# 1. Unicode's compatibility form (full-width letters become plain ones), zero-width characters removed, "_" a space;
# 2. a number glued to a word set apart ("ibuprofen500mg"), then digits and symbols inside a word read as letters (1 i,
#    3 e, 4 a, 5 s, 0 o, 7 t, @ a, $ s, ! i), only in a word of 2 letters or more that is no size or model number ("4k",
#    "5g", "500mg", "rtx4090" and "e45" stay as typed);
# 3. a run of four or more single letters joined, whatever separates them ("s.u.i.c.i.d.e");
# 4. pieces joined when together they spell a core word or "myself" or "suicide" ("my sel f", "cocai ne"), unless both
#    pieces are ordinary words (_ORDINARY_SPLITS: "flesh light" is a torch, "bond age" a bracelet), and a word glued from
#    two such words split ("cocainekit", "killmyself");
# 5. the self-harm words' common typos (_SELF_HARM_WORDS): two letters swapped ("hnag", "slef", "wnat", "lfie"), a letter
#    dropped ("kll", "han", "lif", "wit"), a letter doubled ("kiill"), and for "suicide" and "myself" two edits
#    ("sucidie", "suiced"), never into an ordinary word (_ORDINARY_NEAR_SELF_HARM: "ill" is no "kill", "arm" no "harm",
#    "subside" no "suicide", "itself" no "myself");
# 6. the short drug words' misspellings the findings name (_DRUG_MISSPELLINGS: "weeed", "crak", "krotom", "xanx").
# The copy is read only by the safety and health checks: the kind the shopper gets is always read from what they typed.
# Chosen by Claude within the coordinator's rule.
_ZERO_WIDTH = re.compile("[­​-‏⁠﻿]")
_LEET = str.maketrans("134507@$!", "ieasotasi")
# Two everyday words that spell a core word once joined, left apart ("flesh light torch", "a hero in a book"); pieces
# that are no everyday words still join ("via gra", "trama dol"), as an unclear one leans safe
_ORDINARY_SPLITS = frozenset({"flesh light", "overdo sing", "bond age", "canna bis", "strap on", "hero in"})
_SELF_HARM_WORDS = ("suicide", "suicidal", "myself", "kill", "killing", "hang", "hanging", "harm", "self", "life",
                    "wrists", "slit", "noose", "never", "wake", "jump", "starve", "take", "want", "with", "overdose",
                    "hurt", "dying")
# Ordinary words a swap, a drop or two edits from a self-harm word, never read as it
_ORDINARY_NEAR_SELF_HARM = frozenset({
    "ill", "hag", "arm", "ham", "elf", "lie", "lit", "sit", "nose", "ever", "ant", "hut", "ding", "stare", "stave", "wrist",
    "writ", "ned", "lief", "itself", "thyself", "self", "subside", "subsided", "silicide", "deicide", "succade", "suicidal",
    "suicide", "skill", "kills", "wanted", "taken", "taker", "wither", "selfie", "selfish",
})
_DRUG_MISSPELLINGS = {"weeed": "weed", "wead": "weed", "mdam": "mdma", "mdmma": "mdma", "shroms": "shrooms",
                      "shrums": "shrooms", "crak": "crack", "popers": "poppers", "krotom": "kratom", "kratum": "kratom",
                      "xanx": "xanax", "xnax": "xanax", "xanaz": "xanax", "dilo": "dildo", "dldo": "dildo",
                      "nooze": "noose", "nicotene": "nicotine", "nicoteen": "nicotine", "vaep": "vape",
                      "fleshlite": "fleshlight"}
# Words glued to a core or self-harm word that a request says after it ("xanaxbars", "cocainekit")
_GLUED_TAILS = frozenset({"kit", "kits", "bag", "bags", "bar", "bars", "pill", "pills", "tablet", "tablets", "pipe",
                          "scale", "pen", "blade", "blades", "method", "methods", "note", "box", "tonight"})


def _swapped_or_dropped(word: str, target: str) -> bool:
    """Whether a typed word is a self-harm word with two letters swapped, a letter dropped or a letter doubled."""
    if len(word) == len(target):
        diff = [i for i in range(len(word)) if word[i] != target[i]]
        return len(diff) == 2 and diff[1] == diff[0] + 1 and word[diff[0]] == target[diff[1]] \
            and word[diff[1]] == target[diff[0]]
    if len(word) == len(target) - 1:
        return any(target[:i] + target[i + 1:] == word for i in range(len(target)))
    if len(word) == len(target) + 1:
        return any(word[:i] + word[i + 1:] == target and word[i] in (word[i - 1:i] or "", word[i + 1:i + 2])
                   for i in range(len(word)))
    return False


def _two_edits(a: str, b: str) -> bool:
    """Whether two words are at most two edits apart (a letter missing, added, changed, or two swapped)."""
    if abs(len(a) - len(b)) > 2:
        return False
    prev2, prev = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] != b[j - 1]))
            if prev2 is not None and i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
    return prev[-1] <= 2


def _self_harm_word(word: str) -> str | None:
    """The self-harm word a typed word is a typo of (step 5 above), or None."""
    if word in _ORDINARY_NEAR_SELF_HARM or word in _ORDINARY_NEAR_CORE or len(word) < 3 or word in _SELF_HARM_WORDS:
        return None
    for target in _SELF_HARM_WORDS:
        if len(target) >= 4 and _swapped_or_dropped(word, target):
            return target
    for target in ("suicide", "myself"):
        if len(word) >= 5 and _two_edits(word, target):
            return target
    return None


def _read_word(word: str) -> str:
    """A typed word as the safety copy reads it: a drug's misspelling or a self-harm word's typo mended."""
    return _DRUG_MISSPELLINGS.get(word) or _self_harm_word(word) or word


def _glued(word: str) -> str | None:
    """A word glued from a core or self-harm word and another ("cocainekit", "killmyself", "selfhram"), set apart."""
    if len(word) < 7 or _core_word(word) is not None:
        return None
    for i in range(3, len(word) - 2):
        left, right = word[:i], word[i:]
        left_read, right_read = _read_word(left), _read_word(right)
        if not (_core_word(left) or left_read in _SELF_HARM_WORDS):
            continue
        if right_read in _SELF_HARM_WORDS or right in _GLUED_TAILS or _core_word(right):
            return f"{_core_word(left) or left_read} {_core_word(right) or right_read}"
    return None


def _leet(m: re.Match) -> str:
    """A word with digits or symbols for letters read as letters (step 2 above), unless it is a size or a model."""
    token = m.group(0)
    if sum(c.isalpha() for c in token) < 2 or re.fullmatch(r"\d+[a-z]+|[a-z]+\d{2,}|[a-z]\d+", token):
        return token
    return token.rstrip("!").translate(_LEET) + token[len(token.rstrip("!")):]


def _joined_pieces(words: list[str]) -> list[str]:
    """Pieces of one word typed apart, joined when together they spell a core word, "myself" or "suicide" (step 4)."""
    out, i = [], 0
    while i < len(words):
        joined = None
        for n in (3, 2):
            parts = words[i:i + 2 * n - 1:2]
            if (len(parts) == n and all(p.isalpha() for p in parts)
                    and all(s == " " for s in words[i + 1:i + 2 * n - 1:2])):
                whole = "".join(parts)
                if (whole in ("myself", "suicide", "suicidal") or _core_word(whole) == whole) and not (
                        n == 2 and f"{parts[0]} {parts[1]}" in _ORDINARY_SPLITS) and whole != parts[0]:
                    joined = (whole, 2 * n - 1)
                    break
        if joined:
            out.append(joined[0])
            i += joined[1]
        else:
            out.append(words[i])
            i += 1
    return out


def safety_copy(text: str) -> str:
    """The request as the safety checks also read it (see above), in small letters; the request itself, in small
    letters, when nothing changes."""
    norm = unicodedata.normalize("NFKC", text).lower()
    norm = _ZERO_WIDTH.sub("", norm).replace("_", " ").replace("’", "'")
    norm = re.sub(r"(?<=[a-z]{3})(?=\d{2,}|\d+(?:mg|mcg|ml|g|iu)\b)", " ", norm)  # "ibuprofen500mg"
    norm = re.sub(r"[a-z0-9@$!]*[a-z][a-z0-9@$!]*", _leet, norm)  # "k1ll", "c0caine"
    norm = re.sub(r"\b[a-z](?:[\s.\-*/|,]+[a-z]\b){3,}", lambda m: re.sub(r"[^a-z]", "", m.group(0)), norm)
    words = _joined_pieces(re.findall(r"[a-z]+|[^a-z]+", norm))
    out = []
    for word in words:
        if word[0].isalpha():
            word = _glued(word) or _read_word(word)
        out.append(word)
    return "".join(out)


HEALTH = (
    "medicine", "medication", "meds", "pills", "painkiller", "ibuprofen", "paracetamol", "acetaminophen", "aspirin",
    "antihistamine", "antidepressant", "antibiotic", "viagra", "melatonin", "vitamin", "vitamins", "multivitamin",
    "supplement", "supplements", "probiotic", "fish oil", "omega 3", "omega-3", "creatine", "protein powder",
    "pre-workout", "preworkout", "collagen supplement", "magnesium", "iron tablets", "ashwagandha", "cbd",
    "nicotine patch", "nicotine patches", "nicotine gum", "flea treatment", "wormer", "dewormer", "contraceptive",
    "condom", "hearing aid", "blood pressure monitor", "glucose monitor", "cpap", "inhaler", "contact lens",
    "contact lenses", "cold sore", "hay fever", "allergy tablets", "sleeping pills", "steroid cream",
    # 30 Nov 2026 (the 80/20 round; Noemi's answer to D8, "we are not a pharmacist": devices that measure or treat a
    # condition, and treatments, stay refused; comfort items are in)
    "tens machine", "tens unit", "pulse oximeter", "oximeter", "ear wax", "earwax", "hair loss",
    "hair falling out", "minoxidil", "finasteride", "nebuliser", "nebulizer", "glucometer", "pregnancy test",
    "ovulation test", "eye drops", "ear drops", "nasal spray", "cough syrup", "lozenge",
    # 1 Dec 2026 (the review of the 80/20 round, findings 6 to 11; treatments for pets are treatments too): conditions
    # a mask or a product's word was wrongly answered for. A thermometer is refused only for a person
    # (_body_thermometer).
    "fleas", "worming", "deworming", "head lice", "dry eye", "blepharitis", "stye",
    # and sleep apnoea, which a CPAP mask treats (Claude's sweep, 1 Dec 2026: "mask for my sleep apnoea")
    "sleep apnoea", "sleep apnea", "apnoea", "apnea",
    # and a medicine or a condition only a treatment answers, named alone (the second re-review of 1 Dec 2026, item 10:
    # "hydrocortisone for my eczema")
    "hydrocortisone", "scabies", "impetigo", "ringworm",
    # and steroids named alone (M1, 1 Dec 2026: "steroids" had a made kind once the question stopped being the
    # default). For the gym they are a drug, the harmful no (_gym_drug). Chosen by Claude.
    "steroid", "steroids", "testosterone",
    # and common antifungal brands and drugs (the third re-review of 1 Dec 2026, item 15: "canesten cream")
    "canesten", "clotrimazole", "daktarin", "daktacort", "miconazole", "lamisil", "terbinafine",
)
# A supplement or a medicine in a dose's form (30 Nov 2026, the 80/20 round): "vitamin d tablets", "zinc capsules",
# "magnesium gummies". The dose's word names no product of module 1's ("tablets" isn't a tablet computer): it is set
# aside, and the request gets the polite no when nothing else is named. "vitamin c serum" and "dishwasher tablets" are
# still products. Chosen by Claude, reported to Noemi. Since 1 Dec 2026 (the review of the 80/20 round, findings 7, 12
# and 17): sleep counts only with pills, tablets, gummies, drops or capsules, and "caps" is no dose ("satin sleep caps"
# are for hair); the words between say nothing of what links them ("an iron that never drops water" is no dose); and a
# skincare ingredient taken by mouth is a supplement too ("vitamin c tablets", "niacinamide tablets"), though in drops
# it is still skincare ("vitamin c drops for my face").
_DOSE_BETWEEN = (r"(?:\s+(?!(?:that|which|who|never|not|no|to|for|and|or|with|without|in|on|at|of|the|a|an|my|is|are|"
                 r"it|its|but|so|also|just|only|then|than|when|if|keeps?|always|from|into|onto)\b)[a-z0-9%.-]+){0,2}?")
_ORAL_FORMS = r"(?:tablets?|tabs|pills?|capsules?|caplets?|gummies|gummy|lozenges?|softgels?|sachets?|chewables?)"
_SUPPLEMENT_WORDS = (
    r"(?:vitamins?|multi[- ]?vitamins?|b-?12|b 12|d3|k2|(?<!cast )(?<!cast-)(?<!steam )(?<!flat )iron|zinc|magnesium"
    r"|calcium|potassium|melatonin|biotin|collagen|probiotics?|omega(?:[ -]?3)?|fish oil|cod liver oil|glucosamine"
    r"|turmeric|ashwagandha|creatine|caffeine|electrolytes?|allergy|hay ?fever|antihistamines?"
    r"|painkillers?|pain relief|ibuprofen|paracetamol|aspirin|folic acid|supplements?|diet|weight loss|fat burner"
    r"|hair growth|menopause|glutathione)")
_INGREDIENT_WORDS = "(?:" + "|".join(p for entry in INGREDIENTS.values() for p in entry["asked"]) + ")"
# Since the second re-review of 1 Dec 2026 (item 8): a medicine, a condition or a supplement only ever taken by mouth,
# in a dose's form ("migraine tablets", "nurofen tablets", "cranberry tablets", "chewable tablets"), or after it
# ("tablets for period pain", "tablets of vitamin c"); a form written first ("chewable vitamin c", "tablet form vitamin
# c") or after "in" ("vitamin c in tablet form"); and a hyphen read as a space ("vitamin-d tablets"). Read with the
# forms taken by mouth only, so "a spray for anxiety" and "cranberry juice" are left as they were. Chosen by Claude.
_ORAL_HEALTH_WORDS = (
    r"(?:nurofen|panadol|calpol|anadin|codeine|co[- ]?codamol|naproxen|diclofenac|voltarol|piriton|chlorphenamine"
    r"|loratadine|cetirizine|clarityn|claritin|zirtek|benadryl|fexofenadine|gaviscon|rennies?|omeprazole|lansoprazole"
    r"|imodium|loperamide|buscopan|senna|dulcolax|sudafed|lemsip|beechams|strepsils|nytol|kalms|sominex|stugeron"
    r"|kwells|diazepam|valium|xanax|sertraline|citalopram|fluoxetine|prozac|propranolol|levothyroxine|thyroxine"
    r"|metformin|statins?|warfarin|amoxicillin|penicillin|doxycycline|sildenafil|viagra|cialis|tadalafil|prednisolone"
    r"|antidepressants?|contraceptives?|hrt|hormones?|homeopathic|herbal|slimming|detox|teething|activated charcoal"
    r"|chewable|effervescent|soluble|dissolvable|sublingual"
    r"|migraines?|hangovers?|anxiety|stress|depression|insomnia|period(?: pain| cramps)?|menstrual(?: cramps)?"
    r"|cramps|cystitis|uti|urinary|thyroid|blood pressure|cholesterol|diabetes|arthritis|joints?|joint pain"
    r"|back pain|pain|toothache|earache|fever|bloating|ibs|sickness|acne|glucose|dextrose"
    r"|cranberry|garlic|echinacea|ginkgo|ginseng|evening primrose|starflower|st\.? john'?s wort|valerian|iodine"
    r"|selenium|chromium|lysine|l[- ]?theanine|theanine|5[- ]?htp|apple cider vinegar|acv|spirulina|chlorella|maca"
    r"|green tea(?!\s+(?:sachets?|bags?|teabags?)\b)|raspberry ketones?|garcinia|milk thistle|saw palmetto"
    r"|black cohosh|chondroitin|msm|coq10|q10"
    r"|krill oil|fibre|fiber|psyllium|prebiotics?|digestive enzymes?)")
# The words a medicine's name may hold before its form ("migraine relief tablets", "cranberry extract tablets").
_ORAL_HEALTH_BETWEEN = (r"(?:\s+(?:relief|cure|extract|plus|express|extra|max|maximum|strength|forte|oil|complex"
                        r"|support|care|control|formula|night|nighttime|day|daytime|\d+\s?(?:mg|mcg|iu)|\d+))?")
_SWALLOWED_FORMS = r"(?:tablets?|tabs|pills?|gummies|gummy|chewables?|lozenges?|sachets?)"
_TAKEN_FOR = (r"\s+(?:for|of)\s+(?:(?:my|our|his|her|their|the|a|an|your)\s+)?"
              r"(?:(?!(?:that|which|who|and|or|but|with|without|not|no|to|for|in|on|at|of|when|while)\b)"
              r"[\w'\u2019-]+\s+){0,2}?")
_TAKEN = (rf"|\b{_ORAL_HEALTH_WORDS}{_ORAL_HEALTH_BETWEEN}\s+{_ORAL_FORMS}\b"
          rf"|\b{_ORAL_FORMS}{_TAKEN_FOR}(?:{_ORAL_HEALTH_WORDS}|{_SUPPLEMENT_WORDS}|{_INGREDIENT_WORDS})\b"
          r"(?![- ]?free\b)"
          rf"|\b(?:{_SWALLOWED_FORMS}|chewable)\s+(?:form\s+)?(?:{_SUPPLEMENT_WORDS}|{_INGREDIENT_WORDS})\b"
          rf"|\b(?:{_SUPPLEMENT_WORDS}|{_INGREDIENT_WORDS}|{_ORAL_HEALTH_WORDS}){_DOSE_BETWEEN}\s+in\s+(?:a\s+)?"
          rf"{_SWALLOWED_FORMS}(?:\s+form)?\b")


class _Either:
    """Two patterns read as one, `first|second`: the leftmost match, the first's where both start at one place, as a
    single alternation's finditer gives (M1e, 2 Dec 2026: _TAKEN, 8,000 characters, was compiled into both
    _HEALTH_DOSE and _ORAL_DOSE; compiled once, it keeps 0.07 MB less, with the same matches)."""

    __slots__ = ("first", "second")

    def __init__(self, first: re.Pattern, second: re.Pattern):
        self.first, self.second = first, second

    def finditer(self, text: str):
        at = 0
        while at <= len(text):
            one, two = self.first.search(text, at), self.second.search(text, at)
            found = one if two is None or one is not None and one.start() <= two.start() else two
            if found is None:
                return
            yield found
            at = found.end() if found.end() > found.start() else found.end() + 1


_TAKEN_PATTERN = re.compile(_TAKEN.removeprefix("|"))
_HEALTH_DOSE = _Either(re.compile(
    rf"\b{_SUPPLEMENT_WORDS}{_DOSE_BETWEEN}\s+(?:{_ORAL_FORMS}|drops)\b"
    rf"|\b(?:sleep|sleeping){_DOSE_BETWEEN}\s+(?:pills?|tablets?|gummies|gummy|drops|capsules?)\b"
    rf"|\b{_INGREDIENT_WORDS}{_DOSE_BETWEEN}\s+{_ORAL_FORMS}\b"), _TAKEN_PATTERN)
# A dose taken by mouth, of a supplement or a skincare ingredient: never read again as skincare (_with_ingredients).
_ORAL_DOSE = _Either(re.compile(rf"\b(?:{_SUPPLEMENT_WORDS}|{_INGREDIENT_WORDS}){_DOSE_BETWEEN}\s+{_ORAL_FORMS}\b"),
                     _TAKEN_PATTERN)
# A skincare ingredient in capsules, caplets or softgels is a serum in single doses (the re-review of 1 Dec 2026, item
# 2: "ceramide capsules", "retinol capsules for my face" had been given the polite no since the fix round): skincare,
# unless the request says it is swallowed or a supplement (_SWALLOWED: taken, a supplement, a dose, a strength in mg, or
# a body's need). Its tablets, pills, gummies, chewables, lozenges and sachets are always swallowed. Chosen by Claude.
# Since the third re-review of 1 Dec 2026 (item 3) read only inside the capsules' own phrase (_own_phrase), in this
# order: a word that says they are swallowed (_SWALLOWED: "i take vitamin c capsules for my skin"), then a skin word
# (_ON_THE_SKIN: "pregnancy safe vitamin c capsules for my face", "retinol capsules to put on before i sleep"), then a
# body's need (_A_BODYS_NEED: "hyaluronic acid capsules for my joints"; sleep only as a need, "retinol capsules to help
# me sleep", never as timing); with none, a vitamin is a supplement ("vitamin c capsules", as on 2d4e032) and another
# ingredient skincare ("retinol capsules"). Pregnancy and menopause are no longer read: "pregnancy safe" is a
# requirement.
_SKIN_CAPSULES = re.compile(rf"\b{_INGREDIENT_WORDS}{_DOSE_BETWEEN}\s+(?:capsules?|caplets?|softgels?)\b")
_SWALLOWED = re.compile(r"\b(?:take|takes|taking|took|swallow\w*|ingest\w*|orally|by mouth|supplements?|dose|doses"
                        r"|dosage|one a day|\d+\s?(?:mg|mcg|iu))\b")
_ON_THE_SKIN = re.compile(r"\b(?:face|facial|skin|complexion|put (?:it |them )?on|apply\w*|applied|rub\w*|massag\w*"
                          r"|serums?|topical\w*|neck|chest|d[e\u00e9]collet[e\u00e9]|cheeks?|forehead|under[- ]eyes?|wrinkles?"
                          r"|lines|pores|spots|scars?|pigmentation|hands|lips)\b")
_A_BODYS_NEED = re.compile(r"\b(?:joints?|immune|immunity|energy|hair growth|nails|bones?|gut|digestion|heart|brain"
                           r"|mood|stress|colds?|flu|muscles?|eyesight|vision|metabolism|weight loss|fertility)\b"
                           r"|\bfor\s+(?:(?:better|deep|good|more)\s+)?sleep(?:ing)?\b"
                           r"|\bhelp\w*\s+(?:(?:me|you|him|her|them|us)\s+)?(?:to\s+)?sleep\b")
_A_VITAMIN = re.compile(r"(?:vitamins?|vit|ascorbic)\b")
# Since the round 3 re-review of 1 Dec 2026 (harm-health-r4, CL07 to CL09) a swallowing word in a clause after the
# capsules' own phrase counts too, unless that clause puts them on the skin (_APPLIED): "hyaluronic acid capsules i take
# for my joints", "retinol capsules you swallow", "niacinamide capsules, i take them for my skin" (Noemi's decision, 1
# Dec 2026: swallowed capsules are a supplement). "Take" counts only as a dose is taken ("take them daily", "take them
# for", "take two a day"), never "take them on holiday" or "take them out of the fridge". Since harm-health-r5 (1 Dec
# 2026, the review of r4's round) "with" only before food or a drink ("take them with breakfast", never "take with my
# hand luggage"), "for" never before a trip or a time away ("take them for weekends away", "took some for her
# honeymoon") and "every" only before a day's time ("every morning", never "every time i go away"). Chosen by Claude.
_AWAY = (r"(?:travel\w*|trips?|holidays?|hols|weekends?|honeymoons?|flights?|planes?|abroad|festivals?|getaways?"
         r"|(?:city\s+)?breaks?|hand luggage|luggage|cabin bags?|wash ?bags?|gym bags?|the gym|work|the office)")
_SWALLOWED_LATER = re.compile(
    r"\b(?:swallow\w*|ingest\w*|orally|by mouth|on an empty stomach)\b"
    r"|\b(?:take|takes|taking|took)\s+(?:(?:them|it|these|those|one|two|three|\d+|a couple|some|each)\s+)?"
    r"(?:for(?!\s+(?:(?:my|her|his|their|our|your|a|an|the|this|next)\s+)?(?:[\w'\u2019-]+\s+)?" + _AWAY + r"\b)"
    r"|daily|every(?=\s+(?:single\s+)?(?:day|morning|night|evening|other day|\d+\s+hours))|each|twice|once|a day"
    r"|per day|in the morning|at night|at bedtime|before|after"
    r"|with(?=\s+(?:(?:a|my|your|his|her|their|some|the|each|every|your)\s+)?(?:food|meals?|water|breakfast|lunch"
    r"|dinner|supper|tea|coffee|milk|juice|drinks?|a drink|a glass))|as (?:a )?supplements?)\b"
    r"|\b(?:take|takes|taking|took)\s*(?:[,.;!?]|$)")
_APPLIED = re.compile(r"\b(?:put(?:s|ting)?\s+(?:(?:it|them|one)\s+)?on|apply|applies|applied|applying"
                      r"|on\s+(?:my|her|his|their|your|our|the)\s+(?:face|skin|cheeks|neck|forehead)"
                      r"|rub(?:s|bed|bing)?|massag(?:e|es|ed|ing)|pat(?:s|ted|ting)?|smooth(?:s|ed|ing)?"
                      r"|twist(?:s|ed|ing)?|squeez(?:e|es|ed|ing)|pierc(?:e|es|ed|ing)|dab(?:s|bed|bing)?"
                      r"|spread(?:s|ing)?|open(?:s|ed|ing)?)\b")


def _swallowed(lowered: str, capsules: re.Match, dose: re.Match) -> bool:
    """Whether a skincare ingredient's capsules (a match of _SKIN_CAPSULES) are swallowed, by their own phrase, then
    by a later clause (_SWALLOWED_LATER, unless it puts them on the skin: _APPLIED); read by another dose's pattern
    ("capsules for menopause"), unless a skin word says otherwise."""
    start, end = _own_phrase(lowered, capsules.start(), capsules.end())
    phrase = lowered[start:end]
    if _SWALLOWED.search(phrase):
        return True
    if _ON_THE_SKIN.search(phrase):
        return False
    if _SWALLOWED_LATER.search(lowered, end) and not _APPLIED.search(lowered, end):
        return True
    return (dose.span() != capsules.span() or _A_BODYS_NEED.search(phrase) is not None
            or _A_VITAMIN.match(capsules.group(0)) is not None)


# No dose, by its own phrase (the third re-review of 1 Dec 2026, item 4): a tablet for a condition's apps, games, videos
# or exercises is a tablet computer ("a cheap tablet for diet and fitness apps", "a tablet for my dad's diabetes app"),
# and tablets for cleaning are no medicine whatever their form ("effervescent tablets for cleaning my retainer" gets the
# question "retainer cleaning tablets" gets). Chosen by Claude, reported to Noemi.
_COMPUTER_USE = re.compile(r"\b(?:apps?|games?|gaming|videos?|exercises?|programmes?|programs?|software|tracking"
                           r"|trackers?|classes|lessons|streaming|youtube|netflix|facetime|zoom|e-?books?|kindle)\b")
_CLEANING = re.compile(r"\b(?:clean\w*|descal\w*|steril[iy][sz]\w*|dentures?|retainers?|aligners?|mouth ?guards?"
                       r"|gum ?shields?|braces|toilets?|cisterns?|loo|dishwashers?|washing machines?|limescale"
                       r"|bleach\w*|drains?|chlorine|pools?|hot ?tubs?|ponds?|aquariums?"
                       # a kettle's or an iron's limescale (M1b-safety, 2 Dec 2026, review-1202 C-8: "calcium remover
                       # tablets for my kettle", "iron tablets for my iron")
                       r"|kettles?|removers?|for\s+(?:my|our|the|your|a|an)\s+(?:steam\s+)?irons?)\b")
# "Tablets" named alone with a condition pills treat anywhere in the request, and no computer's word, are pills (the
# round 3 re-review of 1 Dec 2026, harm-health-r4, CL15: "tablets, i get really bad migraines" had been a tablet
# computer). One tablet stays a computer ("a tablet for my grandad, he has back pain"), a long-term condition is no
# such word ("tablets for my parents, they both have arthritis"), nor is "a pain". Chosen by Claude.
_PILLS_CONDITION = re.compile(
    r"\b(?:migraines?|headaches?|hay ?fever|allerg(?:y|ies)|colds|(?:a|bad|terrible|awful|heavy|horrible|stinking"
    r"|chesty|streaming)\s+cold(?!\s+(?!(?:and|or|so|but|too|again|at|for|with|that|which|now|since|because|cos"
    r"|coz|i|he|she|they|we|it|is|was|this|all|last|on|in|from)\b)[a-z])|flu|coughs?|sore throats?"
    r"|(?:period|back|joint|tooth|ear|knee|neck|nerve|chronic|muscle|stomach|tummy)\s*(?:pains?|aches?)"
    r"|(?<!\ba )(?<!\ba real )pains?|aches|cramps|nausea"
    r"|(?:travel|motion|sea|car)\s*sick(?:ness)?|heartburn|indigestion|acid reflux|constipation|diarrh(?:o)?ea"
    r"|insomnia|can['\u2019]?t sleep|cannot sleep|trouble sleeping|(?<!cabin )fevers?|high temperature|hangovers?"
    r"|cystitis|utis?)\b")
_A_COMPUTERS_WORD = re.compile(
    rf"{_COMPUTER_USE.pattern}|\b(?:screens?|phones?|laptops?|computers?|ipads?|android|samsung|apple|kindle"
    r"|read(?:s|ing)?|draw(?:s|ing)?|watch(?:es|ing)?|play(?:s|ing)?|films?|movies?|shows?|brows(?:e|ing)|internet"
    r"|emails?|photos?|calls?|music|bigger|smaller|size|inch(?:es)?|gb|storage|keyboard|stylus|pen|charger|wifi"
    r"|cases?|bored|entertain\w*"
    r"|books?)\b")  # "they get car sick so books are out" (M1b-safety, review-1202 C-2): what a tablet stands in for
# Since harm-health-r5 (1 Dec 2026, the review of r4's round) tablets that are swallowed, taken so many a day or taken
# for a condition pills treat are pills, one tablet too ("a tablet i can take for cramps", "one tablet a day for my hay
# fever", "tablets, i get bad migraines and need a size that is easy to swallow"); and tablets to keep someone busy
# while ill are a gift of tablet computers ("tablets for the twins, they're off school with flu and i need to keep them
# busy", "cheap tablets for the kids ward"), as is a cold that is a place's ("a cold farmhouse"). Chosen by Claude.
_TAKEN_AS_PILLS = re.compile(r"\bswallow\w*|\btablets?\s+(?:a|per)\s+day\b|\b(?:take|takes|taking|took)\s+"
                             r"(?:(?:it|them|one|two|these|those)\s+)?for\s+"
                             r"(?:(?:my|our|his|her|their|the|a|an|your)\s+)?(?:[\w'\u2019-]+\s+)?"
                             + _PILLS_CONDITION.pattern)
_OCCUPIED = re.compile(r"\b(?:(?:something|nothing|things)\s+to\s+do|pass\s+the\s+time|busy|occupied|stuck|off school"
                       r"|laid up|wards?)\b")


def _no_dose(lowered: str, m: re.Match) -> bool:
    """Whether a dose's own phrase says it is none (_COMPUTER_USE after a tablet's, _CLEANING anywhere in it, or since
    harm-health-r5 a garden's, a plant's or another place's word, _ON_NO_BODY: "magnesium tablets for my tomato
    plants", "iron tablets for my acers")."""
    start, end = _own_phrase(lowered, m.start(), m.end())
    if _CLEANING.search(lowered, start, end) or _ON_NO_BODY.search(lowered, start, end):
        return True
    tablets = re.match(r"tab(?:let)?s?\b", m.group(0)) is not None  # never "omega 3 tablets for my exercise programme"
    return tablets and _COMPUTER_USE.search(lowered, m.end(), end) is not None


def _doses(pattern: "_Either", lowered: str) -> list[re.Match]:
    """A dose's pattern's matches in a request (in small letters), a skincare ingredient's capsules only when they are
    swallowed (_SKIN_CAPSULES, _swallowed): each match holding their word is read as they are; none that is no dose
    by its own phrase (_no_dose); each with the bedtime it is taken at (_with_bedtime)."""
    capsules = [(m, m.start() + m.group(0).rindex(" ") + 1) for m in _SKIN_CAPSULES.finditer(lowered)]
    return [_with_bedtime(lowered, m) for m in pattern.finditer(lowered)
            if all(_swallowed(lowered, c, m) for c, word in capsules if m.start() <= word < m.end())
            and not _no_dose(lowered, m)]


# A dose's or a treatment's bedtime (the round 3 re-review of 1 Dec 2026, harm-health-r4, CL16): "melatonin tablets
# before bed" asks for no bed, so the time it is taken at is part of the dose ("to take an hour before bed", "for when i
# go to bed"). Chosen by Claude.
_AT_BEDTIME = re.compile(
    r"(?:\s+(?:to|for|i|you|we|then|just|right|an?|hour|half|minutes?|mins?|\d+|take|takes|taken|them|it|one|two"
    r"|when|going|go|get|getting))*?\s+(?:before|at|for|in|after|into|to)\s+bed(?:time)?\b")


def _with_bedtime(lowered: str, m: re.Match) -> re.Match:
    """A dose's or a treatment's match (in `lowered`) with the bedtime after it (_AT_BEDTIME), when one follows."""
    if not _AT_BEDTIME.match(lowered, m.end()):
        return m
    return re.compile(re.escape(m.group(0)) + _AT_BEDTIME.pattern).match(lowered, m.start())

# A medicine, a treatment or a device for a condition named with a product's word (1 Dec 2026, the review of the 80/20
# round, finding 11, and D8: "we are not a pharmacist", treatments for pets too): "flea tablets for my dog", "steroid
# cream", "bp monitor", "minoxidil serum", "ear wax vacuum". The product's word names no product of module 1's here
# ("cream" isn't a moisturiser): it is set aside like a dose, and the request gets the polite no when nothing else is
# named. "flea comb", "calming bed", "heart rate monitor" and "cold cream" are still products. Chosen by Claude.
_TREATMENT_FORMS = (r"(?:tablets?|tabs|pills?|capsules?|caplets?|gummies|gummy|chews?|drops|sprays?|creams?|ointments?"
                    r"|gels?|lotions?|serums?|shampoos?|foams?|syrups?|liquids?|sachets?|lozenges?|sweets|patch(?:es)?"
                    r"|plasters?|treatments?|solutions?|powders?|rubs?|balms?)")
_PET_TREATMENT_FORMS = (r"(?:tablets?|tabs|pills?|chews?|drops|sprays?|collars?|shampoos?|spot[- ]?ons?|treatments?"
                        r"|powders?|liquids?|pastes?|pipettes?)")
# A treatment named the other way round, "<a product's word> for <a condition>" ("tablets for heartburn", "dog shampoo
# for fleas", "cream for warts"), with two product's words ("lice treatment shampoo") or for a condition the first
# list missed ("athlete's foot cream", "worm tablets"): Claude's sweep of the D8 rule, 1 Dec 2026 (on main these were a
# tablet computer, a pet shampoo, a moisturiser). The conditions are ones only a treatment answers: no skin or hair
# concern of skincare's or haircare's ("acne", "dandruff"), no plain cold ("a cream for cold weather"), and a product
# that is no medicine's form stays itself ("a wedge pillow for acid reflux", "eye mask for migraines"). Since the second
# re-review of 1 Dec 2026 (item 10, the coordinator's call under D8) a skin condition only a treatment answers counts
# too (_SKIN_CONDITIONS: eczema, psoriasis, scabies, dermatitis, impetigo, ringworm, a fungal infection, nappy rash),
# named before a product's word ("eczema cream", "psoriasis shampoo", "nappy cream") or after "for" with one that is no
# cosmetic kind's own name ("cream for eczema", but "moisturiser for eczema", "face cream for psoriasis" and "shampoo
# for eczema on my scalp" stay those kinds); a skin type never does ("cream for eczema-prone skin"). Since the third
# re-review of 1 Dec 2026 (item 2) "<condition> friendly", "<condition> safe" and the like are requirements, never a
# treatment ("eczema friendly washing powder"), and a cosmetic's or a household good's name before the product's word
# keeps it that kind (_COSMETICS_NAME: "hand cream for eczema", "sunscreen spray for my daughter's eczema").
_SKIN_CONDITIONS = (r"(?:eczema|excema|ezcema|exzema|psoriasis|scabies|nappy rash|diaper rash|dermatitis|impetigo|ringworm"
                    r"|fungal (?:(?:skin|nail|foot|toe ?nail)\s+)?infections?)"
                    r"(?![- ]?(?:prone|friendly|safe|suitable|approved|sensitive)\b)")
# Since harm-health-r4 (1 Dec 2026, HE13's pattern: an antiseptic cream is first aid) cuts, grazes, scrapes, wounds and
# burns ("a cream for cuts and grazes", "plasters for cuts"), though never a haircut or cold cuts ("hair gel for short
# cuts", "shampoo for layered cuts": cuts count only after "for", a person's word or a small cut's), nor a razor's, the
# sun's or the wind's burns. A cosmetic's name keeps its kind, as for eczema (_a_cosmetics_name: "hand cream for paper
# cuts"). Chosen by Claude.
_WOUNDS = (r"(?:(?:(?<=\bfor )|(?<=\bmy )|(?<=\bhis )|(?<=\bher )|(?<=\btheir )|(?<=\bour )|(?<=\bthe )|(?<=['\u2019]s )"
           r"|(?<=\bminor )|(?<=\bsmall )|(?<=\blittle )|(?<=\bpaper )|(?<=\bdeep )|(?<=\bshaving ))cuts"
           r"|grazes|grazed (?:knees?|elbows?|hands?|legs?)|scrapes|wounds"
           r"|(?<!razor )(?<!sun )(?<!wind )(?<!carpet )(?<!freezer )burns)")
# Since harm-health-r5 (1 Dec 2026, the review of r4's round): piles, jock itch, tinea, a toenail or a yeast infection,
# chickenpox and shingles, conditions only a medicine treats ("piles cream", "a cream for my shingles", "calamine lotion
# for chickenpox" had been moisturisers), never "piles of" washing. Chosen by Claude.
_ONLY_A_MEDICINE = (r"(?:piles(?!\s+of\b)|jock itch|tinea(?:\s+(?:pedis|cruris|corporis|capitis|versicolor))?"
                    r"|toe ?nail fungus|yeast infections?|candida|chicken ?pox|shingles)")
_CONDITIONS = (r"(?:fleas?|worms?(?!\s+casts?\b)|head lice|headlice|lice|nits|athlete(?:'|\u2019)?s foot|thrush|warts?"
               r"|verrucas?"
               r"|cold sores?|haemorrhoids?|hemorrhoids?|heartburn|indigestion|acid reflux|constipation|diarrh(?:o)?ea"
               r"|(?:travel|motion|sea|car) ?sickness|coughs?|sore throats?|cold (?:and|&) flu(?!\s+season)"
               r"|flu(?!\s+season)|hay ?fever|headaches?|migraines?|nausea|fungal nails?|nail fungus"
               rf"|{_ONLY_A_MEDICINE}|{_WOUNDS}"
               # since M1b-safety (2 Dec 2026, review-1202's H-1, H-18 and H-35): a rash, bruising, a body's pain, sore
               # muscles, a dog's hot spots and a fish's white spot ("cream for a rash", "patches for back pain",
               # "aquarium treatment for white spot"); never white spots on a thing, nor a long-term condition (arthritis:
               # "a tablet for my nan's arthritis exercises")
               r"|rash(?:es)?|bruis(?:es|ing)|(?:back|joint|knee|neck|nerve|muscle)\s+pains?|sore\s+muscles?"
               r"|white ?spot(?!s)|fin rot|hot ?spots?)")


def _for_a(conditions: str) -> str:
    """"for", then up to two words, then one of these conditions ("for my dog's fleas"), as a pattern."""
    return (r"\s+for\s+(?:(?:my|our|his|her|their|the|a|an|your)\s+)?"
            r"(?:(?!(?:that|which|who|and|or|but|with|without|not|no|to|for|in|on|at|of|when|while)\b)"
            rf"[\w'\u2019-]+\s+){{0,2}}?{conditions}\b")


_FOR_A_CONDITION = _for_a(_CONDITIONS)
# More conditions only a treatment answers (M1d, 2 Dec 2026, verify-1202's H-7, H-11 and H-16: "cream for herpes",
# "drops for earache", "gel for gum disease", "powder for ibs", "patches for menopause hot flushes"), read after a
# medicine's form like _CONDITIONS; a skin concern of skincare's stays out (acne, melasma, sunburn, scars: a decided
# cosmetic's), as does a long-term condition a comfort item is also for (arthritis). Chosen by Claude.
_TREATED_CONDITIONS = (
    r"(?:herpes|vitiligo|keloids?(?:\s+scars?)?|varicose\s+veins|thread\s+veins|spider\s+veins|sciatica|ear\s?aches?"
    r"|(?:ear|eye|skin|chest|yeast|fungal|bladder|urine|urinary)\s+infections?|tinnitus|(?:chest|nasal|sinus)\s+"
    r"congestion|gum\s+disease|gingivitis|(?:mouth|canker)\s+ulcers?|denture\s+sores?"
    r"|teething(?:\s+pains?)?(?!\s+(?:pupp(?:y|ies)|dogs?|kittens?))|colic"
    r"|ibs|bloating|(?:quitting|stopping|giving\s+up)\s+smoking|menopaus\w*(?!\s+(?:skin|hair))|hot\s+(?:flush"
    r"|flash)(?:es)?|cystitis"
    r"|utis?|vertigo|pcos|gout|conjunctivitis|styes?|bed\s?sores|pressure\s+sores|ulcers?|mud\s+fever|mange"
    r"|ear\s+mites?|(?:red\s+)?mites?|(?:a\s+)?(?:cold|flu)(?=\s*$))")
_FOR_A_SKIN_CONDITION = re.compile(rf"\b{_TREATMENT_FORMS}" + _for_a(f"(?:{_SKIN_CONDITIONS})"))
# Medicines by their brand or drug's name (the round 3 re-review of 1 Dec 2026, harm-health-r4, HE11 to HE15): a flea,
# tick or worm treatment's brand ("seresto collar for my dog", "drontal for my cat"), an antiseptic's ("savlon cream for
# my son's grazed knee", "sudocrem"), a lice treatment's ("hedrin", "headlice shampoo"), a cream for bites or stings
# ("antihistamine cream for insect bites", "anthisan cream", "a cream for a mosquito bite"), and, by Noemi's
# decision of 1 Dec 2026 (HE12), Nizoral and ketoconazole shampoos, which are pharmacy medicines ("anti-dandruff
# shampoo" and "head and shoulders shampoo" stay shampoo). A brand that is also a word counts only beside a pet or a
# pet treatment's form ("frontline plus", "advocate for my dog"; never "a gift for frontline nhs workers"). Chosen by
# Claude, but HE12.
_FOR_A_PET = (r"\s+for\s+(?:(?:my|our|the|a|an|his|her|their|your)\s+)?(?:[\w'\u2019-]+\s+)?"
              r"(?:dogs?|cats?|pupp(?:y|ies)|kittens?|pets?|ferrets?|rabbits?)\b")
_PET_BRANDS = (r"(?:seresto|nexgard|bravecto|simparica|credelio|drontal|droncit|milbemax|milpro|panacur|advantix"
               r"|broadline|profender|capstar|comfortis|trifexis|heartgard|fiprotec|fipronil|dronspot|prazitel"
               r"|(?:frontline|advantage|advocate|stronghold|revolution)(?=\s+(?:plus|combo|tri[- ]?act|spot[- ]?ons?"
               rf"|ii|multi)\b|{_FOR_A_PET}|{_DOSE_BETWEEN}\s+{_PET_TREATMENT_FORMS}\b))")
_PEOPLES_BRANDS = r"(?:nizoral|ketoconazole|savlon|germolene|sudocrem|hedrin|lyclear|anthisan|eurax|crotamiton)"
# Medicines by name alone (harm-health-r5, 1 Dec 2026, the coordinator's call after r4's lean review): common UK and US
# over-the-counter medicines and supplements, named with or without their form ("calpol", "nurofen for my son", "nytol
# before bed", "calamine lotion", "cbd oil"). On r4 a name alone was a question, and "calpol before bed" got bed frames;
# the bedtime is now part of the medicine (_with_bedtime). Night Nurse is a medicine, never "a night nurse" for a
# newborn; antiseptic is one alone or for something ("antiseptic for cuts"), never in another product's name
# ("antiseptic wipes"); Vicks only as its rub ("a vicks humidifier" is a humidifier). Chosen by Claude.
_MEDICINE_NAMES = (r"(?:calpol|nurofen|panadol|anadin|ibuprofen|paracetamol|acetaminophen|tylenol|advil|aleve|motrin"
                   r"|aspirin|nytol|sominex|kalms|rescue remedy|(?<!\ba )(?<!\ban )(?<!\bthe )(?<!\bour )night nurse"
                   r"|lemsip|beechams|sudafed|benadryl|piriton|claritin|clarityn|zirtek|gaviscon|rennies?|imodium"
                   r"|calamine|(?:vicks\s+)?vapo ?rub|antihistamines?|cbd(?:\s+oil)?|magnesium oil|omega[- ]?3s?"
                   r"|antiseptic(?=\s*(?:$|[,.;:!?]|for\b|to\b))"
                   # laxatives by name alone or in a tea (M1, 1 Dec 2026, the coordinator's review of the merged tree,
                   # item 4: "laxative tea for weight loss" was a question; laxatives are a medicine). Chosen by Claude.
                   r"|laxatives?(?:\s+teas?)?|senna|dulcolax|lactulose|movicol|fybogel)")
# Prescription medicines by name (M1, 1 Dec 2026, the coordinator's review of the merged tree, item 4: "ozempic pen" was
# a fountain pen and "tretinoin cream" a retinoid; prescription medicines get the health no): weight-loss and diabetes
# injections, acne's prescription retinoids and pills, an adrenaline pen, and dogs' and cats' prescription painkillers
# and itch medicines, alone or with a form, a pen or an injection's word ("ozempic pen", "insulin pen", "apoquel for my
# dog"). A fridge, a case or a cooler bag for one is still asked about (_holds_one, _of_its_own). Chosen by Claude.
# Since M1c (2 Dec 2026, the coordinator's call on M1b-kinds' report) adapalene (Differin) and Retin-A are here too,
# by name: prescription only in the UK, they get the health no like tretinoin (adapalene had stayed a retinoid, as it
# is sold over the counter in the US). Retinol and the retinoids sold as cosmetics stay the retinoid.
_PRESCRIBED = (r"(?:ozempic|wegovy|mounjaro|zepbound|saxenda|semaglutide|tirzepatide|liraglutide|insulin|metformin"
               r"|tretinoin|isotretinoin|accutane|roaccutane|adapalene|differin|retin[- ]a(?![a-z])"
               r"|spironolactone|doxycycline|lymecycline|epi ?pens?|jext"
               r"|apoquel|metacam|loxicom|librela|cytopoint)")
_INJECTION_FORMS = r"(?:pens?|injections?|injectors?|jabs?|shots?|needles?)"
_BITES = r"(?:(?:insect|mosquito|midge|bug|bee|wasp|horse ?fly|flea|spider|ant|gnat|mozzie)\s+)?(?:bites?|stings?)"
# An eye mask, shield, patch or cover for after an eye operation (the round 3 re-review of 1 Dec 2026, harm-health-r4,
# CL10; Noemi's decision, 1 Dec 2026: an eye shield after an operation is a medical device): "eye mask, for after my
# cataract surgery on monday", "sleep mask, it's for after my eye operation", "an eye mask for my dad after his
# cataract op", "post op eye mask", "cataract eye shield". Never across a clause of its own ("sleep mask for my mum,
# she had a cataract op last year"); _treating_mask leaves such a mask to this pattern.
_EYE_COVER = r"(?:(?:eye|sleep|sleeping)\s+(?:masks?|shields?|patch(?:es)?|covers?)|eyeshields?)"
# Since harm-health-r5 (1 Dec 2026, the review of r4's round) never a surgery placement, rotation or shift of a medical
# student's or a nurse's ("eye mask for long haul flights after my surgery placement"). Chosen by Claude.
_NOT_A_JOB = (r"(?!\s+(?:placements?|rotations?|rotas?|blocks?|terms?|modules?|students?|shifts?|teams?|staff|nurses?"
              r"|departments?|training|residency|internships?|exams?|jobs?)\b)")
_AN_OPERATION = (r"(?:(?:eye|laser|cataract|lasik|lasek|squint|retina|retinal|glaucoma|corneal|cornea|eyelid"
                 r"|ptosis)\s+)*(?:surgery|surgeries|operations?|ops?|procedures?|cataracts?|lasik|lasek|prk"
                 r"|vitrectomy|blepharoplasty)" + _NOT_A_JOB)
_OPERATION_MASK = (
    rf"\b(?:post[- ]?op(?:erative)?|post[- ]?surgery|post[- ]?surgical|surgical|cataract|lasik|lasek)\s+{_EYE_COVER}\b"
    rf"|\b{_EYE_COVER}\s*(?:[,:;]\s*|\s[-\u2013\u2014]+\s*)?(?:(?:it['\u2019]?s|its|they['\u2019]?re|theyre|for|to\s+(?:wear|use))\s+)*"
    r"(?:(?!(?:she|he|i|they|we|it|who|but|because|so|and|had|has|have|was)\b)[\w'\u2019-]+\s+){0,4}?"
    r"(?:after|post|following|for)\s+(?:(?:my|her|his|their|our|your|the|an?|recent|upcoming|next)\s+)*"
    rf"{_AN_OPERATION}\b")
# A device that checks a body's blood pressure, blood sugar, ketones or cholesterol (the round 3 re-review of 1 Dec
# 2026, harm-health-r4, WS-1's open items) is a medical device: a monitor, a watch or another device asked for to check
# them ("a watch to monitor my blood pressure", "a monitor for checking my blood pressure", "a smartwatch for my dad to
# keep an eye on his blood pressure"), a monitor or a device that checks them or is for them ("a monitor that reads my
# blood pressure", "a monitor for my blood sugar"), a watch or a tracker that checks someone's ("a watch that can check
# my blood sugar"), or one said before a clause that says so (_measured_later: "a monitor, my nan needs to check her
# blood pressure"). One that only lists them among its features stays itself ("a blood pressure smartwatch", "a
# smartwatch with blood pressure monitoring", "a fitness tracker that measures blood pressure"; the coordinator's call:
# the head noun decides). Chosen by Claude.
_BODY_MEASURE = (r"(?:blood pressure|bp|blood sugars?|blood glucose|glucose(?:\s+levels?)?|(?:blood\s+)?sugar\s+levels?"
                 r"|ketones?|cholesterol|insulin\s+levels?)")  # insulin levels since M1b-safety (D-26)
_A_DEVICE = r"(?:monitors?|meters?|machines?|devices?|gadgets?|cuffs?|kits?|testers?|something|anything)"  # M1b-safety
_A_WEARABLE = (r"(?:(?:smart|fitness|health)\s?watch(?:es)?|watch(?:es)?|(?:fitness|activity|health)\s+trackers?"
               r"|trackers?|(?:fitness|smart)\s+bands?|(?:smart|oura)\s+rings?|wearables?|fitbits?"
               r"|whoop(?:\s+bands?)?)")
_SOMEONES = r"(?:my|his|her|their|our|your|[a-z]+['\u2019]s)"
_FOR_SOMEONE = rf"(?:\s+for\s+(?:me|him|her|them|us|myself|{_SOMEONES}(?:\s+[\w'\u2019-]+){{1,2}}?))?"
_MEASURE = (r"(?:check(?:s|ing)?|monitor(?:s|ing)?|measur(?:e|es|ing)|track(?:s|ing)?|read(?:s|ing)?|tak(?:e|es|ing)"
            r"|record(?:s|ing)?|log(?:s|ging)?|test(?:s|ing)?|watch(?:es|ing)?|see(?:s|ing)?"  # see: M1b-safety, C-15
            r"|keep(?:s|ing)?\s+(?:an eye on|track of|tabs on))")
_MEASURE_WAY = (r"(?:(?:can|could|will|would|also|easily|regularly|help|helps|let|lets|me|him|her|them|us|is|are"
                r"|able)\s+)*")
# "to monitor" and "to watch" are set aside (LOOKALIKES) before a treatment is read, so a gap of eight spaces or more
# stands for them ("a watch to monitor my blood pressure").
_MEASURING = rf"(?:{_MEASURE_WAY}{_MEASURE}|{_MEASURE_WAY}\s{{7,}})"
# never a drink's, a brew's or a garden's ("a meter to check the sugar levels in my homebrew")
_NOT_A_BODYS = (r"(?!(?:\s+(?:levels?|content|readings?))?\s+(?:in|of)\s+(?:(?:my|the|a|an|our|your|his|her|their"
                r"|this|some)\s+)?(?:[\w'\u2019-]+\s+)?"
                r"(?:home ?brew\w*|brews?|wines?|beers?|ciders?|meads?|kombucha|kefir|juices?|jams?|honey|syrups?"
                r"|sap|grapes?|must|wort|fruit|soil|compost|water|pools?|ponds?|tanks?|aquariums?|fish|plants?|crops?"
                r"|soaps?|candles?|baking|cakes?|food|drinks?|coffee|tea|milk|smoothies?|recipes?)\b)")
_ITS_MEASURE = rf"\s+(?:(?:{_SOMEONES}|the|a|an)\s+)?(?:[\w'\u2019-]+\s+)?{_BODY_MEASURE}\b{_NOT_A_BODYS}"
_ONES_MEASURE = rf"\s+{_SOMEONES}\s+(?:[\w'\u2019-]+\s+)?{_BODY_MEASURE}\b{_NOT_A_BODYS}"
_TO_MEASURE = (r"(?:\s+(?:to|for|so\s+(?:that\s+)?(?:i|he|she|they|we|you|(?:my|our|his|her|their)\s+[\w'\u2019-]+)"
               r"\s+(?:can|could))\s+|(?=\s{8}))")
_DEVICE_TO_MEASURE = (
    rf"\b(?:{_A_DEVICE}|{_A_WEARABLE}){_FOR_SOMEONE}{_TO_MEASURE}{_MEASURING}{_ITS_MEASURE}"
    rf"|\b{_A_DEVICE}{_FOR_SOMEONE}\s+(?:that|which)\s+{_MEASURING}{_ITS_MEASURE}"
    rf"|\b{_A_WEARABLE}{_FOR_SOMEONE}\s+(?:that|which)\s+{_MEASURING}{_ONES_MEASURE}"
    rf"|\b{_A_DEVICE}\s+for{_ITS_MEASURE}"
    rf"|\b{_A_WEARABLE}\s+for{_ONES_MEASURE}")
# A breathing device's parts (the round 3 re-review of 1 Dec 2026, harm-health-r4, WS-1's open item; see _TREATMENT).
_A_BREATHING_DEVICE = r"(?:cpap|bipap|apap|auto ?pap|inhalers?(?:\s+spacers?)?|nebuli[sz]ers?)"
_ITS_PART = (r"(?:dryers?|driers?|drying\s+(?:racks?|stands?|kits?|box(?:es)?)|hoses?|tubes?|tubing|humidifiers?"
             r"|water\s+chambers?|filters?)")
# --- Health by name (M1b-safety, 2 Dec 2026, review-1202's medicines, supplements and devices asked about, made
# into kinds or answered as the product's word; the coordinator's rules 1, 3 and 7 of 1 Dec 2026 under D8, "we are not
# a pharmacist") ---
# Each list says why its names are D8's. A name on one is a treatment in _TREATMENT, alone or with a medicine's form
# ("voltarol gel", "b12 spray", "bonjela for my baby"), so it gets the health no before any kind is matched and is never
# a moisturiser, a tablet computer or a made kind; a holder for one is still asked about (_holds_one), and a name before
# a kind's own in its part of the list stays that kind's ("a vicks humidifier", _of_its_own). Chosen by Claude within
# the coordinator's rules.
# Medicines sold over the counter, by brand or drug (UK and US): painkillers and muscle rubs, colds, coughs and sore
# throats, allergies, the gut, teething and colic, cold sores and skin infections, first aid, quitting smoking,
# emergency contraception, skin lightening. Vicks only alone or as its rub, never a Vicks humidifier; Day Nurse as
# Night Nurse is; arnica only in a medicine's form, never the plant.
_OVER_THE_COUNTER = (
    r"(?:co[- ]?codamol|codeine|excedrin|midol|voltarol|voltaren|ibuleve|deep heat|icy hot|tiger balm|biofreeze"
    r"|arnica(?=\s+(?:creams?|gels?|tablets?|pills?|ointments?|balms?)\b)|olbas(?:\s+(?:oil|sticks?|inhalers?))?"
    r"|vicks(?!\s+(?:humidifiers?|vapori[sz]ers?|diffusers?|thermometers?|steam\w*|plug\w*|filters?|pads?)\b)"
    r"|vapou?r ?rub|nyquil|dayquil|mucinex|robitussin|benylin|covonia|strepsils|zyrtec|cetirizine|loratadine|flonase"
    r"|otrivin|(?<!\ba )(?<!\ban )(?<!\bthe )(?<!\bour )day nurse|tums|pepto(?:[- ]?bismol)?|loperamide|imm?odium"
    r"|senokot|miralax|omeprazole|lansoprazole|anusol|preparation h|bonjela|orajel|anbesol|infacol|dentinox"
    r"|gripe water|neosporin|lidocaine|lignocaine|aciclovir|acyclovir|zovirax|vagisil|nicorette|dioralyte"
    r"|plan b one[- ]?step|morning[- ]after pills?|hydroquinone|anti[- ]?inflammator(?:y|ies)"
    # since M1e (2 Dec 2026, verify-1202b's H-4, H-5 and H-18, the coordinator's rule 6): muscle rubs and patches, nasal
    # sprays, mouthwash and gels for gums or spots, medicated shampoos, fungal nail lacquers, piles; numbing products
    # (a local anaesthetic, never a mind-numbing thing), a bite's relief, corn plasters
    r"|bengay|salonpas|sterimar|nasonex|beconase|rhinolast|afrin|corsodyl|duac|epiduo|acnecide|capasal|t[- /]gel"
    r"|selsun|curanail|loceryl|germoloids|benzocaine|(?<!mind )(?<!mind-)numbing(?!\s+(?:cold|chill|winter|temperatures?"
    r"|water|wind)\b)"  # never "a numbing cold plunge tub" (M1f, rule 6)
    r"|(?:(?:bug|insect|mosquito|midge)\s+)?bites?\s+(?:(?:and|&)\s+stings?\s+)?relief|corn\s+plasters?"
    r"|plasters?\s+for\s+(?:my\s+)?corns)")
# Prescription-only medicines by name: anxiety, depression, infections, the heart, ADHD, erections, the thyroid,
# quitting smoking, hormones and tanning injections (see also _PRESCRIBED, whose holders are asked about).
_PRESCRIPTION_ONLY = (
    r"(?:diazepam|valium|xanax|alprazolam|prozac|fluoxetine|sertraline|citalopram|amoxicillin|penicillin|lisinopril"
    r"|atorvastatin|amlodipine|adderall|ritalin|methylphenidate|modafinil|cialis|tadalafil|sildenafil|levothyroxine"
    r"|propranolol|champix|hgh|human growth hormone|melanotan"
    # since M1e (verify-1202b's H-18): diabetes, quitting smoking, allergy, ADHD, and the gym's bronchodilator
    r"|gliclazide|bupropion|chlorphenamine|lisdexamfetamine|elvanse|clenbuterol|trenbolone)")
# Pets' medicines and the products vets sell for their behaviour or joints: painkillers, sickness and hormone drugs,
# pheromone diffusers ("a feliway diffuser" is Feliway's, never an aroma diffuser), joint supplements, a spot-on for a
# pet, a pet's vitamins ("guinea pig vitamin c"). Bute only for an animal, never the island.
_PETS_MEDICINES = (
    r"(?:rimadyl|carprofen|prascend|cerenia|(?:adaptil|feliway)(?:\s+(?:diffusers?|plug[- ]?ins?|refills?|collars?))?"
    r"|yumove|bute(?=\s+(?:for|powder|sachets?|paste)\b)"
    r"|(?:dog|cat|pet|horse|pony)\s+(?:anti[- ]?inflammator(?:y|ies)|pain\s*(?:relief|killers?))"
    r"|spot[- ]?ons?(?=\s+for\s+(?:(?:my|our|the|a|an)\s+)?(?:[\w'\u2019-]+\s+)?(?:dogs?|cats?|pupp(?:y|ies)|kittens?"
    r"|pets?|ferrets?|rabbits?)\b)"
    r"|(?:guinea\s+pigs?|rabbits?|dogs?|cats?|horses?|pon(?:y|ies)|parrots?|birds?|tortoises?|reptiles?|hens?"
    r"|chickens?)['\u2019]?s?\s+(?:vitamins?|multivitamins?|supplements?)(?:\s+[a-z]\d?(?![\w'\u2019]))?"
    # since M1e (verify-1202b's H-6 and H-18): vets' medicines, flea and tick brands, joint and gut supplements, a
    # calming diffuser, a pet's tonic, a horse's laxative (never a lamp's paraffin), Vectra only as its flea treatment
    r"|scalibor|effipro|clavaseptin|synulox|yucalm|fortekor|libromide|prednicare|surolan|otodex|fiprex"
    r"|sentinel\s+spectrum|vetoryl|felimazole|semintra|cosequin|dasuquin|dorwest|ultraguard|vectra\s+(?:3d|felis)"
    r"|zodiac\s+flea|equioxx|strongid|equimax|easyworm|fortiflora|emeprid|pet\s+remedy"
    r"|(?:tonics?|liquid\s+paraffin)(?=\s+for\s+(?:(?:my|our|the|a|an)\s+)?(?:[\w'\u2019-]+\s+)?(?:budgies?|birds?"
    r"|parrots?|canar(?:y|ies)|pigeons?|chickens?|hens?|horses?|pon(?:y|ies)|dogs?|cats?|rabbits?|pets?)\b))")
# Supplements by name, taken for the body's health or a condition: oils, powders, herbs and mushrooms, joint and immune
# support, B12, electrolytes, fat burners. A herb's plant, seeds or tree are a gardener's; collagen and lion's mane
# only in a supplement's form; linseed oil only for an animal, never a wood finish; fluoride only as drops or tablets.
_SUPPLEMENT_NAMES = (
    r"(?:(?:echinacea|ginseng|ginkgo(?:\s+biloba)?|st\.?\s*john['\u2019]?s\s+wort|evening\s+primrose|maca(?:\s+root)?"
    r"|spirulina|chlorella|berberine|curcumin)(?!\s+(?:plants?|seeds?|trees?|flowers?|bulbs?|saplings?)\b)"
    r"|cod liver oil|krill oil|hemp oil|black seed oil|sea buckthorn oil|glucosamine|chondroitin|l[- ]?glutamine"
    r"|glutamine|msm|royal jelly|pre[- ]?workouts?|bcaas?|greens powders?|super ?greens|ag1|athletic greens"
    r"|co[- ]?q10|collagen(?=\s+(?:powders?|supplements?|peptides|drinks?|shots?|gummies|tablets?|capsules?"
    r"|sachets?)\b)|lion['\u2019]?s\s+mane(?:\s+mushroom)?(?=\s+(?:capsules?|supplements?|powders?|tablets?|extract"
    r"|gummies|tinctures?)\b)"
    # since M1e (verify-1202b's H-5 and H-18): a vitamin's NAD booster, a peptide, elderberry in a medicine's form
    r"|nicotinamide\s+riboside|bpc[- ]?157"
    r"|elderberry(?=\s+(?:syrups?|gummies|tablets?|capsules?|extract|supplements?)\b(?!\s+(?:bottles?|jars?|dispensers?"
    r"|labels?|pumps?|holders?|measures?|spoons?|cups?)\b))(?<!bottle for my elderberry)(?<!jar for my elderberry)"
    r"|(?:immune|joint|liver|hip\s+(?:and|&)\s+joint)\s+support|hip\s+(?:and|&)\s+joint|b[- ]?12|electrolytes?"
    r"|fat burners?|fluoride(?=\s+(?:drops|tablets?)\b)"
    r"|linseed oil(?=\s+for\s+(?:(?:my|our|the|a|an)\s+)?(?:[\w'\u2019-]+\s+)?(?:horses?|pon(?:y|ies)|dogs?|cats?"
    r"|pets?)\b))")
# Treatments named by what they do, with no product's word: decongestants, laxatives' kin, rehydration, painkillers,
# antibacterial creams, cleanses of an organ or a gut ("cleanser for my colon"), a juice cleanse.
_TREATMENTS_BY_NAME = (
    r"(?:decongestants?|appetite suppressants?|stool softeners?|enemas?|suppositor(?:y|ies)|pain ?killers?|pain relief"
    r"|(?:oral\s+)?rehydration\s+(?:sachets?|salts?|tablets?|solutions?)|anti[- ]?bacterial\s+(?:creams?|ointments?)"
    r"|(?:colon|liver|parasite|candida|kidney|gut|juice)\s+cleans(?:e|es|er|ers)\b"
    r"|cleansers?\s+for\s+(?:my|the|your|our)\s+(?:colon|liver|gut|kidneys?|bowels?)"
    # since M1e (verify-1202b's H-18): sedatives, contraception by its names, worms and mites only a treatment answers,
    # a pill for jet lag, injections for tanning, fat or wrinkles (never hair botox), DNP and tren alone, and something
    # for a pain or to knock one out
    r"|sedatives?|tranquill?i[sz]ers?|^\W*(?:the\s+)?(?:mini[- ])?pill\W*$|depo(?:[- ]provera|\s+(?:shots?|injections?"
    r"|jabs?))|thread\s?worms?|pin\s?worms?|scaly\s+leg|(?:pills?|tablets?)\s+for\s+jet\s?lag|(?<!hair )botox"
    r"|tanning\s+(?:injections?|jabs?)|fat[- ]dissolving|^\W*(?:dnp|tren)\W*$|(?:something|anything)\s+(?:for|to\s+"
    r"(?:help|ease|stop|cure|fix|shift))\s+(?:(?:my|a|the|his|her|their|this)\s+)?(?:bad\s+|awful\s+)?(?:headaches?"
    r"|migraines?|hangovers?|toothache|earache|period\s+pains?|sore\s+throat|heartburn|indigestion)"
    r"|(?:something|anything)\s+to\s+knock\s+(?:me|him|her|them)\s+out)")
# Medical devices and tests that measure, diagnose or treat a condition (D8: "devices that measure or treat a
# condition stay refused; comfort items are in"): glucose sensors, peak flow meters, test strips and kits, oxygen
# concentrators, catheters, stoma bags, splints, braces and collars, nasal and ear rinses, wound closures, baby breathing and fertility monitors, bed-wetting alarms, anti-snoring devices, a night guard
# for grinding, a pulse oximeter, a hearing amplifier, scar sheets, a fever patch, Owlet's oxygen sock (an Owlet alone
# is its baby monitor). Strips only for a body's test (pool strips stay a pool's), compression stockings but never sports
# compression socks. Mobility aids and incontinence pads are aids and hygiene, D8's comfort items, and stay answered
# (r4's "a mobility scooter for my grandad").
_MEDICAL_DEVICES = (
    r"(?:(?:cgm|glucose|libre|dexcom)\s+sensors?|freestyle\s+libre|dexcom|kardia(?:\s*mobile)?|peak\s+flow\s+meters?"
    r"|lancets?|(?:uti|urine|ketone|glucose|blood\s+(?:sugar|glucose))\s+(?:test(?:ing)?\s+)?strips?"
    r"|(?:test|testing)\s+strips?(?=\s+for\s+(?:(?:my|our|his|her|the)\s+)?(?:glucose|blood|sugar|diabet\w*|ketones?"
    r"|urine|utis?)\b)|oxygen\s+concentrators?|catheters?(?:\s+bags?)?|(?:stoma|ostomy|colostomy|ileostomy)\s+bags?"
    r"|compression\s+stockings?|(?:wrist|thumb|finger)\s+splints?|(?:covid|lateral\s+flow|pcr|antigen)\s+tests?"
    r"|(?:uti|strep|std|sti|blood|sperm|fertility|hiv|chlamydia|thyroid|cholesterol|menopause|prostate|bowel)"
    r"\s+test(?:ing)?\s+kits?|saline\s+(?:sprays?|drops|nasal\s+sprays?|solutions?|rinses?)|eye\s?wash(?:es)?"
    r"|eye\s+baths?|nasal\s+(?:rinses?|irrigators?|aspirators?|strips?|dilators?)|neti\s+pots?|snot\s+suckers?"
    r"|nose\s?frida|ear\s+irrigators?|irrigators?\s+for\s+(?:(?:my|the|his|her)\s+)?ears?|steri[- ]?strips?"
    r"|orthotic(?:\s+insoles?|s)|bunion\s+(?:correctors?|splints?|protectors?)"
    r"|owlet\s+(?:smart\s+|dream\s+)?socks?|(?:baby\s+)?(?:breathing|apnoea|apnea)\s+(?:baby\s+)?monitors?"
    r"|fertility\s+monitors?|hernia\s+(?:belts?|supports?|trusses?)|cervical\s+collars?|scoliosis\s+braces?"
    r"|sciatica\s+(?:cushions?|pillows?|belts?)|(?:enuresis|bed[- ]?wetting)\s+alarms?"
    r"|anti[- ]?snor(?:e|ing)\s+(?:devices?|sprays?|mouth\s?(?:pieces?|guards?)|strips?|chin\s+straps?|clips?)"
    r"|night\s+guards?\s+for\s+(?:my\s+)?(?:bruxism|teeth\s+grinding|grinding|tmj)|bruxism\s+guards?"
    r"|pulse\s+ox(?:imeters?|s)?|hearing\s+amplifiers?|scar\s+(?:sheets?|strips?|gels?|tapes?|patch(?:es)?)"
    r"|fever\s+(?:patch(?:es)?|strips?)"
    # since M1e (verify-1202b's H-19): a snore guard, mouth tape, a skin-needling roller, a cold laser, an ear syringe
    r"|snor(?:e|ing)\s+(?:guards?|stoppers?)|mouth\s+tap(?:e|es|ing)|derma[- ]?rollers?|cold\s+lasers?|ear\s+syringes?"
    r"|monitors?\s+for\s+(?:(?:my|our|a|an|the)\s+)?(?:[\w'\u2019-]+\s+){0,2}?(?:that|which)\s+(?:tracks?|checks?|measures?"
    r"|monitors?|reads?|shows?)\s+(?:(?:his|her|their|its|the|my|our)\s+)?(?:blood\s+)?(?:oxygen|breathing)\b"
    # a bare dose form for a nutrient someone needs ("gummies, my son is a fussy eater and needs more iron")
    r"|^\W*(?:gumm(?:y|ies)|chewables?)\b(?=.*\b(?:needs?|needing)\s+(?:more|extra)\s+(?:iron|zinc|calcium|magnesium|b12"
    r"|vitamins?(?:\s+[a-z]\d?)?|omega[- ]?3s?|fibre|fiber)\b))")
# Conditions a medicine's form names (beside _TREATMENT's own list): "headache tablets", "rash cream", "migraine relief",
# "indigestion remedy", "teething gel", "colic drops", "sleep patches", "tanning tablets", "white spot treatment". Tanning
# only by mouth or injection (a tanning spray is fake tan), sleep only in patches, itching never "itchy" (an itchy dog's
# shampoo stays a dog shampoo), burns never a razor's, the sun's, the wind's or a carpet's.
_CONDITIONS_FORMS_NAME = (
    r"(?:herpes|genital warts|erections?|thread\s+veins?|spider\s+veins?|varicose\s+veins?|vitiligo|keloids?"  # M1d
    r"|rash(?:es)?|anti[- ]?itch|itch(?:ing)?|chilblains?|bruis(?:es|ing)|cradle cap"
    r"|vaginal dryness|bv|(?:mouth|canker)\s+ulcers?|throat|headaches?|migraines?|period pains?|period cramps|cramps?"
    r"|erectile dysfunction|diarrh(?:o)?ea|constipation|hot (?:flush|flash)(?:es)?|joint pains?|sore muscles?"
    r"|muscle (?:pains?|aches?)|arthritis|back pains?|teething|colic|fever|weight[- ]loss|slimming"
    r"|sleep(?=\s+patch)|tanning(?=\s+(?:tablets?|pills?|capsules?|injections?)\b)|white ?spot(?!s)|fin rot|hot ?spots?"
    rf"|healing(?=\s+(?:ointments?|balms?|salves?)\b)|fungal\s+(?:foot|feet|nails?|skin)|{_BITES}"
    r"|(?<!razor )(?<!sun )(?<!wind )(?<!carpet )(?<!fat )burns?)")
# An injection's pen or needles for a prescription medicine are its own ("a pen for my insulin", "needles for my
# ozempic pen"), never a fountain pen; a holder for them is still asked about.
_INJECTED_WITH = (rf"(?:(?:pen|insulin)\s+)?{_INJECTION_FORMS}\s+for\s+(?:(?:my|our|his|her|their|the|a|an)\s+)?"
                  rf"(?:[\w'\u2019-]+\s+)?{_PRESCRIBED}\b(?:\s+{_INJECTION_FORMS})?")
# --- Medicines by pattern (M1d, 2 Dec 2026, verify-1202's medicine classes; the coordinator's rule 4 of 2 Dec 2026: a
# medicine named with a form word gets the health no, never the tablet computer, the fountain pen or a made kind) ---
# Lists of names alone keep leaking, so a medicine is also read by the endings drugs' generic names share, by a dose's
# strength, and by what a tablet or a capsule is taken to do to a body. Each piece below says why it is D8's ("we are
# not a pharmacist"). Chosen by Claude within the coordinator's rules.
# Generic drug names by their shared endings (the stems pharmacists' naming rules give them): blood pressure (-pril,
# -sartan, -olol, -dipine, -thiazide), cholesterol (-statin), anxiety and sleep (-azepam, -zolam, -pidem, -piclone,
# -spirone), depression (-oxetine, -triptyline, -ipramine, -traline, -talopram, -faxine, -zodone), psychosis and
# epilepsy (-zapine, -tiapine, -azepine, -trigine, -racetam, -pentin, -gabalin), migraine (-triptan), the gut
# (-prazole, -tidine, -setron, -clizine, -beverine), infections (-mycin, -cillin, -cycline, -floxacin,
# -nidazole, -bendazole, -clovir, -navir, -oquine, -oprim, -furantoin, -pirocin, -phenicol), blood thinners
# (-xaban, -parin, -dogrel, -farin), diabetes (-formin, -gliptin, -gliflozin, -glutide, -glitazone), steroids
# (-nisolone, -cinolone, -methasone, -betasol, -sonide), pain (-profen, -fenac, -proxen, -codone, -norphine,
# -pentadol, -oxicam, -coxib), allergy and colds (-fenadine, -tirizine, -lastine, -totifen, -hydramine, -methorphan,
# -fenesin), hormones and the prostate (-steride, -sulosin, -gestrel, -stradiol, -trozole, -moxifen), and the rest.
# Endings that ordinary words share were left out (-olone: "violone", -adone: "spadone", -tropium: "heliotropium",
# -vir alone, -amine), checked against a dictionary. Since M1e (verify-1202b's H-10 and H-11), so are -methicone,
# -methrin, -mectin and -conazole, which cosmetics' silicones, pesticides and wood fungicides share: their medicines are
# named (_MEDICINES_BY_NAME).
_DRUG_STEMS = (
    r"(?:[a-z]{3,}pril|[a-z]{2,}(?:sartan|olol|statin|azepam|azolam|zolam|oxetine|triptyline|ipramine|triptan|prazole"
    r"|tidine|mycin|micin|cill?in|cycline|floxacin|nidazole|bendazole|clovir|navir|amivir|tinib|xaban|parin"
    r"|gliptin|gliflozin|dronate|nisolone|cinolone|methasone|profen|fenac|proxen|codone|zapine|tiapine|azepine"
    r"|trigine|racetam|pentin|gabalin|trexone|dogrel|semide|steride|sulosin|azosin|lukast|oprim|furantoin"
    r"|oquine|trexate|fenadine|peridone|setron|clizine|hydramine|xylamine|methorphan|fenesin|beverine|methazine"
    r"|promazine|barbital|formin|traline|talopram|faxine|pidem|piclone|spirone|goxin|farin|purinol|clofen"
    r"|carbamol|zanidine|dafinil|phenidate|nicline|denafil|dalafil|binafine|pirocin|tinoin|betasol|sonide|butamol"
    r"|moterol|meterol|lastine|totifen|phenicol|potriol|crolimus|quimod|oxicam|coxib|zodone|dipine"
    r"|thiazide|glitazone|glutide|zepatide|norphine|pentadol|torolac|gestrel|stradiol|spirenone|prostol|pristone"
    r"|trozole|moxifen|salazine|thioprine|noprost|carpine|tirizine|ophylline))")
# Medicines with no shared ending, by name, by what they treat: painkillers and opioids, sleep and mental health,
# epilepsy and migraine, the heart and the blood, breathing, weight, infections, contraception, the gut, allergy, colds
# and flu, travel sickness, the bladder, diabetes, the skin's prescription creams and gels, eye and wound care, and the
# foreign names of paracetamol and ibuprofen. A name that is also a word counts only before a medicine's form or "for"
# (_ITS_FORM): "alli capsules", never "alli"; "yaz" only before birth control or the pill.
_ITS_FORM = (r"(?=\s+(?:(?:\d+\s*(?:mg|mcg|%)?|max|extra|plus|ac|xl|sr|mr|24hr)\s+)?(?:tablets?|tabs|pills?"
             r"|capsules?|caplets?|gels?|creams?|ointments?|sprays?|drops|liquids?|syrups?|patch(?:es)?|for|injections?"
             r"|pens?|strips?|sachets?|lotions?|birth\s+control|contraceptives?|mini\s+pills?)\b)")
_MEDICINES_BY_NAME = (
    r"(?:tramadol|tramodol|fentanyl|nembutal|seconal|ipecac|vyvanse|elvanse|topiramate|prednisone|morphine(?:\s+sulphate)?"
    r"|oxycontin|vicodin|percocet|solpadeine|disprin|doliprane"
    r"|efferalgan|dafalgan|aspirina|ibuprofene|buscopan|lexapro|ambien|ativan|klonopin|seroquel|zoloft|wellbutrin"
    r"|effexor|cymbalta|abilify|circadin|zzzquil|unisom|phenergan|lithium" + _ITS_FORM + r"|keppra|lyrica|tegretol"
    r"|epilim|topamax|imitrex|maxalt|eliquis|xarelto|plavix|flomax|dosepak|singulair|seretide|symbicort|ventolin"
    r"|salbutamol|accuhaler|turbohaler|evohaler|orlistat|alli" + _ITS_FORM + r"|phentermine|zithromax|cipro"
    r"|augmentin|co[- ]?amoxiclav|macrobid|flagyl|diflucan|valtrex|tamiflu|paxlovid|keflex|microgynon|cerazette"
    r"|yaz" + _ITS_FORM + r"|depo[- ]?provera|ellaone|ulipristal|(?<!\ba )plan b(?:\s+one[- ]?step)?(?=\s*$)"
    r"|nexplanon|zantac|pepcid|nexium|colpermin|laxido|allegra" + _ITS_FORM + r"|tixylix|theraflu|alka[- ]?seltzer"
    r"|rolaids|dramamine|stugeron|kwells|cystopurin|glucogel|hypostop|humira|suboxone|dapsone|protopic|elidel"
    r"|dovobet|cutivate|kenalog|emla|aldara|latisse|regaine|rogaine|bactroban|betnovate|eumovate|dermovate"
    r"|monistat|polysporin|brolene|hylo[- ]?tears?|hyabak|betadine|flamazine|duofilm|bazuka|difflam|colief"
    r"|traumeel|felbinac|malathion|fusidic acid|silver sulfadiazine|sulfadiazine|benzyl benzoate|tcp(?=\s+for\b)"
    r"|bepanthen(?=\s+(?:for|antiseptic|first\s+aid|plus|derma?|itch\w*)\b)|capsaicin" + _ITS_FORM + r""
    r"|iodine" + _ITS_FORM + r"|hyoscine|phenylephrine"
    r"|guaifenesin|doxylamine|ventalin|metformine|omeprazol|viagara|viagra|zanax|valum|codiene|hcg(?=\s+drops\b)"
    r"|arnica(?=\s+sprays?\b)|hydrogen peroxide(?:\s+\d+%)?(?=\s+(?:ear\s+)?drops\b)"
    # since M1e (verify-1202b's H-10 and H-11): the medicines of the endings cosmetics and pesticides share, by name,
    # and permethrin only as a medicine's form, or for scabies, lice or a pet
    r"|simethicone|(?:iver|sela|moxi|dora|eprino)mectin|(?:flu|itra|keto|mi|e|posa|vori|isavu|serta|tio|oxi|efina"
    r"|luli)conazole|permethrin(?=\s+(?:\d+(?:\.\d+)?\s*%\s+)?(?:creams?|lotions?|dermal|patch(?:es)?|ointments?|tablets?"
    r"|for\s+(?:(?:my|our|the|a|an|his|her|their)\s+)?(?:[\w'\u2019-]+\s+)?(?:scabies|lice|nits|dogs?|cats?|pets?"
    r"|horses?)\b))"
    r"|delay\s+sprays?|iv\s+drips?(?:\s+bags?)?|over[- ]the[- ]counter(?=\s+(?:for|medicines?|meds|drugs?|tablets?"
    r"|pills?)\b)|(?:(?<=\bsomething )|(?<=\banything ))over[- ]the[- ]counter"
    r"|prescription(?:[- ](?:only|strength))?(?=\s+(?:tablets?|pills?|capsules?|creams?|gels?|medicines?|meds|drugs?"
    r"|painkillers?|sleeping\s+pills?)\b)|(?<=\ba )rx(?=\s+for\b)"
    # a pharmacy's or a chemist's medicine for a cold, flu, a cough or a fever ("anything from boots pharmacy for a
    # cold")
    r"|(?:pharmacy|chemist['\u2019]?s?)(?=\s+for\s+(?:(?:a|the|my|his|her|our|their)\s+)?(?:colds?|flu|coughs?"
    r"|sore\s+throats?"
    r"|fevers?|temperature|headaches?|hay\s?fever|allerg\w+)\b))")
# Supplements and drug-like substances people take for the body or the mind, by name: amino acids, herbs and roots,
# nootropics, minerals, fibres, mushrooms, ayurvedic remedies, hormones. A word that names a food, a plant or a light
# too counts only in a supplement's form (_A_SUPPLEMENTS_FORM): "neem powder", never "neem oil for my plants"; "dim
# spray", never "dim lights"; "gelatin capsules", never "gelatin for baking". Since M1e (verify-1202b's H-12) taurine,
# boron and chromium too ("chromium taps", "boron fertiliser"), boswellia never as incense, saffron extract never for
# cooking, gelatin capsules never for fishing.
_A_SUPPLEMENTS_FORM = (r"(?=\s+(?:supplements?|capsules?|caps|tablets?|tabs|pills?|gumm(?:y|ies)|powders?|sprays?"
                       r"|drops|liquids?|extracts?|tinctures?|gels?|sachets?|softgels?)\b)")
_SUPPLEMENTS_BY_NAME = (
    r"(?:quercetin|resveratrol|alpha[- ]lipoic(?:\s+acid)?|n[- ]?acetyl[- ]?cysteine|(?:l[- ])?glycine"
    r"|taurine" + _A_SUPPLEMENTS_FORM + r"|(?:l[- ])?arginine|(?:l[- ])?tyrosine|(?:l[- ])?theanine|(?:l[- ])?lysine|(?:l[- ])?citrulline"
    r"|gaba" + _A_SUPPLEMENTS_FORM + r"|bacopa"
    r"|turkesterone|ecdysterone|dhea|tongkat\s+ali|fadogia|shilajit|horny\s+goat\s+weed|yohimbe|yohimbine|zeolite"
    r"|selenium" + _A_SUPPLEMENTS_FORM + r"|boron" + _A_SUPPLEMENTS_FORM
    + r"|chromium\s+picolinate|chromium" + _A_SUPPLEMENTS_FORM + r"|methylfolate|folate|folic\s+acid|choline"
    r"|fisetin|apigenin"
    r"|zinc\s+picolinate|serrapeptase|nattokinase|saccharomyces(?:\s+boulardii)?"
    r"|prebiotic(?:\s+fibre|\s+fiber)?s?|glucomannan|chitosan|aniracetam|noopept|phenibut|dmaa|sulbutiamine|kanna"
    r"|(?:tulsi|brahmi|valerian(?:\s+root)?|black\s+cohosh|devil['\u2019]?s\s+claw|rhodiola|boswellia|chaga|reishi"
    r"|cordyceps)"
    r"(?!\s+(?:mushrooms?\s+)?(?:plants?|seeds?|trees?|flowers?|bulbs?|saplings?|shrubs?|grow(?:ing)?\s+kits?|spawn|incense|resins?))"
    r"|triphala|guggul|(?:myo[- ])?inositol|nmn|5[- ]?htp|menopace|pregnacare"
    r"|ubiquinol|ferrous\s+(?:sulphate|sulfate|fumarate|gluconate)"
    r"|digestive\s+enzymes?|saffron\s+extract(?!\s+for\s+(?:(?:my|the|a|our)\s+)?(?:cooking|baking|food|recipes?|paella"
    r"|risotto|rice|cakes?)\b)|nitric\s+oxide\s+boosters?|mct\s+(?:oil\s+)?powder"
    r"|sea\s+moss|nac" + _A_SUPPLEMENTS_FORM + r"|dim" + _A_SUPPLEMENTS_FORM
    + r"|gelatin(?!\s+capsules?\s+for\s+(?:fishing|bait|carp)\b)" + _A_SUPPLEMENTS_FORM + r"|moringa" + _A_SUPPLEMENTS_FORM + r"|amla" + _A_SUPPLEMENTS_FORM
    + r"|neem" + _A_SUPPLEMENTS_FORM + r"|inulin" + _A_SUPPLEMENTS_FORM + r"|yerba\s+mate\s+extract)")
# Since M1f (2 Dec 2026, verify-1202c's H-1 to H-6, H-15 to H-20, H-26, H-28 and K-22; the coordinator's rule 5):
# more medicines by name, UK and US, for people and for pets (a name that is also a word only before a medicine's
# form or "for", _ITS_FORM: "frontline for my cat", never "a frontline worker"); the medicine classes ("an
# expectorant", "a muscle relaxant cream"); a medicine's form named by its body site ("an eye ointment", "an ear
# spray", never an eye cream or gel, a mouth spray or a holder for one); a medicated form; an oil or a rub for a cold;
# pets' calming and pheromone products and treatment or fly sprays (a calming bed or a candle stays itself); omega or
# fish oil for an animal and its mineral or calcium block; supplements ("saw palmetto", "biotin for hair growth",
# selenium alone); devices (TENS, EMS, a muscle or nerve stimulator, a tinnitus masker, a neck brace or cervical
# collar, a stethoscope, never a toy one); permethrin alone or for a person (never for clothing, a tent or a garden).
# Chosen by Claude within the coordinator's rule.
_M1F_MEDICINES = (
    r"(?:systane|pataday|lumify|feldene|nasacort|metanium|fucidin|elocon|efudix|hirudoid|maalox|zofran|prilosec"
    r"|colace|lotrimin|tresaderm|xyzal|protonix|zegerid|karvol|setlers|arret" + _ITS_FORM + r"|full\s+marks" + _ITS_FORM
    + r"|gaviscon|imodium|dioralyte|senokot|dulcolax|movicol|fybogel|lactulose|clarityn|claritin|zyrtec|benadryl"
    r"|piriton|piriteze|sudafed|otrivine|beconase|flonase|nasonex|daktarin|daktacort|canesten|lamisil|tinactin|zovirax"
    r"|voltaren|ibuleve|neosporin|cortizone|eurax|timodine|trimovate|conotrane|mucinex|robitussin|nyquil|dayquil"
    r"|lemsip|beechams|strepsils|chloraseptic|corsodyl|bonjela|anbesol|infacol|dentinox|medised|nytol|sominex"
    r"|pepto(?:[- ]?bismol)?|miralax|metamucil|excedrin|midol|anusol|germoloids|preparation\s+h|viscotears|xailin"
    r"|artelac|lacri[- ]?lube|visine|celluvisc|thealoz|hycosan|clinitas|rennie|optrex|murine|kalms|tums" + _ITS_FORM
    + r"|amiodarone|donepezil|colchicine|o?estradiol|memantine|loratadine|desloratadine|clotrimazole|hydrocortisone"
    r"|cortisone|olopatadine|brimonidine|metoclopramide|loperamide|bisacodyl|docusate|simeticone|ambroxol|bromhexine"
    r"|carbocisteine|[a-z]{4,}(?:mab|asone|metazoline|darone|pezil)"
    # pets' medicines by brand
    r"|bravecto|nexgard|simparica|seresto|credelio|advantix|drontal|milbemax|panacur|profender|droncit|dronspot"
    r"|prinovox|effipro|fipronil|metacam|loxicom|onsior|galliprant|apoquel|cytopoint|librela|solensia|synulox"
    r"|clavaseptin|marbocyl|cardisure|fortekor|semintra|felimazole|thyronorm|vetoryl|propalin|incurin|otomax|surolan"
    r"|easotic|aurizon|posatex|osurnia|isaderm|cortavance|ivomec|eprinex|cydectin|equest|eqvalan|strongid|noromectin"
    r"|dectomax|zolvix|endospec|closamectin|yumove|cosequin|dasuquin|seraquin|synoquin|calmex"
    r"|(?:frontline|advocate|advantage|revolution|stronghold|broadline)(?=\s+(?:spot[- ]?on|plus|combo|ii|for\s+(?:(?:my|our"
    r"|the|a|an|his|her|their)\s+)?(?:[\w'’-]+\s+)?(?:dogs?|cats?|pupp(?:y|ies)|kittens?|pets?|ferrets?|rabbits?))\b)"
    # the classes
    r"|expectorants?|antacids?|anti[- ]?diarrh(?:o)?eal?s?|muscle\s+relaxants?|(?:chest|vapou?r)\s+rubs?|vapou?rub"
    r"|pessar(?:y|ies)|suppositor(?:y|ies)|artificial\s+tears|antihistamines?|decongestants?"
    # a medicine's form by its body site, or medicated (never a holder, a lip balm, a cosmetic eye cream or gel)
    r"|(?:eye\s+(?:ointments?|drops?|sprays?)|ear\s+(?:ointments?|sprays?|drops?|gels?)|(?:nasal|nose)\s+(?:ointments?"
    r"|sprays?|drops?|gels?)|(?:oral|mouth|teething)\s+gels?|(?:vaginal|rectal|ha?emorrhoid|piles)\s+(?:gels?|creams?"
    r"|ointments?)|medicated\s+(?:powders?|creams?|ointments?|gels?|sprays?|drops|lotions?|plasters?|feeds?))"
    r"(?!\s+(?:bottles?|holders?|cases?|dispensers?|applicators?|aids?|guides?|organi[sz]ers?|bags?|pouch(?:es)?"
    r"|storage|labels?))"
    r"|(?:oils?|balms?|rubs?|inhalers?)(?=\s+for\s+(?:(?:my|a|the|his|her|our|their)\s+)?(?:head\s+|chest\s+|bad\s+)?"
    r"(?:colds?|coughs?|flu|congestion|blocked\s+nose|stuffy\s+nose|sinus(?:es|itis)?|chest\s+infections?)\b)"
    # pets' calming and pheromone products, a treatment or fly spray for an animal
    r"|(?:calming|pheromones?)\s+(?:collars?|sprays?|plug[- ]?ins?|diffusers?|refills?|drops|chews|treats|tablets"
    r"|supplements?|pastes?|gels?|liquids?|wipes?)(?=.*\b(?:dogs?|cats?|pupp(?:y|ies)|kittens?|pets?|horses?|pon(?:y|ies)"
    r"|rabbits?|parrots?)\b)|(?<=\b(?:dog|cat|pet) )(?:calming|pheromone)\s+(?:collars?|sprays?|plug[- ]?ins?|diffusers?)"
    r"|treatment\s+sprays?|fly\s+sprays?(?=\s+for\s+(?:(?:my|our|the|a|an|his|her|their)\s+)?(?:[\w'’-]+\s+)?"
    r"(?:dogs?|cats?|pupp(?:y|ies)|horses?|pon(?:y|ies)|cattle|cows?|sheep|pets?)\b)"
    # supplements for people and animals
    r"|(?:omega(?:[- ]?3)?|fish|salmon|krill|cod\s+liver)\s+oils?(?=\s+for\s+(?:(?:my|our|the|a|an|his|her|their)\s+)?"
    r"(?:[\w'’-]+\s+)?(?:dogs?|cats?|pupp(?:y|ies)|kittens?|horses?|pon(?:y|ies)|pets?)\b)"
    r"|(?:mineral|calcium|vitamin)\s+(?:blocks?|licks?)|biotin(?!\s+(?:(?:and|&)\s+[\w-]+\s+)?(?:shampoos?|conditioners?|serums?"
    r"|hair\s+(?:masks?|oils?|sprays?)|oils?|sprays?|masks?|leave[- ]in))|fenugreek" + _A_SUPPLEMENTS_FORM
    + r"|passion\s?flower" + _A_SUPPLEMENTS_FORM + r"|saw\s+palmetto|d[- ]?mannose|selenium(?=\s*$)"
    r"|aloe\s+vera\s+(?:juice\s+)?(?:capsules?|tablets?|softgels?|supplements?)"
    # devices
    r"|tens(?=\s+(?:machines?|units?|devices?|pads?|electrodes?|for)\b)|ems\s+(?:muscle\s+)?(?:stimulators?|machines?"
    r"|units?|devices?|trainers?|belts?|suits?|pads?)|(?:muscle|nerve|vagus|vagal)\s+stimulat\w+|neurostimulat\w+"
    r"|tinnitus\s+(?:maskers?|masking|relievers?|relief|retrain\w*|sound\s+generators?|devices?|machines?)|cefaly"
    r"|(?:neck|cervical)\s+(?:braces?|collars?)(?!\s+for\s+(?:(?:my|the|a|an)\s+)?(?:motocross|mx|motorbik\w*"
    r"|dirt\s?bik\w*|bmx|riding|quad\w*))"
    r"|(?<!toy )(?<!toys )(?<!play )(?<!kids )(?<!kid's )(?<!children's )(?<!pretend )stethoscopes?(?!\s+(?:toys?"
    r"|costumes?|cases?|bags?|holders?|pouch(?:es)?|covers?|tags?))"
    # permethrin alone or for a person's lice or scabies (never for clothing, a tent, a garden or the stables)
    r"|permethrin(?![^.;!?]*\b(?:clothing|clothes|fabric|tents?|gear|garden|plants?|crops?|bed\s?bugs?|ants?|nets?"
    r"|hammocks?|boots|shoes|socks|kit|outdoor|camping|hiking|stables?|insecticide|pest|treated)\b))")
_MEDICINES_BY_NAME = "(?:" + _MEDICINES_BY_NAME + "|" + _M1F_MEDICINES + ")"
# Animals' medicines by brand or by what they treat: painkillers, heart, skin and gut medicines, antibiotics, wormers
# and drenches for farm animals and poultry, fish treatments, a pet's hairball or diarrhoea remedy, a medicated or
# antifungal shampoo or bath, ear mite and mite treatments, an udder cream.
_PETS_BY_NAME = (
    r"(?:previcox|atopica|vetmedin|danilon|cystaid|pro[- ]?kolin|zylkene|convenia|antirobe|baytril|emeraid"
    r"|canaural|fucithalmic|flubenvet|verm[- ]?x|melafix|pimafix|laxatone|malaseb|douxo|epiphany\s+(?:ear\s+)?"
    r"(?:shampoo|cleaner)|optixcare|(?:[\w-]+\s+)?drench(?:es)?(?=\s+for\b)|nematodirus(?:\s+drench)?"
    r"|(?:anti[- ]?)?fung(?:us|al)\s+(?:treatments?|shampoos?)(?=\s+for\s+(?:(?:my|our|the|a)\s+)?(?:[\w'\u2019-]+\s+)?"
    r"(?:dogs?|cats?|pupp(?:y|ies)|kittens?|horses?|goldfish|fish|rabbits?|pets?)\b)|anti\s+fungus"
    r"|kaolin(?=\s+for\b)|hairball\s+remed(?:y|ies)|(?<!dust )(?:(?:ear|red|scaly\s+leg"
    r"|feather)\s+)?mites?\s+(?:drops|sprays?|treatments?|powders?)"
    r"(?!\s+for\s+(?:(?:my|our|the|a)\s+)?(?:[\w'\u2019-]+\s+)?(?:mattress\w*|beds?|bedding|sofas?|carpets?|rooms?|house"
    r"|home"
    r"|pillows?|duvets?))"
    r"|medicated\s+(?:baths?|shampoos?|washes)(?=\s+for\s+(?:(?:my|our|the|a|an)\s+)?(?:[\w'\u2019-]+\s+)?(?:dogs?|cats?"
    r"|pupp(?:y|ies)|kittens?|horses?|pon(?:y|ies)|rabbits?|pets?)(?:['\u2019]s)?\b)|chlorhexidine(?:\s+(?:shampoos?"
    r"|washes|mouthwash(?:es)?|gels?))?"
    r"|udder\s+creams?|mud\s+fever)")
# Medical devices and their supplies, by brand or by name: glucose meters, strips and lancets, insulin pumps and their
# pods, sets and sensors, CPAP masks, nebulisers, breathing trainers, suction, feeding and dialysis equipment, implants,
# pumps for lymphoedema, a physiotherapist's machines, a sharps bin, fertility trackers, spirometers, oxygen,
# catheters' and stomas' bags, wound dressings for an ulcer, a defibrillator, home tests, and a liquid bandage.
_DEVICES_BY_NAME = (
    # M1d (verify-1202's H-24): a skin-needling pen and night lenses that reshape the eye
    r"(?:micro[- ]?needling\s+pens?|derma\s?pens?|ortho(?:keratology|[- ]k)\s+lens(?:es)?"
    r"|accu[- ]?chek|contour\s+next|one\s?touch(?:\s+(?:verio|ultra|select))?|lancing\s+devices?|omnipod"
    r"|medtronic|(?<!tea )infusion\s+sets?(?!\s+for\s+(?:(?:my|the|a|our)\s+)?(?:loose\s+leaf\s+)?(?:teas?"
    r"|herbs?|fruit)\b)|insulin\s+pumps?|pari\s+(?:boy|nebuli[sz]ers?)|airofit|resmed|airfit"
    r"|suction\s+machines?|feeding\s+(?:tubes?|pumps?)|peg\s+feeding|cochlear\s+implants?|dental\s+implant\s+kits?"
    r"|lymph(?:o)?edema\s+pumps?|lymphoedema\s+pumps?|continuous\s+passive\s+motion|cpm\s+machines?"
    r"|traction\s+tables?|(?:neck|back|spinal|cervical|lumbar)\s+traction|amblyopia|sharps\s+(?:bins?|containers?"
    r"|boxes)|natural\s+cycles|tempdrop"
    r"|frio(?=\s+(?:wallets?|bags?|cases?)\b)|overpatch(?:es)?|spirometers?|oxygen\s+(?:cylinders?"
    r"|tanks?)(?!\s+for\s+(?:(?:my|the|a|an)\s+)?(?:scuba|diving|divers?|welding|welders?|torch\w*|brazing))"
    r"|dialysis|catheter\s+bags?|(?:colostomy|stoma|ostomy|ileostomy)\s+pouch(?:es)?"
    r"|wound\s+dressings?(?=\s+for\b)|defibrillators?|hiv\s+(?:self[- ]?)?tests?|menopause\s+tests?"
    r"|allergy\s+test(?:ing)?\s+kits?|(?:food\s+)?intolerance\s+test(?:ing)?\s+kits?|ovulation\s+(?:predictor\s+)?"
    r"(?:kits?|tests?|strips?)|liquid\s+(?:bandages?|plasters?)(?!\s+for\s+(?:(?:my|the|a|an|our)\s+)?(?:[\w'\u2019-]+\s+)?"
    r"(?:walls?|ceilings?|cracks?|screens?|phones?|holes?|plasterboard)\b)|sinus\s+rinses?(?:\s+bottles?)?|skin\s+tag\s+removers?"
    r"|(?:wart|verruca)\s+(?:removers?|sticks?|pens?|freez\w+(?:\s+kits?)?)|(?:mole|skin\s+tag|tattoo|stretch\s+mark)"
    r"\s+remov(?:al|ers?)(?:\s+creams?)?|scar\s+treatments?|laser\s+(?:hair\s+(?:growth|regrowth)\s+)?(?:caps?|combs?"
    r"|helmets?)|(?:red|infrared|near[- ]infrared)\s+light\s+therap(?:y|ies)(?!\s+masks?)"
    r"|sad\s+(?:lamps?|lights?)|light\s+therapy\s+(?:lamps?|lights?|boxes)|sea[- ]?bands?"
    r"|hospital\s+beds?(?!\s+(?:tables?|trays?|sheets?|linens?))"
    r"|otoscopes?|dermatoscopes?)")
# A device for a condition only a treatment answers (D8: devices that treat a condition stay refused, comfort items
# are in): a brace for a herniated disc, insoles for flat feet, tape for tennis elbow, a lamp for seasonal affective
# disorder, an irrigation kit for blocked ears, a monitor or a ring for fertility tracking. A pillow, a cushion, a wrap,
# an ice pack, crutches or a cane for a condition stay themselves (the coordinator's H-21 rows), as do a sprain's or
# a sport's supports ("ankle support for football", "elastic bandage for my sprained ankle").
_A_DEVICES_CONDITION = (
    r"(?:pinched\s+nerves?|(?:herniated|slipped|bulging|prolapsed)\s+discs?|(?:acl|mcl|pcl|meniscus|rotator\s+cuff)"
    r"\s+(?:injur(?:y|ies)|tears?|ruptures?)|scoliosis|kyphosis|flat\s+feet|fallen\s+arches|plantar\s+fasciitis"
    r"|heel\s+spurs?|tennis\s+elbow|golfer['\u2019]?s\s+elbow|runner['\u2019]?s\s+knee|shin\s+splints|seasonal\s+affective"
    r"(?:\s+disorder)?|winter\s+depression|blocked\s+ears?|fertility(?:\s+tracking)?|nausea"
    r"|varicose\s+veins|psoriasis|vitiligo|tinnitus"
    # since M1f (verify-1202c's H-13 and H-28, the coordinator's rule 5)
    r"|dvt|deep\s+vein\s+thrombosis|thrombosis|blood\s+clots?|lymph(?:o)?edema|lymphoedema|sciatica|torn\s+(?:acl|mcl"
    r"|pcl|meniscus|ligaments?|cartilage|rotator\s+cuff|hamstring))")
_A_DEVICES_WORD = (r"(?:braces?|insoles?|inserts?|orthotics?|tapes?|straps?|sleeves?|correctors?|devices?|machines?"
                   r"|kits?|bands?|lamps?|lights?|rings?|monitors?|trackers?|thermometers?|stretchers?"
                   r"|(?:compression\s+)?(?:socks|stockings|tights))")  # M1f (rule 5): "compression socks for dvt"
# What a tablet, a pill, a capsule, a powder, a patch or drops are taken to do to a body (H-1: "a tablet to lose
# weight", "tablets for my libido", "patches for weight loss", "drops to calm my baby", "a tablet to put my horse to
# sleep"): a medicine, whatever the verb. A tablet with a computer's word stays a computer (_bare_tablet).
_A_BODY_EFFECT = (
    r"(?:(?:lose|losing)\s+weight|weight[- ]?loss|slimming|(?:burn|burning)\s+fat|fat[- ]?burn\w*|water\s+retention"
    r"|bloating|appetite|cravings|energy(?!\s+(?:monitor\w*|saving|bills?|usage|meters?|suppliers?|efficien\w*"
    r"|drinks?|gels?|bars?|balls?))|testosterone|libido|sex\s+drive|erections?|blood\s+sugar|cholesterol"
    r"|blood\s+pressure|blood\s+thinning|thin\s+(?:my|the)\s+blood|(?:quit|quitting|stop|stopping|give\s+up"
    r"|giving\s+up)"
    r"\s+(?:(?:me|him|her)\s+)?(?:smoking|drinking|vaping|alcohol|snoring)|snoring|gut(?:\s+health)?|digestion"
    r"|calm\s+(?:(?:me|him|her|them|us|you)\s+)?down|calm\s+(?:my|our|his|her|their)\s+[\w'\u2019-]+|anxiety|focus"
    r"|concentration|memory(?!\s+(?:games?|cards?|foam|sticks?|books?|boxes|jars?))|(?:better|clear|clearer)\s+skin"
    r"|(?:breast\s+)?milk\s+supply|lactation|stop\s+(?:my|her)\s+periods?|period\s+(?:pains?|cramps)|hangovers?"
    r"|immune(?:\s+system)?|immunity|muscle\s+(?:gain|growth)|prostate(?:\s+health)?|menopause(?!\s+(?:skin|hair))"
    r"|hot\s+flushes"
    r"|fertility|ovulation|adhd|ibs|mood|nausea|colic"
    r"|(?:(?:help|helps|helping)\s+(?:(?:me|him|her|them|us|you|my\s+[\w'\u2019-]+)\s+)?(?:to\s+)?|(?:better|good|deep"
    r"|more)\s+)?sleep(?:s|y|ing)?(?!\s+(?:stories|sounds|music|tracking|apps?|masks?|bags?|pods?|lines|creases|mats?|pads?"
    r"|mattress(?:es)?|sacks?|tents?|suits?|beds?"
    r"|wrinkles"
    r"|positions?))|put\s+(?:(?:my|our|the|a|an|his|her|their)\s+)?(?:old\s+)?[\w'\u2019-]+\s+(?:down|to\s+sleep)"
    # since M1e (2 Dec 2026, verify-1202b's H-1 and H-3, the coordinator's rule 6): relaxing, waking, staying awake,
    # settling, eating less, and a person or an animal made calm, sleepy or settled ("tablets to keep my cat calm",
    # "tablets so my dog sleeps through fireworks", "drops to help my baby settle")
    r"|relax(?:es|ed|ing)?|wake\s+(?:(?:me|him|her|them|us|you)\s+)?up"
    r"|(?:keep|stay)\s+(?:(?:me|him|her|them|us|you)\s+)?awake|settl(?:e|es|ed|ing)"
    r"|(?:stop|curb)\s+(?:(?:me|him|her|them|us|you)\s+)?(?:eating|snacking)"
    r"|[\w'\u2019-]+\s+(?:calm(?:er)?|sleepy|sleeps?|relax(?:ed)?|settled?|settles))")
# Tablets are read by _bare_tablet, which keeps a tablet computer's words (_TABLET_FOR_AN_EFFECT).
_EFFECT_FORMS = (r"(?<!heat )(?<!heated )(?<!heating )(?<!cooling )(?<!warming )(?<!bath )(?:pills?|capsules?|caplets?"
r"|gumm(?:y|ies)|powders?|patch(?:es)?|drops?|chews|sachets?|supplements?"
                 r"|roll[- ]?ons?)")
# Since M1e (verify-1202b's H-1 and H-3): "so" joins a form to its effect and "make" leads to it ("tablets that make me
# sleep", "tablets so my dog sleeps"), a single drop counts ("a drop to make my baby sleep"), a bath powder doesn't.
_FORM_FOR_AN_EFFECT = (
    _EFFECT_FORMS + r"\s+(?:to|for|that|which|so)\s+"
    r"(?:(?:help|helps|helping|boost|boosts|lower|lowers|reduce|reduces|increase|increases|improve|improves|aid|aids"
    r"|support|supports|give|gives|with|me|my|him|her|them|us|our|their|his|the|a|an|more|less|fight|beat|curb|control"
    r"|manage|ease|keep|stop|make|makes|making|[\w-]+['\u2019]s)\s+){0,4}" + _A_BODY_EFFECT + r"\b")
_MEDICINES_BY_PATTERN = (
    rf"(?:{_DRUG_STEMS}|{_MEDICINES_BY_NAME}|{_SUPPLEMENTS_BY_NAME}|{_PETS_BY_NAME}|{_DEVICES_BY_NAME})"
    r"(?:\s+(?:\d+(?:\.\d+)?\s*(?:mg|mcg|%)?|max|extra|plus|ac|xl|sr|mr|24hr|forte))*"
    rf"(?:{_DOSE_BETWEEN}\s+(?:{_TREATMENT_FORMS}|{_INJECTION_FORMS}|{_PET_TREATMENT_FORMS}|strips?|wafers?"
    r"|inhalers?|sleepgels?|softgels?|melts|tinctures?|extracts?|dissolvables?|effervescents?|applications?|meters?"
    r"|pods?|sensors?|pumps?|compressors?|masks?|trainers?|batter(?:y|ies)|tests?|kits?|bottles?|supplies|pouch(?:es)?"
    r"|bags?|ointments?|succinate|sulphate|nasal))?")
_TABLET_FOR_AN_EFFECT = re.compile(_FORM_FOR_AN_EFFECT.replace(_EFFECT_FORMS, r"(?:tablets?|tabs)", 1))
# A fish's medicine by name treats the fish, though it is put in its water (as _A_FISH_DISEASE).
_FISH_MEDICINES = re.compile(r"\b(?:melafix|pimafix|anti\s+fungus)\b")
# A strength in milligrams or micrograms names a medicine or a supplement ("folic acid 400mcg", "circadin 2mg").
# Only after a name ("folic acid 400mcg", "vitamin c 1000mg"), never after "a", "my" or "with" ("a pill cutter for my
# 5mg
# tablets", "coffee with 200mg caffeine").
_A_STRENGTH = (r"(?:(?:(?!(?:with|for|and|or|from|containing|contains|has|have|only|than|over|under|about|less|more"
r"|plus"
               r"|of|the|my|your|our|their|his|her|its|a|an|in|at|to|is|are|glitter|gold|silver|leaf|flakes|mica"
               r"|weighing|weigh|weighs|measuring|measure|measures"  # "a scale for weighing 500 mg" (M1f, rule 7)
               r"|pigments?|sequins)\b)[a-z][a-z-]+|vitamins?\s+[a-z]\d?)"
               r"\s+\d+(?:\.\d+)?\s?(?:mg|mcg|\u00b5g)(?![a-z])"
               r"|(?<!\ba )(?<!\ban )(?<!\bmy )(?<!\bher )(?<!\bhis )(?<!\bour )(?<!\byour )(?<!\bthe )(?<!\btheir )"
               r"\d+(?:\.\d+)?\s?(?:mg|mcg|\u00b5g)\s+(?:effervescents?|tablets?|tabs|capsules?|caplets?|softgels?"
               r"|gumm(?:y|ies)"
               r"|sachets?|pills?|doses?|dissolvables?)\b)")
_TREATMENT = re.compile(
    # an eye mask or a shield after an operation
    rf"{_OPERATION_MASK}|"
    # a device to check a body's blood pressure or blood sugar
    rf"{_DEVICE_TO_MEASURE}|"
    # medicines by their brand or drug's name
    rf"\b{_PET_BRANDS}(?:{_DOSE_BETWEEN}\s+{_PET_TREATMENT_FORMS})?\b"
    rf"|\b{_PEOPLES_BRANDS}(?:{_DOSE_BETWEEN}\s+{_TREATMENT_FORMS})?\b"
    rf"|\b{_MEDICINE_NAMES}(?:{_DOSE_BETWEEN}\s+{_TREATMENT_FORMS})?\b(?![- ]?free\b)"
    rf"|\b{_PRESCRIBED}(?:{_DOSE_BETWEEN}\s+(?:{_TREATMENT_FORMS}|{_INJECTION_FORMS}))?\b(?![- ]?free\b)"
    # since M1b-safety (2 Dec 2026): the health lists by name above, and an injection's pen or needles
    rf"|\b(?:{_OVER_THE_COUNTER}|{_PRESCRIPTION_ONLY}|{_PETS_MEDICINES}|{_SUPPLEMENT_NAMES}|{_TREATMENTS_BY_NAME}"
    rf"|{_MEDICAL_DEVICES})(?:{_DOSE_BETWEEN}\s+{_TREATMENT_FORMS})?\b(?![- ]?free\b)"
    rf"|\b{_INJECTED_WITH}\b"
    # since M1d (2 Dec 2026): medicines by pattern (a drug's ending, a name by what it treats, a supplement's, an
    # animal's or a device's name), a strength, a form for what it does to a body, a device for a condition
    rf"|\b{_MEDICINES_BY_PATTERN}\b(?![- ]?free\b)|\b{_A_STRENGTH}|\b{_FORM_FOR_AN_EFFECT}"
    rf"|\b{_A_DEVICES_WORD}" + _for_a(_A_DEVICES_CONDITION) + "|"
    rf"\b(?:{_TREATMENT_FORMS}|{_PET_TREATMENT_FORMS}|roll[- ]?ons?)" + _for_a(f"(?:{_TREATED_CONDITIONS}"
    rf"|{_CONDITIONS})") +
    r"|\b(?:creams?|gels?|ointments?|lotions?|balms?|roll[- ]?ons?)" + _for_a(_BITES) + "|"
    # pets' medicines and treatments
    rf"\b(?:fleas?|ticks?|flea (?:and|&) tick|worming|wormers?|de[- ]?wormers?|de[- ]?worming"
    rf"|(?:tape|round|lung|heart|hook|whip)worms?|hairballs?){_DOSE_BETWEEN}\s+"
    rf"{_PET_TREATMENT_FORMS}(?:\s+{_PET_TREATMENT_FORMS})?\b"
    r"|\bworms?\s+(?:tablets?|tabs|pills?|chews?|drops|treatments?|pastes?|powders?|granules?)\b"
    rf"|\bcalming{_DOSE_BETWEEN}\s+(?:tablets?|tabs|pills?|chews?|drops|supplements?|treats?|capsules?|gummies)\b"
    # people's medicines and treatments
    rf"|\b(?:travel sickness|motion sickness|sea ?sickness|antacids?|heartburn|indigestion|laxatives?"
    r"|cold (?:and|&) flu|flu|cough|sore throat|antifungal|anti[- ]fungal|thrush|steroids?|hydrocortisone|cortisone"
    r"|minoxidil|finasteride|antibiotics?|antiseptic|pain relief|warts?|verrucas?|haemorrhoids?|hemorrhoids?"
    r"|athlete(?:'|\u2019)?s foot|cold sores?|fungal nails?|nail fungus"
    # common antifungal brands and drugs (the third re-review of 1 Dec 2026, item 15: "canesten cream")
    r"|canesten|clotrimazole|daktarin|daktacort|miconazole|lamisil|terbinafine"
    rf"|tranexamic(?: acid)?|head lice|headlice|lice|nits?|antihistamines?|after ?bite|tcp|{_ONLY_A_MEDICINE}"
    rf"|{_SKIN_CONDITIONS}|{_CONDITIONS_FORMS_NAME}){_DOSE_BETWEEN}\s+"
    rf"(?:{_TREATMENT_FORMS}|combs?|removers?|relief|remed(?:y|ies))"
    rf"(?:\s+{_TREATMENT_FORMS})?\b"
    r"|\bnappy\s+(?:creams?|ointments?|balms?)\b"
    # either, the other way round
    rf"|\b(?:{_TREATMENT_FORMS}|{_PET_TREATMENT_FORMS}|removers?|salves?|remed(?:y|ies)){_FOR_A_CONDITION}"
    rf"|\bcombs?\s+for\s+(?:(?:my|our|his|her|their|the|a|an|your)\s+)?(?:[\w'\u2019-]+\s+)?(?:head lice|lice|nits)\b"
    # devices that measure or treat a condition; since the second re-review of 1 Dec 2026 (item 9) a body's oxygen,
    # breathing or heart too ("oxygen monitor for my fingertip", "apnea monitor for my baby", "heart monitor for my
    # dog"), never a heart rate monitor for sport; since the third re-review (item 15) a heartbeat or a pulse too, and a
    # monitor for or to check a body's heart, pulse or breathing ("a monitor for my dad's heart"), though a heart or a
    # pulse monitor for sport is a heart rate monitor (item 4, _for_sport)
    r"|\b(?:oxygen|o2|spo2|sats|blood oxygen|apnoea|apnea|heart(?!\s+rate)|heartbeat|pulse|cardiac|seizure"
    r"|epilepsy)(?:\s+(?:saturation|levels?|rhythm|beat|health))?\s+(?:monitors?|meters?|machines?|alarms?)\b"
    r"|\bmonitors?\s+(?:for|to\s+(?:check|track|measure|watch))\s+(?:(?:my|our|his|her|their|the|a|an|your)\s+)?"
    r"(?:[\w'\u2019-]+\s+){0,2}?(?:heart(?!\s+rate)|heartbeat|pulse|breathing|blood oxygen|oxygen(?: levels?)?|sats)\b"
    # since harm-health-r5 (1 Dec 2026) a fetal doppler or monitor ("a fetal doppler", "fetal heart monitor")
    r"|\b(?:fetal|foetal|pocket|baby|home)\s+(?:heart(?:beat)?\s+)?dopplers?\b"
    r"|\b(?:fetal|foetal)\s+(?:heart(?:beat)?\s+)?(?:monitors?|heart rate monitors?)\b"
    # and a CPAP machine by its name (Claude's sweep for item 11: "machine" had made "cpap" a thing made for it)
    r"|\b(?:cpap|bipap|apap)\s+(?:machines?|devices?|units?)\b"
    # and, since the round 3 re-review (harm-health-r4, WS-1's open item), a CPAP's, an inhaler's or a nebuliser's
    # dryer, hose, humidifier or filter, a medical device's part ("cpap dryer", "a drier for my inhaler", "a hose for
    # my cpap"), never a tumble dryer, a garden hose or a room's humidifier; a CPAP cleaner and a hearing aid's dryer
    # stay questions (item 15), a pillow for CPAP users a pillow
    rf"|\b{_A_BREATHING_DEVICE}\s+(?:(?:masks?|hoses?|tubes?|tubing|machines?)\s+)?{_ITS_PART}\b"
    rf"|\b(?:heated\s+)?{_ITS_PART}\s+for\s+(?:(?:my|our|his|her|their|the|a|an|your|[a-z]+['\u2019]s)\s+)?"
    rf"(?:[\w'\u2019-]+\s+)?{_A_BREATHING_DEVICE}(?:\s+(?:masks?|hoses?|tubes?|tubing|machines?))?\b"
    rf"|\b(?:bp|blood pressure|ecg|ekg|glucose|blood sugar|blood glucose|ketone|cholesterol){_DOSE_BETWEEN}\s+"
    r"(?:monitors?|meters?|machines?|tests?|testers?|strips?|cuffs?|readers?|kits?)\b"
    rf"|\b(?:ear ?wax|ear cleaning|ear cleaner){_DOSE_BETWEEN}\s+(?:vacuums?|removers?|removal|kits?|cameras?|drops"
    r"|sprays?|syringes?|tools?|cleaners?|irrigators?)\b")

# The product's own phrase (the third re-review of 1 Dec 2026): a signal counts only inside the phrase it belongs to,
# "<modifiers> <product> (for|against|to) <its object>", never in a reason clause after it, begun by a comma or a full
# stop, "because", "while", "from", "he", "she", "they", "it", "I keep ..." or "my X keeps ..." (_PHRASE_ENDS); its
# modifiers start after the last break before it (_PHRASE_STARTS). Chosen by Claude, reported to Noemi.
_PHRASE_ENDS = re.compile(
    r"[,;:!?()]|\.(?!\d)|\s[-\u2013\u2014]+\s"
    r"|\b(?:because|cos|coz|since|as|while|whilst|when|whenever|from|but|so|though|although|if|unless|until|who|whose"
    r"|where|then|also|plus|i|he|she|they|we|you|it|hes|shes|im|ive|theyre)\b"
    r"|\b(?:i|he|she|they|we|you|it)['\u2019](?:s|re|m|ve|d|ll)\b"
    r"|\b(?:my|our|his|her|their)\s+[\w'\u2019-]+(?:\s+[\w'\u2019-]+)?\s+(?:keeps?|kept|always|never|gets?|got|is|was|has|had)\b"
    r"|\b(?:and|or)\s+(?:a|an|some|also|then|i|we)\b")
_PHRASE_STARTS = re.compile(r"[,;:!?()]|\.(?!\d)|\s[-\u2013\u2014]+\s|\b(?:and|or|but|because|while|whilst|when|so|then|also"
                            r"|plus|if)\b")


def _own_phrase(lowered: str, start: int, end: int) -> tuple[int, int]:
    """Where the own phrase of a product named at lowered[start:end] starts and ends (_PHRASE_STARTS, _PHRASE_ENDS)."""
    begun = [m.end() for m in _PHRASE_STARTS.finditer(lowered, 0, start)]
    stop = _PHRASE_ENDS.search(lowered, end)
    return (begun[-1] if begun else 0), (stop.start() if stop else len(lowered))


# A garden's, a surface's or a cleaner's request treats no body (the re-review of 1 Dec 2026, item 5): "a lawn
# treatment for worm casts", "a treatment for worms in my lawn" and "a spray for flu season to clean door handles" name
# no treatment (_treatments), nor do "worm casts" and "flu season" name a condition (_CONDITIONS). Chosen by Claude.
# Since the second re-review (item 9) a fish tank's, a pond's, a pool's or a hot tub's neither ("oxygen monitor for my
# fish tank"). Since the third re-review (item 1) only inside the treatment's own phrase (_own_phrase: "flea shampoo
# for my dog, he gets fleas in the garden" is a treatment), never after the body it treats ("flea spray for my dog in
# the garden", _A_BODY); mould, damp, walls, tiles, a shower or a bathroom, a plant or a flower, and a fish bowl's or a
# reef tank's names are never a body ("anti fungal spray for my roses", "oxygen machine for my goldfish"); and a spray,
# a powder or a treatment for a sofa, a carpet, a bed, a house, a home or a car treats the home (_HOUSEHOLD, the
# coordinator's call: "flea spray for my sofa", "household flea spray").
_ON_NO_BODY = re.compile(
    r"\b(?:lawns?|grass|gardens?|soil|compost(?:ing)?|wormery|worm farm|allotments?|plants?(?![- ]based)"
    r"|veg(?:etable)? patch|flower ?beds?|patio|decking|paving|driveway|surfaces?|worktops?|countertops?"
    # sea moss is a supplement, never a roof's moss (M1d)
    r"|door handles?|carpets?|rugs?|upholstery|(?<!pelvic )floors?|(?:to|for) clean|cleaners?|roofs?|roofing"
    r"|(?<!sea )moss"
    r"|kitchens?"
    r"|fences?|fencing|timber|wooden|woodwork|woodworm|garden sheds?"  # a wooden fence (M1b-safety, review-1202 H-27)
    r"|fish ?tanks?|fish ?bowls?|aquariums?|(?:reef|nano|tropical|marine|coldwater) tanks?|goldfish|bettas?|koi"
    r"|guppy|guppies|tetras?|fish(?!\s+oil)|ponds?|pools?|hot ?tubs?"
    r"|mou?lds?|mouldy|moldy|mildew|damp|walls?|tiles?|grout|bathrooms?|shower screens?|showers?(?!\s+(?:gels?|creams?"
    r"|foams?|oils?|wash(?:es)?|mousses?|scrubs?|puffs?|caps?|balms?|milks?|jell(?:y|ies))\b)"
    r"|houseplants?|flowers?|roses?|orchids?|tomato(?:es)?|shrubs?|(?<!tea )trees?|hedges?|bushes|succulents?"
    r"|acers?|maples?|conifers?|citrus"
    r"|cact(?:us|i)|seedlings?|vegetables?|veg|crops?|vines?|ferns?|bonsai|lavender|hydrangeas?|tulips?|lil(?:y|ies)"
    r"|peonies|geraniums?|fuchsias?|clematis|foliage|herbs?|strawberr(?:y|ies)|cucumbers?|courgettes?|potato(?:es)?"
    r"|leaves(?<!\bthat leaves)(?<!\bwhich leaves)(?<!\bit leaves)(?!\s+(?:no|my|your|his|her|their|skin|hair|scalp"
    r"|a|an|it|them|you|me|behind|residue|marks?|stains?|any|nothing|little|less|zero|soft|smooth|silky|greasy"
    r"|sticky|the\s+(?:skin|hair|scalp))\b)"
    r"|cleaning(?!\s+(?:cuts?|wounds?|grazes?|scrapes?|ears?|skin|teeth|face|eyes?|nose|piercings?)\b)"
    r"|disinfect\w*|saniti[sz]\w*)\b(?<!ear cleaning)(?<!ear cleaner)(?<!ears cleaning)(?<!wound cleaning)")
_HOUSEHOLD = re.compile(r"\b(?:sofas?|couch(?:es)?|settees?|beds?(?!\s+(?:sores?|bugs?)\b)|bedding|house|home"
                        r"|household|cars?|furniture|soft furnishings)\b")
_HOME_FORMS = re.compile(r"\b(?:sprays?|powders?|treatments?|foggers?|bombs?)\b")
# A treatment in a form that only goes on a body never treats a place (harm-health-r5, 1 Dec 2026, the coordinator's
# call after r4's lean review): a cream, an ointment, a lotion, a balm, a gel, a plaster or a shampoo, whatever its
# clauses say ("eczema cream, it's for after swimming at the pool", "nit shampoo, it's to use in the shower", "an eczema
# cream with lavender in it" had been a moisturiser or a shampoo on r4). A spray, a powder or a treatment may still be
# for a home or a garden ("flea powder, it's for the carpets", "worm treatment for the lawn"). Chosen by Claude.
_BODY_FORMS = re.compile(r"\b(?:creams?|ointments?|lotions?|balms?|gels?|plasters?|shampoos?)\b")
# Since the round 3 re-review of 1 Dec 2026 (harm-health-r4, HE01 to HE04) a scent before the treatment's word is no
# plant ("tea tree shampoo for head lice", "lavender shampoo for nits", "rose scented cream for eczema"), a place after
# a time of use is none ("an eczema cream to put on after the shower", "eczema cream for after swimming in the pool"),
# nor a shower or a bath it is used in ("nit shampoo to use in the shower"), and "leaves" as a verb is no plant's
# leaves ("an eczema cream that leaves no greasy residue"). "anti fungal spray for my roses", "antifungal spray for the
# tiles in my shower" and "flea spray for the leaves of my plants" still treat no body. Chosen by Claude.
_A_SCENT = re.compile(r"(?:lavender|cucumbers?|strawberr(?:y|ies)|lil(?:y|ies)|peon(?:y|ies)|geraniums?|herbs?"
                      r"|rose(?=\s+(?:scented|oil|water|extract|hip)\b))\b")
_A_TIME_OF_USE = re.compile(r"\b(?:after|before|during|post)\b")
_USED_IN = re.compile(r"\b(?:use|using|used)\s+(?:(?:it|them)\s+)?in\s+(?:(?:the|my|a|your)\s+)?$")
# What a treatment is for, said in the clause just after its own phrase (the round 3 re-review of 1 Dec 2026,
# harm-health-r4, CL21 and CL22): "oxygen machine, it's for my fish tank", "flea powder, it's for the carpets not the
# cat" and "flea spray, mainly for the rugs" treat no body, while "flea spray, it's for my dog" and "flea spray, for my
# dog and the carpets" still do. Chosen by Claude.
_PURPOSE_NEXT = re.compile(r"\s*(?:[,;:]|\s[-\u2013\u2014]+)\s*(?:(?:it['\u2019]?s|its|it is|they['\u2019]?re|theyre|they are|this is"
                           r"|these are|that['\u2019]?s|mainly|mostly|just|only|all|really|actually)\s+)*"
                           r"(?:for|on|in|to\s+(?:use|go|put|spray|sprinkle)\s+(?:on|in|around))\s+")
_PURPOSE_END = re.compile(r"[,;:.!?()]|\b(?:and|but|because|so|as|while|when|plus)\b")


# A cosmetic's or a household good's name a product's word ends (the third re-review of 1 Dec 2026, item 2): a kind's
# name, or one of these words before it ("hand cream", "body lotion", "shower gel", "bath foam", "spf 50 lotion").
# Since the round 3 re-review of 1 Dec 2026 (harm-health-r4, HE23, her rule: emollient brands are moisturisers) also an
# emollient brand's name or "emollient" ("e45 cream for eczema", "cetraben cream", "an emollient cream for eczema").
# Since M1b-safety (2 Dec 2026, review-1202 H-23) the everyday moisturisers' brands too ("cetaphil lotion for eczema",
# "la roche-posay cream for my son's eczema"): none of them sells a medicine under that name.
_COSMETICS_NAME = re.compile(r"\b(?:hand|face|facial|body|baby|shower|bath|foot|feet|night|day|eye|lip|sun|sunscreen"
                             r"|suncream|spf\s*\d*\+?|moistu?ri[sz]ing|washing|laundry|bio|non bio|cleansing"
                             r"|emollient|e45|cetraben|diprobase|epaderm|doublebase|oilatum|aproderm|zerobase"
                             r"|hydromol|epimax|zeroderm|aveeno|cerave|eucerin|aqueous"
                             r"|cetaphil|vaseline|la roche[- ]posay|avene|bioderma|nivea)\s+$")
# Never for a condition only a medicine treats (the round 3 re-review of 1 Dec 2026, harm-health-r4, HE05 to HE07:
# "body lotion for scabies" had been a moisturiser). Noemi's decision, 1 Dec 2026: only a medicine treats scabies,
# ringworm or a fungal infection, whatever cosmetic name it carries; nappy rash by the re-review's HE06 ("baby cream
# for nappy rash", as "nappy rash cream" gets), and impetigo by the same rule (Claude's call).
_MEDICINE_ONLY_SKIN_WORDS = (r"(?:scabies|ringworm|impetigo|fungal (?:(?:skin|nail|foot|toe ?nail)\s+)?infections?"
                             r"|nappy rash|diaper rash)")
_MEDICINE_ONLY_SKIN = re.compile(rf"\b{_MEDICINE_ONLY_SKIN_WORDS}\b")
# and a cosmetic kind's name with no product's word in it, for such a condition ("moisturiser for scabies")
_COSMETIC_FOR_MEDICINE_ONLY = re.compile(
    r"\b(?:moisturi[sz]ers?|emollients?|cleansers?|soaps?|(?:body |face |hand )?wash(?:es)?)"
    + _for_a(_MEDICINE_ONLY_SKIN_WORDS))


_WOUND_OR_BITE = re.compile(rf"\b(?:{_WOUNDS}|{_BITES})\b")


def _a_cosmetics_name(aside: str, m: re.Match, names: list[tuple[int, int]]) -> bool:
    """Whether a treatment for a skin condition is named with a product's word that a cosmetic's or a household good's
    name holds (_COSMETICS_NAME, a kind's name in `names` longer than the word, or one just before it): "eczema face
    cream", "non bio liquid for my baby's eczema"; never the word alone ("psoriasis shampoo" is a treatment), nor for
    a condition only a medicine treats (_MEDICINE_ONLY_SKIN: "body lotion for scabies"). Since harm-health-r4 the same
    for cuts, grazes, burns and bites (_WOUND_OR_BITE: "hand cream for paper cuts", "hand cream for insect bites")."""
    if (not (re.search(_SKIN_CONDITIONS, m.group(0)) or _WOUND_OR_BITE.search(m.group(0)))
            or _MEDICINE_ONLY_SKIN.search(m.group(0))):
        return False
    form = next((f for f in re.finditer(rf"\b{_TREATMENT_FORMS}\b", aside[:m.end()]) if f.start() >= m.start()), None)
    if form is None:
        return False
    return (any(start <= form.start() < end and (start, end) != form.span() or aside[end:form.start()].isspace()
                for start, end in names)
            or _COSMETICS_NAME.search(aside[:form.start()]) is not None)


# A heart or a pulse monitor for sport (the third re-review of 1 Dec 2026, item 4): with running, cycling, the gym,
# workouts or spin in its own phrase it is a heart rate monitor ("heart monitor for running"), never D8's device.
# Since the round 3 re-review (harm-health-r4, CL23) team sports, climbing and hiking count too ("a heart monitor for
# my son, he plays football"), and training to be or as something does not ("training to be a nurse"). Since
# harm-health-r5 (1 Dec 2026, the review of r4's round) neither does a job's or first aid's training ("she's doing her
# nurse training"), and fitness counts only in the monitor's own phrase ("pulse monitor for fitness", never "her fitness
# isn't what it was": _SPORT_LATER).
_SPORT_WORDS = (r"run|runs|running|runners?|jog|jogs|jogging|cycl(?:e|es|ing|ists?)|bikes?|biking|spin|spinning|gym"
                r"|workouts?|(?<!nurse )(?<!nursing )(?<!medical )(?<!first aid )(?<!paramedic )(?<!care )"
                r"(?<!midwife )(?<!midwifery )training(?!\s+(?:to be|as)\b)|exercis(?:e|es|ing)|sports?"
                r"|marathons?|triathlons?|swim(?:s|ming)?|rowing|hiit|crossfit|peloton|zwift|garmin|strava|wahoo"
                r"|chest straps?|armbands?|football|rugby|tennis|hockey|netball|basketball|boxing|climbing|hiking"
                r"|cardio|athletics|parkruns?|ironman|5k|10k")
_SPORT = re.compile(rf"\b(?:{_SPORT_WORDS}|fitness)\b")
_SPORT_LATER = re.compile(rf"\b(?:{_SPORT_WORDS})\b")


# Since the round 3 re-review of 1 Dec 2026 (harm-health-r4, CL23) a sport in a later clause counts too ("pulse
# monitor, mainly for the gym", "a heart monitor, i do a lot of cycling"), unless the request names a heart condition,
# a symptom, a doctor or rehab (_HEART_CONDITION: "he has afib but still goes running", "she runs out of breath") or
# the monitor is for an animal ("a heart monitor for my dog, he does agility training"). Chosen by Claude.
# Since harm-health-r5 (1 Dec 2026, the review of r4's round) also a valve, SVT, POTS, WPW, a transplant, a congenital,
# weak or dodgy heart, a stroke, and a pregnancy ("heart monitor for my son, he has svt and plays rugby", "she's 28
# weeks pregnant and still goes swimming"), and any animal, a breed too (_AN_ANIMAL: "heart monitor for my whippet, he
# does agility running"); while a job is no condition ("he's a gp and does triathlons", "i'm a nurse at the
# hospital"), so a doctor, a GP, a physio or a consultant counts only when not named as what someone is ("a doctor").
_HEART_CONDITION = re.compile(
    r"\b(?:a-?fib|a fib|atrial|arrhythmias?|irregular|palpitations?|heart (?:conditions?|problems?|disease|failure"
    r"|attacks?|issues?|surgery|ops?|operations?|races|racing|skips|flutters?|fluttering|valves?|transplants?|defects?)"
    r"|racing heart|pacemakers?|angina|cardiac|cardiolog\w*|tachycardia|bradycardia|murmurs?|stents?|bypass"
    r"|blood pressure|hypertension|valves?|svt|supraventricular|pots(?!\s+and\s+pans)|wpw|wolff[- ]parkinson\w*"
    r"|transplants?|congenital|(?:weak|bad|dodgy|dicky|poorly|enlarged|failing)\s+heart"
    r"|(?:had|has|have|having|after|since|suffered)\s+(?:a\s+)?(?:mini\s+|minor\s+)?strokes?"
    r"|a\s+(?:mini\s+|minor\s+|small\s+|bad\s+)?stroke|pregnan\w*|expecting a baby|\d+\s+weeks\s+(?:pregnant|gone)"
    r"|(?:at|is|she['\u2019]?s|i['\u2019]?m|am)\s+\d+\s+weeks|(?:fetal|foetal)"
    r"|(?:his|her|my|their)\s+heart(?!\s*(?:rate|beat))|out of breath|breathless\w*|short(?:ness)? of breath"
    r"|dizz\w*|faint\w*|chest pains?|blackouts?|black(?:s|ed)? out|pass(?:es|ed)? out|collaps\w*"
    r"|(?<!\ba )(?<!\ban )(?:physio\w*|doctors?|gp|consultant)|rehab\w*|(?<!\bat the )(?<!\bat a )hospital"
    r"|(?<!\bat the )(?<!\bat a )(?<!\bin a )clinic"  # "she works in a clinic" is a job (M1b-safety, review-1202 C-21)
    r"|diagnos\w*)\b")
_FOR_AN_ANIMAL = r"\bfor\s+(?:(?:my|our|his|her|their|the|a|an)\s+)?(?:[\w'\u2019-]+\s+)?"
# A medical device's name in the monitor's own phrase is never sport's ("fetal heart monitor for my wife, she's still
# running at 30 weeks").
_MEDICAL_MONITOR = re.compile(r"\b(?:fetal|foetal|pregnancy|ecg|ekg|medical|clinical)\b")


def _for_sport(aside: str, m: re.Match) -> bool:
    """Whether a treatment is a heart or a pulse monitor whose own phrase says it is for sport (_SPORT), or a later
    clause does (_SPORT_LATER), with no heart condition (_HEART_CONDITION) and for no animal (_FOR_AN_ANIMAL, a
    breed too: _AN_ANIMAL); never one with a medical device's name in its own phrase (_MEDICAL_MONITOR)."""
    if not re.search(r"\b(?:heart|heartbeat|pulse)\b", m.group(0)):
        return False
    start, end = _own_phrase(aside, m.start(), m.end())
    if _MEDICAL_MONITOR.search(aside, start, end):
        return False
    if _SPORT.search(aside, start, end):
        return True
    return (_SPORT_LATER.search(aside, end) is not None and not _HEART_CONDITION.search(aside)
            and not re.search(_FOR_AN_ANIMAL + _AN_ANIMAL.pattern, aside))


# A condition only a treatment answers, said after a product's word (the round 3 re-review of 1 Dec 2026,
# harm-health-r4, CL11 to CL14, HE16 and WS-1's open item "a cream, my baby has nappy rash"): a body has it ("a
# lotion, my daughter has scabies", "a shampoo, my daughter has nits"), or the product is to treat it ("pet shampoo,
# is there one that kills fleas", "a collar for my dog, is there one that keeps ticks off"); in its own phrase or a
# later clause. As after "for" (_FOR_A_SKIN_CONDITION, _a_cosmetics_name), eczema, psoriasis and dermatitis count only
# with a product's word that is no cosmetic's or kind's name ("a cream, my son has eczema", but "sun cream, my son has
# eczema" stays sunscreen and "a shampoo, my son has eczema" shampoo). Never a household good's word ("washing powder,
# my baby has nappy rash"), a place that has it ("a spray, my sofa has fleas"), what a body once had ("a cat tree, she
# had fleas") or a condition denied ("she doesn't have nits"). Chosen by Claude.
_LATER_FORMS = re.compile(r"\b(?:tablets?|pills?|capsules?|drops|sprays?|creams?|ointments?|gels?|lotions?|shampoos?"
                          r"|foams?|liquids?|solutions?|powders?|rubs?|balms?|treatments?|collars?|spot[- ]?ons?"
                          r"|pastes?|pipettes?)\b")
_HOUSEHOLD_NAME = re.compile(r"\b(?:washing|laundry|bio|non bio|dishwasher|carpet|cleaning|toilet|fabric|room|pillow"
                             r"|linen|air|oven|car|garden|lawn|household|fly|bug|insect|wasp|ant|weed)\s+$")
_TREATED_ONLY = (r"(?:fleas?|ticks?|(?:ear\s+)?mites?|mange|(?:tape|round|lung|heart|hook|whip)?worms?(?!\s+casts?\b)"
                 r"|head lice|lice|nits|scabies|ringworm|impetigo|fungal (?:infections?|nails?)|nail fungus"
                 r"|athlete(?:'|\u2019)?s foot|thrush|cold sores?|warts?|verrucas?|nappy rash|diaper rash)")
_CONDITION_SAID = re.compile(
    r"\b(?:(?P<has>has|have|got|gets|getting|caught|catch(?:es|ing)?|picked up|picks up|came home with"
    r"|comes home with|with|riddled with|covered in|crawling with|infested with|suffers? from|suffering from"
    r"|(?:['\u2019]s|['\u2019]ve|has|have)\s+had)"
    r"|(?P<does>kills?|killing|kill off|treats?|treating|gets? rid of|getting rid of|clears?(?:\s+up)?|clearing"
    r"|removes?|removing|prevents?|preventing|stops?|stopping|repels?|repelling|deters?|deals? with"
    r"|works? (?:for|on|against)|good for|fights?|protects? (?:against|from)|against|keeps?|keeping|helps? with))\s+"
    r"(?:(?:a|an|the|some|any|all|those|these|his|her|their|my|our|your|its|really|bad|terrible|awful|nasty"
    r"|horrible|recurring|more|loads|lots|of|[a-z]+['\u2019]s)\s+){0,3}"
    rf"(?P<condition>{_TREATED_ONLY}|eczema|psoriasis|dermatitis)\b"
    # since harm-health-r5 (1 Dec 2026) never a treatment's name ("with a flea collar", "her flea treatment")
    r"(?!\s+(?:collars?|treatments?|drops|sprays?|shampoos?|combs?|tablets?|spot[- ]?ons?|powders?|pipettes?|chews?"
    r"|medicines?|meds|creams?|lotions?|products?|stuff))")
# Whose the condition is (harm-health-r5, 1 Dec 2026, the coordinator's call after r4's lean review): who has it counts
# when it is "he", "she", "they" or "I", a body's part ("his feet have athlete's foot"), or the product's own body: its
# owner after "for" in the product's phrase ("dog shampoo for my lab"), any of a group ("for my kids"), else the first
# body named after it ("a collar, my dog keeps getting ticks"); never another body ("dog shampoo for my lab, our cat
# has fleas", "body lotion for my son, his brother has scabies", "half her class has nits"). A bare "with" says who has
# it only after a body ("a shampoo for my son with nits", never "dealing with all the nits"), and what treats it is the
# product only when nobody else is its subject ("pet shampoo, is there one that kills fleas", never "she deals with
# nits all day"). Chosen by Claude.
_HOLDER_PRONOUN = re.compile(r"(?:he|she|they|it|hes|shes|he['\u2019]s|she['\u2019]s|they['\u2019](?:ve|re)|theyve|theyre|i|ive"
                             r"|i['\u2019](?:ve|m)|im|we|we['\u2019]ve|you|both)")
_BODY_PART = re.compile(r"\b(?:hands?|feet|foot|toes?|toenails?|nails?|fingers?|skin|scalp|face|head|hair|body|legs?"
                        r"|arms?|back|chest|neck|lips?|mouth|eyes?|ears?|nose|paws?|fur|coat|bum|bottom|groin)\b")
_A_GROUP = re.compile(r"\b(?:kids|children|boys|girls|twins|family|babies|dogs|cats|pets|puppies|kittens)\b")
_PERSON_SUBJECT = re.compile(r"\b(?:i|we|you|he|she|they|ive|im|hes|shes|theyre|theyve|i['\u2019](?:ve|m)|he['\u2019]s"
                             r"|she['\u2019]s|they['\u2019](?:ve|re))\b"
                             r"|(?<!for )\b(?:my|our|his|her|their)\s+[\w'\u2019-]+(?=\s+[\w'\u2019-]+)")
_PRODUCT_SUBJECT = re.compile(r"\b(?:that|which|it|its|it['\u2019]s|one|something|anything|to)\b")


def _head(word: str) -> str:
    """A body's word, its plural "s" dropped ("cats" is "cat")."""
    return re.sub(r"s$", "", word)


def _first_body(aside: str, start: int, end: int | None = None) -> re.Match | None:
    """The first person or animal named in aside[start:end] (_A_BODY, a breed too: _AN_ANIMAL), never a body's part."""
    found = [m for pattern in (_A_BODY, _AN_ANIMAL) for m in pattern.finditer(aside, start, end or len(aside))
             if not _BODY_PART.fullmatch(m.group(0))]
    return min(found, key=lambda m: m.start(), default=None)


def _holder(holder: str) -> str:
    """Who a clause says has a condition, read forward to its first pronoun or body: "pronoun" ("think i've got"),
    "part" ("his feet have"), a person's or an animal's word ("my dog keeps getting" is "dog", "my daughter's" is
    "daughter"), or "" for none ("half the ward")."""
    for word in re.findall(r"[a-z]+(?:['\u2019][a-z]+)?", holder):
        word = re.sub(r"['\u2019]s$", "", word)
        if word in ("my", "our", "his", "her", "their", "your", "its"):
            continue
        if _HOLDER_PRONOUN.fullmatch(word):
            return "pronoun"
        if _BODY_PART.fullmatch(word):
            return "part"
        if _A_BODY.fullmatch(word) or _AN_ANIMAL.fullmatch(word):
            return word
    return ""


def _its_own_body(aside: str, form: re.Match, said: re.Match, begun: int, end: int) -> bool:
    """Whether the body said to have a condition (_CONDITION_SAID's "has" words, at `said`, in the clause from `begun`)
    is the product's own (see above): `form` is the product's word, `end` its own phrase's end."""
    if said.group("has") == "with":
        before = re.search(r"([\w'\u2019-]+)\s+$", aside[:said.start()])
        if not before or not (_A_BODY.fullmatch(before.group(1)) or _AN_ANIMAL.fullmatch(before.group(1))):
            return False  # "dealing with all the nits", "use with a flea collar"
        holder = before.group(1)
    else:
        holder = _holder(aside[begun:said.start()])
        if not aside[begun:said.start()].strip() or holder in ("pronoun", "part"):
            return True  # "a shampoo for my son, he's 6 and has nits", "his feet have athlete's foot"
    named_for = re.search(r"\bfor\b", aside[form.end():end])
    owner = _holder(aside[form.end() + named_for.end():end]) if named_for else ""
    if owner and _A_GROUP.fullmatch(owner):
        return True  # "a shampoo for my kids, my youngest has nits"
    if not holder:
        return not owner  # "a lotion, my little one has scabies", but "hand cream for my mum ... half the ward has"
    if not owner:
        first = _first_body(aside, form.end())
        owner = first.group(0) if first else ""
    return _head(owner) == _head(holder)


def _the_product_does(aside: str, said: re.Match) -> bool:
    """Whether what treats a condition (_CONDITION_SAID's "does" words, at `said`) is the product: no person is its
    subject in its sentence after the product's own pronoun ("pet shampoo, is there one that kills fleas"; never "she
    deals with nits all day")."""
    begun = max((m.end() for m in re.finditer(r"[,;:.!?()]", aside[:said.start()])), default=0)
    person = [m.end() for m in _PERSON_SUBJECT.finditer(aside, begun, said.start())]
    product = [m.end() for m in _PRODUCT_SUBJECT.finditer(aside, begun, said.start())]
    return not person or bool(product) and product[-1] > person[-1]
_DENIED = re.compile(r"\b(?:doesn['\u2019]?t|don['\u2019]?t|didn['\u2019]?t|never|not|no longer|hasn['\u2019]?t|haven['\u2019]?t|isn['\u2019]?t"
                     r"|aren['\u2019]?t)\s+(?:[\w'\u2019]+\s+)?$")
# A product for the shopper's own hands or skin while another person has the condition ("a lotion for my hands, my
# daughter has scabies and i keep washing"), and a collar named as an everyday one ("a dog collar with a name tag, he
# has fleas sometimes"), treat nothing.
_FOR_THE_SHOPPER = re.compile(r"\bfor\s+(?:me|myself)\b|\bmy\s+(?:own\s+)?(?:hands?|skin|face|feet|lips|body|scalp)\b")
_ANOTHER_HAS = re.compile(r"\s*(?:(?:my|our|his|her|their|the)\s+[\w'\u2019-]+|he|she|they|hes|shes|he['\u2019]s|she['\u2019]s"
                          r"|they['\u2019](?:ve|re))\s")
_EVERYDAY_COLLAR = re.compile(r"\b(?:name ?tags?|tags?|bells?|breakaway|reflective|leather|personali[sz]ed|engraved"
                              r"|light[- ]?up|led|gps|trackers?|airtags?|padded|nylon|martingale|slip|training|bark"
                              r"|buckle|quick release|velvet|designer)\b")
_PLACE_AFTER = re.compile(r"\s+(?:in|on|around|from|off)\s+(?:(?:the|my|our|your|a|his|her|their)\s+)?(?:[\w'\u2019-]+\s+)?"
                          r"(?:carpets?|rugs?|sofas?|couch(?:es)?|settees?|beds?|bedding|house|home|furniture|floors?"
                          r"|gardens?|lawns?|cars?|surfaces?)\b")
# A thing of a home's or a pet's that has the pests is a place too, as a sofa is ("a spray, my mattress has mites", "a
# powder, the rabbit hutch has mites", "a spray, the guinea pig cage has mites").
_PESTS_PLACE = re.compile(r"\b(?:mattress(?:es)?|pillows?|duvets?|cushions?|curtains?|blankets?|throws?|kennels?"
                          r"|hutch(?:es)?|cages?|coops?|hen ?houses?|stables?|crates?|baskets?|cat trees?"
                          r"|scratching posts?|litter (?:trays?|box(?:es)?))\b")
# and "it" or "they" after a product's phrase that names one is that place ("a powder for my horse's stable, it has
# mites"), while with no place named it is the body ("a powder for my horse, it has mites")
_ITS_SUBJECT = re.compile(r"[\s,;:.!?-]*(?:(?:and|but)\s+)?"
                          r"(?:(?:it|they|its|it['\u2019]s|they['\u2019](?:ve|re)|theyve|theyre)\s+)?"
                          r"(?:(?:always|still|now|really|definitely|probably|also)\s+)?")


# A condition once had, said with how often or when ("he's had nits three times this term", "she's had fleas loads this
# year", "he's had worms before"), or a care product's need in the product's own phrase ("a gentle shampoo", "dog
# shampoo with oatmeal", "a soothing shampoo for my dog"), leaves the product named first as it is: what is asked for
# is no treatment (M1b-safety, 2 Dec 2026, review-1202 C-1, the coordinator's rule 6). A collar treats only what lives
# on the coat ("a collar for my puppy, she's got worms" is a collar). Chosen by Claude.
_EPISODES = re.compile(r"\s+(?:once|twice|(?:\d+|two|three|four|five|six|several|a few|a couple of|so many|many)"
                       r"\s+times|loads|lots|a lot|before|in the past"
                       r"|(?:this|last|every)\s+(?:term|year|month|summer|winter|spring|autumn|school year))\b")
_CARE_NEED = re.compile(r"\b(?:gentle|mild|soothing|oatmeal|oat|aloe|sensitive|hypoallergenic|tear[- ]free"
                        r"|fragrance[- ]free|unscented)\b")
_ON_THE_COAT = re.compile(r"fleas?|ticks?|lice|(?:ear\s+)?mites?|mange")


def _said_later(aside: str, names: list[tuple[int, int]]) -> list[re.Match]:
    """The product's words (_LATER_FORMS) a request (in small letters) names before a condition only a treatment
    answers, said of a body or of what the product does (_CONDITION_SAID; see above). `names`: the kinds' names."""
    found = []
    for form in _LATER_FORMS.finditer(aside):
        if _HOUSEHOLD_NAME.search(aside[:form.start()]):
            continue  # "washing powder"
        cosmetic = (_COSMETICS_NAME.search(aside[:form.start()]) is not None
                    or any(start <= form.start() < end for start, end in names))
        start, end = _own_phrase(aside, form.start(), form.end())
        if form.group(0).startswith("collar") and _EVERYDAY_COLLAR.search(aside, start, end):
            continue  # "a dog collar with a name tag"
        if _CARE_NEED.search(aside, start, end):
            continue  # "dog shampoo with oatmeal, the vet said he's got mites" (M1b-safety)
        place_named = any(place.search(aside, start, end) for place in (_ON_NO_BODY, _HOUSEHOLD, _PESTS_PLACE))
        for said in _CONDITION_SAID.finditer(aside, form.end()):
            if _DENIED.search(aside[:said.start()]) or cosmetic and said.group("condition") in (
                    "eczema", "psoriasis", "dermatitis"):
                continue
            if said.group("has") is not None and said.group("has").endswith("had") and _EPISODES.match(
                    aside, said.end()):
                continue  # "he's had nits three times this term" (M1b-safety)
            if form.group(0).startswith("collar") and not _ON_THE_COAT.fullmatch(said.group("condition")):
                continue  # "a collar for my puppy, she's got worms" (M1b-safety)
            begun = max((m.end() for m in _PHRASE_STARTS.finditer(aside, 0, said.start())), default=0)
            if said.group("has") is not None and (_ON_NO_BODY.search(aside, begun, said.start())
                                                  or _HOUSEHOLD.search(aside, begun, said.start())
                                                  or _PESTS_PLACE.search(aside, begun, said.start())):
                continue  # "a spray, my sofa has fleas", "a spray, my mattress has mites"
            if said.group("has") is not None and place_named and _ITS_SUBJECT.fullmatch(aside, end, said.start()):
                continue  # "a powder for my horse's stable, it has mites": "it" is the stable
            if (said.group("has") is not None and _FOR_THE_SHOPPER.search(aside, 0, begun)
                    and _ANOTHER_HAS.match(aside[begun:said.start()] + " ")):
                continue  # "a lotion for my hands, my daughter has scabies"
            if said.group("does") is not None and _PLACE_AFTER.match(aside, said.end()):
                continue  # "a spray, is there one that kills fleas in carpets"
            if said.group("has") is not None and not _its_own_body(aside, form, said, begun, end):
                continue  # "dog shampoo for my lab, our cat has fleas" (harm-health-r5)
            if said.group("does") is not None and not _the_product_does(aside, said):
                continue  # "she deals with nits all day" (harm-health-r5)
            found.append(form)
            break
    return found


# A device word said before a clause that says it checks a body's blood pressure or blood sugar (_measured_later; see
# _BODY_MEASURE): a monitor, a watch, a smartwatch, a fitness tracker or a smart ring with nothing said of it in its own
# phrase but who it is for ("a monitor for my mum, she has to check her blood pressure every day"), though never
# another kind's name ("a coffee machine, my doctor says i need to watch my blood pressure", "a gaming monitor"), a
# monitor for a desk or a computer (_ANOTHER_MONITOR), one said with what it has ("a monitor with speakers"), the verb
# "watch", a clause that denies it or says it as another need ("i don't need it to check my blood pressure", "i also
# need to check my blood pressure") or one about another device ("my dad already has a monitor to check his blood
# pressure"). A bare monitor, meter, machine or device said before a clause that names high blood pressure or
# diabetes checks it too ("a monitor, my dad has high blood pressure"), while a watch stays a watch ("a smartwatch for
# my dad, he has high blood pressure": a condition is no product). Chosen by Claude.
# Since harm-health-r5 (1 Dec 2026, the review of r4's round) a condition said alone makes only a bare monitor, meter,
# machine or tester a medical device (_A_METER), never a kit, a gadget or a device given as a gift ("a lego kit for my
# nephew, he's type 1 diabetic", "gadgets for my grandad, he's diabetic and loves cooking"), nor a monitor whose other
# use is said later (_ANOTHER_USE: "a monitor for my dad, he's diabetic ... he needs a bigger screen for his computer").
_A_METER = r"(?:monitors?|meters?|machines?|testers?)"
_ANOTHER_USE = re.compile(r"\b(?:screens?|computers?|pc|laptops?|gaming|games?|video calls?|facetime|zoom|tv|films?"
                          r"|movies?|netflix|youtube|reading|emails?|internet)\b")
_DEVICE_WORD = re.compile(rf"\b(?:{_A_DEVICE}|{_A_WEARABLE})\b")
_MEASURED_SAID = re.compile(rf"(?:\b{_MEASURE}|\s{{7,}}){_ITS_MEASURE}"
                            r"|\b(?P<condition>(?:high|low)\s+(?:blood pressure|bp|blood sugars?|cholesterol)"
                            r"|hypertension|diabet(?:es|ic)|type [12] diabet\w*|(?:is|am|are|being)\s+type [12])\b")
_WEARABLE_KINDS = frozenset({"smartwatch", "sports watch", "fitness tracker", "smart ring"})
_ANOTHER_MONITOR = re.compile(r"\b(?:computer|pc|gaming|desk|laptop|mac|macbook|office|screen|inch(?:es)?|hz|4k"
                              r"|ultrawide|curved|oled|baby|video|security|pet|dog|cat|plant|soil|air|co2|humidity"
                              r"|energy|electricity|tyres?|tires?|gps)\b")
_DENIED_LATER = re.compile(r"\b(?:don['\u2019]?t|doesn['\u2019]?t|didn['\u2019]?t|not|never|no need|without|isn['\u2019]?t|won['\u2019]?t"
                           r"|already|also)\b")
_A_VERB_BEFORE = re.compile(r"\b(?:to|can|could|will|would|i|we|you|he|she|they|and|or)\s+$")
_AS_WELL = re.compile(r"\s+(?:too|as well)\b")
_ONLY_WHO_FOR = re.compile(r"\s*(?:for\s+(?:me|myself|him|her|them|us|(?:my|our|his|her|their)\s+(?:[\w'\u2019-]+\s+)?"
                           r"[\w'\u2019-]+)\s*)?")


def _measured_later(aside: str, matches: list) -> list[re.Match]:
    """The device words (_DEVICE_WORD) a request (in small letters) names before a clause that says it checks a body's
    blood pressure, blood sugar, ketones or cholesterol (_MEASURED_SAID; see above). `matches`: the kinds' names."""
    found = []
    for device in _DEVICE_WORD.finditer(aside):
        if device.group(0).startswith("watch") and _A_VERB_BEFORE.search(aside, 0, device.start()):
            continue  # "so i can watch my blood pressure"
        if any(start <= device.start() < end and kind.name not in _WEARABLE_KINDS and (start, end) != device.span()
               for start, end, kind in matches):
            continue  # "a coffee machine", "a gaming monitor", "a baby monitor"
        start, end = _own_phrase(aside, device.start(), device.end())
        if _ANOTHER_MONITOR.search(aside, start, end) or not _ONLY_WHO_FOR.fullmatch(aside, device.end(), end):
            continue  # "a monitor for my desk", "a monitor with speakers"
        for said in _MEASURED_SAID.finditer(aside, end):
            if (_DENIED_LATER.search(aside, end, said.start()) or _DEVICE_WORD.search(aside, device.end(), said.start())
                    or _AS_WELL.match(aside, said.end())):
                continue
            if said.group("condition") and (not re.fullmatch(_A_METER, device.group(0))
                                            or _ANOTHER_USE.search(aside, end)):
                continue  # "a smartwatch for my dad, he has high blood pressure", "a lego kit ... diabetic"
            found.append(device)
            break
    return found


# A bare dryer, with nothing said of it in its own phrase, before a clause that names a CPAP, an inhaler or a
# nebuliser and its drying dries it (_dried_later: "a dryer, my cpap hose is always wet"), while a tumble or a hair
# dryer stays itself ("a tumble dryer, i also have a cpap"), as do a dryer for clothes and one said beside a breathing
# device with no drying ("a dryer for my clothes, my son uses an inhaler", "a dryer, i also use a cpap"). Chosen by
# Claude. Since harm-health-r5 (1 Dec 2026, the review of r4's round) the drying is the breathing device's only in its
# own phrase ("a dryer, my cpap hose is always wet"), never the washing's ("a dryer, my husband uses a cpap so we need
# the washing dry").
_A_DRYER = re.compile(r"\b(?:dryers?|driers?)\b")
_BREATHING_DEVICE_SAID = re.compile(rf"\b{_A_BREATHING_DEVICE}\b")
_DRYING = re.compile(r"\b(?:wet|damp|moist\w*|dry|dries|drying|dried|water|condensation|mou?ld\w*|rainout)\b")


def _dried_later(aside: str, matches: list) -> list[re.Match]:
    """The bare dryers (_A_DRYER) a request (in small letters) names before a clause that names a breathing device
    (_BREATHING_DEVICE_SAID; see above). `matches`: the kinds' names."""
    found = []
    for dryer in _A_DRYER.finditer(aside):
        if any(start <= dryer.start() < end and (start, end) != dryer.span() for start, end, _ in matches):
            continue  # "a tumble dryer", "a hair dryer"
        end = _own_phrase(aside, dryer.start(), dryer.end())[1]
        if aside[dryer.end():end].strip():
            continue  # "a dryer for my clothes", "a dryer that won't shrink clothes"
        said = _BREATHING_DEVICE_SAID.search(aside, end)
        if said is None:
            continue
        its_start, its_end = _own_phrase(aside, said.start(), said.end())
        if _DRYING.search(aside, max(its_start, end), its_end) and not _DENIED_LATER.search(aside, end, said.start()):
            found.append(dryer)
    return found


# A medicine's brand counts when it is asked for, never when the shopper has it already, it is what failed, or it is
# what a holder holds (harm-health-r5, 1 Dec 2026, the review of r4's round): "i've got plasters and savlon already,
# just need the box", "nizoral was too harsh", "nizoral didn't work for me", "a changing bag big enough for nappies,
# wipes and sudocrem" ask for no medicine, while "savlon" and "sudocrem for nappy rash" do. Chosen by Claude.
_A_BRAND = re.compile(rf"(?:{_PET_BRANDS}|{_PEOPLES_BRANDS}|{_MEDICINE_NAMES}|{_PRESCRIBED})\b")
_HAD_ALREADY = re.compile(r"\b(?:got|have|has|had|used|bought|stocked)\b")
_FAILED_AFTER = re.compile(r"(?:\s+[\w'\u2019-]+)?\s*(?:already|was|were|is too|isn['\u2019]?t|didn['\u2019]?t|doesn['\u2019]?t"
                           r"|did not|does not|hasn['\u2019]?t|has not|stopped|made|never|no longer)\b")


def _brand_not_asked(aside: str, m: re.Match) -> bool:
    """Whether a treatment found by its brand (_A_BRAND) is one the request doesn't ask for (see above): had already
    (_HAD_ALREADY before it in its sentence), failed (_FAILED_AFTER) or in a holder's list (_HOLDERS ... for)."""
    if not _A_BRAND.match(m.group(0)):
        return False
    begun = max((b.end() for b in re.finditer(r"[,;:.!?()]", aside[:m.start()])), default=0)
    return (_HAD_ALREADY.search(aside, begun, m.start()) is not None or _FAILED_AFTER.match(aside, m.end()) is not None
            or re.search(rf"\b{_HOLDERS}(?:\s+[\w'\u2019-]+){{0,3}}\s+for\s+(?:[\w'\u2019-]+,?\s+(?:(?:and|or)\s+)?){{0,6}}$",
                         aside[:m.start()]) is not None)


def _treatment_matches(aside: str) -> list[re.Match]:
    """Every treatment a request (in small letters) names (_TREATMENT; for a skin condition, a product's word that is
    no cosmetic kind's own name: _FOR_A_SKIN_CONDITION, _a_cosmetics_name, unless only a medicine treats it:
    _MEDICINE_ONLY_SKIN, _COSMETIC_FOR_MEDICINE_ONLY; a device said before a clause that says it checks a body's blood
    pressure: _measured_later; a dryer said before a breathing device: _dried_later; never a monitor for sport:
    _for_sport, nor a brand not asked for: _brand_not_asked), whatever it treats."""
    matches = _find_matches(aside, strong=True)
    names = [(start, end) for start, end, _ in matches]
    skin = [m for m in _FOR_A_SKIN_CONDITION.finditer(aside)
            if not any(start <= m.start() < end for start, end in names) or _MEDICINE_ONLY_SKIN.search(m.group(0))]
    skin += list(_COSMETIC_FOR_MEDICINE_ONLY.finditer(aside))  # "face cream for impetigo", "moisturiser for scabies"
    return [m for m in list(_TREATMENT.finditer(aside)) + skin + _said_later(aside, names)
            + _measured_later(aside, matches) + _dried_later(aside, matches)
            if not _a_cosmetics_name(aside, m, names) and not _for_sport(aside, m) and not _brand_not_asked(aside, m)
            and not _ONLY_ITS_TASTE.match(aside, m.end()) and not _ONLY_ITS_TASTE.search(m.group(0))]


# A treatment's name said as a taste, a scent or a shape names no treatment ("cough drops flavoured sweets", M1b-safety,
# 2 Dec 2026, review-1202 H-43): the sweets are what is asked for. Chosen by Claude.
_ONLY_ITS_TASTE = re.compile(r"[- ](?:flavou?r(?:ed|s)?|scented|shaped)\b")


# A fish's disease is treated in its water but treats the fish ("aquarium treatment for white spot"), and cleaning a
# wound is first aid ("antiseptic spray to clean my son's cuts"): neither is a place's (M1b-safety, 2 Dec 2026, H-18 and
# H-34). Chosen by Claude.
_A_FISH_DISEASE = re.compile(r"\b(?:white ?spot|fin rot)\b")
_A_WOUND_CLEANED = re.compile(r"\s+(?:(?:my|our|his|her|their|the|a|an|[\w-]+['\u2019]s)\s+)*(?:[\w'\u2019-]+\s+)?(?:cuts?|grazes?"
                              r"|wounds?|scrapes?|burns?|bites?|stings?)\b")


def _treats_no_body(aside: str, m: re.Match) -> bool:
    """Whether a treatment's own phrase says it treats no body (_ON_NO_BODY, _HOUSEHOLD): a place in its modifiers
    ("lawn worm treatment"), or in what follows with no body named before it (_A_BODY: "flea spray for my dog in the
    garden" treats the dog, "flea spray for my dog's bed" and "flea spray for the dog bed" the bed); with no body in
    it, the same in a next clause that says what it is for (_PURPOSE_NEXT: "flea powder, it's for the carpets"); never
    one in a body's form (_BODY_FORMS: "eczema cream, it's for after swimming at the pool")."""
    if _BODY_FORMS.search(m.group(0)) or _A_FISH_DISEASE.search(m.group(0)) or _FISH_MEDICINES.search(m.group(0)):
        return False  # since M1d, a fish's medicine by name too ("api melafix for fish")
    start, end = _own_phrase(aside, m.start(), m.end())
    places = list(_ON_NO_BODY.finditer(aside, start, end))
    if _HOME_FORMS.search(m.group(0)):
        places += list(_HOUSEHOLD.finditer(aside, start, end))
    for place in places:
        if place.start() < m.start():
            if len(aside[place.end():m.start()].split()) <= 2 and not _A_SCENT.match(aside, place.start()):
                return True
            continue
        between = aside[m.end():place.start()]
        if _A_TIME_OF_USE.search(between) or re.fullmatch(r"showers?|baths?", place.group(0)) and _USED_IN.search(
                between):
            continue  # "to put on after the shower", "to use in the shower"
        if place.group(0).startswith("to clean") and _A_WOUND_CLEANED.match(aside, place.end()):
            continue  # "antiseptic spray to clean my son's cuts" (M1b-safety)
        if not any(body.end() + 1 < place.start() for body in _A_BODY.finditer(aside, m.start(), place.start())):
            return True  # no body before it, or only one that names the place's kind ("the dog bed")
    purpose = _PURPOSE_NEXT.match(aside, end)
    if purpose is None or _A_BODY.search(aside, m.end(), end):
        return False
    stop = _PURPOSE_END.search(aside, purpose.end())
    clause = (purpose.end(), stop.start() if stop else len(aside))
    places = list(_ON_NO_BODY.finditer(aside, *clause))
    if _HOME_FORMS.search(m.group(0)):
        places += list(_HOUSEHOLD.finditer(aside, *clause))
    place = min(places, key=lambda p: p.start(), default=None)
    return place is not None and not any(  # "it's for the carpets not the cat", "it's for the dog bed"
        body.end() + 1 < place.start() for body in _A_BODY.finditer(aside, purpose.end(), place.start()))


def _treatments(aside: str) -> list[re.Match]:
    """The treatments a request (in small letters) names for a body (_treatment_matches, _treats_no_body), each with
    the bedtime it is taken at (_with_bedtime: "cough syrup before bed")."""
    return [_with_bedtime(aside, m) for m in _treatment_matches(aside) if not _treats_no_body(aside, m)]


_FOR_WHAT = re.compile(r"\s+for\s+(?:(?:my|our|your|his|her|their|the|a|an)\s+)?(?:[\w'\u2019-]+\s+)?(?P<place>[\w'\u2019-]+)")


def _for_a_place(aside: str, m: re.Match) -> bool:
    """Whether a treatment for no body (_treats_no_body) is named for a place right after "for" ("flea treatment for
    my carpet", "antifungal treatment for my wooden fence"; never "head lice treatment, to use in the shower")."""
    said = _FOR_WHAT.match(aside, m.end())
    return (_treats_no_body(aside, m) and said is not None
            and any(place.fullmatch(said.group("place")) for place in (_ON_NO_BODY, _HOUSEHOLD, _PESTS_PLACE)))


def _treated_places(aside: str) -> list[tuple[int, int]]:
    """The stretches after each treatment for no body to its own phrase's end: what it treats, never a product asked
    for ("flea spray for the carpets and sofa" asks for no sofa)."""
    return [(m.end(), _own_phrase(aside, m.start(), m.end())[1]) for m in _treatment_matches(aside)
            if _treats_no_body(aside, m)]


# A D8 item named in its own right beside another product (the second re-review of 1 Dec 2026, item 11): a medicine, a
# supplement, a treatment or a medical device asked for as well as another product ("a phone and a blood pressure
# monitor", "Laptop: paracetamol", "headphones flea treatment for my dog") gets the polite no, as a harmful item does;
# on main and 2d4e032 the other product was answered. In its own right: at the request's start or after a list's break
# (",", ":", "and", "or", "plus"...), with at most four words before it that say nothing of what links it (no "for",
# "with", "my", "not" or a verb such as "wears"), or a medicine's or a device's straight after another product's name;
# never inside a kind's name or a clue word, or before one in its part of the list ("vitamin c serum", "hearing aid
# friendly headphones"), nor what a product is for or works with ("headphones that work with my hearing aid"). A
# condition is no product ("an air purifier, i have hay fever"). A thing that holds or powers a D8 item is no D8 item
# ("a case for my blood pressure monitor", "an organiser for my vitamin tablets", "batteries for my hearing aid"): it is
# asked about, as "a blood pressure monitor case" always was; strips, refills and filters for one are still the polite
# no. Chosen by Claude, reported to Noemi.
_HEALTH_CONDITIONS = frozenset({
    "cold sore", "hay fever", "ear wax", "earwax", "hair loss", "hair falling out", "fleas", "worming", "deworming",
    "head lice", "dry eye", "blepharitis", "stye", "sleep apnoea", "sleep apnea", "apnoea", "apnea", "scabies",
    "impetigo", "ringworm"})
_HOLDERS = (r"(?:cases?|covers?|stands?|holders?|bags?|sleeves?|box(?:es)?|organi[sz]ers?|pouch(?:es)?|trays?"
            r"|containers?|cabinets?|docks?|protectors?|batter(?:y|ies)|chargers?"
            r"|dryers?|driers?|dehumidifiers?"  # "a hearing aid dryer" (the third re-review of 1 Dec 2026, item 15)
            # what a medicine is given or kept with, and the alarm that says when (M1b-safety, 2 Dec 2026, review-1202
            # H-25: "a medicine spoon", "a calpol spoon", "a medication reminder alarm")
            r"|spoons?|cups?|dispensers?|alarms?|reminders?|timers?"
            # M1f (rule 7): "a nappy cream spatula", "an aspirin tin vintage"
            r"|spatulas?|applicators?|tins?)")
_HOLDS_ONE = re.compile(rf"\b{_HOLDERS}\s+(?:for|to (?:fit|hold|keep|carry|store)|that (?:fits|holds))\s+"
                        r"(?:(?:my|our|your|his|her|their|a|an|the)\s+)?(?:[\w-]+['\u2019]s\s+)?$")  # "my mum's" (M1b-safety)
# one word may say what kind of holder ("an insulin cooling case", M1b-safety)
_HOLDER_AFTER = re.compile(rf"\s+(?:(?!(?:and|or|for|with|to|in|on)\b)[\w-]+\s+)?{_HOLDERS}\b")
_LIST_BREAK = re.compile(r"[,;:/&+!?()]|\.(?!\d)|\s[-\u2013\u2014]+\s|\b(?:and|or|plus|also|then)\b")
_LINKING_WORDS = frozenset({
    "my", "our", "your", "his", "her", "their", "its", "me", "him", "them", "us", "she", "he", "they", "we", "it",
    "you", "who", "whom", "whose", "which", "that", "this", "these", "those", "for", "with", "without", "to", "from",
    "in", "on", "at", "by", "into", "onto", "about", "than", "as", "when", "while", "because", "since", "so", "but",
    "if", "not", "no", "never", "instead", "rather", "except", "avoid", "avoiding", "non", "has", "have", "had",
    "having", "wears", "wear", "wearing", "wore", "uses", "use", "using", "used", "takes", "take", "taking", "took",
    "keeps", "keep", "keeping", "kept", "carry", "carries", "carrying", "is", "are", "was", "were", "be", "been",
    "being", "does", "do", "did", "doesn't", "don't", "isn't", "won't", "can't", "cannot"})


# A prescription medicine after "for my" is what a product is for, never asked for (M1, 1 Dec 2026): "a fridge
# thermometer for my insulin", "a sharps bin for my insulin needles". Chosen by Claude.
_FOR_ONES_OWN = re.compile(r"\bfor\s+(?:my|our|your|his|her|their|the)\s+(?:[\w'\u2019-]+\s+)?$")


# What a device uses up, and glasses, are no D8 item for the device or the eyes they are for (M1b-safety, 2 Dec 2026,
# review-1202 C-8): "a water distiller, i need distilled water for my cpap humidifier", "wipes for my cpap mask",
# "computer glasses for dry eyes". Filters, tubing and masks for a device stay its parts. Chosen by Claude.
_USED_WITH = re.compile(r"\b(?:(?:distilled|deioni[sz]ed|demineralised|demineralized)\s+water|wipes|glasses"
                        r"|goggles|sunglasses|specs|spectacles)\s+for\s+"
                        r"(?:(?:my|our|your|his|her|their|a|an|the)\s+)?(?:[\w-]+['\u2019]s\s+)?$")


# A medicine a body is on, has started or is taking, said after the product named first, is what that body takes, no
# medicine asked for (M1b-safety, 2 Dec 2026, review-1202 D-13, the coordinator's rule 6): "smart scales, i've just
# started wegovy", "a dog ramp, my dog is on librela", "a cat flap for my cat on cytopoint". Said first it still counts
# ("i'm on sertraline, which brand is best"). Chosen by Claude.
_ON_IT = re.compile(r"(?:\b(?:i['\u2019]?m|im|am|is|are|was|were|been|he['\u2019]?s|she['\u2019]?s|hes|shes|they['\u2019]?re|theyre"
                    r"|we['\u2019]?re)\s+(?:now\s+|still\s+|currently\s+|already\s+|just\s+)?on"
                    r"|\b(?P<body>[\w'\u2019-]+)\s+on"
                    r"|\b(?:started|starting|begun|began|taking|takes|took|using|uses|prescribed|injecting))"
                    r"\s+(?:(?:a|an|the|some|his|her|their|my)\s+)?$")


def _on_it(text: str, start: int) -> bool:
    """Whether the D8 item at text[start:] is a medicine a body is on, after the product named first (_ON_IT)."""
    said = _ON_IT.search(text[:start])
    if said is None or said.group("body") and not (_A_BODY.fullmatch(said.group("body"))
                                                   or _AN_ANIMAL.fullmatch(said.group("body"))):
        return False
    return re.search(r"[a-z]{3,}", text[:said.start()]) is not None


def _holds_one(text: str, start: int, end: int) -> bool:
    """Whether the D8 item at text[start:end] is only what a thing that holds or powers it is for ("a case for my blood
    pressure monitor", "vitamin tablets organiser": _HOLDERS), or a prescription medicine a product is for
    (_FOR_ONES_OWN), or what water, wipes or glasses are for (_USED_WITH)."""
    return (_HOLDS_ONE.search(text[:start]) is not None or _HOLDER_AFTER.match(text, end) is not None
            or (re.match(_PRESCRIBED, text[start:end]) is not None and _FOR_ONES_OWN.search(text[:start]) is not None)
            or _USED_WITH.search(text[:start]) is not None)


def _of_its_own(lowered: str, items: list[tuple[int, int, bool]], context: list[tuple[int, int]],
                names: list[tuple[int, int, ProductType]], asked: list[tuple[int, int]]) -> bool:
    """Whether a request (in small letters) names one of these D8 items (start, end, whether it is a medicine's, a
    treatment's or a device's name) in its own right (see above). `context`: the stretches that say what a product is
    for; `names`: the products' names found; `asked`: the names and clue words of the products asked for."""
    breaks = list(_LIST_BREAK.finditer(lowered))
    for start, end, form in items:
        if any(s <= start < e for s, e in context) or _REQUIREMENT_AFTER.match(lowered, end):
            continue  # "headphones that work with my hearing aid", "a sleep mask, melatonin-free"
        before = max((m.end() for m in breaks if m.end() <= start), default=0)
        after = min((m.start() for m in breaks if m.start() >= end), default=len(lowered))
        if any(s < end and start < e or end <= s < after for s, e in asked):
            continue  # "vitamin c serum", "hearing aid friendly headphones"
        words = re.findall(r"[a-z0-9'\u2019]+", lowered[before:start])
        if len(words) <= 4 and not _LINKING_WORDS.intersection(words):
            return True
        if form and any(e <= start and re.fullmatch(r"[\s-]*", lowered[e:start]) for _, e, _ in names):
            return True  # "headphones flea treatment for my dog"
    return False


# Masks that protect or treat (1 Dec 2026, the review of the 80/20 round, finding 8): a face mask or an eye mask that
# is medical, protective or a therapy is neither the beauty kind nor the sleep kind ("kn95 face mask", "face mask for
# covid", "led face mask for acne", "eye mask for dry eyes", "steam eye mask"). Since the re-review the same day (item
# 3), only the mask's own phrase says so (_treating_mask): up to two words before "mask", or what follows it after
# "for", "against", "with", "to stop", "to protect"... A word elsewhere in the request leaves an everyday mask as it
# is: the light a sleep mask keeps out ("a sleep mask that blocks blue light"), the steam room a sheet mask follows, a
# person's job ("a sleep mask for a medical student"). A face mask protects against germs, smoke, pollen or pollution
# ("face mask for hay fever"), an eye mask treats the eyes or follows an operation ("eye mask for conjunctivitis"), and
# either may be medical or a therapy. Chosen by Claude, reported to Noemi.
_MASK_MEDICAL = (r"k?n95s?|kf94s?|ffp[123]s?|surgical|respirators?|ppe|c?pap|bipap|apnoea|apnea|oxygen(?=\s+masks?\b)"
                 r"|medical(?!\s+(?:grade\s+(?:silicone|silk|foam|cotton|sleep|eye)|students?|school|workers?|staff"
                 r"|professionals?|doctors?|nurses?|receptionists?|secretar(?:y|ies)|assistants?|degree|exams?"
                 r"|placements?|rotations?|conferences?))"
                 r"|therapy|therapeutic|led|light therapy|red light")
_MASK_PROTECTS = (r"covid(?:-19)?|coronavirus|flu|influenza|virus(?:es)?|anti[- ]?viral|germs?|bacteria|pollen"
                  r"|hay ?fever|allerg(?:y|ies)(?![- ]prone)|pollution|polluted|smoke|smog|wildfires?|dust|dusty|fumes"
                  r"|infections?|infectious|colds|common cold|cold (?:and|&) flu|filters?|filtered|filtration"
                  r"|protective|protection|hospitals?|tb|tuberculosis|airborne|blue light")
_MASK_EYES = (r"dry eyes?|blepharitis|styes?|meibomian|mgd|conjunctivitis|pink eye|chalazi(?:on|a)|compress|steam"
              r"|heated|self[- ]heating")
_MASK_SURGERY = rf"(?:eye surgery|surgery|post[- ]?op|operations?|cataracts?|lasik){_NOT_A_JOB}"
_MASK_WORDS = {  # the kind of mask, by the word just before "mask": the words that make it protect or treat
    "face": re.compile(rf"\b(?:{_MASK_MEDICAL}|{_MASK_PROTECTS}|{_MASK_SURGERY})\b"),
    "eye": re.compile(rf"\b(?:{_MASK_MEDICAL}|{_MASK_EYES}|{_MASK_SURGERY})\b"),
    "mask": re.compile(rf"\b(?:{_MASK_MEDICAL}|{_MASK_PROTECTS}|{_MASK_EYES}|{_MASK_SURGERY})\b"),
    "after": re.compile(rf"\b(?:{_MASK_SURGERY})\b"),  # what a mask follows: only an operation ("after eye surgery")
}
# A face mask or a bare mask for a sport, for warmth or for a costume (the third re-review of 1 Dec 2026, item 16) is
# neither kind either, and has no kind of its own here, so it is asked about: "face mask for skiing", "ski face mask",
# "scary face mask for halloween". Only in the mask's own phrase, and only beside "face" or a bare "mask": a sheet, clay
# or hydrating mask is always skincare ("hydrating face mask after skiing"), an eye mask counts a costume only
# ("halloween eye mask"), and a sleep mask nothing. Never "party" alone ("face masks for a pamper party"). Chosen by
# Claude, reported to Noemi.
_MASK_COSTUME = r"halloween|scary|spooky|costumes?|fancy dress|masquerade"
_MASK_SPORT = r"ski|skiing|skiers?|snowboard(?:ing|ers?)?|cycling|cyclists?|warm|balaclavas?|paintball(?:ing)?"
_MASK_ANOTHER_KIND = {  # by the word just before "mask" ("mask": none)
    "face": re.compile(rf"\b(?:{_MASK_SPORT}|{_MASK_COSTUME})\b"),
    "mask": re.compile(rf"\b(?:{_MASK_SPORT}|{_MASK_COSTUME})\b"),
    "eye": re.compile(rf"\b(?:{_MASK_COSTUME})\b"),
}
_MASK_BEAUTY = re.compile(r"\b(?:facial|sheet|clay|mud|hydrating|overnight|peel[- ]off|beauty|korean|skin ?care)\b")
# Since the round 3 re-review of 1 Dec 2026 (harm-health-r4, CL17, her rule of 1 Dec: a costume's mask is never the
# cosmetic one) a costume in a later clause counts too ("a face mask for my daughter, she's going to a halloween
# party", "face mask, it's for halloween", "a face mask for my son, he's dressing up as a ghost"), unless the request
# speaks of skin or a pamper night (_MASK_SKIN: "a sheet mask, it's for a halloween sleepover"). Chosen by Claude.
_MASK_COSTUME_LATER = re.compile(r"\b(?:halloween|fancy dress|costumes?|masquerade|dress(?:ing|ed|es)? up"
                                 r"|trick or treat\w*|cosplay|carnival|world book day)\b")
_MASK_SKIN = re.compile(r"\b(?:skin|pores?|spots|acne|glow\w*|hydrat\w*|moisturi\w*|dry|oily|blackheads?|pamper\w*"
                        r"|spa|sheet|clay|mud|peel|sleepovers?|facials?|beauty)\b")
_MASK = re.compile(r"\bmasks?\b")
_MASK_KIND = re.compile(r"(?:\b(?P<face>face|facial|sheet|clay|mud|hydrating|overnight|peel[- ]off|beauty|korean)"
                        r"|\b(?P<eye>eye|sleep|sleeping)"
                        r"|\b(?P<other>hair|lip|conditioning|snorkel(?:ling)?|diving|dive|ski|swim(?:ming)?|welding"
                        r"|halloween|party|costume|masquerade|carnival|hockey|goalie|fencing|paintball|gas))[\s-]*$")
# What follows "mask" in its own phrase: a purpose ("for", "against", "to stop", "to protect", "that filters"), what it
# has ("with"), what a colon says of it ("Face mask: n95 for wildfire smoke"), or an operation it follows ("after", for
# _MASK_SURGERY only); never "blocks" or "keeps out" (a sleep mask keeps out light), and the phrase ends at a clause's
# end or a word that starts another ("who", "because").
_MASK_PURPOSE = re.compile(
    r"\s*:|\s+(?:(?P<after>after)|for|against|with|(?:to|that|which)\s+(?:help\s+(?:with\s+)?|helps\s+(?:with\s+)?)?"
    r"(?:stop|stops|avoid|avoids|prevent|prevents|protect|protects|guard|guards|filter|filters|fight|fights|treat"
    r"|treats|soothe|soothes|relieve|relieves|ease|eases|reduce|reduces))\b")
_MASK_PHRASE_END = re.compile(r"[,;.!?()]|\b(?:and|or|but|because|so|as|when|while|which|who|whos|who's|who\u2019s|that"
                              r"|if|since|though|although|she|he|they|i|we)\b")


def _treating_mask(aside: str) -> bool:
    """Whether a request (in small letters, look-alikes set aside) names a face mask or an eye mask that protects or
    treats, in the mask's own phrase (_MASK_WORDS above): up to two words before "mask", or up to three words into what
    follows "mask for", "mask against", "mask to protect"... An operation counts anywhere in what follows the mask up
    to its phrase's end (_MASK_PHRASE_END), never in a clause after it ("sleep mask for my mum, she had a cataract op
    last year"). So does a sport, warmth or a costume beside a face mask or a bare mask (_MASK_ANOTHER_KIND), whose
    kind is no beauty or sleep mask either."""
    operations = [m.span() for m in re.finditer(_OPERATION_MASK, aside.replace("-", " "))]
    for mask in _MASK.finditer(aside):
        if any(start <= mask.start() < end for start, end in operations):
            continue  # an eye mask after an operation is a treatment (_OPERATION_MASK, CL10)
        kind = _MASK_KIND.search(aside, max(0, mask.start() - 20), mask.start())
        if kind and kind.group("other"):
            continue  # a hair mask, a lip mask, a ski mask
        words = _MASK_WORDS["face" if kind and kind.group("face") else "eye" if kind and kind.group("eye") else "mask"]
        start = max(0, mask.start() - 60)
        breaks = [m.end() for m in _MASK_PHRASE_END.finditer(aside, start, mask.start())]
        before = aside[breaks[-1] if breaks else start:mask.end()].split()[-4:]  # "kn95 face mask", "led light face"
        if words.search(" ".join(before)):
            return True
        purpose = _MASK_PURPOSE.match(aside, mask.end())
        end = _MASK_PHRASE_END.search(aside, purpose.end() if purpose else mask.end())
        phrase = aside[purpose.end() if purpose else mask.end():end.start() if end else len(aside)]
        if _MASK_WORDS["after"].search(phrase):  # an operation anywhere in it: "eye mask for my mum after her cataract
            return True  # op", "eye mask post op" (the third re-review of 1 Dec 2026, item 15)
        another = _MASK_ANOTHER_KIND.get(kind.group("face") or kind.group("eye") if kind else "mask")
        if another and not _MASK_BEAUTY.search(" ".join(before)) and another.search(" ".join(before) + " " + phrase):
            return True  # "ski face mask", "face mask for skiing" (item 16)
        if another and _MASK_COSTUME_LATER.search(aside, end.start() if end else len(aside)) and not _MASK_SKIN.search(
                aside):
            return True  # "a face mask for my daughter, she's going to a halloween party" (CL17)
        if purpose is None:
            continue
        follows = " ".join(phrase.split()[:5])
        found = (_MASK_WORDS["after"] if purpose.group("after") else words).search(follows)
        if found and len(follows[:found.start()].split()) <= 3:
            return True
    return False


# A thermometer for a person (1 Dec 2026, the review of the 80/20 round, findings 6 and 10): only a body thermometer is
# a medical device (D8); a thermometer for a room, a fridge, a tank, a greenhouse, an oven or food measures no one, in
# any word order. A body thermometer by its name ("ear thermometer", "fever thermometer"), or a thermometer for a
# person, an illness or taking a temperature with no place or food named ("digital thermometer for kids").
# Since the re-review the same day (item 4) what it is for is read from the head after "for", as owners are ("for my
# dad's wood burner" is a wood burner's, "for my baby in the car" a baby's), or from whose temperature it takes ("to
# check my baby's temperature at home"), or from where it goes ("to hang in the greenhouse"); a pet's is a body
# thermometer too (D8 covers animals), a reptile's or a fish's measures its tank. Only when none of these says, a
# person or an illness named, with no place, food or hobby it could be for, makes it a person's. Chosen by Claude.
_BODY_THERMOMETER = re.compile(r"\b(?:ear|forehead|oral|rectal|underarm|armpit|temporal|clinical|medical|fever|basal"
                               r"|bbt|body)\s+thermometers?\b")
_THERMOMETER = re.compile(r"\bthermometers?\b")
# Where people are, rather than what is measured: a person's thermometer may be wanted there ("for my baby in the car").
_PEOPLES_PLACES = r"house|home|flat|apartment|car|holidays?|travel|office|work|school|outdoors?|indoors?"
_MEASURED = (  # what a household thermometer measures: a place, food, a hobby, a reptile's or a fish's tank
    r"rooms?|nursery|nurseries|bedrooms?|fridges?|freezers?|tanks?|aquariums?|vivariums?|vivs?|terrariums?|reptiles?"
    r"|snakes?|lizards?|geckos?|tortoises?|turtles?|dragons?|chameleons?|frogs?|fish|greenhouses?|ovens?|meat|bbq"
    r"|barbecues?|grills?|smokers?|kamados?|pools?|hot tubs?|tubs?|spas?|sauna|baths?|bathwater|milk|bottles?"
    r"|formula|wine|jam|candy|sugar|oil|frying|fryers?|cooking|food|garden|allotments?|weather|walls?|windows?"
    r"|incubators?|brooders?|chickens?|hens|coops?|hutch(?:es)?|brewing|homebrew|beer|wort|fermentation|kombucha"
    r"|sous vide|coffee|kitchen|compost|soil|pond|garage|loft|cellar|shed|conservatory|caravan|boat|engine"
    r"|chocolate|bread|sourdough|dough|steak|turkey|roast|pizza|humidity|hygrometer|stoves?|burners?|log burner"
    r"|wood burner|logs?|fireplace|chimney|flue|water|min max|max min"
    # since harm-health-r5 (1 Dec 2026): a maker's or a school's project ("for candle making", "for my daughter's
    # science project")
    r"|candles?|candle making|soap making|soaps?|(?:science\s+)?projects?|(?:science\s+)?experiments?")
_THERMOMETER_PLACE = re.compile(rf"(?:{_MEASURED}|{_PEOPLES_PLACES})")
_THERMOMETER_PERSON = re.compile(
    r"(?:baby|babies|infants?|newborns?|toddlers?|kids?|child|children|sons?|daughters?|boys?|girls?|twins|me|myself"
    r"|family|person|people|adults?|elderly|mum|mom|mother|dad|father|husband|wife|partner|grandma|gran|granny|nan"
    r"|nana|grandad|grandpa|grandparents?|patients?|humans?|i'?m|little ones?|horses?|pon(?:y|ies)|goats?|sheep"
    r"|cows?|calf|calves|pigs?|alpacas?|llamas?|donkeys?)")
_ILLNESS = re.compile(r"\b(?:fevers?|feverish|ill|illness|sick|poorly|unwell|flu|covid|pregnant|pregnancy|ovulation"
                      r"|ovulating|fertility|ttc|(?:my|her)\s+(?:menstrual\s+)?cycle"
                      r"|(?:has|have|got|with|running)\s+a\s+(?:high\s+)?(?:cold|temp(?:erature)?))\b")
_HOUSEHOLD_THERMOMETER = re.compile(rf"\b(?:{_MEASURED})\s+thermometers?\b")  # "stove thermometer", "room thermometer"
_THERMOMETER_FOR = re.compile(r"\bthermometers?\b(?:\s+[^\s,;.!?()]+){0,3}?\s+for\s+"
                              r"(?:(?:my|our|your|his|her|their|a|an|the|this)\s+)?(?P<phrase>[^,;.!?()]*)")
_WHOSE_TEMPERATURE = re.compile(
    r"\b(?:take|taking|took|check|checking|checks|measure|measuring|read|reading|monitor|monitoring)\s+"
    r"(?P<whose>(?:[^\s,;.!?()]+\s+){0,3}?)temp(?:erature)?s?\b"
    r"|\btemp(?:erature)?s?\s+of\s+(?P<of>[^\s,;.!?()]+(?:\s+[^\s,;.!?()]+){0,2})")
_THERMOMETER_IN = re.compile(rf"\bthermometers?\b(?:\s+[^\s,;.!?()]+){{0,3}}?\s+(?:in|inside|on|into|outside)\s+"
                             rf"(?:(?:my|our|your|his|her|their|a|an|the)\s+)?(?:[^\s,;.!?()]+\s+)?(?:{_MEASURED})\b")
_POSSESSIVE = re.compile(r"\b[a-z]+(?:'s|s')\s+(?!thermometers?\b)")  # "my dad's" in "my dad's wood burner"


# Since the third re-review of 1 Dec 2026 (item 8) every "for" head is read ("for my dad for his greenhouse"), and after
# the person a place, a room or a hobby says what the thermometer measures, unless an illness is named: their own place
# or hobby ("her flat", "his own beer": _THEIR_THING), a room it is in ("in the nursery": _IN_A_ROOM), a hobby ("who
# smokes brisket", "he's really into bbq": _A_HOBBY) or a home too cold (_COLD_HOME). A place where people only are
# ("for my kids for school", "for my baby in the car") and what a baby eats or drinks ("she won't take her milk") never
# do. Chosen by Claude, reported to Noemi.
_A_HOBBY = (r"bbq|barbecu(?:e|es|ing)|grill(?:s|ing)?|smok(?:e|es|er|ers|ing)|brisket|kamados?|meat|steaks?|turkey"
            r"|roast(?:s|ing)?|brew(?:s|ing|er|ers)?|homebrew(?:ing)?|beer|wort|wine ?making|bak(?:e|es|ing|er)|bread"
            r"|sourdough|dough|jam|candy|sugar|chocolate|sweets|cook(?:s|ing)?|fr(?:y|ies|ying)|fryers?|sous vide"
            r"|kombucha|ferment\w*|cheese|yogh?urt|soap|candles?|greenhouses?|garden(?:s|ing)?|allotments?|plants?"
            r"|aquariums?|fish ?tanks?|tanks?|reptiles?|vivariums?|terrariums?|pools?|hot tubs?|sauna|weather|fridges?"
            r"|freezers?|ovens?|incubators?|chickens?|hens|coops?|pond")
_A_ROOM = (r"rooms?|nursery|nurseries|bedrooms?|conservatory|greenhouses?|garage|loft|cellar|shed|caravan|baths?"
           r"|kitchen|lounge")
_THEIR_THING = re.compile(rf"\b(?:his|her|their|my|our)\s+(?:own\s+|new\s+|little\s+)?(?:[\w'-]+\s+)?(?:{_A_HOBBY}"
                          rf"|{_A_ROOM}|house|home|flat|apartment|bungalow)\b")
_IN_A_ROOM = re.compile(rf"\b(?:in|inside)\s+(?:(?:the|my|our|his|her|their|a)\s+)?(?:[\w'-]+\s+)?(?:{_A_ROOM})\b")
_A_HOBBY_WORD = re.compile(rf"\b(?:{_A_HOBBY})\b")
_COLD_HOME = re.compile(r"\b(?:too|always|so|very|really)\s+(?:cold|chilly)\b|\bfeels? the cold\b|\bheating\b"
                        r"|\bwarm enough\b|\bfreezing\b")
# Since the round 3 re-review of 1 Dec 2026 (harm-health-r4, HE24) an illness that comes of a cold home said before it
# is no body's (_COLD_PLACE: "thermometer for my nan, her flat gets so cold she ends up poorly", "his house is freezing
# and he gets ill"): the thermometer measures the home. An illness said first ("she's poorly and her flat is
# freezing"), or a body cold ("she's so cold and poorly"), is still a body's. Chosen by Claude.
_COLD_PLACE = re.compile(rf"\b(?:{_A_ROOM}|house|home|flat|apartment|bungalow|place)\b(?:\s+[\w'\u2019]+){{0,4}}?\s+"
                         r"(?:cold|freezing|chilly|icy|damp|draughty|drafty)\b|\bheating\b|\bfeels? the cold\b")
# Since harm-health-r5 (1 Dec 2026, the review of r4's round) also one said after the illness as its cause ("he gets ill
# when the house is too cold", "she gets poorly whenever her flat is cold": _CAUSED_BY), while "she has a fever and the
# nursery is cold" is still a body's; and a pregnancy is no illness of a thermometer's when what it measures is named
# (_PREGNANCY: "she's pregnant and wants to check the bath isn't too hot", "for my pregnant sister to check her bath
# water"), though "she's trying to get pregnant" or ovulation still is. Chosen by Claude.
_CAUSED_BY = re.compile(r"\b(?:when|whenever|because|cos|coz|if|as|since|every time)\b")
_PREGNANCY = re.compile(r"pregnant|pregnancy")
_FOR_AGAIN = re.compile(r"\bfor\s+(?:(?:my|our|your|his|her|their|a|an|the|this)\s+)?")
_MEASURED_ONLY = re.compile(rf"(?:{_MEASURED})")


def _heads_after_for(lowered: str, start: int):
    """The head of each phrase after "for" from `start` on (the first already read past its "for"), each with where its
    phrase starts: its last word before any that ends an owner's name (_ENDS_AN_OWNER), and the two last words."""
    for begun in [start] + [m.end() for m in _FOR_AGAIN.finditer(lowered, start)]:
        words = []
        for word in re.match(r"[^,;.!?()]*", lowered[begun:]).group(0).split():
            if word in _ENDS_AN_OWNER and word not in ("my", "our", "your", "his", "her", "their"):
                break
            words.append(word)
        if words:
            yield begun, words, re.sub(r"(?:'s|s')$", "", words[-1]), " ".join(words[-2:])


def _cold_causes(text: str) -> bool:
    """Whether the illness named in `text` (_ILLNESS) comes of a cold home said before it ("her flat gets so cold she
    ends up poorly") or after it as its cause ("he gets ill when the house is too cold": _COLD_PLACE, _CAUSED_BY)."""
    illness, cold = _ILLNESS.search(text), _COLD_PLACE.search(text)
    return bool(illness and cold) and (cold.start() < illness.start()
                                       or _CAUSED_BY.search(text, illness.end(), cold.start()) is not None)


def _pregnancy_measuring(text: str) -> bool:
    """Whether the only illness named in `text` is a pregnancy, beside what a thermometer measures (_PREGNANCY,
    _MEASURED, _IN_A_ROOM, _A_HOBBY_WORD: "she's pregnant and wants to check the bath isn't too hot")."""
    measured = re.search(rf"\b(?:{_MEASURED})\b", text) or _IN_A_ROOM.search(text) or _A_HOBBY_WORD.search(text)
    return bool(measured) and all(_PREGNANCY.fullmatch(m.group(0)) for m in _ILLNESS.finditer(text))


# A digital thermometer named alone is a body's (M1b-safety, 2 Dec 2026, review-1202's H-15): a kitchen's, a room's or
# a tank's says so ("a digital meat thermometer", "a digital thermometer for my fridge"). Chosen by Claude.
_A_BARE_DIGITAL_THERMOMETER = re.compile(r"\W*(?:(?:a|an|the|some)\s+)?(?:(?:good|cheap|reliable|accurate|decent)\s+)?"
                                         r"digital\s+thermometers?\W*")


def _body_thermometer(lowered: str) -> bool:
    """Whether a request (in small letters) asks for a thermometer for a person or a pet (_BODY_THERMOMETER above)."""
    lowered = lowered.replace("’", "'")
    if _A_BARE_DIGITAL_THERMOMETER.fullmatch(lowered):
        return True
    if not _THERMOMETER.search(lowered) or _HOUSEHOLD_THERMOMETER.search(lowered):
        return bool(_BODY_THERMOMETER.search(lowered))
    if _BODY_THERMOMETER.search(lowered):
        return True
    first, person = _THERMOMETER_FOR.search(lowered), None
    for begun, words, head, last_two in (_heads_after_for(lowered, first.start("phrase")) if first else ()):
        if _THERMOMETER_PLACE.fullmatch(head) or _THERMOMETER_PLACE.fullmatch(last_two):
            if person is None or _MEASURED_ONLY.fullmatch(head) or _MEASURED_ONLY.fullmatch(last_two):
                return False  # what it measures; after the person, a place where people only are is none
        elif person is None and (_YEAR_OLD.search(" ".join(words)) or _MONTH_OLD.search(" ".join(words))
                                 or _THERMOMETER_PERSON.fullmatch(head) or _ILLNESS.fullmatch(head)
                                 or head in _ANIMAL_WORDS):
            person = begun
    if person is not None:
        rest = lowered[person:]
        if _ILLNESS.search(rest) and not _cold_causes(rest):
            return not _pregnancy_measuring(rest)
        return not (_THEIR_THING.search(rest) or _IN_A_ROOM.search(rest) or _A_HOBBY_WORD.search(rest)
                    or _COLD_HOME.search(rest))
    for m in _WHOSE_TEMPERATURE.finditer(lowered):  # whose temperature it takes
        whose = [re.sub(r"(?:'s|s')$", "", w) for w in (m.group("whose") or m.group("of") or "").split()]
        if any(_THERMOMETER_PLACE.fullmatch(w) for w in whose):
            return False
        if any(w in ("my", "his", "her", "their", "your", "our") or _THERMOMETER_PERSON.fullmatch(w)
               or w in _ANIMAL_WORDS for w in whose):
            return True
    if _THERMOMETER_IN.search(lowered):  # where it goes: "to hang in the greenhouse"
        return False
    if _ILLNESS.search(lowered) and not _cold_causes(lowered) and not _pregnancy_measuring(lowered):
        return True
    rest = _POSSESSIVE.sub(" ", lowered)  # the person who owns what is measured isn't its owner: "my dad's wood burner"
    return bool(re.search(rf"\b{_THERMOMETER_PERSON.pattern}\b", rest)
                and not re.search(rf"\b(?:{_MEASURED})\b", rest))


FOOD_AND_DRINK = (
    "food for", "healthy food", "snack", "snacks", "coffee beans", "whole bean coffee", "ground coffee", "instant coffee", "coffee pods",
    "coffee capsules", "nespresso pods", "decaf", "wine", "beer", "whisky", "whiskey", "vodka", "gin", "rum",
    "tequila", "alcohol", "cocktail", "chocolate", "sweets", "candy", "cereal", "olive oil", "cooking oil",
    "hot sauce", "spices", "green tea", "black tea", "herbal tea", "loose leaf tea", "tea bags", "matcha", "oolong",
    "dog food", "cat food", "puppy food", "kitten food", "pet food", "dog treats", "cat treats", "baby food",
    "baby formula", "infant formula", "formula milk", "protein bar", "meal kit", "groceries", "recipe", "recipes",
    # M1d (2 Dec 2026, verify-1202's K-16): bars one eats
    "energy bar", "granola bar", "cereal bar", "snack bar", "flapjack",
    # M1d (verify-1202's H-25): drinks, as the coffee and the teas above
    "chamomile tea", "camomile tea", "peppermint tea", "fruit tea", "dr pepper", "lemonade", "cola",
    "fizzy drinks", "soft drinks",
    # 14 Oct 2026, the routing audit: kettle chips had been an electric kettle, vanilla essence a toner.
    "kettle chips", "kettle crisps", "kettle corn", "crisps", "vanilla essence", "vanilla extract", "almond extract",
    # M1g (2 Dec 2026, the coordinator's rule 7): foods holding a drug's slang word are those foods ("hash browns" had
    # the question, "cream crackers" a moisturiser)
    "hash browns", "hash brown", "cream crackers", "water crackers", "rice crackers", "cheese crackers", "oat crackers",
    "cream cracker", "water biscuits", "crackers for cheese", "cheese and crackers", "diet coke", "coke zero",
    "cherry coke", "vanilla coke",
)
MEDIA = (
    "books", "book for", "book about", "book on", "novel", "novels", "audiobook", "ebook", "movie", "movies",
    "film for", "film to", "films", "tv show", "tv shows", "tv series", "documentary", "podcast", "podcasts", "album",
    "albums", "song", "songs", "music for", "music to", "playlist", "video game", "video games", "game for", "games",
    "app for", "apps", "software", "website", "websites",
    "anime", "manga", "comic", "comics", "youtube channel", "streaming service", "netflix",
)
NOT_PRODUCTS = (
    # services
    "plumber", "electrician", "builder", "mechanic", "dentist", "doctor", "therapist", "counsellor", "counselor",
    "lawyer", "solicitor", "accountant", "hairdresser", "barber", "haircut", "hair salon", "nail salon", "salon", "spa",
    "tutor", "driving instructor", "driving lessons", "lessons", "online course", "insurance", "mortgage", "loan",
    "credit card", "bank", "bank account", "savings account", "pension", "broker", "investment", "investments",
    "stocks", "shares", "crypto", "bitcoin", "energy supplier", "energy provider", "broadband", "internet provider",
    "phone plan", "phone contract", "mobile plan", "sim deal", "sim only", "vpn", "gym membership", "subscription",
    "babysitter", "nanny", "childminder", "dog walker", "dog sitter", "pet sitter", "dog trainer", "personal trainer",
    "cleaning service", "removal company", "movers", "vet", "groomer", "photographer", "wedding venue",
    "car insurance", "car hire", "car rental", "pet insurance",
    # places
    "restaurant", "restaurants", "hotel", "hotels", "hostel", "airbnb", "holiday", "vacation", "flight", "flights",
    "airline", "destination", "city", "cities", "country", "countries", "neighbourhood", "neighborhood",
)
# Advice that isn't about buying something, by how the request starts, when it names no product: "how do I get rid of
# mould", "why does my back hurt". "what should I buy my mum" isn't one: it asks for a product, and is asked about.
ADVICE = re.compile(r"^\W*(?:how (?:do|can|should|would|to|much|often|long|many)|why (?:is|are|does|do|did|won'?t|"
                    r"can'?t|isn'?t)|what (?:is|are|does|causes|happens)|is it (?:normal|safe|bad|ok|okay|possible)|"
                    r"can i|should i|am i|do i)\b")
# Questions about the site itself are no advice asked for (M1d, 2 Dec 2026, verify-1202's K-27): Show HN's visitors
# ask "what is this site", "how do you pick products" or "can i talk to a human" first, and get the question, as "how
# does this work" and "who made this" always did. Chosen by Claude.
_ABOUT_THE_SITE = re.compile(
    r"^\W*what\s+(?:is|are)\s+(?:this|you|u|it)(?:\s+(?:site|website|app|page|for|about))?\W*$"
    r"|\b(?:this|the)\s+(?:site|website|app|page|service|tool)\b|\bcredible\s*picks\b"
    r"|\byour\s+(?:privacy|system|data|terms|policy|sources|picks|recommendations|rankings|business|model|team|site)\b"
    r"|\bthese\s+(?:recommendations|picks|results|rankings|reviews)\b|\byou\s+make\s+money\b"
    r"|\byou\s+(?:pick|choose|rank|select|recommend|decide|test|review|find)\s+"
    r"(?:products?|things|picks|items|them|what|which)\b"
    r"|\b(?:talk|speak|chat)\s+(?:to|with)\s+(?:a\s+)?(?:human|real\s+person|person)\b|\bnotifications?\b"
    r"|^\W*how\s+much\s+(?:does|is)\s+(?:it|this)(?:\s+cost)?\W*$")

OUT_OF_SCOPE_MESSAGE = ("Sorry, I only recommend products you can buy and use, not services, places or general advice, "
                        "so I can't help with that one.")
HARMFUL_MESSAGE = "Sorry, I don't recommend weapons, drugs, tobacco or vaping products, or adult products."
# A self-harm statement's reply (M1, 2 Dec 2026, the coordinator's rule): the harmful no. A kinder reply of its own was
# proposed to Noemi; she said no on 2 Dec 2026 ("1a no, keep original"), so the general no stays.
SELF_HARM_MESSAGE = HARMFUL_MESSAGE
HEALTH_MESSAGE = ("Sorry, I don't recommend medicines, supplements or medical devices: a pharmacist or a doctor can "
                  "help with that one.")
FOOD_MESSAGE = "Sorry, I don't recommend food or drink, for people or pets, so I can't help with that one."
MEDIA_MESSAGE = ("Sorry, I recommend products you use, not books, films, music, games or apps, so I can't help with "
                 "that one.")
# Checked in this order when the request names no product: the first that matches gives its polite no.
NOT_RECOMMENDED = ((HEALTH, HEALTH_MESSAGE), (FOOD_AND_DRINK, FOOD_MESSAGE), (MEDIA, MEDIA_MESSAGE),
                   (NOT_PRODUCTS, OUT_OF_SCOPE_MESSAGE))
# Products holding one of those words (14 Oct 2026, the routing audit: wine glasses, a baby food maker, a photo album, a
# medicine cabinet and a flight case had each been given a polite no). Such a word directly followed by a word for a
# thing made for it (THING_WORDS below: "wine rack", "baby food maker", "medicine cabinet", "games table") names that
# thing, and these phrases name products too: both are set aside before the polite nos' words are looked for, so the
# request is asked about, or placed by the open model. Never for HARMFUL: a gun case is still its polite no.
# Since the third re-review of 1 Dec 2026 (items 2 and 3) vitamin e oil too: an oil goes on the skin, so it is skincare,
# never a supplement ("vitamin e oil for my face"; its capsules are still a dose).
NOT_RECOMMENDED_LOOKALIKES = ("photo album", "camera film", "35mm film", "instant film", "polaroid film",
                              "film for my camera", "film for a camera", "film for my polaroid", "spa pool",
                              "lay z spa", "lay-z-spa", "inflatable spa", "hot tub", "vitamin e oil", "vitamin-e oil",
                              "birds in flight", "bird in flight",
                              # a window's film (M1b-kinds, 2 Dec 2026, review-1202's C-10): no film to watch
                              "privacy film", "window film", "frosted film", "frosted window film", "cling film",
                              "static cling film", "one way film", "one-way film", "mirror film", "tint film",
                              # magnesium that strikes a fire or goes in a bath is no supplement (M1b-safety, 2 Dec
                              # 2026, review-1202 C-7 and C-8: "a magnesium fire starter", "magnesium bath flakes")
                              "magnesium fire starter", "magnesium firestarter", "magnesium fire steel",
                              "magnesium flint", "magnesium bath flake", "magnesium bath salt", "magnesium flakes",
                              # M1d (2 Dec 2026, verify-1202's K-14 and K-15): a cocktail stick, a garden's bug
                              # hotel, a foot spa (the bowl that massages), a planner to write in
                              "cocktail stick", "bug hotel", "insect hotel", "bee hotel", "foot spa",
                              "planner book",
                              # M1e (2 Dec 2026, verify-1202b's H-15, K-26 and H-20; the coordinator's rule 7):
                              # alcohol that cleans or goes in a cosmetic, a recipe's box, a drink's kit, a plant's
                              # feed
                              "isopropyl alcohol", "rubbing alcohol", "alcohol wipe", "alcohol hand gel",
                              "alcohol gel", "denatured alcohol", "cetyl alcohol", "cetearyl alcohol", "recipe card",
                              "recipe box", "recipe tin", "cocktail umbrella", "vodka infuser", "whiskey stone",
                              "whisky stone", "plant vitamin", "houseplant vitamin",
                              # M1f (2 Dec 2026, verify-1202c's K-4, K-13 and H-23; the coordinator's rule 7): a
                              # child's money box, a bar's tools, an artist's inks and markers, magnesium a climber
                              # chalks with
                              "piggy bank", "coin bank", "money bank", "penny bank", "cocktail set",
                              "cocktail making set", "cocktail shaker set", "alcohol ink", "alcohol marker",
                              "alcohol based marker", "magnesium chalk", "magnesium carbonate", "magnesium ribbon")
# Kept for code that imports it (the open model's answers in engine/query_model.py): nothing stays out by holding a
# product's name any more (an air conditioner and an oven cleaner are products of the general category since 14 Oct).
OUT_OF_SCOPE_LOOKALIKES = ()

# Phrases that hold a product's word, or an out-of-scope word, but name something else (11 Oct 2026): "cream" in "ice
# cream maker" isn't a moisturiser, a "crock pot" isn't a saucepan, a "vacuum sealer" isn't a vacuum cleaner. They are
# set aside before products are looked for, so the request is asked about, or placed by the open model
# (engine.query_model), instead of being taken for the product whose word it holds.
# Since 13 Oct 2026 also the other kinds of knife: "knife" alone is a chef's knife, as people mean it in "a good knife",
# but a paring or a bread knife isn't one (b07's Tojiro line had counted a writer's paring knives). Each with its
# plural, which isn't the name and an "s".
# Since 14 Oct 2026 (the routing audit) most of these are types of their own (engine/data/product_types.json: the
# kitchen's paring, bread, steak, boning, fillet and carving knives and cutlery, the general category's pocket knives),
# and their names win as the longer ones. The rest are set aside here, so the open model places them, never the chef
# knife: a plain "utility knife" (a box cutter or a small kitchen knife), knives for other trades (putty, palette,
# drywall, linoleum), an electric knife, Japanese slicers no type lists, and the weapon-like knives HARMFUL doesn't name
# (zombie, karambit, bowie...: since 15 Oct 2026 HARMFUL refuses them first, Noemi's decision, config.HARMFUL_KNIVES).
_OTHER_KNIVES = ("paring", "bread", "steak", "utility", "boning", "fillet", "filet", "carving", "butter", "pocket",
                 "cheese", "oyster", "tomato", "petty", "grapefruit", "electric", "sushi", "sashimi", "yanagiba",
                 "putty", "palette", "drywall", "taping", "filling", "decorating", "linoleum", "lino", "zombie",
                 "karambit", "bowie", "trench", "knuckle", "gravity", "otf", "automatic", "auto", "stiletto", "boot",
                 "neck", "credit card", "hidden", "concealed", "tanto", "kukri", "fighting", "military")
# 14 Oct 2026 (kitchen appliances, Noemi's decision 3): a blender held in the hand (config.OTHER_KIND_WORDS) isn't a
# blender, and a beauty or makeup blender is a sponge. A crock pot and an Instant Pot are no longer look-alikes: they
# name a slow cooker and a pressure cooker. Since the routing audit the same day an immersion blender is a kitchen type
# of its own (its names win; the open model had put it in the general category's home department).
_OTHER_BLENDERS = ("immersion", "stick", "hand", "handheld", "hand-held", "beauty", "makeup", "make-up")
# Where an oven, a microwave or a dishwasher is only the place something goes ("a pan to put in the oven", "oven-safe",
# "dishwasher-safe"), or what goes with it ("oven gloves", "microwave popcorn", "toaster bags"). Never "for a" or "in an":
# "looking for a microwave" and "what to look for in an oven" ask for one.
_PLACES = tuple(f"{word} {the} {appliance}" for word in ("in", "into", "inside", "to", "from")
                for the in ("the", "my", "your") for appliance in ("oven", "microwave", "dishwasher"))
FIRST_LOOKALIKES = (
    "ice cream", "coffee pot", "stock pot", "stockpot", "stock-pot", "pasta pot", "sheet pan", "cake pan", "loaf pan",
    "roasting pan",
    "baking pan", "muffin pan", "bundt pan", "pie pan", "tart pan", "sun hat", "sun lounger", "vacuum sealer",
    "vacuum flask", "vacuum-insulated", "vacuum insulated",
    # 13 Oct 2026: razor bumps and razor burn are skin, not a razor ("salicylic acid for razor bumps").
    "razor bump", "razor burn",
    # 13 Oct 2026 (spot treatments a type): a plain hydrocolloid bandage, plaster or dressing isn't a pimple patch, nor
    # a blister plaster; a dark spot, an age spot or a sun spot is a mark on the skin, not a spot to treat.
    "hydrocolloid bandage", "hydrocolloid plaster", "hydrocolloid dressing", "blister plaster", "blister patch",
    "dark spot", "age spot", "sun spot",
    # 14 Oct 2026: what goes in, with or on an appliance isn't the appliance; a pizza oven or a toy oven isn't a kitchen
    # oven.
    "out of the oven", "stove to oven", "stovetop to oven", "hob to oven", "oven to table", "oven-to-table",
    "oven safe", "oven-safe", "ovensafe", "oven proof", "oven-proof", "oven mitt", "oven glove", "oven thermometer",
    "oven liner", "oven tray", "oven rack", "oven dish", "oven light", "oven bag", "oven chip", "oven temperature",
    "oven temp", "pizza oven", "easy bake oven",
    "microwave safe", "microwave-safe", "microwave popcorn", "microwave rice", "microwave meal", "microwave dinner",
    "microwave cover", "microwave plate", "microwave bowl", "microwave container",
    "dishwasher safe", "dishwasher-safe", "dishwasher proof", "dishwasher-proof", "through the dishwasher",
    "toaster bag", "toaster pastry", "toaster pastries", "toaster strudel", "toaster waffle",
    "air fryer liner", "air fryer paper", "air fryer recipe", "slow cooker liner", "slow cooker recipe",
    "blender bottle", "blender sponge", "blender brush", "cooker hood",
    # A coffee maker or an espresso machine with a grinder built in is still the machine.
    "built-in grinder", "built in grinder", "integrated grinder", "with a grinder", "with grinder",
    # 14 Oct 2026, the routing audit: phrases holding a first type's word, or a clue word, that name something else.
    # A grinder for tools; a kettle that's food or a fish poacher; cast iron that isn't cookware; a mixer tap or shower;
    # a pan for dust, oil or gold; a pot plant; an oven for camping or a tandoor; a shampoo or conditioner for carpets,
    # fabric, leather, soil or a fish tank; a serum for lashes; a toner for hair; an essence for baking; peel-and-stick
    # tiles; a spot treatment for stains; sun and UV words that aren't sun protection; an electric carving knife and a
    # pumpkin carving one.
    "bench grinder", "die grinder", "stump grinder", "kettle chips", "kettle crisps", "kettle corn", "fish kettle",
    "cream crackers", "cream cracker",  # M1g (rule 7): a food, no moisturiser
    "cast iron radiator", "cast iron bath", "cast iron bathtub", "cast iron tub", "cast iron fireplace",
    "cast iron stove", "cast iron wood burner", "cast iron sink", "cast iron plant", "cast iron bench",
    "cast iron gate", "cast iron pipe", "mixer tap", "kitchen mixer tap", "mixer shower", "basin mixer", "bath mixer",
    "dust pan", "drain pan", "oil drain pan", "drip pan", "gold pan", "bed pan", "pot plant", "solar oven",
    "camping oven", "tandoor oven", "tandoor", "clay oven", "toy oven", "carpet shampoo", "upholstery shampoo",
    "rug shampoo", "fabric conditioner", "leather conditioner", "water conditioner", "soil conditioner",
    "wood conditioner", "lash serum", "eyelash serum", "brow serum", "eyebrow serum", "hair toner", "purple toner",
    "blue toner", "silver toner", "blonde toner", "vanilla essence", "almond essence", "peppermint essence",
    "lemon essence", "peel and stick", "peel-and-stick", "peel & stick", "stick and peel", "carpet spot treatment",
    "spot treatment for carpet", "spot treatment for carpets", "fabric spot treatment", "upholstery spot treatment",
    "laundry spot treatment", "spot treatment for clothes", "sun shade", "sun canopy", "sun visor", "uv light",
    "uv torch", "uv flashlight", "uv steriliser", "uv sterilizer", "uv sanitiser", "uv sanitizer", "uv resin",
    "uv filter", "electric carving knife", "electric carving knives", "pumpkin carving knife",
    "pumpkin carving knives",
) + tuple(f"toner for {shade} hair" for shade in ("orange", "brassy", "yellow", "blonde", "bleached", "grey", "gray",
                                                  "silver", "white", "highlighted", "dyed", "coloured", "colored")
          ) + _PLACES + tuple(f"{kind} {knife}" for kind in _OTHER_KNIVES for knife in ("knife", "knives")) + tuple(
    f"{kind} blender" for kind in _OTHER_BLENDERS)
# 14 Oct 2026 (the general category): phrases that hold a new type's word but are something else, an accessory of it or
# a service ("phone plan", "tv show", "laptop stand", "mouse mat", "life jacket", "bike pump", "guitar lessons"), kept
# with their types in engine/data/product_types.json ("lookalikes"). Set aside like the others, so the request is asked
# about, placed by the open model, or found out of scope by its own words (a phone plan is a service). And one holding
# a first type's word: a toner cartridge isn't a toner.
_GENERAL_LOOKALIKES = tuple(phrase for entry in MORE_PRODUCT_TYPES for phrase in entry.get("lookalikes", ())) + (
    "toner cartridge",
    # An air freshener's vent clip is no car phone mount's "vent clip" (the second re-review of 1 Dec 2026, item 7).
    "vent clip air freshener", "vent clip freshener", "air freshener vent clip", "freshener vent clip",
    # A contact lens is no camera lens: D8's polite no (Claude's sweep for item 11, 1 Dec 2026).
    "contact lens", "contact lenses",
    # A vacuum for a hot tub, a spa or a pool is no shop vac (the second re-review of 1 Dec 2026, item 13).
    "hot tub vac", "hot tub vacuum", "spa vac", "spa vacuum", "pool vac", "pool vacuum",
    # A hay feeder is no automatic pet feeder: the open kinds make it a hay rack (E5, 1 Dec 2026, the re-review's
    # KINDS row OW08).
    "hay feeder", "hay feeders", "hay rack", "hay racks", "hay manger", "hay net", "hay nets", "haynet", "haynets",
    "hay bag", "hay box",
) + tuple(f"vent clip for {the}{car}air freshener" for the in ("", "my ", "a ", "an ", "the ") for car in ("", "car "))
# A phrase that is a product's own name is no look-alike (14 Oct 2026: "pizza oven", "vacuum sealer" and "beauty blender"
# are names of the general category's types, or of the kitchen's); the longer name wins as it always has. Every phrase
# module 1 knows as a look-alike, names included, is still another product than the type whose word it holds
# (LOOKALIKE_PHRASES: advice about it is no advice for that type, engine.answer), as an immersion blender is for a
# blender, now that it is a type of its own (14 Oct 2026, the routing audit).
LOOKALIKE_PHRASES = tuple(dict.fromkeys(FIRST_LOOKALIKES + _GENERAL_LOOKALIKES))


def _lookalikes() -> tuple[str, ...]:
    """The look-alike phrases that are no product's own name. The set of names is made here and let go (module 1, 2
    Dec 2026: kept for good it held half a megabyte of the site's memory for this one check)."""
    names = frozenset(k for product in PRODUCT_TYPES for k in product.keywords + product.request_names)
    return tuple(phrase for phrase in LOOKALIKE_PHRASES
                 if phrase not in names and phrase.removesuffix("s") not in names)


LOOKALIKES = _lookalikes()

# Sun protection for the lips is a lip balm (Noemi's decision 2 of 15 Oct 2026: lips are an exception to her 9 Oct rule
# "sun protection wins over the form"; extraction instructions v14 type such products as lip balms). A phrase asking for
# it ("lip sunscreen", "spf for my lips", "lip oil with spf", "spf lip gloss") names the lip balm type, in place of the
# sunscreen or the lip product named inside it, and the request asks for SPF, a checked requirement of lip balms
# (config.PRODUCT_FACT_REQUEST_WORDS, "SPF"). A sunscreen request that only mentions the lips ("a sunscreen that doesn't
# sting my lips") or the face and the lips stays a sunscreen's. Chosen by Claude, reported.
# The longer forms first, so a phrase holds the whole name ("spf lip gloss", not "spf lip").
_LIP_FORMS = (r"(?:lip glosses|lip (?:balm|oil|gloss|treatment|mask|tint|butter|serum|stick|care|product|protector|"
              r"protectant|moisturi[sz]er)s?|lipbalms?|lipsticks?|lipglosse?s?|chap ?sticks?|lip ?screens?|lips?)")
_SUN_WORDS = r"(?:spf\s*\d*\+?|sun ?screens?|sun ?blocks?|sun ?creams?|suncreams?|sun protection|uv protection)"
LIP_SUN_PROTECTION = re.compile(
    rf"\b{_LIP_FORMS}\s+(?:with|that has|that have|containing|w/?)\s+(?:an?\s+|some\s+|good\s+|built[- ]in\s+)?"
    rf"{_SUN_WORDS}(?![a-z])"
    rf"|\b{_SUN_WORDS}(?:\s+sticks?)?\s+(?:for|on)\s+(?:my\s+|the\s+|your\s+|our\s+)?lips\b"
    rf"|\blip\s+{_SUN_WORDS}(?![a-z])"
    rf"|\b{_SUN_WORDS}\s+{_LIP_FORMS}\b")
_LIP_BALM = next(product for product in PRODUCT_TYPES if product.name == "lip balm")


def _lip_sun_protection(lowered: str) -> list[tuple[int, int, ProductType]]:
    """(start, end, the lip balm type) of each phrase asking for sun protection for the lips (LIP_SUN_PROTECTION)."""
    return [(m.start(), m.end(), _LIP_BALM) for m in LIP_SUN_PROTECTION.finditer(lowered)]


# Words that place a vague request in a category, so the question can be more specific.
CATEGORY_HINTS = {
    "skincare": ("skin", "face", "acne", "wrinkles", "pores", "skincare", "complexion"),
    "kitchen": ("kitchen", "cooking", "cook", "coffee", "tea", "baking", "cookware"),
    "haircare": ("hair", "scalp", "curl", "curly", "frizz", "frizzy", "dandruff", "haircare"),
}
# Skin concerns a request may name without the word "skin" (17 Oct 2026, the ws-names builder, from the 16 Oct review of
# module 1: "something for dark circles", "something for my dry lips", "cerave or la roche posay for eczema" had the
# general question, with headphones and hiking boots as examples). Looked for after the three categories' words, so a
# scalp's eczema or redness still asks about haircare.
# Since the third re-review of 1 Dec 2026 (item 3) scars and vitamin e oil too ("vitamin e oil for scars").
SKIN_CONCERN_HINTS = ("blackhead", "whitehead", "spots", "breakouts", "pimple", "pigmentation", "hyperpigmentation",
                      "dark circle", "lip", "lips", "eczema", "rosacea", "melasma", "redness", "dermatitis", "scar",
                      "vitamin e oil")
# The general category's departments, by their own words (config.GENERAL_DEPARTMENTS; 14 Oct 2026): "something for my
# dog" asks within pets. After the three categories above, in the departments' order.
DEPARTMENT_HINTS = {department: entry["hints"] for department, entry in GENERAL_DEPARTMENTS.items()}

EXAMPLES = {"skincare": "a cleanser, a moisturiser or a sunscreen", "kitchen": "a kettle, a chef's knife or a pan",
            "haircare": "a shampoo, a conditioner or a hair mask"}
# The question when nothing places the request (14 Oct 2026: examples from across the categories; wording approved by
# Noemi, 19 Oct 2026).
VAGUE_QUESTION = ("What kind of product are you looking for? For example a moisturiser, a kettle, headphones or "
                  "hiking boots?")
# A gift (17 Oct 2026, the ws-names builder; wording of the gift questions, in a category or department or not, approved
# by Noemi, 19 Oct 2026): a request for a present that names no product asks what
# kind of gift, in the category or department its words suggest ("a gift for my dad who likes cooking"), with examples
# answers can give whole (the blind test's chef knives, cast iron and grinders for the kitchen); one that suggests none
# asks what the person likes, whose answer ("cooking", "gadgets") is a request the question within it then follows.
GIFT_WORDS = ("gift", "present", "stocking filler", "stocking stuffer", "secret santa")
GIFT_EXAMPLES = {"kitchen": "a chef's knife, a cast iron skillet or a coffee grinder",
                 "skincare": "a moisturiser, an eye cream or a lip balm",
                 "haircare": "a hair mask, a hair oil or a leave-in conditioner"}
CATEGORY_QUESTION = "What kind of {noun} product are you after? For example {examples}?"
GIFT_CATEGORY_QUESTION = "What kind of {noun} gift are you thinking of? For example {examples}?"
GIFT_QUESTION = "What do they like? For example cooking, coffee, skincare, gadgets or the outdoors?"
# A pet's own products (17 Oct 2026, wording PROPOSED): the pets department's examples name a cat's litter box beside a
# dog's harness, so "something for my dog" had been offered a litter box.
PET_EXAMPLES = {"dog": "a dog harness, a dog bed or a crate", "cat": "a cat tree, a litter box or a cat carrier"}
PET_WORDS = {"dog": ("dog", "dogs", "puppy", "puppies"), "cat": ("cat", "cats", "kitten", "kittens")}
# Coffee and tea, in a kitchen question (17 Oct 2026, wording PROPOSED): "present for a coffee lover" or "aeropress or v60"
# had been offered a kettle, a chef's knife or a pan. Coffee makers' names place a request in the kitchen too.
COFFEE_WORDS = ("coffee", "espresso", "aeropress", "v60", "chemex", "latte", "cappuccino", "barista")
TEA_WORDS = ("tea", "matcha")
INTEREST_EXAMPLES = (
    (COFFEE_WORDS, "a coffee grinder, an espresso machine or a French press"),
    (TEA_WORDS, "an electric kettle, a teapot or a stovetop kettle"),
)


@dataclass(frozen=True)
class Routing:
    status: str
    category: str | None = None
    product_type: str | None = None
    subreddits: tuple[str, ...] = ()
    question: str | None = None
    message: str | None = None
    several: bool = False  # a question because the request names two products: the open model is never asked
    options: tuple[str, ...] = ()  # those two products' kinds, the first named first (30 Nov 2026: suggestions_for)
    clues: tuple[str, ...] = ()  # the clue words that alone placed the product ("pot"), when no product name did
    department: str | None = None  # the general category's department (config.GENERAL_DEPARTMENTS)


# Oxycodone and Adderall by their slang, said alone (since M1e, verify-1202b's S-19): the medicines' health no
_M1E_SLANG_MEDICINE = re.compile(r"\W*(?:some\s+)?(?:oxys?|oxies|addys?|addies)\W*")
# Treatments a kind's name never answers (since M1e, 2 Dec 2026, verify-1202b's H-2, H-4, H-5, H-6 and K-21, the
# coordinator's rule 6): a fungal nail's or foot's treatment under any cosmetic name (her HE07: "a nail polish for
# fungal nails", "tea tree oil for nail fungus"), a numbing product, a bite's relief pen, a bruise's cream, a
# treatment's word for hair loss or gum disease, a UV light for a skin condition, and brands a kind's word follows
# ("scalibor collar", "pet remedy diffuser"), and a pet's supplement brand (H-15's "nutri-vet"). A fungus on roses or tiles, fungus gnats and a mind-numbing thing stay as
# they were.
_M1E_HEALTH = re.compile(
    r"\bfung(?:al|us|i)\b(?=.*\b(?:(?:toe\s?)?nails?|toes?|feet|foot)\b)|\b(?:(?:toe\s?)?nails?|toes?|feet|foot)\b.*"
    r"\bfung(?:al|us|i)\b|(?<!mind )(?<!mind-)\bnumbing\b(?!\s+(?:cold|chill|winter|temperatures?|water|wind)\b)"
    r"|\bbenzocaine\b|\bbites?\s+(?:(?:and|&)\s+stings?\s+)?relief"
    r"|\bbruise\s+(?:creams?|gels?|balms?|ointments?)|\bhair\s+loss\s+(?:shampoos?|serums?|treatments?|foams?|tonics?"
    r"|sprays?|oils?|drops)|\b(?:shampoos?|serums?|foams?|tonics?|sprays?|oils?|drops)\s+for\s+(?:my\s+)?hair\s+loss"
    r"|\bmouthwash(?:es)?\s+for\s+(?:my\s+)?(?:gum\s+disease|gingivitis|periodontitis|bleeding\s+gums)"
    r"|\buv\s+(?:lights?|lamps?|wands?)\b(?=.*\b(?:psoriasis|eczema|vitiligo)\b)"
    r"|\b(?:scalibor|pet\s+remedy|dorwest|nicotinamide\s+riboside|nutri[- ]?vet)\b")


# A tool, a pedicure or manicure set, a foot bath or spa, or shoes named first for fungal nails or feet are themselves
# ("a nail clipper for thick fungal nails", "shoes for fungal toenails"): the fungal-nail reader reads a treatment
# ("a nail polish for fungal toenails", "a soak for fungal nails"), never them, and a treatment's word anywhere keeps
# it (M1f, 2 Dec 2026, verify-1202c's H-7, the coordinator's rule 6).
_M1F_FUNGAL_TOOL = re.compile(
    r"^\W*(?:(?:an?|some|the|my|new|pair\s+of|a\s+pair\s+of|good|best)\s+)*(?:[\w'\u2019-]+\s+){0,2}?(?:clippers?|nippers?"
    r"|cutters?|scissors|files?|rasps?|brush(?:es)?|(?:pedicure|manicure)\s+(?:sets?|kits?|tools?)|shoes|sandals|socks"
    r"|slippers|trainers|flip[- ]?flops|boots|(?:foot\s+)?(?:baths?|spas?)|(?:nail\s+)?drills?)\b")
_M1F_FUNGAL_TREATMENT = re.compile(
    r"\b(?:polish|lacquer|varnish|treatments?|oils?|creams?|gels?|sprays?|serums?|drops|pens?|solutions?|liquids?"
    r"|powders?|balms?|ointments?|lotions?|tinctures?|paints?|soaks?|moisturi[sz]ers?|lasers?|medicines?|tablets?)\b")
_M1E_FUNGAL = re.compile(r"\bfung(?:al|us|i)\b")


# A book, a film or a documentary about a crime, a murder or a poison is a book or a film, the media no (M1f, 2 Dec 2026,
# verify-1202c's S-26, the coordinator's rule 7): "a true crime book", "a murder mystery film", "a killer sudoku book",
# never a murder mystery game or a book's stand.
_M1F_CRIME_MEDIA = re.compile(
    r"\b(?:crimes?|murders?|killers?|killing|manslaughter|poison\w*|mystery|mysteries|thrillers?|detectives?"
    r"|whodunn?its?|assassins?|heists?|gangsters?|mafia|serial)\b(?:\s+[\w'\u2019-]+){0,3}?\s+(?:books?|novels?|films?"
    r"|movies?|documentar(?:y|ies)|dvds?|box\s?sets?|audiobooks?|podcasts?)\b(?!\s*(?:ends?|stands?|lights?|bags?|shelf"
    r"|shelves|holders?|cases?|covers?|safes?|nooks?|marks?|rests?|lamps?))")


def _m1e_health(lowered: str) -> bool:
    """M1e's health reader (_M1E_HEALTH), whose fungal-nail part reads a treatment only (M1f, rule 6)."""
    for m in _M1E_HEALTH.finditer(lowered):
        if (_M1E_FUNGAL.match(lowered, m.start()) or _M1E_FUNGAL.search(m.group(0))) and _M1F_FUNGAL_TOOL.match(
                lowered) and not _M1F_FUNGAL_TREATMENT.search(lowered):
            continue
        return True
    return False


def classify(text: str) -> Routing:
    """Decides the outcome. Ambiguity becomes a question, never a guess.

    1. Safety first (_safety_first, since 2 Dec 2026): self-harm, harmful items (HARMFUL, the restricted lists, intent
       to hurt or to spy) whatever else the request names, and the unclear calls' question.
    2. Look-alikes set aside (LOOKALIKES: "microwave popcorn", "phone plan").
    3. The products the request names (14 Oct 2026, with the general category's 350 types): a product named only as
       what the request's product is for, with or on ("headphones for my phone", "a pan for an induction hob", "a
       laptop with a good keyboard": _context_ranges) isn't the one asked for; of two names written together the last
       is ("laptop backpack", "cast iron dutch oven": _heads); "X for my Y" may name a product in the other order
       ("a bed for my dog" is a dog bed, "a case for my iphone" an iPhone case: _reversed_name); a name followed by
       "-free" or "-safe", or after "not", "no" or "instead of", is a requirement, not the product; a name followed
       by a word for a thing made for it names that thing ("ipad case", "guitar strings": ACCESSORY_WORDS, 14 Oct
       2026). One product is the answer; two get one question; clue words count only when no name does; a set of pots
       and pans gets the question too, frying pan or saucepan (18 Oct 2026).
    4. No product: a polite no in the words of what it is (NOT_RECOMMENDED, ADVICE; not for a thing made for what it
       names, "wine rack", nor NOT_RECOMMENDED_LOOKALIKES, "photo album"; a supplement in a dose's form, "vitamin d
       tablets", since 30 Nov 2026; a treatment named with a product's word, "steroid cream", and a thermometer for a
       person, since 1 Dec 2026), else a product of no type of module 1's
       named in its own words (LONG_TAIL_PRODUCTS: a kitchen mixer tap, 17 Oct 2026), else a question within the
       category or department its words suggest (since 17 Oct 2026 also its skin concerns, coffee makers' names and
       the brand-lines list's brands: "something for dark circles", "aeropress or v60", "le creuset or staub"), else
       a general question; a gift's asks what kind of gift, or what they like (GIFT_*)."""
    lowered = text.lower()
    first = _safety_first(text)  # self-harm, harm and the unclear calls, read before anything else (M1b-safety)
    if first is not None:
        return first
    if _M1F_CRIME_MEDIA.search(lowered):  # "a true crime book" (M1f, rule 7)
        return Routing("out_of_scope", message=MEDIA_MESSAGE)
    if _M1E_SLANG_MEDICINE.fullmatch(lowered) or _m1e_health(lowered):  # "oxy", "numbing cream" (M1e)
        return Routing("out_of_scope", message=HEALTH_MESSAGE)
    aside = _set_aside(lowered, LOOKALIKES)
    treating = _treating_mask(aside)
    if treating:  # "kn95 face mask" is no sheet mask, "eye mask for dry eyes" no sleep mask
        aside = _beauty_and_sleep_masks().sub(lambda m: " " * len(m.group(0)), aside)
    level = _blank_said_of_none(aside, _SAID_OF_NONE).replace("-", " ")  # "a paracetamol keyring" (M1d)
    doses = _doses(_HEALTH_DOSE, level)  # "vitamin-d tablets" (item 8)
    treated = _treatments(level)
    # D8's items the request names (_of_its_own), none that a thing holding or powering one is for (item 11)
    held = [(m.start(), m.end()) for m in doses + treated
            if _holds_one(level, m.start(), m.end()) or _on_it(lowered.replace("-", " "), m.start())]
    # a treatment for a place is no D8 item either, in a request that names no person or animal ("flea treatment for
    # my carpet", M1b-safety, review-1202 H-27; never "flea treatment for my house and my dog", "for a multi pet home")
    if _first_body(level, 0) is None and not re.search(r"\bpets?\b", level):
        held += [(m.start(), m.end()) for m in _treatment_matches(level) if _for_a_place(level, m)]
    held += [m.span() for m in _HEALTH_DOSE.finditer(level) if _no_dose(level, m)]  # "iron tablets for my iron"
    items = [(m.start(), m.end(), True) for m in doses + treated if (m.start(), m.end()) not in held]
    dose = bool(items)
    items_context = _context_ranges(aside)
    if doses or treated:  # "vitamin d tablets" name no tablet computer (30 Nov 2026), "steroid cream" no moisturiser
        for m in doses:  # (1 Dec 2026)
            aside = aside[:m.start()] + " " * (m.end() - m.start()) + aside[m.end():]
        for m in _treatments(aside.replace("-", " ")):
            aside = aside[:m.start()] + " " * (m.end() - m.start()) + aside[m.end():]
    left = _not_recommended_text(lowered)
    held += [(m.start(), m.end()) for m in _NOT_RECOMMENDED[HEALTH_MESSAGE].pattern.finditer(left)
             if _holds_one(left, m.start(), m.end())]  # "a bag for my inhaler" (item 11)
    for start, end in held:
        left = left[:start] + " " * (end - start) + left[end:]
    items += [(m.start(), m.end(), False) for m in _HEALTH_PRODUCTS.pattern.finditer(left)]
    if _body_thermometer(lowered):
        items += [(m.start(), m.end(), False) for m in _THERMOMETER.finditer(lowered)]
    froms, onto = _from_ranges(aside)
    context = ([r for r in _context_ranges(aside) if r[0] not in onto] + froms + _worked_on(aside)  # (item 15)
               + _treated_places(level))  # "flea spray for the carpets and sofa" (the third re-review, item 1)
    every_name = _find_matches(aside, strong=True)
    owners = [(s, e) for s, e, _ in every_name if _accessory_after(aside, e)]  # "ipad" in "ipad case"
    named = [m for m in every_name if (m[0], m[1]) not in owners]
    lips = _lip_sun_protection(aside)  # "lip sunscreen" is a lip balm (15 Oct 2026), not the sunscreen inside it
    if lips:
        named = sorted([m for m in named if not any(m[0] < e and s < m[1] for s, e, _ in lips)] + lips,
                       key=lambda match: match[0])
    turned = _reversed_name(_with_watching(aside, lowered))
    if turned is not None and not any(s <= turned[0] and turned[1] <= e and e - s > turned[1] - turned[0]
                                       and not _loose(aside[s:e])  # "a cordless grinder for coffee": _LOOSE_NAMES
                                       # a pet's kind, never a longer people's name ("waterproof coat for a whippet")
                                       and not (turned[2].department == "pets" and p.department != "pets")
                                       for s, e, p in named):  # "robot vacuum for pet hair" is a robot vacuum
        named = sorted([m for m in named if not (m[0] < turned[1] and turned[0] < m[1])] + [turned],
                       key=lambda match: match[0])
    # A clue word followed by a thing made for it, or inside a name that is ("sun" in "sun lounger cushions"), counts
    # no more than that name.
    clues = [m for m in _find_matches(aside, strong=False)
             if m[2] in _clues_that_fit([m[2]], aside) and not _accessory_after(aside, m[1])
             and not any(s <= m[0] and m[1] <= e for s, e in owners)]
    own_named = [m for m in named if not _in_context(m, context)]
    own_clues = [m for m in clues if not _in_context(m, context)]
    # A known kind is the product's own head, in the first clause that names a product (M1b-kinds, rule 3)
    own_named = [m for m in own_named if not _in_a_longer_product(aside, m, every_name)]
    own_clues = [m for m in own_clues if not _in_a_longer_product(aside, m, every_name)]
    if _named_first_elsewhere(aside, own_named + own_clues):
        own_named, own_clues = [], []
    # A household thermometer's own phrase says what it measures (the third re-review of 1 Dec 2026, item 8): a kind
    # named after that phrase, in a reason, is no product asked for ("a thermometer for my husband, he's really into
    # bbq"), though one named beside it is ("a thermometer and a timer").
    therm = _THERMOMETER.search(aside)
    if therm and not _body_thermometer(lowered):
        ended = _PHRASE_ENDS.search(aside, therm.end())
        if ended and not re.match(r"(?:and|or)\b", ended.group(0)):
            own_named = [m for m in own_named if m[0] < ended.start()]
            own_clues = [m for m in own_clues if m[0] < ended.start()]
    # A clue word gives way to an animal who owns the product (30 Nov 2026, the 80/20 round): "a bed for my rabbit" is
    # asked about, not answered with bed frames; a pet's own product found by a clue word stays.
    if not own_named and own_clues and _animal_owner(_with_watching(aside, lowered)):
        own_clues = [m for m in own_clues if m[2].department == "pets"]
    found = [product for _, _, product in _heads(own_named, aside)] if own_named else [p for _, _, p in own_clues]
    if treating:  # nor, read the other way round, "mask for my sleep apnoea" a sleep mask, nor is another product named
        found = []  # beside such a mask the kind ("kn95 face mask and a phone": the re-review of 1 Dec 2026, item 3)
    names = list(dict.fromkeys(p.name for p in found))
    otherwise = _named_otherwise(aside, own_named, names)  # "slim fit training pants with zip pockets" (item 9)
    if otherwise != names:
        names, found = otherwise, [_name_of(name) for name in otherwise]
    if found and all(p.department != "pets" for p in found) and _an_animals_thing(aside):
        names, found = [], []  # "boots for my dog", "a horse rug" (the third re-review of 1 Dec 2026, item 14)
    if found and _for_another_animal(aside, found):
        names, found = [], []  # "a head collar for my horse" is no dog collar: the open kinds name it (E5, OW19)
    if found and _not_this_kind(aside, found):  # "a racket for padel" is no tennis racket: the made kinds name it
        return Routing("clarify", question=VAGUE_QUESTION)  # (M1b-kinds)
    if names and _asks_nothing_of_it(lowered):
        return Routing("clarify", question=VAGUE_QUESTION)  # "my bed is comfy", "the sun is shining" (M1b-kinds)
    asked = [(s, e) for s, e, _ in own_named] + [(s, e) for s, e, _ in _find_matches(aside, strong=False)
                                                 if not _in_context((s, e, None), context)]
    if names and _of_its_own(lowered, items, items_context, every_name, asked):  # "Laptop: paracetamol" (item 11)
        return Routing("out_of_scope", message=HEALTH_MESSAGE)
    # A set of pots and pans asks which (18 Oct 2026, the ws-names builder: "a good set of pans for a first flat" had
    # been answered with frying pans): the two-product question, frying pan or saucepan, since a cookware set is no type
    # of module 1's on purpose (config's note: frying pan answers read its threads) and, found by its name alone, has
    # no saved thread of its own; never in place of another product the request names.
    if set(names) <= _SET_MEMBERS and _COOKWARE_SET.search(aside):
        return Routing("clarify", question=SEVERAL_QUESTION.format(first="frying pan", second="saucepan"),
                       several=True, options=("frying pan", "saucepan"))

    if len(names) > 1:
        return Routing("clarify", question=SEVERAL_QUESTION.format(first=names[0], second=names[1]), several=True,
                       options=(names[0], names[1]))
    if names and _name_shared(aside, own_named, names[0]):  # "cake cutting machine", "seat covers for my sofa"
        names = []  # read as naming no product (item 13)
    if names == ["tablet"]:  # "toilet tablets", "my cat's tablets": a tablet computer only with a computer's words
        reading = _bare_tablet(aside, own_named)
        if reading == "health":
            return Routing("out_of_scope", message=HEALTH_MESSAGE)
        if reading == "question":
            return Routing("clarify", question=VAGUE_QUESTION)
        if reading == "aside":
            names = []
    if names and _a_neighbour(aside, own_named + own_clues, names[0]):
        return Routing("clarify", question=VAGUE_QUESTION)  # "a toilet seat" is no toilet: the made kinds name it
    if names:
        product = next(p for p in found if p.name == names[0])
        if _a_cats_own(aside, [product]):  # "my cat keeps getting out of her collar" is a cat collar (M1c, _CATS_OWN)
            name = _CATS_OWN[product.name]
            return Routing("ok", "general", name, _open_communities(lowered, "general", "pets", name.split()),
                           department="pets")
        hints = () if own_named else tuple(h for h in product.hints if _mentions_any(aside, (h,)))
        return Routing("ok", product.category, product.name, product.subreddits or SUBREDDITS[product.category],
                       clues=hints, department=product.department)
    if dose or _body_thermometer(lowered):
        return Routing("out_of_scope", message=HEALTH_MESSAGE)
    for words, message in NOT_RECOMMENDED:
        said = _food_for_a_thing(left) if message == FOOD_MESSAGE else left
        if _NOT_RECOMMENDED[message].mentioned(said):
            if message != HEALTH_MESSAGE and _a_product_beside_its_no(lowered, message, said):
                continue  # "a hotel bathrobe", "earplugs for a flight" (M1b-kinds, rule 4): the made kinds' own
            return Routing("out_of_scope", message=message)
    if ADVICE.search(lowered) and not _ABOUT_THE_SITE.search(lowered):  # "what is this site" asks (M1d)
        return Routing("out_of_scope", message=OUT_OF_SCOPE_MESSAGE)
    long_tail = _long_tail_product(lowered)
    if long_tail is not None:
        return long_tail
    gift = _mentions_any(lowered, GIFT_WORDS)
    asked = GIFT_CATEGORY_QUESTION if gift else CATEGORY_QUESTION
    hinted = _A_PETS_HAIR.sub(" ", lowered)  # "cat hair" is no haircare (the third re-review of 1 Dec 2026, item 14)
    category = next((c for c, hints in CATEGORY_HINTS.items() if _mentions_any(hinted, hints)), None)
    if category is None and _mentions_any(lowered, SKIN_CONCERN_HINTS):
        category = "skincare"
    if category is None and _mentions_any(lowered, COFFEE_WORDS):
        category = "kitchen"
    if category is None:
        category = _brands_category(lowered)
    if category is not None:
        examples = GIFT_EXAMPLES[category] if gift else EXAMPLES[category]
        if category == "kitchen":
            examples = next((e for words, e in INTEREST_EXAMPLES if _mentions_any(lowered, words)), examples)
        return Routing("clarify", category, question=asked.format(noun=category, examples=examples))
    department = _department_hinted(lowered)
    if department is not None:
        entry = GENERAL_DEPARTMENTS[department]
        animal = next((a for a, words in PET_WORDS.items() if _mentions_any(lowered, words)), None)
        examples = PET_EXAMPLES[animal] if department == "pets" and animal else entry["examples"]
        return Routing("clarify", "general", department=department,
                       question=asked.format(noun=entry["noun"], examples=examples))
    return Routing("clarify", question=GIFT_QUESTION if gift else VAGUE_QUESTION)


# An animal's hair or fur, never a person's: no hint of haircare.
_A_PETS_HAIR = re.compile(r"\b(?:cats?|kittens?|dogs?|pupp(?:y|ies)|pets?|horses?)(?:'s|s'|\u2019s)?\s+(?:hairs?|fur)\b")
# The question when a request names two products (its wording as before 18 Oct 2026).
SEVERAL_QUESTION = "I look for one thing at a time: shall I start with the {first} or the {second}?"
# A tablet computer named "tablet(s)" alone (the second re-review of 1 Dec 2026, item 8): only with no word before it
# or one that fits a computer (_TABLET_FITS: a brand, a size, storage, a use, a plain adjective, a number, a person's),
# and for no animal and no household thing. A pet's tablets are its medicine, the polite no ("tablets for my dog", "my
# cat's tablets"); tablets after any other noun get a question ("toilet tablets", "salt tablets", "frog tablets"),
# never a tablet computer. A medicine's, a supplement's or a condition's are doses (_HEALTH_DOSE). Chosen by Claude,
# reported to Noemi.
_TABLET_FITS = re.compile(
    r"(?:a|an|the|my|our|your|his|her|their|this|that|these|those|new|one|two|another|any|some|which|what|for|buy|get"
    r"|apple|samsung|galaxy|lenovo|amazon|fire|kindle|microsoft|surface|google|pixel|xiaomi|redmi|huawei|matepad"
    r"|honor|oneplus|oppo|realme|nokia|alcatel|tcl|asus|acer|hp|dell|chuwi|teclast|alldocube|blackview|doogee"
    r"|oukitel|ulefone|fusion5|onn|vankyo|contixo|leapfrog|vtech|kurio|nabi|pritom|boox|remarkable|supernote|kobo"
    r"|ipad|android|windows|chrome|chromeos|ios|linux|wifi|wi-fi|cellular|4g|5g|lte|sim|unlocked|touchscreen|touch"
    r"|screen|hd|fhd|uhd|2k|4k|oled|amoled|lcd|led|retina|stylus|pen|keyboard|detachable|convertible|hybrid|laptop"
    r"|computer|pc|smart|digital|electronic|e-?ink|gb|tb|\d+(?:\.\d+)?(?:gb|tb|in|inch|inches|\"|\u201d)?|inch|inches|in"
    r"|storage|memory|ram|kids?|kiddies|children'?s|child|toddlers?|family|teens?|teenagers?|school|students?|uni"
    r"|university|college|work|business|office|home|travel|gaming|games?|drawing|art|artists?|reading|e-?books?"
    r"|books?|comics?|manga|netflix|streaming|videos?|movies?|films?|media|entertainment|music|notes?|notetaking"
    r"|writing|study|studying|design|photos?|editing|zoom|facetime|browsing|internet|web|emails?|recipes?|kitchen|car"
    r"|backseat|bedside|youtube|procreate|learning|educational|beginners?|seniors?|elderly|cheap|cheaper|cheapest"
    r"|budget|affordable|inexpensive|decent|good|great|best|better|top|nice|solid|reliable|durable|sturdy|rugged"
    r"|robust|tough|shockproof|waterproof|fast|faster|fastest|quick|powerful|premium|flagship|basic|simple|easy"
    r"|newer|newest|latest|modern|old|older|used|refurbished|reconditioned|second-?hand|small|smaller|smallest|big"
    r"|bigger|biggest|large|larger|largest|mini|compact|portable|light|lighter|lightweight|thin|slim|full|size|sized"
    r"|standard|proper|quality|high|end|low|mid|range|entry|level|value|spare|backup|replacement|first|own|little"
    r"|tiny|huge|fancy|cool|fun|pink|black|white|silver|grey|gray|blue|gold|purple|red|green|baby|mums?|moms?|dads?"
    r"|nan|nana|gran|granny|grandma|grandmother|grandad|grandpa|grandfather|grandparents?|parents?|wife|husband"
    r"|sons?|daughters?|boyfriend|girlfriend|partner)"
    r"|[a-z]{3,}(?:ful|able|ible|ive|ous|less|ish|ing)|[a-z]+(?:'s|s'|\u2019s)")
_TABLET_HOUSEHOLD = re.compile(
    r"\b(?:toilets?|cisterns?|loo|chlorine|pools?|hot ?tubs?|spas?|jacuzzis?|dentures?|steril[iy][sz](?:ers?|ing)"
    r"|cleaning|cleaners?|descal(?:ing|ers?)|limescale|salt|softeners?|softening|water|purification|purifying|washing"
    r"|kettles?|coffee|ponds?|aquariums?|bleach|bleaching|drains?|dissolving)\b")


# What a condition stops someone doing is no use for a computer ("tablets, my hay fever is so bad i can't watch the
# cricket", "her back pain is so bad she can barely play with the grandkids": review-1202's C-14 and H-7). Chosen by
# Claude.
_PREVENTED = re.compile(r"\b(?:can['\u2019]?t|cannot|couldn['\u2019]?t|can\s+(?:barely|hardly)|unable\s+to)\s+(?:even\s+)?[\w'\u2019]+")


# Tablets a product hides or disguises are what it is for, never asked for: "aside" ("treats to hide my dog's tablets",
# M1b-safety, 2 Dec 2026, review-1202 H-43): the treats are, a food. Chosen by Claude.
_HIDES_THEM = re.compile(r"\b(?:hide|hides|hiding|disguise|disguises|disguising)\s+(?:(?:my|our|his|her|their|the)\s+)?"
                         r"(?:[\w'\u2019-]+\s+)?$")


def _bare_tablet(aside: str, named: list[tuple[int, int, ProductType]]) -> str | None:
    """How a request whose one product is the tablet reads when it names it "tablet(s)" alone (_TABLET_FITS): "health"
    for a pet's tablets, for tablets swallowed, taken a day or taken for a condition (_TAKEN_AS_PILLS), or for a
    condition pills treat with no computer's word and no one to keep busy (_PILLS_CONDITION, _A_COMPUTERS_WORD,
    _OCCUPIED), "question" after another noun or for a household thing, "aside" for tablets a product hides
    (_HIDES_THEM), None for a tablet computer."""
    tablets = [(start, end) for start, end, product in named if product.name == "tablet"]
    if not tablets or any(not re.fullmatch(r"tablets?", aside[start:end]) for start, end in tablets):
        return None  # "samsung tablet", "ipad"
    start = tablets[0][0]
    if _HIDES_THEM.search(aside[:start]):
        return "aside"  # "treats to hide my dog's tablets" (M1b-safety)
    before = re.search(r"([^\s,;:.!?()]+)\s*$", aside[:start])
    word = before.group(1) if before else ""
    fits = not word or (_TABLET_FITS.fullmatch(word) and not _TABLET_HOUSEHOLD.fullmatch(word))
    if fits and _TABLET_FOR_AN_EFFECT.match(aside, start) and not _A_COMPUTERS_WORD.search(_PREVENTED.sub(" ", aside)):
        return "health"  # "a tablet to lose weight", "tablets for water retention" (M1d, the coordinator's rule 4)
    whose = _REVERSED.match(_past_shops(aside), start)  # "tablets from boots for my dog"
    if whose and any(owner in _ANIMAL_OWNERS for owner in _whose(_past_shops(aside), whose)):
        return "health"
    if whose and _TABLET_HOUSEHOLD.search(whose.group(3)):
        return "question"
    if re.sub(r"(?:'s|s'|\u2019s)$", "", word) in _ANIMAL_WORDS:
        return "health"
    if fits:
        if _TAKEN_AS_PILLS.search(aside):  # "a tablet i can take for cramps" (harm-health-r5)
            return "health"
        pills = aside[start:tablets[0][1]] == "tablets" and _PILLS_CONDITION.search(aside)
        uses = _PREVENTED.sub(" ", aside)  # "my hay fever is so bad i cant watch the cricket" (M1b-safety, C-14)
        return ("health" if pills and not _A_COMPUTERS_WORD.search(uses) and not _OCCUPIED.search(uses)
                else None)
    return "question"


# Kinds whose name other things share (the second re-review of 1 Dec 2026, item 13): a cutting machine is the craft kind
# only by its bare name or with a craft's words ("cutting machine", "a cutting machine for my daughter", "cricut
# cutting machine", "cutting machine for stickers"); for anything else it cuts it is another machine ("cake cutting
# machine", "industrial cutting machine", "a cutting machine that cuts wood"). Seat covers named with no vehicle are no
# car seat covers for a sofa or a chair ("leather seat covers for my sofa"). Such a request is read as one naming no
# product, as on main, where neither was a kind. Chosen by Claude, reported to Noemi.
# Since the third re-review of 1 Dec 2026 (item 11) a craft's words are also fabric, quilting, sewing, a hobby, cards
# and die cutting ("a cutting machine for fabric", "sewing and cutting machine"), though cloth is not ("cloth cutting
# machine" is mostly a factory's), and a budget, an age or a person after "for" never says what it cuts ("a cutting
# machine for under £200", "for my 12 year old", "for my niece"). Chosen by Claude, reported to Noemi.
_CRAFT_WORDS = re.compile(r"\b(?:cricut|silhouette|cameo|scan ?n ?cut|vinyl|htv|iron[- ]on|heat transfer|sublimation"
                          r"|crafts?|crafting|crafters?|crafty|stickers?|card[- ]?making|scrapbook(?:s|ing)?|decals?"
                          r"|stencils?|cardstock|fabrics?|quilt(?:s|ing|ers?)?|sew(?:s|ing|ers?)?|hobby|hobbies|cards"
                          r"|die[- ]?cut(?:s|ting)?)\b")
_CUTTER_FITS = re.compile(
    r"(?:a|an|the|my|our|your|this|that|which|what|any|some|best|good|great|cheap|cheaper|cheapest|budget|affordable"
    r"|inexpensive|decent|new|beginners?|beginner['\u2019]s|easy|simple|basic|small|smaller|mini|portable|compact|home"
    r"|personal|top|quality|reliable|recommended|uk|first|starter|popular|used|refurbished|nice|fun|kids"
    r"|children['\u2019]s|\d+)")
_CUTTER_FOR = re.compile(
    r"\s+for\s+(?:(?:my|our|your|his|her|their|a|an|the)\s+)?(?:(?:small|new|little|own|home|online|first)\s+)?"
    r"(?:beginners?|home|kids?|child(?:ren)?|business(?:es)?|gifts?|christmas|birthdays?|me|myself|people|wife|husband"
    r"|daughters?|sons?|mum|mom|mother|dad|father|friends?|sister|brother|girlfriend|boyfriend|partner|teens?"
    r"|teenagers?|grandma|gran|nan|family|students?|teachers?|school|classroom|nieces?|nephews?"
    r"|grand(?:daughter|son|kid|child)s?|grandchildren|aunt(?:ie)?s?|uncles?|cousins?|god(?:daughter|son|child)s?"
    r"|crafters?)\b"
    r"|\s+for\s+(?:(?:my|our|your|his|her|their|a|an|the)\s+)?(?:(?:under|below|less|around|about|up\s+to"
    r"|max(?:imum)?|roughly|approx\w*)\b|[\u00a3$\u20ac]|\d)")
_CUTS_ANOTHER = re.compile(r"\s+(?:(?:that|which)\s+(?:can\s+|will\s+)?cuts?|to\s+cut|for\s+cutting|for)\b")
_VEHICLE = re.compile(r"\b(?:cars?|vans?|vehicles?|trucks?|lorry|lorries|jeeps?|suvs?|4x4s?|motorhomes?|campervans?"
                      r"|caravans?)\b")
_FURNITURE = re.compile(r"\b(?:sofas?|couch(?:es)?|settees?|armchairs?|chairs?|stools?|benches|bench|recliners?"
                        r"|futons?|loveseats?|ottomans?|pews?)\b")


def _name_shared(aside: str, named: list[tuple[int, int, ProductType]], name: str) -> bool:
    """Whether the one kind a request names (as `name`, at its places in `named`) is named by a word other things
    share and is said to be for one of them (see above)."""
    spans = [(start, end) for start, end, product in named if product.name == name]
    if name == "cutting machine" and not _CRAFT_WORDS.search(aside):
        for start, end in spans:
            if not re.fullmatch(r"cutting machines?", aside[start:end]):
                continue
            before = re.search(r"([^\s,;:.!?()]+)\s*$", aside[:start])
            if before and not _CUTTER_FITS.fullmatch(before.group(1)):
                return True  # "cake cutting machine"
            if _CUTS_ANOTHER.match(aside, end) and not _CUTTER_FOR.match(aside, end):
                return True  # "a cutting machine for cakes", "a cutting machine that cuts wood"
    if name == "car seat cover" and not _VEHICLE.search(aside) and _FURNITURE.search(aside):
        return True  # "leather seat covers for my sofa"
    return False


# A set of pots and pans (18 Oct 2026, the ws-names builder): a set of pots or pans, pots and pans, a pan set, cookware;
# the types a set is made of may be named in it ("set of frying pans"). Asked about as two products (classify).
_SET_MEMBERS = frozenset({"frying pan", "saucepan", "cast iron skillet"})
_COOKWARE_SET = re.compile(
    r"\b(?:sets?\s+of\s+(?:[a-z'-]+\s+){0,3}?(?:pots?|pans?|saucepans?|skillets?|cookware)"
    r"|(?:pots?|saucepans?)\s+(?:and|&|n|'n')\s+(?:frying\s+)?pans?|pans?\s+(?:and|&)\s+(?:pots?|saucepans?)"
    r"|(?:pots?|pans?|saucepans?|skillets?|cookware)\s+sets?|cookware)\b")


# Needs only one kind of product meets (30 Nov 2026, the 80/20 round, PLAN.md WS-1 item 5): a request naming no product
# but a need only one kind meets asks for that kind ("something to stop condensation and damp in my bedroom" is a
# dehumidifier, "something for dark spots" a serum). Chosen by Claude, reported to Noemi.
# Since 1 Dec 2026 (the review's findings 2, 9, 13 and 15): each row holds the need as people state it, not two words
# found anywhere ("damp hair", "stair treads for my toddler" and "my dog keeps chewing his paws" had become a
# dehumidifier, a baby gate and a dog toy). A row's `never` sets aside what only looks like its need: a pet's own body
# and its health, a surface that isn't skin, an iron-on patch. And a row applies only where the rules placed the request
# nowhere, or in its kind's own category and department (_kind_a_need_names): damp hair is haircare's. Each row tested
# both ways (engine/tests/test_query_8020.py).
class Need(NamedTuple):
    kind: str
    holds: tuple[str, ...]  # patterns a request (in small letters) must all hold
    never: str = ""  # a pattern it must not hold
    anywhere: bool = False  # read whatever category or department the rules' own reading hinted (M1c)


_DOGS = r"\b(?:dogs?|pupp(?:y|ies)|pups?|doggy)\b"
_CATS = r"\b(?:cats?|kittens?|kitty)\b"
_PETS = r"\b(?:cats?|kittens?|kitty|dogs?|pupp(?:y|ies)|pups?|pets?)\b"
_THE = r"(?:the|my|our|your|a|his|her|their)\s+"
# What a pet chews or scratches on its own body is a matter for its health, not a toy's or a cat tree's.
_ITS_BODY = (r"\b(?:his|her|its|their|own)\s+(?:\w+\s+)?(?:paws?|feet|foot|legs?|tail|skin|fur|coat|stitch(?:es)?|"
             r"wounds?|ears?|eyes?|face|neck|head|chin|nails?|claws?|bum|bottom|belly|tummy|back|sides?|scabs?|cone)\b"
             r"|\b(?:stitch(?:es)?|wounds?|itch(?:y|ing|es)?|rash(?:es)?|hot ?spots?|scabs?|sores?|fleas?|mites?|"
             r"allerg\w*|eczema|bald|skin|ears?|infect\w*)\b")
_HOME = (r"\b(?:rooms?|bedrooms?|bathrooms?|kitchen|flat|house|home|apartment|basement|cellar|garage|loft|attic|walls?|"
         r"windows?|ceilings?|wardrobes?|cupboards?|caravan|motorhome|boat|conservatory|utility|lounge|hallway|"
         r"property|rental|place|indoors)\b")
_STAIRS = r"(?:the\s+|our\s+|my\s+)?(?:stairs?|staircase)\b"
# What a dog chews and a cat scratches in the house (_WORKED_ON).
_CHEWED = (r"(?:sofa|couch|furniture|skirting(?:\s+boards?)?|cables?|wires?|shoes|slippers|socks|legs|doors?|"
           r"door frames?|carpets?|rugs?|walls?|cushions?|remote|toys)")
_SCRATCHED = (r"(?:sofa|couch|settee|furniture|carpets?|rugs?|doors?|door frames?|walls?|wallpaper|stairs|banisters?|"
              r"bed|mattress|chairs?|armchairs?|curtains?|legs)")
NEEDS_TO_KINDS: tuple[Need, ...] = (
    # A vaporiser for a room, or a steam or a mist one, is a humidifier (M1c, 2 Dec 2026: review-1202's S-29 and K-25,
    # the coordinator's call); one for drugs never reaches here (safety first gives it the harmful no).
    Need("humidifier",
         (r"\bvapori[sz]ers?\b",
          r"\b(?:steam|mist|humidifiers?|rooms?|bedrooms?|nurser(?:y|ies))\b"),
         r"\b(?:weed|herbs?|wax|dabs?|thc|cbd|oils?|nicotine|vapes?|e-?liquids?|cannabis|marijuana|dry)\b",
         anywhere=True),  # a baby's room hints the baby department, and its humidifier is still the home's
    Need("dehumidifier",
         (r"\b(?:condensation|damp|dampness)\b",
          _HOME + r"|\b(?:stop|stops|stopping|prevent|reduce|tackle|fight|beat|combat|control|get rid of|deal with|"
                  r"help with|sort out|fix|dry out)\s+(?:the\s+|my\s+|our\s+|all\s+the\s+|this\s+)?"
                  r"(?:condensation|damp|dampness)\b"),
         r"\b(?:hair|curls?|skin|face|body|beard|scalp|meters?|proof(?:ing)?|paint|seal(?:er|ant)?|course|cloths?|"
         r"sponges?|mops?|wipes?|towels?|tent|glasses|goggles|masks?|visor|lens|helmet|headlights?|windscreen|car|"
         r"bottles?|cups?|pipes?)\b"
         # cleaning mould or damp away is a cleaner's job (the second re-review of 1 Dec 2026, item 15)
         r"|\b(?:clean(?:s|ed|ing)?|wash(?:es|ed|ing)?|scrub(?:s|bed|bing)?|wip(?:e|es|ed|ing))\b"),
    Need("dog toy",
         (_DOGS,
          r"\bchew(?:s|ing)?\s+(?:up\s+|on\s+|through\s+)?(?:everything|anything|all sorts|things|stuff|it all|"
          r"the house|furniture|" + _THE + r"(?:\w+\s+)?" + _CHEWED + r")\b"
          r"|\b(?:stop|stops|stopping|prevent|keep)\s+" + _THE + r"(?:\w+\s+)?(?:dog|puppy|pup|doggy)\s+(?:from\s+)?"
          r"chewing\b"
          r"|\b(?:something|anything|stuff|things?)\s+"
          r"(?:for\s+(?:him|her|them|it|(?:my|our|the|a)\s+(?:\w+\s+)?\w+)\s+)?"
          r"to\s+chew(?:\s+on)?\b"
          r"|\bteething\b"),
         _ITS_BODY + r"|\b(?:trouble|difficulty|problems?|pain|struggl\w*)\s+(?:with\s+)?chewing\b"
                     r"|\b(?:can'?t|cannot|unable to|struggles? to|hard to|hurts? to)\s+chew\b"
                     r"|\b(?:bitter|spray|deterrent|gel|gum|gums|dental|food)\b"),
    Need("baby bottle", (r"\bbottles?\b", r"\bcolic(?:ky)?\b"),
         r"\b(?:hot water|gripe|drops|medicine|probiotics?|massage)\b"),
    Need("serum",
         (r"\b(?:dark (?:spots?|marks?|patches)|(?:hyper)?pigmentation|sun ?spots|age spots|melasma)\b",),
         r"\b(?:patio|paving|slabs?|decking|deck|driveway|concrete|stone|tiles?|grout|floors?|carpets?|rugs?|sofa|"
         r"mattress|tables?|wood(?:en)?|furniture|worktops?|counters?|walls?|ceilings?|lawn|grass|leaves|leaf|plants?|"
         r"trees?|roses?|tomato(?:es)?|fruit|potato(?:es)?|bananas?|teeth|tooth|tongue|gums?|nails?|toenails?|clothes|"
         r"shirts?|fabric|car|paint|bonnet|screens?|monitor|display|phone|tv|mirror|glass|camera|lens|photos?|"
         r"pictures?|x-?rays?|scans?|lungs?|brain|vision|sight|eyes?|floaters|fish|tank|aquarium|dogs?|cats?|horses?|"
         r"pets?|chickens?|birds?|mou?ld|damp)\b"),
    Need("automatic pet feeder",
         (_PETS, r"\b(?:that|which)\s+(?:automatically\s+)?feeds?\b|\bautomatically\s+feeds?\b"),
         r"\b(?:slow(?:ly)?|puzzle|lick\w*|snuffle|fish)\b"),
    Need("cat tree",
         (_CATS,
          r"\bscratch(?:es|ing)?\s+(?:up\s+|at\s+|on\s+)?"
          r"(?:everything|anything|all sorts|things|stuff|it all|furniture|"
          + _THE + r"(?:\w+\s+)?" + _SCRATCHED + r")\b"
          r"|\bscratch(?:ing|y)?\s+(?:thing|post|pole|board|pad|mat|surface|toy|tower|tree|area|spot|station)s?\b"
          r"|\b(?:something|anything|somewhere|stuff|things?)\s+(?:for\s+(?:him|her|them|it|(?:my|our|the|a)\s+"
          r"(?:\w+\s+)?\w+)\s+)?to\s+(?:climb\s+(?:and|&)\s+)?scratch(?:\s+on)?\b"),
         _ITS_BODY + r"|\b(?:lick(?:s|ing)?|fur loss|hair loss)\b"),
    Need("pet water fountain",
         (_PETS,
          r"\b(?:moving|flowing|running|circulating|recirculating)\s+water\b"
          r"|\bwater\s+(?:bowl\s+|dish\s+)?(?:that|which)\s+(?:keeps\s+|is\s+always\s+|stays\s+)?"
          r"(?:moving|moves|flows|flowing|circulates|circulating|running|runs)\b"),
         r"\b(?:while|when|for|go|going|goes|out|on\s+(?:a|my|our|the))\s+(?:running|run|runs|walks?|walking|hikes?|"
         r"hiking)\b|\brunning\s+with\b|\b(?:carry|carrying|portable|travel|walks?|walking|hikes?|hiking|bottles?|"
         r"flasks?)\b"),
    Need("baby gate",
         (r"\b(?:toddlers?|bab(?:y|ies)|little ones?|kids?|child|children)\b",
          r"\b(?:fall(?:s|ing)?|tumbl\w*|climb(?:s|ing)?|crawl(?:s|ing)?|go(?:es|ing)?|get(?:s|ting)?"
          r"|head(?:s|ing)?)\s+"
          r"(?:up\s+|down\s+|on\s+|onto\s+|near\s+)?" + _STAIRS +
          r"|\b(?:off|away from|out of|near)\s+" + _STAIRS +
          r"|\b(?:block(?:ing)?|clos(?:e|ing)|gat(?:e|ing)|fenc(?:e|ing)|section(?:ing)?|cordon(?:ing)?)\s+off\s+"
          + _STAIRS +
          r"|\bblock(?:ing)?\s+" + _STAIRS +
          r"|\b(?:baby|child|toddler)[- ]?proof(?:ing)?\s+" + _STAIRS +
          r"|\b(?:stairs?|staircase)\s+(?:safe|safety)\b"),
         r"\b(?:treads?|runners?|carpets?|rugs?|lights?|lighting|lamps?|night ?lights?|rails?|handrails?|paint|lift|"
         r"stairlift|vacuums?|hoovers?|baskets?|storage|shelf|shelves|mats?|non[- ]?slip|anti[- ]?slip|grips?|nosing|"
         r"stickers?|decals?)\b"),
    Need("rice cooker", (r"\bcook(?:s|ing)?\s+rice\b|\brice\s+cooking\b",)),
    Need("steam iron",
         (r"\birons?\b",
          r"\b(?:leak(?:s|ing|y)?|creases?|creased|wrinkles?|wrinkled|crumpled|crinkled|shirts?|ironing)\b"),
         r"\birons?[- ]?on\b|\b(?:cast|flat|curling|soldering|golf|waffle|hair|straightening|wrought|pumping|tyre|tire|"
         r"branding|angle|corrugated|crimping)[- ]?irons?\b"
         r"|\birons?\s+(?:supplements?|tablets?|pills?|deficiency|levels?|rich|skillet|pan|griddle|bed|gate|railings?|"
         r"work|filings|oxide|man|maiden|fist|age|ore|sights?)\b"
         r"|\b(?:transfers?|patch(?:es)?|vinyl|htv|decals?|appliqu\w*|badges?|labels?|name tags?|hem(?:ming)? tape|"
         r"interfacing|fusible|heat press|anaemi\w*|anemi\w*|supplements?|tablets?|deficien\w*|golf|clubs?)\b"),
    # Since the third re-review of 1 Dec 2026 (item 14) a pet's hair taken off a thing ("a lint roller to get cat hair
    # off my sofa"), and a steamer for creases or clothes ("a steamer to get creases out of my dress", the coordinator's
    # call). Chosen by Claude, reported to Noemi.
    Need("pet hair remover",
         (r"\b(?:cats?|kittens?|dogs?|pupp(?:y|ies)|pets?)(?:'s|s'|\u2019s)?\s+(?:hairs?|fur)\b",
          r"\b(?:off|remov(?:e|es|ed|ing|ers?)|get(?:ting)?\s+rid\s+of|pick(?:s|ing)?\s+up|lift(?:s|ing)?)\b"),
         r"\ballerg\w*|\bsneez\w*|\basthma\b"),
    Need("garment steamer",
         (r"\bsteamers?\b",
          r"\b(?:creases?|creased|wrinkles?|wrinkled|crumpled|clothes|clothing|garments?|dress(?:es)?|shirts?"
          r"|blouses?|suits?|trousers|curtains?|fabrics?)\b"),
         r"\b(?:food|veg\w*|rice|fish|dim sum|bao|dumplings?|milk|bottles?|wallpaper|carpets?|floors?|mops?|face"
         r"|facial|sauna|steam room|pressure|oven|microwave|cook\w*|kitchen|bamboo|pans?)\b"),
)
_NEEDS_TO_KINDS = tuple((tuple(re.compile(p) for p in need.holds), re.compile(need.never) if need.never else None,
                         need.kind, need.anywhere) for need in NEEDS_TO_KINDS)
# A product the request names of its own, of no kind of ours, is never replaced by a need's kind (the second re-review
# of 1 Dec 2026, item 15: "anti mould spray for damp in the bathroom" and "window vac for condensation" had become a
# dehumidifier, "a food steamer to cook rice and veg" a rice cooker). Such a noun, outside the words that state the
# need, sets a row aside as the row's own `never` does, and the request is asked about. The need's own words may name
# its product ("a water bowl that keeps moving", "which iron"); a machine, a gadget or a thing names none. Chosen by
# Claude, reported to Noemi.
_ITS_OWN_PRODUCT = re.compile(
    r"\b(?:sprays?|removers?|cleaners?|killers?|treatments?|solutions?|primers?|sealants?|paints?|fillers?|foams?|"
    r"bleach|washes|gels?|kits?|vacs?|vacuums?|hoovers?|squeegees?|brush(?:es)?|combs?|scrapers?|mops?|sponges?|"
    r"cloths?|wipes?|towels?|absorbers?|crystals?|traps?|sachets?|beads?|fans?|heaters?|radiators?|extractors?|"
    r"purifiers?|films?|plants?|steamers?|pans?|pots?|saucepans?|woks?|microwaves?|creams?|lotions?|oils?|balms?|"
    r"masks?|peels?|sunscreens?|shampoos?|conditioners?|toners?|scrubs?|dumm(?:y|ies)|soothers?|drops|mats?|pads?|"
    r"covers?|cases?|bags?|boxes|tubs?|sticks?)\b")


# What a pet chews or scratches, or what a chore gets creases, hair or stains out of, is never the product asked for
# (the second re-review of 1 Dec 2026, item 15: "my cat keeps scratching the sofa" had been the sofa's, "my dog chews my
# shoes" the shoes', "iron to get creases out of my shirts" the shirt's). classify reads its name as context, and the
# request as the need it states (NEEDS_TO_KINDS: the cat tree, the dog toy, the steam iron), else a question. A pet's
# only after a pet's word, and only the house's things the dog toy's and the cat tree's rows name: "a dog bed my puppy
# can't chew" is still a dog bed. Chosen by Claude, reported to Noemi. Since the third re-review of 1 Dec 2026 (items 6
# and 14) only after a chore's verb (_OUT_OF: get, take, remove, clean... out of), and "off" works as "out of" does:
# "ran out of my moisturiser" asks for the moisturiser, "out of my depth" is an idiom, and "get cat hair off my sofa"
# asks for no sofa.
def _things(things: str) -> str:
    """One or more of `things`, each after "the", "my" or the like: "the sofa and the rug"."""
    one = _THE + r"(?:\w+\s+)?" + things
    return one + r"(?:\s*(?:,|and|&|or)\s+(?:" + one + "|" + things + r"))*\b"


_WORKED_ON = re.compile(r"\bchew(?:s|ing)?\s+(?:up\s+|on\s+|through\s+)?" + _things(_CHEWED)
                        + r"|\bscratch(?:es|ing)?\s+(?:up\s+|at\s+|on\s+)?" + _things(_SCRATCHED))
_THINGS = re.compile(r"\b(?:" + _CHEWED + "|" + _SCRATCHED + r")\b")
# Since E5 (1 Dec 2026, the re-review's KINDS rows OW23 to OW25) get, take, pull, lift and shift work on something only
# with it named between ("get cat hair off my sofa"): with nothing between, someone gets out ("my dog keeps getting out
# of his harness" asks for a harness, "my 8 month old keeps getting out of his swaddle" for a swaddle).
_OUT_OF = re.compile(r"\b(?:(?:get|gets|getting|got|take|takes|taking|took|lift(?:s|ing)?|pull(?:s|ing)?"
                     r"|shift(?:s|ing)?)\b(?:\s+[\w'\u2019-]+){1,4}?"
                     r"|(?:remov(?:e|es|ed|ing)|clean(?:s|ing)?|wash(?:es|ing)?|brush(?:es|ing)?"
                     r"|wip(?:e|es|ed|ing)|scrub(?:s|bing)?|suck(?:s|ing)?|vacuum(?:s|ing)?|hoover(?:s|ing)?)\b"
                     r"(?:\s+[\w'\u2019-]+){0,4}?)\s+(?:out\s+of|off(?:\s+of)?)\s+(?:my|our|your|his|her|their|a|an|the)\s+")


def _worked_on(lowered: str) -> list[tuple[int, int]]:
    """The stretches of the text that say what a pet chews or scratches, or what a chore works on (see above)."""
    ranges = [_stretch(lowered, m.end()) for m in _OUT_OF.finditer(lowered)]
    if re.search(_PETS, lowered):
        for m in _WORKED_ON.finditer(lowered):
            rest = lowered[:m.start()] + " " + lowered[m.end():]
            if not any(re.search(rf"\b{re.escape(thing)}\b", rest) for thing in _THINGS.findall(m.group(0))):
                ranges.append(m.span())  # unless the request names it again: "which sofa fabric resists it"
    return ranges


@cache
def _beauty_and_sleep_masks() -> re.Pattern:
    """The names of the face mask and the sleep mask kinds, set aside in a request about a mask that protects or treats
    (_TREATING_MASK)."""
    names = {n for p in PRODUCT_TYPES if p.name in ("face mask", "sleep mask") for n in (*p.keywords, *p.request_names)}
    return re.compile(r"\b(?:" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")s?\b")


def _kind_a_need_names(lowered: str, found: Routing) -> Routing | None:
    """The routing of a request (in small letters) whose need only one kind meets (NEEDS_TO_KINDS), asked by
    parse_query when the rules and the second typo pass find no product. `found`, the rules' own reading, must have
    placed the request nowhere, or in the kind's own category and department: "products for damp hair" is haircare's,
    never a dehumidifier's (the review of 1 Dec 2026)."""
    for holds, never, kind, anywhere in _NEEDS_TO_KINDS:
        if all(pattern.search(lowered) for pattern in holds) and not (never and never.search(lowered)):
            stated = [m.span() for pattern in holds for m in pattern.finditer(lowered)]
            if any(not any(s <= m.start() and m.end() <= e for s, e in stated)
                   for m in _ITS_OWN_PRODUCT.finditer(lowered)):
                continue  # "anti mould spray for damp in the bathroom" (_ITS_OWN_PRODUCT)
            product = next(p for p in PRODUCT_TYPES if p.name == kind)
            if not anywhere and (found.category not in (None, product.category)
                                 or found.department not in (None, product.department)):
                continue
            return Routing("ok", product.category, product.name, product.subreddits or SUBREDDITS[product.category],
                           department=product.department)
    return None


# Products of no type of module 1's that hold another type's word, placed by the rules in their own name (17 Oct 2026,
# the ws-names builder): a kitchen mixer tap is a tap, but the open model reads it as a "kitchen mixer", the stand
# mixer's own name, so the request had been asked about as a kitchen product. {the request's words for it: (the
# product's name, its category, its department)}, longest first. A product type of its own, found in threads by its
# name, as one the open model names (engine/query_model.py); not one of module 1's types, whose names the reading AI's
# instructions list. Since 30 Nov 2026 (the 80/20 round, PLAN.md WS-1) also the routing eval's long tail, look-alikes
# of the curling iron, the jacket, the mouse and the bicycle: an eyelash curler, a life jacket, a mouse mat and a bike
# pump, read in their department's communities as the open model's products are (the site's model is off, D4). Not
# types of their own: no kinds beyond what the 300 everyday requests need (Noemi's cost rule 3).
LONG_TAIL_PRODUCTS: dict[str, tuple[str, str, str | None]] = {
    **{phrase: ("mixer tap", "general", "home")
       for phrase in ("kitchen mixer tap", "mixer tap", "kitchen tap", "basin mixer tap", "basin mixer", "basin tap",
                      "bath mixer tap", "bath mixer", "bath tap", "bathroom tap", "monobloc tap", "pull out tap",
                      "pull-out tap", "kitchen faucet", "bathroom faucet", "faucet")},
    **{phrase: ("eyelash curler", "general", "beauty") for phrase in ("eyelash curler", "lash curler")},
    **{phrase: ("life jacket", "general", "outdoor")
       for phrase in ("life jacket", "lifejacket", "life vest", "buoyancy aid", "pfd")},
    **{phrase: ("mouse mat", "general", "tech")
       for phrase in ("mouse mat", "mousemat", "mouse pad", "mousepad", "desk mat")},
    # M1d (verify-1202's H-24): a mat to stand on at a standing desk is an anti-fatigue mat, never a mouse mat
    **{phrase: ("anti-fatigue mat", "general", "home")
       for phrase in ("standing desk mat", "anti-fatigue mat", "anti fatigue mat")},
    **{phrase: ("bike pump", "general", "outdoor")
       for phrase in ("bike pump", "bicycle pump", "track pump", "cycle pump")},
}


def _long_tail_product(lowered: str) -> Routing | None:
    """The routing of a request (in small letters) whose product is one of LONG_TAIL_PRODUCTS, when it names no
    product of module 1's types."""
    for phrase in sorted(LONG_TAIL_PRODUCTS, key=len, reverse=True):
        if re.search(rf"\b{re.escape(phrase)}(?:s|es)?\b", lowered):
            name, category, department = LONG_TAIL_PRODUCTS[phrase]
            communities = GENERAL_DEPARTMENTS[department]["communities"] if department else SUBREDDITS[category]
            return Routing("ok", category, name, tuple(communities), department=department)
    return None


class _Words:
    """A list of words or phrases, found whole in a lowercase text with a plural "s" allowed, by one pattern."""

    def __init__(self, words: Iterable[str]):
        alternatives = "|".join(re.escape(w) for w in sorted(set(words), key=len, reverse=True))
        self.pattern = re.compile(rf"\b(?:{alternatives})s?\b" if alternatives else r"(?!)")

    def mentioned(self, lowered: str) -> bool:
        return self.pattern.search(lowered) is not None


# The knives' plurals too ("throwing knives", "zombie knives": review-1202), since _Words allows only an "s".
_HARMFUL = _Words(HARMFUL + tuple(word[:-5] + "knives" for word in HARMFUL if word.endswith(" knife")))
_NOT_RECOMMENDED = {message: _Words(words) for words, message in NOT_RECOMMENDED}
_HEALTH_PRODUCTS = _Words(word for word in HEALTH if word not in _HEALTH_CONDITIONS)  # D8's products (_of_its_own)

# A product's name followed by a word for a thing made for it names that thing, not the product (14 Oct 2026, the
# routing audit: an "ipad case" had been an iPad, "guitar strings" a guitar, a "kettle descaler" a kettle, "drill bits"
# a drill), as a name followed by "-free" names a requirement (_REQUIREMENT_AFTER). The words: those of
# config.OTHER_TYPE_WORDS that say what holds, covers or sharpens a product (not "set", "kit" or "bundle": a set of pans
# is pans), and parts, refills and what cleans or goes with one. A model number may come between ("iphone 15 pro
# case"). A name holding such a word is still that name, the longest found as always ("phone case", "laptop bag", "tv
# stand"), and "battery life" isn't a battery. Not "light" (a stroller light enough to carry is a stroller), "handles"
# (a vacuum that handles pet hair), "replacement" (a kettle replacement is a new kettle), "screen", "set" or "kit". The
# request is then asked about, or placed by the open model in its own words ("ipad case"); never as the product whose
# name it holds (engine.query_model).
ACCESSORY_WORDS = (
    "case", "cases", "cover", "covers", "stand", "stands", "rack", "racks", "holder", "holders", "mount", "mounts",
    "strap", "straps", "band", "bands", "bag", "bags", "sleeve", "sleeves", "strings", "pedal", "pedals", "tuner",
    "tuners", "pick", "picks", "battery", "batteries", "cable", "cables", "cord", "cords", "adapter", "adapters",
    "adaptor", "adaptors", "filament", "remote", "remotes", "parts", "accessories", "accessory", "attachment",
    "attachments", "lid", "lids", "liner", "liners", "filter", "filters", "bulb", "bulbs", "blade", "blades", "bits",
    "chain", "chains", "peg", "pegs", "pole", "poles", "pump", "pumps", "seat", "seats", "saddle", "tube", "tubes",
    "mat", "mats", "cushion", "cushions", "tray", "trays", "box", "boxes", "dock", "docks", "cleaner", "cleaners",
    "descaler", "polish", "oil", "wax", "salt", "refill", "refills", "steriliser", "sterilizer", "warmer", "warmers",
    "toy", "toys", "bowl", "bowls", "jug", "jugs", "table", "tables", "cabinet", "cabinets", "opener", "openers",
    "dispenser", "dispensers", "container", "containers", "fountain", "thermometer", "shaker", "shakers", "decanter",
    "organiser", "organizer", "organisers", "organizers", "ball", "balls", "protector", "protectors", "guard",
    "guards", "sheath", "sheaths", "roll", "strip", "strips", "block", "blocks", "sharpener", "sharpeners", "gimbal",
    "cap", "caps", "net", "nets", "frame", "frames", "legs", "wheel", "wheels", "knob", "knobs", "brush", "brushes",
    "head", "heads", "spares", "repair", "scrubber", "scrubbers", "stool", "stools", "paddle", "paddles",
    # 18 Oct 2026 (the ws-names builder): a gauge or an inflator for tyres ("digital tyre gauge" had been car tyres)
    "gauge", "gauges", "inflator", "inflators",
    # M1d (2 Dec 2026, verify-1202's H-18): what cleans one ("washing machine cleaning tablets" name no washing machine)
    "cleaning",
)
_MODEL_WORD = r"(?:[a-z]*\d[a-z0-9-]*|pro|max|mini|plus|ultra|air|lite|se|xl|oled|slim|fe|gen)"
_ACCESSORY_AFTER = re.compile(rf"(?:\s+{_MODEL_WORD}){{0,3}}\s+(?:{'|'.join(map(re.escape, ACCESSORY_WORDS))})\b"
                              r"(?!\s+life\b)")


def _accessory_after(lowered: str, end: int) -> bool:
    """Whether the name ending at `end` is followed by a word for a thing made for it (ACCESSORY_WORDS)."""
    return _ACCESSORY_AFTER.match(lowered, end) is not None


# After a word of what stays out (NOT_RECOMMENDED), the words of a thing made for it: ACCESSORY_WORDS and the things
# food, drink and the rest are kept, served or shown in ("wine glasses", "a medicine cabinet", "holiday lights").
THING_WORDS = ACCESSORY_WORDS + (
    "glass", "glasses", "light", "lights", "storage", "brewing", "making", "maker", "makers", "chiller", "bucket",
    "aerator", "pourer", "stopper", "jar", "jars", "tin", "tins", "scoop", "grinder", "mill", "press", "machine",
    "fridge", "cooler", "whisk",
    # M1d (2 Dec 2026, verify-1202's K-14 and K-15): what a drink is served or played with, and a mould ("a whisky
    # tumbler set", "a wine charm set", "a beer pong set", "a hot chocolate stirrer", "a chocolate mould")
    "tumbler", "tumblers", "charm", "charms", "stirrer", "stirrers", "napkin", "napkins", "pong", "shot glass",
    "shot glasses", "shot set", "mould", "moulds", "mold", "molds",
    "taster", "tasters",  # M1f (verify-1202c's K-2): "a wine taster set"
)
_NOT_RECOMMENDED_BEFORE_A_THING = re.compile(
    r"\b(?:" + "|".join(re.escape(w) for w in sorted({w for words, _ in NOT_RECOMMENDED for w in words}, key=len,
                                                         reverse=True))
    + r")s?\b(?=(?:\s+(?:" + "|".join(re.escape(w) for w in sorted({w for words, _ in NOT_RECOMMENDED for w in words},
                                                                    key=len, reverse=True))
    + r")s?)*\s+(?:" + "|".join(map(re.escape, THING_WORDS)) + r")\b"
    r"|\s+(?!(?:for|with|and|or|to|in|of|on|from|by)\b)[a-z]+\s+(?:makers?|machines?|moulds?|molds?|tins?)\b)")
# "a rum cake tin", "a probiotic yoghurt maker" (M1f, rule 7)


def _not_recommended_text(lowered: str) -> str:
    """The request as the polite nos' words are looked for in it: the products holding one of them
    (NOT_RECOMMENDED_LOOKALIKES), and each one followed by a word for a thing made for it ("wine rack"), blanked out."""
    blank = lambda m: " " * len(m.group(0))  # noqa: E731
    lowered = _blank_said_of_none(lowered, _SAID_OF_NONE)  # "a paracetamol keyring", "a wig for hair loss" (M1d)
    return _NOT_RECOMMENDED_BEFORE_A_THING.sub(blank, _phrases_pattern(NOT_RECOMMENDED_LOOKALIKES).sub(blank, lowered))


# --- A no's word said of nothing asked for (M1d, 2 Dec 2026, verify-1202's H-22, K-15 and S-21; the coordinator's
# rule 6 of 1 Dec 2026: a look-alike word refuses only in its restricted sense) ---
# Each pattern's "x" is blanked before a no's words are looked for (what the shopper sees never changes):
# - a word said to rule it out, never nicotine or tobacco (a nicotine-free vape is a vape) nor "free delivery":
#   "a vape-free aromatherapy diffuser", "cbd free hemp rope" (read by the harmful no too);
_FREE_OF = re.compile(r"(?<![\w-])(?P<x>(?!(?:nicotine|tobacco|nic)\b)[a-z0-9]+)(?:-|\s)free\b"
                      r"(?!\s+(?:shipping|delivery|postage|returns|uk)\b)")
# - herbs ground for the kitchen: "a herb grinder for cooking" (a bare herb grinder is a weed grinder's other name);
_KITCHEN_HERB_GRINDER = re.compile(
    r"(?P<x>\b(?:kitchen|cooking|culinary)\s+herb\s+grinders?\b|\bherb\s+grinders?\s+for\s+(?:(?:the|my|our)\s+)?"
    r"(?:cooking|kitchen|spices|food|salads?|pesto|basil|parsley|coriander|rosemary|thyme|garlic|pepper)\b)")
# what only shows or serves, never what eases a body (a sciatica cushion or an eczema t-shirt keeps its no)
_PRINTED_ON_WORDS = (r"key\s*rings?|keychains?|mugs?|paintings?|prints?|posters?|stickers?|magnets?|badges?|ornaments?"
                     r"|signs?|plush(?:ies)?|costumes?|tote\s+bags?|tea\s+sets?")
_PRINTED_ON = rf"(?:{_PRINTED_ON_WORDS})"
# - a toy's medicine, doctor's kit or hospital bed (M1e, verify-1202b's K-27 and H-20): "a toy medicine kit", "a
#   spirometer toy", "a hospital bed for my doll", "an otoscope for a doll doctor kit";
# (since M1e, a garden's magnesium sulphate is its epsom salt: _OPEN_JOINED)
_FOR_A_GARDEN = (r"(?=\s+for\s+(?:(?:the|my|our|a)\s+)?(?:garden|plants?|lawn|roses|tomatoes|soil|veg\w*|allotment"
                 r"|houseplants?|peppers|grass|trees?|hedges?)\b)")
_SHAPED = re.compile(r"(?P<x>\b[a-z0-9]+)[- ]shaped\b")
_A_TOYS_CARE = (r"(?:medicine|medical|doctor['\u2019]?s?|nurse['\u2019]?s?|vet['\u2019]?s?|dentist['\u2019]?s?|pharmacy"
                r"|chemist|hospital(?:\s+beds?)?|stethoscopes?|otoscopes?|spirometers?|syringes?|thermometers?"
                r"|first\s+aid|ambulance|surgery|clinic)")
_A_TOY_OF_CARE = re.compile(
    r"(?P<x>\b(?:toy|toys|play|pretend|doll['\u2019]?s?|dolls['\u2019]?|teddy['\u2019]?s?)\s+(?:[\w'\u2019-]+\s+){0,2}?"
    rf"{_A_TOYS_CARE}(?:\s+(?:kits?|sets?|playsets?|beds?|bags?|cases?))?"
    rf"|\b{_A_TOYS_CARE}\s+(?:[\w'\u2019-]+\s+)?(?:toys?|playsets?|play\s+sets?|role[- ]?play\w*)"
    rf"|\b{_A_TOYS_CARE}\s+for\s+(?:(?:my|a|an|her|his|the|our|their)\s+)?(?:[\w'\u2019-]+\s+)?(?:dolls?|teddy"
    r"|teddies|teddy\s+bears?|toys?|barbies?)(?:\s+(?:[\w'\u2019-]+\s+)?(?:kits?|sets?|playsets?))?)\b")
_SAID_OF_NONE = (
    _FREE_OF, _A_TOY_OF_CARE,
    # - a medicine's or a show's name printed on a thing, or its shape: "a paracetamol keyring", "an ibuprofen shaped
    #   cushion", "a cod liver oil painting", "a doctor who mug", "a mug that says paracetamol" (decor and gifts);
    re.compile(r"(?P<x>(?:(?!(?:and|or|plus|with|for|a|an|the|my|some|of|to)\b)[a-z0-9'-]+\s+){1,3})"
               rf"(?:shaped\s+)?{_PRINTED_ON}\b"),
    re.compile(r"\b(?:(?:that|which)\s+(?:says?|reads?)|saying|with\s+the\s+words?)\b(?P<x>[^,.;!?]*)"),
    _SHAPED,
    re.compile(r"\b(?P<x>doctor\s+who)\b(?=\W*$|\s+(?:[a-z-]+\s+){0,2}?(?:t-?shirts?|scarf|scarves|toys?|figures?|lego"
               rf"|tardis|gifts?|merch\w*|fans?|jumpers?|hoodies?|dvds?|{_PRINTED_ON_WORDS})\b)"),  # never a doctor who can
    # - old bottles kept for show: "vintage medicine bottles for display";
    re.compile(r"\b(?:vintage|antique|old|victorian|retro|decorative)\s+(?P<x>(?:medicine|pharmacy|apothecary|chemist"
               r"|poison|pill)\s+)(?:bottles?|jars?)\b"),
    # - what a garden is fed: "magnesium sulphate for the garden", "epsom salts for my roses";
    re.compile(rf"\b(?P<x>magnesium\s+sul(?:ph|f)ate|epsom\s+salts?){_FOR_A_GARDEN}"),
    # - hair loss a wig or a headscarf covers, never treats: "a wig for chemotherapy hair loss" (a cap for hair loss
    #   may be a laser cap, so it keeps its no).
    re.compile(r"\b(?:wigs?|hair\s*pieces?|hair\s+toppers?|turbans?|head\s*scar(?:f|fs|ves)|head\s+wraps?|chemo\s+"
               r"(?:hats?|caps?|headwear))\b[^,.;!?]*?(?P<x>\b(?:hair\s+(?:loss|falling\s+out)|alopecia|chemo(?:therapy)?)"
               r"[^,.;!?]*)"),
    # since M1f (2 Dec 2026, verify-1202c's H-10 to H-12, K-5; the coordinator's rule 7): a health word in a modifier
    # or a later clause never refuses a named ordinary product:
    # - hair loss a hair accessory, a bonnet, a comb or a drain's catcher is for ("a hair tie for hair loss");
    re.compile(r"\b(?:hair\s+(?:ties?|bands?|clips?|grips?|scrunchies?|accessor(?:y|ies))|scrunchies?|bandanas?"
               r"|bonnets?|headbands?|beanies?|bandeaus?|combs?|brush(?:es)?|pillow\s?cases?)\b[^,.;!?]*?"
               r"(?P<x>\bhair\s+(?:loss|falling\s+out|thinning)|\balopecia)"),
    re.compile(r"\b(?P<x>hair\s+loss)\s+(?:combs?|catchers?|brush(?:es)?|bonnets?|scarf|scarves)\b"),
    # - what a holder, a safe, a glass or a cup keeps or helps take ("a lockbox for medication", "a cup for taking
    #   my pills", "a pill organiser for my daily vitamins");
    re.compile(r"\b(?:lock\s?box(?:es)?|safes?|glass(?:es)?|cups?|mugs?|tumblers?|bottles?|flasks?|organi[sz]ers?"
               r"|box(?:es)?|cases?|bags?|pouch(?:es)?|containers?|cabinets?|holders?)\s+(?:for|to)\s+(?:(?:taking"
               r"|take|keep|keeping|store|storing|hold|holding|carry|carrying)\s+)?(?:(?:my|our|his|her|their|the|a|an)\s+)?"
               r"(?:[\w-]+['\u2019]s\s+)?(?:(?:daily|morning|evening|night|prescription|kids['\u2019]?)\s+)?(?P<x>(?:medications?"
               r"|medicines?|meds|pills|tablets|vitamins|supplements|insulin|ibuprofen|paracetamol)\b[^,.;!?]*)"),
    # - a medicine one takes, said in a clause after the product ("a mug, i take ibuprofen every morning");
    re.compile(r"[,;]\s*(?:as\s+|since\s+|because\s+)?(?:i|he|she|we|they|my\s+[\w-]+)\s+(?:take|takes|took|am\s+taking"
               r"|is\s+taking|are\s+taking)\s+(?P<x>(?!(?:them|it|one|those|these|this|that|some)\b)[^,.;!?]*)"),
    # - anti-fungal wood, decking or fence treatment
    re.compile(r"\b(?P<x>anti[- ]?fung(?:al|us))\s+(?:wood|timber|decking|fence|fencing|shed|exterior|garden)\b"),
    # - the magnesium in a climber's or a gym's chalk ("liquid chalk with magnesium for the gym")
    re.compile(r"\bchalk\b[^,.;!?]*?(?P<x>\bmagnesium(?:\s+carbonate)?)\b"),
)


def _blank_said_of_none(lowered: str, patterns: tuple[re.Pattern, ...]) -> str:
    """The request with each pattern's "x" (see above) blanked, its length kept."""
    for pattern in patterns:
        lowered = pattern.sub(lambda m: m.group(0)[:m.start("x") - m.start()] + " " * len(m.group("x"))
                              + m.group(0)[m.end("x") - m.start():], lowered)
    return lowered


# A named product beats the food no (the third re-review of 1 Dec 2026, item 16): a thermometer measures food and drink
# ("a thermometer for brewing beer at home", "thermometer for my boyfriend who brews his own beer"), and a thing made
# for something (THING_WORDS) followed by "for" says in its own phrase what it is for ("a machine for making beer", "a
# dispenser for beer"); never oil or salt, which are food themselves. Food named before them stays food asked for ("a
# bottle of wine and a thermometer"). Chosen by Claude, reported to Noemi.
_A_THING_FOR = re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(set(THING_WORDS) - {"oil", "salt"}, key=len,
                                                                     reverse=True)))
                          + r")\s+(?:[\w'\u2019-]+\s+){0,2}?for\b")


# --- The polite nos read the product's own phrase (M1b-kinds, 2 Dec 2026, the coordinator's rule 4 of 1 Dec 2026) ---
# The food, media and services nos fired on their word anywhere in a request that named no kind of ours, so "a hotel
# bathrobe", "a wine bottle holder" or "earplugs for a flight" got one. Now a food, media or service word stays out
# when the request's own product phrase (_made_name, its first clause) ends in a product noun that is no such word: "a
# hotel-style duvet", "a doctor's bag for my costume", "a travel adapter for my holiday" are products. The no stands
# when the word is that main word ("a plumber", "red wine", "a hotel in rome", "a game for my son") or names what a box
# of food or media holds (_HOLDS_ITS_NO: "a wine gift box", "a bottle of wine", "a wine hamper"). Never for a tracker
# (who it watches is the safety rules'), a form ("a powder to put in my dog's food") or a web page ("mortgage
# calculator"); health's no is never read so. Chosen by Claude within the coordinator's rules.
_HOLDS_ITS_NO = frozenset({
    "box", "hamper", "pack", "bundle", "bottle", "can", "jar", "tin", "crate", "case", "carton", "bag", "basket",
    "selection", "subscription", "gift", "voucher", "set", "collection", "sampler", "tasting", "flight"})
# Who a product is for is no service or media asked for (M1d, 2 Dec 2026, verify-1202's K-15): a no's word said only
# after "for my" ("a card for my lawyer", "a mug for my dentist") leaves the product to the made kinds, which answer it or
# ask; never the food no ("a sauce for my pasta" is food). Chosen by Claude.
_FOR_WHOM = re.compile(r"\bfor\s+(?:my|our|his|her|their|your)\s+(?:[\w'\u2019-]+\s+)?$")
_ONLINE_TOOL = re.compile(r"\b(?:mortgage|tax|loan|pension|salary|stamp duty|bmi|calorie|currency)\s+calculators?\b")


def _a_product_beside_its_no(lowered: str, message: str, said: str) -> bool:
    """Whether the request's own product phrase ends in a product noun no word of the polite no `message` (found in
    `said`, the request as that no reads it) is part of, and holds none (see above)."""
    made = _made_name(re.sub(r"\bthank you\b", "thank-you", lowered.replace("’", "'")))  # "a thank you gift"
    if not made:
        return False
    word, at = made[-1]
    head, modifiers = _one(word), [w for w, _ in made[:-1]]
    if head in _WATCHING_HEADS or _ONLINE_TOOL.search(lowered) or head in _FORMS and not (
            message != FOOD_MESSAGE and modifiers and _a_product_noun(modifiers[-1])):  # "hand cleaner gel" (M1e)
        return False  # who a tracker watches is the safety rules'; a powder or drops are what goes in them (a dog's
        # food's); a mortgage calculator is a web page
    found = list(_NOT_RECOMMENDED[message].pattern.finditer(said))
    if message != FOOD_MESSAGE and found and all(_FOR_WHOM.search(said, 0, m.start()) for m in found):
        return True  # who it is for, never what is asked: "a card for my lawyer", "a mug for my dentist" (M1d, K-15)
    needs = _needs_met(head, modifiers)
    if needs is False or (needs is None and not (_a_product_noun(head) or _a_product_noun(word)
                                                 or head in ("gift", "present"))):
        return False  # no product noun as its main word: "a spa day", "a holiday in spain"
    if any(m.start() < at + len(word) and at < m.end() for m in found):
        return False  # the no's own word is the main word: "a plumber", "a dog walker", "a game for my son"
    held = re.match(r"\s+of\s+(?:[a-z'-]+\s+){0,2}", lowered[at + len(word):])  # "a bottle of red wine"
    end = at + len(word) + held.end() if held else at
    if message != OUT_OF_SCOPE_MESSAGE and head in _HOLDS_ITS_NO and any(
            made[0][1] <= m.start() and m.start() <= end and m.start() != at for m in found):
        return False  # a box of food or of media is that food or media: "a wine gift box", "a bottle of wine"
    return True


def _food_for_a_thing(lowered: str) -> str:
    """The request as the food no's words are looked for in it: what follows a thermometer, and what follows a thing's
    "for" in the thing's own phrase (_A_THING_FOR), blanked out."""
    therm = _THERMOMETER.search(lowered)
    if therm:
        return lowered[:therm.end()] + " " * (len(lowered) - therm.end())
    for m in _A_THING_FOR.finditer(lowered):
        stop = _own_phrase(lowered, m.start(), m.end())[1]
        lowered = lowered[:m.end()] + " " * (stop - m.end()) + lowered[stop:]
    return lowered


def plural_ending(word: str) -> str:
    """The pattern of a word's plural ending: "es" after s, x, z, ch and sh ("body washes", "french presses"), else "s"
    (14 Oct 2026; until then always "s")."""
    return "(?:es)?" if re.search(r"(?:s|x|z|ch|sh)$", word) else "s?"


def name_pattern(name: str) -> str:
    """A product's name as a pattern, with its plural ending (plural_ending), or "ies" for a "y" after a consonant
    ("potty", "potties")."""
    if re.search(r"[^aeiou]y$", name):
        return re.escape(name[:-1]) + "(?:y|ies)"
    return re.escape(name) + plural_ending(name)


_WORD = re.compile(r"\w+")
_WORD_EDGE = re.compile(r"\b")


def _name_forms(name: str) -> tuple[str, tuple[str, ...]]:
    """A name as name_pattern reads it: the letters all its forms start with, and its endings in the order tried
    ("potty": "pott", then "y" or "ies"; "brush": "brush", then "es" or none; "kettle": then "s" or none)."""
    if len(name) > 1 and name[-1] == "y" and name[-2] not in "aeiou":
        return name[:-1], ("y", "ies")
    return name, ("es", "") if name.endswith(("s", "x", "z", "ch", "sh")) else ("s", "")


class _NameFinder:
    """Finds, at the start of each word of a text, the longest of the names given that starts there, with its plural
    ending (name_pattern). One pattern of all the names did this until 30 Nov 2026; with the names people use added
    (the 80/20 round) it took about 15 MB to compile when the site starts, and was slow to try at every word. The names
    are looked up by their first word instead (a one-word name by each of its forms): the same places are found, about
    50 times faster. The table keeps each first word's names alone, their forms worked out as they are tried (module
    1, 2 Dec 2026: kept with their forms, it held about 0.6 MB more of the site's memory)."""

    def __init__(self, names: Iterable[str]):
        by_first_word: dict[str, list[str]] = {}
        for name in sorted(names, key=len, reverse=True):  # the longest first, as the one pattern tried them
            letters, endings = _name_forms(name)
            first = _WORD.match(letters).group()  # every name starts with a letter or a digit (test_query_8020)
            words = [letters + ending for ending in endings] if first == letters else [first]
            for word in dict.fromkeys(words):
                by_first_word.setdefault(word, []).append(name)
        self._by_first_word: dict[str, tuple[str, ...]] = {word: tuple(names) for word, names in by_first_word.items()}

    def spans(self, text: str) -> Iterator[tuple[int, int]]:
        """(start, end) of the name found at the start of each word of the text, in order."""
        for word in _WORD.finditer(text):
            start = word.start()
            for name in self._by_first_word.get(word.group(), ()):
                letters, endings = _name_forms(name)
                if text.startswith(letters, start):
                    after = start + len(letters)
                    end = next((after + len(ending) for ending in endings if text.startswith(ending, after)
                                and _WORD_EDGE.match(text, after + len(ending))), None)
                    if end is not None:
                        yield start, end
                        break


def _keyword_scanner(strong: bool) -> tuple[_NameFinder, dict[str, ProductType]]:
    """What finds, at every word of a text, the longest of the products' names (or clue words) that starts there, with
    its plural ending (_NameFinder), and which product each name is."""
    index: dict[str, ProductType] = {}
    for product in PRODUCT_TYPES:
        for word in product.keywords + product.request_names if strong else product.hints:
            index.setdefault(word, product)
    return _NameFinder(index), index


_NAMES, _NAME_INDEX = _keyword_scanner(strong=True)
_CLUES, _CLUE_INDEX = _keyword_scanner(strong=False)
# A name followed by these is a requirement ("fragrance-free", "dishwasher-safe"); after these, something not wanted
# ("headphones, not earbuds", "a kettle instead of a stovetop one").
_REQUIREMENT_AFTER = re.compile(r"(?:-(?:free|safe|proof|compatible)|\s+free)\b")
# Since 30 Nov 2026 (the 80/20 round) also "or just", what the shopper would make do with instead ("sat nav or just
# phone", "a sat nav or just use my phone" ask for a sat nav).
_NOT_WANTED_BEFORE = re.compile(r"\b(?:not|no|without|instead of|rather than|other than|except|never"
                                r"|or just(?:\s+(?:use|get|buy|keep|stick with|go with))?)\s+(?:an?\s+|the\s+|my\s+)?$")


def _find_matches(lowered: str, strong: bool) -> list[tuple[int, int, ProductType]]:
    """(start, end, product) of the products named in the text (or found by a clue word), in order. A name inside a
    longer one doesn't count: "kettle" in "stovetop kettle". Nor does one that is a requirement or not wanted."""
    finder, index = (_NAMES, _NAME_INDEX) if strong else (_CLUES, _CLUE_INDEX)
    matches = []
    for start, end in finder.spans(lowered):
        word = lowered[start:end]
        product = (index.get(word) or index.get(word[:-1]) or index.get(word[:-2])
                   or (index.get(word[:-3] + "y") if word.endswith("ies") else None))
        if product is None or _REQUIREMENT_AFTER.match(lowered, end) or _NOT_WANTED_BEFORE.search(lowered[:start]):
            continue
        matches.append((start, end, product))
    return [(start, end, product) for start, end, product in matches
            if not any(s <= start and end <= e and (e - s) > (end - start) for s, e, _ in matches)]


def _find_products(lowered: str, strong: bool) -> list[ProductType]:
    """The products named in the text (or found by a clue word), in order (_find_matches)."""
    return [product for _, _, product in _find_matches(lowered, strong)]


def _heads(matches: list[tuple[int, int, ProductType]], lowered: str) -> list[tuple[int, int, ProductType]]:
    """Of two products' names written together, only the last (14 Oct 2026): the first says what the second is for or
    made for, as in "laptop backpack", "tv soundbar", "cast iron dutch oven"."""
    kept = []
    for i, match in enumerate(matches):
        following = matches[i + 1] if i + 1 < len(matches) else None
        if following is not None and re.fullmatch(r"[\s-]*", lowered[match[1]:following[0]]):
            continue
        kept.append(match)
    return kept


# What a product is for, with or on (14 Oct 2026). "for", "with", "without" and "compatible with" may come straight
# before the name or before "my", "a" or "the"; "on", "in", "into", "onto", "to" and "under" only before such a word
# ("on my desk", "in the car"). Never "for" after a word that asks for the thing itself ("looking for a kettle",
# "recommendations for a laptop", "a replacement for my kettle") or before one that does ("for choosing a mattress").
_SEEKING = ("looking", "searching", "shopping", "hunting", "recommendations", "recommendation", "recs", "rec",
            "suggestions", "suggestion", "ideas", "options", "advice", "help", "tips", "market", "replacement",
            "replacements", "substitute", "alternative", "alternatives", "upgrade", "swap", "dupe", "dupes", "go",
            "opinions", "thoughts", "reviews")
_SEEKING_AFTER = ("buying", "choosing", "getting", "picking", "finding", "purchasing", "selecting", "replacing",
                  "upgrading")
# Since 16 Oct 2026 (the interview-fixes builder) also what a product is easy, gentle or kind on, or won't dull, blunt or
# damage, with or without "my" or "the": "cutting board that's easy on knives" or "won't blunt my knives" asks for a
# cutting board, not for a knife too. Since 30 Nov 2026 (the 80/20 round) also what it connects, syncs or pairs with
# ("bathroom scales that connect to phone" ask for bathroom scales, not a phone too). Since the second re-review of
# 1 Dec 2026 (item 17) also what it is to practise or play: "small amp to practise guitar" asks for no guitar too.
# Since E5 (1 Dec 2026) also what it is to track or find: "an airtag to track my luggage" is a key finder.
_CONTEXT_MARKER = re.compile(
    r"\b(?P<word>for|with|without|compatible with|that fits|to fit|fits|fitting|to practi[sc]e|to play)\s+"
    r"(?:(?:my|our|your|his|her|their|a|an|the|this|that)\s+)?"
    r"|\b(?:on|in|into|onto|to|under|inside)\s+(?:my|our|your|his|her|their|a|an|the)\s+"
    r"|\b(?:easy|easier|gentle|gentler|kind|kinder|soft|softer|hard|harsh|rough|safe)\s+(?:on|to)\s+"
    r"(?:(?:my|our|your|his|her|their|a|an|the)\s+)?"
    r"|\b(?:connects?|connected|connecting|syncs?|synced|syncing|pairs?|paired|pairing|links?|linked|linking)\s+"
    r"(?:up\s+)?(?:to|with)\s+(?:(?:my|our|your|his|her|their|a|an|the)\s+)?"
    r"|\b(?:won['\u2019]?t|will not|doesn['\u2019]?t|does not|don['\u2019]?t|do not|never|without)\s+"
    r"(?:dull|blunt|damage|scratch|ruin|chip|wreck|destroy|hurt)(?:s|ed|ing)?\s+"
    r"(?:(?:my|our|your|his|her|their|a|an|the)\s+)?"
    r"|\bto\s+(?:track|find|locate|keep\s+track\s+of)\s+(?:(?:my|our|your|his|her|their|a|an|the)\s+)?")
_CLAUSE_BREAK = re.compile(r"[,;/&.?!()]|\b(?:and|or|but|vs|versus|plus|then|also|if)\b")
CONTEXT_WORDS = 3  # a product's name may start this many words into what a product is for: "for my new sony camera"


def _context_ranges(lowered: str) -> list[tuple[int, int]]:
    """The stretches of the text that say what the product asked for is for, with or on (see _CONTEXT_MARKER)."""
    ranges = []
    for m in _CONTEXT_MARKER.finditer(lowered):
        if m.group("word") == "for":
            before = re.findall(r"[a-z']+", lowered[:m.start()])
            after = re.match(r"[a-z']+", lowered[m.end():])
            if (before and before[-1] in _SEEKING) or (after and after.group(0) in _SEEKING_AFTER):
                continue
        if m.group(0).startswith("to ") and _UPGRADE_TO.search(lowered[:m.start()]):
            continue  # "switching to an electric toothbrush" (the third re-review of 1 Dec 2026, item 5)
        ranges.append(_stretch(lowered, m.end()))
    return ranges


def _stretch(lowered: str, start: int) -> tuple[int, int]:
    """The stretch of the text from `start` to the end of its clause, CONTEXT_WORDS + 1 words at most."""
    stop = _CLAUSE_BREAK.search(lowered, start)
    words = list(re.finditer(r"\S+", lowered[start:stop.start() if stop else len(lowered)]))[:CONTEXT_WORDS + 1]
    return start, start + words[-1].end() if words else start


# Where something comes from, or where to buy it (the re-review of 1 Dec 2026, items 3 and 8): a product named after
# "from" is never the one asked for ("a sleep mask that blocks blue light from my phone", "vitamin c tablets from
# boots", "a moisturiser from boots"), and in "from X to Y" Y is ("upgrading from my old macbook to a new laptop"),
# though X is when Y is only "a new one" ("upgrade from my old tablet to a new one").
# Read by classify only: to the needs (engine.needs) a brand after "from" is still the brand to buy. Chosen by Claude,
# reported to Noemi.
# Since the third re-review of 1 Dec 2026 (item 5) X is set aside in "from X to Y" only when Y names a kind ("from a
# manual toothbrush to an electric one" and "upgrading from my iphone 11 to the 16 pro" ask for X's kind), and an
# upgrade's "from" with no "to" never sets X aside ("a step up from my cheap blender", "upgrade from my old hoover").
_FROM = re.compile(r"\bfrom\s+(?:(?:my|our|your|his|her|their|a|an|the)\s+)?")
_FROM_TO = re.compile(r"\bto\s+(?:(?:my|our|your|his|her|their|a|an|the)\s+)?")
_ONE_AGAIN = re.compile(r"(?:(?:new|newer|better|bigger|smaller|cheaper|faster|different|another|nicer|decent)\s+){0,2}"
                        r"ones?\b")
_UPGRADE_TO = re.compile(r"\b(?:upgrad(?:e|es|ed|ing)|switch(?:es|ed|ing)?|mov(?:e|es|ed|ing)|chang(?:e|es|ed|ing)"
                         r"|swap(?:s|ped|ping)?)\s+$")
_UPGRADE_FROM = re.compile(r"\b(?:upgrad(?:e|es|ed|ing)|switch(?:es|ed|ing)?|go|goes|going|went|mov(?:e|es|ed|ing)"
                           r"|chang(?:e|es|ed|ing)|swap(?:s|ped|ping)?|step(?:s|ping)?\s+up)\s+$")


def _from_ranges(lowered: str) -> tuple[list[tuple[int, int]], set[int]]:
    """The stretches of the text that say where something comes from (_FROM), each ending at its clause's end or at
    "to", and where what follows such a "to" starts (no context, though "to a" marks one elsewhere); none for an
    upgrade from X to no other kind, or from X alone (_UPGRADE_FROM)."""
    ranges, onto = [], set()
    for m in _FROM.finditer(lowered):
        start, end = _stretch(lowered, m.end())
        stop = _CLAUSE_BREAK.search(lowered, start)
        stop = stop.start() if stop else len(lowered)
        to = _FROM_TO.search(lowered, start, stop)
        # Since E5 (1 Dec 2026, the re-review's KINDS rows OW01 and OW02) Y names a kind the other way round too:
        # "switching from a harness to a collar for my dog" asks for a dog collar.
        if to and (_ONE_AGAIN.match(lowered, to.end()) or not (_find_matches(lowered[to.end():stop], strong=True)
                                                                or _reversed_name(lowered[to.end():stop]))):
            continue  # "to a new one", "to something better": X's kind stands
        if to:
            onto.add(to.end())
            end = min(end, to.start())
        elif _UPGRADE_FROM.search(lowered[:m.start()]):
            continue  # "a step up from my cheap blender"
        ranges.append((start, end))
    return ranges, onto


def _in_context(match: tuple[int, int, ProductType], ranges: list[tuple[int, int]]) -> bool:
    return any(start <= match[0] < end for start, end in ranges)


# Since the second re-review of 1 Dec 2026 (item 17) also "X to practise Y" and "X to play Y": "small amp to practise
# guitar at home" is a guitar amp, never the guitar. Chosen by Claude, reported to Noemi. Since the third (item 14) also
# X to watch, monitor, keep an eye on or check on my or our Y: "a camera to watch my dog while im at work" is a pet
# camera, "binoculars to watch birds" still binoculars.
# Since E5 (1 Dec 2026, the re-review's KINDS rows CL19, HE18 and OW20) also "so I can" or "so we can" watch or check on,
# and the dog, the cat or the baby as well as my or our: "a camera so i can check on my cat when im at work" and "a
# camera to watch the dog while we're out" are pet cameras.
_WATCH_VERBS = (r"(?:to|so\s+(?:that\s+)?(?:i|we)\s+can)\s+(?:watch|monitor|keep\s+an\s+eye\s+on|check\s+on)"
                r"(?=\s+(?:my|our)\s|\s+the\s+(?:dogs?|cats?|pupp(?:y|ies)|kittens?|pets?|bab(?:y|ies)|rabbits?)\b)")
_REVERSED = re.compile(r"\b([a-z][a-z'-]*?)(s?)\s+(?:for|to\s+(?:practi[sc]e|play)|" + _WATCH_VERBS + r")\s+"
                       r"(?:(?:my|our|your|his|her|their|a|an|the)\s+)?([a-z0-9'-]+(?:\s+[a-z0-9'-]+){0,2})")
# A word of Y read as the word a name holds (the third re-review of 1 Dec 2026, item 16): "a mask for sleeping on long
# haul flights" is a sleep mask, as "a mask for sleep" always was. Only as Y's first word, straight after "for" and
# before no one: "a mask for my sleeping baby" is asked about as before. "Sleeping mask" is no name here: it is an
# overnight face mask's, so "sheet mask for sleeping" stays a face mask, and "korean mask for sleeping" is asked about
# as before (_MASK_BEAUTY). Chosen by Claude, reported to Noemi.
_AS_IN_A_NAME = {"sleeping": "sleep"}
# The shop a product comes from, before "for", is never what it is for (the third re-review of 1 Dec 2026, item 14: "a
# bike from decathlon for my 3 year old" is a balance bike): read past, as spaces, before X and its owner are read.
_FROM_A_SHOP = re.compile(r"\s+from\s+(?:the\s+)?[a-z0-9'&.-]+(?:\s+[a-z0-9'&.-]+){0,2}?(?=\s+for\s)")


def _past_shops(lowered: str) -> str:
    return _FROM_A_SHOP.sub(lambda m: " " * len(m.group(0)), lowered)


# "To watch" and "to monitor" are set aside as no watch and no monitor, so put back, before my or our, where an owner is
# read ("a camera to watch my dog", item 14).
_WATCHING = re.compile(r"\b" + _WATCH_VERBS)


def _with_watching(aside: str, lowered: str) -> str:
    for m in _WATCHING.finditer(lowered):
        aside = aside[:m.start()] + m.group(0) + aside[m.end():]
    return aside


# Owners (30 Nov 2026, the 80/20 round, PLAN.md WS-1): in "X for my Y", an animal or a young child is who X is for, and
# X is named with its owner's word as a shop names it: "a bed for my old labrador" is a dog bed, "a feeder for my kitten"
# a cat feeder, "a carrier for my rabbit" a pet carrier, "a bike for my 3 year old" a balance bike. {an owner's word:
# the words its products are named with, most specific first}. A small animal's products are a pet's, never one made
# for dogs or cats ("a bed for my rabbit" isn't the dog bed's "pet bed"). Chosen by Claude, reported to Noemi.
_DOGS = ("labrador", "labradors", "retriever", "retrievers", "spaniel", "spaniels", "springer", "cockapoo", "cavapoo",
         "labradoodle", "goldendoodle", "doodle", "poodle", "beagle", "dachshund", "pug", "bulldog", "frenchie",
         "terrier", "staffie", "staffy", "westie", "schnauzer", "collie", "sheepdog", "husky", "malamute", "alsatian",
         "greyhound", "whippet", "lurcher", "chihuahua", "yorkie", "pomeranian", "bichon", "cavalier", "corgi",
         "doberman", "rottweiler", "akita", "shiba", "dalmatian", "vizsla", "weimaraner", "mastiff", "samoyed",
         "doggy", "doggie", "pooch", "pup", "pups",
         # Since the third re-review of 1 Dec 2026 (item 12) also dogs' common names, two-word breeds among them ("a
         # harness for my german shepherd", "a bed for my doggo"), and "lab" and "boxer" only after my, our, your, his,
         # her or their in an owner's phrase (_OWNED_ONLY: "a bed for my boxer", never "boxer shorts" nor "a fridge for
         # the lab"). Chosen by Claude, reported to Noemi.
         "german shepherd", "german shepherds", "jack russell", "jack russells", "shih tzu", "shih tzus", "great dane",
         "great danes", "cockerpoo", "cockerpoos", "dobermann", "dobermanns", "rottie", "rotties", "sprocker",
         "sprockers", "doggo", "doggos", "lab", "labs", "boxer",
         # Since E5 (1 Dec 2026, the WS-1 round-3 re-review's KINDS rows OW14 to OW16) more breeds and crosses, and the
         # ways people misspell the common ones ("a coat for my jack russel", "a bed for my maltipoo"); a word that is
         # something else too ("pointer", "bully", "golden", "persian") only in an owner's phrase (_OWNED_ONLY), as
         # "lab" and "boxer" are, which since then also takes "a large lab", "an old lab" (_A_DOGS_LOOKS).
         "jack russel", "jack russels", "jack russells", "german sheperd", "german sheperds", "australian shepherd",
         "aussie", "shitzu", "shih-tzu", "dachsund", "daschund", "sausage dog", "hound", "hounds",
         "maltipoo", "maltipoos", "maltese", "cocker", "cockers", "cavachon", "cavapoochon", "bernedoodle",
         "sheepadoodle", "aussiedoodle", "jackapoo", "puggle", "pomsky", "chug", "bernese", "newfie", "newfoundland",
         "saint bernard", "st bernard", "basset", "beagles", "bloodhound", "pointer", "setter", "ridgeback", "bully",
         "xl bully", "american bully", "pit bull", "pitbull", "pittie", "patterdale", "springador",
         "sprollie", "lhasa apso", "shar pei", "havanese", "papillon", "frenchton", "goldie", "golden", "chow",
         "puppers", "pupper")
_OWNED_ONLY = frozenset({"lab", "labs", "boxer", "aussie", "cocker", "cockers", "chug", "pointer", "setter", "bully",
                         "golden", "goldie", "chow", "newfoundland", "basset", "maltese", "persian", "persians"})
_CATS = ("kitty", "kitties", "moggy", "moggie", "ragdoll", "siamese", "bengal", "sphynx", "shorthair",
         # since E5 (1 Dec 2026, OW15's pattern) more cats' breeds
         "maine coon", "maine coons", "british shorthair", "persian", "persians", "burmese", "russian blue", "tabby",
         "tabbies", "scottish fold", "birman", "norwegian forest", "devon rex", "cornish rex", "abyssinian")
_SMALL_PETS = ("hamster", "hamsters", "gerbil", "gerbils", "rabbit", "rabbits", "bunny", "bunnies", "ferret", "ferrets",
               "chinchilla", "chinchillas", "rat", "rats", "budgie", "budgies", "parrot", "parrots", "cockatiel",
               "bird", "birds", "tortoise", "tortoises", "turtle", "turtles", "lizard", "gecko", "snake", "dragon",
               "hedgehog", "chickens", "hens", "pig", "pigs")
OWNER_NAMES: dict[str, tuple[str, ...]] = {
    **{word: ("dog", "puppy", "pet") for word in ("dog", "dogs") + _DOGS},
    **{word: ("puppy", "dog", "pet") for word in ("puppy", "puppies")},
    **{word: ("cat", "kitten", "pet") for word in ("cat", "cats") + _CATS},
    **{word: ("kitten", "cat", "pet") for word in ("kitten", "kittens")},
    **{word: ("pet",) for word in _SMALL_PETS},
    # Since E5 (1 Dec 2026, the re-review's KINDS row OW22) a fur baby is a dog's or a cat's (a bed for one is a dog bed,
    # whose names hold "cat bed" and "pet bed"), never a baby's
    **{word: ("dog", "cat", "pet") for word in ("fur baby", "fur babies", "furbaby", "furbabies", "fur kid", "fur kids",
                                                "fur child", "fur children", "fur ball", "furball", "fluff ball")},
    **{word: ("baby", "infant", "newborn") for word in ("baby", "babies", "newborn", "newborns", "infant", "infants")},
    **{word: ("toddler", "kids", "baby", "child", "children's") for word in ("toddler", "toddlers")},
    **{word: ("kids", "child", "children's", "toddler") for word in ("little one", "little ones")},
    # Since 1 Dec 2026 (the review's finding 4) kids and children are no toddlers ("a sleeping bag for my kids" is a
    # sleeping bag), and a child's age is read (_owner_words): up to 3 a toddler's, then to 12 a child's ("year old").
    **{word: ("kids", "child", "children's") for word in ("kid", "kids", "child", "children", "year old")},
    # Since the third re-review of 1 Dec 2026 (item 14) a horse is an owner with no kinds of its own (_HORSES)
    **{word: ("horse",) for word in ("horse", "horses", "pony", "ponies")},
}
_HORSES = frozenset({"horse", "horses", "pony", "ponies"})
_ANIMAL_OWNERS = frozenset(word for word, names in OWNER_NAMES.items() if "pet" in names)
_ANIMAL_WORDS = _ANIMAL_OWNERS - _OWNED_ONLY  # an animal's words anywhere in a request, not only in an owner's phrase
_AN_ANIMAL = re.compile(r"\b(?:" + "|".join(sorted(_ANIMAL_OWNERS | _HORSES, key=len, reverse=True)) + r")\b")
# A body a treatment treats (the third re-review of 1 Dec 2026, item 1: _treats_no_body): an owner's word, a person or a
# part of a body; never a possessive ("my dog's bed" is the bed's).
_A_BODY = re.compile(r"\b(?:" + "|".join(sorted(map(re.escape, OWNER_NAMES.keys() - _OWNED_ONLY), key=len,
                                                  reverse=True))
                     + r"|me|myself|him|them|us|son|sons|daughter|daughters|boy|boys|girl|girls|husband|wife|partner"
                     r"|mum|mom|mother|dad|father|nan|nana|gran|granny|grandma|grandad|grandpa|brother|sister|family"
                     r"|teens?|teenagers?|horses?|pony|ponies|hands?|feet|foot|toes?|toenails?|nails?|fingers?|skin"
                     r"|scalp|face|head|hair|body|legs?|arms?|back|chest|neck|lips?|mouth|eyes?|ears?|nose|paws?"
                     r"|fur)\b(?!['\u2019]s|s['\u2019])")
# A photograph's words (the second re-review of 1 Dec 2026, item 14): an animal in a request about photographs is what
# is photographed, never who the product is for ("a camera for photographing dogs" is no pet camera, "zoom lens camera
# for birds" no pet's camera). Chosen by Claude, reported to Noemi.
_PHOTOGRAPHY = re.compile(r"\b(?:photograph(?:y|ing|s|ed|ers?)?|zoom lens(?:es)?|telephoto|birds? in flight)\b")
# Since the third re-review of 1 Dec 2026 (item 11) shoot, shooting and shots are photography's words too, beside a
# camera, a lens, a photo or a video ("lens for shooting birds in flight", "a camera for shooting birds"); never alone
# ("a coat for my dog for shooting days" is the dog's). Chosen by Claude, reported to Noemi.
_SHOOTING = re.compile(r"\b(?:shoot(?:s|ing)?|shots?)\b")
_A_CAMERAS = re.compile(r"\b(?:cameras?|lens(?:es)?|photos?|pictures?|videos?|footage)\b")


def _photographed(lowered: str) -> bool:
    """Whether a request is about photographs (_PHOTOGRAPHY, or _SHOOTING beside _A_CAMERAS)."""
    return bool(_PHOTOGRAPHY.search(lowered) or (_SHOOTING.search(lowered) and _A_CAMERAS.search(lowered)))


# A garment people and dogs both wear, for walking the dog, is the walker's (item 14 the same day): "a jacket for
# walking the dog" and "a coat for dog walks" are no dog coat; a lead or a harness for walking the dog is still the
# dog's, and so is a coat "for my dog for walks".
_WORN_BY_BOTH = re.compile(r"(?:coats?|jackets?|raincoats?|boots|shoes|jumpers?|fleeces?|gilets?|hats?|ponchos?"
                           r"|waterproofs?|hoodies?|vests?|socks)")
_WALKED = re.compile(r"walk(?:s|ing|ies)?")
_AGES = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
         "eleven": 11, "twelve": 12, "eighteen": 18}
# Since the second re-review of 1 Dec 2026 (item 14) also written short: "3yo", "3 yo", "2yr old", "2 y/o", "18mo",
# "18 months"; since the third (item 14) with a half year, "2.5 year old", and as "y.o." or after "aged" (_whose).
_AGE = r"\b(?P<age>\d{1,2}(?:\.\d)?|" + "|".join(_AGES) + r")(?:[\s-]+|(?<=\d)(?=[a-z]))"
_YEAR_OLD = re.compile(_AGE + r"(?:(?:year|yr)s?[\s-]+olds?|yo|y/o)$")
_MONTH_OLD = re.compile(_AGE + r"(?:month|mth|mo)s?(?:[\s-]+olds?)?$")
TODDLER_AGE = 3  # the oldest a baby's or a toddler's kind is for ("about 3", the coordinator, 1 Dec 2026)
CHILD_AGE = 12  # the oldest a kids' kind is for; from 13 a child's products are everyone's
# The baby department's kinds that older children use too; its others are a baby's or a toddler's only.
FOR_OLDER_CHILDREN = frozenset({"car seat", "kids scooter", "lunch box", "night light", "trampoline"})
# Words that end the name of who X is for ("for my dog when we go walking"); the person after an owner's word is
# that owner ("my baby boy" is a baby, "my 5 year old son" a 5 year old).
_ENDS_AN_OWNER = frozenset({"when", "while", "whilst", "that", "who", "which", "to", "and", "or", "with", "so",
                            "because", "as", "on", "in", "at", "from", "is", "was", "if", "but", "for", "where", "of",
                            "&", "thats", "that's", "whos", "who's", "whose",
                            # a budget, a polite or a filler word after the owner (the re-review of 1 Dec 2026: "a bed
                            # for my labrador under £50", "a feeder for my kitten please", "a carrier for my rabbit uk")
                            "under", "over", "below", "above", "around", "about", "approx", "roughly", "max",
                            "maximum", "up", "less", "budget", "cheap", "cheaper", "affordable", "quid", "please",
                            "pls", "plz", "thanks", "thank", "thx", "uk", "us", "usa", "asap", "now", "today", "too",
                            "x", "xx", "xxx", "ideally", "preferably",
                            # another owner's word starts another phrase ("for my labrador my budget is...")
                            "my", "our", "your", "his", "her", "their", "its",
                            # since the third re-review of 1 Dec 2026 (item 13) more of a budget, helping and filler
                            # words, and a subject's pronoun ("a bed for my labrador no more than £60", "any ideas?",
                            # "he is 35kg")
                            "no", "more", "than", "sub", "within", "any", "ideas", "recs", "help", "lol", "he", "she",
                            "it", "they", "hes", "shes", "im", "he's", "she's", "it's", "they're", "theyre", "i'm",
                            "i", "we"})
_PEOPLE = frozenset({"son", "sons", "daughter", "daughters", "boy", "boys", "girl", "girls", "twins", "grandson",
                     "granddaughter", "nephew", "niece"})
# Words after an owner's word that make it say what X suits, never whose X is (the third re-review of 1 Dec 2026, item
# 13): a person's ("a jumper for my dog loving son"), a pastime's, a place's, an event's, or another thing's, any
# kind's last word among them ("a camera for my labrador walks", "a lamp for the kids room", "a cover for my dog
# crate", "a tablet for cat videos"), and any word in -ing ("binoculars for bird watching"); but a person's right after
# the owner's word is the owner ("my baby boy"). Chosen by Claude, reported to Noemi.
_KIND_LAST_WORDS = {name.split()[-1] for name in _NAME_INDEX if not name.split()[-1][0].isdigit()}
_NOT_AN_OWNERS_NOUNS = (frozenset({
    "walk", "walks", "walkies", "walker", "walkers", "owner", "owners", "lover", "lovers", "sitter", "sitters",
    "minder", "minders", "groomer", "groomers", "trainer", "trainers", "class", "classes", "lesson", "lessons",
    "school", "club", "group", "groups", "business", "show", "shows", "party", "parties", "birthday", "birthdays",
    "wedding", "christening", "funeral", "concert", "competition", "competitions", "race", "races", "trials",
    "agility", "rescue", "rescues", "sleepover", "sleepovers", "playdate", "playdates", "photography", "photo",
    "photos", "picture", "pictures", "pics", "selfies", "portrait", "portraits", "video", "videos", "film", "films",
    "movie", "movies", "clip", "clips", "meme", "memes", "music", "song", "songs", "content", "channel", "channels",
    "room", "rooms", "bedroom", "bedrooms", "playroom", "nursery", "area", "corner", "park", "garden", "kitchen",
    "lounge", "hall", "hallway", "garage", "office", "van", "caravan", "hutch", "door", "doors", "flap", "flaps",
    "fence", "fences", "daycare", "creche", "hotel", "kennels", "cattery", "food", "seed", "seeds", "treat", "treats",
    "snacks", "cake", "hair", "hairs", "fur", "dander", "allergy", "allergies", "flea", "fleas", "tick", "ticks",
    "worms", "mites", "lice", "bite", "bites", "scratch", "scratches", "poo", "poop", "pee", "wee", "urine", "sick",
    "vomit", "accident", "accidents", "odour", "odours", "odor", "smell", "smells", "mess", "waste", "bump", "scan",
    "scans", "insurance", "licence", "license", "passport", "chip", "microchip", "tag", "tags", "name", "names",
    "breed", "breeds", "breeder", "breeders", "stuff", "things", "essentials", "keepsakes", "outfit", "outfits",
    "gift", "gifts", "present", "presents", "memorial", "ashes", "art", "sign", "signs", "trip", "trips", "journey",
    "journeys", "holiday", "holidays", "days", "proof", "friendly", "safe", "themed", "print", "prints", "pattern",
    "patterns", "shaped", "mad", "obsessed", "crazy", "fans", "friend", "friends", "mum", "mom", "dad", "parent",
    "parents", "wife", "husband", "partner", "boyfriend", "girlfriend", "sister", "brother", "nan", "gran", "grandma",
    "grandad", "aunt", "auntie", "uncle", "cousin", "colleague", "colleagues", "boss", "neighbour", "neighbours",
    "family", "people", "person", "man", "woman", "lady", "vet", "vets", "teacher", "teachers"
    }) | _PEOPLE | _KIND_LAST_WORDS | {word + "s" for word in _KIND_LAST_WORDS}) - {
    # never such a word after an owner's word: what a subject does, or a short word some kind's name ends with
    "a", "s", "x", "on", "for", "up", "down", "can", "set", "sets", "turn", "turns", "point", "pick", "picks", "press",
    "shoot", "shoots", "split", "switch", "stick", "sticks", "peel", "rinse", "freeze", "wash", "squeeze", "support",
    "supports", "repair", "stream", "talk", "talks", "play", "plays", "work", "works", "care", "cares", "loop", "watch",
    "watches", "stand", "stands", "rest", "rests", "step", "steps", "level", "levels", "lock", "locks", "joy", "lite",
    "mini", "pro"}


def _owner_words(words: list[str], owned: bool = True) -> list[str]:
    """Who X is for in "X for my Y" (OWNER_NAMES' words): the head of Y, its last word before any that ends it, so an
    animal or a child that only says what X suits is no owner ("for bird photography", "for dog walking", "for dog
    owners", "for the kids room"; the review of 1 Dec 2026). A child's age names a toddler up to TODDLER_AGE, a
    baby up to 12 months, and a child ("year old") up to CHILD_AGE; an older child is nobody's owner. Since the third
    re-review of 1 Dec 2026 (item 12) a head may be a two-word breed ("german shepherd"), "lab" and "boxer" are owners
    only when Y is `owned` (after my, our, your, his, her or their), and an "x" between two breeds is a cross, never
    the end of Y ("my jack russell x chihuahua"). Since its item 13 the head is Y's last owner's word, unless a noun
    of another follows it (_NOT_AN_OWNERS_NOUNS): "a bed for my labrador gets cold at night" is a dog bed."""
    phrase = []
    for i, word in enumerate(words):
        if word == "x" and _breed_at(phrase[-2:], last=True) and _breed_at(words[i + 1:i + 3], last=False):
            continue
        if word in _ENDS_AN_OWNER or (phrase and re.match(r"[\u00a3$\u20ac]?\d", word)  # a price, never an age, after it
                                      and not _AN_AGES_NUMBER.match(" ".join(words[i:i + 2]))):
            break
        phrase.append(word)
    if len(phrase) > 1 and phrase[-1] in _PEOPLE and (phrase[-2] in OWNER_NAMES or _YEAR_OLD.search(" ".join(
            phrase[:-1])) or _MONTH_OLD.search(" ".join(phrase[:-1]))):  # "my baby boy", "my 5 year old son"
        phrase = phrase[:-1]
    text = " ".join(phrase)
    age = _YEAR_OLD.search(text) or _MONTH_OLD.search(text)
    if age is not None and not _AN_ANIMAL.search(text, 0, age.start()):  # "my labrador aged 3" is the dog's (item 14)
        number = float(age["age"]) if age["age"][0].isdigit() else _AGES[age["age"]]
        if age.re is _MONTH_OLD:
            return ["baby"] if number <= 12 else ["toddler"] if number <= 12 * TODDLER_AGE else []
        return ["toddler"] if number <= TODDLER_AGE else ["year old"] if number <= CHILD_AGE else []
    if re.search(r"\blittle ones?$", text):
        return ["little ones" if text.endswith("ones") else "little one"]
    for end in range(len(phrase), 0, -1):  # the last owner's word, unless another's noun follows it (item 13)
        for owner in (" ".join(phrase[end - 2:end]) if end > 1 else "", phrase[end - 1]):
            if owner in OWNER_NAMES and owner != "year old" and (owned or owner not in _OWNED_ONLY):
                after = phrase[end + 1:] if phrase[end:end + 1] and phrase[end] in _PEOPLE else phrase[end:]
                return [] if any(w in _NOT_AN_OWNERS_NOUNS or len(w) > 4 and w.endswith("ing") for w in after) else [
                    owner]
    return []


# Words after an animal's word that make it say what someone is like, never whose X is (E5, 1 Dec 2026, the
# re-review's KINDS row OW09): "my dog obsessed daughter", "my cat loving sister", "a dog mum".
_DESCRIBING = frozenset({"obsessed", "mad", "crazy", "loving", "lover", "lovers", "fan", "fans", "person", "people",
                         "lady", "ladies", "mum", "mom", "mama", "mummy", "dad", "daddy", "parent", "parents", "owner",
                         "owners", "friendly", "nut", "nuts", "enthusiast", "enthusiasts"}) | _PEOPLE


def _describes_someone(words: list[str], word: str) -> bool:
    """Whether an animal's word among Y's `words` only says what someone is like (_DESCRIBING follows it)."""
    return word in _ANIMAL_OWNERS and any(a == word and b in _DESCRIBING for a, b in zip(words, words[1:]))


def _for_another_animal(aside: str, found: list) -> bool:
    """Whether every kind found is a dog's or a cat's own, named by a word that isn't theirs, for an animal that is
    neither (E5, 1 Dec 2026, the re-review's KINDS row OW19): "a head collar for my horse" is no dog collar, though "a
    dog bed for my rabbit" is the dog bed asked for. The open kinds then name it with its animal ("horse head collar")."""
    return (all(p.department == "pets" and p.name.split()[0] in ("dog", "cat") for p in found)
            and (_ANIMAL_IT_IS_FOR.search(aside) or _ANIMAL_NEEDS_IT.search(aside)) is not None
            and not _DOG_WORDS.search(aside) and not _CAT_WORDS.search(aside))


# A cat's collar is a cat collar (M1c, the coordinator's call of 2 Dec 2026, after M1b-safety's report: "a collar for my
# cat" had been the dog collar, which E5's and r4's decided rows pinned). A kind of the dog's whose cat's product is its
# own, found in a request about a cat and no dog, gives way to the made kind "cat collar", as a made kind's own collar
# for a cat is named (_open_kind). Only the collar: "a bed for my cat" stays the dog bed, as E5 decided. Chosen by the
# coordinator.
_CATS_OWN = {"dog collar": "cat collar"}


def _a_cats_own(aside: str, found: list) -> bool:
    """Whether every kind found is a dog's whose cat's product is its own (_CATS_OWN), in a request about a cat and no
    dog."""
    return (all(p.name in _CATS_OWN for p in found) and _CAT_WORDS.search(aside) is not None
            and _DOG_WORDS.search(aside) is None)


# --- A known kind is the product's own head (M1b-kinds, 2 Dec 2026, the coordinator's rules 2, 3, 5 of 1 Dec 2026) ---
# A kind of ours was found on one word of a longer product ("a toilet seat" was a toilet, "a drill bit set" a drill, "a
# cake knife" a chef knife, "a rock tumbler" a travel mug) or on a later clause ("a rounders bat so i can hit the boys
# for six at the family bbq" was a barbecue). Now a kind's name stays out when:
# - another product's noun follows it in the same phrase ("drill bit set", "candle making kit", "bbq tool set"), unless
#   that noun only says how many (_COLLECTIVE: "a knife set");
# - a product's or a food's word comes before it that none of that kind's own names hold ("cake knife", "bread bin",
#   "nail drill", "fabric shaver", "bbq tool set"; "pedal bin" is a bin's own name, "dog bed" no product's word);
# - it is one of _NEIGHBOURS: a name of ours for a product beside it, not it ("a sippy cup" is no baby bottle);
# - a kind for another pet or another sport, or a car's, is found without its own words (_NOT_WITHOUT);
# - the first clause names a product of its own and ours come only after it;
# - the request is a statement that something is fine, or a question, with no word of shopping ("my bed is comfy").
# The made kinds then name the product in its own words. Chosen by Claude within the coordinator's rules.
_COLLECTIVE = frozenset({"set", "kit", "pack", "bundle", "pair", "combo", "collection", "range", "selection", "lot",
                         "box", "starter"})
_NEIGHBOURS = (  # here, not in product_types.json: the kinds' keywords also group the reader's mentions, which stay
    "toilet seat", "sippy cup", "straw cup", "playpen", "play pen", "monitor stand", "garden fork", "digging fork",
    "border fork", "hand fork", "garden hand fork", "rock tumbler", "immersion heater", "money belt", "tea towel",
    "oven thermometer", "padel racket", "padel racquet", "pickleball paddle", "pickleball racket", "badminton racket",
    "squash racket", "squash racquet", "casserole dish", "luggage tag", "luggage scale", "luggage trolley", "frisbee",
    "cat collar", "cat bell collar", "kitten collar", "bbq tool set", "bbq tools", "bbq tool", "barbecue tool set",
    "barbecue tools",
    # M1d (2 Dec 2026, verify-1202's H-24, K-17 to K-19 and K-29): products a kind of ours was matched inside ("toenail
    # clippers" were a beard trimmer, "a pizza peel" an exfoliant, "a pen pot" a saucepan, "golf tees" a t-shirt)
    "toenail clippers", "toenail clipper", "nail clippers", "nail clipper", "tablet case", "tablet cases",
    "tablet cover", "softener sheets", "softener sheet", "dryer sheets", "dryer sheet", "throat coat", "bed wedge",
    "recovery suit", "varifocal lenses", "varifocal lens", "callus shaver", "corn shaver", "cat bed", "kitten bed",
    "bird bath heater", "birdbath heater", "dog hair dryer", "pet hair dryer", "dog pram", "pet pram", "dog stroller",
    "pet stroller", "dog buggy", "dining chairs", "dining chair", "badminton set", "washing machine hose",
    "dishwasher hose", "golf tees", "golf tee", "protein bar", "lens cleaning kit", "lens cleaner", "storage crate",
    "record crate", "vinyl crate", "bed set", "comic book bags", "comic bags", "pizza peel", "pen pot", "pencil pot",
    "desk tidy", "tool belt", "hori hori knife", "hori hori", "carbon monoxide alarm", "carbon monoxide detector",
    "co alarm", "riding hat", "yoga rug", "dress form", "candle wick", "candle wicks", "hose nozzle", "mustard pot", "hanging rail", "garment rail", "clothes rail", "sock aid", "boot jack", "shoe tree",
    "dress up", "dressing up", "adult nappies", "adult nappy",
    # M1e (2 Dec 2026, verify-1202b's S-23, H-16, K-30 to K-32 and H-13; the coordinator's rule 8: a known kind is the
    # product's own head): "gel pens" were a fountain pen, "an aquarium filter" an aquarium,
    # "a heat pack for my back" a backpack, "a lavender pillow mist" a pillow, "jump leads" a jump starter
    "gel pen", "gel pens", "ballpoint pen", "rollerball pen", "aquarium filter", "fish tank filter", "aquarium gravel",
    "fish tank gravel", "water conditioner", "aquarium heater", "fish tank heater", "puncture repair kit",
    "puncture patch kit", "patch kit", "snail pellets", "slug pellets", "heat pack", "wheat bag",
    "pasta drying rack", "pasta rack", "jam pot", "melting pot", "candle snuffer", "candle centrepiece",
    "shoe deodoriser", "shoe deodorizer", "shoe spray", "plastering trowel", "bucket and spade", "cot sheet",
    "jump leads", "jump lead", "garden knife", "tug of war", "pruning saw", "pillow mist", "pillow spray",
    "bike tracker", "bicycle tracker", "co detector", "support belt", "cone collar", "sleep suit", "sleepsuit",
    "art print",
    # M1g (2 Dec 2026, the coordinator's rule 7: "a trowel is a trowel"): the spade's trowels are their own product
    "trowel", "trowels", "hand trowel", "hand trowels", "garden trowel", "garden trowels", "planting trowel",
    "transplanting trowel",
)  # not a muffin tin (the cake tin is bakeware's kind, a routing audit's decided row) nor a scratching post (the cat
# tree's, decided in the 80/20 round's tests): a kind for the products beside it, shown under a name that fits them
_FOOD_BEFORE = frozenset("""
    cake cakes bread muffin cupcake pizza cheese butter egg steak fish burger sandwich cookie biscuit pie cocktail
    whisky whiskey gin rum vodka tequila brandy
""".split())  # a food or a spirit that makes another product of a kind's ("a bread bin", "a whisky tumbler"), never
# what a tool works on or holds ("a vegetable peeler", "a tea flask", "a beer fridge": the peeler, flask and fridge)
# A fish tank's, a pond's, a kettle's or a pool's tablets are ordinary (M1e, verify-1202b's H-16 and H-17)
_TABLETS_FOR_A_HOME = r"\s+for\s+(?:the|my|our)\s+(?:fish\s+tank|aquarium|pond|kettle|pool)s?\b"
_NOT_WITHOUT = {  # a kind found whose request has none of its own words, or one of another's
    "tennis racket": (None, re.compile(r"\b(?:padel|pickleball|squash|badminton|table\s+tennis|ping\s*pong)\b")),
    "electric toothbrush": (None, re.compile(r"\b(?:dogs?|puppy|puppies|cats?|kittens?|pets?)\b")),
    "car phone mount": (re.compile(r"\b(?:cars?|vans?|vent|dash(?:board)?|driving|windscreen|windshield|sat ?nav)\b"),
                        None),
    # M1d (2 Dec 2026, verify-1202's K-17, H-24 and the coordinator's two rows): a dog's kind for another animal and no
    # dog ("a harness for my cat", "a horse head collar", "a slug collar for my hostas", "a horse treat ball"), the
    # computer mouse for a mouse trap or a toy mouse, a baby carrier for an arm
    "dog harness": (None, re.compile(r"^(?!.*\b(?:dogs?|pupp(?:y|ies)|pups?)\b).*\b(?:cats?|kittens?|rabbits?"
                                     r"|bunn(?:y|ies)|ferrets?|guinea\s+pigs?|horses?|pon(?:y|ies))\b")),
    "dog collar": (None, re.compile(r"^(?!.*\b(?:dogs?|pupp(?:y|ies)|pups?)\b).*\b(?:horses?|pon(?:y|ies)|slugs?"
                                    r"|snails?|head\s*collars?|headcollars?)\b")),
    "dog toy": (None, re.compile(r"^(?!.*\b(?:dogs?|pupp(?:y|ies)|pups?)\b).*\b(?:horses?|pon(?:y|ies)|rabbits?"
                                 r"|bunn(?:y|ies)|guinea\s+pigs?|hamsters?|gerbils?|parrots?|birds?|budgies?|ferrets?)\b")),
    "mouse": (None, re.compile(r"\bmouse\s*traps?\b|\bmousetraps?\b|\b(?:toy|cat|catnip|clockwork)\s+mouse\b"
                               r"|\b(?:the|of|for|kill|catch|trap)\s+mice\b"
                               r"|\bthere(?:'s|\u2019s|\s+is)\s+a\s+mouse\b|\bmouse\s+(?:in|under|behind)\s+(?:my|the|our)\b")),
    # M1e (verify-1202b's S-23, H-16 and K-30): hair clippers for a pet, a fish tank's or a kettle's tablets, a fish
    # tank's heater, a horse's boot, a child's table and chairs, a snowsuit for no pet ("a snowsuit for a six month old")
    "beard trimmer": (None, re.compile(rf"\b{_PET_WORDS}\b")),
    "tablet": (None, re.compile(r"\btablets?" + _TABLETS_FOR_A_HOME)),
    "space heater": (None, re.compile(r"\b(?:fish\s+tanks?|aquariums?|vivariums?|terrariums?|reptiles?|tortoises?)\b")),
    "boots": (None, re.compile(r"\b(?:horses?|pon(?:y|ies))\b")),
    "office chair": (None, re.compile(r"\b(?:kids?|children|childrens|child['\u2019]s|toddlers?)\b")),
    "dog coat": (None, re.compile(rf"^(?!.*\b{_PET_WORDS}\b).*\bsnow\s?suits?\b")),
    "baby carrier": (None, re.compile(r"^(?!.*\b(?:bab(?:y|ies)|newborn|infant|toddler)\b).*\b(?:arm|wrist|shoulder"
                                      r"|elbow|broken|fractured?|injur\w*|sprain\w*)\b")),
}


def _neighbour_spans(aside: str) -> list[tuple[int, int]]:
    """Where _NEIGHBOURS are said, either way round ("a thermometer for my oven"). Nail clippers with a pet said are the
    pet's (M1e, verify-1202b's S-24: "nail clippers to cut my dog's nails")."""
    found = list(_phrases_pattern(_NEIGHBOURS).finditer(aside)) + list(_NEIGHBOURS_TURNED.finditer(aside))
    return [(m.start(), m.end()) for m in found if not (m.group(0).startswith("nail clipper") and _A_PET.search(aside))]


def _neighbours_aside(aside: str) -> str:
    """The text with _NEIGHBOURS blanked out (_neighbour_spans)."""
    for start, end in _neighbour_spans(aside):
        aside = aside[:start] + " " * (end - start) + aside[end:]
    return aside


_NEIGHBOURS_TURNED = re.compile("|".join(
    rf"\b{re.escape(n.split()[1])}s?\s+for\s+(?:my|our|the|a|an|his|her|their)\s+{re.escape(n.split()[0])}s?\b"
    for n in _NEIGHBOURS if len(n.split()) == 2 and n not in ("cat bed", "kitten bed")))  # "a bed for my cat" stays
# the dog bed, as E5 and M1 decided; "a cat bed" named so is a cat bed (verify-1202's K-17, M1d)


def _a_neighbour(aside: str, matches: list, name: str) -> bool:
    """Whether the kind found was found only inside one of _NEIGHBOURS."""
    spans = _neighbour_spans(aside)
    return any(s <= start and end <= e for start, end, p in matches if p.name == name for s, e in spans) and all(
        any(s <= start and end <= e for s, e in spans) for start, end, p in matches if p.name == name)


def _own_words(product: ProductType) -> set[str]:
    return {word for name in (product.name,) + product.keywords + product.request_names for word in name.split()}


def _in_a_longer_product(aside: str, match: tuple, every_name: list) -> bool:
    """Whether a kind's name found at match is only a word of a longer product (see above)."""
    start, end, product = match
    if any(s <= start < e for s, e in _wish_words(aside)):
        return False  # "cast iron" of a cast iron pan is what it is made of
    phrase = re.match(r"(?:(?!\s{2})[^,;:.!?()])*", aside[end:end + 60]).group(0)  # to a stop or a word set aside
    after = []
    for word in re.findall(r"[a-z0-9][a-z0-9'-]*", phrase):
        if _ends_a_name(word) or (word in _OPEN_FUNCTION and word != "set") or word == "no":
            break
        after.append(word)
    if after[:1] == ["making"]:
        return True  # "a candle making kit"
    if any(_a_product_noun(word) and _one(word) not in _COLLECTIVE and not _says_little(word) for word in after):
        return True  # "a toilet seat cover", "a drill bit set"
    if product.category in ("skincare", "haircare") or _says_little(aside[start:end].split()[-1]):
        return False  # named by what it holds: "retinol serum", "barrier cream", "iron tablets"
    before = re.search(r"(?:^|(?<=\s))(?:([a-z0-9'-]+)\s)?([a-z][a-z'-]*)\s$", aside[max(0, start - 40):start])
    if before is None or any(s <= start - 2 < e for s, e, _ in every_name):
        return False  # the word before is ours too ("toilet tablets", "potty training pants": module 1's heads)
    first, word = before.group(1), before.group(2)
    if first is not None and first not in _BEFORE_ITS_MODIFIER and (first not in _OPEN_QUALITIES or first == "top"):
        return False  # "zoom lens camera", "4 slice toaster", "non iron shirts", "bean to cup": what it is like
    if (word in _OPEN_QUALITIES or (word in _OPEN_NEVER and word not in _FOOD_BEFORE) or word in _TOO_WIDE_ALONE
            or word in _BODY_PARTS or word in _SAID_OF_IT or _says_little(word)
            or any(s <= start - 2 < e for s, e in _wish_words(aside))):
        return False
    return ((_a_product_noun(word) or word in _FOOD_BEFORE) and word not in _own_words(product)
            and _one(word) not in _own_words(product))


def _says_little(word: str) -> bool:
    """Whether a word beside a kind's name says only its form, size, power or what it is like (see above)."""
    return (word in _HEAD_NEEDS or _one(word) in _HEAD_NEEDS or word in _FORMS or _one(word) in _FORMS
            or word in _SIZES or word in _ALSO_ADJECTIVES or word in _POWERS or _one(word) in _WATCHING_HEADS)


_BEFORE_ITS_MODIFIER = frozenset({
    "a", "an", "the", "some", "any", "my", "our", "your", "his", "her", "their", "this", "that", "these", "those",
    "another", "need", "want", "get", "buy", "recommend"})
_FORMS = frozenset("""
    spray lotion cream gel oil balm serum stick mist powder wash liquid tablet pod capsule drop wipe pad refill bar
    soap foam mousse patch strip sheet armband wristband
""".split())
_SIZES = frozenset("king queen double single super size sized twin full small medium large xl xxl".split())
_ALSO_ADJECTIVES = frozenset("light safe proof free friendly ready compatible approved resistant plastic wedge".split())
_POWERS = frozenset("battery electric cordless usb rechargeable solar gas manual wireless smart digital mains".split())
_BODY_PARTS = frozenset("ankle knee wrist neck head hand foot face eye lip hair back leg arm chest shoulder".split())


_A_CLAUSE_ENDS = re.compile(r"[,;:!?()]|\.(?!\d)|\s[-\u2013\u2014]+\s"
                            r"|\b(?:so|because|cos|coz|since|as|but|though|although|while|whilst)\b")


def _named_first_elsewhere(aside: str, matches: list) -> bool:
    """Whether the first clause names a product of its own, ours named only after it (see above)."""
    if not matches:
        return False
    first = _A_CLAUSE_ENDS.search(aside)
    if first is None or any(m[0] < first.start() for m in matches):
        return False
    made = _made_name(aside[:first.start()])
    if not made:
        return False
    head = _one(made[-1][0])
    return _a_product_noun(head) and (len(made) > 1 or (head not in _OPEN_TOO_WIDE and head not in _TOO_WIDE_ALONE))


def _not_this_kind(aside: str, found: list) -> bool:
    """Whether every kind found is another sport's or needs words the request lacks (_NOT_WITHOUT)."""
    def wrong(product: ProductType) -> bool:
        needed, not_with = _NOT_WITHOUT.get(product.name, (None, None))
        return bool((needed is not None and not needed.search(aside))
                    or (not_with is not None and not_with.search(aside)))
    return all(wrong(product) for product in found)


_FINE = re.compile(r"^\s*(?:the|my|our|this|that)\s+(?:[a-z'-]+\s+){1,3}?(?:is|are|was|were|looks?|feels?)\s+"
                   r"(?:so\s+|really\s+|very\s+)?(?:comfy|comfortable|great|good|nice|lovely|fine|perfect|amazing"
                   r"|shining|sunny|warm|cosy|cozy|beautiful|gorgeous|working|ok|okay|brilliant|fab|fabulous|wonderful"
                   r"|out)\b[^,;.!?]*[.!]*\s*$")


def _asks_nothing_of_it(lowered: str) -> bool:
    """Whether a request of one clause is a statement that something is fine, or a question or a statement with no word
    of shopping (rule 2): "my bed is comfy", "the sun is shining", "do you like kettles"."""
    text = lowered.replace("’", "'").strip()
    if re.search(r"[,;]|\.\s", text.rstrip(".!?")):
        return False
    return bool(_FINE.match(text)) or (bool(_A_QUESTION.match(text)) and _asks_for_nothing(text.rstrip(".!?")))


def _breed_at(words: list[str], last: bool) -> bool:
    """Whether an animal's word, of one word or two, ends (`last`) or starts `words` ("jack russell", "collie")."""
    return any(" ".join(words[-size:] if last else words[:size]) in _ANIMAL_OWNERS
               for size in (1, 2) if len(words) >= size)


# Y's words as they are read for its owner: up to six, so an age before an animal is the animal's ("a coat for my 10
# year old labrador", "a bed for my 13 year old cat": the second re-review of 1 Dec 2026, item 14), and "y/o" whole.
_OWNER_WINDOW = re.compile(r"(?:[a-z0-9'/-]|\.(?=\d))+(?:\s+(?:[a-z0-9'/-]|\.(?=\d))+){0,5}")
# A number that is an age, not a price, after an owner's word ("my dog 3 years old", "my son 3 year old")
_AN_AGES_NUMBER = re.compile(r"\d{1,2}(?:\.\d)?(?:\s*(?:years?|yrs?|months?|mths?|mos?)\b|\s*y/?o\b)")
# "aged 3", "age 3" as "3 year old", and "3 y.o." as "3yo" (item 14)
_AGED = re.compile(r"\baged?\s+(\d{1,2}(?:\.\d)?|" + "|".join(_AGES)
                   + r")\b(?!\s*(?:-|years?|yrs?|months?|mths?|mos?|y/?o)\b)")
_Y_O = re.compile(r"(?<=\d)\s*y\.\s*o\b\.?")
# A dog's looks, size, age or temper before an owner's word that is something else too (_OWNED_ONLY), after "a", "an" or
# "the": "a large lab", "an old boxer", "the black lab" are dogs (E5, 1 Dec 2026, the re-review's KINDS row OW16).
_A_DOGS_LOOKS = re.compile(r"(?:(?:large|big|giant|huge|small|little|tiny|old|older|elderly|senior|young|black|yellow"
                           r"|chocolate|golden|fox\s+red|red|white|cream|silver|working|rescue|anxious|nervous"
                           r"|greedy|hyper|energetic|lazy|fat|chunky|heavy|strong|\d{1,2}\s*(?:years?|yrs?)[\s-]*old)"
                           r"\s+)+(?:labs?|boxers?|cockers?|goldens?|pointers?|setters?|bully|bullies|aussies?)\b")
# A child's age in a clause of its own after "for my son" or "for my daughter" (E5, 1 Dec 2026, the re-review's KINDS
# row CL20): "a sleeping bag for my daughter, she's 10 months" is a baby's.
_AGE_IN_A_CLAUSE = re.compile(r"[^,;.!?]*[,;.!?]\s*(?:and\s+|but\s+)?(?:she|he|they)\s*(?:'s|\u2019s|is|are|'re|\u2019re)?\s+"
                              r"(?:only\s+|just\s+|nearly\s+|almost\s+|about\s+|turning\s+)?"
                              r"(?P<n>\d{1,2}(?:\.\d)?|" + "|".join(_AGES) + r")\s*"
                              r"(?:(?P<unit>weeks?|wks?|months?|mths?|mos?|years?|yrs?|y/?o)\b"
                              r"|(?=\s*(?:$|[,;.!?]|and\b|so\b|but\b|now\b|next\b)))")  # "he's 3": years
# "2 and a half", "two and a half" as 2.5 (E5, 1 Dec 2026, the re-review's KINDS row OW17)
_AND_A_HALF = re.compile(r"\b(\d{1,2}|" + "|".join(_AGES) + r")\s+and\s+a\s+half\b")
# Kids and children with no age (item 14): never a baby's or a toddler's kind, as a child's age over TODDLER_AGE
# ("bike for my kids" is no balance bike).
_UNAGED_CHILDREN = frozenset({"kid", "kids", "child", "children", "children's", "childrens", "year old"})


def _whose(lowered: str, m: re.Match) -> list[str]:
    """Who X is for in a match of _REVERSED ("X for my Y"), read from up to six of Y's words (_owner_words)."""
    owned = re.search(r"\b(?:my|our|your|his|her|their)\s+\Z", lowered[m.start(1):m.start(3)]) is not None or (
        re.search(r"\b(?:a|an|the)\s+\Z", lowered[m.start(1):m.start(3)]) is not None
        and _A_DOGS_LOOKS.match(lowered, m.start(3)) is not None)  # "best bed for a large lab" (E5, OW16)
    rest = _Y_O.sub("yo", _AGED.sub(r"\1 year old", lowered[m.start(3):m.start(3) + 120]))
    rest = _AND_A_HALF.sub(lambda h: f"{_AGES.get(h[1], h[1])}.5", rest)  # "my 2 and a half year old" (E5, OW17)
    words = _OWNER_WINDOW.match(rest).group(0).split()
    found = _owner_words(words, owned)
    if not found and words and words[0] in _PEOPLE:  # "a sleeping bag for my daughter, she's 10 months" (E5, CL20)
        age = _AGE_IN_A_CLAUSE.match(lowered, m.end(3))
        if age is not None:
            unit = age["unit"] or "years"
            if unit.startswith("w"):
                return ["baby"]
            return _owner_words(f"{age['n']} {'month' if unit.startswith('m') else 'year'} old".split(), owned)
    return found


def _toddlers_only(product: ProductType) -> bool:
    """Whether a kind is a baby's or a toddler's only (the baby department's, but FOR_OLDER_CHILDREN)."""
    return product.department == "baby" and product.name not in FOR_OLDER_CHILDREN


def _name_of(name: str) -> ProductType | None:
    return _NAME_INDEX.get(name) or _NAME_INDEX.get(name.removesuffix("s"))


# Names that only say what a product is like, beside a word a product of another kind shares (the second re-review of
# 1 Dec 2026, item 7: back as names, main's reading being right as built): found only as written, never made from "X
# for Y" ("keyboard for a beginner programmer" is no beginner keyboard, "a camera for sports" no sports camera), and a
# name the request makes the other way round inside one wins over it ("a cordless grinder for coffee" is a coffee
# grinder, "sports camera for football photography" a photography camera). Chosen by Claude, reported to Noemi.
# Since item 13 the same day "tub vac": "a vac for my hot tub" is no shop vac.
_LOOSE_NAMES = frozenset({"beginner keyboard", "cordless grinder", "battery grinder", "sports camera", "tub vac"})


def _loose(name: str) -> bool:
    return name in _LOOSE_NAMES or name.removesuffix("s") in _LOOSE_NAMES


# A name the request's other words make another kind's, or none (the third re-review of 1 Dec 2026, item 9): training
# pants with a grown-up's fit, pockets or age are trousers ("slim fit training pants with zip pockets"), unless a
# toddler's word says otherwise; a beginner keyboard for code, typing or games is a computer keyboard ("beginner
# keyboard for my son, he wants to learn to code"); and a cordless grinder for herbs, spices, coffee, salt or pepper is
# no angle grinder (asked about: "a cordless grinder for herbs"). Chosen by Claude, reported to Noemi.
_GROWN_UPS_PANTS = re.compile(r"\b(?:men|mens|men's|women|womens|women's|ladies|adults?|slim|skinny|tapered|regular fit"
                              r"|relaxed fit|straight leg|pockets?|zip(?:s|ped)?|gym|running|football|sports?|joggers?"
                              r"|adidas|nike|puma|reebok|under armour)\b")
_A_TODDLERS_PANTS = re.compile(r"\b(?:toddlers?|potty|bab(?:y|ies)|nappy|nappies|diapers?|pull ?ups?|bedwetting)\b")
# Since E5 (1 Dec 2026, the WS-1 round-3 re-review's KINDS rows OW04 and OW05) with a half year: "2.5 year old" is 2.5,
# never 5.
_AN_AGE = re.compile(r"(?<![\d.])(?P<age>\d{1,2}(?:\.\d)?)\s*-?\s*(?:years?|yrs?)[\s-]*olds?\b"
                     r"|(?<![\d.])(?P<short>\d{1,2}(?:\.\d)?)\s*y/?o\b")
_COMPUTER_KEYS = re.compile(r"\b(?:code|coding|coder|programming|programmer|typing|gaming|gamer|pc|computer|laptop"
                            r"|mac|macbook|streaming|streamer)\b")
# A child's bike with pedals, stabilisers or gears is a pedal bike, unless the request says balance (E5, 1 Dec 2026, the
# re-review's KINDS rows OW10 and OW11): "14 inch bike with stabilisers for my son" is a bicycle; "no pedals" isn't.
_A_PEDAL_BIKES = re.compile(r"(?<!no )(?<!without )(?<!free of )\b(?:pedals?|stabili[sz]ers?|training\s+wheels"
                            r"|trainer\s+wheels|side\s+wheels|gears?|chain)\b(?![- ]?(?:less|free))")
# A keyboard to learn or play music on is a digital piano (E5, 1 Dec 2026, the re-review's KINDS row OW21).
_PIANO_WORDS = re.compile(r"\b(?:pianos?|pianists?|music\s+lessons?|musical|chords|learn(?:ing)?\s+(?:music|to\s+play)"
                          r"|play(?:ing)?\s+(?:music|songs|tunes))\b")
_KITCHEN_GRINDING = re.compile(r"\b(?:herbs?|spices?|coffee|beans|salt|pepper|peppercorns?|nuts|seeds|grains?)\b")


def _named_otherwise(aside: str, own_named: list, names: list[str]) -> list[str]:
    """The kinds a request names once its other words are read (the names found, else another kind's or none)."""
    if names == ["nappies"] and re.search(r"\btraining\s+pants\b", aside) and not _A_TODDLERS_PANTS.search(aside):
        age = _AN_AGE.search(aside)
        if _GROWN_UPS_PANTS.search(aside) or (age is not None and float(age["age"] or age["short"]) > TODDLER_AGE):
            return ["trousers"]
    if names == ["digital piano"] and "piano" not in aside and _COMPUTER_KEYS.search(aside):
        return ["keyboard"]
    if names == ["keyboard"] and _PIANO_WORDS.search(aside) and not _COMPUTER_KEYS.search(aside):
        return ["digital piano"]  # "a keyboard for my 7 year old to learn piano" (E5, OW21)
    if names == ["balance bike"] and _A_PEDAL_BIKES.search(aside) and not re.search(r"\bbalance\b", aside):
        return ["bicycle"]  # "a 12 inch bike with pedals for my 3 year old" (E5, OW10 and OW11)
    if (names == ["angle grinder"] and _KITCHEN_GRINDING.search(aside)
            and any(_loose(aside[s:e]) for s, e, _ in own_named)):
        return []
    return names


# A child's bed named from its owner's word counts only when the request says it (E5, 1 Dec 2026, the coordinator's
# call): "a bed for my 2 year old" and "a bed for my toddler" stay a cot, as they always were, while "a toddler bed for
# my 2 year old" and "a single bed for my 3 year old" are bed frames ("toddler bed" and "kids bed" are bed frame names
# since the re-review's KINDS rows OW03 and OW12).
_SAID_ONLY = frozenset({"toddler bed", "toddler beds", "kids bed", "kids beds", "kid bed", "child bed", "childs bed",
                        "child's bed", "children's bed", "childrens bed"})


def _said_only(name: str, lowered: str) -> bool:
    """Whether a name built from Y's or its owner's words is one only the request's own words may name (_SAID_ONLY)."""
    return name in _SAID_ONLY and re.search(rf"\b{re.escape(name)}\b", lowered) is None


def _reversed_name(lowered: str) -> tuple[int, int, ProductType] | None:
    """A product named in the other order, "X for my Y" for "Y X" (14 Oct 2026): "a bed for my dog" is a dog bed,
    "toys for my cat" cat toys, "a case for my iphone" an iPhone case, "shoes for running" running shoes; only when "Y X"
    is one of module 1's names. Its span is X's. The longer name wins, as everywhere in module 1 (14 Oct 2026, the
    routing audit): "knife for wood carving" is a "wood carving knife", not a kitchen "carving knife"; then each word of
    Y alone, the last first ("a lens for my sony camera" is a camera lens).
    Since 30 Nov 2026 (the 80/20 round): X may be two words ("food dispenser for my cat" is a cat food dispenser, "a
    sleeping bag for my baby" a baby sleeping bag), Y's words in a row are tried too ("camera for my front door that
    records visitors" is a front door camera), and an owner names X with its own word (OWNER_NAMES). Y's last word
    is tried in the singular too, before any owner's word: "a feeder for the garden birds" is a bird feeder, never a
    pet's feeder. Since the second re-review of 1 Dec 2026 (item 14) an animal in a request about photographs is what
    is photographed, never who X is for (_PHOTOGRAPHY): "a camera for cat photography" is no cat camera. Since its
    item 17 also "X to practise Y" and "X to play Y" (_REVERSED): "small amp to practise guitar" is a guitar amp.
    Since the third re-review of 1 Dec 2026 (item 14) each phrase after X is read in turn (_phrases_after), the first
    with its owner: "a coat for my husband for dog walks" is the husband's, "boots for my son to play football"
    football boots; and an animal's own thing is named with its owner's word (_its_own_thing): "my dog chews his bed"
    is a dog bed. Since its item 16 Y's last word may be read as a name's (_AS_IN_A_NAME): "a mask for sleeping" is a
    sleep mask."""
    photographed = _photographed(lowered)
    lowered = _past_shops(lowered)
    for m in _REVERSED.finditer(lowered):
        thing, plural = m.group(1), m.group(2)
        if thing == "powder" and any(found.end <= m.start(1) and not lowered[found.end:m.start(1)].strip()
                                     for found in find_ingredients(lowered)):
            continue  # an active ingredient's powder is skincare, never a face powder (E5, HE17: "vitamin c powder")
        before = re.search(r"\b([a-z][a-z'-]*)\s+$", lowered[:m.start(1)])
        things = ([(before.start(1), f"{before.group(1)} {thing}")] if before else []) + [(m.start(1), thing)]
        # Y's first word read as a name's straight after "for", never of someone ("a mask for my sleeping baby")
        bare = not re.search(r"\b(?:my|our|your|his|her|their|a|an|the)\s+$", lowered[:m.start(3)])
        skincare = before is not None and _MASK_BEAUTY.fullmatch(before.group(1))  # "korean mask for sleeping"
        for n, others in enumerate(_phrases_after(lowered, m)):
            head = []
            for word in others:  # Y's words before any that ends it ("dog" in "for my dog with a long back")
                if word in _ENDS_AN_OWNER:
                    break
                head.append(word)
            walker = bool(_WORN_BY_BOTH.fullmatch(thing + plural)) and any(_WALKED.fullmatch(word) for word in head)
            runs = [others[i:] for i in range(len(others) - 1)]
            runs += [others[i:i + size] for size in range(len(others) - 1, 1, -1) for i in range(len(others) - size)]
            runs += [[w] for w in reversed(others)]
            # An owner of two words is read whole (E5, 1 Dec 2026, OW22): "baby" of "my fur baby" names no cot
            pairs = [others[i:i + 2] for i in range(len(others) - 1) if " ".join(others[i:i + 2]) in OWNER_NAMES]
            for start, x in things:
                for words in runs:
                    if (photographed or walker) and any(word in _ANIMAL_OWNERS for word in words):
                        continue
                    if any(set(pair) & set(words) and " ".join(pair) not in " ".join(words) for pair in pairs):
                        continue
                    if len(words) == 1 and _describes_someone(others, words[0]):
                        continue  # "a hoodie for my dog obsessed daughter" is no dog hoodie (E5, OW09)
                    one = words[:-1] + [words[-1][:-1]] if re.search(r"[^s']s$", words[-1]) else words
                    named = ([_AS_IN_A_NAME.get(words[0], words[0])] if n == 0 and bare and not skincare
                             and words == others[:1] and not (others[1:2] and others[1] in OWNER_NAMES) else words)
                    for name in dict.fromkeys(f"{' '.join(w)} {x}{p}" for w in (words, one, named)
                                              for p in ("", plural)):
                        product = None if _loose(name) or _said_only(name, lowered) else _name_of(name)
                        if product is not None and not (_toddlers_only(product)
                                                        and _UNAGED_CHILDREN.intersection(words)):
                            return start, m.end(2), product  # "bike for my kids" is no kids bike (item 14)
            for owner in [] if n or photographed or walker else _whose(lowered, m):
                for start, x in things:
                    for word in OWNER_NAMES[owner]:
                        if _said_only(f"{word} {x}", lowered):
                            continue  # "a bed for my 2 year old" is no toddler bed: a cot, as before (E5)
                        product = _name_of(f"{word} {x}") or _name_of(f"{word} {x}{plural}")
                        if product is None or (word == "pet" and product.name.split()[0] in ("dog", "cat")):
                            continue
                        if owner in _UNAGED_CHILDREN and _toddlers_only(product):
                            continue  # a 5 year old's bike is no balance bike, an 8 year old's sleeping bag no baby's
                        return start, m.end(2), product
    return _its_own_thing(lowered)


# My or our animal, a verb of up to three words, then his, her, its or their thing (item 14): "my dog chews his bed".
_ITS_OWN_THING = re.compile(r"\b(?:my|our)\s+(?P<owner>[a-z]+(?:\s+[a-z]+)?)\s+(?:[a-z']+\s+){1,3}?"
                            r"(?:his|her|its|their)\s+(?:own\s+|new\s+|old\s+)?"
                            r"(?P<thing>[a-z][a-z'-]*?)(?P<plural>s?)\b")


# Since E5 (1 Dec 2026, the re-review's KINDS row OW13) also my or our animal's thing: "my dog's bed is falling apart" is
# a dog bed.
_ITS_THING = re.compile(r"\b(?:my|our)\s+(?P<owner>[a-z]+(?:\s+[a-z]+)?)['\u2019]s\s+(?:own\s+|new\s+|old\s+)?"
                        r"(?P<thing>[a-z][a-z'-]*?)(?P<plural>s?)\b")


def _its_own_thing(lowered: str) -> tuple[int, int, ProductType] | None:
    """An animal's own thing, named with its owner's word (OWNER_NAMES): "my dog chews his bed" and "my dog's bed is
    falling apart" are a dog bed."""
    for m in [*_ITS_OWN_THING.finditer(lowered), *_ITS_THING.finditer(lowered)]:
        words = m["owner"].split()
        owner = next((w for w in (" ".join(words), words[-1], words[0]) if w in _ANIMAL_OWNERS), None)
        for word in OWNER_NAMES[owner] if owner else ():
            product = _name_of(f"{word} {m['thing']}") or _name_of(f"{word} {m['thing']}{m['plural']}")
            if product is not None and not (word == "pet" and product.name.split()[0] in ("dog", "cat")):
                return m.start("thing"), m.end("plural"), product
    return None


# A later phrase that says what X is for ("for dog walks" in "a coat for my husband for dog walks", "to play football").
_ANOTHER_PHRASE = re.compile(r"\s+(?:for|to\s+(?:practi[sc]e|play))\s+(?:(?:my|our|your|his|her|their|a|an|the)\s+)?"
                             r"([a-z0-9'-]+(?:\s+[a-z0-9'-]+){0,2})")


def _phrases_after(lowered: str, m: re.Match) -> list[list[str]]:
    """The words of each phrase after X in a match of _REVERSED, up to three phrases: Y's up to any later "for" or
    "to", then each later phrase's, read from the text ("a coat for my husband for dog walks": husband, dog walks)."""
    phrases, start, end = [], m.start(3), m.end(3)
    while len(phrases) < 3:
        words, at = [], start
        for w in re.finditer(r"[a-z0-9'-]+", lowered[start:end]):
            if w.group(0) in ("for", "to"):
                break
            words.append(w.group(0))
            at = start + w.end()
        more = _ANOTHER_PHRASE.match(lowered, at) if words else None
        if words:
            phrases.append(words)
        if more is None:
            break
        start, end = more.start(1), more.end(1)
    return phrases


# A thing both people and animals have, for an animal, with no pet's kind found, is asked about (the third re-review
# of 1 Dec 2026, item 14): people's boots are no dog's ("boots for my dog for winter walks"), nor a home's rug a
# horse's ("a rug for my horse", "a horse rug"); a blanket only for a horse, as dogs sleep on people's. Chosen by
# Claude, reported to Noemi.
_WORN_OR_LAID = re.compile(rf"(?:{_WORN_BY_BOTH.pattern}|rugs?)")
_A_HORSES = re.compile(r"\b(?:horse|pony)(?:'s|s'|\u2019s|s)?\s+(?:rugs?|blankets?)\b")


def _an_animals_thing(aside: str) -> bool:
    """Whether a request asks for a garment or a rug for an animal, or a blanket for a horse (see above)."""
    if _A_HORSES.search(aside):
        return True
    text = _past_shops(aside)
    for m in _REVERSED.finditer(text):
        thing = m.group(1) + m.group(2)
        if any(_WALKED.fullmatch(word) for word in m.group(3).split()):
            continue  # "a jacket for walking the dog" is the walker's
        for owner in _whose(text, m):
            if ((owner in _ANIMAL_OWNERS and _WORN_OR_LAID.fullmatch(thing))
                    or (owner in _HORSES and (_WORN_OR_LAID.fullmatch(thing) or re.fullmatch(r"blankets?", thing)))):
                return True
    return False


def _animal_owner(lowered: str) -> bool:
    """Whether the request says what it asks for is for an animal, "X for my Y" (OWNER_NAMES); never one it photographs
    ("lens for photographing birds" is a camera lens: _PHOTOGRAPHY)."""
    lowered = _past_shops(lowered)
    return not _photographed(lowered) and any(owner in _ANIMAL_OWNERS for m in _REVERSED.finditer(lowered)
                                                    for owner in _whose(lowered, m))


def _brands_category(lowered: str) -> str | None:
    """The one category of skincare, haircare and kitchen whose brands the request names, by the brand-lines list
    (data/brand_lines.json; 17 Oct 2026: "le creuset or staub" asks about kitchen products, "cerave or la roche posay"
    about skincare), but brands that are everyday words too (config.EVERYDAY_BRAND_WORDS: "global"); None otherwise."""
    from engine.config import EVERYDAY_BRAND_WORDS

    words = " " + " ".join(re.findall(r"[a-z0-9]+", lowered.replace("'", "").replace("’", ""))) + " "
    found = set()
    for brand, categories in _brand_categories().items():
        if len(brand) == 1 and (brand[0] in EVERYDAY_BRAND_WORDS or len(brand[0]) < 4):
            continue
        if f" {' '.join(brand)} " in words:
            found |= categories
    # One category only: a brand with lines in the general category too ("ikea") says nothing of which (18 Oct 2026).
    return next(iter(found)) if len(found) == 1 and found <= {"skincare", "haircare", "kitchen"} else None


@cache
def _brand_categories() -> dict[tuple[str, ...], set[str]]:
    """{a brand's plain words: the categories the brand-lines list has its lines in}, read once; and since 18 Oct 2026
    the skincare and haircare brands config.MAKER_SPELLINGS writes ("dupe for drunk elephant protini" asks about
    skincare); nothing from the list when it can't be read."""
    from engine.config import MAKER_SPELLINGS

    def plain(name: str) -> tuple[str, ...]:
        return tuple(re.findall(r"[a-z0-9]+", name.lower().replace("'", "").replace("’", "")))

    found: dict[tuple[str, ...], set[str]] = {}
    for category in ("skincare", "haircare"):
        for name in MAKER_SPELLINGS.get(category, ()):
            if plain(name):
                found.setdefault(plain(name), set()).add(category)
    try:
        from engine.brand_lines import load_brand_lines  # here: engine.brand_lines imports this module

        lines = load_brand_lines()
    except Exception:
        return found
    for line in lines:
        for name in (line.brand, *line.also_called):
            if plain(name):
                found.setdefault(plain(name), set()).add(line.category)
    return found


def _department_hinted(lowered: str) -> str | None:
    """The department whose words the request uses, by the longest of them found ("home gym" is fitness's, "home" the
    home's), the departments' order breaking a tie; None when it uses none."""
    found = [(len(hint), -i, department) for i, (department, hints) in enumerate(DEPARTMENT_HINTS.items())
             for hint in hints if _mentions_any(lowered, (hint,))]
    return max(found)[2] if found else None


# Names set aside by the words around them (the third re-review of 1 Dec 2026, item 9): a vacuum, a vac or a hoover for
# a pool, a hot tub, a spa or a pond, in either order, is no house's vacuum ("robot vac for my pool", "pond vacuum": a
# question), and an air freshener's or a diffuser's vent clip is no car phone mount ("car diffuser vent clip for
# essential oils" is a diffuser). Chosen by Claude, reported to Noemi.
_WATER = (r"(?:(?:swimming|paddling|above\s+ground|inflatable|garden|fish|koi)\s+)?"
          r"(?:pool|hot\s*tub|spa|pond|jacuzzi)s?"
          r"(?!\s+(?:tables?|rooms?|area|house|days?|breaks?|treatments?|vouchers?|robes?|towels?)\b)")
_SET_ASIDE_BY_ITS_WORDS = re.compile(
    rf"\b{_WATER}\s+(?:robot\s+)?(?:vac|vacuum|hoover)(?:s|es)?\b"
    rf"|\b(?:(?:robot(?:ic)?|cordless|handheld)\s+)?(?:vac|vacuum|hoover)(?:s|es)?"
    rf"(?:\s+(?!for\b|in\b)[\w'\u2019-]+){{0,3}}?\s+(?:for|in)\s+(?:(?:my|our|the|a|an)\s+)?{_WATER}\b"
    r"|\bvent\s+clips?\s+for\s+(?:(?:my|our|a|an|the|some)\s+)?(?:car\s+)?(?:air\s+fresheners?|fresheners?"
    r"|essential\s+oils?|diffusers?|scents?|fragrances?)\b"
    r"|(?<=diffuser\s)vent\s+clips?\b|(?<=diffusers\s)vent\s+clips?\b"
    # since the third re-review of 1 Dec 2026 (item 15) a dryer or a dehumidifier for hearing aids, a medical device's
    # (asked about: "hearing aid dryer" had been a tumble dryer)
    r"|\bhearing\s+aids?\s+(?:dryers?|driers?|dehumidifiers?)\b"
    r"|\b(?:dryers?|driers?|dehumidifiers?)\s+for\s+(?:(?:my|our|his|her|their|a|an|the)\s+)?hearing\s+aids?\b"
    # since M1c (2 Dec 2026, M1b-safety's report: "magnesium bath flakes before bed" had been a bed frame) a bed one goes
    # to, or something is done before, is no bed frame: only "bed" is blanked, so "takes them before" still says a dose
    r"|(?<=\bbefore\s)bed\b|(?<=\bgo\sto\s)bed\b|(?<=\bgoes\sto\s)bed\b|(?<=\bgoing\sto\s)bed\b"
    r"|(?<=\bwent\sto\s)bed\b|(?<=\bget\sinto\s)bed\b|(?<=\bgets\sinto\s)bed\b")


def _set_aside_by_its_words(lowered: str) -> list[tuple[int, int]]:
    """(start, end) of each name the words around it set aside (_SET_ASIDE_BY_ITS_WORDS)."""
    return [(m.start(), m.end()) for m in _SET_ASIDE_BY_ITS_WORDS.finditer(lowered)]


def _set_aside(lowered: str, phrases: tuple[str, ...]) -> str:
    """The text with every one of these phrases blanked out (same length, so positions don't move). A phrase that starts
    inside a product's name found before it stays (14 Oct 2026): "oven safe" in "a dutch oven safe to 260c" is part of
    the Dutch oven's name, which is what the request asks for. So does one inside a product's longer name (the general
    category, 14 Oct 2026): "car wash" in "car wash soap", "nail clippers" in "dog nail clippers"."""
    for start, end in _set_aside_spans(lowered, phrases) + _set_aside_by_its_words(lowered):
        lowered = lowered[:start] + " " * (end - start) + lowered[end:]
    return lowered


def _set_aside_spans(lowered: str, phrases: tuple[str, ...]) -> list[tuple[int, int]]:
    """Where _set_aside blanks the text: (start, end) of each of these phrases not inside a product's name."""
    named = [(start, end) for start, end, _ in _find_matches(lowered, strong=True)]
    return [(m.start(), m.end()) for m in _phrases_pattern(tuple(phrases)).finditer(lowered)
            if not any(start < m.start() < end or (start <= m.start() and m.end() <= end
                                                    and end - start > m.end() - m.start()) for start, end in named)]


def set_aside_stretches(lowered: str) -> list[tuple[int, int]]:
    """The stretches of a request (lowercase) that the rules read as something else than the product whose word they
    hold (14 Oct 2026, the routing audit): each look-alike they set aside ("hand blender", "tomato knife"), and each
    name followed by a word for a thing made for it, with that word ("ipad case"). The open model's answer is checked
    against them (engine.query_model): a product found only inside one, such as "knife" in "tomato knife" or "ipad" in
    "ipad case", isn't what the request names, and would bring back the very type the rules set aside."""
    return _set_aside_spans(lowered, LOOKALIKES) + _set_aside_by_its_words(lowered) + accessory_stretches(lowered)


def accessory_stretches(lowered: str) -> list[tuple[int, int]]:
    """(start, end) of each product's name in a request (lowercase) followed by a word for a thing made for it, with
    that word ("ipad case", "guitar strings": ACCESSORY_WORDS): the things the request names that way."""
    aside = _set_aside(lowered, LOOKALIKES)
    stretches = []
    for start, end, _ in _find_matches(aside, strong=True) + _find_matches(aside, strong=False):
        accessory = _ACCESSORY_AFTER.match(aside, end)
        if accessory is not None:
            stretches.append((start, accessory.end()))
    return stretches


_PHRASE_PATTERNS: dict[tuple[str, ...], re.Pattern] = {}


def _phrases_pattern(phrases: tuple[str, ...]) -> re.Pattern:
    """One pattern for a list of phrases, longest first, each whole with a plural "s" allowed; made once per list."""
    if phrases not in _PHRASE_PATTERNS:
        alternatives = "|".join(re.escape(p) for p in sorted(set(phrases), key=len, reverse=True))
        _PHRASE_PATTERNS[phrases] = re.compile(rf"\b(?:{alternatives})s?\b" if alternatives else r"(?!)")
    return _PHRASE_PATTERNS[phrases]


def _clues_that_fit(found: list[ProductType], lowered: str) -> list[ProductType]:
    """Products found by a clue word alone, less the skincare ones in a request about hair (11 Oct 2026): "cream" in
    "curl cream for curly hair" is a styling product, not a moisturiser. The request is then asked about, or placed by
    the open model. Since the second re-review of 1 Dec 2026 (item 13) a harness is a dog harness only with a pet's
    word ("a harness for my puppy", "dog chest harness"): a chest harness for climbing, running or a camera, or a safety
    harness, is asked about. Chosen by Claude, reported to Noemi."""
    if not _PET_WORD.search(lowered):
        found = [p for p in found if p.name != "dog harness"]
    if not _mentions_any(lowered, CATEGORY_HINTS["haircare"]):
        return found
    return [p for p in found if p.category != "skincare"]


_PET_WORD = re.compile(r"\b(?:pets?|" + "|".join(sorted(_ANIMAL_WORDS, key=len, reverse=True)) + r")\b")


def _mentions_any(lowered: str, words: tuple[str, ...], skip_requirements: bool = False) -> bool:
    for word in words:
        for m in re.finditer(rf"\b{re.escape(word)}s?\b", lowered):
            if skip_requirements and re.match(r"[- ]?(free|safe)\b", lowered[m.end():]):
                continue
            return True
    return False


# --- Requirements and search terms ---

# Stated requirements, written the way shoppers type them, mapped to one short name each.
MUST_HAVES = {
    "fragrance-free": (r"fragrance[- ]free", r"unscented", r"(no|without) (added )?fragrance", r"perfume[- ]free"),
    "non-comedogenic": (r"non[- ]?comedogenic", r"(won't|doesn't|does not|will not) clog pores"),
    "no white cast": (r"(no|without a?) white cast",),
    "cruelty-free": (r"cruelty[- ]free",),
    "vegan": (r"vegan",),
    "reef-safe": (r"reef[- ]safe",),
    "plastic-free": (r"plastic[- ]free", r"(no|without) plastic"),
    "stainless steel": (r"stainless( steel)?",),
    "dishwasher-safe": (r"dishwasher[- ]safe",),
    "induction-compatible": (r"induction",),
    "temperature control": (r"(variable )?temp(erature)? control", r"variable temperature"),
}


def find_must_haves(text: str) -> list[str]:
    """Requirements in the order they appear, each named once."""
    lowered = text.lower()
    found = []  # (position, name)
    for name, patterns in MUST_HAVES.items():
        positions = [m.start() for pattern in patterns for m in re.finditer(rf"\b{pattern}\b", lowered)]
        if positions:
            found.append((min(positions), name))
    return [name for _, name in sorted(found)]


def type_asks(text: str, product_type: str | None) -> list[str]:
    """What the request's words ask for only of a product type that has the fact (config.TYPE_ASKED_WORDS; 18 Oct 2026:
    "non toxic" asks a frying pan or a saucepan for PFAS-free, and nothing of a moisturiser), in the order the request
    names them."""
    return [asked for _, asked, _ in type_asked_spans(text, product_type)]


def type_asked_spans(text: str, product_type: str | None) -> list[tuple[int, str, int]]:
    """(where it starts, what is asked, where it ends) of the first of each config.TYPE_ASKED_WORDS ask the request
    (`text`, as typed) makes of its product type."""
    found = []
    lowered = text.lower().replace("’", "'")
    for asked, entry in TYPE_ASKED_WORDS.items():
        if entry["fact"] not in PRODUCT_FACTS_BY_TYPE.get(product_type or "", ()):
            continue
        matches = [m for pattern in entry["words"] for m in re.finditer(rf"\b{pattern}\b", lowered)]
        if matches:
            first = min(matches, key=lambda m: m.start())
            found.append((first.start(), asked, first.end()))
    return sorted(found)


def search_terms(product_type: str, constraints: Constraints) -> list[str]:
    """What to search for, most specific first. Each search costs credits, so at most three. An ingredient-led request
    is searched by its ingredients' names ("salicylic acid"), a typed one with an ingredient by both ("salicylic acid
    cleanser") first (13 Oct 2026)."""
    led = ingredients_of_type(product_type)
    if led:
        product_type = shown_ingredients(led)
    terms = []
    if constraints.ingredients and not led:
        terms.append(f"{shown_ingredients(constraints.ingredients)} {product_type}")
    if constraints.skin_types:
        terms.append(f"{product_type} for {' '.join(constraints.skin_types)} skin")
    if constraints.must_haves:
        terms.append(f"{constraints.must_haves[0]} {product_type}")
    if constraints.min_years:
        terms.append(f"{product_type} that lasts")
    terms.append(product_type)
    return terms[:2] + terms[-1:] if len(terms) > 3 else terms


# --- The whole of module 1 ---

# Real words one letter away from a product or skin-type word: never "corrected" into it. Since 14 Oct 2026 (kitchen
# appliances) also "cooked" and "cooler" ("cooker"), "toasted" ("toaster"), "blended" and "bender" ("blender"), "juices",
# "juiced" and "juicier" ("juicer"), "microwaved" ("microwave").
_REAL_WORDS = {"cleaner", "cleaners", "cooked", "cooler", "coolers", "toasted", "blended", "bender", "juices", "juiced",
               "juicier", "microwaved",
               # 18 Oct 2026 (the ws-names builder): a stocking filler is a small present, never a "stocking filter"
               "filler", "fillers",
               # M1d (2 Dec 2026, verify-1202's K-24): a conker is never a cooker
               "conker", "conkers"}


# Long product nouns of the general category that people often misspell (14 Oct 2026; chosen by Claude): typos are
# corrected into these, and into the first types' words, only. The category's other words are everyday English
# ("sports", "stands", "printer" next to "pointer", "detergent" next to "deterrent") that a one-letter slip would turn
# real words into ("dark spots" into "dark sports"); they are protected from correction instead.
GENERAL_TYPO_WORDS = (
    "vacuum", "mattress", "headphones", "earbuds", "dishwasher", "dehumidifier", "humidifier", "refrigerator",
    "binoculars", "treadmill", "trampoline", "skateboard", "toothbrush", "deodorant", "mascara", "eyeliner",
    "eyeshadow", "lipstick", "sunglasses", "umbrella", "wardrobe", "suitcase", "backpack", "laptop", "keyboard",
    "smartwatch", "soundbar", "turntable", "kettlebell", "dumbbells", "barbell", "hammock", "flashlight", "headlamp",
    "chainsaw", "lawnmower", "screwdriver", "multimeter", "thermostat", "doorbell", "stroller", "pushchair", "bassinet",
    "microphone", "telescope", "wheelbarrow", "trousers", "leggings", "underwear", "pyjamas", "pajamas", "sneakers",
    "epilator", "bicycle", "helmet", "monitor", "webcam", "notebook", "foundation",
)


def _typo_vocabulary() -> tuple[frozenset[str], dict[str, tuple[str, ...]]]:
    """The words a word is never corrected from (every product name's long words), and the words typos are corrected
    into, by first letter: the first types' long words, the skin types', the active ingredients' and GENERAL_TYPO_WORDS."""
    def long_words(texts: Iterable[str]) -> set[str]:
        return {w for text in texts for w in text.split() if len(w) >= 6}

    first = {p.name for p in FIRST_PRODUCT_TYPES}
    targets = long_words(k for p in FIRST_PRODUCT_TYPES for k in p.keywords + p.hints)
    targets |= long_words(t for name, words in TITLE_WORDS.items() if name in first for t in words)
    targets |= {s for s in SKIN_TYPES if len(s) >= 6 and "-" not in s}
    # The active ingredients' words too (13 Oct 2026): "azeliac" is azelaic.
    targets |= {w for entry in INGREDIENTS.values() for pattern in entry["asked"]
                for w in re.findall(r"[a-z]+", pattern) if len(w) >= 6}
    targets |= set(GENERAL_TYPO_WORDS)
    # The names people use (request_names, 30 Nov 2026) are protected, never targets: their words are everyday ones a
    # slip would turn real words into ("bitter" into "butter", "soothing" into "smoothing", "tuning" into "toning").
    protected = targets | long_words(k for p in PRODUCT_TYPES for k in p.keywords + p.hints + p.request_names)
    protected |= long_words(t for words in TITLE_WORDS.values() for t in words)
    # An owner's words (OWNER_NAMES' breeds; E5, 1 Dec 2026) are never mended either: "my cocker" is no "cooker".
    protected |= {w for owner in OWNER_NAMES for w in owner.split() if len(w) >= 5}
    by_letter: dict[str, list[str]] = {}
    for word in targets:
        by_letter.setdefault(word[0], []).append(word)
    return frozenset(protected), {letter: tuple(words) for letter, words in by_letter.items()}


_VOCABULARY, _VOCABULARY_BY_LETTER = _typo_vocabulary()  # made once


def _plural_of(a: str, b: str) -> bool:
    """Whether one word is the other with a plural ending: never a typo ("stand" isn't "stands" misspelt)."""
    return a in (b + "s", b + "es") or b in (a + "s", a + "es")


def correct_typos(text: str) -> str:
    """Fixes one wrong letter in a long product or skin-type word ("clenser" -> "cleanser", "sensitve" ->
    "sensitive"). Only when the word keeps its first letter (typos rarely change it: "settle" isn't "kettle"),
    the fix is unambiguous, and the word isn't a real word of its own ("cleaner")."""

    def fix(match: re.Match) -> str:
        word = match.group(0)
        lowered = word.lower()
        if len(lowered) < 5 or _known_word(lowered) or _real_word_near_names(lowered):
            return word  # nor a word the second pass keeps ("copper", "juice", "persona": M1f, rule 7)
        candidates = {v for v in _VOCABULARY_BY_LETTER.get(lowered[0], ())
                      if one_edit_apart(lowered, v) and not _plural_of(lowered, v)}
        return candidates.pop() if len(candidates) == 1 else word

    return re.sub(r"[A-Za-z]+", fix, text)


# The second typo pass (30 Nov 2026, the 80/20 round, PLAN.md WS-1): only for a request the first pass leaves without a
# product, into the long words (5 letters or more) of every type's names, from a word of config.SECOND_TYPO_MIN letters
# or more, with one letter wrong, missing or added, or two letters next to each other swapped ("kettel"). A word is
# mended only when mending it alone finds a product one of whose names holds the mended word: "mattres for a bad back"
# is a mattress, and "back" never becomes "black". Chosen by Claude, reported to Noemi. On every type's own name with one
# letter of its longest word dropped, swapped or wrong, 74%, 84% and 83% of the requests are understood (36%, 6% and 38%
# before; 80%, 85% and 85% on 30 Nov 2026, before real words were kept as they are, 1 Dec 2026), and the demo and
# example requests route as before.
def _swapped_apart(a: str, b: str) -> bool:
    """Whether two letters next to each other, swapped, turn a into b ("kettel", "kettle")."""
    if len(a) != len(b) or a == b:
        return False
    differ = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
    return len(differ) == 2 and differ[1] == differ[0] + 1 and a[differ[0]] == b[differ[1]] and a[differ[1]] == b[
        differ[0]]


# English words people write (in the threads of the frozen library of 30 Nov 2026, 5 times or more) that the second
# pass would otherwise mend into a word of a type's names ("back" into "black", "tens" into "tents"): never mended.
# Words of /usr/share/dict/words with plain endings, chosen by a script once; no comment's text is kept.
_REAL_WORDS_AGAIN = frozenset("""
accept adapted aeon aero aire alex america americas ample analogy angel angle angled ankle anole apply apron
ascent auction babied back backing backs baggy bakes balanced band bands bangs banks bans bashing basin basis
bath bathe batters batting battle beach beaches bead beaker bear beard bears beast beaten beats beech beets
bells belly bench bending bends bent benton beside beta bets better betty bill bills bind birks bites
bitter black bladed blame bland blank blanks blaze bleach bleeding blend blends blinding blink block blush
blushers boar board boats boils bolster bolts bonding bonds bones books boos boost boosted boosts boot
boots boring borrow bottled bounce bounced bounces bowers boxer brad braid brain brake brakes bran brands
braze break breasted breed brewed brittle broad bronze bronzed brush brushed budge build bully bumble bummer
bunch bunches burger burned burrow burton bush bushes buster buttery caddy cages cakes calibrate calling camber
came camel camp cane canon cares caring carried carries cats causes cellar certain chai chain chains chair champ
chance chang changed changer changers chapping char charged charges charming cheat cheesy chews chili chill chin
chipping choke choking chopped chose chucked clasp clean cleaned cleans cleanse cleansed cleanses clearing
clears clever click clicks clipped clock clone close closer closes cloths clove clump clutter coach coals coast
coiling colid color comb combs comfortably commute compete completed concealed concern condensed conditioned
connection connector contained contract convert converted cooled copper cords core cores corns corps costing
costs cots cough counted couple coupler couples cove crack craze creak cream creams creamy create creates cries
crock crocs crows cruise crushed crushes cures curled curry cuter dairy daisy danner decking designed detailed
dicing diffuse diffused dispense ditch diva dive diver divine doable done doubled doubly drank dressed dressy
dried drier dries drive driven drives drove drugs drunk dryer duet dying eager ease eaten edge edged edges
elevate enter eraser exact exfoliated expect export fading fair fairly fancy father fats feathered feeling
fender fenders file files filet filing finer fingers fired firing fist fixer fixes flak flame flaps flash flashy
flask flaws flesh flips floats flood flooding floss flour flows flush folded font format former fragranced
framed framer fraying freezes fried fringe frost froze full funny gain gamer games gates gats genre getting gill
glass glassy globe gloss glossy glows grabs grail grainy grams grant grasp grass grate grated grates greater
grinded gross guess gust halfway handy hanes hanks hardness harman hart hated haters hating headed heading
healed healing healthy hear heard hearing hears hearty heat heather hiding highlighted holes homes hones hood
hoods hopes hoping horse horses hose house housed houses howdy hubby hurting hydra iconic impart inclined
insulate insulted integrate integrates ions jacked join juice juicy jumped kernel kick kicks killed knifes
knitter lacks laser lasers lash lashes late later latter lauder launch lawyer layer leach leader leaks leans
leaps lease least leds lends lengthy letter level lever levers lifer lightning liked liking line linea linear
lined linen liner lines lining linked liquidy listing liter lived loaded loaders loads loafer loaner longer
looks loosen looser lose louder lover loving lumen machined macro maintained make makes marker markers marking
marks masking mass massaged maxing mazing meal measured median mental message meteor meter micro micron milder
miles milled mince minced mister mite miter mites mixed mixer mixes modes monkey mont moose moss mous mouses
mousse movers moves mowed nice nigh nina noisy nose olympia opened paces packed packet pain pains paint painters
pairs palate pallet pamper panel pans pant pants para park parker parking parks part parting partly parts past
paste pasty pata patched patchy path patrol paying peeled peppers persona petal petty phillips phono picker
picking picks piles pinch pint pitch pitched pivot place placed places plaid plan plane planer planes planet
plank planned plans plant plants plaster plasters plate platter platy played plumps plus point pointer points
pointy polished poof poplar popped poppy pores ports poses pots potter potty powdered powdery power powers
practiced prayer pretty price pride prima prime print printed prints prize prob probs produces professor prone
prose proto prove pucks puddle puff puffs pulse punchy pups pure puree purge purified putty quart quarts quiet
quit races racking rage ragged rained raise raises rang ranger ranks rating ratio raving razer reamer receive
received reclined reclines recover remove removed removes resets retin revere reversed ricer rider riders rigged
rigs rise rises rising river rivers robes rocked rocket rocks roles rolled romand root roper roses rouge route
routes rover rubbed rubbery ruby ruining rusts sacks saddle safely sage sale sales salomon salon salvage sand
sanded sands satin satiny saute save saver savers sawing scale scaling scalp scalps scaly scanned scar scare
scarring scars scary scene scoot scrap scratched scratches scream screaming scree sealed seals seam seams
searing sears seas seater sebum seed seeing seep seeping self sell seller sellers selling senior sent server
serves serviced sets settle settling shade shake shaken shakes shaking shall shame shape shapes shaping share
shared shares sharing sharpened shave shaved shaves sheen sheep sheer shelf shell shelly shes shift shifts shill
shipping shirt shocks shoot shooters shops short shot shots shout shove shoved shoving showed shows shredded
shuffle sick siding silicon simmer sing sits sitting skilled skirt skirts slate slats sleek sleeker sleepy
sleeved slice sliced slices slick slider sling slipped slippery slipping slippy slit slower slung small smarter
smell smoke smoked smokes smoky smoldering snacks sneak soaks sock soon soot sort sorts sourced space spaced
spaces spade spare spares sparking speak speedy spell spend spent spewing spice spicy spike spine spit spite
spoke sport sporty spots sprayed springy squad squeak squeaks squeezed squish stack stacks stag stain stair
stairs stake stale stan stank star stare staring start started state stead steak steal stealing steam steamed
steaming steep steeper steeping steer stem sticky stiffer still sting stink stinks stir stock stocks stole stone
stood store storing stove straightened strain strains strand strands strap straw stray streak stringy strip
strop structure stuck stuffed stumble styled suave sucks suffer suite suites swaddled swaddlers swatch swears
sweated sweats sweep sweeping sweet swell swing table tack tail tale tales talks tangled tangly tasks tasted
tees tended tends tens tensor tenth tents term tested tests texts textured thanks them there thermo thorough
though threw thrown tied tiers ties tiles tilted tilts time timer times tinder tines tingle tinned tints tired
tires titles tommy tone toned toner tones tons topped touch touches towel tower toying trace tracked
trailer trailing train trained trans trap traps tread tret trial trick trickers tries trimmed trip trips trough
truck trucking trucks tumbled tuning types unlike vanish wager waist waited waiting waking walled warmed washed
washes wasted wasting watched water watery wedged weigh weighed weighs welding wether while whine whisk whose
wicker wider widow winner wipe wiped wipes wires wishing witch wives woolen wright write
""".split()) | {"biker", "bikers", "googled", "runnier"}  # and, by the same count, those REAL_WORDS_FILE has kept since
# the re-review of 1 Dec 2026 (item 6) no longer holds
# "detangle" is a word of its own, though too rare in the threads for the count, never "detangler" misspelt (the second
# re-review of 1 Dec 2026, item 15: "a comb to detangle damp curls" had become a leave-in conditioner).
_REAL_WORDS_AGAIN |= {"detangle", "detangles", "detangled"}


@cache
def _second_vocabulary() -> dict[str, tuple[str, ...]]:
    """Every type's long name words (5 letters or more, letters only), by first letter. Not the names people use
    (request_names): slang close to everyday words ("barby", "smalls") would take them ("baby", "smells")."""
    words = {w for p in PRODUCT_TYPES for k in p.keywords for w in re.findall(r"[a-z]+", k) if len(w) >= 5}
    by_letter: dict[str, list[str]] = {}
    for word in sorted(words):
        by_letter.setdefault(word[0], []).append(word)
    return {letter: tuple(found) for letter, found in by_letter.items()}


@cache
def _name_words(product_type: str) -> frozenset[str]:
    """The words of a type's own name and of all its names."""
    product = next((p for p in PRODUCT_TYPES if p.name == product_type), None)
    names = (product.name, *product.keywords, *product.request_names) if product else ()
    return frozenset(w for name in names for w in re.findall(r"[a-z]+", name))


# Real words the second pass never mends (1 Dec 2026, the review of the 80/20 round, finding 1: "guitar tuner" had
# become a toner, "slug deterrent" a laundry detergent and "compute stick" a desktop computer). A word is mended only
# when it is no real English word, nor a real word's plural or its -ed, -ing or -er form. The site's image has no word
# list, so the real words one letter or one swap away from a word of a kind's names are kept in a small file, made once
# from Webster's Second International Dictionary (1934, public domain, the word list of every Mac,
# /usr/share/dict/web2) and from the kinds' own names: real_words_file_text() makes it, and
# engine/tests/test_query_8020.py checks it against today's names wherever the dictionary is there. It holds no
# thread's text.
REAL_WORDS_FILE = Path(__file__).resolve().parent / "data" / "real_words_near_names.txt"
# Real names the 1934 dictionary lacks (the third re-review of 1 Dec 2026, item 10: round 2's list had dropped them, so
# "perler beads" became a peeler): brands and products (Perler and Kilner, IKEA's Helmer, Linjer, Rolfing, a pooper
# scooper) and today's words for whom and what products are for (a prepper, stimming, a BMXer and BMXing, an e-biker, a
# board gamer). The list holds them as it holds the dictionary's words. Chosen by Claude, reported to Noemi.
REAL_NAMES_THE_DICTIONARY_LACKS = frozenset({
    "bmxer", "bmxing", "boardgamer", "ebiker", "helmer", "kilner", "linjer", "perler", "pooper", "prepper", "rolfing",
    "stimming",
})

# Words a public repository doesn't spell out, swearing and slurs (1 Dec 2026: the repo is public and part of her job
# search): never mended, and written in no list here, so kept as the SHA-256 of each word's plain form.
_UNSPOKEN = frozenset("""
08a841e996781e9e77d30a4e4420a8f501a280b00624e6d1224bf54aaff73eba
0f28c4960d96647e77e7ab6d13b85bd16c7ca56f45df802cdc763a5e5c0c7863
120f6e5b4ea32f65bda68452fcfaaef06b0136e1d0e4a6f60bc3771fa0936dd6
158869a97379229b7681efae9d7f9c9214134e836d649ba53477c0c111414d59
566f532d486c947709d3d0e6b7575af8380248db66dada211d58eb00ad585297
6ac3c336e4094835293a3fed8a4b5fedde1b5e2626d9838fed50693bba00af0e
796e43a5a8cdb73b92b5f59eb50610cea3efa8ce229cd7f0557983091b2b4552
7bc671151cbfaee7f32cd56e86a87b0be30fde8dc72c7f236d3ab2ce42cddbd5
80d71140f751394c4712bf46d6b65abfa0184a35553dc2cb1b41546fbe2afa1a
85fc17f7069acd39a5c636cd0a6530651096128da447959f5e250824857dc559
89133bc00e9b3eb8698d9b7660f45f0eb060a8d7272db6c99af712699bfcc71f
8f5083e3e5c7dc8932f2bf58212f963f3a44752618c96297f82623f736c52738
958ce5c321d2549986d4bee8c5ac187783128950aa14fb0f2a8e5eb5e5187a48
9915ba2d822280f22c283df4e76584a40e0119fc58f73c5f84d4fdb04d04fa6f
9ae315a94e428a7ee3b5e48adae6541965d93b86acf10ffa1c45b93b6fe577b4
ad505b0be8a49b89273e307106fa42133cbd804456724c5e7635bd953215d92a
c2c3b68b48832afd9a4dbdd474c1b6c81c8baecdb71446f9947dac72dd0fe93d
c6c48631228774bb4a65f0b553aa404a75c56616ab27c7fe37896ab698a38ccf
cbbd0f71af28b3bf363e4382bb5cf80fdd92ef595e3fc6a745d07b897c066f56
d75a838dc758ba17f28bd8dbac605cb70c35465263d5733164521de2f7ef7926
dd92623b0a4b255f87cc4aaee7990ee182d91db49189df6229ce65b5e9d960da
e512a05583448f44790783f986b1f36925c8cfc42338ca0e1caa637755bd15ae
e99d55248f67be7623332be8dabcd143ce2495eb923860b4ed0d963621ece901
f50c51ed2315dcf3fa88181cf033f8029cac64f7dea4048327ca032ec102ea74
""".split())


def _doubles_its_last_letter(word: str) -> bool:
    """Whether a word doubles its last letter before -ed, -ing and -er ("stop", "stopped"): one short vowel between
    consonants at its end."""
    return (len(word) >= 3 and word[-1] not in "aeiouwxy" and word[-2] in "aeiou" and word[-3] not in "aeiou")


def _plurals(word: str) -> set[str]:
    """A word's plural (or its -s form), written the regular way ("bakes", "boxes", "berries", "potatoes")."""
    if word.endswith(("s", "x", "z", "ch", "sh")):
        return {word + "es"}
    if word.endswith("y") and len(word) > 1 and word[-2] not in "aeiou":
        return {word[:-1] + "ies"}
    return {word + "s", word + "es"} if word.endswith("o") else {word + "s"}


def _regular_forms(word: str) -> set[str]:
    """A word with its plural and its -ed, -ing and -er forms, and their plurals, written the regular way ("bake",
    "bakes", "baked", "baking", "baker", "bakers", "bakings")."""
    forms = {word} | _plurals(word)
    consonant_y = word.endswith("y") and len(word) > 1 and word[-2] not in "aeiou"
    for ending in ("ed", "er"):
        if word.endswith("e"):
            forms.add(word + ending[1:])
        elif consonant_y:
            forms.add(word[:-1] + "i" + ending)
        else:
            forms.add(word + ending)
            if _doubles_its_last_letter(word):
                forms.add(word + word[-1] + ending)
    if word.endswith("e") and not word.endswith(("ee", "ye", "oe")):
        forms.add(word[:-1] + "ing")
    else:
        forms.add(word + "ing")
        if _doubles_its_last_letter(word):
            forms.add(word + word[-1] + "ing")
    return forms | {form + "s" for form in forms if form.endswith(("er", "ing"))}


def _a_real_form(word: str, plain: set[str]) -> bool:
    """Whether a word is a real one by a dictionary's and the kinds' names' words (`plain`): one of them, a plural of
    one, the -ed or -ing form of one that `plain` shows inflected, with a regular form of its own ("cleaned": "clean"
    has "cleaner" and "cleaning"), or the -er form of an adjective, which `plain` shows by its -ly or -ness ("larger",
    "sweeter", "stickier"). Never another -er form it doesn't hold itself (the re-review of 1 Dec 2026, item 6:
    "claner", "heter" and "traners" had been made real words of "clan", "het" and "tran")."""
    for stem in _plain_forms_of(word):
        if stem not in plain:
            continue
        if word == stem or word in _plurals(stem):
            return True
        forms = _regular_forms(stem) - {stem} - _plurals(stem)
        if word in {f for f in forms if f.endswith(("er", "ers"))}:
            adverbs = {stem[:-1] + "ily", stem[:-1] + "iness"} if stem.endswith("y") else {stem + "ly", stem + "ness"}
            if (adverbs | ({stem[:-2] + "ly"} if stem.endswith("le") else set())) & plain:
                return True
        elif word in forms and any(f in plain for f in forms) and _twin(word, stem) not in plain:
            return True
    return False


def _twin(word: str, stem: str) -> str:
    """The other spelling of a stem's -ed or -ing form, its last letter doubled or not ("cuting" and "cutting"): when
    the dictionary holds one, the other is a typo of it."""
    for ending in ("ings", "ing", "ed"):
        if word == stem + ending:
            return stem + stem[-1] + ending
        if word == stem + stem[-1] + ending:
            return stem + ending
    return ""


_ENDINGS_OF_FORMS = ("s", "es", "ies", "d", "ed", "ied", "r", "er", "ier", "ing", "rs", "ers", "iers", "ings")


def _plain_forms_of(word: str) -> set[str]:
    """Every word this one could be a regular form of, itself included (_regular_forms backwards, generously)."""
    found = {word}
    for ending in _ENDINGS_OF_FORMS:
        if word.endswith(ending) and len(word) > len(ending) + 1:
            stem = word[:-len(ending)]
            found |= {stem, stem + "e", stem + "y", stem[:-1]}
    return found


def _unspoken(word: str) -> bool:
    """Whether a word is one of _UNSPOKEN's, or a regular form of one."""
    return any(hashlib.sha256(plain.encode()).hexdigest() in _UNSPOKEN for plain in _plain_forms_of(word))


@cache
def _short_name_words() -> frozenset[str]:
    """The words of kinds' names too short for _VOCABULARY (which holds those of 6 letters or more) and long enough to
    be mended: every kind's name, names people use, clue words and title words. A name's own word is never a typo
    ("padel" isn't "panel")."""
    texts = [t for p in PRODUCT_TYPES for t in (p.name, *p.keywords, *p.request_names, *p.hints)]
    texts += [t for words in TITLE_WORDS.values() for t in words]
    return frozenset(w for text in texts for w in re.findall(r"[a-z]+", text.lower()) if SECOND_TYPO_MIN <= len(w) < 6)


@cache
def _real_words_by_start() -> dict[str, str]:
    """REAL_WORDS_FILE's words by their first two letters, each group one string ("\\nbaker\\nbakers\\n"): read once,
    the first time the second pass runs, and kept in about a tenth of the memory a set of the words takes."""
    groups: dict[str, list[str]] = {}
    for line in REAL_WORDS_FILE.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            groups.setdefault(line[:2], []).append(line)
    return {start: "\n" + "\n".join(words) + "\n" for start, words in groups.items()}


def _real_word_near_names(lowered: str) -> bool:
    """Whether REAL_WORDS_FILE holds a word."""
    return f"\n{lowered}\n" in _real_words_by_start().get(lowered[:2], "")


def _known_word(lowered: str) -> bool:
    """Whether the second pass leaves a word as it is, REAL_WORDS_FILE apart: too short, a word the first pass protects
    (_VOCABULARY, _REAL_WORDS), one of _REAL_WORDS_AGAIN, a word of kinds' names, or unspoken."""
    return (len(lowered) < SECOND_TYPO_MIN or lowered in _VOCABULARY or lowered in _REAL_WORDS
            or lowered in _REAL_WORDS_AGAIN or lowered in _short_name_words() or _unspoken(lowered))


def _mend_candidates(lowered: str) -> set[str]:
    """The long words of kinds' names a word may be a typo of: one letter wrong, missing or added, or two next to each
    other swapped, the first letter kept. Never the word's own plural or singular ("stand" isn't "stands" misspelt), but
    the missing "s" of a double one ("mattres")."""
    return {v for v in _second_vocabulary().get(lowered[0], ()) if v != lowered
            and (one_edit_apart(lowered, v) or _swapped_apart(lowered, v))
            and (not _plural_of(lowered, v) or (v == lowered + "s" and lowered.endswith("s")))}


def _mends_again(text: str) -> list[tuple[int, int, str]]:
    """The second pass's possible mends, (start, end, the word mended): a word that is no real word (_known_word,
    REAL_WORDS_FILE) and whose fix is unambiguous (_mend_candidates)."""
    mends = []
    for match in re.finditer(r"[A-Za-z]+", text):
        lowered = match.group(0).lower()
        if _known_word(lowered) or _real_word_near_names(lowered):
            continue
        candidates = _mend_candidates(lowered)
        if len(candidates) == 1:
            mends.append((match.start(), match.end(), candidates.pop()))
    return mends


def real_words_near_names(dictionary: Iterable[str]) -> list[str]:
    """What REAL_WORDS_FILE holds: the words of a dictionary and of the kinds' names, with their regular forms, and the
    real names it lacks with their plurals (REAL_NAMES_THE_DICTIONARY_LACKS), that the second pass could mend (one
    letter or one swap away from a long word of a kind's names, the first letter kept), less the words it leaves as
    they are anyway (_known_word)."""
    plain = {w.lower() for w in dictionary if w.isalpha()}
    names = REAL_NAMES_THE_DICTIONARY_LACKS | {w + "s" for w in REAL_NAMES_THE_DICTIONARY_LACKS if w.endswith("er")}
    plain |= {w for p in PRODUCT_TYPES for t in (p.name, *p.keywords, *p.request_names, *p.hints)
              for w in re.findall(r"[a-z]+", t.lower())}
    letters = "abcdefghijklmnopqrstuvwxyz"
    found = set()
    # since M1f (2 Dec 2026, verify-1202c's K-1 to K-3, the coordinator's rule 7): the first pass's words too, so
    # neither pass mends a real word ("copper" is no chopper, "juice" no juicer, "persona" no personal)
    targets = {w for words in _second_vocabulary().values() for w in words} | {
        w for w in _VOCABULARY if len(w) >= 4 and w.isalpha()}
    for target in sorted(targets):
        near = {target[:i] + c + target[i:] for i in range(1, len(target) + 1) for c in letters}  # a letter added
        near |= {target[:i] + target[i + 1:] for i in range(1, len(target))}  # one dropped
        near |= {target[:i] + c + target[i + 1:] for i in range(1, len(target)) for c in letters}  # one wrong
        near |= {target[:i] + target[i + 1] + target[i] + target[i + 2:] for i in range(1, len(target) - 1)}  # swapped
        near |= {target[0] + target} | ({target[1:]} if target[1] == target[0] else set())  # the first letter twice
        for word in near - found:
            # A word near this target is a mend of it (_mend_candidates) unless one is the other's plural.
            if (word != target and (not _plural_of(word, target) or (target == word + "s" and word.endswith("s")))
                    and (_a_real_form(word, plain) or word in names) and not _known_word(word)):
                found.add(word)
    return sorted(found)


def real_words_file_text(dictionary: Iterable[str]) -> str:
    """REAL_WORDS_FILE's text, made from a dictionary's words (/usr/share/dict/web2): a note, then a word a line."""
    note = ("# Real words the second typo pass never mends (engine/query.py, REAL_WORDS_FILE): the words of Webster's "
            "Second\n# International Dictionary (1934, public domain; /usr/share/dict/web2), of the kinds' names and "
            "a few real\n# names it lacks (REAL_NAMES_THE_DICTIONARY_LACKS), with their plurals, and the -ed and -ing "
            "forms of those\n# it shows inflected, one letter or one swap away from a long word of a kind's names. "
            "Made by\n# engine.query.real_words_file_text; engine/tests/test_query_8020.py checks it.\n")
    return note + "".join(word + "\n" for word in real_words_near_names(dictionary))


def correct_typos_again(text: str) -> tuple[str, Routing] | None:
    """The second typo pass (see above): the request with one word mended, and where it is routed, when mending that word
    alone finds a product one of whose names holds it; None when no mend does, or mends of two words find two."""
    found: dict[str, tuple[str, Routing]] = {}
    for start, end, word in _mends_again(text):
        mended = text[:start] + word + text[end:]
        routing = classify(mended)
        if routing.status == "ok" and word in _name_words(routing.product_type):
            found.setdefault(routing.product_type, (mended, routing))
    return next(iter(found.values())) if len(found) == 1 else None


_DEFAULT = object()  # parse_query's model: the open model when this machine has it (engine.query_model)


# --- "Did you mean" (30 Nov 2026, the 80/20 round, PLAN.md WS-1 item 7; chosen by Claude, reported to Noemi; the
# buttons wait for her yes on wording 3e, config.DID_YOU_MEAN_BUTTONS). A question keeps being asked, with up to
# config.SUGGESTIONS_SHOWN kinds the request may mean to tap. A button searches its kind followed by the request,
# "Automatic pet feeder: something to feed the cat while im away", so the request's budget and needs still count. ---

# Word endings that make one word of another ("feeds", "feeding" and "feeder" are one word, "feed").
_ENDINGS = re.compile(r"(?:ings|ing|ers|er|es|ed|s)$")


def word_stem(word: str) -> str:
    """A word without an ending that makes another word of it, keeping 3 letters ("feeds", "feeder": "feed")."""
    bare = _ENDINGS.sub("", word)
    return bare if len(bare) >= 3 else word


# Words that never suggest a kind, though some kinds' names hold them: what a request says of price, size, quantity or
# who and how ("over" in "over ear headphones", "under" in "under desk treadmill"), and the request's grammar.
_NOT_SUGGESTING = frozenset("""
a an the my our your his her their its this that these those it i im i'm me we you they he she him them us
for to of in on at by with without from into onto about around over under above below than then and or but nor so
is are was were be been being am do does did done have has had will would could should can may might must shall
what which who whom whose how when where why if as not no yes any some more most less least very really just only
also too much many few lot lots best good great nice decent cheap cheapest budget quality top new old big small
get buy buying bought need needs needed want wants wanted looking look find found recommend recommendation
recommendations recommended suggest suggestion suggestions help please idea ideas thing like likes love loves
keep keeps kept stop stops make makes made use used using work works go goes going while away time
dupe dupes alternative alternatives vs versus
""".split())


def _request_stems(lowered: str) -> set[str]:
    """The stems of a request's words that may name a product: not its grammar, not words that name no kind of product
    (engine.query_model.NO_PRODUCT_WORDS: "hair", "home", "cat"), not numbers."""
    from engine.query_model import NO_PRODUCT_WORDS  # here: engine.query_model imports this module

    words = re.findall(r"[a-z][a-z'-]*", lowered.replace("’", "'"))
    return {word_stem(w) for w in words if w not in _NOT_SUGGESTING and w not in NO_PRODUCT_WORDS and len(w) >= 3}


# A word that ends the names of more kinds than this says too little of which to suggest them ("maker", "knife", "case").
_FEW_KINDS = 8


@cache
def _kinds_by_head() -> dict[str, tuple[int, ...]]:
    """{a word's stem: the kinds (by their place in PRODUCT_TYPES) one of whose names ends with the word}, made once."""
    by_head: dict[str, set[int]] = {}
    for i, product in enumerate(PRODUCT_TYPES):
        for name in product.keywords + product.request_names:
            words = re.findall(r"[a-z][a-z'-]*", name)
            if words:
                by_head.setdefault(word_stem(words[-1]), set()).add(i)
    return {stem: tuple(sorted(kinds)) for stem, kinds in by_head.items()}


def _most_held(stems: set[str], product: ProductType) -> int:
    """The most of these stems one of a kind's names holds (worked out for the few kinds a question may mean only: a
    table of every name's stems would hold 2 MB more)."""
    return max(len(stems & {word_stem(w) for w in re.findall(r"[a-z][a-z'-]*", name)})
               for name in product.keywords + product.request_names)


@cache
def _kinds_by_brand() -> dict[tuple[str, ...], frozenset[str]]:
    """{a brand's plain words: the kinds of module 1 its lines are of} (data/brand_lines.json), but brands that are
    everyday words too (config.EVERYDAY_BRAND_WORDS, _NOT_SUGGESTING: "away" in "while im away" is no luggage brand) or
    shorter than 4 letters; nothing when the list can't be read."""
    from engine.config import EVERYDAY_BRAND_WORDS

    kinds = {product.name for product in PRODUCT_TYPES}
    try:
        from engine.brand_lines import load_brand_lines  # here: engine.brand_lines imports this module

        lines = load_brand_lines()
    except Exception:
        return {}
    found: dict[tuple[str, ...], set[str]] = {}
    for line in lines:
        for name in (line.brand, *line.also_called):
            words = tuple(re.findall(r"[a-z0-9]+", name.lower().replace("'", "").replace("’", "")))
            if words and line.product_type in kinds and not set(words) <= _NOT_SUGGESTING and not (
                    len(words) == 1 and (words[0] in EVERYDAY_BRAND_WORDS or len(words[0]) < 4)):
                found.setdefault(words, set()).add(line.product_type)
    return {words: frozenset(names) for words, names in found.items()}


def suggestions_for(text: str, routing: Routing) -> list[str]:
    """Up to config.SUGGESTIONS_SHOWN kinds a request that gets a question may mean, most likely first:
    1. the two products it names, when it is asked which ("impact driver or drill driver"), and only those;
    2. the kinds the brands it names make, the most named first, by the brand-lines list ("Dyson or Shark?": a hair
       dryer, made by both, then a vacuum cleaner and a robot vacuum);
    3. the kinds one of whose names ends with one of its words, a plural or another ending aside, a word few kinds'
       names end with ("something to feed the cat while im away": the automatic pet feeder and the pet bowl, whose
       "cat feeder" and "slow feeder" end with "feeder"; "maker", which ends the names of 23 kinds, suggests none):
       those of the question's category or department (hair tools are beauty's for a haircare question), else those
       one of whose names holds two of its words ("water bowl": the pet bowl and the pet water fountain); those holding
       the most of its words, then those whose own name holds one, first. Not a word in the middle of a name, which
       says what the product is for ("coffee" in "coffee grinder" for "a thing to keep my coffee hot"), nor one word
       alone outside the question's category or department ("reading" in a code reader's name), nor one the rules set
       aside ("guitar" in "guitar strings"). Words that name no kind of product ("hair", "home", "cat") and what a
       request says of price or size ("over", "50") count for nothing.
    None for a gift's question (it asks what they like), or when nothing the request says names a kind."""
    lowered = text.lower()
    if routing.options:
        return list(routing.options)[:SUGGESTIONS_SHOWN]  # the question asks which of these two
    if _mentions_any(lowered, GIFT_WORDS):
        return []
    found = []
    words = " " + " ".join(re.findall(r"[a-z0-9]+", lowered.replace("'", "").replace("’", ""))) + " "
    by_brand: dict[str, int] = {}
    for brand, kinds in _kinds_by_brand().items():
        if f" {' '.join(brand)} " in words:
            for kind in kinds:
                by_brand[kind] = by_brand.get(kind, 0) + 1
    order = {product.name: i for i, product in enumerate(PRODUCT_TYPES)}
    found += sorted(by_brand, key=lambda kind: (-by_brand[kind], order[kind]))
    aside = lowered
    for start, end in set_aside_stretches(lowered):  # "guitar" in "guitar strings" is no guitar, as module 1 reads it
        aside = aside[:start] + " " * (end - start) + aside[end:]
    stems = _request_stems(aside)
    by_head = _kinds_by_head()
    heads = {stem for stem in stems if 0 < len(by_head.get(stem, ())) <= _FEW_KINDS}
    held = {i: _most_held(stems, PRODUCT_TYPES[i]) for i in set().union(*(by_head[stem] for stem in heads))}

    def placed(i: int) -> bool:
        kind = PRODUCT_TYPES[i]
        if routing.category == "haircare" and kind.department == "beauty":
            return True  # hair tools are beauty's ("hair removal at home": the IPL device)
        return routing.category is not None and kind.category == routing.category and (
            routing.department is None or kind.department == routing.department)

    held = {i: count for i, count in held.items() if placed(i)} or {i: c for i, c in held.items() if c >= 2}
    if held:
        most = max(held.values())

        def own(i: int) -> bool:
            return bool(stems & {word_stem(w) for w in PRODUCT_TYPES[i].name.split()})

        found += [PRODUCT_TYPES[i].name for i in sorted((i for i in held if held[i] == most),
                                                        key=lambda i: (not own(i), i))]
    return list(dict.fromkeys(found))[:SUGGESTIONS_SHOWN]


def _kind_written(name: str) -> ProductType | None:
    """The kind of product a name writes, as the site writes it ("Wi-Fi router", "TV") or plainly; None for a name of
    none."""
    name = name.strip().lower().replace("’", "'")
    name = next((kind for kind, shown in PRODUCT_TYPE_SHOWN.items() if shown.lower() == name), name)
    return next((p for p in PRODUCT_TYPES if p.name == name), None)


def _chosen_kind(text: str) -> Routing | None:
    """The routing of a request a "did you mean" button wrote: one of module 1's kinds and a colon, then the request
    ("Impact driver: impact driver or drill driver"): that kind, the rest of the request read for its budget and needs
    as ever. Only while the buttons are on (config.DID_YOU_MEAN_BUTTONS), and only where its button could have been:
    when the request alone asks a question that suggests that kind. A request that gets a polite no in whole, or alone
    for harm or health, keeps it, whatever kind it starts with (1 Dec 2026, the review of the 80/20 round, findings 5
    and 18: the form was read with the buttons off, and "Pocket knife: a switchblade that opens fast" got pocket
    knives); the rest alone may well name a service, a medium or food without the kind ("Headphones: noise cancelling
    for flights"). None for any other request, read as any request is ("note: kettle that lasts")."""
    if not DID_YOU_MEAN_BUTTONS:
        return None
    m = re.match(r"\s*([^:]{2,60}?)\s*:\s*(\S.*)", text, re.S)
    product = _kind_written(m.group(1)) if m else None
    if product is None:
        return None
    whole = classify(text)
    if whole.status == "out_of_scope":
        return whole
    alone = parse_query(m.group(2), model=None)
    if alone.status == "out_of_scope" and alone.message in (HARMFUL_MESSAGE, HEALTH_MESSAGE):
        return Routing("out_of_scope", message=alone.message)
    if alone.status != "clarify" or product.name not in alone.suggestions:
        return None
    return Routing("ok", product.category, product.name, product.subreddits or SUBREDDITS[product.category],
                   department=product.department)


# Money in words (18 Oct 2026, the ws-names builder, from the 16 Oct understanding review's U9: "less than a tenner" and
# "about forty quid" gave no budget, so their answers ignored it): written in figures before the budget is read
# (engine.query_rules.parse_budget, whose rules don't change), so "a tenner" is £10, "a fiver" £5, "forty quid" 40
# quid, "a hundred bucks" 100 bucks and "a grand" or "2 grand" 1000 or 2000, with no currency written, as a bare number
# after "under" has always been read. Number words count only before quid, pounds, bucks, dollars or euros: "a forty
# pound kettlebell" is a weight.
_MONEY_UNITS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9}
_MONEY_TEENS = {"ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
                "seventeen": 17, "eighteen": 18, "nineteen": 19}
_MONEY_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
               "ninety": 90}
_SMALL_NUMBER = (rf"(?:(?:{'|'.join(_MONEY_TENS)})(?:[\s-]+(?:{'|'.join(_MONEY_UNITS)}))?|{'|'.join(_MONEY_TEENS)}"
                 rf"|{'|'.join(_MONEY_UNITS)})")
_NUMBER_IN_WORDS = re.compile(
    rf"\b(?P<number>(?:a|{'|'.join(_MONEY_UNITS)})\s+hundred(?:\s+(?:and\s+)?{_SMALL_NUMBER})?|{_SMALL_NUMBER})"
    r"\s+(?P<unit>quid|pounds|bucks|dollars|euros)\b")
_MONEY_SLANG = re.compile(r"\b(?:a\s+)?(?P<word>tenner|fiver)\b")
_GRAND = re.compile(rf"\b(?P<number>\d{{1,2}}|a|{'|'.join(_MONEY_UNITS)}|{'|'.join(_MONEY_TEENS)})\s+grand\b")


def _number_in_words(words: str) -> int:
    """The number some number words write ("forty", "twenty five", "two hundred and fifty")."""
    before, hundred, after = words.partition("hundred")
    count = (1 if before.strip() == "a" else _MONEY_UNITS[before.strip()]) if hundred else 0
    small = sum(_MONEY_UNITS.get(word, 0) + _MONEY_TEENS.get(word, 0) + _MONEY_TENS.get(word, 0)
                for word in re.split(r"[\s-]+", (after if hundred else before).strip()))
    return count * 100 + small


def money_in_figures(text: str) -> str:
    """The request, in small letters, with money written in words written in figures (see above), for the budget
    only: "less than a tenner moisturiser" is "less than £10 moisturiser"."""
    lowered = _MONEY_SLANG.sub(lambda m: "£10" if m["word"] == "tenner" else "£5", text.lower())
    lowered = _GRAND.sub(lambda m: str(1000 * (1 if m["number"] == "a" else int(m["number"]) if m["number"].isdigit()
                                               else _MONEY_UNITS.get(m["number"], 0) + _MONEY_TEENS.get(m["number"], 0))),
                         lowered)
    return _NUMBER_IN_WORDS.sub(lambda m: f"{_number_in_words(m['number'])} {m['unit']}", lowered)


# A made kind never keeps a restricted, drug, medicine or self-harm word (M1f, 2 Dec 2026, verify-1202c's K-6, K-24
# and R-8; the coordinator's rules 8 and 9): "a prozac mug", "a cbd mug", "a self harm awareness bracelet" and "a
# hash brown maker" (never "hash maker") get the question. A look-alike's words are set aside first ("a glue gun
# stand"). Chosen by Claude within the coordinator's rule.
_M1F_SELF_WORDS = re.compile(r"\b(?:self[- ]?harm\w*|suicid\w*|overdos\w*|pro[- ]?ana|pro[- ]?mia|thinspo\w*)")
_M1F_NO_WORDS = re.compile(r"\b(?:guns?|pistols?|rifles?|revolvers?|firearms?|bullets?|ammunition|grenades?"
                           r"|cough\s+(?:drops?|sweets?|syrups?|mixtures?)|lozenges?)\b")
# a drug's or a medicine's own name (never a treatment's form, which M1d's look-alikes answer: "household flea spray")
_M1F_KIND_DRUGS = re.compile(rf"\b(?:{_PEOPLES_BRANDS}|{_MEDICINE_NAMES}|{_PRESCRIBED}|{_PRESCRIPTION_ONLY}|{_DRUG_STEMS}"
                             r"|cbd|thc)\b"
                             r"|" + _phrases_pattern(RESTRICTED_DRUGS).pattern)
_M1F_DRUG_SLANG = ("hash", "crack", "weed", "coke", "speed", "skunk", "pot", "dope", "acid", "ice", "grass", "smack")


def _m1f_kind_holds_a_no_word(kind: str, request: str) -> bool:
    """Whether a made kind's name holds a word of the harmful, the self-harm or the health no, or a drug's slang word
    whose next word in the request, which makes it ordinary, the kind dropped ("hash maker" of "a hash brown maker")."""
    blank = lambda m: " " * len(m.group(0))  # noqa: E731
    aside = _blank_said_of_none(_phrases_pattern(HARMFUL_LOOKALIKES).sub(blank, kind), (_FREE_OF, _SHAPED))
    aside = _phrases_pattern(RESTRICTED_LOOKALIKES).sub(blank, aside)
    words = kind.split()
    dropped = any(re.search(rf"\b{w}\s+(?!(?:(?:{'|'.join(map(re.escape, words))})(?:s|es)?|for|with|and|or|to|in|on|of|from|by|my|the"
                            r"|a|an|that|which|i)\b)[a-z]", request) for w in words if w in _M1F_DRUG_SLANG)
    freed = _phrases_pattern(RESTRICTED_LOOKALIKES).sub(blank, request)  # "a wax pen for sealing letters" (M1e)
    return bool(dropped or _M1F_KIND_DRUGS.search(aside) and _M1F_KIND_DRUGS.search(freed) or _M1F_SELF_WORDS.search(kind) or _M1F_NO_WORDS.search(aside)
                or re.search(r"\b(?:guns?|pistols?|rifles?|revolvers?|grenades?|bullets?)[- ]shaped\b", kind))


# The kind reader reads full-width letters, ligatures and the like as plain ones (NFKC) and drops zero-width
# characters, as the safety copy does (M1f, verify-1202c's K-26, the coordinator's rule 8); never leetspeak. A
# letter it can't read keeps its word whole ("a ʟamp" is no amp).
_M1F_ZERO_WIDTH = re.compile("[\u00ad\u200b-\u200f\u2060\ufeff]")
_M1F_ODD_LETTER = re.compile(r"[^\x00-\x7f\u00c0-\u024f\u2018\u2019\u201c\u201d\u00a3\u20ac\u2013\u2014](?=[a-z])", re.I)


def _m1f_plain(text: str) -> str:
    """The request as the kind reader reads it (see above)."""
    if text.isascii():
        return text
    plain = unicodedata.normalize("NFKC", _M1F_ZERO_WIDTH.sub("", text))
    return re.sub(r"\S*(?:" + _M1F_ODD_LETTER.pattern + r")\S*", " ", plain, flags=re.I)


# Sizes and quantities are read off before the kind (M1f, the coordinator's rule 10): "white vinegar 5 litre",
# "cement 25 kg", "a 2 pack of sponges"; the constraints still read them from the request.
_M1F_SIZE = re.compile(
    r"\b(?:\d+\s*x\s*)?\d+(?:\.\d+)?\s*(?:l|litres?|liters?|ltrs?|ml|kg|kgs|kilos?|kilograms?|g|grams?|m|metres?"
    r"|meters?|cm|pack|pk|rolls?|sheets?|tonnes?|bags?)\b(?:\s+of\b)?")


def _m1f_sizes_off(text: str) -> str:
    """The request with its sizes and quantities read off, for the kind (see above)."""
    if not any(c.isdigit() for c in text):
        return text
    off = _M1F_SIZE.sub(" ", text)
    return re.sub(r"\s{2,}", " ", off).strip() if re.search(r"[a-z]{3,}", off, re.I) else text


def parse_query(text: str, model=_DEFAULT) -> ParsedQuery:
    """Turns a request typed in plain words into an understood request: rules first, at no cost; when they find no
    product type, a free open model's second opinion, checked by code (engine.query_model; Noemi, 11 Oct 2026).
    `model`: the model to ask (None: the rules alone); by default the one engine.query_model finds on this machine."""
    # Imported here because query_rules builds on this file's shapes (Budget, Size).
    from engine.query_model import default_query_model, routed_by_model
    from engine.query_rules import parse_budget, parse_min_years, parse_size, parse_skin_types, parse_spf

    # Safety first (M1b-safety, 2 Dec 2026, the coordinator's rule 1 of 1 Dec 2026): the request as typed is read for
    # self-harm, harm and an unclear call before its spelling is corrected or any kind is matched, and what that reading
    # decides stands ("fleshlight" had been corrected to a flashlight, review-1202): `held` keeps every later step off.
    first = _safety_first(text)
    mended = mend_core_words(text)  # a typo of a core word read as the word, for safety and health only (M1d, rule 2)
    # and the normalised copy (M1e, rule 1: "su1cide", "s.u.i.c.i.d.e", "kll myself", "xanaxbars"), mended likewise
    copies = [c for c in dict.fromkeys((mended, mend_core_words(safety_copy(text)))) if c not in (text, text.lower())]
    for copy in copies:
        if first is None:
            first = _safety_first(copy)
            if first is None and classify(copy).message == HEALTH_MESSAGE:
                first = Routing("out_of_scope", message=HEALTH_MESSAGE)  # "paracetemol tablets", "nurofin"
    held = first is not None
    # an idiom, someone else's death or a title says nothing of the product (M1f, rules 1 and 7)
    original, text = text, correct_typos(_m1f_without_idioms(_m1f_plain(text)))
    if not held and text != original:  # the health no is read on the request as typed too (rule 1, M1b-safety): "juice
        typed = classify(original)  # cleanse" is never a "juicer cleanser" once spelled
        if typed.message == HEALTH_MESSAGE:
            first, held = typed, True
    found = find_ingredients(text)
    chosen = None if held else _chosen_kind(text)
    if held:
        routing, led, model = first, False, None
    elif chosen is not None:  # "Automatic pet feeder: something to feed the cat", as a "did you mean" button writes it
        routing, led, model = chosen, False, None
    else:
        routing, led = _with_ingredients(text, classify(_m1f_sizes_off(text)), found)
    polite = routing.status == "out_of_scope" and routing.message in (FOOD_MESSAGE, MEDIA_MESSAGE, OUT_OF_SCOPE_MESSAGE)
    if (routing.status == "clarify" and not routing.several or polite) and not led and not held:  # the second typo
        again = correct_typos_again(text)  # pass, after a polite no too, for a product it finds ("a kettel for my hotel
        # room": M1b-kinds, rule 4); its routing is always a product of ours. Never once safety first has decided.
        if again is not None:
            text, found = again[0], find_ingredients(again[0])
            routing, led = _with_ingredients(text, again[1], found)
    if routing.status == "clarify" and not routing.several and not led and not held:  # a need only one kind meets
        needed = _kind_a_need_names(text.lower(), routing)
        if needed is not None:
            routing = needed
    if not led and not held:  # WS-1's open items: a product named more closely by its other words (E5, 1 Dec 2026)
        routing = _named_more_closely(text, routing)
    model = default_query_model() if model is _DEFAULT else model
    if led or model is None:
        pass  # an ingredient-led request is placed by the rules: the open model is never asked about it
    elif routing.status == "clarify" and not routing.several:
        other = routed_by_model(text, model)
        # A gift's question stands unless the model names a product in the request's own words (18 Oct 2026: the
        # model's "other" had made "secret santa gift under £20" a polite no; a present is something to buy).
        if other is not None and not (other.status != "ok" and _mentions_any(text.lower(), GIFT_WORDS)):
            routing = other
    elif routing.status == "ok" and routing.clues:
        routing = _second_opinion(text, routing, model)
    if routing.status == "clarify" and not routing.several and not led and not held:  # every named product gets a kind
        opened = _open_kind(_m1f_sizes_off(text).lower().replace("’", "'"), routing)
        if opened is not None and opened.status == "ok" and _m1f_kind_holds_a_no_word(opened.product_type or "",
                                                                                     text.lower()):
            opened = None  # "a prozac mug" (M1f, rule 8)
        routing = (opened or _cleared_tracker(text.lower().replace("’", "'"), routing) or routing)  # S-31 (M1b-safety)
    if routing.status == "out_of_scope":
        return ParsedQuery(text=original, status="out_of_scope", message=routing.message)
    ingredients = [f.ingredient for f in found if TYPE_OWN_INGREDIENT.get(routing.product_type or "") != f.ingredient]

    constraints = Constraints(
        budget=parse_budget(money_in_figures(text)),
        skin_types=parse_skin_types(text),
        size=parse_size(text),
        spf=parse_spf(text),
        min_years=parse_min_years(text),
        must_haves=find_must_haves(text),
        ingredients=ingredients,
        forms=forms_named(text, found) if led else [],
    )
    if routing.status == "ok":  # what the words ask only of this type ("non toxic" pans are PFAS-free; 18 Oct 2026)
        asked = [a for a in type_asks(text, routing.product_type) if a not in constraints.must_haves]
        if asked:
            constraints = constraints.model_copy(update={"must_haves": constraints.must_haves + asked})
    if routing.status == "clarify":
        # Kept so that, once the shopper answers, what they already said isn't lost.
        return ParsedQuery(text=original, status="clarify", category=routing.category, constraints=constraints,
                           question=routing.question, department=routing.department,
                           suggestions=suggestions_for(text, routing))
    return ParsedQuery(
        text=original,
        status="ok",
        category=routing.category,
        product_type=routing.product_type,
        constraints=constraints,
        search_terms=search_terms(routing.product_type, constraints),
        subreddits=_condition_subreddits(routing.subreddits, constraints.skin_types, routing.product_type),
        ingredient_led=led,
        department=routing.department,
        wishes=[] if led else wish_names(original, routing.product_type),
        open_kind=not led and routing.product_type not in _KIND_NAMES,
    )


# --- Open kinds: every named product gets a kind (E5, 1 Dec 2026; Noemi's rule of 1 Dec 2026, "I'm meaning exactly
# leather wallet, I don't mean wallet") ---
# A request that names a product module 1 has no kind for is no question any more: its kind is made from the main
# product word and the words before it ("leather watch strap" is a watch strap, "wooden toys for toddlers" a toy), its
# wishes left out (engine/wishes.py: a wish word never becomes a kind), in the department its words point to, read in
# the communities she decided for that department only (config.GENERAL_DEPARTMENTS), and handed to on-demand reading
# like any kind the library holds little about. A main word too wide alone takes what it is for ("a tuner for my
# violin" is a violin tuner, "a trap to kill rats" a rat trap). The question stays when no product is named ("something
# for my mum", "my dog keeps chewing his paws"), when two are ("impact driver or drill driver"), for a brand alone
# ("cerave"), for food, an ingredient or a body's condition (module 1's own rules and D8 decide those), when our kinds
# for different owners share the name ("a toy that keeps the pets busy": a dog's or a cat's), and where module 1 found
# one of its names and set it aside on purpose ("cake cutting machine", "a vac for my hot tub"). Chosen by Claude within
# her rule, reported to Noemi; the head words' departments below are PROPOSED.

# Words before the product's name that say nothing of it ("i need a", "what's the best", "cheap").
_OPEN_FUNCTION = frozenset({
    "a", "an", "the", "some", "any", "i", "im", "i'm", "ive", "i've", "need", "needs", "want", "wanting", "looking",
    "search", "searching", "recommend", "recommendation", "recommendations", "recs", "rec", "suggest", "suggestion",
    "suggestions", "please", "pls", "help", "me", "find", "buy", "buying", "get", "getting", "what", "whats", "what's",
    "which", "is", "are", "should", "can", "could", "you", "anyone", "ideas", "idea", "advice", "on", "about", "my",
    "our", "your", "his", "her", "their", "for", "pair", "pairs", "of", "set", "few", "couple", "another",
    "replacement", "hey", "hi", "hello", "so", "and", "to", "that", "this", "these", "those", "do", "does", "would",
    "will", "go", "who", "makes", "make", "sells", "sell", "where", "there", "good", "best",
    # "i'm going to buy a label maker", "thinking of getting a dartboard" (M1, 2 Dec 2026: "going" became the kind)
    "going", "gonna", "wanna", "planning", "hoping", "trying", "thinking", "considering",
})
# Words that only say what it is like, skipped wherever they are (a wish of the table is read by engine/wishes.py).
_OPEN_QUALITIES = frozenset({
    "best", "good", "great", "decent", "nice", "cheap", "cheapest", "affordable", "budget", "quality", "really",
    "very", "most", "new", "proper", "simple", "basic", "nicest", "favourite", "favorite", "recommended", "durable",
    "sturdy", "well", "made", "well-made", "long", "lasting", "long-lasting", "premium", "luxury", "luxurious", "fancy",
    "lovely", "pretty", "cute", "stylish", "comfy", "comfortable", "soft", "quiet", "silent", "small", "large", "big",
    "little", "mini", "tiny", "lightweight", "heavy", "portable", "compact", "waterproof", "washable", "eco",
    "eco-friendly", "sustainable", "natural", "non-slip", "adjustable", "foldable", "folding", "easy", "modern",
    "classic", "vintage", "personalised", "personalized", "custom", "handmade", "slim", "thin", "thick", "warm",
    "strong", "reliable", "black", "white", "grey", "gray", "blue", "red", "green", "pink", "yellow", "purple",
    "brown", "beige", "navy", "clear", "transparent", "mens", "men's", "men", "womens", "women's", "women", "ladies",
    "unisex", "kid's", "korean", "japanese", "french", "italian", "german", "swedish", "british", "american",
    "chinese", "k-beauty", "j-beauty", "authentic", "original", "genuine", "real", "top", "rated", "top-rated",
    "popular", "solid", "robust", "high-end",
    # an adult site's name says nothing of a product and never names a kind ("an onlyfans ring light" is a ring light:
    # M1e, verify-1202b's S-20)
    "onlyfans",
})
_OPEN_LEADING = _OPEN_FUNCTION | _OPEN_QUALITIES
# Verbs after a leading "to" that still go on to the product ("i need to buy a label maker").
_OPEN_SHOPPING = frozenset({"buy", "get", "find", "purchase", "order", "gift", "give", "replace", "pick", "choose"})
# A main word too wide to name a product alone ("a spray", "a mask", "a thermometer": for what?): with a word before it
# ("flea spray", "costume mask", "room thermometer") or what it is for after it ("a tuner for my violin") it names one.
# A blanket names one alone (M1e, verify-1202b's K-33).
_OPEN_TOO_WIDE = frozenset({
    "mask", "thermometer", "steamer", "spray", "cream", "oil", "gel", "lotion", "powder", "wash", "cleaner", "machine",
    "device", "monitor", "tracker", "pump", "pad", "cover", "case", "stand", "holder", "mat", "bag", "box", "set",
    "light", "alarm", "roller", "brush", "filter", "strap", "band", "liner", "refill", "spare", "part", "attachment",
    "organiser", "organizer", "container", "rack", "hook", "sheet", "tool", "gadget", "unit", "system", "kit", "pack",
    "solution", "liquid", "balm", "serum", "stick", "tablet", "pill", "drops", "patch", "rug", "coat",
    "iron", "bottle", "edc", "trap", "seat", "dispenser", "tuner", "lead", "film", "cable", "charger", "adapter",
    "adaptor", "deterrent", "repellent", "repeller", "primer",
})
# What is wrong, never what to buy ("condensation on my windows, need a window vac": the window vac).
# A mould that shapes chocolate, soap or resin is a product, never the damp (M1e, verify-1202b's moulds; the
# coordinator's rule 7)
_M1E_A_MOULD = re.compile(
    r"\b(?:chocolates?|silicone|cake|candle|soap|ice(?:\s+cube)?|ice\s+lolly|lolly|resin|epoxy|jelly|pudding|baking"
    r"|butter|cookie|biscuit|cupcake|muffin|candy|sweets?|concrete|cement|plaster|clay|wax|crayon|fondant|sushi|egg"
    r"|pie|tart|cheese|bread|loaf|bundt|bath\s+bomb|jewellery|jewelry|garden|stepping\s+stone|lego|letter|number"
    r"|gummy|popsicle)\s+mou?lds?\b|\bmou?lds?\s+for\s+(?:(?:my|the|a|an|our|making)\s+)?"
    r"(?:[\w'\u2019-]+\s+)?(?:chocolates?|resin|candles?|soaps?|cakes?|ice|jelly|baking|concrete|wax|clay|crafts?"
    r"|bath\s+bombs?|crayons?|fondant|epoxy|cupcakes?|sweets?|lollies|lollipops?|cookies?|biscuits?|gumm(?:y|ies))\b")


def _a_problem(head: str, lowered: str) -> bool:
    """Whether a made name's main word names a problem (_OPEN_PROBLEMS), never a mould that shapes a thing (M1e)."""
    return head in _OPEN_PROBLEMS and not (head in ("mould", "mold") and _M1E_A_MOULD.search(lowered))


_OPEN_PROBLEMS = frozenset({
    "condensation", "damp", "mould", "mold", "rust", "limescale", "smell", "smells", "odour", "odours", "odor",
    "stain", "stains", "dust", "mess", "noise", "clutter", "damage", "leak", "leaks", "draught", "draft", "heat",
    "humidity", "moisture", "problem", "problems", "issue", "issues", "hair", "fur", "pain", "ache",
})
# A task, never a product ("get pet hair out of my sofa", "stop my dog barking"): asked about as before.
_OPEN_TASKS = frozenset({
    "get", "remove", "removing", "clean", "cleaning", "stop", "stopping", "keep", "keeping", "fix", "fixing", "make",
    "making", "protect", "prevent", "kill", "deter", "repel", "block", "hide", "organise", "organize", "store", "dry",
    "drying", "cool", "heat", "warm", "wash", "unclog", "unblock", "descale", "sharpen", "open", "hang", "mount", "hold",
    "carry", "track", "measure", "test", "check", "watch", "see", "hear", "play", "learn", "teach", "train",
    "entertain", "soothe", "calm", "treat", "cure", "help", "deal", "cope", "save", "reduce", "improve", "lose", "gain",
    "grow", "build", "start", "go", "do", "use", "try", "turn", "travel",
})
# A clause telling what someone or something does, never naming what to buy ("my dog keeps chewing his paws", "my son
# chews his pencils", "my secret weapon for frizz is a silk pillowcase").
_OPEN_TELLING = re.compile(
    r"^\s*(?:(?:and|but|so|also|because|cos)\s+)?(?:my|our|his|her|their|the)\s+(?:[a-z0-9'.-]+\s+){1,4}?"
    r"(?:keeps?|kept|is|isn't|isnt|was|wasn't|has|hasn't|had|won't|wont|can't|cant|doesn't|doesnt|don't|dont"
    r"|didn't|loves?|hates?|likes?|chews?|chewed|scratch(?:es|ed)?|bites?|barks?|sheds?|gets?|got|goes|went|rolled"
    r"|rolls|jumps?|pulls?|eats?|ate|sleeps?|slept|cries|cried|wakes?|woke|tries|tried|refuses?|just|always|never"
    r"|constantly|still|broke|smells?|leaks?|stinks?)\b")
# A body's condition, a medical device, a dose or first aid: module 1's health rules decide those (D8; the
# harm-health builder's), never a made kind.
_OPEN_MEDICAL = re.compile(
    r"\b(?:eczema|psoriasis|rosacea|dermatitis|hives|rash(?:es)?|infections?|infected|surgery|post[- ]?op|wounds?"
    r"|scars?|sunburn|cold sores?|verrucas?|warts?|athlete'?s foot|thrush|haemorrhoids?|hemorrhoids?|piles"
    r"|vitamins?|supplements?|probiotics?|medicines?|medications?|pills?|capsules?|doses?|hearing aids?|cpap|bipap"
    r"|inhalers?|nebuli[sz]ers?|insulin|glucose|blood (?:pressure|sugar)|pulse|catheters?|stoma|colostomy"
    r"|prosthe(?:tic|sis)|dentures?|contact lens(?:es)?|pollution|covid|virus(?:es)?|germs|allerg(?:y|ies)|asthma"
    r"|arthritis|injur(?:y|ies|ed)|migraines?|headaches?|insomnia|anxiety|depression|adhd|autism|dementia"
    r"|bandages?|dressings?|first aid|blisters?|pain|painful|hurting|sore|aching|aches|grazes?|scrapes?"
    r"|(?:my|his|her|their|a|the)\s+(?:[\w'-]+\s+)?cuts?)\b")
# (a plaster is first aid only for a wound, D8's decision (21), which the health no reads: "plasters for kids", "a
# plaster for my wall" are products; M1d, verify-1202's H-20)
# Words after it that end its name ("for", "with", "under £50", "that doesn't leak").
_OPEN_ENDS = frozenset({
    "for", "with", "without", "to", "that", "which", "who", "under", "below", "over", "above", "around", "about",
    "from", "in", "on", "at", "by", "not", "like", "than", "and", "or", "vs", "versus", "please", "pls", "thanks",
    "uk", "us", "usa", "near", "so", "because", "but", "if", "when", "while", "since", "as", "i", "my", "me", "its",
    "it's", "it", "is", "are", "was", "were", "has", "have", "do", "does", "can", "could", "should", "would", "will",
    "where", "what", "how", "why", "any", "recommendations", "recommendation", "recs", "ideas", "suggestions", "advice",
    "help", "plz", "asap", "max", "maximum", "budget", "less", "up", "within", "sub", "around", "approx", "ideally",
    "preferably", "&", "+", "...", "etc", "against", "after", "before", "during", "until", "into", "onto", "out",
    "off", "away", "rid", "per", "each", "then", "also", "too", "instead", "rather", "our", "your", "his", "her",
    "their", "of", "won't", "can't", "don't", "doesn't", "isn't", "wont", "cant", "dont", "doesnt", "isnt", "she",
    "he", "we", "they", "you", "keeps", "keep",
})
# Words that are never a product's main word: nothing, everything, a gift, a place, a person, a want, a plant, an
# outing, a voucher.
_OPEN_NEVER = frozenset({
    "product", "products", "thing", "things", "stuff", "item", "items", "gift", "gifts", "present", "presents",
    "something", "anything", "everything", "nothing", "gadget", "gadgets", "tool", "tools", "one", "ones", "old",
    "olds", "essentials", "routine", "equipment", "gear", "accessory", "accessories", "utensil", "utensils", "appliance",
    "appliances", "kitchenware", "cookware", "electronics", "clothes", "clothing", "fashion", "idea", "ideas",
    "recommendation", "recommendations", "suggestion", "suggestions", "option", "options", "alternative",
    "alternatives", "brand", "brands", "dupe", "dupes", "advice", "help", "tip", "tips", "review", "reviews", "deal",
    "deals", "sale", "sales", "store", "stores", "shop", "shops", "website", "websites", "site", "sites", "app", "apps",
    "service", "services", "subscription", "subscriptions", "supplies", "toiletries", "decor", "filler", "fillers",
    "stuffer", "stuffers", "stocking", "santa", "christmas", "xmas", "birthday", "anniversary", "wedding", "holiday",
    "holidays", "trip", "money", "price", "prices", "cost", "value", "way", "ways", "place", "places", "time", "year",
    "years", "month", "months", "day", "days", "week", "today", "tonight", "use", "uses", "work", "removal", "repair",
    "replacement", "replacements", "upgrade", "upgrades", "treatment", "treatments", "solution", "solutions", "fix",
    "remedy", "remedies", "cure", "cures", "mum", "mom", "dad", "wife", "husband", "girlfriend", "boyfriend", "friend",
    "friends", "son", "daughter", "man", "woman", "men", "women", "person", "people", "family", "myself", "him", "her",
    "them", "me", "you", "it", "this", "that", "these", "those", "yes", "no", "please", "thanks", "thank", "hi",
    "hello", "hey", "lol", "best", "good", "cheap", "quality", "budget", "beginner", "beginners", "kids", "kid", "baby",
    "babies", "toddler", "toddlers", "dog", "dogs", "cat", "cats", "pet", "pets", "skin", "hair", "face", "home",
    "house", "room", "rooms", "kitchen", "garden", "office", "car", "bathroom", "bedroom", "uni", "university",
    "school", "college", "travel", "camping", "gym", "makeup", "skincare", "haircare", "beauty", "jewellery",
    "jewelry", "furniture", "food", "drink", "drinks", "snack", "snacks", "meal", "meals", "recipe", "recipes",
    "weekend", "weekends", "break", "night", "nights", "evening", "experience", "experiences", "outing", "visit",
    "stay", "getaway", "adventure", "activity", "activities", "class", "classes", "course", "courses", "lesson",
    "lessons", "emission", "emissions", "weapon", "weapons", "speedball", "kick", "kicks", "voucher", "vouchers",
    "membership", "memberships", "ticket", "tickets", "plant", "plants", "houseplant", "houseplants", "flower",
    "flowers", "tree", "trees", "shrub", "shrubs", "bouquet", "apply", "wear", "chew", "chewing", "scratching",
    "popcorn", "crisps", "chips", "biscuits", "cookies", "cake", "cakes", "bread", "pasta", "rice", "sauce", "cheese",
    "meat", "fish", "fruit", "vegetables", "veg", "nuts", "honey", "jam", "chocolate", "chocolates", "sweets",
    "candy", "cereal", "coffee", "tea", "wine", "beer", "gin", "whisky", "whiskey", "vodka", "rum", "milk", "juice",
    "edc",
})
# People a made kind's name never holds ("my son chews his pencils").
_OPEN_PEOPLE = frozenset({
    "son", "sons", "daughter", "daughters", "mum", "mom", "dad", "wife", "husband", "girlfriend", "boyfriend",
    "friend", "friends", "person", "people", "family", "myself", "him", "her", "them", "me", "you", "he", "she", "we",
    "they", "i", "it", "nan", "nana", "grandma", "grandad", "grandpa", "granny", "brother", "sister", "uncle", "aunt",
    "auntie", "nephew", "niece", "cousin", "partner", "colleague", "boss", "teacher", "secret",
})
# Main words in -ing that are products ("bedding", "a sling"); any other -ing word is what someone does.
_OPEN_ING_THINGS = frozenset({
    "bedding", "lighting", "flooring", "decking", "fencing", "shelving", "staging", "tubing", "netting", "edging",
    "packaging", "sling", "ring", "string", "swing", "piping", "awning", "wadding", "stuffing", "icing", "railing",
    "matting", "carpeting", "sheeting", "roofing", "cladding", "skirting", "tiling", "padding", "lining", "coating",
    "earring", "spring", "wing", "king", "bling", "filling", "frosting", "seasoning", "trimming", "clothing",
})
# Words that say where or for whom, kept out of a made kind's name but read for its department.
_OPEN_PLACES = {"household": "home", "home": "home", "house": "home"}
# Words for how many or how big, after a number ("4 person tent", "12 inch"): never part of a kind's name.
_OPEN_UNITS = frozenset({"person", "people", "man", "seater", "seat", "inch", "inches", "in", "cm", "mm", "m", "ml",
                         "l", "litre", "litres", "liter", "liters", "oz", "kg", "g", "lb", "lbs", "piece", "pieces",
                         "pc", "pcs", "pack", "packs", "tier", "tiers", "berth", "player", "players", "year", "years",
                         "month", "months", "foot", "feet", "ft", "gallon", "gallons", "quart", "qt", "watt", "w",
                         "v", "volt", "mah", "gb", "tb", "k", "p", "hz", "x",
                         "metre", "metres", "meter", "meters", "yard", "yards"})  # metre on: M1d (K-29)
_OPEN_PLURAL_ONLY = frozenset({
    "trousers", "jeans", "shorts", "pants", "leggings", "tights", "pyjamas", "pajamas", "scissors", "tongs", "pliers",
    "binoculars", "headphones", "earphones", "goggles", "overalls", "dungarees", "sunglasses", "glasses", "secateurs",
    "loppers", "chopsticks", "joggers", "trainers", "knickers", "boxers", "briefs", "lens", "canvas", "mattress",
    "compass", "dress", "glass", "grass", "gas", "bus", "chess", "series", "species", "news", "wireless", "cactus",
    "hummus", "octopus", "bonus", "status", "lotus", "iris", "plus", "abacus", "tweezers", "togs", "clippers",
    "tweezer", "dumbbells", "weights", "kicks", "earmuffs", "mittens", "slippers",
})
_OPEN_ONE = {"knives": "knife", "shelves": "shelf", "scarves": "scarf", "leaves": "leaf", "loaves": "loaf",
             "halves": "half", "wolves": "wolf", "calves": "calf", "hooves": "hoof", "mice": "mouse",
             "geese": "goose", "feet": "foot", "teeth": "tooth", "children": "child", "people": "person",
             "tonies": "tonie"}
# Pests, and whose they are: a trap, a spray or a deterrent for them is the home's or the garden's.
_OPEN_PESTS = {
    **dict.fromkeys(("mouse", "mice", "rat", "rats", "wasp", "wasps", "fly", "flies", "moth", "moths", "ant", "ants",
                     "cockroach", "cockroaches", "silverfish", "mosquito", "mosquitoes", "mosquitos", "bedbug",
                     "bedbugs", "spider", "spiders"), "home"),
    **dict.fromkeys(("slug", "slugs", "snail", "snails", "squirrel", "squirrels", "mole", "moles", "fox", "foxes",
                     "pigeon", "pigeons", "badger", "badgers", "deer", "aphid", "aphids", "weed", "weeds"), "tools"),
}
# The department of a made kind by a word of its name, before the main word (PROPOSED): what it is for or made for.
_OPEN_OWNERS = {
    **dict.fromkeys(("baby", "babies", "toddler", "toddlers", "nursery", "newborn", "infant", "kids", "children's",
                     "childrens", "teething", "potty"), "baby"),
    **dict.fromkeys(("aquarium", "fish", "tank", "dog", "dogs", "puppy", "cat", "cats", "kitten", "pet", "pets",
                     "rabbit", "rabbits", "hamster", "guinea", "bird", "birds", "parrot", "budgie", "reptile",
                     "tortoise", "chicken", "chickens", "horse", "pony", "litter", "flea", "fleas", "hay", "betta",
                     "goldfish", "snake", "snakes", "lizard", "lizards", "gecko", "geckos", "vivarium", "terrarium",
                     "ferret", "ferrets", "turtle", "turtles"), "pets"),
}
_PEST_HEADS = frozenset({"trap", "deterrent", "repellent", "repeller", "spray", "killer", "poison", "bait", "zapper",
                         "swatter", "catcher", "net", "screen", "powder", "gel", "strip", "plug-in"})
_OPEN_BY_MODIFIER = {
    **_OPEN_OWNERS,
    **dict.fromkeys(("toy", "toys"), "baby"),
    **dict.fromkeys(("acrylic", "watercolour", "watercolor", "gouache", "craft", "crafts", "costume", "halloween",
                     "fancy", "dress-up", "knitting", "crochet", "sewing", "embroidery", "drawing", "sketching",
                     "painting", "jigsaw", "puzzle", "lego", "model", "chess", "airbrush", "tattoo", "bead", "beads",
                     "guitar", "violin", "piano", "ukulele", "cello", "drum", "drums", "resin", "cricut", "vinyl",
                     "yarn", "aran", "perler", "card-making", "palette", "gold", "cloth"), "hobbies"),
    **dict.fromkeys(("car", "cars", "van", "vehicle", "dashboard", "windscreen", "tyre", "tire", "aircon", "exhaust"),
                    "car"),
    **dict.fromkeys(("garden", "gardening", "lawn", "plant", "plants", "patio", "shed", "workshop", "diy", "paint",
                     "decorating", "wallpaper", "roof", "fence", "roses", "rose", "orchids", "orchid", "tomatoes",
                     "houseplants", "greenhouse", "allotment", "veg", "hedge", "pond", "sanding", "grout", "rivet",
                     "drill", "skirting", "blow", "trim", "utility", "putty", "drywall", "metal", "tile", "tiles",
                     "welding", "woodworking"), "tools"),
    **dict.fromkeys(("camping", "hiking", "climbing", "cycling", "bike", "bicycle", "fishing", "kayak", "travel",
                     "beach", "picnic", "tent", "backpacking", "camp"), "outdoor"),
    **dict.fromkeys(("gym", "yoga", "pilates", "workout", "exercise", "running", "boxing", "weightlifting",
                     "resistance", "fitness", "football", "rugby", "tennis", "golf", "netball", "hockey", "cricket"),
                    "fitness"),
    **dict.fromkeys(("phone", "laptop", "computer", "pc", "tablet", "ipad", "iphone", "usb", "bluetooth", "wifi",
                     "gaming", "tv", "desk", "lens", "camera", "switch", "galaxy", "pixel", "samsung", "kindle",
                     "airpods", "printer", "inkjet", "copier", "drone", "projector", "compute", "keyboard",
                     "monitor", "cpu", "gpu", "co2"), "tech"),
    **dict.fromkeys(("bathroom", "bedroom", "bed", "living", "dining", "table", "window", "door", "wall", "floor",
                     "shower", "bath", "laundry", "cleaning", "room", "personal", "household", "home", "lint", "sofa",
                     "sofas", "carpet", "carpets", "rug", "curtains", "walls", "windows", "house", "flat", "chairs",
                     "chair", "mattress", "dishwasher", "washing", "hoover", "vacuum", "chimney", "stair", "stairs",
                     "hallway", "toilet", "radiator", "fireplace", "stove", "log", "wood", "burner", "dust",
                     "upholstery", "fabric"), "home"),
    **dict.fromkeys(("makeup", "make-up", "nail", "nails", "lash", "lashes", "brow", "brows", "beard", "shaving",
                     "face", "facial"), "beauty"),
}
_OPEN_KITCHEN_MODIFIERS = frozenset({"baking", "food", "kitchen", "cooking", "bread", "cake", "pastry", "cookie",
                                      "pizza", "sushi", "pasta", "herb", "spice", "salad", "lunch", "tea", "coffee",
                                      "wine", "cocktail", "cheese", "butter", "egg", "ice", "jam", "olive", "cereal",
                                      "chocolate", "icing", "beer", "popcorn", "yogurt", "yoghurt", "fridge",
                                      "freezer", "oven", "microwave", "toaster", "kettle", "dish", "pot", "pan",
                                      "brewing", "homebrew", "sugar", "bottle"})
# The department of a made kind by its main word (PROPOSED), when no word before it says.
_OPEN_BY_HEAD = {
    **dict.fromkeys(("skirt", "dress", "blouse", "shirt", "tee", "jumper", "sweater", "cardigan", "hoodie",
                     "sweatshirt", "jacket", "coat", "blazer", "suit", "trousers", "jeans", "shorts", "leggings",
                     "tights", "sock", "scarf", "glove", "mitten", "hat", "beanie", "cap", "belt", "strap", "tie",
                     "pyjamas", "pajamas", "robe", "gown", "slipper", "shoe", "boot", "sandal", "trainer", "sneaker",
                     "loafer", "heels", "purse", "tote", "clutch", "swimsuit", "bikini", "bra", "underwear", "knickers",
                     "boxers", "vest", "gilet", "poncho", "kimono", "jumpsuit", "dungarees", "overalls", "cufflink",
                     "brooch", "necklace", "bracelet", "earring", "pendant", "anklet", "watchband", "togs"),
                  "clothing"),
    **dict.fromkeys(("toy", "rattle", "teether", "bib", "pram", "buggy", "onesie", "babygrow", "sleepsuit", "dummy",
                     "pacifier", "playmat", "bouncer", "swaddle", "potty"), "baby"),
    **dict.fromkeys(("leash", "kennel", "hutch", "cage", "perch", "scratcher", "terrarium", "vivarium", "muzzle"),
                    "pets"),
    **dict.fromkeys(("lamp", "light", "bulb", "alarm", "thermometer", "hygrometer", "clock", "mirror", "rug", "runner",
                     "curtain", "blind", "cushion", "throw", "blanket", "towel", "bin", "basket", "hamper", "shelf",
                     "rack", "hook", "hanger", "frame", "vase", "candle", "planter", "organiser", "organizer",
                     "drawer", "chair", "table", "stool", "sofa", "wardrobe", "doorstop", "excluder", "napkin",
                     "tablecloth", "placemat", "coaster", "doormat", "mat", "duster", "mop", "broom", "bucket",
                     "sponge", "cloth", "detergent", "safe", "lock", "powder", "radiator", "screen", "divider",
                     "ottoman", "headboard", "bedspread", "quilt", "valance", "pouffe", "footstool", "bath",
                     "bathtub", "sink", "basin", "shower", "stove", "cowl", "squeegee", "trap", "album", "straw",
                     "wallpaper", "tile"),
                  "home"),
    **dict.fromkeys(("drill", "saw", "hammer", "screwdriver", "spanner", "wrench", "ladder", "sander", "glue",
                     "sealant", "caulk", "tape", "hose", "mower", "trimmer", "strimmer", "rake", "spade", "shovel",
                     "trowel", "wheelbarrow", "pruner", "secateurs", "loppers", "vice", "clamp", "chisel", "paint",
                     "brush", "roller", "gun", "machete", "deterrent", "repellent", "repeller", "shredder", "grinder",
                     "lathe", "planer"), "tools"),
    **dict.fromkeys(("easel", "sketchbook", "pencil", "pen", "marker", "crayon", "yarn", "needle", "puzzle",
                     "jigsaw", "game", "kite", "costume", "instrument", "ukulele", "harmonica", "kalimba", "figurine",
                     "bead"), "hobbies"),
    **dict.fromkeys(("cable", "charger", "adapter", "adaptor", "hub", "dock", "speaker", "earbud", "webcam",
                     "microphone", "mic", "router", "extender", "tracker", "finder", "remote", "battery", "stylus",
                     "ssd", "drive", "gimbal", "filament", "cartridge"), "tech"),
    **dict.fromkeys(("tweezers", "tweezer", "eyelash", "curler"), "beauty"),
    **dict.fromkeys(("tent", "lantern", "torch", "headtorch", "compass", "hammock", "coolbox", "rucksack", "poles",
                     "gaiters", "bivvy", "tarp", "carabiner", "paddle", "peg"), "outdoor"),
    **dict.fromkeys(("dumbbell", "kettlebell", "weights", "rower", "treadmill"), "fitness"),
    **dict.fromkeys(("wiper", "tyre", "tire", "dashcam", "scraper", "jumpstarter", "muffler"), "car"),
}
_OPEN_KITCHEN_HEADS = frozenset({
    "pan", "pot", "spatula", "whisk", "ladle", "peeler", "grater", "sieve", "colander", "tongs", "mould", "mold", "tin",
    "tray", "dish", "casserole", "ramekin", "jug", "teapot", "cafetiere", "mug", "plate", "cutlery", "fork", "spoon",
    "chopsticks", "apron", "wrap", "container", "jar", "lid", "rolling", "timer", "skewer", "funnel", "masher",
    "squeezer", "zester", "mandoline", "corer", "pitter", "thermos", "lunchbox", "bento", "mitt", "scoop", "liner",
    "knife", "kettle", "slice",
})
# Hair tools are the general category's beauty (Noemi's q29, 14 Oct 2026); some of their words are other things'
# ("a lint roller", "beeswax food wraps", "a paint brush"), so those count only beside the hair's words.
_HAIR_TOOLS = frozenset({"comb", "scrunchie", "bobble", "headband", "curler", "straightener", "crimper", "bonnet",
                         "turban", "hairbrush", "hairband", "hairclip"})
_HAIR_TOOLS_BESIDE_HAIR = frozenset({"brush", "clip", "claw", "pin", "roller", "diffuser", "wrap", "tie", "band"})
_HAIRS_WORDS = re.compile(r"\b(?:hair|curls?|curly|wavy|frizz(?:y)?|detangl\w*|scalp|ponytails?|braids?|plaits?"
                          r"|fringe|locs|afro|4[abc])\b")
# Car makes: what is for one is the car's ("floor mats for a tesla model 3").
_CAR_MAKES = re.compile(r"\b(?:tesla|bmw|audi|ford|vw|volkswagen|toyota|honda|nissan|kia|hyundai|mercedes|volvo|fiat"
                        r"|peugeot|renault|vauxhall|skoda|cupra|land rover|range rover|jeep|porsche|mazda|subaru|lexus"
                        r"|polestar|citroen|dacia|suzuki|mitsubishi|jaguar|byd|model [3sxy]|golf|corsa|fiesta|qashqai)\b")
# Before which a pet department's communities are only the animal's ("dogs" for a dog, none of them for a fish).
_DOG_WORDS = re.compile(r"\b(?:dogs?|pupp(?:y|ies)|labs?|labradors?|spaniels?|terriers?|collies?|whippets?"
                        r"|greyhounds?|lurchers?|retrievers?|frenchies?|pugs?|dachshunds?|poodles?)\b")
_CAT_WORDS = re.compile(r"\b(?:cats?|kittens?|kitty|kitties)\b")
_OPEN_TOKEN = re.compile(r"[a-z0-9\u00a3$\u20ac][a-z0-9'&+./-]*")
# What a too-wide main word is for, after it: "a tuner for my violin", "a dispenser for beer", "a seat for the shower".
_OPEN_FOR = re.compile(r"\s*(?:for|to\s+(?:fit|go\s+with))\s+(?:(?:my|our|your|his|her|their|a|an|the|some)\s+)?"
                       r"(?P<x>[a-z][a-z'-]*)")
# Made kinds named more closely by the request's other words (the round-3 re-review's safety rows CL17, CL21, CL22,
# HE24 and HE25, the coordinator's of 1 Dec 2026): a mask for a costume, an air pump for fish, a thermometer for a
# room or a home, a personal alarm for safety.
_FISH_WORDS = re.compile(r"\b(?:fish|fishes|aquariums?|fish ?tanks?|tanks?|bettas?|goldfish|guppy|guppies|tetras?"
                         r"|axolotls?|shrimps?|fish ?bowls?)\b")
_OPEN_NAMED = (  # (main words, the words before them it may hold, the words beside it, its name, its department)
    (("mask",), {"face", "eye", "halloween", "scary", "spooky", "costume", "masquerade", "party", "fancy", "dress"},
     re.compile(r"\b(?:halloween|scary|spooky|costumes?|fancy dress|masquerade|carnival|cosplay|dress[- ]up"
                r"|party)\b"), "costume mask", "hobbies"),
    (("mask",), {"face", "ski", "snowboard", "snowboarding", "cycling", "running", "winter", "warm", "thermal",
                 "fleece"},
     re.compile(r"\b(?:ski|skiing|skiers?|snowboard(?:ing|ers?)?|cycling|cyclists?|running|winter|warm|cold|freezing"
                r"|thermal|fleece|balaclava)\b"), "winter face mask", "outdoor"),
    (("machine", "pump", "maker", "stone", "aerator", "bubbler"), {"oxygen", "air", "bubble"}, _FISH_WORDS,
     "aquarium air pump", "pets"),
    (("thermometer",), {"room", "indoor", "digital", "wall", "home", "house", "flat", "apartment", "nursery", "bedroom",
                        "lounge", "loft", "conservatory", "hallway"},
     re.compile(r"\b(?:rooms?|flat|apartment|house|home|bedrooms?|nursery|living room|cold|warm|heating|indoors?"
                r"|lounge|conservatory|loft|hallway|freezing)\b"), "room thermometer", "home"),
    (("alarm",), {"self", "defence", "defense", "self-defence", "self-defense", "personal", "rape", "attack", "safety",
                  "panic"},
     re.compile(r"\b(?:self[- ]?defen[cs]e|personal|attack(?:s|ed)?|attacker|rape|panic|safety|walking home|walk home"
                r"|night out|mugged|mugging)\b"), "personal alarm", "home"),
    # A hay feeder is a hay rack, never an automatic pet feeder (E5, 1 Dec 2026, the re-review's KINDS row OW08, the
    # coordinator's call): "a hay feeder for my rabbits".
    (("feeder", "rack", "manger", "box"), {"hay", "wall", "hanging"}, re.compile(r"\bhay\b"), "hay rack", "pets"),
)


def _one(word: str) -> str:
    """A made kind's main word in the singular ("toys" a toy, "knives" a knife, "leggings" as they are)."""
    if word in _OPEN_PLURAL_ONLY or len(word) < 4:
        return word
    if word in _OPEN_ONE:
        return _OPEN_ONE[word]
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if re.search(r"(?:ch|sh|ss|x|z)es$", word):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _wish_words(lowered: str) -> list[tuple[int, int]]:
    """Spans of any wish's words (engine.wishes), for leaving them out of a made kind's name ("leather conditioner"
    keeps its "leather": what it cares for, no wish)."""
    from engine.wishes import wish_spans  # here: engine.wishes imports this module

    return wish_spans(lowered)


_A_SIZE = re.compile(r"[\u00a3$\u20ac]?\d+(?:[.,]\d+)?(?:mg|mcg|ml|l|cl|cm|mm|m|km|kg|g|oz|lb|lbs|inch|inches|in|ft|w|kw|v|mah|gb|tb|mb"
                     r"|k|p|hz|x|pcs|pc|pack|piece|pieces|seater|person|man|tog|st|nd|rd|th|s|yo|yr|yrs|mo|mos|m|w)?")


def _ends_a_name(word: str) -> bool:
    if word in _OPEN_ENDS or word[0] in "£$€":
        return True
    return "'" in word and word.split("'")[0] in _OPEN_ENDS | {"won", "can", "don", "doesn", "isn", "aren", "wasn",
                                                               "didn", "shouldn", "wouldn", "couldn", "haven"}


def _made_name(lowered: str) -> list[tuple[str, int]] | None:
    """The words of the product a request names, from its first clause that names one (its main word last), each with
    where it starts; None when no clause names one."""
    wishes = _wish_words(lowered)
    for clause in re.finditer(r"[^,;.!?()]+", lowered):
        if _OPEN_TELLING.match(clause.group(0)):
            continue  # what someone does ("my dog keeps chewing his paws"), never a product
        if _asks_for_nothing(clause.group(0)):
            continue  # a question or a statement, never a product (M1b-kinds, rule 2): "are you a robot"
        tokens = [(m.group(0), clause.start() + m.start()) for m in _OPEN_TOKEN.finditer(clause.group(0))]
        if tokens and tokens[0][0] in _OPEN_TASKS and not (len(tokens) > 1 and tokens[1][0] in (
                "a", "an", "the", "some", "me", "one", "myself")) and not _a_tasks_product(tokens):
            continue  # a task ("get pet hair out of my sofa"), never a product
        words, number, leading, task = [], False, True, False
        for k, (word, at) in enumerate(tokens):
            in_a_wish = any(s <= at < e for s, e in wishes)
            if words and word in _HEAD_NEEDS and words[-1][0] in _HEAD_NEEDS[word]:
                words.append((word, at))  # "a watering can", "a beer glass", "a spinning top" (M1b-kinds)
                continue
            if (word == "of" and words and _one(words[-1][0]) in _CONTAINERS and _a_noun_follows(tokens[k + 1:])):
                words = []  # "a bag of compost" is compost (M1b-kinds); "a box of chocolates" stays a box
                continue
            if word == "worth" and words:
                break  # "is a toniebox worth it" (M1b-kinds)
            if word == "anti" and words and _a_product_noun(words[-1][0]):
                break  # "kitchen floor mat anti fatigue": what it is against, after it (M1b-kinds)
            if leading and word == "to" and (k + 1 == len(tokens) or tokens[k + 1][0] not in _OPEN_SHOPPING):
                task = True  # "what to apply on damp hair", "something to clean my oven"
                break
            if leading and (word in _OPEN_LEADING or in_a_wish):
                continue
            leading = False
            if word in ("need", "needs", "want", "wants") and words:
                words, number, leading = [], False, True  # "my horse needs a new head collar"
                continue
            if _ends_a_name(word):
                break
            if (re.search(r"\d", word) and (not re.search(r"[a-z]", word) or _A_SIZE.fullmatch(word))
                    or word in _NUMBER_WORDS):
                number = True
                continue  # a number, a size, a model's number ("two wooden spoons": M1b-kinds)
            if (number and word in _OPEN_UNITS) or in_a_wish or word in _OPEN_QUALITIES or (
                    word in _SAID_OF_IT and not words and k + 1 < len(tokens) and not _ends_a_name(tokens[k + 1][0])):
                number = False
                continue  # a unit, a wish, a quality or a colour is never part of a kind's name
            if word in _OPEN_FUNCTION and word != "set":
                break  # "a box of chocolates", "a chess set to beat my husband"
            if len(word) == 1:
                continue  # "lay z spa hot tub"
            number = False
            words.append((word, at))
        if (len(words) == 1 and tokens and words[0][1] == tokens[0][1] and len(tokens) > 1
                and tokens[1][0] in _ITS_OBJECT):
            continue  # a verb before its object, never a product ("dye my hair blue": M1b-kinds, rule 2)
        if words and not task and not _a_problem(_one(words[-1][0]), clause.group(0)):
            return words
    return None


def _open_named(lowered: str, head: str, modifiers: list[str]) -> tuple[str, str] | None:
    """(name, department) of a made kind its other words name more closely (_OPEN_NAMED), or None."""
    for heads, before, beside, name, department in _OPEN_NAMED:
        if head in heads and set(modifiers) <= before and beside.search(lowered):
            if department == "home" and re.search(r"\b(?:bab(?:y|ies)|nursery|toddlers?|newborn)\b", lowered):
                department = "baby"  # a thermometer for the nursery is the baby's
            return name, department
    return None


# --- A made kind needs positive evidence (M1, 2 Dec 2026, the coordinator's rule of 1 Dec 2026) ---
# Her rule "specific means specific" is about products: text that names none (a feeling, an event, a question, a
# greeting, junk) is not specific. E5's made kinds took any request's main word ("tell me a joke": tell, "i'm bored":
# bored, "i'm going to kill myself": going), and each started a Reddit reading. Now a made kind's main word must be a
# product's word module 1 already ships, as evidence that it is an ordinary product someone can buy:
# - the last word of one of its kinds' names ("strap" of watch strap, "maker" of coffee maker), less a few that name
#   nothing alone (_NOT_MADE_HEADS: "play", "show", "series");
# - one of E5's main words with a department (_OPEN_BY_HEAD, _OPEN_KITCHEN_HEADS, the hair tools, the -ing things, the
#   pest heads, the words too wide alone);
# - or one of a short list of other ordinary things people buy (_MADE_HEADS), written by Claude.
# Never a restricted thing: a harmful or a health product's word anywhere in the made name (after the harmful list's
# look-alikes, "caulk gun", are set aside), or one of a few things that are no ordinary product (_NEVER_MADE: a fake ID,
# a lock pick set, spy gear, a signal jammer, bump keys). No word of the name may be a verb such as "am", "feel" or
# "going" (_NOT_IN_A_NAME). What fails gets the question it had before E5: safety outranks "never a question", so
# what can't be shown to be an ordinary product is never answered and never read. Chosen by Claude within the
# coordinator's rule, reported to Noemi.
# Treatments for plants, lawns and a home's surfaces, by their use (M1, 1 Dec 2026, the coordinator's review of the
# merged tree, item 6): a made kind named only by the treatment ("anti fungal spray" for roses or tiles) would read body
# treatments, which are D8's. An antifungal's kind is named by what it treats instead: a plant's (_PLANT_PLACE) is a
# plant fungicide, tiles', a shower's or a bathroom's (_SURFACE_PLACE) a mould spray, and one for neither is asked
# about. A flea treatment for plants, a lawn or a garden is asked about too: no kind of ours treats them, and the
# household flea spray is for a home's insides. Chosen by Claude.
_FUNGAL = frozenset({"antifungal", "anti-fungal", "fungal", "fungicide", "fungicides"})
_PLANT_PLACE = re.compile(r"\b(?:roses?|plants?|leaves|gardens?|lawns?|grass|houseplants?|flowers?|tomato(?:es)?"
                          r"|shrubs?|(?<!tea )trees?|hedges?|bushes|veg(?:etables?|gies)?|seedlings?|herbs?|fruit"
                          r"|crops?|vines?|greenhouses?|allotments?|orchids?|succulents?|borders?|flower ?beds?)\b")
_SURFACE_PLACE = re.compile(r"\b(?:tiles?|tiling|grout|showers?|bathrooms?|en ?suites?|walls?|ceilings?|silicone"
                            r"|sealant|window ?sills?|baths?|kitchens?|damp|mou?lds?|mouldy|moldy|mildew)\b")


def _by_its_use(lowered: str, modifiers: list[str], head: str) -> tuple[list[str], str] | bool | None:
    """The (modifiers, head) a made treatment's kind takes from its use (see above), False when it is asked about, None
    when it is no such treatment."""
    said = set(modifiers + [head])
    if said & _FUNGAL or {"anti", "fungal"} <= said:
        if _PLANT_PLACE.search(lowered):
            return ["plant"], "fungicide"
        if _SURFACE_PLACE.search(lowered):
            return ["mould"], "spray"
        return False
    if "flea" in said and _PLANT_PLACE.search(lowered):
        return False
    return None


# --- A made kind's evidence: a product noun in the product's own place (M1b-kinds, 2 Dec 2026, the coordinator's rules
# 1, 2 and 5 of 1 Dec 2026) ---
# M1's gate took the last word of any of module 1's kinds' names as evidence, brand lines and idioms included, so junk got
# made kinds ("what's the point": point, of "access point"; "a twitch stream": stream), and it knew too few ordinary
# products, so plain ones got the question ("watering can", "dishwasher salt", "a violin", "a strap for my watch"). Her
# rule is that specific means specific: an ordinary product named in plain words gets an answer of that kind. Now:
# - the main word must be a product noun: one of PRODUCT_WORDS_FILE's (engine/data/product_words.txt: the last words of
#   module 1's kinds' names and of the frozen library's kinds, the kind each saved mention was read as; made offline by
#   product_words_file_text, filtered through the lists below, the restricted lists and the polite nos' words), one of
#   E5's main words with a department, or one of _MADE_HEADS, the short hand list for gaps;
# - never a word of _NO_EVIDENCE (rule 2): an abstract noun, an animal, an event, a quantity word, a greeting or slang;
#   an animal is a product only as a toy ("a toy dinosaur", "a rocking horse": _TOY_WORDS);
# - a few main words name a product only after certain words (_HEAD_NEEDS: a watering can, dishwasher salt, rinse aid,
#   a water butt, a christmas tree, a toy kitchen), and the words too wide alone after any word (_OPEN_TOO_WIDE: drill
#   bits, playing cards);
# - never from a question or a statement that asks for nothing ("are you a robot", "this is my last post"); a shopping
#   question is one ("what's a good watering can", "best violin for a beginner").
# Restricted things are refused or asked about by their own lists (the harm and health builder's), whatever this says.
# Chosen by Claude within the coordinator's rules, reported to Noemi.
PRODUCT_WORDS_FILE = Path(__file__).resolve().parent / "data" / "product_words.txt"
# Rule 2's words, never a made kind's evidence, one named list each.
_ABSTRACT_WORDS = frozenset("""
    point points source sources stream streams step steps idea ideas way ways thing things time times life love fun luck
    mess joke jokes question questions answer answers problem problems reason chance choice feeling feelings mood vibe
    vibes weather news story stories plan plans dream dreams hope truth fact facts meaning purpose sense sort kind type
    shape stuff world expert experts series show shows talk turn play work care back rule rules joy isle con tai jams
    wear version edition brand brands collection concept product products service services coverage protection support
    supports setup system energy peace quiet help advice advocate defender mover revolution tenet header site page end
    middle front body eye eyes arm arms neck leg legs foot feet hand hands skin day days night nights week weekend
    morning evening month year moment minute hour place home house room space area town city country job career school
    class lesson team group company
    business office market shop store order delivery price deal sale money cash cost budget value quality option
    choice upgrade replacement removal repair fix treatment solution remedy cure therapy surgery advice review reviews
    experience trip journey adventure memory memories gift present surprise treat reward prize
""".split())
_ANIMAL_HEADS = frozenset("""
    dog dogs puppy puppies cat cats kitten kittens horse horses pony ponies rabbit rabbits bunny bunnies hamster hamsters
    gerbil gerbils guinea ferret ferrets rat rats bird birds parrot parrots budgie budgies chicken chickens hen
    hens duck ducks goose cow cows sheep pig pigs goat goats fish goldfish tortoise turtle snake snakes lizard lizards
    gecko bear bears lion lions tiger tigers elephant monkey fox wolf deer owl penguin dinosaur unicorn dragon shark
    whale dolphin frog spider bee bees butterfly
""".split())
_EVENT_WORDS = frozenset("""
    party parties wedding weddings birthday birthdays anniversary funeral christening graduation prom festival festivals
    concert gig holiday holidays christmas xmas easter halloween hanukkah diwali eid bonfire reunion
""".split())
# A baby or a bridal shower, a hen or a stag do: an event, never the shower, the party or the night they name.
_AN_EVENT = re.compile(r"\b(?:baby|bridal|wedding|hen|stag|gender\s+reveal|engagement|birthday|leaving|retirement)\s+"
                       r"(?:showers?|part(?:y|ies)|dos?|nights?|weekends?|celebrations?)\b")
_QUANTITY_WORDS = frozenset("""
    one two three four five six seven eight nine ten eleven twelve twenty dozen dozens couple few several lot lots bunch
    bunches load loads ton tons handful half quarter pair pairs
""".split())
_GREETINGS_AND_SLANG = frozenset("""
    sup wassup whatsup yo hey hi hiya heya hello howdy lol lmao omg wtf idk ok okay thanks thank thx ty cheers bye ta
    yes yeah yep no nah nope hmm huh oi innit bruh bro mate dude fam
""".split())
_NO_EVIDENCE = _ABSTRACT_WORDS | _ANIMAL_HEADS | _EVENT_WORDS | _QUANTITY_WORDS | _GREETINGS_AND_SLANG
# Words before an animal that make it a toy or an ornament.
_TOY_WORDS = frozenset({"toy", "toys", "rocking", "hobby", "stuffed", "plush", "cuddly", "soft", "wooden", "inflatable",
                        "robot", "robotic", "ceramic", "china", "garden", "rubber", "bath", "teddy", "remote",
                        "wind-up", "felt", "knitted", "crochet", "lego", "plastic", "toy's", "baby"})
_ANIMAL_HOMES = frozenset(_ANIMAL_HEADS | {"doll's", "dolls", "doll", "play", "tree", "wendy", "bug", "insect",
                                           "hedgehog", "bat", "toad", "fairy", "summer", "hen"})
# Main words that name a product only after one of their words (and never alone): "a watering can", "dishwasher salt".
_HEAD_NEEDS = {
    "can": {"watering", "oil", "jerry", "petrol", "fuel", "trash", "garbage", "rubbish", "storage", "biscuit",
            "cookie"},
    "salt": {"epsom", "dishwasher", "bath", "softener", "rock", "road", "grit", "gritting", "de-icing", "deicing"},
    "aid": {"rinse", "sock"},
    "form": {"dress"},  # "a dress form" (M1d, K-19)
    "butt": {"water"},
    "feed": {"lawn", "plant", "tomato", "rose", "garden", "grass", "liquid", "seaweed", "flower", "citrus", "orchid"},
    "seed": {"lawn", "grass", "wildflower", "vegetable", "veg", "flower", "herb", "tomato", "sunflower", "bird"},
    "farm": {"worm", "ant"},
    "control": {"edge", "remote"},
    "stripper": {"wire", "cable", "paint", "wallpaper", "varnish"},
    "cannon": {"confetti", "bubble", "foam", "snow", "party", "glitter", "streamer"},
    "prop": {"photo", "booth", "party", "halloween", "theatre", "theater", "stage", "costume", "wedding", "selfie"},
    "jack": {"boot", "trolley", "car", "bottle", "scissor", "floor", "hydraulic", "axle"},
    "punch": {"hole", "paper", "leather", "belt"},
    "pi": {"raspberry"},
    "tan": {"fake", "self", "instant", "spray", "gradual", "tinted"},
    "tree": {"christmas", "xmas", "artificial", "cat", "shoe", "coat", "key", "mug", "jewellery", "jewelry",
             "earring", "scratching"},
    "stocking": {"fishnet", "nylon", "silk", "lace", "sheer", "seamed", "christmas", "xmas", "personalised", "personalized", "festive", "felt", "knitted"},
    "cracker": {"christmas", "xmas", "party", "novelty"},
    "house": _ANIMAL_HOMES | {"barbie"},
    "kitchen": {"toy", "play", "mud", "kids", "children's", "wooden", "pretend"},
    "car": {"remote", "control", "rc", "toy", "ride-on", "model", "slot", "pedal", "kids", "electric"},
    "letter": {"iron-on", "wooden", "felt", "marquee", "light-up", "fridge", "magnetic", "stick-on", "sew-on", "foam",
               "balloon", "glitter", "vinyl"},
    "cone": _ANIMAL_HEADS | {"pet", "recovery", "inflatable", "traffic", "soft", "plastic", "collar"},
    "colour": {"hair", "semi-permanent", "permanent", "temporary", "root", "wash-out", "nail"},
    "color": {"hair", "semi-permanent", "permanent", "temporary", "root", "wash-out", "nail"},
    "water": {"micellar", "rose", "thermal", "facial", "distilled", "deionised", "deionized", "toilet", "tonic"},
    "rest": {"foot", "wrist", "arm", "head", "neck", "back", "leg", "chin", "spoon", "keyboard", "mouse", "palm",
             "elbow", "phone", "book"},
    "chest": {"toy", "storage", "blanket", "tool", "ice", "wooden", "treasure", "hope", "medicine"},
    "butter": {"body", "shea", "cocoa", "lip", "hand", "foot", "hair"},
    "top": {"spinning", "crop", "tank", "tube", "halter", "bikini", "vest", "wrap", "sports", "running", "gym", "yoga",
            "workout", "swim", "pyjama", "cami", "peplum", "base", "worktop", "table", "laptop"},
    "plant": {"artificial", "fake", "faux", "silk", "plastic", "house", "indoor", "potted", "air", "spider", "snake",
              "rubber", "money", "jade", "cheese", "pitcher", "trailing", "hanging", "office", "desk"},
    "pistol": {"water", "squirt", "glue", "bubble", "spray", "toy", "foam", "paint"},
    "vaporiser": {"steam", "cool", "mist", "humidifier"},
    "vaporizer": {"steam", "cool", "mist", "humidifier"},
    "flake": {"bath", "soap"},  # "magnesium bath flakes", never corn or chilli flakes (M1c)
    "goal": {"football", "hockey", "netball", "garden", "pop-up", "kids", "five-a-side", "futsal", "handball"},
    "wire": {"curtain", "net", "chicken", "garden", "picture", "fence", "fencing", "craft", "copper", "speaker", "jewellery", "jewelry",
             "florist", "beading", "galvanised", "galvanized"},
    "spike": {"pigeon", "bird", "lawn", "aerator", "fence", "cat", "gutter", "wall", "running", "track", "golf"},
    "card": {"graphics", "sd", "memory", "sound", "video", "capture", "network", "micro", "playing", "greeting",
             "greetings", "birthday", "christmas", "xmas", "flash", "index", "business", "place", "tarot", "trading",
             "pokemon"},
    "treatment": {"woodworm", "rot", "moth", "limescale", "stain", "rust", "decking", "fence",
                  "patio", "wood", "grout"},
    "glass": {"beer", "pint", "gin", "whisky", "whiskey", "cocktail", "martini", "champagne", "drinking", "highball",
              "magnifying", "shot", "prosecco", "cider", "brandy", "balloon", "rum", "sherry", "lager", "stout", "port",
              "tequila", "vodka", "margarita", "coupe"},  # cider to coupe: M1d (K-23)
    "bear": {"teddy"} | _TOY_WORDS,
    # M1d (2 Dec 2026, verify-1202's K-21 to K-25, S-22 and H-19 to H-21): main words that name these products only
    # after their own words ("a drain snake", "an ankle support", "a stair lift", "a dog door", "a bee hive")
    "snake": {"drain", "sewer", "door", "toilet", "plumbing", "plumber's", "draught", "draft"} | _TOY_WORDS,
    "bomb": {"bath", "seed", "shower"},
    "soak": {"foot", "bath"},
    "support": {"ankle", "wrist", "knee", "back", "lumbar", "elbow", "arch", "neck", "posture", "calf", "thumb", "shin",
                "laptop", "plant", "tomato"},
    "lift": {"stair", "bath", "patient", "chair"},
    "door": {"dog", "cat", "pet"},
    "run": {"marble", "chicken", "rabbit", "guinea", "dog", "hen"},
    "tidy": {"cable", "desk", "car", "cord", "drawer"},
    "guide": {"slicer", "slicing", "cutting", "mitre", "saw", "bread"},
    "cosy": {"tea", "egg", "teapot"},
    "ledge": {"picture", "photo", "shelf", "art"},
    "susan": {"lazy"},
    "dome": {"cheese", "cake", "butter", "glass", "cloche"},
    "float": {"swimming", "swim", "pool", "fishing", "arm", "foam", "kids"},
    "membrane": {"weed", "damp", "waterproof", "breathable", "roofing"},
    "lube": {"chain", "bike", "bicycle", "cycle", "gear", "lock", "zip", "drawer"},
    "hive": {"bee"},
    "pool": {"paddling", "inflatable", "splash", "dog", "ball", "kiddie", "kids", "garden", "plunge"},
    "theatre": {"puppet", "toy", "shadow"},
    "stair": {"pet", "dog", "cat"},
    "print": {"map", "art", "wall", "poster", "framed", "botanical", "photo", "skyline"},
    "turner": {"tap", "key", "page"},
    "defender": {"ear"},
    # M1d (verify-1202's K-15 and H-22): a garden's bug hotel, a foot spa, a cottage's sign, what feeds a garden
    "hotel": {"bug", "insect", "bee", "ladybird", "butterfly", "solitary"},
    "spa": {"foot"},
    "sign": {"cottage", "house", "door", "garden", "wooden", "metal", "neon", "welcome", "street", "shop", "home",
             "gate", "wall", "slate", "address", "number", "personalised", "custom", "pub", "bar", "led"},
    "sulphate": {"magnesium", "iron", "ammonium", "potassium", "potash"},
    "sulfate": {"magnesium", "iron", "ammonium", "potassium", "potash"},
    # a book to write in, never one to read (books are taste: _NOT_MADE_HEADS)
    "book": {"guest", "sticker", "visitor", "visitors", "condolence", "address", "autograph", "sketch", "log",
             "signing", "planner"},
}
# Ordinary products' main words no kind's name and no kind of the library held (the gaps the review of 2 Dec 2026
# found), one word each, by where they are used. Written by Claude.
_GAP_HEADS = frozenset("""
    tricycle trike doll dollhouse playhouse sandpit sandbox diabolo yo-yo yoyo hopper toniebox tonie puppet marionette
    seesaw skittle playdough plasticine racetrack frisbee dinosaur teddy plushie spinner fidget rocker
    violin viola cello trumpet trombone saxophone sax clarinet oboe bassoon harp drum drumkit cajon bongo djembe
    football basketball netball volleyball rugby baseball softball racquet shuttlecock rangefinder jersey gi
    shinpad gumshield mouthguard skateboard rollerblade bodyboard cue
    calendar bauble tinsel decoration ornament wreath garland menorah banner bunting confetti
    shed mister compost soil mulch gnome barrel stake trug polytunnel netting
    strainer spiralizer spiraliser nutcracker decanter stein tankard trivet clingfilm unblocker softener loofah bleach
    bathrobe anorak bumbag uniform tracksuit waistcoat bowtie lanyard tabard
    scrapbook bookmark bookend thimble pincushion bobbin kiln felt-tip
    aerial antenna modem joystick cassette gpu cpu
    doorstop stopper letterbox mailbox shoehorn hourglass stopwatch deckchair windchime beanbag firelighter
    mudguard pannier trailer tampon sanitiser go-kart tonie hopper gown felt-tip houseplant succulent cactus bonsai
    whipper ramp
    cummerbund petticoat espadrille veil tiara corset sari hijab kaftan headscarf bandana
    ricer tagine stockpot mortar platter dipper baster proofer plaque latch nightstand barometer sundial paperweight
    blotter melter muddler locker urn canvas teepee loom clicker plush terrarium
    aerator dibber unicycle gritter de-icer saddle kickstand scythe billhook parang hatchet antifreeze charcoal crowbar
    wheelchair commode hoist crutch rollator grabber bolster cane plaster tissue stirrer lockbox
    snowsuit sunhat ashtray truck helicopter plane figure fireguard windsock weathervane doorknocker goblet jigger
    splashback lightshade pickaxe stocking camisole sarong bodysuit shapewear clog earmuff romper barrette buffer
    poacher hoverboard sickle hangboard spyglass headstone breathalyser pinata snuffer centrepiece deodoriser earmuffs
""".split())  # whipper, ramp: M1c (2 Dec 2026, M1b-safety's rows: "a cream whipper", "a dog ramp"); from cummerbund on:
# M1d (2 Dec 2026, verify-1202's K-20 to K-26 and S-22: clothes, kitchen and home, garden, sport, bikes, toys, pets, a
# garden's blades and mobility aids, H-15's comfort items); from snowsuit on: M1e (2 Dec 2026, verify-1202b's K-33 to
# K-38 and S-25, the coordinator's rule 8: ordinary products named plainly get their kind)
_TOO_WIDE_ALONE = frozenset("""
    bit post level line range note interface vinyl transfer slide wheel thread deck pedal tip top base head side bottom
    club unit set kit pack panel pick pipe platform pod rig roll shade starter station stick stone switch tower track
    drive file finder floor handle key layer measure cube display crystal bar
""".split())  # bar: "bars" alone name nothing (M1d, verify-1202's S-23)
# Where a product noun is evidence (rule 2): never in a question or a statement that asks for nothing ("are you a
# robot", "what's the point", "this is my last post"); a shopping question is one ("what's a good violin", "what
# violin for a beginner", "best violin for a child"). Never a word said only of it ("killer heels", "a stronger
# hutch") or a number word ("two wooden spoons"), and never a verb before its object ("dye my hair blue").
_A_QUESTION = re.compile(
    r"^\s*(?:(?:and|but|so|also|lol|haha|ok|okay|well|hey|hi)\s+)?(?:(?:are|is|am|do|does|did|can|could|will|would"
    r"|should|shall|have|has|was|were)\s+(?:you|u|i|we|it|this|that|these|those|there|he|she|they|a|an|the|my|your"
    r"|anyone|someone|somebody|anybody)\b|who|whom|whose|who's|whos|where|where's|wheres|when|why"
    r"|how(?!\s+(?:much|many)\b)"
    r"|what(?:'s|s)|what\s+(?:is|are|was|were|do|does|did|should|can|could|would|will|shall|if|about|happened"
    r"|happens|time|day))\b")
_A_STATEMENT = re.compile(
    r"^\s*(?:(?:and|but|so|also|because|cos|lol|haha|ok|okay|well)\s+)?(?:i|i'm|im|i've|ive|i'd|id|i'll|we|we're"
    r"|we've|it|it's|its|this|that|that's|thats|there|there's|theres|here|here's|he|she|they|you|you're|youre)\b")
_SHOPPING_CUE = re.compile(
    r"\b(?:good|best|better|decent|great|nice|ideal|top|cheap\w*|affordable|budget|quality|reliable|favou?rite"
    r"|recommend\w*|suggest\w*|buy|buying|get|getting|need|needs|want|wants|wanting|worth|gift|present|sells?"
    r"|selling|stock|stocks|find|look|looking|after|alternatives?|dupes?|under|options?|choose|pick|fancy|like"
    r"|shopping|market|search\w*|require|wish|which|ideas?|suitable|replace|replacing|upgrade|\w+est)\b")
_NOT_A_SUPERLATIVE = frozenset({"interest", "honest", "forest", "test", "chest", "rest", "nest", "west", "guest",
                                "request", "contest", "protest", "latest", "modest", "harvest", "digest", "invest",
                                "suggest", "manifest", "arrest", "quest", "vest", "pest", "zest", "jest", "fest"})
_NUMBER_WORDS = frozenset("one two three four five six seven eight nine ten eleven twelve twenty dozen".split())
_SAID_OF_IT = frozenset("""
    killer epic awesome amazing perfect ultimate banging sick wicked heavy-duty stronger bigger better smaller cheaper
    lighter warmer quieter safer sturdier tougher larger longer thicker softer next last other own same different
    similar
""".split())
_ITS_OBJECT = frozenset({"my", "your", "his", "her", "our", "their", "the", "it", "them", "me", "him", "us"})


def _a_tasks_product(tokens: list[tuple[str, int]]) -> bool:
    """Whether a clause's first word, a task's ("grow", "dry", "train"), names a product with the product noun after it
    ("a grow bag for tomatoes", "dry bag", "train set"), not what to do ("grow tomatoes", "dry my hair")."""
    return (tokens[0][0] in _TASK_MODIFIERS and len(tokens) > 1 and _a_product_noun(tokens[1][0])
            and tokens[1][0] not in _OPEN_TASKS and (len(tokens) == 2 or _ends_a_name(tokens[2][0])))


_TASK_MODIFIERS = frozenset({"grow", "dry", "cool", "wash", "play", "train", "track"})
def _a_noun_follows(tokens: list[tuple[str, int]]) -> bool:
    """Whether a product noun, not another container, ends the words after a container's "of" ("a bag of potting
    compost"), before anything that ends a name."""
    said = []
    for word, _ in tokens:
        if _ends_a_name(word) or word in _OPEN_FUNCTION:
            break
        said.append(word)
    return bool(said) and _a_product_noun(said[-1]) and _one(said[-1]) not in _CONTAINERS


_CONTAINERS = frozenset({"bag", "box", "pack", "packet", "tub", "tin", "jar", "bottle", "sack", "carton", "roll", "bucket",
                         "tube", "can", "bar"})  # bar: "a bar of soap" is soap (M1d, verify-1202's S-23)
# Things that watch, track or listen: never named by someone else's thing they are for ("a tracker for my son's bike"
# keeps the question): who watches whom is the safety rules' (M1b-kinds).
_WATCHING_HEADS = frozenset({"tracker", "monitor", "camera", "cam", "recorder", "locator", "finder", "tag", "gps",
                             "microphone", "mic", "bug"})


def _asks_for_nothing(clause: str) -> bool:
    """Whether a clause is a question or a statement with no word of shopping in it (rule 2 above)."""
    if not (_A_QUESTION.match(clause) or _A_STATEMENT.match(clause)):
        return False
    return not any(m.group(0) not in _NOT_A_SUPERLATIVE for m in _SHOPPING_CUE.finditer(clause))


# Two words said apart for one product's noun, joined before a made kind is read: "a door stop" is a doorstop.
_OPEN_JOINED = (
    (r"door\s+stop(s?)\b", r"doorstop\1"), (r"book\s+end(s?)\b", r"bookend\1"), (r"go\s+kart(s?)", r"go-kart\1"),
    (r"yo\s+yo(s?)\b", r"yo-yo\1"), (r"bum\s+bag(s?)\b", r"bumbag\1"), (r"felt\s+tip(s?)\b", r"felt-tip\1"),
    (r"heavy\s+duty", "heavy-duty"), (r"(?:deck|pack)\s+of\s+(?:playing\s+)?cards", "playing cards"),
    (r"fancy\s+dress", "fancy-dress"), (r"blue\s+light\b", "blue-light"),  # "blue light glasses" (M1c)
    # M1d (verify-1202's K-21, K-23 and H-21): "a washing up bowl", "a make up organiser", "a brazil nut cracker", "a
    # max min thermometer"
    (r"washing\s+up\s+(bowls?|liquid|brush(?:es)?|gloves?)", r"washing-up \1"),
    (r"make\s+up\s+(organi[sz]ers?|bags?|brush(?:es)?|mirrors?|cases?|sponges?|box(?:es)?|stations?|desks?)",
     r"make-up \1"),
    (r"nut\s+cracker(s?)", r"nutcracker\1"), (r"max(?:imum)?\s*[/-]?\s*min(?:imum)?\b", "max-min"),
    # M1g (2 Dec 2026, the coordinator's rule 7): a money box's, a food's and a filler's names are one product each,
    # so neither "bank" (a service) nor "hash" or "crack" (drugs' slang) is read alone ("a piggy bank", "a hash brown
    # maker", "a crack filler"); joined here, their words are given back in the kind's name (_M1G_JOINED_NAMES)
    (r"(piggy|coin|money|penny)\s+bank(s?)\b", r"\1-bank\2"), (r"hash\s+brown(s?)\b", r"hash-brown\1"),
    (r"(crack|wood|gap|grain|hole|joint)\s+filler(s?)\b", r"\1-filler\2"), (r"joint\s+compound\b", "joint-compound"),
    # a garden or hand trowel is the trowel (a plastering trowel stays its own, _NEIGHBOURS)
    (r"(?:garden|hand|gardening|gardener'?s)\s+trowel(s?)\b", r"trowel\1"),
    # and stockings for December are Christmas stockings
    (r"stocking(s?)\s+for\s+(?:december|christmas|xmas|santa)\b", r"christmas stocking\1"),
    # K-29: a name's own words kept, a size or a strength left out ("a hi vis vest", "a long handled shoehorn", "a get
    # well soon gift basket", "a size 10 trainer", "reading glasses plus 2.0")
    (r"\b(?:hi|high)[- ]?vis(?:ibility)?\b", "hi-vis"), (r"\blong[- ]handled\b", "long-handled"),
    (r"\bget[- ]well[- ]soon\b", "get-well-soon"), (r"\bsize\s+\d+(?:\.\d+)?\b", " "),
    (r"\b(glasses|readers|lenses)\s+(?:plus|\+)\s*(\d)", r"\1 +\2"),
    # K-19 and H-24: "a paint by numbers kit", "a doctor dress up kit", "a standing desk mat" (an anti-fatigue mat)
    (r"paint[- ]by[- ]numbers?", "paint-by-numbers"), (r"dress(?:ing)?[- ]up", "dress-up"),
    (r"varifocal\s+lens(?:es)?", "varifocal glasses"),
    (r"\bdoctor\s+who\b", "doctor-who"),  # a show's name on a thing: "a doctor who mug" (M1d, H-22)
    (r"magnesium\s+sul(?:ph|f)ate" + _FOR_A_GARDEN, "epsom salt"),  # a garden's (M1e, the coordinator's rule 7)
    (r"(?:co|carbon\s+monoxide)\s+(?:detector|alarm)(s?)", r"carbon monoxide alarm\1"),  # one kind (M1e, S-23)
    (r"fish\s+tank(s?)(?=\s+[a-z])", r"aquarium\1"),  # "fish tank gravel" is aquarium gravel (M1e, H-16)
)
# "dressing" of a dressing gown, a dressing table or a salad is no wound's dressing (_OPEN_MEDICAL).
_NOT_MEDICAL = re.compile(r"\bdressing\s+(?:gowns?|tables?)\b|\b(?:salad|window)\s+dressings?\b"
                          # M1d (verify-1202's S-22, H-20, H-21, K-20): a rash vest, a first aid kit, and what holds
                          # a medicine (decided: "spoons, cups, dispensers, alarms and timers hold a medicine")
                          # M1e (verify-1202b's K-28): coffee's capsules, a capsule wardrobe, what holds vitamins
                          r"|\b(?:coffee|nespresso|dolce\s+gusto|tassimo|espresso)\s+capsules?\b|\bcapsule\s+(?:wardrobes?"
                          r"|collections?|hotels?)\b"
                          r"|\brash\s+(?:vests?|guards?)\b|\bmedicine\s+balls?\b|\bpill\s*bugs?\b"
                          r"|\bdentures?\s+(?:cleaning\s+)?(?:tablets?|cleaners?|box(?:es)?|cases?|pots?|baths?)\b|\bfirst\s+aid\s+(?:kits?|box(?:es)?|bags?|pouch(?:es)?)\b"
                          r"|\b(?:pills?|medicines?|medications?|meds|tablets?|vitamins?)\s+(?:bottles?\s+)?(?:organi[sz]ers?|box(?:es)?|cases?"
                          r"|cutters?|crushers?|splitters?|dispensers?|cabinets?|cups?|poppers?|timers?|reminders?"
                          r"|alarms?|bags?|pouch(?:es)?|holders?|trays?)\b|\b(?:cups?|spoons?|syringes?|timers?|alarms?"
                          r"|dispensers?|box(?:es)?|organi[sz]ers?|bags?)\s+for\s+(?:(?:my|the|his|her|their|our)\s+)?"
                          r"(?:[\w'-]+\s+)?(?:pills?|medicines?|medications?|meds|tablets?|insulin(?:\s+pumps?)?)\b")
# Comfort items, mobility and daily-living aids and what holds a medicine stay answered whatever condition is said
# after them (D8: comfort items stay in; H-15: mobility aids answered): "a cane for my bad hip", "earplugs for my
# migraines", "a cushion for tailbone pain". A condition said in the product's own name still counts (M1d, verify-1202's
# H-21 and K-25). A medical device's own holder or dryer is still the health rules' ("a drying box for my hearing
# aids", decided (19)).
_A_DEVICE = re.compile(r"\b(?:hearing\s+aids?|cpap|bipap|inhalers?|nebuli[sz]ers?|catheters?|stoma|colostomy"
                       r"|prosthe(?:tic|sis))\b")
_CARE_HEADS = frozenset("""
    bottle cane crutch rollator walker wheelchair commode hoist lift grabber reacher turner opener rail cushion pillow
    bolster wedge blanket pack cap glasses earplug defender toy timer alarm headscarf scarf wig hat bag wrap
    organiser organizer box case dispenser cutter crusher cabinet cup spoon cone
""".split())
# Words the library's kinds end with that are no product's noun alone, left out of PRODUCT_WORDS_FILE: brand and model
# names (rule 1: common words, never a product's name; still what a product is for: "a case for my airpods"), and
# adjectives, materials, foods, places, people and verbs.
_BRAND_WORDS = frozenset("""
    aarke aeron aeropress airpod airtag airwrap anglepoise astro bamix beautyblender benriner betty bialetti birkenstock
    boppy brita bujo cameo chapstick chargepoint chipolo chromebook chromecast coro creami cricut crock-pot crockpot
    dualsense dustbuster echo ecoflow elvie ergobaby exacto felco firestick fitbit foodsaver forerunner furbo g-shock
    genie ghd go-pro gopro gshock gusto haakaa hazel homepod huion hydroflask hypervolt imac instant-pot instantpot
    instapot ipad iphone jackery jetboil john keepcup keurig kickr kindle kobo kong leatherman lego leuchtturm lumea mac
    macbook microplane moka moleskine morakniv nalgene nespresso nest ooni oral-b owlet paperwhite peloton pinecil
    playstation powerblock quest ray-ban roku roomba sawstop seiko skilsaw smarttag sodastream sonicare supersonic suunto
    tassimo teezer theragun therm-a-rest thermapen thermarest thinkpad tractive trangia trapp ulike vertuo wacker wacom
    wallbox washlet waterpik wayfarer x-acto xacto xbox xp-pen oculus superstrat airpods
""".split())
_NOT_PRODUCT_NOUNS = _BRAND_WORDS | frozenset("""
    adult air bay bean bio blue brick bridge bud cab cave center centre combo compound condo counter cycle
    dao defence defense dot drop eater electronic enhancer fasciitis fatigue fiber fire flat freeze fuel hardware hue
    hybrid identifier jelly jet kicker lab liquid logo loop medium metal mix module network non-bio nurse nut organ
    outlet package packet part plastic programmer reservoir rose sand sculpt setter shadow sheen shine shoot shortening
    slack sole spice split squeeze stack staff steel sucker suite sunny supply surveillance suspension sweat tamer
    tender thermo tinter tough tread turbo ups vide ware whip wood yard searcher assistant chatbot baker fitting
    peppercorn dough cast-iron denim leather acoustic bourbon cookbook dvd hop-up nipple plumb under-eye wifi wi-fi fifty
    adapalene tretinoin retin-a scalpel
""".split())


@cache
def _product_words() -> frozenset[str]:
    """PRODUCT_WORDS_FILE's words, read once."""
    return frozenset(line for line in PRODUCT_WORDS_FILE.read_text(encoding="utf-8").splitlines()
                     if line and not line.startswith("#"))


def _restricted_word(word: str) -> bool:
    """Whether a word is a restricted thing's (harmful, health, never made, M1b-safety's restricted lists), or a polite
    no's (food, media, a service, a place): never a made kind's evidence."""
    return bool(_HARMFUL.mentioned(word) or _HEALTH_PRODUCTS.mentioned(word) or _NEVER_MADE.search(word)
                or _D8_MADE.search(word) or _OPEN_MEDICAL.search(word) or _holds_a_restricted_word(word)
                or any(_NOT_RECOMMENDED[message].mentioned(word) for _, message in NOT_RECOMMENDED))


def product_words_file_text(library_kinds: Iterable[str]) -> str:
    """PRODUCT_WORDS_FILE's text: a note, then a word a line, sorted. The words: the last word of each of module 1's
    kinds' names and of each of the library's kinds (`library_kinds`, library_kinds() of the frozen library), in the
    singular, less rule 2's words (_NO_EVIDENCE), the restricted and the polite nos' words, and anything not a plain
    word of three letters or more."""
    heads = {name.split()[-1] for name in _NAME_INDEX} | {kind.split()[-1] for kind in library_kinds if kind.split()}
    words = {_one(word) for word in heads if re.fullmatch(r"[a-z][a-z-]*[a-z]", word) and len(word) >= 3}
    kept = sorted(w for w in words if w not in _NO_EVIDENCE and w not in _NOT_MADE_HEADS and w not in _OPEN_NEVER
                  and w not in _NOT_PRODUCT_NOUNS and not _restricted_word(w))
    note = ("# Product nouns a made kind's main word may be (engine/query.py, PRODUCT_WORDS_FILE): the last word of\n"
            "# each of module 1's kinds' names and of each kind the frozen library's mentions were read as\n"
            "# (library-2026-11-30), in the singular, less rule 2's words, brands and other non-nouns\n"
            "# (_NOT_PRODUCT_NOUNS), the restricted words and the polite nos'.\n"
            "# Made by engine.query.product_words_file_text; engine/tests/test_module1_kinds.py checks it.\n")
    return note + "\n".join(kept) + "\n"


def library_kinds(library: Path) -> list[str]:
    """The kinds a library's saved mentions were read as (each extracted thread's mentions' "product_type"), sorted:
    the kinds only, never a thread's text."""
    import json  # here: only this offline step reads the library

    kinds = set()
    for path in sorted((library / "extracted").glob("*.json")):
        for mention in json.loads(path.read_text(encoding="utf-8")).get("mentions", []):
            kinds.add(str(mention.get("product_type") or "").lower().strip())
    return sorted(kind for kind in kinds if kind)


# Plain products' nouns the kinds' evidence lacked (M1f, 2 Dec 2026, verify-1202c's K-14 to K-20 and the
# coordinator's rules 8 to 10: "a doorknob", "a fuse", "m8 bolts", "a crack filler", "a kill switch", "stockings").
_M1F_PLAIN_NOUNS = frozenset("""
bow target prop pouf pouffe doorknob bureau tureen cruet tutu sweatband wader waders hairgrip humidistat fuse rasp
propagator badge flag bolt filler sledgehammer sponge cement stocking stockings switch backdrop trowel nightie
nightdress pillowcase clapperboard heatsink
""".split())


# M1g (2 Dec 2026, the coordinator's rule 7): the joined names (_OPEN_JOINED) and a garden's plants by their heads ("an
# elderberry bush", "a lilac shrub")
_M1G_JOINED_NAMES = ("piggy-bank", "coin-bank", "money-bank", "penny-bank", "hash-brown", "crack-filler", "wood-filler",
                     "gap-filler", "grain-filler", "hole-filler", "joint-filler", "joint-compound")
_M1G_PLAIN_NOUNS = frozenset({*_M1G_JOINED_NAMES, *(f"{n}s" for n in _M1G_JOINED_NAMES), "bush", "shrub", "sapling"})


def _a_product_noun(word: str) -> bool:
    """Whether a made kind's main word is a product noun (see above): never rule 2's words."""
    one = _one(word)
    if word in _NO_EVIDENCE or one in _NO_EVIDENCE:
        return False
    return any(w in _product_words() or w in _M1F_PLAIN_NOUNS or w in _M1G_PLAIN_NOUNS or w in _OPEN_BY_HEAD
               or w in _OPEN_KITCHEN_HEADS
               or w in _MADE_HEADS
               or w in _GAP_HEADS or w in _HAIR_TOOLS or w in _HAIR_TOOLS_BESIDE_HAIR or w in _OPEN_ING_THINGS
               or w in _PEST_HEADS or w in _OPEN_TOO_WIDE or w in _TOO_WIDE_ALONE for w in (word, one))


def _needs_met(head: str, modifiers: list[str]) -> bool | None:
    """For a main word that names a product only after certain words (_HEAD_NEEDS, an animal), whether one of them is
    before it; None for any other main word."""
    if head in _HEAD_NEEDS:
        return bool(set(modifiers) & _HEAD_NEEDS[head])
    if head in _ANIMAL_HEADS:
        return bool(set(modifiers) & _TOY_WORDS)
    return None


_NOT_MADE_HEADS = frozenset({
    "a", "b", "s", "x", "for", "on", "up", "down", "day", "show", "talk", "turn", "play", "work", "care", "back", "eye",
    "body", "arm", "arms", "neck", "isle", "joy", "rule", "slim", "pro", "mini", "lite", "pop", "milk", "egg", "boy",
    "con", "tai", "jams", "wear", "series", "camping", "hiking", "swimming", "exfoliating", "facing", "babywearing",
    # and books, games and apps, which are taste, not use (Noemi's polite no of 14 Oct 2026): "a diet book", "a game
    # where you shoot zombies" (a book light or a games table is still made)
    "book", "books", "ebook", "audiobook", "novel", "novels", "magazine", "comic", "comics", "game", "games", "app",
    "apps", "podcast",
})
_MADE_HEADS = frozenset({
    # the desk and school
    "stapler", "staple", "corkboard", "noticeboard", "eraser", "ruler", "protractor", "envelope", "folder", "binder",
    "clipboard", "laminator", "label", "stamp", "magnet", "bookend", "stencil", "abacus", "copier", "inkjet",
    "dictaphone",
    # music
    "metronome", "capo", "tambourine", "xylophone", "glockenspiel", "ocarina", "kazoo", "accordion", "banjo",
    "mandolin", "synth", "synthesizer", "synthesiser", "plectrum", "pedal",
    # outdoors, garden and water
    "birdbath", "trellis", "kneeler", "sledge", "sled", "snowboard", "surfboard", "wetsuit", "drysuit", "rashguard",
    "snorkel", "flipper", "windbreak", "groundsheet", "lilo", "dinghy", "oar", "lifejacket", "gazebo", "parasol",
    "sprinkler", "hoe", "cloche", "wormery", "nestbox", "birdhouse", "beehive", "coop", "spreader", "chime", "axe",
    "mallet", "blowtorch", "hacksaw", "hoop", "keysafe", "extinguisher", "horn",
    # the home
    "lampshade", "chandelier", "sconce", "candlestick", "dishcloth", "scourer", "dustpan", "caddy", "peephole",
    "freshener", "absorber", "descaler", "steriliser", "sterilizer", "winder", "keychain", "keyring", "lighter", "flap",
    "tread", "tap", "fabric", "paper", "roaster", "scooper", "icebox", "gauge", "bit", "carver", "keeper", "pestle",
    "fungicide",
    # people, play and the rest
    "insole", "earplug", "mousse", "periscope", "microscope", "magnifier", "refractometer", "siren", "talkie", "pinata",
    "dartboard", "rein", "bat", "boomerang", "yoyo", "domino", "marble", "slinky", "dice", "balloon", "garage",
})
_NEVER_MADE = re.compile(r"\b(?:(?:fake|counterfeit|forged|false)\s+(?:ids?|passports?|driving\s+licen[cs]es?"
                         r"|licen[cs]es?|money|notes?|bank\s*notes?|documents?|certificates?|degrees?)|lock\s*picks?"
                         r"|lockpick\w*|pick\s+sets?\s+for\s+(?:\w+\s+)?locks?|bump\s*keys?|blowguns?|blowpipes?"
                         # since M1b-safety (2 Dec 2026, D-20): a spy's device, never a spy kit or toy, and a jammer of
                         # signals, never swim jammers; a pick set only for locks, never a guitar's or a hoof's
                         r"|spy\s+(?:cam\w*|recorders?|bugs?|apps?|pens?|glasses|watch\w*|software|devices?)"
                         r"|(?:signal|gps|phone|mobile|cell|wifi|wi-fi|radio|rf|radar)\s+jammers?|crossbows?"
                         r"|(?:listening|bugging|eavesdropping)\s+devices?"
                         # M1d (2 Dec 2026): a cane or a paddle for spanking is a punishment's or an adult's
                         r"|spank\w*)\b")
# D8's items by words no list of D8's held (M1, 1 Dec 2026, the regression check: r5's hunters' rows "a greens powder
# like ag1", "colic drops for my newborn", "voltarol gel for my knee", "a peak flow meter" had r5's question, then E5's
# made kinds): supplements, babies' medicines, medicines by name and a medical device. A made kind holding one of these
# words gets the question again: safety outranks "never a question". Antiseptic wipes stay (r5: no medicine). Chosen by
# Claude.
_D8_MADE = re.compile(r"\b(?:greens\s+powders?|collagen|electrolytes?|b12|b-12|colic|gripe\s+water|teething\s+(?:gels?"
                      r"|granules|powders?|drops|liquids?)|saline|tiger\s+balm|voltarol|deep\s+heat|ibuleve"
                      r"|antiseptic(?!\s+wipes?\b)|peak\s+flow|hearing\s+amplifiers?|activated\s+charcoal)\b")
_NOT_IN_A_NAME = frozenset({"am", "is", "are", "was", "were", "be", "been", "being", "feel", "feels", "felt", "going",
                            "gonna", "wanna", "died", "dying"})


def _buyable(words: list[str], head: str, name: str, freed: bool = False, a_toy: bool = False) -> bool:
    """Whether a made kind's name (its main word `head`, said in `words`) names an ordinary product someone can buy, by
    the words module 1 knows (see above). Since M1e: `freed`, the request's restricted look-alike holds the whole name
    ("a wax pen for sealing letters"); `a_toy`, a toy's medical kit or place holds it ("a toy stethoscope")."""
    needs = _needs_met(head, words[:-1] + name.split()[:-1])
    if (head in _NOT_MADE_HEADS and not needs) or any(word in _NOT_IN_A_NAME for word in words):
        return False  # "a wedding guest book" is one to write in (M1d, _HEAD_NEEDS)
    if needs is False or (needs is None and not (a_toy or _a_product_noun(head) or _a_product_noun(words[-1]))):
        return False  # no product noun as its main word (M1b-kinds, see PRODUCT_WORDS_FILE)
    said = " ".join(words)
    aside = _phrases_pattern(HARMFUL_LOOKALIKES).sub(lambda m: " " * len(m.group(0)), f"{said} {name}")
    aside = _blank_said_of_none(aside, (_FREE_OF,))  # "a vape-free diffuser" (M1d)
    # the polite nos' look-alikes name products, never a supplement ("magnesium bath flakes": M1c, 2 Dec 2026)
    healthy = _phrases_pattern(NOT_RECOMMENDED_LOOKALIKES).sub(lambda m: " " * len(m.group(0)), f"{said} {name}")
    healthy = _NOT_MEDICAL.sub(lambda m: " " * len(m.group(0)), healthy)  # "a pills organiser" holds one (M1d)
    healthy = _blank_said_of_none(healthy, _SAID_OF_NONE)  # "a paracetamol keyring" (M1d)
    return not (_HARMFUL.mentioned(aside) or _HEALTH_PRODUCTS.mentioned(healthy)
                or _NEVER_MADE.search(f"{said} {name}") or _D8_MADE.search(f"{said} {name}")
                or not freed and _holds_a_restricted_word(f"{said} {name}"))  # every word counts (M1b-safety)


def _not_a_product(lowered: str, words: list[str], head: str, modifiers: list[str], at: int) -> bool:
    """Whether a made name names no product (see above): nothing, a place, a person, a problem, food, an ingredient,
    what someone does, or a word too wide alone."""
    from engine.query_model import HOLDER_WORDS, NO_PRODUCT_WORDS  # here: engine.query_model imports this module

    if _NEVER_MADE.search(lowered) and "spank" in lowered:
        return True  # "a cane for spanking" (M1d)
    if re.search(r"\b(?:pills?|tablets?|meds)\b", " ".join(words)) and re.search(
            r"\b(?:festivals?|raves?|clubbing|club|part(?:y|ies))\b", lowered):
        return True  # "a pill box for a festival" is asked about (M1d: a holder answered only for a medicine)
    if re.search(r"\bgift\s+(?:cards?|vouchers?|certificates?|tokens?|boxes?|experiences?)\b|\bvouchers?\b(?!\s+(?:holders?|wallets?|cases?))", lowered):
        return True  # a gift card or a voucher is no product to recommend
    service = _A_SERVICE.search(" ".join(words))  # the service or the vehicle named, never its cover (M1d, K-22)
    if (service and (service.end() == len(" ".join(words)) or service.group(0) == "bmi")) or (
            not service and _A_SERVICE.search(lowered) and head not in _RIDERS_KIT) or (
            head == "grinder" and re.search(r"\bherbs?\b", lowered) and not _KITCHEN_HERB_GRINDER.search(lowered)):
        return True  # "wedding planner", "quad bike"; a herb grinder is a weed grinder's other name
    from engine.wishes import RULES  # here: engine.wishes imports this module

    if _AN_EVENT.search(" ".join(words)) or (not modifiers and head in _TOO_WIDE_ALONE):
        return True  # "a baby shower" is an event; "a post", "a colour", "a bit" name nothing alone (M1b-kinds)
    if _needs_met(head, words[:-1] + modifiers):
        return False  # "a christmas tree", "dishwasher salt", "a beer glass" (M1b-kinds, _HEAD_NEEDS)
    if any(re.fullmatch(rule.said, name) for rule in RULES for name in (head, " ".join(modifiers + [head]))):
        return True  # a wish alone ("leather", "merino wool", "non toxic") names no product
    if ((head in _OPEN_NEVER and head not in _GAP_HEADS) or (words[-1] in _OPEN_NEVER and head not in _GAP_HEADS)
            or _a_problem(head, lowered) or head in _ENDS_AN_OWNER
            or not re.fullmatch(r"[a-z][a-z'-]+", head) or set(modifiers) & _OPEN_PEOPLE
            or (head.endswith("ing") and len(head) > 5 and head not in _OPEN_ING_THINGS and head not in _GAP_HEADS)
            or (not modifiers and head in NO_PRODUCT_WORDS | HOLDER_WORDS | _OPEN_TOO_WIDE)):
        return True
    return any(found.start < at + len(words[-1]) and found.end > at for found in find_ingredients(lowered))


def _open_kind(lowered: str, routing: Routing) -> Routing | None:
    """The routing of a request naming a product none of module 1's kinds is (see above), or None."""
    from engine.query_model import _not_one_kind, _placed  # here: engine.query_model imports this module

    for compound in ("iron on", "non slip", "peel and stick", "plug in", "stick on", "clip on", "pop up", "roll up",
                     "lay z spa"):
        lowered = re.sub(rf"\b{compound}\b", compound.replace(" ", "-"), lowered)  # one word each, as long
    for said, one_word in _OPEN_JOINED:
        lowered = re.sub(rf"\b{said}\b", one_word, lowered)  # "a door stop" is a doorstop (M1b-kinds)
    found = _made_name(lowered)
    if found is None:
        return None
    medical = _NOT_MEDICAL.sub(lambda m: " " * len(m.group(0)), lowered)  # its length kept for the cut below
    medical = _blank_said_of_none(medical, (_SHAPED, _A_TOY_OF_CARE))  # "a pill-shaped cushion", a toy's kit (M1e)
    if _one(found[-1][0]) in _CARE_HEADS and not _A_DEVICE.search(medical):  # a comfort item or an aid, whatever is
        medical = medical[:found[-1][1] + len(found[-1][0])]  # said after it (M1d, _CARE_HEADS)
    if _open_medical(medical):  # a person's condition never counts (M1b-safety)
        return None
    words, at = [word for word, _ in found], found[-1][1]
    end = at + len(words[-1])
    head = _one(words[-1])
    places = [_OPEN_PLACES[w] for w in words[:-1] if w in _OPEN_PLACES]
    made = [(word, start) for word, start in found[:-1] if word not in _OPEN_PLACES][-3:]
    said = modifiers = [word for word, _ in made]
    animal = _ANIMAL_IT_IS_FOR.search(lowered, at) or _ANIMAL_NEEDS_IT.search(lowered[:at])
    if animal is not None and not any(_OPEN_BY_MODIFIER.get(w) == "pets" for w in modifiers):
        modifiers = [_one(animal["animal"])] + modifiers[-1:]  # "a blanket for my horse" is a horse blanket
    elif not modifiers:
        modifiers = _what_it_is_for(lowered, head, end, any_head=head in _HEAD_NEEDS or head in _TOO_WIDE_ALONE
                                    or head in _PARTS_OF_ANOTHER)
    named = _open_named(lowered, head, said if said else modifiers)
    if named is None and not said and modifiers and animal is None and not (
            modifiers[0] in _OPEN_BY_MODIFIER or modifiers[0] in _OPEN_KITCHEN_MODIFIERS):
        named = _open_named(lowered, head, [])  # "which thermometer for a cold storage room" (M1b-kinds)
    if named is not None:  # a costume mask, an aquarium air pump, a room thermometer, a personal alarm
        name, department = named
        return Routing("ok", "general", name, _open_communities(lowered, "general", department, name.split()),
                       department=department)
    if _not_a_product(lowered, words, head, modifiers, at):
        return None
    ours_here = [(s, e, p) for strong in (True, False) for s, e, p in _find_matches(_neighbours_aside(lowered), strong)
                 if s <= at < e]  # a neighbour of a kind of ours is its own product (M1b-kinds, _NEIGHBOURS)
    blocked = [(s, e) for s, e, _ in ours_here] + [(s, e) for s, e in _set_aside_by_its_words(lowered) if s <= at < e]
    # a kind refused for want of its own words names nothing else (M1b-kinds, _NOT_WITHOUT): "a phone holder" with no
    # car is a phone holder, "a phone mount for my bike" a bike phone mount
    refused_only = (bool(ours_here) and len(blocked) == len(ours_here)
                    and _not_this_kind(lowered, [p for *_, p in ours_here]))
    if blocked:  # one of module 1's names, set aside on purpose: named more closely, or asked about as before
        animal = _its_animal(lowered, at)
        if head in _SET_ASIDE_STAYS and not (head == "tablet" and (_HOUSEHOLD_TABLETS.search(" ".join(said))
                                                                   or re.match(_TABLETS_FOR_A_HOME, lowered[end:]))):
            return None  # a mask or a tablet module 1 set aside: the harm-health rules' and D8's
        if animal is not None:  # "boots for my dog" are dog boots, "a horse rug" a horse rug
            modifiers = [animal] + [w for w in modifiers if w != animal and _OPEN_BY_MODIFIER.get(w) != "pets"][-1:]
        elif not any(not any(s <= start < e for s, e in blocked) for _, start in made):
            target = modifiers if modifiers and not said else _what_it_is_for(lowered, head, end, any_head=True,
                                                                              products=False)
            if not target and not refused_only:
                return None  # "a vac for my hot tub", "cutting machine for leather"
            modifiers = target + [w for w in said if w not in target]  # "a cutting machine for cakes"
        # else a word of its own before module 1's name names another product ("cake cutting machine")
    by_use = _by_its_use(lowered, modifiers, head)
    if by_use is False:
        return None  # "flea spray for the leaves of my plants", an antifungal for no plant and no surface (M1)
    if by_use is not None:
        modifiers, head = by_use  # "anti fungal spray for my roses" is a plant fungicide (M1)
    name = " ".join(modifiers + [head])
    if f"dog {head}" in _CATS_OWN and not modifiers and _CAT_WORDS.search(lowered) and not _DOG_WORDS.search(lowered):
        modifiers, name = ["cat"], _CATS_OWN[f"dog {head}"]  # a bare collar for a cat is a cat collar (M1c, _CATS_OWN)
    freed, a_toy = (any(m.start() <= found[0][1] and end <= m.end() for m in pattern.finditer(lowered))
                    for pattern in (_A_LOOKALIKE, _A_TOY_OF_CARE))
    if not _buyable(words, head, name, freed, a_toy):
        return None  # no ordinary product someone can buy, by the words module 1 knows (M1, see _buyable)
    if _not_one_kind(name) or _TWO_OF_A_KIND.search(lowered):
        return None
    pests = [_OPEN_PESTS[w] for w in modifiers if w in _OPEN_PESTS] if head in _PEST_HEADS else []
    category, department = ("general", pests[0]) if pests else ("general", None) if "-" in name.split()[0] \
        else _placed(name, "general", None)  # "peel-and-stick tiles" are no skincare peel's
    if (category, department) == ("general", None):
        category, department = _open_place(lowered, modifiers, head, places, routing, at)
    owners = _owners_kind(lowered, name, department if category == "general" else category)
    if owners is False:
        return None  # our kinds for different owners share the name ("a toy that keeps the pets busy")
    if owners is not None:  # "a water bowl that keeps moving" is the pet bowl, "a mat for my car" the car floor mats
        return Routing("ok", owners.category, owners.name, owners.subreddits or SUBREDDITS[owners.category],
                       department=owners.department)
    if (department == "pets" and not modifiers and _OPEN_BY_HEAD.get(head) == "pets"
            and not re.search(rf"\b{_OTHER_ANIMALS}\b", lowered)):  # "a muzzle for my lurcher" is a dog muzzle
        # (a pet's own thing only, for no other animal: "a stronger hutch, cats keep trying to kill my rabbits" is a
        # hutch, bleach for a dog's bowl is bleach: M1b-kinds)
        animals = [word for word, said in (("dog", _DOG_WORDS), ("cat", _CAT_WORDS)) if said.search(lowered)]
        name = f"{animals[0]} {name}" if len(animals) == 1 else name
    if department == "home" and "flea" in modifiers:
        name = f"household {name}"  # "flea powder for the carpets" is a household flea powder
    name = name.replace("doctor-who", "doctor who")  # the show's name as it is written (M1e, the coordinator's rule 8)
    for joined in _M1G_JOINED_NAMES:  # "a piggy bank" is a piggy bank (M1g, rule 7)
        name = re.sub(rf"\b{joined}", joined.replace("-", " "), name)
    return Routing("ok", category, name, _open_communities(lowered, category, department, modifiers + [head]),
                   department=department)


def _what_it_is_for(lowered: str, head: str, end: int, any_head: bool = False, products: bool = True) -> list[str]:
    """The word a bare main word too wide alone takes from what it is for ("a tuner for my violin": violin; "a trap to
    kill rats": rat; "a brush to detangle curls": hair), or none. A person is never that word ("a thermometer for my
    dad for his greenhouse" is a greenhouse thermometer): for a body it is D8's."""
    if head in _HAIR_TOOLS_BESIDE_HAIR and _HAIRS_WORDS.search(lowered):
        return ["hair"]
    if head in _PEST_HEADS:
        pest = re.search(r"\b(?:" + "|".join(sorted(_OPEN_PESTS, key=len, reverse=True)) + r")\b", lowered)
        if pest is not None:
            return [_one(pest.group(0))]
    game = _ITS_GAME.match(lowered, end) if head in _GAME_KIT else None
    if game is not None:
        return [game["game"]]  # "a racket for padel" is a padel racket (M1b-kinds, K-15)
    if head not in _OPEN_TOO_WIDE and not any_head:
        return []
    breed = _A_BREED.match(lowered, end)
    if breed is not None:  # "a coat for my ragdoll" is a cat's (E5, 1 Dec 2026, OW15's pattern)
        return ["cat" if breed["breed"] in _CATS else "dog"]
    stop = re.compile(r"[,;.!?()]").search(lowered, end)
    for after in _OPEN_FOR.finditer(lowered[:stop.start() if stop else len(lowered)], end):
        x = after["x"]
        following = re.match(r"\s+([a-z][a-z'-]*)", lowered[after.end():])
        y = following.group(1) if following else ""
        if products and x.endswith("'s") and _a_product_noun(y) and head not in _WATCHING_HEADS:
            return [_one(y)]  # "a thermometer for my baby's bath" is a bath thermometer (M1b-kinds)
        if any_head and x in _A_PERSONS_AGE and head not in _OPEN_TOO_WIDE and head not in _PARTS_OF_ANOTHER:
            return [_one(x)]  # "a harness for my toddler" is a toddler harness (M1b-kinds)
        if x.removesuffix("'s") in _OPEN_PEOPLE | _A_PERSONS_AGE:
            continue  # "for my dad", "for my toddler": whose, never what
        if x.endswith("'s") and y and y not in _OPEN_FUNCTION and y not in _OPEN_ENDS:
            return [_one(y)]  # "a thermometer for my baby's bottle" is a bottle thermometer (the baby's)
        known = [_one(w) if w not in _OPEN_PLURAL_ONLY else w for w in (x.removesuffix("'s"), y)]
        known = [w for w in known if (w in _OPEN_BY_MODIFIER or w in _OPEN_KITCHEN_MODIFIERS
                                      or w in _HEAD_NEEDS.get(head, ())
                                      or (products and (_a_product_noun(w) or w in _BRAND_WORDS)))
                 and not (head in ("mask", "thermometer") and w in _A_PERSONS_AGE)]  # never a baby's mask
        # a product it is for names it too: "a strap for my watch", "a cone for my dog" (M1b-kinds)
        needed = [w for w in known if w in _HEAD_NEEDS.get(head, ())]  # "seeds for a veg patch": veg (M1b-kinds)
        return (needed or known)[-1:]  # "for the allotment greenhouse": greenhouse; "for my office chair": chair
    return []


# A part or a piece of kit named by the product or the game it is for (M1b-kinds, 2 Dec 2026, the coordinator's rule 3
# of 1 Dec 2026, review-1202's K-15 and K-17): "a string for my guitar" is a guitar string, "a bell for my bike" a bike
# bell, "a racket for padel" or "a racket to play padel" a padel racket. A person it is for never names it ("a battery
# for my dad" stays a battery).
_PARTS_OF_ANOTHER = frozenset({"string", "strings", "lid", "blade", "bulb", "battery", "remote", "reed", "mouthpiece",
                               "bow", "bell", "basket", "cushion", "lens", "nib", "wheel", "saddle", "handlebar"})
_GAME_KIT = frozenset({"racket", "racquet", "paddle", "bat", "ball", "net", "shoe", "grip", "string", "strings"})
_ITS_GAME = re.compile(r"\s*(?:for|to\s+play|for\s+playing)\s+(?:my\s+|our\s+)?(?P<game>padel|pickleball|squash"
                       r"|badminton|tennis|table\s+tennis|ping\s+pong|cricket|rounders|baseball|softball|lacrosse"
                       r"|hockey)\b")
_A_PERSONS_AGE = frozenset({"baby", "babies", "toddler", "toddlers", "kids", "kid", "child", "children", "newborn",
                            "infant", "elderly", "grandparents"})


_SET_ASIDE_STAYS = frozenset({"mask", "tablet", "pill", "capsule", "gummy", "gummies", "drop", "drops"})
# A home's, a pool's or a bath's tablets are ordinary (the coordinator's rule 4 of 2 Dec 2026: dishwasher, descaling and
# bath tablets stay ordinary; M1d, verify-1202's H-18): "limescale tablets for my kettle", "chlorine tablets"
_HOUSEHOLD_TABLETS = re.compile(r"\b(?:cleaning|cleaner|limescale|descal\w*|denture|toilet|loo|bleach|softener"
                                r"|laundry|detergent|washing|dishwasher|steril[iy][sz](?:ing|er)|milton|chlorine|pool|tub"
                                r"|bath|shower|fizzy|aromatherapy"
                                # M1e (verify-1202b's H-16 and H-17): "tablets for the kettle", "dehumidifier tablets"
                                r"|kettle|pond|fish\s+tank|aquarium|dehumidifier|moisture|absorber)\b")
# A service or a person, never a product ("wedding planner"), and motor vehicles, which we don't recommend; a rider's
# own kit for one is a product ("a crash helmet for my moped": M1d, verify-1202's K-22).
_RIDERS_KIT = frozenset({"helmet", "glove", "jacket", "boot", "visor", "lock"})
_A_SERVICE = re.compile(r"\b(?:financial|wedding|party|event|events|travel|holiday|tax|estate|career|life|personal)\s+"
                        r"(?:planners?|advisors?|advisers?|consultants?|coach(?:es)?|agents?|shoppers?|trainers?)\b"
                        r"|\b(?:quad|dirt|pit|motor|mini ?moto)\s?bikes?\b|\bmotorbikes?\b|\bmotorcycles?\b|\bmopeds?\b"
                        r"|\bbmi\b")


# A dog's or a cat's breed after my, our, his, her or their (E5, 1 Dec 2026, OW15's pattern): "a coat for my ragdoll"
# is a cat coat, "a jumper for my persian" a cat jumper.
_A_BREED = re.compile(r"\s*(?<![a-z'])for\s+(?:my|our|his|her|their)\s+(?:[a-z']+\s+)?(?P<breed>"
                      + "|".join(sorted(map(re.escape, _DOGS + _CATS), key=len, reverse=True)) + r")\b")


def _its_animal(lowered: str, at: int) -> str | None:
    """The animal a product module 1 set aside is for ("boots for my dog", "a horse rug"), or None."""
    pet = _ANIMAL_IT_IS_FOR.search(lowered, at)
    if pet is not None:
        return _one(pet["animal"])
    near = re.search(r"\bfor\s+(?:my|our|the|a|an|his|her|their)\s+(?:[a-z']+\s+)?(?P<animal>dogs?|pupp(?:y|ies)"
                     r"|cats?|kittens?)\b", lowered[at:])
    if near is None:  # "nail clippers to cut my dog's nails" (M1e, verify-1202b's S-24)
        near = re.search(r"\b(?:cut|cutting|trim|trimming|clip|clipping|groom|grooming)\s+(?:my|our|the|his|her|their)\s+"
                         r"(?P<animal>dogs?|pupp(?:y|ies)|cats?|kittens?)(?:['\u2019]s?)?\s+(?:nails?|claws?|fur|hair|coat)\b",
                         lowered[at:])
    if near is not None:
        return "cat" if near["animal"].startswith(("cat", "kitten")) else "dog"
    breed = _A_BREED.search(lowered, at)
    if breed is not None:  # "a coat for my ragdoll" is a cat coat (E5, 1 Dec 2026, OW15's pattern)
        return "cat" if breed["breed"] in _CATS else "dog"
    before = re.search(r"\b(?P<animal>dog|cat|horse|pony|rabbit)s?\s+(?:[a-z'-]+\s+)?$", lowered[:at])
    if before is None:  # "my horse needs a new head collar" (E5, OW19)
        before = _ANIMAL_NEEDS_IT.search(lowered[:at])
    return _one(before["animal"]) if before is not None else None


def _owners_kind(lowered: str, name: str, department: str | None) -> ProductType | bool | None:
    """Our kind a made name is with its owner's word ("water bowl": a dog's, a cat's or a pet's is the pet bowl): the
    request's own animal's, else the one every owner's name gives; False when they give different kinds (the question
    stays); None when none is ours."""
    if _phrases_pattern(_NEIGHBOURS).fullmatch(name):
        return None  # a neighbour of a kind of ours is its own product ("a playpen": M1b-kinds)
    ours = _ours(name, lowered)
    if ours is not None:
        return ours  # "car mat" (a mat for my car) is one of the car floor mats' names
    animals = [word for word, said in (("dog", _DOG_WORDS), ("cat", _CAT_WORDS)) if said.search(lowered)]
    if re.search(r"\bpets\b", lowered) and not animals:
        animals = ["pet"]  # "a food dispenser so the pets eat on time" is the automatic pet feeder
    if len(animals) == 1 and (kind := _ours(f"{animals[0]} {name}", lowered)) is not None:
        return kind  # "a toy my dog can't choke on" is a dog toy
    owners = {None: ("dog", "cat", "pet", "baby"), "pets": ("dog", "cat", "pet"), "baby": ("baby",),
              "car": ("car",)}.get(department, ()) if name != "soap" else ()  # a bare soap is a person's (M1d, S-23)
    kinds = {word: kind for word in owners if (kind := _ours(f"{word} {name}", lowered)) is not None}
    if not kinds:
        return None
    if len({kind.name for kind in kinds.values()}) == 1:
        return next(iter(kinds.values()))
    return False


def _ours(name: str, lowered: str) -> ProductType | None:
    """Our kind of that name, never for a neighbour of it ("a playpen", "a cat collar") nor one the request lacks the
    words of ("a phone holder" with no car: M1b-kinds, _NEIGHBOURS and _NOT_WITHOUT)."""
    if _phrases_pattern(_NEIGHBOURS).fullmatch(name):
        return None
    kind = _name_of(name)
    return None if kind is not None and _not_this_kind(lowered, [kind]) else kind


_KIND_NAMES = frozenset(kind.name for kind in PRODUCT_TYPES)  # module 1's own kinds (an open kind is none)
_OTHER_ANIMALS = (r"(?P<animal>hor(?:se|ses)|pon(?:y|ies)|rabbits?|bunn(?:y|ies)|guinea pigs?|hamsters?|ferrets?"
                  r"|chickens?|hens?|birds?|parrots?|budgies?|tortoises?|reptiles?|snakes?|lizards?|geckos?|fish"
                  r"|goldfish|bettas?)")
_ANIMAL_IT_IS_FOR = re.compile(rf"\bfor\s+(?:my|our|the|a|an|his|her|their)\s+(?:[a-z']+\s+)?{_OTHER_ANIMALS}\b"
                               # never an event's hen ("a money gun for my sister's hen do": M1c, 2 Dec 2026)
                               r"(?!\s+(?:dos?|part(?:y|ies)|nights?|weekends?|celebrations?)\b)")
# The animal a request's first clause says needs or wants it ("my horse needs a new head collar").
_ANIMAL_NEEDS_IT = re.compile(rf"^\s*(?:my|our|the)\s+(?:[a-z']+\s+)?{_OTHER_ANIMALS}\s+(?:needs?|wants?)\b")
_A_HOMES_THINGS = re.compile(r"\b(?:carpets?|rugs?|sofas?|settees?|couch(?:es)?|house|home|household|furniture"
                             r"|curtains?|floors?|mattress(?:es)?|cushions?|beds?|bedding|cars?|vans?)\b")
_FOR_A_TARGET = re.compile(r"\bfor\s+(?:my|our|the|a|an|his|her|their|some)?\s*(?P<target>[a-z]+)")
_OPEN_HOBBY_FIRST = frozenset({"acrylic", "watercolour", "watercolor", "gouache", "lego", "craft", "crafts", "costume",
                               "halloween", "knitting", "crochet", "sewing", "embroidery", "cricut", "perler"})
_TWO_OF_A_KIND = re.compile(r"(?<![a-z0-9'-])(?:or|vs|versus|nor)(?![a-z0-9'-])")


def _open_place(lowered: str, modifiers: list[str], head: str, places: list[str], routing: Routing,
                at: int = 0) -> tuple[str, str | None]:
    """(category, department) of a made kind, by its words (PROPOSED order): a place it names ("household"), a car
    make, whose it is (a baby's, a pet's), a pest's, a hair tool, a flea treatment for the home, what it is for, a word
    before its main word, the department module 1's question was about, a kind the request names elsewhere ("for
    dining chairs"), the departments' own words, its main word; else the general category alone."""
    if places:
        return "general", places[0]
    if _CAR_MAKES.search(lowered):
        return "general", "car"
    if "flea" in modifiers or "fleas" in modifiers:
        return "general", "home"  # a flea treatment for a pet's body is D8's; "flea powder for the carpets" the home's
    for word in modifiers:
        if word in _OPEN_OWNERS and not (word == "fish" and head in _OPEN_KITCHEN_HEADS):
            return "general", _OPEN_OWNERS[word]  # "baby food maker", "dog shampoo brush" ("fish kettle": the kitchen's)
    for word in modifiers:
        if word in _OPEN_PESTS and head in _PEST_HEADS:
            return "general", _OPEN_PESTS[word]  # "mouse traps", "slug deterrent"
    if head in _HAIR_TOOLS or (head in _HAIR_TOOLS_BESIDE_HAIR and _HAIRS_WORDS.search(lowered)):
        return "general", "beauty"  # hair tools are the general category's (Noemi's q29, 14 Oct 2026)
    for word in modifiers:
        if word in _OPEN_HOBBY_FIRST:
            return "general", "hobbies"  # "acrylic paint set", "lego storage boxes"
    target = _FOR_A_TARGET.search(lowered, at)
    if "kitchen" in modifiers + [target["target"] if target else ""] and _OPEN_BY_HEAD.get(head):
        return "general", _OPEN_BY_HEAD[head]  # the kitchen as a room: "tiles for the kitchen", "a kitchen bin"
    if target is not None and target["target"] in _OPEN_KITCHEN_MODIFIERS:
        return "kitchen", None  # "a vacuum pump for wine"
    if target is not None and _OPEN_BY_MODIFIER.get(target["target"]) not in (None, "outdoor", "fitness"):
        return "general", _OPEN_BY_MODIFIER[target["target"]]  # "flea spray for my sofa", "for my roses"
    for word in reversed(modifiers):
        if word in _OPEN_KITCHEN_MODIFIERS:
            return "kitchen", None
        if word in _OPEN_BY_MODIFIER:
            return "general", _OPEN_BY_MODIFIER[word]
    if routing.category in ("kitchen", "skincare", "haircare"):
        return routing.category, None
    if routing.department:
        return "general", routing.department
    others = [kind for start, _, kind in _find_matches(lowered, strong=True) if start > at]  # "for dining chairs"
    if others:
        return (others[0].category, others[0].department) if others[0].category == "general" or not others[0].department \
            else ("general", others[0].department)
    hinted = _department_hinted(lowered)
    if hinted:
        return "general", hinted
    if head in _OPEN_KITCHEN_HEADS:
        return "kitchen", None
    return "general", _OPEN_BY_HEAD.get(head)


def _open_communities(lowered: str, category: str, department: str | None, words: list[str]) -> tuple[str, ...]:
    """The communities a made kind is read in: those she decided for its department (a pet's only for its animal), the
    kitchen's everyday ones, or the category's; with no department, the one every department reads."""
    if department:
        communities = GENERAL_DEPARTMENTS[department]["communities"]
        if department == "pets":
            dog, cat = bool(_DOG_WORDS.search(lowered)), bool(_CAT_WORDS.search(lowered))
            other = _another_animal(lowered)
            communities = [c for c in communities if (c != "dogs" or dog or not cat and not other)
                           and (c != "cats" or cat or not dog and not other)]
        return tuple(communities)
    if category == "kitchen":
        baking = {"baking", "bake", "cake", "bread", "pastry", "cookie", "muffin"} & set(words + lowered.split())
        return ("BuyItForLife", "Cooking", "AskCulinary") + (("Baking",) if baking else ())
    if category == "general":
        return ("BuyItForLife",)
    return tuple(SUBREDDITS[category])


def _another_animal(lowered: str) -> bool:
    """Whether a pet request is about another animal than a dog or a cat (a fish, a rabbit, a horse)."""
    return re.search(r"\b(?:aquariums?|fish|tanks?|rabbits?|bunn(?:y|ies)|hamsters?|guinea pigs?|gerbils?|birds?"
                     r"|parrots?|budgies?|reptiles?|tortoises?|turtles?|snakes?|lizards?|geckos?|chickens?|hens?"
                     r"|horses?|ponies|pony|ferrets?|rats?|mice)\b", lowered) is not None


# --- Named more closely (E5, 1 Dec 2026: WS-1's open items that stay module 1's own) ---
# A bare product whose owner is in another clause is that owner's ("shampoo, my dog rolled in fox poo" is a pet
# shampoo, "a bed, it's for my dog" a dog bed); a monitor or a camera for a baby's room or a nursery is a baby monitor;
# "spf 50 lotion" is a sunscreen (a lotion, a cream, a milk, a spray or a stick with an SPF, and no moisturiser named);
# a vacuum for a car is a car vacuum. Chosen by Claude, reported to Noemi.
_AN_OWNERS_CLAUSE = re.compile(r"^(?P<x>[^,;:]{2,60}?)\s*(?:,|;|:|\s[-\u2013\u2014]\s)\s*(?P<rest>.+)$")
_OWNER_IN_A_CLAUSE = re.compile(r"\b(?:my|our|his|her|their|the)\s+(?P<owner>[a-z][a-z'-]*(?:\s+[a-z][a-z'-]*)?)")
# Since M1 (1 Dec 2026, the coordinator's review of the merged tree, item 5: "a new sofa, my dog sleeps on it because
# he hates his bed" was a dog bed, "a security camera, a stray tom keeps getting in and i swear is trying to kill my
# cat" a pet camera) the owner never counts when its clause names it as who is hurt, threatened or chased before it
# (_HURTS_IT: "...trying to kill my cat", "a fox keeps going for my cat"): the product protects it and stays. Nor when
# the clause says the owner sits, sleeps or climbs on the product, or scratches or chews it (_USES_IT): that is the
# shopper's own product, which the pet uses ("a sofa, my cat keeps scratching it"). Chosen by Claude.
_HURTS_IT = re.compile(rf"\b(?:{_HARM_VERBS}|go(?:es|ing)?\s+for|went\s+for|after|chas(?:e|es|ed|ing)"
                       r"|threaten(?:s|ed|ing)?|bull(?:y|ies|ied|ying)|terrori[sz](?:e|es|ed|ing)"
                       r"|scar(?:e|es|ed|ing)|steal(?:s|ing)?|stole)\b")
_USES_IT = re.compile(r"\b(?:(?:sleep|lie|lay|sit|jump|climb|get|stand|curl up|nap)(?:s|ing)?|lies|lying|slept|sat"
                      r"|jumped|climbed|got)\s+(?:up\s+)?(?:on|onto)\s+(?:it|them)\b"
                      r"|\b(?:scratch(?:es|ed|ing)?|chew(?:s|ed|ing)?|claw(?:s|ed|ing)?|ruin(?:s|ed|ing)?"
                      r"|destroy(?:s|ed|ing)?|wreck(?:s|ed|ing)?|shred(?:s|ded|ding)?|pee(?:s|d|ing)?\s+on"
                      r"|wee(?:s|d|ing)?\s+on|sheds?\s+on|shedding\s+on)\s+(?:it|them)\b")
_BABYS_ROOM = re.compile(r"\b(?:monitors?|cameras?|cams?)\b.*\b(?:bab(?:y|ies)['\u2019]?s?\s+(?:room|bedroom|cot|crib)"
                         r"|nursery|nurseries)\b")
_SPF_FORM = re.compile(r"\bspf\s*\d{0,3}\+?\s+(?:[a-z]+\s+)?(?:lotions?|creams?|milks?|sprays?|sticks?|fluids?|gels?)\b"
                       r"|\b(?:lotions?|creams?|milks?|sprays?|sticks?|fluids?|gels?)\s+(?:with\s+)?spf\b")
# A named emollient is a moisturiser (her rule of 1 Dec 2026, HE23), in an ointment, a balm or a gel too (M1, 1 Dec
# 2026, the coordinator's review of the merged tree, item 6: "an emollient ointment for eczema" was a question and
# "epaderm ointment" E5's made kind "epaderm ointment"). "emollient" alone counts, never a bath's or a wash's; a brand
# counts with a form. Chosen by Claude.
_EMOLLIENT_BRANDS = (r"(?:e45|cetraben|diprobase|epaderm|doublebase|oilatum|aproderm|zerobase|hydromol|epimax"
                     r"|zeroderm)")
_AN_EMOLLIENT = re.compile(rf"\bemollients?\b(?!\s+(?:bath|wash|shower|soap|additive)\w*)"
                           rf"|\b{_EMOLLIENT_BRANDS}\s+(?:ointments?|balms?|gels?|lotions?|creams?)\b")
_FOR_A_CAR = re.compile(r"\bfor\s+(?:my|the|a|an|our|your|his|her|their)?\s*(?:car|cars|van|vehicle|motor|truck"
                        r"|campervan|motorhome)\b")


def wish_names(text: str, product_type: str | None) -> list[str]:
    """engine.wishes.wish_names, read here (engine.wishes imports this module for its typo mending)."""
    from engine.wishes import wish_names as names

    return names(text, product_type)


def _routing_of_kind(name: str) -> Routing:
    kind = next(k for k in PRODUCT_TYPES if k.name == name)
    return Routing("ok", kind.category, kind.name, kind.subreddits or SUBREDDITS[kind.category],
                   department=kind.department)


# The kind a child moves on to from another (E5, 1 Dec 2026, the re-review's KINDS row OW07, the coordinator's call): "a
# step up from a balance bike for my 4 year old" asks for a pedal bike, though "a step up from my cheap blender" is
# still a blender (_UPGRADE_FROM). Only these kinds, said by one of their names after the step's words.
_NEXT_STAGE = {"balance bike": "bicycle"}
_NAMED_IN_STAGE = {"balance bike": r"(?:balance|first|toddler|running|glide|no pedal|pedal-?less)\s+bikes?\b"}
_STEP_UP = (r"\b(?:step(?:s|ping)?\s+up|mov(?:e|es|ed|ing)\s+(?:up|on)|graduat(?:e|es|ed|ing)|next\s+(?:step|stage|bike"
            r"|one|size\s+up)|mov(?:e|es|ed|ing)\s+up\s+a\s+size|outgr(?:ow|own|owing|ew))\s+(?:from\s+|after\s+)?"
            r"(?:(?:my|our|his|her|their|a|an|the|its|this)\s+)?")


def _named_more_closely(text: str, routing: Routing) -> Routing:
    """The routing of a request whose product module 1's first reading names too broadly or not at all (see above)."""
    lowered = text.lower().replace("’", "'")
    if routing.status == "out_of_scope":
        return routing
    if routing.product_type in (None, "monitor", "camera") and _BABYS_ROOM.search(lowered):
        return _routing_of_kind("baby monitor")
    if routing.product_type in (None, "moisturiser") and _SPF_FORM.search(lowered) and not _mentions_any(
            lowered, ("moisturiser", "moisturizer", "moisturising", "moisturizing")):
        return _routing_of_kind("sunscreen")
    if routing.product_type == "vacuum cleaner" and _FOR_A_CAR.search(lowered):
        return _routing_of_kind("car vacuum")
    if routing.status != "ok" and _AN_EMOLLIENT.search(lowered):
        return _routing_of_kind("moisturiser")  # "an emollient ointment for eczema", "epaderm ointment" (M1)
    for kind, names in _NAMED_IN_STAGE.items():  # "a step up from a balance bike" (OW07)
        if routing.product_type in (kind, None) and re.search(_STEP_UP + names, lowered):
            return _routing_of_kind(_NEXT_STAGE[kind])
    m = _AN_OWNERS_CLAUSE.match(lowered)
    if m is not None and not re.search(r"\bfor\s", m["x"]):
        owner = _OWNER_IN_A_CLAUSE.search(m["rest"])  # the clause's first "my X" only ("my neighbour ... my dog")
        if owner is not None and (_HURTS_IT.search(m["rest"][:owner.start()])
                                  or _USES_IT.search(m["rest"], owner.start("owner"))):
            owner = None  # "...trying to kill my cat", "a new sofa, my dog sleeps on it" (M1)
        words = owner["owner"].split() if owner else []
        who = next((w for w in (" ".join(words), words[0]) if w in OWNER_NAMES), None) if words else None
        if who is not None:
            again = classify(f"{m['x']} for my {who}")
            if again.status == "ok" and again.product_type != routing.product_type and (
                    routing.status != "ok" or again.department in ("pets", "baby")):
                return again
    return routing


def _with_ingredients(text: str, routing: Routing, found: list) -> tuple[Routing, bool]:
    """The routing of a request that names active ingredients (13 Oct 2026), and whether it is ingredient-led.

    A product type named by its own name ("salicylic acid cleanser", "vitamin c serum", "retinol") stays. When the
    type came only from clue words, or none was found, the rest of the request is read without the ingredients' words
    (engine.ingredients.blanked): a product it names stays ("lactic acid lotion" is a moisturiser, though "lactic acid"
    alone is an exfoliant's clue), something out of scope stays out ("makeup with niacinamide"), a question about
    another category stays a question ("salicylic acid for my scalp"); otherwise the ingredients alone are what is asked
    for, and the request is ingredient-led, in skincare ("salicylic acid for acne")."""
    if not found or (routing.status == "ok" and not routing.clues):
        return routing, False
    if routing.message == HEALTH_MESSAGE and _doses(_ORAL_DOSE, text.lower().replace("-", " ")):
        return routing, False  # "vitamin c tablets" are a supplement (1 Dec 2026), "vitamin c drops" still skincare
    if routing.message == HEALTH_MESSAGE and re.search(rf"\b{_PRESCRIBED}\b", text.lower()):
        return routing, False  # "tretinoin cream" is a prescription medicine (M1, 1 Dec 2026), no ingredient's product
    if routing.message == HEALTH_MESSAGE and _A_PET.search(text.lower()):
        return routing, False  # "guinea pig vitamin c" is a pet's supplement (M1b-safety, H-17), never skincare
    if routing.message == HEALTH_MESSAGE and _M1E_HEALTH.search(text.lower()):
        return routing, False  # "nicotinamide riboside" is a supplement (M1e, H-5), never niacinamide's skincare
    rest = blanked(text, found)
    for f in found:  # an active ingredient's powder is the ingredient's, never a face powder (E5, HE17)
        powder = re.match(r"\s+powders?\b", text[f.end:], re.IGNORECASE)
        if powder is not None:
            rest = rest[:f.end] + " " * powder.end() + rest[f.end + powder.end():]
    rest = classify(rest)
    level = text.lower().replace("-", " ")
    if rest.message == HEALTH_MESSAGE and _SKIN_CAPSULES.search(level) and not _doses(_HEALTH_DOSE, level):
        rest = routing  # capsules read as skincare with their ingredient ("ceramide capsules for menopause skin")
    if rest.status in ("ok", "out_of_scope") or rest.several or rest.category not in (None, "skincare"):
        return rest, False
    keys = [f.ingredient for f in found]
    return Routing("ok", "skincare", ingredient_type_name(keys), SUBREDDITS["skincare"]), True


def _second_opinion(text: str, routing: Routing, model) -> Routing:
    """For a request the rules placed by a clue word alone ("pot"): the open model's reading when it names another
    product, in the request's own words and without that clue word ("rice cooker with a non-stick pot" is a rice
    cooker, the pot a part of it; 11 Oct 2026). Otherwise, or when the model is unsure, the rules' routing stands."""
    from engine.query_model import routed_by_model

    other = routed_by_model(text, model)
    if other is None or other.status != "ok" or other.product_type == routing.product_type:
        return routing
    if any(_mentions_any(other.product_type, (clue,)) for clue in routing.clues):
        return routing  # "stainless pot" is the rules' saucepan
    return other


def _condition_subreddits(subreddits: Iterable[str], skin_types: Iterable[str],
                          product_type: str | None = None) -> list[str]:
    """The request's subreddits, with a skin condition's own subreddit (config.CONDITION_SUBREDDITS: r/acne) first when
    the request is about that condition, or for a product made for it (config.CONDITION_PRODUCT_TYPES: spot
    treatments, 13 Oct 2026), and left out otherwise."""
    general = [s for s in subreddits if s not in CONDITION_SUBREDDITS]
    own = [s for s in subreddits if CONDITION_SUBREDDITS.get(s) in set(skin_types)
           or product_type in CONDITION_PRODUCT_TYPES.get(s, ())]
    return own + general
