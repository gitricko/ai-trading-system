"""Tests that the study charts route their rules through the shared library.

After PR #7 fixed the Same Dip chart (it re-implemented the SNAPS BACK rule
locally), a sweep of the remaining study code in ``asset_study.py`` found two
more local re-implementations of rules ``src/labels.py`` already owns:

1. the annualized-return-of-days measures in the asset study (01_assets):
   ``trend_gap`` and ``ann_return_when_market_falls`` were computed by a
   local ``pct_change()`` mean times bars-per-year loop. That rule is
   ``labels.annualized_return_of_days`` (what "What words mean" in the house
   rules spells out), and it now delegates to it.
2. the 200-day line in the SPY line chart (03_spy_line): the rolling SMA was
   computed locally with ``close.rolling(200, min_periods=200).mean()``.
   That rule is ``labels.sma``, and it now delegates to it.

These tests pin each fixed study's output to the shared rule's output so a
silent re-implementation (or a quietly divergent local copy) fails CI, in
the style of ``tests/test_same_dip.py``. They pin the study *functions*, not
the committed ``results/`` numbers, because the research data can drift in
vintage between the data and a committed output file.
"""

from __future__ import annotations

import json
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

# includes SGOV to exercise the no-uptrend-day (None) path
TICKERS = ("SPY", "QQQ", "GLD", "TLT", "SGOV")


@pytest.fixture(scope="module")
def closes() -> dict[str, pd.Series]:
    path = ROOT / "data" / "prices.parquet"
    if not path.exists():
        pytest.skip(
            "research data (data/prices.parquet) not present in this environment"
        )
    stored = pd.read_parquet(path)
    return {c: stored[c].dropna() for c in stored.columns}


# ---------------------------------------------------------------------------
# 01_assets: the annualized-return-of-days measures
# ---------------------------------------------------------------------------


def test_ann_ret_is_labels_annualized_return_of_days(
    closes: dict[str, pd.Series],
) -> None:
    """`asset_study.ann_ret` must equal `labels.annualized_return_of_days` on
    the uptrend/downtrend day masks the trend-gap column is built from.
    The split comes from `labels.uptrend_days`. A local pct_change-mean loop
    re-implementing that rule must not be reintroduced."""
    for t in TICKERS:
        c = closes[t]
        in_w = (c.index >= TRAIN[0]) & (c.index <= TRAIN[1])
        up = L.uptrend_days(c, D.LINE_LENGTH).fillna(False)
        for mask in (in_w & up, in_w & ~up):
            assert asset_study.ann_ret(c, mask) == L.annualized_return_of_days(
                c, mask
            ), t


def test_market_down_return_is_labels_annualized_return_of_days(
    closes: dict[str, pd.Series],
) -> None:
    """`asset_study.ann_on_market_down` (the "return on the market's
    downtrend days" column, the 01_assets 'Mkt down' cell) must be the
    shared rule applied to the shared market-downtrend set:
    `labels.uptrend_days(SPY)` for the day labels,
    `labels.annualized_return_of_days` for the measure. It must not grow a
    local copy of either."""
    market = closes[D.MARKET_TICKER]
    mkt_down = asset_study.market_downtrend_days(market)

    for t in TICKERS:
        c = closes[t]
        in_w = (c.index >= TRAIN[0]) & (c.index <= TRAIN[1])
        m = pd.Series([d in mkt_down for d in c.index], index=c.index) & in_w
        assert asset_study.ann_on_market_down(c, mkt_down) == (
            L.annualized_return_of_days(c, m)
        ), t


