"""Module 4, grouping: gathers every mention of one product, across threads, under one name.

The AI lists each product as the comment names it, so one product shows up under many names ("CeraVe SA",
"cerave sa cleanser", "CeraVe Renewing SA Cleanser"). group_products turns a request's mentions into product
groups: one per product, with a key, the name to show, the category and every mention of it.

How names are grouped, one category at a time (a skincare name never joins a kitchen one):
1. Names with the same words (engine.match_products.product_words: case, punctuation and known short names
   aside) are one name: "CeraVe" and "cerave".
2. Each pair of names is compared with the matcher's rules (engine.match_products.same_words). Names that match
   with as many words as each other are spellings of one name ("Lodge pans" and "lodge pan", "SoonJung" and
   "Soon Jung"): they are judged together from here on.
3. The catch: matching is not transitive. "CeraVe" matches "CeraVe SA Cleanser" and "CeraVe Hydrating
   Cleanser", which don't match each other, so joining every matching pair would chain all of a brand's products
   into one group. So a name is loose when it (or another spelling of it) matches two longer names that don't
   match each other: it fits more than one product ("CeraVe", "CeraVe cleanser", "Lodge skillet" next to a 10
   and a 12 inch skillet).
4. The other names, the specific ones, are joined pair by pair: two specific names that match are one product.
5. A loose name joins a product only when everything it matches is one product: the specific names it matches, and
   the loose names it matches that joined a product (longer loose names are judged first). A loose name it matches
   that stays loose counts as another product ("MM" next to an "MM Factory pan" that fits two pans, and an MM
   Factory lid, joins neither; 10 Oct 2026). When it matches more than one product, it joins the one that has its
   very name but for a word that never tells products apart, if exactly one does (UNTELLING_WORDS, "skin":
   "Cetaphil gentle cleanser" is the Gentle Skin Cleanser, not the Gentle Foaming Cleanser; 10 Oct 2026).
   Otherwise it stays a group of its own, with its other spellings, flagged loose (a brand or product line, not one
   product). A loose name never joins two products together.
A name made only of filler words ("the one") names nothing: it is a loose group of its own. A name of one word and a
kind of product without its brand ("Chai shampoo") matches a longer name only when that is it with a brand before it,
or when its word is written alone as a name here, so a brand ("Ballarini pans" in "Zwilling/Ballarini non-stick pans"):
a flavour many makers use never joins another maker's product (engine.match_products.held_back_word, 13 Oct 2026).

In one request (13 Oct 2026, from reading the day's answers; engine/pipeline.py gives the requested type): a name made
of another name and the type's words, at its end ("Fellow kettle" in an electric kettle request, "Torriden balm" in a
lip balm one, "Vichy shampoos"), says no more than that other name, its base ("Fellow"), in this type. b06 had shown
"Fellow kettle" as a pick next to "Fellow Stagg EKG": no Fellow model's name says "kettle", so it had fitted no product.
a. It also fits, as its base, the longer names of products of the type, as the AI typed most of their mentions (or,
   with no type given, whose names say no other kind of product, engine.match_products.KIND_WORDS): "Fellow kettle"
   fits the Stagg EKG and the Corvo EKG, so it is loose, Fellow's kettle line; "Fellow Stag kettle" fits the Stagg EKG
   alone and joins it; "TO sunscreen" never fits The Ordinary's lactic acid (an exfoliant), nor its own plural. A name
   that fits one product only this way joins it only when its base isn't a brand here, the start of two or more
   products' names: "our place pan" fitted Our Place's titanium cookware alone (its Always Pan Pro has a model word
   the brand never fits), though its writer's pan was ceramic, so it joins nothing.
b. A brand (or line) written alone and with the type's words ("Tiger" and "Tiger rice cooker") is its line whenever it
   fits a model of the type, even one alone: writers name the brand's products of the type. (A brand alone, with no
   such name, still joins its one product, as in step 5.) "Suave Naturals ocean breeze" fits no other shampoo than its
   own "Suave Naturals ocean breeze shampoo", so that stays a product, apart from the line's conditioner.
c. Loose groups whose names, without the type's words, are written alike are one line ("Torriden" and "Torriden balm",
   which a lip balm answer had listed twice on its skip list), shown as the brand, by a name without the type's words
   ("Fellow", which the answer shows as "Fellow electric kettle line"; never "cast iron Lodge"). A product is shown by
   a name that names it, not by its brand and the type ("Lancôme Génifique", not "Lancome eye creams").
Without a requested type (the whole library, engine/matching_eval.py) names are grouped by these words alone.

Name levels (14 Oct 2026; Claude's technical calls within Noemi's rules, reported to her): a brand, its line and its
products are told apart the same way everywhere, so the 10 and 12 Oct price and facts rules (a name of the brand and
the type speaks for the line) hold for grouping and folding too.
- The type's other names count as its words (config.TYPE_SYNONYMS: "pan" for a cast iron skillet, "patches" for a spot
  treatment): "lodge cast iron pan" in a cast iron skillet request says no more than "Lodge", so it is the Lodge line,
  never a product of its own the line steps aside for (b08 had lost its Lodge pick that way), and the line is shown as
  the brand. A brand of one word with the type's words is the line also when never written alone, if it starts two or
  more products' names of the type ("Marlow pan" next to two Marlow pans).
- A product of another of module 1's types, as the AI typed most of its mentions, is never one a name of the requested
  type fits or joins: "Stratia" in an exfoliant answer is the Soft Touch AHA, whatever Stratia serum is also named. A
  brand that fits no product of the type, but two of other types, is still the brand (loose); one of one word with a
  product of its own here besides those of the type ("Nizoral conditioner") is a brand with a range, so its name alone
  and with the type's words is its line even when one model of the type is named. engine/pipeline.py then takes a
  brand's mentions of another type out of its line (a writer's Lodge Dutch ovens in a skillet answer).
- A name that fits products of other types too (a brand's or a line's) joins its one product of the requested type only
  when the whole library names no other of the brand's products of that type (LibraryRanges): the library names three
  Nexxus shampoos, so "Nexxus" next to one of them and a Nexxus conditioner is Nexxus' line; it names one Stratia
  exfoliant, so "Stratia" next to it and Stratia's moisturisers is that exfoliant, shown by its own name. Two specific
  names that are one name followed by the type's words or by their synonyms are one product ("Super Goop Unseen SPF"
  and "Supergoop! Unseen Sunscreen").
- A name the facts list knows as one product (engine.pipeline._known_products) is never made a line by longer names that
  only add words to it ("... SPF50+ PA++++"), and two such names are never one product.
- Without a requested type (ingredient-led requests read every type): a brand of one word written alone and with only
  its own type's words ("Zitsticka" and "Zitsticka patches"), next to a model of that type, is the brand's line, which
  joins none of its products; a line is left out of an ingredient answer, since its versions may differ.
- A product is never shown by its brand alone ("Skinceuticals" for its vitamin C serum), nor a line by its brand and a
  synonym of the type.

Names that name no one product, and models written without their brand (15 Oct 2026, the general-quality builder;
Claude's technical calls within the name-levels rules, reported to Noemi; found in the day's answers):
- A name giving two or more models ("JBL Flip 4, 5, or 6", "6 or 7 quart bowl lift Kitchen Aid": _gives_alternatives)
  names no one product: it is a group of its own, flagged generic, and joins nothing. The JBL Flip 4 had held the Flip
  5's mentions through it.
- So is a kind the whole library writes only after two or more makers' names (LibraryRanges.generic: "SA cleanser" after
  CeraVe's, COSRX's and Clinique's), whichever makers an answer's threads name: a bare type-word name never joins a
  brand's product, so it never joins two brands' products into one (CeraVe's and COSRX's SA cleansers had been one
  product through it, by the facts entry its name then found). The answers never rank such a group, nor list it as a
  brand or a line (engine/pipeline.py).
- A price put in front of the requested type's words alone ("$30 rice cooker", "£20 kettle"; 19 Oct 2026, the final
  review had shown "$30 rice cooker" under Also worth a look) is a budget a writer names, not a maker's product:
  flagged generic too. A price before a maker ("$150 Ninja") is that maker's mention, and a number inside a name
  ("Zojirushi NS-ZCC10", "30 cm Tefal pan") is no price. A name of descriptions alone ("basic", "the old one":
  _DESCRIPTIONS), which the final review had shown as "Basic e-reader line", is no product either: it joins the one
  brand's name that holds it here ("Kindle Basic", when "Kindle" is written alone too), else it is generic too.
- A model's one-word name written without its brand ("wave", "squeeze", "Mobius") is that name with a brand before it
  ("Leatherman Wave", "Sawyer Squeeze", "Audeze Mobius"; _add_brands_before): each had been a pick or a skip of its own
  beside it. A name of two words or more already fitted so ("Flip 5" and "JBL Flip 5"). Not when two makers' names end
  with it: it fits two products, so it is loose, as any such name.
- A name ending in "line" or "series" is the name before it (engine.match_products.LINE_WORDS: "Verb Ghost line" is
  grouped as "Verb Ghost" is, and had been shown beside "Verb Ghost Shampoo").
From two product researchers' lists of shown names, the same day:
- A shop is no maker (config.SHOPS): where a product was bought is no part of its name ("Hisense model from Costco" is
  Hisense's; engine.match_products.product_words), and a shop's name with nothing of a maker's own after it ("Costco
  sheets", "Target bath towel", "Olive Young patches") names no one product. A shop's own brand has its own name
  ("Kirkland").
- A brand's initials written in capitals at a name's start are the brand, when one name here has them ("AG hoodie" is
  American Giant's: _expand_initials).
- A brand is shown as its maker writes it (maker_spelling: "Philips Avent", not writers' "Phillips Avent"), and a name
  the price or facts list writes is shown as it writes it ("Mad Hippie Vitamin C Serum").

The name shown: the most complete name (the most words) among the names written at least half as often as the
group's most written name; on a tie, the one written more often. So "Sunday Riley water cream" (once) beats
"Sunday Riley" (twice), but "Timemore C2 with titanium coated burrs" (once) doesn't beat "Timemore C2" (24 times).
Then, brand first: if another name of the group is that name with words added at its start ("1Zpresso JX Pro"
for "JX Pro"), the most often written of those is shown instead. If none is, but a longer name has it after a brand
(words written on their own as a name in the same category, such as "Fellow"), the brand goes before it: "Fellow
Stagg" for a group mostly written "Stagg" that also holds "Fellow Stagg EKG" (10 Oct 2026). A size or a colour before
it ('12"') is never written alone, so it is never taken for a brand. When the brand and the name together are another
group's name, the group's own shortest name that starts with both is shown ("Fellow Stagg EKG"), so no two groups
share a name or a key. Of the spellings of that name, one that says its
words as they are is shown ("House of Hur Weightless Sun Fluid", not "House of Hurr Weightless Sunscreen", which a
short name writes out), then the most complete as written ("The Ordinary" rather than "TO"), then the most common,
then one with capitals.

The key is the category and the words of the name shown, such as "skincare:cerave renewing sa cleanser". The
same mentions, in any order, give the same groups and keys.

Two more steps happen only when the name is shown to a shopper (engine/pipeline.py calls them; Noemi's decisions of
9 Oct 2026). Grouping itself keeps the name above.
- uk_name: the brand the UK knows a product by (config.UK_BRAND_NAMES): "Sage Smart Grinder Pro", not "Breville".
- brand_pick_name: a brand or line ranked as a pick says so: "Lodge cast iron skillet line" (Noemi's wording of
  12 Oct 2026; it was "Lodge (their cast iron skillets)").
"""

import re
import threading
import time
from array import array
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from functools import cache, lru_cache

from engine.config import (
    BRAND_MODEL_GENERIC_WORDS, BRAND_PICK_NAME, MAKER_SPELLINGS, OTHER_TYPE_WORDS, PRODUCT_TYPE_PLURALS,
    PRODUCT_TYPE_SHOWN, PRODUCT_VARIANT_WORDS, SHOPS, TYPE_SYNONYMS, UK_BRAND_NAMES,
)
from engine.extract import CheckResult
from engine.memo import Table, register
from engine.match_products import (
    AND, DEFAULT_ALIASES, KIND_WORDS, PACK_SIZE, Aliases, _cannot_match, _could_be_in, _features, _runs, _slip_keys,
    candidate_pairs, comparable, forget_names,
    held_back_word, join_split_words, known_aliases, match_candidates_and_open, normalize_name, own_words, plain_words,
    product_words, same_words, same_words_looked_at, spell_out, written_alike,
)

# Words that never tell two products apart, so a loose name equal to a product's name but for them names that product
# (step 5): "Cetaphil gentle cleanser" is the Cetaphil Gentle Skin Cleanser, not its Gentle Foaming Cleanser.
UNTELLING_WORDS = frozenset({"skin"})
# Words at a brand pick's name's end that say nothing about it ("aveeno one", "Haden brand"): left out of its shown name.
# Also a line written as a line ("Verb Ghost line", "Verb Ghost product line", 15 Oct 2026): the pick says "line" once.
TRAILING_FILLER = frozenset({"one", "ones", "brand", "line", "lines", "series", "product", "products"})


@dataclass(frozen=True)
class ProductMention:
    """One product named in one comment: what grouping needs from a kept ExtractedMention."""

    thread_id: str
    comment_id: str
    product: str  # the name as the AI wrote it
    category: str  # skincare, kitchen or other
    stance: str  # recommend, warn or neutral
    # The type the AI gave the product (instructions v6, such as "electric kettle"); None in older extractions.
    # Extra information, not part of which mention this is: compare=False keeps it out of equality and hashing, so
    # a mention looked up without its type (as the pipeline does) still finds its group.
    product_type: str | None = field(default=None, compare=False)
    # The mention's supporting quote (checked word for word at extraction), extra information like the type: the
    # pipeline reads it to tell whether a mention the AI typed as another type still names the requested one (13 Oct
    # 2026). "" when not given.
    quote: str = field(default="", compare=False)


@dataclass
class ProductGroup:
    """Every mention of one product, across threads."""

    key: str  # the category and the shown name's words: "skincare:cerave renewing sa cleanser"
    name: str  # the name to show
    category: str
    mentions: list[ProductMention] = field(default_factory=list)
    # True when the name is a brand or product line that fits more than one product ("CeraVe", "Lodge cast iron"):
    # its mentions can't count for any one product.
    loose: bool = False
    # True when the name names no one product (15 Oct 2026; "Names that name no one product" in the module docstring): a
    # kind written without a maker ("SA cleanser") or two models at once ("JBL Flip 4, 5, or 6"). Such a group is also
    # loose; it joins nothing, and answers never rank it, nor list it as a brand or a line.
    generic: bool = False
    # A brand's or a line's names without the requested type's words, each as its words ("ll bean" for "LL Bean
    # sheets"), in one request (15 Oct 2026): the brand rules (engine/pipeline.py) read them as the brand's names
    # too, so a line its writers always write with the type's words still has its brand's products.
    bases: tuple[str, ...] = ()

    @property
    def names(self) -> Counter:
        """How often each name was written."""
        return Counter(m.product for m in self.mentions)

    @property
    def stances(self) -> Counter:
        """How many mentions recommend, warn or are neutral."""
        return Counter(m.stance for m in self.mentions)


