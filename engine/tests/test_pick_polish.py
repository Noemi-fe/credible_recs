"""Pick polish (decided by Claude, the orchestrator, 10 Oct 2026, as Noemi asked): three fixes to what a pick shows.

1. A brand pick never appears next to its own specific product. "first chef's knife under £100" showed both
   "Victorinox (their chef knives)" and "Victorinox chef's knife". When both qualify, the specific product stays and the
   brand pick steps aside (listed on the result with the product it stepped aside for); its support isn't added to
   the product's, so nothing counts twice.
2. A brand pick can't be checked against product facts (a brand has many products), so when the request has a hard
   requirement its product type can have (PFAS-free, non-stick, fragrance-free...), brand picks are left out and
   listed with the reason. "non-stick frying pan without PFAS" showed "Tramontina (their frying pans)", whose non-stick
   pans are mostly PTFE-coated.
3. Care tips most writers agree on come first: tips that say the same thing are grouped, the group with the most
   distinct credible writers is shown first, and repairs ("smooth with an angle grinder") come after looking-after
   tips ("descale with vinegar").

Every library, product and tip here is made up; no test reads data/.
"""

from datetime import date, timedelta
from itertools import count

import pytest

from engine import config
from engine.answer import unverified_claims, write_answer
from engine.care_tips import CareTip, CareTips, credible_care_tips, is_repair, similar_tips, tips_by_agreement
from engine.extract import Extraction, check_extraction
from engine.group_products import ProductGroup, ProductMention
from engine.models import Thread
from engine.pipeline import FoldedBrandPick, _same_brand, answer_request
from engine.product_facts import NotSuited, hard_requirements, uncheckable_brand_reason
from engine.query import parse_query
from engine.tests.factories import make_comment, make_thread
from engine.tests.ranking_factories import bodies_for
from engine.tests.test_answer import kitchen_case
from engine.tests.test_pipeline import FakeLive, made_up_price, praise, skillet_library, write_library

TODAY = date(2026, 10, 9)


def names(result) -> list[str]:
    # Changed on purpose 26 Oct 2026 (the names builder; Noemi's decision 3): a line pick whose leading model clearly leads
    # is titled by that model, the line's name in `line`; these tests are about the lines and the products, so a pick is
    # named by its line when it has one.
    return [pick.line or pick.name for pick in result.answer.picks]


# --- 1. A brand pick steps aside for its own specific product ---

def knife_library(tmp_path, fibrox: tuple[int, int] = (2, 2)):
    """Two chef knife threads. "Victorinox" fits two Victorinox knives (so it is a brand pick), praised twice in each
    thread; the Victorinox Fibrox chef knife is praised `fibrox` times in each; the Mac and the Tojiro three times."""
    first, second = fibrox
    return write_library(tmp_path, {
        "1knif01": ("Best first chef knife?", "Budget about 100.", [
            praise("v1a", "Victorinox", 5), praise("v1b", "Victorinox", 6),
            *[praise(f"f1{i}", "Victorinox Fibrox chef knife", 3 + i) for i in range(first)],
            praise("r1a", "Victorinox Rosewood chef knife", 4),
            praise("m1a", "Mac Mighty chef knife", 7), praise("m1b", "Mac Mighty chef knife", 8),
            praise("t1a", "Tojiro DP gyuto", 5), praise("t1b", "Tojiro DP gyuto", 6),
        ]),
        "1knif02": ("Which chef knife lasts?", "Mine chipped.", [
            praise("v2a", "Victorinox", 9), praise("v2b", "Victorinox", 10),
            *[praise(f"f2{i}", "Victorinox Fibrox chef knife", 5 + i) for i in range(second)],
            praise("m2a", "Mac Mighty chef knife", 4), praise("t2a", "Tojiro DP gyuto", 3),
        ]),
    }, community="chefknives")


KNIFE_REQUEST = "first chef knife for a home cook"
# Changed on purpose 12 Oct 2026 (Noemi's wording): a brand pick is shown as the brand's line; it was "Victorinox (their
# chef knives)". So are the other brand picks below (Tramontina, Oxo, Lodge, Fellow Stagg).
VICTORINOX = "Victorinox chef knife line"
FIBROX = "Victorinox Fibrox chef knife"


def test_a_brand_pick_steps_aside_for_its_own_specific_product_when_both_qualify(tmp_path):
    result = answer_request(KNIFE_REQUEST, library_dir=knife_library(tmp_path), prices=[], today=TODAY)
    # Before the fix: Victorinox (their chef knives), Victorinox Fibrox chef knife, Mac Mighty chef knife.
    assert names(result) == [FIBROX, "Mac Mighty chef knife", "Tojiro DP gyuto"]
    assert result.folded_brand_picks == [FoldedBrandPick(VICTORINOX, FIBROX)]
    assert VICTORINOX not in [p.name for p in result.ranking.products]
    assert unverified_claims(result.answer, result.bodies) == []


def test_the_brand_picks_support_counts_for_nothing_so_nothing_counts_twice(tmp_path):
    result = answer_request(KNIFE_REQUEST, library_dir=knife_library(tmp_path), prices=[], today=TODAY)
    fibrox = next(p for p in result.ranking.products if p.name == FIBROX)
    assert fibrox.breakdown.credible_recommends == 4  # its own four, not the brand's four on top
    pick = next(p for p in result.answer.picks if p.name == FIBROX)
    assert all(quote.comment_id.startswith("f") for quote in pick.quotes)


def test_a_brand_pick_stays_when_its_specific_product_doesnt_qualify(tmp_path):
    result = answer_request(KNIFE_REQUEST, library_dir=knife_library(tmp_path, fibrox=(2, 0)), prices=[], today=TODAY)
    assert names(result) == [VICTORINOX, "Mac Mighty chef knife", "Tojiro DP gyuto"]
    assert result.folded_brand_picks == []


def test_the_brand_pick_comes_back_when_the_live_check_drops_its_products_support(tmp_path):
    # Since 10 Oct 2026 (evening) a brand pick steps aside only for its own product when that product is shown, so this
    # starts from the library where the Fibrox is shown (4 recommendations), and the live check takes 2 of them away.
    lib = knife_library(tmp_path)
    before = answer_request(KNIFE_REQUEST, library_dir=lib, prices=[], today=TODAY)
    assert FIBROX in names(before) and VICTORINOX not in names(before)
    fibrox = next(pick for pick in before.answer.picks if pick.name == FIBROX)
    gone = {quote.comment_id for quote in fibrox.quotes[:2]}
    after = answer_request(KNIFE_REQUEST, library_dir=lib, prices=[], today=TODAY, live_checker=FakeLive(gone=gone))
    assert after.live_dropped == {"gone": 2}
    assert names(after)[0] == VICTORINOX and FIBROX not in names(after)  # 2 credible recommendations left: not enough
    assert after.folded_brand_picks == []


