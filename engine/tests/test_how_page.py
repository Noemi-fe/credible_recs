"""The how-we-score page (/how): how an answer is made and scored, in plain words, and the latest evaluation results.

The results come from a made-up eval/metrics.json written to tmp_path (a small, realistic example), so no test reads
the real one or data/.
"""

import json
import re
from pathlib import Path

import pytest

from engine import answer, config, credibility, how_page, metrics, web

EXAMPLE = {
    "measured_on": "2026-10-10",
    "metrics": {
        "quote_verification": {"value": 1.0, "target": 1.0, "count": 87, "out_of": 87, "threads": None},
        "extraction_precision": {"value": 45 / 47, "target": 0.9, "count": 45, "out_of": 47, "threads": 3},
        "extraction_recall": {"value": 1.0, "target": 0.8, "count": 45, "out_of": 45, "threads": 3},
        "voice_agreement": {"value": 0.75, "target": 0.8, "count": 9, "out_of": 12, "threads": 2},  # misses its target
        "evidence_agreement": {"value": 20 / 22, "target": 0.8, "count": 20, "out_of": 22, "threads": 2},
        "blind_test_vs_vetted": {"value": None, "target": 0.6, "count": None, "out_of": None, "threads": None},
        "blind_test_vs_chatgpt": {"value": None, "target": 0.6, "count": None, "out_of": None, "threads": None},
        "cost_per_question_usd": {"value": 0.0, "target": 0.05, "count": None, "out_of": None, "threads": None},
        "ai_quotes_found": {"value": 1.0, "target": None, "count": 2838, "out_of": 2838, "threads": None},
        "request_outcome": {"value": 1.0, "target": None, "count": 30, "out_of": 30, "threads": None},
        "request_product": {"value": 1.0, "target": None, "count": 22, "out_of": 22, "threads": None},
        "request_details": {"value": 21 / 22, "target": None, "count": 21, "out_of": 22, "threads": None},
        "threads_fit": {"value": 19 / 24, "target": None, "count": 19, "out_of": 24, "threads": None},
        "threads_useful": {"value": 23 / 24, "target": None, "count": 23, "out_of": 24, "threads": None},
        "thread_order": {"value": 75 / 79, "target": None, "count": 75, "out_of": 79, "threads": None},
        "name_matching": {"value": 72 / 75, "target": 0.9, "count": 72, "out_of": 75, "threads": None},
    },
    "end_to_end": {"questions": 10, "with_all_picks": 1, "with_a_pick": 8, "picks_wanted": 3, "quotes_shown": 87,
                   "unverified_quotes_shown": 0, "threads_waiting_live_check": 0},
}


def write(tmp_path: Path, data=EXAMPLE) -> Path:
    path = tmp_path / "metrics.json"
    path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")
    return path


def get_how(tmp_path: Path, monkeypatch, data=EXAMPLE) -> str:
    """GET /how, the way the server answers it, with the metrics file at tmp_path."""
    if data is not None:
        write(tmp_path, data)
    monkeypatch.setattr(web, "METRICS_FILE", tmp_path / "metrics.json")
    status, content_type, body = web.handle_request("/how", tmp_path / "no library")
    assert status == 200 and content_type.startswith("text/html")
    return body.decode("utf-8")


def card(html: str, key: str) -> str:
    """The text of one metric's card."""
    found = re.search(rf'<li class="metric" id="metric-{key}">(.*?)</li>', html, re.DOTALL)
    assert found, f"no card for {key}"
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", found.group(1)))


def text_of(html: str) -> str:
    """The page's visible words, tags and styles removed, spaces collapsed."""
    html = re.sub(r"<style>.*?</style>", " ", html, flags=re.DOTALL)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).replace("&#x27;", "'").replace("&quot;", '"')


# --- The latest evaluation results ---

def test_the_page_is_served_at_how(tmp_path, monkeypatch):
    html = get_how(tmp_path, monkeypatch)
    assert "<title>How we score</title>" in html


