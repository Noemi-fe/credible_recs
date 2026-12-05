"""The buy box rules (E1b of the 80/20 round, 1 Dec 2026): what a pick shows about where to buy it.

1. A price checked more than 45 days ago is not shown: the line says where to see today's price instead.
2. A named model never shows its line's "From" price (the cheapest of the brand's products of the type).
3. An affiliate-tagged or search address is never a link.
4. A weekly re-check of each stored product page, inside the daily job: a page is kept only if it answers, still names
   the product and is not marked discontinued; otherwise the pick falls back to its range page.

Every shop, page, price and library here is made up, and every page reader is a fake: nothing reaches the network.
"""

import json
from datetime import date, timedelta

import pytest

from engine import config, maker_pages, precheck
from engine.answer import shown_price
from engine.brand_lines import BrandLine
from engine.links import is_direct_page
from engine.maker_pages import Response, Sites
from engine.pipeline import answer_request
from engine.prices import Price, check_price, load_prices
from engine.product_pages import (
    PageCheck, ProductPage, ProductPagesError, load_page_checks, load_product_pages, usable_pages,
)
from engine.query import Budget
from engine.tests.test_availability import listed
from engine.tests.test_model_titles import FIBROX, KNIFE_REQUEST, lead
from engine.tests.test_pick_polish import TODAY, knife_library
from engine.tests.test_pipeline import made_up_price

DAY = date(2026, 12, 4)


def old(days: int, today: date = TODAY) -> date:
    return today - timedelta(days=days)


def priced(amount: float, days: int, today: date = TODAY, **changes) -> Price:
    return Price(product="Zojirushi kettle", category="kitchen", price=amount, currency="GBP", shop="Made-up Kitchen Shop",
                 url="https://shop.example/zojirushi-kettle", checked_on=old(days, today), available=True, **changes)


# --- 1. A price older than 45 days is not shown ---

def test_a_price_checked_45_days_ago_is_shown_and_one_checked_46_days_ago_is_not():
    fresh = shown_price(check_price(priced(120.0, 45), None, TODAY))
    assert fresh.text == "£120 at Made-up Kitchen Shop, checked 25 Aug 2026" and fresh.amount == 120.0
    hidden = shown_price(check_price(priced(120.0, 46), None, TODAY))
    assert hidden.text == "See today’s price at Made-up Kitchen Shop"
    assert hidden.amount is None and hidden.checked_on is None and hidden.from_price is False
    assert hidden.url == "https://shop.example/zojirushi-kettle"  # the shop's own page stays the place to look


def test_an_old_from_price_is_hidden_without_the_page_of_another_product(tmp_path):
    from dataclasses import replace
    check = replace(check_price(priced(25.0, 60), None, TODAY), from_price=True)
    shown = shown_price(check)
    assert shown.text == "See today’s price at Made-up Kitchen Shop" and shown.url is None and shown.from_price is False
    assert shown_price(check, region="us").url is None


def test_the_limit_is_a_proposed_value_of_45_days():
    assert config.PRICE_SHOWN_MAX_AGE_DAYS == 45


def test_an_old_price_is_hidden_with_a_budget_too_and_the_budget_note_still_says_why():
    budget = Budget(max=150.0, currency="GBP")
    shown = shown_price(check_price(priced(120.0, 60), budget, TODAY))
    assert shown.text == "See today’s price at Made-up Kitchen Shop" and shown.amount is None
    assert shown.budget_status == "out of date" and "may have changed" in shown.budget_note


def test_an_old_price_is_hidden_for_a_visitor_in_another_region_too():
    shown = shown_price(check_price(priced(120.0, 60), None, TODAY), region="us")
    assert shown.text == "See today’s price at Made-up Kitchen Shop" and shown.amount is None


def test_a_pick_with_an_old_price_says_where_to_see_today_s_price(tmp_path):
    result = answer_request("electric kettle", library_dir=_kettles(tmp_path),
                            prices=[made_up_price("Zojirushi kettle", 120.0, checked_on=old(60))], today=TODAY)
    pick = next(p for p in result.answer.picks if p.name == "Zojirushi kettle")
    assert pick.price.text == "See today’s price at Made-up Kitchen Shop" and pick.price.amount is None
    assert "£120" not in result.text()


