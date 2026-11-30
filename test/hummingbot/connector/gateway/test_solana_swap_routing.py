"""Which connector a swap is quoted on: the one a call names, else the best of the
configured routers."""
import asyncio
import unittest
from decimal import Decimal
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from types import SimpleNamespace
from unittest.mock import patch

from hummingbot.client.config.client_config_map import GatewayConfigMap
from hummingbot.connector.gateway.solana import solana_client
from hummingbot.connector.gateway.solana.connectors.router_base import NoRoute, RateLimited
from hummingbot.connector.gateway.solana.solana_client import Settings, SolanaTxClient, _Kept, settings_from_config
from hummingbot.core.data_type.common import TradeType
from hummingbot.core.gateway.gateway_error import GatewayError

WALLET = "82SggYRE2Vo4jN4a2pk3aQ4SET4ctafZJGbowmCqyHx5"


def a_quote(provider: str, paid: int, received: int) -> _Kept:
    return _Kept(SimpleNamespace(provider=provider), SimpleNamespace(in_amount=paid, out_amount=received), None, None)


class TestSwapRouting(IsolatedAsyncioWrapperTestCase):
    def a_client(self, *providers: str) -> SolanaTxClient:
        return SolanaTxClient(Settings("http://localhost:1", 10.0, providers, Decimal("1"), {}))

    def quoting(self, client: SolanaTxClient, answers: dict, delays: dict = None):
        """``client`` quoting each provider as ``answers`` says: a quote, or the error it raises."""
        self.asked = []

        async def quote_on(provider, *_):
            self.asked.append(provider)
            await asyncio.sleep((delays or {}).get(provider, 0))
            if isinstance(answers[provider], Exception):
                raise answers[provider]
            return answers[provider]

        return patch.object(client, "_quote_on", side_effect=quote_on)

    async def best(self, client: SolanaTxClient, swap_provider=None) -> str:
        kept = await client._best_quote(swap_provider, "SOL", "USDC", Decimal("1"), TradeType.SELL, None, WALLET)
        return kept.intent.provider

    async def test_the_router_that_gives_the_most_for_what_is_paid_wins(self):
        client = self.a_client("jupiter", "dflow")
        answers = {"jupiter": a_quote("jupiter", 100, 7000), "dflow": a_quote("dflow", 100, 7001)}
        with self.quoting(client, answers):
            self.assertEqual("dflow", await self.best(client))

    async def test_a_buy_goes_to_the_router_that_pays_the_least(self):
        client = self.a_client("jupiter", "dflow")
        answers = {"jupiter": a_quote("jupiter", 7000, 100), "dflow": a_quote("dflow", 7001, 100)}
        with self.quoting(client, answers):
            self.assertEqual("jupiter", await self.best(client))

    async def test_a_router_that_refuses_is_left_out(self):
        client = self.a_client("jupiter", "dflow")
        answers = {"jupiter": NoRoute("jupiter", "has no route"), "dflow": a_quote("dflow", 100, 7000)}
        with self.quoting(client, answers):
            self.assertEqual("dflow", await self.best(client))

    async def test_every_router_refusing_is_an_error_that_names_each_reason(self):
        client = self.a_client("jupiter", "dflow")
        answers = {
            "jupiter": RateLimited("jupiter", "rate limited (HTTP 429)", None),
            "dflow": NoRoute("dflow", "has no route"),
        }
        with self.quoting(client, answers):
            with self.assertRaises(GatewayError) as ctx:
                await self.best(client)
        self.assertIn("jupiter", str(ctx.exception))
        self.assertIn("rate limited", str(ctx.exception))
        self.assertIn("dflow", str(ctx.exception))
        self.assertIn("no route", str(ctx.exception))

    async def test_a_router_slower_than_the_window_is_not_waited_for(self):
        client = self.a_client("jupiter", "dflow")
        answers = {"jupiter": a_quote("jupiter", 100, 7000), "dflow": a_quote("dflow", 100, 9000)}
        with patch.object(solana_client, "ROUTER_QUOTE_WINDOW_S", 0.01):
            with self.quoting(client, answers, delays={"dflow": 5}):
                self.assertEqual("jupiter", await asyncio.wait_for(self.best(client), 1))

    async def test_the_first_answer_is_waited_for_when_none_comes_within_the_window(self):
        client = self.a_client("jupiter", "dflow")
        answers = {"jupiter": a_quote("jupiter", 100, 7000), "dflow": a_quote("dflow", 100, 9000)}
        with patch.object(solana_client, "ROUTER_QUOTE_WINDOW_S", 0.01):
            with self.quoting(client, answers, delays={"jupiter": 0.05, "dflow": 5}):
                self.assertEqual("jupiter", await asyncio.wait_for(self.best(client), 1))

    async def test_a_named_swap_provider_is_the_only_one_asked(self):
        client = self.a_client("jupiter", "dflow")
        with self.quoting(client, {"orca_clmm": a_quote("orca", 100, 7000)}):
            self.assertEqual("orca", await self.best(client, swap_provider="orca_clmm"))
        self.assertEqual(["orca_clmm"], self.asked)

    async def test_a_price_comes_from_the_first_configured_router_alone(self):
        client = self.a_client("dflow", "jupiter")
        with self.quoting(client, {"dflow": a_quote("dflow", 100, 7000)}):
            with patch.object(client, "_quote_response", return_value={"quoteId": "", "price": 70.0}):
                answer = await client.get_price("solana-mainnet-beta", "SOL", "USDC", Decimal("1"), TradeType.SELL)
        self.assertEqual(["dflow"], self.asked)
        self.assertEqual({"price": 70.0}, answer)

    async def test_an_unknown_swap_provider_is_refused(self):
        client = self.a_client("jupiter")
        with self.assertRaises(GatewayError) as ctx:
            await self.best(client, swap_provider="jupiter/router")
        self.assertIn("not jupiter/router", str(ctx.exception))


