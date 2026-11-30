# DAMM v2 for liquidity providers

Protocol facts are drawn from Meteora's skill (`references/damm-v2.md`, MIT). Connector
behaviour is from `meteora_amm_adapter.py`.

## Mental model

A DAMM v2 pool is one constant-product curve between the pool's minimum and maximum
price. A position has no range of its own. It is an **NFT** (Token-2022, held by the
owner) naming a share of the pool's liquidity, and a wallet can hold several in one
pool.

Use it when the user wants passive exposure with no rebalancing, or when the token has
just graduated from a bonding curve: DAMM v2 is the default graduation target for DBC
launches, so new tokens often have a DAMM v2 pool before they have a DLMM one.

## What the connector does

| Action | Behaviour |
|---|---|
| Swap | In a named pool, exact in or exact out |
| Open | Two-sided deposit at the pool's price. The side that yields less liquidity limits it; both sides get slippage headroom |
| Add | Same, into an existing position |
| Remove | A percentage of the position's **unlocked** liquidity |
| Collect | Claims both tokens' fees |
| Close | Withdraws everything, claims fees, returns rent |

Provider name: `meteora_amm`. `parse_provider("meteora_amm")` gives `("meteora", "amm")`.

## Differences from DLMM that cause mistakes

- **No prices on open.** An open that names a lower or upper price is refused
  (`positions are full range`). The position spans the pool's own band, which
  `scripts/pools.py --protocol damm-v2` shows as `min_price` and `max_price`.
- **Both tokens are required.** There is no one-sided deposit. Give both amounts and
  expect the connector to use all of one and part of the other.
- **The pool is chosen from the pair.** `connector.add_liquidity(..., trading_type="amm")`
  takes no `pool_address`. It looks the pair up (GeckoTerminal proposes candidates, the
  chain confirms the program and both mints) and uses the pool holding the most value.
  If the user wants a specific DAMM v2 pool that is not the largest for its pair, say
  that `connector.add_liquidity` cannot target it. The lower-level
  `SolanaClient.amm_add_liquidity(pool_address=...)` can; the sample controller
  `meteora_damm_trending` uses it. That path bypasses the connector's order tracking
  and emits no LP events.
- **Pass `position_address` to remove or close.** A wallet may hold several positions in
  one pool.
- **Remove and close use the default slippage.** `connector.remove_liquidity` for an
  AMM takes no `slippage_pct`; the client config's `solana_slippage_pct` applies.
- **Locked and vesting liquidity.** Only unlocked liquidity can be removed. A position
  that still holds vesting liquidity cannot be closed; remove the unlocked part and
  close after vesting completes. Permanently locked liquidity never comes out, but its
  fees can still be collected.

## Pool settings worth reading before depositing

`scripts/pools.py --protocol damm-v2` shows these from Meteora's API:

- `min_price` and `max_price`: outside this band the pool holds one token only.
- Fee scheduler: many launch pools start with a high fee that decays. Early fees are
  large, and so is the volatility.
- Collect-fee mode: some pools pay fees in the quote token only.
- Activation point: a pool before activation rejects swaps.

## Not available through the connector

Pool creation, position split, lock and vest, farming reward claims. Hand off to
Meteora's skill.
