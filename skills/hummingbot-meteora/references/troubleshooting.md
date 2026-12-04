# Troubleshooting

Find the message, apply the fix, re-read state before retrying. Never resend a
transaction that may have landed: check the signature first.

## Refused before anything is sent

These come from the connector's own checks. Nothing was signed and nothing was paid.

| Message contains | Cause | Fix |
|---|---|---|
| `The range spans N bins; a Meteora DLMM open is at most 70 bins` | Range too wide for the pool's bin step | Narrow the range to what the message states, or pick a pool with a wider bin step |
| `the price ... is below the range: open it with the base token only` | Range sits above the price but quote was offered | Send base only, or move the range |
| `the price ... is above the range: open it with the quote token only` | Range sits below the price but base was offered | Send quote only, or move the range |
| `lowerPrice ... is above the price` / `upperPrice ... is not above the price` | A one-sided open on the wrong side | Swap the side or the bound |
| `pool ... does not exist` / `is not a Meteora DLMM pool (owner ...)` | Wrong address, or a DAMM v2 or DLMM Pro pool given to `meteora_clmm` | Run `scripts/pool.py`; it reports which program owns the account |
| `position ... does not exist (closed?)` | Position already closed | Re-read with `scripts/positions.py` |
| `position ... belongs to ..., not ...` | Wrong wallet selected | Use the owner's wallet |
| `strategyType is 0 (Spot), 1 (Curve) or 2 (BidAsk)` | Bad shape value | Use 0, 1 or 2 |
| `is less than one raw unit` | Amount rounds to zero at the token's decimals | Raise the amount |
| `positions are full range: give no lowerPrice or upperPrice` | A price range was given to a DAMM v2 (`meteora_amm`) open | Drop the range; for a ranged position use a DLMM pool |
| `Unknown connector ...` | Provider spelled `meteora/clmm` or `meteora` | Use `meteora_clmm` or `meteora_amm` |
| `DAMM v2 position ... has no unlocked liquidity` | Everything is locked or vesting | Collect fees only |
| `still holds vesting liquidity and cannot be closed yet` | Close attempted during vesting | Remove the unlocked part; close after vesting |
| `Could not find pool for <pair>` | DAMM v2 pair lookup found no pool owned by the program | Confirm the pair and mints with `scripts/pools.py --protocol damm-v2` |

## Failed in simulation or on chain

| Symptom | Cause | Fix |
|---|---|---|
| Error code `SIMULATION_FAILED` with a Meteora program error about slippage | Price moved between quote and send | Retry; if it repeats, raise `slippage_pct` with the user's consent. See the note below |
| Error code `INSUFFICIENT_BALANCE` | Wallet short of a token or of SOL for rent and fees | Keep at least 0.1 SOL free beyond the position; enable `autoswap` in the core LP Rebalancer |
| Transaction too large | Bin arrays to create, transfer-hook accounts or rewards | The adapter retries with smaller transactions on its own. If it still fails, narrow the range |
| Blockhash expired, confirmation timeout | Congestion or a slow RPC | Check whether the signature landed, then retry; use a paid RPC |
| Error code `RATE_LIMITED` on a DAMM v2 action | GeckoTerminal's pool search throttled the pair lookup | Wait a minute and retry |
| HTTP 429 or slow position reads | Public RPC | Set `solana_rpc_url` under `gateway:` in `conf/conf_client.yml` to a paid endpoint (`hbot config` refuses this key), and `SOLANA_RPC_URL` for the scripts |
| Executor stuck in `OPENING` | The open failed and is being retried | Read the log for the refusal above; stop the executor, fix the config |

