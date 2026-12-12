import csv
import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app.trials as tr


def test_bar_grows_with_number_of_ideas():
    assert abs(tr.expected_max(10) - 1.54) < 0.1
    assert abs(tr.expected_max(1000) - 3.24) < 0.1
    assert tr.bar(5) == 3.0  # never below the fixed 3.0
    assert 3.7 < tr.bar(10000) < 3.95
    assert tr.bar(100) < tr.bar(1000) < tr.bar(10000)


def test_t_stat_and_stats():
    assert tr.t_stat(1, 1.0, 1.0) == 0.0 and tr.t_stat(10, 1.0, 0.0) == 0.0
    assert abs(tr.t_stat(100, 0.1, 1.0) - 1.0) < 1e-9
    n, avg, sd = tr.stats_of([1.0, -1.0, 1.0, -1.0])
    assert (n, avg) == (4, 0.0) and sd > 0
    assert tr.stats_of([]) == (0, 0.0, 0.0)


def test_log_counts_distinct_ideas_only(tmp_path):
    f = str(tmp_path / "reports" / "trials.csv")
    a = tr.log_trial("t", "idea A", "XAUUSDT", "train", 150, 0.30, 1.0, file=f)  # t = 3.67
    assert a["trial_no"] == 1 and a["passes"] == 1
    a2 = tr.log_trial("t", "idea A", "XAUUSDT", "hold", 150, 0.0, 1.0, file=f)  # same idea, other split
    assert a2["trial_no"] == 1 and a2["passes"] == 0
    b = tr.log_trial("t", "idea B", "XAUUSDT", "train", 50, 0.9, 1.0, file=f)  # high t but too few trades
    assert b["trial_no"] == 2 and b["passes"] == 0 and b["t_stat"] > 3
    c = tr.log_trial("t", "idea A", "BTCUSDT", "train", 150, 0.30, 1.0, file=f)  # other symbol = other idea
    assert c["trial_no"] == 3
    s = tr.summary(f)
    assert s["trials"] == 3 and s["rows"] == 4 and s["passed"] == 2 and s["bar"] == 3.0
    with open(f, newline="") as fh:
        assert next(csv.reader(fh)) == tr.FIELDS  # header written once, as the first line
    tr.main(["--file", f, "--tail", "2"])


def test_bar_rises_as_ideas_pile_up(tmp_path):
    f = str(tmp_path / "t.csv")
    last = None
    for i in range(1500):
        last = tr.log_trial("t", f"noise {i}", "X", "train", 120, 0.0, 1.0, file=f)
    assert last["trial_no"] == 1500 and last["bar"] > 3.2
    # a t-stat of 3.1 passed when few ideas were logged, but not with 1500 on the books
    assert tr.log_trial("t", "late", "X", "train", 120, 3.1 / (120 ** 0.5), 1.0, file=f)["passes"] == 0


def test_unwritable_log_does_not_raise(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    row = tr.log_trial("t", "x", "X", "train", 10, 0.1, 1.0, file=str(blocker / "sub" / "t.csv"))
    assert row["passes"] == 0


def test_backtest_log_run_and_opt_out(tmp_path, monkeypatch):
    import app.backtest as bt
    from app.config import Config
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    args = types.SimpleNamespace(start="2026-01-01", end="2026-02-01", symbol="XAUUSDT", fee_bps=5.0, slip_bps=1.0,
                                 no_trials=False)
    trades = [types.SimpleNamespace(r=r) for r in (1.0, -1.0, 2.0, -1.0)]
    bt.log_run("pelny setup", trades, Config(timeframe="5m"), args, "oos")
    rows = list(csv.DictReader(open(tmp_path / "reports" / "trials.csv")))
    assert len(rows) == 1 and rows[0]["split"] == "oos" and rows[0]["n_trades"] == "4" and "5m" in rows[0]["label"]
    args.no_trials = True
    bt.log_run("pelny setup", trades, Config(timeframe="5m"), args, "all")
    assert len(list(csv.DictReader(open(tmp_path / "reports" / "trials.csv")))) == 1


def test_batch_matches_single_rules(tmp_path):
    f = str(tmp_path / "b.csv")
    items = [dict(source="r", label=f"v{i % 3}", symbol="X", split=sp, n_trades=150, avg_r=0.3, sd_r=1.0)
             for i in range(4) for sp in ("train", "val")]
    rows = tr.log_batch(items, file=f)
    assert len(rows) == 8 and rows[-1]["trial_no"] == 3  # v0, v1, v2: repeats and splits are not new ideas
    assert tr.summary(f)["trials"] == 3 and tr.summary(f)["rows"] == 8
    again = tr.log_batch([dict(source="r", label="v9", symbol="X", split="train", n_trades=150, avg_r=0.3, sd_r=1.0)],
                         file=f)
    assert again[0]["trial_no"] == 4  # continues from what is already in the file
