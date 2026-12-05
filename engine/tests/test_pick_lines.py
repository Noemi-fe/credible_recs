"""The four pick lines (5 Dec 2026, the pick-lines branch, built from the mock of 5 Dec 2026; wording PROPOSED until
Noemi says yes): what a pick is, why it is ahead of the next pick, who each quoted writer is, and, on a range that names
no model, which of its models credible voices name. Every number comes from the counts the card already shows, and a
line whose facts are missing is left out. One switch, config.PICK_LINES, turns all four off.

With them, two of the coordinator's calls (Noemi's to veto), each with its own switch: the account-age chip says the age
was measured when the comment was written (config.ACCOUNT_AGE_WHEN_WRITTEN, on), and a brand range's card counts only the
warnings its ranking counts (config.RANGE_CARD_OWN_WARNINGS, off by default since the review of 5 Dec 2026: the card
then hid credible warnings about the range's own models).

Every name, quote, shop and page here is made up. No test reaches the network.
"""

import dataclasses

from engine import config, pick_lines
from engine.answer import CAUTION, NO_DOWNSIDES, render_markdown, write_answer
from engine.brand_lines import BrandLine
from engine.credibility import CommenterHistory
from engine.pick_lines import (
    PickCounts, PickLineInputs, RangeModel, any_model_note, describe, why_lines, writer_line,
)
from engine.product_facts import ProductFacts
from engine.product_pages import ProductPage
from engine.rank import rank_products
from engine.tests.ranking_factories import bodies_for, mention, mentions
from engine.tests.test_credibility import RECENT, account, voice_for, years_before

MAKER = "https://acme.example/frying-pans"
SHOP = "https://shop.example/acme-glide-pan"


def facts(product="Acme Glide pan", values=None, sources=(MAKER,), checked="2026-10-10", note=None,
          product_type="frying pan", category="kitchen"):
    return ProductFacts(product=product, category=category, product_type=product_type,
                        facts=values if values is not None else {"non_stick": True, "pfas_free": True, "induction": True},
                        sources=list(sources), checked_on=checked, shown_note=note)


def page(product="Acme Glide pan", shop="Acme", url=MAKER + "/glide", checked="2026-10-15"):
    return ProductPage(product=product, category="kitchen", product_type="frying pan", page=url, shop=shop,
                       sources=[url], checked_on=checked)


def line_entry(brand="Acme", range_page=MAKER, range_shop=None, checked="2026-10-14"):
    sources = [range_page] if range_page else [MAKER]
    return BrandLine(brand=brand, category="kitchen", product_type="frying pan", sells=True, sources=sources,
                     checked_on=checked, range_page=range_page, range_shop=range_shop)


# --- 1. What it is ---

def test_a_named_product_says_its_kind_its_maker_and_its_facts():
    shown = describe("Acme Glide pan", "frying pan", is_line=False, facts=facts(), page=page())
    assert shown.text == "A frying pan from Acme: non-stick, PFAS-free and induction-ready."
    assert shown.source_note == "Facts checked 10 Oct 2026." and shown.source == MAKER
    assert shown.checked_on == "2026-10-10" and shown.note is None


def test_facts_read_both_ways_and_strength_stands_before_the_kind():
    shown = describe("Brio carbon pan", "frying pan", is_line=False,
                     facts=facts("Brio carbon pan", {"non_stick": False, "pfas_free": True, "induction": True}))
    assert shown.text == "A frying pan: not non-stick, PFAS-free and induction-ready."
    retinoid = facts("Fern Night Serum", {"strength": "gentle", "fragrance_free": True, "prescription_only": False},
                     product_type="retinoid", category="skincare")
    assert describe("Fern Night Serum", "retinoid", is_line=False, facts=retinoid).text == (
        "A gentle retinoid: fragrance-free and sold without a prescription.")


def test_every_fact_of_the_vocabulary_has_words_both_ways():
    for fact, values in config.PRODUCT_FACT_VALUES.items():
        for value in values:
            words = pick_lines.facts_words({fact: value})
            assert fact == "strength" or len(words) == 1, (fact, value)
    assert pick_lines.facts_words({"sulfate_free": True, "filters": "mineral", "finish": "matte", "texture": "light"}) == [
        "sulphate-free", "with mineral filters", "a matte finish", "light in texture"]


def test_a_page_says_where_the_words_come_from_when_there_are_no_facts():
    maker = describe("Acme Glide pan", "frying pan", is_line=False, page=page())
    assert maker.text == "A frying pan from Acme."
    assert maker.source_note == "From the maker’s page, checked 15 Oct 2026."
    shop = describe("Acme Glide pan", "frying pan", is_line=False, page=page(shop="Made-up Kitchen Shop", url=SHOP))
    assert shop.text == "A frying pan." and shop.source_note == "From its page at Made-up Kitchen Shop, checked 15 Oct 2026."


def test_a_named_product_with_no_page_takes_its_maker_from_its_brand_line():
    shown = describe("Acme Glide pan", "frying pan", is_line=False, brand_entry=line_entry())
    assert shown.text == "A frying pan from Acme." and shown.source is None and shown.source_note is None


def test_a_kind_sold_in_pairs_reads_as_a_pair():
    assert describe("Hush Studio headphones", "headphones", is_line=False).text == "A pair of headphones."


def test_a_plural_kind_that_is_no_pair_reads_as_the_plural_alone():
    # Review of 5 Dec 2026: every kind whose plural is itself read as a pair ("A pair of bed sheets."). Only a kind that
    # comes in pairs does; another is named as it is.
    assert describe("Dune cotton sheets", "bed sheets", is_line=False).text == "Bed sheets."
    assert describe("Dune cotton sheets", "bed sheets", is_line=False, brand_entry=line_entry(brand="Dune")).text == (
        "Bed sheets from Dune.")
    assert describe("Hush trail shoes", "running shoes", is_line=False).text == "A pair of running shoes."


