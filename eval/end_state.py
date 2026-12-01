"""The end-state scorecard (30 Nov 2026, E0): how close the site's answers are to Noemi's end state.

    python eval/end_state.py [--as-of YYYY-MM-DD] [--requests PATH] [--library PATH] [--out PATH]

Every request in eval/end_state/requests.jsonl (her 15 examples, "source": "noemi", and about 45 specific ones Claude
wrote across the departments, "source": "claude") goes through eval/everyday.py's offline runner, as the website runs
it: the network is blocked, live checks are off, module 1 uses its rules alone. Nothing is read from Reddit and nothing
is spent. Each answer is scored as the page would show it.

Per request, one outcome: "3 picks", "1 or 2 picks", "reading" (the live site would queue an on-demand read: the same
signal everyday.py works out), "question", "no picks" (no picks though threads exist, or a polite no), "error".

Per pick (the top 3 only), and the totals add up exactly:
- model: "model" (a specific product, or a line titled by a model or naming its most recommended one), "any_model" (a
  line that honestly says any model in the line, pick["any_model_note"]) or "neither" (a line with no model named);
- description: pick["description"] is there. The existing "In short" summary is NOT a description: counted apart;
- why: pick["why"] is there and compares the pick with the next one ("versus" names the next pick; the last pick shown
  has no next, so its text alone counts);
- writer line: every quote shown (the pick's quotes and its downsides) has quote["writer_line"], and there is one;
- link: "product_page" (the pick's own link, or its own price's page), "range_page" (a line's range page) or
  "shop_page" (a line's From-price shop page, or where it is sold), best first, else "none". A direct page is https, not
  Reddit's, not a search page (engine.links.is_direct_page) and holds none of credibility.AFFILIATE_LINK_MARKERS. A link
  that is there but fails is counted apart ("refused");
- price: an amount with a date within 45 days of the date judged (--as-of, default today in UTC): "own_fresh" or
  "own_stale" for the product's own price, "from_fresh" or "from_stale" for a line's "From" price, else "none";
- picture: an image address that is https and not Reddit's.

Only product names and counts are written or printed, never quote text. The full per-request results go to
data/eval/end_state/results.jsonl, which .gitignore covers (data/eval/).
"""

import argparse
import importlib.util
import json
import os
import sys
import time
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))  # this checkout's engine, never another installed copy

from engine.credibility import AFFILIATE_LINK_MARKERS  # noqa: E402
from engine.links import is_direct_page, is_linkable  # noqa: E402

DEFAULT_REQUESTS = REPO_ROOT / "eval" / "end_state" / "requests.jsonl"
DEFAULT_OUT = REPO_ROOT / "data" / "eval" / "end_state" / "results.jsonl"
FRESH_DAYS = 45
PICKS_SCORED = 3

# THE FIELDS LATER WORKSTREAMS MUST FILL, in answer_json's answer["picks"][i] (named here once, for E1 to E9). Each scores
# 0 until its workstream adds it. Every other thing scored (model, link, price, image, summary, quotes) exists today.
FUTURE_FIELDS = {
    # E3: "description": {"text": "...", "source": "<page>", "checked_on": "YYYY-MM-DD"} (a plain string also counts)
    "description": "pick: what the product is, in our words. Not the 'summary' ('In short')",
    # E4: "why": {"text": "...", "versus": "<product_key of the next pick, null on the last pick>"}
    "why": "pick: why it is ahead of the next pick, in the ranking's own numbers",
    # E4: on every dict in pick["quotes"] and pick["downsides"]: "writer_line": "2 years with it, on Reddit 9 years"
    "writer_line": "quote: who is speaking (use, time on Reddit, standing), never a username",
    # E2: "any_model_note": "Any current Miele cylinder vacuum. Backers name the C3 (5) and the C1 (3)." On a line pick
    # that names no model in its title (pick["model"] and pick["line"] stay as they are today).
    "any_model_note": "pick: the honest 'any model in the line' sentence, on a line that names no model",
}

