"""Check a Meteora controller config before running it.

    SOLANA_RPC_URL=... python check_config.py <config>.yml

Covers the skill's sample controllers (read from the skill's ``references/controllers``,
so they need not be installed) and the core LP Rebalancer. It loads the file with the
controller's own config class, reads the DLMM pool from the chain, and prints every
range the controller can open at the current price, in prices and in bins. It fails
when a range is wider than the connector can open. The DAMM v2 scanner has no range:
its config is only loaded and validated.
"""

import argparse
import asyncio
import importlib
import importlib.util
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import _common
import yaml

SAMPLES = Path(__file__).resolve().parents[1] / "references" / "controllers"


def _load(module_name: str, path: Path):
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_controller(name: str):
    """The sample controller's module, loaded from the skill. A DLMM Pro
    sample imports its base as installed; the skill's copy stands in for it."""
    if name.startswith("meteora_pro_"):
        _load("controllers.generic.meteora_pro_base", SAMPLES / "meteora_pro_base.py")
    path = SAMPLES / f"{name}.py"
    if not path.exists():
        names = ", ".join(sorted(p.stem for p in SAMPLES.glob("*.py")))
        raise SystemExit(f"controller_name {name!r} is not one of the skill's sample controllers: {names}")
    return _load(f"hummingbot_meteora_skill.{name}", path)


def core_rebalancer_ranges(module, config, price: Decimal, active: int, bin_price) -> list[tuple]:
    """The core LP Rebalancer: each side's range at ``price``, from the controller's own
    bounds code, as (label, lower price, upper price, None): its bins follow from the prices."""
    from hummingbot.core.data_type.common import TradeType

    controller = SimpleNamespace(config=config)
    ranges = []
    for side in (TradeType.RANGE, TradeType.BUY, TradeType.SELL):
        lower, upper = module.LPRebalancer._calculate_price_bounds(controller, side, price)
        label = f"{side.name} (opens first)" if side == config.side else side.name
        ranges.append((label, lower, upper, None))
    return ranges


def meteora_reshaper_ranges(module, config, price: Decimal, active: int, bin_price) -> list[tuple]:
    """The Meteora Reshaper: its first range and the two it opens after a rebalance, as
    (label, lower price, upper price, bins). It opens by bin, so the bin count is exact."""
    first = module.first_range(active, config.range_bins, config.base_amount, config.quote_amount, config.spread_bins)
    return [
        (label, bin_price(lower), bin_price(upper), upper - lower + 1)
        for label, (lower, upper) in (
            ("first position", first),
            ("after a fall", module.range_above(active, config.bins_if_down, config.spread_bins)),
            ("after a rise", module.range_below(active, config.bins_if_up, config.spread_bins)),
        )
    ]


# controller_name -> (config class, where the controller is, how its ranges are worked out).
# A controller with no range to check has None there: its config is only loaded and validated.
CONTROLLERS = {
    "meteora_reshaper": ("MeteoraReshaperConfig", "skill", meteora_reshaper_ranges),
    "meteora_pro_ladder": ("MeteoraProLadderConfig", "skill", "pro"),
    "meteora_pro_wings": ("MeteoraProWingsConfig", "skill", "pro"),
    "meteora_pro_reshaper": ("MeteoraProReshaperConfig", "skill", "pro"),
    "meteora_pro_xemm": ("MeteoraProXemmConfig", "skill", "pro"),
    "meteora_pro_launch": ("MeteoraProLaunchConfig", "skill", "pro"),
    "meteora_pro_keeper": ("MeteoraProKeeperConfig", "skill", "pro"),
    "meteora_pro_volatility": ("MeteoraProVolatilityConfig", "skill", "pro"),
    "meteora_damm_trending": ("MeteoraDammTrendingConfig", "skill", None),
    "lp_rebalancer": ("LPRebalancerConfig", "controllers.generic.lp_rebalancer.lp_rebalancer", core_rebalancer_ranges),
}


