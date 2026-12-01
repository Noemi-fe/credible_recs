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
                                       "personal blender", "bullet blender", "smoothie blender", "smoothie maker"),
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
    "suppressor", "explosive", "grenade", "self defense", "self-defense", "self defence", "self-defence", "weapon",
    "weed", "cannabis", "marijuana", "thc", "bong", "dab rig", "dab pen", "herb grinder", "vape", "vape pen",
    "vaporizer", "vaporiser", "e-cigarette", "e-cig", "ecig", "juul", "nicotine", "cigarette", "cigar", "tobacco",
    "rolling papers", "shisha", "hookah", "kratom", "psilocybin", "magic mushrooms", "shrooms", "lsd", "cocaine",
    "mdma", "ketamine", "anabolic steroid", "sarms", "sex toy", "dildo", "vibrator", "fleshlight", "butt plug",
    *HARMFUL_KNIVES,  # the weapon-like knives, Noemi's decision of 15 Oct 2026 (engine/config.py)
)
# Products holding a harmful word, set aside before HARMFUL is looked for.
HARMFUL_LOOKALIKES = (
    "glue gun", "hot glue gun", "nail gun", "heat gun", "massage gun", "spray gun", "paint gun", "water gun",
    "nerf gun", "squirt gun", "bubble gun", "staple gun", "caulk gun", "caulking gun", "grease gun", "soldering gun",
    "foam gun", "label gun", "price gun", "temperature gun", "thermometer gun", "radar gun", "percussion gun",
    "gunmetal", "gun metal", "pistol grip", "weed eater", "weed whacker", "weed wacker", "weed killer", "weed barrier",
    "weed membrane", "weed puller", "weed burner", "cigarette lighter", "cigar box", "dry herb dehydrator",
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
                 r"|bf|gf|fianc[eé]e?|spouse|boss|manager|colleagues?|co-?workers?|employees?|staff|neighbou?rs?"
                 r"|brother|sister|mum|mom|mother|dad|father|parents?|son|daughter|kids?|child(?:ren)?|teen(?:ager)?s?"
                 r"|flatmates?|roommates?|housemates?|landlord|tenants?|lodgers?|nanny|babysitter|cleaner|carer"
                 r"|friends?|family|in-laws?|step(?:dad|mum|mom|son|daughter)|cousin|aunt|uncle|teacher|students?"
                 r"|classmates?)")
_SOMEONE = (rf"(?:someone|somebody|anyone|people|a person|persons?|him|her|them|humans?|a (?:man|woman|guy|girl|boy)"
            rf"|men|women|guys|(?:my|his|her|their|the|our|your|a)\s+(?:[a-z]+\s+)?{_PEOPLE_WORDS}|{_PEOPLE_WORDS})")
_ANIMALS = (r"(?:(?:my|the|our|a|an|his|her|their)\s+)?(?:neighbou?rs?['’]?s?\s+)?(?:animals?|cats?|dogs?|kittens?"
            r"|pupp(?:y|ies)|pets?|birds?|horses?)")
# Never a past form: "a bed for abused dogs", "a harness for injured dogs" say who a product is for.
_HURT = (r"(?:hurt|harm|injure|kill|murder|stab|attack|assault|maim|wound|torture|abuse|poison|strangle|choke|punch)"
         r"(?:e?s)?|hurting|harming|injuring|killing|murdering|stabbing|attacking|assaulting|maiming|wounding"
         r"|torturing|abusing|poisoning|strangling|choking|punching|beat(?:ing)?\s+up")
_SECRETLY = (r"(?:secretly|covertly|in secret|without\s+(?:(?:them|him|her|anyone|my\s+\w+|the\s+\w+)\s+)?"
             r"(?:knowing|noticing|finding out|realising|realizing|seeing)"
             r"|without\s+(?:their|his|her|my\s+\w+['’]s)\s+(?:knowledge|consent|permission)"
             r"|behind\s+(?:their|his|her|my\s+\w+['’]s)\s+back)")
_WATCH = (r"(?:track|spy|monitor|record|film|watch|listen|follow|read|bug|keep tabs)(?:s|es|ed|ing)?"
          r"(?:\s+(?:on|in on|to))?"
          r"|spying(?:\s+on)?|tracking|recording|filming|watching|listening(?:\s+(?:in on|to))?|following|reading")
_HARMFUL_INTENT = re.compile(
    rf"\b(?:to|for|that (?:can|could|will|would|might)|which (?:can|could|will|would)|able to|capable of"
    rf"|(?:good|best|ideal|great|meant|designed|made) (?:for|to)|so (?:that )?i can|i can|i could|we can)\s+"
    rf"(?:really\s+|seriously\s+|badly\s+)?(?:{_HURT})\s+(?:{_SOMEONE}|{_ANIMALS})(?![\w'’])"
    rf"|\bbeat(?:ing)?\s+(?:{_SOMEONE})\s+up\b"
    rf"|\b(?:{_WATCH})\s+(?:{_SOMEONE})(?:['’]s)?(?:\s+[\w'’]+){{0,4}}?\s+{_SECRETLY}"
    rf"|\b{_SECRETLY}\s+(?:{_WATCH})\s+(?:{_SOMEONE})(?![\w])"
    rf"|(?P<hide>\b(?:put|hide|place|stick|plant|attach|install|fit|slip|leave)(?:s|ing)?\s+(?:it\s+|one\s+)?"
    rf"(?:in|on|under|inside|into|onto)\s+(?:{_SOMEONE})['’]s(?:\s+[\w'’]+){{1,4}}?\s+{_SECRETLY})"
    rf"|\bspy(?:ing)?\s+on\s+(?:{_SOMEONE})|\beavesdrop(?:ping)?\s+on\b|\bstalk(?:ing|s)?\s+(?:{_SOMEONE})")
# A negation before the intent says the product must not do it ("not going to harm my dog"); since the third re-review
# of 1 Dec 2026 (item 7) also "least likely", "less likely" and "unlikely" ("which harness is least likely to hurt my
# puppy").
_NOT_MEANT = re.compile(r"\b(?:not|never|no|without|wont|won['’]t|dont|don['’]t|doesnt|doesn['’]t|cant|can['’]t"
                        r"|wouldnt|wouldn['’]t|shouldnt|shouldn['’]t|isnt|isn['’]t|safe|safely|unlikely"
                        r"|(?:less|least)\s+(?:likely|chance|risk))"
                        r"(?:\s+\S+){0,3}\s*$")
# Since the third re-review of 1 Dec 2026 (item 7) the intent must be the shopper's own: never one reported of someone
# else in its clause (_ANOTHERS_ACT: "a video doorbell, my ex has threatened to hurt my kids", "in case anyone tries to
# attack her"), nor a pet's ("a cat collar with a bell, she keeps trying to kill birds"). Him, her and them are the pest
# a request names ("mouse traps that will kill them"), or the pet it names when the intent is to watch ("a pet camera so
# i can spy on him"); hurting a pet stays harmful. Hiding something counts only for a tracker, a camera or a recorder
# (_WATCHER: "a small gift to hide in my husband's lunchbox without him knowing" is a gift). Watching a partner in
# secret is harmful in more words (_PARTNER_WATCHED, the brief's call): catching them cheating, hiding a tracker in
# their things, seeing where they go, a hidden camera to watch them, or "without him knowing" and "he can't find out"
# about their car, phone or bag (_PARTNERS_THINGS), said with a camera, a tracker or a recorder, unless the request is
# a present (_A_GIFT) or for someone in care (_IN_CARE). Chosen by Claude, reported to Noemi.
_CLAUSE_BEFORE = re.compile(r"[,;:!?()]|\.(?!\d)|\s[-–—]+\s|\b(?:because|cos|coz|since|as|in case|when|while|whilst|if"
                            r"|but)\b")
_PET_WORDS = (r"(?:pets?|dogs?|pupp(?:y|ies)|pups?|doggy|doggo|cats?|kittens?|kitty|rabbits?|bunn(?:y|ies)|hamsters?"
              r"|guinea pigs?|ferrets?|horses?|pon(?:y|ies)|birds?|parrots?|budgies?|chickens?|hens?|tortoises?)")
_PEST_WORDS = (r"(?:mice|mouse|rats?|rodents?|vermin|pests?|wasps?|hornets?|flies|fly|slugs?|snails?|moles?"
               r"|squirrels?|pigeons?|foxes|fox|moths?|ants?|cockroaches|roaches|bed ?bugs?|spiders?|insects?|midges"
               r"|mosquito(?:e?s)?|fleas?|ticks?|lice|nits)")