def mentions_from_checked(checked: dict[str, CheckResult]) -> list[ProductMention]:
    """The kept mentions of checked extractions ({thread id: CheckResult}, from engine.extract.load_checked)."""
    return [
        ProductMention(thread_id, m.comment_id, m.product, m.category, m.stance, m.product_type, m.quote)
        for thread_id, result in checked.items()
        for m in result.kept
    ]


Words = tuple[str, ...]


def group_of(groups: list[ProductGroup]) -> dict[ProductMention, ProductGroup]:
    """Each mention's group, so the pipeline can give every mention its product key and shown name."""
    return {m: g for g in groups for m in g.mentions}


def group_products(mentions: list[ProductMention], aliases: dict[str, Aliases] | None = None,
                   product_type: str | None = None, index: Mapping[str, "NameIndex"] | None = None,
                   known: Mapping[str, Iterable[Words]] | None = None,
                   ranges: "LibraryRanges | None" = None) -> list[ProductGroup]:
    """The mentions gathered into product groups, biggest first (then by key).

    `aliases` is {category: known short names}; by default, the shipped list (engine/data/product_aliases.json).
    `product_type`: the requested type of product, when grouping for one request (engine/pipeline.py): a name made of
    another name and that type's words then names what that name names, in that type (the module docstring's "In one
    request"). None groups names alone, as for the whole library. `index`: {category: NameIndex} of the library the
    mentions come from (library_name_index, with the same short names), whose pairs of names stand in for working
    them out again; the groups are the same with it or without. `known`: {category: [words]}, the names the facts list
    knows as one product each (engine.pipeline._known_products; 14 Oct 2026): such a name is never a line, and two of
    them are never one product ("Name levels" in the module docstring). `ranges`: what the whole library names of each
    brand's products (LibraryRanges, library_ranges): a name that fits products of other types here too joins its one
    product of the requested type only when the library names no other of its products of that type ("Name levels").
    """
    aliases = known_aliases() if aliases is None else aliases
    by_category: dict[str, list[ProductMention]] = defaultdict(list)
    for m in mentions:
        by_category[m.category].append(m)
    groups = [g for category, ms in by_category.items()
              for g in _group_category(category, ms, aliases.get(category, {}), product_type,
                                       (index or {}).get(category), frozenset((known or {}).get(category, ())),
                                       ranges)]
    if product_type:
        groups = [_named_as_another_thing(g, product_type) for g in groups]
    return sorted(groups, key=lambda g: (-len(g.mentions), g.key))


# The words a product's own name can end with to say it is that thing, not the product it goes with (config.
# OTHER_TYPE_WORDS): since 18 Oct 2026 (the ws-names builder) only "blades", a pack of a razor's, a utility knife's or a
# saw's blades. A name ending in the other words is often the product itself, and its type is the AI's to say: the Boos
# Block is a cutting board, Peak Design's Travel Bag a backpack, PowerBlocks dumbbells, Case a knife maker, and a name
# ending in "blade" alone one product ("one blade" is Philips' OneBlade shaver, a "fixed blade" a knife); the rule of 17
# Oct had left them all out of their own answers.
_NAMED_THING_WORDS = frozenset({"blades"})


def _named_as_another_thing(group: ProductGroup, product_type: str) -> ProductGroup:
    """The group, with its mentions typed as the thing its every name says it is (17 Oct 2026, the ws-names builder;
    the decided rule of 10 Oct 2026 that what holds, covers, sharpens or refills a product never counts for it,
    config.OTHER_TYPE_WORDS): "Derby blades" in a razor answer is razor blades, whatever type the AI gave it, and the
    answer leaves it out as another type (it had been the day's second razor pick twice). Only when every name's last
    word is "blades" (_NAMED_THING_WORDS), not after "with" ("with spare blades" says what a razor comes with), and not a
    word of the requested type's own names ("razor blades" asked for)."""
    endings = {_last_word(name) for name in group.names}
    if len(endings) != 1:
        return group
    ending = next(iter(endings))
    singular = ending.removesuffix("s")
    if ending not in _NAMED_THING_WORDS or singular in _own_words_of_type(product_type):
        return group
    if any(re.search(r"\bwith\s+(?:\S+\s+){0,2}\S+$", name.lower()) for name in group.names):
        return group
    thing = f"{product_type} {singular}"
    return ProductGroup(group.key, group.name, group.category,
                        [replace(m, product_type=thing) for m in group.mentions], group.loose, group.generic,
                        group.bases)


def _last_word(name: str) -> str:
    words = plain_words(name)
    return words[-1] if words else ""


@lru_cache(maxsize=1024)
def _own_words_of_type(product_type: str) -> frozenset[str]:
    """The words of a type's own names, singular: its name's and, for module 1's types, its keywords' ("stand" of a stand
    mixer, "set" of "dumbbell set")."""
    from engine.query import PRODUCT_TYPES

    names = [product_type] + [k for p in PRODUCT_TYPES if p.name == product_type for k in p.keywords]
    return frozenset(w.removesuffix("s") for name in names for w in plain_words(name))


class NameIndex:
    """The pairs of names the quick look leaves (engine.match_products.match_candidates_and_open), among all the names
    of one category of a library's mentions and their names without each product type's words (their bases): worked
    out once for the library, so a request's grouping takes its own names' pairs from it instead of working them out
    again (latency, 13 Oct 2026: that was half of grouping, and grouping a third of a fresh answer).

    Kept small since 15 Oct 2026 (the live site ran out of memory at 2 GiB): with ~1,950 threads the index held 3.6
    million candidate links and 3.55 million pairs the quick look leaves, as sets of names, about 470 MB. Now each name
    is a number, its candidates an array of numbers, and a byte for each says whether the quick look leaves the pair
    with this name first (about 25 MB). A request's pairs are read from them (among): the same as before.

    Grows and shrinks in place since 1 Dec 2026 (F2, library-in-place): the live site made the whole index again each
    time its library changed, about two minutes for the general category. Whether the quick look leaves a pair depends
    on the two names alone, so a name that comes in only needs its pairs with the names already here and the other new
    ones (_pairs_with), and a name that goes only takes its links with it. Each name counts its references (`change`):
    one name can be held by several threads, or be a name of its own and the base of another, and it goes with the last.
    The pairs are those a fresh index of the same names makes, in every category (engine/tests/test_library_in_place.py)."""

    def __init__(self, names: Iterable[Words]):
        self._names: list[Words | None] = sorted(set(names))  # a name let go leaves a None, its place kept for the next
        self._number = {name: n for n, name in enumerate(self._names)}
        self._links = [array("I") for _ in self._names]  # each name's candidates, by number
        self._ways = [bytearray() for _ in self._names]  # for each, whether the quick look leaves (this name, it)
        for i, j, forth, back in candidate_pairs(self._names):
            self._links[i].append(j)
            self._ways[i].append(forth)
            self._links[j].append(i)
            self._ways[j].append(back)
        # How many things hold each name, one each to start with (hold_as). A name goes when its last holder lets go.
        self._refs = array("I", [1] * len(self._names))
        self._free: list[int] = []  # places let go, taken again by the next names to come in
        self._changing = threading.RLock()  # a change and a request's reading of the pairs never overlap

    @property
    def candidates(self) -> Mapping[Words, set[Words]]:
        """{name: the names it could match}, every name of the index's (as match_candidates_and_open gives them)."""
        return _Candidates(self)

    def among(self, names: list[Words]) -> tuple[dict[Words, set[Words]], set[tuple[Words, Words]]] | None:
        """match_candidates_and_open(names), from the index: the candidates among `names`, and the pairs among them,
        in order, the quick look leaves (all a request's grouping asks about); None when a name isn't in the index (a
        type the open model named has bases of its own)."""
        with self._changing:
            number = self._number
            if not all(name in number for name in names):
                return None
            wanted = {number[name]: name for name in names}
            candidates: dict[Words, set[Words]] = {}
            open_pairs: set[tuple[Words, Words]] = set()
            for name in dict.fromkeys(names):
                n, found = number[name], set()
                for other_number, way in zip(self._links[n], self._ways[n]):
                    other = wanted.get(other_number)
                    if other is not None:
                        found.add(other)
                        if way:
                            open_pairs.add((name, other))
                candidates[name] = found
            return candidates, open_pairs

    def hold_as(self, counts: Mapping[Words, int]) -> None:
        """Says how many things hold each name ({name: how many}, every name of the index's), where a name made of
        names held by several (a name of its own and the base of others) counts each."""
        with self._changing:
            for name, count in counts.items():
                self._refs[self._number[name]] = count

    def change(self, add: Mapping[Words, int], drop: Mapping[Words, int]) -> tuple[int, int]:
        """Takes `add`'s references to names and lets go of `drop`'s ({name: how many}): a name with none left goes (with
        its links), a name met for the first time comes in with its pairs. (How many names came in, how many went.)
        Refused with a ValueError, and nothing changed, when a name would be left with fewer than none."""
        with self._changing:
            net: dict[Words, int] = defaultdict(int)
            for name, count in add.items():
                net[name] += count
            for name, count in drop.items():
                net[name] -= count
            left: dict[Words, int] = {}
            for name, change in net.items():
                if change:
                    n = self._number.get(name)
                    left[name] = (self._refs[n] if n is not None else 0) + change
                    if left[name] < 0:
                        raise ValueError(f"the name index holds {name!r} fewer times than it was asked to let go of")
            gone = [name for name, count in left.items() if count == 0 and name in self._number]
            born = [name for name, count in left.items() if count > 0 and name not in self._number]
            for name, count in left.items():
                if count > 0 and name in self._number:
                    self._refs[self._number[name]] = count
            for name in gone:
                self._let_go(name)
            if born:
                places = [self._take_place(name, left[name]) for name in born]
                for i, j, forth, back in _pairs_with(self._names, places):
                    self._links[i].append(j)
                    self._ways[i].append(forth)
                    self._links[j].append(i)
                    self._ways[j].append(back)
            return len(born), len(gone)

    def _take_place(self, name: Words, refs: int) -> int:
        if self._free:
            n = self._free.pop()
            self._names[n], self._refs[n] = name, refs
        else:
            n = len(self._names)
            self._names.append(name)
            self._links.append(array("I"))
            self._ways.append(bytearray())
            self._refs.append(refs)
        self._number[name] = n
        return n

    def _let_go(self, name: Words) -> None:
        n = self._number.pop(name)
        for other, way in zip(self._links[n], self._ways[n]):  # every link is held by both of its names
            links, ways = self._links[other], self._ways[other]
            k = links.index(n)
            links[k], ways[k] = links[-1], ways[-1]  # the order of a name's candidates never matters
            links.pop()
            ways.pop()
        self._links[n], self._ways[n] = array("I"), bytearray()
        self._names[n], self._refs[n] = None, 0
        self._free.append(n)


class _Candidates(Mapping):
    """A NameIndex's candidates as a mapping, worked out from its arrays when asked."""

    def __init__(self, index: NameIndex):
        self._index = index

    def __getitem__(self, name: Words) -> set[Words]:
        index = self._index
        with index._changing:
            return {index._names[n] for n in index._links[index._number[name]]}

    def __iter__(self):
        with self._index._changing:
            return iter(list(self._index._number))

    def __len__(self) -> int:
        return len(self._index._number)

    def __contains__(self, name) -> bool:
        return name in self._index._number


def _pairs_with(names: list[Words | None], new: list[int]) -> Iterator[tuple[int, int, bool, bool]]:
    """Each pair of one of the names at the places `new` in `names` (a place let go holds None) with any other name that
    the quick look leaves one way round or both, once: (a new name's place, the other's, whether the quick look leaves
    the first before the second, and the second before the first). What candidate_pairs (engine.match_products) finds
    among all names, for the pairs with a name that has just come in, and no more of the library looked at than its
    words: the words of the new names, and for each the places of the names that hold it, are the only lists made.

    A pair is found from its shorter name's side (candidate_pairs' docstring), so a new name's pairs come from two sides.
    One: the names the new name could be found in, as candidate_pairs works them out for the name. Two: the names that
    could be found in the new name, which candidate_pairs finds from their own side; here from what any such name's
    first list needs of the new name (its first word, as written or with a slip, or a run of its words written as one),
    over every name's first word. Both are more than the pairs; the quick look then settles each, both ways round, so
    the pairs are exactly those it leaves."""
    features = {i: _features(names[i]) for i in new}
    wanted_words: set[str] = set()  # the words whose names are listed
    wanted_start: set[tuple[str, int]] = set()  # the (first letter, length) of a slip of a first word
    wanted_length: set[tuple[str, int]] = set()  # the same, of any word
    in_new_names: set[str] = set()
    for i in new:
        f = features[i]
        in_new_names.update(names[i])
        for k, word in enumerate(dict.fromkeys(f.without_and if f.has_and else names[i])):
            wanted_words.add(word)
            (wanted_start if k == 0 and not f.has_and else wanted_length).update(_slip_keys(word))
        wanted_words |= f.runs
    by_word: dict[str, set[int]] = defaultdict(set)
    by_length: dict[tuple[str, int], set[int]] = defaultdict(set)
    by_start: dict[tuple[str, int], set[int]] = defaultdict(set)
    first_word: dict[str, list[int]] = defaultdict(list)  # a first word -> the names whose first list is of it
    first_words: dict[tuple[str, int], set[str]] = defaultdict(set)  # a first word's letter and length -> those words
    by_run: dict[str, list[int]] = defaultdict(list)  # a word of a new name -> the names with a run written as it
    nothing_to_tell_by: list[int] = []  # an "and" alone: every name is one of its candidates
    for j, name in enumerate(names):
        if name is None:
            continue
        bare = tuple(w for w in name if w != AND) if AND in name else name
        for word in name:
            if word in wanted_words:
                by_word[word].add(j)
            key = (word[:1], len(word))
            if key in wanted_length:
                by_length[key].add(j)
        for word in {*name[:1], *bare[:1]}:
            key = (word[:1], len(word))
            if key in wanted_start:
                by_start[key].add(j)
        if not bare:
            nothing_to_tell_by.append(j)
        else:
            first_word[bare[0]].append(j)
            first_words[(bare[0][:1], len(bare[0]))].add(bare[0])
        if len(name) > 1:
            for run in _runs(name):
                if run in in_new_names:
                    by_run[run].append(j)
    done: set[int] = set()
    for i in new:
        name, f = names[i], features[i]
        words = list(dict.fromkeys(f.without_and if f.has_and else name))
        if not words:
            found: set[int] = {j for j, other in enumerate(names) if other is not None}
        else:
            lists = sorted((_could_be_in(word, k == 0 and not f.has_and, by_word, by_start, by_length)
                            for k, word in enumerate(words)), key=lambda parts: sum(map(len, parts)))
            found = set().union(*lists[0])
            for parts in lists[1:]:
                found = {j for j in found if any(j in part for part in parts)}
            for run in f.runs:
                found |= by_word.get(run, set())
        found.update(nothing_to_tell_by)
        for word in set(name):
            found.update(first_word.get(word, ()))
            found.update(by_run.get(word, ()))
        keys = {(w[:1], len(w)) for w in name}
        for letter, size in keys:  # a first word that could be a slip of one of the new name's words
            for near in (size - 1, size, size + 1):
                for head in first_words.get((letter, near), ()):
                    if not keys.isdisjoint(_slip_keys(head)):
                        found.update(first_word[head])
        found.discard(i)
        found -= done
        for j in sorted(found):
            other = names[j]
            forth, back = not _cannot_match(name, other), not _cannot_match(other, name)
            if forth or back:
                yield i, j, forth, back
        done.add(i)