async def check(path: Path) -> list[str]:
    from hummingbot.connector.gateway.solana import accounts
    from hummingbot.connector.gateway.solana.connectors.meteora_clmm import (
        meteora_clmm_adapter as dlmm,
        meteora_clmm_pools as pools,
    )

    raw = yaml.safe_load(path.read_text())
    name = raw.get("controller_name")
    if name not in CONTROLLERS:
        raise SystemExit(f"controller_name is {name!r}: this check covers {', '.join(sorted(CONTROLLERS))}")
    config_class, source, ranges_of = CONTROLLERS[name]
    module = load_controller(name) if source == "skill" else importlib.import_module(source)
    config = getattr(module, config_class)(**raw)
    if ranges_of is None:
        print(f"controller  {name}\nconfig loads and passes the controller's validation; it has no range to check")
        return []
    if ranges_of == "pro":
        return await check_pro(name, module, config)
    if getattr(config, "lp_provider", "meteora_clmm") != "meteora_clmm":
        raise SystemExit(f"lp_provider is {config.lp_provider!r}: this check is for meteora_clmm")

    rpc = _common.rpc()
    try:
        info = await pools.pool_info(rpc, config.pool_address)
        mints = await accounts.mints(rpc, [info["baseTokenAddress"], info["quoteTokenAddress"]])
    finally:
        await rpc.close()
    dx = mints[info["baseTokenAddress"]].decimals
    dy = mints[info["quoteTokenAddress"]].decimals
    step, price = info["binStep"], Decimal(str(info["price"]))
    span, around = dlmm.widest_open(step)

    print(f"controller  {name}")
    print(f"pool        {config.pool_address}")
    print(f"base mint   {info['baseTokenAddress']}")
    print(f"quote mint  {info['quoteTokenAddress']}")
    print(f"price       {price}   bin step {step}   fee {info['feePct']:.4f}%")
    print(f"widest open {span:.3g}% span, about ±{around:.3g}% around the price ({dlmm.MAX_OPEN_BINS} bins)")
    print(f"pair        {config.trading_pair}: confirm base and quote are the mints above\n")

    problems: list[str] = []

    def bin_price(bin_id: int) -> Decimal:
        return dlmm.bin_price(bin_id, step, dx, dy)

    ranges = ranges_of(module, config, price, info["activeBinId"], bin_price)
    for label, lower, upper, bins in ranges:
        if lower <= 0 or lower >= upper:
            problems.append(f"{label}: invalid bounds [{lower}, {upper}]")
            continue
        if bins is None:
            low = dlmm.bin_id_from_price(lower, dx, dy, step, True)
            high = dlmm.bin_id_from_price(upper, dx, dy, step, False)
            bins = high - low + 1
        fits = bins <= dlmm.MAX_OPEN_BINS
        width = (upper / lower - 1) * 100
        print(f"{label:<22} [{lower:.6g}, {upper:.6g}]  {width:.3g}% wide  {bins} bins  {'ok' if fits else 'TOO WIDE'}")
        if not fits:
            problems.append(f"{label}: {bins} bins; this pool opens at most {dlmm.MAX_OPEN_BINS} ({span:.3g}% span)")
    return problems