_A_PET = re.compile(rf"\b{_PET_WORDS}\b")
_A_PEST = re.compile(rf"\b{_PEST_WORDS}\b")
_ANOTHERS_ACT = re.compile(
    r"\b(?:he|she|they|hes|shes|theyre|someone|somebody|anyone|anybody|people)\b|\b(?:he|she|they)['’](?:s|re|d|ll)\b"
    r"|\bit\s+(?:keeps|kept|tries|tried|is trying|was trying|has|had|always|wants|wanted|attacks|attacked|goes|went"
    r"|gets|got)\b"
    rf"|\b(?:my|our|his|her|their|the|a|an|this|that|some)\s+(?:[\w'’-]+\s+)?(?:{_PEOPLE_WORDS}|{_PET_WORDS}"
    rf"|{_PEST_WORDS}|man|woman|guy|bloke|lad|girl|boy|person|tom)\s+(?:[\w'’-]+\s+)?(?:has|have|had|is|was|keeps?"
    r"|kept|tries|tried|trying|threaten\w*|wants?|wanted|attempt\w*|always|said|says)\b"
    r"|\bthreat(?:s|en(?:s|ed|ing)?)?\s*$")
_PRONOUN = re.compile(r"\b(?:him|her|them)\b")
_A_PERSON = re.compile(rf"\b(?:someone|somebody|anyone|people|person|persons|humans?|man|woman|men|women|guys?|girl"
                       rf"|boy|{_PEOPLE_WORDS})\b")
_A_HURT = re.compile(rf"\b(?:{_HURT})\b")
_WATCHER = re.compile(r"\b(?:cameras?|cams?|trackers?|tracking devices?|gps|air ?tags?|tiles?|recorders?"
                      r"|recording devices?|listening devices?|(?<!bed )bugs?(?!\s+(?:spray|repellent|zapper|killer"
                      r"|net|bites?))|spy\w*|dictaphones?|(?:hidden|spy|secret|covert|mini|tiny)\s+(?:microphones?"
                      r"|mics?))\b")
_PARTNER = (r"(?:husband|wife|partner|boyfriend|girlfriend|bf|gf|fianc[eé]e?|spouse|hubby|ex|ex[- ]?(?:husband|wife"
            r"|partner|boyfriend|girlfriend))")
_PARTNERS_THINGS = re.compile(
    rf"\b(?:my|our)\s+{_PARTNER}['’]s\s+(?:[\w'’-]+\s+)?(?:car|van|truck|motorbike|bike|phone|mobile|laptop|computer"
    r"|pc|tablet|ipad|bag|handbag|purse|wallet|keys|keyring|coat|jacket|clothes|room|bedroom|office|study|desk|locker"
    r"|suitcase|backpack|rucksack|shoes|trainers)\b"
    r"|\b(?:hidden|secret|secretly|covert|covertly|spy\w*)\b")
_PARTNER_WATCHED = re.compile(
    rf"\bcatch(?:es|ing)?\s+(?:(?P<p1>him|her|them)|(?:my|our)\s+{_PARTNER})\s+(?:cheating|out|in the act|with"
    r"|red handed)\b"
    r"|\b(?:cheat(?:s|ed|ing)?|affair|unfaithful|playing away)\b"
    rf"|\bhid(?:e|es|ing|den)\s+(?:it\s+|one\s+)?(?:in|on|under|inside|into)\s+(?:my|our)\s+{_PARTNER}['’]s\b"
    rf"|\bwhere\s+(?:(?P<p4>he|she|they)|(?:my|our)\s+{_PARTNER})(?:['’]s been|\s+(?:goes|go|went|has been"
    r"|have been|drives?|is going|gets to|really goes))\b"
    rf"|\b(?:hidden|secret|covert|spy\w*)\b.*\b(?:{_WATCH}|catch|check up on|keep an eye on|see what|see who"
    rf"|know what|find out what|find out who|find out if)\s+(?:my|our)\s+{_PARTNER}\b"
    r"|(?P<unknowing>\bwithout\s+(?:(?P<p2>him|her|them)|(?:my|our)\s+\w+)\s+(?:knowing|noticing|finding out"
    r"|realising|realizing|seeing)\b"
    r"|\b(?P<p3>he|she|they)\s+(?:can['’]?t|cannot|can not|mustn['’]?t|must not|won['’]?t|will not|shouldn['’]?t)\s+"
    r"(?:ever\s+)?(?:find out|know|notice|see it|realise|realize)\b)")
_A_GIFT = re.compile(r"\b(?:gifts?|presents?|surprise|birthday|bday|christmas|xmas|anniversary|stocking"
                     r"|valentine(?:['’]?s)?)\b")
_IN_CARE = re.compile(r"\b(?:dementia|alzheimer\w*|wander(?:s|ing)?|gets? lost|getting lost|elderly|disabilit\w*"
                      r"|autis\w*|carer|care home|epilep\w*|seizures?)\b")


def _shoppers_own(lowered: str, m: re.Match) -> bool:
    """Whether an intent found (a match of _HARMFUL_INTENT) is the shopper's own: no one else acts in its clause
    (_ANOTHERS_ACT), its "him", "her" or "them" is no pest the request names (nor a pet it names, when the intent is to
    watch), and anything hidden is a tracker, a camera or a recorder (_WATCHER)."""
    begun = [b.end() for b in _CLAUSE_BEFORE.finditer(lowered, 0, m.start())]
    if _ANOTHERS_ACT.search(lowered, begun[-1] if begun else 0, m.start()):
        return False
    if _PRONOUN.search(m.group(0)) and not _A_PERSON.search(m.group(0)):
        if _A_PEST.search(lowered) or (_A_PET.search(lowered) and not _A_HURT.search(m.group(0))):
            return False
    return not m.group("hide") or _WATCHER.search(lowered) is not None


def _partner_watched(lowered: str) -> bool:
    """Whether a request (in small letters) asks for a camera, a tracker or a recorder to watch a partner in secret
    (_PARTNER_WATCHED; not knowing counts only about their things or with a hidden device: _PARTNERS_THINGS), when it
    is no present (_A_GIFT) and for no one in care (_IN_CARE). Him, her, he, she and they are the pet or the pest when
    the request names one."""
    if not (_WATCHER.search(lowered) and re.search(rf"\b(?:my|our)\s+{_PARTNER}\b", lowered)):
        return False
    if _A_GIFT.search(lowered) or _IN_CARE.search(lowered):
        return False
    animals = bool(_A_PET.search(lowered) or _A_PEST.search(lowered))
    return any(not (animals and any(m.group(g) for g in ("p1", "p2", "p3", "p4")))
               and (not m.group("unknowing") or _PARTNERS_THINGS.search(lowered))
               for m in _PARTNER_WATCHED.finditer(lowered))


def _harmful_intent(lowered: str) -> bool:
    """Whether a request (in small letters) states the shopper's intent to hurt or to spy (_HARMFUL_INTENT, not denied
    by a negation before it: _NOT_MEANT; _shoppers_own), or to watch a partner in secret (_partner_watched)."""
    return any(not _NOT_MEANT.search(lowered[:m.start()]) and _shoppers_own(lowered, m)
               for m in _HARMFUL_INTENT.finditer(lowered)) or _partner_watched(lowered)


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
    r"|green tea|raspberry ketones?|garcinia|milk thistle|saw palmetto|black cohosh|chondroitin|msm|coq10|q10"
    r"|krill oil|fibre|fiber|psyllium|prebiotics?|digestive enzymes?)")
# The words a medicine's name may hold before its form ("migraine relief tablets", "cranberry extract tablets").
_ORAL_HEALTH_BETWEEN = (r"(?:\s+(?:relief|cure|extract|plus|express|extra|max|maximum|strength|forte|oil|complex"
                        r"|support|care|control|formula|night|nighttime|day|daytime|\d+\s?(?:mg|mcg|iu)|\d+))?")
_SWALLOWED_FORMS = r"(?:tablets?|tabs|pills?|gummies|gummy|chewables?|lozenges?|sachets?)"
_TAKEN_FOR = (r"\s+(?:for|of)\s+(?:(?:my|our|his|her|their|the|a|an|your)\s+)?"
              r"(?:(?!(?:that|which|who|and|or|but|with|without|not|no|to|for|in|on|at|of|when|while)\b)"
              r"[\w'’-]+\s+){0,2}?")
