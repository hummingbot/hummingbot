"""The Gateway connectors' client: the transaction module, in process.

A Gateway connector (``hummingbot/connector/gateway``) asks its Gateway client
for quotes, swaps, balances and transaction statuses. :class:`SolanaTxClient`
is that client. It answers in Gateway's response shapes, in process, with no
Gateway server: it quotes and builds
through the transaction module, signs with a wallet held locally, and reads and
sends through one Solana RPC. A failure is a :class:`GatewayError` carrying the
code Gateway would have answered.

Scope: Solana mainnet-beta. Swaps through the routers (Jupiter, DFlow) and
in the pools of Meteora, Orca and Raydium; liquidity positions in those pools.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence, Tuple

import condor_tx_py as native
from solders.keypair import Keypair

from hummingbot.client.config.config_helpers import load_client_config_map_from_file
from hummingbot.connector.gateway.solana import (
    accounts,
    assemble,
    balances,
    monitor,
    program_errors,
    rpc as rpc_module,
    submit,
)
from hummingbot.connector.gateway.solana.accounts import NATIVE_MINT, SOL_DECIMALS
from hummingbot.connector.gateway.solana.adapter import REGISTRY, Context, Quote
from hummingbot.connector.gateway.solana.connectors import (
    POOLS,
    ROUTERS,
    NoRoute,
    PoolError,
    PositionNotFound,
    RateLimited,
    RouterError,
    connector_name,
    pool_lookup,
    router_base,
)
from hummingbot.connector.gateway.solana.intents import (
    CHAIN_NETWORK,
    AddProRanges,
    CancelLimitOrder,
    CollectProFees,
    DepositProSlots,
    ExecuteAmmSwap,
    ExecuteClmmSwap,
    ExecuteRouterSwap,
    Intent,
    IntentError,
    LimitOrder,
    Liquidity,
    OpenLimitOrder,
    OpenProPosition,
    OrderLevel,
    ProPosition,
    ProRange,
    ProSlotDeposit,
    RemoveProRanges,
    SetProDelegate,
    Swap,
    WithdrawProSlots,
    lp_on,
)
from hummingbot.connector.gateway.solana.prepare import (
    PrepareError,
    SimulationFailed,
    SlippageExceeded,
    TooLarge,
    prepare,
    refresh,
)
from hummingbot.connector.gateway.solana.rpc import Rpc, RpcError
from hummingbot.connector.gateway.solana.solana_auth import SolanaAuth, WalletError
from hummingbot.connector.gateway.solana.solana_utils import NAME as CONNECTOR_NAME
from hummingbot.connector.gateway.solana.tokens import Token, TokenError, Tokens
from hummingbot.core.data_type.common import TradeType
from hummingbot.core.gateway.gateway_error import GatewayError

CHAIN = "solana"
NETWORK = "mainnet-beta"
#: The compute units a transaction is assumed to take for a fee estimate.
DEFAULT_COMPUTE_UNITS = 200_000
NATIVE_CURRENCY = "SOL"
#: How long a quote may be executed by its id: a route is built on the prices of its moment.
QUOTE_TTL_S = 30.0
#: The amounts of each side a deposit names: zero is the side it takes none of.
DEPOSIT_AMOUNTS = ("baseTokenAmount", "quoteTokenAmount")
#: How long the pool found for a pair on a connector is kept.
POOL_TTL_S = 300.0
#: How long a swap waits for its routers' quotes before it takes the best it has:
#: a router that has not answered by then is left out, unless none has.
ROUTER_QUOTE_WINDOW_S = 0.4

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    """What the client runs on: the ``gateway`` section of the client config
    (:func:`settings_from_config`)."""

    rpc_url: str
    #: The RPC provider's request rate limit, in requests a second.
    requests_per_second: float
    #: The routers swaps go through, by their connector names ("jupiter"). A
    #: price is the first one's; a swap is quoted on all and made on the best.
    swap_providers: Tuple[str, ...]
    #: The slippage of a call that names none, in percent.
    slippage_pct: Decimal
    #: Each DEX's API key, for the ones that take one, by its name.
    api_keys: Dict[str, str]


def settings_from_config(gateway_config: Any) -> Settings:
    """The settings the client config's ``gateway`` section holds."""
    keys = {"jupiter": gateway_config.jupiter_api_key, "dflow": gateway_config.dflow_api_key}
    return Settings(
        rpc_url=gateway_config.solana_rpc_url.strip(),
        requests_per_second=float(gateway_config.solana_rpc_requests_per_second),
        swap_providers=tuple(gateway_config.solana_swap_providers),
        slippage_pct=Decimal(gateway_config.solana_slippage_pct),
        api_keys={dex: key for dex, key in keys.items() if key},
    )


def _error(message: str, code: Optional[str] = None) -> GatewayError:
    return GatewayError(message, code=code)


def _as_gateway_error(e: Exception) -> GatewayError:
    """A module failure as the Gateway error a connector classifies by its code."""
    if isinstance(e, GatewayError):
        return e
    if isinstance(e, pool_lookup.PoolLookupUnavailable):
        return _error(str(e), "RATE_LIMITED")
    if isinstance(e, PositionNotFound):
        # Gateway's own answer for a position that is not there: the connector reads it as gone.
        return GatewayError(str(e), status=404, code="NOT_FOUND")
    if isinstance(e, (IntentError, PoolError, TokenError, WalletError)):
        return _error(str(e), "INVALID_PARAMS")
    if isinstance(e, SlippageExceeded):
        return _error(str(e), "SLIPPAGE_EXCEEDED")
    if isinstance(e, SimulationFailed):
        short = program_errors.wallet_short(e.error, e.logs)
        return _error(str(e), "INSUFFICIENT_BALANCE" if short else "SIMULATION_FAILED")
    if isinstance(e, submit.SubmitError):
        # The node's preflight runs the transaction after our simulation passed: the price can move in between.
        known = program_errors.read(e.logs)
        return _error(str(e), "SLIPPAGE_EXCEEDED" if known is not None and known.slippage else None)
    if isinstance(e, NoRoute):
        return _error(str(e), "NO_ROUTE_FOUND")
    if isinstance(e, RateLimited) or (isinstance(e, RpcError) and e.rate_limited):
        return _error(str(e), "RATE_LIMITED")
    if isinstance(e, (PrepareError, RouterError, RpcError, native.NativeError)):
        return _error(str(e))
    raise e


@dataclass(frozen=True)
class _Kept:
    """A quote kept to be executed by its id."""

    intent: Swap
    quote: Quote
    base: Token
    quote_token: Token
    expires_at: float = 0.0

    @property
    def rate(self) -> Decimal:
        """What is received for each unit paid: the higher, the better the quote, whichever the side."""
        return Decimal(self.quote.out_amount) / Decimal(self.quote.in_amount)


class _Chain:
    """What every client on one RPC shares: its connection, and what was
    looked up through it (tokens, the pool of a pair)."""

    def __init__(self, rpc_url: str):
        self.rpc = Rpc(rpc_url)
        self.ctx = Context(rpc=self.rpc)
        self.tokens = Tokens()
        self.pools: Dict[Tuple[str, str, str], Tuple[Dict[str, Any], float]] = {}


_CHAINS: Dict[str, _Chain] = {}


