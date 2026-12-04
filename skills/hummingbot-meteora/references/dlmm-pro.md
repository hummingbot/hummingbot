# DLMM Pro (`meteora_pro_clmm`)

DLMM Pro is Meteora's tick-based concentrated-liquidity program with native limit
orders. It is in beta upstream. Program `dPro1D5wiqnGMH8vMDG23jh35btTHoWdyqXjqkqxe8n`.

## How it differs from DLMM

| | DLMM (`meteora_clmm`) | DLMM Pro (`meteora_pro_clmm`) |
|---|---|---|
| Price grid | Bins, `bin_step` bps apart | Ticks, 0.01% each; a pool uses every `tick_spacing`-th tick |
| A position | One contiguous bin range, at most 70 bins per open | 1 to 45 ranges ("slots"), which may overlap, in one NFT |
| Shapes | `strategyType` 0 Spot, 1 Curve, 2 BidAsk | Built from ranges with chosen amounts (no `strategyType`) |
| Limit orders | None | Native: 1 to 25 ticks a side per order, filled pro rata |
| Fee split | LPs and protocol | LPs keep 90% (80% on launch pools); order makers 50% |
| Reshape | Rewrite every bin | Add and remove ranges on the same position |
| Delegates | None | An approved key may add, remove, claim or change ranges; payouts go to the owner |

The connector reports a Pro pool in Gateway's shape: `binStep` is the tick spacing
and `activeBinId` the current tick. Pro-only fields: `volatilityAccumulator`,
`maxVolatilityAccumulator`, `volatilityReference`, `dynamicFee`.

## What the connector does

Through the client (`connector._get_gateway_instance()`), `dex="meteora_pro"`:

| Action | Method | Notes |
|---|---|---|
| Swap | `quote_swap` / `execute_swap` with provider `meteora_pro_clmm` | Exact in only (SELL). Name the pool |
| Open (one range) | `clmm_open_position` | Prices are widened onto the grid |
| Open (many ranges) | `clmm_pro_open_position(ranges=[{lowerTick, upperTick, baseTokenAmount, quoteTokenAmount}])` | One transaction; missing tick arrays created |
| Add ranges | `clmm_pro_add_ranges` | Appended: they take the next slot indexes |
| Deposit into slots | `clmm_pro_deposit(deposits=[{slot, ...}])` | `clmm_add_liquidity` works on one-range positions |
| Withdraw | `clmm_remove_liquidity` (all slots) or `clmm_pro_withdraw(slots, percentage)` | Slots stay |
| Remove ranges | `clmm_pro_remove_ranges(slots)` | Withdraws, claims the position's fees, deletes the slots. Later slots move down |
| Collect | `clmm_collect_fees` or `clmm_pro_collect` | |
| Close | `clmm_close_position` | Withdraw, claim and burn the NFT in one transaction. Owner only |
| Position, positions | `clmm_position_info`, `clmm_positions_owned` | `ranges` lists every slot; `slotCount`, `delegatePermission` |
| Limit order | `clmm_open_limit_order(side, levels=[{amount, price or tick}])` | SELL rests base above the price, BUY rests quote at or below it |
| Cancel order | `clmm_cancel_limit_order` | Cancels every tick and closes the order in one transaction |
| Orders | `clmm_limit_order_info`, `clmm_limit_orders_owned` | Show what was placed, not what filled |
| Delegate | `clmm_pro_set_delegate(address, delegate, permissions)` | Or `scripts/pro_owner.py`. Owner signs |

The `clmm_pro_*` answers report `baseTokenDeposited` and `quoteTokenDeposited`, read
at the pool's reserves: what went into the position, negative for what came out.
They are right whoever signs.

## Limit orders: what to know

- **Sides.** An ask rests the base token on ticks strictly above the pool's tick; a
  bid rests the quote token on ticks at or below it. The price can move between a
  read and a send: an order refused for being on the wrong side is quoted again on
  the next pass.
- **Fills** are pro rata within a tick and happen when the price crosses it. The
  order account keeps only what was placed. A tick the pool's price has moved past
  is filled; what was paid is known from the cancel.
- **Proceeds stay in the order** until a cancel. A cancel pays what is unfilled,
  what filled and the maker's 50% of the swap fee on it, then closes the order.
  To free inventory, cancel and place again.
- **Rent.** Each order holds about 0.007 SOL of rent (its order account, NFT mint
  and NFT account, at mainnet's rent) until it is cancelled. On a SOL pair the
  client's SOL balance change includes it and the network fee; count tokens from
  `baseTokenDeposited` / `quoteTokenDeposited`, read at the pool's reserves, as the
  Pro sample controllers do.
- **Ticks** go in ascending order and once each (`InvalidParameters`, 6037,
  otherwise); the connector sorts them.

## Positions: what to know

- A deposit into a range that holds the price needs both tokens; one entirely
  above the price takes base only, one below takes quote only.
- `clmm_pro_remove_ranges` cannot remove every slot: close the position instead.
  It also cannot remove locked or vesting liquidity.
- Slot indexes change when slots are removed: read the position again.
- Position rent is refunded at close: about 0.007 SOL for a one-range position (its
  position account, NFT mint and NFT account, at mainnet's rent; more ranges make
  the position account larger). An open on ticks the pool has no tick array for
  also creates one, 0.001 to 0.014 SOL each on mainnet, which the close does not
  return.

## Delegates

The owner approves a delegate on the NFT account (a Token-2022 approve of zero)
and sets its permission bits: `add` 1, `remove` 2, `claim_fee` 4, `claim_reward` 8,
`update_ranges` 16. On a limit order, `cancel` 1. A delegate signs with its own
key and pays network fees. It deposits from its own token accounts, and whatever it
withdraws or claims goes to the owner's accounts. It cannot close. Pass the owner as
`owner_address` to the `clmm_pro_*` methods so the connector need not look the
holder up.

## Fees

`feePct` is the base fee plus the volatility surcharge, decayed to now. The
surcharge grows with the square of the volatility accumulator (raised by swaps
that move the price, decayed by quiet time), up to `maxVolatilityAccumulator`.
Launch pools can start with a base fee as high as 99% that decays on a schedule.

## Access during the beta

On 4 December 2026 the program, forked from mainnet, accepted every action above
from freshly made wallets that had never used DLMM Pro. So the waitlist appears to
gate Meteora's app, not the program. This is an observation on that date, not a
guarantee: the program is in beta and may change, and a fork is not mainnet.

## Not built

`add_liquidity_imbalance`, `add_liquidity_by_weight`, locks (permanent and
vesting), reward claims, launch-pool and pool creation, transfer-hook mints
(refused with a clear error), exact-out swaps.
