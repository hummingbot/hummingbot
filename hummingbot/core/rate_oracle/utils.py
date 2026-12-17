from decimal import Decimal
from typing import Dict, Optional

from hummingbot.connector.utils import combine_to_hb_trading_pair, split_hb_trading_pair

# Separates the optional connector scope from the token symbol in a key of the
# equivalent tokens map, as in ``hyperliquid:USOL``.
EQUIVALENT_TOKEN_SCOPE_DELIMITER = ":"

# Tokens that are the same asset, in the same units, as another token. The key is a
# token symbol and the value is the asset it stands for. A key can be scoped to one
# connector (``hyperliquid:USOL``), in which case it only applies there.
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
}

# The map in use. It is replaced at startup from the ``global_token`` client config.
EQUIVALENT_TOKENS: Dict[str, str] = dict(DEFAULT_EQUIVALENT_TOKENS)


def validate_equivalent_tokens(equivalent_tokens: Dict[str, str]) -> Dict[str, str]:
    """
    Checks a map of equivalent tokens and returns it with surrounding whitespace removed.
    Raises ``ValueError`` naming the entry that is wrong.
    """
    validated: Dict[str, str] = {}
    for raw_key, raw_value in equivalent_tokens.items():
        key = str(raw_key).strip()
        value = str(raw_value).strip() if raw_value is not None else ""
        scope, delimiter, token = key.rpartition(EQUIVALENT_TOKEN_SCOPE_DELIMITER)
        if not token or (delimiter and not scope):
            raise ValueError(f"equivalent_tokens entry '{raw_key}: {raw_value}' has an invalid key: expected a token "
                             f"symbol, or <connector>{EQUIVALENT_TOKEN_SCOPE_DELIMITER}<token symbol>")
        if not value or EQUIVALENT_TOKEN_SCOPE_DELIMITER in value:
            raise ValueError(f"equivalent_tokens entry '{raw_key}: {raw_value}' has an invalid value: expected the "
                             f"symbol of the asset that {token} stands for")
        if token == value:
            raise ValueError(f"equivalent_tokens entry '{raw_key}: {raw_value}' maps {token} to itself")
        validated[key] = value
    for key, value in validated.items():
        if value in validated:
            raise ValueError(f"equivalent_tokens entry '{key}: {value}' is chained: {value} is itself mapped to "
                             f"{validated[value]}. Map {key} directly to {validated[value]}")
    return validated


def normalize_token_symbol(token_symbol: str, connector_name: Optional[str] = None) -> str:
    """
    Returns the asset a token stands for, or the token itself when nothing maps it. For
    example USD and USDT resolve to the same asset, and so do WETH and ETH.

    An entry scoped to ``connector_name`` wins over an unscoped one. Without a connector
    name only unscoped entries apply.
    """
    if connector_name is not None:
        scoped = EQUIVALENT_TOKENS.get(f"{connector_name}{EQUIVALENT_TOKEN_SCOPE_DELIMITER}{token_symbol}")
        if scoped is not None:
            return scoped
    return EQUIVALENT_TOKENS.get(token_symbol, token_symbol)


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
    :param prices: The dictionary of trading pairs and their prices
    :param pair: The trading pair
    '''
    if pair in prices:
        return prices[pair]
    base, quote = split_hb_trading_pair(trading_pair=pair)
    base = normalize_token_symbol(base)
    quote = normalize_token_symbol(quote)
    if base == quote:
        return Decimal("1")
    # Re-check the direct pair after normalizing (e.g. HYPE-USD -> HYPE-USDT) before
    # attempting reverse-pair or path-bridging lookups.
    normalized_pair = combine_to_hb_trading_pair(base=base, quote=quote)
    if normalized_pair in prices:
        return prices[normalized_pair]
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
