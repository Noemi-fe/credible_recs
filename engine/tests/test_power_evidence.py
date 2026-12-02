"""The strict power's evidence after review 1202 (PW, 1 Dec 2026): a power is confirmed only by what is shown about the
product itself. Findings P-1 to P-9 of the review's power group, each a test, and each rule of the coordinator's with
tests on both sides. A page shared by several products (a line's) confirms no power for one model; a note that names the
power once among other ranges, or for one model, confirms nothing; a line's power is its own, never its from-price
model's; battery wording (battery, volts, M18, XR, a battery-only maker) counts as cordless; a hand mixer or an immersion
blender is handheld by nature; the product's own name is read before any link."""

from types import SimpleNamespace as NS

import pytest

from engine import wishes
from engine.answer import _WishEvidence

CORDLESS_VAC = wishes.request_wishes("cordless vacuum cleaner", "vacuum cleaner")
CORDLESS_DRILL = wishes.request_wishes("cordless drill", "drill")
CORDLESS_MOWER = wishes.request_wishes("cordless lawn mower", "lawn mower")
CORDLESS_BLENDER = wishes.request_wishes("cordless blender", "blender")
CORDLESS_FLOSSER = wishes.request_wishes("cordless water flosser", "water flosser")
CORDLESS_LEAF = wishes.request_wishes("cordless leaf blower", "leaf blower")
CORDLESS_DRIVER = wishes.request_wishes("cordless impact driver", "impact driver")


def page(product, note="", also_called=(), url="https://example.com/page"):
    return NS(product=product, note=note, also_called=list(also_called), page=url, image=None, image_page=None)


def price(product, url):
    return NS(product=product, url=url)


def checked(product, url):
    return NS(price=price(product, url), availability=None)


def line(brand, range_page=None, from_price_url=None, also_called=()):
    return NS(brand=brand, also_called=list(also_called), range_page=range_page, from_price_url=from_price_url)


def shown(wished, key, name, *, pages=None, prices=None, ranges=None, models=None, leading=None, notes=None):
    evidence = _WishEvidence(prices or {}, pages or {}, ranges or {}, models or {}, leading or {}, notes or {})
    return wishes.matches(wished, *evidence(key, name))


SEBO_LINE = page("SEBO vacuum cleaner line", "SEBO's own UK shop; Domestic = cordless, uprights (Felix, Automatic X), "
                 "cylinders (Airbelt K, E, D), Commercial = uprights, cylinders, floor care; free shipping over £100",
                 also_called=["SEBO vacuum cleaner", "SEBO", "Sebo Felix", "SEBO D4", "SEBO E3"])


# --- P-1: a page shared by a line's models confirms none of them ---

@pytest.mark.parametrize("key, name", [("felix", "SEBO Felix"), ("d4", "SEBO D4"), ("e3", "SEBO E3")])
def test_p1_a_corded_sebo_model_is_not_cordless_from_its_lines_page(key, name):
    assert not shown(CORDLESS_VAC, key, name, pages={key: SEBO_LINE})


def test_p1_the_sebo_line_itself_is_not_cordless_from_a_note_that_lists_its_ranges():
    assert not shown(CORDLESS_VAC, "sebo", "SEBO vacuum cleaner line", pages={"sebo": SEBO_LINE},
                     ranges={"sebo": line("SEBO", range_page="https://example.com/sebo")})


def test_p1_a_shared_pages_links_confirm_nothing_for_a_model():
    shared = page("Acme vacuum cleaner line", url="https://example.com/acme-cordless-vacuum-cleaners")
    assert not shown(CORDLESS_VAC, "x2", "Acme X2", pages={"x2": shared})


def test_p1_a_models_own_page_still_confirms_it():
    own = page("Dyson V15 Detect", "Dyson V15 Detect cordless vacuum cleaner, 60 minutes")
    assert shown(CORDLESS_VAC, "v15", "Dyson V15 Detect", pages={"v15": own})