def group(name: str, *other_names: str, loose: bool = False, category: str = "kitchen") -> ProductGroup:
    mentions = [ProductMention("t1", f"c{i}", n, category, "recommend") for i, n in enumerate((name,) + other_names)]
    return ProductGroup(f"{category}:{name.lower()}", name, category, mentions, loose)


@pytest.mark.parametrize("brand, product", [
    (group("Victorinox", loose=True), group("Victorinox chef’s knife")),  # the brand's words start the name
    (group("Le Creuset", loose=True), group("Le Creuset Signature skillet")),
    (group("CeraVe cleanser", loose=True, category="skincare"),
     group("CeraVe Hydrating Cleanser", category="skincare")),  # module 4 says it is one of the line's products
    (group("Lodge", "lodge", loose=True), group("Blacklock skillet", "Lodge Blacklock skillet")),  # any of its names
])
def test_a_brands_own_product(brand, product):
    assert _same_brand(brand, product)


@pytest.mark.parametrize("brand, product", [
    (group("Victorinox", loose=True), group("Wusthof Classic chef knife")),
    (group("Lodge", loose=True), group("Field Company skillet")),
    (group("Mac", loose=True), group("Tojiro DP gyuto")),
])
def test_another_brands_product(brand, product):
    assert not _same_brand(brand, product)


# --- 2. Brand picks and hard requirements ---

def pan_library(tmp_path):
    """Two frying pan threads. "Tramontina" fits two Tramontina pans (a brand pick), praised four times; neither of its
    pans qualifies on its own. The GreenPan and the Misen are praised three times each."""
    return write_library(tmp_path, {
        "1pan001": ("Best non-stick frying pan?", "Mine is peeling.", [
            praise("p1a", "Tramontina", 5), praise("p1b", "Tramontina", 6),
            praise("p1c", "Tramontina Professional frying pan", 3),
            praise("p1d", "Tramontina Professional frying pan", 4),
            praise("p1e", "Tramontina tri-ply frying pan", 2),
            praise("p1f", "GreenPan Valencia frying pan", 4), praise("p1g", "GreenPan Valencia frying pan", 5),
            praise("p1h", "Misen frying pan", 4), praise("p1i", "Misen frying pan", 5),
        ]),
        "1pan002": ("Which frying pan lasts?", "Ten years, ideally.", [
            praise("p2a", "Tramontina", 8), praise("p2b", "Tramontina", 9),
            praise("p2c", "GreenPan Valencia frying pan", 6), praise("p2d", "Misen frying pan", 6),
        ]),
    }, community="BuyItForLife")


TRAMONTINA = "Tramontina frying pan line"


def test_a_brand_pick_is_left_out_when_the_request_has_a_hard_requirement(tmp_path):
    # Changed on purpose 13 Oct 2026 (Noemi's decision 1 of 13 Oct: a brand line may still be listed under Skip these
    # when its credible warnings put it there): the line is ranked again, but it is never a pick nor Also worth a look,
    # so it was taken out of the ranking's products before.
    result = answer_request("non-stick frying pan without PFAS", library_dir=pan_library(tmp_path), prices=[],
                            product_facts=[], today=TODAY)
    assert TRAMONTINA not in names(result) and TRAMONTINA not in [p.name for p in result.ranking.qualifying]
    assert TRAMONTINA not in [item.name for item in result.answer.worth_a_look + result.answer.skip]
    assert result.left_out_not_suited == [NotSuited(TRAMONTINA, "a whole brand can't be checked for PFAS or a "
                                                                "non-stick coating")]
    assert names(result) == ["GreenPan Valencia frying pan", "Misen frying pan"]


def test_a_brand_line_warned_against_is_listed_under_skip_these_under_a_hard_requirement(tmp_path):
    # Noemi's decision 1 of 13 Oct 2026: a whole brand can't be checked for PFAS, so it is never a pick; but when its
    # credible warnings put it on the skip list, it is listed there (b04 had lost a moisturiser line warned against by 12
    # credible writers once its writers' name for it was read as the brand's line).
    warn = lambda cid, months: (cid, "Tramontina", f"My Tramontina pan died after {months} months of daily use, avoid it.",
                                "warn")
    library = write_library(tmp_path, {
        "1pan003": ("Best non-stick frying pan?", "Mine is peeling.", [
            warn("w3a", 5), warn("w3b", 6), praise("w3c", "Tramontina Professional frying pan", 3),
            praise("w3d", "Tramontina tri-ply frying pan", 2),
            praise("w3e", "GreenPan Valencia frying pan", 4), praise("w3f", "GreenPan Valencia frying pan", 5),
        ]),
        "1pan004": ("Which frying pan lasts?", "Ten years, ideally.", [
            warn("w4a", 4), praise("w4b", "GreenPan Valencia frying pan", 6),
        ]),
    }, community="BuyItForLife")
    for request in ("non-stick frying pan without PFAS", "frying pan that lasts"):
        result = answer_request(request, library_dir=library, prices=[], product_facts=[], today=TODAY)
        assert TRAMONTINA in [item.name for item in result.answer.skip], request
        assert TRAMONTINA not in names(result) + [item.name for item in result.answer.worth_a_look]
        assert unverified_claims(result.answer, result.bodies) == []


def test_a_brand_level_facts_entry_lets_a_brand_pick_be_checked(tmp_path):
    # Found in b10, 10 Oct 2026 (late): GreenPan's own FAQ says all its pans are PFAS-free (the facts entry "GreenPan"),
    # yet "GreenPan (their frying pans)" was left out as a whole brand that can't be checked, splitting GreenPan's
    # support. Like a price entry under a brand's name (OXO's kettles), a facts entry under the brand's name, alone or
    # followed only by the product type's words, speaks for the brand: its facts are checked like a product's, and the
    # pick is shown under the entry's name. An entry for one of its products doesn't.
    from engine.tests.test_product_facts import known

    library = pan_library(tmp_path)
    run = lambda facts: answer_request("non-stick frying pan without PFAS", library_dir=library, prices=[],
                                       product_facts=facts, today=TODAY)
    # Changed on purpose 12 Oct 2026 (Noemi's wording): an entry under the brand's own name speaks for its whole line,
    # so the pick is shown as that line, "<entry's name> <type> line" (it was the entry's name alone, "Tramontina"); an
    # entry's name that already says the type ("Tramontina frying pans") was shown as it is. Changed on purpose 13 Oct
    # 2026 (Noemi's decision 3 of 13 Oct): every brand line is "<Brand> <type> line", that one too.
    clean = run([known("Tramontina", category="kitchen", product_type="frying pan", pfas_free=True, non_stick=True)])
    assert TRAMONTINA in names(clean) and TRAMONTINA not in [n.name for n in clean.left_out_not_suited]
    tramontina = next(p for p in clean.answer.picks if p.name == TRAMONTINA)
    assert tramontina.cautions == []
    unconfirmed = run([known("Tramontina frying pans", category="kitchen", product_type="frying pan", pfas_free=True)])
    pick = next(p for p in unconfirmed.answer.picks if p.name == TRAMONTINA)
    assert pick.cautions == ["Note: we couldn't confirm it's non-stick."]
    coated = run([known("Tramontina", category="kitchen", product_type="frying pan", pfas_free=False)])
    assert NotSuited(TRAMONTINA, "it isn't PFAS-free") in coated.left_out_not_suited
    one_pan = run([known("Tramontina Professional frying pan", category="kitchen", product_type="frying pan",
                         pfas_free=True, non_stick=True)])
    assert NotSuited(TRAMONTINA, "a whole brand can't be checked for PFAS or a non-stick coating") in (
        one_pan.left_out_not_suited)


