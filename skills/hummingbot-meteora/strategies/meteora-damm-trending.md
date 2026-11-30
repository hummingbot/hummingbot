# New and trending DAMM v2 pools

**For:** a user who wants to chase fee yield in new or trending tokens with small,
time-boxed positions, and accepts that some will lose most of their value.

**Controller:** `meteora_damm_trending`. **Config:** `configs/meteora_damm_trending.yml`,
which ranks by the last hour's volume and ships with `dry_run: true`.

## What it does

Every `scan_interval` it asks Meteora's data API for DAMM v2 pools ranked by `rank_by`,
keeps those quoted in `quote_token` that pass the filters, and enters the best until it
holds `max_positions`. An entry swaps part of `amount_quote_per_position` into the
pool's base token and deposits both. A position is exited (liquidity removed, base
swapped back) after `hold_seconds`, at `stop_loss_pct` down or `take_profit_pct` up on
what went in, or when `close_all` is set.

DAMM v2 is where tokens land after graduating from a bonding curve, so this is the
venue for newly launched tokens. A position has no range and never goes out of range;
it earns its share of fees for as long as it is held, and carries the token's full price
move.

## Start in dry run

With `dry_run: true` the controller scans, reads each chosen pool on chain, and logs the
swap and deposit it would make. Run it for a day and read the log before sending
anything. Then set `dry_run: false` with the smallest `amount_quote_per_position`.

## Filters

| Setting | Guards against |
|---|---|
| `min_pool_age_minutes` | The first minutes of a launch, when price and starting fees are most distorted |
| `max_pool_age_hours` | Set it for new-pool hunting; leave it out for trending pools of any age |
| `min_tvl_usd` | Pools so thin your deposit is most of the liquidity |
| `min_volume_24h_usd`, `min_fee_tvl_ratio_24h_pct` | Pools with no real trading. Fee/TVL is the gross daily yield to all liquidity |
| `min_base_token_holders` | Tokens held by a handful of wallets |
| `require_freeze_authority_disabled` | Tokens the issuer can freeze in your wallet |
| Blacklist | Pools Meteora has flagged are always refused |

`rank_by` takes Meteora's sort fields: `volume_1h`, `volume_24h`, `fee_tvl_ratio_24h`,
`tvl`, `pool_created_at`. Ranking by `pool_created_at` returns pools seconds old, which
the age filter then removes; for new pools rank by `volume_1h` and set
`max_pool_age_hours`: for example `max_pool_age_hours: 24` with `scan_size: 200` to
look only at pools under a day old that already trade.

No filter checks who holds the token, whether liquidity is locked, or whether the
contract is honest. Treat every position as money that can go to zero.

## Limits you must tell the user

- **Not in Hummingbot's records.** There is no executor for DAMM v2, so the controller
  calls the Solana client directly. These trades do not appear in `history` or
  `lphistory`; the controller's log and `status` are the record.
- **No memory across restarts.** Positions are kept in memory. After a restart, list
  them with `scripts/positions.py <WALLET>` and close them by hand.
- **Stopping does not close.** Set `close_all: true`, wait for the exits, then stop.
- **Use a dedicated wallet.** An entry deposits, and an exit sells, the wallet's whole
  balance of the pool's base token.
- **Fees are not in the valuation.** Stop loss and take profit compare the position's
  liquidity with what went in; unclaimed fees are collected at exit and not counted
  before it.
- **Only the scan and the entry plan have been run** (live, in dry run). The swap,
  deposit and exit paths have not been sent on chain as part of this skill.