def test_the_facts_entrys_own_note_sits_under_the_facts():
    shown = describe("Acme Glide pan", "frying pan", is_line=False, facts=facts(note="most reviews here are of its older pans"),
                     caution=CAUTION)
    assert shown.note == "Note: most reviews here are of its older pans."


def test_a_range_says_it_is_not_one_model_and_what_its_maker_states():
    shown = describe("Acme frying pan line", "frying pan", is_line=True, range_entry=line_entry(),
                     facts=facts("Acme", {"non_stick": True, "pfas_free": True}, sources=(MAKER + "/faq",), checked="2026-10-16"))
    assert shown.text == ("The Acme range of frying pans, not one model. The range is non-stick and PFAS-free, as its maker "
                          "states.")
    assert shown.source == MAKER
    assert shown.source_note == "From the maker’s range page, checked 14 Oct 2026. Facts checked 16 Oct 2026."


def test_a_range_whose_facts_are_not_its_makers_words_is_listed_as_such():
    shown = describe("Acme frying pan line", "frying pan", is_line=True,
                     range_entry=line_entry(range_page="https://shop.example/acme", range_shop="Made-up Kitchen Shop"),
                     facts=facts("Acme", {"non_stick": True}, sources=("https://review.example/acme",), checked="2026-10-14"))
    assert shown.text == "The Acme range of frying pans, not one model. Listed as non-stick."
    assert shown.source_note == "From its range at Made-up Kitchen Shop, checked 14 Oct 2026."


def test_a_range_with_its_most_named_model_or_titled_by_it():
    with_model = describe("Acme frying pan line", "frying pan", is_line=True, model="Acme Glide pan")
    assert with_model.text == "The Acme range of frying pans. The model credible voices recommend most is the Acme Glide pan."
    titled = describe("Acme Glide pan", "frying pan", is_line=True, line="Acme frying pan line")
    assert titled.text == "A frying pan from Acme, the model named most in its range."


def test_a_range_titled_by_its_model_reads_its_kind_as_a_named_product_does():
    # Review of 5 Dec 2026: "A headphones from ...".
    assert describe("Hush Arc headphones", "headphones", is_line=True, line="Hush headphones line").text == (
        "A pair of headphones from Hush, the model named most in its range.")
    assert describe("Dune Air sheets", "bed sheets", is_line=True, line="Dune bed sheets line").text == (
        "Bed sheets from Dune, the model named most in its range.")


def test_a_range_described_from_a_product_page_says_whose_page_it_is():
    maker = describe("Acme frying pan line", "frying pan", is_line=True, page=page("Acme frying pans", url=MAKER))
    assert maker.text == "The Acme range of frying pans, not one model."
    assert maker.source_note == "From the maker’s page, checked 15 Oct 2026." and maker.source == MAKER
    shop = describe("Acme frying pan line", "frying pan", is_line=True,
                    page=page("Acme frying pans", shop="Made-up Kitchen Shop", url=SHOP))
    assert shop.source_note == "From its page at Made-up Kitchen Shop, checked 15 Oct 2026."


def test_a_range_with_facts_alone_says_when_they_were_checked():
    shown = describe("Acme frying pan line", "frying pan", is_line=True, facts=facts("Acme", {"non_stick": True}))
    assert shown.text == "The Acme range of frying pans, not one model. Listed as non-stick."
    assert shown.source == MAKER and shown.source_note == "Facts checked 10 Oct 2026."


def test_a_range_with_name_and_kind_only_still_says_what_it_is():
    shown = describe("Acme frying pan line", "frying pan", is_line=True)
    assert shown.text == "The Acme range of frying pans, not one model." and shown.source_note is None


def test_no_kind_no_line():
    # An answer about no one kind (or a product whose own kind is unknown) says nothing it can't stand behind.
    assert describe("Acme Glide pan", None, is_line=False, facts=facts()) is None


# --- 2. Why it is ahead ---

def counts(rank, name, voices, threads, high, long_term=0, warnings=0, unconfirmed=0, features=(), need=0, needs=None):
    return PickCounts(key=name.lower().replace(" ", "-"), name=name, rank=rank, unconfirmed=unconfirmed,
                      features=tuple(features), voices=voices, threads=threads, high=high, long_term=long_term,
                      need=need, needs=needs, warnings=warnings)


def test_ahead_of_the_next_pick_on_the_rankings_own_counts_and_what_it_has_against_it():
    first, second, third = (counts(1, "Acme pan", 5, 4, 4, long_term=3, warnings=1), counts(2, "Brio pan", 3, 2, 3, 1),
                            counts(3, "Corvid pan", 2, 2, 1))
    whys = why_lines([first, second, third])
    assert whys[0].text == ("Ahead of pick 2, Brio pan: 5 credible voices to 3, 4 threads to 2 and 4 high-credibility voices "
                            "to 3. Against that, it has 1 credible warning to none.")
    assert whys[0].versus == second.key and whys[1].versus == third.key and whys[2].versus is None


def test_long_term_use_and_need_read_short_right_after_the_voices():
    first = counts(1, "Acme pan", 6, 2, 2, long_term=4, need=3, needs="sensitive skin")
    second = counts(2, "Brio pan", 4, 2, 2, long_term=1, need=1, needs="dry skin")
    assert why_lines([first, second])[0].text == (
        "Ahead of pick 2, Brio pan: 6 credible voices to 4, 3 about sensitive skin to 1 and 4 after long-term use to 1.")
    alone = counts(1, "Acme pan", 4, 2, 2, long_term=3)
    assert why_lines([alone, counts(2, "Brio pan", 4, 2, 2)])[0].text == (
        "Ahead of pick 2, Brio pan: 3 credible voices after long-term use to none.")


