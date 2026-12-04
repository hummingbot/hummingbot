---
name: hummingbot-meteora
description: "Trade and provide liquidity on Meteora (Solana) with Hummingbot's in-process Meteora connectors: pick a DLMM, DLMM Pro or DAMM v2 pool, size a range that fits the connector's limits, install and run the skill's sample controllers (a DLMM reshaper inspired by HawkFi's Precision Hybrid; new and trending DAMM v2 pools; and seven DLMM Pro strategies: limit-order ladders, a range with order wings, multi-range reshaping, cross-venue quoting with a hedge, launch-fee liquidity, a delegate keeper bot, and volatility bursts), read pools, positions and limit orders on chain, and diagnose failures. Use for any Hummingbot task that names Meteora, DLMM, DLMM Pro, DAMM v2, meteora_clmm, meteora_pro_clmm, meteora_amm, bin step, tick spacing, limit orders on Meteora, or LP on Solana. For token launches, pool creation, DBC and vaults, this skill hands off to Meteora's own skill."
license: Apache-2.0
compatibility: "Runs inside a Hummingbot checkout that has the in-process Solana transaction module (hummingbot/connector/gateway/solana). Scripts need the repo's Python environment (condor_tx_py installed) and a Solana mainnet RPC URL."
metadata: {"author": "hummingbot", "version": "0.5.0", "connectors": ["meteora_clmm", "meteora_pro_clmm", "meteora_amm"], "upstream_skill": "MeteoraAg/meteora-invent skills/meteora 2.1.0"}
---

# Hummingbot on Meteora

This skill covers **running Hummingbot against Meteora**: what the three Meteora connectors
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
| **DLMM Pro** (beta) | `meteora_pro_clmm` | yes | yes | yes | yes | yes | yes | Positions of 1 to 45 ranges, native limit orders, delegates. See `references/dlmm-pro.md` |
| DLMM (classic) limit orders | none | | | | | | | Use DLMM Pro's, or a one-sided range (`references/dlmm.md`) |
| DBC | none | | | | | | | Hand off; graduated pools trade as DAMM v2 |
| DAMM v1, vaults, locks, farms, zap | none | | | | | | | Hand off |

Network: Solana mainnet-beta only. The bot's RPC is `solana_rpc_url` under `gateway:` in
`conf/conf_client.yml` (edit the file: `hbot config` does not set it); the scripts use
`SOLANA_RPC_URL`. There is no devnet path in the connector, so the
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
| `lp_provider` | `meteora_clmm`, `meteora_pro_clmm` or `meteora_amm` | The pool connector. Underscore, never `meteora/clmm` |
| `dex` (client calls) | `meteora`, `meteora_pro` | What `connector._get_gateway_instance()` methods take for DLMM and DLMM Pro |
| `dex_name`, `trading_type` | `meteora`, `clmm` or `amm` | What `connector.add_liquidity` takes; `parse_provider(lp_provider)` returns them |
| `pool_address` | base58 pool account | DLMM: always give it. DAMM v2: the connector resolves the pool from the pair (see `references/damm-v2.md`) |
| `trading_pair` | `BASE-QUOTE` | Base is the pool's token X (DLMM) or token A (DAMM v2) |
| `strategy_type` | `0` Spot, `1` Curve, `2` BidAsk | DLMM only. Spot when omitted. Always the number; see `references/distributions.md`. A DLMM Pro shape is built from ranges instead |

Amounts are always **token units** (`1.5` USDC, never `1500000`). Slippage is a percent
(`1` is 1%). Prices are quote per base.

## Gates before any transaction

1. **Read first.** Run `scripts/pool.py <POOL>` and show the user the pool's tokens,
   price, bin step and fee. Confirm the base and quote mints match what they expect:
   many pools share a ticker.
2. **Check the range fits.** Run `scripts/check_config.py` on the controller config. A
   DLMM open wider than 70 bins is refused by the connector; the script says so before
   any SOL is spent. For DLMM Pro it prints the ticks and ranges the controller would use.