def test_the_page_shows_each_metric_from_the_metrics_file(tmp_path, monkeypatch):
    html = get_how(tmp_path, monkeypatch)
    assert "45 out of 47 (96%)" in card(html, "extraction_precision")
    assert "45 out of 45 (100%)" in card(html, "extraction_recall")
    assert "87 out of 87 (100%)" in card(html, "quote_verification")
    assert "9 out of 12 (75%)" in card(html, "voice_agreement")
    assert "20 out of 22 (91%)" in card(html, "evidence_agreement")
    assert "$0.00" in card(html, "cost_per_question_usd")
    assert "2,838 out of 2,838 (100%)" in card(html, "ai_quotes_found")
    assert "72 out of 75 (96%)" in card(html, "name_matching")
    assert "75 out of 79 (95%)" in card(html, "thread_order")
    for key in metrics.METRIC_KEYS:
        if key not in metrics.BLIND_TEST_KEYS.values():
            card(html, key)  # every metric but the blind test's has its card


def test_the_blind_test_is_not_on_the_page(tmp_path, monkeypatch):
    # Noemi, 2 Nov 2026: the page no longer shows the two blind-test results (preferred over Vetted, over ChatGPT),
    # even when the metrics file holds them, and its test questions aren't called the blind test's.
    data = json.loads(json.dumps(EXAMPLE))
    for key in metrics.BLIND_TEST_KEYS.values():
        data["metrics"][key].update(value=0.25, count=5, out_of=20)
    html = get_how(tmp_path, monkeypatch, data)
    for key in metrics.BLIND_TEST_KEYS.values():
        assert f'id="metric-{key}"' not in html
    words = text_of(html)
    for rival_or_test in ("Vetted", "ChatGPT", "blind test", "Preferred over"):
        assert rival_or_test not in words
    assert "Of our 10 test questions, 1 got a full answer" in words


def test_each_card_names_its_target(tmp_path, monkeypatch):
    html = get_how(tmp_path, monkeypatch)
    assert "Target: at least 90%" in card(html, "extraction_precision")
    assert "Target: at least 80%" in card(html, "extraction_recall")
    assert "Target: 100%" in card(html, "quote_verification")
    assert "Target: under $0.05" in card(html, "cost_per_question_usd")
    assert "No target" in card(html, "thread_order")


def test_the_page_says_when_the_numbers_were_last_measured(tmp_path, monkeypatch):
    assert "Last measured on 10 Oct 2026" in text_of(get_how(tmp_path, monkeypatch))


def test_a_value_below_its_target_is_marked_as_missing_it(tmp_path, monkeypatch):
    html = get_how(tmp_path, monkeypatch)
    assert "Misses the target" in card(html, "voice_agreement")  # 75%, target 80%
    assert "Meets the target" not in card(html, "voice_agreement")
    assert "Meets the target" in card(html, "extraction_precision")  # 96%, target 90%
    assert "Meets the target" in card(html, "cost_per_question_usd")  # $0, under $0.05


def test_a_count_short_of_its_total_never_rounds_to_100_percent_nor_one_above_none_to_0(tmp_path, monkeypatch):
    # 2 Nov 2026: 62,969 of 63,023 quotes found read "(100%)", hiding 54 that weren't. A share rounds toward the middle
    # near either end, to one decimal: down below 100%, up above 0%.
    for count, out_of, shown in ((62_969, 63_023, "(99.9%)"), (86_027, 86_372, "(99.6%)"), (9_999, 10_000, "(99.9%)"),
                                 (1, 1_000, "(0.1%)"), (3, 1_000, "(0.3%)"), (1, 10_000, "(0.1%)"), (2_838, 2_838, "(100%)"),
                                 (0, 30, "(0%)"), (45, 47, "(96%)")):
        data = json.loads(json.dumps(EXAMPLE))
        data["metrics"]["ai_quotes_found"].update(value=count / out_of, count=count, out_of=out_of)
        assert f"{count:,} out of {out_of:,} {shown}" in card(get_how(tmp_path, monkeypatch, data), "ai_quotes_found")


