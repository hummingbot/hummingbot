"""List a wallet's Meteora positions from the chain: DLMM, DLMM Pro (positions and
limit orders) and DAMM v2.

    SOLANA_RPC_URL=... python positions.py <WALLET_ADDRESS>

Reads only. Amounts are in token units; fees are unclaimed.
"""

import argparse
import asyncio
import json

import _common


async def read(wallet: str) -> dict:
    from hummingbot.connector.gateway.solana.connectors.meteora_amm import meteora_amm_adapter as damm
    from hummingbot.connector.gateway.solana.connectors.meteora_clmm import meteora_clmm_pools as dlmm
    from hummingbot.connector.gateway.solana.connectors.meteora_pro_clmm import meteora_pro_clmm_pools as pro

    rpc = _common.rpc()
    try:
        dlmm_rows = await dlmm.positions_owned(rpc, wallet)
        for row in dlmm_rows:
            row["inRange"] = row["lowerPrice"] <= row["price"] <= row["upperPrice"]
        damm_rows = [
            {"address": position.address, "poolAddress": position.pool.address, **damm.position_view(position)}
            for position in await damm.positions_of(rpc, wallet)
        ]
        pro_rows = await pro.positions_owned(rpc, wallet)
        for row in pro_rows:
            row["inRange"] = any(r["lowerTick"] <= row["activeTick"] < r["upperTick"] for r in row["ranges"])
        return {
            "wallet": wallet,
            "meteora_clmm": dlmm_rows,
            "meteora_pro_clmm": pro_rows,
            "meteora_pro_limit_orders": await pro.orders_owned(rpc, wallet),
            "meteora_amm": damm_rows,
        }
    finally:
        await rpc.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("wallet")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(read(args.wallet)), indent=2, default=str))


if __name__ == "__main__":
    main()