# PROPOSED (F2, 1 Dec 2026): a category's index is made again, not changed in place, when the names coming in and going out
# (the names and their bases) are more than this share of the names it holds. Measured on the frozen library of 30 Nov 2026,
# the general category (35,600 names and bases), on Noemi's computer: made whole, 36 s (14.5 s for the bases, 21.6 s for the
# pairs); changed in place, each name that comes in costs 5 to 9 ms (141 names in 1.3 s, 907 in 5.2 s, 2,500 in 13.5 s,
# 6,710 in 35.7 s: 19% of the names) and each name that goes about 2 ms. So in place wins up to about a fifth of the
# category's names; 12% keeps it well ahead (about 23 s against 36 s), and past it the index is made again when next
# asked: the certain way, which is also what the first answer after a start does.
NAME_INDEX_REBUILD_SHARE = 0.12
# A change of this many names and bases or fewer is made in place whatever the category's size (a small category's share
# is a few names, and in place costs about a second on the largest).
NAME_INDEX_ALWAYS_IN_PLACE = 300


@dataclass(frozen=True)
class NamesWork:
    """What a change to a LibraryNameIndex took (LibraryNameIndex.update)."""

    names_in: int  # names that came into the indexes made (a base counts with the names it comes from)
    names_out: int
    categories: tuple[str, ...]  # the categories whose index was made, and changed
    seconds: float


def _type_key(pair: tuple[str | None, int]) -> tuple[bool, str]:
    return pair[0] is not None, pair[0] or ""


def _freeze(counts: Mapping[str | None, int], pool: dict | None = None) -> tuple[tuple[str | None, int], ...]:
    """A name's mentions by the type the AI gave them (lowercase; None for no type), as a tuple in a fixed order."""
    pairs = tuple(sorted(counts.items(), key=_type_key))
    return tuple(pool.setdefault(pair, pair) for pair in pairs) if pool is not None else pairs


def _type_of(mention: ProductMention) -> str | None:
    """The type the AI gave a mention, as _ai_type and _module_one_type read it: lowercase, None for none."""
    return mention.product_type.strip().lower() if mention.product_type else None


def library_name_index(mentions: Iterable[ProductMention],
                       aliases: dict[str, Aliases] | None = None) -> "LibraryNameIndex":
    """{category: NameIndex} for a library's mentions: every name, as grouping reads it (product_words, with these
    short names: the shipped list by default), and its base in each of module 1's first product types and in each type
    of the taxonomy (engine/data/product_types.json) of the name's own category (14 Oct 2026: its base in all 351 of
    the taxonomy's types had made the index seven times slower). A request of a taxonomy type grouping the names of
    another category works their pairs out itself (NameIndex.among: a base not in the index), as for a type the open
    model named. Each category's NameIndex is made when a grouping first asks for it (LibraryNameIndex).

    It also keeps, for each name, how many of its mentions the AI gave each type, so that threads coming in and going out
    change it in place (LibraryNameIndex.update) and what the library names of each brand's products can be read from it
    (library_ranges_from)."""
    from engine.query import FIRST_PRODUCT_TYPES, PRODUCT_TYPES  # here: engine.query's own imports reach this module

    aliases = known_aliases() if aliases is None else aliases
    counts: dict[str, dict[Words, dict[str | None, int]]] = defaultdict(dict)
    in_threads: Counter = Counter()
    pool: dict[str, str] = {}  # one string a word, shared by the names of this index (sys.intern would keep them for ever)
    for m in mentions:
        in_threads[m.thread_id] += 1
        words = tuple(pool.setdefault(w, w) for w in product_words(m.product, aliases.get(m.category, {})))
        if words:
            kinds = counts[m.category].setdefault(words, {})
            kind = _type_of(m)
            kinds[kind] = kinds.get(kind, 0) + 1
    first = [(_type_words(p.name), _type_phrases(p.name)) for p in FIRST_PRODUCT_TYPES]
    more: dict[str, list[tuple[frozenset[str], tuple[Words, ...]]]] = defaultdict(list)
    for p in PRODUCT_TYPES[len(FIRST_PRODUCT_TYPES):]:
        more[p.category].append((_type_words(p.name), _type_phrases(p.name)))
    forget_names()  # 5 Nov 2026: the words worked out of every name here are not needed again (match_products.forget_names)
    pairs: dict = {}  # the same pair, and the same tuple of pairs, one object for every name that has it
    entries: dict = {}
    names = {category: {words: entries.setdefault(entry := _freeze(kinds, pairs), entry) for words, kinds in own.items()}
             for category, own in counts.items()}
    return LibraryNameIndex(names, {category: first + more[category] for category in names}, aliases,
                            lambda category: first + more[category], in_threads)


class LibraryNameIndex(Mapping):
    """{category: NameIndex} of a library's names (library_name_index), each category's made the first time a grouping
    of its names asks for it, and kept (15 Oct 2026: made all at once, on the first answer whatever it asked, it was most
    of getting ready on the live site, two thirds of it the general category's ~22,000 names and bases). A grouping
    holding even a few of a category's names makes that category's (a skincare answer whose threads name a general
    product makes the general one). A category with no names has none (get gives None).

    Since 1 Dec 2026 (F2, library-in-place) it follows the library as threads come in and go out (`update`): the
    mentions' names are counted, and the NameIndex of a category already made is changed in place (NameIndex.change)
    rather than made again, a name held once for itself and once for each name it is the base of."""

    def __init__(self, names: dict[str, "set[Words] | dict[Words, tuple]"],
                 types: dict[str, list[tuple[frozenset[str], tuple[Words, ...]]]], aliases: dict[str, Aliases] | None = None,
                 types_of=None, in_threads: Counter | None = None):
        # {category: {a name: its mentions by the AI's type, ((type or None, how many), ...)}}; a set of names counts each
        # as one mention without a type.
        self._names = {category: own if isinstance(own, dict) else {words: ((None, 1),) for words in own}
                       for category, own in names.items()}
        self._types = types  # {category: the types whose bases its index holds}
        self._types_of = types_of  # a category's types when it has none yet (a category that comes in later)
        self._aliases = aliases
        self._in_threads: Counter = Counter() if in_threads is None else in_threads  # thread id -> its mentions held
        self._made: dict[str, NameIndex] = {}
        self._finders: dict[str, _BasesOf] = {}
        self._building: dict[str, threading.Lock] = {}  # a category -> the lock of whoever is making its index
        # What came in and went out of the names of a category whose index is being made, to be put to it when it is made:
        # [(references taken, references let go of), ...] (`update`).
        self._waiting: dict[str, list[tuple[Counter, Counter]]] = {}
        self._lock = threading.RLock()  # held only for a moment at a time, never while an index is made

    def __getitem__(self, category: str) -> NameIndex:
        made = self._made.get(category)
        if made is None:
            if category not in self._names:
                raise KeyError(category)  # a category without names: Mapping.get gives None
            with self._building_lock(category):  # one asker makes it; the others wait for it, as always
                made = self._made.get(category)
                if made is None:
                    made = self._make(category)
        return made

    def _building_lock(self, category: str) -> threading.Lock:
        with self._lock:
            return self._building.setdefault(category, threading.Lock())

    def _make(self, category: str) -> NameIndex:
        """A category's index, made from its names (minutes on the live site for the general category) without the index's
        lock held: a change that comes meanwhile (`update`, at the keep-warm ping) doesn't wait for it. It is told to
        `_waiting`, and the index made takes it in before it is shown to anyone (F2, 1 Dec 2026)."""
        with self._lock:
            if category not in self._names:
                raise KeyError(category)
            own = dict(self._names[category])
            self._waiting[category] = []
            finder = self._finder(category)
        try:
            held = Counter()
            for words in own:
                held[words] += 1
                for base in finder.of(words):
                    held[base] += 1
            made = NameIndex(held)
            made.hold_as(held)
            forget_names()  # 5 Nov 2026: the features of every name of the category are not needed again
            with self._lock:
                try:
                    for taking, letting_go in self._waiting.pop(category):
                        made.change(taking, letting_go)  # what came and went while it was being made
                    in_step = True
                except ValueError:  # the counts disagree with the names: made again, from the names as they are now
                    in_step = False
                if in_step:
                    if category not in self._names:
                        raise KeyError(category)  # its last names went meanwhile: it has none
                    self._made[category] = made
                    return made
        finally:
            with self._lock:
                self._waiting.pop(category, None)
        return self._make(category)

    def __contains__(self, category) -> bool:
        return category in self._names

    def __iter__(self):
        return iter(list(self._names))

    def __len__(self) -> int:
        return len(self._names)

    @property
    def threads(self) -> dict[str, int]:
        """{thread id: how many of its mentions the index holds}: what a library's index can be checked against after
        threads came and went (a thread's mentions are held whether or not their names say anything)."""
        with self._lock:
            return {tid: n for tid, n in self._in_threads.items() if n}

    def _finder(self, category: str) -> "_BasesOf":
        found = self._finders.get(category)
        if found is None:
            if category not in self._types:
                self._types[category] = self._types_of(category)
            found = self._finders[category] = _BasesOf(self._types[category])
        return found

    def update(self, added: Iterable[ProductMention], removed: Iterable[ProductMention]) -> NamesWork:
        """The mentions of threads that came into the library and of those that went out. A name that no mention holds
        any more goes from its category's index (with the bases only it gave), a new name comes in with its pairs, and
        a name still held only has its count of mentions changed. A category whose index isn't made yet is made later from
        what is left. A mention taken out that was never put in is refused (ValueError) with nothing changed: the caller
        makes the index again."""
        started = time.perf_counter()
        pool: dict[str, str] = {}
        delta: dict[tuple[str, Words], dict[str | None, int]] = {}
        in_threads: Counter = Counter()
        for sign, group in ((1, added), (-1, removed)):
            for m in group:
                in_threads[m.thread_id] += sign
                words = tuple(pool.setdefault(w, w) for w in product_words(
                    m.product, (known_aliases() if self._aliases is None else self._aliases).get(m.category, {})))
                if words:
                    kinds = delta.setdefault((m.category, words), {})
                    kind = _type_of(m)
                    kinds[kind] = kinds.get(kind, 0) + sign
        with self._lock:
            if any(self._in_threads[tid] + change < 0 for tid, change in in_threads.items()):
                raise ValueError("a mention taken out of the library's names was never put in")
            changes = []
            for (category, words), kinds in delta.items():
                old = self._names.get(category, {}).get(words)
                merged = dict(old or ())
                for kind, change in kinds.items():
                    left = merged.get(kind, 0) + change
                    if left < 0:
                        raise ValueError("a mention taken out of the library's names was never put in")
                    if left:
                        merged[kind] = left
                    else:
                        merged.pop(kind, None)
                new = _freeze(merged) if merged else None
                if new != old:
                    changes.append((category, words, old, new))
            self._in_threads.update(in_threads)
            for tid in [tid for tid, n in self._in_threads.items() if n <= 0]:
                del self._in_threads[tid]
            taking: dict[str, Counter] = defaultdict(Counter)
            letting_go: dict[str, Counter] = defaultdict(Counter)
            for category, words, old, new in changes:
                own = self._names.setdefault(category, {})
                if new is None:
                    del own[words]
                else:
                    own[words] = new
                if (old is None) != (new is None) and (category in self._made or category in self._waiting):
                    held = taking[category] if old is None else letting_go[category]
                    held[words] += 1
                    for base in self._finder(category).of(words):
                        held[base] += 1
            came, went, made = 0, 0, []
            for category in sorted({*taking, *letting_go}):
                if category in self._waiting and category not in self._made:
                    self._waiting[category].append((taking[category], letting_go[category]))  # when it has been made
                    continue
                held = len(self._made[category]._number)
                changing = len(taking[category]) + len(letting_go[category])
                if changing > max(NAME_INDEX_ALWAYS_IN_PLACE, NAME_INDEX_REBUILD_SHARE * held):
                    del self._made[category]  # most of it is new: made again from what is left, when next asked
                    continue
                try:
                    n_in, n_out = self._made[category].change(taking[category], letting_go[category])
                except ValueError:  # the counts disagree with the index: it is made again when next asked
                    self._made.pop(category, None)
                    continue
                came, went = came + n_in, went + n_out
                made.append(category)
            for category in {category for category, *_ in changes}:
                if not self._names.get(category):
                    self._names.pop(category, None)  # a category with no names has none
                    self._made.pop(category, None)
                    self._finders.pop(category, None)
            if made:
                forget_names()  # as when an index is made: the words and features of the names asked about
            return NamesWork(came, went, tuple(made), time.perf_counter() - started)


def library_ranges_from(index: LibraryNameIndex) -> "LibraryRanges":
    """The LibraryRanges library_ranges makes of the mentions an index counts: each name of two or more words with the one
    of module 1's types most of its mentions are of, and every name with the type the AI gave most of its mentions, in
    the order library_ranges makes them (categories and names sorted), since a name is asked in that order. Made from
    the counts the index keeps in place, so a library that follows its threads need not read every mention again."""
    names: dict[str, dict[str, list[tuple[Words, str]]]] = defaultdict(lambda: defaultdict(list))
    every: dict[str, dict[Words, str | None]] = defaultdict(dict)
    with index._lock:
        for category in sorted(index._names):
            for words, kinds in sorted(index._names[category].items()):
                every[category][words] = _ai_type_of(kinds)
                own = _module_one_type_of(kinds) if len(words) > 1 else None
                if own is not None:
                    names[category][words[0]].append((words, own))
    return LibraryRanges({category: dict(firsts) for category, firsts in names.items()}, dict(every))


class _BasesOf:
    """A category's types, tabled so that one name's bases can be asked at a time (_bases asks them all)."""

    def __init__(self, types: list[tuple[frozenset[str], tuple[Words, ...]]]):
        self._types = types
        self._holding: dict[str, list[int]] = defaultdict(list)  # a type's word -> the types it is a word of
        self._by_start: dict[tuple[str, int], set[str]] = defaultdict(set)  # (first letter, length) -> the types' words
        self._with_phrases = []
        for number, (type_words, phrases) in enumerate(types):
            for word in type_words:
                self._holding[word].append(number)
                self._by_start[(word[:1], len(word))].add(word)
            if phrases:
                self._with_phrases.append(number)

    def of(self, words: Words) -> set[Words]:
        """The bases of one name (_bases)."""
        last = words[-1]
        alike = {word for size in (len(last) - 1, len(last), len(last) + 1)
                 for word in self._by_start.get((last[:1], size), ())
                 if word == last or written_alike([last], [word])}
        found: set[Words] = set()
        for number in sorted({n for word in alike for n in self._holding[word]} | set(self._with_phrases)):
            type_words, phrases = self._types[number]
            if base := _without_type_words(words, type_words, phrases):
                found.add(base)
        return found


def _bases(names: Iterable[Words], types: list[tuple[frozenset[str], tuple[Words, ...]]]) -> set[Words]:
    """Every name's base in each of these types (_without_type_words), asking each name only the types that can give it
    one (15 Oct 2026: with ~1,950 threads, asking all ~385 of the general category's types for each of its names was most
    of a cold first answer, and of getting ready). A name has a base in a type only when its last word is one of the
    type's words, as written or with a spelling slip (_is_type_word: a slip keeps the first letter and the length within
    one), or when the type has synonyms (_type_phrases: a few), which may end it: so those types alone are asked, and
    the bases are exactly those of asking every type."""
    finder = _BasesOf(types)
    found: set[Words] = set()
    for words in names:
        found |= finder.of(words)
    return found