def test_p1_a_page_found_under_another_spelling_is_still_its_own():
    own = page("Ryobi 18V inflator", "Ryobi 18V cordless tyre inflator")
    wished = wishes.request_wishes("cordless tyre inflator", "tyre inflator")
    assert shown(wished, "r", "Ryobi inflator", pages={"r": own})


def test_p1_a_leading_models_own_page_confirms_the_pick_titled_by_it():
    own = page("Dyson V8 Absolute", "Dyson V8 Absolute cordless vacuum cleaner")
    lead = NS(product=NS(name="Dyson V8 Absolute", key="v8"))
    assert shown(CORDLESS_VAC, "dyson", "Dyson", pages={"v8": own}, leading={"dyson": lead})


def test_p1_a_leading_model_titles_the_pick_so_the_lines_page_is_not_its_own():
    lead = NS(product=NS(name="SEBO Felix", key="felix"))
    assert not shown(CORDLESS_VAC, "sebo", "SEBO", pages={"sebo": SEBO_LINE}, leading={"sebo": lead})


# --- P-2: a note that names the power once among other ranges, or for one model, confirms nothing ---

HONDA = page("Honda lawn mower line", "Honda UK still sells lawnmowers (petrol IZY, HRS, HRN; cordless IZY-ON and HRX; "
             "From price: the IZY petrol mower from £425)")
KITCHENAID = page("KitchenAid blender", "KitchenAid blenders from £99 (the cordless Go without battery is also £149), "
                  "in stock")


def test_p2_a_mixed_petrol_and_cordless_range_note_confirms_nothing():
    assert not shown(CORDLESS_MOWER, "honda", "Honda lawn mower line", pages={"honda": HONDA},
                     ranges={"honda": line("Honda")})


def test_p2_a_note_naming_the_power_for_one_model_confirms_nothing():
    assert not shown(CORDLESS_BLENDER, "ka", "KitchenAid blender", pages={"ka": KITCHENAID})


def test_p2_a_note_that_names_a_corded_range_confirms_nothing():
    mixed = page("Vax vacuum cleaner line", "Vax cordless vacuum cleaner ONEPWR and corded vacuum cleaner Pace")
    assert not shown(CORDLESS_VAC, "vax", "Vax vacuum cleaner line", pages={"vax": mixed},
                     ranges={"vax": line("Vax")})


def test_p2_a_note_that_says_it_of_the_kind_confirms_it():
    own = page("Makita DHP482", "Makita DHP482 18V cordless combi drill, two batteries")
    assert shown(CORDLESS_DRILL, "m", "Makita DHP482", pages={"m": own})


def test_p2_a_note_that_says_the_power_of_the_kind_at_a_line_still_confirms_a_line():
    own = page("Ego lawn mower line", "EGO's cordless lawn mower range, all battery powered")
    assert shown(CORDLESS_MOWER, "ego", "Ego lawn mower line", pages={"ego": own}, ranges={"ego": line("Ego")})


def test_p2_a_note_a_researcher_checked_that_names_the_power_far_from_the_kind_confirms_nothing():
    assert not shown(CORDLESS_VAC, "k", "Kärcher VC 3", notes={"k": ["Kärcher sells corded vacuums, and a cordless "
                                                                  "range of window cleaners, garden tools and more"]})


def test_p2_a_short_name_that_says_cordless_is_a_name_not_a_note():
    own = page("Acme Z", "", also_called=["Acme Z cordless"])
    assert shown(CORDLESS_VAC, "z", "Acme Z", pages={"z": own})


# --- P-3: a line's power is its own, never its from-price model's ---

NINJA = page("Ninja blender line", "Ninja UK blenders; From price found: the Ninja Blast Cordless Portable Blender at "
             "£39.99, in stock")
WATERPIK = page("Waterpik water flosser line", "Waterpik water flossers. From price found: the Cordless Pulse at £36 "
                "(Cordless Plus £74.99, Cordless Advanced £94)")


