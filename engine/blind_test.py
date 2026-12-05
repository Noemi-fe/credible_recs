"""The blind test (docs/brief.md, "Blind test protocol"; week 3, 20-26 Oct 2026): three commands.

    python -m engine.blind_test capture [--date YYYY-MM-DD]
        Saves our answer to every blind-test question (eval/blind_test/questions.json) in
        eval/blind_test/answers/<date>/raw/ours/, as users see it (.md) and as data (.json), run the way the evaluation
        runs (writer profiles and live checks). Creates an empty file per rival and question (raw/vetted/<id>.md,
        raw/chatgpt/<id>.md) to paste the rival's answer into, a screenshots/ folder, an empty file per tool and
        question under shown/ for the answer testers will see, and capture.json with the exact wording to give the
        rivals. Protocol step 5: capture every rival answer on the same day, with the same wording, and keep
        screenshots. Never overwrites a rival's answer already pasted.

    python -m engine.blind_test shown <answers folder>
        Writes our answers into the template every tool's answer is shown in (eval/blind_test/FORMAT.md, Noemi's
        decision of 10 Oct 2026), from raw/ours/<id>.json into shown/ours/<id>.md: each pick's name, its reason, two
        quotes with what backs them, a downside and any caution, and the price, at most BLIND_TEST_WORDS_PER_PICK
        words a pick. The score breakdown, care tips and support line are left out. The rivals' answers are put into
        the same template by hand, by FORMAT.md's rules.

    python -m engine.blind_test packets <answers folder> <testers.csv> [--seed N]
        testers.csv has the columns tester,category: skincare or kitchen (the tester gets that category's questions)
        or any (the questions fewest testers have so far). Each tester gets 5 questions; for each one, the three
        answers to show (shown/<tool>/<id>.md) named only A, B and C, in an order balanced across the question's
        testers. Writes packets/<tester>.md, the same as a plain page to give the tester (packets/<tester>.html), and
        key.json (which letter is which tool); each question shows its code, and the packet the tester's, for the
        response form (eval/blind_test/RUNBOOK.md, 16 Oct 2026). Each question asks which answer the tester
        would trust with their own money, and which least, so every response ranks all three. Refuses, writing
        nothing, while an answer to show is empty, names a tool ("ChatGPT", "Vetted"...) or has a pick longer than
        BLIND_TEST_WORDS_PER_PICK words.

    python -m engine.blind_test tally <answers folder> <responses.csv> [--save]
        responses.csv has the columns tester,question,choice,least,confidence,comment (choice and least A, B or C,
        not the same; confidence 1 to 5). Prints how often ours was trusted more than each rival (the brief's target:
        at least 60% against each), with the 95% range such a small sample allows, the first choices, the
        confidence per tool, and every comment by the tool chosen. With --save, the result also goes into
        eval/metrics.json, which the how-we-score page shows (later evaluation runs keep it).

    python -m engine.blind_test tally-pairs [<responses file or the dataset's export folder>] [--cards <cards file>]
        The pairwise test (Noemi, 20 Oct 2026; GET /test, engine/pair_test.py): its answers, which the site keeps through
        engine/feedback.py's store as the kind "blind_pair" (the local data/feedback/feedback.jsonl when no file is named;
        for the private dataset, `python -m engine.feedback --repo OWNER/NAME` downloads it first, then name the
        downloaded folder). Prints, per rival, how often ours was preferred, the rival was preferred, or the two were
        about the same, each with its 95% range, the same per category (the categories come from the cards file,
        data/library/blind_test_cards.json unless --cards names another) and every reason given, without who gave it.
        A visitor's repeated answer to a question counts once (the last).

The answers folder is never committed (.gitignore): our answers quote Reddit, and the rivals' answers and the testers'
names aren't ours to publish. How each tool's raw answer becomes the answer shown (protocol step 3: "names removed,
formatting matched") is eval/blind_test/FORMAT.md (Noemi's decision, 10 Oct 2026).
"""

import csv
import html
import json
import math
import random
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from itertools import permutations
from pathlib import Path

from engine.answer import answer_to_dict, carries_its_stance
from engine import feedback, pair_test
from engine.config import (
    BLIND_TEST_GIVEAWAYS,
    BLIND_TEST_QUESTIONS_PER_TESTER,
    BLIND_TEST_TARGET,
    BLIND_TEST_WORDS_PER_PICK,
    BRAND_MODEL_TITLE_WHOSE,
    BRAND_PICK_MODEL,
)
from engine.metrics import METRICS_FILE, MetricsError, save_blind_test
from engine.pipeline import answer_request
from engine.slice_eval import DEFAULT_QUESTIONS

TOOLS = ("ours", "vetted", "chatgpt")
RIVALS = ("vetted", "chatgpt")
LETTERS = ("A", "B", "C")
CATEGORIES = ("skincare", "kitchen", "any")
DEFAULT_ANSWERS_DIR = Path(__file__).resolve().parents[1] / "eval" / "blind_test" / "answers"


class BlindTestError(Exception):
    """A file the blind test reads is missing, malformed or not ready; the message says which and why."""


