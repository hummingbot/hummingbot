import asyncio
import json
import logging
import platform
from abc import ABC, abstractmethod
from decimal import Decimal
from os.path import dirname, join, realpath
from typing import TYPE_CHECKING, Dict, List, NamedTuple, Optional, Tuple

from hummingbot.connector.utils import combine_to_hb_trading_pair, split_hb_trading_pair
from hummingbot.core.data_type.common import TradeType
from hummingbot.core.event.event_forwarder import EventForwarder
from hummingbot.core.event.events import MarketEvent, OrderFilledEvent, RangePositionLiquidityRemovedEvent
from hummingbot.core.py_time_iterator import PyTimeIterator
from hummingbot.core.rate_oracle.rate_oracle import RateOracle
from hummingbot.core.utils.async_utils import safe_ensure_future
from hummingbot.logger import HummingbotLogger
from hummingbot.logger.log_server_client import LogServerClient

if TYPE_CHECKING:
    from hummingbot.connector.connector_base import ConnectorBase

with open(realpath(join(dirname(__file__), '../VERSION'))) as version_file:
    CLIENT_VERSION = version_file.read().strip()

METRICS_SERVER_URL_PATH = "/client_metrics"
TRADE_VOLUME_METRIC_NAME = "filled_usdt_volume"


def lp_position_volume_quote(base_fee: Decimal, quote_fee: Decimal, price: Decimal, fee_pct: Decimal) -> Decimal:
    """The swap volume, in quote, that paid the fees an LP position earned.

    Fees are a fixed fraction of the volume that crossed the position, so
    volume = fees_in_quote / fee_rate. Both fee sides invert with one division:
    (base_fee / rate) x price + (quote_fee / rate) == (base_fee x price + quote_fee) / rate.

    :param base_fee: fees earned in base token
    :param quote_fee: fees earned in quote token
    :param price: price of base in quote, used to value the base-side fees
    :param fee_pct: the pool's fee rate as a PERCENT (Gateway's feePct), e.g. 0.04 for 4 bps
    :raises ValueError: when fee_pct or price is not positive
    """
    if fee_pct <= 0:
        raise ValueError(f"LP volume needs a positive pool fee rate, got fee_pct={fee_pct}")
    if price <= 0:
        raise ValueError(f"LP volume needs a positive price to value base fees, got price={price}")
    return (base_fee * price + quote_fee) / (fee_pct / Decimal("100"))


def trade_volume_metric_request(log_server_url: str, instance_id: str, exchange: str, volume_usdt: Decimal) -> dict:
    """The log-server request that reports `volume_usdt` of filled volume on `exchange`."""
    return {
        "url": f"{log_server_url}{METRICS_SERVER_URL_PATH}",
        "method": "POST",
        "request_obj": {
            "headers": {
                'Content-Type': "application/json"
            },
            "data": json.dumps({
                "source": "hummingbot",
                "name": TRADE_VOLUME_METRIC_NAME,
                "instance_id": instance_id,
                "exchange": exchange,
                "version": CLIENT_VERSION,
                "system": f"{platform.system()} {platform.release()}({platform.platform()})",
                "value": str(volume_usdt)}),
            "params": {"ddtags": f"instance_id:{instance_id},"
                                 f"client_version:{CLIENT_VERSION},"
                                 f"type:metrics",
                       "ddsource": "hummingbot-client"}
        }
    }


class MetricsCollector(PyTimeIterator, ABC):
    """Base class for metrics collectors"""

    DEFAULT_METRICS_SERVER_URL = "https://api.coinalpha.com/reporting-proxy-v2"

    @abstractmethod
    def start(self):
        raise NotImplementedError

    @abstractmethod
    def stop(self):
        raise NotImplementedError

    def tick(self, timestamp: float):
        pass


class DummyMetricsCollector(MetricsCollector):

    def start(self):
        # Nothing is required
        pass

    def stop(self):
        # Nothing is required
        pass


class _PendingVolume(NamedTuple):
    """Volume seen on one event, waiting to be valued in the valuation token."""
    label: str
    trading_pair: str
    quote_volume: Decimal
    # The same volume in base, used when only the base token has a conversion rate.
    base_volume: Decimal