def test_p3_a_line_is_not_cordless_from_its_cheapest_models_price_link():
    model = checked("Ninja Blast Cordless Portable Blender", "https://example.com/ninja-blast-cordless-blender")
    assert not shown(CORDLESS_BLENDER, "ninja", "Ninja blender line", prices={"ninja": model},
                     ranges={"ninja": line("Ninja", from_price_url="https://example.com/ninja-blast-cordless-blender")})


def test_p3_a_line_is_not_cordless_from_the_from_price_sentence_of_its_note():
    assert not shown(CORDLESS_BLENDER, "ninja", "Ninja blender line", pages={"ninja": NINJA},
                     ranges={"ninja": line("Ninja")})


def test_p3_the_waterpik_line_is_not_cordless_from_its_cheapest_model():
    model = checked("Waterpik Cordless Pulse", "https://example.com/waterpik-cordless-pulse")
    assert not shown(CORDLESS_FLOSSER, "wp", "Waterpik water flosser line", pages={"wp": WATERPIK},
                     prices={"wp": model}, ranges={"wp": line("Waterpik", from_price_url="https://example.com/wp-cp")})


def test_p3_a_lines_page_that_is_its_from_price_models_page_is_not_the_lines_own():
    own = page("Ryobi drill line", "Ryobi sells drills in the UK", url="https://example.com/ryobi-cordless-drill-rdd18")
    assert not shown(CORDLESS_DRILL, "ryobi", "Ryobi drill line", pages={"ryobi": own},
                     ranges={"ryobi": line("Ryobi", from_price_url="https://example.com/ryobi-cordless-drill-rdd18")})
    assert shown(CORDLESS_DRILL, "ryobi", "Ryobi drill line", pages={"ryobi": own},
                 ranges={"ryobi": line("Ryobi", from_price_url="https://example.com/ryobi-other-model")})


def test_p3_a_lines_most_named_model_does_not_confirm_the_line():
    assert not shown(CORDLESS_DRILL, "makita", "Makita drill line", models={"makita": "Makita 18V LXT combi drill"},
                     ranges={"makita": line("Makita")})
    assert shown(CORDLESS_DRILL, "x", "Makita DHP482", models={"x": "Makita 18V LXT combi drill"})


def test_p3_a_lines_own_range_page_that_says_cordless_confirms_it():
    assert shown(CORDLESS_BLENDER, "ninja", "Ninja blender line",
                 ranges={"ninja": line("Ninja", range_page="https://example.com/ninja-cordless-blenders")})


def test_p3_a_lines_own_name_that_says_cordless_confirms_it():
    assert shown(CORDLESS_BLENDER, "ninja", "Ninja cordless blender line", ranges={"ninja": line("Ninja")})


def test_p3_a_model_confirmed_by_its_own_price_link_is_not_a_line_and_stays_confirmed():
    model = checked("Ninja Blast Portable Blender", "https://example.com/ninja-blast-cordless-blender")
    assert shown(CORDLESS_BLENDER, "blast", "Ninja Blast", prices={"blast": model})


# --- P-4: battery wording counts as cordless ---

@pytest.mark.parametrize("name", [
    "Ryobi 18V leaf blower", "DeWalt 20V MAX XR leaf blower", "Milwaukee M18 Fuel leaf blower",
    "EGO Power+ leaf blower", "Stihl 36V battery leaf blower", "Greenworks 40V leaf blower", "Makita rechargeable leaf blower",
])
def test_p4_battery_wording_confirms_cordless(name):
    assert shown(CORDLESS_LEAF, "k", name)


@pytest.mark.parametrize("name", [
    "Stihl BG 56 petrol leaf blower", "Bosch 230V leaf blower", "Husqvarna 125B leaf blower", "Worx 3V leaf blower",
    "Bosch ALB 18V mains leaf blower",
])
def test_p4_a_name_without_battery_wording_or_with_mains_does_not(name):
    assert not shown(CORDLESS_LEAF, "k", name)


