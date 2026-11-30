"""The end-state scorecard (eval/end_state.py, 30 Nov 2026): fake answers with made-up products and made-up text go in,
and every count must come out right. Nothing here runs the pipeline, reads a library or reaches the network."""

import importlib.util
import json
import subprocess
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCORECARD = ROOT / "eval" / "end_state.py"
REQUESTS = ROOT / "eval" / "end_state" / "requests.jsonl"
EVERYDAY_REQUESTS = ROOT / "eval" / "everyday" / "requests.jsonl"
AS_OF = date(2026, 12, 1)


@pytest.fixture(scope="module")
def card():
    spec = importlib.util.spec_from_file_location("end_state_eval", SCORECARD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def quote(writer_line=None, text="Made-up words about a made-up thing."):
    q = {"text": text, "comment_id": "c1", "url": "https://example.test/c1", "badges": []}
    if writer_line is not None:
        q["writer_line"] = writer_line
    return q


def pick(name="Zorblax Feeder 3000", rank=1, **more):
    """A fake pick in the shape answer_json gives: one direct, fresh, own-price product, no model fields."""
    base = {
        "rank": rank, "product_key": name.lower().replace(" ", "-"), "name": name, "reason": "Backed by 4 voices.",
        "quotes": [quote(), quote()], "downsides": [], "summary": None, "model": None, "line": None,
        "price": {"text": "£50 at Shop", "amount": 50.0, "currency": "GBP", "shop": "Shop", "checked_on": "2026-11-20",
                  "url": "https://shop.example/p/zorblax-3000", "from_price": False},
        "availability": {"text": "", "available": None, "url": None},
        "range": None, "link": None, "image": None,
    }
    return base | more


def answer(*picks):
    return {"query": {"status": "ok"}, "answer": {"picks": list(picks)}}


def scored(card, one, is_line=False):
    return card.score_pick(one, AS_OF, is_line=is_line)


# --- links ---

def test_a_direct_product_page_counts_as_direct(card):
    row = scored(card, pick(price={**pick()["price"], "url": None}, link={"url": "https://maker.example/zorblax-3000"}))
    assert row["link"] == "product_page" and row["link_refused"] == 0


def test_a_search_page_link_does_not_count_as_direct(card):
    one = pick(link={"url": "https://shop.example/search?q=feeder"}, price={**pick()["price"], "url": None})
    row = scored(card, one)
    assert row["link"] == "none" and row["link_refused"] == 1
    one = pick(link={"url": "https://shop.example/sitesearch/zorblax"}, price={**pick()["price"], "url": None})
    assert scored(card, one)["link"] == "none"


def test_an_affiliate_tagged_link_does_not_count_as_direct(card):
    for url in ("https://shop.example/p/zorblax?tag=somebody-21", "https://shop.example/p/zorblax?aff_id=7",
                "https://go.example/affiliate/zorblax", "https://shop.example/p/zorblax?x=1&AFFID=3"):
        one = pick(link={"url": url}, price={**pick()["price"], "url": None})
        row = scored(card, one)
        assert row["link"] == "none" and row["link_refused"] == 1, url


def test_an_http_or_reddit_link_does_not_count_as_direct(card):
    for url in ("http://shop.example/p/zorblax", "https://www.reddit.com/r/x/comments/abc", "not a link"):
        row = scored(card, pick(link={"url": url}, price={**pick()["price"], "url": None}))
        assert row["link"] == "none", url


def test_the_prices_own_page_counts_as_a_direct_product_page(card):
    assert scored(card, pick())["link"] == "product_page"


def test_a_range_page_is_counted_apart_from_a_product_page(card):
    one = pick(range={"text": "Browse", "url": "https://maker.example/range/feeders"},
               price={**pick()["price"], "url": None, "from_price": True})
    assert scored(card, one, is_line=True)["link"] == "range_page"


def test_a_shop_link_on_a_from_price_is_counted_apart(card):
    one = pick(price={**pick()["price"], "from_price": True, "url": "https://shop.example/c/feeders"})
    assert scored(card, one, is_line=True)["link"] == "shop_page"


def test_a_product_page_beats_a_range_page_and_a_refused_one_is_counted(card):
    one = pick(link={"url": "https://maker.example/zorblax-3000?tag=x-21"},
               range={"text": "Browse", "url": "https://maker.example/range/feeders"})
    row = scored(card, one)
    assert row["link"] == "product_page"  # the price's own page is still direct
    assert row["link_refused"] == 1


# --- prices ---

def price(days_old, **more):
    from datetime import timedelta
    return {**pick()["price"], "checked_on": (AS_OF - timedelta(days=days_old)).isoformat(), **more}


def test_a_price_45_days_old_is_fresh_and_46_is_stale(card):
    assert scored(card, pick(price=price(45)))["price"] == "own_fresh"
    assert scored(card, pick(price=price(46)))["price"] == "own_stale"
    assert scored(card, pick(price=price(0)))["price"] == "own_fresh"


def test_a_from_price_is_counted_as_a_line_price(card):
    assert scored(card, pick(price=price(10, from_price=True)), is_line=True)["price"] == "from_fresh"
    assert scored(card, pick(price=price(60, from_price=True)), is_line=True)["price"] == "from_stale"


def test_no_amount_or_no_date_is_no_price(card):
    assert scored(card, pick(price=price(5, amount=None)))["price"] == "none"
    assert scored(card, pick(price=price(5, checked_on=None)))["price"] == "none"
    assert scored(card, pick(price={"text": "Price not checked yet", "amount": None}))["price"] == "none"
    assert scored(card, pick(price=price(5, checked_on="yesterday")))["price"] == "none"


def test_a_price_checked_after_the_date_judged_is_fresh(card):
    assert scored(card, pick(price=price(-3)))["price"] == "own_fresh"


def test_the_date_judged_is_an_argument_and_defaults_to_today_in_utc(card):
    from datetime import UTC, datetime
    assert card.parse_as_of(None) == datetime.now(UTC).date()
    assert card.parse_as_of("2026-12-01") == AS_OF
    row = card.score_pick(pick(price=price(45)), date(2027, 1, 1))
    assert row["price"] == "own_stale"  # 45 days before 1 Dec is 78 days before 1 Jan


# --- model, description, why, writer line, picture ---

def test_a_specific_product_names_a_model_and_an_unnamed_line_does_not(card):
    assert scored(card, pick())["model"] == "model"
    assert scored(card, pick(), is_line=True)["model"] == "neither"
    assert scored(card, pick(model="Zorblax 3000 Mini"), is_line=True)["model"] == "model"
    assert scored(card, pick(line="Zorblax feeder line"), is_line=True)["model"] == "model"


def test_an_honest_any_model_note_counts_for_a_line(card):
    one = pick(any_model_note="Any current Zorblax feeder. Backers name the 3000 (5) and the 2000 (3).")
    assert scored(card, one, is_line=True)["model"] == "any_model"
    assert scored(card, pick(any_model_note=""), is_line=True)["model"] == "neither"


def test_in_short_alone_is_not_a_description(card):
    one = pick(summary={"text": "In short, owners like it.", "sources": []})
    row = scored(card, one)
    assert row["in_short"] is True and row["description"] is False


def test_a_description_counts_as_a_description(card):
    row = scored(card, pick(description={"text": "A timed feeder for dry food.", "source": "https://maker.example",
                                        "checked_on": "2026-11-20"}))
    assert row["description"] is True and row["in_short"] is False
    assert scored(card, pick(description="A timed feeder for dry food."))["description"] is True
    assert scored(card, pick(description={"text": "  "}))["description"] is False


def test_the_reason_that_exists_today_is_not_a_why(card):
    assert scored(card, pick())["why"] is False


def test_a_why_must_compare_with_the_next_pick_unless_it_is_the_last(card):
    assert scored(card, pick(why={"text": "More owners than the next (9 against 4).", "versus": "other-feeder"}))["why"]
    assert not scored(card, pick(why={"text": "Backed by many.", "versus": None}))["why"]
    assert not scored(card, pick(why={"text": "", "versus": "other-feeder"}))["why"]
    assert card.score_answer(answer(
        pick("Alpha One", 1, why={"text": "Ahead of Beta Two.", "versus": "beta-two"}),
        pick("Beta Two", 2, why={"text": "Cheaper than Gamma.", "versus": "gamma-three"}),
        pick("Gamma Three", 3, why={"text": "Cheapest here.", "versus": None})), "3_picks", AS_OF
    )["picks"][2]["why"] is True


def test_a_writer_line_is_needed_on_every_quote_shown(card):
    none = scored(card, pick())
    assert none["writer_line"] is False and none["quotes"] == 2 and none["quotes_with_writer_line"] == 0
    some = scored(card, pick(quotes=[quote("2 years with it"), quote()]))
    assert some["writer_line"] is False and some["quotes_with_writer_line"] == 1
    every = scored(card, pick(quotes=[quote("2 years with it"), quote("On Reddit, standing unknown")],
                              downsides=[quote("1 year with it")]))
    assert every["writer_line"] is True and every["quotes"] == 3 and every["quotes_with_writer_line"] == 3
    assert scored(card, pick(quotes=[], downsides=[]))["writer_line"] is False  # no quotes, nothing to show a line on


def test_a_picture_needs_a_linkable_image_address(card):
    assert scored(card, pick(image={"url": "https://maker.example/z.jpg", "alt": "x", "page": "https://m.example"}))["picture"]
    assert not scored(card, pick())["picture"]
    assert not scored(card, pick(image={"url": "http://maker.example/z.jpg"}))["picture"]
    assert not scored(card, pick(image={"url": "https://i.redd.it/z.jpg"}))["picture"]


# --- outcomes ---

def test_a_reading_notice_and_a_question_are_classified(card):
    assert card.outcome("not_read_yet") == "reading"
    assert card.outcome("question") == "question"
    assert card.outcome("3_picks") == "3 picks"
    assert card.outcome("1_2_picks") == "1 or 2 picks"
    assert card.outcome("no_picks") == "no picks"
    assert card.outcome("polite_no") == "no picks"
    assert card.outcome("error") == "error"


def test_an_answer_row_holds_the_outcome_and_scores_only_the_top_three(card):
    four = [pick(f"Made Up {n}", n) for n in range(1, 5)]
    row = card.score_answer(answer(*four), "3_picks", AS_OF)
    assert row["outcome"] == "3 picks" and len(row["picks"]) == 3
    row = card.score_answer({"query": {"status": "clarify"}, "answer": None}, "question", AS_OF)
    assert row["outcome"] == "question" and row["picks"] == []


def test_line_keys_mark_line_picks(card):
    row = card.score_answer(answer(pick("Zorblax line", 1), pick("Other Thing", 2)), "1_2_picks", AS_OF,
                            line_keys={"zorblax-line"})
    assert [p["is_line"] for p in row["picks"]] == [True, False]
    assert row["picks"][0]["model"] == "neither" and row["picks"][1]["model"] == "model"


# --- totals ---

def test_the_totals_count_every_field_exactly(card):
    good = pick("Alpha One", 1, description="A timed feeder.", why={"text": "Ahead.", "versus": "beta-two"},
                quotes=[quote("2 years with it")], image={"url": "https://m.example/a.jpg"},
                summary={"text": "In short, fine.", "sources": []})
    stale_line = pick("Beta Two", 2, price=price(46, from_price=True, url="https://shop.example/c/x"),
                      range={"text": "Browse", "url": "https://m.example/range"})
    bare = pick("Gamma Three", 3, price={"text": "Price not checked yet", "amount": None},
                link={"url": "https://shop.example/search?q=gamma"})
    rows = [
        card.score_answer(answer(good, stale_line, bare), "3_picks", AS_OF, line_keys={"beta-two"}),
        card.score_answer({"query": {"status": "clarify"}, "answer": None}, "question", AS_OF),
        card.score_answer(answer(pick("Delta Four", 1)), "1_2_picks", AS_OF),
        card.score_answer({"query": {"status": "ok"}, "answer": None}, "not_read_yet", AS_OF),
    ]
    total = card.summarise(rows)
    assert total["requests"] == 4
    assert total["outcomes"] == {"3 picks": 1, "1 or 2 picks": 1, "reading": 1, "question": 1, "no picks": 0, "error": 0}
    assert total["picks"] == 4
    assert total["fields"]["model"] == {"model": 3, "any_model": 0, "neither": 1}  # Beta Two is a line with no model
    assert total["line_picks"] == 1
    assert total["fields"]["description"] == 1
    assert total["fields"]["in_short"] == 1
    assert total["fields"]["why"] == 1
    assert total["fields"]["writer_line"] == 1  # only Alpha One has a writer line on every quote
    assert total["quotes"] == {"shown": 1 + 2 + 2 + 2, "with_writer_line": 1}
    assert total["fields"]["link"] == {"product_page": 2, "range_page": 1, "shop_page": 0, "none": 1}
    assert total["link_refused"] == 1
    assert total["fields"]["price"] == {"own_fresh": 2, "own_stale": 0, "from_fresh": 0, "from_stale": 1, "none": 1}
    assert total["fields"]["picture"] == 1


def test_the_report_has_one_compact_table_and_no_comment_words(card):
    secret = "ZZZ made-up comment words ZZZ"
    one = pick("Alpha One", 1, quotes=[quote(text=secret)], downsides=[quote(text=secret)],
               summary={"text": secret, "sources": [quote(text=secret)]}, reason=secret)
    rows = [dict(card.score_answer(answer(one), "1_2_picks", AS_OF), request="made up request", source="noemi"),
            dict(card.score_answer(answer(pick("Beta Two", 1)), "3_picks", AS_OF), request="another one", source="claude")]
    text = card.report(rows, AS_OF)
    assert secret not in text and secret not in json.dumps(rows)
    for heading in ("all requests", "her 15", "claude's"):
        assert heading in text.lower()
    assert "3 picks" in text and "reading" in text and "question" in text


def test_the_sets_are_split_by_source(card):
    rows = [dict(card.score_answer(answer(pick()), "1_2_picks", AS_OF), request="a", source="noemi"),
            dict(card.score_answer(answer(pick()), "1_2_picks", AS_OF), request="b", source="claude"),
            dict(card.score_answer(answer(pick()), "1_2_picks", AS_OF), request="c", source="claude")]
    split = card.split_by_source(rows)
    assert [len(split[k]) for k in ("all", "noemi", "claude")] == [3, 1, 2]


# --- the runner, with a fake engine ---

def test_the_runner_scores_each_request_and_survives_an_error(card):
    def fake(request):
        if request == "boom":
            raise RuntimeError("made-up failure")
        return "3_picks", answer(pick(), pick("Other Thing", 2), pick("Third Thing", 3)), set()

    rows = card.score_requests([{"request": "ok", "source": "noemi"}, {"request": "boom", "source": "claude"}],
                               fake, AS_OF)
    assert [r["outcome"] for r in rows] == ["3 picks", "error"]
    assert rows[0]["request"] == "ok" and rows[0]["source"] == "noemi" and rows[1]["source"] == "claude"


# --- the requests file and where results go ---

def test_the_requests_file_holds_her_15_verbatim_and_about_45_of_claudes():
    rows = [json.loads(line) for line in REQUESTS.read_text(encoding="utf-8").splitlines() if line.strip()]
    hers = [r["request"] for r in rows if r["source"] == "noemi"]
    mine = [r["request"] for r in rows if r["source"] == "claude"]
    assert len(hers) == 15 and 40 <= len(mine) <= 50 and len(rows) == len(hers) + len(mine)
    assert hers[0] == "automatic cat feeder" and hers[-1] == "quiet dehumidifier for a bedroom"
    assert "glass straws" in hers and "waterproof coat for a whippet" in hers
    assert len({r.lower() for r in hers + mine}) == len(hers) + len(mine)


def test_claudes_requests_are_not_the_everyday_ones():
    everyday = {json.loads(line)["request"].lower() for line in EVERYDAY_REQUESTS.read_text(encoding="utf-8").splitlines()
                if line.strip()}
    rows = [json.loads(line) for line in REQUESTS.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert not [r["request"] for r in rows if r["source"] == "claude" and r["request"].lower() in everyday]


def test_the_default_results_path_is_ignored_by_git(card):
    done = subprocess.run(["git", "check-ignore", "-q", str(card.DEFAULT_OUT)], cwd=ROOT)
    assert done.returncode == 0, f"{card.DEFAULT_OUT} is not git-ignored"


def test_the_future_field_names_are_documented_in_one_place(card):
    assert set(card.FUTURE_FIELDS) == {"description", "why", "writer_line", "any_model_note"}
    assert card.FUTURE_FIELDS["writer_line"].startswith("quote")
