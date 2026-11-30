"""Fetch the DBC pools (and their configs) the swap golden vectors run on.

Run once, by hand, from the worktree root:

    PYTHONPATH=. uv run python native/venues/meteora_amm/tests/fixtures/dbc_swap/fetch_accounts.py

It reads through ``CONDOR_SOLANA_RPC_URL`` (this checkout's ``.env``) and
writes ``accounts.json``: per case, the pool and config addresses and their
account data (base64). Then ``node record.mjs`` computes the SDK's answers.
The pools were picked (2026-09-30) to cover every fee setting a DBC config
can have: fee scheduler linear and exponential, rate limiter, dynamic fee
on and off, fees collected in the quote or the output token, the first-swap
minimum fee, SOL and USDC quotes.
"""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path

import utils.config  # noqa: E402,F401  (loads this checkout's .env, INV-339)
from condor.tx.rpc import Rpc  # noqa: E402
from solders.pubkey import Pubkey  # noqa: E402

OUT = Path(__file__).parent / "accounts.json"

POOLS = {
    "hzat_live_curve": "C8pwaaUNcBZWbJrercqFRmZvQMhZZ9gAN2UFpzUsMUfq",
    "linear_sol_a": "4FWq49W3fdxCBuRNsm98odAhfJtXEM6aXwd5mFCygvek",
    "linear_sol_b": "C4JGiqpJvEJzvH84bDzPffTA38uytX18GYsL3i3k8fZ3",
    "linear_usdc": "ASunJEPFCcycWavmUvs7n9caSLUoxtUU8QHHJEyrsfXe",
    "linear_outputfee": "4rWYFydTjVVaqJGmUhr8ut4uFFEoXWqMnPhQWGGBbzUj",
    "exp_dyn_sol_a": "2YwW5JSUaGnQyP5sPWud1rFH5inRQZaZjwRQ35BLHfQb",
    "exp_dyn_sol_b": "CUKCeUhmDjxEpfHgHPGPWGgsQeiNiD7mU1ZL9SPZH9vh",
    "exp_dyn_usdc": "FkpzKWoECy2Ljvqcp4BwgKnLdEF2uH85tdHcMZkYxZiB",
    "linear_dyn_sol_a": "AyAWXH9YRLMz66VG3Mgs7D5nJkkb289xBj8ZThxztxkJ",
    "linear_dyn_sol_b": "9RRLSEoNdBQ35a2ZpGP6MgBppXbeQAS5oBXJoak7KWoq",
    "linear_dyn_usdc": "GcG8YYgZbNH3GMqLSqaAEbqTtXBLJ9M3DRx3ZRjeyGy7",
    "linear_firstswap": "2gtKABXixNqVjeHW7fhRBZTJLn7BkVF8SQkSBvF2v9eJ",
    "ratelimiter_firstswap": "6JGizCprZP7mps7AsF7TCz26bZVwQx9oa8UCk7BWUfkQ",
    "ratelimiter_dyn_a": "24MiTCwzkJDiVRbCqg6r6yyBavmhRbDahQVuK5YqTbqP",
    "ratelimiter_dyn_b": "EGADs5ixPvhoSuqdfpCNR2hqHffjREdx5zL913aivtp1",
    "ratelimiter_dyn_c": "2A8ZxiH92jtCLoL1Jmq7JdtVfgxkvSknKEwrhXsWnhag",
    "ratelimiter": "FQqb7XNwhiEU2L9PRA7x63V3DjVYW2WzizC5vZPo8c5N",
    "exp_dyn_outputfee": "G4cS1FUVaZXfT4v4KEkAsb8z4KR7q78uyypyJrxxvUH9",
    "exp_a": "npgBKUB8orU9seHQ87JsB8ESz1oiNWN1ZQQgUt8ry9e",
    "exp_b": "Bd2qkx2Z6B3Kh2QB7bNq3KgcCQYx1dhEiareCZWmHgyV",
}

#: A virtual pool's config address: after the discriminator and the
#: volatility tracker.
CONFIG_OFFSET = 8 + 64


async def account(rpc: Rpc, address: str) -> bytes:
    info = await rpc.call("getAccountInfo", [address, {"encoding": "base64"}])
    if info["value"] is None:
        raise SystemExit(f"{address} does not exist")
    return base64.b64decode(info["value"]["data"][0])


async def main() -> None:
    rpc = Rpc.from_env()
    out = {}
    for label, pool in POOLS.items():
        pool_data = await account(rpc, pool)
        config = str(Pubkey(pool_data[CONFIG_OFFSET:CONFIG_OFFSET + 32]))
        config_data = await account(rpc, config)
        out[label] = {
            "pool": pool,
            "config": config,
            "pool_data": base64.b64encode(pool_data).decode(),
            "config_data": base64.b64encode(config_data).decode(),
        }
        print(label, pool, config)
    OUT.write_text(json.dumps(out, indent=1) + "\n")


asyncio.run(main())
