import asyncio
from decimal import Decimal
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from hummingbot.core.rate_oracle import utils as ro_utils
from hummingbot.core.rate_oracle.rate_oracle import RateOracle
from hummingbot.user.user_balances import UserBalances


class UserBalancesExchangeRatesTests(IsolatedAsyncioWrapperTestCase):

    def setUp(self) -> None:
        super().setUp()
        self.user_balances = UserBalances.instance()
        self._original_markets = self.user_balances._markets
        self.user_balances._markets = {}
        oracle = RateOracle.get_instance()
        self._original_source = oracle.source
        self._original_quote = oracle.quote_token
        self._original_usd_eq = list(ro_utils.USD_EQUIVALENT_TOKENS)
        oracle.source = SimpleNamespace(name="binance")
        oracle.quote_token = "USDT"
        ro_utils.USD_EQUIVALENT_TOKENS = ["USD"]

    def tearDown(self) -> None:
        oracle = RateOracle.get_instance()
        oracle.source = self._original_source
        oracle.quote_token = self._original_quote
        ro_utils.USD_EQUIVALENT_TOKENS = self._original_usd_eq
        self.user_balances._markets = self._original_markets
        super().tearDown()

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_shared_ticker_priced_independently_per_venue_without_oracle_hdx_lookup(
        self,
        get_rate_mock: AsyncMock,
    ):
        async def fake_oracle_rate(base_token: str):
            if base_token == "EUR":
                return Decimal("1.10")
            return Decimal("354.38")

        get_rate_mock.side_effect = fake_oracle_rate

        kraken_market = MagicMock()
        kraken_market.trading_pair_symbol_map = AsyncMock(return_value={"HDXEUR": "HDX-EUR"})
        kraken_market.get_last_traded_prices = AsyncMock(return_value={"HDX-EUR": 0.005})

        gate_market = MagicMock()
        gate_market.trading_pair_symbol_map = AsyncMock(return_value={"HDX_USDT": "HDX-USDT"})
        gate_market.get_last_traded_prices = AsyncMock(return_value={"HDX-USDT": 354.38})

        self.user_balances._markets = {"kraken": kraken_market, "gate_io": gate_market}

        kraken_rates = await self.user_balances.exchange_rates("kraken", ["HDX", "UNLISTED"], timeout=5.0)
        gate_rates = await self.user_balances.exchange_rates("gate_io", ["HDX"], timeout=5.0)

        self.assertEqual(kraken_rates, {"HDX": Decimal("0.005500"), "UNLISTED": None})
        self.assertEqual(gate_rates, {"HDX": Decimal("354.38")})
        queried_tokens = [c.kwargs["base_token"] for c in get_rate_mock.call_args_list]
        self.assertNotIn("HDX", queried_tokens)
        self.assertNotIn("USDT", queried_tokens)

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_common_quotes_delegated_to_oracle_and_gbp_resolved_via_wave0_reverse_pair(
        self,
        get_rate_mock: AsyncMock,
    ):
        get_rate_mock.return_value = Decimal("1.0")
        waves_called = []

        kraken_market = MagicMock()
        kraken_market.trading_pair_symbol_map = AsyncMock(
            return_value={
                "USDAED": "USD-AED",
                "EURAUD": "EUR-AUD",
                "USDTGBP": "USDT-GBP",
                "XBTUSDT": "BTC-USDT",
                "SOLUSDT": "SOL-USDT",
            }
        )

        async def kraken_prices(trading_pairs):
            waves_called.append(list(trading_pairs))
            return {"USDT-GBP": 0.7838, "SOL-USDT": 58.5}

        kraken_market.get_last_traded_prices = AsyncMock(side_effect=kraken_prices)
        self.user_balances._markets = {"kraken": kraken_market}

        rates = await self.user_balances.exchange_rates(
            "kraken",
            ["USD", "EUR", "BTC", "ETH", "USDT", "USDC", "GBP", "SOL"],
            timeout=5.0,
        )

        for quote_asset in ("USD", "EUR", "BTC", "ETH", "USDT", "USDC"):
            self.assertNotIn(quote_asset, rates)
        self.assertAlmostEqual(float(rates["GBP"]), 1.0 / 0.7838, places=6)
        self.assertEqual(rates["SOL"], Decimal("58.5"))
        self.assertEqual(len(waves_called), 1)
        self.assertEqual(set(waves_called[0]), {"USDT-GBP", "SOL-USDT"})
        self.assertNotIn("USD-AED", waves_called[0])
        self.assertNotIn("EUR-AUD", waves_called[0])

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_common_quote_missing_from_oracle_falls_back_to_holding_venue(
        self,
        get_rate_mock: AsyncMock,
    ):
        RateOracle.get_instance().source = SimpleNamespace(name="gate_io")
        RateOracle.get_instance().quote_token = "USDT"

        async def gate_io_oracle_rate(base_token: str):
            # GateIoRateSource has no EUR-USDT market, so EUR returns None while USD/BTC/ETH resolve.
            return None if base_token == "EUR" else Decimal("1.0")

        get_rate_mock.side_effect = gate_io_oracle_rate
        requested_pairs = []

        kraken_market = MagicMock()
        kraken_market.trading_pair_symbol_map = AsyncMock(
            return_value={
                "USDTEUR": "USDT-EUR",
                "EURUSD": "EUR-USD",
                "XXBTZUSD": "BTC-USD",
            }
        )

        async def kraken_prices(trading_pairs):
            requested_pairs.extend(trading_pairs)
            return {"USDT-EUR": 0.9090909091, "EUR-USD": 1.12}

        kraken_market.get_last_traded_prices = AsyncMock(side_effect=kraken_prices)
        self.user_balances._markets = {"kraken": kraken_market}

        rates = await self.user_balances.exchange_rates(
            "kraken", ["USD", "EUR", "BTC", "ETH", "USDT", "USDC"], timeout=5.0
        )

        for quote_asset in ("USD", "BTC", "ETH", "USDT", "USDC"):
            self.assertNotIn(quote_asset, rates)
        self.assertAlmostEqual(float(rates["EUR"]), 1.10, places=4)
        self.assertNotIn("EUR-EUR", requested_pairs)
        self.assertIn("USDT-EUR", requested_pairs)

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_listed_zero_nan_or_failed_bridge_maps_to_none_blocking_colliding_fallback(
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
                "BADUSDT": "BAD-USDT",
                "EURTOKEUR": "EURTOK-EUR",
                "GOODUSDT": "GOOD-USDT",
            }
        )
        kraken_market.get_last_traded_prices = AsyncMock(
            return_value={
                "HDX-USD": 0.0,
                "BAD-USDT": float("nan"),
                "EURTOK-EUR": 2.0,
                "GOOD-USDT": 1.25,
            }
        )
        self.user_balances._markets = {"kraken": kraken_market}

        rates = await self.user_balances.exchange_rates(
            "kraken", ["HDX", "BAD", "EURTOK", "GOOD"], timeout=5.0
        )

        self.assertIsNone(rates["HDX"])
        self.assertIsNone(rates["BAD"])
        self.assertIsNone(rates["EURTOK"])
        self.assertEqual(rates["GOOD"], Decimal("1.25"))

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_same_venue_and_all_common_quotes_make_zero_connector_calls(
        self,
        get_rate_mock: AsyncMock,
    ):
        get_rate_mock.return_value = Decimal("100.0")
        gate_market = MagicMock()
        gate_market.trading_pair_symbol_map = AsyncMock()
        gate_market.get_last_traded_prices = AsyncMock()

        kraken_market = MagicMock()
        kraken_market.trading_pair_symbol_map = AsyncMock()
        kraken_market.get_last_traded_prices = AsyncMock()

        RateOracle.get_instance().source = SimpleNamespace(name="gate_io")
        self.user_balances._markets = {"gate_io": gate_market, "kraken": kraken_market}

        gate_rates = await self.user_balances.exchange_rates("gate_io", ["HDX", "GT"], timeout=5.0)
        kraken_rates = await self.user_balances.exchange_rates(
            "kraken", ["USD", "EUR", "BTC", "ETH", "USDT", "USDC"], timeout=5.0
        )

        self.assertEqual(gate_rates, {})
        self.assertEqual(kraken_rates, {})
        gate_market.trading_pair_symbol_map.assert_not_called()
        gate_market.get_last_traded_prices.assert_not_called()
        kraken_market.trading_pair_symbol_map.assert_not_called()
        kraken_market.get_last_traded_prices.assert_not_called()

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_bulk_single_call_resolution_and_failure_returns_none_without_retry_storm(
        self,
        get_rate_mock: AsyncMock,
    ):
        get_rate_mock.side_effect = lambda base_token: (
            Decimal("1.00") if base_token in ("USD", "USDC", "EUR") else Decimal("999.00")
        )

        kraken_market = MagicMock()
        kraken_market.trading_pair_symbol_map = AsyncMock(
            return_value={
                "HDXUSD": "HDX-USD",
                "HDXEUR": "HDX-EUR",
                "SOLUSDT": "SOL-USDT",
            }
        )
        kraken_calls = []

        async def kraken_prices(trading_pairs):
            kraken_calls.append(list(trading_pairs))
            return {"HDX-USD": 0.0, "HDX-EUR": 0.005, "SOL-USDT": 50.0, "UNASKED-USDT": 123.0}

        kraken_market.get_last_traded_prices = AsyncMock(side_effect=kraken_prices)

        okx_market = MagicMock()
        okx_market.trading_pair_symbol_map = AsyncMock(
            return_value={
                "FOO-USDT": "FOO-USDT",
                "FOO-USDC": "FOO-USDC",
                "SOLO-USDT": "SOLO-USDT",
                "SOLO-USDC": "SOLO-USDC",
                "BAR-USDC": "BAR-USDC",
            }
        )
        okx_calls = []

        async def okx_prices(trading_pairs):
            okx_calls.append(list(trading_pairs))
            raise RuntimeError("429 Too many requests")

        okx_market.get_last_traded_prices = AsyncMock(side_effect=okx_prices)
        self.user_balances._markets = {"kraken": kraken_market, "okx": okx_market}

        kraken_rates = await self.user_balances.exchange_rates("kraken", ["HDX", "SOL"], timeout=5.0)
        okx_rates = await self.user_balances.exchange_rates("okx", ["FOO", "SOLO"], timeout=5.0)

        # Kraken resolves fallback HDX-EUR and SOL-USDT in a single bulk call.
        self.assertEqual(len(kraken_calls), 1)
        self.assertEqual(kraken_rates, {"HDX": Decimal("0.005"), "SOL": Decimal("50.0")})
        # Bulk failure must NOT fan out into a per-pair retry storm; tokens fail closed as None.
        self.assertEqual(len(okx_calls), 1)
        self.assertEqual(len(okx_calls[0]), 4)
        self.assertEqual(okx_rates, {"FOO": None, "SOLO": None})
        self.assertNotIn("BAR", okx_rates)

    async def test_xrpl_is_excluded_from_venue_pricing(self):
        xrpl_market = MagicMock()
        xrpl_market.trading_pair_symbol_map = AsyncMock()
        xrpl_market.get_last_traded_prices = AsyncMock()
        self.user_balances._markets = {"xrpl": xrpl_market}

        rates = await self.user_balances.exchange_rates("xrpl", ["XRP", "SOLO"], timeout=5.0)

        self.assertEqual(rates, {})
        xrpl_market.trading_pair_symbol_map.assert_not_called()
        xrpl_market.get_last_traded_prices.assert_not_called()

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_ticker_timeout_and_symbol_map_failure_fail_closed_while_exotic_only_falls_back(
        self,
        get_rate_mock: AsyncMock,
    ):
        get_rate_mock.return_value = Decimal("1.0")

        timeout_market = MagicMock()
        timeout_market.trading_pair_symbol_map = AsyncMock(
            return_value={"HDX-USDT": "HDX-USDT", "TOK-AUD": "TOK-AUD"}
        )
        timeout_market.get_last_traded_prices = AsyncMock(side_effect=asyncio.TimeoutError())

        broken_smap_market = MagicMock()
        broken_smap_market.trading_pair_symbol_map = AsyncMock(side_effect=asyncio.TimeoutError())
        broken_smap_market.get_last_traded_prices = AsyncMock()

        empty_smap_market = MagicMock()
        empty_smap_market.trading_pair_symbol_map = AsyncMock(return_value={})
        empty_smap_market.get_last_traded_prices = AsyncMock()

        self.user_balances._markets = {
            "kraken": timeout_market,
            "gate_io": broken_smap_market,
            "bybit": empty_smap_market,
        }

        timeout_rates = await self.user_balances.exchange_rates(
            "kraken", ["HDX", "TOK", "DELISTED"], timeout=5.0
        )
        smap_err_rates = await self.user_balances.exchange_rates("gate_io", ["HDX", "USDT", "USD"], timeout=5.0)
        smap_empty_rates = await self.user_balances.exchange_rates("bybit", ["HDX", "USD"], timeout=5.0)

        self.assertIn("HDX", timeout_rates)
        self.assertIsNone(timeout_rates["HDX"])
        self.assertIsNone(timeout_rates["DELISTED"])
        self.assertNotIn("TOK", timeout_rates)
        self.assertEqual(smap_err_rates, {"HDX": None})
        self.assertEqual(smap_empty_rates, {"HDX": None})

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_per_pair_connector_preserves_partial_results_on_timeout_and_avoids_request_amplification(
        self,
        get_rate_mock: AsyncMock,
    ):
        get_rate_mock.return_value = Decimal("1.0")

        many_smap = {}
        many_tokens = []
        for i in range(60):
            tok = f"TOK{i}"
            many_tokens.append(tok)
            many_smap[f"{tok}_USDT"] = f"{tok}-USDT"
            many_smap[f"{tok}_USDC"] = f"{tok}-USDC"

        scale_calls = []
        in_flight = 0
        max_in_flight = 0

        async def scale_prices(trading_pairs):
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            try:
                scale_calls.append(list(trading_pairs))
                await asyncio.sleep(0.005)
                if trading_pairs == ["TOK7-USDT"]:
                    raise RuntimeError("transient single ticker error")
                return {trading_pairs[0]: float(int(trading_pairs[0].split("-")[0][3:]) + 1)}
            finally:
                in_flight -= 1

        gate_market = MagicMock()
        gate_market.trading_pair_symbol_map = AsyncMock(return_value=many_smap)
        gate_market.get_last_traded_prices = AsyncMock(side_effect=scale_prices)

        hang_market = MagicMock()
        hang_market.trading_pair_symbol_map = AsyncMock(
            return_value={
                "FAST1_USDT": "FAST1-USDT",
                "FAST2_USDT": "FAST2-USDT",
                "AAA_USDT": "AAA-USDT",
                "AAA_USDC": "AAA-USDC",
                "HANG_USDT": "HANG-USDT",
            }
        )

        async def partial_prices(trading_pairs):
            pair = trading_pairs[0]
            if pair == "HANG-USDT":
                await asyncio.sleep(5.0)
                return {pair: 99.0}
            await asyncio.sleep(0.005)
            values = {
                "FAST1-USDT": 10.0,
                "FAST2-USDT": 20.0,
                "AAA-USDT": 0.0,
                "AAA-USDC": 5.0,
            }
            return {pair: values[pair]}

        hang_market.get_last_traded_prices = AsyncMock(side_effect=partial_prices)
        self.user_balances._markets = {"gate_io": gate_market, "bybit": hang_market}

        scaled_rates = await self.user_balances.exchange_rates("gate_io", many_tokens, timeout=5.0)
        partial_rates = await self.user_balances.exchange_rates(
            "bybit", ["FAST1", "FAST2", "AAA", "HANG"], timeout=0.15
        )

        # 60 primary per-pair calls + 1 TOK7 fallback retry = 61 calls, capped by Semaphore(10).
        self.assertEqual(len(scale_calls), 61)
        self.assertTrue(all(len(c) == 1 for c in scale_calls))
        self.assertGreater(max_in_flight, 1)
        self.assertLessEqual(max_in_flight, UserBalances._MAX_CONCURRENT_PRICE_REQUESTS)
        self.assertEqual(len(scaled_rates), 60)
        self.assertEqual(scaled_rates["TOK7"], Decimal("8.0"))
        # Hanging ticker does not block fast tokens or AAA moving to its alternate AAA-USDC pair.
        self.assertEqual(partial_rates["FAST1"], Decimal("10.0"))
        self.assertEqual(partial_rates["FAST2"], Decimal("20.0"))
        self.assertEqual(partial_rates["AAA"], Decimal("5.0"))
        self.assertIsNone(partial_rates["HANG"])

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_oracle_prices_snapshot_avoids_rate_oracle_calls(
        self,
        get_rate_mock: AsyncMock,
    ):
        kraken_market = MagicMock()
        kraken_market.trading_pair_symbol_map = AsyncMock(
            return_value={"HDXEUR": "HDX-EUR", "EURUSD": "EUR-USD"}
        )
        kraken_market.get_last_traded_prices = AsyncMock(return_value={"HDX-EUR": 0.005})
        self.user_balances._markets = {"kraken": kraken_market}

        rates = await self.user_balances.exchange_rates(
            "kraken",
            ["EUR", "HDX"],
            timeout=5.0,
            oracle_prices={"EUR-USDT": Decimal("1.10"), "USD-USDT": Decimal("1.0")},
        )

        self.assertEqual(rates, {"HDX": Decimal("0.005500")})
        get_rate_mock.assert_not_called()

    @patch("hummingbot.core.rate_oracle.rate_oracle.RateOracle.get_rate")
    async def test_slow_oracle_bridge_is_not_cancelled_by_connector_timeout(
        self,
        get_rate_mock: AsyncMock,
    ):
        oracle_completed = False

        async def slow_oracle_eur(base_token: str):
            nonlocal oracle_completed
            await asyncio.sleep(0.15)
            oracle_completed = True
            return Decimal("1.10")

        get_rate_mock.side_effect = slow_oracle_eur

        kraken_market = MagicMock()
        kraken_market.trading_pair_symbol_map = AsyncMock(return_value={"HDXEUR": "HDX-EUR"})
        kraken_market.get_last_traded_prices = AsyncMock(return_value={"HDX-EUR": 0.005})
        self.user_balances._markets = {"kraken": kraken_market}

        rates = await self.user_balances.exchange_rates("kraken", ["HDX"], timeout=0.08)

        self.assertTrue(oracle_completed)
        self.assertEqual(rates, {"HDX": Decimal("0.005500")})

    async def test_derivative_collateral_absent_from_perp_map_falls_back_to_oracle(self):
        perp_market = MagicMock()
        perp_market.trading_pair_symbol_map = AsyncMock(return_value={"SOLUSDT": "SOL-USDT"})
        perp_market.get_last_traded_prices = AsyncMock(return_value={"SOL-USDT": 60.0})
        self.user_balances._markets = {"bybit_perpetual": perp_market}

        rates = await self.user_balances.exchange_rates(
            "bybit_perpetual", ["SOL", "WBTC", "FDUSD"], timeout=5.0
        )

        self.assertEqual(rates, {"SOL": Decimal("60.0")})
        self.assertNotIn("WBTC", rates)
        self.assertNotIn("FDUSD", rates)
