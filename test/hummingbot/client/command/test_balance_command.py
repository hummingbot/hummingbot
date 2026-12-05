import asyncio
from decimal import Decimal
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from test.mock.mock_cli import CLIMockingAssistant
from typing import Awaitable
from unittest.mock import AsyncMock, MagicMock, patch

from hummingbot.client.config.config_helpers import read_system_configs_from_yml
from hummingbot.client.hummingbot_application import HummingbotApplication
from hummingbot.core.rate_oracle import utils as ro_utils
from hummingbot.user.user_balances import UserBalances


class BalanceCommandTest(IsolatedAsyncioWrapperTestCase):

    @patch("hummingbot.core.utils.trading_pair_fetcher.TradingPairFetcher")
    @patch("hummingbot.core.gateway.gateway_http_client.GatewayHttpClient.start_monitor")
    @patch("hummingbot.client.hummingbot_application.HummingbotApplication.mqtt_start")
    async def asyncSetUp(self, mock_mqtt_start, mock_gateway_start, mock_trading_pair_fetcher):
        await read_system_configs_from_yml()
        self.app = HummingbotApplication()
        self.cli_mock_assistant = CLIMockingAssistant(self.app.app)
        self.cli_mock_assistant.start()

    def tearDown(self) -> None:
        self.cli_mock_assistant.stop()
        super().tearDown()

    @staticmethod
    def get_async_sleep_fn(delay: float):
        async def async_sleep(*_, **__):
            await asyncio.sleep(delay)
        return async_sleep

    async def async_run_with_timeout_coroutine_must_raise_timeout(self, coroutine: Awaitable, timeout: float = 1):
        class DesiredError(Exception):
            pass

        async def run_coro_that_raises(coro: Awaitable):
            try:
                await coro
            except asyncio.TimeoutError:
                raise DesiredError

        try:
            await asyncio.wait_for(run_coro_that_raises(coroutine), timeout)
        except DesiredError:  # the coroutine raised an asyncio.TimeoutError as expected
            raise asyncio.TimeoutError
        except asyncio.TimeoutError:  # the coroutine did not finish on time
            raise RuntimeError

    @patch("hummingbot.user.user_balances.UserBalances.all_balances_all_exchanges")
    async def test_show_balances_handles_network_timeouts(
        self, all_balances_all_exchanges_mock
    ):
        all_balances_all_exchanges_mock.side_effect = self.get_async_sleep_fn(delay=0.02)
        self.app.client_config_map.commands_timeout.other_commands_timeout = Decimal("0.01")

        with self.assertRaises(asyncio.TimeoutError):
            await self.async_run_with_timeout_coroutine_must_raise_timeout(self.app.show_balances())
        self.assertTrue(
            self.cli_mock_assistant.check_log_called_with(
                msg="\nA network error prevented the balances to update. See logs for more details."
            )
        )

    @patch("hummingbot.user.user_balances.UserBalances.all_available_balances_all_exchanges")
    @patch("hummingbot.user.user_balances.UserBalances.all_balances_all_exchanges")
    async def test_show_balances_empty_balances(
        self,
        all_balances_all_exchanges_mock: AsyncMock,
        all_available_balances_all_exchanges_mock: AsyncMock,
    ):
        all_balances_all_exchanges_mock.return_value = {"binance": {}}
        all_available_balances_all_exchanges_mock.return_value = {"binance": {}}

        await (self.app.show_balances())

        self.assertTrue(
            self.cli_mock_assistant.check_log_called_with(msg="\nbinance:")
        )
        self.assertTrue(
            self.cli_mock_assistant.check_log_called_with(msg="You have no balance on this exchange.")
        )
        self.assertTrue(
            self.cli_mock_assistant.check_log_called_with(
                msg=f"\n\nExchanges Total: {self.app.client_config_map.global_token.global_token_symbol} 0    "
            )
        )

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    @patch("hummingbot.user.user_balances.UserBalances.all_available_balances_all_exchanges")
    @patch("hummingbot.user.user_balances.UserBalances.all_balances_all_exchanges")
    async def test_show_balances(
        self,
        all_balances_all_exchanges_mock: AsyncMock,
        all_available_balances_all_exchanges_mock: AsyncMock,
        get_rate_mock: AsyncMock,
    ):
        all_balances_all_exchanges_mock.return_value = {
            "binance": {"BTC": Decimal("10")},
        }
        all_available_balances_all_exchanges_mock.return_value = {
            "binance": {"BTC": Decimal("5")},
        }
        get_rate_mock.return_value = Decimal("2")

        await (self.app.show_balances())

        self.assertTrue(
            self.cli_mock_assistant.check_log_called_with(msg="\nbinance:")
        )
        self.assertTrue(
            self.cli_mock_assistant.check_log_called_with(
                msg=(
                    f"    Asset   Total Total ({self.app.client_config_map.global_token.global_token_symbol}) Allocated"
                    f"\n      BTC 10.0000     20.00       50%"
                )
            )
        )
        self.assertTrue(
            self.cli_mock_assistant.check_log_called_with(
                msg=f"\n  Total: {self.app.client_config_map.global_token.global_token_symbol} 20.00"
            )
        )
        self.assertTrue(
            self.cli_mock_assistant.check_log_called_with(msg="Allocated: 50.00%")
        )
        self.assertTrue(
            self.cli_mock_assistant.check_log_called_with(
                msg=f"\n\nExchanges Total: {self.app.client_config_map.global_token.global_token_symbol} 20    "
            )
        )

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_show_balances_uses_holding_exchange_price_for_shared_ticker(
        self,
        get_rate_mock: AsyncMock,
    ):
        get_rate_mock.return_value = Decimal("354.38")

        kraken_market = MagicMock()
        kraken_market.trading_pair_symbol_map = AsyncMock(return_value={"HDXUSD": "HDX-USD"})
        kraken_market.get_last_traded_prices = AsyncMock(return_value={"HDX-USD": 0.006})
        UserBalances.instance()._markets["kraken"] = kraken_market
        try:
            df, allocated = await self.app.exchange_balances_extra_df(
                "kraken",
                {"HDX": Decimal("272.2567")},
                {"HDX": Decimal("272.2567")},
            )
        finally:
            UserBalances.instance()._markets.pop("kraken", None)

        self.assertAlmostEqual(float(df["sum_not_for_show"].iloc[0]), 272.2567 * 0.006, places=4)
        self.assertEqual(allocated, Decimal("0"))
        get_rate_mock.assert_not_called()

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_exchange_balances_prices_shared_ticker_independently_per_venue_and_fallbacks(
        self,
        get_rate_mock: AsyncMock,
    ):
        async def fake_oracle_rate(base_token: str):
            if base_token == "EUR":
                return Decimal("1.10")
            if base_token == "UNLISTED":
                return Decimal("2.50")
            return Decimal("354.38")

        get_rate_mock.side_effect = fake_oracle_rate

        kraken_market = MagicMock()
        kraken_market.trading_pair_symbol_map = AsyncMock(
            return_value={"HDXEUR": "HDX-EUR"}
        )
        kraken_market.get_last_traded_prices = AsyncMock(
            return_value={"HDX-EUR": 0.005}
        )

        gate_market = MagicMock()
        gate_market.trading_pair_symbol_map = AsyncMock(
            return_value={"HDX_USDT": "HDX-USDT"}
        )
        gate_market.get_last_traded_prices = AsyncMock(
            return_value={"HDX-USDT": 354.38}
        )

        UserBalances.instance()._markets["kraken"] = kraken_market
        UserBalances.instance()._markets["gate_io"] = gate_market
        try:
            df_kraken, _ = await self.app.exchange_balances_extra_df(
                "kraken",
                {"HDX": Decimal("100"), "UNLISTED": Decimal("4")},
                {"HDX": Decimal("100"), "UNLISTED": Decimal("4")},
            )
            df_gate, _ = await self.app.exchange_balances_extra_df(
                "gate_io",
                {"HDX": Decimal("1")},
                {"HDX": Decimal("1")},
            )
        finally:
            UserBalances.instance()._markets.pop("kraken", None)
            UserBalances.instance()._markets.pop("gate_io", None)

        kraken_by_asset = dict(zip(df_kraken["Asset"], df_kraken["sum_not_for_show"]))
        self.assertEqual(kraken_by_asset["HDX"], Decimal("0.5500"))
        self.assertEqual(kraken_by_asset["UNLISTED"], Decimal("10.00"))
        self.assertEqual(df_gate["sum_not_for_show"].iloc[0], Decimal("354.38"))

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_listed_token_with_missing_or_nan_price_does_not_fallback_to_colliding_global_ticker(
        self,
        get_rate_mock: AsyncMock,
    ):
        async def fake_oracle_rate(base_token: str):
            if base_token == "EUR":
                raise RuntimeError("oracle temporary error")
            return Decimal("354.38")

        get_rate_mock.side_effect = fake_oracle_rate

        kraken_market = MagicMock()
        kraken_market.trading_pair_symbol_map = AsyncMock(
            return_value={
                "HDXUSD": "HDX-USD",
                "BADNAN": "BAD-USDT",
                "EURTOK": "EURTOK-EUR",
                "GOODUSD": "GOOD-USDT",
            }
        )
        kraken_market.get_last_traded_prices = AsyncMock(
            return_value={
                "HDX-USD": None,
                "BAD-USDT": float("nan"),
                "EURTOK-EUR": 2.0,
                "GOOD-USDT": 1.25,
            }
        )
        UserBalances.instance()._markets["kraken"] = kraken_market
        try:
            df, _ = await self.app.exchange_balances_extra_df(
                "kraken",
                {
                    "HDX": Decimal("100"),
                    "BAD": Decimal("50"),
                    "EURTOK": Decimal("10"),
                    "GOOD": Decimal("8"),
                },
                {},
            )
        finally:
            UserBalances.instance()._markets.pop("kraken", None)

        by_asset = dict(zip(df["Asset"], df["sum_not_for_show"]))
        self.assertEqual(by_asset["HDX"], Decimal("0"))
        self.assertEqual(by_asset["BAD"], Decimal("0"))
        self.assertEqual(by_asset["EURTOK"], Decimal("0"))
        self.assertEqual(by_asset["GOOD"], Decimal("10.00"))

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_batch_price_error_retries_per_pair_and_preserves_valid_holdings(
        self,
        get_rate_mock: AsyncMock,
    ):
        get_rate_mock.return_value = Decimal("354.38")

        async def flaky_last_prices(trading_pairs):
            if len(trading_pairs) > 1 or trading_pairs == ["HDX-USD"]:
                raise RuntimeError("broken market ticker endpoint")
            return {"BTC-USDT": 65000.0}

        kraken_market = MagicMock()
        kraken_market.trading_pair_symbol_map = AsyncMock(
            return_value={"HDXUSD": "HDX-USD", "BTCUSDT": "BTC-USDT"}
        )
        kraken_market.get_last_traded_prices = AsyncMock(side_effect=flaky_last_prices)
        UserBalances.instance()._markets["kraken"] = kraken_market
        try:
            df, _ = await self.app.exchange_balances_extra_df(
                "kraken",
                {"HDX": Decimal("100"), "BTC": Decimal("0.5")},
                {},
            )
        finally:
            UserBalances.instance()._markets.pop("kraken", None)

        by_asset = dict(zip(df["Asset"], df["sum_not_for_show"]))
        self.assertEqual(by_asset["HDX"], Decimal("0"))
        self.assertEqual(by_asset["BTC"], Decimal("32500.0"))
        get_rate_mock.assert_not_called()

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_reverse_pair_usdc_depeg_and_symbol_map_failure_fallback(
        self,
        get_rate_mock: AsyncMock,
    ):
        get_rate_mock.return_value = Decimal("1.0")

        venue_a = MagicMock()
        venue_a.trading_pair_symbol_map = AsyncMock(
            return_value={"USDTUSD": "USDT-USD", "USDCUSD": "USDC-USD", "USDCEUR": "USDC-EUR"}
        )

        async def timeout_batch_then_ok(trading_pairs):
            if len(trading_pairs) > 1:
                raise asyncio.TimeoutError()
            return {"USDT-USD": 0.998, "USDC-USD": 0.88}.get(trading_pairs[0]) and {
                trading_pairs[0]: {"USDT-USD": 0.998, "USDC-USD": 0.88}[trading_pairs[0]]
            }

        venue_a.get_last_traded_prices = AsyncMock(side_effect=timeout_batch_then_ok)

        broken_venue = MagicMock()
        broken_venue.trading_pair_symbol_map = AsyncMock(side_effect=asyncio.TimeoutError())
        broken_venue.get_last_traded_prices = AsyncMock()

        orig_eq = list(ro_utils.USD_EQUIVALENT_TOKENS)
        ro_utils.USD_EQUIVALENT_TOKENS = ["USD", "USDC"]
        UserBalances.instance()._markets["kraken"] = venue_a
        UserBalances.instance()._markets["gate_io"] = broken_venue
        try:
            df_a, _ = await self.app.exchange_balances_extra_df(
                "kraken",
                {"USD": Decimal("100"), "USDC": Decimal("100")},
                {},
            )
            df_broken, _ = await self.app.exchange_balances_extra_df(
                "gate_io",
                {"BTC": Decimal("2")},
                {},
            )
        finally:
            ro_utils.USD_EQUIVALENT_TOKENS = orig_eq
            UserBalances.instance()._markets.pop("kraken", None)
            UserBalances.instance()._markets.pop("gate_io", None)

        by_asset = dict(zip(df_a["Asset"], df_a["sum_not_for_show"]))
        self.assertAlmostEqual(float(by_asset["USD"]), 100.0 / 0.998, places=3)
        self.assertEqual(by_asset["USDC"], Decimal("88.00"))
        self.assertEqual(df_broken["sum_not_for_show"].iloc[0], Decimal("2.0"))
