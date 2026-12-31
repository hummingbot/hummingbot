import asyncio
import json
import re
from decimal import Decimal
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from unittest.mock import AsyncMock, MagicMock, patch

from aioresponses import CallbackResult, aioresponses
from bidict import bidict

from hummingbot.connector.exchange.predictasiax import (
    predictasiax_constants as CONSTANTS,
    predictasiax_web_utils as web_utils,
)
from hummingbot.connector.exchange.predictasiax.predictasiax_exchange import PredictasiaxExchange
from hummingbot.connector.trading_rule import TradingRule
from hummingbot.core.data_type.common import OrderType, TradeType
from hummingbot.core.data_type.in_flight_order import OrderState
from hummingbot.core.data_type.trade_fee import AddedToCostTradeFee

MARKET = "btc-200k-2026"
YES_PAIR = "BTC_200K_2026_YES-USDT"
NO_PAIR = "BTC_200K_2026_NO-USDT"
ORDERS_URL = re.compile(r"^https://api\.predictasiax\.com/v1/orders(\?.*)?$")
MARKETS_URL = re.compile(r"^https://api\.predictasiax\.com/v1/markets\?.*$")
FILLS_URL = re.compile(r"^https://api\.predictasiax\.com/v1/fills\?.*$")
EXCHANGE_ORDER_ID = "6f1c2a52-4c6e-4a43-9f2f-0d1a1e7b2c11"


def env(data):
    return json.dumps({"data": data, "meta": {"ts_ms": 1}})


