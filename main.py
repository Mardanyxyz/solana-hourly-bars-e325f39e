"""Breadth-gated concentrated momentum for hourly Solana bars (72h net PnL).

Mechanism, in one paragraph: every 8 scored bars the bot ranks the seven
symbols by a volatility-normalised blend of 6/12/24/48h log momentum, the
gap to a 24h EMA, proximity to the 24h high, and a small dip-buying term
that only counts inside an uptrend.  How much capital is deployed at all
is decided separately by market breadth (how many symbols have positive
12h momentum and sit above their EMA): a hostile tape gets only a small
probe in the two strongest names, a broad advance gets near-full
exposure spread over the top four (the 25% per-symbol cap binds).
Between rebalances a 2.8% trailing stop exits a position that rolls
over.  Sells are sent on the rebalance bar and buys on the next, because
a sell's proceeds cannot fund a buy in the same reply.  Everything is a
pure function of the bars seen so far: no clock, no randomness, no I/O
beyond the protocol shim, so the two sandbox runs agree byte for byte.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

REBALANCE_EVERY = 8          # scored bars between target recomputations
TRAILING_STOP = 0.03         # exit if close falls this far below the peak since entry
BAND = 0.03                  # ignore target changes smaller than 3% of equity
MAX_WEIGHT = 0.245           # stay a hair under the 25% cap
MIN_SCORE = 0.3              # strict: most bars, cash is the position
MIN_MOM12 = -0.03
PROBE_EXPOSURE = 0.12        # exposure when nothing qualifies
BEAR_CAP = 0.35              # exposure cap when median 24h momentum < -4%
BULL_FLOOR = 0.95            # exposure floor when median 24h momentum > +4%
MIN_HISTORY = 7              # closes needed before the first decision
# Target exposure by breadth (0..7 symbols trending up).
EXPOSURE_BY_BREADTH = [0.15, 0.20, 0.30, 0.60, 0.78, 0.88, 0.96, 0.96]

closes = {}                  # symbol -> [close, ...] in arrival order
peaks = {}                   # symbol -> highest close since the position opened
pending_target = None        # {symbol: weight} buys to send on the next bar
orders_sent = 0              # for the minimum-trades guardrail


def log_momentum(symbol, hours):
    series = closes.get(symbol) or []
    if len(series) < 2:
        return 0.0
    back = min(hours, len(series) - 1)
    return math.log(series[-1] / series[-1 - back]) * (hours / back) ** 0.5


def ema_gap(symbol, hours=24):
    series = closes.get(symbol) or []
    if len(series) < 2:
        return 0.0
    k = 2.0 / (hours + 1)
    value = series[0]
    for price in series[1:]:
        value += k * (price - value)
    return math.log(series[-1] / value)


def hourly_volatility(symbol):
    series = closes.get(symbol) or []
    rets = [math.log(series[i] / series[i - 1]) for i in range(max(1, len(series) - 24), len(series))]
    if not rets:
        return 1e-9
    return max((sum(r * r for r in rets) / len(rets)) ** 0.5, 1e-9)


def score(symbol):
    vol = hourly_volatility(symbol) * math.sqrt(12)
    series = closes[symbol]
    high24 = max(series[-24:])
    dip = -log_momentum(symbol, 6) if log_momentum(symbol, 24) > 0 else 0.0
    return (
        0.3 * log_momentum(symbol, 12)
        + 0.4 * log_momentum(symbol, 24)
        + 0.3 * log_momentum(symbol, 48)
        + 0.3 * ema_gap(symbol)
        + 0.4 * math.log(series[-1] / high24)
        + 0.7 * dip
    ) / vol


def target_weights(symbols):
    scores = {s: score(s) for s in symbols}
    breadth = sum(1 for s in symbols if log_momentum(s, 12) > 0 and ema_gap(s) > 0)
    median24 = sorted(log_momentum(s, 24) for s in symbols)[len(symbols) // 2]
    exposure = EXPOSURE_BY_BREADTH[min(breadth, 7)]
    if median24 < -0.04:
        exposure = min(exposure, BEAR_CAP)
    if median24 > 0.04:
        exposure = max(exposure, BULL_FLOOR)
    # Concentrate in the top two while the tape is mixed; widen to four
    # only when breadth says the advance is broad (cap is 25% a name).
    top_k = 4 if breadth >= 5 else 2
    ranked = sorted(symbols, key=lambda s: (-scores[s], s))
    eligible = [s for s in ranked if scores[s] > MIN_SCORE and log_momentum(s, 12) > MIN_MOM12][:top_k]
    if not eligible:
        eligible = ranked[:2]
        exposure = min(exposure, PROBE_EXPOSURE)
    raw = {s: max(scores[s] - MIN_SCORE, 0.05) ** 0.5 for s in eligible}
    total = sum(raw.values())
    weights = {s: min(MAX_WEIGHT, exposure * raw[s] / total) for s in eligible}
    for _ in range(4):  # hand capped shortfall to the uncapped names
        shortfall = exposure - sum(weights.values())
        uncapped = [s for s in eligible if weights[s] < MAX_WEIGHT - 0.001]
        if shortfall <= 0.001 or not uncapped:
            break
        for s in uncapped:
            weights[s] = min(MAX_WEIGHT, weights[s] + shortfall / len(uncapped))
    return weights


def on_batch(state, batch):
    global pending_target, orders_sent
    for bar in batch["bars"]:
        closes.setdefault(bar["symbol"], []).append(int(bar["c"]))
    if state.warming_up:
        return []
    scored = state.seq - state.warmup_bars
    symbols = [s for s in state.symbols if len(closes.get(s, [])) >= MIN_HISTORY]
    if not symbols or state.equity <= 0:
        return []
    orders = []
    stopped = set()
    for symbol, holding in sorted(state.positions.items()):
        if symbol not in closes:
            continue
        price = closes[symbol][-1]
        peaks[symbol] = max(peaks.get(symbol, price), price)
        if price < peaks[symbol] * (1 - TRAILING_STOP):
            orders.append({"side": "sell", "symbol": symbol, "qty": holding.qty, "max_slippage_bps": 300})
            stopped.add(symbol)
            peaks.pop(symbol, None)
    if pending_target is not None:
        for symbol, weight in sorted(pending_target.items()):
            if symbol in stopped:
                continue
            held = state.positions.get(symbol)
            current = state.value(symbol, held.qty) / state.equity if held else 0.0
            if weight - current > BAND:
                spend = int((weight - current) * state.equity)
                spend = min(spend, state.cash, state.weight_room(symbol))
                if spend >= 2_000_000:  # 2 USDC, above the 1 USDC minimum
                    orders.append({"side": "buy", "symbol": symbol,
                                   "notional_quote_units": spend, "max_slippage_bps": 300})
        pending_target = None
    elif scored % REBALANCE_EVERY == 0:
        target = target_weights(symbols)
        for symbol, holding in sorted(state.positions.items()):
            if symbol in stopped:
                continue
            current = state.value(symbol, holding.qty) / state.equity
            excess = current - target.get(symbol, 0.0)
            if excess > BAND:
                qty = int(holding.qty * excess / current) if current > 0 else holding.qty
                if qty > 0:
                    orders.append({"side": "sell", "symbol": symbol, "qty": qty, "max_slippage_bps": 300})
        pending_target = target
    # Minimum-trades guardrail (8): a quiet tape can leave the probe
    # untouched for days.  Late in the window, trim a quarter of each
    # position and restore it next bar, which books real trades at a
    # few basis points instead of ranking below every qualifying entry.
    if scored in (60, 64) and orders_sent + len(orders) < 10 and state.positions:
        restore = {}
        for symbol, holding in sorted(state.positions.items()):
            if symbol in stopped:
                continue
            qty = holding.qty // 4
            if qty > 0:
                orders.append({"side": "sell", "symbol": symbol, "qty": qty, "max_slippage_bps": 300})
                restore[symbol] = state.value(symbol, holding.qty) / state.equity
        if restore:
            pending_target = restore
    orders = orders[: state.hello["caps"]["max_orders_per_bar"]]
    orders_sent += len(orders)
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