def test_a_brand_pick_stays_when_the_request_has_no_hard_requirement(tmp_path):
    result = answer_request("frying pan that lasts", library_dir=pan_library(tmp_path), prices=[], product_facts=[],
                            today=TODAY)
    assert names(result)[0] == TRAMONTINA and result.left_out_not_suited == []


def test_a_requirement_the_product_type_cant_have_never_leaves_a_brand_out(tmp_path):
    # "for a beginner" asks for a gentle strength, but a cast iron skillet has no strength to check.
    result = answer_request("cast iron skillet for a beginner", library_dir=skillet_library(tmp_path), prices=[],
                            product_facts=[], today=TODAY)
    assert "Lodge cast iron skillet line" in names(result) and result.left_out_not_suited == []


@pytest.mark.parametrize("request_text, rules", [
    ("non-stick frying pan without PFAS that actually lasts", ["PFAS", "not non-stick"]),
    ("retinol for a beginner with sensitive skin", ["too strong", "prescription only"]),
    ("fragrance-free moisturiser for very dry skin", ["fragrance"]),
    ("sunscreen that doesn't leave a white cast", ["white cast"]),
    ("plastic-free electric kettle", ["plastic"]),
    ("frying pan for induction", ["not induction"]),
    ("moisturiser for oily skin", []),  # a soft rule only: a caution, never a reason to leave a product out
    ("first chef's knife under £100 for a home cook", []),  # "beginner", but a chef knife has no facts
    ("cast iron skillet for a beginner that will last decades", []),
    ("frying pan that lasts", []),
])
def test_the_hard_requirements_of_a_request(request_text, rules):
    assert hard_requirements(parse_query(request_text)) == rules


def test_the_reason_a_brand_pick_is_left_out_wording_decided_by_claude():
    assert config.BRAND_PICK_UNCHECKABLE == "a whole brand can't be checked for {requirements}"
    assert uncheckable_brand_reason(["PFAS"]) == "a whole brand can't be checked for PFAS"
    assert uncheckable_brand_reason(["too strong", "prescription only"]) == (
        "a whole brand can't be checked for strength or prescription-only formulas")
    assert uncheckable_brand_reason(["PFAS", "not non-stick", "not induction"]) == (
        "a whole brand can't be checked for PFAS, a non-stick coating or working on an induction hob")


def test_every_hard_rule_has_a_name_for_the_reason():
    hard = {name for name, rule in config.PRODUCT_FACT_RULES.items() if rule["hard"]}
    assert hard <= set(config.HARD_REQUIREMENT_NAMES)


# --- 3. Care tips most writers agree on ---

_ids = count(1)


def care(tip: str, writer: str | None, *, is_kind: bool = True, voice: str = "high",
         quote: str | None = None) -> CareTip:
    """One credible care tip from a comment of its own, written by `writer` (None: a deleted account)."""
    comment = f"cPol{next(_ids)}"
    return CareTip(about="chef knife" if is_kind else "Tojiro DP Gyuto", is_kind=is_kind, tip=tip,
                   quote=quote or f"Honestly: {tip}, from comment {comment}.", thread_id="t1", comment_id=comment,
                   comment_url=f"https://www.reddit.com/r/test/comments/t1/comment/{comment}/", voice=voice,
                   badges=("well upvoted",), author=writer)


def shown_tips(own=(), kind=(), bodies_extra=None) -> list[str]:
    ranking, bodies, _ = kitchen_case()
    bodies = bodies | bodies_for(*own, *kind) | (bodies_extra or {})
    answer = write_answer(ranking, bodies, "chef knife", care={"tojiro-dp-gyuto": CareTips(list(own), list(kind))})
    assert unverified_claims(answer, bodies) == []
    # Since 11 Oct 2026 (Noemi) a pick shows its own tips and the note at the end the kind's: what a reader sees about
    # this product, in that order.
    return [c.tip for c in answer.picks[0].care] + [c.tip for c in answer.care_note]


def test_the_tip_most_writers_agree_on_comes_first():
    # The one high voice's tip loses to three medium voices who say the same thing in their own words.
    tips = [care("use filtered water", "ann"),
            care("descale with vinegar", "bo", voice="medium"),
            care("Descale it with vinegar.", "cy", voice="medium"),
            care("descaling with white vinegar regularly", "di", voice="medium")]
    assert shown_tips(kind=tips) == ["Descale with vinegar.", "Use filtered water."]


def test_one_writer_counts_once_however_many_times_they_say_it():
    tips = [care("descale with vinegar", "ann"), care("descale with vinegar monthly", "ann"),
            care("descale it with vinegar", "ann"),
            care("use filtered water", "bo"), care("use filtered water only", "cy")]
    assert shown_tips(kind=tips) == ["Use filtered water.", "Descale with vinegar."]


def test_deleted_accounts_count_once_per_comment():
    tips = [care("use filtered water", "ann"), care("hand wash only", None), care("hand wash it only", None)]
    assert shown_tips(kind=tips) == ["Hand wash only.", "Use filtered water."]


def test_on_a_tie_the_higher_voice_comes_first():
    # Updated 11 Oct 2026 (Noemi): a pick's own tips and the kind's tips are shown apart (the kind's in the note at the
    # end), so the tie between them is gone; within each, the higher voice still comes first.
    medium, high = care("oil the blade", "ann", is_kind=False, voice="medium"), care("hand wash only", "bo", is_kind=False)
    kind_medium, kind_high = care("strop it", "cy", voice="medium"), care("hone it", "di")
    assert shown_tips(own=[medium, high], kind=[kind_medium, kind_high]) == [
        "Hand wash only.", "Oil the blade.", "Hone it.", "Strop it."]
    # tips_by_agreement itself still puts a product's own tip before its kind's on a full tie.
    own_high, kind_high = care("oil the blade", "ann", is_kind=False), care("hone it", "bo")
    assert [g[0].tip for g in tips_by_agreement(CareTips([own_high], [kind_high]))] == ["oil the blade", "hone it"]