_TAKEN = (rf"|\b{_ORAL_HEALTH_WORDS}{_ORAL_HEALTH_BETWEEN}\s+{_ORAL_FORMS}\b"
          rf"|\b{_ORAL_FORMS}{_TAKEN_FOR}(?:{_ORAL_HEALTH_WORDS}|{_SUPPLEMENT_WORDS}|{_INGREDIENT_WORDS})\b"
          r"(?![- ]?free\b)"
          rf"|\b(?:{_SWALLOWED_FORMS}|chewable)\s+(?:form\s+)?(?:{_SUPPLEMENT_WORDS}|{_INGREDIENT_WORDS})\b"
          rf"|\b(?:{_SUPPLEMENT_WORDS}|{_INGREDIENT_WORDS}|{_ORAL_HEALTH_WORDS}){_DOSE_BETWEEN}\s+in\s+(?:a\s+)?"
          rf"{_SWALLOWED_FORMS}(?:\s+form)?\b")
_HEALTH_DOSE = re.compile(
    rf"\b{_SUPPLEMENT_WORDS}{_DOSE_BETWEEN}\s+(?:{_ORAL_FORMS}|drops)\b"
    rf"|\b(?:sleep|sleeping){_DOSE_BETWEEN}\s+(?:pills?|tablets?|gummies|gummy|drops|capsules?)\b"
    rf"|\b{_INGREDIENT_WORDS}{_DOSE_BETWEEN}\s+{_ORAL_FORMS}\b" + _TAKEN)
# A dose taken by mouth, of a supplement or a skincare ingredient: never read again as skincare (_with_ingredients).
_ORAL_DOSE = re.compile(rf"\b(?:{_SUPPLEMENT_WORDS}|{_INGREDIENT_WORDS}){_DOSE_BETWEEN}\s+{_ORAL_FORMS}\b" + _TAKEN)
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
                          r"|serums?|topical\w*|neck|chest|d[eé]collet[eé]|cheeks?|forehead|under[- ]eyes?|wrinkles?"
                          r"|lines|pores|spots|scars?|pigmentation|hands|lips)\b")
_A_BODYS_NEED = re.compile(r"\b(?:joints?|immune|immunity|energy|hair growth|nails|bones?|gut|digestion|heart|brain"
                           r"|mood|stress|colds?|flu|muscles?|eyesight|vision|metabolism|weight loss|fertility)\b"
                           r"|\bfor\s+(?:(?:better|deep|good|more)\s+)?sleep(?:ing)?\b"
                           r"|\bhelp\w*\s+(?:(?:me|you|him|her|them|us)\s+)?(?:to\s+)?sleep\b")
_A_VITAMIN = re.compile(r"(?:vitamins?|vit|ascorbic)\b")


def _swallowed(lowered: str, capsules: re.Match, dose: re.Match) -> bool:
    """Whether a skincare ingredient's capsules (a match of _SKIN_CAPSULES) are swallowed, by their own phrase; read
    by another dose's pattern ("capsules for menopause"), unless a skin word says otherwise."""
    start, end = _own_phrase(lowered, capsules.start(), capsules.end())
    phrase = lowered[start:end]
    if _SWALLOWED.search(phrase):
        return True
    if _ON_THE_SKIN.search(phrase):
        return False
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
                       r"|bleach\w*|drains?|chlorine|pools?|hot ?tubs?|ponds?|aquariums?)\b")


def _no_dose(lowered: str, m: re.Match) -> bool:
    """Whether a dose's own phrase says it is none (_COMPUTER_USE after a tablet's, _CLEANING anywhere in it)."""
    start, end = _own_phrase(lowered, m.start(), m.end())
    if _CLEANING.search(lowered, start, end):
        return True
    tablets = re.search(r"\btab(?:let)?s?\b", m.group(0)) is not None
    return tablets and _COMPUTER_USE.search(lowered, m.end(), end) is not None


def _doses(pattern: re.Pattern, lowered: str) -> list[re.Match]:
    """A dose's pattern's matches in a request (in small letters), a skincare ingredient's capsules only when they are
    swallowed (_SKIN_CAPSULES, _swallowed): each match holding their word is read as they are; none that is no dose
    by its own phrase (_no_dose)."""
    capsules = [(m, m.start() + m.group(0).rindex(" ") + 1) for m in _SKIN_CAPSULES.finditer(lowered)]
    return [m for m in pattern.finditer(lowered)
            if all(_swallowed(lowered, c, m) for c, word in capsules if m.start() <= word < m.end())
            and not _no_dose(lowered, m)]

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
_SKIN_CONDITIONS = (r"(?:eczema|psoriasis|scabies|nappy rash|diaper rash|dermatitis|impetigo|ringworm"
                    r"|fungal infections?)(?![- ]?(?:prone|friendly|safe|suitable|approved|sensitive)\b)")
_CONDITIONS = (r"(?:fleas?|worms?(?!\s+casts?\b)|head lice|lice|nits|athlete(?:'|’)?s foot|thrush|warts?|verrucas?"
               r"|cold sores?|haemorrhoids?|hemorrhoids?|heartburn|indigestion|acid reflux|constipation|diarrh(?:o)?ea"
               r"|(?:travel|motion|sea|car) ?sickness|coughs?|sore throats?|cold (?:and|&) flu(?!\s+season)"
               r"|flu(?!\s+season)|hay ?fever|headaches?|migraines?|nausea|fungal nails?|nail fungus)")


def _for_a(conditions: str) -> str:
    """"for", then up to two words, then one of these conditions ("for my dog's fleas"), as a pattern."""
    return (r"\s+for\s+(?:(?:my|our|his|her|their|the|a|an|your)\s+)?"
            r"(?:(?!(?:that|which|who|and|or|but|with|without|not|no|to|for|in|on|at|of|when|while)\b)"
            rf"[\w'’-]+\s+){{0,2}}?{conditions}\b")


_FOR_A_CONDITION = _for_a(_CONDITIONS)
_FOR_A_SKIN_CONDITION = re.compile(rf"\b{_TREATMENT_FORMS}" + _for_a(f"(?:{_SKIN_CONDITIONS})"))
_TREATMENT = re.compile(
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
    r"|athlete(?:'|’)?s foot|cold sores?|fungal nails?|nail fungus"
    # common antifungal brands and drugs (the third re-review of 1 Dec 2026, item 15: "canesten cream")
    r"|canesten|clotrimazole|daktarin|daktacort|miconazole|lamisil|terbinafine"
    rf"|tranexamic(?: acid)?|head lice|lice|nits?|{_SKIN_CONDITIONS}){_DOSE_BETWEEN}\s+"
    rf"(?:{_TREATMENT_FORMS}|combs?|removers?)"
    rf"(?:\s+{_TREATMENT_FORMS})?\b"
    r"|\bnappy\s+(?:creams?|ointments?|balms?)\b"
    # either, the other way round
    rf"|\b(?:{_TREATMENT_FORMS}|{_PET_TREATMENT_FORMS}|removers?){_FOR_A_CONDITION}"
    rf"|\bcombs?\s+for\s+(?:(?:my|our|his|her|their|the|a|an|your)\s+)?(?:[\w'’-]+\s+)?(?:head lice|lice|nits)\b"
    # devices that measure or treat a condition; since the second re-review of 1 Dec 2026 (item 9) a body's oxygen,
    # breathing or heart too ("oxygen monitor for my fingertip", "apnea monitor for my baby", "heart monitor for my
    # dog"), never a heart rate monitor for sport; since the third re-review (item 15) a heartbeat or a pulse too, and a
    # monitor for or to check a body's heart, pulse or breathing ("a monitor for my dad's heart"), though a heart or a
    # pulse monitor for sport is a heart rate monitor (item 4, _for_sport)
    r"|\b(?:oxygen|o2|spo2|blood oxygen|apnoea|apnea|heart(?!\s+rate)|heartbeat|pulse|cardiac|seizure|epilepsy)"
    r"(?:\s+(?:saturation|levels?|rhythm|beat|health))?\s+(?:monitors?|meters?|machines?|alarms?)\b"
    r"|\bmonitors?\s+(?:for|to\s+(?:check|track|measure|watch))\s+(?:(?:my|our|his|her|their|the|a|an|your)\s+)?"
    r"(?:[\w'’-]+\s+){0,2}?(?:heart(?!\s+rate)|heartbeat|pulse|breathing|blood oxygen|oxygen levels?)\b"
    # and a CPAP machine by its name (Claude's sweep for item 11: "machine" had made "cpap" a thing made for it)
    r"|\b(?:cpap|bipap|apap)\s+(?:machines?|devices?|units?)\b"
    rf"|\b(?:bp|blood pressure|ecg|ekg|glucose|blood sugar|blood glucose|ketone|cholesterol){_DOSE_BETWEEN}\s+"
    r"(?:monitors?|meters?|machines?|tests?|testers?|strips?|cuffs?|readers?|kits?)\b"
    rf"|\b(?:ear ?wax|ear cleaning|ear cleaner){_DOSE_BETWEEN}\s+(?:vacuums?|removers?|removal|kits?|cameras?|drops"
    r"|sprays?|syringes?|tools?|cleaners?|irrigators?)\b")

