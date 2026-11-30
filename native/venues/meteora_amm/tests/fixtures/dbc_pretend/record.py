"""Record a live DBC pool for the pretend curve's tests (INV-1043): its
bytes and its config's, and its bytes after a 0.05 SOL buy and after a sale
of a tenth of its largest holder's tokens, as ``simulateTransaction``
returns them (signatures not checked: nothing is signed or sent).

Run once, by hand, from the worktree root, with CONDOR_SOLANA_RPC_URL set:

    PYTHONPATH=. uv run python native/venues/meteora_amm/tests/fixtures/dbc_pretend/record.py \
        <pool> native/venues/meteora_amm/tests/fixtures/dbc_pretend/<pool>

``meta.json`` holds each trade's amount and clock point, which the Rust test
(``src/dbc/trade.rs``) names."""

import asyncio
import base64
import json
import sys
from pathlib import Path

import condor_tx_py as native
from condor.tx import accounts
from condor.tx.ix import to_solders
from condor.tx.rpc import Rpc
from condor.tx.venues import meteora_dbc
from solders.hash import Hash
from solders.message import MessageV0
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.transaction import VersionedTransaction

POOL = sys.argv[1]
OUT = Path(sys.argv[2])


async def holder(rpc, mint, pool_vault):
    big = await rpc.call("getTokenLargestAccounts", [mint])
    for a in big["value"]:
        if a["address"] == pool_vault:
            continue
        info = await rpc.call(
            "getAccountInfo", [a["address"], {"encoding": "jsonParsed"}]
        )
        owner = info["value"]["data"]["parsed"]["info"]["owner"]
        bal = await rpc.call("getBalance", [owner])
        if bal["value"] > 50_000_000 and int(a["amount"]) > 0:
            return owner, int(a["amount"])
    raise SystemExit("no holder with SOL")


async def simulate(rpc, curve, owner, base_for_quote, amount):
    point = await meteora_dbc.current_point(rpc, curve)
    q = native.dbc_swap_quote(
        curve.data, curve.config_data, base_for_quote, amount, 0, point
    )
    accts = native.dbc_trade_accounts(
        curve.address, curve.data, curve.config_data, owner, base_for_quote
    )
    _, found = await accounts.read(rpc, list(accts))
    ixs = native.dbc_swap_ix(
        curve.address,
        curve.data,
        curve.config_data,
        owner,
        base_for_quote,
        q["mode"],
        amount,
        0,
        meteora_dbc._needs_create(found, accts[0]),
        meteora_dbc._needs_create(found, accts[1]),
        q["sysvar_instructions"],
    )
    msg = MessageV0.try_compile(
        Pubkey.from_string(owner), [to_solders(i) for i in ixs], [], Hash.default()
    )
    tx = VersionedTransaction.populate(
        msg, [Signature.default()] * msg.header.num_required_signatures
    )
    sim = await rpc.call(
        "simulateTransaction",
        [
            base64.b64encode(bytes(tx)).decode(),
            {
                "encoding": "base64",
                "sigVerify": False,
                "replaceRecentBlockhash": True,
                "commitment": "confirmed",
                "accounts": {"encoding": "base64", "addresses": [curve.address]},
            },
        ],
    )
    v = sim["value"]
    if v["err"]:
        raise SystemExit(f"simulation failed: {v['err']} {v['logs'][-5:]}")
    after = base64.b64decode(v["accounts"][0]["data"][0])
    return {
        "point": point,
        "context_slot": sim["context"]["slot"],
        "quote": q,
        "after": base64.b64encode(after).decode(),
    }


async def once(rpc):
    curve = await meteora_dbc.read_curve(rpc, POOL)
    owner, held = await holder(rpc, curve.base_mint, curve.fields["base_vault"])
    buy = await simulate(rpc, curve, owner, False, 50_000_000)  # 0.05 SOL
    sell = await simulate(rpc, curve, owner, True, held // 10)
    curve2 = await meteora_dbc.read_curve(rpc, POOL)
    if curve2.data != curve.data:
        return None
    return curve, buy, sell, held


async def main():
    rpc = Rpc.from_env()
    for _ in range(8):
        got = await once(rpc)
        if got:
            break
    else:
        raise SystemExit("the pool kept moving")
    curve, buy, sell, held = got
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "pool.bin").write_bytes(curve.data)
    (OUT / "config.bin").write_bytes(curve.config_data)
    (OUT / "buy_after.bin").write_bytes(base64.b64decode(buy["after"]))
    (OUT / "sell_after.bin").write_bytes(base64.b64decode(sell["after"]))
    meta = {
        "pool": POOL,
        "slot": curve.slot,
        "buy": {
            "amount_in": 50_000_000,
            "point": buy["point"],
            "amount_out": buy["quote"]["amount_out"],
        },
        "sell": {
            "amount_in": held // 10,
            "point": sell["point"],
            "amount_out": sell["quote"]["amount_out"],
        },
        "collect_fee_mode": curve.config["collect_fee_mode"],
        "base_fee_mode": curve.config["base_fee_mode"],
    }
    (OUT / "meta.json").write_text(json.dumps(meta, indent=1))
    print(json.dumps(meta, indent=1))
    for name, data in (
        ("before", curve.data),
        ("buy", base64.b64decode(buy["after"])),
        ("sell", base64.b64decode(sell["after"])),
    ):
        f = native.dbc_pool(data)
        print(
            name, f["sqrt_price"], f["base_reserve"], f["quote_reserve"], f["has_swap"]
        )


asyncio.run(main())
