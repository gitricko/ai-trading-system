# Same dip — why the dashboard chart did not match the course chart

## Symptom

Dashboard section **04_same_dip** drew RSI(2)-dip excess returns that only looked
right for SPY (+0.728% / +0.659% versus the course's roughly +0.68% / +0.61%).
QQQ, IWM, TLT, GLD and SLV were wildly off, and our chart included SLV where the
course's chart included BIL.

## Root cause

`asset_study.py` was computing the same-dip chart with its **own bespoke rule**
instead of the one `src/labels.py` already defines. Three things were different:

1. **Event set** — we counted only the *first day of a run* of consecutive days
   with RSI(2) below 10, treating a multi-day dip as one event. The course's
   chart is the **SNAPS BACK** event set from `docs/prompt-1-logic.md`: every
   qualifying close is kept, but a close is skipped when it comes fewer than
   **5 days** after the last kept event.
2. **Baseline** — we subtracted `mean(daily return over the window) x 5`. The
   spec subtracts the **average of every 5-day return inside the window**
   (close-to-close over 5 bars), which is not the same number: compounding
   and gaps make the two differ by roughly 0.01pp on SPY and more elsewhere.
3. **Window edge** — the spec drops events whose next 5 days run past the end of
   the training window. Our loop did not, so the newest dips in the window were
   contributing a 5-day return that did not yet exist.

That combination is what produced the "SPY looks close, everything else looks
broken" pattern: SPY's own runs happen to be dense and short, so the first-day
rule and the 5-day-gap rule nearly coincide; the bond, metal and small-cap
tickers have sparse, long dip runs where the two rules diverge sharply.

The single-source rule in `AGENTS.md` ("the backtest and the bot import the same
signal code from `src/signals.py`") was being broken in spirit here: `labels.py`
already contained exactly the rule the chart needed, and `asset_study.py` had
re-implemented a different one. The fix makes the study **use**
`labels.snaps_back()` rather than re-implement the event rule.

## Fix

- `asset_study.py` — the same-dip row now calls `L.snaps_back()` once per side
  (`holding_bars=5`, `side="above"` / `"below"`) and reports its `excess` and
  `events`. The bespoke loop, its `base5` daily-mean baseline and its
  first-day-of-run filter are gone. `same_dip_row` was hoisted to module level so
  the tests exercise the real code path.
- `results/same_dip.json` — regenerated with the rule above, and its `rule`
  string now names the SNAPS BACK event set so the JSON is self-describing.
- `dashboard/sections/04_same_dip.html` — the subtitle and bar hover text now
  describe the real rule (5-day gap, next 5 days inside the window, baseline =
  average of every 5-day return in the window).
- `tests/test_same_dip.py` — new: locks the row to `labels.snaps_back` on each
  side, checks the numbers against the course chart, and proves the old
  first-day-of-run rule would fail. Reverting `asset_study.py` to the old rule
  fails 4 of the 6 tests.

## Result

Excess return, training window 2022-01-03 to 2024-12-31 (percent):

| ticker | above the line (dips) | below the line (dips) |
|--------|----------------------|-----------------------|
| SPY    | +0.694 (25)           | +0.610 (18)           |
| QQQ    | +0.662 (23)           | −0.829 (17)           |
| IWM    | +0.106 (17)           | −0.527 (22)           |
| DIA    | +0.319 (31)           | −0.973 (14)           |
| TLT    | −0.164 (9)            | +0.023 (43)           |
| IEF    | +0.037 (15)           | +0.023 (36)           |
| SHY    | +0.110 (14)           | −0.034 (22)           |
| SGOV   | −0.054 (6)            | — (0)                 |
| GLD    | +0.015 (26)           | −0.344 (16)           |
| SLV    | −1.019 (23)           | +0.544 (28)           |

Against the course chart (its own values, read off its bars) the worst-ticker
gap shrinks from ~0.46pp to ~0.02pp, and every ticker now agrees to within a
rounding tick.

## Known residual (~0.01–0.02pp)

The remaining difference is a **data-vintage** difference, not a rule
difference: the course's bars were downloaded on a different day from ours, and
Yahoo's `Adj Close` for ETF dividend adjustments drifts by small fractions of a
percent as new rows are added. The nine tickers the course plots (it uses BIL
and has no SGOV or SLV) also differ from the house ticker list, and
`AGENTS.md` forbids changing the study ticker list to match a video. So the
residual is documented, not tuned away, and no fudge factor was introduced.