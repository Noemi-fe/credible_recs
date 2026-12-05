"""The four pick lines (5 Dec 2026, the pick-lines branch, built from the mock of 5 Dec 2026 that the coordinator approved
for building; every sentence here is PROPOSED until Noemi says yes). Each pick of an answer gets up to four lines, worded
from data the answer already holds, never from a model call or a fetch:

1. What it is, above "In short": the product's kind, its maker and its checked facts ("A frying pan from Acme:
   non-stick, PFAS-free and induction-ready."), or, for a brand's whole range, that it is the range and not one model,
   with what its maker states about the range. A small line says where the words come from and when they were read, and
   the facts entry's own note, when it has one, sits right under the facts.
2. Why it is ahead of the next pick, in the box of counts: the counts the card already shows (its credible voices, their
   threads, its high-credibility voices, its long-term use, its voices about what was asked, its credible warnings), in
   the ranking's own order, and what it has against it. The last pick says its place and its counts.
3. Who is speaking, under each quote's chips on a pick's quotes and downsides: the voice's level, how long they used it,
   since when they have been active on Reddit and whether their comments are well received, and one or two of the chips
   in plain words. Never a name.
4. Any model in the range, under the name of a range that names no model: the model credible voices name most, with
   how many name it, when it leads every other and we know it as one product; that its backers don't agree on one when
   two or more models share the most voices; that they name none.

A line whose facts are missing is left out, never guessed. config.PICK_LINES turns all four off in one line.

Ported from the mock's reference logic (pick-lines-mock-2026-12-05/compute.py), with the answer's own data in place of
the study's dumps: the card's facts entry, page and range entry, the reason line's own counts and the meter's numbers.
"""

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urlsplit

from engine.brand_lines import BrandLine
from engine.config import BRAND_MODEL_MIN_CREDIBLE, PRODUCT_TYPE_SHOWN
from engine.group_products import plural
from engine.product_facts import ProductFacts
from engine.product_pages import ProductPage


@dataclass(frozen=True)
class ShownDescription:
    """What a pick is (line 1), as shown above "In short". The end-state scorecard reads it as pick["description"]."""

    text: str  # "A frying pan from Acme: non-stick, PFAS-free and induction-ready."
    source: str | None  # where its words come from: the range page, the product's page or its facts' first source
    checked_on: str | None  # the day that page was read, as "2026-10-14"
    # The small line under it: "From the maker’s range page, checked 14 Oct 2026." ("Facts checked 16 Oct 2026." after
    # it when the facts were read another day); None when the line stands on the product's name and kind alone.
    source_note: str | None
    # The facts entry's own note as the card's cautions word it ("Note: ..."), shown right under the facts and then left
    # out of the card's cautions; None when it has none.
    note: str | None = None


@dataclass(frozen=True)
class ShownWhy:
    """Why a pick is ahead of the next (line 2), in the box of counts under its reason. pick["why"] to the scorecard."""

    text: str
    versus: str | None  # the next pick's product key; None on the last pick shown


@dataclass(frozen=True)
class PickCounts:
    """One pick's counts as its card shows them, for its why line: the ranking's keys (the must-haves its facts leave
    unconfirmed, the request's features its voices praise it for) and the reason's and meter's numbers."""

    key: str
    name: str  # as shown
    rank: int
    unconfirmed: int
    features: tuple[str, ...]
    voices: int  # credible voices recommending it (the reason's, the meter's)
    threads: int  # threads with a credible recommendation (the support line's, the meter's)
    high: int  # high-credibility voices among them (the support line's, the meter's)
    long_term: int  # of them, after long-term use (the reason's "N of them after long-term use")
    need: int  # of them, about what the request asks for (the reason's "N of them about ...")
    needs: str | None  # those needs as the reason names them ("sensitive skin or dry skin"); None without
    warnings: int  # credible voices warning against it (the meter's, the share line's)