def test_ann_ret_routes_through_the_shared_rule(
    closes: dict[str, pd.Series],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`asset_study.ann_ret` must *call* `labels.annualized_return_of_days`,
    not merely equal it. The old local loop produces the same numbers, so a
    numeric-equality test alone cannot catch a silent swap back; this one
    records the call and fails if the study grows a local copy again."""
    calls: list[int] = []
    orig = L.annualized_return_of_days

    def recorder(close: pd.Series, day_mask: pd.Series, **kw) -> float | None:
        calls.append(1)
        return orig(close, day_mask, **kw)

    monkeypatch.setattr(L, "annualized_return_of_days", recorder)
    c = closes["SPY"]
    in_w = (c.index >= TRAIN[0]) & (c.index <= TRAIN[1])
    up = L.uptrend_days(c, D.LINE_LENGTH).fillna(False)
    result = asset_study.ann_ret(c, in_w & up)
    assert calls, "ann_ret did not call labels.annualized_return_of_days"
    assert result == orig(c, in_w & up)


# ---------------------------------------------------------------------------
# 03_spy_line: the 200-day line and the uptrend flag
# ---------------------------------------------------------------------------


def test_spy_line_row_is_labels_sma_and_uptrend_days(
    closes: dict[str, pd.Series],
) -> None:
    """`asset_study.spy_line_row` (the 03_spy_line chart data) must build its
    200-day line from `labels.sma` and its uptrend flag from
    `labels.uptrend_days`. The pre-fix code computed the line locally with
    `close.rolling(200, min_periods=200).mean()`; this test fails if that
    local copy comes back and the numbers stop matching the shared rule."""
    spy = closes[D.MARKET_TICKER]
    row = asset_study.spy_line_row(spy)

    line = L.sma(spy, D.LINE_LENGTH)
    up = L.uptrend_days(spy, D.LINE_LENGTH).fillna(False)
    valid = line.notna()
    in_train = pd.Series(
        (spy.index >= TRAIN[0]) & (spy.index <= TRAIN[1]), index=spy.index
    )

    assert row["line"] == [round(float(v), 2) for v in line[valid].to_list()]
    assert row["close"] == [round(float(v), 2) for v in spy[valid].to_list()]
    assert row["uptrend"] == [bool(b) for b in up[valid].to_list()]
    assert row["in_training"] == [bool(b) for b in in_train[valid].to_list()]
    assert row["training_window"] == [str(TRAIN[0].date()), str(TRAIN[1].date())]
    assert row["bars_in_training"] == int(in_train.sum())
    assert row["downtrend_days_in_training"] == int((in_train & ~up).sum())


def test_spy_line_row_routes_through_the_shared_rule(
    closes: dict[str, pd.Series],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`asset_study.spy_line_row` must *call* `labels.sma` for the 200-day
    line, not merely equal it. The old local `rolling(200).mean()` produces
    the same numbers, so a numeric-equality test alone cannot catch a
    silent swap back; this one records the call and fails if the study
    grows a local copy again."""
    calls: list[int] = []
    orig_sma = L.sma

    def recorder(close: pd.Series, length: int) -> pd.Series:
        calls.append(1)
        return orig_sma(close, length)

    monkeypatch.setattr(L, "sma", recorder)
    # spy_line_row's own call is the one being pinned; the shared
    # uptrend_days call goes through the original sma underneath it
    spy = closes[D.MARKET_TICKER]
    row = asset_study.spy_line_row(spy)
    assert calls, "spy_line_row did not call labels.sma for the 200-day line"
    assert row["line"] == [
        round(float(v), 2)
        for v in orig_sma(spy, D.LINE_LENGTH)[
            orig_sma(spy, D.LINE_LENGTH).notna()
        ].to_list()
    ]


def test_spy_line_json_is_the_shared_sma() -> None:
    """The committed chart data must still carry the 200-day-line rule's
    shape: one line value per dated row, all finite, over the training
    window bounds from the house settings."""
    p = ROOT / "results" / "spy_line.json"
    if not p.exists():
        pytest.skip("results/spy_line.json not built")
    payload = json.loads(p.read_text(encoding="utf-8"))
    assert payload["training_window"] == [
        str(TRAIN[0].date()),
        str(TRAIN[1].date()),
    ]
    assert len(payload["line"]) == len(payload["dates"])
    assert all(np.isfinite(x) for x in payload["line"])
    # the line is a 200-bar moving average of the close, not the close
    # itself re-plotted: it must differ from the close series somewhere.
    assert not np.allclose(payload["close"], payload["line"])