def test_repairs_come_after_looking_after_the_product_however_many_agree():
    # Updated 11 Oct 2026: all kind tips here, so they meet in the note at the end (own and kind tips are shown apart).
    # Changed on purpose 12 Oct 2026 (Noemi): a repair story isn't advice on looking after the product, so answers leave
    # repairs out altogether; tips_by_agreement still puts them last.
    repairs = [care("Seal a leaking water gauge with silicone", "ann"),
               care("seal the leaking water gauge with silicone", "bo"),
               care("smooth with an angle grinder", "cy")]
    upkeep = care("descale regularly", "di", voice="medium")
    assert shown_tips(kind=[*repairs, upkeep]) == ["Descale regularly."]
    assert [g[0].tip for g in tips_by_agreement(CareTips([], [*repairs, upkeep]))][0] == "descale regularly"


def test_the_best_writers_tip_and_quote_are_shown_and_the_next_writers_when_it_fails():
    best = care("descale with vinegar", "ann", quote="Descale with vinegar every week, trust me.")
    next_best = care("descaling it with white vinegar", "bo", voice="medium")
    other = care("use filtered water", "cy")
    # ann's comment was edited since: her quote is no longer in it, so bo's tip and quote take its place.
    tips = shown_tips(kind=[best, next_best, other], bodies_extra={best.comment_id: "I use a descaler now."})
    assert tips == ["Descaling it with white vinegar.", "Use filtered water."]


def test_tips_are_grouped_best_supported_first_each_best_writer_first():
    a, b = care("use filtered water", "ann", voice="medium"), care("use filtered water only", "bo")
    c = care("glue the handle back", "cy")
    d = care("hand wash only", "di")
    groups = tips_by_agreement(CareTips([c], [a, d, b]))
    assert [[t.comment_id for t in g] for g in groups] == [[b.comment_id, a.comment_id], [d.comment_id], [c.comment_id]]


def test_a_tip_joins_a_group_only_when_it_says_the_same_as_the_groups_first_tip():
    # "rinse with water" is like the second tip but not the first: a group never drifts through a chain of tips
    # (on the library, chaining gathered 46 cast iron writers into one group through words like oil, water, soap).
    first, second = care("descale with vinegar", "ann"), care("descale with vinegar and rinse with water", "bo")
    third = care("rinse with water", "cy")
    groups = tips_by_agreement(CareTips([], [first, second, third]))
    assert [[t.comment_id for t in g] for g in groups] == [[first.comment_id, second.comment_id], [third.comment_id]]


@pytest.mark.parametrize("a, b", [
    ("descale every 6 months", "Descale it every 6 months."),  # the same tip (same_tip)
    ("descale with vinegar", "descaling with white vinegar regularly"),  # endings and extra words aside
    ("don't brew tea in it", "never brew tea in it"),
    ("descale every 6 months", "descale every 6 weeks"),
])
def test_tips_that_say_the_same_thing(a, b):
    assert similar_tips(a, b) and similar_tips(b, a)


@pytest.mark.parametrize("a, b", [
    ("descale every 6 months", "descale with citric acid"),  # one word in common is not enough
    ("grind at 12 for pour-over", "grind at 20 for pour-over"),  # different numbers: different advice
    ("wash it with soap", "don't wash it with soap"),  # one says the opposite
    ("keep separate kettles for plain water and for tea", "descale by boiling white vinegar in the water"),
    ("hand wash only", "use filtered water"),
])
def test_tips_that_say_different_things(a, b):
    assert not similar_tips(a, b) and not similar_tips(b, a)


@pytest.mark.parametrize("tip", [
    "Seal a leaking water gauge with silicone", "Smooth with an angle grinder", "glue the handle back on",
    "replace the gasket", "solder the loose wire", "sand it smooth", "Grind it flat for a smooth surface",
    "fill the crack with epoxy", "repair carefully: no toxins from glues", "sanding with sandpaper takes 2+ hours",
])
def test_a_repair(tip):
    assert is_repair(tip)


@pytest.mark.parametrize("tip", [
    "descale with vinegar", "only grind with the top cap on", "run it while adjusting the grind setting",
    "brush out stuck grounds", "season it after every wash", "hand wash only",
])
def test_looking_after_the_product_is_not_a_repair(tip):
    assert not is_repair(tip)


def test_a_care_tip_knows_its_writer():
    thread = Thread.model_validate(make_thread(id="1kett01", category="kitchen", comments=[
        make_comment("k1aaaa", "1kett01", body="Descale it every 6 months and it lasts forever.")]))
    extraction = Extraction.model_validate({
        "thread_id": "1kett01", "instructions_version": "extract-v7", "extracted_at": "2026-10-09T10:00:00Z",
        "extractor": "claude-code", "mentions": [],
        "care": [{"comment_id": "k1aaaa", "about": "electric kettle", "is_kind": True, "tip": "descale every 6 months",
                  "quote": "Descale it every 6 months and it lasts forever."}]})
    [tip] = credible_care_tips([thread], {thread.id: check_extraction(extraction, thread)})
    assert tip.author == "test_user_k1aaaa"


# --- 4. A brand pick whose own products here aren't sold in the UK (decided by Claude, 10 Oct 2026) ---
# Found in the 10 Oct 2026 run: "Cuisinart (their electric kettles)" was a pick for b06, from American writers whose
# Cuisinart kettles (the CPK-17) aren't sold in the UK. When every specific product of the brand in these threads is
# known not to be sold in the UK, its writers most likely mean those, so the brand pick is left out with them.

def test_a_brand_pick_is_left_out_when_all_its_own_products_here_arent_sold_in_the_uk(tmp_path):
    from engine.tests.test_availability import listed

    gone = [listed("Tramontina Professional frying pan", available=False),
            listed("Tramontina tri-ply frying pan", available=False)]
    result = answer_request("frying pan that lasts", library_dir=pan_library(tmp_path), prices=gone, product_facts=[],
                            today=TODAY)
    assert TRAMONTINA not in names(result) and TRAMONTINA not in [p.name for p in result.ranking.products]
    assert TRAMONTINA in result.left_out_unavailable


def test_a_brand_pick_stays_when_one_of_its_products_here_is_sold_or_not_checked(tmp_path):
    from engine.tests.test_availability import listed

    library = pan_library(tmp_path)
    for prices in ([listed("Tramontina Professional frying pan", available=False),
                    listed("Tramontina tri-ply frying pan", available=True)],
                   [listed("Tramontina Professional frying pan", available=False)]):  # tri-ply: not checked
        result = answer_request("frying pan that lasts", library_dir=library, prices=prices,
                                product_facts=[], today=TODAY)
        assert names(result)[0] == TRAMONTINA and TRAMONTINA not in result.left_out_unavailable