def test_a_pick_with_a_fresh_price_shows_it_as_before(tmp_path):
    result = answer_request("electric kettle", library_dir=_kettles(tmp_path),
                            prices=[made_up_price("Zojirushi kettle", 120.0, checked_on=old(10))], today=TODAY)
    pick = next(p for p in result.answer.picks if p.name == "Zojirushi kettle")
    assert pick.price.amount == 120.0 and pick.price.text.startswith("£120 at")


def _kettles(tmp_path):
    from engine.tests.test_pipeline import library
    return library(tmp_path)


# --- 2. A named model never shows the line's "From" price ---
# "Named": the pick's title is the model (engine.answer._titled_by_its_model). A line titled by its own name keeps its "From".

def a_line(**changes) -> BrandLine:
    data = dict(brand="Victorinox", category="kitchen", product_type="chef knife", sells=True,
                sources=["https://maker.example/knives", "https://shop.example/knife"], checked_on=TODAY,
                range_page="https://maker.example/knives", from_price=25.0, from_price_shop="Made-up Cookshop",
                from_price_url="https://shop.example/knife", from_price_checked_on=TODAY, note="Made up.")
    return BrandLine(**(data | changes))


def test_a_pick_titled_by_its_model_does_not_show_the_lines_from_price(tmp_path):
    pick = lead(tmp_path, brand_lines=[a_line()]).answer.picks[0]
    assert pick.name == FIBROX
    assert pick.price.text == "See today’s price at Victorinox"
    assert pick.price.amount is None and pick.price.from_price is False
    # Not the page the cheapest product was read on (another product's): the line's range page (item 4 of the review)
    assert pick.price.url == "https://maker.example/knives" != "https://shop.example/knife"
    assert pick.range is not None and pick.range.url == "https://maker.example/knives"  # the range page stays


def test_a_budget_note_never_quotes_the_lines_from_price_under_a_named_model(tmp_path):
    result = answer_request(KNIFE_REQUEST + " under £100", library_dir=knife_library(tmp_path, fibrox=(1, 1)), today=TODAY,
                            prices=[], product_facts=[], product_pages=[], brand_lines=[a_line()])
    pick = result.answer.picks[0]
    assert pick.name == FIBROX
    assert "From" not in (pick.price.budget_note or "") and "£25" not in (pick.price.budget_note or "")


def test_a_line_that_only_lists_its_most_named_model_keeps_its_from_price(tmp_path, monkeypatch):
    # The pick's title is still the line: "From" says it is the cheapest of the line, so it is not a model's price.
    monkeypatch.setattr(config, "BRAND_MODEL_TITLES_ON", False)
    pick = lead(tmp_path, brand_lines=[a_line()]).answer.picks[0]
    assert pick.name != FIBROX and pick.model == FIBROX and pick.line is None
    assert pick.price.from_price and pick.price.text.startswith("From £25 at Made-up Cookshop")


def test_a_line_with_no_model_named_keeps_its_from_price(tmp_path):
    # Two models with as many voices each: no model leads, the line keeps its name and, with it, its "From" price.
    from engine.tests.test_model_titles import ROSEWOOD, line_library
    result = answer_request(KNIFE_REQUEST, library_dir=line_library(tmp_path, fibrox=2, rosewood=2),
                            prices=[listed(ROSEWOOD)], product_facts=[], product_pages=[], brand_lines=[a_line()],
                            today=TODAY)
    pick = next(p for p in result.answer.picks if p.product_key == "kitchen:victorinox")
    assert pick.name != FIBROX and pick.line is None
    assert pick.price.from_price and pick.price.text.startswith("From £25 at Made-up Cookshop")


def test_a_model_with_a_price_of_its_own_still_shows_it(tmp_path):
    model_price = listed(FIBROX, price=40.0, checked_on=TODAY)
    pick = lead(tmp_path, brand_lines=[a_line()], prices=[model_price]).answer.picks[0]
    assert pick.price.amount == 40.0 and pick.price.from_price is False


# Item 4 of the review (2 Dec 2026): "See today's price at <shop>" under a named model is not a dead end. With no price of its
# own, the model's price line links to the line's range page (the maker's, or an official stockist's) and names whose page
# that is: the page is the line's, never the one the "From" price was read on, and never an affiliate link.

