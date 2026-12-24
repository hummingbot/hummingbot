import asyncio
import json
import platform
from decimal import Decimal
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from typing import Awaitable
from unittest import TestCase
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import hummingbot.connector.connector_metrics_collector
from hummingbot.connector.connector_metrics_collector import TradeVolumeMetricCollector
from hummingbot.core.data_type.common import OrderType, TradeType
from hummingbot.core.data_type.trade_fee import AddedToCostTradeFee
from hummingbot.core.event.events import MarketEvent, OrderFilledEvent
from hummingbot.core.network_iterator import NetworkStatus
from hummingbot.core.rate_oracle.rate_oracle import RateOracle
from hummingbot.logger import log_server_client
from hummingbot.logger.log_server_client import LogServerClient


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
        self.dispatcher_mock.queue = asyncio.Queue()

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
        self.assertEqual(self.client_version, metrics_collector._client_version)
        self.assertEqual("USDT", metrics_collector._valuation_token)

    def test_start_and_stop_are_forwarded_to_dispatcher(self):
        self.metrics_collector.start()
        self.dispatcher_mock.start.assert_called()

        self.metrics_collector.stop()
        # the dispatcher is stopped once the last collection and the pending reports are done
        self.async_run_with_timeout(asyncio.sleep(0.01))
        self.dispatcher_mock.stop.assert_called()

    def test_start_registers_to_order_fill_event(self):
        self.metrics_collector.start()
        self.connector_mock.add_listener.assert_called()
        self.assertEqual(MarketEvent.OrderFilled, self.connector_mock.add_listener.call_args[0][0])

    def test_stop_unregisters_from_order_fill_event(self):
        self.metrics_collector.stop()
        self.connector_mock.remove_listener.assert_called()
        self.assertEqual(MarketEvent.OrderFilled, self.connector_mock.remove_listener.call_args[0][0])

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
        self.assertIn(event, self.metrics_collector._collected_events)

    def test_process_tick_starts_metrics_collection_if_activation_interval_reached(self):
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
        self.assertNotIn(event, self.metrics_collector._collected_events)

    def test_collect_metrics_does_not_dispatch_anything_when_no_events_registered(self):
        self.async_run_with_timeout(self.metrics_collector.collect_metrics([]))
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
        self.async_run_with_timeout(self.metrics_collector.collect_metrics([event]))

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
        self.async_run_with_timeout(local_collector.collect_metrics([event]))

        self.dispatcher_mock.request.assert_not_called()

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
        self.async_run_with_timeout(self.metrics_collector.collect_metrics([event_1, event_2]))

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


class _PendingResponse:
    """Stands in for the HTTP response of the metrics server: it arrives only when the test releases it."""

    def __init__(self, session: "_FakeSession", request_data: str):
        self._session = session
        self._request_data = request_data
        self.status = 200
        self.url = "localhost"

    async def __aenter__(self):
        self._session.started.append(self._request_data)
        self._session.in_flight.set()
        try:
            await self._session.release.wait()
        except asyncio.CancelledError:
            self._session.cancelled.append(self._request_data)
            raise
        return self

    async def __aexit__(self, *args):
        return False

    async def text(self):
        self._session.completed.append(self._request_data)
        return ""


class _FakeSession:
    """Replaces aiohttp.ClientSession, so no request ever leaves the process."""

    def __init__(self, *args, **kwargs):
        self.started = []
        self.completed = []
        self.cancelled = []
        self.in_flight = asyncio.Event()
        self.release = asyncio.Event()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def request(self, method, url, **kwargs):
        return _PendingResponse(self, kwargs["data"])


