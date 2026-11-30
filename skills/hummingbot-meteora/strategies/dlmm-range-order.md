# DLMM range order: a resting buy or sell that earns the pool fee

**For:** a user who wants to buy at a price below the market or sell above it, and would
rather be paid the pool's fee than pay a taker fee.

**Controller:** `meteora_fixed_range` with `side: 1` (buy) or `side: 2` (sell).
**Config:** `configs/dlmm_range_order.yml`.

## What it does

Opens one one-sided position at fixed prices, immediately, and leaves it on chain. A buy
range sits below the price and holds only quote; as the price falls through it, the pool
converts the quote to base bin by bin and the position earns the fee on every trade that
fills it. A sell range sits above the price and does the reverse.

With `close_beyond_pct` set, the position is closed once the price is that far past the
range's far edge, which locks the fill in. `keep_position: true` leaves the bought (or
sold) tokens in the wallet. The order is placed once and never re-placed.

## Sizing

| Setting | How to choose |
|---|---|
| `upper_price` (buy) / `lower_price` (sell) | The limit price. Every fill is at or better than it |
| The other bound | One or a few bins away for a tight fill. Prices snap to the pool's bins; the check prints the bins used |
| `quote_amount` (buy) or `base_amount` (sell) | The order size. The other amount must be 0 |
| `close_beyond_pct` | How far past the range the price must go before the fill is locked in. Small if the fill matters more than the fee |
| `slippage_pct` | Starting slippage for the open and close |

The controller refuses a buy range that is already above the price, or a sell range
already below it, because it would not rest.

## How it differs from a real limit order

- **It can un-fill.** If the price crosses the range and returns before the position is
  closed, the pool converts the tokens back. `close_beyond_pct` is what locks it in, and
  it only acts while the bot is running.
- **The fill is an average** across the range's bins, not one price.
- **It costs rent** (about 0.06 SOL, refunded at close) and two transactions.

Meteora has native DLMM limit orders that do not un-fill. The connector does not place
them yet (`coverage.yaml`). If the user needs that guarantee, hand off to Meteora's
skill for the order itself.

## A grid instead of one order

`meteora_lp_rebalancer` with `side: 1` and buy and sell zones re-places one-sided ranges
as the price moves between the zones. It places nothing while the price is outside the
zone, so use it for a repeating grid, not for one resting order.