def test_p4_a_volt_rating_of_14_to_89_counts_and_others_do_not():
    for volts, expected in ((14, True), (18, True), (40, True), (89, True), (12, False), (90, False), (110, False),
                            (230, False), (240, False)):
        assert shown(CORDLESS_DRIVER, "k", f"Acme {volts}V impact driver") is expected, volts


def test_p4_m18_m12_and_xr_count():
    for name in ("Milwaukee M18 FID3 impact driver", "Milwaukee M12 FID2 impact driver", "DeWalt DCF887 XR impact driver"):
        assert shown(CORDLESS_DRIVER, "k", name), name


def test_p4_battery_in_a_name_counts_and_no_battery_does_not():
    mower = wishes.request_wishes("cordless lawn mower", "lawn mower")
    assert shown(mower, "a", "Acme battery lawn mower")
    assert not shown(mower, "b", "Acme lawn mower, no battery, plug in")


def test_p4_ego_confirms_cordless_for_its_products_and_not_another_makers():
    assert shown(CORDLESS_MOWER, "e", "EGO LM1700E lawn mower")
    assert shown(CORDLESS_MOWER, "e2", "Ego lawn mower line")
    assert not shown(CORDLESS_MOWER, "h", "Honda HRG466 lawn mower")
    assert not shown(CORDLESS_MOWER, "g", "Egomaniac lawn mower")


def test_p4_ego_is_only_for_cordless_not_a_wish_it_makes_no_claim_about():
    handheld = wishes.request_wishes("handheld leaf blower", "leaf blower")
    assert not shown(handheld, "e", "EGO leaf blower")


def test_p4_a_battery_page_note_of_the_kind_confirms():
    own = page("Stihl BGA 57", "Stihl BGA 57 battery leaf blower, 36V")
    assert shown(CORDLESS_LEAF, "s", "Stihl BGA 57", pages={"s": own})


def test_p4_corded_still_rules_a_name_out_even_with_a_volt_in_it():
    assert not shown(CORDLESS_DRILL, "k", "Acme corded 18V drill")


# --- P-5: kinds handheld by nature meet handheld ---

HANDHELD_BLENDER = wishes.request_wishes("handheld blender", "immersion blender")
HANDHELD_MIXER = wishes.request_wishes("handheld mixer", "hand mixer")
HANDHELD_STICK = wishes.request_wishes("handheld blender", "stick blender")
HANDHELD_VAC = wishes.request_wishes("handheld vacuum", "vacuum cleaner")


@pytest.mark.parametrize("wished, name", [
    (HANDHELD_BLENDER, "Braun MultiQuick 5"), (HANDHELD_BLENDER, "Bamix Mono"), (HANDHELD_MIXER, "KitchenAid hand mixer"),
    (HANDHELD_MIXER, "Kenwood HM330"), (HANDHELD_STICK, "Bosch ErgoMixx stick blender"),
])
def test_p5_a_hand_mixer_or_immersion_blender_is_handheld_without_saying_so(wished, name):
    assert shown(wished, "k", name)


def test_p5_the_wish_is_the_kinds_own_word_so_it_is_not_said_back():
    assert [w.name for w in HANDHELD_BLENDER if not w.inherent] == []
    assert wishes.wished_name("immersion blender", HANDHELD_BLENDER) == "immersion blender"


def test_p5_a_handheld_vacuum_stays_strict_and_an_unconfirmed_one_is_left_out():
    assert HANDHELD_VAC[0].strict and not HANDHELD_VAC[0].inherent
    assert not shown(HANDHELD_VAC, "k", "Dyson V8 Absolute")
    assert not shown(HANDHELD_VAC, "u", "Miele Complete C3")
    assert shown(HANDHELD_VAC, "h", "Black+Decker Dustbuster handheld vacuum")


def test_p5_cordless_stays_strict_for_a_hand_mixer():
    cordless = wishes.request_wishes("cordless hand mixer", "hand mixer")
    assert not shown(cordless, "k", "Kenwood HM330")
    assert shown(cordless, "c", "Acme cordless hand mixer")


