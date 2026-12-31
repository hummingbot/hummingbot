import asyncio
import threading
import time
from typing import TYPE_CHECKING, Optional, Tuple

from hummingbot.core.utils.async_utils import safe_ensure_future
from hummingbot.remote_iface.mqtt import MQTTGateway

if TYPE_CHECKING:
    from hummingbot.client.hummingbot_application import HummingbotApplication  # noqa: F401


SUBCOMMANDS = ['start', 'stop', 'restart']


class MQTTCommand:
    _mqtt_sleep_rate_connection_check: float = 1.0
    _mqtt_sleep_rate_autostart_retry: float = 10.0
    _mqtt_start_task: Optional[asyncio.Task] = None
    _mqtt_autostart_retry_max_interval: float = 60.0
    _mqtt_stop_requests: int = 0

    def _next_autostart_retry_delay(self, attempt: int) -> Tuple[float, int]:
        # Exponential backoff off the base retry rate, capped, so a sustained
        # outage logs with ever-widening gaps instead of once per cycle.
        delay = min(
            self._mqtt_sleep_rate_autostart_retry * (2 ** attempt),
            self._mqtt_autostart_retry_max_interval,
        )
        # Stop growing the exponent once the delay has saturated at the cap:
        # otherwise a sustained outage keeps doubling 2 ** attempt forever and
        # eventually raises OverflowError, which would kill the retry loop.
        if delay < self._mqtt_autostart_retry_max_interval:
            attempt += 1
        return delay, attempt

    def mqtt_start(self,  # type: HummingbotApplication
                   timeout: float = 30.0
                   ):
        if threading.current_thread() != threading.main_thread():
            self.ev_loop.call_soon_threadsafe(self.mqtt_start, timeout)
            return
        safe_ensure_future(self.start_mqtt_async(timeout=timeout),
                           loop=self.ev_loop)

    def mqtt_stop(self,  # type: HummingbotApplication
                  ):
        if threading.current_thread() != threading.main_thread():
            self.ev_loop.call_soon_threadsafe(self.mqtt_stop)
            return
        safe_ensure_future(self.stop_mqtt_async(),
                           loop=self.ev_loop)

    def mqtt_restart(self,  # type: HummingbotApplication
                     timeout: float = 30.0
                     ):
        if threading.current_thread() != threading.main_thread():
            self.ev_loop.call_soon_threadsafe(self.mqtt_restart, timeout)
            return
        safe_ensure_future(self.restart_mqtt_async(timeout=timeout),
                           loop=self.ev_loop)

    async def start_mqtt_async(self,  # type: HummingbotApplication
                               timeout: float = 30.0
                               ):
        if self._mqtt_start_task is not None and not self._mqtt_start_task.done() \
                and self._mqtt_start_task is not asyncio.current_task():
            return
        self._mqtt_start_task = asyncio.current_task()
        try:
            await self._start_mqtt_async(timeout)
        except asyncio.CancelledError:
            if self._mqtt is not None:
                self._mqtt.stop()
                self._mqtt = None
            raise
        finally:
            if self._mqtt_start_task is asyncio.current_task():
                self._mqtt_start_task = None

    async def _start_mqtt_async(self,  # type: HummingbotApplication
                                timeout: float = 30.0
                                ):
        if self._mqtt is None:
            autostart_retry_attempt = 0
            while True:
                try:
                    start_t = time.time()
                    self.logger().info('Connecting MQTT Bridge...')
                    self._mqtt = MQTTGateway(self)
                    self._mqtt.start()
                    while True:
                        if time.time() - start_t > timeout:
                            raise Exception(
                                f'Connection timed out after {timeout} seconds')
                        if self._mqtt.health:
                            self.logger().info('MQTT Bridge connected with success.')
                            break
                        await asyncio.sleep(self._mqtt_sleep_rate_connection_check)
                    break
                except Exception as e:
                    if self.client_config_map.mqtt_bridge.mqtt_autostart:
                        s, autostart_retry_attempt = self._next_autostart_retry_delay(
                            autostart_retry_attempt)
                        self.logger().error(
                            f'Failed to connect MQTT Bridge: {str(e)}. Retrying in {s} seconds.')
                        self.notify(
                            f'MQTT Bridge failed to connect to the broker, retrying in {s} seconds.'
                        )
                    else:
                        self.logger().error(
                            f'Failed to connect MQTT Bridge: {str(e)}')
                        self.notify('MQTT Bridge failed to connect to the broker.')
                    if self._mqtt is not None:
                        self._mqtt.stop()
                        self._mqtt = None

                    if self.client_config_map.mqtt_bridge.mqtt_autostart:
                        await asyncio.sleep(s)
                    else:
                        break

        else:
            self.logger().warning("MQTT Bridge is already running!")
            self.notify('MQTT Bridge is already running!')

    async def stop_mqtt_async(self,  # type: HummingbotApplication
                              ):
        self._mqtt_stop_requests += 1
        start_task = self._mqtt_start_task
        if start_task is asyncio.current_task():
            start_task = None
        gateway = self._mqtt
        start_task_cancelled = False
        if start_task is not None:
            start_task_cancelled = start_task.cancel()
            if start_task_cancelled:
                await asyncio.wait({start_task})
        if self._mqtt is not None and self._mqtt is gateway:
            try:
                self._mqtt.stop()
                self._mqtt = None
                self.logger().info("MQTT Bridge disconnected")
                self.notify('MQTT Bridge disconnected')
            except Exception as e:
                self.logger().error(f'Failed to stop MQTT Bridge: {str(e)}')
        elif start_task_cancelled:
            self.logger().info("MQTT Bridge disconnected")
            self.notify('MQTT Bridge disconnected')
        else:
            self.logger().error("MQTT is already stopped!")
            self.notify('MQTT Bridge is already stopped!')

    async def restart_mqtt_async(self,  # type: HummingbotApplication
                                 timeout: float = 2.0
                                 ):
        stop_requests = self._mqtt_stop_requests + 1
        await self.stop_mqtt_async()
        if self._mqtt_stop_requests != stop_requests:
            # Another stop (or restart) was requested while this one waited
            # for the pending start to cancel: the later request decides
            # whether the bridge comes back, so do not reconnect here.
            return
        await self.start_mqtt_async(timeout)
