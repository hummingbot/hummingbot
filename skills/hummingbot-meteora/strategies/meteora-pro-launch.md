# Meteora Pro Launch: provide liquidity while the fee is high

**For:** an LP who wants to be in a new pool while its launch fee is high and leave as
the fee decays.

**Controller:** `meteora_pro_launch`. **Config:** `configs/meteora_pro_launch.yml`
(`dry_run: true`). The sample names the main SOL-USDC pool, whose fee is 0.04%:
replace it with a launch pool.

## What it does

1. **Enter** when the pool's fee (`feePct`, which includes the launch schedule's decay
   and the volatility surcharge) is at least `enter_fee_pct`: one range `width_pct`
   either side of the price, or one-sided beside the price if only one token is held.
2. **Exit** (close, collecting fees) when the fee falls below `exit_fee_pct`, after
   `max_hold` seconds, or once the price has left the range by `out_of_range_pct`.
3. **Re-enter** if `reenter` is true and the fee is high again.

## Settings

| Setting | Default | How to choose |
|---|---|---|
| `enter_fee_pct`, `exit_fee_pct` | 2, 0.5 | From the pool's fee schedule (`scripts/pool.py`) |
| `width_pct` | 5 | New tokens move fast: wide |
| `max_hold` | 3600 | Seconds |
| `out_of_range_pct` | 2 | |
| `reenter` | false | |

## Risks

Launch tokens can fall to zero: the range then holds only the token. Size accordingly.
Fees on launch pools go 80% to LPs.

## Tested

4 December 2026, fresh install on a mainnet fork with a throwaway wallet, on the main
SOL-USDC pool with `enter_fee_pct: 0.03` (its fee is 0.04%) and `max_hold: 60`, through
`hbot start`: entered on the fee, exited on the hold limit, re-entered, then `stop: true`
closed it. Not run on a real launch pool (none was live on the fork to test on). No
mainnet transaction.
