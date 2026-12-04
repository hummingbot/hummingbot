# DLMM for liquidity providers

Protocol facts are drawn from Meteora's skill (`references/dlmm.md`, MIT) and
https://docs.meteora.ag/core-products/dlmm/what-is-dlmm.md. Connector behaviour is from
`meteora_clmm_adapter.py`.

## Mental model

Liquidity sits in discrete **bins**. Each bin is one price; neighbouring bins are
`bin_step` basis points apart. Only the **active bin** trades, and inside a bin there is
no slippage. As price moves, the active bin shifts and your tokens convert: below the
active bin you hold quote, above it you hold base.

Fees are a base fee plus a variable fee that grows with recent volatility, so the same
pool pays more per dollar of volume in fast markets.

## Bin step decides everything

| Bin step | Typical pair | Per-bin move | Widest open here |
|---|---|---|---|
| 1 to 10 | Stable pairs, liquid staking tokens | 0.01% to 0.1% | 0.7% to 7% |
| 10 to 25 | Majors (SOL-USDC) | 0.1% to 0.25% | 7% to 19% |
| 25 to 100 | Mid caps | 0.25% to 1% | 19% to 99% |
| 80 to 400 | New and volatile tokens | 0.8% to 4% | 73% and up |

Choose the pool whose bin step lets the range you want fit in 70 bins. If the user wants
±10% on SOL-USDC, a bin-step-4 pool cannot hold it in one open (widest is ±1.4%); a
bin-step-20 or wider pool can. The same pair usually has several pools, so check before
choosing by volume alone.

## Distributions

A deposit is spread across the range by a distribution: Spot (`0`, even, the default),
Curve (`1`, concentrated in the middle) or Bid-Ask (`2`, weighted to the edges). A
fourth, Wave, exists only on DLMM Pro. `references/distributions.md` covers what each
is for, one-sided use, how to set one in each interface, how to mix two in one position
and how to change the distribution of an open position.

## What a position earns and risks

- **Fees** accrue per bin and are collected on `collect` or at close.
- **Divergence loss:** if price leaves the range upward you end holding only quote
  (you sold on the way up); downward, only base. Narrow ranges earn more per dollar and
  leave range sooner.
- **Rent:** about 0.06 SOL per position, refunded at close. A strategy that rebalances
  often still pays network fees on each open and close.

Rule of thumb for sizing a rebalancing strategy: expected fees per rebalance interval
must exceed the round-trip cost (two transactions plus the swap the rebalance needs).
`scripts/pools.py` prints the 24-hour fee-to-liquidity ratio; divide by the number of
rebalances you expect per day.

## Not available through the connector

- **Limit orders.** Native DLMM limit orders exist upstream but not in `meteora_clmm`.
  DLMM Pro's limit orders are supported through `meteora_pro_clmm`
  (`references/dlmm-pro.md`). On classic DLMM the nearest thing is a one-sided range: quote only below the price to buy, base only above it to sell. It
  converts back if the price returns before the position is closed.
- **Ranges over 70 bins at open.** Use a wider bin step, or open several adjacent
  positions.
- **Pool creation and seeding.** Hand off to Meteora's skill.
