# Liquidity distributions

A distribution (Meteora also says "shape" or "strategy") decides how a deposit is spread
across the bins of a DLMM range. Checked against Meteora's docs and SDKs on 2026-11-30:
`@meteora-ag/dlmm` 1.9.14 and `@meteora-ag/dlmm-pro-sdk` 0.1.4.

## What exists, and what the connector can use

| Distribution | Where | `strategyType` | Through `meteora_clmm` |
|---|---|---|---|
| **Spot** | DLMM, DLMM Pro | `0` | Yes. The default when none is given |
| **Curve** | DLMM, DLMM Pro | `1` | Yes |
| **Bid-Ask** | DLMM, DLMM Pro | `2` | Yes |
| **Wave** (new) | DLMM Pro only | none | No. Build it from Spot plus Bid-Ask (below) |

On DLMM Pro (`meteora_pro_clmm`) there is no `strategyType`: a position is 1 to 45
ranges with chosen amounts, so any of the four, Wave included, is built as ranges.
`meteora_pro_reshaper` builds Spot, Curve and Bid-Ask that way
(`../strategies/meteora-pro-reshaper.md`; `../references/dlmm-pro.md`).

The value is always the number. The connector refuses anything else, including the
names: `strategyType is 0 (Spot), 1 (Curve) or 2 (BidAsk), not 'curve'`.

DAMM v2 has no distribution. Its liquidity sits on one curve across the pool's own price
band, so there is nothing to choose.

## What each one does

| Distribution | Liquidity sits | Use when | Watch out for |
|---|---|---|---|
| Spot | Evenly across the range | No strong view; a balanced range on any pair. The safe default | Earns less per dollar than Curve while the price stays in the middle |
| Curve | Concentrated around the middle of the range | Stable pairs, pegged assets, calm markets where the price should stay near where it is | The edges hold little, so a move away from the centre earns little and leaves range sooner. Rebalance more when volatility rises |
| Bid-Ask | Lightest in the middle, heaviest at the edges | Volatile markets, and scaling into or out of a token as the price moves | It earns little while the price sits still. Two-sided, it takes the most divergence loss in a trend, because the size is where the price exits |
| Wave | Even near the price, rising toward the edges | Fee capture near the price with extra size held for swings | DLMM Pro only |

## The side of the price matters as much as the shape

A range takes base in bins above the price and quote in bins at or below it. So every
distribution has three variants, set by which tokens you deposit and where the range is:

| Variant | Deposit | Range | What it does |
|---|---|---|---|
| Balanced | Both tokens | Around the price | Earns fees both ways |
| Imbalanced | Both tokens, unequal | Around the price, off-centre | Leans toward buying or selling |
| One-sided | One token | Entirely on one side | Converts into the other token as the price moves through it |

The two one-sided uses Meteora documents:

- **Scale into a token (DCA in):** quote only, Bid-Ask, range below the price. Little is
  bought on a small dip and more the further the price falls.
- **Scale out of a token (DCA out):** base only, Bid-Ask, range above the price. Little
  is sold on a small rise and more the further it climbs.

With Spot in place of Bid-Ask the same ranges convert evenly. The connector refuses the
wrong token for a side and says which one to send.

## How to set it

| Where you are working | How |
|---|---|
| Core LP Rebalancer config | `strategy_type: 0` (or `1`, `2`) |
| `meteora_reshaper` config | `spot_share_pct`: the Spot share of each deposit, the rest Bid-Ask. `100` is Spot, `0` is Bid-Ask, `50` is the hybrid |
| `LPExecutorConfig` | `extra_params={"strategyType": 1}` |
| `connector.add_liquidity(...)` | `extra_params={"strategyType": 1}` |
| Solana client, open | `clmm_open_position(..., extra_params={"strategyType": 1})` |
| Solana client, add to a position | `clmm_add_liquidity(..., extra_params={"strategyType": 2})` |

Leave it out and the deposit is Spot.

## Mixing distributions in one position

Each deposit carries its own distribution, and a position can take several deposits. So
a mix is an open with one distribution followed by an add with another:

```python
client = connector._get_gateway_instance()
opened = await client.clmm_open_position(
    ..., base_token_amount=base / 2, quote_token_amount=quote / 2,
    extra_params={"lower_index": lower, "upper_index": upper, "strategyType": 0},   # Spot half
)
await client.clmm_add_liquidity(
    ..., position_address=opened["data"]["positionAddress"],
    base_token_amount=base / 2, quote_token_amount=quote / 2,
    extra_params={"strategyType": 2},                                               # Bid-Ask half
)
```

Check `status == 1` on each answer before the next call. Adding to a position needs the
client; `connector.add_liquidity` only opens new positions.

Spot plus Bid-Ask is the nearest thing to Wave on classic DLMM: even near the price,
heavier at the edges. `meteora_reshaper` deposits this way.

## Changing the distribution of an open position

Remove the liquidity and add it back with another `strategyType`. The position and its
range stay; only the distribution inside changes:

1. `clmm_remove_liquidity(position_address=..., percentage=100)`: the position stays
   open and empty. (The connector class's `remove_liquidity` at 100% closes it instead.)
2. `clmm_add_liquidity(...)` with what came out and the new `strategyType`.

A re-added deposit is laid out around the price at that moment: base above it, quote
below it. That is how `meteora_reshaper` re-centres its shape as the price moves.

## Meteora's named presets

Meteora's app offers presets that are a distribution plus a bin count. All fit the
connector's 70-bin open:

| Preset | Is | Use |
|---|---|---|
| Spot-Concentrated | Spot over 1 to 3 bins | Very tight stable or pegged pairs; needs close watching |
| Spot-Spread | Spot over 20 to 30 bins | Moderate daily movement |
| Spot-Wide | Spot over about 50 bins | Fewer rebalances, lower fee capture per dollar |

To open an exact number of bins, give bin ids to the client
(`extra_params={"lower_index": ..., "upper_index": ...}` with `lower_price` and
`upper_price` left as `None`); `scripts/pool.py` prints the active bin. With prices
instead, a range's width in bins is about `ln(upper / lower) / ln(1 + bin_step / 10000)`.

## Choosing

```
Is the pair stable or pegged, or the market calm?
├─ Yes → Curve, narrow range
└─ No
   ├─ No view, want a balanced range                → Spot
   ├─ Expect swings, want fees and swing exposure   → Spot + Bid-Ask (meteora_reshaper)
   ├─ Want to end up in one token across a band     → one-sided Bid-Ask
   └─ Want to end up in one token, evenly           → one-sided Spot
```

## Not available

- **Wave** as a single `strategyType` on classic DLMM. On DLMM Pro, build it from
  ranges (above).
- **Positions wider than 70 bins at open.** Meteora's positions can grow to 1,400 bins;
  the connector's open is capped at 70.
- **Native limit orders on classic DLMM**, which place liquidity in chosen bins and do
  not convert back. DLMM Pro's native limit orders are supported: `references/dlmm-pro.md`.
