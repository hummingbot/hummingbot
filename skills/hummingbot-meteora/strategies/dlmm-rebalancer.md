# DLMM rebalancer: a two-sided range that follows the price

**For:** a user who wants fee income on a pair they are happy to hold both sides of, and
who accepts that the bot will sell into rallies and buy into dips.

**Config:** `configs/dlmm_rebalancer.yml`. **Controller:** `meteora_lp_rebalancer`
(`references/controllers/meteora_lp_rebalancer.py`; its field reference is
`meteora_lp_rebalancer.md` beside it).

## What it does

1. Opens one position centred on the pool's price, `position_width_pct` wide, half base
   and half quote by value.
2. Earns fees while the price stays inside.
3. When the price moves `rebalance_threshold_pct` beyond a bound, the executor closes
   the position.
4. The controller opens a new one-sided position on the side the price left through,
   using the token it now holds.

## Sizing to the pool

| Setting | How to choose |
|---|---|
| `position_width_pct` | Total width. Must fit 70 bins: at most the "widest open" figure from `scripts/pool.py`. Narrower earns more per dollar and rebalances more often |
| `rebalance_threshold_pct` | How far out of range before closing. Too small churns on noise; a quarter to a half of the width is a reasonable start |
| `total_amount_quote` | Position value in quote. Keep at least 0.1 SOL free for rent and fees |
| `strategy_type` | `0` Spot by default. `1` Curve for pegged or very calm pairs |
| `autoswap` | `true` lets the controller swap to get both tokens for the first position. Swaps go to the routers in the client config's `solana_swap_providers` |
| `buy_price_min`, `sell_price_max` | Optional outer limits. Outside them the controller waits instead of chasing the price |

A width that costs more in rebalancing than it earns is the usual failure. Estimate
before running: take the pool's 24-hour fee-to-TVL ratio from `scripts/pools.py`,
multiply by how much narrower your range is than the pool's typical liquidity, and
compare with the cost of the rebalances you expect in a day (two transactions and one
swap each).

## Watch

- `status` in Hummingbot: executor state (`IN_RANGE`, `OUT_OF_RANGE`), fees, position
  bounds.
- `lphistory`: realised result per position, including rent paid and refunded.
- `scripts/positions.py <WALLET>`: the chain's view, including `inRange`.

## Stop when

- Rebalances per day exceed what fees cover. Widen the range or the threshold.
- The price trends one way for long. A rebalancer keeps converting into the falling
  token; set `buy_price_min` so it stops.
- The pool's volume drops. Yield follows volume, not TVL.

Stopping the bot closes the open position on chain.

## Meteora specifics

- Set `slippage_pct` (the config uses 0.5). Automatic widening does not yet trigger on
  Meteora slippage errors, so without it every executor starts at 0.05% and an open
  that fails on slippage keeps failing. The core `lp_rebalancer` has no such setting.
- Each position pays about 0.06 SOL rent and gets it back at close. Many small
  rebalances still pay network fees every time.