def test_a_value_exactly_on_its_target_meets_it_and_a_cost_on_its_limit_misses_it(tmp_path, monkeypatch):
    data = json.loads(json.dumps(EXAMPLE))
    data["metrics"]["extraction_precision"].update(value=0.9, count=45, out_of=50)
    data["metrics"]["cost_per_question_usd"]["value"] = 0.05  # the target is "under $0.05"
    html = get_how(tmp_path, monkeypatch, data)
    assert "Meets the target" in card(html, "extraction_precision")
    assert "Misses the target" in card(html, "cost_per_question_usd")


def test_a_metric_not_measured_yet_says_so(tmp_path, monkeypatch):
    data = json.loads(json.dumps(EXAMPLE))
    data["metrics"]["extraction_recall"].update(value=None, count=None, out_of=None)
    found = card(get_how(tmp_path, monkeypatch, data), "extraction_recall")
    assert "Not measured yet" in found
    assert "Meets the target" not in found and "Misses the target" not in found


def test_a_metric_missing_from_the_file_is_not_measured_yet(tmp_path, monkeypatch):
    data = json.loads(json.dumps(EXAMPLE))
    del data["metrics"]["name_matching"]
    assert "Not measured yet" in card(get_how(tmp_path, monkeypatch, data), "name_matching")


def test_the_page_shows_the_end_to_end_counts(tmp_path, monkeypatch):
    words = text_of(get_how(tmp_path, monkeypatch))
    assert "Of our 10 test questions" in words
    assert "1 got a full answer with 3 picks" in words
    assert "8 got at least one pick" in words
    assert "0 quotes failed the word-for-word check" in words


def test_threads_waiting_for_their_check_are_mentioned_only_when_there_are_some(tmp_path, monkeypatch):
    assert "waiting" not in text_of(get_how(tmp_path, monkeypatch))
    data = json.loads(json.dumps(EXAMPLE))
    data["end_to_end"]["threads_waiting_live_check"] = 4
    # Changed on purpose 30 Nov 2026 (the review of the 80/20 round): there is no regular re-check any more (no kept
    # comment is read again on a schedule), so the line says what the offline answers check, from config.
    assert (f"4 saved threads hadn’t been checked on Reddit in the last {config.LIVE_CHECK_SHOWN_DAYS} days, so these "
            "test answers couldn’t use them.") in text_of(get_how(tmp_path, monkeypatch, data))


def test_the_sample_each_score_was_measured_on_is_said(tmp_path, monkeypatch):
    html = get_how(tmp_path, monkeypatch)
    assert "3 threads we labelled by hand" in card(html, "extraction_precision")
    assert "2 threads we labelled by hand" in card(html, "voice_agreement")


def test_a_missing_metrics_file_gives_a_clear_message_and_status_200(tmp_path, monkeypatch):
    html = get_how(tmp_path, monkeypatch, data=None)
    words = text_of(html)
    assert "No test results to show yet" in words and "eval/metrics.json" in words
    assert "How a product becomes a pick" in words  # the rest of the page is still there
    assert 'class="metric"' not in html


@pytest.mark.parametrize("broken", [
    "{not json",
    json.dumps({"measured_on": "<script>alert(1)</script>", "metrics": {}}),
    json.dumps({"measured_on": "2026-10-10", "metrics": {"extraction_precision": {"value": "<b>high</b>"}}}),
])
def test_a_broken_metrics_file_gives_a_clear_message_and_shows_nothing_from_it(tmp_path, monkeypatch, broken):
    html = get_how(tmp_path, monkeypatch, data=broken)
    assert "couldn't be read" in text_of(html)
    assert "<script>alert" not in html and "<b>high" not in html