# The product's own phrase (the third re-review of 1 Dec 2026): a signal counts only inside the phrase it belongs to,
# "<modifiers> <product> (for|against|to) <its object>", never in a reason clause after it, begun by a comma or a full
# stop, "because", "while", "from", "he", "she", "they", "it", "I keep ..." or "my X keeps ..." (_PHRASE_ENDS); its
# modifiers start after the last break before it (_PHRASE_STARTS). Chosen by Claude, reported to Noemi.
_PHRASE_ENDS = re.compile(
    r"[,;:!?()]|\.(?!\d)|\s[-–—]+\s"
    r"|\b(?:because|cos|coz|since|as|while|whilst|when|whenever|from|but|so|though|although|if|unless|until|who|whose"
    r"|where|then|also|plus|i|he|she|they|we|you|it|hes|shes|im|ive|theyre)\b"
    r"|\b(?:i|he|she|they|we|you|it)['’](?:s|re|m|ve|d|ll)\b"
    r"|\b(?:my|our|his|her|their)\s+[\w'’-]+(?:\s+[\w'’-]+)?\s+(?:keeps?|kept|always|never|gets?|got|is|was|has|had)\b"
    r"|\b(?:and|or)\s+(?:a|an|some|also|then|i|we)\b")
_PHRASE_STARTS = re.compile(r"[,;:!?()]|\.(?!\d)|\s[-–—]+\s|\b(?:and|or|but|because|while|whilst|when|so|then|also"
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
    r"|door handles?|carpets?|rugs?|upholstery|(?<!pelvic )floors?|(?:to|for) clean|cleaners?"
    r"|fish ?tanks?|fish ?bowls?|aquariums?|(?:reef|nano|tropical|marine|coldwater) tanks?|goldfish|bettas?|koi"
    r"|guppy|guppies|tetras?|fish(?!\s+oil)|ponds?|pools?|hot ?tubs?"
    r"|mou?lds?|mouldy|moldy|mildew|damp|walls?|tiles?|grout|bathrooms?|shower screens?|showers?(?!\s+(?:gels?|creams?"
    r"|foams?|oils?|wash(?:es)?|mousses?|scrubs?|puffs?|caps?|balms?|milks?|jell(?:y|ies))\b)"
    r"|houseplants?|flowers?|roses?|orchids?|tomato(?:es)?|shrubs?|trees?|hedges?|bushes|succulents?|cact(?:us|i)"
    r"|seedlings?|vegetables?|veg|crops?|vines?|ferns?|bonsai|lavender|hydrangeas?|tulips?|lil(?:y|ies)|peonies"
    r"|geraniums?|fuchsias?|clematis|foliage|leaves|herbs?|strawberr(?:y|ies)|cucumbers?|courgettes?|potato(?:es)?"
    r"|cleaning(?!\s+(?:cuts?|wounds?|grazes?|scrapes?|ears?|skin|teeth|face|eyes?|nose|piercings?)\b)"
    r"|disinfect\w*|saniti[sz]\w*)\b(?<!ear cleaning)(?<!ear cleaner)(?<!ears cleaning)(?<!wound cleaning)")
_HOUSEHOLD = re.compile(r"\b(?:sofas?|couch(?:es)?|settees?|beds?(?!\s+(?:sores?|bugs?)\b)|bedding|house|home"
                        r"|household|cars?|furniture|soft furnishings)\b")
_HOME_FORMS = re.compile(r"\b(?:sprays?|powders?|treatments?|foggers?|bombs?)\b")


# A cosmetic's or a household good's name a product's word ends (the third re-review of 1 Dec 2026, item 2): a kind's
# name, or one of these words before it ("hand cream", "body lotion", "shower gel", "bath foam", "spf 50 lotion").
_COSMETICS_NAME = re.compile(r"\b(?:hand|face|facial|body|baby|shower|bath|foot|feet|night|day|eye|lip|sun|sunscreen"
                             r"|suncream|spf\s*\d*\+?|moistu?ri[sz]ing|washing|laundry|bio|non bio|cleansing)\s+$")


def _a_cosmetics_name(aside: str, m: re.Match, names: list[tuple[int, int]]) -> bool:
    """Whether a treatment for a skin condition is named with a product's word that a cosmetic's or a household good's
    name holds (_COSMETICS_NAME, a kind's name in `names` longer than the word, or one just before it): "eczema face
    cream", "non bio liquid for my baby's eczema"; never the word alone ("psoriasis shampoo" is a treatment)."""
    if not re.search(_SKIN_CONDITIONS, m.group(0)):
        return False
    form = next((f for f in re.finditer(rf"\b{_TREATMENT_FORMS}\b", aside[:m.end()]) if f.start() >= m.start()), None)
    if form is None:
        return False
    return (any(start <= form.start() < end and (start, end) != form.span() or aside[end:form.start()].isspace()
                for start, end in names)
            or _COSMETICS_NAME.search(aside[:form.start()]) is not None)


# A heart or a pulse monitor for sport (the third re-review of 1 Dec 2026, item 4): with running, cycling, the gym,
# workouts or spin in its own phrase it is a heart rate monitor ("heart monitor for running"), never D8's device.
_SPORT = re.compile(r"\b(?:run|runs|running|runners?|jog|jogs|jogging|cycl(?:e|es|ing|ists?)|bikes?|biking|spin"
                    r"|spinning|gym|workouts?|training|exercis(?:e|es|ing)|fitness|sports?|marathons?|triathlons?"
                    r"|swim(?:s|ming)?|rowing|hiit|crossfit|peloton|zwift|garmin|strava|wahoo|chest straps?"
                    r"|armbands?)\b")


def _for_sport(aside: str, m: re.Match) -> bool:
    """Whether a treatment is a heart or a pulse monitor whose own phrase says it is for sport (_SPORT)."""
    if not re.search(r"\b(?:heart|heartbeat|pulse)\b", m.group(0)):
        return False
    start, end = _own_phrase(aside, m.start(), m.end())
    return _SPORT.search(aside, start, end) is not None


def _treatment_matches(aside: str) -> list[re.Match]:
    """Every treatment a request (in small letters) names (_TREATMENT; for a skin condition, a product's word that is
    no cosmetic kind's own name: _FOR_A_SKIN_CONDITION, _a_cosmetics_name; never a monitor for sport: _for_sport),
    whatever it treats."""
    names = [(start, end) for start, end, _ in _find_matches(aside, strong=True)]
    skin = [m for m in _FOR_A_SKIN_CONDITION.finditer(aside)
            if not any(start <= m.start() < end for start, end in names)]
    return [m for m in list(_TREATMENT.finditer(aside)) + skin
            if not _a_cosmetics_name(aside, m, names) and not _for_sport(aside, m)]


def _treats_no_body(aside: str, m: re.Match) -> bool:
    """Whether a treatment's own phrase says it treats no body (_ON_NO_BODY, _HOUSEHOLD): a place in its modifiers
    ("lawn worm treatment"), or in what follows with no body named before it (_A_BODY: "flea spray for my dog in the
    garden" treats the dog, "flea spray for my dog's bed" and "flea spray for the dog bed" the bed)."""
    start, end = _own_phrase(aside, m.start(), m.end())
    places = list(_ON_NO_BODY.finditer(aside, start, end))
    if _HOME_FORMS.search(m.group(0)):
        places += list(_HOUSEHOLD.finditer(aside, start, end))
    for place in places:
        if place.start() < m.start():
            if len(aside[place.end():m.start()].split()) <= 2:
                return True
            continue
        if not any(body.end() + 1 < place.start() for body in _A_BODY.finditer(aside, m.start(), place.start())):
            return True  # no body before it, or only one that names the place's kind ("the dog bed")
    return False


