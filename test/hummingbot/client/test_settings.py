import unittest

from pydantic import SecretStr

from hummingbot.client.settings import ConnectorSetting, ConnectorType
from hummingbot.connector.exchange.binance.binance_utils import BinanceConfigMap
from hummingbot.core.data_type.trade_fee import TradeFeeSchema


class SettingsTest(unittest.TestCase):
    def test_non_trading_connector_instance_with_default_configuration_secrets_revealed(self):
        api_key = "someKey"
        api_secret = "someSecret"
        config_map = BinanceConfigMap(binance_api_key=api_key, binance_api_secret=api_secret)
        conn_settings = ConnectorSetting(
            name="binance",
            type=ConnectorType.Exchange,
            example_pair="BTC-USDT",
            centralised=True,
            use_ethereum_wallet=False,
            trade_fee_schema=TradeFeeSchema(),
            config_keys=config_map,
            is_sub_domain=False,
            parent_name=None,
            domain_parameter=None,
            use_eth_gas_lookup=False,
        )
        connector = conn_settings.non_trading_connector_instance_with_default_configuration()

        self.assertNotIsInstance(connector.api_key, SecretStr)
        self.assertEqual(api_key, connector.api_key)
        self.assertNotIsInstance(connector.secret_key, SecretStr)
        self.assertEqual(api_secret, connector.secret_key)

    def test_conn_init_parameters_for_cex_connector(self):
        api_key = "someKey"
        api_secret = "someSecret"
        config_map = BinanceConfigMap(binance_api_key=api_key, binance_api_secret=api_secret)
        conn_settings = ConnectorSetting(
            name="binance",
            type=ConnectorType.Exchange,
            example_pair="BTC-USDT",
            centralised=True,
            use_ethereum_wallet=False,
            trade_fee_schema=TradeFeeSchema(),
            config_keys=config_map,
            is_sub_domain=False,
            parent_name=None,
            domain_parameter=None,
            use_eth_gas_lookup=False,
        )

        api_keys = {"binance_api_key": api_key, "binance_api_secret": api_secret}
        params = conn_settings.conn_init_parameters(api_keys=api_keys)
        expected_params = {
            "binance_api_key": api_key,
            "binance_api_secret": api_secret,
            "trading_pairs": [],
            "trading_required": False,
            "balance_asset_limit": None,
        }

        self.assertEqual(expected_params, params)

    @staticmethod
    def _gateway_connector_setting() -> ConnectorSetting:
        return ConnectorSetting(
            name="gateway_connector",
            type=ConnectorType.GATEWAY_DEX,
            example_pair="SOL-USDC",
            centralised=False,
            use_ethereum_wallet=False,
            trade_fee_schema=TradeFeeSchema(),
            config_keys=None,
            is_sub_domain=False,
            parent_name=None,
            domain_parameter=None,
            use_eth_gas_lookup=False,
        )

    def test_conn_init_parameters_for_gateway_connector_without_pinned_wallet(self):
        from hummingbot.client.config.client_config_map import GatewayConfigMap

        gateway_config = GatewayConfigMap()
        params = self._gateway_connector_setting().conn_init_parameters(
            gateway_config=gateway_config
        )

        self.assertIsNone(gateway_config.gateway_wallet_address)
        self.assertNotIn("address", params)
        self.assertEqual("gateway_connector", params["connector_name"])

    def test_conn_init_parameters_for_gateway_connector_with_pinned_wallet(self):
        from hummingbot.client.config.client_config_map import GatewayConfigMap

        wallet = "0x0000000000000000000000000000000000000001"
        gateway_config = GatewayConfigMap(gateway_wallet_address=wallet)
        params = self._gateway_connector_setting().conn_init_parameters(
            gateway_config=gateway_config
        )

        self.assertEqual(wallet, params["address"])
