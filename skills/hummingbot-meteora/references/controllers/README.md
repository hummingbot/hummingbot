# Sample controllers

Nine controllers written for Meteora live here, in the skill. The DLMM and DAMM v2 ones
are each one self-contained Python file; the seven DLMM Pro ones share
`meteora_pro_base.py` (the pool read, tick arithmetic, orders, positions, dry run and
the pass loop), which the installer copies beside them. To run one, copy it into `controllers/generic/` and name it in a config:

```bash
.venv/bin/python skills/hummingbot-meteora/scripts/install_controller.py --list
.venv/bin/python skills/hummingbot-meteora/scripts/install_controller.py meteora_reshaper
```

Hummingbot imports a controller as `controllers.<controller_type>.<controller_name>`, so
the file has to be in that folder; the installer refuses to overwrite a copy that
differs unless `--replace` is given. `scripts/check_config.py` reads the controller from
this folder, so a config can be checked before anything is installed.

| Controller | Protocol | What it does | Tested |
|---|---|---|---|
| `meteora_reshaper.py` | DLMM | One position in a hybrid shape (half Spot, half Bid-Ask), reshaped inside its range as the price moves and moved beside the price, without swapping, when the price leaves it. Inspired by HawkFi's Precision Hybrid model | Logic tests against a simulated client; every instruction accepted by the connector's quote; dry run on a live pool. No transaction sent |
| `meteora_damm_trending.py` | DAMM v2 | Scans Meteora for new or trending pools, enters the best that pass the filters, exits on time, stop loss or take profit | Scan and entry planning run live in dry run. Swaps, deposits and exits never sent |
| `meteora_pro_ladder.py` | DLMM Pro | Ask and bid limit-order ladders around the price, re-centred on a move or an age | Fork, live, through `hbot start` (see each guide's Tested section) |
| `meteora_pro_wings.py` | DLMM Pro | A core range plus take-profit and re-entry order wings; rebuilt one-sided after a run | Fork, live |
| `meteora_pro_reshaper.py` | DLMM Pro | Spot, curve or bid-ask shape of ranges in one position, re-centred in three transactions | Fork, live; unit tests for the shape |
| `meteora_pro_xemm.py` | DLMM Pro | Ladders around a CEX mid, fills hedged with market orders there | Fork, live, hedging on a paper venue |
| `meteora_pro_launch.py` | DLMM Pro | Enters on a high fee, exits on decay, time or range | Fork, live, on a low threshold (no launch pool) |
| `meteora_pro_keeper.py` | DLMM Pro | Runs as a delegate: harvests fees and withdraws to the owner on an exit rule | Fork, live, owner and delegate wallets |
| `meteora_pro_volatility.py` | DLMM Pro | Core range plus a tight burst range while the volatility accumulator is high | Fork, live, on a low threshold |

All ship with `dry_run: true` and all call the Solana client directly, so their trades
are not in Hummingbot's `history`. Take the first live run of any at the smallest
size the pool accepts, and read `SKILL.md`'s gates first.

The generic LP Rebalancer is not here: it stays in Hummingbot's core at
`controllers/generic/lp_rebalancer` and works on Meteora with
`lp_provider: meteora_clmm`. Use it for a simple single-shape range that follows the
price; `scripts/check_config.py` checks its configs too.

## Writing another one

1. Start from the closer sample. Keep it one file with a `<Name>Config(ControllerConfigBase)`
   whose `controller_name` equals the file name, and a `ControllerBase` subclass.
   For DLMM Pro, subclass `pro.MeteoraProConfigBase` and `pro.MeteoraProController`
   after `from controllers.generic import meteora_pro_base as pro`, and write `work()`.
   Import the module, not the two classes: Hummingbot takes the first config and
   controller class it finds in the module by name, and the base's names sort first.
2. Add a config under `strategies/configs/` and a guide under `strategies/`.
3. Add it to `CONTROLLERS` in `scripts/check_config.py`.
4. List it in the table above and under `controllers:` in `coverage.yaml`.

## Things every sample has to respect

- A DLMM open is at most 70 bins. Refuse a wider range before spending anything.
- A DLMM Pro order rests on at most 25 ticks; a position holds at most 45 ranges. A
  range around the price needs both tokens.
- Count a DLMM Pro strategy's tokens from `baseTokenDeposited` / `quoteTokenDeposited`
  (read at the pool's reserves), not from wallet balance changes, which include rent
  and network fees.
- `lp_provider` is `meteora_clmm` or `meteora_amm`, never `meteora/clmm`.
- Meteora slippage failures are not yet classified as slippage, so nothing widens the
  tolerance automatically. Give the controller a slippage setting.
- Reshaping a DLMM position, and anything on a named DAMM v2 pool, has no executor. Use
  the client (`connector._get_gateway_instance()`), check `status == 1` on every answer,
  and keep your own record of what the strategy holds.
- Never act on a failed read. If the pool or a position cannot be read, send nothing.
