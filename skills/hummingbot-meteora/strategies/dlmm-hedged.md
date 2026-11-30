# Hedged DLMM liquidity

**For:** a user who wants the pool's fees without holding the token's price risk, and
has an account on a perpetual venue (or base inventory on a spot venue) to hedge with.

**Controllers:** `meteora_lp_hedge` beside a liquidity controller, usually
`meteora_lp_rebalancer`. **Configs:** `configs/dlmm_hedge.yml` plus
`configs/dlmm_rebalancer.yml`.

## What it does

The liquidity controller runs the DLMM position as usual. The hedge controller reads the
wallet's positions in the same pool from the chain, adds up the base token they hold,
and keeps a short of that size (times `hedge_ratio`) on the hedge venue with market
order executors. As the price rises the position sells base and the short is bought
back; as it falls the position buys base and the short grows.

On a perpetual venue the hedge is a short position. On a spot venue it is base token
sold from inventory the user already holds there; with no inventory it cannot sell.

## Run both controllers in one bot

```yaml
# conf/scripts/meteora_hedged.yml
script_file_name: v2_with_controllers.py
controllers_config:
- dlmm_rebalancer.yml
- dlmm_hedge.yml
```

Both configs must name the same `pool_address`. Install both controllers first.

## Sizing

| Setting | How to choose |
|---|---|
| `hedge_connector_name`, `hedge_trading_pair` | A venue with a liquid market in the pool's base token. A connector name containing `perpetual` is shorted; any other is treated as spot |
| `hedge_ratio` | `1` removes most price exposure. Lower keeps some upside |
| `min_notional_size` | The smallest adjustment worth a taker fee. Too small churns; too large leaves exposure unhedged between adjustments. Start near 5 to 10% of position value |
| `cooldown_time` | Seconds between hedge orders. Stops a burst of orders while the price runs through the range |
| `exposure_refresh_interval` | Seconds between chain reads. Each read scans the wallet's positions, so keep it at 30 or more on a shared RPC |
| `leverage` | Perp only. Keep enough margin that a move across the whole LP range cannot liquidate the short |

## What the hedge does not remove

- **The cost of hedging.** A concentrated position's exposure changes fastest when the
  price moves, so the hedge buys high and sells low in small steps. That cost, plus
  taker fees and funding, has to be covered by pool fees. A narrow range earns more and
  costs more to hedge.
- **Gaps between reads.** Exposure is read every `exposure_refresh_interval`; a fast
  move between reads is unhedged for that long.
- **Idle tokens.** Only base held inside positions (and their unclaimed fees) is hedged.
  Base sitting in the wallet between a close and the next open is not counted, so the
  hedge shrinks for that moment and grows back when the position re-opens.
- **Venue and basis risk.** The hedge venue's price can differ from the pool's, and the
  short needs margin.

## Watch and stop

`status` shows exposure, target, hedge held and the gap. If it says the exposure could
not be read, no hedge orders go out until it can. To unwind, stop the liquidity
controller first, let the hedge follow the exposure to zero, then stop the hedge. If the
bot is stopped with a short open, the short stays open on the venue: close it there.