OUTCOMES = ("3 picks", "1 or 2 picks", "reading", "question", "no picks", "error")
_OUTCOME_OF_SEEN = {"3_picks": "3 picks", "1_2_picks": "1 or 2 picks", "not_read_yet": "reading", "question": "question",
                    "no_picks": "no picks", "polite_no": "no picks", "error": "error"}
MODELS = ("model", "any_model", "neither")
LINKS = ("product_page", "range_page", "shop_page", "none")
PRICES = ("own_fresh", "own_stale", "from_fresh", "from_stale", "none")


def parse_as_of(text: str | None) -> date:
    """The date prices are judged against: the argument, or today in UTC."""
    return date.fromisoformat(text) if text else datetime.now(UTC).date()


def outcome(seen: str) -> str:
    """everyday.py's visible name for an answer, as this scorecard names it."""
    return _OUTCOME_OF_SEEN.get(seen, "error")


def _text(value) -> str:
    """The words of a field that is a string or {"text": ...}; "" when there are none."""
    if isinstance(value, dict):
        value = value.get("text")
    return value.strip() if isinstance(value, str) else ""


def _direct(url) -> bool:
    return is_direct_page(url) and not any(marker in url.lower() for marker in AFFILIATE_LINK_MARKERS)


def _link(pick: dict) -> tuple[str, int]:
    """(the best kind of direct link, how many distinct addresses were there but refused)."""
    price = pick.get("price") or {}
    from_price = bool(price.get("from_price"))
    candidates = [
        ("product_page", (pick.get("link") or {}).get("url")),
        ("product_page" if not from_price else "shop_page", price.get("url")),
        ("range_page", (pick.get("range") or {}).get("url")),
        ("shop_page", (pick.get("availability") or {}).get("url")),
    ]
    found, refused = set(), set()
    for kind, url in candidates:
        if not url:
            continue
        (found if _direct(url) else refused).add((kind, url))
    best = next((kind for kind in LINKS if any(k == kind for k, _ in found)), "none")
    return best, len({url for _, url in refused} - {url for _, url in found})


def _price(pick: dict, as_of: date) -> str:
    price = pick.get("price") or {}
    if price.get("amount") is None:
        return "none"
    try:
        age = (as_of - date.fromisoformat(price.get("checked_on"))).days
    except (TypeError, ValueError):
        return "none"
    kind = "from" if price.get("from_price") else "own"
    return f"{kind}_{'fresh' if age <= FRESH_DAYS else 'stale'}"


def _model(pick: dict, is_line: bool) -> str:
    if pick.get("model") or pick.get("line") or not is_line:
        return "model"
    return "any_model" if _text(pick.get("any_model_note")) else "neither"


def score_pick(pick: dict, as_of: date, is_line: bool = False, last: bool = False) -> dict:
    """One pick's scores: names, flags and counts only."""
    quotes = [*(pick.get("quotes") or []), *(pick.get("downsides") or [])]
    with_line = sum(1 for q in quotes if _text(q.get("writer_line")))
    why = pick.get("why")
    why_ok = bool(_text(why)) and (last or bool(isinstance(why, dict) and why.get("versus")))
    link, refused = _link(pick)
    return {
        "name": pick.get("name"), "rank": pick.get("rank"), "is_line": is_line,
        "model": _model(pick, is_line),
        "description": bool(_text(pick.get("description"))),
        "in_short": bool(_text(pick.get("summary"))),
        "why": why_ok,
        "quotes": len(quotes), "quotes_with_writer_line": with_line,
        "writer_line": bool(quotes) and with_line == len(quotes),
        "link": link, "link_refused": refused,
        "price": _price(pick, as_of),
        "picture": is_linkable((pick.get("image") or {}).get("url")),
    }