def test_a_pick_behind_on_voices_says_so():
    # Changed on purpose, 5 Dec 2026 (review of the pick lines): "Against that" also says the threads and the long-term
    # use it trails on, so the comparison is never one-sided.
    first, second = counts(1, "Acme serum", 3, 2, 1), counts(2, "Brio serum", 7, 5, 0)
    assert why_lines([first, second])[0].text == (
        "Ahead of pick 2, Brio serum: 1 high-credibility voice to none. Against that, it has 3 credible voices to 7 and 2 "
        "threads to 5.")


def test_against_that_says_the_threads_and_long_term_use_it_trails_on():
    # Review of 5 Dec 2026: a pick ahead on voices but behind on threads and long-term use said only what it led on.
    first = counts(1, "Acme mouse", 4, 2, 1)
    second = counts(2, "Brio mouse", 3, 3, 0, long_term=1)
    assert why_lines([first, second])[0].text == (
        "Ahead of pick 2, Brio mouse: 4 credible voices to 3 and 1 high-credibility voice to none. Against that, it has "
        "2 threads to 3 and no credible voices after long-term use to 1.")
    behind = why_lines([counts(1, "Acme mouse", 2, 2, 2, long_term=1, warnings=1),
                        counts(2, "Brio mouse", 5, 3, 1, long_term=4)])[0].text
    assert behind.endswith("Against that, it has 2 credible voices to 5, 2 threads to 3, 1 after long-term use to 4 and 1 "
                           "credible warning to none.")


def test_what_you_asked_for_decides_first():
    # Changed on purpose, 5 Dec 2026 (review of the pick lines): "Against that" also says the threads and the long-term
    # use it trails on, so the comparison is never one-sided.
    first = counts(1, "Acme bottle line", 3, 2, 2, features=("stainless steel",))
    second = counts(2, "Brio bottle", 34, 9, 19, warnings=1)
    assert why_lines([first, second])[0].text == (
        "Ahead of pick 2, Brio bottle, on what you asked for: credible voices praise it for stainless steel but not pick "
        "2. It also has fewer credible warnings (none to 1). Against that, it has 3 credible voices to 34, 2 threads to "
        "9 and 2 high-credibility voices to 19.")
    both = why_lines([counts(1, "Acme pan", 3, 2, 2, features=("induction", "non-stick")),
                      counts(2, "Brio pan", 3, 2, 2, features=("non-stick",))])
    assert both[0].text.startswith("Ahead of pick 2, Brio pan, on what you asked for: credible voices praise it for "
                                   "induction and non-stick, pick 2 only for non-stick.")


def test_what_you_asked_for_then_what_else_it_has():
    both = why_lines([counts(1, "Acme pan", 4, 3, 2, features=("induction", "non-stick")),
                      counts(2, "Brio pan", 3, 2, 2, features=("non-stick",))])
    assert both[0].text == ("Ahead of pick 2, Brio pan, on what you asked for: credible voices praise it for induction "
                            "and non-stick, pick 2 only for non-stick. It also has 4 credible voices to 3 and 3 threads "
                            "to 2.")


def test_fewer_must_haves_left_unconfirmed_comes_first():
    # Changed on purpose, 5 Dec 2026 (review of the pick lines): "Against that" also says the threads and the long-term
    # use it trails on, so the comparison is never one-sided.
    first, second = counts(1, "Acme pan", 3, 2, 2), counts(2, "Brio pan", 5, 3, 2, unconfirmed=1)
    assert why_lines([first, second])[0].text == (
        "Ahead of pick 2, Brio pan: fewer of your must-haves left unconfirmed (none to 1). Against that, it has 3 "
        "credible voices to 5 and 2 threads to 3.")


def test_equal_counts_say_the_weighted_score_decided():
    same = [counts(1, "Acme pan", 3, 2, 2), counts(2, "Brio pan", 3, 2, 2)]
    assert why_lines(same)[0].text == "Ahead of pick 2, Brio pan, on the ranking’s weighted score."


def test_the_last_pick_gives_its_place_and_counts_and_what_only_it_has():
    picks = [counts(1, "Acme pan", 9, 5, 5, long_term=2, warnings=3), counts(2, "Brio pan", 7, 4, 4, warnings=2),
             counts(3, "Corvid pan", 5, 4, 2, long_term=1, warnings=0)]
    assert why_lines(picks)[2].text == ("In third place: 5 credible voices across 4 threads, 1 after long-term use and no "
                                        "credible warnings. The only pick here with no credible warnings.")
    two = why_lines([counts(1, "Acme pan", 4, 2, 2, warnings=1), counts(2, "Brio pan", 3, 2, 2, long_term=3, warnings=1)])
    assert two[1].text == ("In second place: 3 credible voices across 2 threads, all after long-term use and 1 credible "
                           "warning. The most long-term use of the two.")


def test_the_last_pick_with_the_fewest_warnings_or_the_most_high_credibility_voices_says_so():
    fewest = why_lines([counts(1, "Acme pan", 9, 5, 5, long_term=2, warnings=3), counts(2, "Brio pan", 7, 4, 4, warnings=2),
                        counts(3, "Corvid pan", 5, 3, 2, long_term=1, warnings=1)])
    assert fewest[2].text == ("In third place: 5 credible voices across 3 threads, 1 after long-term use and 1 credible "
                              "warning. The fewest credible warnings of the three.")
    high = why_lines([counts(1, "Acme pan", 9, 5, 2, long_term=2, warnings=1),
                      counts(2, "Brio pan", 7, 4, 3, long_term=2, warnings=1),
                      counts(3, "Corvid pan", 5, 3, 4, long_term=1, warnings=1)])
    assert high[2].text.endswith("The most high-credibility voices of the three.")


