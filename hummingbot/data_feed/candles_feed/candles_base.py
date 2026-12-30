import asyncio
import os
import time
from collections import deque
from typing import TYPE_CHECKING, List, Optional

import numpy as np
import pandas as pd
from bidict import bidict

from hummingbot.core.api_throttler.async_throttler import AsyncThrottler
from hummingbot.core.network_base import NetworkBase
from hummingbot.core.network_iterator import NetworkStatus
from hummingbot.core.utils.async_utils import safe_ensure_future
from hummingbot.core.web_assistant.connections.data_types import RESTMethod, WSJSONRequest
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory
from hummingbot.core.web_assistant.ws_assistant import WSAssistant
from hummingbot.data_feed.candles_feed.data_types import HistoricalCandlesConfig

if TYPE_CHECKING:
    from hummingbot.connector.connector_base import ConnectorBase


class CandlesBase(NetworkBase):
    """
    This class serves as a base class for fetching and storing candle data from a cryptocurrency exchange.
    The class uses the Rest and WS Assistants for all the IO operations, and a double-ended queue to store candles.
    Also implements the Throttler module for API rate limiting, but it's not so necessary since the realtime data should
    be updated via websockets mainly.
    """
    interval_to_seconds = bidict({
        "1s": 1,
        "1m": 60,
        "3m": 180,
        "5m": 300,
        "15m": 900,
        "30m": 1800,
        "1h": 3600,
        "2h": 7200,
        "4h": 14400,
        "6h": 21600,
        "8h": 28800,
        "12h": 43200,
        "1d": 86400,
        "3d": 259200,
        "1w": 604800,
        "1M": 2592000
    })
    columns = ["timestamp", "open", "high", "low", "close", "volume", "quote_asset_volume",
               "n_trades", "taker_buy_base_volume", "taker_buy_quote_volume"]

    def __init__(self, trading_pair: str, interval: str = "1m", max_records: int = 150):
        super().__init__()
        async_throttler = AsyncThrottler(rate_limits=self.rate_limits)
        self._api_factory = WebAssistantsFactory(throttler=async_throttler)
        self.max_records = max_records
        self._candles = deque(maxlen=max_records)
        self._listen_candles_task: Optional[asyncio.Task] = None
        self._fill_candles_task: Optional[asyncio.Task] = None
        self._trading_pair = trading_pair
        # Optional reference to the backing connector (same exchange). When present, the feed reuses
        # the connector's public symbol map and cached exchange-data instead of fetching them itself.
        # Set post-construction via attach_connector(); None keeps the standalone behaviour untouched.
        self._connector: Optional["ConnectorBase"] = None
        # Synchronous fallback resolution; re-resolved through the connector (when present) lazily in
        # initialize_exchange_data() so subclasses still see a populated value at construction time.
        self._ex_trading_pair = self.get_exchange_trading_pair(trading_pair)
        self._ws_candle_available = asyncio.Event()
        # True once the exchange gives no candles older than the ones in _candles (a market younger than max_records)
        self._historical_candles_exhausted = False
        self._ping_timeout = None
        self._exchange_data_initialized = False
        if interval in self.intervals.keys():
            self.interval = interval
        else:
            # A bare ``raise`` here re-raised nothing: there is no active
            # exception in this branch, so it surfaced as
            # ``RuntimeError: No active exception to re-raise`` and buried the
            # one fact the caller needs — which interval was refused, and which
            # ones the feed does serve.
            raise ValueError(
                f"Interval {interval} is not supported for {type(self).__name__}. "
                f"Available intervals: {list(self.intervals.keys())}"
            )

    def attach_connector(self, connector: "ConnectorBase"):
        """
        Wires this feed to a backing connector for the same exchange. The feed then:
          - shares the connector's rate-limit budget (its throttler), so candle and connector REST
            traffic are accounted against a single pool instead of two when both target the same
            exchange; and
          - reuses the connector's public symbol map and already-cached exchange-data instead of
            fetching them itself, removing a redundant network call per feed.

        Throttler sharing registers the feed's own rate limits on the connector's throttler with
        ``add_rate_limits``, which is additive and skips ids already present: the connector's pool
        definitions are preserved while the candle endpoints are registered (without this, candle
        requests would not be throttled at all on the shared throttler).

        Degrades gracefully: if the connector exposes no throttler (e.g. a Gateway connector), the
        feed keeps its own; symbol/exchange-data reuse falls back to the standalone path
        (``get_exchange_trading_pair`` + the feed's own ``_initialize_exchange_data`` fetch). Wired
        post-construction by ``CandlesFactory.get_candle`` / ``MarketDataProvider`` when the same
        exchange is already present. Safe to call once right after construction.

        :param connector: The ConnectorBase instance backing this feed's exchange.
        """
        throttler = getattr(connector, "throttler", None)
        if throttler is not None:
            throttler.add_rate_limits(self.rate_limits)
            self._api_factory = WebAssistantsFactory(throttler=throttler)
        self._connector = connector

    async def _resolve_exchange_symbol(self) -> str:
        """
        Resolves the exchange-notation symbol for this feed's trading pair. When a connector is
        attached, it reuses the connector's public symbol map
        (``exchange_symbol_associated_to_pair``, lazily initialised), which is authoritative for the
        exchange and removes the per-subclass string transform. Any failure (symbol map not ready,
        pair absent, connector without the method) falls back to the subclass'
        ``get_exchange_trading_pair`` so standalone behaviour is always preserved.

        :return: The trading pair in exchange notation.
        """
        if self._connector is not None:
            try:
                return await self._connector.exchange_symbol_associated_to_pair(self._trading_pair)
            except Exception:
                self.logger().debug(
                    f"Could not resolve {self._trading_pair} via the connector symbol map; "
                    f"falling back to get_exchange_trading_pair.", exc_info=True)
        return self.get_exchange_trading_pair(self._trading_pair)

    async def start_network(self):
        """
        This method starts the network and starts a task for listen_for_subscriptions.
        """
        await self.stop_network()
        await self.initialize_exchange_data()
        self._listen_candles_task = safe_ensure_future(self.listen_for_subscriptions())

    async def stop_network(self):
        """
        This method stops the network by canceling the _listen_candles_task task.
        """
        if self._listen_candles_task is not None:
            self._listen_candles_task.cancel()
            self._listen_candles_task = None
        if self._fill_candles_task is not None:
            self._fill_candles_task.cancel()
            self._fill_candles_task = None
        # Allow exchange data to be refreshed on the next start (e.g. WS tokens that expire).
        self._exchange_data_initialized = False

    async def initialize_exchange_data(self):
        """
        Idempotent entry point that ensures the exchange-specific data is set up exactly once
        per network lifecycle. Subclasses should override ``_initialize_exchange_data`` instead
        of this method. The guard avoids redundant work when this is called repeatedly (e.g. by
        ``fetch_candles`` inside ``get_historical_candles``'s pagination loop).
        """
        if self._exchange_data_initialized:
            return
        # Re-resolve the exchange symbol through the connector when one is attached (async, lazy).
        # This runs once per network lifecycle (guarded) and before the subclass hook, so overrides
        # of _initialize_exchange_data observe the connector-resolved symbol.
        self._ex_trading_pair = await self._resolve_exchange_symbol()
        await self._initialize_exchange_data()
        self._exchange_data_initialized = True

    async def _initialize_exchange_data(self):
        """
        This method is used to set up the exchange data before starting the network.

        (I.E. get the trading pair quanto multiplier, special trading pair or symbol notation, etc.)
        """
        pass

    @property
    def ready(self):
        """
        This property returns a boolean indicating whether the _candles deque has reached its maximum length, or
        holds every candle the exchange gives when the market is younger than that.
        """
        return len(self._candles) == self._candles.maxlen or self._historical_candles_exhausted

    @property
    def name(self):
        raise NotImplementedError

    @property
    def rest_url(self):
        raise NotImplementedError

    @property
    def health_check_url(self):
        raise NotImplementedError

    @property
    def candles_url(self):
        raise NotImplementedError

    @property
    def candles_endpoint(self):
        raise NotImplementedError

    @property
    def candles_max_result_per_rest_request(self):
        raise NotImplementedError

    @property
    def wss_url(self):
        raise NotImplementedError

    @property
    def rate_limits(self):
        raise NotImplementedError

    @property
    def intervals(self):
        raise NotImplementedError

    async def check_network(self) -> NetworkStatus:
        raise NotImplementedError

    @property
    def interval_in_seconds(self):
        return self.get_seconds_from_interval(self.interval)

    @property
    def candles_df(self) -> pd.DataFrame:
        """
        This property returns the candles stored in the _candles deque as a Pandas DataFrame.
        """
        return pd.DataFrame(self._candles, columns=self.columns, dtype=float)

    def get_exchange_trading_pair(self, trading_pair):
        raise NotImplementedError

    def load_candles_from_csv(self, data_path: str):
        """
        This method loads the candles from a CSV file.
        :param data_path: data path that holds the CSV file
        """
        filename = f"candles_{self.name}_{self.interval}.csv"
        file_path = os.path.join(data_path, filename)
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"File '{file_path}' does not exist.")
        df = pd.read_csv(file_path)
        df.sort_values(by="timestamp", ascending=False, inplace=True)
        self._candles.extendleft(df.values.tolist())

    async def get_historical_candles(self, config: HistoricalCandlesConfig):
        candles_df = pd.DataFrame()
        try:
            await self.initialize_exchange_data()
            current_end_time = self._round_timestamp_to_interval_multiple(config.end_time)
            current_start_time = self._round_timestamp_to_interval_multiple(config.start_time)
            while current_end_time >= current_start_time:
                missing_records = int((current_end_time - current_start_time) / self.interval_in_seconds)
                candles = await self.fetch_candles(start_time=current_start_time,
                                                   end_time=current_end_time,
                                                   limit=missing_records)
                if len(candles) <= 1 or missing_records == 0:
                    fetched_candles_df = pd.DataFrame(candles, columns=self.columns)
                    candles_df = pd.concat([fetched_candles_df, candles_df])
                    candles_df.drop_duplicates(subset=["timestamp"], inplace=True)
                    break
                candles = candles[candles[:, 0] <= current_end_time]
                current_end_time = self.ensure_timestamp_in_seconds(candles[0][0])
                fetched_candles_df = pd.DataFrame(candles, columns=self.columns)
                candles_df = pd.concat([fetched_candles_df, candles_df])
                candles_df.drop_duplicates(subset=["timestamp"], inplace=True)
                candles_df.reset_index(drop=True, inplace=True)
                self.check_candles_sorted_and_equidistant(candles_df.values)
            candles_df = candles_df[(candles_df["timestamp"] <= config.end_time) & (candles_df["timestamp"] >= config.start_time)]
            return candles_df
        except ValueError as e:
            self.logger().error(f"Error fetching historical candles: {str(e)}")
            raise e
        except Exception as e:
            self.logger().exception(f"Error fetching historical candles: {str(e)}")
            raise e

    def check_candles_sorted_and_equidistant(self, candles: np.ndarray):
        """
        This method checks if the given candles are sorted by timestamp in ascending order and equidistant.
        :param candles: numpy array with the candles
        """
        if len(self._candles) <= 1:
            return
        timestamps = candles[:, 0].astype(float)
        if not np.all(np.diff(timestamps) >= 0):
            self.logger().warning("Candles are not sorted by timestamp in ascending order.")
            self._reset_candles()
            return
        timestamp_steps = np.unique(np.diff(timestamps))
        interval_in_seconds = self.get_seconds_from_interval(self.interval)
        if not np.all(timestamp_steps == interval_in_seconds):
            self.logger().warning("Candles are malformed. Restarting...")
            self._reset_candles()
            return

    def _reset_candles(self):
        self._ws_candle_available.clear()
        self._candles.clear()
        self._historical_candles_exhausted = False

    def _rest_payload(self, **kwargs) -> Optional[dict]:
        return None

    @property
    def _rest_method(self) -> RESTMethod:
        return RESTMethod.GET

    @property
    def _rest_throttler_limit_id(self):
        return self.candles_endpoint

    async def fetch_candles(self,
                            start_time: Optional[int] = None,
                            end_time: Optional[int] = None,
                            limit: Optional[int] = None):
        if start_time is None and end_time is None:
            raise ValueError("Either the start time or end time must be specified.")

        # Ensure exchange-specific data (e.g. symbol/coin resolution) is ready, since fetch_candles
        # can be called directly without going through start_network() or get_historical_candles().
        await self.initialize_exchange_data()

        if limit is None:
            limit = self.candles_max_result_per_rest_request

        # Request at least one candle: a zero limit collapses the request window to
        # start == end, an invalid range for exchanges like Lighter.
        candles_to_fetch = min(self.candles_max_result_per_rest_request, max(limit, 1))

        if end_time is None:
            fixed_start_time = self._calculate_start_time(start_time)
            fixed_end_time = self._calculate_end_time(start_time + self.interval_in_seconds * candles_to_fetch)
        else:
            fixed_start_time = self._calculate_start_time(end_time - self.interval_in_seconds * candles_to_fetch)
            fixed_end_time = self._calculate_end_time(end_time)

        kwargs = {
            "start_time": fixed_start_time,
            "end_time": fixed_end_time,
            "limit": limit
        }

        params = self._get_rest_candles_params(fixed_start_time,
                                               fixed_end_time)
        headers = self._get_rest_candles_headers()
        rest_assistant = await self._api_factory.get_rest_assistant()
        candles = await rest_assistant.execute_request(url=self.candles_url,
                                                       throttler_limit_id=self._rest_throttler_limit_id,
                                                       params=params,
                                                       data=self._rest_payload(**kwargs),
                                                       headers=headers,
                                                       method=self._rest_method)
        arr = self._parse_rest_candles(candles, end_time)
        if not arr:
            return np.array([]).reshape(0, 10)
        return np.array(arr).astype(float)

    def _get_rest_candles_params(self,
                                 start_time: Optional[int] = None,
                                 end_time: Optional[int] = None,
                                 limit: Optional[int] = None) -> dict:
        """
        This method returns the parameters for the candles REST request. In specific implementations, if the last candle
        is not included in rest request then when filtering the candles data, the end_time should be less than the
        actual end_time. Else, the end_time should be less or equal to the actual end_time.

        :param start_time: the start time of the candles data to fetch
        :param end_time: the end time of the candles data to fetch
        """
        raise NotImplementedError

    def _parse_rest_candles(self, data: dict, end_time: Optional[int] = None) -> List[List[float]]:
        """
        This method parses the candles data fetched from the REST API.

        - Timestamp must be in seconds
        - The array must be sorted by timestamp in ascending order. Oldest first, newest last.
        - The array must be in the format: [timestamp, open, high, low, close, volume, quote_asset_volume, n_trades,
        taker_buy_base_volume, taker_buy_quote_volume]

        :param data: the candles data fetched from the REST API
        """
        raise NotImplementedError

    def _get_rest_candles_headers(self):
        """
        This method returns the headers for the candles REST request.
        """
        pass

    @property
    def _is_last_candle_not_included_in_rest_request(self):
        return False

    @property
    def _is_first_candle_not_included_in_rest_request(self):
        return False

    def _round_timestamp_to_interval_multiple(self, timestamp: int) -> int:
        """
        This method rounds the given timestamp to the nearest multiple of the interval in seconds.
        :param timestamp: the timestamp to round
        :return: the rounded timestamp
        """
        return int(timestamp - timestamp % self.interval_in_seconds)

    def _calculate_end_time(self, end_time: Optional[int] = None):
        return end_time + self.interval_in_seconds * self._is_last_candle_not_included_in_rest_request

    def _calculate_start_time(self, start_time: Optional[int]):
        return start_time - self.interval_in_seconds * self._is_first_candle_not_included_in_rest_request

    async def _fetch_candles_before_the_oldest(self) -> np.ndarray:
        """
        This method asks for the oldest candle in the _candles deque once more, together with a whole page of time before
        it, and returns the older candles.
        If the oldest candle comes back without an older one, the market begins there. If it does not come back, the
        answer says nothing about the market (an error in the body of the response, for example). Some exchanges have no
        candles for a time without trades. The older candles behind such a gap are not returned: with them in the deque
        check_candles_sorted_and_equidistant would clear all of it.
        """
        oldest_timestamp = self._candles[0][0]
        end_time = int(oldest_timestamp) + self.interval_in_seconds
        try:
            candles = await self.fetch_candles(end_time=end_time, limit=self.candles_max_result_per_rest_request)
        except Exception:  # some exchanges, or their feeds, refuse to go back a whole page
            candles = await self.fetch_candles(end_time=end_time, limit=self._candles.maxlen - len(self._candles) + 1)
        if len(self._candles) == 0 or self._candles[0][0] != oldest_timestamp:
            return candles[:0]  # the feed was reset in the meantime
        older_candles = candles[candles[:, 0] < oldest_timestamp]
        self._historical_candles_exhausted = len(older_candles) == 0 and oldest_timestamp in candles[:, 0]
        if len(older_candles) > 0 and older_candles[-1][0] != oldest_timestamp - self.interval_in_seconds:
            return candles[:0]
        return older_candles

    async def fill_historical_candles(self):
        """
        This method fills the historical candles in the _candles deque until it reaches the maximum length or the
        exchange gives no older ones.
        """
        self._historical_candles_exhausted = False
        pause = 1.0
        while not self.ready:
            await self._ws_candle_available.wait()
            try:
                if len(self._candles) == 0:
                    continue
                end_time = self._round_timestamp_to_interval_multiple(self._candles[0][0])
                missing_records = self._candles.maxlen - len(self._candles)
                candles: np.ndarray = await self.fetch_candles(end_time=end_time, limit=missing_records)
                older_candles = candles[candles[:, 0] < end_time]
                if len(older_candles) == 0:
                    older_candles = await self._fetch_candles_before_the_oldest()
                if len(older_candles) == 0:
                    if not self._historical_candles_exhausted:
                        await self._sleep(pause)
                        pause = min(pause * 2, 60.0)
                    continue
                pause = 1.0
                records_to_add = min(missing_records, len(older_candles))
                self._candles.extendleft(older_candles[-records_to_add:][::-1])
            except asyncio.CancelledError:
                raise
            except ValueError:
                raise
            except Exception:
                self.logger().exception(
                    "Unexpected error occurred when getting historical klines. Retrying in 1 seconds...",
                )
                await self._sleep(1.0)
        if not self._historical_candles_exhausted:
            # A missing candle in the short history of a young market would be missing again after a restart
            self.check_candles_sorted_and_equidistant(np.array(self._candles))

    async def listen_for_subscriptions(self):
        """
        Connects to the candlestick websocket endpoint and listens to the messages sent by the
        exchange.
        """
        ws: Optional[WSAssistant] = None
        while True:
            try:
                ws: WSAssistant = await self._connected_websocket_assistant()
                await self._subscribe_channels(ws)
                await self._process_websocket_messages(websocket_assistant=ws)
            except asyncio.CancelledError:
                raise
            except ConnectionError as connection_exception:
                self.logger().warning(f"The websocket connection was closed ({connection_exception})")
            except Exception:
                self.logger().exception(
                    "Unexpected error occurred when listening to public klines. Retrying in 1 seconds...",
                )
                await self._sleep(1.0)
            finally:
                await self._on_order_stream_interruption(websocket_assistant=ws)

    async def _connected_websocket_assistant(self) -> WSAssistant:
        ws: WSAssistant = await self._api_factory.get_ws_assistant()
        await ws.connect(ws_url=self.wss_url, ping_timeout=self._ping_timeout)
        return ws

    @property
    def _ping_payload(self):
        return None

    async def _subscribe_channels(self, ws: WSAssistant):
        """
        Subscribes to the candles events through the provided websocket connection.
        :param ws: the websocket assistant used to connect to the exchange
        """
        try:
            subscribe_candles_request: WSJSONRequest = WSJSONRequest(payload=self.ws_subscription_payload())
            await ws.send(subscribe_candles_request)
            self.logger().info("Subscribed to public klines...")
        except asyncio.CancelledError:
            raise
        except Exception:
            self.logger().error(
                "Unexpected error occurred subscribing to public klines...",
                exc_info=True
            )
            raise

    def ws_subscription_payload(self):
        """
        This method returns the subscription payload for the websocket connection.
        """
        raise NotImplementedError

    async def _process_websocket_messages_task(self, websocket_assistant: WSAssistant):
        # TODO: Isolate ping pong logic
        async for ws_response in websocket_assistant.iter_messages():
            data = ws_response.data
            parsed_message = self._parse_websocket_message(data)
            # parsed messages may be ping or pong messages
            if isinstance(parsed_message, WSJSONRequest):
                await websocket_assistant.send(request=parsed_message)
            elif isinstance(parsed_message, dict):
                candles_row = np.array([parsed_message["timestamp"],
                                        parsed_message["open"],
                                        parsed_message["high"],
                                        parsed_message["low"],
                                        parsed_message["close"],
                                        parsed_message["volume"],
                                        parsed_message["quote_asset_volume"],
                                        parsed_message["n_trades"],
                                        parsed_message["taker_buy_base_volume"],
                                        parsed_message["taker_buy_quote_volume"]]).astype(float)
                if len(self._candles) == 0:
                    self._candles.append(candles_row)
                    self._ws_candle_available.set()
                    self._fill_candles_task = safe_ensure_future(self.fill_historical_candles())
                else:
                    latest_timestamp = int(self._candles[-1][0])
                    current_timestamp = int(parsed_message["timestamp"])
                    if current_timestamp > latest_timestamp:
                        self._candles.append(candles_row)
                    elif current_timestamp == latest_timestamp:
                        self._candles[-1] = candles_row

    async def _process_websocket_messages(self, websocket_assistant: WSAssistant):
        while True:
            try:
                await asyncio.wait_for(self._process_websocket_messages_task(websocket_assistant=websocket_assistant),
                                       timeout=self._ping_timeout)
            except asyncio.TimeoutError:
                if self._ping_timeout is not None:
                    ping_request = WSJSONRequest(payload=self._ping_payload)
                    await websocket_assistant.send(request=ping_request)

    def _parse_websocket_message(self, data: dict):
        """
        This method must be implemented by a subclass to parse the websocket message into a dictionary with the
        candlestick data.

        The extracted data is stored in a dict with the following keys:
            - timestamp: The timestamp of the candlestick in seconds.
            - open: The opening price of the candlestick.
            - high: The highest price of the candlestick.
            - low: The lowest price of the candlestick.
            - close: The closing price of the candlestick.
            - volume: The volume of the candlestick.
            - quote_asset_volume: The quote asset volume of the candlestick.
            - n_trades: The number of trades of the candlestick.
            - taker_buy_base_volume: The taker buy base volume of the candlestick.
            - taker_buy_quote_volume: The taker buy quote volume of the candlestick.

        :param data: the websocket message data
        :return: dictionary with the candlestick data
        """
        raise NotImplementedError

    @staticmethod
    async def _sleep(delay):
        """
        Function added only to facilitate patching the sleep in unit tests without affecting the asyncio module
        """
        await asyncio.sleep(delay)

    async def _on_order_stream_interruption(self, websocket_assistant: Optional[WSAssistant] = None):
        websocket_assistant and await websocket_assistant.disconnect()
        if self._fill_candles_task is not None:
            self._fill_candles_task.cancel()
            self._fill_candles_task = None
        self._ws_candle_available.clear()
        self._candles.clear()
        self._historical_candles_exhausted = False

    def get_seconds_from_interval(self, interval: str) -> int:
        """
        This method returns the number of seconds from the interval string.
        :param interval: interval string
        :return: number of seconds
        """
        return self.interval_to_seconds[interval]

    @staticmethod
    def ensure_timestamp_in_seconds(timestamp: float) -> float:
        """
        Ensure the given timestamp is in seconds.

        Args:
        - timestamp (int): The input timestamp which could be in seconds, milliseconds, or microseconds.

        Returns:
        - int: The timestamp in seconds.

        Raises:
        - ValueError: If the timestamp is not in a recognized format.
        """
        timestamp_int = int(float(timestamp))
        if timestamp_int >= 1e18:  # Nanoseconds
            return timestamp_int / 1e9
        elif timestamp_int >= 1e15:  # Microseconds
            return timestamp_int / 1e6
        elif timestamp_int >= 1e12:  # Milliseconds
            return timestamp_int / 1e3
        elif timestamp_int >= 1e9:  # Seconds
            return timestamp_int
        else:
            raise ValueError(
                "Timestamp is not in a recognized format. Must be in seconds, milliseconds, microseconds or nanoseconds.")

    @staticmethod
    def _time():
        return time.time()
