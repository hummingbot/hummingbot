from decimal import Decimal

from pydantic import ConfigDict, Field, SecretStr

from hummingbot.client.config.config_data_types import BaseConnectorConfigMap
from hummingbot.connector.exchange.predictasiax import predictasiax_constants as CONSTANTS
from hummingbot.core.data_type.trade_fee import TradeFeeSchema

CENTRALIZED = True
EXAMPLE_PAIR = "BTC_200000_HIT_2026_YES-USDT"

# Resting orders pay no fee. Takers pay at most 0.25% of notional in USDT (the platform fee
# curve is lower away from 50c and with discounts); the ceiling is used for estimates.
DEFAULT_FEES = TradeFeeSchema(
    maker_percent_fee_decimal=Decimal("0"),
    taker_percent_fee_decimal=CONSTANTS.TAKER_FEE_CEILING,
    buy_percent_fee_deducted_from_returns=False,
)


class PredictasiaxConfigMap(BaseConnectorConfigMap):
    connector: str = CONSTANTS.EXCHANGE_NAME
    predictasiax_api_key: SecretStr = Field(
        default=...,
        json_schema_extra={
            "prompt": lambda cm: "Enter your PredictAsiaX API key (sk_live_...)",
            "is_secure": True,
            "is_connect_key": True,
            "prompt_on_new": True,
        }
    )
    model_config = ConfigDict(title=CONSTANTS.EXCHANGE_NAME)


KEYS = PredictasiaxConfigMap.model_construct()