def test_a_single_pick_says_the_evidence_supports_only_it():
    (only,) = why_lines([counts(1, "Acme pan", 8, 2, 4)])
    assert only.text == ("The only pick the evidence supports so far: 8 credible voices across 2 threads, none after "
                         "long-term use and no credible warnings.")
    assert only.versus is None


def test_a_last_pick_placed_on_what_you_asked_for_says_so():
    picks = [counts(1, "Acme pan", 3, 2, 2, features=("induction",)), counts(2, "Brio pan", 6, 3, 3)]
    assert why_lines(picks)[1].text == ("Placed after pick 1 on what you asked for: no credible voice praises it for "
                                        "induction. It has 6 credible voices across 3 threads, none after long-term use "
                                        "and no credible warnings. The most threads of the two.")


def test_a_last_pick_placed_on_what_you_asked_for_names_what_each_is_praised_for():
    picks = [counts(1, "Acme pan", 3, 2, 2, features=("induction", "non-stick")),
             counts(2, "Brio pan", 6, 3, 3, features=("non-stick",))]
    assert why_lines(picks)[1].text == ("Placed after pick 1 on what you asked for: credible voices praise it for "
                                        "non-stick, pick 1 for induction and non-stick. It has 6 credible voices across 3 "
                                        "threads, none after long-term use and no credible warnings. The most threads of "
                                        "the two.")


# --- 3. Who is speaking ---

def test_a_writer_line_says_level_use_time_on_reddit_and_one_or_two_signals():
    line = writer_line("high", "long-term use", ("account 9 years old when they wrote this, 5,000 karma",
                                                 "7 karma per contribution", "3 years of use", "specific details",
                                                 "mentions flaws", "compares 2 alternatives"), 2014, warning=False)
    assert line == ("High-credibility voice. Has used it for 3 years. Active on Reddit since 2014, with well-received "
                    "comments. Also names a flaw. Compares it with 2 others.")


def test_a_writer_with_no_profile_says_standing_unknown():
    assert writer_line("medium", "short-term use", ("specific details",), None, warning=False) == (
        "Medium-credibility voice. Has used it. Standing on Reddit unknown. Gives specific details.")
    assert writer_line("high", "short-term use", ("8 karma per contribution",), None, warning=False) == (
        "High-credibility voice. Has used it. Comments well received on Reddit.")


def test_a_writer_with_an_established_account_but_no_year_says_established():
    chip = "account 9 years old when they wrote this, 5,000 karma"
    assert writer_line("high", "long-term use", (chip,), None, warning=False) == (
        "High-credibility voice. Long-term user. Established on Reddit.")
    assert writer_line("high", "long-term use", (chip, "7 karma per contribution"), None, warning=False) == (
        "High-credibility voice. Long-term user. Established on Reddit, with well-received comments.")


def test_use_without_a_length_and_lengths_in_words():
    assert writer_line("high", "long-term use", (), 2016, warning=False) == (
        "High-credibility voice. Long-term user. Active on Reddit since 2016.")
    assert writer_line("high", "long-term use", ("few years of use",), 2016, False).startswith(
        "High-credibility voice. Has used it for a few years.")
    assert "Has used it for a couple of years." in writer_line("high", "long-term use", ("couple years of use",), 2016, False)
    assert "Has used it since 2019." in writer_line("high", "long-term use", ("since 2019",), 2016, False)
    assert "Has used it for a long time." in writer_line("high", "long-term use", ("used for a long time",), 2016, False)


def test_a_downside_never_says_it_names_a_flaw_and_a_flair_is_a_claim():
    badges = ('flair says "Chef" (not verified)', "mentions flaws", "compares 1 alternative")
    assert writer_line("high", "short-term use", badges, 2012, warning=True) == (
        "High-credibility voice. Has used it. Active on Reddit since 2012. Expert flair, not verified. Compares it with "
        "another.")


def test_a_shown_pick_quote_carries_its_writers_line_from_the_mention_shown():
    praise = [dataclasses.replace(m, active_since=2015) for m in mentions(3, "Acme pan")]
    warn = dataclasses.replace(mention("Acme pan", "t1", stance="warn", voice="medium", evidence="short-term use",
                                       badges=("mentions flaws",)), active_since=None)
    answer = write_answer(rank_products(praise + [warn], "kitchen"), bodies_for(*praise, warn), "frying pan")
    pick = answer.picks[0]
    assert {q.writer_line for q in pick.quotes} == {
        "High-credibility voice. Has used it for 3 years. Active on Reddit since 2015."}
    assert [q.writer_line for q in pick.downsides] == ["Medium-credibility voice. Has used it. Standing on Reddit unknown."]
    assert "High-credibility voice. Has used it for 3 years. Active on Reddit since 2015." in render_markdown(answer)


def test_only_a_picks_quotes_carry_writer_lines():
    items = mentions(3, "Acme pan") + mentions(2, "Brio pan", voice="medium")
    answer = write_answer(rank_products(items, "kitchen"), bodies_for(*items), "frying pan")
    (item,) = answer.worth_a_look
    assert all(q.writer_line is None for q in item.quotes)
    assert all(q.writer_line for q in answer.picks[0].quotes)


# --- 4. Any model in the range ---

# Changed on purpose, 5 Dec 2026 (review of the pick lines): the note named models the card's own rule had refused
# (_a_known_model), cut the models to three before reading their names, so a model tied with the one named was left
# out, and said "do not agree" when one voice named one model. It now names a model only when it leads every other
# model and we know it as one product, says "do not agree" only when two or more models share the most voices, and
# otherwise stops after its first sentence. The mock's "The models ... name most are" form is gone.

