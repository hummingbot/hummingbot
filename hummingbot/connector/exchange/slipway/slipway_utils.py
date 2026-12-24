from decimal import Decimal

from pydantic import ConfigDict, Field, SecretStr

from hummingbot.client.config.config_data_types import BaseConnectorConfigMap
from hummingbot.connector.exchange.slipway import slipway_constants as CONSTANTS
from hummingbot.core.data_type.trade_fee import TradeFeeSchema

CENTRALIZED = False  # on-chain order book; the key signs on this machine
EXAMPLE_PAIR = "ATOM-USDC"

# Base tier. Fees are paid in USDC on both sides; a buy's fee is held on top of its cost.
DEFAULT_FEES = TradeFeeSchema(
    maker_percent_fee_decimal=Decimal("0.00015"),
    taker_percent_fee_decimal=Decimal("0.0004"),
    percent_fee_token=CONSTANTS.QUOTE,
)


class SlipwayConfigMap(BaseConnectorConfigMap):
    connector: str = CONSTANTS.EXCHANGE_NAME
    slipway_private_key: SecretStr = Field(
        default=...,
        json_schema_extra={
            "prompt": "Enter your Slipway private key (64 hex characters)",
            "is_secure": True,
            "is_connect_key": True,
            "prompt_on_new": True,
        },
    )
    slipway_access_code: SecretStr = Field(
        default=SecretStr(""),
        json_schema_extra={
            "prompt": "Enter your Slipway access code (practice exchange only; leave empty for mainnet)",
            "is_secure": True,
            "is_connect_key": True,
            "prompt_on_new": True,
        },
    )
    slipway_api_url: str = Field(
        default=CONSTANTS.REST_URL,
        json_schema_extra={
            "prompt": f"Enter the Slipway API URL (default {CONSTANTS.REST_URL})",
            "is_secure": False,
            "is_connect_key": True,
            "prompt_on_new": True,
        },
    )
    slipway_max_network_fee: Decimal = Field(
        default=CONSTANTS.MAX_NETWORK_FEE,
        json_schema_extra={
            "prompt": "Enter the most network fee (USDC) to sign for one transaction",
            "is_secure": False,
            "is_connect_key": True,
            "prompt_on_new": False,
        },
    )
    model_config = ConfigDict(title=CONSTANTS.EXCHANGE_NAME)


KEYS = SlipwayConfigMap.model_construct()
