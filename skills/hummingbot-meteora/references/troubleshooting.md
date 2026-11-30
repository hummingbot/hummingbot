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
| Error code `INSUFFICIENT_BALANCE` | Wallet short of a token or of SOL for rent and fees | Keep at least 0.1 SOL free beyond the position; enable `autoswap` in the rebalancer |
| Transaction too large | Bin arrays to create, transfer-hook accounts or rewards | The adapter retries with smaller transactions on its own. If it still fails, narrow the range |
| Blockhash expired, confirmation timeout | Congestion or a slow RPC | Check whether the signature landed, then retry; use a paid RPC |
| Error code `RATE_LIMITED` on a DAMM v2 action | GeckoTerminal's pool search throttled the pair lookup | Wait a minute and retry |
| HTTP 429 or slow position reads | Public RPC | Set `solana_rpc_url` in the client config to a paid endpoint |
| Executor stuck in `OPENING` | The open failed and is being retried | Read the log for the refusal above; stop the executor, fix the config |

**Known gap, slippage on Meteora.** The LP executor widens its slippage only when a
failure carries the code `SLIPPAGE_EXCEEDED`
(`slippage_pct` 0.05 → 0.25 → 1.25 → 5). The module's table of recognised slippage
errors (`hummingbot/connector/gateway/solana/program_errors.py`) lists Jupiter, DFlow,
Orca and Raydium, not Meteora. A Meteora slippage failure therefore arrives as
`SIMULATION_FAILED`, and the executor does not widen. On an open it goes to `FAILED`;
the LP Rebalancer then starts a replacement at the same 0.05% default, so the failure
repeats. A DLMM close carries no slippage value and is not affected.

- **The skill's sample controllers** have a `slippage_pct` setting; set it to a workable
  start (0.5 to 1 for majors, more for volatile pairs).
- **The core `lp_rebalancer`** has no slippage field and always starts executors at the
  `LPExecutorConfig` default of 0.05%, so it has no config workaround. The real fix is
  in code: add the Meteora codes to `KNOWN` with `slippage=True` (DLMM 6003
  `ExceededAmountSlippageTolerance` and 6004 `ExceededBinSlippageTolerance`; DAMM v2
  6002 `ExceededSlippage`; confirm each against the program's IDL first).
- **Your own controller:** set `slippage_pct` on `LPExecutorConfig`.

## After any failure

1. `scripts/positions.py <WALLET>`: is there a position you did not expect, or one
   missing?
2. If a signature was printed, look it up on `https://solscan.io/tx/<SIG>`.
3. Only then retry.

## Not a connector problem

Questions about Meteora's own tools (`pnpm studio ...`, TypeScript SDK errors, DLMM Pro
error 60xx, config validation) belong to Meteora's skill and its
`references/troubleshooting.md`.