def test_a_range_naming_no_model_says_the_model_credible_voices_name_most():
    models = [RangeModel("Acme Glide pan", 3, known=True), RangeModel("Acme Pro pan", 2, known=True),
              RangeModel("Acme Classic pan", 1)]
    assert any_model_note("Acme frying pan line", "frying pan", models) == (
        "Any current Acme frying pan. The model credible voices name most is the Glide (3).")
    assert any_model_note("Acme frying pan line", "frying pan", [RangeModel("Acme E7 pan", 3, known=True)]) == (
        "Any current Acme frying pan. The model credible voices name most is the E7 (3).")


def test_a_model_we_do_not_know_as_one_product_is_never_named():
    # The card's own rule: never a size, a description, a discontinued model or a shop's code that writers wrote.
    for models in ([RangeModel("Acme S8 pan", 3), RangeModel("Acme Pro pan", 1)], [RangeModel("Acme 3P pan", 7)]):
        assert any_model_note("Acme frying pan line", "frying pan", models) == "Any current Acme frying pan."


def test_models_tied_for_the_most_voices_say_the_backers_do_not_agree():
    # However their names read: a tied model whose name is no model's still ties ("12 inch" beside the Glide).
    tied = [RangeModel("Acme P series pan", 2), RangeModel("Acme T16 pan", 2), RangeModel("Acme Glide pan", 2, known=True),
            RangeModel("Acme X1 pan", 2, known=True)]
    assert any_model_note("Acme frying pan line", "frying pan", tied) == (
        "Any current Acme frying pan. Its backers do not agree on one model.")
    sized = [RangeModel("Acme 12 inch pan", 2), RangeModel("Acme Glide pan", 2, known=True)]
    assert any_model_note("Acme frying pan line", "frying pan", sized).endswith("Its backers do not agree on one model.")
    assert any_model_note("Acme frying pan line", "frying pan", [RangeModel("Acme Glide pan", 1),
                                                                  RangeModel("Acme Pro pan", 1)]) == (
        "Any current Acme frying pan. Its backers do not agree on one model.")


def test_one_model_ahead_that_cannot_be_named_is_no_disagreement():
    # One voice naming one model, one model named by two whose name is no model's, a clear leader we can't name: the
    # backers don't disagree, and the note says only its first sentence.
    for models in ([RangeModel("Acme heavy duty pan", 1)], [RangeModel("Acme pans with the lid", 2)],
                   [RangeModel("Acme 10 inch chef pan", 4), RangeModel("Acme Glide pan", 1, known=True)],
                   [RangeModel("Acme Glide pan", 1, known=True)]):
        assert any_model_note("Acme frying pan line", "frying pan", models) == "Any current Acme frying pan.", models
    assert any_model_note("Acme frying pan line", "frying pan", []) == (
        "Any current Acme frying pan. Its backers name no model.")
    assert any_model_note("Acme frying pan line", "frying pan", None) == "Any current Acme frying pan."


def test_a_name_that_is_no_model_is_never_named():
    # What is left of the name must look like a model: capitalised words or numbers, never a description.
    models = [RangeModel("Acme enameled pan", 4, known=True), RangeModel("Acme non stick pans", 3, known=True),
              RangeModel("Acme 12 inch large pan", 2, known=True)]
    assert any_model_note("Acme frying pan line", "frying pan", models) == "Any current Acme frying pan."


def test_the_note_is_only_on_a_range_with_no_model_on_its_card():
    praise = mentions(3, "Acme pans") + mentions(2, "Acme Glide pan") + mentions(3, "Brio pan")
    # The models' shape changed on purpose, 5 Dec 2026 (review of the pick lines): each says whether we know it.
    inputs = PickLineInputs(lines=frozenset({"acme-pans"}),
                            models=lambda ranking, key: [RangeModel("Acme Glide pan", 2, known=True)]
                            if key == "acme-pans" else [])
    answer = write_answer(rank_products(praise, "kitchen"), bodies_for(*praise), "frying pan", pick_lines=inputs)
    by_name = {pick.name: pick for pick in answer.picks}
    assert by_name["Acme pans"].any_model_note == "Any current Acme frying pan. The model credible voices name most is the Glide (2)."
    assert by_name["Brio pan"].any_model_note is None  # one product, not a range
    with_model = write_answer(rank_products(praise, "kitchen"), bodies_for(*praise), "frying pan", pick_lines=inputs,
                              models={"acme-pans": "Acme Glide pan"})
    assert next(p for p in with_model.picks if p.name == "Acme pans").any_model_note is None


# --- The lines in the answer: the card's own counts, its own data ---

def test_the_why_line_counts_what_the_card_counts():
    a = mentions(5, "Acme pan", threads=("t1", "t2", "t3")) + [mention("Acme pan", "t1", stance="warn", voice="medium")]
    b = mentions(3, "Brio pan", voice="medium")
    answer = write_answer(rank_products(a + b, "kitchen"), bodies_for(*a, *b), "frying pan")
    first, second = answer.picks
    assert first.voices == {"recommend": 5, "high": 5, "medium": 0, "warn": 1, "threads": 3}
    # Three counts at most, in the ranking's order (voices, threads, high-credibility voices), then what it is behind on.
    assert first.why.text == ("Ahead of pick 2, Brio pan: 5 credible voices to 3, 3 threads to 2 and 5 high-credibility "
                              "voices to none. Against that, it has 1 credible warning to none.")
    assert first.why.versus == "brio-pan" and second.why.versus is None
    assert second.why.text.startswith("In second place: 3 credible voices across 2 threads")


