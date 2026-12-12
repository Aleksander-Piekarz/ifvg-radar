import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from fastapi.testclient import TestClient

import app.journal as jr

T0 = 1_780_000_000 - (1_780_000_000 % 86400)  # a UTC midnight


def entry(**kw):
    e = dict(symbol="XAUUSDT", tf="1m", profile="scalp", t=T0 + 8 * 3600, kind="cisd", direction="long",
             decision="long", structure="up", auto_structure="up", confidence=2, note="", grade="", rr=2.0,
             outcome_r=1.0, flags=["delta"])
    e.update(kw)
    return e


def test_session_buckets():
    assert jr.session_of(T0 + 3 * 3600).startswith("Azja")
    assert jr.session_of(T0 + 8 * 3600).startswith("Londyn")
    assert jr.session_of(T0 + 15 * 3600).startswith("NY")
    assert jr.session_of(T0 + 22 * 3600).startswith("poza")


def test_verdicts():
    v = lambda **kw: jr.verdict({**entry(), **kw})
    assert v(decision="long", outcome_r=0.5) == "ok" and v(decision="long", outcome_r=-1.0) == "bad"
    assert v(decision="skip", outcome_r=-1.0) == "ok" and v(decision="skip", outcome_r=0.5) == "bad"
    assert v(decision="skip", outcome_r=0.0) == "ok"  # break-even is not a missed win
    assert v(decision="short", direction="long") is None  # against the radar: not scored as a trade
    assert v(outcome_r=None) is None


def test_add_validates_and_rejects_second_answer(tmp_path):
    f = str(tmp_path / "j.jsonl")
    e = jr.add(entry(note="x" * 999), f)
    assert len(e["note"]) == jr.MAX_NOTE and e["verdict"] == "ok" and e["session"].startswith("Londyn")
    with pytest.raises(jr.Duplicate):
        jr.add(entry(decision="skip"), f)  # same setup, after seeing the result: rejected
    jr.add(entry(t=T0 + 9 * 3600), f)  # another setup is fine
    for bad in (dict(decision="maybe"), dict(structure="sideways"), dict(direction="up"), dict(confidence=7),
                dict(auto_structure="x")):
        with pytest.raises(ValueError):
            jr.add(entry(t=T0 + 99, **bad), f)
    assert len(jr.load(f)) == 2


def test_load_survives_a_torn_line(tmp_path):
    f = tmp_path / "j.jsonl"
    f.write_text(json.dumps({"a": 1}) + "\n{broken\n")
    assert jr.load(str(f)) == [{"a": 1}]


def test_stats(tmp_path):
    f = str(tmp_path / "j.jsonl")
    # taken +2 / -1, skipped a loser (right), skipped a winner (wrong), contra (radar lost)
    jr.add(entry(t=T0 + 8 * 3600, outcome_r=2.0), f)
    jr.add(entry(t=T0 + 8 * 3600 + 60, outcome_r=-1.0, structure="down"), f)
    jr.add(entry(t=T0 + 15 * 3600, decision="skip", outcome_r=-1.0, kind="ifvg"), f)
    jr.add(entry(t=T0 + 15 * 3600 + 60, decision="skip", outcome_r=1.5, kind="ifvg"), f)
    jr.add(entry(t=T0 + 16 * 3600, decision="short", outcome_r=-1.0), f)
    st = jr.stats(jr.load(f))
    assert st["n"] == 5 and "za malo" in st["reliability"]
    assert st["scored"] == 4 and st["hit"] == 50  # ok, bad, ok, bad
    assert st["taken"]["n"] == 2 and st["taken"]["avg_r"] == 0.5 and st["taken"]["total_r"] == 1.0
    assert st["radar_all_avg_r"] == 0.1  # (2 - 1 - 1 + 1.5 - 1) / 5
    assert st["selection_edge"] == 0.4
    assert st["skips"] == {"n": 2, "right": 1} and st["contra"] == {"n": 1, "radar_lost": 1, "known": 1}
    assert st["structure"] == {"n": 5, "agree": 4, "pct": 80}
    assert {r["name"] for r in st["by_kind"]} == {"cisd", "ifvg"} and st["curve"] == [2.0, 1.0]
    assert any(r["name"].startswith("NY") for r in st["by_session"])
    assert jr.reliability(150).startswith("sensowna")


def test_csv_export(tmp_path):
    f = str(tmp_path / "j.jsonl")
    jr.add(entry(note="po sweepie, bez=przecinka; ok"), f)
    out = jr.to_csv(jr.load(f)).splitlines()
    assert out[0].startswith("ts,symbol") and "XAUUSDT" in out[1] and "delta" in out[1]


def test_api(tmp_path, monkeypatch):
    import app.main as m
    monkeypatch.setenv("DATA_DIR", str(tmp_path))

    async def noop(*a, **k):
        return None
    monkeypatch.setattr(m.State, "run_feed", noop)
    monkeypatch.setattr(m.State, "run_ticks", noop)
    body = entry()
    with TestClient(m.app) as c:
        g = c.get("/api/journal").json()
        assert g["stats"]["n"] == 0 and g["keys"] == [] and g["trials"]["trials"] == 0
        r = c.post("/api/journal", json=body)
        assert r.status_code == 200 and r.json()["entry"]["verdict"] == "ok" and r.json()["stats"]["n"] == 1
        assert c.post("/api/journal", json=body).status_code == 409
        assert c.post("/api/journal", json={**body, "t": body["t"] + 60, "decision": "maybe"}).status_code == 400
        assert c.post("/api/journal", json={**body, "t": body["t"] + 60, "confidence": "x"}).status_code == 422
        bad = {k: v for k, v in body.items() if k != "decision"}
        assert c.post("/api/journal", json=bad).status_code == 422
        g = c.get("/api/journal?limit=5").json()
        assert len(g["keys"]) == 1 and g["entries"][0]["decision"] == "long"
        csv_r = c.get("/api/journal.csv")
        assert csv_r.status_code == 200 and "text/csv" in csv_r.headers["content-type"]
        assert c.get("/api/trials").json()["trials"] == 0
    assert os.path.exists(tmp_path / "journal.jsonl")
