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


def load_controller(name: str):
    """The sample controller's module, loaded from the skill."""
    path = SAMPLES / f"{name}.py"
    if not path.exists():
        names = ", ".join(sorted(p.stem for p in SAMPLES.glob("*.py")))
        raise SystemExit(f"controller_name {name!r} is not one of the skill's sample controllers: {names}")
    spec = importlib.util.spec_from_file_location(f"hummingbot_meteora_skill.{name}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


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


def meteora_rebalancer_ranges(module, config, price: Decimal, active: int, bin_price) -> list[tuple]:
    """The Meteora Rebalancer: its first range and the two it opens after a rebalance, as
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
    "meteora_rebalancer": ("MeteoraRebalancerConfig", "skill", meteora_rebalancer_ranges),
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
