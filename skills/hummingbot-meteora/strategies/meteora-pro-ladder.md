# Meteora Pro Ladder: market making with native limit orders

**For:** a market maker who wants to quote inside a DLMM Pro pool at prices of their
choosing, with no liquidity curve and so no impermanent loss.

**Controller:** `meteora_pro_ladder`. **Config:** `configs/meteora_pro_ladder.yml`
(`dry_run: true`). Read `../references/dlmm-pro.md` first.

## What it does

1. **Two ladders.** One DLMM Pro limit order rests base on `levels` ticks above the
   pool's price (the asks); another rests quote on `levels` ticks below it (the bids).
   The first level is `first_level_pct` from the price, the rest `level_step_pct` apart.
   Asks hold `base_per_level` each, bids `quote_per_level`.
2. **Fills.** A swap through a tick fills the orders resting on it pro rata, at exactly
   that tick's price, and pays the order its maker share (50%) of the swap fee.
3. **Re-centre.** When the price has moved `recenter_pct` from where the ladders were
   placed, or they are `max_order_age` seconds old, both orders are cancelled and placed
   again around the price. A cancel pays out what filled, what did not and the fees.
   Proceeds stay inside an order until it is cancelled, so `max_order_age` is also how
   often filled inventory comes back.
4. **Inventory.** It starts from `base_amount` and `quote_amount` and follows every
   payout: after a run up it holds more quote and its ask ladder shrinks. It never swaps.

## Settings

| Setting | Default | How to choose |
|---|---|---|
| `base_amount`, `quote_amount` | | What the strategy may rest. It never uses more |
| `levels` | 5 | Ticks a side, at most 25 |
| `base_per_level`, `quote_per_level` | 0.01, 1 | Size of each level |
| `first_level_pct`, `level_step_pct` | 0.1, 0.1 | Distance from the price and between levels, in % (a tick is 0.01%; levels snap to the pool's tick spacing) |
| `recenter_pct` | 0.3 | Re-quote once the price has moved this far |
| `max_order_age` | 900 | Seconds; also how often proceeds are freed |
| `stop` | false | `hbot config stop true` cancels both ladders and stops |

## Costs and risks

- Each order holds about 0.007 SOL of rent while it rests; it comes back on cancel.
  A re-centre is up to four transactions.
- Adverse selection: a level fills when the price runs through it. Wider steps and
  fewer re-centres in fast markets.
- Stopping the bot without `stop: true` leaves the orders resting. They stay the
  wallet's and are listed by `scripts/positions.py`; cancel one with
  `scripts/pro_owner.py cancel <ORDER_NFT_MINT>`.

## Tested

4 December 2026, fresh install of the branch on a mainnet fork (surfpool) with a
throwaway wallet, through `hbot start`: both ladders placed; the price moved up through
the asks (0.05 SOL sold for 3.073 USDC) and down through the bids (4.999 USDC bought
0.0818 SOL); re-centred both times; `stop: true` cancelled both and stopped. No mainnet
transaction.
