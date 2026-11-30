import asyncio
import logging
from decimal import Decimal
from typing import Dict, Optional, Set

from pydantic import BaseModel

from hummingbot.connector.gateway.common_types import Chain
from hummingbot.connector.gateway.solana.solana_client import SolanaTxClient
from hummingbot.connector.utils import split_hb_trading_pair
from hummingbot.core.data_type.common import TradeType
from hummingbot.core.network_base import NetworkBase
from hummingbot.core.network_iterator import NetworkStatus
from hummingbot.core.utils.async_utils import safe_ensure_future
from hummingbot.logger import HummingbotLogger


class TokenBuySellPrice(BaseModel):
    base: str
    quote: str
    chain: str
    network: str
    swap_provider: str
    order_amount_in_base: Decimal
    buy_price: Decimal
    sell_price: Decimal


class AmmGatewayDataFeed(NetworkBase):
    dex_logger: Optional[HummingbotLogger] = None
    _gateway_client: Optional[SolanaTxClient] = None

    @classmethod
    def get_gateway_client(cls) -> SolanaTxClient:
        """The feeds' own client, made on first use: it holds no wallet, so it reads and prices only."""
        if cls._gateway_client is None:
            cls._gateway_client = SolanaTxClient.from_client_config()
        return cls._gateway_client

    @property
    def gateway_client(self) -> SolanaTxClient:
        """Instance property to access the gateway client"""
        return self.get_gateway_client()

    def __init__(
        self,
        network: str,
        trading_pairs: Set[str],
        order_amount_in_base: Decimal,
        update_interval: float = 1.0,
        swap_provider: Optional[str] = None,
    ) -> None:
        super().__init__()
        self._ev_loop = asyncio.get_event_loop()
        self._price_dict: Dict[str, TokenBuySellPrice] = {}
        self._update_interval = update_interval
        self.fetch_data_loop_task: Optional[asyncio.Task] = None
        # param required for DEX API request
        self.network = network
        self.trading_pairs = trading_pairs
        self.order_amount_in_base = order_amount_in_base

        # With no swap_provider, the feed prices where everything else does: on the first
        # router of the client config's solana_swap_providers. Naming one (a router or a
        # pool connector, e.g. "orca_clmm") follows that venue's price alone.
        known_chains = tuple(c.chain for c in Chain)
        if not network.startswith(tuple(f"{chain}-" for chain in known_chains)):
            raise ValueError(
                f"Invalid network: {network}. Use Gateway's 'chain-network' format, "
                f"e.g. 'solana-mainnet-beta' or 'ethereum-mainnet' "
                f"(chains: {', '.join(known_chains)})"
            )
        self._chain = network.split("-", 1)[0]
        self._swap_provider = swap_provider
        # The connector that priced the last request, as it reported it.
        self._priced_by: str = swap_provider or ""

    @classmethod
    def logger(cls) -> HummingbotLogger:
        if cls.dex_logger is None:
            cls.dex_logger = logging.getLogger(__name__)
        return cls.dex_logger

    @property
    def name(self) -> str:
        return f"AmmDataFeed[{self.network}]"

    @property
    def chain(self) -> str:
        return self._chain

    @property
    def swap_provider(self) -> str:
        # The connector pricing this feed, once a price has been fetched.
        return self._priced_by

    @property
    def price_dict(self) -> Dict[str, TokenBuySellPrice]:
        return self._price_dict

    def is_ready(self) -> bool:
        return len(self._price_dict) > 0

    async def check_network(self) -> NetworkStatus:
        is_gateway_online = await self.gateway_client.ping_gateway()
        if not is_gateway_online:
            self.logger().warning("Gateway is not online. Please check your gateway connection.")
        return NetworkStatus.CONNECTED if is_gateway_online else NetworkStatus.NOT_CONNECTED

    async def start_network(self) -> None:
        await self.stop_network()
        self.fetch_data_loop_task = safe_ensure_future(self._fetch_data_loop())

    async def stop_network(self) -> None:
        if self.fetch_data_loop_task is not None:
            self.fetch_data_loop_task.cancel()
            self.fetch_data_loop_task = None

    async def _fetch_data_loop(self) -> None:
        while True:
            try:
                await self._fetch_data()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.logger().error(
                    f"Error getting data from {self.name}"
                    f"Check network connection. Error: {e}",
                )
            await self._async_sleep(self._update_interval)

    async def _fetch_data(self) -> None:
        token_price_tasks = [
            asyncio.create_task(self._register_token_buy_sell_price(trading_pair))
            for trading_pair in self.trading_pairs
        ]
        await asyncio.gather(*token_price_tasks, return_exceptions=True)

    async def _register_token_buy_sell_price(self, trading_pair: str) -> None:
        try:
            base, quote = split_hb_trading_pair(trading_pair)
            token_buy_price_task = asyncio.create_task(self._request_token_price(trading_pair, TradeType.BUY))
            token_sell_price_task = asyncio.create_task(self._request_token_price(trading_pair, TradeType.SELL))
            buy_price = await token_buy_price_task
            sell_price = await token_sell_price_task

            if buy_price is not None and sell_price is not None:
                self._price_dict[trading_pair] = TokenBuySellPrice(
                    base=base,
                    quote=quote,
                    chain=self._chain,
                    network=self.network,
                    swap_provider=self.swap_provider,
                    order_amount_in_base=self.order_amount_in_base,
                    buy_price=buy_price,
                    sell_price=sell_price,
                )
        except Exception as e:
            self.logger().warning(f"Failed to get price for {trading_pair}: {e}")

    async def _request_token_price(self, trading_pair: str, trade_type: TradeType) -> Optional[Decimal]:
        base, quote = split_hb_trading_pair(trading_pair)

        try:
            response = await self.gateway_client.get_price(
                network=self.network,
                swap_provider=self._swap_provider,
                base_asset=base,
                quote_asset=quote,
                amount=self.order_amount_in_base,
                side=trade_type,
            )

            if response and "price" in response:
                self._priced_by = response["swapProvider"]
                return Decimal(str(response["price"]))
            return None
        except Exception as e:
            self.logger().warning(f"Failed to get price: {e}")
            return None

    @staticmethod
    async def _async_sleep(delay: float) -> None:
        """Used to mock in test cases."""
        await asyncio.sleep(delay)
