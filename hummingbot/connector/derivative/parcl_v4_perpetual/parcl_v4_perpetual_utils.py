from __future__ import annotations

import re
import time
from decimal import ROUND_DOWN, ROUND_HALF_UP, ROUND_UP, Decimal
from typing import Any, Dict, Iterable, Optional, Sequence, Tuple, Union

from hummingbot.client.config.config_data_types import BaseConnectorConfigMap
from hummingbot.connector.derivative.parcl_v4_perpetual import parcl_v4_perpetual_constants as CONSTANTS
from hummingbot.connector.utils import combine_to_hb_trading_pair
from hummingbot.core.data_type.trade_fee import TradeFeeSchema

try:
    from pydantic import ConfigDict, Field, SecretStr, field_validator
except ImportError:  # pragma: no cover - fallback for lightweight test shims
    ConfigDict = None  # type: ignore[assignment]
    Field = None  # type: ignore[assignment]
    SecretStr = str  # type: ignore[assignment,misc]
    field_validator = None  # type: ignore[assignment]

CENTRALIZED = False
USE_ETHEREUM_WALLET = False
EXAMPLE_PAIR = "NYC-USDC"

# Fallback conservative fees until live /v1/fee-tiers + account feeTierVolume30d are fetched
DEFAULT_FEES = TradeFeeSchema(
    maker_percent_fee_decimal=Decimal("0.0001"),
    taker_percent_fee_decimal=Decimal("0.0005"),
)


def validate_account_id(raw_account_id: Any) -> str:
    """Validate a Parcl V4 numeric account ID (positive integer, or empty for read-only)."""
    if raw_account_id is None:
        return ""
    cleaned = str(raw_account_id).strip()
    if not cleaned:
        return ""
    try:
        parsed = int(cleaned)
    except ValueError as exc:
        raise ValueError("account_id must be a positive integer.") from exc
    if parsed <= 0:
        raise ValueError("account_id must be a positive integer.")
    return str(parsed)


def validate_agent_private_key_hex(raw_key: str) -> str:
    """Validate a 32-byte (or 64-byte expanded) Ed25519 private key in hex format."""
    cleaned = raw_key.strip()
    if cleaned.startswith(("0x", "0X")):
        cleaned = cleaned[2:]
    if len(cleaned) not in (64, 128):
        raise ValueError(
            "agent_private_key must be a 32-byte (64 hex chars) Ed25519 seed "
            "or 64-byte (128 hex chars) expanded keypair."
        )
    try:
        bytes.fromhex(cleaned)
    except ValueError as exc:
        raise ValueError("agent_private_key must contain valid hexadecimal characters.") from exc
    return cleaned


def is_exchange_information_valid(market_info: Dict[str, Any]) -> bool:
    """Return True if a /v1/markets entry represents a tradable Active market."""
    if not isinstance(market_info, dict):
        return False
    return (
        market_info.get("status") == CONSTANTS.MARKET_STATUS_ACTIVE
        and market_info.get("marketId") is not None
        and bool(market_info.get("name"))
    )


def normalize_market_symbol(raw_name: str) -> str:
    """Normalize a Parcl V4 market name (e.g. 'NYC', 'Miami Beach') into a Hummingbot base token."""
    cleaned = raw_name.strip().upper()
    cleaned = re.sub(r"[^A-Z0-9]+", "_", cleaned).strip("_")
    if not cleaned:
        raise ValueError(f"Cannot normalize empty market name: {raw_name!r}")
    return cleaned


def market_name_to_trading_pair(market_name: str, quote: str = CONSTANTS.QUOTE_ASSET) -> str:
    """Convert a Parcl V4 market name into a Hummingbot trading pair (e.g. 'NYC' -> 'NYC-USDC')."""
    base = normalize_market_symbol(market_name)
    return combine_to_hb_trading_pair(base=base, quote=quote)


