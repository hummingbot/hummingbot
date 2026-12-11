import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from hummingbot.core.network_iterator import NetworkStatus, safe_ensure_future
from hummingbot.core.web_assistant.connections.data_types import RESTMethod, RESTRequest
from hummingbot.core.web_assistant.rest_pre_processors import RESTPreProcessorBase
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory
from hummingbot.data_feed.assetfeed_data_feed import assetfeed_constants as CONSTANTS
from hummingbot.data_feed.data_feed_base import DataFeedBase
from hummingbot.logger import HummingbotLogger

if TYPE_CHECKING:
    from hummingbot.core.api_throttler.async_throttler import AsyncThrottler


class AssetFeedError(Exception):
    """Raised when the AssetFeed API cannot give the data that was asked for."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


class AssetFeedAPIKeyAppender(RESTPreProcessorBase):
    def __init__(self, api_key: str):
        super().__init__()
        self._api_key = api_key

    async def pre_process(self, request: RESTRequest) -> RESTRequest:
        request.headers = request.headers or {}
        request.headers["Authorization"] = f"Bearer {self._api_key}"
        return request


def detect_attention_spike(
        coin: str,
        series: List[Dict[str, Any]],
        spike_ratio: float = CONSTANTS.DEFAULT_SPIKE_RATIO,
        min_baseline: float = CONSTANTS.MIN_BASELINE_MENTIONS,
        today: Optional[date] = None,
) -> Optional[Dict[str, Any]]:
    """
    Compares the last finished UTC day with the average of the days before it.
    The last finished day has to be yesterday, so a delayed feed never repeats an old spike.

    :param coin: coin symbol, used for the result
    :param series: daily points as `{"date": "YYYY-MM-DD", "value": number or None}`
    :param spike_ratio: how many times above the average the last day has to be
    :param min_baseline: coins with a lower average are ignored, tiny numbers jump around too much
    :param today: current UTC date; the point of this day is dropped because the day is not finished
    :return: a dict with coin, date, mentions, baseline and ratio, or None when there is no spike
    """
    today = today or datetime.now(timezone.utc).date()
    yesterday = (today - timedelta(days=1)).isoformat()
    finished = sorted((p for p in series if p["date"] < today.isoformat()), key=lambda p: p["date"])
    if not finished or finished[-1]["date"] != yesterday or finished[-1]["value"] is None:
        return None
    latest = finished[-1]
    history = [p["value"] for p in finished[:-1] if p["value"] is not None]
    if len(history) < CONSTANTS.MIN_BASELINE_DAYS:
        return None
    baseline = sum(history) / len(history)
    if baseline < min_baseline:
        return None
    ratio = latest["value"] / baseline
    if ratio < spike_ratio:
        return None
    return {
        "coin": coin.upper(),
        "date": latest["date"],
        "mentions": latest["value"],
        "baseline": round(baseline, 2),
        "ratio": round(ratio, 2),
    }


class AssetFeedDataFeed(DataFeedBase):
    """
    Data feed with the daily number of news and social mentions of crypto coins from AssetFeed.

    It does not provide prices. Every `update_interval` seconds it reads the mention history of each coin and
    keeps it in `mentions_dict`. `spikes` holds the coins whose last finished UTC day was at least `spike_ratio`
    times above the average of the days before it.

    Needs an AssetFeed API key (https://assetfeed.com/market-data/api).
    """
    _logger: Optional[HummingbotLogger] = None
    _async_throttler: Optional["AsyncThrottler"] = None

    @classmethod
    def _get_async_throttler(cls) -> "AsyncThrottler":
        """This avoids circular imports."""
        from hummingbot.core.api_throttler.async_throttler import AsyncThrottler

        if cls._async_throttler is None:
            cls._async_throttler = AsyncThrottler(CONSTANTS.RATE_LIMITS)
        return cls._async_throttler

    def __init__(
            self,
            coins: List[str],
            api_key: str,
            update_interval: float = CONSTANTS.DEFAULT_UPDATE_INTERVAL,
            spike_ratio: float = CONSTANTS.DEFAULT_SPIKE_RATIO,
    ):
        super().__init__()
        self._coins = [coin.strip().upper() for coin in coins if coin.strip()]
        self._api_key = api_key
        self._update_interval = update_interval
        self._spike_ratio = spike_ratio
        self._api_factory: Optional[WebAssistantsFactory] = None
        self._is_api_key_authorized = True
        self._mentions_dict: Dict[str, List[Dict[str, Any]]] = {}
        self._spikes: Dict[str, Dict[str, Any]] = {}
        self._refresh_task: Optional[asyncio.Task] = None

    @property
    def name(self) -> str:
        return "assetfeed_api"

    @property
    def health_check_endpoint(self) -> str:
        return CONSTANTS.BASE_REST_URL

    @property
    def coins(self) -> List[str]:
        return list(self._coins)

    @property
    def mentions_dict(self) -> Dict[str, List[Dict[str, Any]]]:
        """Daily mention points of each coin, oldest first. The point of the current UTC day is not finished."""
        return self._mentions_dict

    @property
    def spikes(self) -> Dict[str, Dict[str, Any]]:
        """
        The coins that are mentioned much more than usual, see `detect_attention_spike`.
        A spike is only listed while its day is still the last finished UTC day, so one that was found before
        midnight disappears when the data could not be updated since.
        """
        yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
        return {coin: spike for coin, spike in self._spikes.items() if spike["date"] == yesterday}

    def get_mentions(self, coin: str) -> List[Dict[str, Any]]:
        return self._mentions_dict.get(coin.upper(), [])

    def get_spike(self, coin: str) -> Optional[Dict[str, Any]]:
        return self.spikes.get(coin.upper())

    async def start_network(self):
        await self.stop_network()
        self._refresh_task = safe_ensure_future(self._refresh_loop())

    async def stop_network(self):
        self._refresh_task and self._refresh_task.cancel()
        self._refresh_task = None

    async def check_network(self) -> NetworkStatus:
        # No request here: the network check runs often and every request would count against the API key.
        return NetworkStatus.CONNECTED if self._is_api_key_authorized else NetworkStatus.NOT_CONNECTED

    def _get_api_factory(self) -> WebAssistantsFactory:
        if self._api_factory is None:
            self._api_factory = WebAssistantsFactory(
                throttler=self._get_async_throttler(),
                rest_pre_processors=[AssetFeedAPIKeyAppender(api_key=self._api_key)],
            )
        return self._api_factory

    async def _fetch_mentions(self, coin: str) -> List[Dict[str, Any]]:
        rest_assistant = await self._get_api_factory().get_rest_assistant()
        response = await rest_assistant.execute_request_and_get_response(
            url=f"{CONSTANTS.BASE_REST_URL}{CONSTANTS.MENTIONS_ENDPOINT}",
            throttler_limit_id=CONSTANTS.MENTIONS_LIMIT_ID,
            params={"class": "crypto", "identifier": coin, "kind": "mentions", "days": CONSTANTS.HISTORY_DAYS},
            method=RESTMethod.GET,
            return_err=True,
        )
        if response.status != 200:
            raise AssetFeedError(f"AssetFeed answered HTTP {response.status} for {coin}", status=response.status)
        payload = await response.json()
        series = (payload.get("data") or {}).get("series") if payload.get("success") else None
        if not isinstance(series, list):
            raise AssetFeedError(f"AssetFeed returned no mention series for {coin}", status=response.status)
        return series

    async def _refresh(self) -> None:
        """
        Updates every coin. A coin the API has no data for is dropped. A coin that fails keeps its last data and
        does not stop the other coins; its error is raised after the round. A rejected key or a reached request
        limit stops the round at once, because the next coins would fail the same way.
        """
        first_error: Optional[AssetFeedError] = None
        try:
            for coin in self._coins:
                try:
                    series = await self._fetch_mentions(coin)
                except AssetFeedError as error:
                    if error.status in CONSTANTS.SKIPPABLE_STATUSES:
                        self.logger().debug(f"AssetFeed has no mention data for {coin}, skipping it.")
                        self._mentions_dict.pop(coin, None)
                        self._spikes.pop(coin, None)
                        continue
                    if error.status in CONSTANTS.UNAUTHORIZED_STATUSES or error.status == CONSTANTS.RATE_LIMITED_STATUS:
                        raise
                    first_error = first_error or error
                    continue
                self._mentions_dict[coin] = series
                spike = detect_attention_spike(coin, series, spike_ratio=self._spike_ratio)
                if spike is None:
                    self._spikes.pop(coin, None)
                else:
                    self._spikes[coin] = spike
        finally:
            if self._mentions_dict:
                self._ready_event.set()
        if first_error is not None:
            raise first_error

    async def _refresh_loop(self) -> None:
        while True:
            try:
                await self._refresh()
            except asyncio.CancelledError:
                raise
            except AssetFeedError as error:
                if error.status in CONSTANTS.UNAUTHORIZED_STATUSES:
                    self._is_api_key_authorized = False
                    self.logger().error("AssetFeed API key is not authorized. Please check your API key.")
                    return
                if error.status == CONSTANTS.RATE_LIMITED_STATUS:
                    self.logger().warning("AssetFeed request limit reached, the next update will try again.")
                else:
                    self.logger().warning(f"Could not update AssetFeed mentions: {error}")
            except Exception:
                self.logger().network(
                    log_msg="Unexpected error while updating AssetFeed mentions.",
                    exc_info=True,
                )
            await self._sleep(delay=self._update_interval)

    @staticmethod
    async def _sleep(delay: float):
        """Used for unit-test mocking."""
        await asyncio.sleep(delay)
