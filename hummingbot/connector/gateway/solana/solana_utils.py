"""What the client settings read of the Solana Gateway connector: its name and its connect key.

The connector is the network (``solana-mainnet-beta``): a strategy names it, and each swap or
liquidity call names the DEX on it (``jupiter``, ``meteora_clmm``). It trades with one
wallet, whose private key is its connect key, stored by ``connect`` encrypted with the Hummingbot
password in ``conf/connectors/solana-mainnet-beta.yml``.
"""

from pydantic import ConfigDict, Field, SecretStr

from hummingbot.client.config.config_data_types import BaseConnectorConfigMap

NAME = "solana-mainnet-beta"

CENTRALIZED = False

EXAMPLE_PAIR = "SOL-USDC"


class SolanaConfigMap(BaseConnectorConfigMap):
    connector: str = NAME
    solana_private_key: SecretStr = Field(
        default=...,
        json_schema_extra={
            "prompt": "Enter your Solana wallet private key (base58, or the JSON array of its 64 bytes)",
            "is_secure": True,
            "is_connect_key": True,
            "prompt_on_new": True,
        },
    )
    model_config = ConfigDict(title=NAME)


KEYS = SolanaConfigMap.model_construct()