def build_market_mappings(
    markets: Iterable[Dict[str, Any]],
    quote: str = CONSTANTS.QUOTE_ASSET,
) -> Tuple[Dict[int, str], Dict[str, int]]:
    """
    Build bidirectional mappings between numeric Parcl V4 `marketId` and Hummingbot
    trading pairs dynamically from `GET /v1/markets`.

    Examples:
        65537 ('NYC')   <-> 'NYC-USDC'
        65540 ('MIAMI') <-> 'MIAMI-USDC'
    """
    id_to_pair: Dict[int, str] = {}
    pair_to_id: Dict[str, int] = {}

    for market in markets:
        if not is_exchange_information_valid(market):
            continue
        market_id = int(market["marketId"])
        trading_pair = market_name_to_trading_pair(str(market["name"]), quote=quote)
        if trading_pair in pair_to_id and pair_to_id[trading_pair] != market_id:
            # Disambiguate rare duplicate display names deterministically by marketId
            base = normalize_market_symbol(str(market["name"]))
            trading_pair = combine_to_hb_trading_pair(base=f"{base}_{market_id}", quote=quote)
        id_to_pair[market_id] = trading_pair
        pair_to_id[trading_pair] = market_id

    return id_to_pair, pair_to_id


def unscale_price(raw_price: Union[int, str, Decimal]) -> Decimal:
    """Convert a Parcl V4 1e8-scaled integer price into a Decimal USD price."""
    return Decimal(str(raw_price)) / CONSTANTS.PRICE_SCALE


def scale_price_to_int(
    price: Decimal,
    tick_size_int: Optional[int] = None,
    rounding: str = ROUND_DOWN,
) -> int:
    """
    Convert a Decimal price into a Parcl V4 1e8-scaled integer.

    When `tick_size_int` (> 0) is provided, snaps the scaled integer to an exact
    multiple of `tick_size_int` using the requested Decimal rounding mode.
    """
    scaled = (Decimal(str(price)) * CONSTANTS.PRICE_SCALE).to_integral_value(rounding=rounding)
    scaled_int = int(scaled)
    if scaled_int < 0:
        raise ValueError(f"Price must be non-negative, got {price}")
    if tick_size_int is not None and tick_size_int > 0:
        tick = Decimal(tick_size_int)
        ticks = (Decimal(scaled_int) / tick).to_integral_value(rounding=rounding)
        scaled_int = int(ticks) * tick_size_int
    return scaled_int


def unscale_size(raw_size: Union[int, str, Decimal]) -> Decimal:
    """Convert a Parcl V4 1e6-scaled integer size into a Decimal contract size."""
    return Decimal(str(raw_size)) / CONSTANTS.SIZE_SCALE


def scale_size_to_int(size: Decimal, rounding: str = ROUND_DOWN) -> int:
    """Convert a Decimal contract size into a Parcl V4 1e6-scaled integer."""
    scaled = (Decimal(str(size)) * CONSTANTS.SIZE_SCALE).to_integral_value(rounding=rounding)
    scaled_int = int(scaled)
    if scaled_int < 0:
        raise ValueError(f"Size must be non-negative, got {size}")
    return scaled_int


def unscale_usdc(raw_usdc: Union[int, str, Decimal]) -> Decimal:
    """Convert a Parcl V4 1e6-scaled USDC base-unit integer into Decimal USDC."""
    return Decimal(str(raw_usdc)) / CONSTANTS.USDC_SCALE


def unscale_funding_rate(raw_rate: Union[int, str, Decimal]) -> Decimal:
    """Convert a Parcl V4 1e9-scaled hourly funding rate integer into a Decimal rate."""
    return Decimal(str(raw_rate)) / CONSTANTS.FUNDING_RATE_SCALE


def clamp_price_to_band(
    price: Decimal,
    oracle_price: Decimal,
    price_band_bps: int,
    tick_size: Optional[Decimal] = None,
) -> Decimal:
    """
    Clamp a limit price inside the market's `[oracle * (1 - band), oracle * (1 + band)]`
    band, snapping inward to `tick_size` if supplied so the result never breaches the band.
    """
    if oracle_price <= Decimal("0") or price_band_bps <= 0:
        return price
    band_frac = Decimal(price_band_bps) / CONSTANTS.BPS_SCALE
    min_price = oracle_price * (Decimal("1") - band_frac)
    max_price = oracle_price * (Decimal("1") + band_frac)

    clamped = min(max(price, min_price), max_price)
    if tick_size is not None and tick_size > Decimal("0"):
        if clamped == min_price:
            clamped = (clamped / tick_size).to_integral_value(rounding=ROUND_UP) * tick_size
        elif clamped == max_price:
            clamped = (clamped / tick_size).to_integral_value(rounding=ROUND_DOWN) * tick_size
        else:
            clamped = (clamped / tick_size).to_integral_value(rounding=ROUND_HALF_UP) * tick_size
            if clamped < min_price:
                clamped = (min_price / tick_size).to_integral_value(rounding=ROUND_UP) * tick_size
            elif clamped > max_price:
                clamped = (max_price / tick_size).to_integral_value(rounding=ROUND_DOWN) * tick_size
    return clamped


