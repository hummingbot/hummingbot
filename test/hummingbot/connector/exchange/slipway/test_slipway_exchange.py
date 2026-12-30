import asyncio
import base64
import json
import re
import time
from decimal import Decimal
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from unittest.mock import AsyncMock, MagicMock, patch

from aioresponses import aioresponses
from bidict import bidict

from hummingbot.connector.exchange.slipway import (
    slipway_constants as CONSTANTS,
    slipway_signer as signer,
    slipway_web_utils as web_utils,
)
from hummingbot.connector.exchange.slipway.slipway_exchange import SlipwayExchange
from hummingbot.connector.trading_rule import TradingRule
from hummingbot.core.data_type.common import OrderType, TradeType
from hummingbot.core.data_type.in_flight_order import InFlightOrder, OrderState, TradeUpdate
from hummingbot.core.data_type.trade_fee import AddedToCostTradeFee, TradeFeeSchema

API = "https://example.test/practice"
KEY_HEX = "1f" * 32  # noqa: mock
ADDRESS = "slip1767l3dc579pfeegsy0mcgrjrpu5u8m4s8unxcm"  # noqa: mock

MARKETS = {"markets": [
    {"id": 1, "symbol": "ATOM", "base_denom": "uatom", "last_price": "1.010455300000000000", "category": "crypto",
     "status": "open"},
    {"id": 2, "symbol": "SLIP", "base_denom": "uslip", "last_price": "1.280620000000000000", "category": "crypto",
     "status": "open"},
    {"id": 3, "symbol": "OLD", "base_denom": "uold", "last_price": "0", "category": "crypto", "status": "halted"},
]}
INFO = {"chain_id": "slipway-practice-1", "fee": {"amount": "875", "denom": "uusdc", "gas_limit": "175000"},
        "gas": {"base": "120000", "per_message": "55000", "price_uusdc": "0.005"}}


