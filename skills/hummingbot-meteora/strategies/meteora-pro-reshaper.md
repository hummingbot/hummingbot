# Meteora Pro Reshaper: a shape of ranges, re-centred in three transactions

**For:** an LP who wants a shaped position (spot, curve or bid-ask) that follows the
price, without the dozens of transactions a wide DLMM reshape takes.

**Controller:** `meteora_pro_reshaper`. **Config:** `configs/meteora_pro_reshaper.yml`
(`dry_run: true`). The DLMM Pro port of `meteora-reshaper.md`.

## What it does

1. **Shape.** `slices` adjacent ranges of `slice_width_pct` each, centred on the price,
   in one position. `shape` weights them: `spot` evenly, `curve` more near the price,
   `bid_ask` more toward the edges. Slices above the price take base, below take quote;
   the slice holding the price takes both or nothing.
2. **Reshape.** When the price is `reshape_slices` slices from the centre, or outside
   the shape, three transactions on the same position: withdraw every range, add the
   new shape around the price, remove the old (now empty) ranges, which claims the
   fees. No new position, NFT or rent. Nothing is swapped, so after a move the shape
   leans to what the strategy holds.
3. **Take over.** With `position_address` it adopts an existing position of the same
   wallet and replaces its ranges at the first pass.

## Settings

| Setting | Default | How to choose |
|---|---|---|
| `base_amount`, `quote_amount` | | What the first shape is opened with |
| `slices` | 6 | Ranges in the shape. A reshape briefly holds twice as many, so at most 22 |
| `slice_width_pct` | 0.4 | Width of each range |
| `shape` | curve | `spot`, `curve` or `bid_ask` |
| `reshape_slices` | 2 | How far the price may drift before a reshape |
| `position_address` | | Take over this position |
| `stop` | false | Close the position and stop |

## Tested

4 December 2026, fresh install on a mainnet fork with a throwaway wallet, through
`hbot start`: a six-slice curve opened in one transaction; the price moved about 1%
down; the reshape ran in three transactions on the same position (withdraw, add six,
remove six with fees); `stop: true` closed it. Unit tests cover the shape's weights and
the split around the price. No mainnet transaction.
