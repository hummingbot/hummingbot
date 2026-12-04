"""Owner actions on DLMM Pro positions and limit orders, signed by this install's wallet.

    python pro_owner.py delegate <POSITION_NFT_MINT> <BOT_WALLET> remove claim_fee
    python pro_owner.py delegate <ORDER_NFT_MINT> <BOT_WALLET> cancel --order
    python pro_owner.py revoke <POSITION_OR_ORDER_NFT_MINT> [--order]
    python pro_owner.py cancel <ORDER_NFT_MINT>

The skill's only scripts that sign. They use the wallet in this install's
conf/connectors/solana-mainnet-beta.yml, unlocked with the Hummingbot password
(HBOT_PASSWORD, or asked for), and the client config's solana_rpc_url. Each
prints what it will do and sends only after you type "yes".

delegate: approve a wallet on a position (permissions: add, remove, claim_fee,
claim_reward, update_ranges) or on a limit order (cancel). The delegate signs
those with its own key; what it withdraws or claims is paid to the owner, and
only the owner can close. revoke: take the approval away. cancel: cancel a
limit order and close it, paying out what filled, what did not and its fees
(for orders a stopped bot left resting; list them with positions.py).
"""

import argparse
import asyncio
import getpass
import os

import _common  # noqa: F401  (puts the repository on the import path)


async def run(args) -> None:
    from hummingbot.client.config.config_crypt import ETHKeyFileSecretManger
    from hummingbot.client.config.config_helpers import load_client_config_map_from_file
    from hummingbot.client.config.security import Security
    from hummingbot.connector.gateway.solana.solana_auth import SolanaAuth
    from hummingbot.connector.gateway.solana.solana_client import SolanaTxClient, settings_from_config

    password = os.environ.get("HBOT_PASSWORD") or getpass.getpass("Hummingbot password: ")
    if not Security.login(ETHKeyFileSecretManger(password)):
        raise SystemExit("That is not the Hummingbot password.")
    keys = Security.api_keys("solana-mainnet-beta")
    if not keys:
        raise SystemExit("No Solana wallet in this install: run `hbot connect solana-mainnet-beta` first")
    auth = SolanaAuth(keys["solana_private_key"])
    what = "limit order" if args.order or args.action == "cancel" else "position"
    plan = {
        "delegate": f"approve {args.delegate} on {what} {args.address} with {', '.join(args.permissions)}",
        "revoke": f"revoke the delegate of {what} {args.address}",
        "cancel": f"cancel and close limit order {args.address}",
    }[args.action]
    print(f"Owner wallet: {auth.address}\nThis will {plan}.")
    if input("Send it? Type yes: ").strip().lower() != "yes":
        raise SystemExit("Not sent.")
    client = SolanaTxClient(settings_from_config(load_client_config_map_from_file().gateway), auth)
    try:
        if args.action == "cancel":
            answer = await client.clmm_cancel_limit_order("mainnet-beta", auth.address, args.address, dex="meteora_pro")
        else:
            answer = await client.clmm_pro_set_delegate(
                "mainnet-beta", auth.address, args.address,
                args.delegate if args.action == "delegate" else None,
                args.permissions if args.action == "delegate" else [], is_order=args.order,
            )
        print(answer)
    finally:
        await client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    actions = parser.add_subparsers(dest="action", required=True)
    grant = actions.add_parser("delegate", help="approve a delegate")
    grant.add_argument("address", help="the position's or order's NFT mint")
    grant.add_argument("delegate", help="the delegate's wallet")
    grant.add_argument("permissions", nargs="+")
    grant.add_argument("--order", action="store_true", help="the address is a limit order")
    revoke = actions.add_parser("revoke", help="remove the delegate")
    revoke.add_argument("address")
    revoke.add_argument("--order", action="store_true", help="the address is a limit order")
    cancel = actions.add_parser("cancel", help="cancel and close a limit order")
    cancel.add_argument("address", help="the order's NFT mint")
    args = parser.parse_args()
    args.order = getattr(args, "order", False)
    args.delegate = getattr(args, "delegate", None)
    args.permissions = getattr(args, "permissions", [])
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