class PredictasiaxExchangeTests(IsolatedAsyncioWrapperTestCase):
    level = 0

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.log_records = []
        self.exchange = PredictasiaxExchange(
            predictasiax_api_key="sk_live_test",  # noqa: mock
            trading_pairs=[YES_PAIR, NO_PAIR],
        )
        self.exchange.logger().setLevel(1)
        self.exchange.logger().addHandler(self)
        # REST order entry; the WebSocket path has its own tests below.
        self.ws_entry = self.exchange._order_entry
        self.exchange._order_entry = None
        self.exchange._set_trading_pair_symbol_map(bidict({f"{MARKET}:YES": YES_PAIR, f"{MARKET}:NO": NO_PAIR}))
        for pair in (YES_PAIR, NO_PAIR):
            self.exchange._trading_rules[pair] = TradingRule(
                pair, min_order_size=CONSTANTS.SIZE_QUANTUM, min_price_increment=CONSTANTS.FINE_TICK,
                min_base_amount_increment=CONSTANTS.SIZE_QUANTUM, min_notional_size=CONSTANTS.SIZE_QUANTUM)

    def handle(self, record):
        self.log_records.append(record)

    def _is_logged(self, level: str, message: str) -> bool:
        return any(r.levelname == level and message in r.getMessage() for r in self.log_records)

    def _track(self, client_id="PAXB1", trade_type=TradeType.BUY, price="0.42", amount="10",
               exchange_order_id=EXCHANGE_ORDER_ID, order_type=OrderType.LIMIT, pair=YES_PAIR):
        self.exchange.start_tracking_order(
            order_id=client_id, exchange_order_id=exchange_order_id, trading_pair=pair,
            trade_type=trade_type, price=Decimal(price), amount=Decimal(amount), order_type=order_type)
        order = self.exchange.in_flight_orders[client_id]
        order.creation_timestamp = 1796278000.0
        return order

    @staticmethod
    def _sent_json(mock_api, method="POST", url_part="/v1/orders"):
        for (m, url), calls in mock_api.requests.items():
            if m == method and url_part in str(url):
                return calls[-1].kwargs
        raise AssertionError("request not sent")

    # ----- properties -----

    def test_properties(self):
        ex = self.exchange
        self.assertEqual("predictasiax", ex.name)
        self.assertEqual(CONSTANTS.DEFAULT_DOMAIN, ex.domain)
        self.assertEqual(CONSTANTS.MAX_ORDER_ID_LEN, ex.client_order_id_max_length)
        self.assertEqual("PAX", ex.client_order_id_prefix)
        self.assertEqual(CONSTANTS.MARKETS_PATH_URL, ex.trading_rules_request_path)
        self.assertEqual(CONSTANTS.MARKETS_PATH_URL, ex.trading_pairs_request_path)
        self.assertEqual(CONSTANTS.HEALTH_PATH_URL, ex.check_network_request_path)
        self.assertEqual([YES_PAIR, NO_PAIR], ex.trading_pairs)
        self.assertTrue(ex.is_cancel_request_in_exchange_synchronous)
        self.assertTrue(ex.is_trading_required)
        self.assertEqual(CONSTANTS.RATE_LIMITS, ex.rate_limits_rules)
        self.assertEqual([OrderType.LIMIT, OrderType.LIMIT_MAKER, OrderType.MARKET], ex.supported_order_types())
        self.assertEqual("sk_live_test", ex.authenticator.api_key)
        self.assertFalse(ex._is_request_exception_related_to_time_synchronizer(Exception("x")))
        self.assertTrue(ex._is_order_not_found_during_status_update_error(IOError("ORDER_NOT_FOUND: x")))
        self.assertTrue(ex._is_order_not_found_during_cancelation_error(IOError("ORDER_NOT_FOUND: x")))
        self.assertFalse(ex._is_order_not_found_during_cancelation_error(IOError("timeout")))
        self.assertEqual("SEED_POLITICS_6F5_YES", ex.base_asset_for("seed_politics-6f5", "YES"))

    async def test_noop_updates(self):
        await self.exchange._update_time_synchronizer()

    # ----- fees -----

    @aioresponses()
    async def test_update_trading_fees_reads_the_published_curve(self, mock_api):
        url = re.compile(r"^https://api\.predictasiax\.com/v1/fees/estimate\?.*$")
        mock_api.get(url, body=env({"paf": {"base_bps": "30", "floor_bps": "5", "ceiling_bps": "40"}}))
        await self.exchange._update_trading_fees()
        self.assertEqual((Decimal("30"), Decimal("5"), Decimal("40")), self.exchange._paf_bps)
        params = self._sent_json(mock_api, method="GET", url_part="/v1/fees/estimate")["params"]
        self.assertEqual(MARKET, params["market_id"])
        mock_api.get(url, body=env({"paf": {"base_bps": "20"}}))
        await self.exchange._update_trading_fees()
        self.assertEqual((Decimal("30"), Decimal("5"), Decimal("40")), self.exchange._paf_bps)
        self.assertTrue(self._is_logged("WARNING", "Could not read the platform fee curve"))
        mock_api.get(url, body=env({"paf": {"base_bps": "20", "floor_bps": "9", "ceiling_bps": "8"}}))
        await self.exchange._update_trading_fees()
        self.assertEqual((Decimal("30"), Decimal("5"), Decimal("40")), self.exchange._paf_bps)

    async def test_update_trading_fees_without_markets(self):
        self.exchange._set_trading_pair_symbol_map(bidict())
        with patch.object(self.exchange, "_initialize_trading_pair_symbol_map", return_value=None):
            await self.exchange._update_trading_fees()
        self.assertEqual((CONSTANTS.PAF_BASE_BPS, CONSTANTS.PAF_FLOOR_BPS, CONSTANTS.PAF_CEILING_BPS),
                         self.exchange._paf_bps)

    def test_taker_fee_rate_follows_the_curve(self):
        rate = self.exchange.taker_fee_rate
        self.assertEqual(Decimal("0.002"), rate(Decimal("0.5")))
        self.assertEqual(Decimal("0.0008"), rate(Decimal("0.09")))                   # floor
        self.assertEqual(Decimal("0.0004"), rate(Decimal("0.09"), is_pair_fill=True))     # fill between two buyers pays half
        self.assertEqual(Decimal("0.0019352"), rate(Decimal("0.41")))
        self.assertEqual(CONSTANTS.TAKER_FEE_CEILING, rate(Decimal("NaN")))
        self.assertEqual(CONSTANTS.TAKER_FEE_CEILING, rate(Decimal("1")))
        self.exchange._paf_bps = (Decimal("200"), Decimal("8"), Decimal("25"))
        self.assertEqual(Decimal("0.0025"), rate(Decimal("0.5")))                    # ceiling

    def test_price_quantization_follows_tick_grid(self):
        q = self.exchange.quantize_order_price
        self.assertEqual(Decimal("0.039"), q(YES_PAIR, Decimal("0.0395")))
        self.assertEqual(Decimal("0.04"), q(YES_PAIR, Decimal("0.045")))
        self.assertEqual(Decimal("0.55"), q(YES_PAIR, Decimal("0.5555")))
        self.assertEqual(Decimal("0.96"), q(YES_PAIR, Decimal("0.9605")))
        self.assertEqual(Decimal("0.965"), q(YES_PAIR, Decimal("0.965")))
        self.assertEqual(Decimal("0.001"), q(YES_PAIR, Decimal("0.0001")))
        self.assertEqual(Decimal("0.999"), q(YES_PAIR, Decimal("0.9999")))
        self.assertTrue(q(YES_PAIR, Decimal("NaN")).is_nan())

    def test_get_fee(self):
        fee = self.exchange._get_fee("BTC_200K_2026_YES", "USDT", OrderType.LIMIT, TradeType.BUY,
                                     Decimal("10"), Decimal("0.5"), is_maker=False)
        self.assertEqual(Decimal("0.002"), fee.percent)
        fee = self.exchange._get_fee("BTC_200K_2026_YES", "USDT", OrderType.MARKET, TradeType.SELL,
                                     Decimal("10"), Decimal("NaN"))
        self.assertEqual(CONSTANTS.TAKER_FEE_CEILING, fee.percent)
        self.assertFalse(isinstance(fee, AddedToCostTradeFee))
        fee = self.exchange._get_fee("BTC_200K_2026_YES", "USDT", OrderType.LIMIT_MAKER, TradeType.BUY,
                                     Decimal("10"), Decimal("0.5"))
        self.assertEqual(Decimal("0"), fee.percent)

    # ----- markets -----

    @aioresponses()
    async def test_markets_paginate_and_map_to_pairs(self, mock_api):
        mock_api.get(MARKETS_URL, body=env({"markets": [
            {"id": MARKET, "status": "open"}, {"id": "btc_200k_2026", "status": "open"},
        ], "page": {"next_cursor": "c2"}}))
        mock_api.get(MARKETS_URL, body=env({"markets": [
            {"id": "old-market", "status": "settled"}, {"id": ""},
        ], "page": {"next_cursor": None}}))
        info = await self.exchange._make_trading_pairs_request()
        self.assertEqual(4, len(info["markets"]))
        self.exchange._initialize_trading_pair_symbols_from_exchange_info(info)
        mapping = await self.exchange.trading_pair_symbol_map()
        self.assertEqual(YES_PAIR, mapping[f"{MARKET}:YES"])
        self.assertNotIn("btc_200k_2026:YES", mapping)
        self.assertTrue(self._is_logged("WARNING", "already used by"))
        self.assertEqual(("old-market", "NO"), await self.exchange.market_and_outcome("OLD_MARKET_NO-USDT"))
        rules = await self.exchange._format_trading_rules(info)
        self.assertEqual({YES_PAIR, NO_PAIR}, {r.trading_pair for r in rules})
        self.assertEqual(CONSTANTS.FINE_TICK, rules[0].min_price_increment)
        cursors = [c.kwargs["params"].get("cursor") for calls in mock_api.requests.values() for c in calls]
        self.assertEqual([None, "c2"], cursors)

    @aioresponses()
    async def test_trading_rules_request(self, mock_api):
        mock_api.get(MARKETS_URL, body=env({"markets": [{"id": MARKET, "status": "open"}], "page": {}}))
        self.assertEqual({"markets": [{"id": MARKET, "status": "open"}]},
                         await self.exchange._make_trading_rules_request())

    @aioresponses()
    async def test_network_check(self, mock_api):
        mock_api.get(web_utils.public_rest_url(CONSTANTS.HEALTH_PATH_URL), body=env({"status": "ok"}))
        await self.exchange._make_network_check_request()

    # ----- placing orders -----

    @aioresponses()
    async def test_place_limit_order_and_process_taker_fills(self, mock_api):
        mock_api.post(ORDERS_URL, body=json.dumps({"ok": True, "data": {
            "ok": True, "status": "PARTIAL", "order_id": EXCHANGE_ORDER_ID, "resting_size": 4,
            "fills": [{"maker_id": "m1", "size": 5, "price": "0.41", "trade_id": "t1"}],
            "mint_fills": [{"counterparty_id": "c1", "size": 1, "price": "0.42", "trade_id": "t2"},
                           {"counterparty_id": "c2", "size": 0, "price": "0.42", "trade_id": "t3"}],
        }, "attribution": {}}))
        order = self._track(exchange_order_id=None)
        await self.exchange._place_order_and_process_update(order)
        await asyncio.sleep(0.01)
        sent = self._sent_json(mock_api)
        self.assertEqual("PAXB1", sent["headers"]["Idempotency-Key"])
        self.assertEqual({"market_id": MARKET, "side": "yes", "action": "buy", "size": "10",
                          "client_order_id": "PAXB1", "order_type": "limit", "price": "0.42"},
                         json.loads(sent["data"]))
        self.assertEqual(EXCHANGE_ORDER_ID, order.exchange_order_id)
        self.assertEqual(Decimal("6"), order.executed_amount_base)
        self.assertEqual(OrderState.PARTIALLY_FILLED, order.current_state)
        fill = order.order_fills["t1"]
        self.assertEqual(Decimal("0.41"), fill.fill_price)
        self.assertEqual([("USDT", Decimal("2.05") * Decimal("0.0019352"))],
                         [(f.token, f.amount) for f in fill.fee.flat_fees])
        pair_fill = order.order_fills["t2"]
        self.assertEqual([("USDT", Decimal("0.42") * self.exchange.taker_fee_rate(Decimal("0.42")) / 2)],
                         [(f.token, f.amount) for f in pair_fill.fee.flat_fees])

    @aioresponses()
    async def test_fills_with_all_other_outcomes_are_read_from_the_fills(self, mock_api):
        mock_api.post(ORDERS_URL, body=json.dumps({"ok": True, "data": {
            "ok": True, "status": "PARTIAL", "order_id": EXCHANGE_ORDER_ID, "resting_size": 4,
            "fills": [{"maker_id": "m1", "size": 2, "price": "0.41", "trade_id": "t1"}],
            "nway_mint_fills": [{"fill_size": 4, "parties": 3, "trade_ids": ["t2"]}],
        }, "attribution": {}}))
        row = {"order_id": EXCHANGE_ORDER_ID, "role": "taker"}
        mock_api.get(FILLS_URL, body=env({"fills": [
            {**row, "trade_id": "t2", "size": "4", "price": "0.4", "fee_usdt": "0.003"},
            {**row, "trade_id": "t1", "size": "2", "price": "0.41", "fee_usdt": "0.001"},
        ], "next_cursor": None}))
        order = self._track(exchange_order_id=None)
        await self.exchange._place_order_and_process_update(order)
        await asyncio.sleep(0.01)
        self.assertEqual(Decimal("6"), order.executed_amount_base)
        self.assertEqual({"t1": Decimal("0.41"), "t2": Decimal("0.4")},
                         {k: f.fill_price for k, f in order.order_fills.items()})
        self.assertEqual([("USDT", Decimal("0.003"))],
                         [(f.token, f.amount) for f in order.order_fills["t2"].fee.flat_fees])

    @aioresponses()
    async def test_place_post_only_sell_on_no(self, mock_api):
        mock_api.post(ORDERS_URL, body=json.dumps({"ok": True, "data": {
            "ok": True, "status": "OPEN", "order_id": EXCHANGE_ORDER_ID}}))
        order_id, _ = await self.exchange._place_order(
            "PAXS1", NO_PAIR, Decimal("3"), TradeType.SELL, OrderType.LIMIT_MAKER, Decimal("0.6"))
        self.assertEqual(EXCHANGE_ORDER_ID, order_id)
        body = json.loads(self._sent_json(mock_api)["data"])
        self.assertEqual(("no", "sell", "post_only", "0.6"),
                         (body["side"], body["action"], body["order_type"], body["price"]))

    @aioresponses()
    async def test_market_order_is_sent_as_bounded_ioc(self, mock_api):
        mock_api.post(ORDERS_URL, body=json.dumps({"ok": True, "data": {
            "ok": True, "status": "FILLED", "order_id": EXCHANGE_ORDER_ID}}))
        with patch.object(self.exchange, "get_price_for_volume",
                          return_value=MagicMock(result_price=0.41234)):
            await self.exchange._place_order(
                "PAXB2", YES_PAIR, Decimal("3"), TradeType.BUY, OrderType.MARKET, Decimal("NaN"))
        body = json.loads(self._sent_json(mock_api)["data"])
        self.assertEqual(("ioc", "0.4124"), (body["order_type"], body["price"]))

    @aioresponses()
    async def test_market_order_keeps_the_price_it_was_checked_at(self, mock_api):
        mock_api.post(ORDERS_URL, body=json.dumps({"ok": True, "data": {
            "ok": True, "status": "FILLED", "order_id": EXCHANGE_ORDER_ID}}))
        await self.exchange._place_order(
            "PAXB2", YES_PAIR, Decimal("3"), TradeType.BUY, OrderType.MARKET, Decimal("0.4125"))
        body = json.loads(self._sent_json(mock_api)["data"])
        self.assertEqual(("ioc", "0.4125"), (body["order_type"], body["price"]))

    def test_taker_price_bounds(self):
        # no price, no order: a market order is never sent with a bound that lets it fill at any price
        for no_price in ({"side_effect": Exception("no book")}, {"return_value": MagicMock(result_price=float("nan"))},
                         {"return_value": MagicMock(result_price=0)}):
            with patch.object(self.exchange, "get_price_for_volume", **no_price):
                for is_buy in (True, False):
                    with self.assertRaises(ValueError):
                        self.exchange._taker_price(YES_PAIR, is_buy, Decimal("1"))
        with patch.object(self.exchange, "get_price_for_volume", return_value=MagicMock(result_price=0.33339)):
            self.assertEqual(Decimal("0.3333"), self.exchange._taker_price(YES_PAIR, False, Decimal("1")))
        with patch.object(self.exchange, "get_price_for_volume", return_value=MagicMock(result_price=1.5)):
            self.assertEqual(CONSTANTS.MAX_PRICE, self.exchange._taker_price(YES_PAIR, True, Decimal("1")))

    @aioresponses()
    async def test_rejected_order_raises(self, mock_api):
        mock_api.post(ORDERS_URL, body=json.dumps({"ok": False, "data": {
            "ok": False, "status": "REJECTED", "reject_reason": "insufficient_balance"}}))
        with self.assertRaisesRegex(IOError, "insufficient_balance"):
            await self.exchange._place_order(
                "PAXB3", YES_PAIR, Decimal("3"), TradeType.BUY, OrderType.LIMIT, Decimal("0.5"))
        mock_api.post(ORDERS_URL, body=json.dumps({"ok": True, "data": {
            "ok": True, "status": "REJECTED", "reject_reason": "market_closed"}}))
        with self.assertRaisesRegex(IOError, "market_closed"):
            await self.exchange._place_order(
                "PAXB3", YES_PAIR, Decimal("3"), TradeType.BUY, OrderType.LIMIT, Decimal("0.5"))

    @aioresponses()
    async def test_unexpected_placement_responses_raise(self, mock_api):
        mock_api.post(ORDERS_URL, body=json.dumps({"ok": True, "data": "oops"}))
        with self.assertRaisesRegex(IOError, "Error submitting order"):
            await self.exchange._place_order(
                "PAXB4", YES_PAIR, Decimal("3"), TradeType.BUY, OrderType.LIMIT, Decimal("0.5"))
        mock_api.post(ORDERS_URL, body=json.dumps({"ok": True, "data": {"ok": True, "status": "OPEN"}}))
        with self.assertRaisesRegex(IOError, "no order id"):
            await self.exchange._place_order(
                "PAXB5", YES_PAIR, Decimal("3"), TradeType.BUY, OrderType.LIMIT, Decimal("0.5"))

    @patch.object(CONSTANTS, "DUPLICATE_RESEND_DELAY", 0)
    @aioresponses()
    async def test_duplicate_placement_is_resent_until_the_exchange_names_the_order(self, mock_api):
        mock_api.post(ORDERS_URL, body=json.dumps({"ok": True, "data": {"ok": True, "status": "DUPLICATE", "order_id": None, "duplicate": True}}))
        mock_api.post(ORDERS_URL, body=json.dumps({"ok": True, "data": {
            "ok": True, "status": "DUPLICATE", "order_id": EXCHANGE_ORDER_ID, "duplicate": True}}))
        order_id, _ = await self.exchange._place_order(
            "PAXB6", YES_PAIR, Decimal("3"), TradeType.BUY, OrderType.LIMIT, Decimal("0.5"))
        self.assertEqual(EXCHANGE_ORDER_ID, order_id)
        posts = [c for (m, _), calls in mock_api.requests.items() if m == "POST" for c in calls]
        self.assertEqual(["PAXB6", "PAXB6"], [c.kwargs["headers"]["Idempotency-Key"] for c in posts])
        self.assertFalse(any(m == "GET" for m, _ in mock_api.requests))

    @patch.object(CONSTANTS, "DUPLICATE_RESEND_DELAY", 0)
    @aioresponses()
    async def test_duplicate_placement_found_by_client_order_id(self, mock_api):
        mock_api.post(ORDERS_URL, body=json.dumps({"ok": True, "data": {"ok": True, "status": "DUPLICATE", "order_id": None, "duplicate": True}}), repeat=True)
        same = {"side": "YES", "action": "BUY", "size": "3", "price": "0.5", "status": "OPEN"}
        # Not listed on the first read; the row naming the client order id decides, never a guess.
        mock_api.get(ORDERS_URL, body=env({"orders": [], "next_cursor": None}))
        mock_api.get(ORDERS_URL, body=env({"orders": [dict(same, id=EXCHANGE_ORDER_ID, client_order_id="PAXB6")],
                                           "next_cursor": None}))
        order_id, _ = await self.exchange._place_order(
            "PAXB6", YES_PAIR, Decimal("3"), TradeType.BUY, OrderType.LIMIT, Decimal("0.5"))
        self.assertEqual(EXCHANGE_ORDER_ID, order_id)
        self.assertEqual(1 + CONSTANTS.DUPLICATE_RESEND_ATTEMPTS,
                         sum(len(calls) for (m, _), calls in mock_api.requests.items() if m == "POST"))
        gets = [c.kwargs["params"] for (m, _), calls in mock_api.requests.items() if m == "GET" for c in calls]
        self.assertEqual([{"client_order_id": "PAXB6", "limit": CONSTANTS.ORDERS_PAGE_LIMIT}] * 2, gets)

    @patch.object(CONSTANTS, "DUPLICATE_RESEND_DELAY", 0)
    @aioresponses()
    async def test_duplicate_placement_never_guessed_from_other_orders(self, mock_api):
        # Rows without this client order id (another order with the same values, or a server that
        # ignored the filter) are never taken for the order.
        mock_api.post(ORDERS_URL, body=json.dumps({"ok": True, "data": {"ok": True, "status": "DUPLICATE", "order_id": None, "duplicate": True}}), repeat=True)
        same = {"side": "YES", "action": "BUY", "size": "3", "price": "0.5", "status": "OPEN"}
        mock_api.get(ORDERS_URL, body=env({"orders": [dict(same, id="a"), dict(same, id="b", client_order_id="PAXB5")],
                                           "next_cursor": None}), repeat=True)
        with self.assertRaisesRegex(IOError, "no order id"):
            await self.exchange._place_order(
                "PAXB6", YES_PAIR, Decimal("3"), TradeType.BUY, OrderType.LIMIT, Decimal("0.5"))
        self.assertEqual(CONSTANTS.DUPLICATE_LOOKUP_ATTEMPTS,
                         sum(len(calls) for (m, _), calls in mock_api.requests.items() if m == "GET"))

    @aioresponses()
    async def test_created_event_precedes_fills_made_on_arrival(self, mock_api):
        mock_api.post(ORDERS_URL, body=json.dumps({"ok": True, "data": {
            "ok": True, "status": "FILLED", "order_id": EXCHANGE_ORDER_ID,
            "fills": [{"maker_id": "m1", "size": 10, "price": "0.42", "trade_id": "t1"}]}}))
        events = []
        self.exchange._order_tracker._trigger_created_event = lambda order: events.append("created")
        self.exchange._order_tracker._trigger_filled_event = lambda **kw: events.append("filled")
        self.exchange._order_tracker._trigger_completed_event = lambda order: events.append("completed")
        order = self._track(exchange_order_id=None)
        await self.exchange._place_order_and_process_update(order)
        await asyncio.sleep(0.01)
        self.assertEqual(["created", "filled", "completed"], events)

    async def test_create_order_checks_min_notional(self):
        rule = TradingRule(YES_PAIR, min_order_size=CONSTANTS.SIZE_QUANTUM, min_price_increment=CONSTANTS.FINE_TICK,
                           min_base_amount_increment=CONSTANTS.SIZE_QUANTUM,
                           min_notional_size=CONSTANTS.MIN_ORDER_NOTIONAL)
        self.exchange._trading_rules[YES_PAIR] = rule
        placed = []

        async def place(order_id, trading_pair, amount, trade_type, order_type, price, **kwargs):
            placed.append((order_id, price))
            # The relaxed rule never outlives the checks: other orders see the real rule.
            self.assertIs(rule, self.exchange._trading_rules[YES_PAIR])
            return EXCHANGE_ORDER_ID, 0.0
        self.exchange._place_order = place
        # below 1 USDT: refused locally
        await self.exchange._create_order(TradeType.BUY, "PAXB20", YES_PAIR, Decimal("10"), OrderType.LIMIT,
                                          Decimal("0.05"))
        self.assertEqual([], placed)
        # a SELL of the whole sellable position is admitted below the minimum
        self.exchange._account_available_balances["BTC_200K_2026_YES"] = Decimal("10")
        await self.exchange._create_order(TradeType.SELL, "PAXS21", YES_PAIR, Decimal("10"), OrderType.LIMIT,
                                          Decimal("0.05"))
        self.assertEqual([("PAXS21", Decimal("0.05"))], placed)
        self.assertIs(rule, self.exchange._trading_rules[YES_PAIR])
        # a partial SELL below the minimum is not
        await self.exchange._create_order(TradeType.SELL, "PAXS22", YES_PAIR, Decimal("5"), OrderType.LIMIT,
                                          Decimal("0.05"))
        self.assertEqual(1, len(placed))
        # a market order is checked, tracked and sent at its ioc bound
        with patch.object(self.exchange, "get_price_for_volume", return_value=MagicMock(result_price=0.09)):
            await self.exchange._create_order(TradeType.BUY, "PAXB23", YES_PAIR, Decimal("12"), OrderType.MARKET)
        self.assertEqual(("PAXB23", Decimal("0.0900")), placed[-1])
        # without a price it is not sent, and the strategy is told that it failed
        await asyncio.sleep(0.01)
        failed = []
        self.exchange._order_tracker._trigger_failure_event = lambda order, *a, **kw: failed.append(order.client_order_id)
        sent = len(placed)
        with patch.object(self.exchange, "get_price_for_volume", side_effect=Exception("no book")):
            await self.exchange._create_order(TradeType.BUY, "PAXB24", YES_PAIR, Decimal("12"), OrderType.MARKET)
        await asyncio.sleep(0.01)
        self.assertEqual((sent, ["PAXB24"]), (len(placed), failed))
        self.assertNotIn("PAXB24", self.exchange._order_tracker.active_orders)

    async def test_placement_report_with_final_state(self):
        order = self._track(client_id="PAXB7", order_type=OrderType.MARKET)
        self.exchange._process_placement_report(order, EXCHANGE_ORDER_ID, {
            "status": "CANCELLED", "fills": [{"size": "2", "price": "0.4", "trade_id": "t7"},
                                             {"size": "1", "price": "0.4"}]})
        await asyncio.sleep(0.01)
        self.assertEqual(Decimal("2"), order.executed_amount_base)
        self.assertEqual(OrderState.CANCELED, order.current_state)

    # ----- cancel -----

    @aioresponses()
    async def test_cancel_results(self, mock_api):
        order = self._track()
        url = web_utils.private_rest_url(CONSTANTS.ORDER_PATH_URL.format(EXCHANGE_ORDER_ID))
        mock_api.delete(url, body=env({"ok": True, "cancelled": True, "released_collateral": "4.2"}))
        self.assertTrue(await self.exchange._place_cancel("PAXB1", order))
        mock_api.delete(url, body=env({"ok": True, "cancelled": False, "current_status": "CANCELLED"}))
        self.assertTrue(await self.exchange._place_cancel("PAXB1", order))
        mock_api.delete(url, body=env({"ok": True, "cancelled": False, "current_status": "FILLED"}))
        self.assertFalse(await self.exchange._place_cancel("PAXB1", order))
        mock_api.delete(url, body=env({"ok": True, "cancelled": False, "current_status": "not_found"}))
        with self.assertRaisesRegex(IOError, "ORDER_NOT_FOUND"):
            await self.exchange._place_cancel("PAXB1", order)

    # ----- order status and fills -----

    @aioresponses()
    async def test_order_status_and_resting_fills(self, mock_api):
        order = self._track()
        row = {"id": EXCHANGE_ORDER_ID, "market_id": MARKET, "side": "YES", "action": "BUY", "price": "0.42",
               "size": "10", "filled_size": "4", "status": "PARTIAL", "updated_at_ms": 1796278100000}
        mock_api.get(ORDERS_URL, body=env({"orders": [{"id": "x"}], "next_cursor": "n1"}))
        mock_api.get(ORDERS_URL, body=env({"orders": [row], "next_cursor": None}))
        update = await self.exchange._request_order_status(order)
        self.assertEqual(OrderState.PARTIALLY_FILLED, update.new_state)
        self.assertEqual(1796278100.0, update.update_timestamp)
        # The order list shows 4 filled: the fills list gives each fill's price, role and fee.
        maker = {"trade_id": "t_m", "order_id": EXCHANGE_ORDER_ID, "role": "maker", "price": "0.42", "size": "3",
                 "fee_usdt": "0", "executed_at_ms": 1796278050000}
        taker = {"trade_id": "t_t", "order_id": EXCHANGE_ORDER_ID, "role": "taker", "price": "0.40", "size": "1",
                 "fee_usdt": "0.000776", "executed_at_ms": 1796278001000}
        other = {"trade_id": "t_o", "order_id": "another-order", "role": "taker", "price": "0.4", "size": "1"}
        empty = {"trade_id": "t_e", "order_id": EXCHANGE_ORDER_ID, "role": "maker", "price": "0.42", "size": "0"}
        mock_api.get(FILLS_URL, body=env({"fills": [maker, other], "next_cursor": "f2"}))
        mock_api.get(FILLS_URL, body=env({"fills": [taker, empty], "next_cursor": None}))
        trades = await self.exchange._all_trade_updates_for_order(order)  # order row served from the cache
        self.assertEqual(["t_m", "t_t"], [t.trade_id for t in trades])
        self.assertEqual((Decimal("3"), Decimal("0.42"), 1796278050.0),
                         (trades[0].fill_base_amount, trades[0].fill_price, trades[0].fill_timestamp))
        self.assertEqual([], trades[0].fee.flat_fees)
        self.assertEqual((Decimal("1"), Decimal("0.40")), (trades[1].fill_base_amount, trades[1].fill_price))
        self.assertEqual([("USDT", Decimal("0.000776"))], [(f.token, f.amount) for f in trades[1].fee.flat_fees])
        fills_params = [c.kwargs["params"] for (m, url), calls in mock_api.requests.items()
                        if "/v1/fills" in str(url) for c in calls]
        self.assertEqual([{"order_id": EXCHANGE_ORDER_ID, "limit": CONSTANTS.FILLS_PAGE_LIMIT},
                          {"order_id": EXCHANGE_ORDER_ID, "limit": CONSTANTS.FILLS_PAGE_LIMIT, "cursor": "f2"}],
                         fills_params)
        for trade in trades:
            self.exchange._order_tracker.process_trade_update(trade)
        self.assertEqual(Decimal("4"), order.executed_amount_base)
        # Nothing new filled: the fills list is not read again.
        self.assertEqual([], await self.exchange._all_trade_updates_for_order(order))
        params = list(mock_api.requests.values())[0][0].kwargs["params"]
        self.assertEqual({"status": CONSTANTS.OPEN_ORDER_STATUSES, "limit": 200}, params)

    @aioresponses()
    async def test_lists_are_read_to_the_last_page(self, mock_api):
        # No page cap: 60 pages of markets are all read.
        for i in range(59):
            mock_api.get(MARKETS_URL, body=env({"markets": [{"id": f"m{i}"}], "page": {"next_cursor": f"c{i}"}}))
        mock_api.get(MARKETS_URL, body=env({"markets": [{"id": "last"}], "page": {"next_cursor": None}}))
        markets = await self.exchange.fetch_all_markets()
        self.assertEqual(60, len(markets))
        self.assertEqual("last", markets[-1]["id"])

    @aioresponses()
    async def test_a_repeated_cursor_ends_the_read(self, mock_api):
        mock_api.get(ORDERS_URL, body=env({"orders": [{"id": "a"}], "next_cursor": "same"}), repeat=True)
        rows = await self.exchange._read_pages(CONSTANTS.ORDERS_PATH_URL, {"limit": 1}, "orders",
                                               is_auth_required=True)
        self.assertEqual(2, len(rows))
        self.assertTrue(self._is_logged("WARNING", "returned cursor same twice"))

    @aioresponses()
    async def test_fill_recovery_stops_once_the_missing_size_is_listed(self, mock_api):
        order = self._track()
        row = {"id": EXCHANGE_ORDER_ID, "price": "0.42", "size": "10", "filled_size": "1", "status": "PARTIAL"}
        mock_api.get(ORDERS_URL, body=env({"orders": [row], "next_cursor": None}))
        newest = {"trade_id": "t_new", "order_id": EXCHANGE_ORDER_ID, "role": "maker", "price": "0.42",
                  "size": "1", "fee_usdt": "0"}
        mock_api.get(FILLS_URL, body=env({"fills": [newest], "next_cursor": "older"}))
        trades = await self.exchange._all_trade_updates_for_order(order)
        self.assertEqual(["t_new"], [t.trade_id for t in trades])
        self.assertEqual(1, sum(len(c) for (m, url), c in mock_api.requests.items() if "/v1/fills" in str(url)))

    @aioresponses()
    async def test_order_missing_from_list(self, mock_api):
        order = self._track()
        order_url = web_utils.private_rest_url(CONSTANTS.ORDER_PATH_URL.format(EXCHANGE_ORDER_ID))
        mock_api.get(ORDERS_URL, body=env({"orders": [], "next_cursor": None}))
        mock_api.get(order_url, status=404, body=json.dumps({"ok": False, "error": {"code": "NOT_FOUND"}}),
                     repeat=True)
        with self.assertRaisesRegex(IOError, "ORDER_NOT_FOUND"):
            await self.exchange._request_order_status(order)
        self.assertEqual([], await self.exchange._all_trade_updates_for_order(order))

    @aioresponses()
    async def test_order_no_longer_resting_is_read_by_id(self, mock_api):
        order = self._track()
        order_url = web_utils.private_rest_url(CONSTANTS.ORDER_PATH_URL.format(EXCHANGE_ORDER_ID))
        mock_api.get(ORDERS_URL, body=env({"orders": [{"id": "newer"}], "next_cursor": None}), repeat=True)
        mock_api.get(order_url, body=env({"id": EXCHANGE_ORDER_ID, "status": "CANCELLED", "filled_size": "0",
                                          "updated_at_ms": 1796278100000}))
        # The fills and the status of one poll share the read by id.
        self.assertEqual([], await self.exchange._all_trade_updates_for_order(order))
        update = await self.exchange._request_order_status(order)
        self.assertEqual(OrderState.CANCELED, update.new_state)
        # Any other error is not taken for a missing order.
        self.exchange._order_rows_by_id.clear()
        mock_api.get(order_url, status=503, body=json.dumps({"ok": False}))
        with self.assertRaises(IOError) as error:
            await self.exchange._request_order_status(order)
        self.assertFalse(self.exchange._is_order_not_found_during_status_update_error(error.exception))
        mock_api.get(order_url, body=env({"id": "another"}))
        self.assertIsNone(await self.exchange._order_row(order))

    @aioresponses()
    async def test_a_poll_never_reads_the_order_history(self, mock_api):
        # 30 tracked orders: 28 resting, 2 done. Requests per poll follow the resting orders (one
        # page here) and the orders no longer resting (one read each), not the orders ever placed.
        orders = [self._track(client_id=f"PAXB{100 + i}", exchange_order_id=f"o{i}") for i in range(30)]
        resting = [{"id": f"o{i}", "status": "OPEN", "size": "10", "filled_size": "0"} for i in range(28)]
        mock_api.get(ORDERS_URL, body=env({"orders": resting, "next_cursor": None}), repeat=True)
        for i in (28, 29):
            mock_api.get(web_utils.private_rest_url(CONSTANTS.ORDER_PATH_URL.format(f"o{i}")),
                         body=env({"id": f"o{i}", "status": "CANCELLED", "size": "10", "filled_size": "0"}))
        now = [1000.0]
        self.exchange._time = lambda: now[0]
        for order in orders:
            await self.exchange._all_trade_updates_for_order(order)
        states = [(await self.exchange._request_order_status(order)).new_state for order in orders]
        self.assertEqual([OrderState.OPEN] * 28 + [OrderState.CANCELED] * 2, states)
        self.assertEqual(3, sum(len(calls) for calls in mock_api.requests.values()))
        for calls in mock_api.requests.values():
            for call in calls:
                self.assertNotIn("from_ms", call.kwargs.get("params") or {})
        # The next poll reads the resting orders again.
        now[0] += 5
        await self.exchange._request_order_status(orders[0])
        self.assertEqual(4, sum(len(calls) for calls in mock_api.requests.values()))

    @aioresponses()
    async def test_a_slow_open_order_read_is_shared(self, mock_api):
        # The cached rows age from the end of the read, so a read longer than the TTL still serves
        # the orders that were waiting for it.
        now = [1000.0]

        def slow(url, **kwargs):
            now[0] += 10
            return CallbackResult(body=env({"orders": [{"id": "o1"}, {"id": "o2"}], "next_cursor": None}))
        self.exchange._time = lambda: now[0]
        mock_api.get(ORDERS_URL, callback=slow, repeat=True)
        first, second = [self._track(client_id=f"PAXB{i}", exchange_order_id=f"o{i}") for i in (1, 2)]
        rows = await asyncio.gather(self.exchange._order_row(first), self.exchange._order_row(second))
        self.assertEqual(["o1", "o2"], [row["id"] for row in rows])
        self.assertEqual(1, sum(len(calls) for calls in mock_api.requests.values()))

    def test_balances_count_orders_placed_since_the_last_read(self):
        self.assertFalse(self.exchange.real_time_balance_update)
        self.exchange._account_available_balances["USDT"] = Decimal("10")
        self._track(client_id="PAXB30", price="0.5", amount="4")
        self.assertEqual(Decimal("8"), self.exchange.get_available_balance("USDT"))

    async def test_order_without_exchange_id(self):
        order = self._track(exchange_order_id=None)
        update = await self.exchange._request_order_status(order)
        self.assertEqual(OrderState.PENDING_CREATE, update.new_state)
        self.assertEqual([], await self.exchange._all_trade_updates_for_order(order))

    def test_row_timestamp_fallback(self):
        self.assertEqual(5.0, self.exchange._row_timestamp({"updated_at_ms": None, "created_at_ms": "x"}, 5.0))
        self.assertEqual(2.0, self.exchange._row_timestamp({"created_at_ms": 2000}, 5.0))

    # ----- balances -----

    @aioresponses()
    async def test_update_balances(self, mock_api):
        self.exchange._account_balances["STALE_YES"] = Decimal("1")
        self.exchange._account_available_balances["STALE_YES"] = Decimal("1")
        mock_api.get(web_utils.private_rest_url(CONSTANTS.BALANCE_PATH_URL), body=env({"balances": [
            {"asset": "USDT", "free": "90.5", "reserved": "9.5", "total": "100"}]}))
        mock_api.get(web_utils.private_rest_url(CONSTANTS.POSITIONS_PATH_URL), body=env({"positions": [
            {"market_id": MARKET, "side": "YES", "type": "normal", "lots": 20},
            {"market_id": MARKET, "side": "YES", "type": "other", "lots": 5},
            {"market_id": MARKET, "side": "NO", "lots": 0},
            {"market_id": MARKET, "side": "MAYBE", "lots": 3},
        ]}))
        mock_api.get(ORDERS_URL, body=env({"orders": [
            {"market_id": MARKET, "side": "YES", "action": "SELL", "size": "10", "filled_size": "2"},
            {"market_id": MARKET, "side": "YES", "action": "BUY", "size": "10", "filled_size": "0"},
        ], "next_cursor": "n"}))
        mock_api.get(ORDERS_URL, body=env({"orders": [
            {"market_id": MARKET, "side": "YES", "action": "SELL", "size": "1", "filled_size": "0"},
        ], "next_cursor": None}))
        await self.exchange._update_balances()
        self.assertEqual(Decimal("100.0"), self.exchange.get_balance("USDT"))
        self.assertEqual(Decimal("90.5"), self.exchange.get_available_balance("USDT"))
        self.assertEqual(Decimal("25"), self.exchange.get_balance("BTC_200K_2026_YES"))
        self.assertEqual(Decimal("16"), self.exchange.get_available_balance("BTC_200K_2026_YES"))
        self.assertNotIn("STALE_YES", self.exchange._account_balances)
        self.assertNotIn("BTC_200K_2026_NO", self.exchange._account_balances)

    # ----- user stream -----

    async def test_account_event_triggers_poll(self):
        queue = asyncio.Queue()
        self.exchange._user_stream_tracker._user_stream = queue
        self.exchange._open_order_rows = (0, {})
        self.exchange._order_rows_by_id["o"] = (0, {})
        queue.put_nowait({"type": "user_orders_update"})
        task = self.local_event_loop.create_task(self.exchange._user_stream_event_listener())
        for _ in range(50):
            await asyncio.sleep(0.01)
            if self.exchange._poll_notifier.is_set():
                break
        task.cancel()
        self.assertTrue(self.exchange._poll_notifier.is_set())
        self.assertIsNone(self.exchange._open_order_rows)
        self.assertEqual({}, self.exchange._order_rows_by_id)

    async def test_bad_account_event_is_logged(self):
        queue = asyncio.Queue()
        self.exchange._user_stream_tracker._user_stream = queue
        queue.put_nowait(None)
        with patch.object(self.exchange, "_sleep", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await self.exchange._user_stream_event_listener()
        self.assertTrue(self._is_logged("ERROR", "Unexpected error in user stream listener loop."))

    async def test_last_traded_price(self):
        with patch.object(self.exchange._orderbook_ds, "get_last_traded_prices",
                          return_value={YES_PAIR: 0.3}):
            self.assertEqual(0.3, await self.exchange._get_last_traded_price(YES_PAIR))

    # ----- order entry on the WebSocket -----

    def _ws(self, place=None, cancel=None):
        entry = MagicMock()
        entry.place = AsyncMock(return_value=place)
        entry.cancel = AsyncMock(return_value=cancel)
        entry.stop = AsyncMock()
        self.exchange._order_entry = entry
        return entry

    def test_order_entry_only_when_trading(self):
        self.assertIsNotNone(self.ws_entry)
        self.assertIsNone(PredictasiaxExchange(predictasiax_api_key="sk_live_test",  # noqa: mock
                                               trading_pairs=[], trading_required=False)._order_entry)

    @patch.object(CONSTANTS, "FILLS_RETRY_DELAY", 0)
    @aioresponses()
    async def test_ws_placement_reads_fills_made_on_arrival(self, mock_api):
        entry = self._ws(place={"type": "order_ack", "ok": True, "data": {
            "order_id": EXCHANGE_ORDER_ID, "client_order_id": "PAXB1", "status": "PARTIAL",
            "filled_size": "6", "resting_size": "4", "trade_ids": ["t1", "t2"], "reject_reason": None}})
        t1 = {"trade_id": "t1", "order_id": EXCHANGE_ORDER_ID, "role": "taker", "price": "0.41", "size": "5",
              "fee_usdt": "0.004", "executed_at_ms": 1796278001000}
        mock_api.get(FILLS_URL, body=env({"fills": [t1], "next_cursor": None}))
        mock_api.get(FILLS_URL, body=env({"fills": [
            t1, {"trade_id": "t2", "role": "taker", "price": "0.42", "size": "1", "fee_usdt": "0.0002"},
            {"trade_id": "t0", "role": "maker", "price": "0.42", "size": "2", "fee_usdt": "0"}], "next_cursor": None}))
        order = self._track(exchange_order_id=None)
        await self.exchange._place_order_and_process_update(order)
        await asyncio.sleep(0.01)
        sent = entry.place.call_args.args[0]
        self.assertEqual({"market_id": MARKET, "side": "yes", "action": "buy", "size": "10",
                          "client_order_id": "PAXB1", "order_type": "limit", "price": "0.42"}, sent)
        self.assertFalse(any(m == "POST" for m, _ in mock_api.requests))
        params = self._sent_json(mock_api, method="GET", url_part="/v1/fills")["params"]
        self.assertEqual({"order_id": EXCHANGE_ORDER_ID, "limit": CONSTANTS.FILLS_PAGE_LIMIT}, params)
        self.assertEqual(Decimal("6"), order.executed_amount_base)
        self.assertEqual(OrderState.PARTIALLY_FILLED, order.current_state)
        self.assertEqual(["t1", "t2"], sorted(order.order_fills))
        fill = order.order_fills["t1"]
        self.assertEqual((Decimal("0.41"), 1796278001.0), (fill.fill_price, fill.fill_timestamp))
        self.assertEqual([("USDT", Decimal("0.004"))], [(f.token, f.amount) for f in fill.fee.flat_fees])

    @patch.object(CONSTANTS, "FILLS_RETRY_DELAY", 0)
    @aioresponses()
    async def test_ws_placement_fills_matched_by_trade_id(self, mock_api):
        # The fills list and the order_ack name a fill by the same trade id: a listing whose sizes
        # already add up is not taken until every acked id is in it, and nothing else is taken.
        self._ws(place={"ok": True, "data": {"order_id": EXCHANGE_ORDER_ID, "status": "FILLED", "filled_size": "6",
                                             "trade_ids": ["t_7939ab21c73c4c539683ae1858f9e0e0_1",
                                                           "t_7939ab21c73c4c539683ae1858f9e0e0_2"]}})
        first = {"trade_id": "t_7939ab21c73c4c539683ae1858f9e0e0_1", "role": "taker", "price": "0.08", "size": "5",
                 "fee_usdt": "0.0007"}
        other = {"trade_id": "t_0000_1", "role": "taker", "price": "0.08", "size": "1", "fee_usdt": "0.0001"}
        second = {"trade_id": "t_7939ab21c73c4c539683ae1858f9e0e0_2", "role": "taker", "price": "0.07", "size": "1",
                  "fee_usdt": "0.00005"}
        mock_api.get(FILLS_URL, body=env({"fills": [first, other], "next_cursor": None}))
        mock_api.get(FILLS_URL, body=env({"fills": [second, other, first], "next_cursor": None}))
        order = self._track(exchange_order_id=None)
        await self.exchange._place_order_and_process_update(order)
        await asyncio.sleep(0.01)
        self.assertEqual(2, sum(len(calls) for (m, _), calls in mock_api.requests.items() if m == "GET"))
        self.assertEqual(sorted([first["trade_id"], second["trade_id"]]), sorted(order.order_fills))
        self.assertEqual(Decimal("6"), order.executed_amount_base)

    @patch.object(CONSTANTS, "FILLS_RETRY_DELAY", 0)
    @aioresponses()
    async def test_ws_placement_without_trade_ids_matches_by_size(self, mock_api):
        self._ws(place={"ok": True, "data": {"order_id": EXCHANGE_ORDER_ID, "status": "FILLED", "filled_size": "6"}})
        t1 = {"trade_id": "a1", "role": "taker", "price": "0.41", "size": "6", "fee_usdt": "0.004"}
        mock_api.get(FILLS_URL, body=env({"fills": [t1], "next_cursor": None}))
        order = self._track(exchange_order_id=None)
        await self.exchange._place_order_and_process_update(order)
        await asyncio.sleep(0.01)
        self.assertEqual(["a1"], sorted(order.order_fills))

    @patch.object(CONSTANTS, "FILLS_RETRY_DELAY", 0)
    @patch.object(CONSTANTS, "FILLS_ATTEMPTS", 2)
    @aioresponses()
    async def test_ws_placement_fills_not_listed_yet(self, mock_api):
        self._ws(place={"ok": True, "data": {"order_id": EXCHANGE_ORDER_ID, "status": "FILLED",
                                             "filled_size": "10", "trade_ids": ["t1"]}})
        mock_api.get(FILLS_URL, status=503, body=json.dumps({"ok": False}))
        mock_api.get(FILLS_URL, body=env({"fills": [], "next_cursor": None}))
        order = self._track(exchange_order_id=None)
        await self.exchange._place_order_and_process_update(order)
        await asyncio.sleep(0.01)
        # Filled, but not complete until the fills are known: the order status poll supplies them.
        self.assertEqual({}, order.order_fills)
        self.assertNotEqual(OrderState.FILLED, order.current_state)
        self.assertTrue(self._is_logged("WARNING", f"Fills of order {EXCHANGE_ORDER_ID} not read"))
        self.assertTrue(self._is_logged("WARNING", "not all listed yet (0 listed)"))

    async def test_ws_placement_without_fills_or_rejected(self):
        self._ws(place={"ok": True, "data": {"order_id": EXCHANGE_ORDER_ID, "status": "OPEN", "filled_size": "0"}})
        order_id, _ = await self.exchange._place_order(
            "PAXS1", NO_PAIR, Decimal("3"), TradeType.SELL, OrderType.LIMIT_MAKER, Decimal("0.6"))
        self.assertEqual(EXCHANGE_ORDER_ID, order_id)
        self._ws(place={"ok": False, "data": {"status": "REJECTED", "reject_reason": "insufficient_balance"},
                        "error": {"code": "ORDER_REJECTED", "message": "insufficient_balance: free=0"}})
        with self.assertRaisesRegex(IOError, "ORDER_REJECTED: insufficient_balance"):
            await self.exchange._place_order(
                "PAXB3", YES_PAIR, Decimal("3"), TradeType.BUY, OrderType.LIMIT, Decimal("0.5"))
        self._ws(place={"ok": False, "error": {"code": "TIER_LIMIT_EXCEEDED", "message": "daily notional cap"}})
        with self.assertRaisesRegex(IOError, "TIER_LIMIT_EXCEEDED"):
            await self.exchange._place_order(
                "PAXB4", YES_PAIR, Decimal("3"), TradeType.BUY, OrderType.LIMIT, Decimal("0.5"))

    @patch.object(CONSTANTS, "DUPLICATE_RESEND_DELAY", 0)
    @aioresponses()
    async def test_ws_duplicate_adopts_the_earlier_order(self, mock_api):
        self._ws(place={"ok": True, "data": {"order_id": None, "status": "DUPLICATE", "filled_size": "0"}})
        # The repeats go over REST, with the same client order id.
        mock_api.post(ORDERS_URL, body=json.dumps({"ok": True, "data": {"ok": True, "status": "DUPLICATE", "order_id": None, "duplicate": True}}), repeat=True)
        mock_api.get(ORDERS_URL, body=env({"orders": [
            {"id": EXCHANGE_ORDER_ID, "side": "YES", "action": "BUY", "size": "3", "price": "0.5",
             "client_order_id": "PAXB6", "status": "OPEN"}],
            "next_cursor": None}))
        order_id, _ = await self.exchange._place_order(
            "PAXB6", YES_PAIR, Decimal("3"), TradeType.BUY, OrderType.LIMIT, Decimal("0.5"))
        self.assertEqual(EXCHANGE_ORDER_ID, order_id)

    @aioresponses()
    async def test_ws_unavailable_places_over_rest(self, mock_api):
        entry = self._ws(place=None)
        mock_api.post(ORDERS_URL, body=json.dumps({"ok": True, "data": {
            "ok": True, "status": "OPEN", "order_id": EXCHANGE_ORDER_ID}}))
        order_id, _ = await self.exchange._place_order(
            "PAXB7", YES_PAIR, Decimal("3"), TradeType.BUY, OrderType.LIMIT, Decimal("0.5"))
        self.assertEqual(EXCHANGE_ORDER_ID, order_id)
        entry.place.assert_awaited_once()
        self.assertEqual("PAXB7", self._sent_json(mock_api)["headers"]["Idempotency-Key"])

    @aioresponses()
    async def test_ws_cancel_results(self, mock_api):
        order = self._track()
        entry = self._ws(cancel={"ok": True, "data": {"order_id": EXCHANGE_ORDER_ID, "cancelled": True}})
        self.assertTrue(await self.exchange._place_cancel("PAXB1", order))
        entry.cancel.assert_awaited_once_with(EXCHANGE_ORDER_ID)
        self._ws(cancel={"ok": True, "data": {"cancelled": False, "status": "CANCELLED"}})
        self.assertTrue(await self.exchange._place_cancel("PAXB1", order))
        self._ws(cancel={"ok": True, "data": {"cancelled": False, "status": "FILLED"}})
        self.assertFalse(await self.exchange._place_cancel("PAXB1", order))
        self._ws(cancel={"ok": False, "data": {"cancelled": False, "status": "not_found"}})
        with self.assertRaisesRegex(IOError, "ORDER_NOT_FOUND"):
            await self.exchange._place_cancel("PAXB1", order)
        self._ws(cancel={"ok": False, "error": {"code": "VALIDATION_FAILED", "message": "order_id"}})
        with self.assertRaisesRegex(IOError, "VALIDATION_FAILED"):
            await self.exchange._place_cancel("PAXB1", order)
        self._ws(cancel=None)
        url = web_utils.private_rest_url(CONSTANTS.ORDER_PATH_URL.format(EXCHANGE_ORDER_ID))
        mock_api.delete(url, body=env({"ok": True, "cancelled": True}))
        self.assertTrue(await self.exchange._place_cancel("PAXB1", order))

    async def test_stop_network_closes_the_order_socket(self):
        entry = self._ws()
        await self.exchange.stop_network()
        entry.stop.assert_awaited_once()
        self.exchange._order_entry = None
        await self.exchange.stop_network()

    def test_fee_type(self):
        trade = self.exchange._trade_update(self._track(client_id="PAXB9"), EXCHANGE_ORDER_ID, "t", Decimal("1"),
                                            Decimal("0.5"), is_taker=True, timestamp=3.0)
        self.assertIsInstance(trade.fee, AddedToCostTradeFee)
        self.assertEqual(3.0, trade.fill_timestamp)
        self.assertGreater(self.exchange._time(), 1_700_000_000)
