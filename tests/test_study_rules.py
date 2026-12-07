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

The price fixture is a small, deterministic, in-memory set of series (a few
hundred bars, with the 200-day line's warm-up ending before the training
window, like the house settings), so every lock below runs on every
checkout, CI included, which never builds ``data/prices.parquet``. The one
check that genuinely needs the committed output reads ``results/spy_line.json``
and is skipped where it has not been built.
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

# SGOV is the monotonically rising cash-like series in the fixture: it has no
# downtrend day inside the training window, so it exercises the None
# (no measure) path of the annualized-return-of-days rule.
TICKERS = ("SPY", "QQQ", "GLD", "TLT", "SGOV")


def _walk(rng: np.random.Generator, n: int, drift: float, vol: float) -> np.ndarray:
    """Random walk with a slow sinusoidal regime: over the window the 200-day
    line flips between above and below the close many times, so both
    uptrend and downtrend days exist for these tickers."""
    t = np.arange(n)
    rets = (
        drift + vol * rng.standard_normal(n) + 0.004 * np.sin(2.0 * np.pi * t / 126.0)
    )
    rets[0] = 0.0
    return 100.0 * np.cumprod(1.0 + rets)


@pytest.fixture(scope="module")
def closes() -> dict[str, pd.Series]:
    """Deterministic in-memory prices, so these locks run on every checkout,
    CI included (CI has no data/prices.parquet). About 300 calendar days of
    warm-up precede the training window so the 200-day line is already valid
    on its first day, exactly as the frozen research data warms up."""
    idx = pd.bdate_range(TRAIN[0] - pd.Timedelta(days=300), str(TRAIN[1].date()))
    n = len(idx)

    out: dict[str, pd.Series] = {}
    for i, t in enumerate(("SPY", "QQQ", "GLD", "TLT")):
        rng = np.random.default_rng(1000 + i)
        out[t] = pd.Series(
            _walk(rng, n, drift=0.0003, vol=0.006 + 0.004 * i), index=idx, name=t
        )
    # monotonically rising cash-like series: no downtrend day in the window
    out["SGOV"] = pd.Series(
        100.0 * np.exp(0.00012 * np.arange(n)), index=idx, name="SGOV"
    )
    return out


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
    silent swap back.

    Patching `L.sma` alone would not isolate that call: `L.uptrend_days`
    also calls `sma` internally, so a reversion of just the line
    computation would still register on the patch. This test therefore
    stubs `L.uptrend_days` independently (recording its own call and
    returning an all-True sentinel) so any `sma` call recorded while
    `spy_line_row` runs can only be the line computation itself."""
    spy = closes[D.MARKET_TICKER]
    # expectations from the shared rule, computed before patching
    line = L.sma(spy, D.LINE_LENGTH)
    valid = line.notna()
    expected_line = [round(float(v), 2) for v in line[valid].to_list()]
    expected_close = [round(float(v), 2) for v in spy[valid].to_list()]
    in_train = pd.Series(
        (spy.index >= TRAIN[0]) & (spy.index <= TRAIN[1]), index=spy.index
    )
    n_valid = int(valid.sum())

    sma_calls: list[int] = []
    upt_calls: list[int] = []
    orig_sma = L.sma

    def sma_recorder(close: pd.Series, length: int) -> pd.Series:
        sma_calls.append(1)
        return orig_sma(close, length)

    def uptrend_sentinel(close: pd.Series, line_length: int) -> pd.Series[bool]:
        upt_calls.append(1)
        return pd.Series(True, index=close.index)

    monkeypatch.setattr(L, "sma", sma_recorder)
    monkeypatch.setattr(L, "uptrend_days", uptrend_sentinel)

    row = asset_study.spy_line_row(spy)

    # exactly one sma call, and it must be the line computation itself
    assert sma_calls == [1], "spy_line_row did not call labels.sma for the 200-day line"
    # the uptrend flag must have come from the shared function (the sentinel)
    assert upt_calls == [1]
    assert row["line"] == expected_line
    assert row["close"] == expected_close
    assert row["uptrend"] == [True] * n_valid
    assert row["downtrend_days_in_training"] == 0
    assert row["bars_in_training"] == int(in_train.sum())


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