def test_new_results_show_without_restarting_the_server(tmp_path, monkeypatch):
    # The brief's edge case: metrics change after a release. The page reads the file each time it is opened.
    assert "45 out of 47" in card(get_how(tmp_path, monkeypatch), "extraction_precision")
    data = json.loads(json.dumps(EXAMPLE))
    data["measured_on"] = "2026-10-17"
    data["metrics"]["extraction_precision"].update(value=0.5, count=24, out_of=48)
    html = get_how(tmp_path, monkeypatch, data)
    assert "24 out of 48 (50%)" in card(html, "extraction_precision")
    assert "Misses the target" in card(html, "extraction_precision")
    assert "Last measured on 17 Oct 2026" in text_of(html)


def test_numbers_on_the_page_match_the_runs_md_cells_for_the_same_run(tmp_path, monkeypatch):
    # The brief's test: "Numbers on the page match eval/RUNS.md". eval/run_eval.py prints the RUNS.md cells from the
    # very numbers it writes to eval/metrics.json; every one of them is on the page.
    html = get_how(tmp_path, monkeypatch)
    page_words = text_of(html).replace(",", "")
    cells = metrics.runs_cells(EXAMPLE)
    fractions = re.findall(r"(\d+)/(\d+)", cells)
    assert len(fractions) >= 12
    for count, out_of in fractions:
        assert f"{count} out of {out_of}" in page_words, f"{count}/{out_of}"
    assert cells.endswith("$0.00") and "$0.00" in page_words


# --- How an answer is made: the explanation, with every number from the code ---

SECTIONS = ["Where the threads come from", "How products and opinions are found", "Who counts as a credible voice",
            "How strong the evidence is", "How a product becomes a pick", "What gets left out", "How well it works"]


def test_the_explanation_comes_in_order(tmp_path, monkeypatch):
    headings = re.findall(r"<h2[^>]*>(.*?)</h2>", get_how(tmp_path, monkeypatch))
    assert [h for h in headings if h in SECTIONS] == SECTIONS


def config_value(name: str):
    """config.NAME, or config.NAME[key] for "NAME.key"."""
    attribute, _, key = name.partition(".")
    value = getattr(config, attribute)
    return value[key] if key else value


def test_the_decided_values_on_the_page_equal_configs(tmp_path, monkeypatch):
    html = get_how(tmp_path, monkeypatch)
    shown = dict(re.findall(r'<span class="config" data-config="([^"]+)">([^<]*)</span>', html))
    for name, text in shown.items():
        value = config_value(name.replace("&#x27;", "'"))
        if text.endswith("%"):
            assert text == f"{value:.0%}", name
        elif isinstance(value, (int, float)):
            assert text == f"{value:,g}", name
        else:
            assert text == str(value), name
    # The values the brief and Noemi decided are all there.
    for name in ("MIN_CREDIBLE_MENTIONS", "MIN_THREADS", "PICKS_SHOWN", "VOICE_VALUE.high", "VOICE_VALUE.medium",
                 "VOICE_VALUE.low", "EVIDENCE_VALUE.long-term use", "EVIDENCE_VALUE.short-term use",
                 "EVIDENCE_VALUE.no first-hand use", "EVIDENCE_HONESTY_BONUS", "VOICE_HIGH_MIN_GOOD_SIGNS",
                 "VOICE_LOW_MIN_RED_FLAGS", "PAID_PROMOTION_RED_FLAGS", "SKIP_MIN_CREDIBLE_WARNINGS",
                 "DISAGREEMENT_MIN_CREDIBLE_WARNINGS", "KIND_LEAD_RATIO", "KIND_BONUS",
                 # Changed on purpose 1 Dec 2026 (Noemi): the offline-tests line, the only place LIVE_CHECK_SHOWN_DAYS
                 # was shown as a value, is off the page; the test results' waiting line still gives its days.
                 # Changed on purpose 16 Oct 2026 (the website review): each kept comment is read again within
                 # LIBRARY_VERIFY_DAYS (was: whole threads every LIBRARY_REFRESH_DAYS), and a shown quote's check is
                 # from the last CACHE_MAX_AGE_HOURS. Changed again 30 Nov 2026 (Noemi's decision 1, the 80/20 round):
                 # no kept comment is read again on a schedule or goes for age, so LIBRARY_VERIFY_DAYS is off the page.
                 # Changed on purpose 5 Dec 2026 (Noemi's rule of 2 Dec 2026, no re-checks; her yes, "how page ok"):
                 # no quote is read again on Reddit, so CACHE_MAX_AGE_HOURS is off the page.
                 "QUOTE_MAX_WORDS", "EXTRACT_MAX_COMMENTS", "NEW_ACCOUNT_DAYS",
                 "ESTABLISHED_ACCOUNT_YEARS", "VOICE_RECENT_YEARS", "PRICE_MAX_AGE_DAYS", "MIN_QUOTES_PER_PICK",
                 "QUOTES_PER_PICK"):
        assert name in shown, name


