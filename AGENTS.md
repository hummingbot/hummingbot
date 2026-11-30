# Agent instructions

Guidance for AI agents working in this repository, whether you are helping someone
trade with Hummingbot or changing its code. This is the one instructions file; there is
no separate `CLAUDE.md`.

## What Hummingbot is

Hummingbot is an open-source framework for running automated trading bots. A bot is one
process that loads a strategy, connects to one or more venues through **connectors**, and
places and manages orders. Everything a user does comes down to three steps: connect a
venue, write a config for a strategy, and run it.

## Read the venue skill first

Each venue can have a skill in `skills/<name>/`: what its connector supports, its limits,
sample controllers and how to run them.

Before you answer or act on a request that names a venue or one of its connectors, check
`skills/` for a matching folder and read its `SKILL.md` first, then follow it. For
example, a request about Meteora, DLMM, DAMM v2, `meteora_clmm` or `meteora_amm` is
covered by `skills/hummingbot-meteora/SKILL.md`.

When a skill and the code disagree, the code wins: say so, and note that the skill needs
an update.

## The pieces

| Piece | Where | What it is |
|---|---|---|
| Connectors | `hummingbot/connector/` | One per venue. They give every venue the same interface: balances, order books, placing and cancelling orders, events |
| Executors | `hummingbot/strategy_v2/executors/` | Building blocks that run one trading pattern from start to finish: `order`, `position`, `dca`, `grid`, `twap`, `arbitrage`, `xemm`, `lp` |
| Controllers | `controllers/` | Reusable strategies. A controller reads the market and creates or stops executors. Its config can be tuned while the bot runs |
| Scripts | `scripts/` | Single-file strategies: the simplest way to write a custom bot. `v2_with_controllers.py` is the script that runs controllers |
| V1 strategies | `hummingbot/strategy/` | The older strategy framework (pure market making, cross-exchange market making). Prefer controllers for new work |
| Skills | `skills/` | Per-venue knowledge for agents, with sample controllers for that venue |
| Backtesting | `hummingbot/strategy_v2/backtesting/` | Runs a controller against historical data |

How they fit together: **a script or loader runs controllers, a controller creates
executors, an executor places orders through a connector.**

### Connectors

- `hummingbot/connector/exchange/<name>/`: spot venues, centralized and on-chain order
  books. Connected with API keys or a wallet key.
- `hummingbot/connector/derivative/<name>/`: perpetual venues. Their names end in
  `_perpetual` (for example `hyperliquid_perpetual`), and code tells perps from spot by
  that name.
- `hummingbot/connector/gateway/`: on-chain DEXs that are not order books. On this
  branch the Solana DEXs (Jupiter, DFlow, Meteora, Orca, Raydium) run **in process**
  from `hummingbot/connector/gateway/solana/`; there is no Gateway server. The connector
  is named after the network, `solana-mainnet-beta`, and each DEX is a provider such as
  `jupiter`, `meteora_clmm` or `orca_clmm`.
- Paper trading: a spot exchange listed under paper trade in the client settings can be
  used as `<name>_paper_trade` (`binance_paper_trade`), which simulates fills against
  live market data with no API keys.

A trading pair is always `BASE-QUOTE` (`BTC-USDT`, `SOL-USDC`).

### Controllers and configs

Controllers are grouped by type: `controllers/generic/`, `controllers/market_making/`,
`controllers/directional_trading/`. Hummingbot loads a controller as
`controllers.<controller_type>.<controller_name>`, so a config's `controller_type` and
`controller_name` must match the folder and file.

Configs are YAML files, one folder per kind. File names are unique across the three:

| Folder | Holds |
|---|---|
| `conf/controllers/` | Controller configs |
| `conf/scripts/` | Script configs |
| `conf/strategies/` | V1 strategy configs |
| `conf/conf_client.yml` | Global client settings, including the Solana RPC URL |
| `conf/connectors/` | Encrypted API keys and wallet keys. Never read, print or edit these |