class LibraryRanges:
    """What a whole library names of each brand's products, by type ("Name levels", 14 Oct 2026): whether it names two
    or more products of a type whose names start with a brand's (or a line's) name and don't match each other, as the AI
    typed most of their mentions. One answer reads a few dozen threads; the library shows a brand's range better than
    they do: its threads may name one Nexxus shampoo where the library names three. Built once for the library
    (library_ranges; engine.pipeline keeps it with the library), each brand and type worked out when first asked."""

    def __init__(self, names: Mapping[str, Mapping[str, list[tuple[Words, str]]]],
                 every_name: Mapping[str, Mapping[Words, str | None]] | None = None):
        self._names = names  # {category: {a name's first word: [(its words, its type), ...]}}
        self._asked: dict[tuple[str, Words, str], bool] = {}
        # {category: {every name's words: the type the AI gave most of its mentions, lowercase, or None}}: for brand
        # and generic (15 Oct 2026).
        self._every = every_name or {}
        self._index: dict[str, "_NamesOf"] = {}
        self._generic: dict[tuple[str, Words], bool] = {}
        self._brand: dict[tuple[str, str], bool] = {}

    def several(self, category: str, brand: Words, product_type: str) -> bool:
        """Whether the library names two or more of `brand`'s products of `product_type` in `category`. A name that adds
        only the type's words, their synonyms or words that never name a model ("Lumora shampoos", config.
        BRAND_MODEL_GENERIC_WORDS) is no product of its own."""
        key = (category, brand, product_type)
        found = self._asked.get(key)
        if found is None:
            generic = set(BRAND_MODEL_GENERIC_WORDS)
            type_words, phrases = _type_words(product_type), _type_phrases(product_type)
            products = set()
            for words, own in self._names.get(category, {}).get(brand[0], ()) if brand else ():
                if own != product_type or len(words) <= len(brand) or not _alike(words[:len(brand)], brand):
                    continue
                rest = (_without_type_words(words, type_words, phrases) or words)[len(brand):]
                if rest and not all(w in generic for w in rest):
                    products.add(words)
            found = self._asked[key] = len(products) > 1 and _fits_two_products(products)
        return found

    def _of(self, category: str) -> "_NamesOf":
        """The category's names, indexed once (latency, 15 Oct 2026: scanning every name with the same last word, for
        each name, had taken minutes over a whole library)."""
        found = self._index.get(category)
        if found is None:
            found = self._index[category] = _NamesOf(self._every.get(category, {}))
        return found

    def brand(self, category: str, word: str) -> bool:
        """Whether the library writes `word` as a brand's (15 Oct 2026): alone as a name, or first in two or more names
        that don't match each other; never a word that names no maker ("original", "vintage": config.
        BRAND_MODEL_GENERIC_WORDS), nor one without a letter (a size)."""
        key = (category, word)
        found = self._brand.get(key)
        if found is None:
            names = self._of(category)
            found = _could_be_a_maker(word) and (word in names.alone
                                                 or _fits_two_products(set(names.by_first.get(word, ()))))
            self._brand[key] = found
        return found

    def generic(self, category: str, words: Words) -> bool:
        """Whether a name names no one product (15 Oct 2026; "Names that name no one product" in the module docstring):
        the library writes it only after the names of two or more makers, each written alone as a name here, in names of
        its own type (as the AI typed most of their mentions) that add no model word ("SA cleanser", after "CeraVe" and
        "COSRX"; not "Soft Peel" after Aveline's name only), and never first in another name (a brand's or a line's). A
        maker and its line are one maker ("Dell XPS 9570" and "XPS 9570", "Milwaukee Sawzall" and "M12 Sawzall" when
        a name starts "Milwaukee M12"), and so are a name and its short form ("lulu" and "lululemon")."""
        key = (category, words)
        found = self._generic.get(key)
        if found is None:
            found = self._generic[key] = self._is_generic(category, words)
        return found

    def _is_generic(self, category: str, words: Words) -> bool:
        names = self._of(category)
        if not words or words in names.starts:
            return False
        types = self._every.get(category, {})
        makers: list[Words] = []
        for v, maker in names.ends.get(words, ()):
            if types.get(v) != types.get(words) or set(maker) & PRODUCT_VARIANT_WORDS:
                continue
            if not (_could_be_a_maker(maker[0]) and maker[0] in names.alone):
                continue
            if not any(_one_maker(maker, other, names.starts) for other in makers):
                makers.append(maker)
                if len(makers) > 1:
                    return True
        return False


class _NamesOf:
    """One category's names, indexed for LibraryRanges.brand and .generic: the words written alone as a name, the
    longer names by their first word, every start of a longer name (its first word or words), and for every end of a
    longer name (its last word or words) the names with it and the words before it."""

    def __init__(self, names: Iterable[Words]):
        self.alone: set[str] = set()
        self.starts: set[Words] = set()
        by_first: dict[str, list[Words]] = defaultdict(list)
        ends: dict[Words, list[tuple[Words, Words]]] = defaultdict(list)
        for words in names:
            if len(words) == 1:
                self.alone.add(words[0])
                continue
            by_first[words[0]].append(words)
            for k in range(1, len(words)):
                self.starts.add(words[:k])
                ends[words[k:]].append((words, words[:k]))
        self.by_first = dict(by_first)
        self.ends = dict(ends)


def _could_be_a_maker(word: str) -> bool:
    """A word that could be a maker's name: one with a letter that isn't a description (BRAND_MODEL_GENERIC_WORDS)."""
    return word not in _NOT_MAKERS and any(ch.isalpha() for ch in word)


_NOT_MAKERS = frozenset(BRAND_MODEL_GENERIC_WORDS)


def _one_maker(a: Words, b: Words, starts: set[Words] = frozenset()) -> bool:
    """Whether two makers' names, the words before one model's name, are one maker: written alike, one's words all
    among the other's (a maker and its line: "dell xps 15" and "xps"), one written before the other at the start of a
    name (`starts`: "ubiquiti unifi ..." makes UniFi Ubiquiti's line, "milwaukee m12 ..." M12 Milwaukee's), or one's
    first word the start of the other's ("lulu", "lululemon")."""
    if _alike(a, b) or set(a) <= set(b) or set(b) <= set(a) or a + b in starts or b + a in starts:
        return True
    x, y = sorted((a[0], b[0]), key=len)
    return len(x) >= 3 and y.startswith(x)


def library_ranges(mentions: Iterable[ProductMention], aliases: dict[str, Aliases] | None = None) -> LibraryRanges:
    """The LibraryRanges of a library's mentions: each name of two or more words, as grouping reads it (product_words,
    with these short names: the shipped list by default), with the one of module 1's types the AI gave most of its
    mentions (_module_one_type; a name with none, or a tie, is left out); and every name with the type the AI gave most
    of its mentions, in its own words (for brand and generic)."""
    aliases = known_aliases() if aliases is None else aliases
    by_name: dict[tuple[str, Words], list[ProductMention]] = defaultdict(list)
    for m in mentions:
        words = tuple(product_words(m.product, aliases.get(m.category, {})))
        if words:
            by_name[(m.category, words)].append(m)
    names: dict[str, dict[str, list[tuple[Words, str]]]] = defaultdict(lambda: defaultdict(list))
    every: dict[str, dict[Words, str | None]] = defaultdict(dict)
    for (category, words), ms in sorted(by_name.items()):
        every[category][words] = _ai_type(ms)
        own = _module_one_type(ms) if len(words) > 1 else None
        if own is not None:
            names[category][words[0]].append((words, own))
    return LibraryRanges({category: dict(firsts) for category, firsts in names.items()}, dict(every))


def _group_category(category: str, mentions: list[ProductMention], aliases: Aliases,
                    product_type: str | None = None, index: "NameIndex | None" = None,
                    known: frozenset[Words] = frozenset(),
                    ranges: LibraryRanges | None = None) -> list[ProductGroup]:
    """Steps 1 to 5 of the module docstring, for the mentions of one category; with the requested `product_type`, the
    steps of "In one request" too. `index`: the category's NameIndex, for the pairs of names that could match. `known`:
    the names the facts list knows as one product each, and `ranges` what the whole library names of each brand's
    products ("Name levels")."""
    type_words = _type_words(product_type)
    phrases = _type_phrases(product_type)
    by_words: dict[Words, list[ProductMention]] = defaultdict(list)  # step 1
    nameless: dict[str, list[ProductMention]] = defaultdict(list)  # filler words only
    for m in mentions:
        words = tuple(product_words(m.product, aliases))
        if words:
            by_words[words].append(m)
        else:
            nameless[m.product.strip().lower()].append(m)
    _expand_initials(by_words, type_words)
    # Names that name no one product (15 Oct 2026): two models at once, a shop's name with no maker's own after it, or
    # a kind the whole library writes only after two or more makers' names (`ranges`, LibraryRanges.generic); and since
    # 19 Oct 2026 a price put in front of the requested type's words alone ("$30 rice cooker": _a_price_point). Each is
    # a group of its own, joining nothing. A description alone ("basic": _only_a_description) is the brand's name that
    # holds it when the mentions write exactly one ("Kindle Basic"), else it is generic too (_attach_descriptions).
    generic = {w: by_words.pop(w) for w in sorted(by_words)
               if _gives_alternatives(w) or _a_shops_name(w) or _a_price_point(w, by_words[w], type_words)
               or (ranges is not None and ranges.generic(category, w))}
    _attach_descriptions(by_words, generic)

    names = sorted(by_words)
    # Words written alone as a name: brands, or lines writers name on their own ("Ballarini"). A name of one such word
    # and a kind of product matches a longer name that holds it later ("Zwilling/Ballarini non-stick pans"), as a
    # flavour wouldn't ("Chai shampoo"; engine.match_products.held_back_word, 13 Oct 2026).
    alone = {w[0] for w in names if len(w) == 1}
    # The name each name is, without the requested type's words (or their synonyms, config.TYPE_SYNONYMS) at its end:
    # "fellow" for "fellow kettle" in a kettle request, "lodge" for "lodge cast iron pan" in a cast iron skillet one
    # (None when it has none, or nothing else).
    bases = {w: _without_type_words(w, type_words, phrases) for w in names} if type_words else {}
    # Step 2. Only pairs that could match are compared (engine.match_products.match_candidates; latency, 12 Oct 2026):
    # every pair that matches is among them, in the same order as before.
    universe = names + sorted({b for b in bases.values() if b})
    found = index.among(universe) if index is not None else None
    candidates, open_pairs = found if found is not None else match_candidates_and_open(universe)
    matches = {w: [v for v in sorted(candidates[w]) if v in by_words and _matching(w, v, alone, open_pairs)]
               for w in names}
    _add_brands_before(matches, names, candidates, by_words, alone, type_words, category, ranges)
    spelling = {w: w for w in names}  # each name -> the first of its spellings
    for w in names:
        for v in matches[w]:
            if not _more_words(v, w) and not _more_words(w, v):
                _join(spelling, w, v)
    spellings: dict[Words, list[Words]] = defaultdict(list)
    for w in names:
        spellings[_root(spelling, w)].append(w)
    # In one request, a product of another of module 1's types (as the AI typed most of its mentions) is never one of
    # the products a name of the requested type fits, nor one it joins ("Name levels", 14 Oct 2026): "Stratia" in an
    # exfoliant answer is the Soft Touch AHA, whatever Stratia serum is named too.
    # A name some of whose mentions are of the requested type (a brand named for its skillets and its Dutch ovens) can
    # only mean, for those, a product of that type: the others' mentions leave the answer (engine.pipeline).
    of_another = {w: _of_another_type(by_words[w], product_type) for w in names} if product_type else {}
    requested_side = ({s: any(not _of_another_type([m], product_type) for w in ws for m in by_words[w])
                       for s, ws in spellings.items()} if product_type else {})

    def same_side(s: Words, v: Words) -> bool:
        return not product_type or not (requested_side[s] and of_another[v])

    # In one request: a name with the type's words fits, as its base, the longer names of products of the type (a.).
    # Never another way of writing the same brand and type ("TO sunscreens" for "TO sunscreen"), nor its own spellings.
    type_heads = type_words | {phrase[-1] for phrase in phrases}  # words that end a name of the type
    fits_as_base = {w: {v for v in sorted(candidates[base]) if v in by_words and v != w and _could_start(base, v)
                        and _matching(base, v, alone, open_pairs) and _more_words(v, base)
                        and _of_the_type(v, by_words[v], product_type, type_heads)
                        and not (bases.get(v) and _alike(bases[v], base))}
                    for w, base in bases.items() if base}
    plainly_longer = {s: {v for w in ws for v in matches[w] if _more_words(v, w) and same_side(s, v)}
                      for s, ws in spellings.items()}
    longer = {s: plainly_longer[s] | {v for w in ws for v in fits_as_base.get(w, ()) if _root(spelling, v) != s}
              for s, ws in spellings.items()}
    # What a name may join in step 4. A base that starts two or more other names here is a brand or a line ("Our Place"
    # before "Our Place titanium cookware" and "Our Place Titanium Always Pan Pro"): its name with the type's words that
    # fits one of them alone fits it by chance (the others are named another way), so it joins nothing by that alone.
    brand_bases = _brand_bases(bases, by_words)
    joinable = {s: plainly_longer[s] | {v for w in ws if bases.get(w) not in brand_bases
                                        for v in fits_as_base.get(w, ()) if _root(spelling, v) != s}
                for s, ws in spellings.items()}
    # Step 3. A name fitting no product of the requested type here, but two of other types, is still a brand's name:
    # loose, its line in this type, as before products of other types were set apart (a brand next to two of its
    # products of other types). `several`: the names that fit two or more products here, whatever their types.
    several = {s for s in spellings
               if product_type and _fits_two_products({v for w in spellings[s] for v in matches[w] if _more_words(v, w)})}
    loose = {s for s in spellings if _fits_two_products(longer[s]) or (not longer[s] and s in several)}
    # A brand with a range here: one of its own products (a name starting with the brand's, of any type) besides its name
    # with the type's words ("Nizoral conditioner" next to "Nizoral shampoo"), for step b. below.
    ranged = {s for s in spellings if product_type and any(
        len(v) > len(w) and _alike(v[:len(w)], w) and not (bases.get(v) and _alike(bases[v], w))
        for w in spellings[s] for v in matches[w] if _more_words(v, w))}
    # In one request, a brand written alone and with the type's words is its line (b.): loose, joining no model in 5.
    # So is a brand's name with the type's words when the brand (one word: a line's name may be one product's, "CeraVe
    # SA cleanser") starts two or more products' names of the type here, though never written alone ("Marlow pan"): it
    # says no more than the brand ("Name levels", 14 Oct 2026).
    own_lines, own_pairs = (set(), []) if type_words else _lines_of_their_own_types(spellings, spelling, by_words, known)
    lines = (_lines_of_the_type(spellings, spelling, longer, bases, by_words, product_type, candidates, ranged)
             | {s for s, ws in spellings.items()
                if all(bases.get(w) in brand_bases and len(bases[w]) == 1 for w in ws)}
             if type_words else own_lines)
    loose |= lines
    # A name that fits two or more products here only with those of other types counted ("Nexxus", next to one Nexxus
    # shampoo and a Nexxus conditioner in a shampoo answer) is a brand's or a line's: it joins its one product of the
    # requested type only when the whole library names no other of its products of that type (`ranges`, LibraryRanges;
    # a name with the type's words is judged by its base). Otherwise it is its line here and joins none: the library
    # names three Nexxus shampoos, but one Stratia exfoliant, so "Stratia" next to its moisturisers is the Soft Touch AHA.
    brands = {s for s in several if s not in loose}  # never the name a product is shown by
    if product_type and ranges is not None:
        ranged_in_library = {s for s in brands if not any(w in known for w in spellings[s]) and any(
            ranges.several(category, bases.get(w) or w, product_type.strip().lower()) for w in spellings[s])}
        loose |= ranged_in_library
        lines |= ranged_in_library
        brands -= ranged_in_library
    # A name the facts list knows as one product is never made a line by names that only add words after its own
    # ("Name levels"): "Anessa Perfect UV Sunscreen Skincare Milk" next to its "... SPF50+ PA++++" and its "... gold
    # bottle with blue cap" is that one sunscreen. Other names that fit it still count as products, as for any name.
    known_spellings = {s for s, ws in spellings.items() if any(w in known for w in ws)}
    for s in known_spellings:
        others = {v for v in longer[s] if not any(w in known and _alike(v[:len(w)], w) for w in spellings[s])}
        if not _fits_two_products(others):
            loose.discard(s)
            lines.discard(s)
    parent = {s: s for s in spellings}
    knows = {s: ({s} if s in known_spellings else set()) for s in spellings}  # each root -> the known names joined in it
    for s in spellings:  # step 4
        if s not in loose:
            for v in joinable[s]:
                if _root(spelling, v) not in loose:
                    a, b = _root(parent, s), _root(parent, _root(spelling, v))
                    if a != b and knows[a] and knows[b]:
                        continue  # two products the facts list knows apart are never one
                    _join(parent, s, _root(spelling, v))
                    joined = _root(parent, s)
                    knows[joined] = knows[a] | knows[b]
    # In one request, two specific names that are one name followed by the type's words or by their synonyms are one
    # product ("Super Goop Unseen SPF" and "Supergoop! Unseen Sunscreen" in a sunscreen answer): each says no more than
    # the other, so neither fits the other as a longer name (a. above). Loose ones are one line in _one_line_per_base.
    with_bases: dict[str, list[tuple[Words, Words]]] = defaultdict(list)  # a base's first letter -> (spelling, base)
    for s, ws in spellings.items():
        if s not in loose:
            for w in ws:
                if bases.get(w):
                    with_bases[bases[w][0][:1]].append((s, bases[w]))
    for pairs in with_bases.values():
        for i, (s, base) in enumerate(pairs):
            for t, other in pairs[i + 1:]:
                a, b = _root(parent, s), _root(parent, t)
                if a != b and not (knows[a] and knows[b]) and _alike(base, other):
                    _join(parent, s, t)
                    knows[_root(parent, s)] = knows[a] | knows[b]
    # Step 5, longer loose names first, so a shorter one sees whether each loose name it fits found its product: one
    # still loose counts as a product of its own, since it fits several.
    for s in sorted(loose - lines, key=lambda s: (-len(s), s)):
        products = {_root(parent, _root(spelling, v)) for v in longer[s]}
        if len(products) > 1:  # more than one: the one it names but for words like "skin", if there is exactly one
            named = [v for v in longer[s] if _root(spelling, v) not in loose
                     and any(_equal_but_untelling(v, w) for w in spellings[s])]
            products = {_root(parent, _root(spelling, v)) for v in named}
        if len(products) == 1:
            _join(parent, products.pop(), s)
    for a, b in own_pairs:  # without a requested type, a brand alone and with its own type's words are one line
        _join(parent, a, b)

    families: dict[Words, list[Words]] = defaultdict(list)  # each group's root -> the names judged together in it
    for s in spellings:
        families[_root(parent, s)].append(s)
    if type_words:  # in one request, a brand's lines with and without the type's words are one line
        families = _one_line_per_base(families, loose, spellings, bases)
    members = [({w: by_words[w] for s in ss for w in spellings[s]}, all(s in loose for s in ss)) for ss in families.values()]
    brand_names = {w for s in brands for w in spellings[s]}
    shown = [_shown_words(own if not type_words else _without_the_type(own, type_words, bases) if is_loose
                          else _without_brand_and_type(own, bases, brand_names))
             for own, is_loose in members]
    taken = set(by_words) | set(generic) | set(shown)  # names no group may take as its brand-first name: names already
    groups = []
    for (own, is_loose), words in zip(members, shown):
        with_brand = _with_brand_before(words, own, by_words, taken)
        if with_brand:
            taken.add(with_brand[0])
        line_bases = tuple(sorted({" ".join(bases[w]) for w in own if bases.get(w)})) if is_loose else ()
        groups.append(_make_group(category, own, is_loose, with_brand or (words, _shown_spelling(own[words], words)),
                                  bases=line_bases))
    groups += [ProductGroup(f"{category}:{name}", ms[0].product, category, list(ms), loose=True)
               for name, ms in nameless.items()]
    groups += [_make_group(category, {w: ms}, True, (w, _shown_spelling(ms, w)), generic=True)
               for w, ms in generic.items()]
    return groups