def is_oracle_healthy(
    market_info: Optional[Dict[str, Any]],
    now_sec: Optional[int] = None,
) -> Tuple[bool, str]:
    """
    Fail-closed oracle health check for a Parcl V4 market.

    Returns `(is_healthy, reason)`. Requires:
    1. Cached market metadata is present.
    2. `status == "Active"` (when present).
    3. `oracleStatus == "Active"`.
    4. `oraclePrice > 0`.
    5. When `oracleValidUntil > 0`, `now_sec <= oracleValidUntil`.
    """
    if not market_info:
        return False, "market metadata unavailable (fail-closed)"

    market_status = market_info.get("status")
    if market_status is not None and market_status != CONSTANTS.MARKET_STATUS_ACTIVE:
        return False, f"market status is {market_status!r}, expected 'Active'"

    oracle_status = market_info.get("oracleStatus")
    if oracle_status != CONSTANTS.ORACLE_STATUS_ACTIVE:
        return False, f"oracleStatus is {oracle_status!r}, expected 'Active'"

    raw_oracle_price = market_info.get("oraclePrice")
    try:
        oracle_price = Decimal(str(raw_oracle_price))
    except Exception:
        return False, f"invalid oraclePrice: {raw_oracle_price!r}"
    if oracle_price <= Decimal("0"):
        return False, f"non-positive oraclePrice: {raw_oracle_price!r}"

    valid_until = market_info.get("oracleValidUntil")
    if valid_until is not None:
        valid_until_int = int(valid_until)
        current_sec = int(time.time()) if now_sec is None else int(now_sec)
        if valid_until_int > 0 and current_sec > valid_until_int:
            return (
                False,
                f"oracle validity window expired (now={current_sec} > validUntil={valid_until_int})",
            )

    return True, "ok"


def select_fee_tier(
    fee_tiers: Sequence[Dict[str, Any]],
    asset_class: str,
    fee_tier_volume_30d: int,
) -> Optional[Dict[str, Any]]:
    """
    Select the effective fee tier from `GET /v1/fee-tiers` matching `asset_class`
    and the highest `min_volume_30d <= fee_tier_volume_30d`.
    """
    matching = []
    for tier in fee_tiers:
        tier_class = tier.get("asset_class") or tier.get("assetClass")
        if tier_class is not None and tier_class != asset_class:
            continue
        min_vol = int(tier.get("min_volume_30d", tier.get("minVolume30d", 0)))
        if min_vol <= fee_tier_volume_30d:
            matching.append((min_vol, tier))
    if not matching:
        return None
    matching.sort(key=lambda item: item[0])
    return matching[-1][1]