def test_a_named_models_price_line_links_to_the_makers_range_page_and_names_the_maker(tmp_path):
    pick = lead(tmp_path, brand_lines=[a_line()]).answer.picks[0]
    assert pick.name == FIBROX
    assert pick.price.text == "See today’s price at Victorinox"
    assert pick.price.url == "https://maker.example/knives"  # the range page, not the page of the cheapest product
    assert pick.price.shop == "Victorinox"
    assert pick.price.amount is None and pick.price.checked_on is None and pick.price.from_price is False
    assert pick.range is not None and pick.range.url == "https://maker.example/knives"  # the range line stays too


def test_a_stockists_range_page_names_the_stockist_not_the_maker(tmp_path):
    stockist = "https://shop.example/knife"
    pick = lead(tmp_path, brand_lines=[a_line(range_page=stockist, range_shop="Made-up Cookshop")]).answer.picks[0]
    assert pick.price.text == "See today’s price at Made-up Cookshop"
    assert pick.price.url == stockist and pick.price.shop == "Made-up Cookshop"


def test_a_line_with_no_range_page_gives_the_price_line_no_link_and_keeps_the_shop_it_names(tmp_path):
    pick = lead(tmp_path, brand_lines=[a_line(range_page=None)]).answer.picks[0]
    assert pick.range is None
    assert pick.price.text == "See today’s price at Made-up Cookshop" and pick.price.url is None


def test_an_affiliate_tagged_range_page_is_never_a_link_anywhere(tmp_path):
    tagged = "https://maker.example/knives?tag=bestknives-21"
    pick = lead(tmp_path, brand_lines=[a_line(range_page=tagged, sources=[tagged, "https://shop.example/knife"])]).answer.picks[0]
    assert pick.range is None and pick.price.url is None


def test_a_named_model_with_a_page_of_its_own_keeps_it_and_the_price_line_does_not_borrow_the_range_page(tmp_path):
    page = ProductPage(product=FIBROX, category="kitchen", page="https://maker.example/fibrox", shop="Made-up Maker",
                       sources=["https://maker.example/fibrox"], checked_on=TODAY)
    pick = lead(tmp_path, brand_lines=[a_line()], product_pages=[page]).answer.picks[0]
    assert pick.link is not None and pick.link.url == "https://maker.example/fibrox" and pick.range is None
    assert pick.price.url is None and pick.price.text == "See today’s price at Made-up Cookshop"


def test_a_model_with_a_price_of_its_own_keeps_its_own_link_not_the_range_page(tmp_path):
    pick = lead(tmp_path, brand_lines=[a_line()], prices=[listed(FIBROX, price=40.0, checked_on=TODAY)]).answer.picks[0]
    assert pick.price.url == listed(FIBROX, price=40.0, checked_on=TODAY).url


def test_the_markdown_price_line_keeps_the_link_when_it_says_where_to_see_todays_price(tmp_path):
    from engine.answer import render_markdown
    text = render_markdown(lead(tmp_path, brand_lines=[a_line()]).answer)
    assert "See today’s price at Victorinox · [see it at the shop](https://maker.example/knives)" in text
    # An old price of the model's own links to its own page, as before in the page's JSON
    own = lead(tmp_path / "b", brand_lines=[a_line()], prices=[listed(FIBROX, price=40.0, checked_on=old(60))])
    assert f"[see it at the shop]({listed(FIBROX).url})" in render_markdown(own.answer)


# --- 3. Affiliate-tagged and search addresses are refused ---

@pytest.mark.parametrize("url", [
    "https://shop.example/knife?tag=bestknives-21",
    "https://shop.example/knife?utm_source=x&aff=77",
    "https://www.awin1.com/cread.php?awinmid=1&ued=https%3A%2F%2Fshop.example%2Fknife",
    "https://click.linksynergy.com/deeplink?id=x&murl=https%3A%2F%2Fshop.example%2Fknife",
    "https://shop.example/affiliate/knife",
    "https://shop.example/search?q=knife",
    "https://shop.example/knife?searchTerm=knife",
])
def test_an_affiliate_tagged_or_search_address_is_not_a_direct_page(url):
    assert not is_direct_page(url)


def test_an_ordinary_product_address_is_still_a_direct_page():
    assert is_direct_page("https://shop.example/products/storage-tag-holder")
    assert is_direct_page("https://maker.example/uk/knife-20cm/")


