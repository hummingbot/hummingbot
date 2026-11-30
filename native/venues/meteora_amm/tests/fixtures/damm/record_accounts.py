"""Record the DAMM v2 accounts the golden vectors are computed on.

Run once, by hand, from the worktree root:

    uv run python native/venues/meteora_amm/tests/fixtures/damm/record_accounts.py

It reads mainnet through CONDOR_SOLANA_RPC_URL (from this checkout's .env; the
URL is never written anywhere) and writes accounts.json: each pool's and a
few of its positions' account data (hex), and the clock they were read at.
Then run golden.js (Node, @meteora-ag/cp-amm-sdk@1.5.0) to write golden.json.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[6]
sys.path.insert(0, str(ROOT))

import utils.config  # noqa: E402,F401  (loads this checkout's .env, INV-339)
from condor.tx import rpc as rpc_module  # noqa: E402
from condor.tx.rpc import Rpc  # noqa: E402

rpc_module.TIMEOUT_S = 90.0

PROGRAM = "cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG"
POSITION_SIZE = 408
POSITIONS_PER_POOL = 3

#: Each pool, and what it covers.
POOLS = {
    "8Pm2kZpnxD3hoMmt4bjStX2Pw2Z9abpbHzZxMPqxPmie": "SOL-USDC, both-token fees, static base fee, fee version 0",
    "GePsyoVrMcG7wWJ4aMo62vGZkr58FE6bea4g7nAXSSqk": "2Z-USDC, dynamic fee, fee version 0",
    "C7r9jXWiVYmBYR2Jj5YSLiEitUGJPjQXWeg7HPU8NwUk": "HOOKED-SOL, fees in token B only",
    "GiUUW16Z9z9Xv4CbTwpn3XiSLYhqLsgkzGpiJ82gkLm9": "BOTIFY-SOL, token B only with dynamic fee",
    "59cbVFRS9GSYeMPVrNQtDyzGnaN8o3fyWZcPJxFuNZjD": "exponential time scheduler",
    "A5GaMKj9qwKZevC76D1ZNUVKH8ayqArozAFBCN3GDgQT": "exponential time scheduler with dynamic fee",
    "3ioDsTFU18uxoGgMMjud6TztkVw72uQapDdBJES42PPK": "linear market-cap scheduler",
    "KKyUyWncRfakBZh2M318BFfdR6332WWu1NePd9amQtj": "market-cap scheduler with dynamic fee",
    "DxSBgaYreFNFxGu9TEC17n4Usq5jjy4Zf9djT7RBLrGf": "compounding liquidity",
    "AXTEGNWTaPwBhETisnBgRaD7eF13gKo6ufRNk4cySNKU": "compounding liquidity with dynamic fee",
    "3r8kcD2jm8fShv12bsnQ8CYiytUUusmCaZJHWhhJxyMA": "compounding, Token-2022 token A",
    "F3YR4dPfjm89RFfDE2o75xCmh4iXVzJ4FFSBcuwDARES": "Token-2022 token A",
    "2Vq7DVr9bs4dbsMPabo3874f8jjm3N7ZNvKtsKUrX4oP": "Token-2022 both sides, token B only fees",
    "NsoQMPMyzegUxy5HVYYjKmGUS7hutRXC1tdopQ1UR7E": "slot-activated pool",
    "3BFdcXtFW9TdzCaYzj3Wjv42sqUHH2LETXsNhq1eyhfx": "rate limiter with dynamic fee",
    "52UyjHvjeaZHEaDEGmKJxGGdQm5kGnkX1qJbBfEzCqwp": "rate limiter",
}


async def main() -> None:
    rpc = Rpc.from_env()
    slot = await rpc.call("getSlot", [{"commitment": "confirmed"}])
    timestamp = await rpc.call("getBlockTime", [slot])
    addrs = list(POOLS)
    res = await rpc.call("getMultipleAccounts", [addrs, {"encoding": "base64"}])
    pools = {}
    for addr, value in zip(addrs, res["value"]):
        if value is None or value["owner"] != PROGRAM:
            raise SystemExit(f"{addr} is not a DAMM v2 pool")
        pools[addr] = base64.b64decode(value["data"][0]).hex()
    positions = {}
    for addr in addrs:
        try:
            found = await rpc.call(
                "getProgramAccounts",
                [
                    PROGRAM,
                    {
                        "encoding": "base64",
                        "filters": [
                            {"dataSize": POSITION_SIZE},
                            {"memcmp": {"offset": 8, "bytes": addr}},
                        ],
                    },
                ],
            )
        except Exception as e:  # a pool with too many positions times out the scan
            print(f"no positions for {addr}: {e}")
            continue
        # The positions with the most liquidity, and fee checkpoints behind the pool's.
        rows = []
        for f in found:
            data = base64.b64decode(f["account"]["data"][0])
            liquidity = sum(
                int.from_bytes(data[o:o + 16], "little") for o in (152, 168, 184)
            )
            rows.append((liquidity, f["pubkey"], data))
        rows.sort(reverse=True)
        for _, key, data in rows[:POSITIONS_PER_POOL]:
            positions[key] = data.hex()
    out = {
        "note": "DAMM v2 accounts read from mainnet for the golden vectors; see record_accounts.py",
        "slot": slot,
        "timestamp": timestamp,
        "pools": {a: {"covers": POOLS[a], "data": pools[a]} for a in addrs},
        "positions": positions,
    }
    (Path(__file__).parent / "accounts.json").write_text(
        json.dumps(out, indent=1) + "\n"
    )
    print(f"{len(pools)} pools, {len(positions)} positions at slot {slot}")


asyncio.run(main())