class TradeVolumeMetricCollectorStopTests(IsolatedAsyncioWrapperTestCase):
    """The real collector and the real LogServerClient; only the HTTP session and the network check are replaced."""

    def setUp(self) -> None:
        super().setUp()
        self.session = None

        def create_session(*args, **kwargs):
            self.session = _FakeSession()
            return self.session

        for patcher in (
            patch.object(log_server_client.aiohttp, "ClientSession", side_effect=create_session),
            patch.object(log_server_client.aiohttp, "TCPConnector", MagicMock()),
            patch.object(LogServerClient, "check_network", AsyncMock(return_value=NetworkStatus.CONNECTED)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.connector_mock = MagicMock()
        type(self.connector_mock).name = PropertyMock(return_value="test_connector")
        self.rate_provider = MagicMock()
        self.rate_provider.stored_or_live_rate = AsyncMock(return_value=Decimal("1"))
        self.metrics_collector = TradeVolumeMetricCollector(
            connector=self.connector_mock,
            activation_interval=Decimal(10),
            rate_provider=self.rate_provider,
            instance_id="test_instance_id")
        self.dispatcher = self.metrics_collector._dispatcher

    async def asyncTearDown(self) -> None:
        check_network_task = self.dispatcher.check_network_task
        self.dispatcher.stop()
        for task in (check_network_task, self.dispatcher.consume_queue_task):
            if task is not None:
                task.cancel()
        await asyncio.sleep(0)
        await super().asyncTearDown()

    def _fill(self, amount: str) -> OrderFilledEvent:
        return OrderFilledEvent(
            timestamp=1000,
            order_id="OID1",
            trading_pair="COINALPHA-HBOT",
            trade_type=TradeType.BUY,
            order_type=OrderType.LIMIT,
            price=Decimal("1"),
            amount=Decimal(amount),
            trade_fee=AddedToCostTradeFee(),
        )

    def _volumes(self, requests_data):
        return [json.loads(data)["value"] for data in requests_data]

    async def _wait_for(self, condition, timeout: float = 2):
        async def poll():
            while not condition():
                await asyncio.sleep(0.01)
        await asyncio.wait_for(poll(), timeout)

    async def _send_report_and_leave_it_in_flight(self, amount: str):
        self.metrics_collector.start()
        self.metrics_collector._register_fill_event(self._fill(amount))
        self.metrics_collector.trigger_metrics_collection_process()
        await self._wait_for(lambda: self.session is not None and self.session.in_flight.is_set())

    async def test_stop_lets_a_report_that_is_being_sent_finish(self):
        await self._send_report_and_leave_it_in_flight("10")

        self.metrics_collector.stop()
        # stop() has returned and everything it scheduled has had a chance to run; the response is still pending
        await asyncio.sleep(0.05)
        self.session.release.set()

        await self._wait_for(lambda: not self.dispatcher.started and self.dispatcher.consume_queue_task is None)
        self.assertEqual([], self.session.cancelled)
        self.assertEqual(["10"], self._volumes(self.session.completed))

    async def test_stop_sends_the_last_fills_after_the_report_in_flight_and_then_stops_the_dispatcher(self):
        await self._send_report_and_leave_it_in_flight("10")
        first_session = self.session
        self.metrics_collector._register_fill_event(self._fill("20"))

        self.metrics_collector.stop()
        await asyncio.sleep(0.05)
        first_session.release.set()
        await self._wait_for(lambda: len(self.session.started) + len(first_session.completed) >= 2)
        self.session.release.set()

        await self._wait_for(lambda: not self.dispatcher.started and self.dispatcher.consume_queue_task is None)
        self.assertIs(first_session, self.session)
        self.assertEqual([], self.session.cancelled)
        self.assertEqual(["10", "20"], self._volumes(self.session.completed))
        self.assertTrue(self.dispatcher.queue.empty())

    async def test_stop_does_not_wait_forever_for_a_report_that_never_completes(self):
        await self._send_report_and_leave_it_in_flight("10")

        with patch.object(TradeVolumeMetricCollector, "STOP_PENDING_REPORTS_TIMEOUT", 0.05):
            self.metrics_collector.stop()
            await self._wait_for(lambda: not self.dispatcher.started and self.dispatcher.consume_queue_task is None)

        await self._wait_for(lambda: self.session.cancelled != [])
        self.assertEqual([], self.session.completed)