3. **Smallest amount first.** The first run on a new pool uses the smallest size that
   clears the pool's minimums. A DLMM position costs about 0.06 SOL in rent; a DLMM Pro
   position or limit order about 0.007 SOL each, refunded at close or cancel. A DLMM Pro
   open on ticks the pool has no tick array for also pays to create one (0.001 to 0.014
   SOL each on mainnet), which closing the position does not return.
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
| Choose or change a liquidity distribution (Spot, Curve, Bid-Ask, Wave) | Set `strategyType`, or mix two in one position | `references/distributions.md` |
| Provide liquidity on DLMM and keep it working as the price moves | `meteora_reshaper` (dry run first) | `strategies/meteora-reshaper.md` |
| Understand DLMM Pro: ticks, multi-range positions, limit orders, delegates | `scripts/pool.py <POOL>` | `references/dlmm-pro.md` |
| Market make with limit orders on DLMM Pro | `meteora_pro_ladder` | `strategies/meteora-pro-ladder.md` |
| A fee range with exit and re-entry orders resting beyond it | `meteora_pro_wings` | `strategies/meteora-pro-wings.md` |
| A shaped DLMM Pro position that follows the price cheaply | `meteora_pro_reshaper` | `strategies/meteora-pro-reshaper.md` |
| Quote on DLMM Pro around a CEX price and hedge there | `meteora_pro_xemm` | `strategies/meteora-pro-xemm.md` |
| Provide while a new pool's launch fee is high | `meteora_pro_launch` | `strategies/meteora-pro-launch.md` |
| Let a bot tend a position without holding the owner's key | `scripts/pro_owner.py delegate`, then `meteora_pro_keeper` | `strategies/meteora-pro-keeper.md` |
| Concentrate while the volatility surcharge is high | `meteora_pro_volatility` | `strategies/meteora-pro-volatility.md` |
| Cancel a DLMM Pro order a stopped bot left resting | `scripts/positions.py <WALLET>`, then `scripts/pro_owner.py cancel <ORDER>` | `references/dlmm-pro.md` |
| LP into new or trending tokens on DAMM v2 | `meteora_damm_trending` (dry run first) | `strategies/meteora-damm-trending.md` |
| A plain range that follows the price | The core LP Rebalancer, `lp_provider: meteora_clmm` | `controllers/generic/lp_rebalancer/README.md` |
| Write their own controller | Start from the closer sample | `references/controllers/README.md` |
| See open positions and unclaimed fees | `scripts/positions.py <WALLET>` | `references/connector.md` |
| Fix a failed open or close | | `references/troubleshooting.md` |
| Launch a token, create a pool, DBC, vaults, locks | Hand off to Meteora's skill | `coverage.yaml` |

## Scripts

Run from the repository root with the repo's environment. Only `pro_owner.py` signs:
it approves or revokes a DLMM Pro delegate, or cancels a DLMM Pro limit order, with the
install's own wallet, after showing what it will do and reading back `yes`.
`install_controller.py` copies a controller file into `controllers/generic/`; the rest
only read.

```bash
export SOLANA_RPC_URL=<your mainnet RPC>          # required by pool.py, positions.py, check_config.py

.venv/bin/python skills/hummingbot-meteora/scripts/pools.py --query SOL-USDC --sort fee_tvl_ratio_24h
.venv/bin/python skills/hummingbot-meteora/scripts/pool.py <POOL_ADDRESS>
.venv/bin/python skills/hummingbot-meteora/scripts/positions.py <WALLET_ADDRESS>
.venv/bin/python skills/hummingbot-meteora/scripts/check_config.py conf/controllers/<file>.yml
.venv/bin/python skills/hummingbot-meteora/scripts/install_controller.py --list
.venv/bin/python skills/hummingbot-meteora/scripts/pro_owner.py --help     # signs: see above
```

`pools.py` calls Meteora's public data API and needs no RPC. The other three read the
chain through the same code the connector trades with, so what they print is what the
bot will see. A missing `SOLANA_RPC_URL` is an error, not a silent default: the public
endpoint rate-limits position scans.

## Sample controllers live in this skill

Nine controllers written for Meteora are files in `references/controllers/`:
`meteora_reshaper` (DLMM), `meteora_damm_trending` (DAMM v2) and seven `meteora_pro_*`
controllers (DLMM Pro), which share `meteora_pro_base.py`. A controller is copied into
`controllers/generic/` to run; the installer copies the Pro base with any Pro controller. `references/controllers/README.md` says what
each does and how far it has been tested. The generic LP Rebalancer stays in
Hummingbot's core and also works on Meteora.

## Running a reference strategy

1. Install the controller the strategy names:
   `.venv/bin/python skills/hummingbot-meteora/scripts/install_controller.py <controller_name>`
2. Copy the config from `strategies/configs/` to `conf/controllers/<name>.yml` and fill in
   the pool address, pair and amounts.
3. `scripts/check_config.py conf/controllers/<name>.yml` must print `OK`.
4. For the interactive client only, reference it from a script config (`hbot start`
   does this for you):

   ```yaml
   # conf/scripts/<name>.yml
   script_file_name: v2_with_controllers.py
   controllers_config:
   - <name>.yml
   ```
5. Start it with `hbot start <name>.yml` (after `source .venv/bin/activate`: outside the
   venv `hbot` can pick up another Python) and watch it with `hbot status` and
   `hbot logs`. The first start writes a `conf/scripts/<name>.yml` wrapper, so a later
   start of the same file needs `--controller`. One bot runs per install; `hbot stop`
   takes no name. In the interactive client, run `start --v2` on the `conf/scripts/` file.
   Every sample controller starts in dry run and records its own trades in the log.
   The DLMM Pro samples unwind with `hbot config stop true` (cancel orders, close
   positions) before `hbot stop`; stopping first leaves their orders and positions
   resting in the wallet.

## When the skill and the code disagree

The code wins. This skill describes the connector at the commit in `coverage.yaml`. If a
limit, field name or default here differs from what
`hummingbot/connector/gateway/solana/connectors/meteora_*` does, follow the code, tell
the user, and note that the skill needs an update.
