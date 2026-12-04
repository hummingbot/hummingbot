# Sample strategies

Nine strategies written for Meteora, each with a guide, a controller in
`../references/controllers/` and a config in `configs/` that passes
`scripts/check_config.py`.

| Strategy | Guide | Controller | Config |
|---|---|---|---|
| DLMM hybrid shape, reshaped and moved with the price (inspired by HawkFi's Precision Hybrid) | `meteora-reshaper.md` | `meteora_reshaper` | `meteora_reshaper.yml` |
| New and trending DAMM v2 pools | `meteora-damm-trending.md` | `meteora_damm_trending` | `meteora_damm_trending.yml` |
| DLMM Pro: market making with limit-order ladders | `meteora-pro-ladder.md` | `meteora_pro_ladder` | `meteora_pro_ladder.yml` |
| DLMM Pro: a fee range with limit-order wings | `meteora-pro-wings.md` | `meteora_pro_wings` | `meteora_pro_wings.yml` |
| DLMM Pro: a shape of ranges, re-centred in three transactions | `meteora-pro-reshaper.md` | `meteora_pro_reshaper` | `meteora_pro_reshaper.yml` |
| DLMM Pro: quotes around a CEX price, fills hedged there | `meteora-pro-xemm.md` | `meteora_pro_xemm` | `meteora_pro_xemm.yml` |
| DLMM Pro: liquidity while a launch fee is high | `meteora-pro-launch.md` | `meteora_pro_launch` | `meteora_pro_launch.yml` |
| DLMM Pro: a delegate bot that harvests and exits for the owner | `meteora-pro-keeper.md` | `meteora_pro_keeper` | `meteora_pro_keeper.yml` |
| DLMM Pro: a tight range while the volatility surcharge is high | `meteora-pro-volatility.md` | `meteora_pro_volatility` | `meteora_pro_volatility.yml` |

All ship with `dry_run: true`. Pools and amounts in the configs are placeholders:
replace them and run the check again. The DLMM Pro configs name the main SOL-USDC Pro
pool. The DLMM and DAMM v2 strategies have not been run with funds as part of this
skill; the DLMM Pro ones were run live on a mainnet fork, not on mainnet. See the
"Tested" column in `../references/controllers/README.md` and each guide's Tested
section.

## Choosing

- **A pair the user wants to keep providing liquidity to, on DLMM:** `meteora-reshaper`.
- **Chasing fee yield in new or trending tokens, on DAMM v2:** `meteora-damm-trending`.
- **Limit orders, multi-range positions or a delegate bot:** DLMM Pro. Quoting at set
  prices with no impermanent loss: `meteora-pro-ladder` (or `meteora-pro-xemm` with a
  CEX account to hedge on). A range for fees with exits waiting: `meteora-pro-wings`.
  A shape that follows the price: `meteora-pro-reshaper`. Event-driven:
  `meteora-pro-launch` (new pools) and `meteora-pro-volatility` (fast markets). A bot
  that must not hold the owner's key: `meteora-pro-keeper`.
- **A plain range that follows the price:** the generic LP Rebalancer in Hummingbot's
  core (`controllers/generic/lp_rebalancer`) with `lp_provider: meteora_clmm`. It is not
  part of this skill, but the config check covers it.

## Running one

1. Install the controller: `scripts/install_controller.py <controller_name>`.
2. Copy the config to `conf/controllers/<name>.yml` and edit it.
3. `scripts/check_config.py conf/controllers/<name>.yml` must print `OK`.
4. Start it: `hbot start <name>.yml` from the activated venv (`--controller` on later
   starts of the same file). In the interactive client, list the file under
   `controllers_config` in a `conf/scripts/` file for `v2_with_controllers.py` and run
   `start --v2 <that file>`.
5. Leave `dry_run: true` for the first run and read the log before going live.
6. To unwind a DLMM Pro strategy: `hbot config stop true`, wait for "Stopped" in the
   log, then `hbot stop`.