_SHOP_WORDS = tuple(sorted((tuple(shop.split()) for shop in SHOPS), key=len, reverse=True))


def _a_shops_name(words: Words) -> bool:
    """Whether a name starts with a shop's name (config.SHOPS: "Costco sheets", "Target bath towel", a bare "Costco";
    15 Oct 2026): a shop sells other makers' products, so its name says where a product was bought, not which one. A
    shop's own brand has a name of its own ("Kirkland sheets"), which isn't one of them."""
    return any(words[:len(shop)] == shop for shop in _SHOP_WORDS)


# A price in front of a name, as writers put what they paid or would spend: "$30 rice cooker", "£20 kettle", "30$
# blender", "30 dollar toaster". A weight in pounds is no price ("5 pound bag"), so only money's own words and signs.
_PRICE_FIRST = re.compile(r"\s*(?:[$£€]\s?\d|\d[\d.,]*\s?(?:[$£€]|dollars?|bucks?|quid|euros?)(?![a-z]))",
                          re.IGNORECASE)


# Words that describe a product without naming it (config.BRAND_MODEL_GENERIC_WORDS' descriptions, 10 Oct 2026).
_DESCRIPTIONS = frozenset({"restored", "vintage", "old", "older", "used", "new", "newer", "original", "any", "good",
                           "cheap", "basic", "big", "small", "large", "little"})


def _only_a_description(words: Words) -> bool:
    """Whether a name is only descriptions (19 Oct 2026, the round-3 names builder): a bare "basic" (29 mentions in the
    library's e-reader threads, writers saying which model of a brand they use) says which model of a brand its thread
    is about, not which brand, so it is no product's name (the final review showed it as "Basic e-reader line"). With
    a brand ("basic Kindle", "basic Sonicare") or a model, a description is part of a name."""
    return bool(words) and all(word in _DESCRIPTIONS for word in words)


def _left_after(name: Words, words: Words) -> list[str] | None:
    """The words of `name` left once each of `words` is taken out, or None when it lacks one."""
    rest = list(name)
    for word in words:
        if word not in rest:
            return None
        rest.remove(word)
    return rest


def _attach_descriptions(by_words: dict[Words, list[ProductMention]],
                         generic: dict[Words, list[ProductMention]]) -> None:
    """Moves each name of descriptions alone (_only_a_description) to the one name here that holds its words and a
    brand's, written alone as a name here as well: "basic" is "Kindle Basic" when the mentions write "Kindle Basic"
    (and "Kindle", alone) and no other brand's "basic" (the e-reader threads' 29 "basic"; the same rule as a model's
    one-word name that takes its brand, _add_brands_before). Any other is generic: it names no one product. Changes
    `by_words` and `generic` in place."""
    described = [w for w in sorted(by_words) if _only_a_description(w)]
    if not described:
        return
    alone = {w[0] for w in by_words if len(w) == 1 and not _only_a_description(w)}
    for words in described:
        partners = [name for name in sorted(by_words) if len(name) == len(words) + 1
                    and (rest := _left_after(name, words)) is not None
                    and rest[0] in alone and _could_be_a_maker(rest[0])]
        if len(partners) == 1:
            by_words[partners[0]] = by_words[partners[0]] + by_words.pop(words)
        else:
            generic[words] = by_words.pop(words)


def _a_price_point(words: Words, mentions: Iterable[ProductMention], type_words: frozenset[str]) -> bool:
    """Whether a name is a price put in front of the requested type's words alone (19 Oct 2026, the round-3 names
    builder; the final review's "$30 rice cooker" was shown under Also worth a look): what a writer paid or would spend,
    "a $30 one is fine", not a maker's product, so it is neither ranked nor shown (a group flagged generic, like a
    shop's name). Every mention of the name must put the price first. A price before a maker ("$150 Ninja") or a model
    is that maker's or model's mention; a number inside a name ("Zojirushi NS-ZCC10", "30 cm Tefal pan") is no price."""
    return (len(words) > 1 and words[0].replace(".", "").replace(",", "").isdigit()
            and all(word in type_words or word in _DESCRIPTIONS for word in words[1:])
            and all(_PRICE_FIRST.match(m.product) is not None for m in mentions))


# Words left out of a brand's initials ("BB&B" for Bed Bath & Beyond) and the most letters initials have.
_INITIALS_SKIPPED = frozenset({"and", "of", "the"})
_MOST_INITIALS = 5
# Short forms writers put in capitals that are no brand's initials: active ingredients ("SA cleanser", "BP wash", "HA
# serum"), sun protection ("UV", "SPF", "PA") and everyday ones ("LED", "USB", "TV"), so "UV Clear" never becomes an
# "Ultra Violette Clear" next to that brand.
_NOT_INITIALS = frozenset({"sa", "bha", "aha", "pha", "bp", "ha", "vc", "uv", "spf", "pa", "led", "lcd", "oled", "usb",
                           "ac", "dc", "tv", "hd", "uk", "us", "eu", "xl", "xxl", "diy", "edc", "bifl", "ul", "ok"})


def _expand_initials(by_words: dict[Words, list[ProductMention]], type_words: frozenset[str]) -> None:
    """A brand's initials written in capitals, at a name's start, are that brand ("AG hoodie" is American Giant's, as
    "AG" alone is; 15 Oct 2026, from the product researcher's list): when exactly one name here of two to five words,
    written as a name of its own, has those initials (its words' first letters, as written, with or without "the", "and"
    and "of": "TNF" for The North Face), every name starting with them, written in capitals in at least one of its
    mentions, is written with that name instead. Initials in small letters may be a word ("ag", "uv"), and initials two
    names here share are neither's. Changes `by_words` in place."""
    expansions: dict[str, set[Words]] = defaultdict(set)
    for words, ms in by_words.items():
        if 2 <= len(words) <= _MOST_INITIALS:
            for m in ms[:3]:
                written = [w for w in plain_words(m.product) if w]
                for kept in (written, [w for w in written if w not in _INITIALS_SKIPPED]):
                    if 2 <= len(kept) <= _MOST_INITIALS:
                        expansions["".join(w[0] for w in kept)].add(words)
    rewrite = {}
    for words, ms in by_words.items():
        initials = words[0]
        if (len(initials) < 2 or len(initials) > _MOST_INITIALS or not initials.isalpha() or initials in KIND_WORDS
                or initials in _NOT_INITIALS or _is_type_word(initials, type_words)
                or len(expansions.get(initials, ())) != 1):
            continue
        if any((m.product.strip().split() or [""])[0].strip(".,;:()") == initials.upper() for m in ms):
            (name,) = expansions[initials]
            if not _alike(words[:len(name)], name):
                rewrite[words] = name + words[1:]
    for old, new in rewrite.items():
        by_words[new] = by_words.get(new, []) + by_words.pop(old)


def _gives_alternatives(words: Words) -> bool:
    """Whether a name gives two or more models (15 Oct 2026): an "or" after its first word ("JBL Flip 4, 5, or 6",
    "6 or 7 quart bowl lift Kitchen Aid", "vintage Wagner or Griswold"). An "or" first is a brand's (Outdoor Research's
    "OR Helium"); one in a list of what a product lacks ("with no ice maker or water dispenser") or before "similar"
    ("King (or similar) whetstone") gives none."""
    for i, word in enumerate(words):
        if word == "or" and 0 < i < len(words) - 1:
            if words[i + 1] in ("similar", "equivalent") or any(w in ("no", "without") for w in words[:i]):
                continue
            return True
    return False


def _add_brands_before(matches: dict[Words, list[Words]], names: list[Words], candidates: Mapping[Words, set[Words]],
                       by_words: Mapping[Words, list[ProductMention]], alone: set[str], type_words: frozenset[str],
                       category: str, ranges: "LibraryRanges | None") -> None:
    """A model's one-word name written without its brand matches its name with a brand before it (15 Oct 2026, the
    general category's answers: "wave" and "Leatherman Wave", "squeeze" and "Sawyer Squeeze" had each been a pick): the
    longer name is the word with words before it, the first a brand's (written alone as a name here, or a brand in the
    whole library, LibraryRanges.brand) and none a model word ("mini squeeze" is another filter). Not a word that starts
    a longer name here (a brand or a line's name, which fits its products by starting them), a kind of product or the
    requested type's word ("kettle" is no model of "Fellow kettle"), nor one with no letter. Fitting two such names, two
    makers' models, it stays loose, as any name fitting two products. Changes `matches` in place."""
    starts = {w[0] for w in names if len(w) > 1}
    for w in names:
        word = w[0]
        if (len(w) != 1 or word in starts or not _could_be_a_maker(word) or word in KIND_WORDS
                or word.removesuffix("s") in KIND_WORDS or _is_type_word(word, type_words)):
            continue
        for v in sorted(candidates.get(w, ())):
            maker = v[:-1]
            if (v in by_words and len(v) > 1 and v not in matches[w] and _alike(v[-1:], w)
                    and not set(maker) & PRODUCT_VARIANT_WORDS and _could_be_a_maker(maker[0])
                    and (maker[0] in alone or (ranges is not None and ranges.brand(category, maker[0])))):
                matches[w].append(v)
                if w not in matches[v]:
                    matches[v].append(w)


def _matching(w: Words, v: Words, alone: set[str], open_pairs: set[tuple[Words, Words]]) -> bool:
    """Whether two names match (engine.match_products.same_words), or would but for a one-word name without its brand
    whose word is written alone as a name here (held_back_word): "Ballarini pans" and "Zwilling/Ballarini pans". Only
    a name whose one word besides its kinds is written alone is asked about (latency, 13 Oct 2026). A pair the quick
    look rules out (engine.match_products._cannot_match: 9 pairs in 10) is neither: both need every word of the
    shorter name found in the longer one. `open_pairs` are the pairs (in order) of the names' candidates the quick look
    leaves (engine.match_products.match_candidates_and_open): (w, v) is one of the candidates."""
    if (w, v) not in open_pairs:
        return False
    if same_words_looked_at(w, v):
        return True
    return any(len(own) == 1 and own[0] in alone and own[0] in other
               for own, other in ((_own_words(w), v), (_own_words(v), w))) and (
        held_back_word(list(w), list(v)) in alone)


