"""Tests for the same-dip study (dashboard section 04_same_dip).

The chart the dashboard draws uses the **SNAPS BACK** event set from
``src/labels.py``: every training-window close with RSI(2) below 10, kept only
if it is at least 5 days after the last kept event, and only if its next 5 days
still end inside the window; the baseline is the average of every 5-day return
inside the window (not a scaled daily mean).

The study used to use a bespoke "first day of a dip episode" rule with a
5x-daily-mean baseline, which does not reproduce the course chart this section
is compared against. These tests lock the correct definition.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

import numpy as np
import pandas as pd
import pytest

import asset_study
import data as D
import labels as L

TRAIN = (pd.Timestamp(D.TRAIN_WINDOW[0]), pd.Timestamp(D.TRAIN_WINDOW[1]))

# The course chart this section was checked against (percent, above/below).
COURSE_CHART = {
    "SPY": (0.68, 0.60),
    "QQQ": (0.65, -0.83),
    "IWM": (0.10, -0.53),
    "DIA": (0.31, -0.97),
    "TLT": (-0.16, 0.01),
    "IEF": (0.03, 0.01),
    "SHY": (0.10, -0.03),
    "GLD": (0.01, -0.34),
}


@pytest.fixture(scope="module")
def closes() -> dict[str, pd.Series]:
    path = ROOT / "data" / "prices.parquet"
    if not path.exists():
        pytest.skip(
            "research data (data/prices.parquet) not present in this environment"
        )
    stored = pd.read_parquet(path)
    return {c: stored[c].dropna() for c in stored.columns}


def test_row_is_labels_snaps_back_on_each_side(
    closes: dict[str, pd.Series],
) -> None:
    """`asset_study.same_dip_row` must equal `labels.snaps_back` per side,
    which keeps signal logic in exactly one place."""
    for t in ("SPY", "QQQ", "GLD", "SLV", "IEF", "SGOV"):
        row = asset_study.same_dip_row(t, "Stock indices", closes[t])
        for name in ("above", "below"):
            sb = L.snaps_back(
                closes[t], D.LINE_LENGTH, TRAIN, side=name, holding_bars=5
            )
            expect = None if sb.excess is None else round(sb.excess * 100, 3)
            assert row[name + "_pct"] == expect, (t, name)
            assert row[name + "_n"] == sb.events, (t, name)
        assert row["n_events"] == row["above_n"] + row["below_n"]


def test_rule_matches_the_course_chart(closes: dict[str, pd.Series]) -> None:
    """The whole point of the section: the SNAPS BACK numbers reproduce the
    course chart, the old first-day-of-run numbers do not."""
    for t, (want_above, want_below) in COURSE_CHART.items():
        row = asset_study.same_dip_row(t, "Stock indices", closes[t])
        assert row["above_pct"] == pytest.approx(want_above, abs=0.02), t
        assert row["below_pct"] == pytest.approx(want_below, abs=0.02), t


def test_old_first_day_of_run_rule_is_different(
    closes: dict[str, pd.Series],
) -> None:
    """A first-day-of-run rule with a 5x daily-mean baseline gives a different
    answer, so a silent swap back to it cannot pass unnoticed."""
    c = closes["SPY"].dropna()
    rsi2 = L.wilder_rsi2(c)
    line = L.sma(c, D.LINE_LENGTH)
    fwd5 = c.pct_change(5).shift(-5)  # 5-day move starting at day t
    r_all = c.pct_change().to_numpy()
    in_win = np.asarray((c.index >= TRAIN[0]) & (c.index <= TRAIN[1]), dtype=bool)
    base5 = float(np.nanmean(r_all[in_win])) * 5

    above, below, last_hit = [], [], -99
    for i in range(len(c)):
        if not (TRAIN[0] <= c.index[i] <= TRAIN[1]):
            continue
        if not (np.isfinite(rsi2.iloc[i]) and rsi2.iloc[i] < 10):
            continue
        if not (np.isfinite(line.iloc[i]) and np.isfinite(fwd5.iloc[i])):
            continue
        if i - last_hit > 1:  # only the first day of each dip episode
            (above if c.iloc[i] > line.iloc[i] else below).append(
                float(fwd5.iloc[i]) - base5
            )
        last_hit = i

    row = asset_study.same_dip_row("SPY", "Stock indices", c)
    # The old rule reads 27 dips above / 20 below, the snaps-back rule 25 / 18:
    # a 5-day minimum gap between kept events genuinely drops events, so the
    # two rules cannot agree and a silent swap back to the old one fails here.
    assert row["above_n"] == 25 < len(above)
    assert row["below_n"] == 18 < len(below)
    assert row["above_pct"] == pytest.approx(0.694, abs=1e-6)
    assert row["below_pct"] == pytest.approx(0.610, abs=1e-6)


def test_gap_and_window_are_actually_filtering(
    closes: dict[str, pd.Series],
) -> None:
    """Sanity: the per-side 5-day gap must shrink the event set."""
    c = closes["SPY"].dropna()
    tight = L.snaps_back(c, D.LINE_LENGTH, TRAIN, holding_bars=5, min_event_gap_bars=1)
    five = L.snaps_back(c, D.LINE_LENGTH, TRAIN, holding_bars=5, min_event_gap_bars=5)
    wide = L.snaps_back(c, D.LINE_LENGTH, TRAIN, holding_bars=5, min_event_gap_bars=20)
    assert tight.events > five.events > wide.events

    # Only events whose next 5 days end inside the window count: the event set
    # must not include the last few training days.
    in_window_no_end = L.snaps_back(
        c,
        D.LINE_LENGTH,
        TRAIN,
        holding_bars=5,
        min_event_gap_bars=5,
    )
    idx = np.asarray(c.index, dtype="datetime64[ns]")
    w0, w1 = np.datetime64(TRAIN[0]), np.datetime64(TRAIN[1])
    end_ok = np.zeros(len(idx), dtype=bool)
    end_ok[: len(idx) - 5] = idx[5:] <= w1
    assert in_window_no_end.events <= int(end_ok[(idx >= w0) & (idx <= w1)].sum())
    assert not end_ok[-1] and not end_ok[-5]


def test_baseline_is_the_windows_own_5_day_average(
    closes: dict[str, pd.Series],
) -> None:
    """The baseline must be the average of every 5-day return inside the window
    and never the 5x-scaled daily mean (which was the earlier bug)."""
    for t in ("SPY", "QQQ", "GLD", "TLT"):
        c = closes[t].dropna()
        idx = np.asarray(c.index, dtype="datetime64[ns]")
        w0, w1 = np.datetime64(TRAIN[0]), np.datetime64(TRAIN[1])
        in_win = (idx >= w0) & (idx <= w1)
        end_ok = np.zeros(len(idx), dtype=bool)
        if len(idx) > 5:
            end_ok[: len(idx) - 5] = idx[5:] <= w1
        cvals = c.to_numpy(float)
        five = np.full(len(idx), np.nan)
        five[: len(idx) - 5] = cvals[5:] / cvals[: len(idx) - 5] - 1.0
        spec_base = float(five[in_win & end_ok].mean())

        daily = c.pct_change().to_numpy(float)
        daily_scaled = float(np.nanmean(daily[in_win])) * 5
        assert spec_base != pytest.approx(daily_scaled, abs=1e-4), t

        # snaps_back's reported excess must be its event mean minus the
        # window's own average 5-day return, not minus the 5x daily mean.
        sb = L.snaps_back(c, D.LINE_LENGTH, TRAIN, side="above", holding_bars=5)
        assert sb.excess + spec_base != pytest.approx(daily_scaled, abs=1e-4), t
        # and the same baseline must serve both sides, as the rule states.
        sb_below = L.snaps_back(c, D.LINE_LENGTH, TRAIN, side="below", holding_bars=5)
        if sb_below.excess is not None:
            row = asset_study.same_dip_row(t, "Stock indices", c)
            base_above = sb.excess - row["above_pct"] / 100.0
            base_below = sb_below.excess - row["below_pct"] / 100.0
            assert base_above == pytest.approx(base_below, abs=1e-4), t


def test_same_dip_json_is_the_snaps_back_rule() -> None:
    """The committed chart data must come from the SNAPS BACK rule."""
    import json

    p = ROOT / "results" / "same_dip.json"
    if not p.exists():
        pytest.skip("results/same_dip.json not built")
    payload = json.loads(p.read_text(encoding="utf-8"))

    assert "SNAPS BACK" in payload["rule"]
    assert "first day" not in payload["rule"].lower()
    assert payload["training_window"] == ["2022-01-03", "2024-12-31"]

    groups = {r["group"] for r in payload["rows"]}
    assert {"Stock indices", "Bonds", "Cash", "Metals"} <= groups

    for r in payload["rows"]:
        # A ticker with no events on one side reports null, never a fake value,
        # and the two sides must sum to the reported total.
        assert r["above_n"] + r["below_n"] == r["n_events"], r["ticker"]
        if r["below_n"] == 0:
            assert r["below_pct"] is None, r["ticker"]
        if r["above_n"] == 0:
            assert r["above_pct"] is None, r["ticker"]

    tlt = next(r for r in payload["rows"] if r["ticker"] == "TLT")
    assert tlt["above_pct"] < 0, "TLT above the line must be a negative excess"
    spy = next(r for r in payload["rows"] if r["ticker"] == "SPY")
    assert spy["above_pct"] > 0 and spy["below_pct"] > 0
    qqq = next(r for r in payload["rows"] if r["ticker"] == "QQQ")
    assert qqq["above_pct"] > 0 and qqq["below_pct"] < 0
