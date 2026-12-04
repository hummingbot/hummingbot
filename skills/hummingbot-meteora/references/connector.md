# The Meteora connectors

Source: `hummingbot/connector/gateway/solana/connectors/meteora_clmm` (DLMM) and
`meteora_amm` (DAMM v2), at the commit in `coverage.yaml`. Transactions are built in
process; there is no Gateway server.

## How a strategy reaches Meteora

```
controller / executor
        │  connector = market_data_provider.connectors["solana-mainnet-beta"]
        ▼
Gateway connector class (hummingbot/connector/gateway/gateway.py)
        │  add_liquidity / remove_liquidity / buy / sell / get_pool_info_by_address
        ▼
Solana transaction module (hummingbot/connector/gateway/solana)
        │  intent -> quote -> build -> simulate -> sign -> submit -> confirm
        ▼
meteora_clmm adapter (DLMM)   or   meteora_amm adapter (DAMM v2)
```

Three levels to work at, highest first:

| Level | Use when | Entry point |
|---|---|---|
| Controller | A reference strategy fits | The skill's samples in `references/controllers/` |
| Executor | One position with auto-close limits | `LPExecutorConfig` in `hummingbot/strategy_v2/executors/lp_executor/data_types.py` |
| Connector | Writing a new controller | `controllers/generic/examples/gateway_lp_example.py` |

## Connector calls

```python
from hummingbot.strategy_v2.executors.gateway_utils import parse_provider

connector = self.market_data_provider.connectors["solana-mainnet-beta"]
dex_name, trading_type = parse_provider("meteora_clmm")      # ("meteora", "clmm")

pool = await connector.get_pool_info_by_address(pool_address, dex_name, trading_type)
# DLMM: pool.price, pool.bin_step, pool.active_bin_id, pool.fee_pct, token amounts

order_id = connector.add_liquidity(
    trading_pair="SOL-USDC",
    price=float(pool.price),
    dex_name=dex_name,
    trading_type=trading_type,
    lower_price=..., upper_price=...,          # or lower_width_pct / upper_width_pct
    base_token_amount=..., quote_token_amount=...,
    pool_address=pool_address,
    slippage_pct=1.0,
    extra_params={"strategyType": 0},          # DLMM shape: 0 Spot, 1 Curve, 2 BidAsk
)

order_id = connector.remove_liquidity(
    trading_pair="SOL-USDC", dex_name=dex_name, trading_type=trading_type,
    position_address=position_address,         # percentage=100.0 closes the position
)
```

Results arrive as events, matched on `order_id`:
`RangePositionLiquidityAdded` (carries `position_address`, amounts, `position_rent`),
`RangePositionLiquidityRemoved` (amounts, `base_fee`, `quote_fee`,
`position_rent_refunded`), `RangePositionUpdateFailure`.

`connector.lp_position(address)` returns the cached position; the first read must be
`await connector.get_position_info_fresh(pair, dex_name, trading_type, address)`, which
also makes the connector follow it.

## Hard limits (DLMM)

| Action | Limit | Where |
|---|---|---|
| Open | 70 bins, one position, one transaction | `MAX_OPEN_BINS` |
| Add | 105 bins per transaction, cut at bin arrays | `ADD_BINS_PER_TRANSACTION` |
| Remove | 140 bins per transaction | `REMOVE_BINS_PER_TRANSACTION` |
| Close | 140 bins per transaction; a multi-transaction close ends with its own closing transaction | `CLOSE_BINS_PER_TRANSACTION` |
| Collect | 350 bins per transaction | `CLAIM_BINS_PER_TRANSACTION` |
| Slippage | above 0, at most 50%, whole basis points | `MAX_SLIPPAGE_PCT` |

The 70-bin open is the limit that shapes strategy. The widest range depends on the
pool's bin step: `width ≈ (1 + bin_step/10000)^69 − 1`.

| Bin step | Widest open (upper above lower) | About ± around price |
|---|---|---|
| 1 | 0.69% | ±0.34% |
| 4 | 2.8% | ±1.4% |
| 10 | 7.1% | ±3.4% |
| 20 | 14.8% | ±6.8% |
| 50 | 41.1% | ±16.9% |
| 100 | 98.7% | ±32.8% |

(From `widest_open()` in the adapter. The ± figure is smaller than half the span because
the lower edge floors to its bin and the upper edge ceils.)

`scripts/pool.py` prints the exact figures for a pool. A position opened elsewhere (the
Meteora app allows up to 1,400 bins) can still be added to, collected from, removed and
closed here; it is only the open that is capped.

## One-sided ranges

A range above the price holds only base; a range below it holds only quote. The adapter
refuses the wrong token (`check_sides`), with a message that says which one to send.

The module also accepts a one-sided open with its inner edge left out: a quote-only
range then tops out at the active bin, and a base-only range starts one bin above it.
This is the cleanest way to place a range order exactly at the market.

## Fees charged

- Pool fee: base fee plus a variable fee that rises with volatility. `pool.py` prints the
  rate in force now.
- Network: priority fee and, on open, position rent (about 0.06 SOL for DLMM, refunded
  when the position closes).
- Platform fee: the pipeline can append a transfer on a swap's input and on each token
  deposited by an open or add. Check the client config before quoting costs to a user.

## Versions

The DLMM adapter is a port of `@meteora-ag/dlmm` 1.7.5 into Rust (`condor_tx_py`).
Meteora's skill documents 1.9.14. The instructions used here (`swap2`,
`RebalanceLiquidity`, `RemoveLiquidityByRange2`, `ClaimFee2`) are current, but anything
added after 1.7.5 is absent: limit orders, `rebalancePosition`, extended positions.
DLMM Pro is a separate connector, `meteora_pro_clmm`: see `references/dlmm-pro.md`.
When a user quotes Meteora's docs for a method, check `coverage.yaml` before assuming
the connector has it.