if Field is not None and ConfigDict is not None:
    class ParclV4PerpetualConfigMap(BaseConnectorConfigMap):
        connector: str = "parcl_v4_perpetual"
        parcl_v4_perpetual_account_id: str = Field(
            default=...,
            json_schema_extra={
                "prompt": "Enter your Parcl V4 numeric account ID",
                "is_secure": False,
                "is_connect_key": True,
                "prompt_on_new": True,
            },
        )
        parcl_v4_perpetual_agent_private_key: SecretStr = Field(
            default=...,
            json_schema_extra={
                "prompt": "Enter your Parcl V4 Ed25519 agent private key (hex)",
                "is_secure": True,
                "is_connect_key": True,
                "prompt_on_new": True,
            },
        )

        model_config = ConfigDict(title="parcl_v4_perpetual")

        @field_validator("parcl_v4_perpetual_account_id", mode="before")
        @classmethod
        def _validate_account_id(cls, value: Any) -> str:
            return validate_account_id(value)

        @field_validator("parcl_v4_perpetual_agent_private_key", mode="before")
        @classmethod
        def _validate_private_key(cls, value: Any) -> Any:
            raw = value.get_secret_value() if hasattr(value, "get_secret_value") else str(value)
            if raw:
                validate_agent_private_key_hex(raw)
            return value

    class ParclV4PerpetualTestnetConfigMap(BaseConnectorConfigMap):
        connector: str = "parcl_v4_perpetual_testnet"
        parcl_v4_perpetual_testnet_account_id: str = Field(
            default=...,
            json_schema_extra={
                "prompt": "Enter your Parcl V4 testnet/devnet numeric account ID",
                "is_secure": False,
                "is_connect_key": True,
                "prompt_on_new": True,
            },
        )
        parcl_v4_perpetual_testnet_agent_private_key: SecretStr = Field(
            default=...,
            json_schema_extra={
                "prompt": "Enter your Parcl V4 testnet/devnet Ed25519 agent private key (hex)",
                "is_secure": True,
                "is_connect_key": True,
                "prompt_on_new": True,
            },
        )

        model_config = ConfigDict(title="parcl_v4_perpetual_testnet")

        @field_validator("parcl_v4_perpetual_testnet_account_id", mode="before")
        @classmethod
        def _validate_account_id(cls, value: Any) -> str:
            return validate_account_id(value)

        @field_validator("parcl_v4_perpetual_testnet_agent_private_key", mode="before")
        @classmethod
        def _validate_private_key(cls, value: Any) -> Any:
            raw = value.get_secret_value() if hasattr(value, "get_secret_value") else str(value)
            if raw:
                validate_agent_private_key_hex(raw)
            return value

    KEYS = ParclV4PerpetualConfigMap.model_construct()
    OTHER_DOMAINS_KEYS = {
        CONSTANTS.TESTNET_DOMAIN: ParclV4PerpetualTestnetConfigMap.model_construct(),
    }
else:  # pragma: no cover - lightweight fallback when pydantic is absent
    class ParclV4PerpetualConfigMap(BaseConnectorConfigMap):  # type: ignore[no-redef]
        connector: str = "parcl_v4_perpetual"
        parcl_v4_perpetual_account_id: str = ""
        parcl_v4_perpetual_agent_private_key: str = ""

        def __init__(
            self,
            parcl_v4_perpetual_account_id: Union[int, str] = "",
            parcl_v4_perpetual_agent_private_key: str = "",
            connector: str = "parcl_v4_perpetual",
        ) -> None:
            if parcl_v4_perpetual_agent_private_key:
                validate_agent_private_key_hex(parcl_v4_perpetual_agent_private_key)
            self.connector = connector
            self.parcl_v4_perpetual_account_id = validate_account_id(parcl_v4_perpetual_account_id)
            self.parcl_v4_perpetual_agent_private_key = parcl_v4_perpetual_agent_private_key

    class ParclV4PerpetualTestnetConfigMap(BaseConnectorConfigMap):  # type: ignore[no-redef]
        connector: str = "parcl_v4_perpetual_testnet"
        parcl_v4_perpetual_testnet_account_id: str = ""
        parcl_v4_perpetual_testnet_agent_private_key: str = ""

        def __init__(
            self,
            parcl_v4_perpetual_testnet_account_id: Union[int, str] = "",
            parcl_v4_perpetual_testnet_agent_private_key: str = "",
            connector: str = "parcl_v4_perpetual_testnet",
        ) -> None:
            if parcl_v4_perpetual_testnet_agent_private_key:
                validate_agent_private_key_hex(parcl_v4_perpetual_testnet_agent_private_key)
            self.connector = connector
            self.parcl_v4_perpetual_testnet_account_id = validate_account_id(parcl_v4_perpetual_testnet_account_id)
            self.parcl_v4_perpetual_testnet_agent_private_key = parcl_v4_perpetual_testnet_agent_private_key

    KEYS = ParclV4PerpetualConfigMap()
    OTHER_DOMAINS_KEYS = {
        CONSTANTS.TESTNET_DOMAIN: ParclV4PerpetualTestnetConfigMap(),
    }

OTHER_DOMAINS = [CONSTANTS.TESTNET_DOMAIN]
OTHER_DOMAINS_PARAMETER = {CONSTANTS.TESTNET_DOMAIN: CONSTANTS.TESTNET_DOMAIN}
OTHER_DOMAINS_EXAMPLE_PAIR = {CONSTANTS.TESTNET_DOMAIN: EXAMPLE_PAIR}
OTHER_DOMAINS_DEFAULT_FEES = {CONSTANTS.TESTNET_DOMAIN: DEFAULT_FEES}