_OWN_WORDS: dict[Words, list[str]] = {}  # a name's words -> its words besides its kinds of product (own_words)
register(_OWN_WORDS.clear)


def _own_words(words: Words) -> list[str]:
    """engine.match_products.own_words, worked out once per name (latency, 13 Oct 2026). Never changed by a caller."""
    found = _OWN_WORDS.get(words)
    if found is None:
        if len(_OWN_WORDS) >= 200_000:
            _OWN_WORDS.clear()
        found = _OWN_WORDS[words] = own_words(list(words))
    return found


# --- In one request: a name with the requested type's words (13 Oct 2026) ---

def _could_start(base: Words, v: Words) -> bool:
    """A quick no before the matcher: a one-word base (a brand, "fellow") matches only names it starts, maybe with a
    slip; longer bases are left to the matcher (latency, 13 Oct 2026)."""
    return len(base) > 1 or bool(v) and (v[0] == base[0] or v[0][:1] == base[0][:1])

def _type_words(product_type: str | None) -> frozenset[str]:
    """The words of a requested type of product and of its plural: electric, kettle, kettles."""
    if not product_type:
        return frozenset()
    return frozenset(normalize_name(product_type)) | frozenset(normalize_name(plural(product_type)))


@lru_cache(maxsize=1024)
def _type_phrases(product_type: str | None) -> tuple[Words, ...]:
    """The other names writers use for a type (config.TYPE_SYNONYMS: "pan" for a cast iron skillet), each as its words
    and with its plural ("pans", "frying pans", "patches"), longest first ("Name levels", 14 Oct 2026)."""
    found = set()
    for phrase in TYPE_SYNONYMS.get((product_type or "").strip().lower(), ()):
        for form in (phrase, plural(phrase)):
            words = tuple(normalize_name(form))
            if words:
                found.add(words)
    return tuple(sorted(found, key=lambda w: (-len(w), w)))


@lru_cache(maxsize=65536)
def _is_type_word(word: str, type_words: frozenset[str]) -> bool:
    """Whether a word is one of the type's words, maybe with a spelling slip ("moisturizer" for "moisturiser")."""
    return word in type_words or any(written_alike([word], [t]) for t in type_words)


@lru_cache(maxsize=65536)
def _alike(a: Words, b: Words) -> bool:
    """engine.match_products.written_alike, remembered (latency, 13 Oct 2026: a big request asks it of the same names
    many times)."""
    return a == b or written_alike(list(a), list(b))


for _remembered in (_is_type_word, _alike):
    register(_remembered.cache_clear)  # engine.memo.forget_all empties them


def _without_type_words(words: Words, type_words: frozenset[str], phrases: tuple[Words, ...] = ()) -> Words | None:
    """A name without the type's words, or their synonyms (`phrases`, _type_phrases), at its end ("fellow kettle" ->
    fellow; "lodge cast iron pan" -> lodge in a cast iron skillet request), or None when it has none there, or nothing
    else that names something."""
    end = len(words)
    while end:
        if _is_type_word(words[end - 1], type_words):
            end -= 1
            continue
        size = next((len(p) for p in phrases if len(p) <= end and _alike(words[end - len(p):end], p)), 0)
        if not size:
            break
        end -= size
    base = words[:end]
    if end == len(words) or not base or not any(any(ch.isalpha() for ch in w) for w in base):
        return None
    return base


@cache
def _module_one_types() -> dict[str, str]:
    """{a name of one of module 1's types, or one of its keywords, in lowercase: that type}: what an AI type written in
    module 1's own words names ("pimple patch" is a spot treatment)."""
    from engine.query import PRODUCT_TYPES  # here: engine.query's own imports reach this module

    found: dict[str, str] = {}
    for p in PRODUCT_TYPES:
        found.setdefault(p.name, p.name)
    for p in PRODUCT_TYPES:
        for keyword in p.keywords:
            found.setdefault(keyword.lower(), p.name)
    return found


def _ai_type(mentions: list[ProductMention]) -> str | None:
    """The type the AI gave most of these mentions, in lowercase, or None with none or a tie (the AI isn't sure)."""
    types = Counter(m.product_type.strip().lower() for m in mentions if m.product_type)
    if not types:
        return None
    (top, n), *rest = types.most_common()
    return None if rest and rest[0][1] == n else top


def _module_one_type(mentions: list[ProductMention]) -> str | None:
    """The one of module 1's types most of these mentions are of, as the AI typed them in module 1's own words (its type
    names and keywords: "pimple patch" is a spot treatment), or None with none, a tie or another type."""
    types = Counter(_module_one_types().get(t, t) for m in mentions if m.product_type
                    for t in [m.product_type.strip().lower()])
    if not types:
        return None
    (top, n), *rest = types.most_common()
    return top if top in _module_one_types() and not (rest and rest[0][1] == n) else None


def _ai_type_of(kinds: Iterable[tuple[str | None, int]]) -> str | None:
    """_ai_type of a name's mentions counted by the type the AI gave them ((type or None, how many), as
    LibraryNameIndex keeps them): the same answer, from the counts."""
    types = Counter({kind: n for kind, n in kinds if kind is not None})
    if not types:
        return None
    (top, n), *rest = types.most_common()
    return None if rest and rest[0][1] == n else top


def _module_one_type_of(kinds: Iterable[tuple[str | None, int]]) -> str | None:
    """_module_one_type of a name's mentions counted by their type: the same answer, from the counts."""
    types: Counter = Counter()
    for kind, n in kinds:
        if kind is not None:
            types[_module_one_types().get(kind, kind)] += n
    if not types:
        return None
    (top, n), *rest = types.most_common()
    return top if top in _module_one_types() and not (rest and rest[0][1] == n) else None


def _of_another_type(mentions: list[ProductMention], product_type: str) -> bool:
    """Whether the AI typed most of these mentions as another of module 1's types than the requested one ("serum" in an
    exfoliant request, "dutch oven" in a cast iron skillet one): such a product is never one a name of the requested
    type fits ("Name levels", 14 Oct 2026). A type in the AI's own words ("gooseneck kettle") isn't sure enough."""
    top = _ai_type(mentions)
    return top is not None and top != product_type.strip().lower() and _module_one_types().get(top) == top


def _of_the_type(words: Words, mentions: list[ProductMention], product_type: str, type_words: frozenset[str]) -> bool:
    """Whether a name's product can be of the requested type: as the AI typed most of its mentions ("electric kettle"
    for "Fellow Corvo EKG"; a "basket air fryer" is an air fryer), and with no type given (older extractions), when its
    name says no other kind of product (_says_another_kind). "The Ordinary Lactic Acid", an exfoliant, is no product a
    "TO sunscreen" can mean; a "Cetaphil Moisturising Cream" the AI typed as a moisturiser is one a "Cetaphil
    moisturizer" can."""
    types = Counter(m.product_type.strip().lower() for m in mentions if m.product_type)
    if not types:
        return not _says_another_kind(words, type_words)
    most = max(types.values())
    wanted = product_type.strip().lower()
    return any(t == wanted or t.endswith(" " + wanted) for t, n in types.items() if n == most)


def _says_another_kind(words: Words, type_words: frozenset[str]) -> bool:
    """Whether a name ends in a word naming another kind of product than the type's (engine.match_products.KIND_WORDS):
    in a shampoo request "Suave Naturals ocean breeze conditioner" does; "Fellow Stagg EKG" (no kind) and "Shun chef's
    knife" in a chef knife request (the type's own word) don't."""
    last = words[-1]
    return (last in KIND_WORDS or last.removesuffix("s") in KIND_WORDS) and not _is_type_word(last, type_words)


def _brand_bases(bases: dict[Words, Words | None], by_words: dict[Words, list[ProductMention]]) -> set[Words]:
    """The bases (names without the type's words) that start the names of two or more products here (two names that
    don't match each other), not counting names of the same base and the type's words: brands or lines ("our place"
    before "our place titanium cookware" and "our place titanium always pan pro"), not one product's name ("suave
    coconut"; "ole henriksen peptide" before two spellings of its lip treatment)."""
    by_first: dict[str, list[Words]] = defaultdict(list)
    for v in by_words:
        by_first[v[0]].append(v)
    found = set()
    for base in {b for b in bases.values() if b}:
        others = [v for v in by_first.get(base[0], ()) if len(v) > len(base) and _alike(v[:len(base)], base)
                  and not (bases.get(v) and _alike(bases[v], base))]
        if len(others) >= 2 and _fits_two_products(set(others)):
            found.add(base)
    return found


def _lines_of_the_type(spellings: dict[Words, list[Words]], spelling: dict[Words, Words],
                       longer: dict[Words, set[Words]], bases: dict[Words, Words | None],
                       by_words: dict[Words, list[ProductMention]], product_type: str,
                       candidates: dict[Words, set[Words]], ranged: set[Words] = frozenset()) -> set[Words]:
    """The spellings of a brand (or line) written alone and with the type's words ("Tiger" and "Tiger rice cooker" in a
    rice cooker request), when it fits at least one model of that type: writers who name a brand both ways speak of its
    line, so it is a line even when one model alone is named (it would otherwise join that model, as a brand alone
    joins its one product). A model of the type is the name with words after it, of that type by the AI's types for its
    mentions or, with none, by its name saying no other kind of product ("Suave Naturals ocean breeze conditioner" isn't
    one in a shampoo request; "Neutrogena T-Gel", the brand before "T-Gel", is T-Gel itself, not a model of it). With
    no model named, they stay one product, as a brand alone joins its one product: the line may have only that one;
    unless the brand, of one word, has another product of its own here, of another type (`ranged`, 14 Oct 2026): it is a
    brand with a range, as it was before products of other types were set apart ("Nizoral" and "Nizoral shampoo", next
    to a Nizoral conditioner, in a shampoo answer)."""
    type_words = _type_words(product_type) | {phrase[-1] for phrase in _type_phrases(product_type)}
    with_base: dict[Words, list[Words]] = defaultdict(list)  # a base -> the names that are it and the type's words
    for v, base in bases.items():
        if base:
            with_base[base].append(v)
    found = set()
    for s, ws in spellings.items():
        # Bases written alike to a name are among its match candidates (engine.match_products.match_candidates).
        typed_forms = {_root(spelling, v) for w in ws for base in {w} | candidates.get(w, set()) if base in with_base
                       and _alike(base, w) for v in with_base[base]}
        if not typed_forms:
            continue
        # A model is the name with words after it ("Tiger 1 button"), not before ("Neutrogena T-Gel" is T-Gel itself).
        models = [v for v in longer[s] if _root(spelling, v) not in typed_forms
                  and any(len(v) > len(w) and _alike(v[:len(w)], w) for w in ws)
                  and not (bases.get(v) and any(_alike(bases[v], w) for w in ws))
                  and _of_the_type(v, by_words[v], product_type, type_words)]
        if models or (s in ranged and any(len(w) == 1 for w in ws)):  # a brand of one word: not a product's name
            found |= {s} | typed_forms
    return found


def _lines_of_their_own_types(spellings: dict[Words, list[Words]], spelling: dict[Words, Words],
                              by_words: dict[Words, list[ProductMention]],
                              known: frozenset[Words] = frozenset()) -> tuple[set[Words], list[tuple[Words, Words]]]:
    """Without a requested type ("Name levels", 14 Oct 2026; an ingredient-led request reads products of every type):
    the spellings of a brand written alone here and of that brand with only the words of the type the AI gave the name
    ("Zitsticka" and "Zitsticka patches", a spot treatment), when the brand fits a model of that type here ("Zitsticka
    Killa kit"), and the pairs of them, each pair one line of the brand, as step b. of "In one request" says: such a name
    says no more than the brand, so it never joins one of the brand's products. Only a brand of one word: a line's name
    with the type may be its one product's ("CeraVe SA cleanser"). A name the facts list knows as one product (`known`)
    is never one."""
    found, pairs = set(), []
    by_first: dict[str, list[Words]] = defaultdict(list)
    for v in by_words:
        by_first[v[0]].append(v)
    for s, ws in spellings.items():
        for w in ws:
            own = _module_one_type(by_words[w])
            base = _without_type_words(w, _type_words(own), _type_phrases(own)) if own else None
            if not base or len(base) != 1 or w in known:
                continue
            brand = next((v for v in by_words if len(v) == 1 and _alike(v, base)), None)
            model = brand is not None and any(
                len(v) > 1 and _alike(v[:1], base) and _module_one_type(by_words[v]) == own
                and not _alike(_without_type_words(v, _type_words(own), _type_phrases(own)) or v, base)
                for v0 in {base[0], brand[0]} for v in by_first.get(v0, ()))
            if not model or brand in known:
                continue
            found |= {s, _root(spelling, brand)}
            pairs.append((s, _root(spelling, brand)))
    return found, pairs


def _one_line_per_base(families: dict[Words, list[Words]], loose: set[Words], spellings: dict[Words, list[Words]],
                       bases: dict[Words, Words | None]) -> dict[Words, list[Words]]:
    """The families, with every two loose ones whose names without the type's words are written alike joined: "Torriden"
    and "Torriden balm" in a lip balm request, "Fellow" and "Fellow kettle" in a kettle request."""
    lines = [root for root, ss in families.items() if all(s in loose for s in ss)]
    said = {root: {bases.get(w) or w for s in families[root] for w in spellings[s]} for root in lines}
    joined = {root: root for root in lines}
    for i, a in enumerate(lines):
        for b in lines[i + 1:]:
            if any(_alike(x, y) for x in said[a] for y in said[b]):
                _join(joined, a, b)
    merged: dict[Words, list[Words]] = defaultdict(list)
    for root, ss in families.items():
        merged[_root(joined, root) if root in joined else root] += ss
    return merged


def _without_the_type(own: dict[Words, list[ProductMention]], type_words: frozenset[str],
                      bases: Mapping[Words, Words | None] | None = None) -> dict[Words, list[ProductMention]]:
    """A loose group's names without any of the type's words, nor a synonym of the type at their end (`bases`), when it
    has any: the line is shown as its brand ("Fellow", then "Fellow electric kettle line" in the answer), not as one of
    its names with the type ("Fellow kettle", "Lodge cast iron pan", or "cast iron Lodge" in a cast iron skillet
    answer)."""
    plain = {w: ms for w, ms in own.items()
             if not any(_is_type_word(word, type_words) for word in w) and not (bases or {}).get(w)}
    return plain or own


def _without_brand_and_type(own: dict[Words, list[ProductMention]], bases: dict[Words, Words | None],
                            brands: set[Words] = frozenset()) -> dict[Words, list[ProductMention]]:
    """A product's names without those that are its brand (the start of another of its names, written at least as
    often) and the type's words: the product is shown by what names it ("Lancôme Génifique"), not as "Lancome eye
    creams" (13 Oct 2026). A name written more often stays: "Clinique All About Eyes" (its "eyes" reads as the type's
    word) next to one "All About Eyes Rich". Nor by `brands`, the names here that fit products of other types too (name
    levels, 14 Oct 2026): a brand's or a line's, whatever how often ("Mad Hippie" for its vitamin C serum)."""
    def brand_and_type(w: Words) -> bool:
        base = bases.get(w)
        return bool(base) and any(len(v) > len(base) and len(own[v]) >= len(own[w])
                                  and written_alike(list(v[:len(base)]), list(base))
                                  for v in own if v != w and not bases.get(v))

    def brand_alone(w: Words) -> bool:
        # The brand written alone (one word starting another of its names), whatever how often (name levels, 14 Oct
        # 2026): a brand alone that joined its one product here is shown by the product's name ("Skinceuticals CE
        # Ferulic"), not as a bare "Skinceuticals", which reads as a brand pick that was never checked as one.
        return len(w) == 1 and any(len(v) > 1 and _alike(v[:1], w) and not bases.get(v) for v in own)
    kept = {w: ms for w, ms in own.items() if not brand_and_type(w) and not brand_alone(w) and w not in brands}
    return kept or own


