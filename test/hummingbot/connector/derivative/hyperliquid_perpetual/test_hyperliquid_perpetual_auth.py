import asyncio
import json
from typing import Awaitable
from unittest import TestCase
from unittest.mock import MagicMock, patch

from hummingbot.connector.derivative.hyperliquid_perpetual.hyperliquid_perpetual_auth import HyperliquidPerpetualAuth
from hummingbot.core.web_assistant.connections.data_types import RESTMethod, RESTRequest


class HyperliquidPerpetualAuthTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        # Address derived from api_secret below; required since the auth class now
        # validates that the supplied address matches the address derived from the
        # private key when use_vault is False (see issue #7866).
        self.api_address = "0x836eE2b55d173245832995082a8600709c38D099"
        self.api_secret = "13e56ca9cceebf1f33065c2c5376ab38570a114bc1b003b60d838f92be9d7930"  # noqa: mock
        self.connection_mode = "arb_wallet"
        self.use_vault = False
        self.trading_required = True  # noqa: mock
        self.auth = HyperliquidPerpetualAuth(
            api_address=self.api_address,
            api_secret=self.api_secret,
            use_vault=self.use_vault
        )

    def async_run_with_timeout(self, coroutine: Awaitable, timeout: int = 1):
        ret = asyncio.get_event_loop().run_until_complete(asyncio.wait_for(coroutine, timeout))
        return ret

    def _get_timestamp(self):
        return 1678974447.926

    def test_repeated_and_regressing_clock_values_produce_unique_nonces(self):
        params = json.dumps({"type": "updateLeverage", "asset": 0, "isCross": True, "leverage": 1})
        with patch.object(self.auth, "_get_timestamp", side_effect=[1678974447.926, 1678974447.926, 1678974447.925]):
            nonces = [
                json.loads(self.auth.add_auth_to_params_post(params, "https://api.hyperliquid.xyz/exchange"))["nonce"]
                for _ in range(3)
            ]
        self.assertEqual([1678974447926, 1678974447927, 1678974447928], nonces)

    @patch(
        "hummingbot.connector.derivative.hyperliquid_perpetual.hyperliquid_perpetual_auth.HyperliquidPerpetualAuth._get_timestamp")
    def test_sign_order_params_post_request(self, ts_mock: MagicMock):
        params = {
            "type": "order",
            "grouping": "na",
            "orders": {
                "asset": 4,
                "isBuy": True,
                "limitPx": 1201,
                "sz": 0.01,
                "reduceOnly": False,
                "orderType": {"limit": {"tif": "Gtc"}},
                "cloid": "0x000000000000000000000000000ee056",
            }
        }
        request = RESTRequest(
            method=RESTMethod.POST,
            url="https://test.url/exchange",
            data=json.dumps(params),
            is_auth_required=True,
        )
        timestamp = self._get_timestamp()
        ts_mock.return_value = timestamp

        self.async_run_with_timeout(self.auth.rest_authenticate(request))
        # raw_signature = f'/linear/v1/orders&one=1&timestamp={int(self._get_timestamp() * 1e3)}'
        # expected_signature = hmac.new(bytes(self.secret_key.encode("utf-8")),
        #                               raw_signature.encode("utf-8"),
        #                               hashlib.sha256).hexdigest()

        params = json.loads(request.data)
        self.assertEqual(4, len(params))
        self.assertEqual(None, params.get("vaultAddress"))
        self.assertEqual("order", params.get("action")["type"])


