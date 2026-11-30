"""Shared by the skill's scripts: the repository on the import path and the RPC."""

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def rpc():
    """The Solana RPC named by SOLANA_RPC_URL, under the client config's
    request rate (``solana_rpc_requests_per_second``)."""
    from hummingbot.client.config.client_config_map import GatewayConfigMap
    from hummingbot.connector.gateway.solana import rpc as rpc_module

    url = os.environ.get("SOLANA_RPC_URL")
    if not url:
        raise SystemExit("SOLANA_RPC_URL is not set: export a Solana mainnet-beta RPC URL")
    rate = GatewayConfigMap.model_fields["solana_rpc_requests_per_second"].default
    rpc_module.configure(float(rate))
    return rpc_module.Rpc(url)