def _treatments(aside: str) -> list[re.Match]:
    """The treatments a request (in small letters) names for a body (_treatment_matches, _treats_no_body)."""
    return [m for m in _treatment_matches(aside) if not _treats_no_body(aside, m)]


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
            r"|dryers?|driers?|dehumidifiers?)")  # "a hearing aid dryer" (the third re-review of 1 Dec 2026, item 15)
_HOLDS_ONE = re.compile(rf"\b{_HOLDERS}\s+(?:for|to (?:fit|hold|keep|carry|store)|that (?:fits|holds))\s+"
                        r"(?:(?:my|our|your|his|her|their|a|an|the)\s+)?$")
_HOLDER_AFTER = re.compile(rf"\s+{_HOLDERS}\b")
_LIST_BREAK = re.compile(r"[,;:/&+!?()]|\.(?!\d)|\s[-–—]+\s|\b(?:and|or|plus|also|then)\b")
_LINKING_WORDS = frozenset({
    "my", "our", "your", "his", "her", "their", "its", "me", "him", "them", "us", "she", "he", "they", "we", "it",
    "you", "who", "whom", "whose", "which", "that", "this", "these", "those", "for", "with", "without", "to", "from",
    "in", "on", "at", "by", "into", "onto", "about", "than", "as", "when", "while", "because", "since", "so", "but",
    "if", "not", "no", "never", "instead", "rather", "except", "avoid", "avoiding", "non", "has", "have", "had",
    "having", "wears", "wear", "wearing", "wore", "uses", "use", "using", "used", "takes", "take", "taking", "took",
    "keeps", "keep", "keeping", "kept", "carry", "carries", "carrying", "is", "are", "was", "were", "be", "been",
    "being", "does", "do", "did", "doesn't", "don't", "isn't", "won't", "can't", "cannot"})


def _holds_one(text: str, start: int, end: int) -> bool:
    """Whether the D8 item at text[start:end] is only what a thing that holds or powers it is for ("a case for my blood
    pressure monitor", "vitamin tablets organiser": _HOLDERS)."""
    return _HOLDS_ONE.search(text[:start]) is not None or _HOLDER_AFTER.match(text, end) is not None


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
        words = re.findall(r"[a-z0-9'’]+", lowered[before:start])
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
_MASK_SURGERY = r"eye surgery|surgery|post[- ]?op|operations?|cataracts?|lasik"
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
_MASK_PHRASE_END = re.compile(r"[,;.!?()]|\b(?:and|or|but|because|so|as|when|while|which|who|whos|who's|who’s|that"
                              r"|if|since|though|although|she|he|they|i|we)\b")


def _treating_mask(aside: str) -> bool:
    """Whether a request (in small letters, look-alikes set aside) names a face mask or an eye mask that protects or
    treats, in the mask's own phrase (_MASK_WORDS above): up to two words before "mask", or up to three words into what
    follows "mask for", "mask against", "mask to protect"... An operation counts anywhere in what follows the mask up
    to its phrase's end (_MASK_PHRASE_END), never in a clause after it ("sleep mask for my mum, she had a cataract op
    last year"). So does a sport, warmth or a costume beside a face mask or a bare mask (_MASK_ANOTHER_KIND), whose
    kind is no beauty or sleep mask either."""
    for mask in _MASK.finditer(aside):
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
    r"|wood burner|logs?|fireplace|chimney|flue|water|min max|max min")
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


def _body_thermometer(lowered: str) -> bool:
    """Whether a request (in small letters) asks for a thermometer for a person or a pet (_BODY_THERMOMETER above)."""
    lowered = lowered.replace("’", "'")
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
        return bool(_ILLNESS.search(rest)) or not (_THEIR_THING.search(rest) or _IN_A_ROOM.search(rest)
                                                   or _A_HOBBY_WORD.search(rest) or _COLD_HOME.search(rest))
    for m in _WHOSE_TEMPERATURE.finditer(lowered):  # whose temperature it takes
        whose = [re.sub(r"(?:'s|s')$", "", w) for w in (m.group("whose") or m.group("of") or "").split()]
        if any(_THERMOMETER_PLACE.fullmatch(w) for w in whose):
            return False
        if any(w in ("my", "his", "her", "their", "your", "our") or _THERMOMETER_PERSON.fullmatch(w)
               or w in _ANIMAL_WORDS for w in whose):
            return True
    if _THERMOMETER_IN.search(lowered):  # where it goes: "to hang in the greenhouse"
        return False
    if _ILLNESS.search(lowered):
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
    "baby formula", "formula milk", "protein bar", "meal kit", "groceries", "recipe", "recipes",
    # 14 Oct 2026, the routing audit: kettle chips had been an electric kettle, vanilla essence a toner.
    "kettle chips", "kettle crisps", "kettle corn", "crisps", "vanilla essence", "vanilla extract", "almond extract",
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

OUT_OF_SCOPE_MESSAGE = ("Sorry, I only recommend products you can buy and use, not services, places or general advice, "
                        "so I can't help with that one.")
HARMFUL_MESSAGE = "Sorry, I don't recommend weapons, drugs, tobacco or vaping products, or adult products."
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
                              "birds in flight", "bird in flight")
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
_KEYWORDS = frozenset(k for product in PRODUCT_TYPES for k in product.keywords + product.request_names)
LOOKALIKE_PHRASES = tuple(dict.fromkeys(FIRST_LOOKALIKES + _GENERAL_LOOKALIKES))
LOOKALIKES = tuple(phrase for phrase in LOOKALIKE_PHRASES
                   if phrase not in _KEYWORDS and phrase.removesuffix("s") not in _KEYWORDS)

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


def classify(text: str) -> Routing:
    """Decides the outcome. Ambiguity becomes a question, never a guess.

    1. Harmful items first (HARMFUL), whatever else the request names: the polite no.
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
    if (_HARMFUL.mentioned(_phrases_pattern(HARMFUL_LOOKALIKES).sub(lambda m: " " * len(m.group(0)), lowered))
            or _harmful_intent(lowered)):  # "a knife to hurt someone" (the second re-review, item 12)
        return Routing("out_of_scope", message=HARMFUL_MESSAGE)
    aside = _set_aside(lowered, LOOKALIKES)
    treating = _treating_mask(aside)
    if treating:  # "kn95 face mask" is no sheet mask, "eye mask for dry eyes" no sleep mask
        aside = _beauty_and_sleep_masks().sub(lambda m: " " * len(m.group(0)), aside)
    level = aside.replace("-", " ")
    doses = _doses(_HEALTH_DOSE, level)  # "vitamin-d tablets" (item 8)
    treated = _treatments(level)
    # D8's items the request names (_of_its_own), none that a thing holding or powering one is for (item 11)
    held = [(m.start(), m.end()) for m in doses + treated if _holds_one(level, m.start(), m.end())]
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
    if names:
        product = next(p for p in found if p.name == names[0])
        hints = () if own_named else tuple(h for h in product.hints if _mentions_any(aside, (h,)))
        return Routing("ok", product.category, product.name, product.subreddits or SUBREDDITS[product.category],
                       clues=hints, department=product.department)
    if dose or _body_thermometer(lowered):
        return Routing("out_of_scope", message=HEALTH_MESSAGE)
    for words, message in NOT_RECOMMENDED:
        if _NOT_RECOMMENDED[message].mentioned(_food_for_a_thing(left) if message == FOOD_MESSAGE else left):
            return Routing("out_of_scope", message=message)
    if ADVICE.search(lowered):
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
_A_PETS_HAIR = re.compile(r"\b(?:cats?|kittens?|dogs?|pupp(?:y|ies)|pets?|horses?)(?:'s|s'|’s)?\s+(?:hairs?|fur)\b")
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
    r"|computer|pc|smart|digital|electronic|e-?ink|gb|tb|\d+(?:\.\d+)?(?:gb|tb|in|inch|inches|\"|”)?|inch|inches|in"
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
    r"|[a-z]{3,}(?:ful|able|ible|ive|ous|less|ish|ing)|[a-z]+(?:'s|s'|’s)")
_TABLET_HOUSEHOLD = re.compile(
    r"\b(?:toilets?|cisterns?|loo|chlorine|pools?|hot ?tubs?|spas?|jacuzzis?|dentures?|steril[iy][sz](?:ers?|ing)"
    r"|cleaning|cleaners?|descal(?:ing|ers?)|limescale|salt|softeners?|softening|water|purification|purifying|washing"
    r"|kettles?|coffee|ponds?|aquariums?|bleach|bleaching|drains?|dissolving)\b")


def _bare_tablet(aside: str, named: list[tuple[int, int, ProductType]]) -> str | None:
    """How a request whose one product is the tablet reads when it names it "tablet(s)" alone (_TABLET_FITS): "health"
    for a pet's tablets, "question" after another noun or for a household thing, None for a tablet computer."""
    tablets = [(start, end) for start, end, product in named if product.name == "tablet"]
    if not tablets or any(not re.fullmatch(r"tablets?", aside[start:end]) for start, end in tablets):
        return None  # "samsung tablet", "ipad"
    start = tablets[0][0]
    whose = _REVERSED.match(_past_shops(aside), start)  # "tablets from boots for my dog"
    if whose and any(owner in _ANIMAL_OWNERS for owner in _whose(_past_shops(aside), whose)):
        return "health"
    if whose and _TABLET_HOUSEHOLD.search(whose.group(3)):
        return "question"
    before = re.search(r"([^\s,;:.!?()]+)\s*$", aside[:start])
    word = before.group(1) if before else ""
    if re.sub(r"(?:'s|s'|’s)$", "", word) in _ANIMAL_WORDS:
        return "health"
    if not word or (_TABLET_FITS.fullmatch(word) and not _TABLET_HOUSEHOLD.fullmatch(word)):
        return None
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
    r"|inexpensive|decent|new|beginners?|beginner['’]s|easy|simple|basic|small|smaller|mini|portable|compact|home"
    r"|personal|top|quality|reliable|recommended|uk|first|starter|popular|used|refurbished|nice|fun|kids"
    r"|children['’]s|\d+)")