class TestConfiguredSwapProviders(IsolatedAsyncioWrapperTestCase):
    def test_routers_are_taken_in_the_order_given(self):
        config = GatewayConfigMap(solana_swap_providers=["dflow", "jupiter"])
        self.assertEqual(("dflow", "jupiter"), settings_from_config(config).swap_providers)

    def test_a_comma_separated_string_names_the_routers(self):
        config = GatewayConfigMap(solana_swap_providers="jupiter, dflow")
        self.assertEqual(["jupiter", "dflow"], config.solana_swap_providers)

    def test_a_pool_connector_is_refused(self):
        with self.assertRaises(ValueError) as ctx:
            GatewayConfigMap(solana_swap_providers=["jupiter", "orca_clmm"])
        self.assertIn("orca_clmm", str(ctx.exception))

    def test_no_router_at_all_is_refused(self):
        with self.assertRaises(ValueError):
            GatewayConfigMap(solana_swap_providers=[])


class PreflightSlippageTest(unittest.TestCase):
    """The node's preflight runs a transaction after our own simulation passed, so a price that moved in between
    is first seen there. It has to reach the executor as slippage, or the executor never widens and retries."""

    @staticmethod
    def _refused(program: str, code: int):
        from hummingbot.connector.gateway.solana import solana_client, submit
        logs = [f"Program {program} invoke [1]", f"Program {program} failed: custom program error: {hex(code)}"]
        return solana_client._as_gateway_error(submit.SubmitError("The transaction fails in preflight", logs))

    def test_raydium_price_slippage_check_is_slippage(self):
        from hummingbot.connector.gateway.solana.program_errors import RAYDIUM_CLMM
        self.assertEqual("SLIPPAGE_EXCEEDED", self._refused(RAYDIUM_CLMM, 6017).code)

    def test_any_other_program_error_is_not_slippage(self):
        from hummingbot.connector.gateway.solana.program_errors import RAYDIUM_CLMM
        self.assertIsNone(self._refused(RAYDIUM_CLMM, 6016).code)