def test_a_changed_config_value_changes_the_page(tmp_path, monkeypatch):
    # Nothing is typed into the page: change a decided value and the page follows.
    monkeypatch.setattr(config, "MIN_CREDIBLE_MENTIONS", 7)
    monkeypatch.setattr(config, "VOICE_VALUE", {"high": 1.0, "medium": 0.6, "low": 0.2})
    monkeypatch.setattr(config, "SUBREDDITS", {"skincare": ("MadeUpSkincare",), "kitchen": ("MadeUpKitchen",)})
    words = text_of(get_how(tmp_path, monkeypatch))
    assert "at least 7 credible recommendations" in words
    assert "a high voice counts 5 times as much as a low one" in words
    assert "r/MadeUpSkincare" in words and "r/MadeUpKitchen" in words and "r/AsianBeauty" not in words


def test_the_template_types_no_numbers():
    # Every number on the page comes from engine/config.py or eval/metrics.json, so the page can't drift from the code.
    template = how_page.TEMPLATE.read_text(encoding="utf-8")
    words = re.sub(r"<style>.*?</style>", " ", template, flags=re.DOTALL)
    words = re.sub(r"\{\{[^{}]*\}\}", " ", words)  # the slots the code fills
    words = re.sub(r"<[^>]+>", " ", words)
    assert not re.findall(r"\d", words), re.findall(r".{20}\d.{20}", words)
    for wording in (how_page.GOOD_SIGNS, how_page.RED_FLAGS, how_page.HONESTY_SIGNS, how_page.METRIC_WORDING):
        for text in wording.values():
            assert not re.findall(r"\d", re.sub(r"\{\{[^{}]*\}\}", " ", str(text))), text


def test_the_lists_of_signs_follow_the_code():
    # Every good sign the rules count, and only those: "recent" is worth 0 since 11 Oct 2026 (Noemi), so it isn't listed.
    assert list(how_page.GOOD_SIGNS) == [sign for sign, worth in config.VOICE_SIGN_WEIGHTS.items() if worth]
    assert set(how_page.RED_FLAGS) <= set(config.VOICE_TAGS) and not set(how_page.RED_FLAGS) & set(config.VOICE_SIGN_WEIGHTS)
    assert list(how_page.HONESTY_SIGNS) == list(credibility.HONESTY_TAGS)
    assert tuple(how_page.METRIC_WORDING) == tuple(key for key in metrics.METRIC_KEYS
                                                   if key not in metrics.BLIND_TEST_KEYS.values())


def test_the_copied_text_red_flag_is_explained():
    # Noemi's decision of 11 Oct 2026: copying another writer's comment is a red flag. The page says it lists every red
    # flag the rules count, so it must list this one too.
    assert "copied text" in how_page.RED_FLAGS


def test_every_need_a_fact_rule_asks_for_has_plain_words():
    asks = {need for rule in config.PRODUCT_FACT_RULES.values() for need in rule["asks"]}
    assert asks <= set(how_page.ASKS_WORDS), asks - set(how_page.ASKS_WORDS)


def test_every_sign_of_voice_and_honesty_is_explained(tmp_path, monkeypatch):
    html = get_how(tmp_path, monkeypatch)
    counted = [sign for sign, worth in config.VOICE_SIGN_WEIGHTS.items() if worth]
    for tag in counted + list(how_page.RED_FLAGS) + list(credibility.HONESTY_TAGS):
        assert f'data-tag="{tag}"' in html, tag