_CUTTER_FOR = re.compile(
    r"\s+for\s+(?:(?:my|our|your|his|her|their|a|an|the)\s+)?(?:(?:small|new|little|own|home|online|first)\s+)?"
    r"(?:beginners?|home|kids?|child(?:ren)?|business(?:es)?|gifts?|christmas|birthdays?|me|myself|people|wife|husband"
    r"|daughters?|sons?|mum|mom|mother|dad|father|friends?|sister|brother|girlfriend|boyfriend|partner|teens?"
    r"|teenagers?|grandma|gran|nan|family|students?|teachers?|school|classroom|nieces?|nephews?"
    r"|grand(?:daughter|son|kid|child)s?|grandchildren|aunt(?:ie)?s?|uncles?|cousins?|god(?:daughter|son|child)s?"
    r"|crafters?)\b"
    r"|\s+for\s+(?:(?:my|our|your|his|her|their|a|an|the)\s+)?(?:(?:under|below|less|around|about|up\s+to"
    r"|max(?:imum)?|roughly|approx\w*)\b|[£$€]|\d)")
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
         (r"\b(?:cats?|kittens?|dogs?|pupp(?:y|ies)|pets?)(?:'s|s'|’s)?\s+(?:hairs?|fur)\b",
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
                         need.kind) for need in NEEDS_TO_KINDS)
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
                     r"|shift(?:s|ing)?)\b(?:\s+[\w'’-]+){1,4}?"
                     r"|(?:remov(?:e|es|ed|ing)|clean(?:s|ing)?|wash(?:es|ing)?|brush(?:es|ing)?"
                     r"|wip(?:e|es|ed|ing)|scrub(?:s|bing)?|suck(?:s|ing)?|vacuum(?:s|ing)?|hoover(?:s|ing)?)\b"
                     r"(?:\s+[\w'’-]+){0,4}?)\s+(?:out\s+of|off(?:\s+of)?)\s+(?:my|our|your|his|her|their|a|an|the)\s+")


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
    for holds, never, kind in _NEEDS_TO_KINDS:
        if all(pattern.search(lowered) for pattern in holds) and not (never and never.search(lowered)):
            stated = [m.span() for pattern in holds for m in pattern.finditer(lowered)]
            if any(not any(s <= m.start() and m.end() <= e for s, e in stated)
                   for m in _ITS_OWN_PRODUCT.finditer(lowered)):
                continue  # "anti mould spray for damp in the bathroom" (_ITS_OWN_PRODUCT)
            product = next(p for p in PRODUCT_TYPES if p.name == kind)
            if found.category not in (None, product.category) or found.department not in (None, product.department):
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


_HARMFUL = _Words(HARMFUL)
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
)
_NOT_RECOMMENDED_BEFORE_A_THING = re.compile(
    r"\b(?:" + "|".join(re.escape(w) for w in sorted({w for words, _ in NOT_RECOMMENDED for w in words}, key=len,
                                                         reverse=True))
    + r")s?\b(?=\s+(?:" + "|".join(map(re.escape, THING_WORDS)) + r")\b)")


def _not_recommended_text(lowered: str) -> str:
    """The request as the polite nos' words are looked for in it: the products holding one of them
    (NOT_RECOMMENDED_LOOKALIKES), and each one followed by a word for a thing made for it ("wine rack"), blanked out."""
    blank = lambda m: " " * len(m.group(0))  # noqa: E731
    return _NOT_RECOMMENDED_BEFORE_A_THING.sub(blank, _phrases_pattern(NOT_RECOMMENDED_LOOKALIKES).sub(blank, lowered))


# A named product beats the food no (the third re-review of 1 Dec 2026, item 16): a thermometer measures food and drink
# ("a thermometer for brewing beer at home", "thermometer for my boyfriend who brews his own beer"), and a thing made
# for something (THING_WORDS) followed by "for" says in its own phrase what it is for ("a machine for making beer", "a
# dispenser for beer"); never oil or salt, which are food themselves. Food named before them stays food asked for ("a
# bottle of wine and a thermometer"). Chosen by Claude, reported to Noemi.
_A_THING_FOR = re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(set(THING_WORDS) - {"oil", "salt"}, key=len,
                                                                     reverse=True)))
                          + r")\s+(?:[\w'’-]+\s+){0,2}?for\b")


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
    if re.search(r"[^aeiou]y$", name):
        return name[:-1], ("y", "ies")
    return name, ("es", "") if re.search(r"(?:s|x|z|ch|sh)$", name) else ("s", "")


