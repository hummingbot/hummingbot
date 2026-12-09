import asyncio
import threading
from decimal import Decimal, InvalidOperation
from time import monotonic
from typing import TYPE_CHECKING, Dict, List, Optional, Set, Tuple

import pandas as pd

from hummingbot.client.config.config_validators import validate_decimal, validate_exchange
from hummingbot.client.performance import PerformanceMetrics
from hummingbot.client.settings import AllConnectorSettings
from hummingbot.connector.utils import combine_to_hb_trading_pair, split_hb_trading_pair
from hummingbot.core.rate_oracle.rate_oracle import RateOracle
from hummingbot.core.rate_oracle.utils import find_rate, normalize_token_symbol
from hummingbot.core.utils.async_utils import safe_ensure_future
from hummingbot.user.user_balances import UserBalances

if TYPE_CHECKING:
    from hummingbot.client.hummingbot_application import HummingbotApplication  # noqa: F401

OPTIONS = [
    "limit",
    "paper"
]


class BalanceCommand:
    MAX_EXCHANGE_CANDIDATES_PER_TOKEN = 6

    def balance(self,  # type: HummingbotApplication
                option: str = None,
                args: List[str] = None
                ):
        if threading.current_thread() != threading.main_thread():
            self.ev_loop.call_soon_threadsafe(self.balance, option, args)
            return

        self.app.clear_input()
        if option is None:
            safe_ensure_future(self.show_balances())

        elif option in OPTIONS:
            if option == "limit":
                balance_asset_limit = self.client_config_map.balance_asset_limit
                if args is None or len(args) == 0:
                    safe_ensure_future(self.show_asset_limits())
                    return
                if len(args) != 3 or validate_exchange(args[0]) is not None or validate_decimal(args[2]) is not None:
                    self.notify("Error: Invalid command arguments")
                    self.notify_balance_limit_set()
                    return
                exchange = args[0]
                asset = args[1].upper()
                amount = float(args[2])
                if balance_asset_limit.get(exchange) is None:
                    balance_asset_limit[exchange] = {}
                if amount < 0 and asset in balance_asset_limit[exchange].keys():
                    balance_asset_limit[exchange].pop(asset)
                    self.notify(f"Limit for {asset} on {exchange} exchange removed.")
                elif amount >= 0:
                    balance_asset_limit[exchange][asset] = amount
                    self.notify(f"Limit for {asset} on {exchange} exchange set to {amount}")
                self.save_client_config()

            elif option == "paper":
                paper_balances = self.client_config_map.paper_trade.paper_trade_account_balance
                if args is None or len(args) == 0:
                    safe_ensure_future(self.show_paper_account_balance())
                    return
                if len(args) != 2 or validate_decimal(args[1]) is not None:
                    self.notify("Error: Invalid command arguments")
                    self.notify_balance_paper_set()
                    return
                asset = args[0].upper()
                amount = float(args[1])
                paper_balances[asset] = amount
                self.notify(f"Paper balance for {asset} token set to {amount}")
                self.save_client_config()

    async def show_balances(
        self  # type: HummingbotApplication
    ):
        global_token_symbol = self.client_config_map.global_token.global_token_symbol
        total_col_name = f"Total ({global_token_symbol})"
        sum_not_for_show_name = "sum_not_for_show"
        self.notify("Updating balances, please wait...")
        network_timeout = float(self.client_config_map.commands_timeout.other_commands_timeout)
        try:
            all_ex_bals = await asyncio.wait_for(
                UserBalances.instance().all_balances_all_exchanges(self.client_config_map), network_timeout
            )
        except asyncio.TimeoutError:
            self.notify("\nA network error prevented the balances to update. See logs for more details.")
            raise
        all_ex_avai_bals = UserBalances.instance().all_available_balances_all_exchanges()
        # A unified-account venue reports one wallet through several connectors, each in full.
        # Show every connector, but add each wallet to the total once.
        duplicate_sources = UserBalances.instance().duplicate_account_sources(all_ex_bals.keys())

        exchanges_total = 0

        for exchange, bals in all_ex_bals.items():
            self.notify(f"\n{exchange}:")
            df, allocated_total = await self.exchange_balances_extra_df(exchange, bals, all_ex_avai_bals.get(exchange, {}))
            if df.empty:
                self.notify("You have no balance on this exchange.")
            else:
                lines = [
                    "    " + line for line in df.drop(sum_not_for_show_name, axis=1).to_string(index=False).split("\n")
                ]
                self.notify("\n".join(lines))
                self.notify(f"\n  Total: {global_token_symbol} "
                            f"{PerformanceMetrics.smart_round(df[total_col_name].sum())}")
                allocated_percentage = 0
                if df[sum_not_for_show_name].sum() != Decimal("0"):
                    allocated_percentage = allocated_total / df[sum_not_for_show_name].sum()
                self.notify(f"Allocated: {allocated_percentage:.2%}")
                if exchange in duplicate_sources:
                    self.notify(f"This is the same exchange account as {duplicate_sources[exchange]}, "
                                f"so it is not added to the total again.")
                else:
                    exchanges_total += df[total_col_name].sum()

        self.notify(f"\n\nExchanges Total: {global_token_symbol} {exchanges_total:.0f}    ")

    async def exchange_balances_extra_df(self,  # type: HummingbotApplication
                                         exchange: str,
                                         ex_balances: Dict[str, Decimal],
                                         ex_avai_balances: Dict[str, Decimal]):
        conn_setting = AllConnectorSettings.get_connector_settings()[exchange]
        global_token_symbol = self.client_config_map.global_token.global_token_symbol
        total_col_name = f"Total ({global_token_symbol})"
        quote_token = RateOracle.get_instance().quote_token
        network_timeout = float(self.client_config_map.commands_timeout.other_commands_timeout)
        tokens_to_price = [
            token.upper()
            for token, bal in ex_balances.items()
            if conn_setting.uses_gateway_generic_connector() or bal != Decimal(0)
        ]
        exchange_rates, listed_tokens = await self._get_exchange_token_rates(
            exchange, tokens_to_price, quote_token, timeout=network_timeout
        )
        allocated_total = Decimal("0")
        rows = []
        for token, bal in ex_balances.items():
            avai = Decimal(ex_avai_balances.get(token.upper(), 0)) if ex_avai_balances is not None else Decimal(0)
            # show zero balances if it is a gateway connector (the user manually
            # chose to show those values with 'gateway connector-tokens')
            if conn_setting.uses_gateway_generic_connector():
                if bal == Decimal(0):
                    allocated = "0%"
                else:
                    allocated = f"{(bal - avai) / bal:.0%}"
            else:
                # the exchange is CEX. Only show balance if non-zero.
                if bal == Decimal(0):
                    continue
                allocated = f"{(bal - avai) / bal:.0%}"

            token_upper = token.upper()
            rate = exchange_rates.get(token_upper)
            if rate is None and token_upper not in listed_tokens:
                rate = await RateOracle.get_instance().get_rate(base_token=token)
            rate = Decimal("0") if rate is None else rate
            global_value = rate * bal
            allocated_total += rate * (bal - avai)
            rows.append({"Asset": token.upper(),
                         "Total": round(bal, 4),
                         total_col_name: PerformanceMetrics.smart_round(global_value),
                         "sum_not_for_show": global_value,
                         "Allocated": allocated,
                         })
        df = pd.DataFrame(data=rows, columns=["Asset", "Total", total_col_name, "sum_not_for_show", "Allocated"])
        df.sort_values(by=["Asset"], inplace=True)
        return df, allocated_total

    @staticmethod
    def _safe_positive_decimal(raw_value: object) -> Optional[Decimal]:
        if raw_value is None:
            return None
        try:
            val = Decimal(str(raw_value))
        except (InvalidOperation, ValueError, TypeError):
            return None
        if val.is_nan() or val.is_infinite() or val <= Decimal("0"):
            return None
        return val

    async def _get_exchange_token_rates(
        self,
        exchange: str,
        tokens: List[str],
        quote_token: str,
        timeout: float = 10.0,
    ) -> Tuple[Dict[str, Decimal], Set[str]]:
        """
        Resolves token conversion rates from the holding exchange's own markets first.
        Returns `(resolved_rates, listed_tokens)` so tokens listed on the holding exchange
        never fall back to an unrelated asset sharing the same ticker on another venue.
        """
        resolved: Dict[str, Decimal] = {}
        listed_tokens: Set[str] = set()
        if not tokens:
            return resolved, listed_tokens

        market = UserBalances.instance()._markets.get(exchange)
        if market is None:
            return resolved, listed_tokens
        symbol_map_fn = getattr(market, "trading_pair_symbol_map", None)
        last_prices_fn = getattr(market, "get_last_traded_prices", None)
        if not callable(symbol_map_fn) or not callable(last_prices_fn):
            return resolved, listed_tokens

        quote_upper = quote_token.upper()
        norm_quote = normalize_token_symbol(quote_upper)
        preferred_quotes = [quote_upper, norm_quote, "USDT", "USD", "USDC", "EUR", "BTC", "ETH"]
        unique_tokens = list(dict.fromkeys(t.upper() for t in tokens))

        try:
            symbol_map = await asyncio.wait_for(symbol_map_fn(), timeout=timeout)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.logger().debug(f"Could not fetch symbol map from {exchange} for balance pricing: {exc}")
            return resolved, listed_tokens

        if not symbol_map:
            return resolved, listed_tokens

        pairs_by_base: Dict[str, List[str]] = {}
        reverse_pairs_by_quote: Dict[str, List[str]] = {}
        for hb_pair in symbol_map.values():
            parts = hb_pair.split("-")
            if len(parts) != 2 or not parts[0] or not parts[1]:
                continue
            base, quote = parts[0], parts[1]
            pairs_by_base.setdefault(base.upper(), []).append(hb_pair)
            reverse_pairs_by_quote.setdefault(quote.upper(), []).append(hb_pair)

        candidates_by_token: Dict[str, List[str]] = {}
        for token in unique_tokens:
            if token == quote_upper:
                resolved[token] = Decimal("1")
                listed_tokens.add(token)
                continue
            direct_candidates = sorted(
                pairs_by_base.get(token, []),
                key=lambda p: (
                    preferred_quotes.index(split_hb_trading_pair(p)[1].upper())
                    if split_hb_trading_pair(p)[1].upper() in preferred_quotes
                    else len(preferred_quotes)
                ),
            )
            rev_candidates = [
                p for p in reverse_pairs_by_quote.get(token, [])
                if split_hb_trading_pair(p)[0].upper() in (quote_upper, norm_quote)
            ]
            ranked = list(dict.fromkeys(direct_candidates + rev_candidates))
            if ranked:
                listed_tokens.add(token)
                candidates_by_token[token] = ranked[: self.MAX_EXCHANGE_CANDIDATES_PER_TOKEN]

        if not candidates_by_token:
            return resolved, listed_tokens

        raw_prices: Dict[str, object] = {}
        deadline = monotonic() + max(0.5, float(timeout))

        async def _probe_wave(wave_pairs: List[str]) -> None:
            rem = deadline - monotonic()
            if rem <= 0.05:
                return
            batch_to = rem if len(wave_pairs) == 1 else max(0.05, rem * 0.6)
            try:
                fetched = await asyncio.wait_for(last_prices_fn(trading_pairs=wave_pairs), timeout=batch_to)
                raw_prices.update(fetched or {})
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if len(wave_pairs) == 1:
                    self.logger().debug(f"Failed to fetch price for {wave_pairs[0]} on {exchange}: {exc!r}")
                    return
                self.logger().warning(
                    f"Batch price fetch failed on {exchange} ({exc!r}); retrying pairs concurrently"
                )
                retry_rem = deadline - monotonic()
                if retry_rem <= 0.05:
                    return
                results = await asyncio.gather(
                    *(asyncio.wait_for(last_prices_fn(trading_pairs=[p]), timeout=retry_rem) for p in wave_pairs),
                    return_exceptions=True,
                )
                for pair, item in zip(wave_pairs, results):
                    if isinstance(item, asyncio.CancelledError):
                        raise item
                    if isinstance(item, Exception):
                        self.logger().debug(f"Failed to fetch price for {pair} on {exchange}: {item!r}")
                    elif item:
                        raw_prices.update(item)

        for rank_idx in range(self.MAX_EXCHANGE_CANDIDATES_PER_TOKEN):
            if monotonic() >= deadline - 0.05:
                break
            wave_pairs: List[str] = []
            for cand_list in candidates_by_token.values():
                if rank_idx >= len(cand_list):
                    continue
                if any(self._safe_positive_decimal(raw_prices.get(p)) is not None for p in cand_list[:rank_idx]):
                    continue
                cand_pair = cand_list[rank_idx]
                if cand_pair not in wave_pairs:
                    wave_pairs.append(cand_pair)
            if not wave_pairs:
                break
            await _probe_wave(wave_pairs)

        exchange_prices: Dict[str, Decimal] = {}
        valid_raw_prices: Dict[str, Decimal] = {}
        for pair, px in (raw_prices or {}).items():
            dec_px = self._safe_positive_decimal(px)
            if dec_px is None or "-" not in pair:
                continue
            valid_raw_prices[pair] = dec_px
            exchange_prices[pair] = dec_px
            p_base, p_quote = split_hb_trading_pair(pair)
            inv_pair = combine_to_hb_trading_pair(base=p_quote.upper(), quote=p_base.upper())
            exchange_prices.setdefault(inv_pair, Decimal("1") / dec_px)
            norm_base = normalize_token_symbol(p_base.upper())
            norm_q = normalize_token_symbol(p_quote.upper())
            if norm_base != norm_q:
                norm_pair = combine_to_hb_trading_pair(base=norm_base, quote=norm_q)
                exchange_prices.setdefault(norm_pair, dec_px)

        if not exchange_prices:
            return resolved, listed_tokens

        for token in unique_tokens:
            if token in resolved:
                continue
            target_pair = combine_to_hb_trading_pair(base=token, quote=quote_upper)
            if normalize_token_symbol(token) == norm_quote:
                direct = exchange_prices.get(target_pair)
                if direct is None:
                    for pair in candidates_by_token.get(token, ()):
                        dec_px = valid_raw_prices.get(pair)
                        if dec_px is None:
                            continue
                        p_b, p_q = split_hb_trading_pair(pair)
                        if p_b.upper() == token and normalize_token_symbol(p_q.upper()) == norm_quote:
                            direct = dec_px
                            break
            else:
                direct = find_rate(exchange_prices, target_pair)
            if direct is not None and direct > Decimal("0"):
                resolved[token] = direct
                continue
            for pair in candidates_by_token.get(token, ()):
                dec_px = valid_raw_prices.get(pair)
                if dec_px is None:
                    continue
                base, pair_quote = split_hb_trading_pair(pair)
                if base.upper() != token:
                    continue
                try:
                    bridge = await RateOracle.get_instance().get_rate(base_token=pair_quote)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.logger().debug(f"RateOracle bridge lookup failed for {pair_quote}: {exc}")
                    continue
                bridge_dec = self._safe_positive_decimal(bridge)
                if bridge_dec is not None:
                    resolved[token] = dec_px * bridge_dec
                    break

        return resolved, listed_tokens

    async def asset_limits_df(self,
                              asset_limit_conf: Dict[str, str]):
        rows = []
        for token, amount in asset_limit_conf.items():
            rows.append({"Asset": token, "Limit": round(Decimal(amount), 4)})

        df = pd.DataFrame(data=rows, columns=["Asset", "Limit"])
        df.sort_values(by=["Asset"], inplace=True)
        return df

    async def show_asset_limits(
        self  # type: HummingbotApplication
    ):
        exchange_limit_conf = self.client_config_map.balance_asset_limit

        if not any(list(exchange_limit_conf.values())):
            self.notify("You have not set any limits.")
            self.notify_balance_limit_set()
            return

        self.notify("Balance Limits per exchange...")

        for exchange, asset_limit_config in exchange_limit_conf.items():
            if asset_limit_config is None:
                continue

            self.notify(f"\n{exchange}")
            df = await self.asset_limits_df(asset_limit_config)
            if df.empty:
                self.notify("You have no limits on this exchange.")
            else:
                lines = ["    " + line for line in df.to_string(index=False).split("\n")]
                self.notify("\n".join(lines))
        self.notify("\n")
        return

    async def paper_acccount_balance_df(self, paper_balances: Dict[str, Decimal]):
        rows = []
        for asset, balance in paper_balances.items():
            rows.append({"Asset": asset, "Balance": round(Decimal(str(balance)), 4)})
        df = pd.DataFrame(data=rows, columns=["Asset", "Balance"])
        df.sort_values(by=["Asset"], inplace=True)
        return df

    def notify_balance_limit_set(self):
        self.notify("To set a balance limit (how much the bot can use): \n"
                    "    balance limit [EXCHANGE] [ASSET] [AMOUNT]\n"
                    "e.g. balance limit binance BTC 0.1")

    def notify_balance_paper_set(self):
        self.notify("To set a paper account balance: \n"
                    "    balance paper [ASSET] [AMOUNT]\n"
                    "e.g. balance paper BTC 0.1")

    async def show_paper_account_balance(
        self  # type: HummingbotApplication
    ):
        paper_balances = self.client_config_map.paper_trade.paper_trade_account_balance
        if not paper_balances:
            self.notify("You have not set any paper account balance.")
            self.notify_balance_paper_set()
            return
        self.notify("Paper account balances:")
        df = await self.paper_acccount_balance_df(paper_balances)
        lines = ["    " + line for line in df.to_string(index=False).split("\n")]
        self.notify("\n".join(lines))
        self.notify("\n")
        return