## Running it

Install from source with `make install` (needs [uv](https://docs.astral.sh/uv/) and a C
compiler), then `source .venv/bin/activate`. The Python environment is `.venv/`.

Use the **`hbot` CLI**. It is non-interactive, prints Markdown, and returns stable exit
codes, so it is the interface to use from an agent. `hummingbot/cli/README.md` is the
full reference.

```bash
hbot connect <connector>            # store keys (encrypted); --fields shows what it needs
hbot balance                        # confirm funds
hbot create <strategy> --name conf_x.yml --set key=value ...   # make a config
hbot start conf_x.yml               # run it; a controller config gets its loader automatically
hbot status                         # run state and recent errors
hbot logs                           # tail the log
hbot config <key> <value>           # tune; controllers apply updatable fields in about 10 s
hbot history                        # PnL, fees, volume
hbot stop                           # stop and cancel open orders
```

- **One bot per install.** A second `start` fails unless you pass `--replace`.
- **Password.** The keystore password comes from `HBOT_PASSWORD` or `--password-stdin`,
  never from the command line. A missing or wrong password exits with code 4.
- **Exit codes** are the contract: 0 ok, 1 error, 2 not found, 3 not running, 4 config
  error, 5 timeout. Branch on them, not on the text.
- **State.** `data/bot/` holds the current bot, `data/<name>.sqlite` its trades,
  `logs/logs_<name>.log` its log.

The interactive client (`make run`) has the same commands in a terminal UI. There a
controller needs a script config in `conf/scripts/` that lists it under
`controllers_config`, started with `start --v2 <that file>`.

### A first run

No keys needed: the `simple_pmm` script on paper trading.

```bash
hbot create simple_pmm --name conf_paper_bot.yml \
     --set exchange=binance_paper_trade --set trading_pair=BTC-USDT
hbot start conf_paper_bot.yml
hbot status
hbot stop
```

## Rules when helping someone trade

1. **Read before you act.** Read the venue skill, then check balances and the market
   before proposing a config.
2. **Confirm before real funds move.** State the venue, pair, side, size and limits, and
   wait for the user to confirm before starting a bot with a live connector. Paper
   trading and backtests need no confirmation.
3. **Smallest size first** on a venue or strategy the user has not run before.
4. **Never handle secrets.** Do not ask for a private key or API secret in chat, and do
   not print or write one. Keys are added with `hbot connect`. Do not print the contents
   of `conf/conf_client.yml` or anything in `conf/connectors/`.
5. **Report what happened.** After a start, check `hbot status` and say what it shows,
   including errors. Do not claim a bot is running or an order filled without reading it.

## Rules when changing the code

- **Branch from `development`** and open pull requests against it. `CONTRIBUTING.md` has
  the full process.
- **Commit prefixes:** `(feat)`, `(fix)`, `(refactor)`, `(cleanup)`, `(doc)`, written in
  the present tense.
- **Tests:** `make test` runs the suite; tests live in `test/hummingbot/` and mirror the
  source tree. A pull request needs 80% coverage of the lines it changes
  (`make development-diff-cover`).
- **Style:** Python 3.12 or 3.13, 120-character lines. Pre-commit runs flake8, isort and
  autopep8; `make install` sets the hooks up.
- **Cython:** some core files are `.pyx`. After changing one, rebuild with
  `uv run python setup.py build_ext --inplace`.
- **Fail clearly.** Raise an error that says what is wrong. Do not add silent fallbacks,
  hard-coded default values for market data, or mock data in place of a failed call.
- **Adding a connector:** follow an existing connector of the same kind in
  `hummingbot/connector/exchange/` or `derivative/`, and add its tests under
  `test/hummingbot/connector/`.
- **Adding a controller:** one file under `controllers/<type>/` with a config class
  whose `controller_name` matches the file name. A controller that only makes sense for
  one venue belongs in that venue's skill, under `skills/<name>/references/controllers/`.