def oxo_library(tmp_path):
    """"Oxo" fits two Oxo kettles (a brand pick), praised four times across both threads; one of its kettles has no type
    word in its name; the Dualit and the Zojirushi are praised three times each."""
    return write_library(tmp_path, {
        "1oxo001": ("Best electric kettle that lasts?", "Mine died.", [
            praise("o1a", "Oxo", 5), praise("o1b", "Oxo", 6),
            praise("o1c", "OXO Cordless Glass Electric Kettle", 3),
            praise("o1d", "OXO variable temperature gooseneck full steel", 2),
            praise("o1e", "Dualit Classic kettle", 9), praise("o1f", "Dualit Classic kettle", 8),
            praise("o1g", "Zojirushi kettle", 7), praise("o1h", "Zojirushi kettle", 6),
        ]),
        "1oxo002": ("Which electric kettle lasts 10 years?", "Ten years, ideally.", [
            praise("o2a", "Oxo", 4), praise("o2b", "Oxo", 7),
            praise("o2c", "Dualit Classic kettle", 6), praise("o2d", "Zojirushi kettle", 5),
        ]),
    }, community="BuyItForLife")


OXO = "Oxo electric kettle line"


def test_a_brand_pick_is_left_out_when_the_list_says_the_brands_products_of_the_type_arent_sold(tmp_path):
    # Found 10 Oct 2026 (late): OXO's electric kettles are 120 V models, not sold to UK shoppers (the entry "OXO kettle",
    # not sold). Every OXO kettle named in b06's threads was left out but one with no type word in its name ("OXO variable
    # temperature gooseneck full steel"), so "Oxo (their electric kettles)" stayed a pick. An entry under the brand's name
    # followed only by the product type's own words speaks for all the brand's products of that type.
    from engine.tests.test_availability import listed

    library = oxo_library(tmp_path)
    run = lambda prices: answer_request("electric kettle that lasts", library_dir=library, prices=prices,
                                        product_facts=[], today=TODAY)
    # Changed on purpose 16 Oct 2026 (the interview-fixes builder, item 7): with an entry written "OXO ..." in the price
    # list, the writers' "Oxo" is shown as the list writes it ("OXO electric kettle line"), so names are compared
    # whatever their capitals; the rule tested is unchanged.
    folded = lambda found: [name.casefold() for name in found]
    oxo = OXO.casefold()
    assert oxo in folded(names(run([])))
    result = run([listed("OXO kettle", available=False)])
    assert oxo not in folded(names(result)) and oxo in folded(result.left_out_unavailable)
    # One model's entry doesn't speak for the brand, nor does a name with other words ("OXO stovetop kettle").
    for entry in ("OXO Cordless Glass Electric Kettle", "OXO stovetop kettle"):
        assert oxo in folded(names(run([listed(entry, available=False)]))), entry
    # The newest entry under the brand decides: sold again since.
    newer = listed("OXO electric kettle", available=True, checked_on=TODAY)
    older = listed("OXO kettle", available=False, checked_on=TODAY - timedelta(days=30))
    assert oxo in folded(names(run([older, newer])))


# --- 5. Two brand picks of the same brand (decided by Claude, 10 Oct 2026) ---
# Found with 12 threads per question: "Lodge (their cast iron skillets)" and "Lodge cast iron" (a line, whose name already
# says the type) were both picks for b08. Like a brand pick next to its own product, the one ranked lower folds into the
# one ranked higher, so the same brand never takes two of the three places.

def lodge_lines_library(tmp_path):
    """"Lodge" and "Lodge cast iron" both fit the two Lodge cast iron skillets (so both are loose), each praised
    across both threads."""
    return write_library(tmp_path, {
        "1lod001": ("Best cast iron skillet for a beginner?", "My first one.", [
            praise("l1a", "Lodge", 9), praise("l1b", "Lodge", 8), praise("l1c", "Lodge", 7),
            praise("l1d", "Lodge cast iron", 6), praise("l1e", "Lodge cast iron", 5),
            praise("l1f", "Lodge cast iron Blacklock skillet", 2), praise("l1g", "Lodge cast iron Chef Collection skillet", 2),
            praise("l1h", "Smithey No. 10 skillet", 4), praise("l1i", "Smithey No. 10 skillet", 5),
        ]),
        "1lod002": ("Which cast iron skillet lasts?", "Mine cracked.", [
            praise("l2a", "Lodge", 6), praise("l2b", "Lodge cast iron", 4),
            praise("l2c", "Smithey No. 10 skillet", 3),
        ]),
    }, community="castiron")


def test_two_brand_picks_of_the_same_brand_fold_into_the_one_ranked_higher(tmp_path):
    # Changed on purpose 13 Oct 2026 (the name-merge builder): in a cast iron skillet answer "Lodge cast iron" is the
    # brand followed by the type's words, so it is the Lodge line itself (engine.group_products, "In one request"): the
    # two names are one line, ranked with the support of both, and nothing needs to fold. Two lines of one brand that
    # are different lines still fold, below.
    result = answer_request("cast iron skillet that lasts", library_dir=lodge_lines_library(tmp_path), prices=[],
                            product_facts=[], today=TODAY)
    lodge = [name for name in names(result) if name.lower().startswith("lodge")]
    assert len(lodge) == 1, names(result)
    line = next(p for p in result.ranking.products if p.name == lodge[0])
    assert line.breakdown.credible_recommends == 7  # "Lodge" 4 times and "Lodge cast iron" 3 times
    result = answer_request("cast iron skillet that lasts", library_dir=two_lodge_lines_library(tmp_path), prices=[],
                            product_facts=[], today=TODAY)
    lodge = [name for name in names(result) if name.lower().startswith("lodge")]
    assert len(lodge) == 1, names(result)
    [folded] = [item for item in result.folded_brand_picks if item.name.lower().startswith("lodge")]
    assert folded.stepped_aside_for == lodge[0] and folded.name != lodge[0]


def two_lodge_lines_library(tmp_path):
    """"Lodge" and "Lodge Blacklock" both fit two Lodge Blacklock skillets (so both are loose, and two lines), each
    praised across both threads."""
    return write_library(tmp_path / "two", {
        "1lod003": ("Best cast iron skillet for a beginner?", "My first one.", [
            praise("l3a", "Lodge", 9), praise("l3b", "Lodge", 8), praise("l3c", "Lodge", 7),
            praise("l3d", "Lodge Blacklock", 6), praise("l3e", "Lodge Blacklock", 5),
            praise("l3f", "Lodge Blacklock 10 inch skillet", 2), praise("l3g", "Lodge Blacklock 12 inch skillet", 2),
            praise("l3h", "Smithey No. 10 skillet", 4), praise("l3i", "Smithey No. 10 skillet", 5),
        ]),
        "1lod004": ("Which cast iron skillet lasts?", "Mine cracked.", [
            praise("l4a", "Lodge", 6), praise("l4b", "Lodge Blacklock", 4),
            praise("l4c", "Smithey No. 10 skillet", 3),
        ]),
    }, community="castiron")