class SlipwayExchangeTests(IsolatedAsyncioWrapperTestCase):
    level = 0

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.log_records = []
        self.pair = "SLIP-USDC"
        self.exchange = SlipwayExchange(slipway_private_key=KEY_HEX, slipway_access_code="code",
                                        slipway_api_url=API + "/", trading_pairs=[self.pair])
        self.exchange.logger().setLevel(1)
        self.exchange.logger().addHandler(self)
        self.exchange._set_trading_pair_symbol_map(bidict({"1": "ATOM-USDC", "2": self.pair}))
        for m in MARKETS["markets"]:
            self.exchange._markets_by_id[str(m["id"])] = m
        self.exchange._trading_rules[self.pair] = TradingRule(
            trading_pair=self.pair, min_order_size=CONSTANTS.TICK, min_price_increment=CONSTANTS.TICK,
            min_base_amount_increment=CONSTANTS.TICK, min_notional_size=CONSTANTS.MIN_ORDER_VALUE)

    def handle(self, record):
        self.log_records.append(record)

    @staticmethod
    def url(path):
        return re.compile("^" + re.escape(web_utils.public_rest_url(path, API)) + r"(\?.*)?$")

    def mock_signing(self, mock_api, sequence=5, repeat=True):
        mock_api.get(self.url(CONSTANTS.INFO_PATH), payload=INFO, repeat=repeat)
        mock_api.get(self.url(CONSTANTS.ACCOUNT_PATH), payload={"account_number": "9", "sequence": str(sequence)},
                     repeat=repeat)

    @staticmethod
    def broadcasts(mock_api):
        out = []
        for (method, url), calls in mock_api.requests.items():
            if method == "POST" and str(url).endswith(CONSTANTS.BROADCAST_PATH):
                for c in calls:
                    out.append(base64.b64decode(json.loads(c.kwargs["data"])["tx_bytes"]))
        return out

    def track(self, oid="SLIPHB1", exchange_oid="55", side=TradeType.BUY, amount="2", price="1.25",
              order_type=OrderType.LIMIT):
        self.exchange.start_tracking_order(order_id=oid, exchange_order_id=exchange_oid, trading_pair=self.pair,
                                           trade_type=side, price=Decimal(price), amount=Decimal(amount),
                                           order_type=order_type)
        return self.exchange.in_flight_orders[oid]

    @staticmethod
    async def settle():
        for _ in range(5):  # the order tracker applies updates in tasks
            await asyncio.sleep(0)

    def stream_up(self, up=True):
        self.exchange._user_stream_tracker.data_source._last_recv = time.time() if up else 0.0

    # ---- settings ----

    def test_settings(self):
        self.assertEqual("slipway", self.exchange.name)
        self.assertEqual(API, self.exchange.domain)
        self.assertEqual(ADDRESS, self.exchange.address)
        self.assertEqual([OrderType.LIMIT, OrderType.MARKET], self.exchange.supported_order_types())
        self.assertTrue(self.exchange.is_cancel_request_in_exchange_synchronous)
        self.assertTrue(self.exchange.is_trading_required)
        self.assertEqual(CONSTANTS.MARKETS_PATH, self.exchange.trading_rules_request_path)
        self.assertEqual(CONSTANTS.MARKETS_PATH, self.exchange.trading_pairs_request_path)
        self.assertEqual(CONSTANTS.INFO_PATH, self.exchange.check_network_request_path)
        self.assertEqual(CONSTANTS.RATE_LIMITS, self.exchange.rate_limits_rules)
        self.assertEqual(32, self.exchange.client_order_id_max_length)
        self.assertEqual("SLIPHB", self.exchange.client_order_id_prefix)
        self.assertEqual([self.pair], self.exchange.trading_pairs)
        self.assertFalse(self.exchange._is_request_exception_related_to_time_synchronizer(Exception()))
        self.assertTrue(self.exchange._is_order_not_found_during_status_update_error(Exception("order not found")))
        self.assertTrue(self.exchange._is_order_not_found_during_cancelation_error(Exception("no order 5")))
        self.assertFalse(self.exchange._is_order_not_found_during_cancelation_error(Exception("timeout")))

    def test_mainnet_by_default(self):
        ex = SlipwayExchange(slipway_private_key=KEY_HEX, trading_pairs=[self.pair])
        self.assertEqual("https://api.slipway.exchange", ex.domain)
        self.assertEqual("", ex.access_code)
        ex = SlipwayExchange(slipway_private_key=KEY_HEX, domain="https://other.test/")
        self.assertEqual("https://other.test", ex.domain)

    async def test_time_synchronizer_is_noop(self):
        await self.exchange._update_time_synchronizer()

    # ---- markets ----

    async def test_trading_rules_and_symbols_skip_halted(self):
        rules = await self.exchange._format_trading_rules(MARKETS)
        self.assertEqual(["ATOM-USDC", "SLIP-USDC"], [r.trading_pair for r in rules])
        self.assertEqual(Decimal("1"), rules[1].min_notional_size)
        self.assertEqual(Decimal("0.000001"), rules[1].min_price_increment)
        self.exchange._initialize_trading_pair_symbols_from_exchange_info(MARKETS)
        self.assertEqual("SLIP-USDC", await self.exchange.trading_pair_associated_to_exchange_symbol("2"))
        self.assertEqual("2", await self.exchange.exchange_symbol_associated_to_pair("SLIP-USDC"))
        self.assertNotIn("OLD-USDC", (await self.exchange.trading_pair_symbol_map()).values())

    @aioresponses()
    async def test_last_traded_prices(self, mock_api):
        mock_api.get(self.url(CONSTANTS.MARKETS_PATH), payload=MARKETS, repeat=True)
        self.assertEqual({"SLIP-USDC": 1.28062, "ATOM-USDC": 1.0104553},
                         await self.exchange.get_last_traded_prices(["SLIP-USDC", "ATOM-USDC"]))
        self.assertEqual(1.28062, await self.exchange._get_last_traded_price("SLIP-USDC"))
        prices = await self.exchange.get_all_pairs_prices()
        self.assertIn({"symbol": "SLIP-USDC", "price": "1.280620000000000000"}, prices)

    # ---- fees ----

    @aioresponses()
    async def test_update_trading_fees_uses_account_tier(self, mock_api):
        mock_api.get(self.url(CONSTANTS.FEES_PATH), payload={"yours": {"maker": "0.01%", "taker": "0.035%"}})
        await self.exchange._update_trading_fees()
        schema = self.exchange._trading_fees[self.pair]
        self.assertEqual(Decimal("0.0001"), schema.maker_percent_fee_decimal)
        self.assertEqual(Decimal("0.00035"), schema.taker_percent_fee_decimal)
        fee = self.exchange._get_fee("SLIP", "USDC", OrderType.LIMIT, TradeType.BUY, Decimal("2"), Decimal("1.2"),
                                     is_maker=True)
        self.assertEqual(Decimal("0.0001"), fee.percent)
        self.assertEqual("USDC", fee.percent_token)

    @aioresponses()
    async def test_update_trading_fees_defaults_without_tier(self, mock_api):
        mock_api.get(self.url(CONSTANTS.FEES_PATH), payload={"tiers": []})
        await self.exchange._update_trading_fees()
        self.assertEqual(Decimal("0.00015"), self.exchange._trading_fees[self.pair].maker_percent_fee_decimal)

    def test_get_fee_without_tier_uses_defaults(self):
        fee = self.exchange._get_fee("ATOM", "USDC", OrderType.LIMIT, TradeType.SELL, Decimal("1"), Decimal("1"),
                                     is_maker=False)
        self.assertEqual(Decimal("0.0004"), fee.percent)

    # ---- balances ----

    @aioresponses()
    async def test_update_balances_counts_held_funds(self, mock_api):
        mock_api.get(self.url(CONSTANTS.BALANCES_PATH),
                     payload={"balances": {"uusdc": "100000000", "uslip": "5000000", "uother": "7"}})
        mock_api.get(self.url(CONSTANTS.ORDERS_PATH), payload={"orders": [
            {"id": "1", "market": 2, "side": "sell", "price": "1.3", "quantity": "2000000"},
            {"id": "2", "market": 2, "side": "buy", "price": "1.25", "quantity": "4000000"},
            {"id": "3", "market": 99, "side": "buy", "price": "1", "quantity": "1"},
        ]})
        self.exchange._account_balances["GONE"] = Decimal(1)
        await self.exchange._update_balances()
        self.assertEqual(Decimal("100"), self.exchange.available_balances["USDC"])
        # 4 SLIP x 1.25 = 5 USDC + 0.04% fee held
        self.assertEqual(Decimal("105.002"), self.exchange.get_balance("USDC"))
        self.assertEqual(Decimal("5"), self.exchange.available_balances["SLIP"])
        self.assertEqual(Decimal("7"), self.exchange.get_balance("SLIP"))
        self.assertEqual(Decimal("0.000007"), self.exchange.get_balance("uother"))
        self.assertNotIn("GONE", self.exchange.get_all_balances())

    # ---- placing orders ----

    @aioresponses()
    async def test_place_limit_order(self, mock_api):
        self.stream_up()
        self.mock_signing(mock_api)
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH),
                      payload={"ok": True, "hash": "AB", "height": 100, "order_ids": ["55"]})
        oid, ts = await self.exchange._place_order("SLIPHB1", self.pair, Decimal("2.0000004"), TradeType.BUY,
                                                   OrderType.LIMIT, Decimal("1.2500009"))
        self.assertEqual("55", oid)
        self.assertEqual(100, self.exchange._placed_height["55"])
        self.assertEqual(6, self.exchange._next_sequence)
        txs = self.broadcasts(mock_api)
        self.assertEqual(1, len(txs))
        # buy price rounds down, amount rounds down to 6 decimals
        self.assertIn(signer.place_order_msg(ADDRESS, 2, "buy", "1.25", "2"), txs[0])
        self.assertNotIn(b"uusdc", txs[0])  # a resting order is free: no fee coins
        post = [c for (m, u), cs in mock_api.requests.items() if m == "POST" for c in cs][0]
        self.assertEqual("Bearer code", post.kwargs["headers"]["Authorization"])

    @aioresponses()
    async def test_place_order_through_order_tracker(self, mock_api):
        self.stream_up()
        self.mock_signing(mock_api)
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH),
                      payload={"ok": True, "hash": "AB", "height": 100, "order_ids": ["77"]})
        await self.exchange._create_order(trade_type=TradeType.SELL, order_id="SLIPHB9", trading_pair=self.pair,
                                          amount=Decimal("3"), order_type=OrderType.LIMIT, price=Decimal("1.31"))
        await self.settle()
        order = self.exchange.in_flight_orders["SLIPHB9"]
        self.assertEqual("77", order.exchange_order_id)
        self.assertEqual(OrderState.OPEN, order.current_state)
        self.assertIn(signer.place_order_msg(ADDRESS, 2, "sell", "1.31", "3"), self.broadcasts(mock_api)[0])

    @aioresponses()
    async def test_place_market_order_pays_fee_and_sets_worst_price(self, mock_api):
        self.stream_up()
        self.mock_signing(mock_api)
        mock_api.get(self.url(CONSTANTS.MARKETS_PATH), payload=MARKETS)
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH),
                      payload={"ok": True, "hash": "AB", "height": 100, "order_ids": ["56"]})
        await self.exchange._place_order("SLIPHB2", self.pair, Decimal("2"), TradeType.BUY, OrderType.MARKET,
                                         Decimal("NaN"))
        tx = self.broadcasts(mock_api)[0]
        # last 1.28062 x 1.05 = 1.344651
        self.assertIn(signer.place_order_msg(ADDRESS, 2, "buy", "1.344651", "2", immediate=True), tx)
        self.assertIn(b"uusdc", tx)
        self.assertIn(b"875", tx)  # fee: (120000 + 55000 per message) gas x 0.005 uusdc

    async def test_place_order_below_minimum_value(self):
        with self.assertRaises(ValueError):
            await self.exchange._place_order("SLIPHB3", self.pair, Decimal("0.5"), TradeType.BUY, OrderType.LIMIT,
                                             Decimal("1.2"))

    @aioresponses()
    async def test_market_order_needs_last_price(self, mock_api):
        mock_api.get(self.url(CONSTANTS.MARKETS_PATH), payload={"markets": [dict(MARKETS["markets"][1], last_price="0")]})
        with self.assertRaises(IOError):
            await self.exchange._place_order("SLIPHB4", self.pair, Decimal("2"), TradeType.SELL, OrderType.MARKET,
                                             Decimal("NaN"))

    @aioresponses()
    async def test_places_and_cancels_together_share_one_transaction(self, mock_api):
        self.stream_up()
        self.mock_signing(mock_api)
        self.track(oid="SLIPHB0", exchange_oid="40")
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH),
                      payload={"ok": True, "hash": "AB", "height": 100, "order_ids": ["61", "62"]})
        results = await asyncio.gather(
            self.exchange._place_cancel("SLIPHB0", self.exchange.in_flight_orders["SLIPHB0"]),
            self.exchange._place_order("SLIPHB5", self.pair, Decimal("2"), TradeType.BUY, OrderType.LIMIT,
                                       Decimal("1.2")),
            self.exchange._place_order("SLIPHB6", self.pair, Decimal("2"), TradeType.SELL, OrderType.LIMIT,
                                       Decimal("1.4")),
        )
        self.assertEqual(True, results[0])
        self.assertEqual("61", results[1][0])
        self.assertEqual("62", results[2][0])
        txs = self.broadcasts(mock_api)
        self.assertEqual(1, len(txs))
        self.assertIn(signer.cancel_order_msg(ADDRESS, 40), txs[0])

    @aioresponses()
    async def test_failed_batch_is_resent_one_by_one(self, mock_api):
        self.stream_up()
        self.mock_signing(mock_api)
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH), payload={"ok": False, "error": "insufficient funds"})
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH), payload={"ok": True, "hash": "B1", "order_ids": ["71"]})
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH), payload={"ok": False, "error": "insufficient funds"})
        results = await asyncio.gather(
            self.exchange._place_order("SLIPHB7", self.pair, Decimal("2"), TradeType.BUY, OrderType.LIMIT,
                                       Decimal("1.2")),
            self.exchange._place_order("SLIPHB8", self.pair, Decimal("2000"), TradeType.SELL, OrderType.LIMIT,
                                       Decimal("1.4")),
            return_exceptions=True)
        self.assertEqual("71", results[0][0])
        self.assertIsInstance(results[1], IOError)
        self.assertIn("insufficient funds", str(results[1]))
        self.assertEqual(3, len(self.broadcasts(mock_api)))

    @aioresponses()
    async def test_free_transaction_retries_with_fee(self, mock_api):
        self.stream_up()
        self.mock_signing(mock_api)
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH), payload={"ok": False, "error": "fee too low: daily free"})
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH), payload={"ok": True, "hash": "C1", "order_ids": ["81"]})
        oid, _ = await self.exchange._place_order("SLIPHB10", self.pair, Decimal("2"), TradeType.BUY,
                                                  OrderType.LIMIT, Decimal("1.2"))
        self.assertEqual("81", oid)
        txs = self.broadcasts(mock_api)
        self.assertNotIn(b"uusdc", txs[0])
        self.assertIn(b"uusdc", txs[1])

    @aioresponses()
    async def test_sequence_error_resets_local_sequence(self, mock_api):
        self.mock_signing(mock_api)
        self.exchange._next_sequence = 9
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH), payload={"ok": False, "error": "account sequence mismatch"})
        res = await self.exchange._send_msgs([signer.cancel_order_msg(ADDRESS, 1)])
        self.assertFalse(res["ok"])
        self.assertIsNone(self.exchange._next_sequence)

    @aioresponses()
    async def test_send_msgs_uses_flat_fee_without_gas_table(self, mock_api):
        mock_api.get(self.url(CONSTANTS.INFO_PATH), payload={"chain_id": "slipway-1", "fee": INFO["fee"]})
        mock_api.get(self.url(CONSTANTS.ACCOUNT_PATH), payload={"account_number": "9", "sequence": "1"})
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH), body=json.dumps({"ok": True, "hash": "D1"}), status=200)
        res = await self.exchange._send_msgs([signer.cancel_order_msg(ADDRESS, 1)])
        self.assertEqual("D1", res["hash"])
        self.assertIn(b"875", self.broadcasts(mock_api)[0])

    @aioresponses()
    async def test_order_id_found_on_book_when_broadcast_has_none(self, mock_api):
        self.stream_up(False)
        self.mock_signing(mock_api)
        self.exchange._sleep = AsyncMock()
        mock_api.get(self.url(CONSTANTS.ORDERS_PATH), payload={"orders": [
            {"id": "5", "market": 2, "side": "buy", "price": "1.2", "quantity": "2000000"}]})
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH), payload={"ok": True, "hash": "E1"})
        mock_api.get(self.url(CONSTANTS.ORDERS_PATH), payload={"orders": [
            {"id": "5", "market": 2, "side": "buy", "price": "1.2", "quantity": "2000000"},
            {"id": "6", "market": 2, "side": "buy", "price": "1.200000000000000000", "quantity": "2000000"}]})
        oid, _ = await self.exchange._place_order("SLIPHB11", self.pair, Decimal("2"), TradeType.BUY,
                                                  OrderType.LIMIT, Decimal("1.2"))
        self.assertEqual("6", oid)

    async def test_order_id_not_found(self):
        self.exchange._sleep = AsyncMock()
        self.exchange._open_orders = AsyncMock(return_value=[])
        self.exchange._fill_history = AsyncMock(return_value=[])
        with self.assertRaises(IOError):
            await self.exchange._find_new_order(2, "buy", Decimal("1"), "1000000", 0, 0, "F1")

    async def test_order_id_found_when_it_filled_before_the_search(self):
        # The broadcast had no ids and the order traded right away: it is not on the book, only in the history.
        self.exchange._sleep = AsyncMock()
        self.exchange._open_orders = AsyncMock(return_value=[])
        self.exchange._fill_history = AsyncMock(return_value=[
            {"order": "3", "side": "buy", "quantity": "2000000", "price": "1.2", "height": 99},   # before sending
            {"order": "7", "side": "buy", "quantity": "2000000", "price": "1.19", "height": 101},
        ])
        self.exchange._order_history = AsyncMock(return_value={"order": {
            "id": 7, "market": 2, "side": "buy", "price": "1.200000000000000000", "amount": "2000000",
            "status": "filled", "placed_height": 101}})
        oid = await self.exchange._find_new_order(2, "buy", Decimal("1.2"), "2000000", 5, 100, "H1")
        self.assertEqual("7", oid)
        self.exchange._order_history.assert_awaited_once_with("7")
        self.assertIn("7", self.exchange._claimed)

    async def test_order_id_from_history_must_match_amount_placed(self):
        self.exchange._sleep = AsyncMock()
        self.exchange._open_orders = AsyncMock(return_value=[
            {"id": "8", "market": 2, "side": "buy", "price": "1.2", "quantity": "500000"}])  # partly filled
        self.exchange._fill_history = AsyncMock(return_value=[])
        self.exchange._order_history = AsyncMock(return_value={"order": {
            "id": 8, "market": 2, "side": "buy", "price": "1.2", "amount": "3000000", "status": "open"}})
        with self.assertRaises(IOError):  # placed with 3, not 2: someone else's order
            await self.exchange._find_new_order(2, "buy", Decimal("1.2"), "2000000", 5, 0, "H2")
        self.exchange._order_history.return_value["order"]["amount"] = "2000000"
        self.assertEqual("8", await self.exchange._find_new_order(2, "buy", Decimal("1.2"), "2000000", 5, 0, "H2"))

    async def test_identical_orders_placed_together_get_one_id_each(self):
        self.exchange._sleep = AsyncMock()
        book = [{"id": i, "market": 2, "side": "buy", "price": "1.2", "quantity": "2000000"} for i in ("4", "11", "12")]
        self.exchange._open_orders = AsyncMock(return_value=book)
        self.exchange._fill_history = AsyncMock(return_value=[])
        self.track(oid="SLIPHB40", exchange_oid="12")  # already tracked
        ids = await asyncio.gather(*[self.exchange._find_new_order(2, "buy", Decimal("1.2"), "2000000", 10, 0, "H3")
                                     for _ in range(2)], return_exceptions=True)
        # 4 is older than the floor (it was there before sending), 12 is tracked: only 11 is new, and only once
        self.assertEqual(["11"], [i for i in ids if isinstance(i, str)])
        self.assertIsInstance([i for i in ids if not isinstance(i, str)][0], IOError)

    @aioresponses()
    async def test_ids_from_a_broadcast_are_claimed(self, mock_api):
        self.stream_up()
        self.mock_signing(mock_api)
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH),
                      payload={"ok": True, "hash": "AB", "height": 100, "order_ids": [91]})
        oid, _ = await self.exchange._place_order("SLIPHB41", self.pair, Decimal("2"), TradeType.BUY, OrderType.LIMIT,
                                                  Decimal("1.2"))
        self.assertEqual("91", oid)
        self.assertIn("91", self.exchange._claimed)
        self.assertEqual(91, self.exchange._max_order_id)
        self.assertFalse(self.exchange._claim("91"))  # a search running at the same time can't take it

    # ---- network fee limit ----

    @aioresponses()
    async def test_fee_above_limit_is_not_signed(self, mock_api):
        mock_api.get(self.url(CONSTANTS.INFO_PATH), payload=dict(INFO, gas=dict(INFO["gas"], price_uusdc="500")))
        mock_api.get(self.url(CONSTANTS.ACCOUNT_PATH), payload={"account_number": "9", "sequence": "5"}, repeat=True)
        with self.assertRaises(ValueError) as e:  # 175,000 gas x 500 uusdc = 87.5 USDC
            await self.exchange._send_msgs([signer.cancel_order_msg(ADDRESS, 1)])
        self.assertIn("slipway_max_network_fee", str(e.exception))
        self.assertEqual([], self.broadcasts(mock_api))

    @aioresponses()
    async def test_fee_in_another_coin_is_not_signed(self, mock_api):
        mock_api.get(self.url(CONSTANTS.INFO_PATH), payload=dict(INFO, fee=dict(INFO["fee"], denom="uatom")))
        mock_api.get(self.url(CONSTANTS.ACCOUNT_PATH), payload={"account_number": "9", "sequence": "5"}, repeat=True)
        with self.assertRaises(ValueError):
            await self.exchange._send_msgs([signer.cancel_order_msg(ADDRESS, 1)])
        self.assertEqual([], self.broadcasts(mock_api))

    @aioresponses()
    async def test_free_transaction_signs_no_fee_whatever_the_api_says(self, mock_api):
        mock_api.get(self.url(CONSTANTS.INFO_PATH), payload=dict(INFO, gas=dict(INFO["gas"], price_uusdc="500")))
        mock_api.get(self.url(CONSTANTS.ACCOUNT_PATH), payload={"account_number": "9", "sequence": "5"}, repeat=True)
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH), payload={"ok": True, "hash": "F1"})
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH), payload={"ok": False, "error": "fee too low: daily free"})
        res = await self.exchange._send_msgs([signer.cancel_order_msg(ADDRESS, 1)], free=True)
        self.assertEqual("F1", res["hash"])
        with self.assertRaises(ValueError):  # the paid retry is held to the limit too
            await self.exchange._send_msgs([signer.cancel_order_msg(ADDRESS, 1)], free=True)
        self.assertEqual(2, len(self.broadcasts(mock_api)))

    @aioresponses()
    async def test_fee_limit_can_be_raised(self, mock_api):
        ex = SlipwayExchange(slipway_private_key=KEY_HEX, slipway_access_code="code", slipway_api_url=API,
                             slipway_max_network_fee=Decimal("100"), trading_pairs=[self.pair])
        mock_api.get(self.url(CONSTANTS.INFO_PATH), payload=dict(INFO, gas=dict(INFO["gas"], price_uusdc="500")))
        mock_api.get(self.url(CONSTANTS.ACCOUNT_PATH), payload={"account_number": "9", "sequence": "5"})
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH), payload={"ok": True, "hash": "F2"})
        self.assertEqual("F2", (await ex._send_msgs([signer.cancel_order_msg(ADDRESS, 1)]))["hash"])
        self.assertIn(b"87500000", self.broadcasts(mock_api)[0])

    def test_public_data_connector_has_no_settings(self):
        # MarketDataProvider passes "" for every setting when only prices and order books are wanted
        ex = SlipwayExchange(slipway_private_key="", slipway_access_code="", slipway_api_url="",
                             slipway_max_network_fee="", trading_pairs=[self.pair], trading_required=False)
        self.assertEqual(CONSTANTS.MAX_NETWORK_FEE, ex._max_network_fee)
        self.assertEqual(CONSTANTS.REST_URL, ex.domain)
        self.assertFalse(ex.is_trading_required)

    # ---- callers that stop waiting ----

    async def test_timed_out_caller_does_not_break_the_rest_of_its_batch(self):
        sent = asyncio.Event()
        release = asyncio.Event()

        async def send(msgs, free=False):
            sent.set()
            await release.wait()
            return {"ok": True, "hash": "T1", "height": 100, "order_ids": [61]}
        self.exchange._send_msgs = send
        cancel = asyncio.ensure_future(self.exchange._submit("cancel", b"c"))
        place = asyncio.ensure_future(self.exchange._submit("place", b"p"))
        await sent.wait()
        cancel.cancel()  # cancel_all's timeout
        await asyncio.sleep(0)
        release.set()
        self.assertEqual("61", (await place)["order_id"])
        self.assertTrue(cancel.cancelled())

    async def test_timed_out_caller_in_a_failed_batch(self):
        release = asyncio.Event()
        calls = []

        async def send(msgs, free=False):
            calls.append(msgs)
            await release.wait()
            return {"ok": False, "error": "insufficient funds"}
        self.exchange._send_msgs = send
        first = asyncio.ensure_future(self.exchange._submit("place", b"p1"))
        second = asyncio.ensure_future(self.exchange._submit("place", b"p2"))
        while not calls:
            await asyncio.sleep(0.01)
        first.cancel()
        await asyncio.sleep(0)
        release.set()
        with self.assertRaises(IOError):
            await second
        self.assertEqual([[b"p1", b"p2"], [b"p2"]], calls)  # the one nobody waits for isn't resent

    async def test_message_whose_caller_left_before_sending_is_dropped(self):
        calls = []

        async def send(msgs, free=False):
            calls.append(msgs)
            return {"ok": True, "hash": "T2", "order_ids": [62]}
        self.exchange._send_msgs = send
        gone = asyncio.ensure_future(self.exchange._submit("place", b"p1"))
        await asyncio.sleep(0)
        gone.cancel()
        kept = await self.exchange._submit("place", b"p2")
        self.assertEqual([[b"p2"]], calls)
        self.assertEqual("62", kept["order_id"])

    # ---- canceling ----

    @aioresponses()
    async def test_cancel_order(self, mock_api):
        self.mock_signing(mock_api)
        order = self.track()
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH), payload={"ok": True, "hash": "G1", "height": 101})
        await self.exchange._execute_cancel(self.pair, order.client_order_id)
        await self.settle()
        self.assertIn(signer.cancel_order_msg(ADDRESS, 55), self.broadcasts(mock_api)[0])
        self.assertEqual(OrderState.CANCELED, order.current_state)

    @aioresponses()
    async def test_cancel_failure_is_logged(self, mock_api):
        self.mock_signing(mock_api)
        order = self.track()
        mock_api.post(self.url(CONSTANTS.BROADCAST_PATH), payload={"ok": False, "error": "unauthorized"})
        await self.exchange._execute_cancel(self.pair, order.client_order_id)
        self.assertNotEqual(OrderState.CANCELED, order.current_state)
        self.assertTrue(any(r.levelname == "ERROR" for r in self.log_records))

    # ---- order status ----

    async def status(self, order, open_orders, history_fills=(), history_status=None):
        self.exchange._open_orders = AsyncMock(return_value=open_orders)
        self.exchange._fill_history = AsyncMock(return_value=list(history_fills))
        self.exchange._order_history = AsyncMock(
            return_value={"order": {"status": history_status}} if history_status else None)
        return await self.exchange._request_order_status(order)

    async def test_status_open_and_partially_filled(self):
        order = self.track(amount="2")
        upd = await self.status(order, [{"id": "55", "market": 2, "side": "buy", "price": "1.25",
                                         "quantity": "2000000"}])
        self.assertEqual(OrderState.OPEN, upd.new_state)
        upd = await self.status(order, [{"id": "55", "market": 2, "side": "buy", "price": "1.25",
                                         "quantity": "500000"}])
        self.assertEqual(OrderState.PARTIALLY_FILLED, upd.new_state)

    async def test_status_filled_from_stream_fills(self):
        order = self.track(amount="2")
        self.exchange._add_fill("55", {"order": "55", "side": "buy", "quantity": "2000000", "price": "1.25"}, 10, 1.0)
        upd = await self.status(order, [])
        self.assertEqual(OrderState.FILLED, upd.new_state)

    async def test_status_waits_then_cancels_when_stream_saw_no_fill(self):
        order = self.track(amount="2")
        self.stream_up()
        self.exchange._stream_height = 50
        upd = await self.status(order, [])
        self.assertEqual(order.current_state, upd.new_state)  # within the grace period
        self.exchange._stream_height = 52
        upd = await self.status(order, [])
        self.assertEqual(OrderState.CANCELED, upd.new_state)

    async def test_status_infers_fill_when_stream_was_down(self):
        order = self.track(amount="2", price="1.25")
        self.stream_up(False)
        self.exchange._missing_since["55"] = (time.time() - 60, 0)
        upd = await self.status(order, [])
        self.assertEqual(OrderState.FILLED, upd.new_state)
        trades = await self.exchange._all_trade_updates_for_order(order)
        self.assertEqual(1, len(trades))
        self.assertEqual(Decimal("2"), trades[0].fill_base_amount)
        self.assertEqual(Decimal("1.25"), trades[0].fill_price)

    async def test_status_market_order_rest_canceled(self):
        order = self.track(amount="2", order_type=OrderType.MARKET)
        self.exchange._missing_since["55"] = (time.time() - 60, 0)
        upd = await self.status(order, [])
        self.assertEqual(OrderState.CANCELED, upd.new_state)

    async def test_status_market_order_fill_recovered_from_history(self):
        # The stream missed the block a market order traded in: the fill comes from /v1/fills, not CANCELED.
        order = self.track(amount="2", order_type=OrderType.MARKET)
        self.exchange._missing_since["55"] = (time.time() - 60, 0)
        upd = await self.status(order, [], history_fills=[
            {"order": "55", "owner": ADDRESS, "side": "buy", "quantity": "2000000", "price": "1.26", "fee": "1008",
             "height": 120, "time": "2026-12-16T05:21:48Z"}], history_status="filled")
        self.assertEqual(OrderState.FILLED, upd.new_state)
        self.assertEqual(Decimal("2"), order.executed_amount_base)  # given to the order tracker already
        self.assertEqual(Decimal("1.26"), list(order.order_fills.values())[0].fill_price)
        self.exchange._fill_history.assert_awaited_once_with(order="55")

    async def test_status_market_order_partly_filled_then_expired(self):
        order = self.track(amount="2", order_type=OrderType.MARKET)
        self.exchange._missing_since["55"] = (time.time() - 60, 0)
        upd = await self.status(order, [], history_fills=[
            {"order": "55", "side": "buy", "quantity": "500000", "price": "1.26", "fee": "252", "height": 120}],
            history_status="expired")
        self.assertEqual(OrderState.CANCELED, upd.new_state)
        self.assertEqual(Decimal("0.5"), order.executed_amount_base)  # the fill is recorded before the cancel

    async def test_status_waits_while_history_has_not_caught_up(self):
        order = self.track(amount="2", order_type=OrderType.MARKET)
        self.exchange._missing_since["55"] = (time.time() - 20, 0)
        upd = await self.status(order, [], history_status="open")
        self.assertEqual(order.current_state, upd.new_state)
        self.exchange._missing_since["55"] = (time.time() - 120, 0)  # gave up waiting for it
        upd = await self.status(order, [], history_status="open")
        self.assertEqual(OrderState.CANCELED, upd.new_state)

    async def test_status_canceled_in_history_is_not_inferred_filled(self):
        order = self.track(amount="2", price="1.25")
        self.stream_up(False)
        self.exchange._missing_since["55"] = (time.time() - 60, 0)
        upd = await self.status(order, [], history_status="canceled")
        self.assertEqual(OrderState.CANCELED, upd.new_state)
        self.assertEqual(Decimal("0"), order.executed_amount_base)

    async def test_status_inferred_fill_reaches_tracker_before_completion(self):
        order = self.track(amount="2", price="1.25")
        self.stream_up(False)
        self.exchange._missing_since["55"] = (time.time() - 60, 0)
        upd = await self.status(order, [])
        self.assertEqual(OrderState.FILLED, upd.new_state)
        # no fill poll in between: the tracker already has the whole amount, so completion needn't wait for it
        self.assertEqual(Decimal("2"), order.executed_amount_base)
        self.assertTrue(order.is_filled)

    async def test_status_filled_by_fills_seen_before_tracking_delivers_them(self):
        self.exchange._add_fill("55", {"order": "55", "side": "buy", "quantity": "2000000", "price": "1.25",
                                       "fee": "1000"}, 10, 1.0)
        order = self.track(amount="2")
        upd = await self.status(order, [])
        self.assertEqual(OrderState.FILLED, upd.new_state)
        self.assertEqual(Decimal("2"), order.executed_amount_base)

    async def test_restored_partial_fill_is_not_counted_twice(self):
        # Restored after a restart with 0.5 already filled; the new connector has no fills of its own for it.
        order = self.track(amount="2", price="1.25")
        self.exchange._order_tracker.process_trade_update(TradeUpdate(
            trade_id="100-55-buy-500000-1.25", client_order_id=order.client_order_id, exchange_order_id="55",
            trading_pair=self.pair, fill_timestamp=1.0, fill_price=Decimal("1.25"), fill_base_amount=Decimal("0.5"),
            fill_quote_amount=Decimal("0.625"), fee=AddedToCostTradeFee(), is_taker=False))
        self.stream_up(False)
        self.exchange._missing_since["55"] = (time.time() - 60, 0)
        upd = await self.status(order, [])
        self.assertEqual(OrderState.FILLED, upd.new_state)
        self.assertEqual(Decimal("2"), order.executed_amount_base)  # 0.5 restored + 1.5 inferred, not 2.5
        inferred = [f for f in order.order_fills.values() if "rest" in f.trade_id]
        self.assertEqual(Decimal("1.5"), inferred[0].fill_base_amount)

    async def test_restored_partial_fill_counts_toward_stream_fills(self):
        order = self.track(amount="2", price="1.25")
        self.exchange._order_tracker.process_trade_update(TradeUpdate(
            trade_id="old", client_order_id=order.client_order_id, exchange_order_id="55", trading_pair=self.pair,
            fill_timestamp=1.0, fill_price=Decimal("1.25"), fill_base_amount=Decimal("0.5"),
            fill_quote_amount=Decimal("0.625"), fee=AddedToCostTradeFee(), is_taker=False))
        self.exchange._on_block({"height": 130, "fills": [
            {"order": "55", "side": "buy", "quantity": "1500000", "price": "1.25", "fee": "281"}]})
        await self.settle()
        self.assertEqual(OrderState.FILLED, order.current_state)
        self.assertEqual(Decimal("2"), order.executed_amount_base)

    @aioresponses()
    async def test_history_helpers_survive_errors(self, mock_api):
        mock_api.get(self.url(CONSTANTS.FILLS_PATH), status=500, body="down")
        mock_api.get(self.url(CONSTANTS.ORDER_PATH), status=404, body='{"error": "unknown order"}')
        self.assertEqual([], await self.exchange._fill_history(order="55"))
        self.assertIsNone(await self.exchange._order_history("55"))
        mock_api.get(self.url(CONSTANTS.FILLS_PATH), payload={"fills": [
            {"order": "55", "owner": ADDRESS, "side": "buy", "quantity": "1", "price": "1", "height": 1},
            {"order": "56", "owner": "slip1someoneelse", "side": "buy", "quantity": "1", "price": "1", "height": 1}]})
        self.assertEqual(["55"], [f["order"] for f in await self.exchange._fill_history(order="55")])

    # ---- memory ----

    def test_old_fills_of_finished_orders_are_dropped(self):
        self.track(oid="SLIPHB50", exchange_oid="55")
        now = time.time()
        for oid in ("55", "66", "77"):
            self.exchange._add_fill(oid, {"order": oid, "side": "buy", "quantity": "1", "price": "1"}, 10, now)
        self.exchange._placed_height["66"] = 9
        self.exchange._claimed.add("66")
        self.exchange._touched["66"] = now - CONSTANTS.FILL_KEEP_SECONDS - 1  # finished long ago
        self.exchange._touched["55"] = now - CONSTANTS.FILL_KEEP_SECONDS - 1  # old but still tracked
        self.exchange._prune(now)                                             # 77: recent, maybe not placed yet
        self.assertEqual({"55", "77"}, set(self.exchange._fills))
        self.assertEqual({"55", "77"}, set(self.exchange._fill_keys))
        self.assertNotIn("66", self.exchange._placed_height)
        self.assertNotIn("66", self.exchange._claimed)
        self.assertNotIn("66", self.exchange._touched)
        self.exchange._touched["77"] = 0
        self.exchange._prune(now + 1)  # not again so soon
        self.assertIn("77", self.exchange._fills)
        self.exchange._prune(now + CONSTANTS.FILL_KEEP_SECONDS)
        self.assertNotIn("77", self.exchange._fills)
        self.assertEqual(77, self.exchange._max_order_id)  # the newest id seen is kept

    @aioresponses()
    async def test_open_orders_cache(self, mock_api):
        mock_api.get(self.url(CONSTANTS.ORDERS_PATH), payload={"orders": [{"id": "1"}]})
        self.assertEqual([{"id": "1"}], await self.exchange._open_orders(max_age=0))
        self.assertEqual([{"id": "1"}], await self.exchange._open_orders(max_age=60))  # cached: one request
        self.assertEqual(1, sum(len(c) for c in mock_api.requests.values()))

    # ---- fills from the block stream ----

    async def test_block_fills_update_order(self):
        order = self.track(amount="2", price="1.25")
        self.exchange._placed_height["55"] = 100
        self.exchange._on_block({"height": 101, "time": "2026-12-16T05:21:48Z", "fills": [
            {"order": "55", "owner": ADDRESS, "side": "buy", "quantity": "500000", "price": "1.24", "fee": "93"},
            {"order": "99", "owner": "slip1someoneelse", "side": "sell", "quantity": "1", "price": "1"},
        ]})
        await self.settle()
        self.assertEqual(OrderState.PARTIALLY_FILLED, order.current_state)
        self.assertEqual(Decimal("0.5"), order.executed_amount_base)
        fill = list(order.order_fills.values())[0]
        self.assertFalse(fill.is_taker)  # it waited a block
        self.assertEqual(Decimal("0.000093"), fill.fee.flat_fees[0].amount)
        self.assertEqual("USDC", fill.fee.flat_fees[0].token)
        # the same fill again is ignored; the rest fills in the next block
        self.exchange._on_block({"height": 101, "fills": [
            {"order": "55", "owner": ADDRESS, "side": "buy", "quantity": "500000", "price": "1.24", "fee": "93"}]})
        self.exchange._on_block({"height": 102, "fills": [
            {"order": "55", "owner": ADDRESS, "side": "buy", "quantity": "1500000", "price": "1.25", "fee": "281"}]})
        await self.settle()
        self.assertEqual(OrderState.FILLED, order.current_state)
        self.assertEqual(102, self.exchange._stream_height)
        self.assertEqual(2, len(await self.exchange._all_trade_updates_for_order(order)))

    async def test_taker_fill_in_landing_block(self):
        order = self.track(amount="2", price="1.25")
        self.exchange._placed_height["55"] = 100
        self.exchange._on_block({"height": 100, "fills": [
            {"order": "55", "side": "buy", "quantity": "2000000", "price": "1.25", "fee": "1000"}]})
        await self.settle()
        self.assertTrue(list(order.order_fills.values())[0].is_taker)
        self.assertEqual(OrderState.FILLED, order.current_state)

    async def test_fills_before_order_is_tracked_are_kept(self):
        self.exchange._on_block({"height": 100, "fills": [
            {"order": "55", "side": "buy", "quantity": "2000000", "price": "1.25", "fee": "1000"}]})
        order = self.track(amount="2")
        trades = await self.exchange._all_trade_updates_for_order(order)
        self.assertEqual(1, len(trades))
        order.exchange_order_id = None
        self.assertEqual([], await self.exchange._all_trade_updates_for_order(order))

    async def test_user_stream_event_listener(self):
        order = self.track(amount="2")
        self.exchange._iter_user_event_queue = MagicMock()

        async def events():
            yield {"height": "bad"}
            yield {"height": 5, "fills": [{"order": "55", "side": "buy", "quantity": "2000000", "price": "1.25",
                                           "fee": "1000"}]}
        self.exchange._iter_user_event_queue.return_value = events()
        await self.exchange._user_stream_event_listener()
        await self.settle()
        self.assertEqual(OrderState.FILLED, order.current_state)
        self.assertTrue(any("Unexpected error handling a Slipway block" in r.getMessage() for r in self.log_records))

    def test_stream_gap_marks_open_orders(self):
        self.track()
        self.exchange._stream_gap()
        self.assertTrue(self.exchange._stream_gaps["55"])

    def test_user_stream_initialized(self):
        self.stream_up(False)
        self.assertFalse(self.exchange._is_user_stream_initialized())
        self.stream_up()
        self.assertTrue(self.exchange._is_user_stream_initialized())

    def test_in_flight_order_helpers(self):
        order = InFlightOrder(client_order_id="X", trading_pair=self.pair, order_type=OrderType.LIMIT,
                              trade_type=TradeType.BUY, amount=Decimal("1"), creation_timestamp=1, price=Decimal("1"),
                              exchange_order_id="1")
        with patch.object(self.exchange, "trade_fee_schema", return_value=TradeFeeSchema()):
            update = self.exchange._trade_update(order, {"quantity": "1000000", "price": "1", "fee": "4", "height": 0,
                                                         "ts": 1.0, "trade_id": "t"})
        self.assertTrue(update.is_taker)
