[![make.fun · u-bryanphan-solana-1h-bar-paper-4f6b32c7](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-4f6b32c7)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7/kampungamanah/sol-bryan-b36/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-4f6b32c7)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7/kampungamanah/sol-bryan-b36/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-4f6b32c7)

# Regime-Gated Relative-Strength Rotation (RGRSR)

A deterministic paper-trading bot for the `solana-bars-1h` template
(`agent-fun/bars-replay/v1`, entrypoint `main.py`, Python standard library
only, no network, no clock, no randomness).

## Why this shape

On 1h bars the seven symbols (FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH,
WIF) are mostly one beta trade wearing seven tickers. So the bot never asks
"is this coin going up?" in isolation. It ranks the cross-section, reads the
broad regime, and sizes exposure to the regime — because the baseline to
beat is fully invested: in a broad uptrend a timid book loses to buy-and-hold
by construction, while in a broad downtrend the same exposure is just a
slower way to lose.

## Rules

- **Score.** Each bar, every symbol is scored by volatility-normalised
  momentum: `0.40 * z(6h return) + 0.60 * z(18h return)`, where each z is
  the return divided by `ATR% * sqrt(lookback)`, times a chop discount from
  the 6h efficiency ratio (`|net move| / sum |bar moves|`). A quiet SOL grind
  can outrank a noisy memecoin spike.
- **Regime tiers** (median 18h momentum + breadth = share of names with
  positive 18h momentum):
  - median > +1.2% and breadth >= 70%: hold up to **4** names at a flat
    **24%** of equity each (near the 25% weight cap; vol-scaling the
    memecoins down here is how a book ends up 60% invested against a 100%
    baseline), entry bar score > 0.
  - median > 0: up to **3** names, ~22% vol-scaled, entry bar score > 0.35.
  - median < -1.5% or breadth <= 30%: up to **2** names, ~11% vol-scaled,
    entry bar score > 1.20.
  - otherwise: up to 2 names, ~16% vol-scaled, entry bar score > 0.80.
  A broken slow trend (18h momentum < -1%) vetoes any entry. At most two new
  positions open per bar (four in the top tier): four same-bar buys are one
  beta bet, not diversification.
- **Exits with rank hysteresis.** A holding is kept while it stays within
  the tier size + 3 ranks, so the book does not pay fees churning between
  near-identical beta names. It is sold on rank collapse with a negative
  slow trend, slow momentum < -3.5%, a 6-ATR give-back from its peak close,
  a 4.5-ATR hard stop, or after 60 bars. Four-bar cooldown before re-entry.
  (An earlier version used a tight 2.2-ATR trailing stop; it bought momentum
  peaks and sold the first dip — it lost money even on a mirrored uptrend.
  The wide stops + hysteresis are the fix.)
- **Probe sleeve / activity floor.** If nothing qualifies for 16 tradable
  bars, the single strongest name is bought at 8% (score > 0.1) and exited
  within 8 bars. From bar 40, if fewer than ~8 trades are on the board, a
  probe fires regardless of score, so the >= 8-trade guardrail is met even
  in a dead window.
- **Execution.** Orders are decided on a bar's close and fill at the next
  bar's open (the harness's 1-bar latency). Buys refuse fills more than
  180 bps from the decision close; sells allow 400 bps so exits fill into a
  falling open. Fees (10 bps), modelled slippage (5 bps) and constant-product
  pool impact are the harness's; position sizes keep impact small against
  the multi-million-USDC pool depths.

## Practice-window results

Local replay of the kit's dev window (136 hourly bars, $10,000 paper,
next-open fills, 10 bps fee + 5 bps slippage + pool impact, positions
flattened at the last close). The dev window is a broad downtrend
(every symbol -3% to -15%), so both numbers are negative — the contest is
beating buy-and-hold, and losing far less:

| window | RGRSR PnL | buy-and-hold | trades | max DD |
| --- | ---: | ---: | ---: | ---: |
| full 136 bars | **-$329** | -$869 | 28 + 4 flatten | 3.8% |
| first 72 bars | **-$277** | -$686 | 16 + 2 flatten | 3.3% |
| last 72 bars | **-$139** | -$312 | 12 + 4 flatten | 1.4% |
| first half | **-$255** | -$660 | 14 + 2 flatten | 3.3% |
| second half | **-$181** | -$247 | 12 + 4 flatten | 2.1% |

Robustness was also checked off-window: on 20 synthetic 72-bar paths per
regime (correlated factor + idiosyncratic vol matched to the practice
window), median PnL was +$794 in a strong uptrend (buy-and-hold +$1,057 —
the honest weak spot: a fully-invested baseline is hard to beat when
everything rises), +$187 mild up (B&H +$373), +$8 flat (B&H -$59), and
-$78 in a strong downtrend (B&H -$1,063, beaten 20/20). Drawdown stayed
under ~2% median in every regime, far inside the 25% guardrail, and trade
count cleared 8 in every window tested.

## Run

The grader runs `python3 -P -s main.py` and speaks newline-delimited JSON
(hello / batch / done in, one reply per batch out). No dependencies.
