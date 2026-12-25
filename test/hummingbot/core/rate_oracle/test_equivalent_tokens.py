from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch

import yaml

import hummingbot.core.rate_oracle.utils as rate_oracle_utils
from hummingbot.client.config import config_helpers
from hummingbot.client.config.client_config_map import GlobalTokenConfigMap
from hummingbot.client.settings import AllConnectorSettings
from hummingbot.core.data_type.trade_fee import AddedToCostTradeFee, TokenAmount
from hummingbot.core.rate_oracle.utils import (
    DEFAULT_EQUIVALENT_TOKENS,
    are_tokens_equivalent,
    find_rate,
    normalize_token_symbol,
    validate_equivalent_tokens,
)
from hummingbot.strategy_v2.executors.validation import are_tokens_interchangeable, require_interchangeable_pairs


class EquivalentTokensTest(TestCase):

    def setUp(self):
        super().setUp()
        patcher = patch.object(rate_oracle_utils, "EQUIVALENT_TOKENS", dict(DEFAULT_EQUIVALENT_TOKENS))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_unscoped_entry_applies_with_and_without_a_connector(self):
        self.assertEqual("ETH", normalize_token_symbol("WETH"))
        self.assertEqual("ETH", normalize_token_symbol("WETH", "binance"))
        self.assertEqual("USDT", normalize_token_symbol("USD"))

    def test_unmapped_token_is_returned_unchanged(self):
        # A leading W or U says nothing about the asset: only the map does.
        for token in ("WLFI", "WIF", "WLD", "W", "UNI", "SOL"):
            self.assertEqual(token, normalize_token_symbol(token))
            self.assertEqual(token, normalize_token_symbol(token, "hyperliquid"))

    def test_scoped_entry_applies_on_its_connector_only(self):
        self.assertEqual("SOL", normalize_token_symbol("USOL", "hyperliquid"))
        self.assertEqual("USOL", normalize_token_symbol("USOL", "binance"))
        self.assertEqual("USOL", normalize_token_symbol("USOL"))

    def test_scoped_entry_applies_on_the_paper_trade_version_of_its_connector(self):
        self.assertEqual("SOL", normalize_token_symbol("USOL", "hyperliquid_paper_trade"))
        self.assertEqual("USOL", normalize_token_symbol("USOL", "binance_paper_trade"))

    def test_scoped_entry_wins_over_an_unscoped_entry(self):
        equivalent_tokens = {"ABC": "XYZ", "kucoin:ABC": "OTHER"}
        with patch.object(rate_oracle_utils, "EQUIVALENT_TOKENS", equivalent_tokens):
            self.assertEqual("OTHER", normalize_token_symbol("ABC", "kucoin"))
            self.assertEqual("XYZ", normalize_token_symbol("ABC", "binance"))
            self.assertEqual("XYZ", normalize_token_symbol("ABC"))

    def test_are_tokens_equivalent_uses_each_side_connector(self):
        self.assertTrue(are_tokens_equivalent("USOL", "SOL", "hyperliquid", "binance"))
        self.assertTrue(are_tokens_equivalent("SOL", "USOL", "binance", "hyperliquid"))
        self.assertFalse(are_tokens_equivalent("USOL", "SOL", "kucoin", "binance"))
        self.assertFalse(are_tokens_equivalent("USOL", "SOL"))
        self.assertTrue(are_tokens_equivalent("WBTC", "BTCB"))
        self.assertFalse(are_tokens_equivalent("WLFI", "LFI"))

    def test_every_default_entry_is_valid(self):
        self.assertEqual(DEFAULT_EQUIVALENT_TOKENS, validate_equivalent_tokens(DEFAULT_EQUIVALENT_TOKENS))
        GlobalTokenConfigMap()

    def test_validate_strips_whitespace(self):
        self.assertEqual({"hyperliquid:UWLD": "WLD"}, validate_equivalent_tokens({" hyperliquid:UWLD ": " WLD "}))

    def test_validate_rejects_bad_entries(self):
        bad_entries = [
            ({"A": "B", "B": "C"}, "is chained"),
            ({"A": "A"}, "maps A to itself"),
            ({"hyperliquid:A": "A"}, "maps A to itself"),
            ({":A": "B"}, "invalid key"),
            ({"hyperliquid:": "B"}, "invalid key"),
            ({"": "B"}, "invalid key"),
            ({"A": ""}, "invalid value"),
            ({"A": None}, "invalid value"),
            ({"A": "kucoin:B"}, "invalid value"),
        ]
        for equivalent_tokens, message in bad_entries:
            with self.assertRaises(ValueError) as context:
                validate_equivalent_tokens(equivalent_tokens)
            self.assertIn(message, str(context.exception))

    def test_find_rate_prices_a_wrapped_token_from_its_asset(self):
        prices = {"ETH-USDT": Decimal("1500")}
        self.assertEqual(Decimal("1500"), find_rate(prices, "WETH-USDT"))
        self.assertEqual(Decimal("1"), find_rate(prices, "WETH-ETH"))
        # Scoped entries need a connector, which a rate lookup does not have.
        self.assertIsNone(find_rate({"SOL-USDT": Decimal("60")}, "USOL-USDT"))


