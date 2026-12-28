#!/usr/bin/env python3
"""Regime-Gated Relative-Strength Rotation (RGRSR) for agent-fun/bars-replay/v1.

Idea, in one paragraph: on 1h Solana bars the cross-section is one beta trade
wearing seven tickers, so this bot never asks "is this coin going up?" in
isolation. Every bar it ranks the universe by volatility-normalised momentum
(6h and 18h return divided by ATR, so a quiet SOL grind can outrank a noisy
memecoin spike), reads the broad regime from the median 18h momentum, and
only buys the top names when their normalised score clears a bar that rises
as the regime worsens. Positions are sized inverse to ATR (capped by the
25% weight rule), and every holding carries an ATR trailing stop plus a
momentum-rollover exit, so a failed breakout is cut in hours rather than
ridden down. If nothing qualifies for a long stretch, a small "probe" sleeve
buys the single strongest name so the book always learns (and always clears
the minimum-trade guardrail) without betting the account on a downtrend.

Deterministic: no clock, no randomness, no network, no environment reads.
Only bars already received are used; orders fill at the next bar's open.
"""
import json
import math
import sys

# --- strategy constants (v3; v1 churned, v2's tight trailing stop bought
# momentum peaks and sold the first dip -- it lost even on a mirrored
# uptrend. v3 is a regime allocation with rank hysteresis instead: hold the
# top-ranked names at a tier-sized weight while they stay near the top, and
# exit only on rank collapse, a broken slow trend, or a wide peak give-back) ---
FAST = 6            # fast momentum lookback (bars)
SLOW = 18           # slow momentum / regime lookback (bars)
ATR_N = 14          # ATR lookback (bars)
MIN_BARS = 10       # bars of history before the first decision
MAX_POSITIONS = 4
BASE_WEIGHT = 0.22  # fraction of equity per position before vol scaling
SCORE_MIN = 0.80    # normalised-momentum entry bar in a neutral regime
TRAIL_ATR = 6.0     # wide give-back stop, in ATRs from the peak close
HARD_ATR = 4.5      # hard stop distance, in ATRs below the entry close
MAX_HOLD = 60       # bars; stale positions are recycled
COOLDOWN = 4        # bars to sit out a symbol after exiting it
PROBE_AFTER = 16    # tradable bars with no entry before a probe buy
PROBE_WEIGHT = 0.08
MAX_NEW_PER_BAR = 2  # stagger entries; four same-bar buys are one beta bet
RANK_SLACK = 3      # a holding may slip this far past the target rank
BUY_SLIP_BPS = 180  # refuse fills that gap too far from the decision close
SELL_SLIP_BPS = 400  # exits should fill even into a falling open


class Symbol:
    __slots__ = ("closes", "highs", "lows", "entry_close", "entry_seq",
                 "peak_close", "entry_atr", "cooldown_until", "pending", "probe")

    def __init__(self):
        self.closes = []
        self.highs = []
        self.lows = []
        self.entry_close = None
        self.entry_seq = -1
        self.peak_close = None
        self.entry_atr = None
        self.cooldown_until = -1
        self.pending = False
        self.probe = False


def atr_pct(sym):
    """Mean true range over the last ATR_N bars, as a fraction of price."""
    n = len(sym.closes)
    if n < 3:
        return None
    span = min(ATR_N, n - 1)
    total = 0.0
    for i in range(n - span, n):
        prev = sym.closes[i - 1]
        tr = max(sym.highs[i] - sym.lows[i],
                 abs(sym.highs[i] - prev), abs(sym.lows[i] - prev))
        total += tr / prev
    return total / span


def momentum(sym, lookback):
    n = len(sym.closes)
    if n <= lookback:
        return None
    return sym.closes[-1] / sym.closes[-1 - lookback] - 1.0


def efficiency(sym, lookback):
    """|net move| / sum |bar moves|: 1 = clean trend, 0 = pure chop."""
    n = len(sym.closes)
    if n <= lookback:
        return 0.0
    path = sum(abs(sym.closes[i] / sym.closes[i - 1] - 1.0)
               for i in range(n - lookback, n))
    if path <= 0:
        return 0.0
    return abs(momentum(sym, lookback)) / path


