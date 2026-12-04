# Meteora Pro Volatility: a tight range while the surcharge is high

**For:** an LP who wants to concentrate liquidity when the pool's volatility surcharge
makes swaps pay more, and step back when it calms.

**Controller:** `meteora_pro_volatility`. **Config:** `configs/meteora_pro_volatility.yml`
(`dry_run: true`).

## What it does

1. **Core.** One range `core_width_pct` either side of the price with `core_share_pct`
   of what is held, always on. Rebuilt around the price (one-sided if only one token is
   held) when the price leaves it by `out_of_range_pct`.
2. **Burst.** When the pool's volatility accumulator reaches `enter_ratio` of its
   maximum, the rest is added to the same position as a range `burst_width_pct` either
   side of the price. It is removed, with its fees, once the ratio is below
   `exit_ratio` or the price has left it.

The accumulator rises with swaps that move the price and decays when it is quiet; the
surcharge grows with its square. A pool without a dynamic fee is refused.

## Settings

| Setting | Default | How to choose |
|---|---|---|
| `core_width_pct`, `core_share_pct` | 2, 60 | |
| `burst_width_pct` | 0.2 | Tight ranges lose most in volatile markets: keep it small |
| `enter_ratio`, `exit_ratio` | 0.3, 0.1 | Of the accumulator's maximum; `scripts/check_config.py` prints the pool's current ratio |
| `out_of_range_pct` | 0.5 | |

## Tested

4 December 2026, fresh install on a mainnet fork with a throwaway wallet, with
`enter_ratio: 0.05` and `exit_ratio: 0.02`, through `hbot start`: core opened; burst
added at 11% of the maximum; removed with its fees when the price left it; `stop: true`
closed the position. No mainnet transaction.
