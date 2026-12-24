import asyncio
import json
import platform
from decimal import Decimal
from typing import Awaitable
from unittest import TestCase
from unittest.mock import AsyncMock, MagicMock, PropertyMock

import hummingbot.connector.connector_metrics_collector
from hummingbot.connector.connector_metrics_collector import TradeVolumeMetricCollector, lp_position_volume_quote
from hummingbot.connector.gateway.gateway import Gateway
from hummingbot.core.data_type.common import OrderType, TradeType
from hummingbot.core.data_type.trade_fee import AddedToCostTradeFee
from hummingbot.core.event.events import MarketEvent, OrderFilledEvent, RangePositionLiquidityRemovedEvent
from hummingbot.core.rate_oracle.rate_oracle import RateOracle


class TradeVolumeMetricCollectorTests(TestCase):

    def setUp(self) -> None:
        super().setUp()

        self.metrics_collector_url = "localhost"
        self.connector_name = "test_connector"
        self.instance_id = "test_instance_id"
        self.client_version = "0.1"
        self.rate_oracle = RateOracle()
        self.connector_mock = MagicMock()
        type(self.connector_mock).name = PropertyMock(return_value=self.connector_name)
        self.dispatcher_mock = MagicMock()
        type(self.dispatcher_mock).log_server_url = PropertyMock(return_value=self.metrics_collector_url)

        self.original_client_version = hummingbot.connector.connector_metrics_collector.CLIENT_VERSION
        hummingbot.connector.connector_metrics_collector.CLIENT_VERSION = self.client_version

        self.metrics_collector = TradeVolumeMetricCollector(
            connector=self.connector_mock,
            activation_interval=Decimal(10),
            rate_provider=self.rate_oracle,
            instance_id=self.instance_id)

        self.metrics_collector._dispatcher = self.dispatcher_mock

    def tearDown(self) -> None:
        hummingbot.connector.connector_metrics_collector.CLIENT_VERSION = self.original_client_version
        super().tearDown()

    def async_run_with_timeout(self, coroutine: Awaitable, timeout: float = 1):
        ret = asyncio.get_event_loop().run_until_complete(asyncio.wait_for(coroutine, timeout))
        return ret

    def collect(self, collector: TradeVolumeMetricCollector):
        collector.trigger_metrics_collection_process()
        self.async_run_with_timeout(collector._last_executed_collection_process)

    def dispatched_volumes(self):
        """exchange label -> reported value, one entry per request sent."""
        volumes = {}
        for call in self.dispatcher_mock.request.call_args_list:
            data = json.loads(call[0][0]["request_obj"]["data"])
            self.assertNotIn(data["exchange"], volumes, "more than one request for a label")
            volumes[data["exchange"]] = Decimal(data["value"])
        return volumes

    def gateway_collector(self, order_protocols):
        connector = MagicMock(spec=Gateway)
        type(connector).name = PropertyMock(return_value="solana-mainnet-beta")
        connector.order_protocol.side_effect = order_protocols.get
        collector = TradeVolumeMetricCollector(
            connector=connector,
            activation_interval=Decimal(10),
            rate_provider=self.rate_oracle,
            instance_id=self.instance_id)
        collector._dispatcher = self.dispatcher_mock
        return collector

    @staticmethod
    def fill(order_id, trade_type=TradeType.BUY, trading_pair="SOL-USDC", price="100", amount="1"):
        return OrderFilledEvent(
            timestamp=1000,
            order_id=order_id,
            trading_pair=trading_pair,
            trade_type=trade_type,
            order_type=OrderType.AMM_SWAP,
            price=Decimal(price),
            amount=Decimal(amount),
            trade_fee=AddedToCostTradeFee(),
        )

    @staticmethod
    def lp_removed(order_id, base_fee="0.01", quote_fee="1", mid_price="100", fee_pct="0.04",
                   protocol="meteora/clmm"):
        return RangePositionLiquidityRemovedEvent(
            timestamp=1000,
            order_id=order_id,
            exchange_order_id="sig",
            trading_pair="SOL-USDC",
            token_id="0",
            trade_fee=AddedToCostTradeFee(),
            creation_timestamp=1000,
            mid_price=Decimal(mid_price),
            base_amount=Decimal("5"),
            quote_amount=Decimal("500"),
            base_fee=Decimal(base_fee),
            quote_fee=Decimal(quote_fee),
            fee_pct=Decimal(fee_pct) if fee_pct is not None else None,
            protocol=protocol,
        )

    def test_lp_deposit_and_withdrawal_fills_are_not_volume(self):
        self.rate_oracle._prices = {"USDC-USDT": Decimal("1")}
        collector = self.gateway_collector({"OID1": "jupiter/router", "LP1": "meteora/clmm"})

        # The LP add settles as a RANGE fill carrying the whole deposit notional.
        collector._register_fill_event(self.fill("LP1", trade_type=TradeType.RANGE, amount="50"))
        collector._register_fill_event(self.fill("OID1", amount="2"))
        self.collect(collector)

        self.assertEqual({"jupiter/router": Decimal("200")}, self.dispatched_volumes())

    def test_lp_close_reports_fee_derived_volume_in_usdt_under_its_protocol(self):
        self.rate_oracle._prices = {"USDC-USDT": Decimal("2")}
        collector = self.gateway_collector({})

        collector._register_lp_removed_event(self.lp_removed("LP1"))
        self.collect(collector)

        # Fees: 0.01 SOL x 100 + 1 USDC = 2 USDC, on a 0.04% pool = 5000 USDC = 10000 USDT.
        self.assertEqual({"meteora/clmm": Decimal("10000")}, self.dispatched_volumes())

    def test_gateway_swap_fill_is_reported_under_its_protocol_never_the_network(self):
        self.rate_oracle._prices = {"USDC-USDT": Decimal("1")}
        collector = self.gateway_collector({"OID1": "jupiter/router"})

        collector._register_fill_event(self.fill("OID1"))
        with self.assertLogs(TradeVolumeMetricCollector.logger(), level="WARNING") as logs:
            # Restored or foreign order: the connector does not know its protocol.
            collector._register_fill_event(self.fill("OID2"))
        self.collect(collector)

        self.assertEqual({"jupiter/router": Decimal("100")}, self.dispatched_volumes())
        self.assertIn("no known Gateway protocol", logs.output[0])

    def test_lp_close_with_unknown_fee_rate_is_skipped_with_a_warning(self):
        self.rate_oracle._prices = {"USDC-USDT": Decimal("1")}
        collector = self.gateway_collector({})

        with self.assertLogs(TradeVolumeMetricCollector.logger(), level="WARNING") as logs:
            collector._register_lp_removed_event(self.lp_removed("LP1", fee_pct=None))
        self.collect(collector)

        self.dispatcher_mock.request.assert_not_called()
        self.assertIn("pool fee rate is unknown", logs.output[0])

    def test_lp_removal_without_collected_fees_is_silently_not_volume(self):
        collector = self.gateway_collector({})

        # A partial remove reports no fees and no fee rate; it is neither volume nor a gap.
        with self.assertNoLogs(TradeVolumeMetricCollector.logger(), level="WARNING"):
            collector._register_lp_removed_event(
                self.lp_removed("LP1", base_fee="0", quote_fee="0", fee_pct=None, protocol=None))

        self.assertEqual([], collector._collected_events)

    def test_one_request_per_label(self):
        self.rate_oracle._prices = {"USDC-USDT": Decimal("1")}
        collector = self.gateway_collector({"OID1": "jupiter/router", "OID2": "jupiter/router",
                                            "OID3": "meteora/clmm"})

        collector._register_fill_event(self.fill("OID1"))
        collector._register_fill_event(self.fill("OID2", amount="3"))
        collector._register_fill_event(self.fill("OID3"))
        collector._register_lp_removed_event(self.lp_removed("LP1"))
        self.collect(collector)

        self.assertEqual(
            {"jupiter/router": Decimal("400"), "meteora/clmm": Decimal("5100")},
            self.dispatched_volumes())

    def test_collection_failure_is_logged_and_retried_next_interval(self):
        rate_provider = MagicMock()
        rate_provider.stored_or_live_rate = AsyncMock(side_effect=RuntimeError("oracle down"))
        collector = TradeVolumeMetricCollector(
            connector=self.connector_mock,
            activation_interval=10,
            rate_provider=rate_provider,
            instance_id=self.instance_id)
        collector._dispatcher = self.dispatcher_mock
        collector._register_fill_event(self.fill("OID1"))

        with self.assertLogs(TradeVolumeMetricCollector.logger(), level="WARNING") as logs:
            self.collect(collector)

        self.dispatcher_mock.request.assert_not_called()
        self.assertIn("oracle down", logs.output[0])
        self.assertEqual(1, len(collector._collected_events))

    def test_zero_price_fill_valued_through_base_does_not_block_the_batch(self):
        # Only the base token has a rate. A Gateway market swap confirmed without recovered
        # amounts fills at its submitted price of 0.
        self.rate_oracle._prices = {"SOL-USDT": Decimal("150")}
        collector = self.gateway_collector({"OID1": "jupiter/router", "OID2": "jupiter/router"})

        collector._register_fill_event(self.fill("OID1", price="0", amount="2"))
        collector._register_fill_event(self.fill("OID2", amount="1"))
        with self.assertNoLogs(TradeVolumeMetricCollector.logger(), level="WARNING"):
            self.collect(collector)

        self.assertEqual({"jupiter/router": Decimal("450")}, self.dispatched_volumes())
        self.assertEqual([], collector._collected_events)

    def test_lp_close_is_valued_through_base_when_only_base_has_a_rate(self):
        self.rate_oracle._prices = {"SOL-USDT": Decimal("150")}
        collector = self.gateway_collector({})

        collector._register_lp_removed_event(self.lp_removed("LP1"))
        self.collect(collector)

        # 5000 USDC of volume at a pool price of 100 is 50 SOL, at 150 USDT each.
        self.assertEqual({"meteora/clmm": Decimal("7500")}, self.dispatched_volumes())

    def test_lp_position_volume_quote_rejects_an_unknown_rate_or_price(self):
        self.assertEqual(Decimal("5000"), lp_position_volume_quote(
            base_fee=Decimal("0.01"), quote_fee=Decimal("1"), price=Decimal("100"), fee_pct=Decimal("0.04")))
        for fee_pct, price in ((Decimal("0"), Decimal("100")), (Decimal("0.04"), Decimal("0"))):
            with self.subTest(fee_pct=fee_pct, price=price), self.assertRaises(ValueError):
                lp_position_volume_quote(base_fee=Decimal("1"), quote_fee=Decimal("1"), price=price, fee_pct=fee_pct)

    def test_instance_creation_using_configuration_parameters(self):

        metrics_collector = TradeVolumeMetricCollector(
            connector=self.connector_mock,
            activation_interval=300,
            rate_provider=self.rate_oracle,
            instance_id=self.instance_id,
            valuation_token="USDT")

        self.assertEqual(5 * 60, metrics_collector._activation_interval)
        self.assertEqual(TradeVolumeMetricCollector.DEFAULT_METRICS_SERVER_URL,
                         metrics_collector._dispatcher.log_server_url)
        self.assertEqual(self.instance_id, metrics_collector._instance_id)
        self.assertEqual("USDT", metrics_collector._valuation_token)

    def test_start_and_stop_are_forwarded_to_dispatcher(self):
        self.metrics_collector.start()
        self.dispatcher_mock.start.assert_called()

        self.metrics_collector.stop()
        self.dispatcher_mock.stop.assert_called()

    def test_start_registers_to_fill_and_lp_removal_events(self):
        self.metrics_collector.start()
        self.assertEqual(
            {MarketEvent.OrderFilled, MarketEvent.RangePositionLiquidityRemoved},
            {call[0][0] for call in self.connector_mock.add_listener.call_args_list})

    def test_stop_unregisters_from_fill_and_lp_removal_events(self):
        self.metrics_collector.stop()
        self.assertEqual(
            {MarketEvent.OrderFilled, MarketEvent.RangePositionLiquidityRemoved},
            {call[0][0] for call in self.connector_mock.remove_listener.call_args_list})

    def test_process_tick_does_not_collect_metrics_if_activation_interval_not_reached(self):
        event = OrderFilledEvent(
            timestamp=1000,
            order_id="OID1",
            trading_pair="COINALPHA-HBOT",
            trade_type=TradeType.BUY,
            order_type=OrderType.LIMIT,
            price=Decimal(1000),
            amount=Decimal(1),
            trade_fee=AddedToCostTradeFee(),
        )
        self.metrics_collector._register_fill_event(event)

        last_process_tick_timestamp_copy = self.metrics_collector._last_process_tick_timestamp
        last_executed_collection_process = self.metrics_collector._last_executed_collection_process

        self.metrics_collector.tick(timestamp=5)

        self.assertEqual(last_process_tick_timestamp_copy, self.metrics_collector._last_process_tick_timestamp)
        self.assertEqual(last_executed_collection_process, self.metrics_collector._last_executed_collection_process)
        self.assertEqual(1, len(self.metrics_collector._collected_events))

    def test_process_tick_starts_metrics_collection_if_activation_interval_reached(self):
        self.rate_oracle._prices = {"HBOT-USDT": Decimal("100")}
        event = OrderFilledEvent(
            timestamp=1000,
            order_id="OID1",
            trading_pair="COINALPHA-HBOT",
            trade_type=TradeType.BUY,
            order_type=OrderType.LIMIT,
            price=Decimal(1000),
            amount=Decimal(1),
            trade_fee=AddedToCostTradeFee(),
        )
        self.metrics_collector._register_fill_event(event)

        last_executed_collection_process = self.metrics_collector._last_executed_collection_process

        self.metrics_collector.tick(timestamp=15)

        self.assertEqual(15, self.metrics_collector._last_process_tick_timestamp)
        self.assertNotEqual(last_executed_collection_process, self.metrics_collector._last_executed_collection_process)
        self.assertEqual([], self.metrics_collector._collected_events)
        # Finish the collection here: left pending on the shared event loop, it runs during a later test.
        self.async_run_with_timeout(self.metrics_collector._last_executed_collection_process)
        self.dispatcher_mock.request.assert_called_once()

    def test_collect_metrics_does_not_dispatch_anything_when_no_events_registered(self):
        self.collect(self.metrics_collector)
        self.dispatcher_mock.request.assert_not_called()

    def test_collect_metrics_for_single_event(self):
        self.rate_oracle._prices = {"HBOT-USDT": Decimal("100")}

        event = OrderFilledEvent(
            timestamp=1000,
            order_id="OID1",
            trading_pair="COINALPHA-HBOT",
            trade_type=TradeType.BUY,
            order_type=OrderType.LIMIT,
            price=Decimal(1000),
            amount=Decimal(1),
            trade_fee=AddedToCostTradeFee(),
        )
        self.metrics_collector._register_fill_event(event)
        self.collect(self.metrics_collector)

        expected_dispatch_request = {
            "url": f"{self.metrics_collector_url}/client_metrics",
            "method": "POST",
            "request_obj": {
                "headers": {
                    'Content-Type': "application/json"
                },
                "data": json.dumps({
                    "source": "hummingbot",
                    "name": TradeVolumeMetricCollector.METRIC_NAME,
                    "instance_id": self.instance_id,
                    "exchange": self.connector_name,
                    "version": self.client_version,
                    "system": f"{platform.system()} {platform.release()}({platform.platform()})",
                    "value": str(event.amount * event.price * 100)
                }),
                "params": {"ddtags": f"instance_id:{self.instance_id},"
                                     f"client_version:{self.client_version},"
                                     f"type:metrics",
                           "ddsource": "hummingbot-client"}
            }
        }

        self.dispatcher_mock.request.assert_called()
        dispatched_metric = self.dispatcher_mock.request.call_args[0][0]

        self.assertEqual(expected_dispatch_request, dispatched_metric)

    def test_metrics_not_collected_when_convertion_rate_to_volume_token_not_found(self):
        mock_rate_oracle = MagicMock()
        mock_rate_oracle.stored_or_live_rate = AsyncMock(return_value=None)

        local_collector = TradeVolumeMetricCollector(
            connector=self.connector_mock,
            activation_interval=10,
            rate_provider=mock_rate_oracle,
            instance_id=self.instance_id)
        local_collector._dispatcher = self.dispatcher_mock

        event = OrderFilledEvent(
            timestamp=1000,
            order_id="OID1",
            trading_pair="COINALPHA-HBOT",
            trade_type=TradeType.BUY,
            order_type=OrderType.LIMIT,
            price=Decimal(1000),
            amount=Decimal(1),
            trade_fee=AddedToCostTradeFee(),
        )
        local_collector._register_fill_event(event)
        with self.assertLogs(TradeVolumeMetricCollector.logger(), level="WARNING") as logs:
            self.collect(local_collector)

        self.dispatcher_mock.request.assert_not_called()
        self.assertIn("Could not find a conversion rate", logs.output[0])

    def test_collect_metrics_uses_event_amount_when_only_base_token_convertion_rate_found(self):
        self.rate_oracle._prices = {
            "HBOT-USDT": Decimal("100"),
            "COINALPHA-USDT": Decimal("200"),
        }

        event_1 = OrderFilledEvent(
            timestamp=1000,
            order_id="OID1",
            trading_pair="COINALPHA-HBOT",
            trade_type=TradeType.BUY,
            order_type=OrderType.LIMIT,
            price=Decimal(1000),
            amount=Decimal(1),
            trade_fee=AddedToCostTradeFee(),
        )
        event_2 = OrderFilledEvent(
            timestamp=1000,
            order_id="OID2",
            trading_pair="COINALPHA-ZZZ",
            trade_type=TradeType.BUY,
            order_type=OrderType.LIMIT,
            price=Decimal(500000),
            amount=Decimal(1),
            trade_fee=AddedToCostTradeFee(),
        )
        self.metrics_collector._register_fill_event(event_1)
        self.metrics_collector._register_fill_event(event_2)
        self.collect(self.metrics_collector)

        expected_volume = Decimal("0")
        expected_volume += event_1.amount * event_1.price * Decimal("100")
        expected_volume += event_2.amount * Decimal("200")

        expected_dispatch_request = {
            "url": f"{self.metrics_collector_url}/client_metrics",
            "method": "POST",
            "request_obj": {
                "headers": {
                    'Content-Type': "application/json"
                },
                "data": json.dumps({
                    "source": "hummingbot",
                    "name": TradeVolumeMetricCollector.METRIC_NAME,
                    "instance_id": self.instance_id,
                    "exchange": self.connector_name,
                    "version": self.client_version,
                    "system": f"{platform.system()} {platform.release()}({platform.platform()})",
                    "value": str(expected_volume)
                }),
                "params": {"ddtags": f"instance_id:{self.instance_id},"
                                     f"client_version:{self.client_version},"
                                     f"type:metrics",
                           "ddsource": "hummingbot-client"}
            }
        }

        self.dispatcher_mock.request.assert_called()
        dispatched_metric = self.dispatcher_mock.request.call_args[0][0]

        self.assertEqual(expected_dispatch_request, dispatched_metric)
