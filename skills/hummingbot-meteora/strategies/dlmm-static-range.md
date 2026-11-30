# Static DLMM range

**For:** a user with a view that the price will stay inside a band, who does not want a
bot moving the range.

**Controller:** `meteora_fixed_range` with `side: 3`. **Config:**
`configs/dlmm_static_range.yml`.

## What it does

Opens one two-sided position between `lower_price` and `upper_price`, once. It earns
fees while the price is inside and nothing outside. With `close_beyond_pct` set, the
position is closed once the price is that far past either edge; without it, the position
is held until the bot stops. It is never re-opened.

## Sizing

| Setting | How to choose |
|---|---|
| `lower_price`, `upper_price` | The band. It must fit 70 bins for the pool's bin step; the check tells you |
| `base_amount`, `quote_amount` | Both are required. The pool takes them in the ratio its current price dictates and leaves the rest in the wallet; use `scripts/pool.py` to see the price and size them near the ratio |
| `close_beyond_pct` | A stop. Leaving it out means holding a one-token position if the price leaves |
| `keep_position` | `true` keeps whatever tokens the position ends with; `false` swaps the net change back |
| `slippage_pct` | Starting slippage. Meteora failures do not widen it automatically |

## Watch and stop

`status` shows the executor state (`IN_RANGE`, `OUT_OF_RANGE`) and amounts. Stopping the
bot closes the position.
