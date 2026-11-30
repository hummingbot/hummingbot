# DLMM BidAsk: scale in or out across a band

**For:** a user who wants to accumulate a token across a falling band, or distribute
one across a rising band, with more size at the far end than at the near end.

**Config:** `configs/dlmm_bid_ask.yml`. **Controller:** `meteora_lp_rebalancer` with
`strategy_type: 2`.

## What it does

The BidAsk shape weights liquidity toward the edges of the range. Placed one-sided below
the price, that means little is bought on a small dip and progressively more as the
price falls further: a scaled entry that lowers the average cost if the move continues,
and commits little if it does not. Above the price it is a scaled exit.

It is the rebalancer run one-sided with a wider range and shape `2` instead of `0`. The
controller re-places the range as the price moves through it; for a single band that is
placed once, use `meteora_fixed_range` with `strategy_type: 2`.

## Sizing

| Setting | How to choose |
|---|---|
| `strategy_type` | `2`. This is the whole point of the strategy |
| `side` | `1` to accumulate base with quote, `2` to distribute base |
| `position_width_pct` | The band to scale across. Limited by 70 bins: use a pool with a wider bin step for a wider band (bin step 20 gives up to 14.8%, bin step 50 up to 41%) |
| `position_offset_pct` | Small and positive, so the first fills start just beyond the price |
| `rebalance_threshold_pct` | Larger than for a rebalancer. The position is meant to sit through the whole band |
| `buy_price_min` / `sell_price_max` | The level beyond which the user no longer wants to add |

## Risks to state to the user

- In a sustained move the position ends fully converted, with most of the size taken
  near the far edge. That is the intended outcome and also the maximum exposure.
- Like any range, it converts back if the price reverses before the position closes.
- A two-sided BidAsk position (`side: 3`) earns well in choppy markets and suffers the
  most divergence loss in a trend, because the liquidity sits where the price exits.

## Watch and stop

`scripts/positions.py <WALLET>` shows how much of each token the position holds, which
is the fill progress. Stop when the band is no longer where the user wants to trade.