def test_what_gets_left_out_uses_the_answers_own_words(tmp_path, monkeypatch):
    from engine.product_facts import unconfirmed_note

    words = text_of(get_how(tmp_path, monkeypatch))
    assert answer.CAUTION.format(reason=unconfirmed_note(["PFAS"])) in words  # "Note: we couldn't confirm it's PFAS-free."
    for rule in config.PRODUCT_FACT_RULES.values():
        if rule["hard"]:
            assert rule["reason"] in words
    assert answer.SKIP_HEADING in words


# --- Like the search page: same look, phone width, nothing from outside ---

def test_the_page_matches_the_search_pages_look_and_fits_a_phone(tmp_path, monkeypatch):
    html = get_how(tmp_path, monkeypatch)
    search_style = re.search(r"<style>(.*?)</style>", web.PAGE_TEMPLATE.read_text(encoding="utf-8"), re.DOTALL).group(1)
    assert search_style in html  # the search page's own colours, fonts and dark mode
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in html
    assert "@media (max-width: 600px)" in html


def test_the_page_loads_nothing_and_runs_nothing(tmp_path, monkeypatch):
    html = get_how(tmp_path, monkeypatch)
    assert not re.search(r"<script|<link\b|<iframe|<img|<object|<embed|@import|url\(", html, re.IGNORECASE)
    assert re.findall(r'href="([^"]*)"', html) == ["/"]  # one link: back to the search
    assert "{{" not in html and "}}" not in html  # every slot filled


def test_the_search_page_links_to_how(tmp_path):
    status, _, body = web.handle_request("/", tmp_path / "no library")
    assert status == 200 and 'href="/how"' in body.decode("utf-8")


# --- Your privacy (Noemi, 11 Oct 2026: going live) ---

def test_the_page_says_plainly_what_is_collected_and_what_is_not(tmp_path, monkeypatch):
    words = text_of(get_how(tmp_path, monkeypatch))
    assert "Your privacy" in words
    # Changed on purpose 16 Oct 2026 (Noemi's decision 5): the page said "No names, accounts or IP addresses" and "Your
    # searches aren't saved", while Google Cloud Run's request log kept every request's words, IP address and browser
    # for 30 days. The request has left the address, and the page says what is true: we never write IP addresses down
    # ourselves, Google's logs keep them (the public site's note, below), and feedback is kept privately.
    for said in ("No names or accounts", "no cookies", "Please don't put personal details in a comment",
                 "First time here?", "not a cookie", "We never write down your IP address ourselves",
                 "we don't save your searches, except the request you send with feedback", "only we can read them"):
        assert said in words, said
    assert "IP addresses, no cookies" not in words
    assert "Visits aren't counted at the moment." in words  # GoatCounter stays off until Noemi gives its code
    assert "GoatCounter" not in words


def test_with_visit_counting_on_the_page_names_goatcounter_and_loads_its_script(tmp_path):
    script = web.counter_script("credible-recs")
    html = how_page.page(write(tmp_path), counter=script)
    words = text_of(html)
    assert "GoatCounter" in words and "sets no cookies" in words and "never stores IP addresses" in words
    assert "Never what you typed." in words
    assert html.count(script) == 1


def test_on_the_public_site_the_page_names_its_host_its_logs_and_the_memory_only_limit(tmp_path):
    # Changed on purpose 16 Oct 2026 (Noemi's decision 5): the site runs on Google Cloud Run, not on Hugging Face (since
    # 12 Oct), and the page now says what Cloud Run's request logs keep, and that what people type is never in them.
    words = text_of(how_page.page(write(tmp_path), public=True))
    assert "Google Cloud Run" in words and "in memory only" in words
    assert "your IP address and your browser" in words and f"kept for {how_page.REQUEST_LOG_DAYS} days" in words
    assert "What you type is never in those logs" in words
    assert how_page.REQUEST_LOG_DAYS == 30  # Cloud Logging's default for the bucket Cloud Run's request logs go to
    local = text_of(how_page.page(write(tmp_path)))
    assert "Hugging Face" not in words and "Hugging Face" not in local
    assert "Google Cloud Run" not in local  # this computer's own server keeps no such log


