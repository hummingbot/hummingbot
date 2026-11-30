# Reference strategies

Each guide says who the strategy is for, which sample controller runs it, how to size
it, what to watch and when to stop. Controllers are in `../references/controllers/`;
configs are in `configs/` and each one passes `scripts/check_config.py`.

| Strategy | Guide | Controller | Config |
|---|---|---|---|
| Range that follows the price | `dlmm-rebalancer.md` | `meteora_lp_rebalancer` | `dlmm_rebalancer.yml` |
| Scale in or out across a band (BidAsk shape) | `dlmm-bid-ask.md` | `meteora_lp_rebalancer` | `dlmm_bid_ask.yml` |
| Hedged liquidity (LP plus a perp short or spot sale) | `dlmm-hedged.md` | `meteora_lp_hedge` beside a liquidity controller | `dlmm_hedge.yml` |
| New and trending DAMM v2 pools | `damm-v2-trending.md` | `meteora_damm_trending` | `damm_trending.yml`, `damm_new_pools.yml` |
| Resting range order (limit-style buy or sell) | `dlmm-range-order.md` | `meteora_fixed_range` | `dlmm_range_order.yml` |
| Static two-sided range | `dlmm-static-range.md` | `meteora_fixed_range` | `dlmm_static_range.yml` |

The example pool is SOL-USDC with bin step 10
(`BGm1tav58oGcsQJehL9WXBFXF7D27vZsKefj4xJKD5Y`). Pools, prices and amounts in the
configs are placeholders from the day they were written: replace them and run the check
again. None of these strategies has been run with funds as part of this skill; see the
"Tested" column in `../references/controllers/README.md`.

## Choosing

```
Does the user want to keep price exposure to the token?
├─ No, they want fees without the price risk      → dlmm-hedged
└─ Yes
   ├─ Earn fees on a major pair, hands off         → dlmm-rebalancer
   ├─ Earn fees, never move the range              → dlmm-static-range
   ├─ Chase yield in new or trending tokens        → damm-v2-trending
   └─ End up in one token
      ├─ at roughly one price                      → dlmm-range-order
      └─ scaling across a band                     → dlmm-bid-ask
```

## Running one

1. Install the controller: `scripts/install_controller.py <controller_name>`.
2. Copy the config to `conf/controllers/<name>.yml` and edit it.
3. `scripts/check_config.py conf/controllers/<name>.yml` must print `OK`.
4. Create `conf/scripts/<name>.yml`:

   ```yaml
   script_file_name: v2_with_controllers.py
   controllers_config:
   - <name>.yml
   ```
5. In Hummingbot: `start --v2 <name>.yml`.