def _fits_two_products(longer: set[Words]) -> bool:
    """Whether a set of longer names a name matches holds two that don't match each other: two products."""
    ordered = sorted(longer)
    return any(not same_words(a, b) for i, a in enumerate(ordered) for b in ordered[i + 1:])


def _more_words(a: Words, b: Words) -> bool:
    """Whether name a has more words than name b, once made ready to compare (engine.match_products.comparable: words
    one writes apart and the other as one joined, an "and" only one writes dropped). When comparable would change
    neither (no words to join, an "and" in both or neither), their own words are counted at once (latency, 13 Oct
    2026)."""
    features_a, features_b = _features(a), _features(b)
    if (features_a.has_and == features_b.has_and and features_a.runs.isdisjoint(features_b.words)
            and features_b.runs.isdisjoint(features_a.words)):
        return len(features_a.words) > len(features_b.words)
    words_a, words_b = comparable(list(a), list(b))
    return len(set(words_a)) > len(set(words_b))


def _equal_but_untelling(a: Words, b: Words) -> bool:
    """Whether two names have the same words once UNTELLING_WORDS are left out of both, and one of them has such a word:
    "cetaphil gentle skin cleanser" and "cetaphil gentle cleanser"."""
    kept_a, kept_b = [w for w in a if w not in UNTELLING_WORDS], [w for w in b if w not in UNTELLING_WORDS]
    if not kept_a or len(kept_a) + len(kept_b) == len(a) + len(b):
        return False
    words_a, words_b = comparable(kept_a, kept_b)
    return words_a == words_b


def _root(parent: dict[Words, Words], w: Words) -> Words:
    while parent[w] != w:
        w = parent[w]
    return w


def _join(parent: dict[Words, Words], a: Words, b: Words) -> None:
    """Puts two names in one group. The smaller root leads, so the result doesn't depend on the order of joins."""
    ra, rb = _root(parent, a), _root(parent, b)
    if ra != rb:
        parent[max(ra, rb)] = min(ra, rb)


# --- The name shown ---

def _make_group(category: str, by_words: dict[Words, list[ProductMention]], loose: bool,
                shown: tuple[Words, str], generic: bool = False, bases: tuple[str, ...] = ()) -> ProductGroup:
    """The group of these names, shown as `shown`: (the words its key is made of, the name as it is shown)."""
    words, name = shown
    mentions = sorted((m for ms in by_words.values() for m in ms), key=lambda m: (m.thread_id, m.comment_id, m.product))
    return ProductGroup(f"{category}:{' '.join(words)}", name, category, mentions, loose, generic, bases)


def _shown_words(by_words: dict[Words, list[ProductMention]]) -> Words:
    """The most complete of the names written often, or a name that adds its brand at its start."""
    most = max(len(ms) for ms in by_words.values())
    often = [w for w in by_words if 2 * len(by_words[w]) >= most]
    main = max(sorted(often), key=lambda w: (len(w), len(by_words[w])))
    with_brand = [w for w in by_words if _adds_words_at_start(w, main)]
    return max(sorted(with_brand), key=lambda w: (len(by_words[w]), len(w))) if with_brand else main


def _with_brand_before(main: Words, own: dict[Words, list[ProductMention]], every_name: dict[Words, list[ProductMention]],
                       taken: set[Words]) -> tuple[Words, str] | None:
    """The brand-first name of a group whose name to show (`main`) has no brand before it in any of its names, but
    sits after a brand in a longer one: "Stagg", next to "Fellow Stagg EKG" (10 Oct 2026: the kettle answer showed a
    bare "Stagg"). Returns (its words, the name as shown), or None.

    The words before `main` are a brand only when they are a name of their own in the category (`every_name`, every
    name written: "Fellow" written alone), so a size or a colour ('12" De Buyer crepe pan') never is. Shown: the brand,
    then the name ("Fellow Stagg"), each spelled as written. When that is a name already (`taken`: another group's), the
    group's own shortest name that starts with both is shown instead ("Fellow Stagg EKG"), so two groups never share a
    name or a key. Among several brands, the one before the most mentions; then the first alphabetically.
    """
    if any(_adds_words_at_start(w, main) for w in own):  # a name already gives it: _shown_words showed that one
        return None
    found: Counter = Counter()
    for w, mentions in own.items():
        for i in range(1, len(w) - len(main) + 1):
            if w[i:i + len(main)] == main and w[:i] in every_name:
                found[w[:i]] += len(mentions)
    if not found:
        return None
    brand = max(sorted(found), key=lambda b: found[b])
    joined = brand + main
    if joined not in taken:
        return joined, f"{_shown_spelling(every_name[brand], brand)} {_shown_spelling(own[main], main)}"
    starting = sorted(w for w in own if w[:len(joined)] == joined)  # this group's names: never another's
    if not starting:
        return None
    longer = min(starting, key=lambda w: (len(w), -len(own[w])))
    return longer, _shown_spelling(own[longer], longer)


def _adds_words_at_start(longer: Words, name: Words) -> bool:
    """Whether `longer` is `name` with words added at its start: 1zpresso jx pro for jx pro. Worked out once per pair
    of names (latency, 14 Oct 2026: choosing each group's shown name asks it of every name of the group, and every
    answer grouping the same names asks again)."""
    key = (longer, name)
    found = _ADDS_AT_START.get(key)
    if found is None:
        a = join_split_words(list(longer), list(name))
        b = join_split_words(list(name), a)
        found = _ADDS_AT_START.keep(key, len(a) > len(b) and a[-len(b):] == b)
    return found


_ADDS_AT_START = Table()  # (a name's words, another's) -> whether the first is the second with words added at its start


def _shown_spelling(mentions: list[ProductMention], words: Words) -> str:
    """Of the spellings of one name (`words`): one that says those words as they are, with no short name or slip to
    write out ("House of Hur Weightless Sun Fluid", not "House of Hurr Weightless Sunscreen"; 10 Oct 2026), then the
    most complete as written (letters and digits: "The Ordinary" rather than "TO"), then one with capital letters (but
    not all capitals), then the most common, then the first alphabetically. Capitals came after the most common until
    16 Oct 2026 (the interview-fixes builder): "kindle e-reader line" was shown because 16 writers wrote "kindle" and 15
    "Kindle"."""
    counts = Counter(m.product for m in mentions)

    def preference(spelling: str):
        as_written = normalize_name(spelling)
        letters = len("".join(as_written))
        capitalised = spelling != spelling.lower() and spelling != spelling.upper()
        return tuple(as_written) == words, letters, capitalised, counts[spelling]

    return max(sorted(counts), key=preference)


# --- The name shown to a shopper ---

def uk_name(name: str, shown: Mapping[str, str] = UK_BRAND_NAMES) -> str:
    """The name with each brand the UK knows by another name replaced, whole words only, in any case:
    "Breville Smart Grinder Pro" -> "Sage Smart Grinder Pro" (decision 12). With the shipped list of UK names, each
    name is worked out once (latency, 13 Oct 2026: answers ask it of the same names thousands of times)."""
    if shown is UK_BRAND_NAMES:
        found = _UK_NAMES.get(name)
        if found is None:
            if len(_UK_NAMES) >= 200_000:
                _UK_NAMES.clear()
            found = _UK_NAMES[name] = _uk_name(name, shown)
        return found
    return _uk_name(name, shown)


def _uk_name(name: str, shown: Mapping[str, str]) -> str:
    for brand, uk_brand in shown.items():
        # A UK name that is the brand with words before it ("Eucerin Aquaphor") isn't added where they are written.
        before = uk_brand[:-len(brand)] if uk_brand.casefold().endswith(brand.casefold()) else ""

        def replaced(match: re.Match, uk_brand=uk_brand, before=before) -> str:
            start = match.start()
            if before and match.string[max(0, start - len(before)):start].casefold() == before.casefold():
                return match.group(0)
            return uk_brand

        name = re.sub(rf"(?<!\w){re.escape(brand)}(?!\w)", replaced, name, flags=re.IGNORECASE)
    return name


_UK_NAMES: dict[str, str] = {}  # a name -> as the UK knows it, with the shipped list (uk_name)
register(_UK_NAMES.clear)


def maker_spelling(name: str, category: str, more: tuple[str, ...] = (), whole: tuple[str, ...] = ()) -> str:
    """See _maker_spelling. Each name is worked out once per category and pair of lists given (latency, 15 Oct 2026: an
    answer asks it of a thousand names, the next answer of most of the same; the lists are kept with their answers, so
    one made again in the place of a forgotten one is never mistaken for it)."""
    key = (category, id(more), id(whole))
    kept = _SPELLED.get(key)
    if kept is None or kept[0] is not more or kept[1] is not whole:
        if len(_SPELLED) >= 16:
            _SPELLED.clear()
        kept = _SPELLED[key] = (more, whole, {})
    done = kept[2]
    found = done.get(name)
    if found is None:
        if len(done) >= 200_000:
            done.clear()
        found = done[name] = _maker_spelling(name, category, tuple(more), tuple(whole))
    return found


_SPELLED: dict[tuple[str, int, int], tuple[tuple, tuple, dict[str, str]]] = {}
register(_SPELLED.clear)


def _maker_spelling(name: str, category: str, more: tuple[str, ...] = (), whole: tuple[str, ...] = ()) -> str:
    """The name as its maker writes it (_spelled), tidied (_tidied): no quotation marks, and a capital to start it unless
    its maker writes it in small letters."""
    return _tidied(_spelled(name, category, more, whole), category, more, whole)


def _spelled(name: str, category: str, more: tuple[str, ...] = (), whole: tuple[str, ...] = ()) -> str:
    """The name with its brand written as its maker writes it (15 Oct 2026, from a product researcher's list of names
    shown misspelled: "Phillips Avent", "Levelor", "LL Beans", "Mountain Hardware", "Simple Human", "Kitchen Aide"):
    when the name's first one to four words are a known spelling's words, but written otherwise (a slip, another
    spacing or punctuation, a short name: engine.match_products.product_words), they are replaced by it. Known
    spellings: config.MAKER_SPELLINGS, the full names of the category's short names (engine/data/product_aliases.json:
    "KitchenAid", "Le Creuset") and `more` (the brand-lines list's brands). Never a name the UK knows by another
    (UK_BRAND_NAMES: uk_name runs after this).

    Since 16 Oct 2026 (the interview-fixes builder) a brand written only in other capitals is shown as they write it
    too ("Cosrx" as "COSRX", "kitchenaid" as "KitchenAid"; it had been left as written, and 58 names shown in the day's
    answers had their brand in small letters or other capitals), the longest such beginning first; and so is a first
    word that the price and facts lists' names (`whole`) begin with, written one way there ("kindle oasis" as
    "Kindle oasis"), though never into small letters from those names.

    `whole`: names the price list and the facts list write as their makers do (15 Oct 2026, the second product
    researcher's "Mad Hippie vitamin c serum" beside "Mad Hippie Vitamin C Serum"): a name with one of their words, in
    other capitals or another writing, is shown as they write it, with its brand as config.MAKER_SPELLINGS writes it
    (17 Oct 2026: the price list's "1ZPresso K Plus" beside the 1Zpresso JX-Pro).

    Since 17 Oct 2026 (the ws-names builder) a name whose words are a short name's full name's is shown as that full
    name, Claude's spelling of the product the threads make plain ("other box defender" as "OtterBox Defender",
    "melly" as "Melanzana Micro Grid Hoodie", "Grid Linen towel from Outlier" as "Outlier Grid Linen Towel"), after
    the price and facts lists' own names (the UK's "CeraVe Hydrating Cleanser", as on 10 Oct 2026); and a beginning of
    four words can be a known one too. A beginning a known spelling writes as it is, but for capitals, comes first, as
    before ("Bosch Series 4", "Ryobi ONE+", "COSRX The 6 Peptide" keep their words), unless a longer beginning is a
    known spelling's words exactly, none left out ("durston x mid" is "Durston X-Mid", though "durston" alone is
    "Durston"; "Spyderco sharpmaker" is "Spyderco Sharpmaker"); 18 Oct 2026, the ws-names builder: tried one beginning at
    a time, a known spelling in other words had won over the longer name's own words, leaving out "Series", "One", "The"
    or a model number read as grams ("Huepar 9011G" was shown as "Huepar")."""
    tokens = name.split()
    aliases = known_aliases().get(category, {})
    words = tuple(product_words(name, aliases))
    if whole:
        found = _whole_spellings(category, whole).get(words)
        if found is not None and not (found == found.lower() and name != name.lower()):
            return _config_brand(found, category)  # never in small letters a name written with capitals ("niche")
    folded, by_letter, spelled = _maker_spellings(category, more)
    if spelled.get(_folded(name)) is not None:  # a known spelling, as written but perhaps for capitals ("Field Company")
        return spelled[_folded(name)]
    full = _short_names_full(category).get(words) or _short_names_full(category).get(
        tuple(aliases.get(tuple(normalize_name(name)), ())))  # a short name the matcher reads as a slip of its full
    if full is not None:
        return full
    sizes = range(min(4, len(tokens)), 0, -1)
    exact = next((size for size in sizes if _folded(" ".join(tokens[:size])) in spelled), 0)
    for size in sizes:  # a longer beginning that is a known spelling's words exactly, none left out
        if size <= exact:
            break
        run = " ".join(tokens[:size])
        if _says_every_word(run, aliases):
            found = _known_beginning(name, tokens, size, by_letter, aliases)
            if found is not None:
                return found
    if exact:  # the longest beginning written as its maker writes it, but perhaps for capitals
        run = " ".join(tokens[:exact])
        known = spelled[_folded(run)]
        rest = _after_maker(tokens[exact:])
        return name if known == run and rest == tokens[exact:] else " ".join([known, *rest])
    for size in sizes:  # the longest beginning that is a known spelling in other words: a slip, a short name, filler
        found = _known_beginning(name, tokens, size, by_letter, aliases)
        if found is not None:
            return found
    if whole and tokens:
        known = _curated_beginnings(whole).get(_folded(tokens[0]))
        if known is not None and not (known == known.lower() and tokens[0] != tokens[0].lower()):
            return " ".join([known, *tokens[1:]])
    return name


