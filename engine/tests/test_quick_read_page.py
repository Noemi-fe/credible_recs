"""The page's side of a quick first read (E10 read-while-you-wait, step 2, 1 Dec 2026). While the site reads Reddit
for a request, the reading notice follows the reading (POST /api/reading, the request in the body, never in the
address, as an answer's), shows where it is as the server's steps (searching, reading N threads, checking every quote,
drawing the answer: engine.on_demand.quick_progress, whose words engine/tests/test_quick_read_site.py checks) and asks
for the answer again once its first threads are in, at most twice for one request. It stops when a newer search
starts, when the reading waits for a free limit or can't be followed, or after a while: the server's sentence then
says what happens, and "Check again" stays. No test reaches the network.
"""

import re
from collections import Counter

from engine.tests.test_web_public import function_body, page_text, script_of
from engine.tests.test_web_ux import _contrast, _tokens


def test_no_name_appears_twice_among_the_pages_words(tmp_path):
    # Found while looking at the page on 1 Dec 2026: a second "readingThreads" (the reading strip already had one) was
    # silently dropped by JavaScript, the later name winning, and the steps stopped drawing.
    html = page_text(tmp_path)
    labels = html[html.index("const LABELS = {"):html.index("\n};", html.index("const LABELS = {"))]
    names = re.findall(r"^  ([A-Za-z_]\w*):", labels, re.M)
    assert len(names) > 100 and [name for name, n in Counter(names).items() if n > 1] == []


def test_a_reading_notice_follows_the_reading_and_keeps_check_again(tmp_path):
    script = script_of(page_text(tmp_path))
    notice = function_body(script, "function onDemandNotice(state, request)")
    assert 'notice("reading", LABELS.onDemandHeading, state.message, LABELS.onDemandHint)' in notice
    assert "search(request, false)" in notice and "LABELS.onDemandAgain" in notice
    # Only while it is being read and not yet answered: waiting for a free limit, late, or a first answer already
    # drawn ("done") or none possible ("none") show the server's sentence and "Check again" only.
    assert 'if (state.state === "reading" && !["done", "none"].includes(state.stage)) followReading(box, state, ' \
           'request);' in notice


def test_the_page_asks_with_the_request_in_the_body_never_in_the_address(tmp_path):
    follow = function_body(script_of(page_text(tmp_path)), "function followReading(box, state, request)")
    assert 'fetch("/api/reading", { method: "POST", headers: { "Content-Type": "application/json" },' in follow
    assert "body: JSON.stringify({ request })" in follow and "/api/reading?" not in follow
    assert "setTimeout(look, SETTINGS.readingPollSeconds * 1000)" in follow


def test_the_page_stops_when_a_newer_search_starts_and_asks_for_the_answer_when_it_is_ready(tmp_path):
    follow = function_body(script_of(page_text(tmp_path)), "function followReading(box, state, request)")
    assert "if (mine !== latest) return;" in follow  # a newer search: its answer is the one shown
    # Ready: the answer asked for again, twice at most for one request, never again and again.
    assert ('if (data.stage === "ready" && (readyAsked[request] = (readyAsked[request] || 0) + 1) <= 2) return '
            'search(request, false);') in follow
    # Steps keep it looking, and so does a moment without a reply (busy, offline); anything else stops it, as do 15
    # minutes.
    assert ('if ((data.steps || data.state === "later") && Date.now() - began < 9e5) setTimeout(look, '
            'SETTINGS.readingPollSeconds * 1000);') in follow
    assert "else if (response.status !== 429 && response.status < 500) data = {};" in follow


def test_the_page_draws_the_servers_steps_and_reads_the_one_under_way_out(tmp_path):
    follow = function_body(script_of(page_text(tmp_path)), "function followReading(box, state, request)")
    assert 'el("li", { class: at, "aria-current": at === "now" && "step" }' in follow
    assert 'at === "done" ? icon("check") : el("i"), words' in follow
    assert '"aria-live": "polite"' in follow
    assert "if (live.textContent !== data.step) live.textContent = data.step;" in follow


def test_the_steps_are_readable_in_both_modes(tmp_path):
    html = page_text(tmp_path)
    assert ".notice .reading-steps li { display: flex;" in html
    css = re.search(r"<style>(.*?)</style>", html, re.DOTALL).group(1)
    for mode, tokens in zip(("light", "dark"), _tokens(css)):
        for colour in ("text", "muted", "accent"):  # steps done and under way, steps to come, their marks
            ratio = _contrast(tokens[colour], tokens["accent-soft"])
            assert ratio >= 4.5, f"{mode}: {colour} on accent-soft is {ratio:.2f}:1"