def test_the_what_line_reads_the_cards_own_facts_entry_and_page_and_moves_its_note_up():
    praise = mentions(3, "Acme Glide pan") + mentions(3, "Brio pan")
    note = "most reviews here are of its older pans"
    entry = facts(note=note)
    inputs = PickLineInputs(facts={"acme-glide-pan": entry})
    answer = write_answer(rank_products(praise, "kitchen"), bodies_for(*praise), "frying pan",
                          cautions={"acme-glide-pan": [note]}, pages={"acme-glide-pan": page()}, pick_lines=inputs)
    acme = next(p for p in answer.picks if p.name == "Acme Glide pan")
    assert acme.description.text == "A frying pan from Acme: non-stick, PFAS-free and induction-ready."
    assert acme.description.note == CAUTION.format(reason=note)
    assert acme.cautions == []  # shown once, right under the facts
    brio = next(p for p in answer.picks if p.name == "Brio pan")
    assert brio.description.text == "A frying pan." and brio.description.source is None
    markdown = render_markdown(answer)
    assert markdown.index(acme.description.text) < markdown.index(acme.reason)
    assert markdown.count(CAUTION.format(reason=note)) == 1


def test_a_ranges_model_is_said_to_be_recommended_most_only_when_it_is_one_model_that_leads():
    # Review of 5 Dec 2026: the card's model is the most recommended model we know as one product, which may trail a model
    # we don't know, tie with one, or be a name holding two models ("Glide/Pro"). Then the range says it is no one model.
    praise = mentions(3, "Acme pans") + mentions(3, "Brio pan")

    def acme(model, models):
        inputs = PickLineInputs(lines=frozenset({"acme-pans"}), models=lambda ranking, key: models)
        answer = write_answer(rank_products(praise, "kitchen"), bodies_for(*praise), "frying pan", pick_lines=inputs,
                              models={"acme-pans": model})
        return next(p for p in answer.picks if p.name == "Acme pans").description.text

    leads = [RangeModel("Acme Glide pan", 3, known=True), RangeModel("Acme Pro pan", 1)]
    assert acme("Acme Glide pan", leads) == ("The Acme range of frying pans. The model credible voices recommend most is "
                                             "the Acme Glide pan.")
    for models in ([RangeModel("Acme Pro pan", 6), RangeModel("Acme Glide pan", 3, known=True)],
                   [RangeModel("Acme Glide pan", 3, known=True), RangeModel("Acme Pro pan", 3)]):
        assert acme("Acme Glide pan", models) == "The Acme range of frying pans, not one model."
    two = [RangeModel("Acme Glide/Pro pan", 4, known=True, one=False)]
    assert acme("Acme Glide/Pro pan", two) == "The Acme range of frying pans, not one model."


def test_without_the_pipelines_inputs_no_what_line_is_guessed():
    # Whether a pick is one product or a whole range comes from the pipeline: without it, no line says either.
    praise = mentions(3, "Acme pans")
    answer = write_answer(rank_products(praise, "kitchen"), bodies_for(*praise), "frying pan")
    assert answer.picks[0].description is None and answer.picks[0].any_model_note is None


def test_one_switch_turns_all_four_lines_off(monkeypatch):
    monkeypatch.setattr(config, "PICK_LINES", False)
    praise = mentions(3, "Acme pans") + mentions(3, "Brio pan")
    note = "most reviews here are of its older pans"
    inputs = PickLineInputs(lines=frozenset({"acme-pans"}), facts={"brio-pan": facts("Brio pan", note=note)},
                            models=lambda ranking, key: [("Acme Glide pan", 2)])
    answer = write_answer(rank_products(praise, "kitchen"), bodies_for(*praise), "frying pan", pick_lines=inputs,
                          cautions={"brio-pan": [note]})
    for pick in answer.picks:
        assert pick.description is None and pick.why is None and pick.any_model_note is None
        assert all(q.writer_line is None for q in pick.quotes + pick.downsides)
    assert next(p for p in answer.picks if p.name == "Brio pan").cautions == [CAUTION.format(reason=note)]


# --- The coordinator's calls (Noemi's to veto) ---

def test_the_account_age_chip_says_the_age_was_measured_when_they_wrote():
    # "Active on Reddit since 2014" is a calendar year; the chip's age is the account's when the comment was written.
    old = account(created=years_before(RECENT, config.ESTABLISHED_ACCOUNT_YEARS + 5), karma=22790)
    assert "account 7 years old when they wrote this, 22,790 karma" in voice_for(author=old).badges
    active = voice_for(author=account(created=years_before(RECENT, config.ESTABLISHED_ACCOUNT_YEARS + 5), karma=10),
                       history=CommenterHistory(active_in_topic=True))
    assert "account 7 years old when they wrote this, active in this topic's communities" in active.badges


def test_the_account_age_chip_wording_has_its_own_switch(monkeypatch):
    # Review of 5 Dec 2026: with PICK_LINES off the chip still said "when they wrote this". Its call now has its own
    # switch, as the warnings call does, so a veto is one line.
    monkeypatch.setattr(config, "ACCOUNT_AGE_WHEN_WRITTEN", False)
    old = account(created=years_before(RECENT, config.ESTABLISHED_ACCOUNT_YEARS + 5), karma=22790)
    assert "account 7 years old, 22,790 karma" in voice_for(author=old).badges
    active = voice_for(author=account(created=years_before(RECENT, config.ESTABLISHED_ACCOUNT_YEARS + 5), karma=10),
                       history=CommenterHistory(active_in_topic=True))
    assert "account 7 years old, active in this topic's communities" in active.badges


