---
name: hummingbot-meteora
description: "Trade and provide liquidity on Meteora (Solana) with Hummingbot's in-process Meteora connectors: pick a DLMM or DAMM v2 pool, size a range that fits the connector's limits, install and run one of the skill's sample controllers (LP rebalancer, hedged LP with a perp or spot hedge, new and trending DAMM v2 pools, fixed range and range orders), read pools and positions on chain, and diagnose failures. Use for any Hummingbot task that names Meteora, DLMM, DAMM v2, meteora_clmm, meteora_amm, bin step, or LP on Solana. For token launches, pool creation, DLMM Pro, DBC, vaults and limit orders, this skill hands off to Meteora's own skill."
license: Apache-2.0
compatibility: "Runs inside a Hummingbot checkout that has the in-process Solana transaction module (hummingbot/connector/gateway/solana). Scripts need the repo's Python environment (condor_tx_py installed) and a Solana mainnet RPC URL."
metadata: {"author": "hummingbot", "version": "0.2.0", "connectors": ["meteora_clmm", "meteora_amm"], "upstream_skill": "MeteoraAg/meteora-invent skills/meteora 2.1.0"}
---

# Hummingbot on Meteora

This skill covers **running Hummingbot against Meteora**: what the two Meteora connectors
build, how to choose a pool and a range they accept, which reference strategy fits the
user's goal, and how to check the result on chain.

It does not replace Meteora's own skill (`MeteoraAg/meteora-invent`, `skills/meteora`).
That one launches tokens, creates pools and writes TypeScript against Meteora's SDKs. This
one runs bots in pools that already exist. `coverage.yaml` records which is which.

## Coverage: what the connector does today

| Meteora product | Connector | Swap | Open | Add | Remove | Collect | Close | Notes |
|---|---|---|---|---|---|---|---|---|
| **DLMM** | `meteora_clmm` | yes | yes | yes | yes | yes | yes | Open is at most 70 bins, one position, one transaction |
| **DAMM v2** | `meteora_amm` | yes | yes | yes | yes | yes | yes | Position is an NFT over the pool's whole range |
| DLMM limit orders | none | | | | | | | Emulate with a one-sided range (`strategies/dlmm-range-order.md`) |
| DLMM Pro (beta) | none | | | | | | | Hand off |
| DBC | none | | | | | | | Hand off; graduated pools trade as DAMM v2 |
| DAMM v1, vaults, locks, farms, zap | none | | | | | | | Hand off |

Network: Solana mainnet-beta only. There is no devnet path in the connector, so the
"devnet first" rule in Meteora's skill cannot be followed here. Use the gates below
instead.

**Hand off** means: tell the user this connector does not do it, and point them to
Meteora's skill (`npx skills add MeteoraAg/meteora-invent --skill meteora`) or
`https://docs.meteora.ag/llms.txt`. Never improvise an unsupported action through raw
transactions.

## Names you must get right

| Setting | Value | Meaning |
|---|---|---|
| `connector_name` | `solana-mainnet-beta` | The network. It is what Hummingbot connects to |
| `lp_provider` | `meteora_clmm` or `meteora_amm` | The pool connector. Underscore, never `meteora/clmm` |
| `dex_name`, `trading_type` | `meteora`, `clmm` or `amm` | What `connector.add_liquidity` takes; `parse_provider(lp_provider)` returns them |
| `pool_address` | base58 pool account | DLMM: always give it. DAMM v2: the connector resolves the pool from the pair (see `references/damm-v2.md`) |
| `trading_pair` | `BASE-QUOTE` | Base is the pool's token X (DLMM) or token A (DAMM v2) |
| `strategy_type` | `0` Spot, `1` Curve, `2` BidAsk | DLMM only. Spot when omitted |

Amounts are always **token units** (`1.5` USDC, never `1500000`). Slippage is a percent
(`1` is 1%). Prices are quote per base.

## Gates before any transaction

1. **Read first.** Run `scripts/pool.py <POOL>` and show the user the pool's tokens,
   price, bin step and fee. Confirm the base and quote mints match what they expect:
   many pools share a ticker.
2. **Check the range fits.** Run `scripts/check_config.py` on the controller config. A
   DLMM open wider than 70 bins is refused by the connector; the script says so before
   any SOL is spent.
3. **Smallest amount first.** The first run on a new pool uses the smallest size that
   clears the pool's minimums. A DLMM position costs about 0.06 SOL in rent, refunded at
   close.
