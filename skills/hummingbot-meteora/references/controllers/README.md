# Sample controllers

The controllers a Meteora strategy runs on live here, in the skill, not in Hummingbot's
core `controllers/` folder. Each is one self-contained Python file. To run one, copy it
into `controllers/generic/` and name it in a config:

```bash
.venv/bin/python skills/hummingbot-meteora/scripts/install_controller.py --list
.venv/bin/python skills/hummingbot-meteora/scripts/install_controller.py meteora_lp_rebalancer
```

Hummingbot imports a controller as `controllers.<controller_type>.<controller_name>`, so
the file has to be in that folder; the installer refuses to overwrite a copy that
differs unless `--replace` is given. `scripts/check_config.py` reads the controller from
this folder, so a config can be checked before anything is installed.

| Controller | What it does | Trades through | Tested |
|---|---|---|---|
| `meteora_lp_rebalancer.py` | A DLMM range that follows the price: closes when the price leaves by a threshold, re-opens one-sided with what it holds. Docs: `meteora_lp_rebalancer.md` | LP executor, order executor for autoswap | Core logic unchanged from `controllers/generic/lp_rebalancer`; the added `slippage_pct` setting has a logic test |
| `meteora_lp_hedge.py` | Hedges the base exposure of the wallet's DLMM positions in a pool with a perp short or spot sales. Opens no liquidity itself | Order executors on the hedge venue | Logic tests with mocked venues; not run with funds |
| `meteora_damm_trending.py` | Scans Meteora for new or trending DAMM v2 pools, enters the best that pass the filters, exits on time, stop loss or take profit. `dry_run` by default | The Solana client directly (no executor exists for DAMM v2) | Scan and entry planning run live in dry run; swaps, deposits and exits never sent |
| `meteora_fixed_range.py` | One DLMM range between fixed prices, opened once: a resting range order, or a static two-sided range | LP executor | Logic tests; not run with funds |

"Not run with funds" means exactly that. Take the first run of any of them at the
smallest size the pool accepts, and read `SKILL.md`'s gates first.

## Writing another one

1. Start from the closest sample. Keep it one file with a `<Name>Config(ControllerConfigBase)`
   whose `controller_name` equals the file name, and a `ControllerBase` subclass.
2. Add a config under `strategies/configs/` and a guide under `strategies/`.
3. If it opens DLMM ranges, add it to `CONTROLLERS` in `scripts/check_config.py` with a
   function that returns the ranges it can open.
4. List it in the table above and under `controllers:` in `coverage.yaml`.

## Things every sample has to respect

- A DLMM open is at most 70 bins. Refuse a wider range before spending anything.
- `lp_provider` is `meteora_clmm` or `meteora_amm`, never `meteora/clmm`.
- Meteora slippage failures are not yet classified as slippage, so an executor does not
  widen its tolerance on its own. Give the controller a slippage setting.
- A DAMM v2 add or remove through `connector.add_liquidity` cannot name a pool and emits
  no liquidity events. Use the client (`connector._get_gateway_instance()`) with a pool
  address, check `status == 1` on every answer, and keep your own record.
- Never act on a failed read. If positions or prices cannot be read, send nothing.