def test_by_default_a_ranges_card_keeps_its_brands_warnings_and_its_why_line_counts_them():
    # Review of 5 Dec 2026: with a range's folded warnings off its card, a range whose backers' own models drew credible
    # warnings showed "No credible voice in these threads warned against it." and its why line said "fewer credible
    # warnings (none to 1)". config.RANGE_CARD_OWN_WARNINGS is off by default: the card keeps them, as from 10 Oct 2026,
    # and the why line counts what the meter counts.
    praise = mentions(4, "Acme pans", threads=("t1", "t2", "t3"))
    other = [mention("Acme Pro pan", "t2", stance="warn", voice="high", quote=f"The Acme Pro pan warped, writer {n}.")
             for n in range(2)]
    rival = mentions(3, "Brio pan") + [mention("Brio pan", "t1", stance="warn", voice="medium", quote="Brio rusted.")]
    answer = write_answer(rank_products(praise + rival, "kitchen"), bodies_for(*praise, *rival, *other), "frying pan",
                          more_downsides={"acme-pans": other})
    acme = next(p for p in answer.picks if p.name == "Acme pans")
    assert acme.voices["warn"] == 2 and {q.text for q in acme.downsides} == {m.quote for m in other}
    assert "fewer credible warnings" not in acme.why.text and "2 credible warnings to 1" in acme.why.text
    assert NO_DOWNSIDES not in render_markdown(answer)


def test_a_ranges_card_counts_the_warnings_its_ranking_counts(monkeypatch):
    # On main, 24 of 112 picks' cards counted warnings about the brand's other products too, so the meter, the share
    # line and the why line could give three numbers. With the switch on, a range's card counts the ranking's own.
    # Changed on purpose, 5 Dec 2026 (review of the pick lines): the switch is off by default, so this sets it on.
    monkeypatch.setattr(config, "RANGE_CARD_OWN_WARNINGS", True)
    praise = mentions(4, "Acme pans")
    own = [mention("Acme pans", "t1", stance="warn", voice="medium", quote=f"Acme pans chipped, writer {n}.")
           for n in range(2)]
    other = [mention("Acme Pro pan", "t2", stance="warn", voice="medium", quote="The Acme Pro pan warped.")]
    rival = mentions(3, "Brio pan")
    items = praise + own + rival
    answer = write_answer(rank_products(items, "kitchen"), bodies_for(*items, *other), "frying pan",
                          more_downsides={"acme-pans": other})
    pick = next(p for p in answer.picks if p.name == "Acme pans")
    assert pick.voices["warn"] == pick.breakdown.credible_warnings == 2
    assert pick.downsides_share.startswith("2 of 6 ") and pick.disagreement.endswith("2 credible voices.")
    assert other[0].quote not in [q.text for q in pick.downsides]
    assert "2 credible warnings" in pick.why.text


def test_the_pipeline_fills_the_four_lines_from_its_own_lists(tmp_path):
    from engine.pipeline import answer_request
    from engine.tests.test_pipeline import TODAY, praise, write_library

    root = write_library(tmp_path, {
        "1pan001": ("Best frying pan that lasts?", "Mine warped.", [
            praise("a1", "Acme pans", 5), praise("a2", "Acme pans", 6), praise("a3", "Acme", 4),
            praise("b1", "Brio carbon pan", 7), praise("b2", "Brio carbon pan", 8)]),
        "1pan002": ("Which frying pan lasts 10 years?", "Ten years.", [
            praise("a5", "Acme pans", 9), praise("a6", "acme", 5), praise("b3", "Brio carbon pan", 4)]),
    }, community="BuyItForLife")
    brio = facts("Brio carbon pan", {"non_stick": False, "induction": True}, sources=("https://brio.example/carbon",))
    result = answer_request("frying pan that lasts", library_dir=root, prices=[], today=TODAY, product_facts=[brio],
                            brand_lines=[line_entry()], product_pages=[])
    by_name = {pick.line or pick.name: pick for pick in result.answer.picks}
    assert by_name["Brio carbon pan"].description.text == "A frying pan: not non-stick and induction-ready."
    acme = next(pick for pick in result.answer.picks if pick.product_key in result.line_keys)
    assert acme.description.text.startswith("The Acme range of frying pans")
    assert acme.description.source_note == "From the maker’s range page, checked 14 Oct 2026."
    assert all(pick.why is not None for pick in result.answer.picks)
    # The made-up writers' accounts date from June 2018 (engine/tests/factories.py).
    assert all("Active on Reddit since 2018" in q.writer_line for pick in result.answer.picks for q in pick.quotes)


def test_the_pipeline_counts_a_ranges_models_as_its_leading_model_is_counted(tmp_path):
    from engine.pipeline import answer_request
    from engine.tests.test_pipeline import TODAY, praise, write_library

    root = write_library(tmp_path, {
        "1pan001": ("Best frying pan that lasts?", "Mine warped.", [
            praise("a1", "Acme pans", 5), praise("a2", "Acme pans", 6), praise("a3", "Acme", 4),
            praise("g1", "Acme Glide pan", 6), praise("r1", "Acme Pro pan", 5),
            praise("b1", "Brio carbon pan", 7), praise("b2", "Brio carbon pan", 8)]),
        "1pan002": ("Which frying pan lasts 10 years?", "Ten years.", [
            praise("a5", "Acme pans", 9), praise("a6", "acme", 5), praise("g2", "Acme Glide pan", 6),
            praise("r2", "Acme Pro pan", 5), praise("b3", "Brio carbon pan", 4)]),
    }, community="BuyItForLife")
    result = answer_request("frying pan that lasts", library_dir=root, prices=[], today=TODAY, product_facts=[],
                            brand_lines=[line_entry()], product_pages=[])
    acme = next(pick for pick in result.answer.picks if pick.product_key in result.line_keys)
    assert acme.model is None and acme.line is None
    # Changed on purpose, 5 Dec 2026 (review of the pick lines): neither model is one we know (no facts, page or price),
    # which is why the card names none, so the note never names them either. They tie, so the backers don't agree.
    assert acme.any_model_note == "Any current Acme frying pan. Its backers do not agree on one model."
    assert all(pick.any_model_note is None for pick in result.answer.picks if pick is not acme)


