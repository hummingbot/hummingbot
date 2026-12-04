# Meteora Pro XEMM: pool quotes hedged on another venue

**For:** a market maker with an account on a liquid venue who wants to quote on a DLMM
Pro pool around that venue's price and hedge each fill there.

**Controller:** `meteora_pro_xemm`. **Config:** `configs/meteora_pro_xemm.yml`
(`dry_run: true`, hedge on `kucoin_paper_trade`).

## What it does

1. **Quotes.** Ask and bid ladders as in `meteora-pro-ladder.md`, centred on the hedge
   venue's mid price (`hedge_connector`, `hedge_trading_pair`) instead of the pool's,
   `spread_pct` either side. A level on the wrong side of the pool's own price is left
   out: it would fill at once.
2. **Hedge.** Each pass, every level the pool's price has moved past counts as filled
   and is hedged with a market order on the hedge venue: a filled ask (base sold on
   the pool) is bought back, a filled bid sold. Hedges below `min_hedge_base` wait
   until they add up.
3. **True-up.** On a cancel the payout says what really filled; the difference from
   what was hedged goes into the next hedge.
4. **Re-quote** when the hedge mid moves `requote_pct` or the quotes are
   `max_order_age` old.

## Settings

| Setting | Default | How to choose |
|---|---|---|
| `hedge_connector`, `hedge_trading_pair` | kucoin_paper_trade, SOL-USDT | A paper connector first. The pair's base must be the pool's base |
| `spread_pct` | 0.15 | Must beat the hedge venue's taker fee plus slippage |
| `levels`, `level_step_pct`, `base_per_level`, `quote_per_level` | 3, 0.05, 0.01, 1 | The ladders |
| `requote_pct`, `max_order_age` | 0.1, 600 | |
| `min_hedge_base` | 0.001 | The hedge venue's minimum order |

## Risks

The hedge lags the fill by up to one `refresh_interval`. USDC on the pool against USDT
on the venue is a basis to watch. Binance answers HTTP 451 from some regions; the
sample uses KuCoin.

## Tested

4 December 2026, fresh install on a mainnet fork with a throwaway wallet, hedging on
`kucoin_paper_trade` with KuCoin's live prices, through `hbot start`: quotes placed
around KuCoin's mid; the pool's price was moved through the bids; the controller sent
a 0.0494 SOL market sell to the paper venue, which filled; the cancel's true-up left
0.0000014 SOL unhedged; `stop: true` cancelled and stopped. **Known issue:** with a
paper-trade venue, Hummingbot's order executor raises
`'PaperTradeExchange' object has no attribute '_order_tracker'` on every order event,
so the hedge executor never leaves RUNNING even though the paper order filled. This is
in Hummingbot's executor, not in this controller. Live exchange connectors have the
`_order_tracker` it reads, so it should not occur there, but that has not been run. Not
run against a live exchange account; no mainnet transaction.