class SolanaTxClient:
    """A Gateway connector's client. A connector makes its own, with its
    wallet (:class:`SolanaAuth`); a data feed makes one with none. Clients on
    one RPC share its connection."""

    #: The DEX connectors this client answers for, as Gateway names them.
    CONNECTORS = frozenset((*ROUTERS, *POOLS))

    @classmethod
    def from_client_config(cls, auth: Optional[SolanaAuth] = None) -> "SolanaTxClient":
        """A client on the settings of the client config file's ``gateway``
        section: with no ``auth``, one that reads and prices but cannot sign
        (a data feed's)."""
        return cls(settings_from_config(load_client_config_map_from_file().gateway), auth)

    def __init__(self, settings: Settings, auth: Optional[SolanaAuth] = None):
        self._settings = settings
        self._auth = auth
        rpc_module.configure(settings.requests_per_second)
        chain = _CHAINS.setdefault(settings.rpc_url, _Chain(settings.rpc_url))
        self._rpc, self._ctx, self._tokens, self._pools = chain.rpc, chain.ctx, chain.tokens, chain.pools
        self._quotes: Dict[str, _Kept] = {}
        for name in ROUTERS:
            router_base.set_api_key(name, settings.api_keys.get(name))

    def _default_wallet(self) -> str:
        if self._auth is None:
            raise _error(f"no Solana wallet is connected: add one with 'connect {CONNECTOR_NAME}'", "INVALID_PARAMS")
        return self._auth.address

    async def close(self) -> None:
        await self._rpc.close()

    # ── chain, network and configuration ────────────────────────────────────

    @staticmethod
    def _check_network(network: str, chain: Optional[str] = None) -> None:
        if chain not in (None, CHAIN) or network not in (NETWORK, CHAIN_NETWORK):
            raise _error(
                f"the Solana transaction module builds for {CHAIN_NETWORK} only, not "
                f"{chain or ''}{'-' if chain else ''}{network}",
                "INVALID_PARAMS",
            )

    async def ping_gateway(self) -> bool:
        return await self._rpc.call("getHealth") == "ok"

    async def get_connector_chain_network(
        self, connector_name: str
    ) -> Tuple[Optional[str], Optional[str], Optional[str]]:
        """The chain and network of a connector: the network itself
        (``solana-mainnet-beta``) or one of its DEX connectors (``jupiter``)."""
        if connector_name != CHAIN_NETWORK and connector_name not in self.CONNECTORS:
            return None, None, (
                f"Unknown connector {connector_name}: the connectors are {CHAIN_NETWORK}, "
                f"{', '.join(sorted(self.CONNECTORS))}"
            )
        return CHAIN, NETWORK, None

    async def get_default_wallet(self, chain: str) -> Tuple[Optional[str], Optional[str]]:
        if chain != CHAIN:
            return None, f"No wallet for chain {chain}: the Gateway connectors trade on Solana only"
        if self._auth is None:
            return None, f"No Solana wallet is connected: add one with 'connect {CONNECTOR_NAME}'"
        return self._auth.address, None

    async def get_default_wallet_for_chain(self, chain: str) -> Optional[str]:
        return self._auth.address if chain == CHAIN and self._auth is not None else None

    async def get_wallets(self, show_hardware: bool = True, fail_silently: bool = False) -> List[Dict[str, Any]]:
        return [{"chain": CHAIN, "walletAddresses": [] if self._auth is None else [self._auth.address]}]

    async def get_configuration(self, namespace: Optional[str] = None, fail_silently: bool = False) -> Dict[str, Any]:
        if namespace not in (None, CHAIN_NETWORK):
            raise _error(f"no configuration namespace {namespace!r}", "INVALID_PARAMS")
        return {
            "swapProviders": list(self._settings.swap_providers),
            "nativeCurrencySymbol": NATIVE_CURRENCY,
            "defaultComputeUnits": DEFAULT_COMPUTE_UNITS,
        }

    async def get_native_currency_symbol(self, chain: str, network: str) -> Optional[str]:
        self._check_network(network, chain)
        return NATIVE_CURRENCY

    async def get_network_status(
        self, chain: Optional[str] = None, network: Optional[str] = None, fail_silently: bool = False
    ) -> Dict[str, Any]:
        """Gateway's ``GET /chains/solana/status``."""
        self._check_network(network or NETWORK, chain)
        return {
            "chain": CHAIN,
            "network": NETWORK,
            "rpcUrl": self._rpc.host,
            "rpcProvider": "url",
            "currentBlockNumber": int(await self._rpc.call("getSlot", [{"commitment": "confirmed"}])),
            "nativeCurrency": NATIVE_CURRENCY,
            "swapProviders": list(self._settings.swap_providers),
        }

    async def estimate_gas(self, chain: str, network: str, gas_limit: Optional[int] = None) -> Dict[str, Any]:
        """Gateway's ``GET /chains/solana/estimate-gas``: the network fee of a
        one-signature transaction of the default compute units at the recent
        priority fee."""
        self._check_network(network, chain)
        units = gas_limit or DEFAULT_COMPUTE_UNITS
        price = await assemble.priority_fee(self._rpc, [])
        lamports = assemble.LAMPORTS_PER_SIGNATURE + -(-units * price // 1_000_000)
        return {
            "feePerComputeUnit": price / 1_000_000,
            "denomination": "lamports",
            "computeUnits": units,
            "feeAsset": NATIVE_CURRENCY,
            "fee": float(Decimal(lamports).scaleb(-SOL_DECIMALS)),
            "timestamp": int(time.time() * 1000),
        }

    # ── tokens and balances ─────────────────────────────────────────────────

    async def get_token(
        self, symbol_or_address: str, chain: str, network: str, fail_silently: bool = False
    ) -> Dict[str, Any]:
        self._check_network(network, chain)
        try:
            return {"token": (await self._tokens.get(symbol_or_address)).as_gateway()}
        except TokenError as e:
            return {"error": f"Token '{symbol_or_address}' not found on {chain}/{network}: {e}"}
        except RouterError as e:
            raise _as_gateway_error(e) from None

    async def get_tokens(self, chain: str, network: str, search: Optional[str] = None) -> Dict[str, Any]:
        """Gateway's ``GET /tokens``. There is no fixed token list: ``search``
        looks one token up; without it, the tokens looked up so far."""
        self._check_network(network, chain)
        if search:
            try:
                return {"tokens": [(await self._tokens.get(search)).as_gateway()]}
            except (TokenError, RouterError) as e:
                raise _as_gateway_error(e) from None
        return {"tokens": [token.as_gateway() for token in self._tokens.known()]}

    async def get_balances(
        self, chain: str, network: str, address: str, token_symbols: List[str], fail_silently: bool = False
    ) -> Dict[str, Any]:
        """Gateway's ``POST /chains/solana/balances``: each of ``token_symbols``
        (a symbol or a mint) keyed as it was asked, zero when the wallet holds
        none. With none asked for, SOL and every token the wallet holds, each
        keyed by its symbol when Jupiter knows the mint, the symbol can name a
        token in a trading pair and no other token held shares it, else by its mint. The native currency is the wallet's SOL."""
        self._check_network(network, chain)
        try:
            asked = {name: await self._tokens.get(name) for name in token_symbols if name.strip()}
            if asked:
                held = (await balances.balances(self._rpc, address, [t.address for t in asked.values()]))["balances"]
                return {
                    "balances": {
                        name: float(held[balances.SOL] if token.address == NATIVE_MINT else held.get(token.address, 0))
                        for name, token in asked.items()
                    }
                }
            held = (await balances.balances(self._rpc, address))["balances"]
            known = await self._tokens.known_among([mint for mint in held if mint != balances.SOL])
        except (TokenError, RouterError, RpcError) as e:
            raise _as_gateway_error(e) from None
        symbols = [token.symbol for token in known.values()]
        named = {
            mint: known[mint].symbol
            for mint in known
            # A symbol with a hyphen cannot be a token of a Hummingbot trading pair ("BASE-QUOTE").
            if known[mint].symbol and "-" not in known[mint].symbol
            and symbols.count(known[mint].symbol) == 1 and known[mint].symbol != balances.SOL
        }
        return {"balances": {named.get(mint, mint): float(amount) for mint, amount in held.items()}}

    async def get_transaction_status(
        self, chain: str, network: str, transaction_hash: str, fail_silently: bool = False
    ) -> Dict[str, Any]:
        """Gateway's ``POST /chains/solana/poll``."""
        self._check_network(network, chain)
        try:
            answer = await monitor.poll(self._rpc, transaction_hash)
        except RpcError as e:
            raise _as_gateway_error(e) from None
        if answer["fee"] is not None:
            answer["fee"] = float(answer["fee"])
        return answer

    # ── pools and positions ─────────────────────────────────────────────────

    def _pool_connector(self, dex: str, trading_type: str) -> str:
        """The pool connector of ``dex`` for ``trading_type`` (``orca_clmm``)."""
        name = connector_name(dex, trading_type)
        if name not in POOLS:
            raise _error(
                f"the Solana transaction module reads pools on {', '.join(sorted(POOLS))}, "
                f"not {dex}/{trading_type}",
                "INVALID_PARAMS",
            )
        return name

    async def _find_pool(self, name: str, base: Token, quote_token: Token) -> Dict[str, Any]:
        """The pool of connector ``name`` for the pair, kept for :data:`POOL_TTL_S`."""
        key = (name, base.address, quote_token.address)
        kept = self._pools.get(key)
        if kept is None or kept[1] <= time.monotonic():
            readers = POOLS[name]
            info = await pool_lookup.find(
                self._rpc, base.address, quote_token.address, name, readers.PROGRAM, readers.pool_info
            )
            kept = self._pools[key] = (info, time.monotonic() + POOL_TTL_S)
        return kept[0]

    async def get_pool(
        self, trading_pair: str, chain: str, network: str, trading_type: str = "amm", connector: Optional[str] = None
    ) -> Dict[str, Any]:
        """Gateway's ``GET /pools/{tradingPair}``: the pool of ``connector``
        that trades the pair and holds the most value."""
        self._check_network(network, chain)
        if not connector:
            raise _error("a pool lookup names its connector", "INVALID_PARAMS")
        try:
            name = self._pool_connector(connector, trading_type)
            base_symbol, quote_symbol = trading_pair.split("-")
            base, quote_token = await self._tokens.get(base_symbol), await self._tokens.get(quote_symbol)
            info = await self._find_pool(name, base, quote_token)
        except Exception as e:
            raise _as_gateway_error(e) from None
        return {
            "type": trading_type,
            "network": NETWORK,
            "baseSymbol": base_symbol,
            "quoteSymbol": quote_symbol,
            "baseTokenAddress": info["baseTokenAddress"],
            "quoteTokenAddress": info["quoteTokenAddress"],
            "feePct": info["feePct"],
            "address": info["address"],
        }

    async def pool_info(
        self,
        network: str,
        pool_address: str,
        dex: str,
        trading_type: str = "clmm",
        chain: Optional[str] = None,
        fail_silently: bool = False,
    ) -> Dict[str, Any]:
        """Gateway's ``GET /trading/{clmm,amm}/pool-info``."""
        self._check_network(network, chain)
        try:
            return await POOLS[self._pool_connector(dex, trading_type)].pool_info(self._rpc, pool_address)
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def clmm_position_info(
        self,
        network: str,
        position_address: str,
        dex: str,
        trading_type: str = "clmm",
        chain: Optional[str] = None,
        fail_silently: bool = False,
    ) -> Dict[str, Any]:
        """Gateway's ``GET /trading/clmm/position-info``."""
        self._check_network(network, chain)
        try:
            return await POOLS[self._pool_connector(dex, trading_type)].position_info(self._rpc, position_address)
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def amm_position_info(
        self,
        network: str,
        wallet_address: str,
        pool_address: str,
        dex: str,
        trading_type: str = "amm",
        chain: Optional[str] = None,
        fail_silently: bool = False,
    ) -> Dict[str, Any]:
        """Gateway's ``GET /trading/amm/position-info``."""
        self._check_network(network, chain)
        try:
            return await POOLS[self._pool_connector(dex, trading_type)].position_info(
                self._rpc, pool_address, wallet_address
            )
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def clmm_positions_owned(
        self,
        network: str,
        wallet_address: str,
        dex: str,
        trading_type: str = "clmm",
        chain: Optional[str] = None,
        fail_silently: bool = False,
    ) -> List[Dict[str, Any]]:
        """Gateway's ``GET /trading/clmm/positions-owned``."""
        self._check_network(network, chain)
        try:
            return await POOLS[self._pool_connector(dex, trading_type)].positions_owned(self._rpc, wallet_address)
        except Exception as e:
            raise _as_gateway_error(e) from None

    # ── swaps ───────────────────────────────────────────────────────────────

    def _slippage(self, dex: str, slippage_pct: Optional[Any]) -> Decimal:
        """The slippage asked for, else the configured default."""
        return self._settings.slippage_pct if slippage_pct is None else Decimal(str(slippage_pct))

    def _swap_providers(self, swap_provider: Optional[str]) -> Tuple[str, ...]:
        """The connectors a swap is quoted on: the one it names
        (``jupiter``, ``orca_clmm``), else the configured routers."""
        if swap_provider is None:
            return self._settings.swap_providers
        if swap_provider not in self.CONNECTORS:
            raise _error(
                f"the Solana transaction module builds swaps on {', '.join(sorted(self.CONNECTORS))}, "
                f"not {swap_provider}",
                "INVALID_PARAMS",
            )
        return (swap_provider,)

    async def _quote_on(
        self,
        swap_provider: str,
        base_asset: str,
        quote_asset: str,
        amount: Decimal,
        side: TradeType,
        slippage_pct: Optional[Decimal],
        wallet: str,
    ) -> _Kept:
        """The swap as ``swap_provider`` quotes it for ``wallet``."""
        dex = swap_provider if swap_provider in ROUTERS else swap_provider.rpartition("_")[0]
        base = await self._tokens.get(base_asset)
        quote_token = await self._tokens.get(quote_asset)
        fields: Dict[str, Any] = dict(
            chainNetwork=CHAIN_NETWORK,
            walletAddress=wallet,
            fee_payer=wallet,
            baseToken=base.address,
            quoteToken=quote_token.address,
            amount=amount,
            side=side.name,
            slippagePct=self._slippage(dex, slippage_pct),
            connector=dex,
        )
        if swap_provider in ROUTERS:
            intent: Swap = ExecuteRouterSwap(**fields)
        else:
            pool = await self._find_pool(swap_provider, base, quote_token)
            swap = ExecuteClmmSwap if swap_provider.endswith("_clmm") else ExecuteAmmSwap
            intent = swap(**fields, poolAddress=pool["address"])
        quote = await REGISTRY.adapter(intent.adapter).quote(intent, self._ctx)
        return _Kept(intent, quote, base, quote_token)

    async def _best_quote(
        self,
        swap_provider: Optional[str],
        base_asset: str,
        quote_asset: str,
        amount: Decimal,
        side: TradeType,
        slippage_pct: Optional[Decimal],
        wallet: str,
    ) -> _Kept:
        """The swap as the connector it names quotes it, else the best quote
        of the configured routers: all are asked at once, and the best of
        those that answer within :data:`ROUTER_QUOTE_WINDOW_S` is taken (the
        first to answer, when none has by then)."""
        providers = self._swap_providers(swap_provider)
        if len(providers) == 1:
            return await self._quote_on(providers[0], base_asset, quote_asset, amount, side, slippage_pct, wallet)
        asked = {
            asyncio.ensure_future(
                self._quote_on(provider, base_asset, quote_asset, amount, side, slippage_pct, wallet)
            ): provider
            for provider in providers
        }

        def answered() -> List[asyncio.Future]:
            return [task for task in asked if task.done() and not task.cancelled() and task.exception() is None]

        try:
            pending = (await asyncio.wait(asked, timeout=ROUTER_QUOTE_WINDOW_S))[1]
            while pending and not answered():
                pending = (await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED))[1]
        finally:
            for task in asked:
                task.cancel()
        refusals = {
            provider: _as_gateway_error(task.exception())
            for task, provider in asked.items()
            if task.done() and not task.cancelled() and task.exception() is not None
        }
        quotes = answered()
        if not quotes:
            codes = {refusal.code for refusal in refusals.values()}
            raise _error(
                "no router quoted the swap: " + "; ".join(f"{p}: {refusal}" for p, refusal in refusals.items()),
                codes.pop() if len(codes) == 1 else None,
            )
        for provider, refusal in refusals.items():
            logger.warning(f"{provider} did not quote {side.name} {amount} {base_asset}-{quote_asset}: {refusal}")
        return max((task.result() for task in quotes), key=lambda kept: kept.rate)

    @staticmethod
    def _quote_response(kept: _Kept, quote_id: str) -> Dict[str, Any]:
        """Gateway's ``GET /trading/{router,clmm,amm}/quote-swap`` response. A
        SELL spends ``amount`` of the base (exact in); a BUY receives
        ``amount`` of it (exact out), or about ``amount`` of it from a router
        that quotes exact in only (``approximation``). ``price`` is quote
        token per base token either way."""
        intent, quote = kept.intent, kept.quote
        sell = intent.side == "SELL"
        approximate = bool(quote.details.get("approximate"))
        token_in, token_out = (kept.base, kept.quote_token) if sell else (kept.quote_token, kept.base)
        amount_in = Decimal(quote.in_amount).scaleb(-token_in.decimals)
        amount_out = Decimal(quote.out_amount).scaleb(-token_out.decimals)
        min_out = Decimal(quote.min_out).scaleb(-token_out.decimals)
        max_in = Decimal(quote.details.get("max_in", quote.in_amount)).scaleb(-token_in.decimals)
        answer: Dict[str, Any] = {
            "quoteId": quote_id,
            "swapProvider": intent.adapter,
            "tokenIn": intent.tokenIn,
            "tokenOut": intent.tokenOut,
            "amountIn": float(amount_in),
            "amountOut": float(amount_out),
            "price": float(amount_out / amount_in if sell else amount_in / amount_out),
            "slippagePct": float(intent.slippagePct),
            "minAmountOut": float(min_out),
            "maxAmountIn": float(max_in),
            "swapMode": "ExactIn" if sell or approximate else "ExactOut",
            "approximation": approximate,
        }
        if getattr(intent, "poolAddress", None) is not None:
            answer["poolAddress"] = intent.poolAddress
        if quote.details.get("price_impact_pct") is not None:
            answer["priceImpactPct"] = quote.details["price_impact_pct"]
        return answer

    async def quote_swap(
        self,
        network: str,
        base_asset: str,
        quote_asset: str,
        amount: Decimal,
        side: TradeType,
        swap_provider: Optional[str] = None,
        slippage_pct: Optional[Decimal] = None,
        chain: Optional[str] = None,
        wallet_address: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Gateway's ``GET /trading/{router,clmm,amm}/quote-swap``: the quote
        of ``swap_provider``, else the best of the configured routers'
        (``swapProvider`` names whose). It is kept for :data:`QUOTE_TTL_S` to
        be executed by its ``quoteId``."""
        try:
            self._check_network(network, chain)
            kept = await self._best_quote(
                swap_provider, base_asset, quote_asset, amount, side, slippage_pct,
                wallet_address or self._default_wallet(),
            )
        except Exception as e:
            raise _as_gateway_error(e) from None
        now = time.monotonic()
        self._quotes = {k: v for k, v in self._quotes.items() if v.expires_at > now}
        quote_id = str(uuid.uuid4())
        self._quotes[quote_id] = replace(kept, expires_at=now + QUOTE_TTL_S)
        return self._quote_response(kept, quote_id)

    async def get_price(
        self,
        network: str,
        base_asset: str,
        quote_asset: str,
        amount: Decimal,
        side: TradeType,
        swap_provider: Optional[str] = None,
        fail_silently: bool = False,
        chain: Optional[str] = None,
        slippage_pct: Optional[Decimal] = None,
    ) -> Dict[str, Any]:
        """A swap's price, for no wallet: the quote of ``swap_provider``,
        else of the first configured router, without a ``quoteId``, since it
        cannot be executed. What a swap pays and receives does not depend on
        who swaps, so the quote is built for a fresh address that nobody
        holds. With ``fail_silently``, a refusal is answered as
        ``{price: None, error}``."""
        try:
            self._check_network(network, chain)
            kept = await self._quote_on(
                self._swap_providers(swap_provider)[0], base_asset, quote_asset, amount, side, slippage_pct,
                str(Keypair().pubkey()),
            )
        except Exception as e:
            error = _as_gateway_error(e)
            if not fail_silently:
                raise error from None
            return {"price": None, "error": str(error)}
        answer = self._quote_response(kept, "")
        del answer["quoteId"]
        return answer

    async def execute_swap(
        self,
        network: str,
        base_asset: str,
        quote_asset: str,
        side: TradeType,
        amount: Decimal,
        swap_provider: Optional[str] = None,
        slippage_pct: Optional[Decimal] = None,
        wallet_address: Optional[str] = None,
        chain: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Gateway's ``POST /trading/{router,clmm,amm}/execute-swap``: quoted
        on ``swap_provider``, else on the configured routers for the best of
        them, then built, simulated, signed, sent and followed until it is
        confirmed. ``swapProvider`` names the connector it was made on."""
        try:
            self._check_network(network, chain)
            kept = await self._best_quote(
                swap_provider, base_asset, quote_asset, amount, side, slippage_pct,
                wallet_address or self._default_wallet(),
            )
            return await self._execute_swap(kept.intent, kept.quote)
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def execute_quote(
        self, network: str, quote_id: str, wallet_address: str, chain: Optional[str] = None
    ) -> Dict[str, Any]:
        """Gateway's ``POST /trading/router/execute-quote``: a kept quote
        built exactly as it was quoted, on the connector that quoted it, for
        the wallet it was quoted for."""
        self._check_network(network, chain)
        kept = self._quotes.pop(quote_id, None)
        if kept is None or kept.expires_at <= time.monotonic():
            raise _error(f"quote {quote_id} is unknown or older than {QUOTE_TTL_S:g}s: quote again", "INVALID_PARAMS")
        if wallet_address != kept.intent.walletAddress:
            raise _error(
                f"quote {quote_id} was made for {kept.intent.walletAddress}, not {wallet_address}", "INVALID_PARAMS"
            )
        try:
            return await self._execute_swap(kept.intent, kept.quote)
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def _execute_swap(self, intent: Swap, quote: Quote) -> Dict[str, Any]:
        answer, landed = await self._execute(intent, quote)
        answer = {**answer, "swapProvider": intent.adapter}
        if landed is None:
            return answer
        mints = await accounts.mints(self._rpc, [intent.tokenIn, intent.tokenOut])
        spent = Decimal(-landed.traded(intent.tokenIn)).scaleb(-mints[intent.tokenIn].decimals)
        received = Decimal(landed.traded(intent.tokenOut)).scaleb(-mints[intent.tokenOut].decimals)
        sell = intent.side == "SELL"
        data = {
            "tokenIn": intent.tokenIn,
            "tokenOut": intent.tokenOut,
            "amountIn": float(spent),
            "amountOut": float(received),
            "fee": landed.fee,
            "baseTokenBalanceChange": float(-spent if sell else received),
            "quoteTokenBalanceChange": float(received if sell else -spent),
        }
        if getattr(intent, "poolAddress", None) is not None:
            data["poolAddress"] = intent.poolAddress
        return {**answer, "data": data}

    # ── liquidity ───────────────────────────────────────────────────────────

    def _lp_intent(
        self, dex: str, trading_type: str, action: str, network: str, chain: Optional[str], wallet: str, **fields: Any
    ) -> Liquidity:
        """The intent of ``action`` on the pool connector of ``dex`` and ``trading_type``; a field left as
        ``None`` is left out, and so is a deposit amount of zero. An amount given as a float is read by its
        shortest repr."""
        self._check_network(network, chain)
        return lp_on(
            self._pool_connector(dex, trading_type),
            action,
            chainNetwork=CHAIN_NETWORK,
            walletAddress=wallet,
            fee_payer=wallet,
            **{
                name: value
                for name, value in fields.items()
                # A side a deposit takes none of is left out, as Gateway reads a zero amount.
                if value is not None and not (name in DEPOSIT_AMOUNTS and value == 0)
            },
        )

    async def _lp_mints(self, intent: Liquidity) -> Tuple[str, str, Optional[Dict[str, Any]]]:
        """The base and quote mints of the pool ``intent`` acts in, and its
        position as it is now when it names one."""
        readers = POOLS[intent.adapter]
        position_address = getattr(intent, "positionAddress", None)
        if position_address is not None and hasattr(readers, "positions_owned"):
            position = await readers.position_info(self._rpc, position_address)
            return position["baseTokenAddress"], position["quoteTokenAddress"], position
        pool = await readers.pool_info(self._rpc, intent.poolAddress)
        return pool["baseTokenAddress"], pool["quoteTokenAddress"], None

    async def _execute_lp(self, intent: Liquidity) -> Dict[str, Any]:
        """``intent`` quoted, built, signed, sent and followed, answered as
        Gateway's liquidity routes answer, from the landed transactions, in
        token units: what the wallet put into or took out of the pool
        (:meth:`_Landed.pooled`), and as the position's rent the rest of the
        SOL that left or reached the wallet, the network fee aside: ``fee`` is
        the network fee alone. An open's rent is everything it paid into the
        accounts it made, whether or not closing the position returns it
        (Raydium's position NFT mint and metadata stay, so its close refunds
        less than its open paid). A close's
        collected fees are the position's uncollected fees as read just before
        it, and what it removed is the rest of what the wallet received."""
        try:
            base, quote_token, position = await self._lp_mints(intent)
            quote = await REGISTRY.adapter(intent.adapter).quote(intent, self._ctx)
            answer, landed = await self._execute(intent, quote)
            if landed is None:
                return answer
            mints = await accounts.mints(self._rpc, [base, quote_token])
        except Exception as e:
            raise _as_gateway_error(e) from None

        def moved(mint: str) -> Decimal:
            return Decimal(landed.pooled(mint)).scaleb(-mints[mint].decimals)

        # The SOL that moved besides what went into or came out of the pool.
        rent = landed.lamports() - sum(landed.pooled(mint) for mint in (base, quote_token) if mint == NATIVE_MINT)

        action = intent.action
        data: Dict[str, Any] = {"fee": landed.fee}
        for key in ("poolAddress", "positionAddress"):
            if getattr(intent, key, None) is not None:
                data[key] = getattr(intent, key)
        if action in ("open", "add"):
            data["baseTokenAmountAdded"] = float(-moved(base))
            data["quoteTokenAmountAdded"] = float(-moved(quote_token))
        if action == "open":
            if "position" in landed.created:
                data["positionAddress"] = landed.created["position"]
            data["positionRent"] = float(Decimal(-rent).scaleb(-SOL_DECIMALS))
        if action in ("remove", "close", "collect"):
            fees = (0.0, 0.0)
            if action != "remove" and position is not None:
                fees = (position["baseFeeAmount"], position["quoteFeeAmount"])
            received = (float(moved(base)), float(moved(quote_token)))
            if action == "collect":
                fees = received
            if action in ("remove", "close"):
                data["baseTokenAmountRemoved"] = received[0] - fees[0]
                data["quoteTokenAmountRemoved"] = received[1] - fees[1]
            if action in ("collect", "close"):
                data["baseFeeAmountCollected"] = fees[0]
                data["quoteFeeAmountCollected"] = fees[1]
        if action == "close":
            data["positionRentRefunded"] = float(Decimal(rent).scaleb(-SOL_DECIMALS))
        return {**answer, "data": data}

    async def clmm_quote_position(
        self,
        network: str,
        pool_address: str,
        lower_price: float,
        upper_price: float,
        dex: str,
        trading_type: str = "clmm",
        base_token_amount: Optional[float] = None,
        quote_token_amount: Optional[float] = None,
        slippage_pct: Optional[float] = None,
        chain: Optional[str] = None,
        fail_silently: bool = False,
        wallet_address: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Gateway's ``GET /trading/clmm/quote-liquidity``: what a new position
        over the range takes of each side."""
        try:
            intent = self._lp_intent(
                dex, trading_type, "open", network, chain, wallet_address or self._default_wallet(),
                poolAddress=pool_address, lowerPrice=lower_price, upperPrice=upper_price,
                baseTokenAmount=base_token_amount, quoteTokenAmount=quote_token_amount,
                slippagePct=self._slippage(dex, slippage_pct),
            )
            return await POOLS[intent.adapter].quote_liquidity(self._ctx, intent)
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def amm_quote_liquidity(
        self,
        network: str,
        pool_address: str,
        base_token_amount: float,
        quote_token_amount: float,
        dex: str,
        trading_type: str = "amm",
        slippage_pct: Optional[float] = None,
        chain: Optional[str] = None,
        fail_silently: bool = False,
        wallet_address: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Gateway's ``GET /trading/amm/quote-liquidity``."""
        try:
            intent = self._lp_intent(
                dex, trading_type, "open", network, chain, wallet_address or self._default_wallet(),
                poolAddress=pool_address, baseTokenAmount=base_token_amount, quoteTokenAmount=quote_token_amount,
                slippagePct=self._slippage(dex, slippage_pct),
            )
            return await POOLS[intent.adapter].quote_liquidity(self._ctx, intent)
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def clmm_open_position(
        self,
        network: str,
        wallet_address: str,
        pool_address: str,
        lower_price: float,
        upper_price: float,
        dex: str,
        trading_type: str = "clmm",
        base_token_amount: Optional[float] = None,
        quote_token_amount: Optional[float] = None,
        slippage_pct: Optional[float] = None,
        extra_params: Optional[Dict[str, Any]] = None,
        chain: Optional[str] = None,
        fail_silently: bool = False,
    ) -> Dict[str, Any]:
        """Gateway's ``POST /trading/clmm/open``. ``extra_params`` are the
        connector's own (Meteora's ``strategyType``)."""
        try:
            intent = self._lp_intent(
                dex, trading_type, "open", network, chain, wallet_address,
                poolAddress=pool_address, lowerPrice=lower_price, upperPrice=upper_price,
                baseTokenAmount=base_token_amount, quoteTokenAmount=quote_token_amount,
                slippagePct=self._slippage(dex, slippage_pct), **(extra_params or {}),
            )
        except Exception as e:
            raise _as_gateway_error(e) from None
        return await self._execute_lp(intent)

    async def clmm_add_liquidity(
        self,
        network: str,
        wallet_address: str,
        position_address: str,
        dex: str,
        trading_type: str = "clmm",
        base_token_amount: Optional[float] = None,
        quote_token_amount: Optional[float] = None,
        slippage_pct: Optional[float] = None,
        extra_params: Optional[Dict[str, Any]] = None,
        chain: Optional[str] = None,
        fail_silently: bool = False,
    ) -> Dict[str, Any]:
        """Gateway's ``POST /trading/clmm/add``."""
        try:
            intent = self._lp_intent(
                dex, trading_type, "add", network, chain, wallet_address,
                positionAddress=position_address, baseTokenAmount=base_token_amount,
                quoteTokenAmount=quote_token_amount, slippagePct=self._slippage(dex, slippage_pct),
                **(extra_params or {}),
            )
        except Exception as e:
            raise _as_gateway_error(e) from None
        return await self._execute_lp(intent)

    async def clmm_remove_liquidity(
        self,
        network: str,
        wallet_address: str,
        position_address: str,
        percentage: float,
        dex: str,
        trading_type: str = "clmm",
        chain: Optional[str] = None,
        fail_silently: bool = False,
    ) -> Dict[str, Any]:
        """Gateway's ``POST /trading/clmm/remove``, at the default slippage."""
        try:
            intent = self._lp_intent(
                dex, trading_type, "remove", network, chain, wallet_address,
                positionAddress=position_address, percentageToRemove=percentage,
                slippagePct=self._slippage(dex, None),
            )
        except Exception as e:
            raise _as_gateway_error(e) from None
        return await self._execute_lp(intent)

    async def clmm_close_position(
        self,
        network: str,
        wallet_address: str,
        position_address: str,
        dex: str,
        trading_type: str = "clmm",
        chain: Optional[str] = None,
        fail_silently: bool = False,
        slippage_pct: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Gateway's ``POST /trading/clmm/close``."""
        try:
            intent = self._lp_intent(
                dex, trading_type, "close", network, chain, wallet_address,
                positionAddress=position_address, slippagePct=self._slippage(dex, slippage_pct),
            )
        except Exception as e:
            raise _as_gateway_error(e) from None
        return await self._execute_lp(intent)

    async def clmm_collect_fees(
        self,
        network: str,
        wallet_address: str,
        position_address: str,
        dex: str,
        trading_type: str = "clmm",
        chain: Optional[str] = None,
        fail_silently: bool = False,
    ) -> Dict[str, Any]:
        """Gateway's ``POST /trading/clmm/collect-fees``."""
        try:
            intent = self._lp_intent(
                dex, trading_type, "collect", network, chain, wallet_address, positionAddress=position_address
            )
        except Exception as e:
            raise _as_gateway_error(e) from None
        return await self._execute_lp(intent)

    async def amm_add_liquidity(
        self,
        network: str,
        wallet_address: str,
        pool_address: str,
        base_token_amount: float,
        quote_token_amount: float,
        dex: str,
        trading_type: str = "amm",
        slippage_pct: Optional[float] = None,
        position_address: Optional[str] = None,
        chain: Optional[str] = None,
        fail_silently: bool = False,
    ) -> Dict[str, Any]:
        """Gateway's ``POST /trading/amm/add``. On Meteora, whose positions
        are accounts, no ``position_address`` opens a new one."""
        try:
            intent = self._lp_intent(
                dex, trading_type, "add", network, chain, wallet_address,
                poolAddress=pool_address, baseTokenAmount=base_token_amount, quoteTokenAmount=quote_token_amount,
                positionAddress=position_address, slippagePct=self._slippage(dex, slippage_pct),
            )
        except Exception as e:
            raise _as_gateway_error(e) from None
        return await self._execute_lp(intent)

    async def amm_remove_liquidity(
        self,
        network: str,
        wallet_address: str,
        pool_address: str,
        percentage: float,
        dex: str,
        trading_type: str = "amm",
        position_address: Optional[str] = None,
        chain: Optional[str] = None,
        fail_silently: bool = False,
    ) -> Dict[str, Any]:
        """Gateway's ``POST /trading/amm/remove``, at the default slippage.
        Removing all of it closes the position: a Meteora position's account
        is closed and its rent returned."""
        try:
            everything = Decimal(str(percentage)) == 100
            intent = self._lp_intent(
                dex, trading_type, "close" if everything else "remove", network, chain, wallet_address,
                poolAddress=pool_address, positionAddress=position_address,
                percentageToRemove=None if everything else percentage,
                slippagePct=self._slippage(dex, None),
            )
        except Exception as e:
            raise _as_gateway_error(e) from None
        return await self._execute_lp(intent)

    # ── sending ─────────────────────────────────────────────────────────────

    # ── DLMM Pro positions: ranges, slots and delegates ─────────────────────

    def _pro(self, cls: type, network: str, chain: Optional[str], wallet_address: str, dex: str, **fields: Any) -> Any:
        self._check_network(network, chain)
        self._order_readers(dex)
        return cls(
            chainNetwork=CHAIN_NETWORK, walletAddress=wallet_address, fee_payer=wallet_address,
            connector=dex, **fields,
        )

    @staticmethod
    def _ranges(ranges: Sequence[Dict[str, Any]]) -> tuple:
        return tuple(
            ProRange(
                lowerTick=r["lowerTick"], upperTick=r["upperTick"],
                baseTokenAmount=Decimal(str(r.get("baseTokenAmount", 0))),
                quoteTokenAmount=Decimal(str(r.get("quoteTokenAmount", 0))),
            )
            for r in ranges
        )

    async def clmm_pro_open_position(
        self, network: str, wallet_address: str, pool_address: str, ranges: Sequence[Dict[str, Any]],
        slippage_pct: float = 1.0, dex: str = "meteora_pro", chain: Optional[str] = None,
    ) -> Dict[str, Any]:
        """A Meteora DLMM Pro position of 1 to 45 ``ranges`` (``{"lowerTick",
        "upperTick", "baseTokenAmount", "quoteTokenAmount"}``; ticks on the
        pool's spacing, amounts the most each range takes, in token units),
        opened and funded in one transaction. A shape (Spot, Curve, Bid-Ask,
        Wave) is a set of ranges with chosen amounts."""
        try:
            intent = self._pro(OpenProPosition, network, chain, wallet_address, dex, poolAddress=pool_address,
                               ranges=self._ranges(ranges), slippagePct=Decimal(str(slippage_pct)))
            return await self._execute_pro(intent, pool_address)
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def clmm_pro_add_ranges(
        self, network: str, wallet_address: str, position_address: str, ranges: Sequence[Dict[str, Any]],
        slippage_pct: float = 1.0, dex: str = "meteora_pro", chain: Optional[str] = None, owner_address: Optional[str] = None,
    ) -> Dict[str, Any]:
        """``ranges`` appended to a position and funded, in one transaction:
        the new ranges take the next slot indexes."""
        try:
            intent = self._pro(AddProRanges, network, chain, wallet_address, dex, positionAddress=position_address, ownerAddress=owner_address,
                               ranges=self._ranges(ranges), slippagePct=Decimal(str(slippage_pct)))
            return await self._execute_pro(intent)
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def clmm_pro_deposit(
        self, network: str, wallet_address: str, position_address: str, deposits: Sequence[Dict[str, Any]],
        slippage_pct: float = 1.0, dex: str = "meteora_pro", chain: Optional[str] = None, owner_address: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Deposits into existing slots: ``{"slot", "baseTokenAmount",
        "quoteTokenAmount"}`` each, the most the slot takes."""
        try:
            intent = self._pro(
                DepositProSlots, network, chain, wallet_address, dex, positionAddress=position_address, ownerAddress=owner_address,
                deposits=tuple(
                    ProSlotDeposit(
                        slot=d["slot"],
                        baseTokenAmount=Decimal(str(d.get("baseTokenAmount", 0))),
                        quoteTokenAmount=Decimal(str(d.get("quoteTokenAmount", 0))),
                    )
                    for d in deposits
                ),
                slippagePct=Decimal(str(slippage_pct)),
            )
            return await self._execute_pro(intent)
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def clmm_pro_withdraw(
        self, network: str, wallet_address: str, position_address: str, slots: Sequence[int],
        percentage: float = 100.0, dex: str = "meteora_pro", chain: Optional[str] = None, owner_address: Optional[str] = None,
    ) -> Dict[str, Any]:
        """``percentage`` of the liquidity of ``slots`` withdrawn; the slots stay."""
        try:
            intent = self._pro(WithdrawProSlots, network, chain, wallet_address, dex, positionAddress=position_address, ownerAddress=owner_address,
                               slots=tuple(slots), percentage=Decimal(str(percentage)))
            return await self._execute_pro(intent)
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def clmm_pro_remove_ranges(
        self, network: str, wallet_address: str, position_address: str, slots: Sequence[int],
        dex: str = "meteora_pro", chain: Optional[str] = None, owner_address: Optional[str] = None,
    ) -> Dict[str, Any]:
        """``slots`` emptied, the position's fees claimed, and the slots
        deleted (their rent to the owner), in one transaction. Later slots
        move down: read the position again for its new indexes."""
        try:
            intent = self._pro(RemoveProRanges, network, chain, wallet_address, dex, positionAddress=position_address, ownerAddress=owner_address,
                               slots=tuple(slots))
            return await self._execute_pro(intent)
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def clmm_pro_collect(
        self, network: str, wallet_address: str, position_address: str,
        dex: str = "meteora_pro", chain: Optional[str] = None, owner_address: Optional[str] = None,
    ) -> Dict[str, Any]:
        """The position's fees claimed (paid to the owner, whoever signs)."""
        try:
            intent = self._pro(CollectProFees, network, chain, wallet_address, dex, positionAddress=position_address,
                               ownerAddress=owner_address)
            return await self._execute_pro(intent)
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def clmm_pro_set_delegate(
        self, network: str, wallet_address: str, address: str, delegate: Optional[str],
        permissions: Sequence[str] = (), is_order: bool = False, dex: str = "meteora_pro",
        chain: Optional[str] = None,
    ) -> Dict[str, Any]:
        """``delegate`` approved on a position (or with ``is_order``, a limit
        order) with ``permissions``: for a position any of add, remove,
        claim_fee, claim_reward, update_ranges; for an order, cancel. A
        delegate signs those actions with its own key; what it withdraws or
        claims is paid to the owner, and only the owner closes. No delegate
        revokes. A delegate passes ``owner_address`` to the other ``clmm_pro_*``
        methods (found on chain when left out)."""
        try:
            intent = self._pro(SetProDelegate, network, chain, wallet_address, dex, address=address,
                               isOrder=is_order, delegate=delegate, permissions=tuple(permissions))
            quote = await REGISTRY.adapter(intent.adapter).quote(intent, self._ctx)
            answer, _ = await self._execute(intent, quote)
            return answer
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def _execute_pro(self, intent: ProPosition, pool_address: Optional[str] = None) -> Dict[str, Any]:
        """``intent`` quoted, built, signed, sent and followed. What moved is
        read at the pool's reserves, so it is right whoever signs:
        ``baseTokenDeposited`` and ``quoteTokenDeposited`` are what went into
        the position, in token units, negative for what came out (withdrawals
        and claimed fees, paid to the owner)."""
        from hummingbot.connector.gateway.solana.connectors.meteora_pro_clmm import meteora_pro_clmm_adapter as pro

        readers = POOLS[intent.adapter]
        if pool_address is None:
            position = await readers.position_info(self._rpc, intent.positionAddress)
            pool_address = position["poolAddress"]
        pool = await readers.pool_info(self._rpc, pool_address)
        base, quote_token = pool["baseTokenAddress"], pool["quoteTokenAddress"]
        quote = await REGISTRY.adapter(intent.adapter).quote(intent, self._ctx)
        answer, landed = await self._execute(intent, quote)
        if landed is None:
            return answer
        mints = await accounts.mints(self._rpc, [base, quote_token])

        def deposited(mint: str) -> float:
            return float(Decimal(landed.held_by(mint, pro.POOL_AUTHORITY)).scaleb(-mints[mint].decimals))

        data: Dict[str, Any] = {
            "fee": landed.fee,
            "poolAddress": pool_address,
            "positionAddress": landed.created.get("position") or getattr(intent, "positionAddress", None),
            "baseTokenDeposited": deposited(base),
            "quoteTokenDeposited": deposited(quote_token),
        }
        return {**answer, "data": data}

    # ── limit orders (Meteora DLMM Pro) ─────────────────────────────────────

    def _order_readers(self, dex: str) -> Any:
        readers = POOLS[self._pool_connector(dex, "clmm")]
        if not hasattr(readers, "order_info"):
            raise _error(f"{dex} has no limit orders: Meteora DLMM Pro (meteora_pro) has", "INVALID_PARAMS")
        return readers

    async def clmm_open_limit_order(
        self,
        network: str,
        wallet_address: str,
        pool_address: str,
        side: TradeType,
        levels: Sequence[Dict[str, Any]],
        dex: str = "meteora_pro",
        chain: Optional[str] = None,
    ) -> Dict[str, Any]:
        """A limit order resting inside ``pool_address``: SELL rests the base
        token above the pool's price, BUY the quote token at or below it.
        ``levels`` are ``{"amount", "price"}`` (quote per base) or ``{"amount",
        "tick"}``, 1 to 25 of them, each amount in the token the order rests.
        The answer's ``orderAddress`` (the order's NFT mint) names it after."""
        try:
            self._check_network(network, chain)
            self._order_readers(dex)
            intent = OpenLimitOrder(
                chainNetwork=CHAIN_NETWORK, walletAddress=wallet_address, fee_payer=wallet_address,
                connector=dex, poolAddress=pool_address, side=side.name,
                levels=tuple(
                    OrderLevel(
                        amount=Decimal(str(level["amount"])),
                        price=None if level.get("price") is None else Decimal(str(level["price"])),
                        tick=level.get("tick"),
                    )
                    for level in levels
                ),
            )
            return await self._execute_order(intent, pool_address)
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def clmm_cancel_limit_order(
        self,
        network: str,
        wallet_address: str,
        order_address: str,
        dex: str = "meteora_pro",
        chain: Optional[str] = None,
    ) -> Dict[str, Any]:
        """``order_address`` cancelled on every tick and closed: what is
        unfilled, what filled and the maker's fee share reach the wallet."""
        try:
            self._check_network(network, chain)
            order = await self._order_readers(dex).order_info(self._rpc, order_address)
            intent = CancelLimitOrder(
                chainNetwork=CHAIN_NETWORK, walletAddress=wallet_address, fee_payer=wallet_address,
                connector=dex, orderAddress=order_address,
            )
            return await self._execute_order(intent, order["poolAddress"])
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def clmm_limit_order_info(
        self, network: str, order_address: str, dex: str = "meteora_pro", chain: Optional[str] = None
    ) -> Dict[str, Any]:
        """One limit order: the ticks it rests on and what was placed there."""
        try:
            self._check_network(network, chain)
            return await self._order_readers(dex).order_info(self._rpc, order_address)
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def clmm_limit_orders_owned(
        self, network: str, wallet_address: str, dex: str = "meteora_pro", chain: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Every limit order ``wallet_address`` holds."""
        try:
            self._check_network(network, chain)
            return await self._order_readers(dex).orders_owned(self._rpc, wallet_address)
        except Exception as e:
            raise _as_gateway_error(e) from None

    async def _execute_order(self, intent: LimitOrder, pool_address: str) -> Dict[str, Any]:
        """``intent`` quoted, built, signed, sent and followed. The answer's
        balance changes are the wallet's, in token units: negative for what an
        open rests, positive for what a cancel pays. SOL includes the rent
        the order's accounts take and return and the network fee.
        ``baseTokenDeposited`` and ``quoteTokenDeposited`` are read at the
        pool's reserves instead: what the order rested (positive) or paid out
        (negative), with no rent or fee in them, whoever signs."""
        from hummingbot.connector.gateway.solana.connectors.meteora_pro_clmm import meteora_pro_clmm_adapter as pro

        pool = await POOLS[intent.adapter].pool_info(self._rpc, pool_address)
        base, quote_token = pool["baseTokenAddress"], pool["quoteTokenAddress"]
        quote = await REGISTRY.adapter(intent.adapter).quote(intent, self._ctx)
        answer, landed = await self._execute(intent, quote)
        if landed is None:
            return answer
        mints = await accounts.mints(self._rpc, [base, quote_token])
        data: Dict[str, Any] = {
            "fee": landed.fee,
            "poolAddress": pool_address,
            "orderAddress": landed.created.get("order") or getattr(intent, "orderAddress", None),
            "baseTokenBalanceChange": float(Decimal(landed.traded(base)).scaleb(-mints[base].decimals)),
            "quoteTokenBalanceChange": float(Decimal(landed.traded(quote_token)).scaleb(-mints[quote_token].decimals)),
            "baseTokenDeposited": float(Decimal(landed.held_by(base, pro.POOL_AUTHORITY)).scaleb(-mints[base].decimals)),
            "quoteTokenDeposited": float(
                Decimal(landed.held_by(quote_token, pro.POOL_AUTHORITY)).scaleb(-mints[quote_token].decimals)
            ),
        }
        if intent.action == "open":
            data["levels"] = [
                {"tick": tick, "price": float(price)}
                for (tick, _), price in zip(quote.details["legs"], quote.details["prices"])
            ]
        return {**answer, "data": data}

    async def _prepare_fitting(self, intent: Intent, quote: Quote) -> Any:
        """``quote`` prepared; one whose transaction is too large is quoted
        again by its adapter (a router within its next tighter route budget, a
        DLMM action in smaller transactions) when it can be."""
        adapter = REGISTRY.adapter(intent.adapter)
        while True:
            try:
                return await prepare(intent, self._ctx, quote)
            except TooLarge:
                if not hasattr(adapter, "requote"):
                    raise
                smaller = await adapter.requote(intent, self._ctx, quote)
                if smaller is None:
                    raise
                quote = smaller

    async def _execute(self, intent: Intent, quote: Quote) -> Tuple[Dict[str, Any], Optional["_Landed"]]:
        """``quote`` built, signed and sent, each transaction confirmed before
        the next is sent. Returns Gateway's ``{signature, status}`` (the last
        transaction's; ``signatures`` names every one sent) and, once all
        landed and the node serves them, what they did."""
        prepared = await self._prepare_fitting(intent, quote)
        sent: List[str] = []
        for index, step in enumerate(prepared.steps):
            last_valid = prepared.last_valid_block_height
            if index > 0:
                # Built on the first one's blockhash, which the wait for the
                # ones before it may outlive, and simulated before they landed.
                step, last_valid = await refresh(self._rpc, step)
            if self._auth is None or intent.walletAddress != self._auth.address:
                raise WalletError(
                    f"this connector does not hold the wallet {intent.walletAddress}: "
                    f"its wallet is {self._auth.address if self._auth else 'not connected'}"
                )
            tx = self._auth.sign(step.transaction, step.signers)
            signature = str(tx.signatures[0])
            try:
                await submit.submit(self._rpc, tx)
            except submit.SendUnanswered:
                # It may have gone out: it is followed on chain either way.
                pass
            status = await monitor.monitor(
                self._rpc, signature, last_valid, transaction=submit.wire(tx), until="confirmed"
            )
            if status.state == "expired":
                if not sent:
                    # Its blockhash is dead and it never landed: nothing was
                    # spent, and a fresh submission is safe. No signature is
                    # named, so the connector retries without polling one
                    # that cannot land.
                    raise _error("the transaction expired before it landed; nothing was spent", "TRANSACTION_TIMEOUT")
                raise _error(
                    f"transaction {index + 1} of {len(prepared.steps)} expired before it landed, after "
                    f"{', '.join(sent)} landed: the operation is part done"
                )
            if status.state == "failed":
                return (
                    {
                        "signature": signature,
                        "signatures": [*sent, signature],
                        "status": submit.TX_FAILED,
                        "error": status.error,
                    },
                    None,
                )
            sent.append(signature)
        answer = {"signature": sent[-1], "signatures": sent}
        polled = [await monitor.poll(self._rpc, signature) for signature in sent]
        if any(p["txStatus"] != submit.TX_CONFIRMED for p in polled):
            # Confirmed by its status, and the node does not serve it yet: the
            # connector polls the signature for its result.
            return {**answer, "status": submit.TX_PENDING}, None
        return (
            {**answer, "status": submit.TX_CONFIRMED},
            _Landed(intent.walletAddress, polled, dict(prepared.created)),
        )


class _Landed:
    """What an operation's landed transactions did to its wallet."""

    def __init__(self, owner: str, polled: Sequence[Dict[str, Any]], created: Dict[str, str]):
        self._owner = owner
        self._transactions = [p["txData"] for p in polled]
        #: The network fees paid, in SOL.
        self.fee = float(sum(Decimal(str(p["fee"])) for p in polled))
        #: The accounts the build made ({"position": ...}).
        self.created = created

    def lamports(self) -> int:
        """What the wallet's SOL moved by, the network fees it paid aside."""
        total = 0
        for landed in self._transactions:
            meta = landed["meta"]
            index = landed["transaction"]["message"]["accountKeys"].index(self._owner)
            total += int(meta["postBalances"][index]) - int(meta["preBalances"][index])
            total += int(meta["fee"]) if index == 0 else 0
        return total

    def _tokens(self, mint: str, mine: bool) -> int:
        """What the token accounts of ``mint`` moved by, in raw units: the
        wallet's own (``mine``), or everyone else's."""
        total = 0
        for landed in self._transactions:
            meta = landed["meta"]
            for sign, rows in ((1, meta.get("postTokenBalances")), (-1, meta.get("preTokenBalances"))):
                total += sign * sum(
                    int(row["uiTokenAmount"]["amount"])
                    for row in rows or []
                    if row["mint"] == mint and (row.get("owner") == self._owner) == mine
                )
        return total

    def held_by(self, mint: str, owner: str) -> int:
        """What the token accounts of ``mint`` that ``owner`` holds moved by,
        in raw units: a pool's reserves, when ``owner`` is its authority."""
        total = 0
        for landed in self._transactions:
            meta = landed["meta"]
            for sign, rows in ((1, meta.get("postTokenBalances")), (-1, meta.get("preTokenBalances"))):
                total += sign * sum(
                    int(row["uiTokenAmount"]["amount"])
                    for row in rows or []
                    if row["mint"] == mint and row.get("owner") == owner
                )
        return total

    def traded(self, mint: str) -> int:
        """What a swap moved the wallet's balance of ``mint`` by, in raw
        units. SOL moves as lamports of the wallet itself (its wSOL account is
        opened and closed within the swap), so the rent of a token account the
        swap opens counts as spent."""
        return self.lamports() if mint == NATIVE_MINT else self._tokens(mint, mine=True)

    def pooled(self, mint: str) -> int:
        """What the wallet took out of a pool (negative: put into it) of
        ``mint``, in raw units. SOL is read off the other side: what every
        other wSOL account lost, since the wallet's own wSOL account is opened
        and closed within the transaction and its lamports also pay rent."""
        return -self._tokens(mint, mine=False) if mint == NATIVE_MINT else self._tokens(mint, mine=True)