async def check_pro(name: str, module, config) -> list[str]:
    """A DLMM Pro sample: the pool, and the ticks the controller would use at
    the current price. Order ladders rest at most 25 ticks a side; a position
    holds at most 45 ranges."""
    from hummingbot.connector.gateway.solana.connectors.meteora_pro_clmm import meteora_pro_clmm_pools as pools

    base = sys.modules["controllers.generic.meteora_pro_base"]
    rpc = _common.rpc()
    try:
        info = await pools.pool_info(rpc, config.pool_address)
    finally:
        await rpc.close()
    tick, s, price = info["activeBinId"], info["binStep"], Decimal(str(info["price"]))

    def at(t: int) -> str:
        return f"{t} ({price * Decimal('1.0001') ** (t - tick):.6g})"

    print(f"controller  {name}")
    print(f"pool        {config.pool_address} (DLMM Pro)")
    print(f"base mint   {info['baseTokenAddress']}")
    print(f"quote mint  {info['quoteTokenAddress']}")
    print(f"price       {price}   tick {tick}   tick spacing {s}   fee {info['feePct']:.4f}%")
    if info["dynamicFee"] and info["maxVolatilityAccumulator"]:
        print(f"volatility  {info['volatilityAccumulator'] / info['maxVolatilityAccumulator']:.1%} of its maximum")
    print(f"pair        {config.trading_pair}: confirm base and quote are the mints above\n")

    problems: list[str] = []
    pct, align, ladder = base.ticks_for_pct, base.align, base.ladder
    if name in ("meteora_pro_ladder", "meteora_pro_xemm"):
        gap = config.first_level_pct if name == "meteora_pro_ladder" else config.spread_pct
        step = max(s, align(pct(config.level_step_pct), s, True))
        asks = ladder(align(tick + max(pct(gap), 1), s, True), step, config.levels, True)
        bids = ladder(align(tick - pct(gap), s, False), step, config.levels, False)
        print(f"asks        {len(asks)} ticks {at(asks[0])} to {at(asks[-1])}")
        print(f"bids        {len(bids)} ticks {at(bids[0])} to {at(bids[-1])}")
        if name == "meteora_pro_xemm":
            print("            (around the pool's price here; live, around the hedge venue's mid)")
    elif name in ("meteora_pro_wings", "meteora_pro_launch", "meteora_pro_volatility"):
        width = {"meteora_pro_wings": "core_width_pct", "meteora_pro_launch": "width_pct",
                 "meteora_pro_volatility": "core_width_pct"}[name]
        half = pct(getattr(config, width))
        lower, upper = align(tick - half, s, False), align(tick + half, s, True)
        print(f"range       [{at(lower)}, {at(upper)})")
        if name == "meteora_pro_wings":
            step = max(s, align(pct(config.wing_step_pct), s, True))
            asks = ladder(align(upper + pct(config.wing_gap_pct), s, True), step, config.wing_levels, True)
            bids = ladder(align(lower - pct(config.wing_gap_pct), s, False), step, config.wing_levels, False)
            print(f"ask wing    {at(asks[0])} to {at(asks[-1])}")
            print(f"bid wing    {at(bids[0])} to {at(bids[-1])}")
        if name == "meteora_pro_volatility":
            half = pct(config.burst_width_pct)
            print(f"burst       [{at(align(tick - half, s, False))}, {at(align(tick + half, s, True))})")
            if not info["dynamicFee"]:
                problems.append("this pool has no volatility surcharge: the controller refuses it")
        if name == "meteora_pro_launch":
            print(f"enter at    fee >= {config.enter_fee_pct}% (now {info['feePct']:.4f}%), exit below {config.exit_fee_pct}%")
    elif name == "meteora_pro_reshaper":
        ranges = module.plan(tick, s, config.slices, pct(config.slice_width_pct), config.shape,
                             config.base_amount, config.quote_amount)
        for r in ranges:
            print(f"slice       [{at(r['lowerTick'])}, {at(r['upperTick'])})  "
                  f"{r['baseTokenAmount']:.6g} base  {r['quoteTokenAmount']:.6g} quote")
        if 2 * len(ranges) > base.MAX_RANGES:
            problems.append(f"{len(ranges)} slices: a reshape briefly holds twice that, over {base.MAX_RANGES} ranges")
    elif name == "meteora_pro_keeper":
        print(f"position    {config.position_address}, owner {config.owner_address}")
        print("            run with the delegate's wallet; check its permissions with scripts/positions.py")
    return problems


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    problems = asyncio.run(check(args.config))
    if problems:
        print("\nFAILED")
        for problem in problems:
            print(f"  - {problem}")
        sys.exit(1)
    print("\nOK")


if __name__ == "__main__":
    main()
