"""A swap can name its pool, and saying nothing changes nothing.

CLMM and AMM quote/execute request models already carry ``poolAddress``, but
``GatewayHttpClient.quote_swap`` / ``execute_swap`` had no way to set it, so a
caller could not pin the pool whose liquidity it had just priced. On a pair with
several pools (or a router that may pick a different fee tier) that means the
quote and the swap can land on different pools.

``pool_address`` is optional and additive:

* omitted — the request is exactly the upstream one, no ``poolAddress`` key;
* given on clmm/amm — only ``poolAddress`` is added, every other field unchanged;
* given on router — the router models forbid extra fields, so the client refuses
  locally instead of silently dropping the pin and trading wherever Gateway
  resolves the pair.
"""
import asyncio
import unittest
from decimal import Decimal

from hummingbot.client.config.client_config_map import GatewayConfigMap
from hummingbot.core.event.events import TradeType
from hummingbot.core.gateway.gateway_http_client import GatewayHttpClient

NETWORK = "ethereum-bsc"
POOL = "0x1111111111111111111111111111111111111111"
WALLET = "0xAbCdEf0123456789aBcDeF0123456789AbCdEf01"

EXECUTE_BODY = {
    "chainNetwork": NETWORK,
    "connector": "pancakeswap",
    "baseToken": "WBTC",
    "quoteToken": "USDT",
    "amount": 2.5,
    "side": "SELL",
    "slippagePct": 1.0,
    "walletAddress": WALLET,
}

QUOTE_QUERY = {
    "chainNetwork": NETWORK,
    "connector": "pancakeswap",
    "baseToken": "WBTC",
    "quoteToken": "USDT",
    "amount": "2.5",
    "side": "SELL",
    "slippagePct": "1",
}


class TestSwapPoolAddress(unittest.TestCase):

    def setUp(self):
        GatewayHttpClient._GatewayHttpClient__instance = None
        self.client = GatewayHttpClient(GatewayConfigMap())
        self.calls = []

        async def fake_api_request(method, path_url, params=None, fail_silently=False, use_body=False):
            self.calls.append({
                "method": method,
                "path": path_url,
                "params": params,
                "fail_silently": fail_silently,
            })
            return {"signature": "0xdeadbeef"}

        self.client.api_request = fake_api_request

    def tearDown(self):
        GatewayHttpClient._GatewayHttpClient__instance = None

    def _execute_swap(self, trading_type="clmm", **overrides):
        kwargs = dict(
            network=NETWORK,
            base_asset="WBTC",
            quote_asset="USDT",
            side=TradeType.SELL,
            amount=Decimal("2.5"),
            dex="pancakeswap",
            trading_type=trading_type,
            slippage_pct=Decimal("1"),
            wallet_address=WALLET,
        )
        kwargs.update(overrides)
        return asyncio.run(self.client.execute_swap(**kwargs))

    def _quote_swap(self, trading_type="clmm", **overrides):
        kwargs = dict(
            network=NETWORK,
            base_asset="WBTC",
            quote_asset="USDT",
            amount=Decimal("2.5"),
            side=TradeType.SELL,
            dex="pancakeswap",
            trading_type=trading_type,
            slippage_pct=Decimal("1"),
        )
        kwargs.update(overrides)
        return asyncio.run(self.client.quote_swap(**kwargs))

    # --- execute_swap -------------------------------------------------------

    def test_execute_swap_default_request_is_unchanged(self):
        self.assertEqual(self._execute_swap(), {"signature": "0xdeadbeef"})
        self.assertEqual(len(self.calls), 1)
        call = self.calls[0]
        self.assertEqual(call["method"], "post")
        self.assertEqual(call["path"], "trading/clmm/execute-swap")
        self.assertEqual(call["params"], EXECUTE_BODY)
        self.assertNotIn("poolAddress", call["params"])

    def test_execute_swap_pins_pool_on_pool_scoped_routes(self):
        for trading_type in ("clmm", "amm"):
            with self.subTest(trading_type=trading_type):
                self.calls.clear()
                self._execute_swap(trading_type=trading_type, pool_address=POOL)
                self.assertEqual(len(self.calls), 1)
                call = self.calls[0]
                self.assertEqual(call["path"], f"trading/{trading_type}/execute-swap")
                self.assertEqual(call["params"], {**EXECUTE_BODY, "poolAddress": POOL})


    def test_execute_swap_router_default_is_unchanged(self):
        self._execute_swap(trading_type="router", dex="0x")
        self.assertEqual(self.calls[0]["path"], "trading/router/execute-swap")
        self.assertNotIn("poolAddress", self.calls[0]["params"])

    def test_execute_swap_refuses_pool_on_router(self):
        with self.assertRaisesRegex(ValueError, "pool_address is not supported"):
            self._execute_swap(trading_type="router", dex="0x", pool_address=POOL)
        self.assertEqual(self.calls, [])

    # --- quote_swap ---------------------------------------------------------

    def test_quote_swap_default_query_is_unchanged(self):
        self.assertEqual(self._quote_swap(), {"signature": "0xdeadbeef"})
        self.assertEqual(len(self.calls), 1)
        call = self.calls[0]
        self.assertEqual(call["method"], "get")
        self.assertEqual(call["path"], "trading/clmm/quote-swap")
        self.assertEqual(call["params"], QUOTE_QUERY)
        self.assertFalse(call["fail_silently"])
        self.assertNotIn("poolAddress", call["params"])

    def test_quote_swap_pins_pool_on_pool_scoped_routes(self):
        for trading_type in ("clmm", "amm"):
            with self.subTest(trading_type=trading_type):
                self.calls.clear()
                self._quote_swap(trading_type=trading_type, pool_address=POOL)
                self.assertEqual(len(self.calls), 1)
                call = self.calls[0]
                self.assertEqual(call["path"], f"trading/{trading_type}/quote-swap")
                # _query stringifies every scalar; poolAddress is the only addition.
                self.assertEqual(call["params"], {**QUOTE_QUERY, "poolAddress": POOL})

    def test_quote_swap_router_default_is_unchanged(self):
        self._quote_swap(trading_type="router", dex="0x")
        self.assertEqual(self.calls[0]["path"], "trading/router/quote-swap")
        self.assertNotIn("poolAddress", self.calls[0]["params"])

    def test_quote_swap_refuses_pool_on_router(self):
        with self.assertRaisesRegex(ValueError, "pool_address is not supported"):
            self._quote_swap(trading_type="router", dex="0x", pool_address=POOL)
        self.assertEqual(self.calls, [])