def test_on_the_public_site_the_page_names_firebase_hosting_and_what_google_says_it_keeps(tmp_path):
    # 3 Nov 2026 (Noemi's yes): the site has been reached through Firebase Hosting since 2 Nov 2026, so the first
    # sentence of the logs item says so. What Hosting keeps is what Google's Firebase privacy information says (Hosting
    # uses the IP addresses of incoming requests to detect abuse and keeps that IP data for a few months), and what was
    # checked in this project (no Hosting request log is linked to its Cloud Logging); nothing more is claimed.
    html = how_page.page(write(tmp_path), public=True)
    words = text_of(html)
    assert ("The site sits behind Google's Firebase Hosting and runs on Google Cloud Run, which logs every request "
            "made to it, as web hosts do") in words
    assert "Firebase Hosting also sees every request" in words
    assert "uses IP addresses to detect abuse and keeps that IP data for a few months" in words
    assert "Hosting's own request log, which would let us read those requests, is switched off." in words
    assert "Hosting passes each request on" not in words  # Hosting does keep IP data: never said to keep nothing
    assert "What you type is never in those logs" in words  # the rest of the item is as it was
    assert f"kept for {how_page.REQUEST_LOG_DAYS} days" in words
    assert "Firebase" not in text_of(how_page.page(write(tmp_path)))  # this computer's own server has no Hosting in front


# --- What the page says about checks and availability (16 Oct 2026, the website review) ---

def test_quotes_are_no_longer_said_to_be_read_again_on_reddit_before_they_are_shown(tmp_path, monkeypatch):
    # Changed on purpose 5 Dec 2026 (Noemi's rule of 2 Dec 2026, no re-checks; her yes, "how page ok", 2 Dec 2026): the
    # page had said a quote's comment is read again on Reddit within CACHE_MAX_AGE_HOURS before it is shown, usually
    # ahead of time, and an answer shown for a day at most. No quote is read again now.
    html = get_how(tmp_path, monkeypatch)
    words = text_of(html)
    assert "just before" not in words.lower()
    assert 'data-config="CACHE_MAX_AGE_HOURS"' not in html and "usually ahead of time" not in words
    assert "We read the threads through third-party services that collect public Reddit posts, and we keep only the " \
           "comments our answers use." in words


def test_kept_comments_are_said_to_be_checked_word_for_word_and_never_read_again(tmp_path, monkeypatch):
    # Until 30 Nov 2026 the page said each kept comment is read again at least every LIBRARY_VERIFY_DAYS days; since
    # then (Noemi's decision 1, the 80/20 round) none is read again on a schedule, and none goes for age.
    # Changed on purpose 1 Dec 2026 (Noemi: the 30 Nov sentence was too technical): the same promise in plain words.
    html = get_how(tmp_path, monkeypatch)
    words = text_of(html)
    assert 'data-config="LIBRARY_VERIFY_DAYS"' not in html and 'data-config="LIBRARY_REFRESH_DAYS"' not in html
    # Changed on purpose again 5 Dec 2026 (no re-checks, her yes of 2 Dec 2026): no kept comment is checked again, so
    # the page no longer says so (it said "check each one on Reddit again before showing it").
    assert "check each one on Reddit again" not in words and "again on Reddit" not in words
    assert "each with a link to its comment and checked word for word against it." in words
    assert "at least every" not in words and "saved threads are read again" not in words


