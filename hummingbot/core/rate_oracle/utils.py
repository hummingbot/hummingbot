from decimal import Decimal
from typing import Dict, Optional

from hummingbot.connector.utils import combine_to_hb_trading_pair, split_hb_trading_pair

# Separates the optional connector scope from the token symbol in a key of the
# equivalent tokens map, as in ``hyperliquid:USOL``.
EQUIVALENT_TOKEN_SCOPE_DELIMITER = ":"

# A paper trade connector is named after the connector it simulates, plus this suffix.
PAPER_TRADE_SUFFIX = "_paper_trade"

# Tokens that are the same asset, in the same units, as another token. The key is a
# token symbol and the value is the asset it stands for. A key can be scoped to one
# connector (``hyperliquid:USOL``), in which case it only applies there and on the paper
# trade version of that connector.
#
# USD maps to USDT because exchanges quote almost exclusively against USDT, so a
# balance denominated in USD (e.g. perpetual collateral) is priced using the USDT
# markets that exchanges list.
DEFAULT_EQUIVALENT_TOKENS: Dict[str, str] = {
    "USD": "USDT",
    # Wrapped and bridged tokens
    "WETH": "ETH",
    "WBTC": "BTC",
    "WBNB": "BNB",
    "WPOL": "POL",
    "WAVAX": "AVAX",
    "WONE": "ONE",
    "WSOL": "SOL",
    "WHYPE": "HYPE",
    "BTCB": "BTC",
    "USDC.E": "USDC",
    "USDBC": "USDC",
    "USDT0": "USDT",
    "USDT.E": "USDT",
    # Hyperliquid spot: Unit-bridged tokens
    "hyperliquid:UBTC": "BTC",
    "hyperliquid:UETH": "ETH",
    "hyperliquid:USOL": "SOL",
    "hyperliquid:UAVAX": "AVAX",
    "hyperliquid:UZEC": "ZEC",
    "hyperliquid:UENA": "ENA",
    "hyperliquid:UPUMP": "PUMP",
    "hyperliquid:UFART": "FARTCOIN",
    "hyperliquid:UXPL": "XPL",
    "hyperliquid:UMON": "MON",
    "hyperliquid:UVIRT": "VIRTUAL",
    "hyperliquid:UBONK": "BONK",
    "hyperliquid:UUUSPX": "SPX",
    # Tickers that stand for a different asset than on other venues
    "gate_io:HDX": "HDXSTOCK",  # Home Depot xStock, HDX is Hydration elsewhere
    "kraken:LUNA": "LUNC",  # Terra Classic
}

# The map in use. It is replaced at startup from the ``global_token`` client config.
EQUIVALENT_TOKENS: Dict[str, str] = dict(DEFAULT_EQUIVALENT_TOKENS)


def validate_equivalent_tokens(equivalent_tokens: Dict[str, str]) -> Dict[str, str]:
    """
    Checks a map of equivalent tokens and returns it with surrounding whitespace removed
    and the token symbols upper-cased, which is how connectors report them. The connector
    name of a scoped key keeps its case. Raises ``ValueError`` naming the entry that is wrong.
    """
    validated: Dict[str, str] = {}
    for raw_key, raw_value in equivalent_tokens.items():
        value = str(raw_value).strip().upper() if raw_value is not None else ""
        scope, delimiter, token = str(raw_key).strip().rpartition(EQUIVALENT_TOKEN_SCOPE_DELIMITER)
        token = token.upper()
        key = f"{scope}{delimiter}{token}"
        if not token or (delimiter and not scope):
            raise ValueError(f"equivalent_tokens entry '{raw_key}: {raw_value}' has an invalid key: expected a token "
                             f"symbol, or <connector>{EQUIVALENT_TOKEN_SCOPE_DELIMITER}<token symbol>")
        if scope.endswith(PAPER_TRADE_SUFFIX):
            live_key = f"{scope.removesuffix(PAPER_TRADE_SUFFIX)}{delimiter}{token}"
            raise ValueError(f"equivalent_tokens entry '{raw_key}: {raw_value}' names a paper trade connector. "
                             f"Use '{live_key}', which also applies to paper trading")
        if not value or EQUIVALENT_TOKEN_SCOPE_DELIMITER in value:
            raise ValueError(f"equivalent_tokens entry '{raw_key}: {raw_value}' has an invalid value: expected the "
                             f"symbol of the asset that {token} stands for")
        if token == value:
            raise ValueError(f"equivalent_tokens entry '{raw_key}: {raw_value}' maps {token} to itself")
        if key in validated:
            raise ValueError(f"equivalent_tokens entry '{raw_key}: {raw_value}' repeats the entry "
                             f"'{key}: {validated[key]}' in a different case")
        validated[key] = value
    scopes = {key.rpartition(EQUIVALENT_TOKEN_SCOPE_DELIMITER)[0] for key in validated} - {""}
    for key, value in validated.items():
        scope, _, token = key.rpartition(EQUIVALENT_TOKEN_SCOPE_DELIMITER)
        # A scoped entry applies on its connector. An unscoped one applies everywhere,
        # except on a connector that has its own entry for the same token.
        applies_on = [scope] if scope else [None] + sorted(
            other for other in scopes if f"{other}{EQUIVALENT_TOKEN_SCOPE_DELIMITER}{token}" not in validated)
        for connector_name in applies_on:
            chained_key = value
            if connector_name is not None:
                scoped_key = f"{connector_name}{EQUIVALENT_TOKEN_SCOPE_DELIMITER}{value}"
                chained_key = scoped_key if scoped_key in validated else value
            if chained_key in validated:
                raise ValueError(
                    f"equivalent_tokens entry '{key}: {value}' is chained: {value} is itself mapped to "
                    f"{validated[chained_key]} by the entry '{chained_key}: {validated[chained_key]}'. "
                    f"Map {key} directly to {validated[chained_key]}")
    return validated


