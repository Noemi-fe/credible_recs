"""The everyday eval (30 Nov 2026, the 80/20 round): how many everyday shopping requests get good picks.

    python eval/everyday.py [--requests PATH] [--library PATH] [--model] [--out PATH]

Each request goes through engine.pipeline.answer_request as the website runs it, and what the visitor would see is
counted: 3 picks, 1 or 2, "not read yet", no picks though threads exist, a question, a polite no, an error.

It is made to be safe to run anywhere, and to compare like with like:
- The network is blocked inside the process: any connection raises (block_network). Nothing reaches Reddit, Arctic
  Shift, Bright Data or Gemini, and no on-demand reading starts (that reader exists only in the web server).
- Live checks are off (live_check_required=False): quotes are only checked word for word against the saved comments.
- Module 1 uses its rules alone by default, as the live site does (the open model is off there). --model turns the
  open model on, to compare.
- --library PATH reads another library (a frozen copy, for before-and-after runs); --requests PATH runs another file of
  requests, one JSON object a line with "request" (a hold-out set kept outside the repo can be run this way);
  --out PATH writes one outcome line a request (product names and counts only, no comment words).

The requests file (eval/everyday/requests.jsonl, 300): "request", "department", and the expected kind of product as
CLAUDE's label, "expected_kind_claude" (never a gold-set label: Noemi did not label these), with
"also_right_kinds_claude", kinds Claude judged an equally right answer (a broader name for the same product, such as
"vacuum cleaner" for a cordless vacuum). A request without "expected_kind_claude" is counted but not judged.

What it prints: the outcome table; the causes of the requests without 3 picks, as in the 30 Nov measurement (a: not
understood, b: understood as the wrong or too broad a kind, c: no threads about the kind, d: threads but too little
evidence, e: out of scope by design); the 3-pick answers that are right and the confidently wrong ones (3 picks for a
kind other than the expected one, listed by request so a builder can check Claude's label). "Not read yet" is worked
out, not observed: a request with no picks that the live site would queue for reading, by the site's own rule
(engine.on_demand.wants_reading): understood by module 1, with fewer than ON_DEMAND_MIN_THREADS threads about its kind,
an old fast-moving kind, or, since 1 Dec 2026, fewer than 3 picks while its kind holds fewer than
ON_DEMAND_THIN_MOST_THREADS (the site then says it has read only a little about the kind and has started reading more).
Until the third fix round of 1 Dec 2026 this tool counted only the first two, and labelled such thin answers "no picks
though threads exist". on_demand_would_queue is the same rule for every answer, with picks or without.
"""

import argparse
import json
import os
import socket
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))  # this checkout's engine, never another installed copy

DEFAULT_REQUESTS = REPO_ROOT / "eval" / "everyday" / "requests.jsonl"
VISIBLE = ("3_picks", "1_2_picks", "not_read_yet", "no_picks", "question", "polite_no", "error")
LABELS = {
    "3_picks": "3 picks", "1_2_picks": "1 or 2 picks", "not_read_yet": "not read yet (no picks, would be queued)",
    "no_picks": "no picks though threads exist", "question": "a question", "polite_no": "a polite no",
    "error": "error",
}
CAUSES = {
    "a": "not understood (a question for a clear product)",
    "b": "understood as the wrong or too broad a kind",
    "c": "understood, no threads about the kind",
    "d": "threads, but too little evidence for 3 picks",
    "e": "out of scope by design",
}
PICKS_SHOWN = 3


class NetworkBlocked(RuntimeError):
    """Raised by any connection attempt once block_network() has run."""


def block_network() -> None:
    """Makes every way of opening a connection raise NetworkBlocked, for the rest of this process."""
    def refuse(*args, **kwargs):
        raise NetworkBlocked("network blocked by eval/everyday.py")

    for name in ("connect", "connect_ex"):
        setattr(socket.socket, name, refuse)
    for name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex"):
        setattr(socket, name, refuse)


def norm(kind) -> str:
    """A kind of product compared without case, apostrophes, hyphens or a plural s ("Chef's knife" is "chef knife")."""
    text = "".join(c for c in str(kind or "").lower().replace("-", " ") if c.isalnum() or c == " ")
    return " ".join(word[:-1] if len(word) > 3 and word.endswith("s") else word for word in text.split())


def visible(raw: dict) -> str:
    """What the visitor sees for one request's answer."""
    status = raw.get("status")
    if status == "error":
        return "error"
    if status == "clarify":
        return "question"
    if status == "out_of_scope":
        return "polite_no"
    picks = raw.get("n_picks") or 0
    if picks >= PICKS_SHOWN:
        return "3_picks"
    if picks:
        return "1_2_picks"
    return "not_read_yet" if raw.get("on_demand_would_queue") else "no_picks"


def judge(raw: dict, expected: str | None, also_right: list[str] | None) -> dict:
    """One outcome line: the answer's fields, what the visitor sees, whether 3 picks are for the right kind, and the
    cause (a to e) when there are fewer than 3. Without an expected kind nothing is judged (None)."""
    seen = visible(raw)
    row = dict(raw, visible=seen)
    judged = expected is not None
    right_kind = None
    if judged and raw.get("engine_type"):
        right_kind = norm(raw["engine_type"]) in {norm(expected), *(norm(k) for k in also_right or [])}
    row["right_kind"] = right_kind
    row["confident_wrong"] = (seen == "3_picks" and right_kind is False) if judged else None
    row["right_3_picks"] = (seen == "3_picks" and right_kind is True) if judged else None
    cause = None
    if seen == "question":
        cause = "a"
    elif seen == "polite_no":
        cause = "e"
    elif seen in ("1_2_picks", "not_read_yet", "no_picks"):
        if right_kind is False:
            cause = "b"
        elif not raw.get("own_threads"):
            cause = "c"
        else:
            cause = "d"
    row["cause"] = cause
    return row


