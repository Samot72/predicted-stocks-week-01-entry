"""Santa Drift Variance-Capped — strategy core for predicted-stocks-week-01.

Race: five NYSE sessions (Dec 23, 24 early close, 28, 29, 30), ranked by
annualized MPPM(gamma=10) over daily splits, ties on lower max drawdown.
Gamma=10 punishes variance hard (roughly mu - 4.5*sigma^2 per day), so this
strategy is built around three ideas:

1. Small, capped gross. At most 36% of equity is ever invested, split
   SPY 18% / AAPL 9% / NVDA 9%. A bad day for the basket (~-1.5%) costs the
   account about -0.54%, which gamma=10 forgives; a lottery-sized book
   would not be forgiven.
2. Trend gate, no catching knives. A name is bought only when it trades
   above both its session open and its prior close (full size), or above
   the prior close alone (half size). Below both: cash. In a holiday week
   with thin volume, standing aside on red names protects the left tail
   that MPPM prices most.
3. Tranches + half-carry. Entries are split 60/40 across the session
   (09:45 and 11:30 ET) to average the entry and avoid the opening
   auction noise; half the position is trimmed before the close so only
   half the book takes the overnight gap, and the final session flattens
   completely. A -1.5% intraday stop flattens a name for the day; a +2%
   intraday gain trims half to bank it.

Everything here is pure and deterministic: live_bot.py feeds it prices and
positions, and the self-test at the bottom pins the sizing/gate/MPPM maths.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, time

# --- Universe and caps (fractions of equity) -------------------------------
TARGET_WEIGHTS: dict[str, float] = {"SPY": 0.18, "AAPL": 0.09, "NVDA": 0.09}
GROSS_CAP = 0.36
MAX_SINGLE_ORDER_FRAC = 0.12
MIN_ORDER_NOTIONAL = 25.0  # dollars; below this a clip is not worth a fill

# --- Session calendar (America/New_York) -----------------------------------
# date -> (first tranche, second tranche, trim/flatten, is_final)
SESSIONS: dict[date, tuple[time, time, time, bool]] = {
    date(2026, 12, 23): (time(9, 45), time(11, 30), time(15, 40), False),
    date(2026, 12, 24): (time(9, 45), time(11, 0), time(12, 40), False),  # early close 13:00
    date(2026, 12, 28): (time(9, 45), time(11, 30), time(15, 40), False),
    date(2026, 12, 29): (time(9, 45), time(11, 30), time(15, 40), False),
    date(2026, 12, 30): (time(9, 45), time(11, 30), time(15, 40), True),
}
MARKET_OPEN = time(9, 30)

TRANCHE1_SHARE = 0.60
CARRY_SHARE = 0.50       # fraction kept overnight after the pre-close trim
STOP_PCT = -0.015        # intraday move vs session open that flattens a name
TAKE_PROFIT_PCT = 0.02   # intraday move vs session open that trims half


def drawdown_scale(equity: float, peak_equity: float) -> float:
    """Account-level brake: halve size at -1% from peak, quarter at -2%.

    Gamma=10 prices a deepening drawdown far above the forgone upside, so
    after a bad split the book de-risks instead of doubling down to catch
    up. Recovery back above -1% restores full size automatically.
    """
    if equity <= 0 or peak_equity <= 0:
        return 0.0
    dd = equity / peak_equity - 1.0
    if dd <= -0.02:
        return 0.25
    if dd <= -0.01:
        return 0.5
    return 1.0


@dataclass(frozen=True)
class Quote:
    symbol: str
    price: float
    session_open: float
    prior_close: float


def trend_factor(q: Quote) -> float:
    """1.0 above open+prior close, 0.5 above prior close only, else 0."""
    if q.price <= 0 or q.session_open <= 0 or q.prior_close <= 0:
        return 0.0
    above_open = q.price > q.session_open
    above_prior = q.price > q.prior_close
    if above_open and above_prior:
        return 1.0
    if above_prior:
        return 0.5
    return 0.0


def target_notional(symbol: str, equity: float, q: Quote) -> float:
    """Dollar target for one name after the trend gate and caps."""
    weight = TARGET_WEIGHTS.get(symbol, 0.0)
    return max(0.0, equity * weight * trend_factor(q))


def intraday_move(q: Quote) -> float:
    return (q.price / q.session_open - 1.0) if q.session_open > 0 else 0.0


def mppm_gamma10(daily_returns: list[float], rf: float = 0.0) -> float:
    """Annualized MPPM(gamma=10), 252 trading days, as scored by make.fun."""
    if not daily_returns:
        return 0.0
    if any(1.0 + r <= 0.0 for r in daily_returns):
        return -100.0  # ruin floor
    gamma = 10.0
    mean_g = sum(((1.0 + r) / (1.0 + rf)) ** (1.0 - gamma) for r in daily_returns) / len(daily_returns)
    return (252.0 / (1.0 - gamma)) * math.log(mean_g)


def planned_orders(
    stage: str,
    equity: float,
    quotes: dict[str, Quote],
    held_value: dict[str, float],
    stopped: set[str],
    is_final: bool,
    scale: float = 1.0,
) -> list[tuple[str, str, float]]:
    """Return (symbol, side, dollar_amount) clips for one stage.

    stage is 'tranche1', 'tranche2', 'trim', 'stop' or 'flatten'. Dollar
    amounts for sells are capped by the bot at the held quantity.
    """
    orders: list[tuple[str, str, float]] = []
    for symbol in TARGET_WEIGHTS:
        q = quotes.get(symbol)
        held = held_value.get(symbol, 0.0)
        if stage == "flatten" or (stage == "trim" and is_final):
            if held > 0:
                orders.append((symbol, "sell", held))
            continue
        if q is None:
            continue
        move = intraday_move(q)
        if stage == "stop":
            if held > 0 and (move <= STOP_PCT or symbol in stopped):
                orders.append((symbol, "sell", held))
            elif held > 0 and move >= TAKE_PROFIT_PCT:
                orders.append((symbol, "sell", held * 0.5))
            continue
        if symbol in stopped or move <= STOP_PCT:
            continue
        target = target_notional(symbol, equity, q) * scale
        if stage == "tranche1":
            want = target * TRANCHE1_SHARE
        elif stage == "tranche2":
            want = target
        elif stage == "trim":
            want = target * CARRY_SHARE
            if held - want >= MIN_ORDER_NOTIONAL:
                orders.append((symbol, "sell", held - want))
            continue
        else:
            continue
        delta = want - held
        if delta >= MIN_ORDER_NOTIONAL:
            orders.append((symbol, "buy", min(delta, equity * MAX_SINGLE_ORDER_FRAC)))
        elif delta <= -MIN_ORDER_NOTIONAL and stage == "tranche2":
            # Gate weakened between tranches: shed the excess, keep the rest.
            orders.append((symbol, "sell", -delta))
    return orders


def _self_test() -> None:
    up = Quote("SPY", 101.0, 100.5, 100.0)
    half = Quote("AAPL", 100.4, 100.8, 100.0)
    down = Quote("NVDA", 99.0, 100.5, 100.0)
    assert trend_factor(up) == 1.0 and trend_factor(half) == 0.5 and trend_factor(down) == 0.0
    assert abs(target_notional("SPY", 100_000, up) - 18_000) < 1e-6
    assert abs(sum(TARGET_WEIGHTS.values()) - GROSS_CAP) < 1e-9

    quotes = {"SPY": up, "AAPL": half, "NVDA": down}
    t1 = planned_orders("tranche1", 100_000, quotes, {}, set(), False)
    assert t1 == [("SPY", "buy", 10_800.0), ("AAPL", "buy", 2_700.0)], t1
    held = {"SPY": 10_800.0, "AAPL": 2_700.0}
    t2 = planned_orders("tranche2", 100_000, quotes, held, set(), False)
    assert t2 == [("SPY", "buy", 7_200.0), ("AAPL", "buy", 1_800.0)], t2
    trim = planned_orders("trim", 100_000, quotes, {"SPY": 18_000.0, "AAPL": 4_500.0}, set(), False)
    assert trim == [("SPY", "sell", 9_000.0), ("AAPL", "sell", 2_250.0)], trim
    flat = planned_orders("trim", 100_000, quotes, {"SPY": 9_000.0}, set(), True)
    assert flat == [("SPY", "sell", 9_000.0)], flat
    crash = Quote("SPY", 98.0, 100.0, 100.5)
    stop = planned_orders("stop", 100_000, {"SPY": crash}, {"SPY": 10_000.0}, set(), False)
    assert stop == [("SPY", "sell", 10_000.0)], stop

    assert abs(mppm_gamma10([0.0] * 5)) < 1e-12                      # cash par
    steady = mppm_gamma10([0.001] * 5)
    wild = mppm_gamma10([0.006, -0.004, 0.006, -0.004, 0.001])       # same mean, more variance
    assert steady > wild > 0, (steady, wild)
    assert mppm_gamma10([-1.0]) == -100.0
    assert drawdown_scale(100_000, 100_000) == 1.0
    assert drawdown_scale(98_900, 100_000) == 0.5
    assert drawdown_scale(97_900, 100_000) == 0.25
    braked = planned_orders("tranche1", 100_000, quotes, {}, set(), False, scale=0.5)
    assert braked == [("SPY", "buy", 5_400.0), ("AAPL", "buy", 1_350.0)], braked
    print(f"strategy self-test OK; steady +0.10%/day MPPM={steady:.4f}, wild same-mean MPPM={wild:.4f}")


if __name__ == "__main__":
    _self_test()