def normalize_token_symbol(token_symbol: str, connector_name: Optional[str] = None) -> str:
    """
    Returns the asset a token stands for, or the token itself when nothing maps it. For
    example USD and USDT resolve to the same asset, and so do WETH and ETH.

    An entry scoped to ``connector_name`` wins over an unscoped one. Without a connector
    name only unscoped entries apply. A paper trade connector uses the entries of the
    connector it simulates.
    """
    if connector_name is not None:
        scoped = _scoped_asset(token_symbol, connector_name)
        if scoped is not None:
            return scoped
    return EQUIVALENT_TOKENS.get(token_symbol, token_symbol)


def _scoped_asset(token_symbol: str, connector_name: str) -> Optional[str]:
    live_connector_name = connector_name.removesuffix(PAPER_TRADE_SUFFIX)
    return EQUIVALENT_TOKENS.get(f"{live_connector_name}{EQUIVALENT_TOKEN_SCOPE_DELIMITER}{token_symbol}")


def are_tokens_equivalent(first_token: str, second_token: str,
                          first_connector_name: Optional[str] = None,
                          second_connector_name: Optional[str] = None) -> bool:
    """Whether two tokens, each optionally on a given connector, stand for the same asset."""
    return (normalize_token_symbol(first_token, first_connector_name)
            == normalize_token_symbol(second_token, second_connector_name))


def find_rate(prices: Dict[str, Decimal], pair: str) -> Decimal:
    '''
    Finds exchange rate for a given trading pair from a dictionary of prices
    For example, given prices of {"HBOT-USDT": Decimal("100"), "AAVE-USDT": Decimal("50"), "USDT-GBP": Decimal("0.75")}
    A rate for USDT-HBOT will be 1 / 100
    A rate for HBOT-AAVE will be 100 / 50
    A rate for AAVE-HBOT will be 50 / 100
    A rate for HBOT-GBP will be 100 * 0.75

    Each token is looked up by its own symbol first. The asset it stands for
    (e.g. HYPE-USD -> HYPE-USDT) is only tried when that finds nothing.
    :param prices: The dictionary of trading pairs and their prices
    :param pair: The trading pair
    '''
    if pair in prices:
        return prices[pair]
    base, quote = split_hb_trading_pair(trading_pair=pair)
    normalized_base = normalize_token_symbol(base)
    normalized_quote = normalize_token_symbol(quote)
    if normalized_base == normalized_quote:
        return Decimal("1")
    candidates = [(base, quote), (base, normalized_quote), (normalized_base, quote),
                  (normalized_base, normalized_quote)]
    for candidate_base, candidate_quote in dict.fromkeys(candidates):
        rate = _find_rate_between(prices, candidate_base, candidate_quote)
        if rate is not None:
            return rate
    return None


def find_held_token_rate(prices: Dict[str, Decimal], token: str, quote: str,
                         connector_name: str, source_name: str) -> Optional[Decimal]:
    """
    The rate of a token held on ``connector_name``, from the prices of ``source_name``. Entries
    scoped to either venue apply, so a ticker both use for different assets has no rate.
    """
    asset = _scoped_asset(token, connector_name) or token
    if asset != (_scoped_asset(token, source_name) or token):
        if _scoped_asset(asset, source_name) is not None:
            return None
        token = asset
    return find_rate(prices, combine_to_hb_trading_pair(base=token, quote=quote))


def _find_rate_between(prices: Dict[str, Decimal], base: str, quote: str) -> Optional[Decimal]:
    """The rate from the direct pair, the reverse pair, or a path through one other token."""
    direct_pair = combine_to_hb_trading_pair(base=base, quote=quote)
    if direct_pair in prices:
        return prices[direct_pair]
    reverse_pair = combine_to_hb_trading_pair(base=quote, quote=base)
    if reverse_pair in prices and prices[reverse_pair] > Decimal("0"):
        return Decimal("1") / prices[reverse_pair]
    base_prices = {k: v for k, v in prices.items() if k.startswith(f"{base}-")}
    for base_pair, proxy_price in base_prices.items():
        link_quote = split_hb_trading_pair(base_pair)[1]
        link_pair = combine_to_hb_trading_pair(base=link_quote, quote=quote)
        if link_pair in prices:
            return proxy_price * prices[link_pair]
        common_denom_pair = combine_to_hb_trading_pair(base=quote, quote=link_quote)
        if common_denom_pair in prices and prices[common_denom_pair] > Decimal("0"):
            return proxy_price / prices[common_denom_pair]
    return None