def page_entry(**changes) -> dict:
    data = {"product": "Maker Aircraft 13", "category": "general", "product_type": "laptop",
            "page": "https://maker.example/uk/aircraft-13/", "shop": "Maker", "sources": ["https://maker.example/uk/aircraft-13/"],
            "checked_on": "2026-10-15"}
    return data | changes


@pytest.mark.parametrize("url", ["https://maker.example/uk/aircraft-13/?tag=deals-21",
                                 "https://maker.example/search?q=aircraft"])
def test_a_product_page_that_is_tagged_or_a_search_is_refused_when_the_list_loads(url):
    with pytest.raises(Exception):
        ProductPage.model_validate(page_entry(page=url, sources=[url]))


def test_a_price_entry_with_an_affiliate_address_is_refused():
    with pytest.raises(Exception):
        Price(product="X", category="kitchen", price=5.0, currency="GBP", shop="Shop", checked_on=TODAY,
              url="https://shop.example/x?tag=deals-21")


def test_the_importer_refuses_a_finding_whose_page_is_an_affiliate_link(tmp_path):
    from engine.buyable import Finding, plan_finding
    finding = Finding(name="Maker Aircraft 13", type="laptop", category="general", status="unsure",
                      product_page="https://maker.example/uk/aircraft-13/?tag=deals-21", shop="Maker",
                      sources=["https://maker.example/uk/aircraft-13/?tag=deals-21"], checked_on=TODAY)
    plan = plan_finding(finding, {})
    assert plan.page is None


# --- 4. The weekly re-check of stored pages ---

PAGE = "https://maker.example/uk/aircraft-13/"
RANGE = "https://maker.example/uk/laptops/"


def stored(url=PAGE, product="Maker Aircraft 13", checked_on=date(2026, 11, 20), **changes) -> ProductPage:
    return ProductPage(**({"product": product, "category": "general", "product_type": "laptop", "page": url,
                           "shop": "Maker", "sources": [url], "checked_on": checked_on} | changes))


def product_html(name="Aircraft 13 laptop", availability="https://schema.org/InStock", title=None) -> str:
    data = {"@context": "https://schema.org", "@type": "Product", "name": name,
            "offers": {"@type": "Offer", "price": "999.00", "priceCurrency": "GBP", "availability": availability}}
    return (f"<html><head><title>{title or name} | Maker</title>"
            f'<script type="application/ld+json">{json.dumps(data)}</script></head></html>')


class FakeWeb:
    """Answers from a dict of address -> (status, text) or None (no answer); records every address asked."""

    def __init__(self, answers: dict):
        self.answers, self.asked = answers, []

    def __call__(self, url: str, max_bytes: int):
        self.asked.append(url)
        answer = self.answers.get(url, (404, ""))
        return None if answer is None else Response(answer[0], answer[2] if len(answer) > 2 else url, answer[1].encode())

    def sites(self) -> Sites:
        return Sites(get=self, sleep=lambda seconds: None, clock=lambda: 0.0)


def web(**pages) -> FakeWeb:
    return FakeWeb({"https://maker.example/robots.txt": (404, ""), **pages})


def judged(entry, fake, previous=None):
    return maker_pages.recheck_page(entry, fake.sites(), DAY, previous)


def test_a_page_that_answers_and_still_names_the_product_is_kept():
    check = judged(stored(), web(**{PAGE: (200, product_html())}))
    assert check.ok is True and check.checked_on == DAY and check.url == PAGE


def test_a_page_that_is_gone_is_dropped_at_once():
    for status in (404, 410):
        check = judged(stored(), web(**{PAGE: (status, "")}))
        assert check.ok is False and "gone" in check.reason


def test_a_page_that_now_names_another_product_is_dropped():
    check = judged(stored(), web(**{PAGE: (200, product_html(name="Skyline 15 laptop"))}))
    assert check.ok is False and "names" in check.reason


def test_a_page_marked_discontinued_is_dropped():
    check = judged(stored(), web(**{PAGE: (200, product_html(availability="https://schema.org/Discontinued"))}))
    assert check.ok is False and "discontinued" in check.reason


def test_a_page_that_sends_the_visitor_to_the_makers_home_page_is_dropped():
    fake = web(**{PAGE: (200, product_html(), "https://maker.example/")})
    assert judged(stored(), fake).ok is False