# --- 6. A brand pick steps aside only for its own product that is shown (10 Oct 2026) ---
# Found in the evening run: "Lodge (their cast iron skillets)", by far b08's strongest product, stepped aside for "lodge
# cast iron pan", which just met the minimum but ranked below the top 3, so Lodge vanished from the answer. The rule is
# there so a brand and its own product are never shown together: it applies only when that product is shown.

def lodge_far_ahead_library(tmp_path):
    """"Lodge" (fitting two Lodge skillets) praised 6 times; three other skillets 4 times each; the Lodge Blacklock
    skillet only just qualifies (3 times, both threads), behind them."""
    return write_library(tmp_path, {
        "1far001": ("Best cast iron skillet for a beginner?", "My first one.", [
            praise("f1a", "Lodge", 30), praise("f1b", "Lodge", 25), praise("f1c", "Lodge", 20),
            praise("f1d", "Smithey No. 10 skillet", 9), praise("f1e", "Smithey No. 10 skillet", 8),
            praise("f1f", "Field No. 8 skillet", 9), praise("f1g", "Field No. 8 skillet", 8),
            praise("f1h", "Finex 10 skillet", 9), praise("f1i", "Finex 10 skillet", 8),
            praise("f1j", "Lodge Blacklock skillet", 1), praise("f1k", "Lodge Blacklock skillet", 1),
            praise("f1l", "Lodge Chef Collection skillet", 1),
        ]),
        "1far002": ("Which cast iron skillet lasts?", "Mine cracked.", [
            praise("f2a", "Lodge", 15), praise("f2b", "Lodge", 12), praise("f2c", "Lodge", 10),
            praise("f2d", "Smithey No. 10 skillet", 7), praise("f2e", "Smithey No. 10 skillet", 6),
            praise("f2f", "Field No. 8 skillet", 7), praise("f2g", "Field No. 8 skillet", 6),
            praise("f2h", "Finex 10 skillet", 7), praise("f2i", "Finex 10 skillet", 6),
            praise("f2j", "Lodge Blacklock skillet", 1),
        ]),
    }, community="castiron")


def test_a_brand_pick_stays_when_its_own_product_qualifies_but_isnt_shown(tmp_path):
    result = answer_request("cast iron skillet that lasts", library_dir=lodge_far_ahead_library(tmp_path), prices=[],
                            product_facts=[], today=TODAY)
    blacklock = next(p for p in result.ranking.products if p.name == "Lodge Blacklock skillet")
    assert blacklock.qualifies and "Lodge Blacklock skillet" not in names(result)  # qualifies, but not in the top 3
    assert names(result)[0] == "Lodge cast iron skillet line"
    assert result.folded_brand_picks == []


# --- 7. A brand pick names its most recommended model (decided by Claude, 10 Oct 2026) ---
# Brand picks fill many top 3s (b07: Victorinox, Wüsthof, Tojiro), but nobody can buy "Victorinox (their chef knives)".
# Under a brand pick, the answer names the model of that brand its credible writers recommend most (at least
# BRAND_MODEL_MIN_CREDIBLE of them), when there is one: a name that says more than the brand and the product type.

def test_a_brand_pick_names_its_most_recommended_model(tmp_path, monkeypatch):
    from engine.answer import answer_to_dict, render_markdown

    # Changed on purpose 26 Oct 2026 (the names builder; Noemi's decision 3): the Fibrox, 2 of the 3 credible voices that
    # name one of the line's models, now clearly leads and titles the pick (engine/tests/test_model_titles.py). This test
    # is about the "Most named model" line a pick shows when no model clearly leads, so the titles are off here.
    monkeypatch.setattr(config, "BRAND_MODEL_TITLES_ON", False)

    result = answer_request(KNIFE_REQUEST, library_dir=knife_library(tmp_path, fibrox=(1, 1)), prices=[], today=TODAY)
    victorinox = next(pick for pick in result.answer.picks if pick.name == VICTORINOX)
    assert victorinox.model == FIBROX  # 2 credible recommendations; the Rosewood has 1
    assert config.BRAND_PICK_MODEL.format(model=FIBROX) == "Most named model: Victorinox Fibrox chef knife"
    assert "Most named model: Victorinox Fibrox chef knife" in render_markdown(result.answer)
    assert answer_to_dict(result.answer)["picks"][0]["model"] == FIBROX
    others = [pick for pick in result.answer.picks if pick.name != VICTORINOX]
    assert all(pick.model is None for pick in others)  # specific products name no model


def test_a_brand_pick_names_no_model_when_its_names_say_only_brand_and_type(tmp_path):
    lib = write_library(tmp_path, {
        "1gen001": ("Best cast iron skillet for a beginner?", "My first one.", [
            praise("g1a", "Lodge", 20), praise("g1b", "Lodge", 12), praise("g1c", "Lodge cast iron pan", 5),
            praise("g1d", "Lodge Blacklock skillet", 1), praise("g1e", "Lodge Chef Collection skillet", 1),
        ]),
        "1gen002": ("Which cast iron skillet lasts?", "Mine cracked.", [
            praise("g2a", "Lodge", 15), praise("g2b", "Lodge cast iron pan", 4),
        ]),
    }, community="castiron")
    result = answer_request("cast iron skillet that lasts", library_dir=lib, prices=[], product_facts=[], today=TODAY)
    lodge = next(pick for pick in result.answer.picks if pick.name.startswith("Lodge"))
    assert lodge.model is None  # "Lodge cast iron pan" names no model; Blacklock and Chef Collection have 1 each


@pytest.mark.parametrize("name, model", [
    ("Victorinox Fibrox 8 inch chef's knife", True), ("Lodge 10 skillet", True), ("Wusthof Classic", True),
    ("Lodge cast iron pan", False), ("restored griswold or wagner", False), ("vintage Griswold", False),
    ("old Griswold pans", False), ("used Lodge skillet", False),
])
def test_what_counts_as_a_model_name(name, model):
    from engine.pipeline import _names_a_model

    brand = group(name.split()[0] if name.split()[0][0].isupper() else name.split()[1], loose=True)
    assert _names_a_model(name, brand, "cast iron skillet") is model


def test_a_brand_picks_model_shows_its_checked_price(tmp_path, monkeypatch):
    # A price the shopper can act on, for the model named (10 Oct 2026). Only shown, never used to leave the brand out.
    from engine.answer import render_markdown
    from engine.tests.test_availability import listed

    # Changed on purpose 26 Oct 2026 (the names builder; Noemi's decision 3): the Fibrox, 2 of the 3 credible voices that
    # name one of the line's models, now clearly leads and titles the pick (engine/tests/test_model_titles.py). This test
    # is about the "Most named model" line a pick shows when no model clearly leads, so the titles are off here.
    monkeypatch.setattr(config, "BRAND_MODEL_TITLES_ON", False)

    fibrox_price = listed(FIBROX, available=True, price=41.5, shop="Victorinox UK")
    result = answer_request(KNIFE_REQUEST, library_dir=knife_library(tmp_path, fibrox=(1, 1)), prices=[fibrox_price],
                            today=TODAY)
    victorinox = next(pick for pick in result.answer.picks if pick.name == VICTORINOX)
    assert victorinox.model == FIBROX
    assert victorinox.model_price == "£41.50 at Victorinox UK, checked 9 Oct 2026"
    assert "Most named model: Victorinox Fibrox chef knife (£41.50 at Victorinox UK, checked 9 Oct 2026)" in (
        render_markdown(result.answer))


