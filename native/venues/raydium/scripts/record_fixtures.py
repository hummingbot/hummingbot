"""Record the Raydium adapters' test fixtures from mainnet (a dev tool, not
part of the build).

For each case it runs the adapter's quote through an RPC that records every
account it reads, then asks the reference Gateway (gateway-condor-agents,
build-only, ``GATEWAY_URL``) for the same operation as raw instructions. The
fixture holds the accounts at their slot, the epoch, the adapter's quote and
Gateway's answer, so the tests replay both without a network.

    CONDOR_SOLANA_RPC_URL=... GATEWAY_URL=http://localhost:15904 \\
        uv run python native/venues/raydium/scripts/record_fixtures.py [case ...]

The RPC URL is read from the environment and never written anywhere.

The reference side was recorded from the retired Gateway (gateway-condor-agents);
re-recording it needs a gateway-condor-agents checkout.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

import aiohttp
import condor.tx.venues  # noqa: F401  (registers the adapters)
from condor.tx.adapter import REGISTRY, Context
from condor.tx.intents import (
    CHAIN_NETWORK,
    AddAmmLiquidity,
    ClaimCreatorFees,
    CreateToken,
    ExecuteLaunchSwap,
    Liquidity,
    Swap,
    lp_on,
    pct_of_bps,
    sides,
    swap_on,
)
from condor.tx.rpc import Rpc
from condor.tx.tagging import AgentKey

ROOT = Path(__file__).resolve().parents[4]
FIXTURES = ROOT / "tests" / "fixtures" / "raydium"
WALLET = "82SggYRE2Vo4jN4a2pk3aQ4SET4ctafZJGbowmCqyHx5"
KEEPER = "DQcmxgGCEwThGCzV6NmFG2WsbUpch3HLoZAhctcgeRM9"
SOL = "So11111111111111111111111111111111111111112"
AGENT = AgentKey.slug("condor")


class RecordingRpc(Rpc):
    """An Rpc that keeps every account it read, as the node returned it."""

    def __init__(self, url: str):
        super().__init__(url)
        self.accounts: dict[str, Optional[dict]] = {}
        self.simulations: list[dict] = []
        self.slot = 0
        self.epoch = 0

    async def call(self, method: str, params: Optional[list] = None) -> Any:
        result = await super().call(method, params)
        if method == "getMultipleAccounts":
            self.slot = max(self.slot, result["context"]["slot"])
            for key, value in zip(params[0], result["value"]):
                self.accounts[key] = value
        elif method == "getEpochInfo":
            self.epoch = result["epoch"]
        elif method == "simulateTransaction":
            self.simulations.append(result)
        return result


async def gateway(path: str, body: dict) -> dict:
    url = os.environ["GATEWAY_URL"].rstrip("/") + path
    async with aiohttp.ClientSession() as s:
        async with s.post(
            url,
            json={
                "chainNetwork": "solana-mainnet-beta",
                "format": "instructions",
                **body,
            },
        ) as r:
            answer = await r.json(content_type=None)
            if r.status != 200:
                # Kept: where Gateway fails and the adapter does not, the
                # test says so (e.g. a Token-2022 transfer fee it ignores).
                return {"error": answer.get("message", str(answer))}
            kept = {
                k: answer[k]
                for k in ("instructions", "addressLookupTableAddresses")
                if k in answer
            }
            # An ephemeral keypair's public key only: fixtures hold no secrets.
            kept["ephemeralSigners"] = [
                {"pubkey": e["pubkey"]} for e in answer.get("ephemeralSigners", [])
            ]
            return kept


def swap(
    pool: str,
    input_mint: str,
    output_mint: str,
    amount: str,
    exact_out: bool,
    venue: str,
) -> Swap:
    return swap_on(
        venue,
        chainNetwork=CHAIN_NETWORK,
        walletAddress=WALLET,
        fee_payer=WALLET,
        agent=AGENT,
        **sides(input_mint, output_mint, exact_in=not exact_out),
        amount=Decimal(amount),
        slippagePct=pct_of_bps(100),
        poolAddress=pool,
    )


USELESS = (
    "Q2sPHPdUWFMg7M7wwrQKLrn619cAucfRsmhVJffodSp",
    "Dz9mQ9NzkBcCsuGPFJ3r1bS4wgqKMHBPiVuniW8Mbonk",
)
CURVE = (
    "7Pu2ytSzMwg5qhMxXV4qb4ie7gCGhy3kYjbgwFdfmMPB",
    "7ioeSgzfSKHMnpgfPpgRFsekMBGiu9oi6t6GeqYtNbbh",
)

SOL_USDC = "3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
NFLX_SOL = (
    "HgzV2izko9sF5UQaPyvWjThdsXdacCJnGkARVnJJc7RA",
    "NFLX7qV57zuVxCoHy3s1jiGZyALraLNwttbxdvmYJLJ",
)
#: Real positions in SOL-USDC and their owners: a Token-2022 NFT in range,
#: an SPL Token NFT below it.
T22_POSITION = (
    "5muajBS9tPbXBoD2xNpZxx5z9iVqzJAagMf5CkU8n49E",
    "8MmK6ncucAvT7xGCBFGK7HRio6X1Xr7as3oMEfxnX88L",
)
SPL_POSITION = (
    "5hArr9GG65LwbLSadTkV7owzSRgriGn8VPgHyAY4Vgup",
    "GDQC3oqaBs69SdXif3TiRYPnA3WL9FmSPWsASzGGLACs",
)


#: A token on its curve on Raydium's LaunchLab platform, and its creator.
LAUNCH_TOKEN = "9mhhddq4Y48ktjiMfLoMtiTN7PFt9whJePeC6sRvzray"
LAUNCH_CREATOR = "FAPPwfdk64DS8P9snjkFaAuhNCB36xRorUmw369U5Joz"
#: CURVE graduated to CPMM pool CURVE[0], whose creator is its launch's.
CURVE_CREATOR = "5Xa1v62sSUe5nNbKZw97N57fu8HnLYfMxbf4FMmk7kF1"


def lp(owner: str, action: str, **kw) -> Liquidity:
    return lp_on(
        "raydium_clmm",
        action,
        chainNetwork=CHAIN_NETWORK,
        walletAddress=owner,
        fee_payer=owner,
        agent=AGENT,
        **kw,
    )


#: name → (intent, Gateway path, Gateway body)
CASES = {
    "cpmm_swap_exact_in": (
        swap(USELESS[0], SOL, USELESS[1], "0.01", False, "raydium_cpmm"),
        "/trading/amm/build-swap",
        {
            "connector": "raydium",
            "walletAddress": WALLET,
            "poolAddress": USELESS[0],
            "baseToken": SOL,
            "side": "SELL",
            "amount": 0.01,
            "slippagePct": 1,
        },
    ),
    "cpmm_swap_exact_out": (
        swap(USELESS[0], SOL, USELESS[1], "1", True, "raydium_cpmm"),
        "/trading/amm/build-swap",
        {
            "connector": "raydium",
            "walletAddress": WALLET,
            "poolAddress": USELESS[0],
            "baseToken": USELESS[1],
            "side": "BUY",
            "amount": 1,
            "slippagePct": 1,
        },
    ),
    "cpmm_swap_token2022_fee": (
        swap(CURVE[0], SOL, CURVE[1], "0.01", False, "raydium_cpmm"),
        "/trading/amm/build-swap",
        {
            "connector": "raydium",
            "walletAddress": WALLET,
            "poolAddress": CURVE[0],
            "baseToken": SOL,
            "side": "SELL",
            "amount": 0.01,
            "slippagePct": 1,
        },
    ),
    "cpmm_deposit": (
        AddAmmLiquidity(
            chainNetwork=CHAIN_NETWORK,
            connector="raydium",
            walletAddress=WALLET,
            fee_payer=WALLET,
            agent=AGENT,
            poolAddress=USELESS[0],
            baseTokenAmount=Decimal("0.01"),
            quoteTokenAmount=Decimal("1000"),
            slippagePct=pct_of_bps(100),
        ),
        "/trading/amm/build-add",
        {
            "connector": "raydium",
            "walletAddress": WALLET,
            "poolAddress": USELESS[0],
            "baseTokenAmount": 0.01,
            "quoteTokenAmount": 1000,
            "slippagePct": 1,
        },
    ),
    "clmm_swap_exact_in": (
        swap(SOL_USDC, SOL, USDC, "0.01", False, "raydium_clmm"),
        "/trading/clmm/build-swap",
        {
            "connector": "raydium",
            "walletAddress": WALLET,
            "poolAddress": SOL_USDC,
            "baseToken": SOL,
            "side": "SELL",
            "amount": 0.01,
            "slippagePct": 1,
        },
    ),
    "clmm_swap_exact_out": (
        swap(SOL_USDC, SOL, USDC, "1", True, "raydium_clmm"),
        "/trading/clmm/build-swap",
        {
            "connector": "raydium",
            "walletAddress": WALLET,
            "poolAddress": SOL_USDC,
            "baseToken": USDC,
            "side": "BUY",
            "amount": 1,
            "slippagePct": 1,
        },
    ),
    "clmm_swap_dynamic_fee": (
        swap(NFLX_SOL[0], SOL, NFLX_SOL[1], "0.01", False, "raydium_clmm"),
        "/trading/clmm/build-swap",
        {
            "connector": "raydium",
            "walletAddress": WALLET,
            "poolAddress": NFLX_SOL[0],
            "baseToken": SOL,
            "side": "SELL",
            "amount": 0.01,
            "slippagePct": 1,
        },
    ),
    "clmm_open": (
        lp(
            WALLET,
            action="open",
            poolAddress=SOL_USDC,
            lowerPrice=Decimal("110"),
            upperPrice=Decimal("125"),
            baseTokenAmount=Decimal("0.005"),
            slippagePct=pct_of_bps(100),
        ),
        "/trading/clmm/build-open",
        {
            "connector": "raydium",
            "walletAddress": WALLET,
            "poolAddress": SOL_USDC,
            "lowerPrice": 110,
            "upperPrice": 125,
            "baseTokenAmount": 0.005,
            "slippagePct": 1,
        },
    ),
    "clmm_add": (
        lp(
            T22_POSITION[1],
            action="add",
            positionAddress=T22_POSITION[0],
            baseTokenAmount=Decimal("0.01"),
            quoteTokenAmount=Decimal("1"),
            slippagePct=pct_of_bps(100),
        ),
        "/trading/clmm/build-add",
        {
            "connector": "raydium",
            "walletAddress": T22_POSITION[1],
            "positionAddress": T22_POSITION[0],
            "baseTokenAmount": 0.01,
            "quoteTokenAmount": 1,
            "slippagePct": 1,
        },
    ),
    "clmm_remove": (
        lp(
            T22_POSITION[1],
            action="remove",
            positionAddress=T22_POSITION[0],
            percentageToRemove=Decimal("50"),
            slippagePct=pct_of_bps(100),
        ),
        "/trading/clmm/build-remove",
        {
            "connector": "raydium",
            "walletAddress": T22_POSITION[1],
            "positionAddress": T22_POSITION[0],
            "percentageToRemove": 50,
            "slippagePct": 1,
        },
    ),
    "clmm_collect": (
        lp(T22_POSITION[1], action="collect", positionAddress=T22_POSITION[0]),
        "/trading/clmm/build-collect-fees",
        {
            "connector": "raydium",
            "walletAddress": T22_POSITION[1],
            "positionAddress": T22_POSITION[0],
        },
    ),
    "launchlab_buy": (
        ExecuteLaunchSwap(
            chainNetwork=CHAIN_NETWORK,
            connector="raydium",
            walletAddress=WALLET,
            fee_payer=WALLET,
            agent=AGENT,
            baseToken=LAUNCH_TOKEN,
            quoteToken=SOL,
            amount=Decimal("0.01"),
            side="BUY",
            slippagePct=pct_of_bps(100),
        ),
        "/trading/launch/build-swap",
        {
            "connector": "raydium",
            "walletAddress": WALLET,
            "baseToken": LAUNCH_TOKEN,
            "quoteToken": SOL,
            "amount": 0.01,
            "side": "BUY",
            "slippagePct": 1,
        },
    ),
    "launchlab_sell": (
        ExecuteLaunchSwap(
            chainNetwork=CHAIN_NETWORK,
            connector="raydium",
            walletAddress=WALLET,
            fee_payer=WALLET,
            agent=AGENT,
            baseToken=LAUNCH_TOKEN,
            quoteToken=SOL,
            amount=Decimal("30000"),
            side="SELL",
            slippagePct=pct_of_bps(100),
        ),
        "/trading/launch/build-swap",
        {
            "connector": "raydium",
            "walletAddress": WALLET,
            "baseToken": LAUNCH_TOKEN,
            "quoteToken": SOL,
            "amount": 30000,
            "side": "SELL",
            "slippagePct": 1,
        },
    ),
    "launchlab_launch": (
        CreateToken(
            chainNetwork=CHAIN_NETWORK,
            connector="raydium",
            walletAddress=WALLET,
            fee_payer=WALLET,
            agent=AGENT,
            name="Condor Test",
            symbol="CTEST",
            metadataUri="https://example.com/m.json",
            quoteToken=SOL,
            creator=KEEPER,
            devBuyAmount=Decimal("0.01"),
        ),
        "/trading/launch/build-create-token",
        {
            "connector": "raydium",
            "walletAddress": WALLET,
            "name": "Condor Test",
            "symbol": "CTEST",
            "metadataUri": "https://example.com/m.json",
            "creator": KEEPER,
            "devBuyAmount": 0.01,
        },
    ),
    "launchlab_claim": (
        ClaimCreatorFees(
            chainNetwork=CHAIN_NETWORK,
            connector="raydium",
            walletAddress=LAUNCH_CREATOR,
            fee_payer=LAUNCH_CREATOR,
            agent=AGENT,
            mint=LAUNCH_TOKEN,
        ),
        None,
        None,
    ),
    "launchlab_claim_graduated": (
        ClaimCreatorFees(
            chainNetwork=CHAIN_NETWORK,
            connector="raydium",
            walletAddress=CURVE_CREATOR,
            fee_payer=CURVE_CREATOR,
            agent=AGENT,
            mint=CURVE[1],
        ),
        None,
        None,
    ),
    "clmm_close": (
        lp(
            SPL_POSITION[1],
            action="close",
            positionAddress=SPL_POSITION[0],
            slippagePct=pct_of_bps(100),
        ),
        "/trading/clmm/build-close",
        {
            "connector": "raydium",
            "walletAddress": SPL_POSITION[1],
            "positionAddress": SPL_POSITION[0],
            "slippagePct": 1,
        },
    ),
}


#: The launch fixture's mint: a fixed, public key (it never leaves a
#: simulation), so a replay derives the same pool.
FIXTURE_MINT_SEED = b"condor launchlab fixture mint 01"


async def record(name: str) -> None:
    intent, path, body = CASES[name]
    if name == "launchlab_launch":
        from condor.tx.venues import raydium_launchlab
        from solders.keypair import Keypair

        raydium_launchlab.new_mint = lambda: Keypair.from_seed(FIXTURE_MINT_SEED)
    rpc = RecordingRpc(os.environ["CONDOR_SOLANA_RPC_URL"])
    ctx = Context(rpc=rpc, keeper=KEEPER, fee_bps=5)
    adapter = REGISTRY.adapter(intent.venue)
    now = int(time.time())
    quote = await adapter.quote(intent, ctx)
    reference = (
        await gateway(path, body) if path else {"none": "Gateway has no route for this"}
    )
    fixture = {
        "case": name,
        "slot": rpc.slot,
        "epoch": rpc.epoch,
        "time": now,
        "accounts": rpc.accounts,
        "simulations": rpc.simulations,
        "quote": {
            "in_amount": quote.in_amount,
            "out_amount": quote.out_amount,
            "min_out": quote.min_out,
            # A launch's new mint key is never kept.
            "details": {k: v for k, v in quote.details.items() if k != "mint_secret"},
        },
        "gateway": {"path": path, "body": body, **reference},
    }
    (FIXTURES / f"{name}.json").write_text(
        json.dumps(fixture, indent=1, sort_keys=True) + "\n"
    )
    print(
        f"{name}: slot {rpc.slot}, {len(rpc.accounts)} accounts, gateway {len(reference.get('instructions', []))} instructions"
    )


async def main(names: list[str]) -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    for name in names or list(CASES):
        await record(name)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