def test_a_page_that_is_no_longer_a_product_page_is_dropped():
    fake = web(**{PAGE: (200, "<html><head><title>Aircraft 13 laptop | Maker</title></head></html>")})
    assert judged(stored(), fake).ok is False


def test_a_page_out_of_stock_but_still_named_is_kept():
    # Out of stock is not discontinued: it may be back, and the page still tells the shopper about the product.
    fake = web(**{PAGE: (200, product_html(availability="https://schema.org/OutOfStock"))})
    assert judged(stored(), fake).ok is True


def test_a_site_that_does_not_answer_gets_a_second_chance_a_week_later():
    fake = web(**{PAGE: None})
    first = judged(stored(), fake)
    assert first.ok is True and first.misses == 1 and "answer" in first.reason
    second = judged(stored(), fake, previous=first)
    assert second.ok is False and second.misses == 2


def test_a_server_error_counts_as_not_answering_not_as_gone():
    first = judged(stored(), web(**{PAGE: (500, "")}))
    assert first.ok is True and first.misses == 1


def test_a_site_that_refuses_tools_is_left_alone_and_the_page_kept():
    fake = web(**{PAGE: (403, "")})
    check = judged(stored(), fake)
    assert check.ok is True and "left alone" in check.reason
    assert fake.asked == ["https://maker.example/robots.txt", PAGE]  # asked once, never again as if by a browser


def test_a_page_robots_txt_disallows_is_never_read_and_is_kept():
    fake = web(**{"https://maker.example/robots.txt": (200, "User-agent: *\nDisallow: /uk/\n"),
                  PAGE: (200, product_html(name="Another thing"))})
    check = judged(stored(), fake)
    assert check.ok is True and PAGE not in fake.asked


def test_a_dropped_page_that_answers_again_is_kept_again():
    gone = PageCheck(url=PAGE, checked_on=DAY - timedelta(days=7), ok=False, reason="gone (404)", misses=1)
    check = judged(stored(), web(**{PAGE: (200, product_html())}), previous=gone)
    assert check.ok is True and check.misses == 0


def test_a_page_with_an_also_called_name_is_kept_when_the_page_uses_that_name():
    entry = stored(also_called=["Maker Aircraft Thirteen"])
    fake = web(**{PAGE: (200, product_html(name="Aircraft Thirteen laptop"))})
    assert judged(entry, fake).ok is True


# --- which pages are due, and the run's limits ---

def test_a_page_is_due_when_nothing_read_it_in_the_last_7_days():
    pages = [stored(url="https://a.example/p", checked_on=DAY - timedelta(days=3)),
             stored(url="https://b.example/p", checked_on=DAY - timedelta(days=9)),
             stored(url="https://c.example/p", checked_on=DAY - timedelta(days=30))]
    checks = {"https://c.example/p": PageCheck(url="https://c.example/p", checked_on=DAY - timedelta(days=2), ok=True)}
    due = [p.page for p in maker_pages.due_pages(pages, checks, DAY)]
    assert due == ["https://b.example/p"]  # the oldest first; a re-check counts as a read like the data's own


def test_a_page_shared_by_two_products_is_read_once():
    pages = [stored(), stored(product="Maker Aircraft 13 Pro")]
    assert [p.page for p in maker_pages.due_pages(pages, {}, DAY)] == [PAGE]


def test_a_run_reads_each_site_at_one_request_a_second_and_stops_at_its_minutes():
    pages = [stored(url=f"https://maker.example/uk/p{i}/", product=f"Maker Aircraft {i}") for i in range(5)]
    answers = {f"https://maker.example/uk/p{i}/": (200, product_html(name=f"Aircraft {i} laptop")) for i in range(5)}
    fake, slept, now = web(**answers), [], [0.0]

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds
    made = maker_pages.recheck_pages(pages, {}, DAY, minutes=1, workers=1,
                                     sites_for=lambda host: Sites(get=fake, sleep=sleep, clock=lambda: now[0]),
                                     clock=lambda: now[0])
    assert len(made) == 5 and all(c.ok for c in made.values())
    assert slept and all(s >= 0.99 for s in slept)  # one request a second to the one site

    none_left = maker_pages.recheck_pages(pages, {}, DAY, minutes=0, workers=1,
                                          sites_for=lambda host: Sites(get=fake, sleep=sleep, clock=lambda: now[0]),
                                          clock=lambda: now[0])
    assert none_left == {}  # no minutes, no reads