def score_answer(data: dict, seen: str, as_of: date, line_keys=()) -> dict:
    """One request's row: its outcome and the scores of its top 3 picks."""
    picks = (((data or {}).get("answer") or {}).get("picks") or [])[:PICKS_SCORED]
    return {"outcome": outcome(seen),
            "picks": [score_pick(p, as_of, is_line=p.get("product_key") in line_keys, last=i == len(picks) - 1)
                      for i, p in enumerate(picks)]}


def score_requests(requests: list[dict], answer_fn, as_of: date, progress=None) -> list[dict]:
    """answer_fn(request text) -> (what everyday.visible calls the outcome, the answer_json dict, line keys)."""
    rows = []
    for i, item in enumerate(requests, 1):
        started = time.perf_counter()
        try:
            seen, data, line_keys = answer_fn(item["request"])
            row = score_answer(data, seen, as_of, line_keys)
        except Exception as error:  # a request that breaks is counted, not hidden
            row = {"outcome": "error", "picks": [], "error": type(error).__name__}
        row.update(request=item["request"], source=item.get("source"), department=item.get("department"),
                   seconds=round(time.perf_counter() - started, 2))
        rows.append(row)
        if progress:
            progress(i, row["seconds"], row["outcome"], len(row["picks"]), row["request"])
    return rows


def split_by_source(rows: list[dict]) -> dict[str, list[dict]]:
    return {"all": rows, "noemi": [r for r in rows if r.get("source") == "noemi"],
            "claude": [r for r in rows if r.get("source") == "claude"]}


def summarise(rows: list[dict]) -> dict:
    picks = [p for r in rows for p in r["picks"]]
    outcomes = Counter(r["outcome"] for r in rows)
    return {
        "requests": len(rows),
        "outcomes": {name: outcomes.get(name, 0) for name in OUTCOMES},
        "picks": len(picks),
        "line_picks": sum(p["is_line"] for p in picks),
        "link_refused": sum(p["link_refused"] for p in picks),
        "quotes": {"shown": sum(p["quotes"] for p in picks),
                   "with_writer_line": sum(p["quotes_with_writer_line"] for p in picks)},
        "fields": {
            "model": {k: sum(p["model"] == k for p in picks) for k in MODELS},
            "description": sum(p["description"] for p in picks),
            "in_short": sum(p["in_short"] for p in picks),
            "why": sum(p["why"] for p in picks),
            "writer_line": sum(p["writer_line"] for p in picks),
            "link": {k: sum(p["link"] == k for p in picks) for k in LINKS},
            "price": {k: sum(p["price"] == k for p in picks) for k in PRICES},
            "picture": sum(p["picture"] for p in picks),
        },
    }


def _pct(n: int, of: int) -> str:
    return f"{n} ({n / of:.0%})" if of else f"{n} (-)"


