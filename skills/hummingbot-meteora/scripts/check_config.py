"""Check a config for one of the skill's sample controllers against its Meteora DLMM pool.

    SOLANA_RPC_URL=... python check_config.py <config>.yml

Loads the file with the config class of the controller it names (read from the skill's
``references/controllers``, so the controller need not be installed), reads the pool
from the chain, and works out every range the controller can open at the current price.
Fails when a range is wider than the connector can open or sits on the wrong side of
the price. A controller with no range of its own (the hedge, the DAMM v2 scanner) only
has its config loaded and validated.
"""

import argparse
import asyncio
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


def rebalancer_ranges(module, config, price: Decimal) -> list[tuple[str, Decimal, Decimal]]:
    """Each side's range at ``price``, from the controller's own bounds code."""
    from hummingbot.core.data_type.common import TradeType

    controller = SimpleNamespace(config=config)
    ranges = []
    for side in (TradeType.RANGE, TradeType.BUY, TradeType.SELL):
        lower, upper = module.LPRebalancer._calculate_price_bounds(controller, side, price)
        label = f"{side.name} (opens first)" if side == config.side else side.name
        ranges.append((label, lower, upper))
    return ranges


def fixed_ranges(module, config, price: Decimal) -> list[tuple[str, Decimal, Decimal]]:
    """The one range, refused as the controller refuses it when the price has crossed it."""
    module.MeteoraFixedRange.check_side(SimpleNamespace(config=config), price)
    return [(config.side.name, config.lower_price, config.upper_price)]


CONTROLLERS = {
    "meteora_lp_rebalancer": ("LPRebalancerConfig", rebalancer_ranges),
    "meteora_fixed_range": ("MeteoraFixedRangeConfig", fixed_ranges),
    # No range of their own: the config is loaded and validated, nothing is read on chain.
    "meteora_lp_hedge": ("MeteoraLPHedgeConfig", None),
    "meteora_damm_trending": ("MeteoraDammTrendingConfig", None),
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
    config_class, ranges_of = CONTROLLERS[name]
    module = load_controller(name)
    config = getattr(module, config_class)(**raw)
    if ranges_of is None:
        print(f"controller  {name}\nconfig loads and passes the controller's validation; it has no range to check")
        return []
    if config.lp_provider != "meteora_clmm":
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
    try:
        ranges = ranges_of(module, config, price)
    except ValueError as refusal:
        return [str(refusal)]
    for label, lower, upper in ranges:
        if lower <= 0 or lower >= upper:
            problems.append(f"{label}: invalid bounds [{lower}, {upper}]")
            continue
        low = dlmm.bin_id_from_price(lower, dx, dy, step, True)
        high = dlmm.bin_id_from_price(upper, dx, dy, step, False)
        bins = high - low + 1
        fits = bins <= dlmm.MAX_OPEN_BINS
        print(f"{label:<22} [{lower:.6g}, {upper:.6g}]  {bins} bins  {'ok' if fits else 'TOO WIDE'}")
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
