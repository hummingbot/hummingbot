# Finding and judging a pool

## Sources

| Need | Source | Why |
|---|---|---|
| Discover pools, compare volume and fees | Meteora data API via `scripts/pools.py` | Indexed, fast, no RPC |
| Exact state before a trade | Chain via `scripts/pool.py` | Same reader the bot uses |
| Current docs | `https://docs.meteora.ag/llms.txt` | Raw markdown index |

Meteora's data API is indexed and can lag by seconds. Never size or price a trade from
it; use it to choose, then read the chain.

| Protocol | Base URL | Rate limit |
|---|---|---|
| DLMM | `https://dlmm.datapi.meteora.ag` | 30 requests per second |
| DAMM v2 | `https://damm-v2.datapi.meteora.ag` | 10 requests per second |

`GET /pools?query=<text>&page_size=<n>&sort_by=<field>:desc`. The search parameter is
`query`; `search` and `q` are ignored without an error. Sort fields include `tvl`,
`volume_24h`, `fee_tvl_ratio_24h`. Volume and fee values in the response are nested
(`.volume["24h"]`), unlike the flat sort key.

## Reading the numbers

| Metric | Read it as |
|---|---|
| Fee / TVL, 24h | Gross daily yield to all liquidity in the pool, before divergence loss. The first number to sort by |
| Volume, 24h | Whether the yield is repeatable. Compare with the 1h and 4h figures for a spike |
| TVL | Depth. Very low TVL means your deposit dilutes the yield you saw |
| Bin step | Whether your intended range fits in 70 bins (`references/dlmm.md`) |
| Base fee, dynamic fee | Fee per trade now; a high dynamic fee signals recent volatility |

A concentrated position earns more than the pool-wide ratio while it is in range,
roughly in proportion to how much narrower it is than the pool's active liquidity, and
nothing while it is out of range.

## Checks before recommending a pool

1. **Mints, not tickers.** Many tokens share a symbol. Confirm both mint addresses with
   the user. `pools.py` prints them.
2. **Verified and not blacklisted.** The API returns `is_verified` per token and
   `is_blacklisted` per pool. Refuse a blacklisted pool.
3. **Freeze authority.** `freeze_authority_disabled: false` means the issuer can freeze
   the token in your wallet. Normal for regulated stablecoins; a warning sign on
   anything else.
4. **Age and history.** A pool created hours ago with a large fee-to-TVL ratio is a
   launch. Fees are real and so is the chance of a one-way move.
5. **Token-2022 extensions.** Transfer fees and transfer hooks are supported by the
   connector but change the amounts received and can make a transaction too large,
   which the adapter handles by splitting it.
