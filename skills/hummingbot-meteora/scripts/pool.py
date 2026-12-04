"""Read one Meteora pool from the chain, through the connector's own readers.

    SOLANA_RPC_URL=... python pool.py <POOL_ADDRESS>
    SOLANA_RPC_URL=... python pool.py <POOL_ADDRESS> --lower 68 --upper 72

Works for DLMM, DLMM Pro and DAMM v2 pools: the program that owns the account decides.
With --lower and --upper (DLMM), reports how many bins the range spans and
whether the connector can open it.
"""

import argparse
import asyncio
import json
from decimal import Decimal

import _common


async def read(address: str, lower: Decimal | None, upper: Decimal | None) -> dict:
    from hummingbot.connector.gateway.solana import accounts
    from hummingbot.connector.gateway.solana.connectors import POOLS
    from hummingbot.connector.gateway.solana.connectors.meteora_clmm import meteora_clmm_adapter as dlmm

    meteora = {POOLS[name].PROGRAM: name for name in ("meteora_clmm", "meteora_pro_clmm", "meteora_amm")}
    rpc = _common.rpc()
    try:
        _, found = await accounts.read(rpc, [address])
        account = found[address]
        if account is None:
            raise SystemExit(f"{address} does not exist on Solana mainnet-beta")
        if account.owner not in meteora:
            raise SystemExit(
                f"{address} is owned by {account.owner}: not a Meteora DLMM, DLMM Pro or DAMM v2 pool, "
                "so no Hummingbot Meteora connector trades it"
            )
        connector = meteora[account.owner]
        info = {"connector": connector, **await POOLS[connector].pool_info(rpc, address)}
        if connector == "meteora_pro_clmm":
            if lower is not None or upper is not None:
                raise SystemExit("--lower and --upper apply to DLMM pools; a DLMM Pro range is in ticks (0.01% each)")
            info["tickSpacing"] = info["binStep"]
            info["note"] = "DLMM Pro: binStep is the tick spacing and activeBinId the current tick"
            return info
        if connector != "meteora_clmm":
            if lower is not None or upper is not None:
                raise SystemExit("--lower and --upper apply to DLMM pools; a DAMM v2 position spans the whole pool")
            return info
        step = info["binStep"]
        span, around = dlmm.widest_open(step)
        info["maxOpenBins"] = dlmm.MAX_OPEN_BINS
        info["widestOpenSpanPct"] = round(span, 4)
        info["widestOpenAroundPricePct"] = round(around, 4)
        if (lower is None) != (upper is None):
            raise SystemExit("give both --lower and --upper")
        if lower is not None:
            mints = await accounts.mints(rpc, [info["baseTokenAddress"], info["quoteTokenAddress"]])
            dx = mints[info["baseTokenAddress"]].decimals
            dy = mints[info["quoteTokenAddress"]].decimals
            low = dlmm.bin_id_from_price(lower, dx, dy, step, True)
            high = dlmm.bin_id_from_price(upper, dx, dy, step, False)
            bins = high - low + 1
            info["range"] = {
                "lowerPrice": float(lower),
                "upperPrice": float(upper),
                "lowerBinId": low,
                "upperBinId": high,
                "bins": bins,
                "fitsOneOpen": bins <= dlmm.MAX_OPEN_BINS,
            }
        return info
    finally:
        await rpc.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pool")
    parser.add_argument("--lower", type=Decimal)
    parser.add_argument("--upper", type=Decimal)
    args = parser.parse_args()
    print(json.dumps(asyncio.run(read(args.pool, args.lower, args.upper)), indent=2))


if __name__ == "__main__":
    main()
