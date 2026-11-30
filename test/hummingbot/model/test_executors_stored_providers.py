"""An LP executor stored when Gateway named its connectors ``orca/clmm`` and
``jupiter/router`` still loads, read as ``orca_clmm`` and ``jupiter``."""
import json
import unittest

from hummingbot.connector import markets_recorder  # noqa: F401 (loads every model the mappers name)
from hummingbot.model.executors import Executors

CONFIG = {
    "type": "lp_executor", "id": "stored-1", "timestamp": 1234567890, "connector_name": "solana-mainnet-beta",
    "lp_provider": "orca/clmm", "swap_provider": "jupiter/router", "pool_address": "pool", "trading_pair": "SOL-USDC",
    "lower_price": "95", "upper_price": "105", "base_amount": "1", "quote_amount": "100", "side": 1,
}


def a_stored_executor(config) -> Executors:
    return Executors(
        id="stored-1", timestamp=1234567890, type="lp_executor", close_type=None, close_timestamp=None, status=4,
        config=config, net_pnl_pct=0, net_pnl_quote=0, cum_fees_quote=0, filled_amount_quote=0,
        is_active=False, is_trading=False, custom_info={}, controller_id="main",
    )


class TestStoredProviders(unittest.TestCase):
    def test_providers_stored_under_their_old_names_load_as_connectors(self):
        for stored in (CONFIG, json.dumps(CONFIG)):
            config = a_stored_executor(stored).to_executor_info().config
            self.assertEqual("orca_clmm", config.lp_provider)
            self.assertEqual("jupiter", config.swap_provider)

    def test_providers_stored_as_connectors_load_unchanged(self):
        stored = {**CONFIG, "lp_provider": "meteora_clmm", "swap_provider": None}
        config = a_stored_executor(stored).to_executor_info().config
        self.assertEqual("meteora_clmm", config.lp_provider)
        self.assertIsNone(config.swap_provider)
