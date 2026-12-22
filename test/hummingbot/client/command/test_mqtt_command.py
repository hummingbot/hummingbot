import asyncio
import time
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from test.mock.mock_mqtt_server import FakeMQTTBroker
from typing import Awaitable
from unittest.mock import MagicMock, PropertyMock, patch

from async_timeout import timeout

from hummingbot.client.config.client_config_map import ClientConfigMap
from hummingbot.client.config.config_helpers import ClientConfigAdapter
from hummingbot.client.hummingbot_application import HummingbotApplication


class RemoteIfaceMQTTTests(IsolatedAsyncioWrapperTestCase):
    # logging.Level required to receive logs from the exchange
    level = 0

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.instance_id = 'TEST_ID'
        cls.fake_err_msg = "Some error"
        cls.client_config_map = ClientConfigAdapter(ClientConfigMap())
        cls.hbapp = HummingbotApplication(client_config_map=cls.client_config_map)
        cls.client_config_map.mqtt_bridge.mqtt_port = 1888
        cls.prev_instance_id = cls.client_config_map.instance_id
        cls.client_config_map.instance_id = cls.instance_id
        cls.fake_mqtt_broker = FakeMQTTBroker()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client_config_map.instance_id = cls.prev_instance_id
        del cls.fake_mqtt_broker
        super().tearDownClass()

    def setUp(self) -> None:
        super().setUp()
        self.ev_loop: asyncio.BaseEventLoop = self.local_event_loop
        self.hbapp.ev_loop = self.ev_loop
        self.log_records = []
        self.resume_test_event = asyncio.Event()
        self.hbapp.logger().setLevel(1)
        self.hbapp.logger().addHandler(self)
        # Inject the fake aiomqtt client transport.

        def _fake_create_client(gw):
            return self.fake_mqtt_broker.create_client()
        self.create_client_patcher = patch(
            'hummingbot.remote_iface.mqtt.MQTTGateway._create_client',
            _fake_create_client
        )
        self.addCleanup(self.create_client_patcher.stop)
        self.create_client_patcher.start()
        # Hard guard: a real broker connection must never be attempted in tests.
        self.no_network_patcher = patch(
            'hummingbot.remote_iface.mqtt.aiomqtt.Client',
            side_effect=AssertionError(
                "Real aiomqtt.Client instantiated in tests — network access attempted")
        )
        self.addCleanup(self.no_network_patcher.stop)
        self.no_network_patcher.start()
        # MQTT Patch Loggers Patcher
        self.patch_loggers_patcher = patch(
            'hummingbot.remote_iface.mqtt.MQTTGateway.patch_loggers'
        )
        self.addCleanup(self.patch_loggers_patcher.stop)
        self.patch_loggers_mock = self.patch_loggers_patcher.start()
        self.patch_loggers_mock.return_value = None

    async def asyncTearDown(self):
        await self.hbapp.stop_mqtt_async()
        await asyncio.sleep(0.1)
        await super().asyncTearDown()

    def tearDown(self):
        # self.ev_loop.run_until_complete(self.hbapp.stop_mqtt_async())
        # self.ev_loop.run_until_complete(asyncio.sleep(0.1))
        self.fake_mqtt_broker.clear()
        self.create_client_patcher.stop()
        self.patch_loggers_patcher.stop()
        super().tearDown()

    def handle(self, record):
        self.log_records.append(record)

    def _is_logged(self, log_level: str, message: str) -> bool:
        return any(record.levelname == log_level and str(record.getMessage()) == str(message) for record in self.log_records)

    async def wait_for_logged(self, log_level: str, message: str):
        try:
            async with timeout(3):
                while not self._is_logged(log_level=log_level, message=message):
                    await asyncio.sleep(0.1)
        except asyncio.TimeoutError as e:
            print(f"Message: {message} was not logged.")
            print(f"Received Logs: {[record.getMessage() for record in self.log_records]}")
            raise e

    async def async_run_with_timeout(self, coroutine: Awaitable, timeout: float = 1):
        ret = await asyncio.wait_for(coroutine, timeout)
        return ret

    async def _create_exception_and_unlock_test_with_event_async(self, *args, **kwargs):
        self.resume_test_event.set()
        raise RuntimeError(self.fake_err_msg)

    def _create_exception_and_unlock_test_with_event(self, *args, **kwargs):
        self.resume_test_event.set()
        raise RuntimeError(self.fake_err_msg)

    def _create_exception_and_unlock_test_with_event_not_impl(self, *args, **kwargs):
        self.resume_test_event.set()
        raise NotImplementedError(self.fake_err_msg)

    async def test_start_mqtt_command(self):
        await self.hbapp.start_mqtt_async()
        await self.wait_for_logged("INFO", "MQTT Bridge connected with success.")

    @patch('hummingbot.remote_iface.mqtt.MQTTGateway.start')
    async def test_start_mqtt_command_fails(
        self,
        mqtt_start_mock: MagicMock,
    ):
        mqtt_start_mock.side_effect = self._create_exception_and_unlock_test_with_event
        await self.hbapp.start_mqtt_async()
        await self.wait_for_logged("ERROR", f"Failed to connect MQTT Bridge: {self.fake_err_msg}")

    @patch('hummingbot.client.command.mqtt_command.MQTTCommand._mqtt_sleep_rate_autostart_retry', new_callable=PropertyMock)
    @patch('hummingbot.remote_iface.mqtt.MQTTGateway.health', new_callable=PropertyMock)
    async def test_start_mqtt_command_retries_with_autostart(
        self,
        mqtt_health_mock: PropertyMock,
        autostart_retry_mock: PropertyMock,
    ):
        mqtt_health_mock.side_effect = self._create_exception_and_unlock_test_with_event
        autostart_retry_mock.return_value = 0.0
        self.client_config_map.mqtt_bridge.mqtt_autostart = True
        self.hbapp.mqtt_start()
        await self.async_run_with_timeout(self.resume_test_event.wait())
        await self.wait_for_logged(
            "ERROR",
            f"Failed to connect MQTT Bridge: {self.fake_err_msg}. Retrying in 0.0 seconds."
        )
        mqtt_health_mock.side_effect = lambda: True
        await self.wait_for_logged("INFO", "MQTT Bridge connected with success.")

    @patch('hummingbot.client.command.mqtt_command.MQTTCommand._mqtt_sleep_rate_autostart_retry', new_callable=PropertyMock)
    @patch('hummingbot.remote_iface.mqtt.MQTTGateway.health', new_callable=PropertyMock)
    async def test_mqtt_stop_cancels_pending_autostart_retry(
        self,
        mqtt_health_mock: PropertyMock,
        autostart_retry_mock: PropertyMock,
    ):
        mqtt_health_mock.side_effect = self._create_exception_and_unlock_test_with_event
        autostart_retry_mock.return_value = 1.0
        prev_autostart = self.client_config_map.mqtt_bridge.mqtt_autostart
        self.client_config_map.mqtt_bridge.mqtt_autostart = True
        try:
            self.hbapp.mqtt_start()
            await self.async_run_with_timeout(self.resume_test_event.wait())
            await self.wait_for_logged(
                "ERROR",
                f"Failed to connect MQTT Bridge: {self.fake_err_msg}. Retrying in 1.0 seconds."
            )
            await self.hbapp.stop_mqtt_async()
            await self.wait_for_logged("INFO", "MQTT Bridge disconnected")
            mqtt_health_mock.side_effect = lambda: True
            await asyncio.sleep(1.2)
            self.assertIsNone(self.hbapp._mqtt)
            self.assertFalse(self._is_logged("INFO", "MQTT Bridge connected with success."))
        finally:
            self.client_config_map.mqtt_bridge.mqtt_autostart = prev_autostart

    @patch('hummingbot.client.command.mqtt_command.MQTTCommand._mqtt_sleep_rate_autostart_retry', new_callable=PropertyMock)
    @patch('hummingbot.remote_iface.mqtt.MQTTGateway.health', new_callable=PropertyMock)
    async def test_mqtt_stop_cancels_pending_autostart_retry_after_repeated_start(
        self,
        mqtt_health_mock: PropertyMock,
        autostart_retry_mock: PropertyMock,
    ):
        mqtt_health_mock.side_effect = self._create_exception_and_unlock_test_with_event
        autostart_retry_mock.return_value = 1.0
        prev_autostart = self.client_config_map.mqtt_bridge.mqtt_autostart
        self.client_config_map.mqtt_bridge.mqtt_autostart = True
        try:
            self.hbapp.mqtt_start()
            await self.async_run_with_timeout(self.resume_test_event.wait())
            await self.wait_for_logged(
                "ERROR",
                f"Failed to connect MQTT Bridge: {self.fake_err_msg}. Retrying in 1.0 seconds."
            )
            self.hbapp.mqtt_start()
            await asyncio.sleep(0.1)
            await self.hbapp.stop_mqtt_async()
            await self.wait_for_logged("INFO", "MQTT Bridge disconnected")
            mqtt_health_mock.side_effect = lambda: True
            await asyncio.sleep(1.2)
            self.assertIsNone(self.hbapp._mqtt)
            self.assertFalse(self._is_logged("INFO", "MQTT Bridge connected with success."))
        finally:
            self.client_config_map.mqtt_bridge.mqtt_autostart = prev_autostart

    @patch('hummingbot.client.command.mqtt_command.MQTTCommand._mqtt_sleep_rate_autostart_retry', new_callable=PropertyMock)
    @patch('hummingbot.remote_iface.mqtt.MQTTGateway.health', new_callable=PropertyMock)
    async def test_mqtt_restart_during_pending_autostart_retry(
        self,
        mqtt_health_mock: PropertyMock,
        autostart_retry_mock: PropertyMock,
    ):
        mqtt_health_mock.side_effect = self._create_exception_and_unlock_test_with_event
        autostart_retry_mock.return_value = 1.0
        prev_autostart = self.client_config_map.mqtt_bridge.mqtt_autostart
        self.client_config_map.mqtt_bridge.mqtt_autostart = True
        try:
            self.hbapp.mqtt_start()
            await self.async_run_with_timeout(self.resume_test_event.wait())
            await self.wait_for_logged(
                "ERROR",
                f"Failed to connect MQTT Bridge: {self.fake_err_msg}. Retrying in 1.0 seconds."
            )
            mqtt_health_mock.side_effect = lambda: True
            await self.hbapp.restart_mqtt_async()
            await self.wait_for_logged("INFO", "MQTT Bridge connected with success.")
            self.assertIsNotNone(self.hbapp._mqtt)
        finally:
            self.client_config_map.mqtt_bridge.mqtt_autostart = prev_autostart

    @patch('hummingbot.client.command.mqtt_command.MQTTCommand._mqtt_sleep_rate_connection_check', new_callable=PropertyMock)
    @patch('hummingbot.client.command.mqtt_command.MQTTCommand._mqtt_sleep_rate_autostart_retry', new_callable=PropertyMock)
    @patch('hummingbot.remote_iface.mqtt.MQTTGateway.health', new_callable=PropertyMock)
    async def test_mqtt_start_cancelled_while_connecting(
        self,
        mqtt_health_mock: PropertyMock,
        autostart_retry_mock: PropertyMock,
        connection_check_mock: PropertyMock,
    ):
        mqtt_health_mock.side_effect = lambda: False
        autostart_retry_mock.return_value = 1.0
        connection_check_mock.return_value = 0.1
        prev_autostart = self.client_config_map.mqtt_bridge.mqtt_autostart
        self.client_config_map.mqtt_bridge.mqtt_autostart = True
        try:
            self.hbapp.mqtt_start()
            async with timeout(3):
                while self.hbapp._mqtt is None:
                    await asyncio.sleep(0.05)
            gateway = self.hbapp._mqtt
            await asyncio.sleep(0.2)
            start_task = self.hbapp._mqtt_start_task
            self.assertIsNotNone(start_task)
            start_task.cancel()
            await asyncio.wait({start_task})
            self.assertTrue(start_task.cancelled())
            self.assertTrue(gateway._stopped.is_set())
            self.assertIsNone(self.hbapp._mqtt)
            self.assertIsNone(self.hbapp._mqtt_start_task)
            mqtt_health_mock.side_effect = lambda: True
            await asyncio.sleep(1.5)
            self.assertIsNone(self.hbapp._mqtt)
            self.assertFalse(self._is_logged("INFO", "MQTT Bridge connected with success."))
        finally:
            self.client_config_map.mqtt_bridge.mqtt_autostart = prev_autostart

    @patch('hummingbot.client.command.mqtt_command.MQTTCommand._mqtt_sleep_rate_connection_check', new_callable=PropertyMock)
    @patch('hummingbot.client.command.mqtt_command.MQTTCommand._mqtt_sleep_rate_autostart_retry', new_callable=PropertyMock)
    @patch('hummingbot.remote_iface.mqtt.MQTTGateway.health', new_callable=PropertyMock)
    async def test_mqtt_overlapping_restarts_keep_replacement_bridge(
        self,
        mqtt_health_mock: PropertyMock,
        autostart_retry_mock: PropertyMock,
        connection_check_mock: PropertyMock,
    ):
        mqtt_health_mock.side_effect = self._create_exception_and_unlock_test_with_event
        autostart_retry_mock.return_value = 1.0
        connection_check_mock.return_value = 0.1
        prev_autostart = self.client_config_map.mqtt_bridge.mqtt_autostart
        self.client_config_map.mqtt_bridge.mqtt_autostart = True
        try:
            self.hbapp.mqtt_start()
            await self.async_run_with_timeout(self.resume_test_event.wait())
            await self.wait_for_logged(
                "ERROR",
                f"Failed to connect MQTT Bridge: {self.fake_err_msg}. Retrying in 1.0 seconds."
            )
            connect_at = time.time() + 0.5
            mqtt_health_mock.side_effect = lambda: time.time() >= connect_at
            await asyncio.gather(
                self.hbapp.restart_mqtt_async(),
                self.hbapp.restart_mqtt_async(),
            )
            await self.wait_for_logged("INFO", "MQTT Bridge connected with success.")
            self.assertIsNotNone(self.hbapp._mqtt)
            self.assertFalse(self.hbapp._mqtt._stopped.is_set())
            self.assertFalse(self._is_logged(
                "ERROR",
                "Failed to connect MQTT Bridge: 'NoneType' object has no attribute 'health'. Retrying in 1.0 seconds."
            ))
        finally:
            self.client_config_map.mqtt_bridge.mqtt_autostart = prev_autostart

    async def test_mqtt_restart_cancelled_while_stopping_pending_start(self):
        release_start_cancellation = asyncio.Event()

        async def pending_start():
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                await release_start_cancellation.wait()
                raise

        self.hbapp._mqtt_start_task = asyncio.ensure_future(pending_start())
        restart_task = asyncio.ensure_future(self.hbapp.restart_mqtt_async())
        await asyncio.sleep(0.1)
        restart_task.cancel()
        release_start_cancellation.set()
        with self.assertRaises(asyncio.CancelledError):
            await restart_task
        self.assertIsNone(self.hbapp._mqtt)
        self.assertFalse(self._is_logged("INFO", "MQTT Bridge connected with success."))

    def test_next_autostart_retry_delay_survives_long_outage_without_overflow(self):
        # Past 1,024 consecutive failures, 2 ** attempt would raise
        # OverflowError if the attempt counter kept growing unbounded after
        # the delay has already saturated at the cap. Drive well past that
        # to prove it stays bounded and the delay stays capped.
        attempt = 0
        for _ in range(2000):
            delay, attempt = self.hbapp._next_autostart_retry_delay(attempt)
        self.assertEqual(delay, self.hbapp._mqtt_autostart_retry_max_interval)
        self.assertLess(attempt, 1024)

    @patch('hummingbot.client.command.mqtt_command.MQTTCommand._mqtt_sleep_rate_connection_check', new_callable=PropertyMock)
    @patch('hummingbot.client.command.mqtt_command.MQTTCommand._mqtt_sleep_rate_autostart_retry', new_callable=PropertyMock)
    @patch('hummingbot.remote_iface.mqtt.MQTTGateway.health', new_callable=PropertyMock)
    async def test_mqtt_stop_after_overlapping_restart_leaves_bridge_stopped(
        self,
        mqtt_health_mock: PropertyMock,
        autostart_retry_mock: PropertyMock,
        connection_check_mock: PropertyMock,
    ):
        mqtt_health_mock.side_effect = self._create_exception_and_unlock_test_with_event
        autostart_retry_mock.return_value = 1.0
        connection_check_mock.return_value = 0.1
        prev_autostart = self.client_config_map.mqtt_bridge.mqtt_autostart
        self.client_config_map.mqtt_bridge.mqtt_autostart = True
        try:
            self.hbapp.mqtt_start()
            await self.async_run_with_timeout(self.resume_test_event.wait())
            await self.wait_for_logged(
                "ERROR",
                f"Failed to connect MQTT Bridge: {self.fake_err_msg}. Retrying in 1.0 seconds."
            )
            connect_at = time.time() + 0.5
            mqtt_health_mock.side_effect = lambda: time.time() >= connect_at
            # Restart is issued first and stop second, while the start task is
            # still pending: the later stop must win.
            await asyncio.gather(
                self.hbapp.restart_mqtt_async(),
                self.hbapp.stop_mqtt_async(),
            )
            await self.wait_for_logged("INFO", "MQTT Bridge disconnected")
            await asyncio.sleep(1.5)
            self.assertIsNone(self.hbapp._mqtt)
            self.assertIsNone(self.hbapp._mqtt_start_task)
            self.assertFalse(self._is_logged("INFO", "MQTT Bridge connected with success."))
        finally:
            self.client_config_map.mqtt_bridge.mqtt_autostart = prev_autostart
