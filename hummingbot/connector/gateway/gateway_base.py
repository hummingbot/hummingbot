import asyncio
import copy
import itertools as it
import logging
import re
import time
from decimal import Decimal
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Set, TypeVar, Union, cast

from hummingbot.client.config.client_config_map import GatewayConfigMap
from hummingbot.connector.budget_checker import BudgetChecker
from hummingbot.connector.client_order_tracker import ClientOrderTracker
from hummingbot.connector.connector_base import ConnectorBase
from hummingbot.connector.gateway.common_types import TransactionStatus
from hummingbot.connector.gateway.gateway_in_flight_order import GatewayInFlightOrder
from hummingbot.core.data_type.cancellation_result import CancellationResult
from hummingbot.core.data_type.common import OrderType, PriceType, TradeType
from hummingbot.core.data_type.in_flight_order import OrderState, OrderUpdate, TradeFeeBase, TradeUpdate
from hummingbot.core.data_type.limit_order import LimitOrder
from hummingbot.core.data_type.trade_fee import AddedToCostTradeFee, TokenAmount, TradeFeeSchema
from hummingbot.core.event.events import MarketEvent, MarketTransactionFailureEvent
from hummingbot.core.gateway.gateway_error import GatewayError
from hummingbot.core.gateway.gateway_http_client import GatewayHttpClient
from hummingbot.core.network_iterator import NetworkStatus
from hummingbot.core.utils.async_utils import safe_ensure_future, safe_gather
from hummingbot.core.utils.tracking_nonce import get_tracking_nonce
from hummingbot.logger import HummingbotLogger

s_logger = None
s_decimal_0 = Decimal("0")

T = TypeVar('T')


def assert_wallet_binding(
    expected_wallet: Optional[str],
    resolved_wallet: Optional[str],
    chain: Optional[str] = None,
) -> None:
    """Refuse to trade when a pinned wallet did not reach the connector.

    A configured wallet is an invariant, not a hint: silently falling back to the
    chain's default wallet would place positions and approvals on the wrong address.

    Comparison is chain-aware: EVM addresses are hex and case-insensitive, while
    Solana addresses are case-sensitive base58 and must match exactly.
    """
    if not expected_wallet:
        return
    resolved = resolved_wallet or ""
    if chain is not None:
        case_sensitive = chain.lower() == "solana"
    else:
        # Without chain context, only 0x-prefixed addresses are known to be hex (EVM).
        case_sensitive = not expected_wallet.lower().startswith("0x")
    matches = (resolved == expected_wallet) if case_sensitive else (
        resolved.lower() == expected_wallet.lower()
    )
    if not matches:
        raise ValueError(
            f"Gateway connector wallet mismatch: config pins {expected_wallet}, "
            f"connector resolved {resolved_wallet}. Refusing to trade."
        )


class RetryAction(Enum):
    """Action returned by retry logic to guide caller behavior."""
    RETRY = "RETRY"           # Timeout error, retry operation (increment counter)
    STOP = "STOP"             # Max retries reached, stop
    FAIL_IMMEDIATE = "FAIL"   # Non-retryable error, stop immediately


# Gateway error codes that are NOT retryable
NON_RETRYABLE_ERROR_CODES = {
    "SIMULATION_FAILED",      # Transaction would fail on-chain
    "INSUFFICIENT_BALANCE",   # Not enough funds
    "SLIPPAGE_EXCEEDED",      # Price moved beyond tolerance
    "INVALID_PARAMS",         # Bad request parameters
    "NO_ROUTE_FOUND",         # No swap route available for this direction
}

# Retryable error codes. TRANSACTION_TIMEOUT means a tx WAS broadcast and its
# confirmation window raced out — the signature must be polled to a terminal
# state before any re-submission (re-posting while it can still land duplicates
# the trade). RATE_LIMITED is a pre-broadcast RPC rejection — nothing is
# in flight, so a plain delayed retry is safe.
RETRYABLE_ERROR_CODES = {"TRANSACTION_TIMEOUT", "RATE_LIMITED"}

# Marker stamped on a transaction response whose CONFIRMED status was established by
# polling the signature rather than by the route's own reply.
#
# Gateway populates a route's `data` block ONLY on the CONFIRMED reply. A PENDING reply
# ({signature, status: 0}) carries no `data`, and neither does a TRANSACTION_TIMEOUT
# exception. The only thing available afterwards is /chains/{chain}/poll, whose
# PollResponse returns raw chain `txData` (a Solana getTransaction dump: slot, meta,
# logs) — there is no mapping from that back to a route's `data` shape (positionAddress,
# baseTokenAmountRemoved, positionRentRefunded, ...). So the reconciled response omits
# `data` entirely and says so with this flag, rather than returning a `data`-shaped block
# of zeros: every caller reads those keys with `.get(key, 0)` and would otherwise book a
# real fee/amount as 0, or read an empty positionAddress for a position that is live
# on-chain. Callers MUST branch on this flag instead of trusting `data`.
TX_DATA_UNAVAILABLE = "txDataUnavailable"

# Gateway's timeout message embeds the broadcast signature:
# "Transaction <sig> was not confirmed before its blockhash expired..." /
# "Transaction <sig> pending after N retries" — capture it for reconciliation.
_TIMEOUT_SIGNATURE_PATTERN = re.compile(r"Transaction (\S+) (?:was not confirmed|pending)")


def extract_error_code(error: Exception) -> Optional[str]:
    """Resolve the Gateway error code for an exception.

    A GatewayError carries the code Gateway returned as a real attribute. Everything
    else — including the connector's own synthesized transaction errors below, which
    embed "[code: TX_NOT_CONFIRMED]" and friends in their message — only has the code
    in its prose, so fall back to matching it out of the string.
    """
    if isinstance(error, GatewayError):
        return error.code
    match = re.search(r'\[code:\s*(\w+)\]', str(error))
    return match.group(1) if match else None