def test_p5_a_blender_that_is_not_an_immersion_one_is_not_handheld():
    blender = wishes.request_wishes("handheld blender", "blender")
    assert not shown(blender, "k", "Vitamix A3500")


# --- P-9: the product's own name is read before any link ---

def test_p9_a_corded_name_beats_a_link_that_says_cordless():
    wish = CORDLESS_DRILL[0]
    assert wishes.judge(wish, ["Corded DeWalt drill"], ["https://example.com/dewalt-cordless-drill-kit"], []) is False


def test_p9_a_names_own_power_word_still_wins_when_the_link_does_not_speak():
    wish = CORDLESS_DRILL[0]
    assert wishes.judge(wish, ["DeWalt cordless drill"], ["https://example.com/dewalt-kit"], []) is True
    assert wishes.judge(wish, ["Corded DeWalt drill"], ["https://example.com/dewalt-kit"], []) is False


def test_p9_a_link_still_confirms_a_name_that_says_nothing():
    wish = CORDLESS_DRILL[0]
    assert wishes.judge(wish, ["DeWalt DCD791"], ["https://example.com/dewalt-dcd791-cordless-drill"], []) is True


def test_p9_a_name_that_says_both_is_confirmed_as_before():
    wish = CORDLESS_DRILL[0]
    assert wishes.judge(wish, ["Cordless or corded drill kit"], [], []) is True


def test_p9_the_order_is_for_a_power_only_a_material_is_judged_as_before():
    leather = wishes.request_wishes("leather wallet", "wallet")[0]
    assert wishes.judge(leather, ["Cardprotector wallet"], ["https://example.com/leather-cardprotector"], []) is True


# --- 7: no line may claim a power that isn't shown ---

def test_7_the_reason_line_counts_only_confirmed_picks():
    confirmed = {"cordless": sum(shown(CORDLESS_VAC, k, n, pages={k: SEBO_LINE})
                                 for k, n in (("felix", "SEBO Felix"), ("d4", "SEBO D4"), ("e3", "SEBO E3")))}
    assert confirmed == {"cordless": 0}
    assert wishes.wish_note(CORDLESS_VAC, "vacuum cleaners", 0, confirmed) == wishes.WISH_NONE.format(
        products="vacuum cleaners", wishes="cordless")


# --- Only a power is read this way: a material or a form is judged by everything, as before (E5's sets stay as they were) ---

LEATHER_WALLET = wishes.request_wishes("leather wallet", "wallet")


def test_a_material_is_still_confirmed_by_a_shared_line_page():
    shared = page("Acme wallet line", "Acme makes wallets in full grain leather", also_called=["Acme Slim"])
    assert shown(LEATHER_WALLET, "slim", "Acme Slim", pages={"slim": shared})


def test_a_material_is_still_confirmed_by_a_line_picks_from_price_link():
    model = checked("Acme Slim Wallet", "https://example.com/acme-leather-wallet")
    assert shown(LEATHER_WALLET, "acme", "Acme wallet line", prices={"acme": model},
                 ranges={"acme": line("Acme", from_price_url="https://example.com/acme-leather-wallet")})


def test_a_power_and_a_material_in_one_request_are_each_judged_their_own_way():
    both = wishes.request_wishes("cordless leather drill holster", "drill holster") or ()
    assert all(w.group in (wishes.POWER, wishes.MATERIAL) for w in both)
    shared = page("Acme drill line", "Acme cordless leather drill holsters", also_called=["Acme X"])
    assert not shown(CORDLESS_DRILL, "x", "Acme X", pages={"x": shared})
    assert shown(wishes.request_wishes("leather drill holster", "drill holster"), "x", "Acme X", pages={"x": shared})


def test_judge_with_plain_facts_is_the_old_judge():
    wish = CORDLESS_DRILL[0]
    assert wishes.judge(wish, ["Bosch cordless drill"], [], [], frozenset()) is True
    assert wishes.judge(wish, ["Bosch drill"], [], [], frozenset()) is None
