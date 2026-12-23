import asyncio
import base64
import json
import time
from decimal import ROUND_CEILING, ROUND_DOWN, Decimal
from typing import Any, Dict, List, Optional, Set, Tuple

from bidict import bidict

from hummingbot.connector.constants import s_decimal_NaN
from hummingbot.connector.exchange.slipway import (
    slipway_constants as CONSTANTS,
    slipway_signer as signer,
    slipway_web_utils as web_utils,
)
from hummingbot.connector.exchange.slipway.slipway_api_order_book_data_source import (
    SlipwayAPIOrderBookDataSource,
    parse_time,
)
from hummingbot.connector.exchange.slipway.slipway_api_user_stream_data_source import SlipwayAPIUserStreamDataSource
from hummingbot.connector.exchange.slipway.slipway_auth import SlipwayAuth
from hummingbot.connector.exchange_py_base import ExchangePyBase
from hummingbot.connector.trading_rule import TradingRule
from hummingbot.connector.utils import combine_to_hb_trading_pair
from hummingbot.core.data_type.common import OrderType, TradeType
from hummingbot.core.data_type.in_flight_order import InFlightOrder, OrderState, OrderUpdate, TradeUpdate
from hummingbot.core.data_type.order_book_tracker_data_source import OrderBookTrackerDataSource
from hummingbot.core.data_type.trade_fee import TokenAmount, TradeFeeBase, TradeFeeSchema
from hummingbot.core.data_type.user_stream_tracker_data_source import UserStreamTrackerDataSource
from hummingbot.core.utils.estimate_fee import build_trade_fee
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory


class SlipwayExchange(ExchangePyBase):
    """Slipway: a Cosmos SDK chain whose exchange module runs one batch auction per market every block (~2 s).

    - Orders are signed here with the account's key and sent through the bot API's /v1/broadcast, which waits
      for the block. Places and cancels that arrive together (a strategy refreshing both sides) go out in one
      transaction, in order.
    - An order never fills inside _place_order: it is OPEN first and fills in the auction of the block it lands
      in (taker) or a later one (maker).
    - Fills come from the bot API's block stream (/v1/stream?owner=...), kept by exchange order id. The chain
      lists only open orders, so an order that left the book is FILLED once its fills add up.
    """

    UPDATE_ORDER_STATUS_MIN_INTERVAL = 2.0
    SHORT_POLL_INTERVAL = 2.0
    LONG_POLL_INTERVAL = 10.0
    TICK_INTERVAL_LIMIT = 10.0
    MISSING_GRACE_SECONDS = 10.0   # an order left the book: wait this long for its fills before inferring
    MISSING_GIVE_UP_SECONDS = 60.0  # ...and at most this long for the bot API's order history to catch up
    STREAM_STALE_SECONDS = 30.0

    web_utils = web_utils

    def __init__(self,
                 slipway_private_key: str,
                 slipway_access_code: str = "",
                 slipway_api_url: str = CONSTANTS.REST_URL,
                 slipway_max_network_fee: Decimal = CONSTANTS.MAX_NETWORK_FEE,
                 balance_asset_limit: Optional[Dict[str, Dict[str, Decimal]]] = None,
                 rate_limits_share_pct: Decimal = Decimal("100"),
                 trading_pairs: Optional[List[str]] = None,
                 trading_required: bool = True,
                 domain: Optional[str] = None,
                 ):
        self._domain = web_utils.base_url(domain if domain and domain.startswith("http") else slipway_api_url)
        self._trading_pairs = trading_pairs or []
        self._trading_required = trading_required
        self._signer = SlipwayAuth(private_key_hex=slipway_private_key, access_code=slipway_access_code)
        self.access_code = self._signer.access_code
        self.address = self._signer.address
        # MarketDataProvider makes public-data connectors with "" for every setting: use the default limit then
        fee_limit = CONSTANTS.MAX_NETWORK_FEE if slipway_max_network_fee in (None, "") else slipway_max_network_fee
        self._max_network_fee = Decimal(str(fee_limit))
        self._chain_info: Optional[Dict[str, Any]] = None
        self._next_sequence: Optional[int] = None
        self._outbox: List[Tuple[str, bytes, asyncio.Future, bool]] = []
        self._outbox_task: Optional[asyncio.Task] = None
        self._fills: Dict[str, List[Dict[str, Any]]] = {}       # exchange order id -> fills seen on the stream
        self._fill_keys: Dict[str, Set[str]] = {}               # exchange order id -> its fills' trade ids
        self._touched: Dict[str, float] = {}                    # exchange order id -> when this connector last saw it
        self._claimed: Set[str] = set()                         # order ids already given to a placement
        self._max_order_id = 0                                  # the highest order id seen (ids only go up)
        self._last_prune = 0.0
        self._stream_height = 0
        self._missing_since: Dict[str, Tuple[float, int]] = {}  # exchange order id -> (time, stream height)
        self._stream_gaps: Dict[str, bool] = {}                 # orders open while the stream was down
        self._open_cache: Tuple[float, List[Dict[str, Any]]] = (0.0, [])
        self._markets_by_id: Dict[str, Dict[str, Any]] = {}
        self._placed_height: Dict[str, int] = {}                # exchange order id -> block it landed in
        super().__init__(balance_asset_limit, rate_limits_share_pct)
        self._real_time_balance_update = False

    # ---- identity and settings ----

    @property
    def authenticator(self) -> SlipwayAuth:
        return self._signer

    @property
    def name(self) -> str:
        return CONSTANTS.EXCHANGE_NAME

    @property
    def rate_limits_rules(self):
        return CONSTANTS.RATE_LIMITS

    @property
    def domain(self):
        return self._domain

    @property
    def client_order_id_max_length(self):
        return CONSTANTS.MAX_ORDER_ID_LEN

    @property
    def client_order_id_prefix(self):
        return CONSTANTS.HBOT_ORDER_ID_PREFIX

    @property
    def trading_rules_request_path(self):
        return CONSTANTS.MARKETS_PATH

    @property
    def trading_pairs_request_path(self):
        return CONSTANTS.MARKETS_PATH

    @property
    def check_network_request_path(self):
        return CONSTANTS.INFO_PATH

    @property
    def trading_pairs(self):
        return self._trading_pairs

    @property
    def is_cancel_request_in_exchange_synchronous(self) -> bool:
        return True  # /v1/broadcast waits for the block, so a cancel that returns ok is done

    @property
    def is_trading_required(self) -> bool:
        return self._trading_required

    def supported_order_types(self) -> List[OrderType]:
        # No post-only: an order counts as a maker once it has waited a block. MARKET is an immediate order
        # with a worst price of last +/- 5%.
        return [OrderType.LIMIT, OrderType.MARKET]

    def _is_request_exception_related_to_time_synchronizer(self, request_exception: Exception) -> bool:
        return False

    def _is_order_not_found_during_status_update_error(self, status_update_exception: Exception) -> bool:
        return "not found" in str(status_update_exception).lower()

    def _is_order_not_found_during_cancelation_error(self, cancelation_exception: Exception) -> bool:
        m = str(cancelation_exception).lower()
        return "no order" in m or "not found" in m

    async def _update_time_synchronizer(self, pass_on_non_cancelled_error: bool = False):
        pass  # transactions carry an account sequence, not a timestamp

    def _create_web_assistants_factory(self) -> WebAssistantsFactory:
        return web_utils.build_api_factory(throttler=self._throttler, access_code=self.access_code, auth=self._auth)

    def _create_order_book_data_source(self) -> OrderBookTrackerDataSource:
        return SlipwayAPIOrderBookDataSource(trading_pairs=self._trading_pairs, connector=self)

    def _create_user_stream_data_source(self) -> UserStreamTrackerDataSource:
        return SlipwayAPIUserStreamDataSource(connector=self)

    def _is_user_stream_initialized(self):
        return not self.is_trading_required or self._user_stream_tracker.data_source.last_recv_time > 0

    # ---- markets ----

    @staticmethod
    def _pair_of(m: Dict[str, Any]) -> str:
        return combine_to_hb_trading_pair(base=m["symbol"], quote=CONSTANTS.QUOTE)

    async def _format_trading_rules(self, exchange_info: Dict[str, Any]) -> List[TradingRule]:
        rules = []
        for m in exchange_info.get("markets", []):
            if m.get("status") == "halted":
                continue
            rules.append(TradingRule(
                trading_pair=self._pair_of(m),
                min_order_size=CONSTANTS.TICK,
                min_price_increment=CONSTANTS.TICK,
                min_base_amount_increment=CONSTANTS.TICK,
                min_quote_amount_increment=CONSTANTS.TICK,
                min_notional_size=CONSTANTS.MIN_ORDER_VALUE,
                supports_limit_orders=True,
                supports_market_orders=True,
            ))
        return rules

    def _initialize_trading_pair_symbols_from_exchange_info(self, exchange_info: Dict[str, Any]):
        mapping = bidict()
        for m in exchange_info.get("markets", []):
            if m.get("status") == "halted":
                continue
            self._markets_by_id[str(m["id"])] = m
            mapping[str(m["id"])] = self._pair_of(m)
        self._set_trading_pair_symbol_map(mapping)

    async def _markets(self) -> List[Dict[str, Any]]:
        res = await self._api_get(path_url=CONSTANTS.MARKETS_PATH, limit_id=CONSTANTS.MARKETS_PATH)
        for m in res.get("markets", []):
            self._markets_by_id[str(m["id"])] = m
        return res.get("markets", [])

    async def _get_last_traded_price(self, trading_pair: str) -> float:
        prices = await self.get_last_traded_prices([trading_pair])
        if trading_pair not in prices:
            raise KeyError(trading_pair)
        return prices[trading_pair]

    async def get_last_traded_prices(self, trading_pairs: List[str]) -> Dict[str, float]:
        markets = {str(m["id"]): m for m in await self._markets()}
        out = {}
        for pair in trading_pairs:
            market = await self.exchange_symbol_associated_to_pair(trading_pair=pair)
            if market in markets:
                out[pair] = float(markets[market]["last_price"])
        return out

    async def get_all_pairs_prices(self) -> List[Dict[str, str]]:
        return [{"symbol": self._pair_of(m), "price": m["last_price"]} for m in await self._markets()]

    # ---- fees ----

    def _get_fee(self, base_currency: str, quote_currency: str, order_type: OrderType, order_side: TradeType,
                 amount: Decimal, price: Decimal = s_decimal_NaN, is_maker: Optional[bool] = None) -> TradeFeeBase:
        is_maker = bool(is_maker)
        pair = combine_to_hb_trading_pair(base=base_currency, quote=quote_currency)
        schema = self._trading_fees.get(pair)
        if schema:
            return TradeFeeBase.new_spot_fee(
                fee_schema=schema, trade_type=order_side,
                percent=schema.maker_percent_fee_decimal if is_maker else schema.taker_percent_fee_decimal,
                percent_token=CONSTANTS.QUOTE)
        return build_trade_fee(self.name, is_maker, base_currency=base_currency, quote_currency=quote_currency,
                               order_type=order_type, order_side=order_side, amount=amount, price=price)

    async def _update_trading_fees(self):
        """The account's tier from /v1/fees (by its own 14-day volume)."""
        if not self.address:
            return
        res = await self._api_get(path_url=CONSTANTS.FEES_PATH, params={"address": self.address},
                                  limit_id=CONSTANTS.FEES_PATH)
        yours = res.get("yours") or {}

        def pct(v, default):
            try:
                return Decimal(str(v).rstrip("%")) / Decimal(100)
            except Exception:
                return default
        maker = pct(yours.get("maker"), Decimal("0.00015"))
        taker = pct(yours.get("taker"), Decimal("0.0004"))
        for pair in self._trading_pairs:
            self._trading_fees[pair] = TradeFeeSchema(maker_percent_fee_decimal=maker, taker_percent_fee_decimal=taker,
                                                      percent_fee_token=CONSTANTS.QUOTE)

    # ---- balances ----

    async def _open_orders(self, max_age: float = 1.0) -> List[Dict[str, Any]]:
        at, orders = self._open_cache
        if time.time() - at <= max_age:
            return orders
        res = await self._api_get(path_url=CONSTANTS.ORDERS_PATH, params={"owner": self.address},
                                  limit_id=CONSTANTS.ORDERS_PATH)
        orders = res.get("orders") or []
        for o in orders:
            self._saw_order_id(o.get("id"))
        self._open_cache = (time.time(), orders)
        return orders

    def _symbol_of_denom(self, denom: str) -> str:
        if denom == CONSTANTS.QUOTE_DENOM:
            return CONSTANTS.QUOTE
        for m in self._markets_by_id.values():
            if m.get("base_denom") == denom:
                return m["symbol"]
        return denom

    async def _update_balances(self):
        if not self._markets_by_id:
            await self._markets()
        res = await self._api_get(path_url=CONSTANTS.BALANCES_PATH, params={"address": self.address},
                                  limit_id=CONSTANTS.BALANCES_PATH)
        free: Dict[str, Decimal] = {}
        held: Dict[str, Decimal] = {}
        for denom, amt in (res.get("balances") or {}).items():
            s = self._symbol_of_denom(denom)
            free[s] = free.get(s, Decimal(0)) + Decimal(amt) / CONSTANTS.UNIT
        # Funds behind open orders have left the wallet (the exchange module holds them): count them in the total.
        for o in await self._open_orders(max_age=0):
            m = self._markets_by_id.get(str(o["market"]))
            if not m:
                continue
            qty = Decimal(o["quantity"])
            if o["side"] == "sell":
                held[m["symbol"]] = held.get(m["symbol"], Decimal(0)) + qty / CONSTANTS.UNIT
            else:
                cost = (Decimal(o["price"]) * qty).to_integral_value(rounding=ROUND_CEILING)
                fee = (cost * CONSTANTS.MAX_TAKER_FEE).to_integral_value(rounding=ROUND_CEILING)
                held[CONSTANTS.QUOTE] = held.get(CONSTANTS.QUOTE, Decimal(0)) + (cost + fee) / CONSTANTS.UNIT
        assets = set(free) | set(held)
        for gone in set(self._account_balances) - assets:
            self._account_balances.pop(gone, None)
            self._account_available_balances.pop(gone, None)
        for a in assets:
            self._account_available_balances[a] = free.get(a, Decimal(0))
            self._account_balances[a] = free.get(a, Decimal(0)) + held.get(a, Decimal(0))

    # ---- sending transactions ----

    async def _send_msgs(self, msgs: List[bytes], free: bool = False) -> Dict[str, Any]:
        """Sign and broadcast one transaction. Only the outbox worker calls this, so sequences never collide.
        free=True (resting orders and cancels only) sends no fee coins: Slipway charges no network fee for them,
        up to a daily allowance per account. If the allowance is used up, the same messages go again with the fee."""
        if self._chain_info is None:
            self._chain_info = await self._api_get(path_url=CONSTANTS.INFO_PATH, limit_id=CONSTANTS.INFO_PATH)
        acct = await self._api_get(path_url=CONSTANTS.ACCOUNT_PATH, params={"address": self.address},
                                   limit_id=CONSTANTS.ACCOUNT_PATH)
        seq = int(acct.get("sequence") or 0)
        if self._next_sequence is not None and self._next_sequence > seq:
            seq = self._next_sequence  # the last transaction is not in a block yet
        fee_info, gas_info = self._chain_info["fee"], self._chain_info.get("gas")
        if gas_info:
            gas = int(gas_info["base"]) + int(gas_info["per_message"]) * len(msgs)
            amount = str(int((Decimal(gas) * Decimal(gas_info["price_uusdc"])).to_integral_value(rounding=ROUND_CEILING)))
        else:
            gas, amount = int(fee_info["gas_limit"]), fee_info["amount"]
        if not free:
            self._check_network_fee(fee_info.get("denom"), amount)
        raw = signer.build_tx(self._signer.private_key, msgs, chain_id=self._chain_info["chain_id"],
                              account_number=int(acct.get("account_number") or 0), sequence=seq, gas=gas,
                              fee_denom=fee_info["denom"], fee_amount=None if free else amount)
        res = await self._api_post(path_url=CONSTANTS.BROADCAST_PATH,
                                   data={"tx_bytes": base64.b64encode(raw).decode()},
                                   limit_id=CONSTANTS.BROADCAST_PATH, return_err=True)
        if isinstance(res, str):
            res = json.loads(res)
        error = str(res.get("error") or "")
        if res.get("hash") and res.get("ok") is not False:
            self._next_sequence = seq + 1
        elif "sequence" in error:
            self._next_sequence = None
        self._open_cache = (0.0, [])
        if free and res.get("ok") is False and any(w in error.lower() for w in ("fee too low", "insufficient fee")):
            return await self._send_msgs(msgs, free=False)
        return res

    def _check_network_fee(self, denom: Optional[str], amount: str):
        """The fee comes from the bot API (/v1/info), so it is checked here before the key signs it: USDC only, and
        no more than slipway_max_network_fee for one transaction."""
        if denom != CONSTANTS.FEE_DENOM:
            raise ValueError(f"refusing to sign a network fee in {denom!r}; Slipway fees are paid in "
                             f"{CONSTANTS.FEE_DENOM}")
        try:
            fee = Decimal(str(amount)) / CONSTANTS.UNIT
        except Exception:
            raise ValueError(f"refusing to sign a network fee of {amount!r}")
        if not fee.is_finite() or fee < 0 or fee > self._max_network_fee:
            raise ValueError(f"refusing to sign a network fee of {fee} {CONSTANTS.QUOTE}: more than the "
                             f"{self._max_network_fee} {CONSTANTS.QUOTE} limit (slipway_max_network_fee)")

    async def _submit(self, kind: str, msg: bytes, free: bool = True) -> Dict[str, Any]:
        """Queue a place or cancel; everything queued within OUTBOX_DELAY goes out in one transaction.
        A market order passes free=False (it pays the network fee)."""
        fut = asyncio.get_event_loop().create_future()
        self._outbox.append((kind, msg, fut, free))
        if self._outbox_task is None or self._outbox_task.done():
            self._outbox_task = asyncio.ensure_future(self._outbox_worker())
        return await fut

    async def _outbox_worker(self):
        while self._outbox:
            await asyncio.sleep(CONSTANTS.OUTBOX_DELAY)
            # A caller that stopped waiting before its message went out (a cancel_all timeout) is dropped:
            # nobody would learn the result, and an order sent that way would be untracked.
            self._outbox = [item for item in self._outbox if not item[2].done()]
            batch, self._outbox = self._outbox[:CONSTANTS.MAX_MSGS_PER_TX], self._outbox[CONSTANTS.MAX_MSGS_PER_TX:]
            if not batch:
                continue
            try:
                await self._send_batch(batch)
            except Exception as e:
                for _, _, fut, _ in batch:
                    if not fut.done():
                        fut.set_exception(e)

    async def _send_batch(self, batch):
        res = await self._send_msgs([m for _, m, _, _ in batch], free=all(f for _, _, _, f in batch))
        if res.get("ok") is False or res.get("error"):
            if len(batch) > 1:  # one bad order shouldn't sink the rest: send each on its own
                for item in batch:
                    if not item[2].done():
                        await self._send_batch([item])
                return
            if not batch[0][2].done():
                batch[0][2].set_exception(IOError(res.get("error") or res.get("log") or "transaction failed"))
            return
        ids = [str(i) for i in res.get("order_ids") or []]
        for i in ids:
            self._saw_order_id(i)
            self._claimed.add(i)
        for kind, _, fut, _ in batch:
            out = dict(res)
            if kind == "place":
                # Ids come back in message order. Take this order's id even if its caller stopped waiting, so the
                # orders after it still get theirs.
                out["order_id"] = ids.pop(0) if ids else None
            if not fut.done():  # a caller that timed out (cancel_all) must not break the others' results
                fut.set_result(out)

    # ---- orders ----

    async def _place_order(self, order_id: str, trading_pair: str, amount: Decimal, trade_type: TradeType,
                           order_type: OrderType, price: Decimal, **kwargs) -> Tuple[str, float]:
        market = int(await self.exchange_symbol_associated_to_pair(trading_pair=trading_pair))
        side = "sell" if trade_type is TradeType.SELL else "buy"
        immediate = order_type is OrderType.MARKET
        if immediate:
            last = Decimal(str(await self._get_last_traded_price(trading_pair)))
            if not last:
                raise IOError(f"no last price yet in {trading_pair}; use a limit order")
            price = last * (1 + CONSTANTS.MARKET_SLIPPAGE if side == "buy" else 1 - CONSTANTS.MARKET_SLIPPAGE)
        px = Decimal(price).quantize(CONSTANTS.TICK, rounding=ROUND_DOWN if side == "buy" else ROUND_CEILING)
        qty = Decimal(amount).quantize(CONSTANTS.TICK, rounding=ROUND_DOWN)
        if qty * px < CONSTANTS.MIN_ORDER_VALUE:
            raise ValueError(f"orders must be worth at least ${CONSTANTS.MIN_ORDER_VALUE} ({qty} x {px})")
        px_s, qty_s = format(px.normalize(), "f"), format(qty.normalize(), "f")
        if not self._stream_connected():
            await self._open_orders(max_age=0)  # learn the newest order id before sending (see _find_new_order)
        floor = self._max_order_id
        after_height = self._stream_height if self._stream_connected() else 0
        msg = signer.place_order_msg(self.address, market, side, px_s, qty_s, immediate)
        res = await self._submit("place", msg, free=not immediate)
        oid = res.get("order_id")
        if oid is None:
            oid = await self._find_new_order(market, side, px, signer.to_base_units(qty_s), floor, after_height,
                                             res.get("hash"))
        oid = str(oid)
        self._touched[oid] = time.time()
        if res.get("height"):
            self._placed_height[oid] = int(res["height"])
        return oid, time.time()

    def _saw_order_id(self, oid):
        try:
            self._max_order_id = max(self._max_order_id, int(oid))
        except (TypeError, ValueError):
            pass

    def _claim(self, oid: str) -> bool:
        """Give an order id to one placement only. No await between the check and the claim, so two placements
        looking at once can't both take it."""
        if oid in self._claimed or oid in self._order_tracker.all_fillable_orders_by_exchange_order_id:
            return False
        self._claimed.add(oid)
        self._touched[oid] = time.time()
        self._saw_order_id(oid)
        return True

    async def _find_new_order(self, market: int, side: str, px: Decimal, qty_base: str, floor: int,
                              after_height: int, tx_hash: Optional[str]) -> str:
        """The transaction went out but the bot API didn't see its block in time: find the order it made.

        The chain numbers orders in one sequence, so the new order's id is above every id seen before sending
        (floor), and its block is after the last streamed one (after_height). It may have filled since, in part or
        in full, so it is looked for on the book and in the fill history, by the amount it was placed with (from
        /v1/order), not what is left. Each id goes to one placement only, so identical orders sent together each
        get their own."""
        for _ in range(5):
            await self._sleep(CONSTANTS.BLOCK_SECONDS)
            exact, maybe = [], set()
            for o in await self._open_orders(max_age=0):
                oid = str(o["id"])
                if (int(o["market"]) == market and o["side"] == side and Decimal(o["price"]) == px
                        and int(oid) > floor):
                    if o["quantity"] == qty_base:
                        exact.append(oid)  # untouched: no fill yet
                    else:
                        maybe.add(oid)
            for f in await self._fill_history(market=market):
                if f.get("side") == side and int(f.get("height") or 0) > after_height and int(f["order"]) > floor:
                    maybe.add(str(f["order"]))
            for oid in sorted(exact, key=int):
                if self._claim(oid):
                    return oid
            for oid in sorted(maybe - set(exact), key=int):
                if oid in self._claimed:
                    continue
                if await self._placed_as(oid, market, side, px, qty_base, after_height) and self._claim(oid):
                    return oid
        raise IOError(f"order sent (tx {tx_hash}) but its id is not known yet")

    async def _placed_as(self, oid: str, market: int, side: str, px: Decimal, qty_base: str,
                         after_height: int) -> bool:
        """Was order oid placed in this market and side, at this price and amount, after after_height?"""
        rec = (await self._order_history(oid) or {}).get("order") or {}
        try:
            return (int(rec.get("market") or 0) == market and rec.get("side") == side
                    and Decimal(str(rec.get("price"))) == px and str(rec.get("amount")) == qty_base
                    and int(rec.get("placed_height") or after_height + 1) > after_height)
        except Exception:
            return False

    async def _fill_history(self, **params) -> List[Dict[str, Any]]:
        """This account's fills from the bot API's history (/v1/fills); [] if it can't be read."""
        try:
            res = await self._api_get(path_url=CONSTANTS.FILLS_PATH, params=dict(params, owner=self.address),
                                      limit_id=CONSTANTS.FILLS_PATH)
            return [f for f in res.get("fills") or [] if not f.get("owner") or f["owner"] == self.address]
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.logger().debug(f"Slipway fill history not available: {e}")
            return []

    async def _order_history(self, oid: str) -> Optional[Dict[str, Any]]:
        """What the bot API knows of one order (/v1/order): its status (open, filled, canceled or expired) and the
        amount it was placed with. None if it doesn't know the order."""
        try:
            return await self._api_get(path_url=CONSTANTS.ORDER_PATH, params={"id": oid},
                                       limit_id=CONSTANTS.ORDER_PATH)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.logger().debug(f"Slipway order {oid} not in the order history: {e}")
            return None

    async def _place_cancel(self, order_id: str, tracked_order: InFlightOrder):
        exchange_order_id = await tracked_order.get_exchange_order_id()
        await self._submit("cancel", signer.cancel_order_msg(self.address, int(exchange_order_id)))
        return True

    async def _request_order_status(self, tracked_order: InFlightOrder) -> OrderUpdate:
        oid = await tracked_order.get_exchange_order_id()
        open_orders = {str(o["id"]): o for o in await self._open_orders()}
        now = time.time()

        def update(state):
            return OrderUpdate(client_order_id=tracked_order.client_order_id, exchange_order_id=oid,
                               trading_pair=tracked_order.trading_pair, update_timestamp=now, new_state=state)
        o = open_orders.get(oid)
        if o is not None:
            self._missing_since.pop(oid, None)
            remaining = Decimal(o["quantity"]) / CONSTANTS.UNIT
            return update(OrderState.PARTIALLY_FILLED if remaining < tracked_order.amount else OrderState.OPEN)
        if self._filled_amount(tracked_order) >= tracked_order.amount:
            self._deliver_fills(tracked_order)  # fills reach the order tracker before the order completes
            return update(OrderState.FILLED)
        # Off the book but its fills don't add up yet. The stream publishes a block's fills a moment after the
        # chain state changes, so wait a little before deciding.
        since = self._missing_since.setdefault(oid, (now, self._stream_height))
        waited = now - since[0] >= self.MISSING_GRACE_SECONDS or (
            self._stream_connected() and self._stream_height >= since[1] + 2)
        if not waited:
            return update(tracked_order.current_state)
        # Fills the stream missed (it dropped, or the order filled before it was tracked) are in the bot API's
        # history, with what became of the order.
        for f in await self._fill_history(order=oid):
            if str(f.get("order")) == oid:
                self._add_fill(oid, f, height=int(f.get("height") or 0), ts=parse_time(f.get("time")))
        status = ((await self._order_history(oid) or {}).get("order") or {}).get("status")
        self._deliver_fills(tracked_order)
        filled = self._filled_amount(tracked_order)
        if filled >= tracked_order.amount:
            return update(OrderState.FILLED)
        if status in ("canceled", "expired"):
            return update(OrderState.CANCELED)
        if status == "open" and now - since[0] < self.MISSING_GIVE_UP_SECONDS:
            return update(tracked_order.current_state)  # the history hasn't read the block it left the book in
        if tracked_order.order_type is OrderType.MARKET:
            return update(OrderState.CANCELED)  # immediate: the unfilled rest came back after its block
        if status == "filled" or self._stream_gaps.get(oid) or not self._stream_connected():
            # A resting order leaves the book only by filling or by a cancel, and this connector didn't cancel it.
            rest = tracked_order.amount - filled
            self._add_fill(oid, {"order": oid, "market": 0, "side": tracked_order.trade_type.name.lower(),
                                 "quantity": str(int(rest * CONSTANTS.UNIT)), "price": str(tracked_order.price),
                                 "fee": None, "inferred": True}, height=0, ts=now)
            self._deliver_fills(tracked_order)
            return update(OrderState.FILLED)
        return update(OrderState.CANCELED)  # left the book with no fill while the stream was up: canceled elsewhere

    # ---- fills ----

    def _stream_connected(self) -> bool:
        ds = self._user_stream_tracker.data_source if self._user_stream_tracker else None
        return bool(ds and time.time() - ds.last_recv_time < self.STREAM_STALE_SECONDS)

    def _stream_gap(self):
        """The block stream dropped: fills of open orders may have been missed."""
        for o in self._order_tracker.all_fillable_orders.values():
            if o.exchange_order_id:
                self._stream_gaps[o.exchange_order_id] = True

    def _add_fill(self, oid: str, f: Dict[str, Any], height: int, ts: float) -> Optional[Dict[str, Any]]:
        if f.get("inferred"):
            key = f"{height}-{oid}-rest-{f['quantity']}"
        else:
            key = f"{height}-{oid}-{f['side']}-{f['quantity']}-{f['price']}"
        keys = self._fill_keys.setdefault(oid, set())
        self._touched[oid] = time.time()
        self._saw_order_id(oid)
        if key in keys:
            return None
        keys.add(key)
        rec = dict(f, height=height, ts=ts, trade_id=key)
        self._fills.setdefault(oid, []).append(rec)
        return rec

    def _filled_amount(self, order: InFlightOrder) -> Decimal:
        """What has filled: the fills the order tracker already has (an order restored after a restart keeps its
        earlier ones) plus fills seen here that it hasn't been given yet."""
        pending = sum((Decimal(f["quantity"]) for f in self._fills.get(order.exchange_order_id or "", [])
                       if f["trade_id"] not in order.order_fills), Decimal(0))
        return order.executed_amount_base + pending / CONSTANTS.UNIT

    def _deliver_fills(self, order: InFlightOrder):
        """Give the order tracker the fills it doesn't have yet (it ignores a trade id it has)."""
        for f in self._fills.get(order.exchange_order_id or "", []):
            if f["trade_id"] not in order.order_fills:
                self._order_tracker.process_trade_update(self._trade_update(order, f))

    def _prune(self, now: Optional[float] = None):
        """Forget orders that can't get updates any more: not tracked (the order tracker keeps finished orders a
        short while) and not seen for FILL_KEEP_SECONDS. The wait keeps fills that arrive before _place_order
        returns."""
        now = now or time.time()
        if now - self._last_prune < CONSTANTS.FILL_KEEP_SECONDS / 4:
            return
        self._last_prune = now
        live = self._order_tracker.all_fillable_orders_by_exchange_order_id
        for store in (self._fills, self._fill_keys, self._placed_height, self._missing_since, self._stream_gaps,
                      self._touched):
            for oid in list(store):
                if oid not in live and now - self._touched.get(oid, 0) > CONSTANTS.FILL_KEEP_SECONDS:
                    store.pop(oid, None)
        self._claimed = {oid for oid in self._claimed if oid in live or oid in self._touched}

    def _trade_update(self, order: InFlightOrder, f: Dict[str, Any]) -> TradeUpdate:
        qty = Decimal(f["quantity"]) / CONSTANTS.UNIT
        price = Decimal(f["price"])
        placed = self._placed_height.get(order.exchange_order_id or "")
        taker = placed is None or not f["height"] or f["height"] <= placed  # maker: it waited at least one block
        if f.get("fee") is not None:
            fee = TradeFeeBase.new_spot_fee(
                fee_schema=self.trade_fee_schema(), trade_type=order.trade_type,
                flat_fees=[TokenAmount(amount=Decimal(f["fee"]) / CONSTANTS.UNIT, token=CONSTANTS.QUOTE)])
        else:  # inferred fill: estimate the fee
            fee = self._get_fee(order.base_asset, order.quote_asset, order.order_type, order.trade_type, qty, price,
                                is_maker=not taker)
        return TradeUpdate(trade_id=f["trade_id"], client_order_id=order.client_order_id,
                           exchange_order_id=order.exchange_order_id, trading_pair=order.trading_pair,
                           fill_timestamp=f["ts"], fill_price=price, fill_base_amount=qty,
                           fill_quote_amount=price * qty, fee=fee, is_taker=taker)

    async def _all_trade_updates_for_order(self, order: InFlightOrder) -> List[TradeUpdate]:
        oid = order.exchange_order_id
        if not oid:
            return []
        return [self._trade_update(order, f) for f in self._fills.get(oid, [])]

    async def _user_stream_event_listener(self):
        async for block in self._iter_user_event_queue():
            try:
                self._on_block(block)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.logger().error("Unexpected error handling a Slipway block.", exc_info=True)

    def _on_block(self, block: Dict[str, Any]):
        height = int(block.get("height") or 0)
        ts = parse_time(block.get("time"))
        by_exchange_id = self._order_tracker.all_fillable_orders_by_exchange_order_id
        touched = {}
        for f in block.get("fills") or []:
            if f.get("owner") and self.address and f["owner"] != self.address:
                continue
            oid = str(f["order"])
            rec = self._add_fill(oid, f, height, ts)
            order = by_exchange_id.get(oid)
            if rec is None or order is None:
                continue  # an order not tracked yet keeps its fills here until _place_order returns
            self._order_tracker.process_trade_update(self._trade_update(order, rec))
            touched[oid] = order
        if touched:
            self._open_cache = (0.0, [])
        for oid, order in touched.items():
            state = OrderState.FILLED if self._filled_amount(order) >= order.amount else OrderState.PARTIALLY_FILLED
            self._order_tracker.process_order_update(OrderUpdate(
                client_order_id=order.client_order_id, exchange_order_id=oid, trading_pair=order.trading_pair,
                update_timestamp=ts, new_state=state))
        self._stream_height = max(self._stream_height, height)
        self._prune()