class GatewayBase(ConnectorBase):
    """
    Defines basic functions common to all Gateway connectors
    """

    POLL_INTERVAL = 1.0
    BALANCE_POLL_INTERVAL = 60.0  # Update balances every 60 seconds
    # Reconciliation polling for a broadcast-but-unconfirmed transaction: how often
    # to poll the signature, and how long to poll before ruling on it. The timeout
    # must OUTLAST Solana's ~90s blockhash validity window, not merely reach it:
    # inside that window a NOT_FOUND signature is still landable, so nothing before
    # the deadline can prove a transaction dropped. Same rule, same reason, as
    # TX_NOT_FOUND_DEADLINE below. STRIKES then guards the verdict itself against a
    # status that flapped on the last poll or two.
    SIGNATURE_POLL_INTERVAL = 2.0
    SIGNATURE_POLL_TIMEOUT = 120.0
    SIGNATURE_NOT_FOUND_STRIKES = 3
    # How long an order's transaction may poll as NOT_FOUND before the misses count
    # toward the tracker's lost-order limit. Must exceed Solana's blockhash validity
    # window (~90s): within it, not-found can still mean "in flight".
    TX_NOT_FOUND_DEADLINE = 120.0
    APPROVAL_ORDER_ID_PATTERN = re.compile(r"approve-(\w+)-(\w+)")

    _connector_name: str
    _name: str
    _chain: str
    _network: str
    _address: str
    _trading_pairs: List[str]
    _tokens: Set[str]
    _trading_required: bool
    _last_poll_timestamp: float
    _last_balance_poll_timestamp: float
    _balance_polling_task: Optional[asyncio.Task]
    _last_est_gas_cost_reported: float
    _poll_notifier: Optional[asyncio.Event]
    _status_polling_task: Optional[asyncio.Task]
    _get_chain_info_task: Optional[asyncio.Task]
    _get_gas_estimate_task: Optional[asyncio.Task]
    _chain_info: Dict[str, Any]
    _network_transaction_fee: Optional[TokenAmount]
    _order_tracker: ClientOrderTracker
    _native_currency: str
    _amount_quantum_dict: Dict[str, Decimal]

    def __init__(self,
                 connector_name: str,
                 chain: Optional[str] = None,
                 network: Optional[str] = None,
                 address: Optional[str] = None,
                 balance_asset_limit: Optional[Dict[str, Dict[str, Decimal]]] = None,
                 trading_pairs: Optional[List[str]] = None,
                 trading_required: bool = True,
                 gateway_config: Optional["GatewayConfigMap"] = None
                 ):
        """
        :param connector_name: name of connector on gateway (e.g., 'uniswap/amm', 'jupiter/router')
        :param chain: refers to a block chain, e.g. solana (auto-detected if not provided)
        :param network: refers to a network of a particular blockchain e.g. mainnet or devnet (auto-detected if not provided)
        :param address: the address of the wallet which has been added on gateway (uses default wallet if not provided)
        :param trading_pairs: a list of trading pairs
        :param trading_required: Whether actual trading is needed. Useful for some functionalities or commands like the balance command
        """
        self._connector_name = connector_name
        # order_id -> the reason its last failure gave. See order_failure_reason().
        self._order_failure_reasons: Dict[str, str] = {}
        # Temporarily set chain/network/address - will be populated in start_network if not provided
        self._chain = chain
        self._network = network
        self._wallet_address = address
        # Use connector name as temporary name until we have chain/network info
        self._name = connector_name
        super().__init__(balance_asset_limit)
        self._budget_checker = BudgetChecker(exchange=self)
        self._gateway_config = gateway_config
        self._trading_pairs = trading_pairs or []
        self._tokens = set()
        [self._tokens.update(set(trading_pair.split("_")[0].split("-"))) for trading_pair in self._trading_pairs]
        self._trading_required = trading_required
        self._last_poll_timestamp = 0.0
        self._last_balance_poll_timestamp = 0.0
        self._last_est_gas_cost_reported = 0
        self._chain_info = {}
        self._status_polling_task = None
        self._balance_polling_task = None
        self._get_chain_info_task = None
        self._get_gas_estimate_task = None
        self._network_transaction_fee = None
        self._poll_notifier = None
        self._native_currency = None
        self._order_tracker: ClientOrderTracker = ClientOrderTracker(connector=self, lost_order_count_limit=10)
        self._amount_quantum_dict = {}
        self._token_data = {}  # Store complete token information
        self._allowances = {}
        self._swap_provider: Optional[str] = None  # e.g., "jupiter/router" - fetched from network config

    def _ensure_registered_in_connector_settings(self) -> None:
        """Register this Gateway connector in AllConnectorSettings if it isn't already.

        Gateway network connectors (e.g. 'solana-mainnet-beta') are created on demand and
        are not discovered by the settings filesystem scan. The Gateway status monitor
        registers them too, but only in the standalone client (TradingCore) and only once
        Gateway is online — in Hummingbot API it never runs. Registering makes the connector
        first-class, so code that looks it up (e.g. build_trade_fee's fee-schema lookup)
        doesn't raise on it.

        Called from start_network() — i.e. only after Gateway has confirmed the connector's
        chain/network — so an invalid/typo'd connector name fails to start and never pollutes
        AllConnectorSettings.

        This does NOT enable balance pre-validation for the executor: Gateway swaps have no
        order book, so the BudgetChecker still can't price them (see
        OrderExecutor.validate_sufficient_balance, which skips the BudgetChecker for Gateway).
        """
        # Imported lazily to avoid a circular import at module load time.
        from hummingbot.client.settings import AllConnectorSettings, ConnectorSetting, ConnectorType
        all_settings = AllConnectorSettings.get_connector_settings()
        if self._connector_name in all_settings:
            return
        all_settings[self._connector_name] = ConnectorSetting(
            name=self._connector_name,
            type=ConnectorType.GATEWAY_DEX,
            example_pair="",
            centralised=False,
            use_ethereum_wallet=False,  # Gateway handles the wallet internally
            trade_fee_schema=self.trade_fee_schema(),  # zero schema; real fees arrive via events
            config_keys=None,
            is_sub_domain=False,
            parent_name=None,
            domain_parameter=None,
            use_eth_gas_lookup=False,
        )

    @classmethod
    def logger(cls) -> HummingbotLogger:
        global s_logger
        if s_logger is None:
            s_logger = logging.getLogger(cls.__name__)
        return cast(HummingbotLogger, s_logger)

    @property
    def budget_checker(self) -> BudgetChecker:
        return self._budget_checker

    def trade_fee_schema(self) -> TradeFeeSchema:
        """
        Return a default fee schema for Gateway connectors.

        Gateway connectors use network names (e.g., 'solana-mainnet-beta') which are not
        in AllConnectorSettings, so we can't use TradeFeeSchemaLoader. Instead, return
        a default schema with zero fees - actual fees are tracked via flat_fees in events.
        """
        if self._trade_fee_schema is None:
            self._trade_fee_schema = TradeFeeSchema()
        return self._trade_fee_schema

    @property
    def connector_name(self):
        """
        Returns the name of connector/protocol to be connected to on Gateway.
        """
        return self._connector_name

    @property
    def chain(self):
        return self._chain

    @property
    def network(self):
        return self._network

    @property
    def swap_provider(self) -> Optional[str]:
        """Swap provider for this network (e.g., 'jupiter/router'). Fetched from Gateway network config."""
        return self._swap_provider

    @property
    def name(self):
        return self._name

    @property
    def address(self):
        return self._wallet_address

    @property
    def trading_pairs(self):
        """
        Returns the list of trading pairs supported by this connector.
        """
        return self._trading_pairs

    async def all_trading_pairs(self) -> List[str]:
        """
        Calls the tokens endpoint on Gateway.
        """
        try:
            tokens = await GatewayHttpClient.get_instance().get_tokens(self._chain, self._network)
            token_symbols = [t["symbol"] for t in tokens["tokens"]]
            trading_pairs = []
            for base, quote in it.permutations(token_symbols, 2):
                trading_pairs.append(f"{base}-{quote}")
            return trading_pairs
        except Exception:
            return []

    @property
    def gateway_orders(self) -> List[GatewayInFlightOrder]:
        return [
            in_flight_order
            for in_flight_order in self._order_tracker.active_orders.values()
            if in_flight_order.is_open
        ]

    @property
    def limit_orders(self) -> List[LimitOrder]:
        return [
            in_flight_order.to_limit_order()
            for in_flight_order in self.gateway_orders
        ]

    @property
    def network_transaction_fee(self) -> TokenAmount:
        return self._network_transaction_fee

    @property
    def native_currency(self) -> Optional[str]:
        """Returns the native currency symbol for this chain."""
        return self._native_currency

    def get_native_currency_buffer(self) -> Decimal:
        """
        Returns an appropriate buffer amount for transaction fees based on native currency.

        This buffer reserves native currency for rent and transaction fees when
        calculating swap amounts. Values are chain-specific:
        - SOL: 0.1 (~$15 at typical prices, covers rent + multiple txs)
        - ETH: 0.005 (~$12 at typical prices)
        - Others: 0.005 (conservative default)
        """
        native = (self._native_currency or "").upper()
        if native == "SOL":
            return Decimal("0.1")
        elif native == "ETH":
            return Decimal("0.005")
        else:
            return Decimal("0.005")

    @network_transaction_fee.setter
    def network_transaction_fee(self, new_fee: TokenAmount):
        self._network_transaction_fee = new_fee

    @property
    def in_flight_orders(self) -> Dict[str, GatewayInFlightOrder]:
        return self._order_tracker.active_orders

    def get_order(self, client_order_id: str) -> Optional[GatewayInFlightOrder]:
        """Get a specific order."""
        return self._order_tracker.fetch_order(client_order_id)

    @property
    def tracking_states(self) -> Dict[str, Any]:
        return {
            key: value.to_json()
            for key, value in self.in_flight_orders.items()
        }

    def restore_tracking_states(self, saved_states: Dict[str, any]):
        self._order_tracker._in_flight_orders.update({
            key: GatewayInFlightOrder.from_json(value)
            for key, value in saved_states.items()
        })

    @staticmethod
    def create_market_order_id(side: TradeType, trading_pair: str) -> str:
        return f"{side.name.lower()}-{trading_pair}-{get_tracking_nonce()}"

    async def start_network(self):
        # Auto-detect chain and network if not provided
        if not self._chain or not self._network:
            chain, network, error = await self._get_gateway_instance().get_connector_chain_network(
                self._connector_name
            )
            if error:
                raise ValueError(f"Failed to get chain/network info: {error}")
            if not self._chain:
                self._chain = chain
            if not self._network:
                self._network = network

        # Chain/network are now confirmed (either Gateway resolved them above or the caller
        # provided them), so it's safe to make this connector first-class in the settings
        # registry. Doing it here — not in __init__ — keeps invalid names, which fail the
        # resolution above, out of AllConnectorSettings.
        self._ensure_registered_in_connector_settings()

        # Get default wallet if not provided
        if not self._wallet_address:
            wallet_address, error = await self._get_gateway_instance().get_default_wallet(
                self._chain
            )
            if error:
                raise ValueError(f"Failed to get default wallet: {error}")
            self._wallet_address = wallet_address

        # Fail loudly if a pinned wallet did not make it through the connector config.
        assert_wallet_binding(
            getattr(self._gateway_config, "gateway_wallet_address", None),
            self._wallet_address,
            chain=self._chain,
        )
        if self._wallet_address:
            self.logger().info(f"Gateway connector bound to wallet {self._wallet_address}")

        # Fetch network config to get swap provider
        try:
            namespace = f"{self._chain}-{self._network}"
            network_config = await self._get_gateway_instance().get_configuration(namespace)
            if network_config:
                self._swap_provider = network_config.get("swapProvider")
                if self._swap_provider:
                    self.logger().info(f"Swap provider for {namespace}: {self._swap_provider}")
        except Exception as e:
            self.logger().warning(f"Failed to get network config for {self._chain}-{self._network}: {e}")

        # Update the name to same as the connector name
        self._name = f"{self._connector_name}"

        if self._trading_required:
            self._status_polling_task = safe_ensure_future(self._status_polling_loop())
            self._balance_polling_task = safe_ensure_future(self._balance_polling_loop())
            self._get_gas_estimate_task = safe_ensure_future(self.get_gas_estimate())
        self._get_chain_info_task = safe_ensure_future(self.get_chain_info())
        # Load token data to populate amount quantum dict
        await self.load_token_data()
        # Fetch initial balances
        if self._trading_required:
            await self.update_balances()

    async def stop_network(self):
        if self._status_polling_task is not None:
            self._status_polling_task.cancel()
            self._status_polling_task = None
        if self._balance_polling_task is not None:
            self._balance_polling_task.cancel()
            self._balance_polling_task = None
        if self._get_chain_info_task is not None:
            self._get_chain_info_task.cancel()
            self._get_chain_info_task = None
        if self._get_gas_estimate_task is not None:
            self._get_gas_estimate_task.cancel()
            self._get_gas_estimate_task = None

    async def _status_polling_loop(self):
        while True:
            try:
                self._poll_notifier = asyncio.Event()
                await self._poll_notifier.wait()
                await self.update_order_status(self.gateway_orders)
                self._last_poll_timestamp = self.current_timestamp
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.logger().error(str(e), exc_info=True)

    async def _balance_polling_loop(self):
        """Periodically update wallet balances."""
        while True:
            try:
                await asyncio.sleep(self.BALANCE_POLL_INTERVAL)
                await self.update_balances()
                self._last_balance_poll_timestamp = self.current_timestamp
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.logger().error(f"Error updating balances: {str(e)}", exc_info=True)

    async def load_token_data(self):
        tokens = await GatewayHttpClient.get_instance().get_tokens(self.chain, self.network)
        for t in tokens.get("tokens", []):
            symbol = t["symbol"]
            self._amount_quantum_dict[symbol] = Decimal(str(10 ** -t["decimals"]))
            # Store complete token data for easy access
            self._token_data[symbol] = t

    def get_taker_order_type(self):
        return OrderType.LIMIT

    def get_order_price_quantum(self, trading_pair: str, price: Decimal) -> Decimal:
        return Decimal("1e-15")

    def get_order_size_quantum(self, trading_pair: str, order_size: Decimal) -> Decimal:
        base, quote = trading_pair.split("-")
        # Memecoins are traded by mint address (symbols collide), so they aren't in
        # the symbol-keyed token dict. Fall back to the SPL/pump.fun norm of 6
        # decimals rather than KeyError-crashing the order.
        default_quantum = Decimal("1e-6")
        base_quantum = self._amount_quantum_dict.get(base, default_quantum)
        quote_quantum = self._amount_quantum_dict.get(quote, default_quantum)
        return max(base_quantum, quote_quantum)

    def get_price_by_type(self, trading_pair: str, price_type: PriceType) -> Decimal:
        """
        Gets price by type for gateway connectors.

        For AMM connectors without order books, returns NaN.
        Callers should handle NaN by fetching price from gateway or using fallback.

        :param trading_pair: The market trading pair
        :param price_type: The price type (MidPrice, BestBid, BestAsk, etc.)
        :returns: The price or NaN if not available
        """
        # Gateway AMM connectors don't maintain order books
        # Return NaN to signal that price should be fetched from gateway
        return Decimal("nan")

    def get_token_info(self, token_symbol: str) -> Optional[Dict[str, Any]]:
        """Get token information for a given symbol."""
        return self._token_data.get(token_symbol)

    def get_token_by_address(self, token_address: str) -> Optional[Dict[str, Any]]:
        """Get token information for a given address."""
        # Search through all tokens to find matching address
        for symbol, token_data in self._token_data.items():
            if token_data.get("address", "").lower() == token_address.lower():
                return token_data
        return None

    async def get_chain_info(self):
        """
        Calls the base endpoint of the connector on Gateway to know basic info about chain being used.
        """
        try:
            self._chain_info = await self._get_gateway_instance().get_network_status(
                chain=self.chain, network=self.network
            )
            # Get native currency using the proper method from gateway_http_client
            self.logger().debug(f"Getting native currency for chain={self.chain}, network={self.network}")
            native_currency = await self._get_gateway_instance().get_native_currency_symbol(
                chain=self.chain, network=self.network
            )
            if native_currency:
                self._native_currency = native_currency
                self.logger().info(f"Set native currency to: {self._native_currency} for {self.chain}-{self.network}")
            else:
                self.logger().error(f"Failed to get native currency for {self.chain}-{self.network}, got: {native_currency}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.logger().network(
                "Error fetching chain info",
                exc_info=True,
                app_warning_msg=str(e)
            )

    async def get_gas_estimate(self):
        """
        Gets the gas estimates for the connector.
        """
        try:
            response: Dict[str, Any] = await self._get_gateway_instance().estimate_gas(
                chain=self.chain, network=self.network
            )

            # Use the new fee and feeAsset fields from the response
            fee = response.get("fee", None)
            fee_asset = response.get("feeAsset", None)

            if fee is not None and fee_asset is not None:
                # Create a TokenAmount object for the network fee using the provided fee asset
                self.network_transaction_fee = TokenAmount(
                    token=fee_asset,
                    amount=Decimal(str(fee))
                )
                self.logger().debug(f"Set network transaction fee: {fee} {fee_asset}")
            else:
                self.logger().warning(
                    f"Incomplete gas estimate response: fee={fee}, feeAsset={fee_asset}"
                )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.logger().network(
                f"Error getting gas estimates for {self.connector_name} on {self.network}.",
                exc_info=True,
                app_warning_msg=str(e)
            )

    @property
    def ready(self):
        status = self.status_dict
        if not all(status.values()):
            # Log which items are not ready
            not_ready = [k for k, v in status.items() if not v]
            self.logger().debug(f"Connector {self.name} not ready. Missing: {not_ready}. Status: {status}")
        return all(status.values())

    @property
    def status_dict(self) -> Dict[str, bool]:
        has_balance = len(self._account_balances) > 0
        has_native_currency = self._native_currency is not None
        has_network_fee = self.network_transaction_fee is not None

        status = {
            "account_balance": has_balance if self._trading_required else True,
            "native_currency": has_native_currency,
            "network_transaction_fee": has_network_fee if self._trading_required else True,
        }

        # Debug logging
        self.logger().debug(
            f"Status check for {self.name}: "
            f"balances={len(self._account_balances)}, "
            f"native_currency={self._native_currency}, "
            f"network_fee={self.network_transaction_fee}, "
            f"trading_required={self._trading_required}"
        )

        return status

    async def check_network(self) -> NetworkStatus:
        """
        Checks if the gateway is up and running.
        """
        try:
            if await self._get_gateway_instance().ping_gateway():
                return NetworkStatus.CONNECTED
        except asyncio.CancelledError:
            raise
        except Exception:
            return NetworkStatus.NOT_CONNECTED
        return NetworkStatus.NOT_CONNECTED

    def tick(self, timestamp: float):
        """
        Is called automatically by the clock for each clock's tick (1 second by default).
        It checks if status polling task is due for execution.
        """
        if time.time() - self._last_poll_timestamp > self.POLL_INTERVAL:
            if self._poll_notifier is not None and not self._poll_notifier.is_set():
                self._poll_notifier.set()

    async def update_balances(self):
        """
        Calls Gateway API to update total and available balances.
        """
        if self._native_currency is None:
            await self.get_chain_info()
        local_asset_names = set(self._account_balances.keys())
        remote_asset_names = set()
        # Derive tokens from current trading pairs (not just init-time _tokens)
        tokens = set()
        for trading_pair in self._trading_pairs:
            tokens.update(set(trading_pair.split("_")[0].split("-")))
        token_list = list(tokens)
        if self._native_currency and self._native_currency not in tokens:
            token_list.append(self._native_currency)
        resp_json: Dict[str, Any] = await self._get_gateway_instance().get_balances(
            chain=self.chain,
            network=self.network,
            address=self.address,
            token_symbols=token_list
        )
        for token, bal in resp_json["balances"].items():
            self._account_available_balances[token] = Decimal(str(bal))
            self._account_balances[token] = Decimal(str(bal))
            remote_asset_names.add(token)
        asset_names_to_remove = local_asset_names.difference(remote_asset_names)
        for asset_name in asset_names_to_remove:
            del self._account_available_balances[asset_name]
            del self._account_balances[asset_name]
        self._in_flight_orders_snapshot = {k: copy.copy(v) for k, v in self._order_tracker.all_orders.items()}
        self._in_flight_orders_snapshot_timestamp = self.current_timestamp

    async def _update_balances(self):
        """
        This is called by UserBalances.
        """
        await self.update_balances()

    async def _update_order_status(self):
        """
        Update status for all in-flight orders.
        This is the parameterless wrapper matching exchange connector interface.
        """
        await self.update_order_status(self.gateway_orders)

    async def _initialize_trading_pair_symbol_map(self):
        """
        Initialize chain/network info for gateway connectors.
        This ensures chain is detected before _update_balances is called.
        """
        # Auto-detect chain and network if not provided
        if not self._chain or not self._network:
            chain, network, error = await self._get_gateway_instance().get_connector_chain_network(
                self._connector_name
            )
            if error:
                raise ValueError(f"Failed to get chain/network info: {error}")
            if not self._chain:
                self._chain = chain
            if not self._network:
                self._network = network
            # Update name now that we have chain/network
            self._name = f"{self._connector_name}_{self._chain}_{self._network}"

        # Auto-detect wallet if not provided
        if not self._wallet_address:
            wallet_address, error = await self._get_gateway_instance().get_default_wallet(
                self._chain
            )
            if error:
                raise ValueError(f"Failed to get default wallet: {error}")
            self._wallet_address = wallet_address

    async def _update_trading_rules(self):
        """
        No-op for gateway connectors.
        Gateway connectors don't have trading rules in the same way as exchange connectors.
        """
        pass

    async def cancel_all(self, timeout_seconds: float) -> List[CancellationResult]:
        """
        This is intentionally left blank, because cancellation is expensive on blockchains. It's not worth it for
        Hummingbot to force cancel all orders whenever Hummingbot quits.
        """
        return []

    def _get_gateway_instance(self) -> GatewayHttpClient:
        """
        Returns the Gateway HTTP instance.
        """
        gateway_instance = GatewayHttpClient.get_instance(self._gateway_config)
        return gateway_instance

    async def _execute_with_retry(
        self,
        operation: Callable[[], T],
        operation_name: str,
        max_retries: int = 10,
        retry_delay: float = 1.0,
    ) -> T:
        """
        Execute a gateway operation with retry logic for timeout errors.

        Retries on:
        - TRANSACTION_TIMEOUT errors (exception from Gateway)
        - Pending/unconfirmed transactions (status != 1 in response)

        Does NOT retry on operation errors (SIMULATION_FAILED, SLIPPAGE_EXCEEDED,
        INSUFFICIENT_BALANCE, ...): what a failure means for the operation is the
        caller's decision, not the transport's. The LP executor's CLOSING loop, for
        example, owns close retries and passes max_retries=0 for a single attempt
        per re-entry.

        :param operation: Async callable that performs the gateway operation
        :param operation_name: Description for logging (e.g., "execute swap")
        :param max_retries: Maximum number of retry attempts for timeout errors
        :param retry_delay: Seconds to sleep between retry attempts
        :return: Result from the operation
        :raises: Original exception if non-retryable or max retries exceeded
        """
        current_retries = 0

        while True:
            try:
                result = await operation()

                # Check if result is a dict with status field (transaction response)
                # status: 1 = CONFIRMED, 0 = PENDING, -1 = NOT_CONFIRMED
                if isinstance(result, dict) and "status" in result:
                    status = result.get("status")
                    signature = result.get("signature", "unknown")

                    if status == 1:
                        # Transaction confirmed - success
                        return result
                    elif status == -1:
                        # Transaction landed but failed on-chain. Typed so the caller
                        # can decide what it means for its operation; never retried
                        # here since re-submitting e.g. a swap can double-spend.
                        self.logger().error(
                            f"{operation_name} FAILED: Transaction {signature} not confirmed on-chain."
                        )
                        raise Exception(f"Transaction {signature} not confirmed on-chain [code: TX_NOT_CONFIRMED]")
                    elif status == 0:
                        # Transaction broadcast but unconfirmed. NEVER re-submit while
                        # it can still land — re-invoking the operation posts a brand-new
                        # transaction while every previous pending one remains landable
                        # (Gateway's own timeout says "verify the signature on-chain
                        # before retrying"). Poll the signature to a terminal state.
                        if not signature or signature == "unknown":
                            # Nothing pollable and possibly something broadcast:
                            # TX_UNRESOLVED classifies non-retryable, so the plain
                            # retry path can never re-submit it.
                            raise Exception(
                                f"{operation_name} returned pending with no signature to reconcile "
                                "[code: TX_UNRESOLVED]"
                            )
                        outcome = await self._await_signature_terminal(signature, operation_name)
                        if outcome == "CONFIRMED":
                            # Landed, but the route's `data` block is gone for good: the
                            # PENDING reply never carried one and poll only returns raw
                            # chain txData. Flag the gap (see TX_DATA_UNAVAILABLE) so
                            # callers fail loudly instead of booking zeros.
                            return self._confirmed_without_data(result, signature)
                        # DROPPED: the tx can no longer land, so one fresh submission
                        # is safe — it counts against the retry budget.
                        current_retries += 1
                        if current_retries >= max_retries:
                            self.logger().error(
                                f"{operation_name} FAILED: transaction dropped and retry budget "
                                f"({max_retries}) exhausted."
                            )
                            raise Exception(
                                f"Transaction {signature} dropped after {current_retries} submissions "
                                "[code: TRANSACTION_TIMEOUT]"
                            )
                        self.logger().warning(
                            f"{operation_name}: transaction {signature} dropped (never landed); "
                            f"re-submitting (attempt {current_retries + 1}/{max_retries + 1})."
                        )
                        await asyncio.sleep(retry_delay)
                        continue
                    else:
                        # Unknown status, return as-is
                        return result
                else:
                    # No status field - return result as-is
                    return result

            except asyncio.CancelledError:
                raise
            except Exception as e:
                action = self._classify_error(e, operation_name, current_retries, max_retries)

                if action == RetryAction.FAIL_IMMEDIATE:
                    raise
                elif action == RetryAction.STOP:
                    raise
                elif action == RetryAction.RETRY:
                    current_retries += 1
                    # A timeout error means a transaction WAS broadcast; its signature
                    # (embedded in Gateway's message) must be reconciled before any
                    # re-submission. RATE_LIMITED and signature-less timeouts broadcast
                    # nothing, so a plain delayed retry is safe.
                    timeout_signature = self._extract_timeout_signature(str(e))
                    if timeout_signature:
                        outcome = await self._await_signature_terminal(timeout_signature, operation_name)
                        if outcome == "CONFIRMED":
                            self.logger().warning(
                                f"{operation_name}: transaction {timeout_signature} confirmed after "
                                "timeout; not re-submitting."
                            )
                            return self._confirmed_without_data({}, timeout_signature)
                        self.logger().warning(
                            f"{operation_name}: transaction {timeout_signature} dropped (never landed); "
                            f"re-submitting (retry {current_retries}/{max_retries})."
                        )
                    else:
                        self.logger().warning(
                            f"{operation_name} error (retry {current_retries}/{max_retries}): {e}. Retrying..."
                        )
                    await asyncio.sleep(retry_delay)
                    # Continue to next iteration

    def _confirmed_without_data(self, result: Dict[str, Any], signature: str) -> Dict[str, Any]:
        """
        Build the CONFIRMED response for a transaction reconciled by polling its signature.

        The route's `data` block cannot be recovered on this path (see TX_DATA_UNAVAILABLE),
        so it is dropped rather than faked, and the response is flagged so callers can tell
        "confirmed, data unavailable" apart from "confirmed, data says zero".
        """
        reconciled = {k: v for k, v in result.items() if k != "data"}
        reconciled["signature"] = signature
        reconciled["status"] = 1
        reconciled[TX_DATA_UNAVAILABLE] = True
        self.logger().warning(
            f"Transaction {signature} confirmed by signature reconciliation; Gateway's response "
            "data (amounts, fees, position address) is not recoverable for this transaction."
        )
        return reconciled

    @staticmethod
    def _extract_timeout_signature(error_str: str) -> Optional[str]:
        """Signature embedded in a Gateway TRANSACTION_TIMEOUT message, if any."""
        if "TRANSACTION_TIMEOUT" not in error_str:
            return None
        match = _TIMEOUT_SIGNATURE_PATTERN.search(error_str)
        return match.group(1) if match else None

    async def _await_signature_terminal(self, signature: str, operation_name: str) -> str:
        """
        Poll a broadcast-but-unconfirmed signature to a terminal state.

        Returns "CONFIRMED" when the tx landed successfully, and "DROPPED" only once
        it can no longer land. NOT_FOUND on its own is never that proof: a signature
        the cluster has not seen YET reads exactly like one it will never see, and the
        transaction stays landable until its blockhash expires (~90s on Solana — see
        Gateway's getSignatureStatus, which is where that rule is written down). So
        NOT_FOUND is terminal only when it is STILL NOT_FOUND at SIGNATURE_POLL_TIMEOUT,
        which outlasts that window; a streak reached earlier decides nothing, because
        re-submitting on it posts a second transaction while the first is still live.

        Raises typed TX_NOT_CONFIRMED when it landed but failed on-chain, and typed
        TX_UNRESOLVED when the cluster still calls it pending at the deadline — the
        caller must NOT re-submit in that case (the tx may still land).
        """
        deadline = time.time() + self.SIGNATURE_POLL_TIMEOUT
        not_found_streak = 0
        while time.time() < deadline:
            await asyncio.sleep(self.SIGNATURE_POLL_INTERVAL)
            try:
                poll = await self._get_gateway_instance().get_transaction_status(
                    self._chain, self._network, signature, fail_silently=True
                )
            except Exception as poll_error:
                self.logger().warning(
                    f"{operation_name}: error polling {signature}: {poll_error}; retrying poll."
                )
                continue

            tx_status = (poll or {}).get("txStatus")
            if tx_status == 1:
                return "CONFIRMED"
            if tx_status == -1:
                error_msg = (poll or {}).get("error") or "Transaction failed on-chain"
                raise Exception(
                    f"Transaction {signature} failed on-chain: {error_msg} [code: TX_NOT_CONFIRMED]"
                )
            if tx_status == -2:
                not_found_streak += 1
            else:
                not_found_streak = 0

        # Deadline reached, so the blockhash has expired: a signature the cluster still
        # does not know can never land now, and exactly one fresh submission is safe.
        if not_found_streak >= self.SIGNATURE_NOT_FOUND_STRIKES:
            self.logger().info(
                f"{operation_name}: transaction {signature} still unknown to the cluster after "
                f"{self.SIGNATURE_POLL_TIMEOUT:.0f}s (blockhash expired); it can no longer land."
            )
            return "DROPPED"

        # Anything else — last seen pending, or polls that never resolved — leaves the
        # transaction landable. Deliberately NOT [code: TRANSACTION_TIMEOUT]: that code is
        # retryable, and this exception must never re-enter the retry loop.
        raise Exception(
            f"Transaction {signature} still unresolved after {self.SIGNATURE_POLL_TIMEOUT:.0f}s of "
            "polling; NOT re-submitting (it may still land) [code: TX_UNRESOLVED]"
        )

    def _classify_error(
        self,
        error: Exception,
        operation_name: str,
        current_retries: int,
        max_retries: int,
    ) -> RetryAction:
        """
        Classify an error and determine the appropriate retry action.

        :param error: The exception that occurred
        :param operation_name: Description of the operation for logging
        :param current_retries: Current retry count
        :param max_retries: Maximum retries allowed
        :return: RetryAction indicating what to do
        """
        error_str = str(error)
        error_code = extract_error_code(error)

        # Check for non-retryable errors
        if error_code and error_code in NON_RETRYABLE_ERROR_CODES:
            self.logger().error(
                f"{operation_name} FAILED: {error}. "
                f"Error code {error_code} is not retryable."
            )
            return RetryAction.FAIL_IMMEDIATE

        # Check for retryable codes (timeout with signature reconciliation handled
        # by the caller; rate limiting with a plain delayed retry)
        is_timeout = error_code in RETRYABLE_ERROR_CODES or "TRANSACTION_TIMEOUT" in error_str

        if not is_timeout:
            # No error code and not a timeout - fail immediately
            self.logger().error(
                f"{operation_name} FAILED: {error}. Error is not retryable."
            )
            return RetryAction.FAIL_IMMEDIATE

        # Timeout error - check if we can retry
        if current_retries >= max_retries:
            self.logger().error(
                f"{operation_name} FAILED after {max_retries} timeout retries. "
                f"Manual intervention required. Error: {error}"
            )
            return RetryAction.STOP

        return RetryAction.RETRY

    def start_tracking_order(self,
                             order_id: str,
                             exchange_order_id: Optional[str] = None,
                             trading_pair: str = "",
                             trade_type: TradeType = TradeType.BUY,
                             price: Decimal = s_decimal_0,
                             amount: Decimal = s_decimal_0,
                             gas_price: Decimal = s_decimal_0,
                             is_approval: bool = False,
                             order_type: OrderType = OrderType.AMM_SWAP):
        """
        Starts tracking an order by adding it to ClientOrderTracker and emitting OrderCreated event.
        """
        order = GatewayInFlightOrder(
            client_order_id=order_id,
            exchange_order_id=exchange_order_id,
            trading_pair=trading_pair,
            order_type=order_type,
            trade_type=trade_type,
            price=price,
            amount=amount,
            gas_price=gas_price,
            creation_timestamp=self.current_timestamp,
            initial_state=OrderState.PENDING_APPROVAL if is_approval else OrderState.PENDING_CREATE
        )
        self._order_tracker.start_tracking_order(order)

        # Emit OrderCreated event immediately for non-approval orders
        # This ensures the order exists in external systems (e.g., database) before fill events
        if not is_approval:
            self._order_tracker._trigger_created_event(order)
            # Transition to OPEN state to prevent duplicate OrderCreated from process_order_update
            order.current_state = OrderState.OPEN

    def stop_tracking_order(self, order_id: str):
        """
        Stops tracking an order by simply removing it from _in_flight_orders dictionary in ClientOrderTracker.
        """
        self._order_tracker.stop_tracking_order(client_order_id=order_id)

    # How many order failures to keep a reason for. An executor asks within a tick or two
    # of the failure, so this only has to outlive that.
    MAX_REMEMBERED_FAILURES = 100

    def order_failure_reason(self, order_id: str) -> Optional[str]:
        """Why an order failed, as Gateway explained it, or None if it is not remembered.

        Gateway's message carries its machine-readable code (`[code: SLIPPAGE_EXCEEDED]`),
        which is what makes a caller's response to the failure something other than a
        guess.
        """
        return self._order_failure_reasons.get(order_id)

    def _handle_operation_failure(self, order_id: str, trading_pair: str, operation_name: str, error: Exception):
        """
        Helper method to handle operation failures consistently across different methods.
        Logs the error and updates the order state to FAILED.

        :param order_id: The ID of the order that failed
        :param trading_pair: The trading pair for the order
        :param operation_name: A description of the operation that failed
        :param error: The exception that occurred
        """
        self.logger().error(
            f"Error {operation_name} for {trading_pair} on {self.connector_name}: {str(error)}",
            exc_info=True
        )
        # Keep why it failed, not just that it did. The order tracker records FAILED and
        # nothing else, so an executor watching the order sees a state with no reason and
        # cannot tell a slippage rejection — which a wider tolerance would fix — from an
        # insufficient balance, which it would not. Bounded, because this is a cache of
        # last resort and not a log.
        self._order_failure_reasons[order_id] = str(error)
        if len(self._order_failure_reasons) > self.MAX_REMEMBERED_FAILURES:
            self._order_failure_reasons.pop(next(iter(self._order_failure_reasons)))

        order_update: OrderUpdate = OrderUpdate(
            client_order_id=order_id,
            trading_pair=trading_pair,
            update_timestamp=self.current_timestamp,
            new_state=OrderState.FAILED
        )
        self._order_tracker.process_order_update(order_update)

    async def update_order_status(self, tracked_orders: List[GatewayInFlightOrder]):
        """
        Calls REST API to get status update for each in-flight AMM orders.
        """
        if len(tracked_orders) < 1:
            return

        tx_hash_list: List[str] = [
            tx_hash for tx_hash in await safe_gather(
                *[tracked_order.get_exchange_order_id() for tracked_order in tracked_orders],
                return_exceptions=True
            )
            if not isinstance(tx_hash, Exception)
        ]

        self.logger().info(
            "Polling for order status updates of %d orders. Transaction hashes: %s",
            len(tracked_orders),
            tx_hash_list
        )

        update_results: List[Union[Dict[str, Any], Exception]] = await safe_gather(*[
            self._get_gateway_instance().get_transaction_status(
                self.chain,
                self.network,
                tx_hash
            )
            for tx_hash in tx_hash_list
        ], return_exceptions=True)

        for tracked_order, tx_details in zip(tracked_orders, update_results):
            if isinstance(tx_details, Exception):
                self.logger().error(f"An error occurred fetching transaction status of {tracked_order.client_order_id}")
                continue

            if "signature" not in tx_details:
                self.logger().error(f"No signature field for transaction status of {tracked_order.client_order_id}: "
                                    f"{tx_details}.")
                continue

            tx_status: int = tx_details["txStatus"]
            fee = tx_details.get("fee", 0)

            # Chain-specific check for transaction success
            if tx_status == TransactionStatus.CONFIRMED.value:
                self.process_transaction_confirmation_update(tracked_order=tracked_order, fee=Decimal(str(fee or 0)))

                order_update: OrderUpdate = OrderUpdate(
                    client_order_id=tracked_order.client_order_id,
                    trading_pair=tracked_order.trading_pair,
                    update_timestamp=self.current_timestamp,
                    new_state=OrderState.FILLED,
                    misc_updates={
                        "fee_asset": self._native_currency,
                    }
                )
                self._order_tracker.process_order_update(order_update)

            # Check if transaction is still pending
            elif tx_status == TransactionStatus.PENDING.value:
                pass

            # Transaction unknown to the chain. Transient right after submission
            # (propagation lag), but terminal once old enough that the transaction
            # can no longer land — without this, a dropped transaction polls as
            # pending forever and the order never resolves.
            elif tx_status == TransactionStatus.NOT_FOUND.value:
                if self.current_timestamp - tracked_order.creation_timestamp > self.TX_NOT_FOUND_DEADLINE:
                    self.logger().warning(
                        f"Transaction {tracked_order.exchange_order_id} for order "
                        f"{tracked_order.client_order_id} still not found on-chain more than "
                        f"{self.TX_NOT_FOUND_DEADLINE:.0f}s after order creation; counting toward lost-order limit."
                    )
                    await self._order_tracker.process_order_not_found(tracked_order.client_order_id)

            # Transaction failed
            elif tx_status == TransactionStatus.FAILED.value:
                self.logger().network(
                    f"Transaction failed for order {tracked_order.client_order_id}: {tx_details}.",
                    app_warning_msg=f"Transaction failed for order {tracked_order.client_order_id}."
                )
                order_update: OrderUpdate = OrderUpdate(
                    client_order_id=tracked_order.client_order_id,
                    trading_pair=tracked_order.trading_pair,
                    update_timestamp=self.current_timestamp,
                    new_state=OrderState.FAILED
                )
                self._order_tracker.process_order_update(order_update)

                # Trigger TransactionFailure event
                self.trigger_event(
                    MarketEvent.TransactionFailure,
                    MarketTransactionFailureEvent(
                        timestamp=self.current_timestamp,
                        order_id=tracked_order.client_order_id,
                    )
                )

    def process_transaction_confirmation_update(self, tracked_order: GatewayInFlightOrder, fee: Decimal):
        # Handle both GatewayInFlightOrder (has fee_asset) and base InFlightOrder (doesn't)
        fee_asset = getattr(tracked_order, 'fee_asset', None) or self._native_currency
        trade_fee: TradeFeeBase = AddedToCostTradeFee(
            flat_fees=[TokenAmount(fee_asset, fee)]
        )

        # Handle None values for price/amount
        fill_price = tracked_order.price or Decimal("0")
        fill_amount = tracked_order.amount or Decimal("0")

        trade_update: TradeUpdate = TradeUpdate(
            trade_id=tracked_order.exchange_order_id,
            client_order_id=tracked_order.client_order_id,
            exchange_order_id=tracked_order.exchange_order_id,
            trading_pair=tracked_order.trading_pair,
            fill_timestamp=self.current_timestamp,
            fill_price=fill_price,
            fill_base_amount=fill_amount,
            fill_quote_amount=fill_amount * fill_price,
            fee=trade_fee
        )

        self._order_tracker.process_trade_update(trade_update)

    def update_order_from_hash(self, order_id: str, trading_pair: str, transaction_hash: str, transaction_result: dict):
        """
        Helper to create and process an OrderUpdate from a transaction hash and result dict.
        """
        # Extract fee from data field if present (new response format)
        # Otherwise fall back to top-level fee field (legacy format)
        fee = 0
        if "data" in transaction_result and isinstance(transaction_result["data"], dict):
            fee = transaction_result["data"].get("fee", 0)
        else:
            fee = transaction_result.get("fee", 0)

        order_update = OrderUpdate(
            client_order_id=order_id,
            exchange_order_id=transaction_hash,
            trading_pair=trading_pair,
            update_timestamp=self.current_timestamp,
            new_state=OrderState.OPEN,
            misc_updates={
                "gas_cost": Decimal(str(fee or 0)),
                "gas_price_token": self._native_currency,
            }
        )
        self._order_tracker.process_order_update(order_update)

    async def get_balance_by_address(self, token_address: str) -> Decimal:
        """
        Get balance for a token by its contract address.
        Fetches directly from Gateway using the token address.

        Gateway automatically converts addresses to symbols in the response
        (e.g., wrapped SOL address returns balance keyed by "SOL").

        :param token_address: The token contract address
        :return: Balance for the token
        """
        try:
            resp_json: Dict[str, Any] = await self._get_gateway_instance().get_balances(
                chain=self.chain,
                network=self.network,
                address=self.address,
                token_symbols=[token_address]
            )

            if "balances" in resp_json:
                balances = resp_json["balances"]

                # First try the address as key
                if token_address in balances:
                    return Decimal(str(balances[token_address]))

                # Gateway may return balance keyed by symbol instead of address
                # Since we requested one token, take the first (and only) balance
                elif len(balances) == 1:
                    symbol, balance_str = next(iter(balances.items()))
                    return Decimal(str(balance_str))
                else:
                    return s_decimal_0
            else:
                return s_decimal_0
        except Exception as e:
            self.logger().error(f"Error fetching balance for token address {token_address}: {str(e)}", exc_info=True)
            return s_decimal_0

    async def approve_token(self, token_symbol: str, spender: Optional[str] = None, amount: Optional[Decimal] = None) -> str:
        """
        Approve tokens for spending by the connector's spender contract.

        :param token_symbol: The token to approve
        :param spender: Optional custom spender address (defaults to connector's spender)
        :param amount: Optional approval amount (defaults to max uint256)
        :return: The approval transaction hash
        """
        try:
            # Create approval order ID
            order_id = f"approve-{token_symbol.lower()}-{get_tracking_nonce()}"

            # Call gateway to approve token
            approve_result = await self._get_gateway_instance().approve_token(
                network=self.network,
                address=self.address,
                token=token_symbol,
                spender=spender or self._connector_name,
                amount=str(amount) if amount else None
            )

            if "signature" not in approve_result:
                raise Exception(f"No transaction hash returned from approval: {approve_result}")

            transaction_hash = approve_result["signature"]

            # Start tracking the approval order
            self.start_tracking_order(
                order_id=order_id,
                exchange_order_id=transaction_hash,
                trading_pair=f"{token_symbol}-APPROVAL",
                trade_type=TradeType.BUY,  # Use BUY as a placeholder for approval
                price=s_decimal_0,
                amount=amount or s_decimal_0,
                # No gas_price: Gateway's approve response is {signature, status, data},
                # and data carries a total `fee`, never a per-unit gasPrice. Reading one
                # produced Decimal(0) on every approval — the same value the parameter
                # already defaults to, but dressed up as something Gateway had reported.
                is_approval=True
            )

            # Update order with transaction hash
            self.update_order_from_hash(
                order_id=order_id,
                trading_pair=f"{token_symbol}-APPROVAL",
                transaction_hash=transaction_hash,
                transaction_result=approve_result
            )

            self.logger().info(f"Token approval submitted. Order ID: {order_id}, Transaction: {transaction_hash}")

            return order_id

        except Exception as e:
            self.logger().error(f"Error approving {token_symbol}: {str(e)}", exc_info=True)
            raise