class _NameFinder:
    """Finds, at the start of each word of a text, the longest of the names given that starts there, with its plural
    ending (name_pattern). One pattern of all the names did this until 30 Nov 2026; with the names people use added
    (the 80/20 round) it took about 15 MB to compile when the site starts, and was slow to try at every word. The names
    are looked up by their first word instead (a one-word name by each of its forms): the same places are found, about
    50 times faster, with a table of about 1 MB."""

    def __init__(self, names: Iterable[str]):
        self._by_first_word: dict[str, list[tuple[str, tuple[str, ...]]]] = {}
        for name in sorted(names, key=len, reverse=True):  # the longest first, as the one pattern tried them
            letters, endings = _name_forms(name)
            first = _WORD.match(letters).group()  # every name starts with a letter or a digit (test_query_8020)
            words = [letters + ending for ending in endings] if first == letters else [first]
            for word in dict.fromkeys(words):
                self._by_first_word.setdefault(word, []).append((letters, endings))

    def spans(self, text: str) -> Iterator[tuple[int, int]]:
        """(start, end) of the name found at the start of each word of the text, in order."""
        for word in _WORD.finditer(text):
            start = word.start()
            for letters, endings in self._by_first_word.get(word.group(), ()):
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
    r"|\b(?:won['’]?t|will not|doesn['’]?t|does not|don['’]?t|do not|never|without)\s+"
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
                     r"|fur)\b(?!['’]s|s['’])")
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
        if word in _ENDS_AN_OWNER or (phrase and re.match(r"[£$€]?\d", word)  # a price, never an age, after it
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
_AGE_IN_A_CLAUSE = re.compile(r"[^,;.!?]*[,;.!?]\s*(?:and\s+|but\s+)?(?:she|he|they)\s*(?:'s|’s|is|are|'re|’re)?\s+"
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
_ITS_THING = re.compile(r"\b(?:my|our)\s+(?P<owner>[a-z]+(?:\s+[a-z]+)?)['’]s\s+(?:own\s+|new\s+|old\s+)?"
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
_A_HORSES = re.compile(r"\b(?:horse|pony)(?:'s|s'|’s|s)?\s+(?:rugs?|blankets?)\b")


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
    rf"(?:\s+(?!for\b|in\b)[\w'’-]+){{0,3}}?\s+(?:for|in)\s+(?:(?:my|our|the|a|an)\s+)?{_WATER}\b"
    r"|\bvent\s+clips?\s+for\s+(?:(?:my|our|a|an|the|some)\s+)?(?:car\s+)?(?:air\s+fresheners?|fresheners?"
    r"|essential\s+oils?|diffusers?|scents?|fragrances?)\b"
    r"|(?<=diffuser\s)vent\s+clips?\b|(?<=diffusers\s)vent\s+clips?\b"
    # since the third re-review of 1 Dec 2026 (item 15) a dryer or a dehumidifier for hearing aids, a medical device's
    # (asked about: "hearing aid dryer" had been a tumble dryer)
    r"|\bhearing\s+aids?\s+(?:dryers?|driers?|dehumidifiers?)\b"
    r"|\b(?:dryers?|driers?|dehumidifiers?)\s+for\s+(?:(?:my|our|his|her|their|a|an|the)\s+)?hearing\s+aids?\b")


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
               "filler", "fillers"}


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
        if len(lowered) < 5 or lowered in _VOCABULARY or lowered in _REAL_WORDS:
            return word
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
    for target in sorted(w for words in _second_vocabulary().values() for w in words):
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


def parse_query(text: str, model=_DEFAULT) -> ParsedQuery:
    """Turns a request typed in plain words into an understood request: rules first, at no cost; when they find no
    product type, a free open model's second opinion, checked by code (engine.query_model; Noemi, 11 Oct 2026).
    `model`: the model to ask (None: the rules alone); by default the one engine.query_model finds on this machine."""
    # Imported here because query_rules builds on this file's shapes (Budget, Size).
    from engine.query_model import default_query_model, routed_by_model
    from engine.query_rules import parse_budget, parse_min_years, parse_size, parse_skin_types, parse_spf

    original, text = text, correct_typos(text)
    found = find_ingredients(text)
    chosen = _chosen_kind(text)
    if chosen is not None:  # "Automatic pet feeder: something to feed the cat", as a "did you mean" button writes it
        routing, led, model = chosen, False, None
    else:
        routing, led = _with_ingredients(text, classify(text), found)
    if routing.status == "clarify" and not routing.several and not led:  # the second typo pass
        again = correct_typos_again(text)
        if again is not None:
            text, found = again[0], find_ingredients(again[0])
            routing, led = _with_ingredients(text, again[1], found)
    if routing.status == "clarify" and not routing.several and not led:  # a need only one kind meets
        needed = _kind_a_need_names(text.lower(), routing)
        if needed is not None:
            routing = needed
    if not led:  # WS-1's open items: a product named more closely by its other words (E5, 1 Dec 2026)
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
    if routing.status == "clarify" and not routing.several and not led:  # every named product gets a kind (E5)
        routing = _open_kind(text.lower().replace("’", "'"), routing) or routing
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
})
_OPEN_LEADING = _OPEN_FUNCTION | _OPEN_QUALITIES
# Verbs after a leading "to" that still go on to the product ("i need to buy a label maker").
_OPEN_SHOPPING = frozenset({"buy", "get", "find", "purchase", "order", "gift", "give", "replace", "pick", "choose"})
# A main word too wide to name a product alone ("a spray", "a mask", "a thermometer": for what?): with a word before it
# ("flea spray", "costume mask", "room thermometer") or what it is for after it ("a tuner for my violin") it names one.
_OPEN_TOO_WIDE = frozenset({
    "mask", "thermometer", "steamer", "spray", "cream", "oil", "gel", "lotion", "powder", "wash", "cleaner", "machine",
    "device", "monitor", "tracker", "pump", "pad", "cover", "case", "stand", "holder", "mat", "bag", "box", "set",
    "light", "alarm", "roller", "brush", "filter", "strap", "band", "liner", "refill", "spare", "part", "attachment",
    "organiser", "organizer", "container", "rack", "hook", "sheet", "tool", "gadget", "unit", "system", "kit", "pack",
    "solution", "liquid", "balm", "serum", "stick", "tablet", "pill", "drops", "patch", "blanket", "rug", "coat",
    "iron", "bottle", "edc", "trap", "seat", "dispenser", "tuner", "lead", "film", "cable", "charger", "adapter",
    "adaptor", "deterrent", "repellent", "repeller", "primer",
})
# What is wrong, never what to buy ("condensation on my windows, need a window vac": the window vac).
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
    r"|bandages?|plasters?|dressings?|first aid|blisters?|pain|painful|hurting|sore|aching|aches)\b")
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
                         "v", "volt", "mah", "gb", "tb", "k", "p", "hz", "x"})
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
             "geese": "goose", "feet": "foot", "teeth": "tooth", "children": "child", "people": "person"}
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
_OPEN_TOKEN = re.compile(r"[a-z0-9£$€][a-z0-9'&+./-]*")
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