class HyperliquidPerpetualAuthValidationTests(TestCase):
    """Construction-time validation of api_address and api_secret (issue #7866)."""

    VALID_KEY = "13e56ca9cceebf1f33065c2c5376ab38570a114bc1b003b60d838f92be9d7930"  # noqa: mock
    DERIVED_ADDRESS = "0x836eE2b55d173245832995082a8600709c38D099"
    UNRELATED_ADDRESS = "0x000000000000000000000000000000000000dEaD"

    def test_invalid_private_key_format_raises(self):
        with self.assertRaises(ValueError) as ctx:
            HyperliquidPerpetualAuth(
                api_address=self.DERIVED_ADDRESS,
                api_secret="not-a-valid-hex-key",
                use_vault=False,
            )
        self.assertIn("private key", str(ctx.exception).lower())

    def test_invalid_address_format_raises(self):
        with self.assertRaises(ValueError) as ctx:
            HyperliquidPerpetualAuth(
                api_address="not_an_address",
                api_secret=self.VALID_KEY,
                use_vault=False,
            )
        self.assertIn("address", str(ctx.exception).lower())

    def test_address_does_not_match_key_raises(self):
        with self.assertRaises(ValueError) as ctx:
            HyperliquidPerpetualAuth(
                api_address=self.UNRELATED_ADDRESS,
                api_secret=self.VALID_KEY,
                use_vault=False,
            )
        message = str(ctx.exception).lower()
        self.assertIn("does not derive", message)
        self.assertIn(self.DERIVED_ADDRESS.lower(), message)

    def test_vault_mode_bypasses_address_match_check(self):
        # In vault mode, the supplied address is the vault, not the wallet derived
        # from the private key, so the derive-and-compare check must be skipped.
        auth = HyperliquidPerpetualAuth(
            api_address=self.UNRELATED_ADDRESS,
            api_secret=self.VALID_KEY,
            use_vault=True,
        )
        self.assertEqual(self.UNRELATED_ADDRESS, auth._vault_address)

    def test_api_wallet_mode_bypasses_address_match_check(self):
        # In api_wallet mode the private key is a Hyperliquid API/agent wallet
        # key, which by design does not derive to the user's trading address.
        # The derive-and-compare check must be skipped so the documented
        # api_wallet flow is not rejected (see #7866).
        auth = HyperliquidPerpetualAuth(
            api_address=self.UNRELATED_ADDRESS,
            api_secret=self.VALID_KEY,
            use_vault=False,
            connection_mode="api_wallet",
        )
        self.assertEqual(self.UNRELATED_ADDRESS, auth._api_address)
        self.assertIsNone(auth._vault_address)
        # The agent key is still parsed into a usable signing wallet even though
        # it does not match the supplied trading address.
        self.assertEqual(self.DERIVED_ADDRESS.lower(), auth.wallet.address.lower())

    def test_empty_inputs_raise(self):
        with self.assertRaises(ValueError):
            HyperliquidPerpetualAuth(api_address="", api_secret=self.VALID_KEY, use_vault=False)
        with self.assertRaises(ValueError):
            HyperliquidPerpetualAuth(api_address=self.DERIVED_ADDRESS, api_secret="", use_vault=False)

    # --- is_key_authorized: the mode-agnostic connect-time authority check (#7866, api_wallet gap) ---

    OTHER_AGENT = "0x0000000000000000000000000000000000000001"

    def test_is_key_authorized_owner_key(self):
        # arb_wallet: the key's address IS the account -> authorised with no agent list.
        self.assertTrue(
            HyperliquidPerpetualAuth.is_key_authorized(self.DERIVED_ADDRESS, self.DERIVED_ADDRESS, []))

    def test_is_key_authorized_approved_agent(self):
        # api_wallet: the key's address is an approved agent of the (different) account.
        agents = [{"address": self.DERIVED_ADDRESS, "name": "hb", "validUntil": 0}]
        self.assertTrue(
            HyperliquidPerpetualAuth.is_key_authorized(self.DERIVED_ADDRESS, self.UNRELATED_ADDRESS, agents))

    def test_is_key_authorized_unapproved_agent(self):
        agents = [{"address": self.OTHER_AGENT, "name": "someone-else", "validUntil": 0}]
        self.assertFalse(
            HyperliquidPerpetualAuth.is_key_authorized(self.DERIVED_ADDRESS, self.UNRELATED_ADDRESS, agents))

    def test_is_key_authorized_empty_agents_non_owner(self):
        # account has no approved agents and the key is not the owner -> cannot trade.
        self.assertFalse(
            HyperliquidPerpetualAuth.is_key_authorized(self.DERIVED_ADDRESS, self.UNRELATED_ADDRESS, []))

    def test_is_key_authorized_is_checksum_insensitive(self):
        agents = [{"address": self.DERIVED_ADDRESS.lower()}]
        self.assertTrue(
            HyperliquidPerpetualAuth.is_key_authorized(
                self.DERIVED_ADDRESS.lower(), self.UNRELATED_ADDRESS.lower(), agents))

    def test_approve_builder_fee_is_signed_by_the_account_owner(self):
        # ApproveBuilderFee is a user-signed action: the EIP-712 signature must recover to the
        # account owner's address, on the Hyperliquid signing domain (Arbitrum One chain id).
        from eth_account import Account
        from eth_account.messages import encode_typed_data

        owner_address = "0x836eE2b55d173245832995082a8600709c38D099"
        auth = HyperliquidPerpetualAuth(
            api_address=owner_address,
            api_secret="13e56ca9cceebf1f33065c2c5376ab38570a114bc1b003b60d838f92be9d7930",  # noqa: mock
            use_vault=False,
        )
        builder = "0x10ba451e6439efc6a17dc20d21121aa838100705"
        payload = json.loads(auth.add_auth_to_params_post(
            json.dumps({"type": "approveBuilderFee", "builder": builder, "maxFeeRate": "0.01%"}),
            "https://api.hyperliquid.xyz/exchange",
        ))

        action = payload["action"]
        self.assertEqual("approveBuilderFee", action["type"])
        self.assertEqual("Mainnet", action["hyperliquidChain"])
        self.assertEqual("0xa4b1", action["signatureChainId"])
        self.assertEqual("0.01%", action["maxFeeRate"])
        self.assertEqual(builder, action["builder"])
        self.assertEqual(payload["nonce"], action["nonce"])
        self.assertNotIn("vaultAddress", payload)

        signable = encode_typed_data(full_message={
            "domain": {
                "name": "HyperliquidSignTransaction",
                "version": "1",
                "chainId": 42161,
                "verifyingContract": "0x0000000000000000000000000000000000000000",
            },
            "types": {
                "HyperliquidTransaction:ApproveBuilderFee": [
                    {"name": "hyperliquidChain", "type": "string"},
                    {"name": "maxFeeRate", "type": "string"},
                    {"name": "builder", "type": "address"},
                    {"name": "nonce", "type": "uint64"},
                ],
            },
            "primaryType": "HyperliquidTransaction:ApproveBuilderFee",
            "message": action,
        })
        signature = payload["signature"]
        recovered = Account.recover_message(
            signable, vrs=(signature["v"], int(signature["r"], 16), int(signature["s"], 16))
        )
        self.assertEqual(owner_address.lower(), recovered.lower())