def score(sym):
    """Volatility-normalised relative-strength score, or None if unready."""
    a = atr_pct(sym)
    fast = momentum(sym, FAST)
    slow = momentum(sym, min(SLOW, len(sym.closes) - 1))
    if a is None or a <= 0 or fast is None or slow is None:
        return None
    z_fast = fast / (a * math.sqrt(FAST))
    z_slow = slow / (a * math.sqrt(min(SLOW, len(sym.closes) - 1)))
    # Slow-weighted (the 6h print is mostly noise at this horizon), with a
    # chop discount: a move that zig-zagged to get here is worth less.
    return (0.40 * z_fast + 0.60 * z_slow) * (0.55 + 0.45 * efficiency(sym, FAST))


def median(values):
    vals = sorted(values)
    m = len(vals)
    if m == 0:
        return 0.0
    return vals[m // 2] if m % 2 else 0.5 * (vals[m // 2 - 1] + vals[m // 2])


def main():
    hello = None
    symbols = {}
    order_no = 0
    last_entry_seq = -10 ** 9
    tradable_bars = 0
    entries_sent = 0

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            hello = msg
            for s in hello["symbols"]:
                symbols[s["symbol"]] = Symbol()
            continue
        if kind == "done":
            return
        if kind != "batch" or hello is None:
            continue

        seq = msg["seq"]
        warmup = hello.get("warmup_bars", 0)
        account = msg["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        held = {p["symbol"]: int(p["qty"]) for p in account["positions"]}

        for bar in msg["bars"]:
            sym = symbols.setdefault(bar["symbol"], Symbol())
            sym.closes.append(int(bar["c"]))
            sym.highs.append(int(bar["h"]))
            sym.lows.append(int(bar["l"]))

        orders = []

        def emit(order):
            nonlocal order_no
            order_no += 1
            order["client_id"] = "o%d" % order_no
            orders.append(order)

        if seq >= warmup:
            tradable_bars += 1
            # Reconcile bookkeeping with what the account actually holds:
            # a pending buy that never became a position was rejected.
            for name, sym in symbols.items():
                if name in held:
                    sym.pending = False
                    if sym.entry_close is None and sym.closes:
                        sym.entry_close = sym.closes[-1]
                        sym.entry_seq = seq
                        sym.peak_close = sym.closes[-1]
                        sym.entry_atr = atr_pct(sym) or 0.01
                    if sym.closes:
                        sym.peak_close = max(sym.peak_close or 0, sym.closes[-1])
                elif sym.entry_close is not None and not sym.pending:
                    sym.entry_close = None
                    sym.peak_close = None
                elif sym.pending and seq > sym.entry_seq:
                    sym.pending = False
                    sym.entry_close = None
                    sym.peak_close = None
                    sym.cooldown_until = seq + COOLDOWN

            # --- regime + full-universe ranking (holdings included) ---
            slow_moms = [m for m in (momentum(s, min(SLOW, len(s.closes) - 1))
                                     for s in symbols.values()
                                     if len(s.closes) > MIN_BARS) if m is not None]
            regime = median(slow_moms)
            breadth = (sum(1 for m in slow_moms if m > 0) / len(slow_moms)
                       if slow_moms else 0.0)
            # Regime tiers. Beating a fully-invested baseline in an uptrend
            # needs near-full exposure to the strongest names; in a broad
            # downtrend the same exposure is just a slower way to lose, so
            # the book shrinks to small, high-conviction slots.
            if regime > 0.012 and breadth >= 0.7:
                tier_pos, regime_scale, bar = 4, 1.20, 0.0
            elif regime > 0:
                tier_pos, regime_scale, bar = 3, 1.0, 0.35
            elif regime < -0.015 or breadth <= 0.3:
                tier_pos, regime_scale, bar = 2, 0.50, SCORE_MIN + 0.40
            else:
                tier_pos, regime_scale, bar = 2, 0.75, SCORE_MIN

            all_ranked = []
            for name, sym in symbols.items():
                if len(sym.closes) < MIN_BARS:
                    continue
                sc = score(sym)
                if sc is not None:
                    all_ranked.append((sc, name))
            all_ranked.sort(reverse=True)
            rank_of = {name: i for i, (_, name) in enumerate(all_ranked)}

            # --- exits: rank collapse, broken slow trend, wide stops ---
            # Hysteresis is the point: a holding that slips one rank on a
            # noisy bar is kept, so the book does not pay fees to churn
            # between near-identical beta names.
            for name in sorted(held):
                sym = symbols[name]
                if not sym.closes or sym.entry_close is None:
                    continue
                close = sym.closes[-1]
                a = atr_pct(sym) or sym.entry_atr or 0.01
                slow = momentum(sym, min(SLOW, len(sym.closes) - 1)) or 0.0
                reason = None
                if close <= sym.peak_close * (1.0 - TRAIL_ATR * a):
                    reason = "give-back"
                elif close <= sym.entry_close * (1.0 - HARD_ATR * (sym.entry_atr or a)):
                    reason = "hard"
                elif rank_of.get(name, 99) > tier_pos + RANK_SLACK and slow < 0:
                    reason = "rank-collapse"
                elif slow < -0.035:
                    reason = "trend-broken"
                elif sym.probe and seq - sym.entry_seq >= 8:
                    reason = "probe-done"
                elif seq - sym.entry_seq >= MAX_HOLD:
                    reason = "stale"
                if reason:
                    emit({"side": "sell", "symbol": name, "qty": str(held[name]),
                          "max_slippage_bps": SELL_SLIP_BPS})
                    sym.entry_close = None
                    sym.peak_close = None
                    sym.cooldown_until = seq + COOLDOWN

            ranked = [(sc, name) for sc, name in all_ranked
                      if name not in held and not symbols[name].pending
                      and seq >= symbols[name].cooldown_until]

            open_slots = min(MAX_POSITIONS, tier_pos) - len(
                [n for n in held if all(o["symbol"] != n for o in orders)])
            if tradable_bars >= 40 and entries_sent * 2 < 8 and len(held) < MAX_POSITIONS:
                open_slots = max(open_slots, 1)
            spent = 0
            new_this_bar = 0
            # Activity floor: the guardrail needs >=8 trades, so late in a
            # quiet window a probe fires regardless of score.
            urgent = tradable_bars >= 40 and entries_sent * 2 < 8
            probe = (urgent or tradable_bars - max(0, last_entry_seq - warmup) > PROBE_AFTER)
            max_new = 4 if tier_pos >= 4 else MAX_NEW_PER_BAR
            for sc, name in ranked:
                if (open_slots <= 0 or new_this_bar >= max_new
                        or len(orders) >= hello["caps"]["max_orders_per_bar"]):
                    break
                is_probe = probe and sc == ranked[0][0] and (sc > 0.1 or urgent)
                if sc < bar and not is_probe:
                    continue
                sym0 = symbols[name]
                if not is_probe:
                    # Only a broken slow trend vetoes an entry; requiring a
                    # fresh fast-momentum peak as well just buys local tops.
                    slow0 = momentum(sym0, min(SLOW, len(sym0.closes) - 1)) or 0.0
                    if slow0 < -0.01:
                        continue
                sym = symbols[name]
                a = atr_pct(sym) or 0.01
                if tier_pos >= 4:
                    # Confirmed uptrend: flat near-cap weight. Vol-scaling
                    # the memecoins down here is exactly how a book ends up
                    # 60% invested while the baseline is 100% in.
                    weight = 0.24
                elif regime > 0:
                    weight = 0.22 * min(1.15, max(0.70, 0.009 / a))
                else:
                    weight = BASE_WEIGHT * regime_scale
                    weight *= min(1.30, max(0.60, 0.009 / a))
                if is_probe and sc < bar:
                    weight = min(weight, PROBE_WEIGHT)
                weight = min(weight, 0.24)
                notional = int(equity * weight)
                notional = min(notional, cash - spent)
                if notional < int(hello["fees"]["min_notional_quote_units"]):
                    continue
                emit({"side": "buy", "symbol": name,
                      "notional_quote_units": str(notional),
                      "max_slippage_bps": BUY_SLIP_BPS})
                spent += notional
                open_slots -= 1
                new_this_bar += 1
                entries_sent += 1
                last_entry_seq = seq
                sym.pending = True
                sym.probe = bool(is_probe and sc < bar)
                sym.entry_close = sym.closes[-1]
                sym.entry_seq = seq
                sym.peak_close = sym.closes[-1]
                sym.entry_atr = a
                if is_probe:
                    break

        sys.stdout.write(json.dumps(
            {"type": "reply", "seq": seq, "orders": orders},
            separators=(",", ":")) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
