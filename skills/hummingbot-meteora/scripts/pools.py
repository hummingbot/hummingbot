"""Search Meteora pools through Meteora's public data API. Reads only; needs no RPC.

    python pools.py --query SOL-USDC
    python pools.py --query JUP --sort tvl --limit 20
    python pools.py --protocol damm-v2 --query SOL-USDC --json
"""

import argparse
import json
import urllib.parse
import urllib.request

API = {
    "dlmm": "https://dlmm.datapi.meteora.ag",
    "damm-v2": "https://damm-v2.datapi.meteora.ag",
}


def fetch(protocol: str, query: str, sort: str, limit: int) -> list[dict]:
    params = {"page_size": limit, "sort_by": f"{sort}:desc"}
    if query:
        params["query"] = query
    url = f"{API[protocol]}/pools?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(url, headers={"accept": "application/json", "user-agent": "hummingbot-skill"})
    with urllib.request.urlopen(request, timeout=20) as response:
        body = json.load(response)
    if "data" not in body:
        raise SystemExit(f"Meteora's API refused the request: {body}")
    return body["data"]


def row(protocol: str, pool: dict) -> dict:
    config = pool["pool_config"]
    out = {
        "address": pool["address"],
        "name": pool["name"],
        "base_mint": pool["token_x"]["address"],
        "quote_mint": pool["token_y"]["address"],
        "verified": pool["token_x"]["is_verified"] and pool["token_y"]["is_verified"],
        "blacklisted": pool["is_blacklisted"],
        "price": pool["current_price"],
        "tvl": pool["tvl"],
        "volume_24h": pool["volume"]["24h"],
        "fees_24h": pool["fees"]["24h"],
        "fee_tvl_24h_pct": pool["fee_tvl_ratio"]["24h"],
        "base_fee_pct": config["base_fee_pct"],
    }
    if protocol == "dlmm":
        out["bin_step"] = config["bin_step"]
    else:
        out["min_price"] = config["min_price"]
        out["max_price"] = config["max_price"]
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--protocol", choices=sorted(API), default="dlmm")
    parser.add_argument("--query", default="", help="pair, symbol or address, e.g. SOL-USDC")
    parser.add_argument("--sort", default="volume_24h", help="tvl, volume_24h, fee_tvl_ratio_24h, ...")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    rows = [row(args.protocol, pool) for pool in fetch(args.protocol, args.query, args.sort, args.limit)]
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    if not rows:
        raise SystemExit(f"No {args.protocol} pools match {args.query!r}")
    extra = "bin_step" if args.protocol == "dlmm" else "max_price"
    print(f"{'pool':<46}{'name':<16}{'tvl $':>14}{'vol 24h $':>14}{'fee/tvl %':>10}{'fee %':>7}{extra:>10}  flags")
    for r in rows:
        flags = ", ".join(
            flag for flag, on in (("UNVERIFIED", not r["verified"]), ("BLACKLISTED", r["blacklisted"])) if on
        )
        print(
            f"{r['address']:<46}{r['name'][:15]:<16}{r['tvl']:>14,.0f}{r['volume_24h']:>14,.0f}"
            f"{r['fee_tvl_24h_pct']:>10.3f}{r['base_fee_pct']:>7.2f}{r[extra]:>10.6g}  {flags}"
        )
    print("\nMints (confirm these with the user; tickers are not unique):")
    for r in rows:
        print(f"  {r['address']}  base {r['base_mint']}  quote {r['quote_mint']}")


if __name__ == "__main__":
    main()
