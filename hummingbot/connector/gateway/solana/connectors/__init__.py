"""The DEX connectors, one folder each, registered on import as
transaction-module adapters.

A folder is named as its connector is: a router by its DEX (``jupiter``,
``dflow``), a pool connector by its DEX and pool type (``meteora_clmm``,
``raydium_amm``). Gateway names the same connectors ``jupiter`` and
``meteora_clmm`` (:func:`gateway_name`). Each folder holds the connector's
adapter, which quotes and builds, and what else is its own: a router's
constants and API calls, a pool connector's readers (:mod:`.pool_base`).
"""

from __future__ import annotations

from types import ModuleType

from hummingbot.connector.gateway.solana.adapter import REGISTRY
from hummingbot.connector.gateway.solana.connectors.dflow.dflow_router import DFlow
from hummingbot.connector.gateway.solana.connectors.jupiter.jupiter_router import Jupiter
from hummingbot.connector.gateway.solana.connectors.meteora_amm import meteora_amm_pools
from hummingbot.connector.gateway.solana.connectors.meteora_clmm import meteora_clmm_pools
from hummingbot.connector.gateway.solana.connectors.meteora_pro_clmm import meteora_pro_clmm_pools
from hummingbot.connector.gateway.solana.connectors.orca_clmm import orca_clmm_pools
from hummingbot.connector.gateway.solana.connectors.pool_base import PoolError, PositionNotFound
from hummingbot.connector.gateway.solana.connectors.raydium_amm import raydium_amm_pools
from hummingbot.connector.gateway.solana.connectors.raydium_clmm import raydium_clmm_pools
from hummingbot.connector.gateway.solana.connectors.router_base import NoRoute, RateLimited, Router, RouterError

ROUTER = "router"

#: Every swap router, by its connector's name.
ROUTERS: dict[str, Router] = {adapter.name: REGISTRY.register(adapter) for adapter in (Jupiter(), DFlow())}

#: Every pool connector's readers, by its connector's name. Importing one
#: registers its adapter.
POOLS: dict[str, ModuleType] = {
    readers.NAME: readers
    for readers in (
        meteora_clmm_pools,
        meteora_pro_clmm_pools,
        meteora_amm_pools,
        orca_clmm_pools,
        raydium_clmm_pools,
        raydium_amm_pools,
    )
}


def connector_name(dex: str, trading_type: str) -> str:
    """The connector of ``dex`` for ``trading_type``: ``orca`` and ``clmm`` are ``orca_clmm``,
    and a router is its own name (``jupiter``)."""
    return dex if trading_type == ROUTER else f"{dex}_{trading_type}"


def split_connector(connector: str) -> tuple[str, str]:
    """The DEX and trading type ``connector`` names: ``orca_clmm`` is ``orca`` and
    ``clmm``, and a router (``jupiter``) is itself and ``router``."""
    if connector in ROUTERS:
        return connector, ROUTER
    if connector in POOLS:
        dex, _, trading_type = connector.rpartition("_")
        return dex, trading_type
    raise ValueError(f"Unknown connector {connector}: the connectors are {', '.join(sorted((*ROUTERS, *POOLS)))}")


__all__ = [
    "POOLS",
    "ROUTERS",
    "NoRoute",
    "PoolError",
    "PositionNotFound",
    "RateLimited",
    "Router",
    "RouterError",
    "connector_name",
    "split_connector",
]
