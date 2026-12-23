import asyncio
from decimal import Decimal
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from test.mock.mock_cli import CLIMockingAssistant
from types import SimpleNamespace
from typing import Awaitable
from unittest.mock import AsyncMock, MagicMock, patch

from hummingbot.client.config.config_helpers import read_system_configs_from_yml
from hummingbot.client.hummingbot_application import HummingbotApplication
from hummingbot.core.rate_oracle import utils as ro_utils
from hummingbot.core.rate_oracle.rate_oracle import RateOracle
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
        oracle = RateOracle.get_instance()
        self._original_oracle_source = oracle.source
        self._original_oracle_quote = oracle.quote_token
        self._original_usd_eq = list(ro_utils.USD_EQUIVALENT_TOKENS)
        self._original_markets = dict(UserBalances.instance()._markets)

    def tearDown(self) -> None:
        oracle = RateOracle.get_instance()
        oracle.source = self._original_oracle_source
        oracle.quote_token = self._original_oracle_quote
        ro_utils.USD_EQUIVALENT_TOKENS = self._original_usd_eq
        UserBalances.instance()._markets = self._original_markets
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
    async def test_kraken_fiat_crypto_and_shared_ticker_integration(
        self,
        get_rate_mock: AsyncMock,
    ):
        RateOracle.get_instance().source = SimpleNamespace(name="binance")
        RateOracle.get_instance().quote_token = "USDT"
        ro_utils.USD_EQUIVALENT_TOKENS = ["USD"]

        async def fake_oracle_rate(base_token: str):
            return {
                "USD": Decimal("1.0"),
                "EUR": Decimal("1.07"),
                "USDT": Decimal("1.0"),
                "HDX": Decimal("354.38"),
            }.get(base_token)

        get_rate_mock.side_effect = fake_oracle_rate

        kraken_market = MagicMock()
        kraken_market.trading_pair_symbol_map = AsyncMock(
            return_value={
                "USDAED": "USD-AED",
                "EURAUD": "EUR-AUD",
                "EURUSD": "EUR-USD",
                "GBPUSD": "GBP-USD",
                "USDTGBP": "USDT-GBP",
                "SOLUSDT": "SOL-USDT",
                "HDXUSD": "HDX-USD",
                "HDXEUR": "HDX-EUR",
            }
        )
        kraken_market.get_last_traded_prices = AsyncMock(
            return_value={
                "USDT-GBP": 0.78,
                "SOL-USDT": 58.5,
                "HDX-USD": 0.006,
            }
        )
        UserBalances.instance()._markets["kraken"] = kraken_market

        df, allocated = await self.app.exchange_balances_extra_df(
            "kraken",
            {
                "USD": Decimal("100"),
                "EUR": Decimal("100"),
                "GBP": Decimal("100"),
                "SOL": Decimal("10"),
                "HDX": Decimal("272.2567"),
            },
            {
                "USD": Decimal("100"),
                "EUR": Decimal("100"),
                "GBP": Decimal("100"),
                "SOL": Decimal("10"),
                "HDX": Decimal("272.2567"),
            },
        )

        by_asset = dict(zip(df["Asset"], df["sum_not_for_show"]))
        self.assertEqual(by_asset["USD"], Decimal("100.0"))
        self.assertEqual(by_asset["EUR"], Decimal("107.00"))
        self.assertAlmostEqual(float(by_asset["GBP"]), 100.0 / 0.78, places=4)
        self.assertEqual(by_asset["SOL"], Decimal("585.0"))
        self.assertAlmostEqual(float(by_asset["HDX"]), 272.2567 * 0.006, places=4)
        self.assertEqual(allocated, Decimal("0"))
        queried = [c.kwargs["base_token"] for c in get_rate_mock.call_args_list]
        self.assertNotIn("HDX", queried)

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    @patch("hummingbot.user.user_balances.UserBalances.all_available_balances_all_exchanges")
    @patch("hummingbot.user.user_balances.UserBalances.all_balances_all_exchanges")
    async def test_listed_unpriced_token_shows_unpriced_and_excluded_from_totals(
        self,
        all_balances_mock: AsyncMock,
        all_available_mock: AsyncMock,
        get_rate_mock: AsyncMock,
    ):
        RateOracle.get_instance().source = SimpleNamespace(name="gate_io")
        RateOracle.get_instance().quote_token = "USDT"
        get_rate_mock.side_effect = lambda base_token: (
            Decimal("1.0") if base_token == "USD" else Decimal("354.38")
        )

        kraken_market = MagicMock()
        kraken_market.trading_pair_symbol_map = AsyncMock(
            return_value={"HDXUSD": "HDX-USD", "HDXEUR": "HDX-EUR", "SOLUSDT": "SOL-USDT"}
        )
        kraken_market.get_last_traded_prices = AsyncMock(
            return_value={"HDX-USD": 0.0, "HDX-EUR": 0.0, "SOL-USDT": 50.0}
        )
        UserBalances.instance()._markets["kraken"] = kraken_market

        all_balances_mock.return_value = {
            "kraken": {"HDX": Decimal("272.2567"), "SOL": Decimal("2")},
        }
        all_available_mock.return_value = {
            "kraken": {"HDX": Decimal("136.12835"), "SOL": Decimal("1")},
        }

        await self.app.show_balances()

        sym = self.app.client_config_map.global_token.global_token_symbol
        self.assertTrue(
            self.cli_mock_assistant.check_log_called_with(
                msg=(
                    f"    Asset    Total Total ({sym}) Allocated\n"
                    "      HDX 272.2567  unpriced       50%\n"
                    "      SOL   2.0000       100       50%"
                )
            )
        )
        self.assertTrue(self.cli_mock_assistant.check_log_called_with(msg=f"\n  Total: {sym} 100"))
        self.assertTrue(self.cli_mock_assistant.check_log_called_with(msg="Allocated: 50.00%"))
        self.assertTrue(self.cli_mock_assistant.check_log_called_with(msg=f"\n\nExchanges Total: {sym} 100    "))
        queried = [c.kwargs["base_token"] for c in get_rate_mock.call_args_list]
        self.assertNotIn("HDX", queried)

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    @patch("hummingbot.user.user_balances.UserBalances.all_available_balances_all_exchanges")
    @patch("hummingbot.user.user_balances.UserBalances.all_balances_all_exchanges")
    async def test_all_unpriced_exchange_displays_unpriced_and_zero_totals_without_error(
        self,
        all_balances_mock: AsyncMock,
        all_available_mock: AsyncMock,
        get_rate_mock: AsyncMock,
    ):
        RateOracle.get_instance().source = SimpleNamespace(name="gate_io")
        get_rate_mock.return_value = Decimal("1.0")

        kraken_market = MagicMock()
        kraken_market.trading_pair_symbol_map = AsyncMock(return_value={"HDXUSD": "HDX-USD"})
        kraken_market.get_last_traded_prices = AsyncMock(return_value={"HDX-USD": 0.0})
        UserBalances.instance()._markets["kraken"] = kraken_market

        all_balances_mock.return_value = {"kraken": {"HDX": Decimal("100")}}
        all_available_mock.return_value = {"kraken": {"HDX": Decimal("50")}}

        await self.app.show_balances()

        sym = self.app.client_config_map.global_token.global_token_symbol
        self.assertTrue(
            self.cli_mock_assistant.check_log_called_with(
                msg=(
                    f"    Asset    Total Total ({sym}) Allocated\n"
                    "      HDX 100.0000  unpriced       50%"
                )
            )
        )
        self.assertTrue(self.cli_mock_assistant.check_log_called_with(msg=f"\n  Total: {sym} 0"))
        self.assertTrue(self.cli_mock_assistant.check_log_called_with(msg="Allocated: 0.00%"))
        self.assertTrue(self.cli_mock_assistant.check_log_called_with(msg=f"\n\nExchanges Total: {sym} 0    "))

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_unlisted_missing_oracle_rate_shows_unpriced_while_gateway_zero_shows_zero(
        self,
        get_rate_mock: AsyncMock,
    ):
        get_rate_mock.return_value = None
        sym = self.app.client_config_map.global_token.global_token_symbol
        total_col = f"Total ({sym})"

        cex_df, cex_alloc = await self.app.exchange_balances_extra_df(
            "binance", {"MYSTERY": Decimal("5")}, {}
        )
        self.assertEqual(cex_df[total_col].iloc[0], "unpriced")
        self.assertEqual(cex_df["sum_not_for_show"].iloc[0], Decimal("0"))
        self.assertEqual(cex_alloc, Decimal("0"))
        get_rate_mock.reset_mock()

        gateway_conn = MagicMock()
        gateway_conn.uses_gateway_generic_connector.return_value = True
        with patch(
            "hummingbot.client.command.balance_command.AllConnectorSettings.get_connector_settings",
            return_value={"uniswap_ethereum_mainnet": gateway_conn},
        ):
            gw_df, gw_alloc = await self.app.exchange_balances_extra_df(
                "uniswap_ethereum_mainnet", {"ZERO": Decimal("0")}, {}
            )
        self.assertEqual(gw_df[total_col].iloc[0], Decimal("0"))
        self.assertEqual(gw_alloc, Decimal("0"))
        get_rate_mock.assert_not_called()

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_ticker_timeout_marks_listed_token_unpriced_without_oracle_fallback(
        self,
        get_rate_mock: AsyncMock,
    ):
        RateOracle.get_instance().source = SimpleNamespace(name="gate_io")
        RateOracle.get_instance().quote_token = "USDT"
        get_rate_mock.return_value = Decimal("354.38")

        kraken_market = MagicMock()
        kraken_market.trading_pair_symbol_map = AsyncMock(return_value={"HDXUSDT": "HDX-USDT"})
        kraken_market.get_last_traded_prices = AsyncMock(side_effect=asyncio.TimeoutError())
        UserBalances.instance()._markets["kraken"] = kraken_market

        df, alloc = await self.app.exchange_balances_extra_df(
            "kraken", {"HDX": Decimal("272.2567")}, {"HDX": Decimal("272.2567")}
        )

        sym = self.app.client_config_map.global_token.global_token_symbol
        self.assertEqual(df[f"Total ({sym})"].iloc[0], "unpriced")
        self.assertEqual(df["sum_not_for_show"].iloc[0], Decimal("0"))
        self.assertEqual(alloc, Decimal("0"))
        get_rate_mock.assert_not_called()

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_symbol_map_failure_shows_unpriced_without_oracle_fallback(
        self,
        get_rate_mock: AsyncMock,
    ):
        RateOracle.get_instance().source = SimpleNamespace(name="gate_io")
        RateOracle.get_instance().quote_token = "USDT"
        get_rate_mock.side_effect = lambda base_token: (
            Decimal("1.0") if base_token == "USDT" else Decimal("354.38")
        )

        kraken_market = MagicMock()
        kraken_market.trading_pair_symbol_map = AsyncMock(side_effect=asyncio.TimeoutError())
        kraken_market.get_last_traded_prices = AsyncMock()
        UserBalances.instance()._markets["kraken"] = kraken_market

        df, alloc = await self.app.exchange_balances_extra_df(
            "kraken",
            {"HDX": Decimal("272.2567"), "USDT": Decimal("50")},
            {"HDX": Decimal("272.2567"), "USDT": Decimal("50")},
        )

        sym = self.app.client_config_map.global_token.global_token_symbol
        by_asset = dict(zip(df["Asset"], df[f"Total ({sym})"]))
        self.assertEqual(by_asset["HDX"], "unpriced")
        self.assertEqual(by_asset["USDT"], Decimal("50"))
        self.assertEqual(df["sum_not_for_show"].sum(), Decimal("50"))
        self.assertEqual(alloc, Decimal("0"))
        queried = [c.kwargs["base_token"] for c in get_rate_mock.call_args_list]
        self.assertNotIn("HDX", queried)

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    @patch("hummingbot.user.user_balances.UserBalances.duplicate_account_sources")
    @patch("hummingbot.user.user_balances.UserBalances.all_available_balances_all_exchanges")
    @patch("hummingbot.user.user_balances.UserBalances.all_balances_all_exchanges")
    async def test_show_balances_multiple_exchanges_preserve_order_and_dedupe_accounts(
        self,
        all_balances_mock: AsyncMock,
        all_available_mock: AsyncMock,
        duplicate_sources_mock: MagicMock,
        get_rate_mock: AsyncMock,
    ):
        get_rate_mock.return_value = Decimal("1.0")
        all_balances_mock.return_value = {
            "kraken": {"USDT": Decimal("100")},
            "bitget": {"USDT": Decimal("50")},
            "bitget_perpetual": {"USDT": Decimal("50")},
        }
        all_available_mock.return_value = {
            "kraken": {"USDT": Decimal("100")},
            "bitget": {"USDT": Decimal("50")},
            "bitget_perpetual": {"USDT": Decimal("50")},
        }
        duplicate_sources_mock.return_value = {"bitget_perpetual": "bitget"}

        await self.app.show_balances()

        logged = list(self.cli_mock_assistant._log_calls)
        idx_kraken = logged.index("\nkraken:")
        idx_bitget = logged.index("\nbitget:")
        idx_bitget_perp = logged.index("\nbitget_perpetual:")
        self.assertLess(idx_kraken, idx_bitget)
        self.assertLess(idx_bitget, idx_bitget_perp)
        sym = self.app.client_config_map.global_token.global_token_symbol
        self.assertIn("This is the same exchange account as bitget, so it is not added to the total again.", logged)
        self.assertIn(f"\n\nExchanges Total: {sym} 150    ", logged)