class FindRateWithEquivalentTokensTest(TestCase):

    def setUp(self):
        patcher = patch.object(rate_oracle_utils, "EQUIVALENT_TOKENS", {"USD": "USDT", "WBTC": "BTC"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_mapped_token_keeps_the_routes_through_its_own_symbol(self):
        # Only WBTC is priced. Looking for BTC prices alone would find nothing.
        prices = {"WBTC-USDC": Decimal("100000"), "ALOT-USDC": Decimal("0.5")}
        self.assertEqual(Decimal("200000"), rate_oracle_utils.find_rate(prices, "WBTC-ALOT"))
        self.assertEqual(Decimal("0.5") / Decimal("100000"), rate_oracle_utils.find_rate(prices, "ALOT-WBTC"))

    def test_a_mapped_token_uses_the_prices_of_its_asset_when_it_has_none(self):
        prices = {"BTC-USDC": Decimal("100000"), "ALOT-USDC": Decimal("0.5")}
        self.assertEqual(Decimal("200000"), rate_oracle_utils.find_rate(prices, "WBTC-ALOT"))

    def test_each_token_of_the_pair_is_resolved_on_its_own(self):
        # WBTC is priced under its own symbol and USD only through USDT.
        prices = {"WBTC-USDT": Decimal("100000")}
        self.assertEqual(Decimal("100000"), rate_oracle_utils.find_rate(prices, "WBTC-USD"))

    def test_tokens_of_the_same_asset_have_a_rate_of_one(self):
        self.assertEqual(Decimal("1"), rate_oracle_utils.find_rate({"WBTC-USDT": Decimal("99000")}, "WBTC-BTC"))

    def test_no_route_returns_none(self):
        self.assertIsNone(rate_oracle_utils.find_rate({"ETH-USDT": Decimal("3000")}, "WBTC-ALOT"))


class ScopedChainValidationTest(TestCase):

    def test_rejects_a_chain_inside_one_connector_scope(self):
        with self.assertRaises(ValueError) as error:
            rate_oracle_utils.validate_equivalent_tokens({"hyperliquid:A": "B", "hyperliquid:B": "C"})
        self.assertIn("'hyperliquid:A: B' is chained", str(error.exception))
        self.assertIn("'hyperliquid:B: C'", str(error.exception))

    def test_rejects_a_scoped_entry_whose_target_is_mapped_for_every_connector(self):
        with self.assertRaises(ValueError) as error:
            rate_oracle_utils.validate_equivalent_tokens({"hyperliquid:A": "B", "B": "C"})
        self.assertIn("'hyperliquid:A: B' is chained", str(error.exception))

    def test_rejects_an_unscoped_entry_whose_target_is_mapped_on_one_connector(self):
        with self.assertRaises(ValueError) as error:
            rate_oracle_utils.validate_equivalent_tokens({"A": "B", "hyperliquid:B": "C"})
        self.assertIn("'A: B' is chained", str(error.exception))

    def test_accepts_the_same_token_mapped_differently_on_two_connectors(self):
        equivalent_tokens = {"A": "B", "hyperliquid:A": "C", "binance:D": "B"}
        self.assertEqual(equivalent_tokens, rate_oracle_utils.validate_equivalent_tokens(equivalent_tokens))

    def test_a_connector_override_of_the_token_takes_the_unscoped_entry_out_of_the_chain(self):
        # On hyperliquid A stands for X, so the unscoped A -> B never meets hyperliquid:B there.
        equivalent_tokens = {"A": "B", "hyperliquid:A": "X", "hyperliquid:B": "C"}
        self.assertEqual(equivalent_tokens, rate_oracle_utils.validate_equivalent_tokens(equivalent_tokens))

    def test_the_default_map_is_valid(self):
        defaults = rate_oracle_utils.DEFAULT_EQUIVALENT_TOKENS
        self.assertEqual(defaults, rate_oracle_utils.validate_equivalent_tokens(defaults))


class GlobalTokenConfigEquivalentTokensTest(TestCase):

    def test_default_is_the_default_map(self):
        self.assertEqual(DEFAULT_EQUIVALENT_TOKENS, GlobalTokenConfigMap().equivalent_tokens)

    def test_accepts_a_json_string(self):
        config = GlobalTokenConfigMap(equivalent_tokens='{"USD": "USDT", "hyperliquid:UWLD": "WLD"}')
        self.assertEqual({"USD": "USDT", "hyperliquid:UWLD": "WLD"}, config.equivalent_tokens)

    def test_rejects_a_value_that_is_not_a_map(self):
        with self.assertRaises(ValueError) as context:
            GlobalTokenConfigMap(equivalent_tokens='["USD"]')
        self.assertIn("must be a map of token: asset", str(context.exception))

    def test_rejects_an_unknown_connector(self):
        with self.assertRaises(ValueError) as context:
            GlobalTokenConfigMap(equivalent_tokens={"not_a_connector:USOL": "SOL"})
        self.assertIn("names an unknown connector: not_a_connector", str(context.exception))

    def test_rejects_a_paper_trade_connector_before_and_after_it_is_registered(self):
        settings = dict(AllConnectorSettings.get_connector_settings())
        registered = {**settings, "hyperliquid_paper_trade": settings["hyperliquid"]}
        for connector_settings in (settings, registered):
            with patch.object(AllConnectorSettings, "all_connector_settings", connector_settings):
                with self.assertRaises(ValueError) as context:
                    GlobalTokenConfigMap(equivalent_tokens={"hyperliquid_paper_trade:USOL": "SOL"})
            self.assertIn("Use 'hyperliquid:USOL', which also applies to paper trading", str(context.exception))

    def test_rejects_a_chained_entry(self):
        with self.assertRaises(ValueError) as context:
            GlobalTokenConfigMap(equivalent_tokens={"A": "B", "B": "C"})
        self.assertIn("is chained", str(context.exception))

    def test_applies_the_map_to_the_rate_oracle_utils(self):
        original = rate_oracle_utils.EQUIVALENT_TOKENS
        try:
            GlobalTokenConfigMap(equivalent_tokens={"FOO": "BAR"})
            self.assertEqual("BAR", normalize_token_symbol("FOO"))
            self.assertEqual("USD", normalize_token_symbol("USD"))
        finally:
            rate_oracle_utils.EQUIVALENT_TOKENS = original

    def test_old_usd_equivalent_tokens_list_is_carried_over(self):
        original = rate_oracle_utils.EQUIVALENT_TOKENS
        try:
            config = GlobalTokenConfigMap(usd_equivalent_tokens=["USD", "fdusd"])
            self.assertEqual("USDT", config.equivalent_tokens["USD"])
            self.assertEqual("USDT", config.equivalent_tokens["FDUSD"])
            self.assertEqual("ETH", config.equivalent_tokens["WETH"])
            self.assertFalse(hasattr(config, "usd_equivalent_tokens"))

            # A user who had removed USD from the list keeps it removed.
            config = GlobalTokenConfigMap(usd_equivalent_tokens=[])
            self.assertNotIn("USD", config.equivalent_tokens)
            self.assertEqual("USDT", config.equivalent_tokens["USDT0"])
            self.assertEqual("ETH", config.equivalent_tokens["WETH"])

            config = GlobalTokenConfigMap(usd_equivalent_tokens="USD, DAI")
            self.assertEqual("USDT", config.equivalent_tokens["DAI"])
        finally:
            rate_oracle_utils.EQUIVALENT_TOKENS = original

    def test_old_default_list_gives_the_map_of_a_new_install(self):
        original = rate_oracle_utils.EQUIVALENT_TOKENS
        try:
            config = GlobalTokenConfigMap(usd_equivalent_tokens=["USD"])
            self.assertEqual(DEFAULT_EQUIVALENT_TOKENS, config.equivalent_tokens)
        finally:
            rate_oracle_utils.EQUIVALENT_TOKENS = original

    def test_any_old_usd_equivalent_tokens_list_loads_from_the_config_file(self):
        old_lists = [
            ["USD"],
            ["USD", "USDC"],
            ["USDC"],
            ["USD", "USDT", "USDC", "DAI"],
            ["usd", " usdc.e ", "ETH"],
            [],
            "USD, USDC",
        ]
        original = rate_oracle_utils.EQUIVALENT_TOKENS
        try:
            for old_list in old_lists:
                with self.subTest(usd_equivalent_tokens=old_list), TemporaryDirectory() as temp_dir:
                    config_path = Path(temp_dir) / "conf_client.yml"
                    config_path.write_text(yaml.safe_dump({"global_token": {
                        "global_token_name": "USDT", "usd_equivalent_tokens": old_list}}))
                    with patch.object(config_helpers, "CLIENT_CONFIG_PATH", config_path):
                        config = config_helpers.load_client_config_map_from_file()
                        equivalent_tokens = config.global_token.equivalent_tokens

                        listed = old_list.split(",") if isinstance(old_list, str) else old_list
                        listed = {token.strip().upper() for token in listed}
                        for token in listed:
                            self.assertEqual("USDT", normalize_token_symbol(token))
                        self.assertEqual("USD" in listed, "USD" in equivalent_tokens)
                        # Every other default entry is kept. One whose asset is listed
                        # follows that asset to USDT.
                        for token, asset in DEFAULT_EQUIVALENT_TOKENS.items():
                            if token not in listed and token != "USD":
                                expected = "USDT" if asset in listed else asset
                                self.assertEqual(expected, equivalent_tokens[token])

                        # The file was saved with the new field, and loads again unchanged.
                        saved = yaml.safe_load(config_path.read_text())["global_token"]
                        self.assertNotIn("usd_equivalent_tokens", saved)
                        self.assertEqual(equivalent_tokens, saved["equivalent_tokens"])
                        reloaded = config_helpers.load_client_config_map_from_file()
                        self.assertEqual(equivalent_tokens, reloaded.global_token.equivalent_tokens)
        finally:
            rate_oracle_utils.EQUIVALENT_TOKENS = original

    def test_token_symbols_are_upper_cased_and_the_connector_name_is_not(self):
        original = rate_oracle_utils.EQUIVALENT_TOKENS
        try:
            config = GlobalTokenConfigMap(equivalent_tokens={"usd": "usdt", "hyperliquid:uwld": "wld"})
            self.assertEqual({"USD": "USDT", "hyperliquid:UWLD": "WLD"}, config.equivalent_tokens)
            self.assertEqual("USDT", normalize_token_symbol("USD"))
            self.assertEqual("WLD", normalize_token_symbol("UWLD", "hyperliquid"))

            with self.assertRaises(ValueError) as context:
                GlobalTokenConfigMap(equivalent_tokens={"HYPERLIQUID:UWLD": "WLD"})
            self.assertIn("names an unknown connector: HYPERLIQUID", str(context.exception))
            with self.assertRaises(ValueError) as context:
                GlobalTokenConfigMap(equivalent_tokens={"usd": "USDT", "USD": "USDC"})
            self.assertIn("in a different case", str(context.exception))
        finally:
            rate_oracle_utils.EQUIVALENT_TOKENS = original


class EquivalentTokensConsumersTest(TestCase):

    def setUp(self):
        super().setUp()
        patcher = patch.object(rate_oracle_utils, "EQUIVALENT_TOKENS", dict(DEFAULT_EQUIVALENT_TOKENS))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_interchangeable_tokens_use_the_connector_scope(self):
        self.assertTrue(are_tokens_interchangeable("USOL", "SOL", "hyperliquid", "binance"))
        self.assertFalse(are_tokens_interchangeable("USOL", "SOL", "kucoin", "binance"))
        self.assertTrue(are_tokens_interchangeable("WETH", "ETH"))
        self.assertTrue(are_tokens_interchangeable("USDC", "USDT"))
        self.assertFalse(are_tokens_interchangeable("WLFI", "LFI"))

    def test_a_ticker_shared_by_two_assets_is_not_interchangeable(self):
        self.assertTrue(are_tokens_interchangeable("LUNA", "LUNC", "kraken", "binance"))
        self.assertFalse(are_tokens_interchangeable("LUNA", "LUNA", "kraken", "binance"))
        self.assertFalse(are_tokens_interchangeable("HDX", "HDX", "kraken", "gate_io"))

    def test_require_interchangeable_pairs_uses_the_connector_scope(self):
        require_interchangeable_pairs("maker", "USOL-USDC", "taker", "SOL-USDT",
                                      connector_name="hyperliquid", other_connector_name="binance")
        require_interchangeable_pairs("maker", "USOL-USDC", "taker", "SOL-USDT",
                                      connector_name="hyperliquid_paper_trade",
                                      other_connector_name="binance_paper_trade")
        with self.assertRaises(ValueError) as context:
            require_interchangeable_pairs("maker", "USOL-USDC", "taker", "SOL-USDT",
                                          connector_name="kucoin", other_connector_name="binance")
        self.assertIn("the base assets USOL and SOL are different assets", str(context.exception))

    def test_flat_fee_in_a_scoped_equivalent_token_needs_no_rate_on_its_connector(self):
        fee = AddedToCostTradeFee(flat_fees=[TokenAmount(token="USOL", amount=Decimal("0.01"))])
        rate_source = MagicMock()
        rate_source.get_pair_rate.return_value = None

        fee_amount = fee.fee_amount_in_token(
            trading_pair="USOL-USDC", price=Decimal("60"), order_amount=Decimal("1"), token="SOL",
            rate_source=rate_source, connector_name="hyperliquid")
        self.assertEqual(Decimal("0.01"), fee_amount)
        rate_source.get_pair_rate.assert_not_called()

        # Without the connector the two tokens are different assets and a rate is needed.
        with self.assertRaises(ValueError):
            fee.fee_amount_in_token(
                trading_pair="USOL-USDC", price=Decimal("60"), order_amount=Decimal("1"), token="SOL",
                rate_source=rate_source)

    def test_flat_fee_in_an_unscoped_equivalent_token_needs_no_rate(self):
        fee = AddedToCostTradeFee(flat_fees=[TokenAmount(token="WETH", amount=Decimal("0.01"))])
        rate_source = MagicMock()
        fee_amount = fee.fee_amount_in_token(
            trading_pair="WETH-USDC", price=Decimal("1500"), order_amount=Decimal("1"), token="ETH",
            rate_source=rate_source)
        self.assertEqual(Decimal("0.01"), fee_amount)
        rate_source.get_pair_rate.assert_not_called()

    def test_percent_fee_in_the_base_asset_needs_no_rate(self):
        # Rate sources quote LUNA as Terra 2.0, which would make this fee about 750 times too small.
        rate_source = MagicMock()
        rate_source.get_pair_rate.return_value = Decimal("0.0278")
        for token, connector_name in (("LUNC", "kraken"), ("LUNA", None)):
            fee_amount = AddedToCostTradeFee(percent=Decimal("0.004")).fee_amount_in_token(
                trading_pair="LUNA-USDT", price=Decimal("0.000037"), order_amount=Decimal("1000000"), token=token,
                rate_source=rate_source, connector_name=connector_name)
            self.assertEqual(Decimal("4000"), fee_amount)
        rate_source.get_pair_rate.assert_not_called()
