import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from hummingbot.client.command.gateway_approve_command import GatewayApproveCommand


class GatewayApproveWalletTest(unittest.IsolatedAsyncioTestCase):
    """Approvals must target the pinned wallet, not silently the chain default."""

    @staticmethod
    def _command(pinned_wallet):
        command = GatewayApproveCommand()
        command.client_config_map = SimpleNamespace(
            gateway=SimpleNamespace(gateway_wallet_address=pinned_wallet)
        )
        gateway = MagicMock()
        gateway.get_default_wallet = AsyncMock(return_value=("0xdefault", None))
        command._get_gateway_instance = lambda: gateway
        return command, gateway

    async def test_resolve_approval_wallet_prefers_pinned_wallet(self):
        pinned = "0x0000000000000000000000000000000000000001"
        command, gateway = self._command(pinned)

        wallet, error = await command._resolve_approval_wallet("binance-smart-chain")

        self.assertEqual(pinned, wallet)
        self.assertIsNone(error)
        gateway.get_default_wallet.assert_not_awaited()

    async def test_resolve_approval_wallet_falls_back_to_default_wallet(self):
        command, gateway = self._command(None)

        wallet, error = await command._resolve_approval_wallet("binance-smart-chain")

        self.assertEqual("0xdefault", wallet)
        self.assertIsNone(error)
        gateway.get_default_wallet.assert_awaited_once_with("binance-smart-chain")


if __name__ == "__main__":
    unittest.main()