@dataclass(frozen=True)
class RangeModel:
    """One model of a range that credible voices name (engine.pipeline._line_models): its name as ranked, how many
    credible voices name it, whether we know it as one product (the card's own model rule, _a_known_model: never a
    size, a description, a discontinued model or a shop's code) and whether its name gives one model (_one_model, not
    "Adrenaline/Glycerine")."""

    name: str
    voices: int
    known: bool = False
    one: bool = True


@dataclass(frozen=True)
class PickLineInputs:
    """What the pipeline knows about the products that the answer alone doesn't (engine.pipeline: the same lists the
    card's other lines come from)."""

    lines: Collection[str] = frozenset()  # the keys of the products ranked as a brand's whole range (result.line_keys)
    facts: Mapping[str, ProductFacts] = field(default_factory=dict)  # the facts entry each product found (its cautions')
    types: Mapping[str, str | None] = field(default_factory=dict)  # each product's own type (an ingredient-led answer's)
    brand_lines: Sequence[BrandLine] = ()  # the brand-lines list, for a named product's maker
    # (ranking, a range's key) -> the models of its brand credible voices name, most named first (RangeModel), or None
    # when they were not counted: engine.pipeline._line_models, the counting the range's leading model is chosen by.
    models: Callable[..., list[RangeModel] | None] | None = None


# --- Small wording helpers (the site's voice: British spelling, no Oxford comma, no dashes, no semicolons) ---

def _day(day: date) -> str:
    return f"{day.day} {day:%b %Y}"


def _join(items: Sequence[str]) -> str:
    items = [item for item in items if item]
    return ", ".join(items[:-1]) + " and " + items[-1] if len(items) > 1 else "".join(items)


def _nn(n: int) -> str:
    return "none" if n == 0 else str(n)