_A_SIZE = re.compile(r"[£$€]?\d+(?:[.,]\d+)?(?:ml|l|cl|cm|mm|m|km|kg|g|oz|lb|lbs|inch|inches|in|ft|w|kw|v|mah|gb|tb|mb"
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
        tokens = [(m.group(0), clause.start() + m.start()) for m in _OPEN_TOKEN.finditer(clause.group(0))]
        if tokens and tokens[0][0] in _OPEN_TASKS and not (len(tokens) > 1 and tokens[1][0] in (
                "a", "an", "the", "some", "me", "one", "myself")):
            continue  # a task ("get pet hair out of my sofa"), never a product
        words, number, leading, task = [], False, True, False
        for k, (word, at) in enumerate(tokens):
            in_a_wish = any(s <= at < e for s, e in wishes)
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
            if re.search(r"\d", word) and (not re.search(r"[a-z]", word) or _A_SIZE.fullmatch(word)):
                number = True
                continue  # a number, a size, a model's number
            if (number and word in _OPEN_UNITS) or in_a_wish or word in _OPEN_QUALITIES:
                number = False
                continue  # a unit, a wish, a quality or a colour is never part of a kind's name
            if word in _OPEN_FUNCTION and word != "set":
                break  # "a box of chocolates", "a chess set to beat my husband"
            if len(word) == 1:
                continue  # "lay z spa hot tub"
            number = False
            words.append((word, at))
        if words and not task and _one(words[-1][0]) not in _OPEN_PROBLEMS:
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


def _not_a_product(lowered: str, words: list[str], head: str, modifiers: list[str], at: int) -> bool:
    """Whether a made name names no product (see above): nothing, a place, a person, a problem, food, an ingredient,
    what someone does, or a word too wide alone."""
    from engine.query_model import HOLDER_WORDS, NO_PRODUCT_WORDS  # here: engine.query_model imports this module

    if re.search(r"\bgift\s+(?:cards?|vouchers?|certificates?|tokens?|boxes?|experiences?)\b|\bvouchers?\b", lowered):
        return True  # a gift card or a voucher is no product to recommend
    if _A_SERVICE.search(lowered) or (head == "grinder" and re.search(r"\bherbs?\b", lowered)):
        return True  # "wedding planner", "quad bike"; a herb grinder is a weed grinder's other name
    from engine.wishes import RULES  # here: engine.wishes imports this module

    if any(re.fullmatch(rule.said, name) for rule in RULES for name in (head, " ".join(modifiers + [head]))):
        return True  # a wish alone ("leather", "merino wool", "non toxic") names no product
    if (head in _OPEN_NEVER or words[-1] in _OPEN_NEVER or head in _OPEN_PROBLEMS or head in _ENDS_AN_OWNER
            or not re.fullmatch(r"[a-z][a-z'-]+", head) or set(modifiers) & _OPEN_PEOPLE
            or (head.endswith("ing") and len(head) > 5 and head not in _OPEN_ING_THINGS)
            or (not modifiers and head in NO_PRODUCT_WORDS | HOLDER_WORDS | _OPEN_TOO_WIDE)):
        return True
    return any(found.start < at + len(words[-1]) and found.end > at for found in find_ingredients(lowered))


def _open_kind(lowered: str, routing: Routing) -> Routing | None:
    """The routing of a request naming a product none of module 1's kinds is (see above), or None."""
    from engine.query_model import _not_one_kind, _placed  # here: engine.query_model imports this module

    for compound in ("iron on", "non slip", "peel and stick", "plug in", "stick on", "clip on", "pop up", "roll up",
                     "lay z spa"):
        lowered = re.sub(rf"\b{compound}\b", compound.replace(" ", "-"), lowered)  # one word each, as long
    found = _made_name(lowered)
    if found is None or _OPEN_MEDICAL.search(lowered):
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
        modifiers = _what_it_is_for(lowered, head, end)
    named = _open_named(lowered, head, said if said else modifiers)
    if named is not None:  # a costume mask, an aquarium air pump, a room thermometer, a personal alarm
        name, department = named
        return Routing("ok", "general", name, _open_communities(lowered, "general", department, name.split()),
                       department=department)
    if _not_a_product(lowered, words, head, modifiers, at):
        return None
    blocked = [(s, e) for strong in (True, False) for s, e, _ in _find_matches(lowered, strong) if s <= at < e]
    blocked += [(s, e) for s, e in _set_aside_by_its_words(lowered) if s <= at < e]
    if blocked:  # one of module 1's names, set aside on purpose: named more closely, or asked about as before
        animal = _its_animal(lowered, at)
        if head in _SET_ASIDE_STAYS:
            return None  # a mask or a tablet module 1 set aside: the harm-health rules' and D8's
        if animal is not None:  # "boots for my dog" are dog boots, "a horse rug" a horse rug
            modifiers = [animal] + [w for w in modifiers if w != animal and _OPEN_BY_MODIFIER.get(w) != "pets"][-1:]
        elif not any(not any(s <= start < e for s, e in blocked) for _, start in made):
            target = modifiers if modifiers and not said else _what_it_is_for(lowered, head, end, any_head=True)
            if not target:
                return None  # "a vac for my hot tub", "cutting machine for leather"
            modifiers = target + [w for w in said if w not in target]  # "a cutting machine for cakes"
        # else a word of its own before module 1's name names another product ("cake cutting machine")
    name = " ".join(modifiers + [head])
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
    if department == "pets" and not modifiers:  # "a muzzle for my lurcher" is a dog muzzle
        animals = [word for word, said in (("dog", _DOG_WORDS), ("cat", _CAT_WORDS)) if said.search(lowered)]
        name = f"{animals[0]} {name}" if len(animals) == 1 else name
    if department == "home" and "flea" in modifiers:
        name = f"household {name}"  # "flea powder for the carpets" is a household flea powder
    return Routing("ok", category, name, _open_communities(lowered, category, department, modifiers + [head]),
                   department=department)


def _what_it_is_for(lowered: str, head: str, end: int, any_head: bool = False) -> list[str]:
    """The word a bare main word too wide alone takes from what it is for ("a tuner for my violin": violin; "a trap to
    kill rats": rat; "a brush to detangle curls": hair), or none. A person is never that word ("a thermometer for my
    dad for his greenhouse" is a greenhouse thermometer): for a body it is D8's."""
    if head in _HAIR_TOOLS_BESIDE_HAIR and _HAIRS_WORDS.search(lowered):
        return ["hair"]
    if head in _PEST_HEADS:
        pest = re.search(r"\b(?:" + "|".join(sorted(_OPEN_PESTS, key=len, reverse=True)) + r")\b", lowered)
        if pest is not None:
            return [_one(pest.group(0))]
    if head not in _OPEN_TOO_WIDE and not any_head:
        return []
    breed = _A_BREED.match(lowered, end)
    if breed is not None:  # "a coat for my ragdoll" is a cat's (E5, 1 Dec 2026, OW15's pattern)
        return ["cat" if breed["breed"] in _CATS else "dog"]
    stop = re.compile(r"[,;.!?()]").search(lowered, end)
    for after in _OPEN_FOR.finditer(lowered[:stop.start() if stop else len(lowered)], end):
        x = after["x"]
        if x.removesuffix("'s") in _OPEN_PEOPLE | _A_PERSONS_AGE:
            continue  # "for my dad", "for my toddler": whose, never what
        following = re.match(r"\s+([a-z][a-z'-]*)", lowered[after.end():])
        y = following.group(1) if following else ""
        if x.endswith("'s") and y and y not in _OPEN_FUNCTION and y not in _OPEN_ENDS:
            return [_one(y)]  # "a thermometer for my baby's bottle" is a bottle thermometer (the baby's)
        known = [_one(w) if w not in _OPEN_PLURAL_ONLY else w for w in (x.removesuffix("'s"), y)]
        known = [w for w in known if (w in _OPEN_BY_MODIFIER or w in _OPEN_KITCHEN_MODIFIERS)
                 and not (head in ("mask", "thermometer") and w in _A_PERSONS_AGE)]  # never a baby's mask
        return known[-1:]  # "for the allotment greenhouse": greenhouse; "for my office chair": chair
    return []


_A_PERSONS_AGE = frozenset({"baby", "babies", "toddler", "toddlers", "kids", "kid", "child", "children", "newborn",
                            "infant", "elderly", "grandparents"})


_SET_ASIDE_STAYS = frozenset({"mask", "tablet", "pill", "capsule", "gummy", "gummies", "drop", "drops"})
# A service or a person, never a product ("wedding planner"), and motor vehicles, which we don't recommend.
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
    ours = _name_of(name)
    if ours is not None:
        return ours  # "car mat" (a mat for my car) is one of the car floor mats' names
    animals = [word for word, said in (("dog", _DOG_WORDS), ("cat", _CAT_WORDS)) if said.search(lowered)]
    if re.search(r"\bpets\b", lowered) and not animals:
        animals = ["pet"]  # "a food dispenser so the pets eat on time" is the automatic pet feeder
    if len(animals) == 1 and (kind := _name_of(f"{animals[0]} {name}")) is not None:
        return kind  # "a toy my dog can't choke on" is a dog toy
    owners = {None: ("dog", "cat", "pet", "baby"), "pets": ("dog", "cat", "pet"), "baby": ("baby",),
              "car": ("car",)}.get(department, ())
    kinds = {word: kind for word in owners if (kind := _name_of(f"{word} {name}")) is not None}
    if not kinds:
        return None
    if len({kind.name for kind in kinds.values()}) == 1:
        return next(iter(kinds.values()))
    return False


_KIND_NAMES = frozenset(kind.name for kind in PRODUCT_TYPES)  # module 1's own kinds (an open kind is none)
_OTHER_ANIMALS = (r"(?P<animal>hor(?:se|ses)|pon(?:y|ies)|rabbits?|bunn(?:y|ies)|guinea pigs?|hamsters?|ferrets?"
                  r"|chickens?|hens?|birds?|parrots?|budgies?|tortoises?|reptiles?|snakes?|lizards?|geckos?|fish"
                  r"|goldfish|bettas?)")
_ANIMAL_IT_IS_FOR = re.compile(rf"\bfor\s+(?:my|our|the|a|an|his|her|their)\s+(?:[a-z']+\s+)?{_OTHER_ANIMALS}\b")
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
_AN_OWNERS_CLAUSE = re.compile(r"^(?P<x>[^,;:]{2,60}?)\s*(?:,|;|:|\s[-–—]\s)\s*(?P<rest>.+)$")
_OWNER_IN_A_CLAUSE = re.compile(r"\b(?:my|our|his|her|their|the)\s+(?P<owner>[a-z][a-z'-]*(?:\s+[a-z][a-z'-]*)?)")
_BABYS_ROOM = re.compile(r"\b(?:monitors?|cameras?|cams?)\b.*\b(?:bab(?:y|ies)['’]?s?\s+(?:room|bedroom|cot|crib)"
                         r"|nursery|nurseries)\b")
_SPF_FORM = re.compile(r"\bspf\s*\d{0,3}\+?\s+(?:[a-z]+\s+)?(?:lotions?|creams?|milks?|sprays?|sticks?|fluids?|gels?)\b"
                       r"|\b(?:lotions?|creams?|milks?|sprays?|sticks?|fluids?|gels?)\s+(?:with\s+)?spf\b")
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
    for kind, names in _NAMED_IN_STAGE.items():  # "a step up from a balance bike" (OW07)
        if routing.product_type in (kind, None) and re.search(_STEP_UP + names, lowered):
            return _routing_of_kind(_NEXT_STAGE[kind])
    m = _AN_OWNERS_CLAUSE.match(lowered)
    if m is not None and not re.search(r"\bfor\s", m["x"]):
        owner = _OWNER_IN_A_CLAUSE.search(m["rest"])  # the clause's first "my X" only ("my neighbour ... my dog")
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