def _questions(questions_path: Path) -> list[dict]:
    return json.loads(Path(questions_path).read_text(encoding="utf-8"))["questions"]


# --- 1. Capture ---

def capture(questions_path: Path, answers_dir: Path, day: date, profiles=None, live_checker=None) -> Path:
    """Our answer to every question, saved in answers_dir/<day>/raw/ours, with empty files for the rivals' answers
    and the answers to show (an existing file is never emptied). Returns the day's folder. `profiles` and
    `live_checker`: as in engine.pipeline.answer_request."""
    folder = Path(answers_dir) / day.isoformat()
    questions = _questions(questions_path)
    for name in ["raw/" + tool for tool in TOOLS] + ["shown/" + tool for tool in TOOLS] + ["screenshots"]:
        (folder / name).mkdir(parents=True, exist_ok=True)
    for q in questions:
        run = answer_request(q["text"], profiles=profiles, live_checker=live_checker)
        (folder / "raw" / "ours" / f"{q['id']}.md").write_text(run.text(), encoding="utf-8")
        data = answer_to_dict(run.answer) if run.answer is not None else None
        (folder / "raw" / "ours" / f"{q['id']}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1),
                                                                 encoding="utf-8")
        for path in [folder / "raw" / rival / f"{q['id']}.md" for rival in RIVALS] + \
                    [folder / "shown" / tool / f"{q['id']}.md" for tool in TOOLS]:
            if not path.exists():
                path.write_text("", encoding="utf-8")
    (folder / "capture.json").write_text(json.dumps({
        "captured_on": day.isoformat(),
        "note": "Ask each rival exactly these questions, on this day, and keep a screenshot of each answer in "
                "screenshots/.",
        "questions": [{"id": q["id"], "category": q["category"], "text": q["text"]} for q in questions],
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return folder


# --- 1b. The answer testers see (Noemi's decision, 10 Oct 2026: eval/blind_test/FORMAT.md) ---

QUOTES_SHOWN = 2  # pieces of evidence per pick, for every tool
MIN_CUT_WORDS = 12  # a part cut shorter than this says nothing, so it is left out instead
_PICK_HEADING = re.compile(r"^\*\*\d+\. .+\*\*$")


def shown_from_ours(data: dict | None, words: int = BLIND_TEST_WORDS_PER_PICK) -> str:
    """Our answer (engine.answer.answer_to_dict) in the template every tool's answer is shown in. Per pick: its name,
    its why (its one-line summary, or its reason line without one: Noemi's decision (m) of 19 Oct 2026), its first two
    quotes with the badge that says what backs them (the writer's use when there is one),
    its first downside, its cautions, that it is sold second-hand only or not sold in the UK (with the day that was
    checked) or is prescription-only (Noemi's decision 7 of 16 Oct 2026), and its price when known, at most `words`
    words, the notes never cut (_fitted: the reason and the evidence cut at a word, a badge never; the downside only at
    the end of a sentence that keeps its point, since 17 Oct 2026). Our words only: the support line, score breakdown,
    care tips, links and where it is sold are left out. With no picks, the answer's own message."""
    if data is None:
        return "No answer."
    if not data.get("picks"):
        return data.get("message") or "No picks."
    return "\n\n".join(_shown_pick(pick, words) for pick in data["picks"])


def _shown_pick(pick: dict, words: int) -> str:
    fixed = list(pick.get("cautions") or [])  # always kept: a caution is part of the pick
    availability = pick.get("availability") or {}
    if availability.get("second_hand"):  # vintage, sold second-hand only (Noemi, 10 Oct 2026): testers should know
        fixed.append("Sold second-hand only.")
    elif availability.get("available") is False and availability.get("text"):
        # Sold only outside the UK (Noemi, 15 Oct 2026, evening): "Not sold in the UK, checked 15 Oct 2026". Kept, with
        # its day, by her decision 7 of 16 Oct 2026, as the second-hand note is: testers should know.
        fixed.append(availability["text"].rstrip(".") + ".")
    if pick.get("prescription"):  # prescription-only in the UK (14 Oct 2026): kept too (her decision 7 of 16 Oct 2026)
        fixed.append(pick["prescription"])
    price = pick.get("price") or {}
    if price.get("amount") is not None and price.get("text"):
        fixed.append(f"Price: {price['text'].split(', checked')[0]}")
    # The why (Noemi's decision (m) of 19 Oct 2026): its one-line summary, what its voices say of it; its reason line,
    # which counts voices as the support line rule 6 drops does, only when it has no summary.
    why = ((pick.get("summary") or {}).get("text") or "").strip() or pick["reason"]
    reason = why.rstrip(".") + "."
    if pick.get("model"):  # a brand pick's most recommended model (10 Oct 2026): our own words too
        price = f" ({pick['model_price'].split(', checked')[0]})" if pick.get("model_price") else ""
        reason = BRAND_PICK_MODEL.format(model=pick["model"]) + price + ". " + reason
    evidence = [(_one_line(quote["text"]), _evidence_badge(quote.get("badges") or []))
                for quote in (pick.get("quotes") or [])[:QUOTES_SHOWN]]
    downside = _one_line(pick["downsides"][0]["text"]) if pick.get("downsides") else None
    # A pick titled by its line's leading model (26 Oct 2026): the note stays whole, right under the title, so testers
    # never read the line's voices as all about the model.
    # The counts below it are the page's, not the card's, so its last sentence is left out here.
    noted = [pick["line_note"].removesuffix(" " + BRAND_MODEL_TITLE_WHOSE)] if pick.get("line_note") else []
    left = words - sum(len(line.split()) for line in fixed + noted)
    return "\n\n".join([f"**{pick['rank']}. {pick['name']}**"] + noted
                        + _fitted(reason, evidence, downside, left, pick["name"]) + fixed)


def _evidence_line(text: str, badge: str | None) -> str:
    return f'"{text}"' + (f" ({badge})" if badge else "")


def _downside_line(text: str) -> str:
    return f'Downside: "{text}"'


def _words(line: str) -> int:
    return len(line.split())


def _fitted(reason: str, evidence: list[tuple[str, str | None]], downside: str | None, left: int,
            name: str) -> list[str]:
    """The reason, the evidence and the downside in `left` words (17 Oct 2026, the converge round). Whole when they
    fit. Else the downside as long as it can be with the reason and the evidence whole, cut only at the end of a
    sentence that still warns (_downside_forms); when no such form fits, its shortest one stays, with the reason and
    as much evidence as fits (_cut_parts: FORMAT.md rule 2's cut, at a word, a badge never); and when even the reason
    can't stay whole beside it, the downside is left out, never shown without its point."""
    parts = [("reason", reason, None)] + [("evidence", text, badge) for text, badge in evidence]
    whole = sum(_words(_line(part)) for part in parts)
    forms = _downside_forms(downside, name) if downside else []
    for form in forms:
        if whole + _words(_downside_line(form)) <= left:
            return [_line(part) for part in parts] + [_downside_line(form)]
    for form in forms:  # longest first: the first leaving room for the reason and the first piece of evidence whole
        room = left - _words(_downside_line(form))
        if room >= sum(_words(_line(part)) for part in parts[:2]):
            return _cut_parts(parts, room) + [_downside_line(form)]
    if forms and left - _words(_downside_line(forms[-1])) >= _words(reason):
        return _cut_parts(parts, left - _words(_downside_line(forms[-1]))) + [_downside_line(forms[-1])]
    return _cut_parts(parts, left)


def _line(part: tuple[str, str, str | None]) -> str:
    kind, text, badge = part
    return _evidence_line(text, badge) if kind == "evidence" else text


_SENTENCE_END = re.compile(r"(?<=[.!?…])[\"'”’)\]]*\s+")


def _downside_forms(text: str, name: str) -> list[str]:
    """The ways a downside may be shown, longest first: whole, then each run of its first sentences that still warns
    (engine.answer.carries_its_stance), marked " …" as cut."""
    ends = [m.start() for m in _SENTENCE_END.finditer(text)]
    forms = [text]
    for end in reversed(ends):
        head = text[:end].rstrip()
        if head and carries_its_stance(head, "warn", (name,)):
            forms.append(head + " …")
    return forms


def _cut_parts(parts: list[tuple[str, str, str | None]], left: int) -> list[str]:
    """The parts in `left` words, in order: whole while they fit, then the one running over cut at a word (a piece of
    evidence keeps its badge whole, or loses it when its words can't stay with it), unless what is left of it would be
    under MIN_CUT_WORDS; the rest left out."""
    kept = []
    for kind, text, badge in parts:
        line = _evidence_line(text, badge) if kind == "evidence" else text
        if _words(line) <= left:
            kept.append(line)
            left -= _words(line)
            continue
        if kind == "evidence" and badge and _words(f'"{text}"') <= left:
            kept.append(f'"{text}"')  # the quote whole, without the badge that wouldn't fit beside it
        elif kind == "evidence" and badge and left - _words(f"({badge})") >= MIN_CUT_WORDS:
            kept.append(_cut(f'"{text}"', left - _words(f"({badge})")) + f" ({badge})")
        elif left >= MIN_CUT_WORDS:
            kept.append(_cut(f'"{text}"' if kind == "evidence" else text, left))
        break
    return kept


def _one_line(text: str) -> str:
    """A quote on one line: line breaks and runs of spaces are formatting, not words. Links become labels, as for every
    tool (FORMAT.md rule 4): "[OXO non-stick pan](https://...)" -> "OXO non-stick pan (source)"."""
    return " ".join(_links_as_labels(text).split())


_MARKDOWN_LINK = re.compile(r"\[([^\]]+)\]\((?:https?://[^)\s]+)\)")
_BARE_LINK = re.compile(r"<https?://[^>\s]+>|https?://\S+")


def _links_as_labels(text: str) -> str:
    return _BARE_LINK.sub("(source)", _MARKDOWN_LINK.sub(r"\1 (source)", text))


def _evidence_badge(badges: list[str]) -> str | None:
    """The badge that says what backs a quote: the writer's use ("five years of use"), else how well it was upvoted
    ("18 points, more than 86% of this thread's comments"), else none."""
    return next((b for b in badges if b.endswith(" use")), next((b for b in badges if " points" in b), None))


def _cut(text: str, words: int) -> str:
    """The first `words` words of the text, with "…" on the last, and a closing quote mark if the cut left one open:
    what is left of a quote is still word for word from its start."""
    kept = " ".join(text.split()[:words]) + "…"
    return kept + '"' if kept.count('"') % 2 else kept


def words_per_pick(shown: str) -> list[int]:
    """The words of each pick in a shown answer, its heading ("**1. Name**") left out."""
    counts: list[int] = []
    for line in shown.splitlines():
        if _PICK_HEADING.match(line.strip()):
            counts.append(0)
        elif counts:
            counts[-1] += len(line.split())
    return counts


def write_shown_ours(folder: Path) -> int:
    """Writes shown/ours/<id>.md from every raw/ours/<id>.json in the day's folder, and returns how many. The rivals'
    shown answers are never touched."""
    folder = Path(folder)
    count = 0
    for path in sorted((folder / "raw" / "ours").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        (folder / "shown" / "ours" / f"{path.stem}.md").write_text(shown_from_ours(data) + "\n", encoding="utf-8")
        count += 1
    return count


# --- 2. Packets ---

@dataclass(frozen=True)
class Tester:
    __test__ = False  # not a test class, whatever pytest thinks of its name

    id: str
    category: str  # skincare, kitchen or any


def load_testers(path: Path) -> list[Tester]:
    """The testers, in the file's order. Refuses a file without the columns tester,category, an unknown category,
    a tester listed twice, or no testers, naming the line."""
    with Path(path).open(encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    if not rows or [cell.strip() for cell in rows[0]] != ["tester", "category"]:
        raise BlindTestError(f"{path}: the first line must be the columns tester,category")
    testers, seen = [], set()
    for number, row in enumerate(rows[1:], start=2):
        if not any(cell.strip() for cell in row):
            continue
        if len(row) != 2 or row[1].strip() not in CATEGORIES:
            raise BlindTestError(f"{path}, line {number}: give a tester and a category ({', '.join(CATEGORIES)})")
        tester = Tester(row[0].strip(), row[1].strip())
        if tester.id in seen:
            raise BlindTestError(f"{path}, line {number}: {tester.id} is listed twice")
        seen.add(tester.id)
        testers.append(tester)
    if not testers:
        raise BlindTestError(f"{path}: no testers")
    return testers


def assign_questions(testers: list[Tester], questions: list[dict],
                     per_tester: int = BLIND_TEST_QUESTIONS_PER_TESTER) -> dict[str, list[str]]:
    """{tester: question ids, in the file's order}. A tester of a category gets that category's first `per_tester`
    questions (protocol step 2: 5 of the 10, and with 5 per category a skincare tester sees every skincare question).
    A tester of any category gets the questions the fewest testers have so far, the file's order breaking ties."""
    seen = {q["id"]: 0 for q in questions}
    order = {q["id"]: i for i, q in enumerate(questions)}
    assigned = {}
    for tester in testers:
        if tester.category == "any":
            chosen = sorted(seen, key=lambda qid: (seen[qid], order[qid]))[:per_tester]
        else:
            chosen = [q["id"] for q in questions if q["category"] == tester.category][:per_tester]
        assigned[tester.id] = sorted(chosen, key=order.get)
        for qid in chosen:
            seen[qid] += 1
    return assigned


def order_for(earlier: int, question_index: int, seed: int) -> tuple[str, ...]:
    """The order of the three tools for one tester and question (A first), `earlier` being how many testers before this
    one have the question. The six possible orders, shuffled once by the seed, are taken in turn for each question,
    from a place of its own, so across six of its testers each order comes up once and no tool sits first more often;
    a tester's own questions get different orders too.

    Changed 16 Oct 2026 (the website review): it took the tester's row in testers.csv, so with rows alternating by
    category (the runbook's example) a question's testers were every other row and got 3 of the 6 orders."""
    orders = list(permutations(TOOLS))
    random.Random(seed).shuffle(orders)
    return orders[(earlier + question_index) % len(orders)]


def build_packets(folder: Path, questions_path: Path, testers: list[Tester], seed: int,
                  per_tester: int = BLIND_TEST_QUESTIONS_PER_TESTER) -> dict:
    """Writes folder/packets/<tester>.md and folder/key.json, and returns the key: {tester: {question id: {letter:
    tool}}}. Everything is checked first: an empty answer to show, or one naming a tool, stops it before any file is
    written."""
    folder = Path(folder)
    questions = _questions(questions_path)
    assigned = assign_questions(testers, questions, per_tester)
    needed = sorted({qid for qids in assigned.values() for qid in qids})
    answers, problems = {}, []
    for qid in needed:
        for tool in TOOLS:
            relative = f"shown/{tool}/{qid}.md"
            path = folder / relative
            text = path.read_text(encoding="utf-8").strip() if path.exists() else ""
            if not text:
                problems.append(f"{relative} is empty")
            elif giveaway := _giveaway(text):
                problems.append(f'{relative} names a tool ("{giveaway}")')
            else:
                problems += [f"{relative}: pick {number} has {count} words (at most {BLIND_TEST_WORDS_PER_PICK})"
                             for number, count in enumerate(words_per_pick(text), start=1)
                             if count > BLIND_TEST_WORDS_PER_PICK]
            answers[(tool, qid)] = text
    if problems:
        raise BlindTestError("Not ready for packets:\n  " + "\n  ".join(problems))
    index = {q["id"]: i for i, q in enumerate(questions)}
    texts = {q["id"]: q["text"] for q in questions}
    key: dict[str, dict] = {}
    earlier = {qid: 0 for qid in needed}  # testers so far with each question (order_for)
    (folder / "packets").mkdir(exist_ok=True)
    for tester in testers:
        key[tester.id] = {}
        lines = [f"# Blind test: {tester.id}", "",
                 "For each question below there are three answers, from three different tools, in no particular "
                 "order. Read all three, then say which one you would trust with your own money, which one you "
                 "would trust least, how confident you are from 1 to 5, and, if you like, why.", "",
                 f"In the response form, give your tester code, {tester.id}, and each question's code, in brackets "
                 "after its number.", ""]  # this line and the question heading below: approved by Noemi, 19 Oct 2026
        for number, qid in enumerate(assigned[tester.id], start=1):
            order = order_for(earlier[qid], index[qid], seed)
            earlier[qid] += 1
            key[tester.id][qid] = dict(zip(LETTERS, order))
            # Its code (16 Oct 2026, Noemi's decision 7): the response form asks for it (eval/blind_test/RUNBOOK.md). The
            # heading's wording approved by Noemi, 19 Oct 2026.
            lines += [f'## Question {number} ({qid}): "{texts[qid]}"', ""]
            for letter, tool in zip(LETTERS, order):
                # Line by line (16 Oct 2026, the website review: handed over as one line, an answer's picks ran
                # together into one paragraph on the packet's page).
                lines += [f"### Answer {letter}", "", *answers[(tool, qid)].splitlines(), ""]
            lines += ["**Which would you trust with your own money?** A / B / C", "",
                      "**And which would you trust least?** A / B / C", "",
                      "**How confident are you, from 1 to 5?**", "", "**Why? (optional)**", "", "---", ""]
        (folder / "packets" / f"{tester.id}.md").write_text("\n".join(lines), encoding="utf-8")
        (folder / "packets" / f"{tester.id}.html").write_text(packet_page(tester.id, lines), encoding="utf-8")
    (folder / "key.json").write_text(json.dumps(key, indent=1), encoding="utf-8")
    return key


_PAGE_STYLE = ("body{font:17px/1.5 system-ui,sans-serif;max-width:42rem;margin:0 auto;padding:16px;"
               "background:#fff;color:#111}h3{margin-top:1.6em;border-top:1px solid #ccc;padding-top:.8em}"
               "hr{margin:2em 0}")


def packet_page(tester: str, lines: list[str]) -> str:
    """A tester's packet as a plain, phone-friendly web page, from its Markdown lines: headings, paragraphs (a blank line
    between them), **bold** and rules only. A line break inside a paragraph stays one (the template's second piece of
    evidence sits on the line under the first). Every text is escaped, so an answer can never add its own HTML."""
    body, paragraph = [], []

    def flush():
        if paragraph:
            body.append(f"<p>{'<br>'.join(_bold(line) for line in paragraph)}</p>")
            paragraph.clear()

    for line in lines:
        heading = re.match(r"^(#{1,3}) (.*)$", line)
        if heading:
            flush()
            level = len(heading.group(1))
            body.append(f"<h{level}>{html.escape(heading.group(2))}</h{level}>")
        elif line.strip() == "---":
            flush()
            body.append("<hr>")
        elif not line.strip():
            flush()
        else:
            paragraph.append(line.strip())
    flush()
    return ("<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>Blind test: {html.escape(tester)}</title><style>{_PAGE_STYLE}</style></head><body>\n"
            + "\n".join(body) + "\n</body></html>\n")


def _bold(text: str) -> str:
    """Escaped text, with Markdown's **bold** turned into <strong>."""
    parts = text.split("**")
    return "".join(f"<strong>{html.escape(part)}</strong>" if i % 2 else html.escape(part)
                   for i, part in enumerate(parts))


def _giveaway(text: str) -> str | None:
    """The first tool name the text gives away (config.BLIND_TEST_GIVEAWAYS, any case), or None."""
    for name in BLIND_TEST_GIVEAWAYS:
        if re.search(rf"(?<![a-z]){re.escape(name)}(?![a-z])", text, re.IGNORECASE):
            return name
    return None


# --- 3. Tally ---

@dataclass(frozen=True)
class Response:
    line: int
    tester: str
    question: str
    choice: str  # the answer trusted most, with the tester's own money (the protocol's question)
    least: str  # the answer trusted least; the one left is the middle (Noemi's decision, 10 Oct 2026)
    confidence: str
    comment: str


@dataclass
class Tally:
    total: int = 0
    choices: dict[str, int] = field(default_factory=lambda: {tool: 0 for tool in TOOLS})  # trusted most
    least: dict[str, int] = field(default_factory=lambda: {tool: 0 for tool in TOOLS})  # trusted least
    # {rival: (rankings with ours above the rival, rankings)}: every response ranks all three, so each one counts.
    against: dict[str, tuple[int, int]] = field(default_factory=dict)
    confidence: dict[str, float] = field(default_factory=dict)  # {tool: mean confidence when chosen}
    comments: dict[str, list[str]] = field(default_factory=lambda: {tool: [] for tool in TOOLS})


def load_responses(path: Path) -> list[Response]:
    """The testers' responses, each with its line number. Refuses a file without the columns
    tester,question,choice,least,confidence (comment is optional)."""
    with Path(path).open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        columns = [c.strip() for c in reader.fieldnames or []]
        if not {"tester", "question", "choice", "least", "confidence"} <= set(columns):
            raise BlindTestError(f"{path}: the first line must be the columns tester,question,choice,least,"
                                 "confidence,comment")
        return [Response(number, (row.get("tester") or "").strip(), (row.get("question") or "").strip(),
                         (row.get("choice") or "").strip().upper(), (row.get("least") or "").strip().upper(),
                         (row.get("confidence") or "").strip(), (row.get("comment") or "").strip())
                for number, row in enumerate(reader, start=2)]


def tally(folder: Path, responses: list[Response]) -> Tally:
    """The rankings, by tool, read through folder/key.json. Refuses a response for a tester or question the key
    doesn't have, a choice or least other than A, B or C, the same answer as both, a confidence outside 1 to 5, or a
    second response from a tester to the same question, naming the line."""
    key = json.loads((Path(folder) / "key.json").read_text(encoding="utf-8"))
    result, confidences, answered = Tally(), {tool: [] for tool in TOOLS}, set()
    above = {rival: 0 for rival in RIVALS}
    for r in responses:
        where = f"responses, line {r.line}"
        if r.tester not in key:
            raise BlindTestError(f"{where}: tester {r.tester} has no packet")
        if r.question not in key[r.tester]:
            raise BlindTestError(f"{where}: question {r.question} isn't in {r.tester}'s packet")
        if r.choice not in LETTERS:
            raise BlindTestError(f"{where}: the choice must be A, B or C")
        if r.least not in LETTERS or r.least == r.choice:
            raise BlindTestError(f"{where}: the least trusted must be A, B or C, and not the choice")
        if r.confidence not in {"1", "2", "3", "4", "5"}:
            raise BlindTestError(f"{where}: the confidence must be 1 to 5")
        if (r.tester, r.question) in answered:
            raise BlindTestError(f"{where}: {r.tester} already answered {r.question}")
        answered.add((r.tester, r.question))
        letters = key[r.tester][r.question]
        middle = next(letter for letter in LETTERS if letter not in (r.choice, r.least))
        order = [letters[r.choice], letters[middle], letters[r.least]]  # most trusted first
        result.total += 1
        result.choices[order[0]] += 1
        result.least[order[2]] += 1
        for rival in RIVALS:
            above[rival] += order.index("ours") < order.index(rival)
        confidences[order[0]].append(int(r.confidence))
        if r.comment:
            result.comments[order[0]].append(r.comment)
    result.against = {rival: (above[rival], result.total) for rival in RIVALS}
    result.confidence = {tool: sum(c) / len(c) for tool, c in confidences.items() if c}
    return result


def wilson_range(wins: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """The 95% range of a share of wins out of `total` (Wilson's interval): with 50 choices, 62% could be anywhere
    from about 48% to 74%."""
    if total == 0:
        return 0.0, 1.0
    share = wins / total
    centre = (share + z * z / (2 * total)) / (1 + z * z / total)
    half = z * math.sqrt(share * (1 - share) / total + z * z / (4 * total * total)) / (1 + z * z / total)
    return max(0.0, centre - half), min(1.0, centre + half)


def tally_lines(result: Tally) -> list[str]:
    """The report: how often ours was trusted more than each rival, with its range, the first choices, confidence
    and comments. No tester names."""
    if not result.total:
        return ["No responses yet."]
    lines = []
    for rival, (wins, total) in result.against.items():
        low, high = wilson_range(wins, total)
        verdict = "met" if wins / total >= BLIND_TEST_TARGET else "not met"
        lines.append(f"against {rival}: ours trusted more in {wins} of {total} ({_percent(wins, total)}), 95% range "
                     f"{low:.0%} to {high:.0%}, target {BLIND_TEST_TARGET:.0%}: {verdict}")
    lines.append("first choice: " + ", ".join(
        f"{tool} {result.choices[tool]} of {result.total} ({_percent(result.choices[tool], result.total)})"
        for tool in TOOLS))
    lines.append("trusted least: " + ", ".join(f"{tool} {result.least[tool]}" for tool in TOOLS))
    for tool, mean in result.confidence.items():
        lines.append(f"confidence when {tool} was chosen: {mean:.1f} of 5")
    for tool in TOOLS:
        if result.comments[tool]:
            lines.append(f"why testers chose {tool}:")
            lines += [f"  - {comment}" for comment in result.comments[tool]]
    return lines


def _percent(part: int, whole: int) -> str:
    return f"{part / whole:.0%}"


# --- 3b. Tally of the pairwise test (Noemi, 20 Oct 2026) ---

@dataclass
class PairCounts:
    """How a group of answers went: ours preferred, the rival preferred, or about the same."""

    ours: int = 0
    rival: int = 0
    same: int = 0

    @property
    def total(self) -> int:
        return self.ours + self.rival + self.same

    def add(self, outcome: str) -> None:
        setattr(self, outcome, getattr(self, outcome) + 1)


@dataclass
class PairTally:
    answers: int = 0  # answers counted: one per visit and question
    sessions: int = 0
    repeats: int = 0  # answers replaced by a later one from the same visit to the same question
    skipped: int = 0  # records that are not whole answers of the test
    by_rival: dict[str, PairCounts] = field(default_factory=lambda: {rival: PairCounts() for rival in RIVALS})
    overall: PairCounts = field(default_factory=PairCounts)
    by_category: dict[str, dict[str, PairCounts]] = field(default_factory=dict)  # {rival: {category: counts}}
    categories_known: bool = True
    reasons: list[tuple[str, str, str, str]] = field(default_factory=list)  # (outcome, question, rival, the why)


def _pair_outcome(record: dict) -> str | None:
    """"ours", "rival" or "same" for a whole answer of the test, else None. The letter chosen is ours when it is the side
    ours was shown on."""
    session, question = record.get("session"), record.get("question")
    if not (isinstance(session, str) and session and isinstance(question, str) and question):
        return None
    if record.get("rival") not in feedback.PAIR_RIVALS or record.get("ours_side") not in feedback.PAIR_SIDES:
        return None
    choice = record.get("choice")
    if choice not in feedback.PAIR_CHOICES:
        return None
    if choice == "same":
        return "same"
    return "ours" if choice == record["ours_side"] else "rival"


def tally_pairs(records: list[dict], categories: dict[str, str] | None = None) -> PairTally:
    """The answers of the pairwise test, counted per rival and, with `categories` ({question id: category}), per
    category. A visit's second answer to the same question replaces its first (the last in the records' order)."""
    result = PairTally(categories_known=categories is not None)
    kept: dict[tuple[str, str], dict] = {}
    for record in records:
        if _pair_outcome(record) is None:
            result.skipped += 1
            continue
        key = (record["session"], record["question"])
        result.repeats += key in kept
        kept[key] = record
    result.answers = len(kept)
    result.sessions = len({session for session, _ in kept})
    for record in kept.values():
        outcome, rival, question = _pair_outcome(record), record["rival"], record["question"]
        result.by_rival[rival].add(outcome)
        result.overall.add(outcome)
        if categories is not None:
            category = categories.get(question, "unknown")
            result.by_category.setdefault(rival, {}).setdefault(category, PairCounts()).add(outcome)
        if record.get("why"):
            result.reasons.append((outcome, question, rival, str(record["why"])))
    return result


def _plural(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


def _share(wins: int, total: int) -> str:
    low, high = wilson_range(wins, total)
    return f"{wins} ({_percent(wins, total)}, 95% range {low:.0%} to {high:.0%})"


def pair_counts_text(counts: PairCounts, rival: str) -> str:
    """The three shares on one line, each with its 95% range."""
    return (f"ours preferred {_share(counts.ours, counts.total)}, {rival} preferred {_share(counts.rival, counts.total)}, "
            f"about the same {_share(counts.same, counts.total)}")


def _pair_block(title: str, counts: PairCounts, rival: str, categories: dict[str, PairCounts] | None) -> list[str]:
    lines = [f"{title}, {_plural(counts.total, 'answer')}:"]
    if not counts.total:
        return lines + ["  none yet"]
    lines += [f"  ours preferred {_share(counts.ours, counts.total)}",
              f"  {rival} preferred {_share(counts.rival, counts.total)}",
              f"  about the same {_share(counts.same, counts.total)}"]
    decided = counts.ours + counts.rival
    if decided:
        low, high = wilson_range(counts.ours, decided)
        lines.append(f"  when a side was picked, ours {counts.ours} of {decided} ({_percent(counts.ours, decided)}, "
                     f"95% range {low:.0%} to {high:.0%})")
    if categories:
        lines.append("  by category:")
        order = [c for c in (*pair_test.CATEGORIES, "unknown") if c in categories]
        lines += [f"    {c}, {_plural(categories[c].total, 'answer')}: {pair_counts_text(categories[c], rival)}"
                  for c in order]
    return lines


def pair_tally_lines(result: PairTally) -> list[str]:
    """The report: per rival, then both together, how the answers went, with 95% ranges and per category; then the
    reasons given, by what was preferred. No session ids."""
    if not result.answers:
        none = ["No pairwise answers yet."]
        return none + ([f"{_plural(result.skipped, 'line')} skipped: not whole answers of the test."] if result.skipped else [])
    notes = []
    if result.repeats:
        notes.append(f"{_plural(result.repeats, 'repeated answer')} ignored")
    if result.skipped:
        notes.append(f"{_plural(result.skipped, 'line')} skipped")
    lines = [f"Pairwise test: {_plural(result.answers, 'answer')} from {_plural(result.sessions, 'session')}"
             + (f" ({', '.join(notes)})." if notes else ".")]
    if not result.categories_known:
        lines.append("(categories not shown: no cards file to say which question is in which)")
    for rival in RIVALS:
        lines += _pair_block(f"against {rival}", result.by_rival[rival], rival, result.by_category.get(rival))
    together: dict[str, PairCounts] = {}
    for per_category in result.by_category.values():
        for category, counts in per_category.items():
            into = together.setdefault(category, PairCounts())
            into.ours, into.rival, into.same = into.ours + counts.ours, into.rival + counts.rival, into.same + counts.same
    lines += _pair_block("both rivals together", result.overall, "the rival", together or None)
    for outcome, heading in (("ours", "when ours was preferred"), ("rival", "when the rival was preferred"),
                             ("same", "when they were about the same")):
        reasons = [(question, rival, why) for kind, question, rival, why in result.reasons if kind == outcome]
        if reasons:
            lines += ["", f"Why, {heading}:"] + [f"  - {question} against {rival}: {why}" for question, rival, why in reasons]
    return lines


def load_pair_records(path: Path) -> list[dict]:
    """The pairwise test's records in a JSON-lines file, or in every .jsonl file under a folder (the dataset's export),
    in file-name order (a batch's name is its time), line order within a file."""
    path = Path(path)
    if path.is_dir():
        files = sorted(path.rglob("*.jsonl"))
    elif path.is_file():
        files = [path]
    else:
        raise BlindTestError(f"{path} doesn't exist")
    return feedback.read_pairs(files)


def _tally_pairs_command(args: list[str]) -> int:
    cards_path = None
    if "--cards" in args:
        at = args.index("--cards")
        if at + 1 >= len(args):
            print(__doc__)
            return 2
        cards_path = Path(args[at + 1])
        del args[at:at + 2]
    if len(args) > 1:
        print(__doc__)
        return 2
    records = load_pair_records(Path(args[0]) if args else feedback.DEFAULT_FILE)
    categories, note = None, None
    if cards_path is not None or pair_test.cards_file().is_file():
        try:
            cards = pair_test.load_cards(cards_path or pair_test.cards_file())
            categories = {q["id"]: q["category"] for q in cards["questions"]}
        except pair_test.CardsError as error:
            note = f"The cards couldn't be read, so categories not shown: {error}"
    if note:
        print(note)
    print("\n".join(pair_tally_lines(tally_pairs(records, categories))))
    return 0


# --- The command line ---

def main(argv: list[str]) -> int:
    try:
        if argv[:1] == ["capture"] and len(argv) in (1, 3) and (len(argv) == 1 or argv[1] == "--date"):
            from engine.pipeline import answers_live_checker, cached_profiles

            day = date.fromisoformat(argv[2]) if len(argv) == 3 else date.today()
            folder = capture(DEFAULT_QUESTIONS, DEFAULT_ANSWERS_DIR, day, cached_profiles(), answers_live_checker())
            print(f"Our answers saved in {folder}/raw/ours. Paste each rival's answer, asked today with the wording "
                  f"in capture.json, into raw/vetted and raw/chatgpt, with screenshots in screenshots/.")
            return 0
        if argv[:1] == ["shown"] and len(argv) == 2:
            count = write_shown_ours(Path(argv[1]))
            print(f"{count} of our answers written in {Path(argv[1]) / 'shown' / 'ours'}, in the template of "
                  "eval/blind_test/FORMAT.md. Put the rivals' answers into the same template by its rules.")
            return 0
        if argv[:1] == ["packets"] and len(argv) in (3, 5) and (len(argv) == 3 or argv[3] == "--seed"):
            seed = int(argv[4]) if len(argv) == 5 else 0
            key = build_packets(Path(argv[1]), DEFAULT_QUESTIONS, load_testers(Path(argv[2])), seed)
            print(f"{len(key)} packets written in {Path(argv[1]) / 'packets'}; the key is key.json (never show it "
                  "to a tester).")
            return 0
        if argv[:1] == ["tally"] and len(argv) in (3, 4) and (len(argv) == 3 or argv[3] == "--save"):
            result = tally(Path(argv[1]), load_responses(Path(argv[2])))
            print("\n".join(tally_lines(result)))
            if len(argv) == 4:
                save_blind_test(result.against, METRICS_FILE)
                print(f"Saved in {METRICS_FILE.name}: the how-we-score page (/how) now shows it.")
            return 0
        if argv[:1] == ["tally-pairs"]:
            return _tally_pairs_command(list(argv[1:]))
    except (BlindTestError, MetricsError, OSError, ValueError) as e:
        print(e)
        return 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