def test_a_range_matched_to_a_facts_entry_still_has_its_models_counted(tmp_path):
    # Review of 5 Dec 2026: a range whose facts entry is under its brand's name is checked as one product
    # (_suited_to_request) but is still a range. Its models were never counted, and its note said "Its backers name no
    # model." while two credible voices named the Glide.
    from engine.pipeline import answer_request
    from engine.tests.test_pipeline import TODAY, praise, write_library

    root = write_library(tmp_path, {
        "1pan001": ("Best frying pan that lasts?", "Mine warped.", [
            praise("a1", "Acme pans", 5), praise("a2", "Acme pans", 6), praise("a3", "Acme", 4),
            praise("g1", "Acme Glide pan", 6), praise("r1", "Acme Pro pan", 5),
            praise("b1", "Brio carbon pan", 7), praise("b2", "Brio carbon pan", 8)]),
        "1pan002": ("Which frying pan lasts 10 years?", "Ten years.", [
            praise("a5", "Acme pans", 9), praise("a6", "acme", 5), praise("g2", "Acme Glide pan", 6),
            praise("b3", "Brio carbon pan", 4)]),
    }, community="BuyItForLife")

    def note(entries):
        result = answer_request("frying pan that lasts", library_dir=root, prices=[], today=TODAY, product_facts=entries,
                                brand_lines=[line_entry()], product_pages=[])
        return next(p for p in result.answer.picks if p.product_key in result.line_keys).any_model_note

    brand = facts("Acme", {"non_stick": True, "pfas_free": True})
    assert note([brand]) == "Any current Acme frying pan."  # the Glide leads, but we don't know it as one product
    assert note([brand, facts("Acme Glide pan")]) == (
        "Any current Acme frying pan. The model credible voices name most is the Glide (2).")


# --- The page draws them in the card's own style (engine/templates/search.html) ---

def test_the_page_draws_what_it_is_above_in_short_with_its_source_and_note(tmp_path):
    from engine.tests.test_web_public import function_body, page_text

    html = page_text(tmp_path)
    card = function_body(html, "function pickCard(pick)")
    assert card.index("...whatLines(pick.description)") < card.index("summaryLine(pick.summary)")
    what = function_body(html, "function whatLines(d)")
    # The line, its source in the small muted note the summary's own note uses, and the facts' note as a caution.
    assert 'el("p", { class: "what" }, d.text' in what and 'class: "summary-note" }, d.source_note' in what
    assert "cautionLines(d.note && [d.note])" in what and ": []" in what  # nothing without a line


def test_the_page_draws_why_in_the_box_of_counts_and_the_note_under_the_title(tmp_path):
    from engine.tests.test_web_public import function_body, page_text

    html = page_text(tmp_path)
    box = function_body(html, "function trustBox(item, sayNoDownsides)")
    assert box.index("item.support") < box.index('item.why && el("p", {}, item.why.text)')
    card = function_body(html, "function pickCard(pick)")
    assert 'pick.any_model_note && el("p", { class: "model" }, pick.any_model_note)' in card
    assert card.index("pick.any_model_note") < card.index("productImage(pick.image)")


def test_the_page_draws_who_is_speaking_under_each_quotes_chips(tmp_path):
    from engine.tests.test_web_public import function_body, page_text

    quote = function_body(page_text(tmp_path), "function quoteBlock(quote)")
    assert quote.index("el(\"figcaption\"") < quote.index(
        'quote.writer_line && el("span", { class: "summary-note" }, quote.writer_line)')


def test_the_api_carries_the_four_lines_and_nothing_with_the_switch_off(monkeypatch):
    from engine.answer import answer_to_dict

    praise = mentions(4, "Acme Glide pan") + mentions(3, "Brio pan")
    answer = write_answer(rank_products(praise, "kitchen"), bodies_for(*praise), "frying pan")
    picks = answer_to_dict(answer)["picks"]
    assert picks[0]["why"]["text"].startswith("Ahead of pick 2, Brio pan") and picks[0]["why"]["versus"] == "brio-pan"
    assert "writer_line" in picks[0]["quotes"][0] and "description" in picks[0] and "any_model_note" in picks[0]
    monkeypatch.setattr(config, "PICK_LINES", False)
    picks = answer_to_dict(write_answer(rank_products(praise, "kitchen"), bodies_for(*praise), "frying pan"))["picks"]
    assert all(p["why"] is None and p["description"] is None and p["any_model_note"] is None for p in picks)
    assert all(q["writer_line"] is None for p in picks for q in p["quotes"] + p["downsides"])


def test_a_range_card_no_longer_takes_its_brands_other_products_warnings(tmp_path, monkeypatch):
    # The cost of the coordinator's call (5 Dec 2026): the Bodum case of 10 Oct 2026 (test_pick_polish.py). With the
    # switch on, a warning about one of the brand's own products that the ranking does not count against the range
    # shows on no card. Changed on purpose, 5 Dec 2026 (review of the pick lines): the switch is off by default.
    monkeypatch.setattr(config, "RANGE_CARD_OWN_WARNINGS", True)
    from engine.tests.test_pick_polish import TODAY as POLISH_TODAY, bodum_library
    from engine.pipeline import answer_request

    result = answer_request("electric kettle that lasts", library_dir=bodum_library(tmp_path), prices=[],
                            product_facts=[], today=POLISH_TODAY)
    bodum = next(pick for pick in result.answer.picks if pick.name.startswith("Bodum"))
    assert bodum.downsides == [] and bodum.voices["warn"] == bodum.breakdown.credible_warnings