def _known_beginning(name: str, tokens: list[str], size: int, by_letter, aliases) -> str | None:
    """The name with its first `size` words written as the known spelling they are in other words (a slip, another
    spacing or punctuation, a short name: engine.match_products.product_words); the name as it is when that spelling's
    other words are written after them already ("Field Company", "Encore Baratza burr grinder"); None when they are no
    known spelling."""
    run = " ".join(tokens[:size])
    words = tuple(product_words(run, aliases))
    if not words:
        return None
    rest = set(plain_words(" ".join(tokens[size:])))
    # A slip keeps a word's first letter, so only spellings starting with the same letter can be it (latency).
    for spelling, known in by_letter.get(words[0][:1], ()):
        # A brand of two words or more written as one with a slip is it too (18 Oct 2026: "OleHenricksen" is Ole
        # Henriksen), only in a word as long as the spelling's words joined and for the shown name, not for grouping.
        joined_slip = (len(words) == 1 and len(known) > 1 and len(words[0]) >= _JOINED_SLIP_LENGTH
                       and written_alike(["".join(known)], list(words)))
        if known == words or written_alike(known, words) or joined_slip:
            if rest & (set(plain_words(spelling)) - set(plain_words(run))):
                return name
            return " ".join([spelling, *_after_maker(tokens[size:])])
    return None


def _after_maker(rest: list[str]) -> list[str]:
    """The words after a maker's name, without a "brand" right after it when the name goes on ("crock pot brand
    pressure cooker" is the Crock-Pot pressure cooker; 18 Oct 2026, as main's rules had it). At the end it stays: a
    brand pick's shown name leaves it out already."""
    return rest[1:] if len(rest) > 1 and rest[0].casefold().rstrip("'’s") == "brand" else rest


# A word at least this long can be a known spelling of two words or more written as one with a slip (_known_beginning).
_JOINED_SLIP_LENGTH = 9


def _says_every_word(run: str, aliases) -> bool:
    """Whether the matcher reads every word of a name's beginning (engine.match_products.product_words): no filler
    ("the", "one", "brand"), pack size or model number read as one ("9011G") and no "line", "series" or "model" at its
    end left out; a short name written out is no word left out ("babyliss nano titanium" is the BaBylissPRO Nano
    Titanium)."""
    plain = plain_words(run)
    return bool(plain) and normalize_name(run) == plain and product_words(run, aliases) == spell_out(plain, aliases)


def _config_brand(name: str, category: str) -> str:
    """A list's name with its first words written as config.MAKER_SPELLINGS writes them, when they are one of those
    spellings in other capitals or marks ("1ZPresso K Plus" as "1Zpresso K Plus"). Never with other letters: the
    answer finds a product's price, availability, page and image by the name it is shown under (engine.prices.
    find_price, engine.product_pages.find_page), so a list's name written with a slip ("OleHenricksen banana bright +
    vitamin C under eye cream", the price list's) stays as the list writes it until the list is corrected (18 Oct
    2026, the ws-names builder: respelled, the eye cream lost its £38 price, so a £35 budget no longer left it out)."""
    tokens = name.split()
    for size in range(min(4, len(tokens)), 0, -1):
        run = " ".join(tokens[:size])
        known = _config_spellings(category).get(_folded(run))
        if known is not None:
            return name if known == run else " ".join([known, *tokens[size:]])
    return name


@lru_cache(maxsize=16)
def _config_spellings(category: str) -> dict[str, str]:
    return {_folded(spelling): spelling for spelling in MAKER_SPELLINGS.get(category, ())}


register(_config_spellings.cache_clear)


@lru_cache(maxsize=16)
def _short_names_full(category: str) -> dict[Words, str]:
    """{a short name's full name's words: the full name as the alias list writes it} for a category (17 Oct 2026); a
    full name two entries write two ways is left out."""
    import json

    found: dict[Words, set[str]] = defaultdict(set)
    try:
        listed = json.loads(DEFAULT_ALIASES.read_text(encoding="utf-8")).get("products", {}).get(category, [])
    except (OSError, ValueError, AttributeError):
        return {}
    aliases = known_aliases().get(category, {})
    for entry in listed:
        full = entry.get("full", "")
        words = tuple(product_words(full, aliases))
        if words:
            found[words].add(full)
    return {words: next(iter(spellings)) for words, spellings in found.items() if len(spellings) == 1}


register(_short_names_full.cache_clear)

# Quotation marks a writer put around part of a name ('Le Creuset "toughened non-stick" pan'), never its maker's; never
# an inch mark after a number ('1" flat iron').
_QUOTES = re.compile(r"[“„]|(?<![0-9])[\"”]")


def _tidied(name: str, category: str, more: tuple[str, ...] = (), whole: tuple[str, ...] = ()) -> str:
    """A shown name without double quotation marks, and starting with a capital (17 Oct 2026, the ws-names builder: 23
    of the day's shown names started in small letters, "laifen swift", "nanit cam"), unless its first word is written
    as a known spelling writes it ("innisfree": config.MAKER_SPELLINGS, the brand-lines list's brands, the short names'
    full names, and since 18 Oct 2026 the price and facts lists' names, `whole`) or has capitals of its own ("iPhone",
    "eBay"). Since 18 Oct 2026 a first word of two or three letters with no vowel is a maker's letters, all capitals
    ("lg" is "LG", "ghd" "GHD"), and so are letters around an "&" ("h&m") and the one or two letters a model code
    starts with ("hd600" is "HD600", "dt990" "DT990"): "Lg" and "Hd600" had read as slips of their own."""
    tidy = " ".join(_QUOTES.sub("", name).split()) or name
    tidy = _without_where_bought(tidy)
    first = tidy.split()[0]
    if not first[:1].islower() or any(c.isupper() for c in first) or not normalize_name(tidy):
        return tidy  # a name of filler alone ("the one") names nothing: it is never a shown name
    known = {s.split()[0] for s in (*MAKER_SPELLINGS.get(category, ()), *more) if s.split()}
    known |= {s.split()[0] for s in whole if s.split() and s.split()[0].casefold() not in _DESCRIPTION_WORDS}
    known |= {full.split()[0] for full in _short_names_full(category).values() if full.split()}
    if first in known:
        return tidy
    rest = tidy[len(first):]
    if _LETTERS_ONLY.fullmatch(first) and first not in _TITLE_WORDS:
        return first.upper() + rest
    code = _MODEL_CODE.fullmatch(first)
    if code is not None:
        return code.group(1).upper() + first[len(code.group(1)):] + rest
    return first[:1].upper() + tidy[1:]


def _without_where_bought(name: str) -> str:
    """A shown name without where or how its writer bought it, at its end (18 Oct 2026, the ws-names builder, from the
    16 Oct review of names: "Vitamix from Costco", "KitchenAid Pro 6-quart (Costco)", "... (refurbished)"): a shop of
    config.SHOPS after "from", "at", "via" or in brackets, and "(used)", "(refurbished)", "(second hand)". The matcher
    leaves them out already (engine.match_products); a name of nothing else keeps them."""
    kept = _WHERE_BOUGHT.sub("", name).rstrip(" ,")
    return kept if normalize_name(kept) else name


def _shop_pattern(shop: str) -> str:
    """A shop's name as writers write it: any capitals, "sams" as "sam's", words apart or joined by a hyphen."""
    return r"[\s-]*".join(re.escape(word[:-1]) + "['’]?s" if word.endswith("s") and len(word) > 3 else re.escape(word)
                          for word in shop.split())


_SHOPS = "(?:" + "|".join(_shop_pattern(shop) for shop in sorted(SHOPS, key=len, reverse=True)) + ")"
_WHERE_BOUGHT = re.compile(
    rf"(?:\s*,?\s+(?:bought\s+)?(?:from|at|via)\s+(?:the\s+|a\s+)?{_SHOPS}"
    rf"|\s*\(\s*(?:(?:bought\s+)?(?:from|at|via)\s+)?(?:the\s+)?{_SHOPS}\s*\)"
    r"|\s*\(\s*(?:used|refurbished|refurb|second[- ]hand|secondhand|pre-owned|preowned)\s*\))\s*$",
    re.IGNORECASE)


# Words a list's name may start with that describe the product rather than spell its maker ("vintage Sunbeam Radiant
# Control toaster" in the price list): never a maker's small letters (_tidied).
_DESCRIPTION_WORDS = frozenset({"vintage", "used", "refurbished", "new", "old", "older", "original", "classic", "the",
                                "a", "an", "my"})


# A maker's letters written in small letters (_tidied): two or three letters with no vowel ("lg", "ghd", "jbl"), or
# letters around an "&" ("h&m", "b&q"); never a title ("mr", "dr", "st").
_LETTERS_ONLY = re.compile(r"[b-df-hj-np-tv-xz]{2,3}|[a-z]{1,2}&[a-z]{1,2}")
_TITLE_WORDS = frozenset({"mr", "mrs", "ms", "dr", "st", "jr", "sr", "mt", "ft", "pt", "rd"})
# A model code: one or two letters, then digits, then perhaps letters ("hd600", "dt990", "ab3000", "m50s").
_MODEL_CODE = re.compile(r"([a-z]{1,2})\d+[a-z]*")


def _folded(text: str) -> str:
    """A name's beginning as maker_spelling compares it: in small letters, with curly apostrophes made straight."""
    return text.replace("’", "'").casefold()


@lru_cache(maxsize=16)
def _curated_beginnings(whole: tuple[str, ...]) -> dict[str, str]:
    """{the first word of the price and facts lists' names, folded: as they write it}, for first words written one way
    only there (16 Oct 2026): the brand, as their makers write it ("Kindle", "COSRX")."""
    found: dict[str, set[str]] = defaultdict(set)
    for entry in whole:
        if entry.split():
            found[_folded(entry.split()[0])].add(entry.split()[0])
    return {key: next(iter(spellings)) for key, spellings in found.items() if len(spellings) == 1}


register(_curated_beginnings.cache_clear)


@lru_cache(maxsize=64)
def _maker_spellings(category: str, more: tuple[str, ...]) -> tuple[frozenset[str],
                                                                   dict[str, tuple[tuple[str, Words], ...]],
                                                                   dict[str, str]]:
    """The known spellings of maker_spelling, without the names the UK knows by another: (each in small letters, {the
    first letter of its words: (spelling, its words), longest first}, {each folded (_folded): the spelling}).
    Worked out once per category and list."""
    import json

    found = list(MAKER_SPELLINGS.get(category, ())) + list(more)
    try:
        listed = json.loads(DEFAULT_ALIASES.read_text(encoding="utf-8")).get("products", {}).get(category, [])
        found += [entry["full"] for entry in listed]
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        pass  # a broken alias file is reported where it is loaded (known_aliases)
    # A spelling in small letters only is the maker's own style when config writes it so ("simplehuman"); in the
    # brand-lines list it is a researcher's way of writing it ("shark", "all clad", 16 Oct 2026), never a reason to
    # write a name in small letters.
    deliberate = set(MAKER_SPELLINGS.get(category, ()))
    found = [f for f in found if f and (f != f.lower() or f in deliberate or not any(c.isalpha() for c in f))]
    kept = sorted({f for f in found if f not in UK_BRAND_NAMES}, key=lambda f: (-len(f.split()), f))
    aliases = known_aliases().get(category, {})
    by_letter: dict[str, list[tuple[str, Words]]] = defaultdict(list)
    for spelling in kept:
        words = tuple(product_words(spelling, aliases))
        if words:
            by_letter[words[0][:1]].append((spelling, words))
    spelled: dict[str, str] = {}
    for spelling in found:  # config's first, then the brand-lines list's, then the short names' full names
        if spelling not in UK_BRAND_NAMES:
            spelled.setdefault(_folded(spelling), spelling)
    return frozenset(k.casefold() for k in kept), {letter: tuple(v) for letter, v in by_letter.items()}, spelled


register(_maker_spellings.cache_clear)


@lru_cache(maxsize=16)
def _whole_spellings(category: str, whole: tuple[str, ...]) -> dict[Words, str]:
    """{a curated name's words: the name}, for maker_spelling's `whole`; a name whose words two entries share, written
    two ways, is left out (no one writing to prefer), and so is one that says the pack size priced ("... 60ml": the
    product is no one size; engine.match_products.PACK_SIZE)."""
    aliases = known_aliases().get(category, {})
    found: dict[Words, set[str]] = defaultdict(set)
    for entry in whole:
        if PACK_SIZE.search(entry):
            continue
        words = tuple(product_words(entry, aliases))
        if words:
            found[words].add(entry)
    return {words: next(iter(entries)) for words, entries in found.items() if len(entries) == 1}


register(_whole_spellings.cache_clear)


def brand_pick_name(brand: str, product_type: str, keep_ingredients: bool = False) -> str:
    """The name a brand or line is shown under when it is ranked as a pick, the brand's whole line of the requested
    type: "Lodge cast iron skillet line", "Zojirushi rice cooker line" (decision 9; Noemi's wording of 12 Oct 2026,
    config.BRAND_PICK_NAME; it was "Lodge (their cast iron skillets)"). Every line is shown so, also when its name
    already holds the type (Noemi's decision 3 of 13 Oct 2026, replacing her rule of 9 Oct, which showed such a name as
    it is, "CeraVe cleanser"): the type is said once, so the shortest ending of the name that names the type
    (engine.sources.mentions_product: "conditioner", "kettle", "cast iron pan") gives way to it: "Davines conditioner
    line", "Sage electric kettle line", "Lodge cast iron skillet line". Nor does a name say part of its type twice: its
    last words that are the type's own words, or a plural or slip of them, give way to the type ("Zojirushi cooker" is
    the "Zojirushi rice cooker line"; 12 Oct 2026), and so do filler words at its end ("aveeno one", "Haden brand"; 13
    Oct 2026). A type is written as a name shows it (config.PRODUCT_TYPE_SHOWN): "Le Creuset Dutch oven line".
    `keep_ingredients` (an answer naming an active ingredient, 14 Oct 2026): an ending that names an active ingredient
    stays, as the line's own name ("Paula's Choice 2% BHA exfoliant line", not "Paula's Choice 2% exfoliant line")."""
    from engine.ingredients import find_ingredients
    from engine.sources import mentions_product

    type_words = [[word] for word in product_words(product_type)]
    words = brand.split()
    ending = next((k for k in range(1, len(words)) if mentions_product(" ".join(words[-k:]), product_type)
                   and not (keep_ingredients and find_ingredients(" ".join(words[-k:])))), 0)
    if ending:
        words = words[:-ending]
    while len(words) > 1 and (words[-1].casefold() in TRAILING_FILLER
                              or any(written_alike(product_words(words[-1]), word) for word in type_words)) and not (
            keep_ingredients and find_ingredients(words[-1])):
        words.pop()
    return BRAND_PICK_NAME.format(brand=" ".join(words), product_type=PRODUCT_TYPE_SHOWN.get(product_type, product_type))


def plural(product_type: str) -> str:
    """A product type's plural: config.PRODUCT_TYPE_PLURALS for module 1's types ("chef knives", "Dutch ovens"), and
    English's usual rules for a type the open model named (11 Oct 2026): "dish brushes", "french presses", "air fryers"."""
    if product_type in PRODUCT_TYPE_PLURALS:
        return PRODUCT_TYPE_PLURALS[product_type]
    # A name already plural is its own plural (17 Oct 2026, the ws-names builder: the no-threads message had said "guitar
    # stringses"): a last word ending in "s" after a consonant or an "e" ("strings", "bits", "toys", "shoes"), but
    # "lens".
    if re.search(r"(?:[^aeious\W]|e)s$", product_type) and not product_type.endswith("lens"):
        return product_type
    if re.search(r"(?:s|sh|ch|x|z)$", product_type):
        return product_type + "es"
    if re.search(r"[^aeiou]y$", product_type):
        return product_type[:-1] + "ies"
    return product_type + "s"
