"""
Reacting to sudden jumps in crypto news attention with Hummingbot external events.

The file has two parts that talk through the MQTT external events plugin:

1. Publisher (run it next to the bot, for example from cron):

       ASSETFEED_API_KEY=... python scripts/assetfeed_attention_example.py \
           --bot-id my_bot --coins btc,eth,sol

   Use the same Python environment as Hummingbot. Add `--dry-run` to only print the spikes,
   without a bot or an MQTT broker.

   It reads the daily number of news and social mentions of every coin from the AssetFeed API
   (https://assetfeed.com/api), compares the latest day that has data with the average of the days
   before it (the data arrives with a delay), and publishes an `attention.spike` external event when the ratio is high enough.

2. Strategy script (in the Hummingbot client run `create --v2-config assetfeed_attention_example`
   once, then `start --v2 <the config file that was created>`): it listens to `attention.spike`
   events and keeps the latest spike of every coin. It does not trade. Put your own reaction
   into `on_attention_spike`, for example pausing a market maker or widening spreads.

A spike says that people write about a coin much more than usual. It does not say which way
the price will go.

The external events plugin has to be enabled in the client config (`mqtt_bridge`).
"""
import argparse
import asyncio
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

import aiohttp
import aiomqtt
from pydantic import Field

from hummingbot.remote_iface.mqtt import ExternalEventFactory
from hummingbot.strategy.strategy_v2_base import StrategyV2Base, StrategyV2ConfigBase

SPIKE_EVENT_NAME = "attention.spike"
DEFAULT_SPIKE_RATIO = 2.0
MIN_BASELINE_MENTIONS = 5.0
MIN_BASELINE_DAYS = 3
HISTORY_DAYS = 7
MAX_SPIKE_AGE_DAYS = 3  # the data arrives with a delay, an older spike is not news
SKIPPABLE_STATUSES = (404, 422)


