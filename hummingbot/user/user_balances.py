import asyncio
import logging
import time
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Dict, Iterable, List, Optional

from hummingbot.client.config.client_config_map import ClientConfigMap
from hummingbot.client.config.config_helpers import get_connector_class
from hummingbot.client.config.security import Security
from hummingbot.client.settings import AllConnectorSettings, gateway_connector_trading_pairs
from hummingbot.connector.utils import combine_to_hb_trading_pair
from hummingbot.core.rate_oracle import utils as rate_oracle_utils
from hummingbot.core.rate_oracle.rate_oracle import RateOracle
from hummingbot.core.utils.async_utils import safe_gather
from hummingbot.core.utils.market_price import get_last_price
from hummingbot.logger import HummingbotLogger


class UserBalances:
    __instance = None
    _logger: Optional[HummingbotLogger] = None
    # Quote currencies that represent the same asset across venues, so RateOracle can price them.
    COMMON_QUOTES = ("USDT", "USD", "USDC", "EUR", "BTC", "ETH")
    # Connectors whose get_last_traded_prices fetches all venue tickers in a single HTTP request.
    _BULK_TICKER_EXCHANGES = frozenset({"kraken", "okx", "okx_perpetual", "bitmart_perpetual"})
    # XRPL quotes like USDT are issuer-specific IOUs priced via AMM pools; leave XRPL to RateOracle.
    _ORACLE_ONLY_EXCHANGES = frozenset({"xrpl"})
    _MAX_CONCURRENT_PRICE_REQUESTS = 10

    @classmethod
    def logger(cls) -> HummingbotLogger:
        if cls._logger is None:
            cls._logger = logging.getLogger(__name__)
        return cls._logger

    @staticmethod
    def connect_market(exchange, client_config_map: ClientConfigMap, **api_details):
        connector = None
        conn_setting = AllConnectorSettings.get_connector_settings()[exchange]
        if api_details or conn_setting.uses_gateway_generic_connector():
            connector_class = get_connector_class(exchange)
            init_params = conn_setting.conn_init_parameters(
                trading_pairs=gateway_connector_trading_pairs(conn_setting.name),
                api_keys=api_details,
            )

            # collect trading pairs from the gateway connector settings
            gateway_connector_trading_pairs(conn_setting.name)

            # collect unique trading pairs that are for balance reporting only
            # Gateway connectors no longer store tokens in a config file
            # Tokens should be queried from the Gateway API directly

            connector = connector_class(**init_params)
        return connector

    # return error message if the _update_balances fails
    @staticmethod
    async def _update_balances(market) -> Optional[str]:
        try:
            await market._update_balances()
        except Exception as e:
            UserBalances.logger().debug(f"Failed to update balances for {market}", exc_info=True)
            return str(e)
        return None

    @staticmethod
    def instance():
        if UserBalances.__instance is None:
            UserBalances()
        return UserBalances.__instance

    @staticmethod
    @lru_cache(maxsize=10)
    def is_gateway_market(exchange_name: str) -> bool:
        return (
            exchange_name in sorted(
                AllConnectorSettings.get_gateway_amm_connector_names()
            )
        )

    def __init__(self):
        if UserBalances.__instance is not None:
            raise Exception("This class is a singleton!")
        else:
            UserBalances.__instance = self
        self._markets = {}

    async def add_exchange(self, exchange, client_config_map: ClientConfigMap, **api_details) -> Optional[str]:
        self._markets.pop(exchange, None)
        is_gateway_market = self.is_gateway_market(exchange)
        if not is_gateway_market:
            try:
                market = UserBalances.connect_market(exchange, client_config_map, **api_details)
            except Exception as e:
                # Connector construction can fail credential validation (e.g. Hyperliquid rejects a
                # private key that does not derive to the supplied wallet address). Surface it as a
                # normal connection error message instead of an unhandled exception that leaves the
                # client prompt unusable.
                self.logger().debug(f"Failed to create connector for {exchange}", exc_info=True)
                return str(e)
            if not market:
                return "API keys have not been added."
            err_msg = await UserBalances._update_balances(market)
            if err_msg is None:
                self._markets[exchange] = market
            return err_msg

    def account_group_id(self, exchange: str) -> Optional[str]:
        """
        Returns the shared-account id of a connector, or None if its balance stands on its own.

        :param exchange: the connector name
        :return: the account group id, or None
        """
        market = self._markets.get(exchange)
        if market is None:
            return None
        try:
            return getattr(market, "account_group_id", None)
        except Exception:
            # One connector failing to name its account must not break the balance report for
            # every connector; its balance is then counted on its own.
            self.logger().warning(f"Could not read the account group of {exchange}.", exc_info=True)
            return None

    def duplicate_account_sources(self, exchanges: Iterable[str]) -> Dict[str, str]:
        """
        Finds connectors that read an account another connector has already reported.

        A unified-account venue exposes one wallet through several connectors, each of which
        reports it in full, so summing across them counts the same funds repeatedly. This maps
        every such connector to the first one holding the same account; connectors absent from
        the result own their balance and should be counted.

        :param exchanges: connector names, in the order they will be displayed
        :return: {duplicate connector name: name of the connector it duplicates}
        """
        primary_by_group: Dict[str, str] = {}
        duplicates: Dict[str, str] = {}

        for exchange in exchanges:
            group_id = self.account_group_id(exchange)
            if group_id is None:
                continue
            if group_id in primary_by_group:
                duplicates[exchange] = primary_by_group[group_id]
            else:
                primary_by_group[group_id] = exchange

        return duplicates

    def all_balances(self, exchange) -> Dict[str, Decimal]:
        if exchange not in self._markets:
            return {}
        return self._markets[exchange].get_all_balances()

    async def update_exchange_balance(self, exchange_name: str, client_config_map: ClientConfigMap) -> Optional[str]:
        is_gateway_market = self.is_gateway_market(exchange_name)
        if is_gateway_market and exchange_name in self._markets:
            # we want to refresh gateway connectors always, since the applicable tokens change over time.
            # doing this will reinitialize and fetch balances for active trading pair
            del self._markets[exchange_name]
        if exchange_name in self._markets:
            return await self._update_balances(self._markets[exchange_name])
        else:
            await Security.wait_til_decryption_done()
            api_keys = Security.api_keys(exchange_name) if not is_gateway_market else {}
            return await self.add_exchange(exchange_name, client_config_map, **api_keys)

    # returns error message for each exchange
    async def update_exchanges(
        self,
        client_config_map: ClientConfigMap,
        reconnect: bool = False,
        exchanges: Optional[List[str]] = None
    ) -> Dict[str, Optional[str]]:
        exchanges = exchanges or []
        tasks = []
        # Update user balances
        if len(exchanges) == 0:
            exchanges = [cs.name for cs in AllConnectorSettings.get_connector_settings().values()]
        exchanges: List[str] = [
            cs.name
            for cs in AllConnectorSettings.get_connector_settings().values()
            if not cs.use_ethereum_wallet
            and cs.name in exchanges
            and not cs.name.endswith("paper_trade")
        ]

        if reconnect:
            self._markets.clear()
        for exchange in exchanges:
            tasks.append(self.update_exchange_balance(exchange, client_config_map))
        results = await safe_gather(*tasks)
        return {ex: err_msg for ex, err_msg in zip(exchanges, results)}

    # returns only for non-gateway connectors since balance command no longer reports gateway connector balances
    async def all_balances_all_exchanges(self, client_config_map: ClientConfigMap) -> Dict[str, Dict[str, Decimal]]:
        await self.update_exchanges(client_config_map)
        return {k: v.get_all_balances() for k, v in sorted(self._markets.items(), key=lambda x: x[0]) if not self.is_gateway_market(k)}

    # returns only for non-gateway connectors since balance command no longer reports gateway connector balances
    def all_available_balances_all_exchanges(self) -> Dict[str, Dict[str, Decimal]]:
        return {k: v.available_balances for k, v in sorted(self._markets.items(), key=lambda x: x[0]) if not self.is_gateway_market(k)}

    async def balances(self, exchange, client_config_map: ClientConfigMap, *symbols) -> Dict[str, Decimal]:
        if await self.update_exchange_balance(exchange, client_config_map) is None:
            results = {}
            for token, bal in self.all_balances(exchange).items():
                matches = [s for s in symbols if s.lower() == token.lower()]
                if matches:
                    results[matches[0]] = bal
            return results

    @staticmethod
    def validate_ethereum_wallet() -> Optional[str]:
        return "Connector deprecated."

    @staticmethod
    def _is_derivative_exchange(exchange: str) -> bool:
        AllConnectorSettings.get_connector_settings()
        return exchange in AllConnectorSettings.get_derivative_names()

    @staticmethod
    def _positive_decimal(raw_value: object) -> Optional[Decimal]:
        if raw_value is None:
            return None
        try:
            val = Decimal(str(raw_value))
        except (InvalidOperation, ValueError, TypeError):
            return None
        if not val.is_finite() or val <= Decimal("0"):
            return None
        return val

    @classmethod
    async def _oracle_rate(
        cls,
        oracle: RateOracle,
        token: str,
        oracle_prices: Optional[Dict[str, Decimal]] = None,
    ) -> Optional[Decimal]:
        if oracle_prices is not None:
            raw = rate_oracle_utils.find_rate(
                oracle_prices,
                combine_to_hb_trading_pair(base=token, quote=oracle.quote_token),
            )
            return cls._positive_decimal(raw)
        try:
            raw = await oracle.get_rate(base_token=token)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            cls.logger().debug(f"RateOracle lookup failed for {token}: {exc}")
            return None
        return cls._positive_decimal(raw)

    async def exchange_rates(
        self,
        exchange: str,
        tokens: Iterable[str],
        timeout: float,
        oracle_prices: Optional[Dict[str, Decimal]] = None,
    ) -> Dict[str, Optional[Decimal]]:
        """
        Prices non-common tokens from the exchange holding them, as a ticker can be another asset elsewhere.
        Listed tokens without a usable price, unlisted spot tokens, and failed/empty symbol maps map to None.
        Omitted tokens (oracle-priced common quotes, exotic-quote-only spot tokens, untraded derivative
        collateral, and XRPL) fall back to the rate oracle.
        """
        oracle = RateOracle.get_instance()
        market = self._markets.get(exchange)
        source = getattr(oracle, "source", None) or getattr(oracle, "_source", None)
        source_name = getattr(source, "name", None)
        rates: Dict[str, Optional[Decimal]] = {}
        if market is None or exchange == source_name or exchange in self._ORACLE_ONLY_EXCHANGES:
            return rates
        if not callable(getattr(market, "trading_pair_symbol_map", None)) or not callable(
            getattr(market, "get_last_traded_prices", None)
        ):
            return rates

        oracle_quote = (oracle.quote_token or "").upper()
        norm_oracle_quote = rate_oracle_utils.normalize_token_symbol(oracle_quote) if oracle_quote else ""
        quotes = list(dict.fromkeys(
            q.upper()
            for q in (oracle.quote_token, *self.COMMON_QUOTES, *rate_oracle_utils.USD_EQUIVALENT_TOKENS)
            if q
        ))
        quote_set = set(quotes)
        all_tokens = list(dict.fromkeys(t.upper() for t in tokens if t))
        if not all_tokens:
            return rates

        known_quote_rates: Dict[str, Decimal] = {}
        if oracle_quote:
            known_quote_rates[oracle_quote] = Decimal("1")
        checked_quotes = set(known_quote_rates)

        # Keep RateOracle lookups outside connector timeouts so a slow oracle never consumes the venue budget.
        tokens_to_price: List[str] = []
        for token in all_tokens:
            if token == oracle_quote or (
                norm_oracle_quote and rate_oracle_utils.normalize_token_symbol(token) == norm_oracle_quote
            ):
                continue
            if token in quote_set:
                q_rate = await self._oracle_rate(oracle, token, oracle_prices)
                checked_quotes.add(token)
                if q_rate is not None:
                    known_quote_rates[token] = q_rate
                    continue
            tokens_to_price.append(token)
        if not tokens_to_price:
            return rates

        await self._load_exchange_rates(
            exchange,
            market,
            oracle,
            quotes,
            tokens_to_price,
            timeout,
            known_quote_rates,
            checked_quotes,
            oracle_prices,
            rates,
        )
        return rates

    async def _load_exchange_rates(
        self,
        exchange: str,
        market,
        oracle: RateOracle,
        quotes: List[str],
        tokens: List[str],
        timeout: float,
        known_quote_rates: Dict[str, Decimal],
        checked_quotes: set,
        oracle_prices: Optional[Dict[str, Decimal]],
        rates: Dict[str, Optional[Decimal]],
    ) -> None:
        budget = max(float(timeout), 0.0)
        t0 = time.monotonic()
        symbol_map = None
        if budget > 0:
            try:
                symbol_map = await asyncio.wait_for(market.trading_pair_symbol_map(), timeout=budget)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.logger().warning(f"Could not load trading pairs for {exchange}.", exc_info=True)
        budget = max(budget - (time.monotonic() - t0), 0.0)
        if not symbol_map:
            # Fail closed when symbol_map cannot be loaded so colliding tickers do not fall back to oracle.
            for token in tokens:
                rates[token] = None
            return

        pairs: Dict[str, str] = {}
        listed_tokens = set()
        for hb_pair in symbol_map.values():
            if isinstance(hb_pair, str) and hb_pair.count("-") == 1:
                base, quote = hb_pair.split("-")
                if base and quote:
                    pairs[hb_pair.upper()] = hb_pair
                    listed_tokens.add(base.upper())
                    listed_tokens.add(quote.upper())

        is_derivative = self._is_derivative_exchange(exchange)
        raw_routes: Dict[str, List[str]] = {}
        needed_quotes: List[str] = []
        seen_quotes = set()
        for token in tokens:
            route: List[str] = []
            for q in quotes:
                if q == token:
                    continue
                for p in (f"{token}-{q}", f"{q}-{token}"):
                    if p in pairs:
                        route.append(p)
                        if q not in seen_quotes:
                            seen_quotes.add(q)
                            needed_quotes.append(q)
            if route:
                rates[token] = None
                raw_routes[token] = route
            elif not is_derivative and token not in listed_tokens:
                # Spot token has no active pair on the venue (delisted/unknown); mark unpriced instead
                # of falling back by ticker, while leaving exotic-quote-only tokens and derivative
                # multi-asset margin collateral (e.g. WBTC/wstETH/FDUSD) to RateOracle.
                rates[token] = None
        if not raw_routes:
            return

        quote_rates = dict(known_quote_rates)
        for q in needed_quotes:
            if q in checked_quotes:
                continue
            checked_quotes.add(q)
            q_rate = await self._oracle_rate(oracle, q, oracle_prices)
            if q_rate is not None:
                quote_rates[q] = q_rate

        routes: Dict[str, List[str]] = {}
        for token, route in raw_routes.items():
            filtered = [
                p for p in route
                if (p.split("-")[1] if p.split("-")[0] == token else p.split("-")[0]) in quote_rates
            ]
            if filtered:
                routes[token] = filtered
        if not routes or budget <= 0:
            return

        deadline = time.monotonic() + budget
        if exchange in self._BULK_TICKER_EXCHANGES:
            wanted = list(dict.fromkeys(pairs[p] for route in routes.values() for p in route))
            prices = await self._fetch_bulk_prices(exchange, market, wanted, deadline)
            for token, route in routes.items():
                for pair in route:
                    if pair in prices:
                        base, quote = pair.split("-")
                        rates[token] = (
                            prices[pair] * quote_rates[quote]
                            if base == token
                            else quote_rates[base] / prices[pair]
                        )
                        break
        else:
            await self._resolve_per_pair_routes(
                exchange, market, pairs, routes, quote_rates, deadline, rates
            )

    @classmethod
    async def _fetch_bulk_prices(
        cls,
        exchange: str,
        market,
        trading_pairs: List[str],
        deadline: float,
    ) -> Dict[str, Decimal]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {}
        try:
            raw_prices = await asyncio.wait_for(
                market.get_last_traded_prices(trading_pairs=trading_pairs),
                timeout=remaining,
            )
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            cls.logger().warning(f"Timed out fetching ticker prices on {exchange}.")
            return {}
        except Exception:
            cls.logger().warning(f"Failed fetching ticker prices on {exchange}.", exc_info=True)
            return {}
        return cls._clean_prices(raw_prices, trading_pairs)

    @classmethod
    async def _resolve_per_pair_routes(
        cls,
        exchange: str,
        market,
        pairs: Dict[str, str],
        routes: Dict[str, List[str]],
        quote_rates: Dict[str, Decimal],
        deadline: float,
        rates: Dict[str, Optional[Decimal]],
    ) -> None:
        sem = asyncio.Semaphore(cls._MAX_CONCURRENT_PRICE_REQUESTS)

        async def resolve_token(token: str, route: List[str]) -> None:
            for pair in route:
                async with sem:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return
                    try:
                        raw = await asyncio.wait_for(
                            market.get_last_traded_prices(trading_pairs=[pairs[pair]]),
                            timeout=remaining,
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        cls.logger().debug(f"Failed fetching {pair} on {exchange}: {exc}")
                        continue
                cleaned = cls._clean_prices(raw, [pairs[pair]])
                if pair in cleaned:
                    base, quote = pair.split("-")
                    rates[token] = (
                        cleaned[pair] * quote_rates[quote]
                        if base == token
                        else quote_rates[base] / cleaned[pair]
                    )
                    return

        await asyncio.gather(*(resolve_token(token, route) for token, route in routes.items()))

    @classmethod
    def _clean_prices(cls, raw_prices: object, trading_pairs: List[str]) -> Dict[str, Decimal]:
        if not isinstance(raw_prices, dict):
            return {}
        allowed = {p.upper() for p in trading_pairs}
        cleaned: Dict[str, Decimal] = {}
        for key, raw_px in raw_prices.items():
            key_upper = key.upper() if isinstance(key, str) else ""
            if key_upper not in allowed:
                continue
            pos_px = cls._positive_decimal(raw_px)
            if pos_px is not None:
                cleaned[key_upper] = pos_px
        return cleaned

    @staticmethod
    async def base_amount_ratio(exchange, trading_pair, balances) -> Optional[Decimal]:
        try:
            base, quote = trading_pair.split("-")
            base_amount = balances.get(base, 0)
            quote_amount = balances.get(quote, 0)
            price = await get_last_price(exchange, trading_pair)
            total_value = base_amount + (quote_amount / price)
            return None if total_value <= 0 else base_amount / total_value
        except Exception:
            return None
