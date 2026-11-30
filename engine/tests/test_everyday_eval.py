"""The everyday eval tool (eval/everyday.py, 30 Nov 2026): it blocks the network, counts what a visitor sees, and counts
the confidently wrong answers (three picks for a kind other than the expected one). Made-up requests and kinds only;
nothing here runs the pipeline or reaches the network."""

import importlib.util
import json
import socket
from pathlib import Path

import pytest

EVERYDAY = Path(__file__).resolve().parents[2] / "eval" / "everyday.py"
REQUESTS = Path(__file__).resolve().parents[2] / "eval" / "everyday" / "requests.jsonl"


@pytest.fixture(scope="module")
def everyday():
    spec = importlib.util.spec_from_file_location("everyday_eval", EVERYDAY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def raw(status="ok", kind="kettle", picks=3, own=10, queue=False, **more):
    """What one request gave, in the fields the tool reads from an answer."""
    return dict(status=status, engine_type=kind, n_picks=picks, own_threads=own, on_demand_would_queue=queue, **more)


# --- the network block ---

def test_the_network_block_makes_every_connection_raise(everyday, monkeypatch):
    for name in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, name, getattr(socket.socket, name))
    for name in ("create_connection", "getaddrinfo", "gethostbyname"):
        monkeypatch.setattr(socket, name, getattr(socket, name))
    everyday.block_network()
    with pytest.raises(everyday.NetworkBlocked):
        socket.create_connection(("example.com", 80))
    with pytest.raises(everyday.NetworkBlocked):
        socket.getaddrinfo("example.com", 80)
    with pytest.raises(everyday.NetworkBlocked):
        socket.socket().connect(("127.0.0.1", 9))
    with pytest.raises(everyday.NetworkBlocked):
        socket.gethostbyname("example.com")


# --- what a visitor sees ---

@pytest.mark.parametrize("given, seen", [
    (raw(picks=3), "3_picks"),
    (raw(picks=5), "3_picks"),
    (raw(picks=1), "1_2_picks"),
    (raw(picks=2, queue=True), "1_2_picks"),
    (raw(picks=0, queue=True), "not_read_yet"),
    (raw(picks=0, queue=False), "no_picks"),
    (raw(status="clarify", kind=None, picks=0), "question"),
    (raw(status="out_of_scope", kind=None, picks=0), "polite_no"),
    (raw(status="error"), "error"),
])
def test_what_the_visitor_sees(everyday, given, seen):
    assert everyday.visible(given) == seen


# --- confident wrong ---

def test_three_picks_for_another_kind_is_confidently_wrong(everyday):
    row = everyday.judge(raw(kind="bed frame"), "orthopaedic dog bed", [])
    assert row["visible"] == "3_picks" and row["confident_wrong"] is True and row["right_3_picks"] is False


def test_three_picks_for_the_expected_kind_is_right_however_it_is_spelled(everyday):
    row = everyday.judge(raw(kind="Chef knife"), "chef's knife", [])
    assert row["confident_wrong"] is False and row["right_3_picks"] is True


def test_a_kind_claude_also_judged_right_counts_as_right(everyday):
    row = everyday.judge(raw(kind="vacuum cleaner"), "cordless vacuum", ["vacuum cleaner"])
    assert row["right_3_picks"] is True


def test_a_request_without_an_expected_kind_is_not_judged(everyday):
    row = everyday.judge(raw(kind="kettle"), None, [])
    assert row["confident_wrong"] is None and row["right_3_picks"] is None


def test_fewer_than_three_picks_is_never_confidently_wrong(everyday):
    assert everyday.judge(raw(kind="bed frame", picks=2), "dog bed", [])["confident_wrong"] is False


# --- causes ---

@pytest.mark.parametrize("given, expected, cause", [
    (raw(status="clarify", kind=None, picks=0), "kettle", "a"),
    (raw(kind="duvet", picks=0, own=3), "weighted blanket", "b"),
    (raw(kind="kettle", picks=0, own=0, queue=True), "kettle", "c"),
    (raw(kind="kettle", picks=1, own=4), "kettle", "d"),
    (raw(status="out_of_scope", kind=None, picks=0), "supplement", "e"),
    (raw(kind="kettle", picks=3), "kettle", None),
])
def test_causes_a_to_e(everyday, given, expected, cause):
    assert everyday.judge(given, expected, [])["cause"] == cause


# --- the table, on a tiny fixture ---

def test_the_counts_on_a_tiny_fixture(everyday):
    rows = [
        everyday.judge(raw(kind="kettle"), "kettle", []),                                  # right 3 picks
        everyday.judge(raw(kind="kettle"), "toaster", []),                                 # confident wrong
        everyday.judge(raw(picks=2, own=4), "kettle", []),                                 # 1 or 2
        everyday.judge(raw(picks=0, own=0, queue=True), "kettle", []),                     # not read yet (c)
        everyday.judge(raw(picks=0, own=9), "kettle", []),                                 # no picks, threads exist (d)
        everyday.judge(raw(status="clarify", kind=None, picks=0), "kettle", []),           # question (a)
        everyday.judge(raw(status="out_of_scope", kind=None, picks=0), "vitamin", []),     # polite no (e)
        everyday.judge(raw(status="error"), "kettle", []),                                 # error
    ]
    s = everyday.summarise(rows)
    assert s["total"] == 8
    assert s["visible"] == {"3_picks": 2, "1_2_picks": 1, "not_read_yet": 1, "no_picks": 1, "question": 1,
                            "polite_no": 1, "error": 1}
    assert s["right_3_picks"] == 1 and s["confident_wrong"] == 1
    assert s["causes"] == {"a": 1, "b": 0, "c": 1, "d": 2, "e": 1}
    text = everyday.report(s)
    assert "confident wrong" in text and "not read yet" in text


# --- the shipped request file ---

def test_the_shipped_requests_carry_claudes_labels_not_gold_labels():
    rows = [json.loads(line) for line in REQUESTS.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 300
    assert all(r["request"] and r["expected_kind_claude"] for r in rows)
    assert not any("gold" in key for r in rows for key in r)
