"""
Tests for Gateway executor utilities.
"""
import unittest

from hummingbot.strategy_v2.executors.gateway_utils import parse_provider


class TestParseProvider(unittest.TestCase):
    def test_a_pool_connector_is_its_dex_and_trading_type(self):
        self.assertEqual(("meteora", "clmm"), parse_provider("meteora_clmm"))
        self.assertEqual(("raydium", "amm"), parse_provider("raydium_amm"))

    def test_a_router_is_its_own_name(self):
        self.assertEqual(("jupiter", "router"), parse_provider("jupiter"))

    def test_an_unknown_provider_raises_and_names_the_connectors(self):
        for unknown in ("meteora", "meteora/clmm", "jupiter/router"):
            with self.assertRaises(ValueError) as ctx:
                parse_provider(unknown)
            self.assertIn(unknown, str(ctx.exception))
            self.assertIn("meteora_clmm", str(ctx.exception))