def test_a_brand_picks_model_with_no_price_says_where_it_is_sold(tmp_path, monkeypatch):
    # Found in b06 at 16 threads, 10 Oct 2026 (late): "Most named model: Bonavita gooseneck" said nothing, though its entry
    # says a UK shop sells it (no one price fits the name). Where it's sold is shown instead of a price.
    from engine.answer import render_markdown
    from engine.tests.test_availability import listed

    # Changed on purpose 26 Oct 2026 (the names builder; Noemi's decision 3): the Fibrox, 2 of the 3 credible voices that
    # name one of the line's models, now clearly leads and titles the pick (engine/tests/test_model_titles.py). This test
    # is about the "Most named model" line a pick shows when no model clearly leads, so the titles are off here.
    monkeypatch.setattr(config, "BRAND_MODEL_TITLES_ON", False)

    sold = listed(FIBROX, available=True, price=None, shop="Victorinox UK")
    result = answer_request(KNIFE_REQUEST, library_dir=knife_library(tmp_path, fibrox=(1, 1)), prices=[sold],
                            today=TODAY)
    victorinox = next(pick for pick in result.answer.picks if pick.name == VICTORINOX)
    assert victorinox.model_price == "sold at Victorinox UK, checked 9 Oct 2026"
    assert "Most named model: Victorinox Fibrox chef knife (sold at Victorinox UK, checked 9 Oct 2026)" in (
        render_markdown(result.answer))
    unchecked = answer_request(KNIFE_REQUEST, library_dir=knife_library(tmp_path / "again", fibrox=(1, 1)), prices=[],
                               today=TODAY)
    assert next(p for p in unchecked.answer.picks if p.name == VICTORINOX).model_price is None


# --- 7. A brand or line on the skip list that a pick belongs to (10 Oct 2026) ---
# Found reading the answers: b08 showed the pick "Lodge (their cast iron skillets)" and, under Skip these, "Lodge pans
# (their cast iron skillets)"; b06 the pick "Fellow Stagg EKG" and the skip "Fellow Stagg (their electric kettles)".
# A brand or line on the skip list that a shown pick belongs to isn't listed as a skip (that says to skip the pick);
# its warnings are shown under that pick's Known downsides, after the pick's own, so none is hidden. A specific product
# on the skip list stays, even of a picked brand: skipping it is real advice.

def warn(comment_id: str, product: str, months: int) -> tuple:
    return comment_id, product, f"My {product} broke after {months} months, avoid it.", "warn"


def stagg_library(tmp_path):
    """"Fellow Stagg" fits two Fellow kettles (a line, loose), warned against three times; the Fellow Stagg EKG, the
    Dualit Classic and the Zojirushi are praised across both threads; the Dualit Architect and the Hamilton Beach are
    warned against."""
    return write_library(tmp_path, {
        "1ket001": ("Best electric kettle that lasts?", "Mine died.", [
            praise("k1a", "Fellow Stagg EKG", 5), praise("k1b", "Fellow Stagg EKG", 6),
            praise("k1c", "Dualit Classic kettle", 9), praise("k1d", "Dualit Classic kettle", 8),
            praise("k1e", "Zojirushi kettle", 7), praise("k1f", "Zojirushi kettle", 6),
            warn("k1g", "Fellow Stagg", 3), warn("k1h", "Fellow Stagg", 4),
            praise("k1i", "Fellow Stagg Pour-Over kettle", 2),
            warn("k1j", "Hamilton Beach kettle", 2), warn("k1k", "Dualit Architect kettle", 5),
        ]),
        "1ket002": ("Which electric kettle lasts 10 years?", "Ten years, ideally.", [
            praise("k2a", "Fellow Stagg EKG", 4), praise("k2b", "Dualit Classic kettle", 6),
            praise("k2c", "Zojirushi kettle", 5), warn("k2d", "Fellow Stagg", 2),
            warn("k2e", "Hamilton Beach kettle", 4), warn("k2f", "Dualit Architect kettle", 3),
        ]),
    }, community="BuyItForLife")


def test_a_line_on_the_skip_list_that_a_pick_belongs_to_shows_under_its_downsides(tmp_path):
    result = answer_request("electric kettle that lasts", library_dir=stagg_library(tmp_path), prices=[],
                            product_facts=[], today=TODAY)
    assert "Fellow Stagg EKG" in names(result)
    skipped = [item.name for item in result.answer.skip]
    assert not any(name.startswith("Fellow") for name in skipped), skipped
    assert {"Hamilton Beach kettle", "Dualit Architect kettle"} <= set(skipped)  # specific products stay
    stagg = next(pick for pick in result.answer.picks if pick.name == "Fellow Stagg EKG")
    line = {f"My Fellow Stagg broke after {months} months, avoid it." for months in (2, 3, 4)}
    assert len(stagg.downsides) == config.DOWNSIDES_PER_PICK and {q.text for q in stagg.downsides} <= line
    assert result.folded_skips == [FoldedBrandPick("Fellow Stagg electric kettle line", "Fellow Stagg EKG")]
    assert unverified_claims(result.answer, result.bodies) == []


def bodum_library(tmp_path):
    """"Bodum" fits two Bodum kettles (a brand, loose), praised in both threads; the Bodum Melior kettle, one of its
    own, is warned against once (too few for the skip list); the Zojirushi is praised across both threads."""
    return write_library(tmp_path, {
        "1ket003": ("Best electric kettle that lasts?", "Mine died.", [
            praise("b1a", "Bodum", 5), praise("b1b", "Bodum", 6), praise("b1c", "Bodum Bistro kettle", 4),
            warn("b1d", "Bodum Melior kettle", 3),
            praise("b1e", "Zojirushi kettle", 7), praise("b1f", "Zojirushi kettle", 6),
        ]),
        "1ket004": ("Which electric kettle lasts 10 years?", "Ten years, ideally.", [
            praise("b2a", "Bodum", 4), praise("b2b", "Zojirushi kettle", 5),
        ]),
    }, community="BuyItForLife")