def report(rows: list[dict], as_of: date) -> str:
    sets = split_by_source(rows)
    columns = [("all requests", sets["all"]), ("her 15", sets["noemi"]), ("claude's", sets["claude"])]
    sums = [summarise(r) for _, r in columns]
    lines: list[tuple[str, list[str]]] = []

    def add(label, cells):
        lines.append((label, [str(c) for c in cells]))

    add("requests", [s["requests"] for s in sums])
    for name in OUTCOMES:
        if name != "error" or any(s["outcomes"]["error"] for s in sums):
            add(f"  {name}", [_pct(s["outcomes"][name], s["requests"]) for s in sums])
    add("top 3 picks scored", [s["picks"] for s in sums])
    add("  of them brand lines", [s["line_picks"] for s in sums])

    def per_pick(label, getter):
        add(label, [_pct(getter(s), s["picks"]) for s in sums])

    f = lambda s: s["fields"]  # noqa: E731
    per_pick("model named", lambda s: f(s)["model"]["model"])
    per_pick("  honest any model", lambda s: f(s)["model"]["any_model"])
    per_pick("  neither (line, no model)", lambda s: f(s)["model"]["neither"])
    per_pick("description (what it is)", lambda s: f(s)["description"])
    per_pick("  'In short' (not a description)", lambda s: f(s)["in_short"])
    per_pick("why (compares with next)", lambda s: f(s)["why"])
    per_pick("writer line on every quote", lambda s: f(s)["writer_line"])
    add("  quotes with a writer line", [f"{s['quotes']['with_writer_line']} of {s['quotes']['shown']}" for s in sums])
    per_pick("direct product page", lambda s: f(s)["link"]["product_page"])
    per_pick("  range page only", lambda s: f(s)["link"]["range_page"])
    per_pick("  shop page only", lambda s: f(s)["link"]["shop_page"])
    per_pick("  no usable link", lambda s: f(s)["link"]["none"])
    add("  links refused (search/affiliate/etc)", [s["link_refused"] for s in sums])
    per_pick(f"price fresh (45 days of {as_of})", lambda s: f(s)["price"]["own_fresh"] + f(s)["price"]["from_fresh"])
    per_pick("  of them the product's own", lambda s: f(s)["price"]["own_fresh"])
    per_pick("  of them a line's 'From'", lambda s: f(s)["price"]["from_fresh"])
    per_pick("  stale (own / From)", lambda s: f(s)["price"]["own_stale"] + f(s)["price"]["from_stale"])
    per_pick("  no price", lambda s: f(s)["price"]["none"])
    per_pick("picture", lambda s: f(s)["picture"])

    width = max(len(label) for label, _ in lines) + 2
    head = f"{'End-state scorecard':<{width}}" + "".join(f"{name:>16}" for name, _ in columns)
    body = [f"{label:<{width}}" + "".join(f"{c:>16}" for c in cells) for label, cells in lines]
    return "\n".join([head, "-" * len(head), *body])


def load_requests(path: Path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def _load_everyday():
    spec = importlib.util.spec_from_file_location("everyday_eval", REPO_ROOT / "eval" / "everyday.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def engine_answer_fn(library: Path):
    """The offline runner of eval/everyday.py (network blocked, rules alone), keeping what its answer_json built and
    the keys of the lines the pipeline ranked, which answer_json doesn't carry."""
    everyday = _load_everyday()
    everyday.block_network()
    os.environ["CREDIBLE_RECS_QUERY_MODEL"] = "off"
    import engine.web as web
    from engine.arctic_shift import ArcticShiftClient
    from engine.profiles import CompactProfileStore, StoredProfiles

    profiles = StoredProfiles(CompactProfileStore(library / "profiles.json"), ArcticShiftClient())
    original, kept = web.answer_json, {}

    def spy(result, *args, **kwargs):
        data = original(result, *args, **kwargs)
        kept["data"], kept["line_keys"] = data, set(getattr(result, "line_keys", ()) or ())
        return data

    web.answer_json = spy

    def answer(request: str):
        kept.clear()
        raw = everyday.answer_one(request, library, profiles, datetime.now(UTC))
        return everyday.visible(raw), kept.get("data"), kept.get("line_keys", set())

    return answer


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--requests", type=Path, default=DEFAULT_REQUESTS)
    parser.add_argument("--library", type=Path, default=REPO_ROOT / "data" / "library", help="the library to read")
    parser.add_argument("--as-of", help="the date prices are judged against, YYYY-MM-DD (default: today, UTC)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="the full per-request results (git-ignored)")
    args = parser.parse_args(argv)

    as_of = parse_as_of(args.as_of)
    requests = load_requests(args.requests)
    rows = score_requests(requests, engine_answer_fn(args.library), as_of,
                          progress=lambda i, s, o, n, r: print(f"{i:>3} {s:>5}s {o:<13}{n} {r}", file=sys.stderr, flush=True))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        for i, row in enumerate(rows, 1):
            f.write(json.dumps(dict(row, i=i, as_of=as_of.isoformat()), ensure_ascii=False) + "\n")
    print()
    print(f"library {args.library}, requests {args.requests}, prices judged as of {as_of}, module 1: rules alone")
    print(report(rows, as_of))
    print(f"\nfull results: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
