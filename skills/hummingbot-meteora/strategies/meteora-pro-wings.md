# Meteora Pro Wings: a fee range with limit-order wings

**For:** an LP who wants fees near the price and wants the exit and re-entry orders
already resting when the price leaves the range.

**Controller:** `meteora_pro_wings`. **Config:** `configs/meteora_pro_wings.yml`
(`dry_run: true`).

## What it does

1. **Core.** One range `core_width_pct` either side of the price, funded with
   `core_share_pct` of what the strategy holds. A range around the price takes both
   tokens in the pool's ratio; what does not fit goes to the wings.
2. **Wings.** The rest rests as two limit orders beyond the core's edges: base above it
   (take-profit asks), quote below it (re-entry bids), `wing_levels` ticks each,
   `wing_step_pct` apart, the first `wing_gap_pct` past the edge.
3. **Rebuild.** When the price has left the core by `out_of_range_pct`, the core is
   closed, the wings are cancelled (paying out their fills) and everything is built
   again around the price. Nothing is swapped. After a run that sold (nearly) all of
   one token, the core goes one-sided on the other's side, twice as wide: quote below
   the price after a rise, base above it after a fall. It is rebuilt once the price is
   its width plus `out_of_range_pct` away; the price moving into it is its fill.

This replaces the classic reshaper's ping-pong reopen: the orders are placed in advance
at prices chosen in advance, and earn the maker share when they fill.

## Settings

| Setting | Default | How to choose |
|---|---|---|
| `base_amount`, `quote_amount` | | Both needed: the first core is opened around the price |
| `core_width_pct` | 1 | Half-width of the core in % |
| `core_share_pct` | 70 | Share of what is held offered to the core |
| `wing_levels`, `wing_gap_pct`, `wing_step_pct` | 3, 0.2, 0.3 | The wings' shape |
| `out_of_range_pct` | 0.2 | How far past the core before a rebuild |
| `stop` | false | Close the core, cancel the wings and stop |

## Costs and risks

A rebuild is up to six transactions (close, two cancels, open, two places) plus the
position's and orders' rent, refunded on close and cancel. The core carries the usual
impermanent loss of a range.

## Tested

4 December 2026, fresh install on a mainnet fork with a throwaway wallet, through
`hbot start`: core and both wings built; a run up through the core and the ask wing
rebuilt it as a quote-only core below the price with a bid wing; the price moved back
into that core without a rebuild; `stop: true` closed and cancelled everything. The
first live run found that a two-sided core cannot be opened after such a run; the
one-sided rebuild is the fix, and it is what ran. No mainnet transaction.