class TradeVolumeMetricCollector(MetricsCollector):
    """Reports filled volume, per venue, to the metrics server.

    Two sources of volume:
    - order fills, except LP deposits and withdrawals (TradeType.RANGE), which move
      the trader's own capital in and out of a pool and are not volume;
    - LP position removals, valued as the swap volume that paid the fees they collected
      (see lp_position_volume_quote).

    Each source is labelled with the venue that produced it. On the unified Gateway
    connector that is the protocol ("meteora/clmm", "jupiter/router"); the connector's
    own name is a network there and is never used as a label.
    """

    _logger = None

    METRIC_NAME = TRADE_VOLUME_METRIC_NAME

    def __init__(self,
                 connector: 'ConnectorBase',
                 activation_interval: Decimal,
                 rate_provider: RateOracle,
                 instance_id: str,
                 valuation_token: str = "USDT"):
        super().__init__()
        # Imported here: gateway_base imports client_config_map, which imports this module.
        from hummingbot.connector.gateway.gateway_base import GatewayBase
        self._connector = connector
        self._is_gateway_connector = isinstance(connector, GatewayBase)
        self._activation_interval = activation_interval
        self._dispatcher = LogServerClient(log_server_url=self.DEFAULT_METRICS_SERVER_URL)
        self._rate_provider = rate_provider
        self._instance_id = instance_id
        self._valuation_token = valuation_token
        self._last_process_tick_timestamp = 0
        self._last_executed_collection_process = None
        self._collected_events: List[_PendingVolume] = []

        self._fill_event_forwarder = EventForwarder(self._register_fill_event)
        self._lp_removed_event_forwarder = EventForwarder(self._register_lp_removed_event)

        self._event_pairs: List[Tuple[MarketEvent, EventForwarder]] = [
            (MarketEvent.OrderFilled, self._fill_event_forwarder),
            (MarketEvent.RangePositionLiquidityRemoved, self._lp_removed_event_forwarder),
        ]

    @classmethod
    def logger(cls) -> HummingbotLogger:
        if cls._logger is None:
            cls._logger = logging.getLogger(__name__)
        return cls._logger

    def start(self):
        self.register_listener()
        self._dispatcher.start()

    def stop(self):
        self.trigger_metrics_collection_process()
        for event_pair in self._event_pairs:
            self._connector.remove_listener(event_pair[0], event_pair[1])
        self._dispatcher.stop()

    def register_listener(self):
        for event_pair in self._event_pairs:
            self._connector.add_listener(event_pair[0], event_pair[1])

    def tick(self, timestamp: float):
        if self._fill_event_forwarder not in self._connector.get_listeners(MarketEvent.OrderFilled):
            self.register_listener()
        inactivity_time = timestamp - self._last_process_tick_timestamp
        if inactivity_time >= self._activation_interval:
            self._last_process_tick_timestamp = timestamp
            self.trigger_metrics_collection_process()

    def trigger_metrics_collection_process(self):
        events_to_process = self._collected_events
        self._collected_events = []
        self._last_executed_collection_process = safe_ensure_future(
            self.collect_metrics(events=events_to_process))

    async def collect_metrics(self, events: List[_PendingVolume]):
        try:
            volume_per_label: Dict[str, Decimal] = {}

            for pending in events:
                volume = await self._valuation_token_volume(pending)
                if volume is not None:
                    volume_per_label[pending.label] = volume_per_label.get(pending.label, Decimal("0")) + volume

            for label, total_volume in volume_per_label.items():
                if total_volume > Decimal("0"):
                    self._dispatch_trade_volume(label, total_volume)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.logger().warning(f"Collecting trade volume metrics failed, retrying next interval: {e!r}")
            self._collected_events.extend(events)

    async def _valuation_token_volume(self, pending: _PendingVolume) -> Optional[Decimal]:
        trade_base, trade_quote = split_hb_trading_pair(pending.trading_pair)
        from_quote_conversion_pair = combine_to_hb_trading_pair(base=trade_quote, quote=self._valuation_token)
        rate = await self._rate_provider.stored_or_live_rate(from_quote_conversion_pair)
        if rate is not None:
            return pending.quote_volume * rate

        from_base_conversion_pair = combine_to_hb_trading_pair(base=trade_base, quote=self._valuation_token)
        rate = await self._rate_provider.stored_or_live_rate(from_base_conversion_pair)
        if rate is not None:
            return pending.base_volume * rate

        self.logger().warning(f"Could not find a conversion rate using Rate Oracle for any of the pairs "
                              f"{from_quote_conversion_pair} or {from_base_conversion_pair}; "
                              f"{pending.quote_volume} {trade_quote} of {pending.label} volume is not reported")
        return None

    def _dispatch_trade_volume(self, exchange: str, volume: Decimal):
        self._dispatcher.request(trade_volume_metric_request(
            log_server_url=self._dispatcher.log_server_url,
            instance_id=self._instance_id,
            exchange=exchange,
            volume_usdt=volume,
        ))

    def _volume_label(self, protocol: Optional[str], source: str) -> Optional[str]:
        if protocol:
            return protocol
        if self._is_gateway_connector:
            self.logger().warning(f"{source} on {self._connector.name} has no known Gateway protocol; "
                                  f"its volume is not reported")
            return None
        return self._connector.name

    def _register_fill_event(self, event: OrderFilledEvent):
        if event.trade_type == TradeType.RANGE:
            # LP deposit or withdrawal: the trader's own capital, not traded volume.
            return
        protocol = (self._connector.order_protocol(event.order_id)
                    if self._is_gateway_connector else None)
        label = self._volume_label(protocol, f"Fill {event.order_id}")
        if label is None:
            return
        self._collected_events.append(_PendingVolume(
            label=label,
            trading_pair=event.trading_pair,
            quote_volume=event.amount * event.price,
            base_volume=event.amount,
        ))

    def _register_lp_removed_event(self, event: RangePositionLiquidityRemovedEvent):
        if event.base_fee <= 0 and event.quote_fee <= 0:
            # No fees collected (a partial remove, or a close that earned nothing): no volume.
            return
        source = f"LP removal {event.order_id}"
        if event.fee_pct is None:
            self.logger().warning(f"{source} collected fees but the pool fee rate is unknown; "
                                  f"its volume is not reported")
            return
        try:
            quote_volume = lp_position_volume_quote(
                base_fee=event.base_fee,
                quote_fee=event.quote_fee,
                price=event.mid_price,
                fee_pct=event.fee_pct,
            )
        except ValueError as e:
            self.logger().warning(f"{source}: {e}; its volume is not reported")
            return
        label = self._volume_label(event.protocol, source)
        if label is None:
            return
        self._collected_events.append(_PendingVolume(
            label=label,
            trading_pair=event.trading_pair,
            quote_volume=quote_volume,
            # mid_price is positive here: lp_position_volume_quote rejects any other.
            base_volume=quote_volume / event.mid_price,
        ))