def test_a_brand_pick_shows_the_warnings_about_its_own_products(tmp_path, monkeypatch):
    # Found reading b09, 10 Oct 2026 (night): "Hario Mini (their coffee grinders)" was a pick, and a credible warning
    # about the Hario Mini Mill, one of its own grinders with too few warnings for the skip list, was shown nowhere.
    # A brand or line pick speaks for its products, so their credible warnings go under its Known downsides, after
    # its own; a product shown as a pick or listed under Skip these keeps its warnings to itself.
    # Changed on purpose 5 Dec 2026 (the pick-lines branch, the coordinator's call for Noemi to veto): a range's card
    # now shows only the warnings its ranking counts (config.RANGE_CARD_OWN_WARNINGS, engine/tests/test_pick_lines.py).
    # The switch off keeps the card this test was written for, so it is tested with the switch off.
    # Since the review of 5 Dec 2026 the switch is off by default; it stays set off here so this card is pinned.
    monkeypatch.setattr(config, "RANGE_CARD_OWN_WARNINGS", False)
    result = answer_request("electric kettle that lasts", library_dir=bodum_library(tmp_path), prices=[],
                            product_facts=[], today=TODAY)
    bodum = next(pick for pick in result.answer.picks if pick.name.startswith("Bodum"))
    assert [q.text for q in bodum.downsides] == ["My Bodum Melior kettle broke after 3 months, avoid it."]
    assert "Bodum Melior kettle" not in [item.name for item in result.answer.skip]
    assert unverified_claims(result.answer, result.bodies) == []
    zojirushi = next(pick for pick in result.answer.picks if pick.name == "Zojirushi kettle")
    assert zojirushi.downsides == []  # a specific pick takes no other product's warnings


def test_a_brand_line_whose_cheapest_product_is_over_the_budget_is_left_out(tmp_path):
    # 12 Oct 2026 (b09, from the brand-lines builder): "burr coffee grinder for pour-over under £150" picked the
    # Comandante coffee grinder line, whose cheapest grinder costs more than £150. A brand-lines entry may say the
    # brand's "from" price (its cheapest UK product of that type); under a budget below it, the line is left out as
    # over budget. A from price within the budget, or none recorded, keeps it (Wüsthof sells cheaper knives than the
    # Classic its writers name).
    from engine.brand_lines import BrandLine

    def line(from_price):
        return BrandLine(brand="Victorinox", category="kitchen", product_type="chef knife", sells=True,
                         sources=["https://maker.example/knives"], checked_on="2026-10-12", from_price=from_price)

    request = KNIFE_REQUEST + " under £100"
    out = answer_request(request, library_dir=knife_library(tmp_path, fibrox=(1, 1)), prices=[], today=TODAY,
                         brand_lines=[line(120.0)])
    assert VICTORINOX not in [pick.name for pick in out.answer.picks] and VICTORINOX in out.left_out_over_budget
    for i, kept in enumerate((line(25.0), None)):
        result = answer_request(request, library_dir=knife_library(tmp_path / f"again{i}", fibrox=(1, 1)), prices=[],
                                today=TODAY, brand_lines=[kept] if kept else [])
        # Changed on purpose 26 Oct 2026 (the names builder): the line pick is titled by its leading model (`line` is the line).
        assert VICTORINOX in [pick.line or pick.name for pick in result.answer.picks]


def test_a_product_with_no_price_of_its_own_whose_brands_cheapest_is_over_the_budget_is_left_out(tmp_path):
    # 13 Oct 2026 (b09, from the summaries builder): "Comandante with the Red Clix upgrade" showed under Also worth a
    # look in an "under £150" answer: no price of its own, but Comandante's cheapest grinder costs £219 (its brand line's
    # from price). The brand's cheapest product of the type is over the budget, so every one of its products is.
    from engine.brand_lines import BrandLine

    line = BrandLine(brand="Victorinox", category="kitchen", product_type="chef knife", sells=True,
                     sources=["https://maker.example/knives"], checked_on="2026-10-12", from_price=120.0)
    out = answer_request(KNIFE_REQUEST + " under £100", library_dir=knife_library(tmp_path, fibrox=(1, 1)), prices=[],
                         today=TODAY, brand_lines=[line])
    fibrox = "Victorinox Fibrox chef knife"
    assert fibrox in out.left_out_over_budget
    assert fibrox not in [p.name for p in out.answer.picks] + [item.name for item in out.answer.worth_a_look]
    priced = answer_request(KNIFE_REQUEST + " under £100", library_dir=knife_library(tmp_path / "priced", fibrox=(1, 1)),
                            prices=[made_up_price(fibrox, 45.0)], today=TODAY, brand_lines=[line])
    assert fibrox not in priced.left_out_over_budget  # its own price, within the budget, says otherwise


def test_a_line_shown_by_its_brands_facts_entry_steps_aside_for_its_own_product_shown_with_it(tmp_path):
    # Found 26 Oct 2026 (the classics round's sweep): a facts entry under a brand's own name shows the brand's pick as its
    # line ("Vanicream moisturiser line"), but the pick had stopped counting as a line, so the line and one of its own
    # products ("Vanicream Moisturizing Cream") were both picks. Shown as a line, it folds as every line does: it steps
    # aside for its own product shown with it, so its support counts once, not twice.
    library = write_library(tmp_path, {
        "1pan001": ("Which frying pan lasts?", "Ten years, ideally.", [
            praise("p1a", "Tramontina", 5), praise("p1b", "Tramontina", 6), praise("p1c", "Tramontina", 7),
            praise("p1d", "Tramontina Professional frying pan", 3),
            praise("p1e", "Tramontina Professional frying pan", 4),
            praise("p1k", "Tramontina Professional frying pan", 5),
            praise("p1f", "Tramontina tri-ply frying pan", 2),
            praise("p1g", "GreenPan Valencia frying pan", 4), praise("p1h", "GreenPan Valencia frying pan", 5),
            praise("p1i", "Misen frying pan", 4),
        ]),
        "1pan002": ("Best frying pan for daily use?", "Mine is peeling.", [
            praise("p2a", "Tramontina", 8), praise("p2b", "Tramontina", 9),
            praise("p2c", "Tramontina Professional frying pan", 6),
            praise("p2f", "Tramontina Professional frying pan", 7),
            praise("p2d", "GreenPan Valencia frying pan", 6), praise("p2e", "Misen frying pan", 6),
        ]),
    }, community="BuyItForLife")
    from engine.tests.test_product_facts import known

    # The product has an entry of its own, as the Vanicream cream has: it stays apart from the brand's entry.
    facts = [known("Tramontina", category="kitchen", product_type="frying pan", pfas_free=True, non_stick=True),
             known("Tramontina Professional frying pan", category="kitchen", product_type="frying pan", pfas_free=True,
                   non_stick=True)]
    result = answer_request("frying pan that lasts", library_dir=library, prices=[], product_facts=facts, today=TODAY)
    assert "Tramontina Professional frying pan" in names(result)
    assert TRAMONTINA not in names(result)
    assert FoldedBrandPick(TRAMONTINA, "Tramontina Professional frying pan") in result.folded_brand_picks
    assert unverified_claims(result.answer, result.bodies) == []