def test_the_run_never_reads_amazon_or_a_page_that_is_not_a_direct_one():
    pages = [stored(url="https://www.amazon.co.uk/dp/B000", sources=["https://www.amazon.co.uk/dp/B000"])]
    fake = web()
    made = maker_pages.recheck_pages(pages, {}, DAY, minutes=1, workers=1,
                                     sites_for=lambda host: fake.sites(), clock=lambda: 0.0)
    assert made == {} and fake.asked == []


# --- what a dropped page does to the answer ---

def test_a_page_found_dead_is_left_out_of_the_pages_answers_use():
    pages = [stored(), stored(url="https://maker.example/uk/skyline-15/", product="Maker Skyline 15")]
    dead = {PAGE: PageCheck(url=PAGE, checked_on=DAY, ok=False, reason="gone (404)", misses=1)}
    assert [p.page for p in usable_pages(pages, dead)] == ["https://maker.example/uk/skyline-15/"]
    assert usable_pages(pages, {}) is pages  # nothing dropped: the very same list, so its caches stay


def test_a_check_older_than_the_pages_own_reading_does_not_drop_it():
    # E1a's refresh read the page again after the failed check: the newer reading wins.
    dead = {PAGE: PageCheck(url=PAGE, checked_on=DAY - timedelta(days=10), ok=False, reason="gone (404)", misses=1)}
    assert usable_pages([stored(checked_on=DAY)], dead) != []


def test_a_pick_whose_page_is_dead_falls_back_to_its_range_page(tmp_path):
    page = ProductPage(product=FIBROX, category="kitchen", product_type="chef knife",
                       page="https://maker.example/fibrox", shop="Maker", sources=["https://maker.example/fibrox"],
                       checked_on=TODAY - timedelta(days=20))
    dead = {page.page: PageCheck(url=page.page, checked_on=TODAY, ok=False, reason="gone (404)", misses=1)}
    alive = lead(tmp_path / "a", product_pages=[page], brand_lines=[a_line()]).answer.picks[0]
    assert alive.link is not None and alive.link.url == "https://maker.example/fibrox"
    fallen = lead(tmp_path / "b", product_pages=usable_pages([page], dead), brand_lines=[a_line()]).answer.picks[0]
    assert fallen.link is None and fallen.range is not None and fallen.range.url == "https://maker.example/knives"


def test_load_product_pages_applies_the_checks_file_given(tmp_path):
    path = tmp_path / "product_pages.json"
    path.write_text(json.dumps({"pages": [page_entry(), page_entry(product="Maker Skyline 15",
                                                                     page="https://maker.example/uk/skyline-15/",
                                                                     sources=["https://maker.example/uk/skyline-15/"])]}))
    checks = tmp_path / "page_checks.json"
    checks.write_text(json.dumps({"checks": [{"url": "https://maker.example/uk/aircraft-13/", "checked_on": "2026-12-04",
                                              "ok": False, "reason": "gone (404)", "misses": 1}]}))
    assert [p.product for p in load_product_pages(path, checks)] == ["Maker Skyline 15"]
    assert len(load_product_pages(path, tmp_path / "none.json")) == 2  # no checks file: every page stands


def test_the_checks_file_round_trips_and_a_broken_one_is_a_clear_error(tmp_path):
    path = tmp_path / "page_checks.json"
    checks = {PAGE: PageCheck(url=PAGE, checked_on=DAY, ok=True, reason=None, misses=0)}
    path.write_bytes(maker_pages.checks_bytes(checks))
    assert load_page_checks(path) == checks
    path.write_text("not json")
    with pytest.raises(ProductPagesError):
        load_page_checks(path)


def test_the_stored_data_files_keep_their_format():
    # E1a-refresh writes these on another branch: the checks live in a file of their own, never in them.
    data = json.loads(load_prices.__globals__["DEFAULT_PRICES"].read_text(encoding="utf-8"))
    assert set(data) == {"prices"}


# --- the step inside the daily job ---

class FakeBucket:
    def __init__(self, objects=None):
        self.objects, self.puts = dict(objects or {}), []

    def get(self, name, generation=None):
        return self.objects.get(name)

    def put(self, name, data):
        self.objects[name] = data
        self.puts.append(name)
        return True