class AssetFeedError(Exception):
    """Raised when the AssetFeed API cannot give the data that was asked for."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


class AssetFeedClient:
    """
    Minimal async client for the AssetFeed `get_chart_data` endpoint.

    Use it as an async context manager so the HTTP session is closed again.
    """
    BASE_URL = "https://api.assetfeed.com/api/v2/get_chart_data"

    def __init__(self, api_key: str):
        self._api_key = api_key
        self._session: Optional[aiohttp.ClientSession] = None

    async def __aenter__(self) -> "AssetFeedClient":
        self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        return self

    async def __aexit__(self, *exc_info) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def fetch_mentions(self, coin: str, days: int = HISTORY_DAYS) -> List[Dict[str, Any]]:
        """
        Returns the daily mention counts of a coin as a list of `{"date": "YYYY-MM-DD", "value": number|None}`.
        The latest day can be a few days old.
        """
        if self._session is None:
            raise RuntimeError("AssetFeedClient must be used as an async context manager")
        params = {"class": "crypto", "identifier": coin, "kind": "mentions", "days": days}
        headers = {"Authorization": f"Bearer {self._api_key}"}
        async with self._session.get(self.BASE_URL, params=params, headers=headers) as response:
            if response.status != 200:
                raise AssetFeedError(f"AssetFeed answered HTTP {response.status} for {coin}", status=response.status)
            payload = await response.json()
        series = (payload.get("data") or {}).get("series") if payload.get("success") else None
        if not isinstance(series, list):
            raise AssetFeedError(f"AssetFeed returned no mention series for {coin}", status=response.status)
        return series


def detect_attention_spike(
        coin: str,
        series: List[Dict[str, Any]],
        spike_ratio: float = DEFAULT_SPIKE_RATIO,
        min_baseline: float = MIN_BASELINE_MENTIONS,
        today: Optional[date] = None,
) -> Optional[Dict[str, Any]]:
    """
    Compares the latest day that has data with the average of the days before it.
    The data arrives with a delay, so that day is usually not yesterday. A day older than
    `MAX_SPIKE_AGE_DAYS` is not reported, so a feed that stopped moving does not repeat an old spike.

    :param coin: coin symbol, used for the result
    :param series: daily points as returned by `AssetFeedClient.fetch_mentions`
    :param spike_ratio: how many times above the average the last day has to be
    :param min_baseline: coins with a lower average are ignored, tiny numbers jump around too much
    :param today: current UTC date; a point of this day is dropped because the day is not finished
    :return: a dict with coin, date, mentions, baseline and ratio, or None when there is no spike
    """
    today = today or datetime.now(timezone.utc).date()
    oldest = (today - timedelta(days=MAX_SPIKE_AGE_DAYS)).isoformat()
    finished = sorted(
        (p for p in series if p["date"] < today.isoformat() and p["value"] is not None), key=lambda p: p["date"])
    if not finished or finished[-1]["date"] < oldest:
        return None
    latest = finished[-1]
    history = [p["value"] for p in finished[:-1]]
    if len(history) < MIN_BASELINE_DAYS:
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


async def publish_attention_spikes(
        client: AssetFeedClient,
        coins: List[str],
        publish: Callable[[Dict[str, Any]], Awaitable[None]],
        spike_ratio: float = DEFAULT_SPIKE_RATIO,
        today: Optional[date] = None,
) -> List[Dict[str, Any]]:
    """
    Checks every coin and hands each spike to `publish`.

    Coins the API has no data for are skipped. A rejected key or an exhausted limit stops the run.
    """
    spikes = []
    for coin in coins:
        try:
            series = await client.fetch_mentions(coin)
        except AssetFeedError as error:
            if error.status in SKIPPABLE_STATUSES:
                continue
            raise
        spike = detect_attention_spike(coin, series, spike_ratio=spike_ratio, today=today)
        if spike is not None:
            await publish(spike)
            spikes.append(spike)
    return spikes


def event_topic(namespace: str, bot_id: str, event_name: str = SPIKE_EVENT_NAME) -> str:
    """MQTT topic the external events plugin of a bot listens to, for example hbot/my_bot/external/event/attention/spike."""
    return f"{namespace}/{bot_id}/external/event/{event_name.replace('.', '/')}"


async def run_publisher(
        api_key: str,
        coins: List[str],
        bot_id: str,
        namespace: str = "hbot",
        host: str = "localhost",
        port: int = 1883,
        username: Optional[str] = None,
        password: Optional[str] = None,
        spike_ratio: float = DEFAULT_SPIKE_RATIO,
) -> List[Dict[str, Any]]:
    """Checks the coins once and publishes an `attention.spike` event to the bot for every spike."""
    topic = event_topic(namespace, bot_id)
    async with aiomqtt.Client(hostname=host, port=port, username=username, password=password) as mqtt_client:
        async def publish(spike: Dict[str, Any]) -> None:
            await mqtt_client.publish(topic, json.dumps({"type": "eevent", "data": spike}))

        async with AssetFeedClient(api_key) as client:
            return await publish_attention_spikes(client, coins, publish, spike_ratio=spike_ratio)


async def find_attention_spikes(
        api_key: str,
        coins: List[str],
        spike_ratio: float = DEFAULT_SPIKE_RATIO,
) -> List[Dict[str, Any]]:
    """Checks the coins once and returns the spikes without publishing anything. Handy to try the API key."""
    async def skip_publishing(spike: Dict[str, Any]) -> None:
        return None

    async with AssetFeedClient(api_key) as client:
        return await publish_attention_spikes(client, coins, skip_publishing, spike_ratio=spike_ratio)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Publish AssetFeed attention spikes as Hummingbot external events.")
    parser.add_argument("--bot-id", default=None, help="instance id of the bot, as in the MQTT topic")
    parser.add_argument("--coins", required=True, help="comma separated coin symbols, for example btc,eth,sol")
    parser.add_argument("--namespace", default="hbot")
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=1883)
    parser.add_argument("--username", default=None)
    parser.add_argument("--password", default=None)
    parser.add_argument("--spike-ratio", type=float, default=DEFAULT_SPIKE_RATIO)
    parser.add_argument("--dry-run", action="store_true", help="print the spikes, do not publish anything")
    args = parser.parse_args(argv)
    if not args.dry_run and not args.bot_id:
        parser.error("--bot-id is required unless --dry-run is used")

    api_key = os.environ.get("ASSETFEED_API_KEY")
    if not api_key:
        print("Set the ASSETFEED_API_KEY environment variable.", file=sys.stderr)
        return 2
    coins = [coin.strip() for coin in args.coins.split(",") if coin.strip()]
    if args.dry_run:
        spikes = asyncio.run(find_attention_spikes(api_key, coins, spike_ratio=args.spike_ratio))
        for spike in spikes:
            print(json.dumps(spike))
        print(f"Found {len(spikes)} attention spike(s), nothing was published.")
        return 0
    spikes = asyncio.run(run_publisher(
        api_key, coins, args.bot_id, namespace=args.namespace, host=args.host, port=args.port,
        username=args.username, password=args.password, spike_ratio=args.spike_ratio,
    ))
    print(f"Published {len(spikes)} attention spike(s).")
    return 0


class AssetFeedAttentionExampleConfig(StrategyV2ConfigBase):
    script_file_name: str = Field(default_factory=lambda: os.path.basename(__file__))


class AssetFeedAttentionExample(StrategyV2Base):
    """
    Keeps the latest `attention.spike` external event of every coin and shows them in the status.
    It places no orders, `on_attention_spike` is where your own logic goes.
    """

    def __init__(self, connectors, config: AssetFeedAttentionExampleConfig):
        self.spikes: Dict[str, Dict[str, Any]] = {}
        self._is_listening = False
        try:
            ExternalEventFactory.create_async(SPIKE_EVENT_NAME, self.on_attention_spike)
            self._is_listening = True
        except Exception as error:
            self.logger().warning(f"External events are not available, no spikes will arrive: {error}")
        super().__init__(connectors, config)

    def on_attention_spike(self, msg, name: str) -> None:
        data = msg.data or {}
        coin = data.get("coin")
        if not coin:
            self.logger().warning(f"Ignoring {name} event without a coin: {data}")
            return
        if data.get("date") and data.get("date") == self.spikes.get(coin, {}).get("date"):
            return  # the publisher ran again before newer data arrived
        self.spikes[coin] = data
        self.logger().info(
            f"Attention spike for {coin}: {data.get('mentions')} mentions on {data.get('date')}, "
            f"{data.get('ratio')}x the recent average"
        )

    async def on_stop(self):
        try:
            if self._is_listening:
                ExternalEventFactory.remove_listener(SPIKE_EVENT_NAME, self.on_attention_spike)
        except Exception as error:
            self.logger().warning(f"Could not remove the attention spike listener: {error}")
        await super().on_stop()

    def format_status(self) -> str:
        if not self.spikes:
            return "No attention spikes received yet."
        lines = ["Attention spikes:"]
        for coin, data in sorted(self.spikes.items()):
            lines.append(f"  {coin}: {data.get('mentions')} mentions on {data.get('date')} ({data.get('ratio')}x)")
        return "\n".join(lines)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