**Known gap, slippage on Meteora.** The LP executor widens its slippage only when a
failure carries the code `SLIPPAGE_EXCEEDED`
(`slippage_pct` 0.05 → 0.25 → 1.25 → 5). The module's table of recognised slippage
errors (`hummingbot/connector/gateway/solana/program_errors.py`) lists Jupiter, DFlow,
Orca and Raydium, not Meteora. A Meteora slippage failure therefore arrives as
`SIMULATION_FAILED`, and the executor does not widen. On an open it goes to `FAILED`;
the LP Rebalancer then starts a replacement at the same 0.05% default, so the failure
repeats. A DLMM close carries no slippage value and is not affected.

- **The skill's sample controllers** have a `slippage_pct` setting (default 1); raise
  it for volatile pairs.
- **The core `lp_rebalancer`** has no slippage field and always starts executors at the
  `LPExecutorConfig` default of 0.05%, so it has no config workaround. The real fix is
  in code: add the Meteora codes to `KNOWN` with `slippage=True` (DLMM 6003
  `ExceededAmountSlippageTolerance` and 6004 `ExceededBinSlippageTolerance`; DAMM v2
  6002 `ExceededSlippage`; confirm each against the program's IDL first).
- **Your own controller:** set `slippage_pct` on `LPExecutorConfig`.

## DLMM Pro (`meteora_pro_clmm`) and its sample controllers

| Message contains | Cause | Fix |
|---|---|---|
| `the installed condor_tx_py predates the DLMM Pro connector` | The Python was updated but the Rust module was not rebuilt | `make install` (or `uv sync --reinstall-package condor-tx-py`) |
| `the amounts fund no liquidity in this range at the pool's price` | One token offered to a range that holds the price, or the wrong token beside it | A range around the price needs both tokens; above it base only, below it quote only. The Pro samples place one-sided ranges themselves |
| `InvalidParameters` (6037) on a limit order | Ticks out of order or repeated | The connector sorts them; on a raw call send each tick once, ascending |
| A limit order refused for its side | The price moved past a level between the read and the send | Asks rest above the pool's tick, bids at or below it; the samples drop such levels and quote again next pass |
| `... neither holds <mint> nor is its approved delegate` | Wrong wallet, or the delegate was revoked | `scripts/positions.py <OWNER>` shows `delegatePermission` |
| `is not the owner of position ... and its delegate permissions (...) do not allow ...` | The action needs a permission the owner did not grant | `scripts/pro_owner.py delegate` with the missing permission, from the owner's install |
| `removing every range of position ... would leave it empty` | `clmm_pro_remove_ranges` on all slots | Close the position instead (owner only) |
| `No configuration class found` / validation against `MeteoraProConfigBase` | A Pro controller imports the base classes by name | Import the module (`from controllers.generic import meteora_pro_base as pro`); Hummingbot takes the first config class in the module by name |
| `unknown config key 'stop'` from `hbot config` | The config file has no `stop:` line | Add `stop: false` to the file, or copy the sample config again |
| `'PaperTradeExchange' object has no attribute '_order_tracker'` | Hummingbot's order executor on a paper venue (xemm's hedge) | The paper order still fills; the executor stays RUNNING. Live connectors have `_order_tracker`, but that path was not run |
| `exists as v2-script and controller` from `hbot start` | The first start wrote a `conf/scripts/` wrapper of the same name | `hbot start <name>.yml --controller` |
| `a bot is already running` | One bot per install | `hbot stop` (no name), then start |
| `hbot` fails importing pandas or NumPy | `hbot` ran with a Python outside the repo's venv | `source .venv/bin/activate` first |
| `meteora_pro_* pass failed` repeating in the log | A pass raised; the controller retries each `refresh_interval` | Read the first error. Set `stop: true` to unwind |

## After any failure

1. `scripts/positions.py <WALLET>`: is there a position you did not expect, or one
   missing?
2. If a signature was printed, look it up on `https://solscan.io/tx/<SIG>`.
3. Only then retry.

## Not a connector problem

Questions about Meteora's own tools (`pnpm studio ...`, TypeScript SDK errors, config
validation) belong to Meteora's skill and its
`references/troubleshooting.md`.