def test_a_product_sold_only_abroad_is_said_to_be_shown_with_its_note(tmp_path, monkeypatch):
    # Noemi, 15 Oct 2026 (evening): a product sold only outside the UK stays, with its note; a discontinued one is left
    # out and named. The page had said both were left out.
    words = text_of(get_how(tmp_path, monkeypatch))
    note = answer.AVAILABILITY_NOT_IN_UK.split(",")[0]
    assert f"“{note}, checked" in words and "stays in, with a note" in words
    assert "A discontinued model is left out and named under the answer" in words
    assert "isn't sold to UK shoppers, or is a discontinued model, it's left out" not in words


def test_also_worth_a_look_and_the_summaries_are_explained(tmp_path, monkeypatch):
    # Noemi's decisions 2 and 4 of 13 Oct 2026: the page says what the section is and how a summary is checked.
    words = text_of(get_how(tmp_path, monkeypatch))
    assert f"“{answer.WORTH_HEADING}”" in words and f"“{answer.SUMMARY_LABEL}”" in words
    assert "never a quote" in words


def test_the_ingredient_requirement_is_explained(tmp_path, monkeypatch):
    # 13 Oct 2026 (active ingredients): an ingredient asked for is a requirement, with evidence, and each product of an
    # ingredient-led answer shows its form.
    words = text_of(get_how(tmp_path, monkeypatch))
    assert "Without the ingredient you asked for." in words
    assert "its maker's list of actives" in words and f"“{answer.FORM_LABEL}: pads”" in words
    # Noemi's decision 1 of 13 Oct 2026: leave-on forms only, unless you name another.
    assert "leave-on" in words and "rinse-off" in words


def test_a_remembered_answer_is_no_longer_said_to_hang_on_its_checks(tmp_path, monkeypatch):
    # 17 Oct 2026 (the converge round, item 1): a remembered answer was kept until its oldest shown quote's check turned
    # 48 hours old, and the page said so. Changed on purpose 5 Dec 2026 (Noemi's rule of 2 Dec 2026, no re-checks; her
    # yes, "how page ok", 2 Dec 2026): no quote is checked on Reddit, so the page says nothing of a check's age.
    words = text_of(get_how(tmp_path, monkeypatch))
    assert "every check it shows" not in words and f"under {config.CACHE_MAX_AGE_HOURS} hours old" not in words


# --- How a pick's "best for" label is chosen (26 Oct 2026, the bestfor builder) ---

def test_the_page_says_in_one_sentence_how_a_best_for_label_is_chosen(tmp_path, monkeypatch):
    html = get_how(tmp_path, monkeypatch)
    words = text_of(html)
    assert 'data-config="BEST_FOR_MIN_VOICES"' in html and 'data-config="PRICE_MAX_AGE_DAYS"' in html
    sentence = re.search(r"A pick can carry a label[^<]*?many picks have none\.", words)
    assert sentence, "no sentence on how labels are chosen"
    assert f"at least {config.BEST_FOR_MIN_VOICES} of its credible voices" in sentence.group(0)
    assert f"at least {config.BEST_FOR_MIN_LEAD} more than for any other pick" in sentence.group(0)
    assert f"in the last {config.PRICE_MAX_AGE_DAYS} days" in sentence.group(0)
    assert "says only what those voices say" in sentence.group(0)
    assert ". " not in sentence.group(0)  # one sentence (the brief: "one sentence on the How we score page")


def test_a_changed_label_minimum_changes_the_page(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BEST_FOR_MIN_VOICES", 4)
    assert "at least 4 of its credible voices" in text_of(get_how(tmp_path, monkeypatch))


# --- Model titles and current tech models (26 Oct 2026, the orchestrator, from the names builder's proposal) ---

def test_the_page_says_when_a_pick_is_titled_by_its_model_and_when_a_current_model_is_shown(tmp_path, monkeypatch):
    html = get_how(tmp_path, monkeypatch)
    words = text_of(html)
    assert 'data-config="BRAND_MODEL_TITLE_MIN_CREDIBLE"' in html and 'data-config="BRAND_MODEL_TITLE_LEAD_RATIO"' in html
    assert "the pick is titled by that model" in words
    assert "how many are about the model and how many about the line in general" in words
    assert "the card shows the current model" in words and "with the day we checked" in words
