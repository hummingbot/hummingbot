# Sample strategies

Two strategies written for Meteora, each with a guide, a controller in
`../references/controllers/` and a config in `configs/` that passes
`scripts/check_config.py`.

| Strategy | Guide | Controller | Config |
|---|---|---|---|
| DLMM hybrid shape, reshaped and moved with the price (inspired by HawkFi's Precision Hybrid) | `meteora-reshaper.md` | `meteora_reshaper` | `meteora_reshaper.yml` |
| New and trending DAMM v2 pools | `meteora-damm-trending.md` | `meteora_damm_trending` | `meteora_damm_trending.yml` |

Both ship with `dry_run: true`. Pools and amounts in the configs are placeholders:
replace them and run the check again. Neither strategy has been run with funds as part
of this skill; see the "Tested" column in `../references/controllers/README.md`.

## Choosing

- **A pair the user wants to keep providing liquidity to, on DLMM:** `meteora-reshaper`.
- **Chasing fee yield in new or trending tokens, on DAMM v2:** `meteora-damm-trending`.
- **A plain range that follows the price:** the generic LP Rebalancer in Hummingbot's
  core (`controllers/generic/lp_rebalancer`) with `lp_provider: meteora_clmm`. It is not
  part of this skill, but the config check covers it.

## Running one

1. Install the controller: `scripts/install_controller.py <controller_name>`.
2. Copy the config to `conf/controllers/<name>.yml` and edit it.
3. `scripts/check_config.py conf/controllers/<name>.yml` must print `OK`.
4. Start it: `hbot start <name>.yml`. In the interactive client, list the file under
   `controllers_config` in a `conf/scripts/` file for `v2_with_controllers.py` and run
   `start --v2 <that file>`.
5. Leave `dry_run: true` for the first run and read the log before going live.