4. **Explicit confirmation.** State pool, side, range, amounts and slippage, then wait
   for the user to confirm in this conversation before starting a bot with real funds.
5. **Verify after.** Report the transaction signature and re-read the position with
   `scripts/positions.py <WALLET>`. Never claim a position is open without reading it.

Key hygiene: wallets are added with Hummingbot's `connect` flow. Never ask for a private
key in chat, never print one, never write one to a file.

## Pick the path

| The user wants | Do this | Read |
|---|---|---|
| Find a pool worth providing to | `scripts/pools.py --query SOL-USDC` | `references/pools.md` |
| Understand one pool | `scripts/pool.py <POOL>` | `references/dlmm.md` or `references/damm-v2.md` |
| Earn fees around the price, hands off | `meteora_lp_rebalancer`, `side: 3` | `strategies/dlmm-rebalancer.md` |
| Earn fees without the token's price risk | `meteora_lp_hedge` beside a liquidity controller | `strategies/dlmm-hedged.md` |
| LP into new or trending tokens | `meteora_damm_trending` (dry run first) | `strategies/damm-v2-trending.md` |
| Buy below or sell above the market with LP fees | `meteora_fixed_range`, one-sided | `strategies/dlmm-range-order.md` |
| Hold one range and never move it | `meteora_fixed_range`, `side: 3` | `strategies/dlmm-static-range.md` |
| Accumulate or distribute across a band | `meteora_lp_rebalancer`, BidAsk shape | `strategies/dlmm-bid-ask.md` |
| Write their own controller | Start from the closest sample | `references/controllers/README.md` |
| See open positions and unclaimed fees | `scripts/positions.py <WALLET>` | `references/connector.md` |
| Fix a failed open or close | | `references/troubleshooting.md` |
| Launch a token, create a pool, DLMM Pro, DBC, limit orders | Hand off to Meteora's skill | `coverage.yaml` |

## Scripts

Run from the repository root with the repo's environment. None of them signs or sends;
`install_controller.py` copies a controller file into `controllers/generic/`, the rest
only read.

```bash
export SOLANA_RPC_URL=<your mainnet RPC>          # required by pool.py, positions.py, check_config.py

.venv/bin/python skills/hummingbot-meteora/scripts/pools.py --query SOL-USDC --sort fee_tvl_ratio_24h
.venv/bin/python skills/hummingbot-meteora/scripts/pool.py <POOL_ADDRESS>
.venv/bin/python skills/hummingbot-meteora/scripts/positions.py <WALLET_ADDRESS>
.venv/bin/python skills/hummingbot-meteora/scripts/check_config.py conf/controllers/<file>.yml
.venv/bin/python skills/hummingbot-meteora/scripts/install_controller.py --list
```

`pools.py` calls Meteora's public data API and needs no RPC. The other three read the
chain through the same code the connector trades with, so what they print is what the
bot will see. A missing `SOLANA_RPC_URL` is an error, not a silent default: the public
endpoint rate-limits position scans.

## Sample controllers live in this skill

The controllers these strategies run on are files in `references/controllers/`, not in
Hummingbot's core `controllers/` folder: `meteora_lp_rebalancer`, `meteora_lp_hedge`,
`meteora_damm_trending` and `meteora_fixed_range`. A controller is copied into
`controllers/generic/` to run. `references/controllers/README.md` says what each does,
what it trades through and how far it has been tested.

## Running a reference strategy

1. Install the controller the strategy names:
   `.venv/bin/python skills/hummingbot-meteora/scripts/install_controller.py <controller_name>`
2. Copy the config from `strategies/configs/` to `conf/controllers/<name>.yml` and fill in
   the pool address, pair and amounts.
3. `scripts/check_config.py conf/controllers/<name>.yml` must print `OK`.
4. Reference it from a script config:

   ```yaml
   # conf/scripts/<name>.yml
   script_file_name: v2_with_controllers.py
   controllers_config:
   - <name>.yml
   ```
5. In Hummingbot: `start --v2 <name>.yml` (the file name in `conf/scripts/`), then
   `status` to watch it and `lphistory` for realised results.

## When the skill and the code disagree

The code wins. This skill describes the connector at the commit in `coverage.yaml`. If a
limit, field name or default here differs from what
`hummingbot/connector/gateway/solana/connectors/meteora_*` does, follow the code, tell
the user, and note that the skill needs an update.
