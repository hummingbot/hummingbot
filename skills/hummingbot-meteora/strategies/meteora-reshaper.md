# Meteora Reshaper: a hybrid shape that is reshaped and moved with the price

**For:** a user who wants fee income on a DLMM pool with frequent price swings, and who
wants the position to keep working as the price moves without paying for swaps.

**Controller:** `meteora_reshaper`. **Config:** `configs/meteora_reshaper.yml`,
which ships with `dry_run: true`.

**Inspired by HawkFi's Precision Hybrid.** HawkFi is a liquidity manager for Meteora
DLMM, and Precision Hybrid is one of its models: liquidity near the price for fees,
mixed with liquidity positioned for swings, reshaped as the price moves. This
controller follows the "Precision Hybrid + Rebalance" variant as HawkFi documents it
(https://hawkfi.gitbook.io/whitepaper/hawkfi-solana/hawkfi-models/precision-hybrid),
with HawkFi's defaults: a 50/50 hybrid shape, reshape at 34 bins, and a rebalance of 68
bins each way with no spread and no cooldown. It is an independent implementation on
Hummingbot's Meteora connector, not HawkFi's code, and it is not affiliated with HawkFi.

## What it does

1. **Hybrid shape.** Each deposit goes in half as Spot (even across the range, which
   earns fees near the price) and half as Bid-Ask (weighted to the edges, which buys
   more the further the price falls and sells more the further it rises). The result
   is close to DLMM Pro's Wave distribution; `references/distributions.md` explains
   the distributions and how they are mixed.
2. **Reshape, range fixed.** While the price is inside the range, the range stays where
   it is. Once the active bin is `reshape_bins` from where the shape was last centred,
   the controller takes the liquidity out and puts it back in the same range, centred
   on the price again. With `auto_compound` the fees earned go back in with it.
3. **Rebalance, nothing swapped.** When the price leaves the range, the controller
   closes the position and opens a new one right beside the price with whatever it
   came out holding:

   | The price went | The position came out holding | The new range |
   |---|---|---|
   | Below the range | Base (it bought all the way down) | `bins_if_down` bins of base **above** the price |
   | Above the range | Quote (it sold all the way up) | `bins_if_up` bins of quote **below** the price |

   This is the "ping pong": after a fall it is placed to sell into the bounce, and after
   a rise to buy the pullback. If the price keeps going the same way, the range follows
   it again.

How this differs from the core LP Rebalancer (`controllers/generic/lp_rebalancer`,
still the generic sample): that one moves a single-shape range and can swap to
rebalance; this one keeps a two-part shape, reshapes inside the range, and never swaps.

## Settings

| Setting | Default | How to choose |
|---|---|---|
| `base_amount`, `quote_amount` | | What the first position opens with. Both: a range centred on the price. One only: a one-sided range beside the price. HawkFi's suggested entry is base only during a correction |
| `spot_share_pct` | 50 | The Spot share of each deposit; the rest is Bid-Ask. 100 is a plain Spot position, 0 plain Bid-Ask |
| `range_bins` | 68 | Width of the first position. At most 70. In price terms: `scripts/check_config.py` prints it for the pool |
| `reshape_bins` | 34 | Lower reshapes more often for a tighter shape and more transactions |
| `auto_compound` | true | Collect fees at each reshape and redeposit them |
| `rebalance_direction` | both | `up`, `down`, `both` or `none` |
| `bins_if_down`, `bins_if_up` | 68 | Width of the range opened after a rebalance. At most 70 |
| `spread_bins` | 0 | Gap between the price and the new range |
| `out_of_range_bins` | 1 | How far outside the range the price must be before the range moves |
| `rebalance_cooldown` | 0 | Seconds between rebalances |
| `slippage_pct` | 1 | For opens, deposits and the close |

Two things the defaults imply on this connector:

- **A 68-bin range centred on the price has 33 or 34 bins each side**, so with
  `reshape_bins: 34` the price usually leaves the first range before a reshape fires.
  Reshaping does its work inside the one-sided ranges opened after a rebalance, where
  34 bins is halfway through. To reshape inside the first range too, set `reshape_bins`
  to about a quarter of `range_bins`.
- **The defaults trade as often as possible.** In a trending market the range moves at
  every bin: each move is a close, an open and a deposit. Raise `out_of_range_bins` or
  `rebalance_cooldown` to pay for fewer moves.

## Choosing a pool

Bin step sets what 68 bins means: about 7% of price at bin step 10, 14% at bin step 20,
40% at bin step 50. A wider bin step gives each range more room and fewer rebalances; a
narrower one earns more per dollar while in range. HawkFi's model is aimed at pools
with frequent swings, where both halves of the shape get used.

## Start in dry run

With `dry_run: true` the controller reads the pool, logs the position it would open,
then follows a pretend position and logs every reshape and rebalance it would make. Run
it for a day and count them: that is the number of transaction groups a live run would
pay for. Then set `dry_run: false` with the smallest amounts.

## Limits you must tell the user

- **Not in Hummingbot's records.** Reshaping needs "remove" and "add" on an open
  position, which no executor does, so the controller calls the Solana client directly.
  Its trades do not appear in `history` or `lphistory`; the controller's log and
  `status` are the record.
- **No memory across restarts.** The position is kept in memory. After a restart, set
  `position_address` to the position it left and the controller takes it over;
  otherwise it opens a second one. `scripts/positions.py <WALLET>` lists them.
- **Stopping does not close.** Set `close_position: true`, wait for the close, then stop.
- **One-sided after a rebalance.** The new range sits beside the price and earns nothing
  until the price comes back into it.
- **Fees in the other token wait.** After a rebalance the range takes one token; fees
  collected in the other stay idle in the wallet until the price is back inside the
  range and a reshape or deposit puts them in.
- **Tested without funds.** The logic is tested against a simulated client, every
  instruction it builds is accepted by the connector's own quote, and it has run in dry
  run on a live pool. No transaction has been sent on chain as part of this skill.