def summarise(rows: list[dict]) -> dict:
    seen = Counter(r["visible"] for r in rows)
    causes = Counter(r["cause"] for r in rows if r["cause"])
    judged = [r for r in rows if r["confident_wrong"] is not None]
    return {
        "total": len(rows),
        "visible": {name: seen.get(name, 0) for name in VISIBLE},
        "causes": {name: causes.get(name, 0) for name in CAUSES},
        "judged": len(judged),
        "right_3_picks": sum(1 for r in rows if r["right_3_picks"]),
        "confident_wrong": sum(1 for r in rows if r["confident_wrong"]),
        "confident_wrong_requests": [(r.get("request"), r.get("expected_kind_claude"), r.get("engine_type"))
                                     for r in rows if r["confident_wrong"]],
        "seconds": round(sum(r.get("seconds", 0) for r in rows), 1),
    }


def report(s: dict) -> str:
    total = s["total"] or 1
    lines = [f"Everyday requests: {s['total']}", "", "What a visitor sees", f"{'outcome':<44}{'count':>6}{'share':>8}"]
    for name in VISIBLE:
        n = s["visible"][name]
        lines.append(f"{LABELS[name]:<44}{n:>6}{n / total:>8.1%}")
    lines += ["", "Causes of the requests without 3 picks (a to e)"]
    for name, text in CAUSES.items():
        lines.append(f"({name}) {text:<50}{s['causes'][name]:>5}")
    lines += ["", f"3 picks, right kind: {s['right_3_picks']} of {s['total']} ({s['right_3_picks'] / total:.1%})",
              f"confident wrong (3 picks for another kind than expected): {s['confident_wrong']}",
              f"requests with an expected kind: {s['judged']} of {s['total']}"]
    for request, expected, got in s["confident_wrong_requests"]:
        lines.append(f"  - {request!r}: expected {expected!r}, answered as {got!r}")
    return "\n".join(lines)


def load_requests(path: Path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def answer_one(request: str, library: Path, profiles, now: datetime) -> dict:
    """The fields of one answer the tool counts, as the website would show it (live checks off)."""
    from dataclasses import replace

    from engine.on_demand import wants_reading
    from engine.pipeline import answer_request
    from engine.web import answer_json

    result = answer_request(request, library, profiles=profiles, live_check_required=False)
    data = answer_json(result)
    query, answer = data["query"], data["answer"] or {}
    picks = answer.get("picks") or []
    try:  # the site's rule (third fix round, 1 Dec 2026): it reads for thin answers too
        queued = wants_reading(result, now)
    except Exception:  # as before: a newest thread whose date can't be compared counts as not old
        queued = wants_reading(replace(result, newest_own_thread=None), now)
    return dict(status=query["status"], engine_type=query["product_type"], engine_department=query["department"],
                n_picks=len(picks), picks=[p["name"] for p in picks], threads_used=len(result.threads_used),
                threads_available=result.threads_available, own_threads=result.own_threads_available,
                on_demand_would_queue=queued)


def run(requests: list[dict], library: Path, progress=print) -> list[dict]:
    from engine.arctic_shift import ArcticShiftClient
    from engine.profiles import CompactProfileStore, StoredProfiles

    profiles = StoredProfiles(CompactProfileStore(library / "profiles.json"), ArcticShiftClient())
    now = datetime.now(UTC)
    rows = []
    for i, item in enumerate(requests, 1):
        started = time.perf_counter()
        try:
            raw = answer_one(item["request"], library, profiles, now)
        except Exception as error:
            raw = dict(status="error", error=f"{type(error).__name__}: {error}")
        row = judge(raw, item.get("expected_kind_claude"), item.get("also_right_kinds_claude"))
        row.update(request=item["request"], department=item.get("department"),
                   expected_kind_claude=item.get("expected_kind_claude"), seconds=round(time.perf_counter() - started, 2))
        rows.append(row)
        if progress:
            progress(i, row["seconds"], row["visible"], row.get("n_picks"), item["request"], flush=True)
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--requests", type=Path, default=DEFAULT_REQUESTS, help="a file of requests, one JSON a line")
    parser.add_argument("--library", type=Path, default=REPO_ROOT / "data" / "library", help="the library to read")
    parser.add_argument("--model", action="store_true", help="module 1 asks the open model too (default: rules alone)")
    parser.add_argument("--out", type=Path, help="write one outcome line a request here")
    args = parser.parse_args(argv)

    block_network()
    if not args.model:
        os.environ["CREDIBLE_RECS_QUERY_MODEL"] = "off"
    from engine.query_model import default_query_model
    if args.model and default_query_model() is None:
        print("The open model is not available on this machine (no file or no llama.cpp).", file=sys.stderr)
        return 2

    requests = load_requests(args.requests)
    rows = run(requests, args.library)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            for i, row in enumerate(rows, 1):
                f.write(json.dumps(dict(row, i=i), ensure_ascii=False) + "\n")
    print()
    print(f"library {args.library}, requests {args.requests}, module 1: "
          f"{'rules and the open model' if args.model else 'rules alone'}")
    print(report(summarise(rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
