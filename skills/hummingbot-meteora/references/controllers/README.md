# Sample controllers

Two controllers written for Meteora live here, in the skill. Each is one self-contained
Python file. To run one, copy it into `controllers/generic/` and name it in a config:

```bash
.venv/bin/python skills/hummingbot-meteora/scripts/install_controller.py --list
.venv/bin/python skills/hummingbot-meteora/scripts/install_controller.py meteora_rebalancer
```

Hummingbot imports a controller as `controllers.<controller_type>.<controller_name>`, so
the file has to be in that folder; the installer refuses to overwrite a copy that
differs unless `--replace` is given. `scripts/check_config.py` reads the controller from
this folder, so a config can be checked before anything is installed.

| Controller | Protocol | What it does | Tested |
|---|---|---|---|
| `meteora_rebalancer.py` | DLMM | One position in a hybrid shape (half Spot, half Bid-Ask), reshaped inside its range as the price moves and moved beside the price, without swapping, when the price leaves it. HawkFi's "Precision Hybrid + Rebalance" logic | Logic tests against a simulated client; every instruction accepted by the connector's quote; dry run on a live pool. No transaction sent |
| `meteora_damm_trending.py` | DAMM v2 | Scans Meteora for new or trending pools, enters the best that pass the filters, exits on time, stop loss or take profit | Scan and entry planning run live in dry run. Swaps, deposits and exits never sent |

Both ship with `dry_run: true` and both call the Solana client directly, so their trades
are not in Hummingbot's `history`. Take the first live run of either at the smallest
size the pool accepts, and read `SKILL.md`'s gates first.

The generic LP Rebalancer is not here: it stays in Hummingbot's core at
`controllers/generic/lp_rebalancer` and works on Meteora with
`lp_provider: meteora_clmm`. Use it for a simple single-shape range that follows the
price; `scripts/check_config.py` checks its configs too.

## Writing another one

1. Start from the closer sample. Keep it one file with a `<Name>Config(ControllerConfigBase)`
   whose `controller_name` equals the file name, and a `ControllerBase` subclass.
2. Add a config under `strategies/configs/` and a guide under `strategies/`.
3. Add it to `CONTROLLERS` in `scripts/check_config.py`.
4. List it in the table above and under `controllers:` in `coverage.yaml`.

## Things every sample has to respect

- A DLMM open is at most 70 bins. Refuse a wider range before spending anything.
- `lp_provider` is `meteora_clmm` or `meteora_amm`, never `meteora/clmm`.
- Meteora slippage failures are not yet classified as slippage, so nothing widens the
  tolerance automatically. Give the controller a slippage setting.
- Reshaping a DLMM position, and anything on a named DAMM v2 pool, has no executor. Use
  the client (`connector._get_gateway_instance()`), check `status == 1` on every answer,
  and keep your own record of what the strategy holds.
- Never act on a failed read. If the pool or a position cannot be read, send nothing.