def test_the_daily_step_reads_the_due_pages_and_saves_the_checks_in_the_bucket(tmp_path):
    fake = web(**{PAGE: (200, product_html(name="Skyline 15 laptop"))})
    bucket = FakeBucket()
    line = maker_pages.recheck_step(bucket, pages=[stored()], today=DAY, minutes=1,
                                    sites_for=lambda host: fake.sites(), local_checks=tmp_path / "none.json")
    saved = json.loads(bucket.objects[maker_pages.CHECKS_NAME])
    assert saved["checks"][0]["url"] == PAGE and saved["checks"][0]["ok"] is False
    assert "1 page" in line and "1 dropped" in line


def test_the_daily_step_writes_the_checks_even_when_nothing_is_due_so_the_bucket_keeps_them(tmp_path):
    fresh = {PAGE: PageCheck(url=PAGE, checked_on=DAY, ok=True)}
    bucket = FakeBucket({maker_pages.CHECKS_NAME: maker_pages.checks_bytes(fresh)})
    fake = web()
    maker_pages.recheck_step(bucket, pages=[stored()], today=DAY, minutes=1, sites_for=lambda host: fake.sites(),
                             local_checks=tmp_path / "none.json")
    assert fake.asked == [] and maker_pages.CHECKS_NAME in bucket.puts  # the bucket deletes objects after 2 days


def test_the_daily_step_starts_from_the_checks_baked_into_the_image_when_the_bucket_has_none(tmp_path):
    local = tmp_path / "page_checks.json"
    local.write_bytes(maker_pages.checks_bytes({PAGE: PageCheck(url=PAGE, checked_on=DAY, ok=True)}))
    bucket, fake = FakeBucket(), web()
    maker_pages.recheck_step(bucket, pages=[stored()], today=DAY, minutes=1, sites_for=lambda host: fake.sites(),
                             local_checks=local)
    assert fake.asked == []  # read today already: not due


def test_the_job_runs_the_step_only_when_switched_on_and_never_in_a_dry_run(monkeypatch, tmp_path):
    ran = []
    monkeypatch.setattr(precheck.maker_pages, "recheck_step", lambda bucket, **kw: ran.append(bucket) or "ok")
    bucket = FakeBucket()
    monkeypatch.delenv("CREDIBLE_RECS_PAGE_RECHECK", raising=False)
    precheck.page_recheck(bucket, dry_run=False)
    assert ran == []  # off unless the deploy switches it on
    monkeypatch.setenv("CREDIBLE_RECS_PAGE_RECHECK", "on")
    precheck.page_recheck(bucket, dry_run=True)
    precheck.page_recheck(None, dry_run=False)
    assert ran == []
    precheck.page_recheck(bucket, dry_run=False)
    assert ran == [bucket]


def test_a_failing_step_never_stops_the_daily_job(monkeypatch, capsys):
    def broken(bucket, **kw):
        raise RuntimeError("the maker's site fell over")
    monkeypatch.setattr(precheck.maker_pages, "recheck_step", broken)
    monkeypatch.setenv("CREDIBLE_RECS_PAGE_RECHECK", "on")
    precheck.page_recheck(FakeBucket(), dry_run=False)  # no exception
    assert "page re-check" in capsys.readouterr().err


def test_the_plan_job_calls_the_step_before_it_works_the_plan_out(monkeypatch):
    order = []
    monkeypatch.setattr(precheck, "requests_to_check", lambda: ["electric kettle"])
    monkeypatch.setattr(precheck.on_demand, "precheck_types", lambda environ, library_dir: [])
    monkeypatch.setattr(precheck.pipeline, "cached_profiles", lambda: None)
    monkeypatch.setattr(precheck, "bright_data_from_env", lambda *args: None)
    monkeypatch.setattr(precheck, "checker_from_env", lambda **kw: type("C", (), {"bucket": FakeBucket()})())
    monkeypatch.setattr(precheck, "page_recheck", lambda bucket, dry_run: order.append("pages"))
    monkeypatch.setattr(precheck, "plan_run", lambda *a, **kw: order.append("plan") or 0)
    assert precheck.main(["--plan"]) == 0
    assert order == ["pages", "plan"]