def _counted(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _some(n: int, one: str, many: str) -> str:
    return f"no {many}" if n == 0 else _counted(n, one, many)


def _article(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


def _curly(text: str) -> str:
    return text.replace("'", "’")


def _shown_kind(product_type: str) -> str:
    return PRODUCT_TYPE_SHOWN.get(product_type, product_type)


# --- 1. What it is ---

# Every fact reads both ways (True and False); a strength is an adjective before the kind instead.
FACT_ORDER = ("non_stick", "pfas_free", "induction", "fragrance_free", "sulfate_free", "prescription_only",
              "maker_warns_sensitive", "filters", "white_cast", "finish", "texture", "spf", "plastic_free_inside")
FACT_WORDS = {
    ("non_stick", True): "non-stick", ("non_stick", False): "not non-stick",
    ("pfas_free", True): "PFAS-free", ("pfas_free", False): "not PFAS-free",
    ("induction", True): "induction-ready", ("induction", False): "not for induction hobs",
    ("fragrance_free", True): "fragrance-free", ("fragrance_free", False): "not fragrance-free",
    ("sulfate_free", True): "sulphate-free", ("sulfate_free", False): "made with sulphates",
    ("prescription_only", True): "prescription only", ("prescription_only", False): "sold without a prescription",
    ("maker_warns_sensitive", True): "a sensitive-skin warning from its maker",
    ("maker_warns_sensitive", False): "no sensitive-skin warning from its maker",
    ("white_cast", True): "leaves a white cast", ("white_cast", False): "no white cast",
    ("spf", True): "with SPF", ("spf", False): "no SPF",
    ("plastic_free_inside", True): "no plastic inside", ("plastic_free_inside", False): "plastic inside",
}
STRENGTH_WORDS = {"gentle": "gentle", "moderate": "moderate-strength", "strong": "strong"}
WHAT_NAMED = "{head}: {facts}."  # "A frying pan from Acme: non-stick, PFAS-free and induction-ready."
WHAT_HEAD = "{a} {kind}"  # "A frying pan", "A gentle retinoid"
WHAT_PAIR = "A pair of {kind}"  # a kind that comes in pairs (PAIR_KINDS): "A pair of headphones"
WHAT_PLURAL = "{Kind}"  # another kind whose plural is itself: "Bed sheets" (5 Dec 2026, after review)
WHAT_FROM = " from {maker}"
WHAT_RANGE = "The {brand} range of {kinds}, not one model."
WHAT_RANGE_MODEL = "The {brand} range of {kinds}. The model credible voices recommend most is the {model}."
WHAT_RANGE_TITLED = "{head} from {brand}, the model named most in its range."
WHAT_RANGE_FACTS = " The range is {facts}, as its maker states."
WHAT_LISTED = " Listed as {facts}."
SOURCE_RANGE_MAKER = "From the maker’s range page, checked {date}."
SOURCE_RANGE_SHOP = "From its range at {shop}, checked {date}."
SOURCE_PAGE_MAKER = "From the maker’s page, checked {date}."
SOURCE_PAGE_SHOP = "From its page at {shop}, checked {date}."
SOURCE_FACTS = "Facts checked {date}."
# The kinds whose plural is itself that come in pairs (review of 5 Dec 2026: "A pair of bed sheets" had read as one).
# Another such kind ("bed sheets", "cutlery", "nappies", "speakers") is named as it is: "Bed sheets from Dune."
PAIR_KINDS = frozenset({
    "binoculars", "boots", "boxing gloves", "dress shoes", "dumbbells", "earbuds", "football boots", "gloves",
    "headphones", "hiking boots", "jeans", "kitchen scissors", "knitting needles", "leggings", "pet nail clippers",
    "pruners", "pyjamas", "running shoes", "sandals", "shoes", "slippers", "sneakers", "socks", "sunglasses",
    "supportive shoes", "swimming goggles", "trekking poles", "trousers", "wellies", "work boots", "work shoes"})


def facts_words(facts: Mapping[str, bool | str]) -> list[str]:
    """A facts entry's facts in words, in FACT_ORDER; the strength is left out (it goes before the kind)."""
    words = []
    for fact in FACT_ORDER:
        if fact not in facts:
            continue
        value = facts[fact]
        if fact == "filters":
            words.append(f"with {value} filters")
        elif fact == "finish":
            words.append(f"a {value} finish")
        elif fact == "texture":
            words.append(f"{value} in texture")
        elif (fact, value) in FACT_WORDS:
            words.append(FACT_WORDS[(fact, value)])
    return words


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", text.lower().replace("-", " ")).strip()


def _shop_is_maker(shop: str, name: str) -> bool:
    """Whether a page's shop is the product's maker: its name (without " UK") opens the product's name or stands in it."""
    shop_words, name_words = _plain(re.sub(r"\s+UK$", "", shop)), _plain(name)
    return bool(shop_words) and (name_words.startswith(shop_words) or f" {shop_words} " in f" {name_words} ")


def _head(product_type: str, strength: str | None = None) -> str:
    """A product's kind as the head of its what line: "A frying pan", "A gentle retinoid", "A pair of headphones" (a
    kind that comes in pairs, PAIR_KINDS) or "Bed sheets" (another kind whose plural is itself)."""
    noun = f"{strength} {_shown_kind(product_type)}" if strength else _shown_kind(product_type)
    if plural(product_type) != product_type:
        return WHAT_HEAD.format(a=_article(noun).capitalize(), kind=noun)
    if product_type in PAIR_KINDS:
        return WHAT_PAIR.format(kind=noun)
    return WHAT_PLURAL.format(Kind=noun[:1].upper() + noun[1:])


def brand_of_line(name: str, product_type: str) -> str:
    """A range's brand as its title shows it: the title without " line" and the kind's words at its end ("Acme frying pan
    line": "Acme")."""
    words = re.sub(r"\s+line$", "", name).split()
    kind_words = {w.lower() for w in product_type.split()} | {w.lower() for w in plural(product_type).split()}
    while len(words) > 1 and words[-1].lower() in kind_words:
        words.pop()
    return " ".join(words)


def _host(url: str | None) -> str:
    return (urlsplit(url).netloc.lower().removeprefix("www.")) if url else ""


def describe(name: str, product_type: str | None, *, is_line: bool, model: str | None = None, line: str | None = None,
             facts: ProductFacts | None = None, page: ProductPage | None = None, range_entry: BrandLine | None = None,
             brand_entry: BrandLine | None = None, caution: str = "Note: {reason}.") -> ShownDescription | None:
    """What a pick is (line 1). `name` as shown; `product_type` its own kind (None: no line); `is_line` whether it is a
    brand's whole range; for a range, `model` its most named model on the card ("Most named model") and `line` its
    range's name when it is titled by its leading model; `facts` the facts entry the card found for it (its cautions'
    own); `page` its researched page; `range_entry` a range's brand-lines entry when the card links its range page;
    `brand_entry` a named product's brand's entry, which names its maker when no page does. `caution` words the facts
    entry's note as the card's cautions do."""
    if not product_type:
        return None
    kinds = plural(product_type)
    fact_words = facts_words(facts.facts) if facts is not None else []
    note = caution.format(reason=facts.shown_note) if facts is not None and facts.shown_note else None
    if is_line:
        brand = brand_of_line(line or name, product_type)
        if line:  # titled by its range's leading model: one model
            text = WHAT_RANGE_TITLED.format(head=_head(product_type), brand=brand)
        elif model:
            text = WHAT_RANGE_MODEL.format(brand=brand, kinds=kinds, model=model)
        else:
            text = WHAT_RANGE.format(brand=brand, kinds=kinds)
        source, checked, said, maker = None, None, None, False
        if range_entry is not None and range_entry.sells and range_entry.range_page:
            maker = range_entry.range_shop is None
            source, checked = range_entry.range_page, range_entry.checked_on
            said = (SOURCE_RANGE_MAKER.format(date=_day(checked)) if maker
                    else SOURCE_RANGE_SHOP.format(shop=range_entry.range_shop, date=_day(checked)))
        elif page is not None:
            maker = _shop_is_maker(page.shop, re.sub(r"\s+line$", "", line or name))
            source, checked = page.page, page.checked_on
            said = (SOURCE_PAGE_MAKER.format(date=_day(checked)) if maker
                    else SOURCE_PAGE_SHOP.format(shop=page.shop, date=_day(checked)))
        if fact_words:
            by_maker = maker and _host(source) in {_host(s) for s in facts.sources}
            text += (WHAT_RANGE_FACTS if by_maker else WHAT_LISTED).format(facts=_join(fact_words))
            if source is None:
                source, checked, said = facts.sources[0], facts.checked_on, SOURCE_FACTS.format(date=_day(facts.checked_on))
            elif facts.checked_on != checked:  # the facts have their own entry and day: both are said
                said += " " + SOURCE_FACTS.format(date=_day(facts.checked_on))
        return ShownDescription(_curly(text), source, checked.isoformat() if checked else None, said,
                                note if fact_words else None)
    maker = None
    if page is not None and _shop_is_maker(page.shop, name):
        maker = re.sub(r"\s+UK$", "", page.shop)
    elif brand_entry is not None and page is None and _plain(name).startswith(_plain(brand_entry.brand)):
        maker = brand_entry.brand
    strength = STRENGTH_WORDS.get(facts.facts.get("strength")) if facts is not None else None
    head = _head(product_type, strength)
    if maker:
        head += WHAT_FROM.format(maker=maker)
    text = WHAT_NAMED.format(head=head, facts=_join(fact_words)) if fact_words else head + "."
    if facts is not None:
        source, checked, said = facts.sources[0], facts.checked_on, SOURCE_FACTS.format(date=_day(facts.checked_on))
    elif page is not None:
        source, checked = page.page, page.checked_on
        said = (SOURCE_PAGE_MAKER.format(date=_day(checked)) if maker
                else SOURCE_PAGE_SHOP.format(shop=page.shop, date=_day(checked)))
    else:
        source, checked, said = None, None, None
    return ShownDescription(_curly(text), source, checked.isoformat() if checked else None, said, note)


# --- 2. Why it is ahead ---

WHY_AHEAD = "Ahead of pick {rank}, {name}: {counts}."
WHY_AHEAD_ASKED = "Ahead of pick {rank}, {name}, on what you asked for: {said}."
WHY_ASKED_ONLY_IT = "credible voices praise it for {features} but not pick {rank}"
WHY_ASKED_BOTH = "credible voices praise it for {features}, pick {rank} only for {theirs}"
WHY_ALSO = " It also has {counts}."
WHY_SCORE = "Ahead of pick {rank}, {name}, on the ranking’s weighted score."
WHY_AGAINST = " Against that, it has {counts}."
WHY_PLACE = "In {place} place: {counts}."
WHY_ONLY = "The only pick the evidence supports so far: {counts}."
WHY_AFTER_NONE = "Placed after pick {rank} on what you asked for: no credible voice praises it for {features}. "
WHY_AFTER_BOTH = ("Placed after pick {rank} on what you asked for: credible voices praise it for {features}, pick {rank} "
                  "for {theirs}. ")
WHY_IT_HAS = "It has {counts}."
WHY_NO_WARNINGS = "The only pick here with no credible warnings."
WHY_FEWEST_WARNINGS = "The fewest credible warnings of the {n}."
WHY_MOST_LONG = "The most long-term use of the {n}."
WHY_MOST_THREADS = "The most threads of the {n}."
WHY_MOST_HIGH = "The most high-credibility voices of the {n}."
PLACES = {2: "second", 3: "third"}
NUMBER_WORDS = {2: "two", 3: "three"}


def _ahead_on(a: PickCounts, b: PickCounts) -> list[tuple[str, str]]:
    """The counts the higher pick leads on, in the ranking's key order (engine.rank._rank_order: must-haves, then
    credible voices, threads, high-credibility voices), then what the score weighs (voices about what was asked,
    long-term use, warnings). A count with a short and a long form is "short|long" (_worded)."""
    out = []
    if a.unconfirmed < b.unconfirmed:
        out.append(("must-haves", f"fewer of your must-haves left unconfirmed ({_nn(a.unconfirmed)} to {_nn(b.unconfirmed)})"))
    if a.voices > b.voices:
        out.append(("voices", f"{_counted(a.voices, 'credible voice', 'credible voices')} to {_nn(b.voices)}"))
    if a.threads > b.threads:
        out.append(("threads", f"{_counted(a.threads, 'thread', 'threads')} to {_nn(b.threads)}"))
    if a.high > b.high:
        out.append(("high", f"{_counted(a.high, 'high-credibility voice', 'high-credibility voices')} to {_nn(b.high)}"))
    if a.need > b.need and a.needs:
        out.append(("need", f"{a.need} about {a.needs} to {_nn(b.need)}|"
                            f"{_counted(a.need, 'credible voice', 'credible voices')} about {a.needs} to {_nn(b.need)}"))
    if a.long_term > b.long_term:
        out.append(("long", f"{a.long_term} after long-term use to {_nn(b.long_term)}|"
                            f"{_counted(a.long_term, 'credible voice', 'credible voices')} after long-term use to "
                            f"{_nn(b.long_term)}"))
    if a.warnings < b.warnings:
        out.append(("warnings", f"fewer credible warnings ({_nn(a.warnings)} to {_nn(b.warnings)})"))
    return out


def _behind_on(a: PickCounts, b: PickCounts) -> list[tuple[str, str]]:
    """Where the higher pick is behind, as its meter, support line and reason show it: fewer credible voices, threads,
    high-credibility voices or voices after long-term use, or more credible warnings. The sentence never hides them
    (threads and long-term use since the review of 5 Dec 2026: the line had said only what it led on there)."""
    out = []
    if a.voices < b.voices:
        out.append(("voices", f"{_some(a.voices, 'credible voice', 'credible voices')} to {b.voices}"))
    if a.threads < b.threads:
        out.append(("threads", f"{_some(a.threads, 'thread', 'threads')} to {b.threads}"))
    if a.high < b.high:
        out.append(("high", f"{_some(a.high, 'high-credibility voice', 'high-credibility voices')} to {b.high}"))
    if a.long_term < b.long_term:
        out.append(("long", f"{_nn(a.long_term)} after long-term use to {b.long_term}|"
                            f"{_some(a.long_term, 'credible voice', 'credible voices')} after long-term use to "
                            f"{b.long_term}"))
    if a.warnings > b.warnings:
        out.append(("warnings", f"{_counted(a.warnings, 'credible warning', 'credible warnings')} to {_nn(b.warnings)}"))
    return out


def _worded(phrases: list[tuple[str, str]]) -> list[str]:
    """A count with two forms reads short right after the credible voices ("6 credible voices to 4, 3 about sensitive
    skin to 1") and long anywhere else ("3 credible voices after long-term use to none")."""
    out, voices_said = [], False
    for key, phrase in phrases:
        short, _, long = phrase.partition("|")
        out.append(short if (voices_said or not long) else long)
        voices_said = voices_said or key == "voices"
    return out


def _counts_tail(a: PickCounts) -> str:
    voices = f"{_counted(a.voices, 'credible voice', 'credible voices')} across {_counted(a.threads, 'thread', 'threads')}"
    if a.long_term == 0:
        long = "none after long-term use"
    elif a.long_term == a.voices:
        long = ("both" if a.voices == 2 else "all") + " after long-term use"
    else:
        long = f"{a.long_term} after long-term use"
    warnings = ("no credible warnings" if a.warnings == 0
                else _counted(a.warnings, "credible warning", "credible warnings"))
    return f"{voices}, {long} and {warnings}"


def _why_pair(a: PickCounts, b: PickCounts) -> ShownWhy:
    ahead, behind = _ahead_on(a, b), _behind_on(a, b)
    if a.unconfirmed == b.unconfirmed and len(a.features) > len(b.features):  # what was asked for decided
        extra = [f for f in a.features if f not in b.features]
        said = (WHY_ASKED_ONLY_IT.format(features=_join(extra), rank=b.rank) if not b.features
                else WHY_ASKED_BOTH.format(features=_join(a.features), rank=b.rank, theirs=_join(b.features)))
        text = WHY_AHEAD_ASKED.format(rank=b.rank, name=b.name, said=said)
        rest = _worded([(key, phrase) for key, phrase in ahead if key != "must-haves"][:2])
        if rest:
            text += WHY_ALSO.format(counts=_join(rest))
    elif ahead:
        text = WHY_AHEAD.format(rank=b.rank, name=b.name, counts=_join(_worded(ahead[:3])))
    else:
        text = WHY_SCORE.format(rank=b.rank, name=b.name)
    if behind:
        text += WHY_AGAINST.format(counts=_join(_worded(behind)))
    return ShownWhy(_curly(text), b.key)


def _why_last(a: PickCounts, before: PickCounts | None, everyone: Sequence[PickCounts]) -> ShownWhy:
    n = len(everyone)
    if n == 1:
        return ShownWhy(_curly(WHY_ONLY.format(counts=_counts_tail(a))), None)
    if before is not None and before.unconfirmed == a.unconfirmed and len(before.features) > len(a.features):
        missing = [f for f in before.features if f not in a.features]
        text = (WHY_AFTER_NONE.format(rank=before.rank, features=_join(missing)) if not a.features
                else WHY_AFTER_BOTH.format(rank=before.rank, features=_join(a.features), theirs=_join(before.features)))
        text += WHY_IT_HAS.format(counts=_counts_tail(a))
    else:
        text = WHY_PLACE.format(place=PLACES.get(a.rank, f"{a.rank}th"), counts=_counts_tail(a))
    others = [o for o in everyone if o is not a]
    of = NUMBER_WORDS.get(n, str(n))
    if a.warnings == 0 and all(o.warnings > 0 for o in others):
        text += " " + WHY_NO_WARNINGS
    elif all(a.warnings < o.warnings for o in others):
        text += " " + WHY_FEWEST_WARNINGS.format(n=of)
    elif all(a.long_term > o.long_term for o in others):
        text += " " + WHY_MOST_LONG.format(n=of)
    elif all(a.threads > o.threads for o in others):
        text += " " + WHY_MOST_THREADS.format(n=of)
    elif all(a.high > o.high for o in others):
        text += " " + WHY_MOST_HIGH.format(n=of)
    return ShownWhy(_curly(text), None)


def why_lines(picks: Sequence[PickCounts]) -> list[ShownWhy]:
    """Each pick's why line (line 2), in the picks' order: against the next pick, and the last pick its place."""
    return [_why_pair(a, picks[i + 1]) if i + 1 < len(picks) else _why_last(a, picks[i - 1] if i else None, picks)
            for i, a in enumerate(picks)]


# --- 3. Who is speaking ---

WRITER_LEVEL = "{level}-credibility voice"
WRITER_USED_FOR = "Has used it for {span}"
WRITER_USED_SINCE = "Has used it since {year}"
WRITER_LONG_TERM = "Long-term user"
WRITER_USED = "Has used it"
WRITER_ACTIVE = "Active on Reddit since {year}"
WRITER_RECEIVED = ", with well-received comments"
WRITER_ONLY_RECEIVED = "Comments well received on Reddit"
WRITER_ESTABLISHED = "Established on Reddit"
WRITER_ESTABLISHED_RECEIVED = "Established on Reddit, with well-received comments"
WRITER_UNKNOWN = "Standing on Reddit unknown"
WRITER_FLAIR = "Expert flair, not verified"
WRITER_FLAW = "Also names a flaw"
WRITER_COMPARES_ONE = "Compares it with another"
WRITER_COMPARES = "Compares it with {n} others"
WRITER_DETAILS = "Gives specific details"
WRITER_SIGNALS = 2  # at most this many chips said again in plain words
USE_SPANS = {"few years": "a few years", "couple years": "a couple of years"}


def _use_length(badges: Sequence[str]) -> str | None:
    for badge in badges:
        if badge == "used for a long time":
            return WRITER_USED_FOR.format(span="a long time")
        if found := re.fullmatch(r"since (\d{4})", badge):
            return WRITER_USED_SINCE.format(year=found.group(1))
        if found := re.fullmatch(r"(.+) of use", badge):
            return WRITER_USED_FOR.format(span=USE_SPANS.get(found.group(1), found.group(1)))
    return None


def writer_line(voice: str | None, evidence: str | None, badges: Sequence[str], active_since: int | None,
                warning: bool) -> str:
    """Who a quote's writer is (line 3), from what the answer already shows of them: their voice's level, how long they
    used it (its chip, else its evidence), the year they have been active on Reddit since (the date the account-age
    chip counts from) and whether their comments are well received (the karma-per-contribution chip), then at most
    WRITER_SIGNALS of the chips in plain words. A downside (`warning`) never says its writer names a flaw: a warning is
    one."""
    parts = []
    if voice in ("high", "medium", "low"):
        parts.append(WRITER_LEVEL.format(level=voice.capitalize()))
    use = _use_length(badges)
    if use:
        parts.append(use)
    elif evidence == "long-term use":
        parts.append(WRITER_LONG_TERM)
    elif evidence == "short-term use":
        parts.append(WRITER_USED)
    received = any(b.endswith("karma per contribution") for b in badges)
    established = any(b.startswith("account ") and " years old" in b for b in badges)
    if active_since:
        parts.append(WRITER_ACTIVE.format(year=active_since) + (WRITER_RECEIVED if received else ""))
    elif received or established:
        parts.append(WRITER_ESTABLISHED_RECEIVED if received and established
                     else WRITER_ONLY_RECEIVED if received else WRITER_ESTABLISHED)
    else:
        parts.append(WRITER_UNKNOWN)
    plain = []
    if any(b.startswith("flair says") for b in badges):
        plain.append(WRITER_FLAIR)
    if "mentions flaws" in badges and not warning:
        plain.append(WRITER_FLAW)
    for badge in badges:
        if found := re.fullmatch(r"compares (\d+) alternatives?", badge):
            n = int(found.group(1))
            plain.append(WRITER_COMPARES_ONE if n == 1 else WRITER_COMPARES.format(n=n))
    if "specific details" in badges:
        plain.append(WRITER_DETAILS)
    return _curly(". ".join(parts + plain[:WRITER_SIGNALS]) + ".")


# --- 4. Any model in the range ---

ANY_MODEL = "Any current {brand} {kind}."
ANY_MODEL_ONE = " The model credible voices name most is {models}."
ANY_MODEL_NAMED = "the {model} ({n})"
ANY_MODEL_NO_AGREEMENT = " Its backers do not agree on one model."
ANY_MODEL_NONE = " Its backers name no model."
# Words that describe rather than name a model: what is left of a model's name holding one is no model's name.
MODEL_DESCRIPTORS = frozenset({"enameled", "enamelled", "enamel", "waterproof", "insulated", "non", "adjustable",
                               "adjustables", "green", "black", "white", "brushless", "cordless", "heavy", "duty",
                               "original", "new", "old"})


def model_label(model: str, brand: str, product_type: str) -> str | None:
    """A model's own words: its name without its range's brand and the kind's words; None when what is left doesn't look
    like a model's name (1 to 3 words, each capitalised or holding a digit, a letter among them, no describing word such
    as "enameled" or "brushless")."""
    drop = ({w.lower() for w in brand.split()} | {w.lower() for w in product_type.split()}
            | {w.lower() for w in plural(product_type).split()} | {"line"})
    rest = [t for t in model.split() if re.sub(r"[^\w'-]", "", t).lower() not in drop]
    if not 1 <= len(rest) <= 3:
        return None
    rest = [t[0].upper() + t[1:] if re.fullmatch(r"[a-z]\d+", t) else t for t in rest]
    looks_like = all((t[:1].isupper() or any(c.isdigit() for c in t)) and re.sub(r"\W", "", t).lower() not in MODEL_DESCRIPTORS
                     for t in rest)
    label = " ".join(rest)
    return label if looks_like and re.search(r"[A-Za-z]", label) else None


def _leads(models: Sequence[RangeModel]) -> bool:
    """Whether the most named of a range's models (most named first) has more credible voices than every other."""
    return bool(models) and (len(models) == 1 or models[0].voices > models[1].voices)


def model_leads(model: str | None, models: Sequence[RangeModel] | None) -> bool:
    """Whether a range card's model (its "Most named model") is the one model its credible voices recommend most (review
    of 5 Dec 2026): first among all its models counted (`models`, RangeModel), known or not, with more voices than any
    other, and a name giving one model. The card's model is the most recommended we know as one product, which may trail
    a model we don't know ("Pure Cadence") or hold two ("Adrenaline/Glycerine")."""
    return bool(model and models and models[0].name == model and models[0].one and _leads(models))


def any_model_note(line_name: str, product_type: str | None, models: Sequence[RangeModel] | None) -> str | None:
    """The note under a range that names no model (line 4): any current model of the brand's kind will do, then what its
    credible voices say of its models (`models`, RangeModel, most named first; None when they were not counted):

    - the model they name most, with how many name it, when it leads every other model, has at least
      BRAND_MODEL_MIN_CREDIBLE voices, is one we know as one product (the card's own rule, as its "Most named model"
      is chosen) and its name reads as a model's (model_label);
    - that they do not agree on one, when two or more models share the most voices, whatever their names;
    - that they name none, when no credible voice names a model;
    - else nothing more: one model leads but we can't stand behind its name, or one voice names one model.

    Review of 5 Dec 2026: the note had named models the card's rule refused (writers' sizes, old models), read only the
    three models named most before their names, so a model tied with the one named was left out, and said "do not
    agree" when one voice named one model. Those voices are counted apart from the range's own (they name a model, not
    the range), so a model may have more than the range's meter. None without a kind."""
    if not product_type:
        return None
    brand = brand_of_line(line_name, product_type)
    text = ANY_MODEL.format(brand=brand, kind=_shown_kind(product_type))
    if models is None:
        return _curly(text)
    if not models:
        return _curly(text + ANY_MODEL_NONE)
    if not _leads(models):
        return _curly(text + ANY_MODEL_NO_AGREEMENT)
    top = models[0]
    label = model_label(top.name, brand, product_type)
    if top.known and label and top.voices >= BRAND_MODEL_MIN_CREDIBLE:
        text += ANY_MODEL_ONE.format(models=ANY_MODEL_NAMED.format(model=label, n=top.voices))
    return _curly(text)
