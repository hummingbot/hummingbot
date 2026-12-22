import asyncio
import json
import re
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional, Tuple
from unittest.mock import AsyncMock, MagicMock, patch

from aioresponses import aioresponses
from aioresponses.core import RequestCall
from bidict import bidict

import hummingbot.connector.derivative.bitget_perpetual.bitget_perpetual_constants as CONSTANTS
import hummingbot.connector.derivative.bitget_perpetual.bitget_perpetual_web_utils as web_utils
from hummingbot.connector.derivative.bitget_perpetual import bitget_perpetual_utils
from hummingbot.connector.derivative.bitget_perpetual.bitget_perpetual_derivative import BitgetPerpetualDerivative
from hummingbot.connector.derivative.position import Position
from hummingbot.connector.test_support.perpetual_derivative_test import AbstractPerpetualDerivativeTests
from hummingbot.connector.trading_rule import TradingRule
from hummingbot.connector.utils import combine_to_hb_trading_pair
from hummingbot.core.data_type.common import OrderType, PositionAction, PositionMode, PositionSide, TradeType
from hummingbot.core.data_type.funding_info import FundingInfo
from hummingbot.core.data_type.in_flight_order import InFlightOrder, OrderState
from hummingbot.core.data_type.order_candidate import PerpetualOrderCandidate
from hummingbot.core.data_type.trade_fee import DeductedFromReturnsTradeFee, TokenAmount, TradeFeeBase, TradeFeeSchema
from hummingbot.core.event.events import BuyOrderCompletedEvent, OrderFilledEvent


class BitgetPerpetualDerivativeTests(AbstractPerpetualDerivativeTests.PerpetualDerivativeTests):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.api_key = "test_api_key"
        cls.api_secret = "test_secret_key"
        cls.passphrase = "test_passphrase"
        cls.base_asset = "BTC"
        cls.quote_asset = "USDT"
        cls.trading_pair = combine_to_hb_trading_pair(cls.base_asset, cls.quote_asset)

    def setUp(self) -> None:
        super().setUp()
        # The base connector test methods carry a single shared @aioresponses() instance (defined
        # once on the base class and inherited by both the spot and perpetual Bitget test classes).
        # aioresponses resets its matchers between runs but NOT its captured `requests` history, and
        # the V3 UTA spot and perpetual connectors share the same /api/v3/trade/* endpoints, so a
        # request recorded during one connector's run would otherwise leak into the other's
        # assertions. Clear the shared history before each test.
        for name in dir(type(self)):
            closure = getattr(getattr(type(self), name, None), "__closure__", None) or ()
            for cell in closure:
                try:
                    value = cell.cell_contents
                except ValueError:
                    continue
                if isinstance(value, aioresponses):
                    value.requests.clear()

    @property
    def all_symbols_url(self):
        url = web_utils.public_rest_url(path_url=CONSTANTS.PUBLIC_CONTRACTS_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        return regex_url

    @property
    def latest_prices_url(self):
        url = web_utils.public_rest_url(path_url=CONSTANTS.PUBLIC_TICKER_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        return regex_url

    @property
    def network_status_url(self):
        url = web_utils.public_rest_url(path_url=CONSTANTS.PUBLIC_TIME_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        return regex_url

    @property
    def trading_rules_url(self):
        url = web_utils.public_rest_url(path_url=CONSTANTS.PUBLIC_CONTRACTS_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        return regex_url

    @property
    def order_creation_url(self):
        url = web_utils.private_rest_url(path_url=CONSTANTS.PLACE_ORDER_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        return regex_url

    @property
    def balance_url(self):
        url = web_utils.private_rest_url(path_url=CONSTANTS.ACCOUNTS_INFO_ENDPOINT)

        return url

    @property
    def funding_info_url(self):
        url = web_utils.public_rest_url(path_url=CONSTANTS.PUBLIC_FUNDING_RATE_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        return regex_url

    @property
    def funding_payment_url(self):
        url = web_utils.private_rest_url(path_url=CONSTANTS.ACCOUNT_BILLS_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        return regex_url

    @property
    def all_symbols_request_mock_response(self):
        return {
            "code": "00000",
            "msg": "success",
            "requestTime": 1695793701269,
            "data": [
                {
                    "symbol": self.exchange_trading_pair,
                    "baseCoin": self.base_asset,
                    "quoteCoin": self.quote_asset,
                    "buyLimitPriceRatio": "0.9",
                    "sellLimitPriceRatio": "0.9",
                    "feeRateUpRatio": "0.1",
                    "makerFeeRate": "0.0004",
                    "takerFeeRate": "0.0006",
                    "openCostUpRatio": "0.1",
                    "supportMarginCoins": [
                        self.quote_asset
                    ],
                    "minTradeNum": "0.01",
                    "priceEndStep": "1",
                    "volumePlace": "2",
                    "pricePlace": "4",  # price as 10000.0000
                    "sizeMultiplier": "0.000001",  # size as 100.000000
                    "symbolType": "perpetual",
                    "minTradeUSDT": "5",
                    "maxSymbolOrderNum": "999999",
                    "maxProductOrderNum": "999999",
                    "maxPositionNum": "150",
                    "status": "online",
                    "offTime": "-1",
                    "limitOpenTime": "-1",
                    "deliveryTime": "",
                    "deliveryStartTime": "",
                    "launchTime": "",
                    "fundInterval": "8",
                    "minLever": "1",
                    "maxLever": "125",
                    "posLimit": "0.05",
                    "maintainTime": "1680165535278",
                    "maxMarketOrderQty": "220",
                    "maxOrderQty": "1200"
                }
            ]
        }

    @property
    def _all_usd_symbols_request_mock_response(self):
        return {
            "code": "00000",
            "msg": "success",
            "requestTime": 1695793701269,
            "data": [
                {
                    "symbol": f"{self.base_asset}USD",
                    "baseCoin": self.base_asset,
                    "quoteCoin": "USD",
                    "buyLimitPriceRatio": "0.9",
                    "sellLimitPriceRatio": "0.9",
                    "feeRateUpRatio": "0.1",
                    "makerFeeRate": "0.0004",
                    "takerFeeRate": "0.0006",
                    "openCostUpRatio": "0.1",
                    "supportMarginCoins": [
                        "BTC", "ETH", "USDC", "XRP", "BGB"
                    ],
                    "minTradeNum": "0.01",
                    "priceEndStep": "1",
                    "volumePlace": "2",
                    "pricePlace": "4",  # price as 10000.0000
                    "sizeMultiplier": "0.000001",  # size as 100.000000
                    "symbolType": "perpetual",
                    "minTradeUSDT": "5",
                    "maxSymbolOrderNum": "999999",
                    "maxProductOrderNum": "999999",
                    "maxPositionNum": "150",
                    "status": "online",
                    "offTime": "-1",
                    "limitOpenTime": "-1",
                    "deliveryTime": "",
                    "deliveryStartTime": "",
                    "launchTime": "",
                    "fundInterval": "8",
                    "minLever": "1",
                    "maxLever": "125",
                    "posLimit": "0.05",
                    "maintainTime": "1680165535278",
                    "maxMarketOrderQty": "220",
                    "maxOrderQty": "1200"
                }
            ]
        }

    @property
    def _all_usdc_symbols_request_mock_response(self):
        return {
            "code": "00000",
            "msg": "success",
            "requestTime": 1695793701269,
            "data": [
                {
                    "symbol": f"{self.base_asset}PERP",
                    "baseCoin": self.base_asset,
                    "quoteCoin": "USDC",
                    "buyLimitPriceRatio": "0.9",
                    "sellLimitPriceRatio": "0.9",
                    "feeRateUpRatio": "0.1",
                    "makerFeeRate": "0.0004",
                    "takerFeeRate": "0.0006",
                    "openCostUpRatio": "0.1",
                    "supportMarginCoins": [
                        "USDC"
                    ],
                    "minTradeNum": "0.01",
                    "priceEndStep": "1",
                    "volumePlace": "2",
                    "pricePlace": "4",  # price as 10000.0000
                    "sizeMultiplier": "0.000001",  # size as 100.000000
                    "symbolType": "perpetual",
                    "minTradeUSDT": "5",
                    "maxSymbolOrderNum": "999999",
                    "maxProductOrderNum": "999999",
                    "maxPositionNum": "150",
                    "status": "online",
                    "offTime": "-1",
                    "limitOpenTime": "-1",
                    "deliveryTime": "",
                    "deliveryStartTime": "",
                    "launchTime": "",
                    "fundInterval": "8",
                    "minLever": "1",
                    "maxLever": "125",
                    "posLimit": "0.05",
                    "maintainTime": "1680165535278",
                    "maxMarketOrderQty": "220",
                    "maxOrderQty": "1200"
                }
            ]
        }

    @property
    def latest_prices_request_mock_response(self):
        return {
            "code": "00000",
            "msg": "success",
            "requestTime": 1695794269124,
            "data": [
                {
                    "symbol": self.exchange_trading_pair,
                    "lastPr": "29904.5",
                    "askPr": "29904.5",
                    "bidPr": "29903.5",
                    "bidSz": "0.5091",
                    "askSz": "2.2694",
                    "high24h": "0",
                    "low24h": "0",
                    "ts": "1695794271400",
                    "change24h": "0",
                    "baseVolume": "0",
                    "quoteVolume": "0",
                    "usdtVolume": "0",
                    "openUtc": "0",
                    "changeUtc24h": "0",
                    "indexPrice": "29132.353333",
                    "fundingRate": "-0.0007",
                    "holdingAmount": "125.6844",
                    "deliveryStartTime": "1693538723186",
                    "deliveryTime": "1703836799000",
                    "deliveryStatus": "delivery_normal",
                    "open24h": "0",
                    "markPrice": "12345"
                }
            ]
        }

    @property
    def all_symbols_including_invalid_pair_mock_response(self) -> Tuple[str, Any]:
        mock_response = self.all_symbols_request_mock_response
        return "INVALID-PAIR", mock_response

    @property
    def network_status_request_successful_mock_response(self):
        return {
            "code": "00000",
            "msg": "success",
            "requestTime": 1688008631614,
            "data": {
                "serverTime": "1688008631614"
            }
        }

    @property
    def trading_rules_request_mock_response(self):
        return self.all_symbols_request_mock_response

    @property
    def trading_rules_request_erroneous_mock_response(self):
        return {
            "code": "00000",
            "msg": "success",
            "requestTime": 1695793701269,
            "data": [
                {
                    "symbol": self.exchange_trading_pair,
                    "baseCoin": self.base_asset,
                    "quoteCoin": self.quote_asset,
                    "status": "online",
                }
            ]
        }

    @property
    def set_position_mode_request_mock_response(self):
        """
        :return: the mock response for the set position mode request
        """
        return {
            "code": "00000",
            "msg": "success",
            "data": {
                "symbol": self.exchange_trading_pair,
                "marginCoin": self.quote_asset,
                "longLeverage": "25",
                "shortLeverage": "20",
                "marginMode": "crossed"
            },
            "requestTime": 1627293445916
        }

    @property
    def set_leverage_request_mock_response(self):
        """
        :return: the mock response for the set leverage request
        """
        return {
            "code": "00000",
            "data": {
                "symbol": self.exchange_trading_pair,
                "marginCoin": self.quote_asset,
                "longLeverage": "25",
                "shortLeverage": "20",
                "crossMarginLeverage": "20",
                "marginMode": "crossed"
            },
            "msg": "success",
            "requestTime": 1627293049406
        }

    @property
    def order_creation_request_successful_mock_response(self):
        return {
            "code": "00000",
            "msg": "success",
            "requestTime": 1695806875837,
            "data": {
                "clientOid": "1627293504612",
                "orderId": "1627293504612"
            }
        }

    @property
    def balance_request_mock_response_for_base_and_quote(self):
        return {
            "code": "00000",
            "data": [
                {
                    "marginCoin": self.quote_asset,
                    "locked": "0",
                    "available": "2000",
                    "crossedMaxAvailable": "2000",
                    "isolatedMaxAvailable": "2000",
                    "maxTransferOut": "10572.92904289",
                    "accountEquity": "2000",
                    "usdtEquity": "10582.902657719473",
                    "btcEquity": "0.204885807029",
                    "crossedRiskRate": "0",
                    "unrealizedPL": "",
                    "coupon": "0",
                    "unionTotalMagin": "111,1",
                    "unionAvailable": "1111.1",
                    "unionMm": "111",
                    "assetList": [
                        {
                            "coin": self.base_asset,
                            "balance": "15",
                            "available": "10"
                        }
                    ],
                    "isolatedMargin": "23.43",
                    "crossedMargin": "34.34",
                    "crossedUnrealizedPL": "23",
                    "isolatedUnrealizedPL": "0",
                    "assetMode": "union"
                }
            ],
            "msg": "success",
            "requestTime": 1630901215622
        }

    @property
    def balance_request_mock_response_only_base(self):
        return {
            "code": "00000",
            "data": [
                {
                    "marginCoin": self.base_asset,
                    "locked": "5",
                    "available": "10",
                    "crossedMaxAvailable": "10",
                    "isolatedMaxAvailable": "10",
                    "maxTransferOut": "10572.92904289",
                    "accountEquity": "15",
                    "usdtEquity": "10582.902657719473",
                    "btcEquity": "0.204885807029",
                    "crossedRiskRate": "0",
                    "unrealizedPL": "",
                    "coupon": "0",
                    "unionTotalMagin": "111,1",
                    "unionAvailable": "1111.1",
                    "unionMm": "111",
                    "assetList": [],
                    "isolatedMargin": "23.43",
                    "crossedMargin": "34.34",
                    "crossedUnrealizedPL": "23",
                    "isolatedUnrealizedPL": "0",
                    "assetMode": "union"
                }
            ],
            "msg": "success",
            "requestTime": 1630901215622
        }

    @property
    def balance_event_websocket_update(self):
        # V3 UTA account channel: each data entry is an account snapshot carrying the account-level
        # margin figures, with per-coin balances nested in a "coin" array.
        return {
            "action": "snapshot",
            "arg": {
                "instType": CONSTANTS.INST_TYPE_UTA,
                "topic": CONSTANTS.WS_ACCOUNT_ENDPOINT
            },
            "data": [
                {
                    "totalEquity": "1100",
                    "effEquity": "1050",
                    "imr": "50",
                    "mmr": "10",
                    "coin": [
                        {"coin": self.quote_asset, "available": "100", "locked": "0", "balance": "100",
                         "equity": "100", "usdValue": "100"},
                        {"coin": self.base_asset, "available": "10", "locked": "0", "balance": "15",
                         "equity": "15", "usdValue": "1000"},
                    ]
                }
            ],
            "ts": 1695717225146
        }

    @staticmethod
    def _unified_assets_response(eff_equity: Optional[str] = "1050", imr: str = "50") -> Dict[str, Any]:
        data = {
            "accountEquity": "1100",
            "usdtEquity": "1100",
            "imr": imr,
            "mmr": "10",
            "assets": [
                {"coin": "USDT", "equity": "100", "usdValue": "100", "balance": "100", "available": "100",
                 "debt": "0", "locked": "0"},
                {"coin": "BTC", "equity": "0.01", "usdValue": "1000", "balance": "0.01", "available": "0.008",
                 "debt": "0", "locked": "0.002"},
                {"coin": "BGB", "equity": "1", "usdValue": "4", "balance": "1", "available": "1",
                 "debt": "0", "locked": "0"},
            ],
        }
        if eff_equity is not None:
            data["effEquity"] = eff_equity
        return {"code": "00000", "msg": "success", "requestTime": 1746687063471, "data": data}

    def _mock_unified_assets(self, mock_api, response: Dict[str, Any]):
        regex_url = re.compile(f"^{self.balance_url}".replace(".", r"\.").replace("?", r"\?"))
        mock_api.get(regex_url, body=json.dumps(response))

    async def test_user_stream_balance_update(self):
        """The perpetual reports the cross-collateral margin under its collateral token, not each coin."""
        self.exchange._set_current_timestamp(1640780000)
        mock_queue = AsyncMock()
        mock_queue.get.side_effect = [self.balance_event_websocket_update, asyncio.CancelledError]
        self.exchange._user_stream_tracker._user_stream = mock_queue

        try:
            await self.exchange._user_stream_event_listener()
        except asyncio.CancelledError:
            pass

        self.assertEqual(Decimal("1050"), self.exchange.get_balance(self.quote_asset))
        self.assertEqual(Decimal("1000"), self.exchange.available_balances[self.quote_asset])
        self.assertNotIn(self.base_asset, self.exchange.available_balances)

    @aioresponses()
    def test_update_balances_reports_the_unified_margin_under_the_collateral_token(self, mock_api):
        self._mock_unified_assets(mock_api, self._unified_assets_response())

        self.async_run_with_timeout(self.exchange._update_balances())

        self.assertEqual({"USDT": Decimal("1050")}, self.exchange.get_all_balances())
        self.assertEqual({"USDT": Decimal("1000")}, self.exchange.available_balances)

    @aioresponses()
    def test_update_balances_uses_usdc_for_usdc_margined_pairs(self, mock_api):
        self.exchange._trading_pairs = ["BTC-USDC"]
        self._mock_unified_assets(mock_api, self._unified_assets_response())

        self.async_run_with_timeout(self.exchange._update_balances())

        self.assertEqual({"USDC": Decimal("1050")}, self.exchange.get_all_balances())

    @aioresponses()
    def test_update_balances_keeps_the_coin_balance_for_coin_margined_pairs(self, mock_api):
        self.exchange._trading_pairs = ["BTC-USDT", "BTC-USD"]
        self._mock_unified_assets(mock_api, self._unified_assets_response())

        self.async_run_with_timeout(self.exchange._update_balances())

        self.assertEqual({"USDT": Decimal("1050"), "BTC": Decimal("0.01")}, self.exchange.get_all_balances())
        self.assertEqual(Decimal("0.008"), self.exchange.available_balances["BTC"])

    @aioresponses()
    def test_update_balances_without_account_equity_reports_the_coin_balance(self, mock_api):
        self._mock_unified_assets(mock_api, self._unified_assets_response(eff_equity=None))

        self.async_run_with_timeout(self.exchange._update_balances())

        self.assertEqual({"USDT": Decimal("100")}, self.exchange.get_all_balances())
        self.assertEqual({"USDT": Decimal("100")}, self.exchange.available_balances)

    @aioresponses()
    def test_available_margin_never_goes_negative(self, mock_api):
        self._mock_unified_assets(mock_api, self._unified_assets_response(eff_equity="40", imr="50"))

        self.async_run_with_timeout(self.exchange._update_balances())

        self.assertEqual(Decimal("0"), self.exchange.available_balances["USDT"])
        self.assertEqual(Decimal("40"), self.exchange.get_balance("USDT"))

    @aioresponses()
    def test_usdt_and_usdc_orders_share_the_unified_margin_budget(self, mock_api):
        # Both tokens report the whole pool of 1000, so two orders needing 600 each cannot both be approved.
        self.exchange._trading_pairs = ["BTC-USDT", "BTC-USDC"]
        self._mock_unified_assets(mock_api, self._unified_assets_response(eff_equity="1000", imr="0"))
        self.async_run_with_timeout(self.exchange._update_balances())
        self.assertEqual({"USDT": Decimal("1000"), "USDC": Decimal("1000")}, self.exchange.available_balances)

        candidates = [
            PerpetualOrderCandidate(
                trading_pair=trading_pair, is_maker=True, order_type=OrderType.LIMIT, order_side=TradeType.BUY,
                amount=Decimal("0.006"), price=Decimal("100000"), leverage=Decimal("1"))
            for trading_pair in ("BTC-USDT", "BTC-USDC")
        ]

        approved = self.exchange.budget_checker.adjust_candidates(candidates, all_or_none=True)

        self.assertEqual(Decimal("0.006"), approved[0].amount)
        self.assertEqual(Decimal("0"), approved[1].amount)

    @aioresponses()
    def test_coin_balances_do_not_share_a_budget(self, mock_api):
        self.exchange._trading_pairs = ["BTC-USDT", "BTC-USDC"]
        self.exchange._pooled_margin_tokens = {"USDT", "USDC"}
        self._mock_unified_assets(mock_api, self._unified_assets_response(eff_equity=None))

        self.async_run_with_timeout(self.exchange._update_balances())

        self.assertEqual(set(), self.exchange.pooled_margin_tokens)

    @property
    def expected_latest_price(self):
        return 29904.5

    @property
    def empty_funding_payment_mock_response(self):
        return {
            "code": "00000",
            "msg": "success",
            "requestTime": 1695809161807,
            "data": {
                "list": []
            },
            "endId": "0"
        }

    @property
    def funding_payment_mock_response(self):
        return {
            "code": "00000",
            "msg": "success",
            "requestTime": 1695809161807,
            "data": {
                "list": [
                    {
                        "id": "1",
                        "category": CONSTANTS.USDT_PRODUCT_TYPE,
                        "symbol": self.exchange_trading_pair,
                        "amount": str(self.target_funding_payment_payment_amount),
                        "fee": "0.1",
                        "type": "CONTRACT_MAIN_SETTLE_FEE_USER_OUT",
                        "coin": self.quote_asset,
                        "balance": "232.21",
                        "ts": "1657110053000"
                    }
                ],
                "cursor": "1"
            }
        }

    @property
    def expected_supported_position_modes(self) -> List[PositionMode]:
        return list(CONSTANTS.POSITION_MODE_TYPES.keys())

    @property
    def target_funding_info_next_funding_utc_str(self):
        return self.target_funding_info_next_funding_utc_timestamp * 1e3

    @property
    def target_funding_info_next_funding_utc_str_ws_updated(self):
        return self.target_funding_info_next_funding_utc_timestamp_ws_updated * 1e3

    @property
    def target_funding_payment_timestamp_str(self):
        return self.target_funding_payment_timestamp * 1e3

    @property
    def funding_info_mock_response(self):
        return {
            "data": [{
                "indexPrice": self.target_funding_info_index_price,
                "markPrice": self.target_funding_info_mark_price,
                "nextUpdate": self.target_funding_info_next_funding_utc_str,
                "fundingRate": self.target_funding_info_rate,
            }]
        }

    @property
    def expected_supported_order_types(self):
        return [OrderType.LIMIT, OrderType.LIMIT_MAKER, OrderType.MARKET]

    @property
    def expected_trading_rule(self):
        rule = self.trading_rules_request_mock_response["data"][0]
        collateral_token = rule["supportMarginCoins"][0]

        return TradingRule(
            trading_pair=self.trading_pair,
            min_order_value=Decimal(rule.get("minTradeUSDT", "0")),
            max_order_size=Decimal(rule.get("maxOrderQty", "0")),
            min_order_size=Decimal(rule["minTradeNum"]),
            min_price_increment=Decimal(f"1e-{int(rule['pricePlace'])}"),
            min_base_amount_increment=Decimal(rule["sizeMultiplier"]),
            buy_order_collateral_token=collateral_token,
            sell_order_collateral_token=collateral_token,
        )

    @property
    def expected_logged_error_for_erroneous_trading_rule(self):
        erroneous_rule = self.trading_rules_request_erroneous_mock_response["data"][0]
        return f"Error parsing the trading pair rule: {erroneous_rule}. Skipping."

    @property
    def expected_exchange_order_id(self):
        return "1627293504612"

    @property
    def is_order_fill_http_update_included_in_status_update(self) -> bool:
        return True

    @property
    def is_order_fill_http_update_executed_during_websocket_order_event_processing(self) -> bool:
        return False

    @property
    def expected_partial_fill_price(self) -> Decimal:
        return Decimal("100")

    @property
    def expected_partial_fill_amount(self) -> Decimal:
        return Decimal("10")

    @property
    def expected_fill_fee(self) -> TradeFeeBase:
        return DeductedFromReturnsTradeFee(
            percent_token=self.quote_asset,
            flat_fees=[TokenAmount(token=self.quote_asset, amount=Decimal("0.1"))],
        )

    @property
    def expected_partial_fill_fee(self) -> TradeFeeBase:
        return self.expected_fill_fee

    @property
    def expected_fill_trade_id(self) -> str:
        return "xxxxxxxx-xxxx-xxxx-8b66-c3d2fcd352f6"

    @property
    def latest_trade_hist_timestamp(self) -> int:
        return 1234

    def _expected_valid_trading_pairs(self):
        return [self.trading_pair, "BTC-USD", "BTC-USDC"]

    def _order_trade_side(self, order: InFlightOrder) -> str:
        side = order.trade_type.name.lower()
        return f"{side}_single" if order.position is PositionAction.NIL else order.position.name.lower()

    def _order_channel_event(self, order: InFlightOrder, order_status: str) -> Dict[str, Any]:
        # V3 UTA "order" channel (BitgetUaOrder): order state only.
        return {
            "action": "snapshot",
            "arg": {
                "instType": CONSTANTS.INST_TYPE_UTA,
                "topic": CONSTANTS.WS_ORDERS_ENDPOINT
            },
            "data": [
                {
                    "orderId": order.exchange_order_id or "1640b725-75e9-407d-bea9-aae4fc666d33",
                    "clientOid": order.client_order_id or "",
                    "marginCoin": self.quote_asset,
                    "marginMode": "crossed",
                    "symbol": self.exchange_trading_pair,
                    "side": order.trade_type.name.lower(),
                    "orderType": order.order_type.name.lower(),
                    "qty": str(order.amount),
                    "price": str(order.price),
                    "avgPrice": str(order.price),
                    "cumExecQty": str(order.amount) if order_status == "filled" else "0",
                    "leverage": "20",
                    "posSide": "long",
                    "tradeSide": self._order_trade_side(order),
                    "reduceOnly": "no",
                    "orderStatus": order_status,
                    "createdTime": "1695718781129",
                    "updatedTime": "1695718781146"
                }
            ],
            "ts": 1695718781206
        }

    def _fill_channel_event(self, order: InFlightOrder, exec_qty, exec_price, fee_amount) -> Dict[str, Any]:
        # V3 UTA "fill" channel (BitgetUaUserTrade): execId/execPrice/execQty/execValue/feeDetail.fee.
        return {
            "action": "snapshot",
            "arg": {
                "instType": CONSTANTS.INST_TYPE_UTA,
                "topic": CONSTANTS.WS_FILL_ENDPOINT,
                "symbol": self.exchange_trading_pair
            },
            "data": [
                {
                    "execId": "1111111111",
                    "orderId": order.exchange_order_id or "1640b725-75e9-407d-bea9-aae4fc666d33",
                    "clientOid": order.client_order_id or "",
                    "symbol": self.exchange_trading_pair,
                    "side": order.trade_type.name.lower(),
                    "execPrice": str(exec_price),
                    "execQty": str(exec_qty),
                    "execValue": str(Decimal(str(exec_qty)) * Decimal(str(exec_price))),
                    "tradeSide": self._order_trade_side(order),
                    "feeDetail": [
                        {
                            "feeCoin": self.quote_asset,
                            "fee": str(fee_amount)
                        }
                    ],
                    "createdTime": "1695718781146"
                }
            ],
            "ts": 1695718781206
        }

    def order_event_for_new_order_websocket_update(self, order: InFlightOrder):
        reversed_order_states = {v: k for k, v in CONSTANTS.STATE_TYPES.items()}
        current_state = reversed_order_states[order.current_state] \
            if order.current_state in reversed_order_states else "live"
        return self._order_channel_event(order, current_state)

    def order_event_for_canceled_order_websocket_update(self, order: InFlightOrder):
        return self._order_channel_event(order, "cancelled")

    def order_event_for_partially_canceled_websocket_update(self, order: InFlightOrder):
        return self.order_event_for_canceled_order_websocket_update(order=order)

    def order_event_for_partially_filled_websocket_update(self, order: InFlightOrder):
        return self._order_channel_event(order, "partially_filled")

    def order_event_for_full_fill_websocket_update(self, order: InFlightOrder):
        return self._order_channel_event(order, "filled")

    def trade_event_for_partial_fill_websocket_update(self, order: InFlightOrder):
        return self._fill_channel_event(
            order,
            self.expected_partial_fill_amount,
            self.expected_partial_fill_price,
            self.expected_partial_fill_fee.flat_fees[0].amount,
        )

    def trade_event_for_full_fill_websocket_update(self, order: InFlightOrder):
        return self._fill_channel_event(
            order,
            order.amount,
            order.price,
            self.expected_fill_fee.flat_fees[0].amount,
        )

    def position_event_for_full_fill_websocket_update(
        self,
        order: InFlightOrder,
        unrealized_pnl: float
    ):
        return {
            "action": "snapshot",
            "arg": {
                "instType": CONSTANTS.INST_TYPE_UTA,
                "topic": CONSTANTS.WS_POSITIONS_ENDPOINT
            },
            "data": [
                {
                    "posId": "1",
                    "symbol": self.exchange_trading_pair,
                    "marginCoin": self.quote_asset,
                    "marginSize": str(order.amount),
                    "marginMode": "crossed",
                    "posSide": "short",
                    "holdMode": "hedge_mode",
                    "size": str(order.amount),
                    "available": str(order.amount),
                    "frozen": "0",
                    "avgPrice": str(order.price),
                    "leverage": str(order.leverage),
                    "achievedProfits": "0",
                    "unrealisedPnl": str(unrealized_pnl),
                    "unrealizedPLR": "0",
                    "liquidationPrice": "5788.108475905242",
                    "keepMarginRate": "0.005",
                    "marginRate": "0.004416374196",
                    "cTime": "1695649246169",
                    "breakEvenPrice": "24778.97",
                    "totalFee": "1.45",
                    "deductedFee": "0.388",
                    "markPrice": "2500",
                    "uTime": "1695711602568",
                    "assetMode": "union",
                    "autoMargin": "off"
                }
            ],
            "ts": 1695717430441
        }

    def funding_info_event_for_websocket_update(self):
        return {
            "arg": {
                "topic": CONSTANTS.PUBLIC_WS_TICKER,
                "instType": CONSTANTS.USDT_PRODUCT_TYPE.lower(),
                "symbol": self.exchange_trading_pair
            },
            "data": [
                # V3 UTA ticker push: the symbol lives on the envelope ("arg"), not in the entry.
                {
                    "lastPrice": "27000.5",
                    "bid1Price": "27000",
                    "ask1Price": "27000.5",
                    "bid1Size": "2.71",
                    "ask1Size": "8.76",
                    "openPrice24h": "27000.5",
                    "highPrice24h": "30668.5",
                    "lowPrice24h": "26999.0",
                    "price24hPcnt": "-0.00002",
                    "fundingRate": "0.000010",
                    "nextFundingTime": "1695722400000",
                    "markPrice": "27000.0",
                    "indexPrice": "25702.4",
                    "openInterest": "929.502",
                    "volume24h": "368.900",
                    "turnover24h": "10152429.961",
                    "ts": "1695715383021"
                }
            ],
        }

    def exchange_symbol_for_tokens(self, base_token: str, quote_token: str) -> str:
        return f"{base_token}{quote_token}"

    def create_exchange_instance(self):
        exchange = BitgetPerpetualDerivative(
            bitget_perpetual_api_key=self.api_key,
            bitget_perpetual_secret_key=self.api_secret,
            bitget_perpetual_passphrase=self.passphrase,
            trading_pairs=[self.trading_pair],
        )
        exchange._unified_account = True
        exchange._last_trade_history_timestamp = self.latest_trade_hist_timestamp
        funding_info = FundingInfo(
            trading_pair=self.trading_pair,
            index_price=Decimal(-1),
            mark_price=Decimal(-1),
            next_funding_utc_timestamp=1640001119,
            rate=self.target_funding_payment_funding_rate
        )
        exchange._perpetual_trading._funding_info[self.trading_pair] = funding_info

        return exchange

    def validate_auth_credentials_present(self, request_call: RequestCall):
        request_data = request_call.kwargs["headers"]

        self.assertIn("ACCESS-TIMESTAMP", request_data)
        self.assertIn("ACCESS-KEY", request_data)
        self.assertEqual(self.api_key, request_data["ACCESS-KEY"])
        self.assertIn("ACCESS-SIGN", request_data)

    def validate_order_creation_request(self, order: InFlightOrder, request_call: RequestCall):
        request_data = json.loads(request_call.kwargs["data"])

        # V3 UTA place-order: size -> qty, force -> timeInForce, productType -> category.
        self.assertEqual(order.trade_type.name.lower(), request_data["side"])
        self.assertEqual(self.exchange_trading_pair, request_data["symbol"])
        self.assertEqual(order.amount, Decimal(request_data["qty"]))
        self.assertEqual(CONSTANTS.DEFAULT_TIME_IN_FORCE, request_data["timeInForce"])
        self.assertEqual(order.client_order_id, request_data["clientOid"])

        if self.exchange.position_mode == PositionMode.HEDGE:
            # V3 hedge mode targets a position side (long/short) via posSide instead of tradeSide.
            self.assertIn("posSide", request_data)
            self.assertIn(request_data["posSide"], ["long", "short"])
        else:
            self.assertNotIn("posSide", request_data)

    def validate_order_cancelation_request(self, order: InFlightOrder, request_call: RequestCall):
        request_data = json.loads(request_call.kwargs["data"])
        self.assertEqual({"clientOid": order.client_order_id}, request_data)

    def validate_order_status_request(self, order: InFlightOrder, request_call: RequestCall):
        request_params = request_call.kwargs["params"]
        self.assertEqual(order.exchange_order_id, request_params["orderId"])

    def validate_trades_request(self, order: InFlightOrder, request_call: RequestCall):
        request_params = request_call.kwargs["params"]
        self.assertEqual(order.exchange_order_id, request_params["orderId"])

    def configure_successful_cancelation_response(
            self,
            order: InFlightOrder,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None,
    ) -> str:
        """
        :return: the URL configured for the cancelation
        """
        url = web_utils.private_rest_url(path_url=CONSTANTS.CANCEL_ORDER_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        mock_api.post(regex_url, body=json.dumps(
            self._order_cancelation_request_successful_mock_response(order=order)
        ), callback=callback)

        return url

    def configure_erroneous_cancelation_response(
            self,
            order: InFlightOrder,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None,
    ) -> str:
        url = web_utils.private_rest_url(path_url=CONSTANTS.CANCEL_ORDER_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        mock_api.post(regex_url, body=json.dumps({
            "code": "43026",
            "msg": "Could not find order",
        }), callback=callback)

        return url

    def configure_one_successful_one_erroneous_cancel_all_response(
            self,
            successful_order: InFlightOrder,
            erroneous_order: InFlightOrder,
            mock_api: aioresponses,
    ) -> List[str]:
        """
        :return: a list of all configured URLs for the cancelations
        """
        return [
            self.configure_successful_cancelation_response(
                order=successful_order,
                mock_api=mock_api
            ),
            self.configure_erroneous_cancelation_response(
                order=erroneous_order,
                mock_api=mock_api
            )
        ]

    def configure_order_not_found_error_cancelation_response(
            self, order: InFlightOrder, mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None
    ) -> str:
        url = web_utils.private_rest_url(path_url=CONSTANTS.CANCEL_ORDER_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?"))
        response = {
            "code": "25204",
            "msg": "Order does not exist",
            "requestTime": 1695808949356,
            "data": None
        }
        mock_api.post(regex_url, body=json.dumps(response), status=400, callback=callback)
        return url

    def configure_order_not_found_error_order_status_response(
            self, order: InFlightOrder, mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None
    ) -> List[str]:
        url = web_utils.private_rest_url(path_url=CONSTANTS.ORDER_DETAIL_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        response = {
            "code": "25204",
            "msg": "Order does not exist",
            "requestTime": 1695808949356,
            "data": None
        }
        mock_api.get(regex_url, body=json.dumps(response), status=400, callback=callback)
        return [url]

    def configure_completely_filled_order_status_response(
            self,
            order: InFlightOrder,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None
    ) -> str:
        url = web_utils.private_rest_url(path_url=CONSTANTS.ORDER_DETAIL_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        mock_api.get(regex_url, body=json.dumps(
            self._order_status_request_completely_filled_mock_response(order=order)
        ), callback=callback)

        return url

    def configure_canceled_order_status_response(
            self,
            order: InFlightOrder,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None,
    ) -> str:
        url = web_utils.private_rest_url(path_url=CONSTANTS.ORDER_DETAIL_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        mock_api.get(regex_url, body=json.dumps(
            self._order_status_request_canceled_mock_response(order=order)
        ), callback=callback)

        return url

    def configure_open_order_status_response(
            self,
            order: InFlightOrder,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None,
    ) -> str:
        url = web_utils.private_rest_url(path_url=CONSTANTS.ORDER_DETAIL_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        response = self._order_status_request_open_mock_response(order=order)
        mock_api.get(regex_url, body=json.dumps(response), callback=callback)

        return url

    def configure_http_error_order_status_response(
            self,
            order: InFlightOrder,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None,
    ) -> str:
        url = web_utils.private_rest_url(path_url=CONSTANTS.ORDER_DETAIL_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        mock_api.get(regex_url, status=404, callback=callback)

        return url

    def configure_partially_filled_order_status_response(
            self,
            order: InFlightOrder,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None,
    ) -> str:
        url = web_utils.private_rest_url(path_url=CONSTANTS.ORDER_DETAIL_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        mock_api.get(regex_url, body=json.dumps(
            self._order_status_request_partially_filled_mock_response(order=order)
        ), callback=callback)

        return url

    def configure_partial_cancelled_order_status_response(
            self,
            order: InFlightOrder,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None
    ) -> str:
        return self.configure_canceled_order_status_response(
            order=order,
            mock_api=mock_api,
            callback=callback
        )

    def configure_partial_fill_trade_response(
            self,
            order: InFlightOrder,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None,
    ) -> str:
        url = web_utils.private_rest_url(path_url=CONSTANTS.ORDER_FILLS_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        mock_api.get(regex_url, body=json.dumps(
            self._order_fills_request_partial_fill_mock_response(order=order)
        ), callback=callback)

        return url

    def configure_full_fill_trade_response(
            self,
            order: InFlightOrder,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None,
    ) -> str:
        url = web_utils.private_rest_url(path_url=CONSTANTS.ORDER_FILLS_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        mock_api.get(regex_url, body=json.dumps(
            self._order_fills_request_full_fill_mock_response(order=order)
        ), callback=callback)

        return url

    def configure_erroneous_http_fill_trade_response(
            self,
            order: InFlightOrder,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None,
    ) -> str:
        url = web_utils.private_rest_url(path_url=CONSTANTS.ORDER_FILLS_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        mock_api.get(regex_url, status=400, callback=callback)

        return url

    def configure_successful_set_position_mode(
            self,
            position_mode: PositionMode,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None,
    ):
        url = web_utils.private_rest_url(path_url=CONSTANTS.SET_POSITION_MODE_ENDPOINT)

        mock_api.post(url, body=json.dumps(
            self.set_position_mode_request_mock_response
        ), callback=callback)

        return url

    def configure_failed_set_position_mode(
            self,
            position_mode: PositionMode,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None
    ):
        url = web_utils.private_rest_url(path_url=CONSTANTS.SET_POSITION_MODE_ENDPOINT)
        mock_response = self.set_position_mode_request_mock_response
        mock_response["code"] = CONSTANTS.RET_CODE_PARAMS_ERROR
        mock_response["msg"] = "Some problem"

        mock_api.post(url, body=json.dumps(mock_response), callback=callback)

        return url, f"Error: {mock_response['code']} - {mock_response['msg']}"

    def configure_failed_set_leverage(
            self,
            leverage: PositionMode,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None,
    ) -> Tuple[str, str]:
        url = web_utils.private_rest_url(path_url=CONSTANTS.SET_LEVERAGE_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        mock_response = self.set_leverage_request_mock_response
        mock_response["code"] = CONSTANTS.RET_CODE_PARAMS_ERROR
        mock_response["msg"] = "Some problem"

        mock_api.post(regex_url, body=json.dumps(mock_response), callback=callback)

        return url, f"Error: {mock_response['code']} - {mock_response['msg']}"

    def configure_successful_set_leverage(
            self,
            leverage: int,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None,
    ):
        url = web_utils.private_rest_url(path_url=CONSTANTS.SET_LEVERAGE_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")

        mock_api.post(regex_url, body=json.dumps(
            self.set_leverage_request_mock_response
        ), callback=callback)

        return url

    def configure_all_symbols_response(
            self,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None,
    ) -> List[str]:

        all_urls = []

        url = (f"{web_utils.public_rest_url(path_url=CONSTANTS.PUBLIC_CONTRACTS_ENDPOINT)}"
               f"?category={CONSTANTS.USDT_PRODUCT_TYPE}")
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        response = self.all_symbols_request_mock_response
        mock_api.get(regex_url, body=json.dumps(response))
        all_urls.append(url)

        url = (f"{web_utils.public_rest_url(path_url=CONSTANTS.PUBLIC_CONTRACTS_ENDPOINT)}"
               f"?category={CONSTANTS.USD_PRODUCT_TYPE}")
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        response = self._all_usd_symbols_request_mock_response
        mock_api.get(regex_url, body=json.dumps(response))
        all_urls.append(url)

        url = (f"{web_utils.public_rest_url(path_url=CONSTANTS.PUBLIC_CONTRACTS_ENDPOINT)}"
               f"?category={CONSTANTS.USDC_PRODUCT_TYPE}")
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        response = self._all_usdc_symbols_request_mock_response
        mock_api.get(regex_url, body=json.dumps(response))
        all_urls.append(url)

        return all_urls

    def configure_trading_rules_response(
            self,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None,
    ) -> List[str]:
        return self.configure_all_symbols_response(mock_api=mock_api, callback=callback)

    def configure_erroneous_trading_rules_response(
            self,
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None,
    ) -> List[str]:

        all_urls = []

        url = (f"{web_utils.public_rest_url(path_url=CONSTANTS.PUBLIC_CONTRACTS_ENDPOINT)}"
               f"?category={CONSTANTS.USDT_PRODUCT_TYPE}")
        response = self.trading_rules_request_erroneous_mock_response
        mock_api.get(url, body=json.dumps(response))
        all_urls.append(url)

        url = (f"{web_utils.public_rest_url(path_url=CONSTANTS.PUBLIC_CONTRACTS_ENDPOINT)}"
               f"?category={CONSTANTS.USD_PRODUCT_TYPE}")
        response = {
            "code": "00000",
            "data": [],
            "msg": "success",
            "requestTime": "0"
        }
        mock_api.get(url, body=json.dumps(response))
        all_urls.append(url)

        url = (f"{web_utils.public_rest_url(path_url=CONSTANTS.PUBLIC_CONTRACTS_ENDPOINT)}"
               f"?category={CONSTANTS.USDC_PRODUCT_TYPE}")
        mock_api.get(url, body=json.dumps(response))
        all_urls.append(url)

        return all_urls

    def test_create_order_with_invalid_position_action_raises_value_error(self):
        self._simulate_trading_rules_initialized()

        with self.assertRaises(ValueError) as exception_context:
            asyncio.get_event_loop().run_until_complete(
                self.exchange._create_order(
                    trade_type=TradeType.BUY,
                    order_id="C1",
                    trading_pair=self.trading_pair,
                    amount=Decimal("1"),
                    order_type=OrderType.LIMIT,
                    price=Decimal("46000"),
                    position_action=PositionAction.NIL,
                ),
            )

        self.assertEqual(
            f"Invalid position action {PositionAction.NIL}. Must be one of {[PositionAction.OPEN, PositionAction.CLOSE]}",
            str(exception_context.exception)
        )

    def test_get_buy_and_sell_collateral_tokens(self):
        self._simulate_trading_rules_initialized()

        linear_buy_collateral_token = self.exchange.get_buy_collateral_token(self.trading_pair)
        linear_sell_collateral_token = self.exchange.get_sell_collateral_token(self.trading_pair)

        self.assertEqual(self.quote_asset, linear_buy_collateral_token)
        self.assertEqual(self.quote_asset, linear_sell_collateral_token)

    def test_time_synchronizer_related_reqeust_error_detection(self):
        exception = self.exchange._formatted_error(
            CONSTANTS.RET_CODE_AUTH_TIMESTAMP_ERROR,
            "Request timestamp expired."
        )
        self.assertTrue(self.exchange._is_request_exception_related_to_time_synchronizer(exception))

        exception = self.exchange._formatted_error(
            CONSTANTS.RET_CODES_ORDER_NOT_EXISTS[0],
            "Failed to cancel order because it was not found."
        )
        self.assertFalse(
            self.exchange._is_request_exception_related_to_time_synchronizer(exception)
        )

    def test_user_stream_empty_position_event_removes_current_position(self):
        self.exchange._set_current_timestamp(1640780000)
        leverage = 2
        self.exchange._perpetual_trading.set_leverage(self.trading_pair, leverage)
        self.exchange.start_tracking_order(
            order_id="OID1",
            exchange_order_id="EOID1",
            trading_pair=self.trading_pair,
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            price=Decimal("10000"),
            amount=Decimal("1"),
            position_action=PositionAction.OPEN,
        )
        order = self.exchange.in_flight_orders["OID1"]

        fake_position = Position(
            trading_pair=self.trading_pair,
            position_side=PositionSide.LONG,
            unrealized_pnl=Decimal("0"),
            entry_price=order.price,
            amount=order.amount,
            leverage=Decimal("1")
        )
        self.exchange._perpetual_trading.set_position(self.exchange_trading_pair, fake_position)

        self.assertIn(fake_position, self.exchange._perpetual_trading._account_positions.values())

        position_event = {
            "action": "snapshot",
            "arg": {
                "topic": CONSTANTS.WS_POSITIONS_ENDPOINT,
                "instType": CONSTANTS.INST_TYPE_UTA
            },
            "data": [],
        }

        mock_queue = AsyncMock()
        event_messages = []
        event_messages.append(position_event)
        event_messages.append(asyncio.CancelledError)
        mock_queue.get.side_effect = event_messages
        self.exchange._user_stream_tracker._user_stream = mock_queue

        try:
            self.async_run_with_timeout(self.exchange._user_stream_event_listener())
        except asyncio.CancelledError:
            pass

        self.assertEqual(0, len(self.exchange._perpetual_trading._account_positions))

    def test_user_stream_position_event_sets_position(self):
        self.exchange._set_current_timestamp(1640780000)
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair})
        )
        self.exchange._perpetual_trading.set_leverage(self.trading_pair, 10)

        # V3 UTA position channel: symbol/posSide/avgPrice/size/leverage/unrealisedPnl.
        position_event = {
            "action": "snapshot",
            "arg": {
                "topic": CONSTANTS.WS_POSITIONS_ENDPOINT,
                "instType": CONSTANTS.INST_TYPE_UTA,
            },
            "data": [
                {
                    "symbol": self.exchange_trading_pair,
                    "posSide": "long",
                    "avgPrice": "29000",
                    "size": "3",
                    "leverage": "10",
                    "unrealisedPnl": "12.3",
                }
            ],
        }

        mock_queue = AsyncMock()
        mock_queue.get.side_effect = [position_event, asyncio.CancelledError]
        self.exchange._user_stream_tracker._user_stream = mock_queue

        try:
            self.async_run_with_timeout(self.exchange._user_stream_event_listener())
        except asyncio.CancelledError:
            pass

        positions = self.exchange.account_positions
        self.assertEqual(1, len(positions))
        position = list(positions.values())[0]
        self.assertEqual(self.trading_pair, position.trading_pair)
        self.assertEqual(PositionSide.LONG, position.position_side)
        self.assertEqual(Decimal("29000"), position.entry_price)
        self.assertEqual(Decimal("3"), position.amount)
        self.assertEqual(Decimal("12.3"), position.unrealized_pnl)

    @aioresponses()
    @patch("asyncio.Queue.get")
    def test_listen_for_funding_info_update_updates_funding_info(self, mock_api, mock_queue_get):
        rate_url = web_utils.public_rest_url(CONSTANTS.PUBLIC_FUNDING_RATE_ENDPOINT)
        mark_url = web_utils.public_rest_url(CONSTANTS.PUBLIC_SYMBOL_PRICE_ENDPOINT)
        rate_regex_url = re.compile(f"^{rate_url}".replace(".", r"\.").replace("?", r"\?"))
        mark_regex_url = re.compile(f"^{mark_url}".replace(".", r"\.").replace("?", r"\?"))

        resp = self.funding_info_mock_response
        mock_api.get(rate_regex_url, body=json.dumps(resp))
        mock_api.get(mark_regex_url, body=json.dumps(resp))

        funding_info_event = self.funding_info_event_for_websocket_update()

        event_messages = [funding_info_event, asyncio.CancelledError]
        mock_queue_get.side_effect = event_messages

        try:
            self.async_run_with_timeout(
                self.exchange._listen_for_funding_info())
        except asyncio.CancelledError:
            pass

        self.assertEqual(
            1,
            self.exchange._perpetual_trading.funding_info_stream.qsize()
        )

    @aioresponses()
    @patch("asyncio.Queue.get")
    def test_listen_for_funding_info_update_initializes_funding_info(
        self,
        mock_api,
        mock_queue_get
    ):
        rate_url = web_utils.public_rest_url(CONSTANTS.PUBLIC_FUNDING_RATE_ENDPOINT)
        mark_url = web_utils.public_rest_url(CONSTANTS.PUBLIC_SYMBOL_PRICE_ENDPOINT)
        rate_regex_url = re.compile(f"^{rate_url}".replace(".", r"\.").replace("?", r"\?"))
        mark_regex_url = re.compile(f"^{mark_url}".replace(".", r"\.").replace("?", r"\?"))

        resp = self.funding_info_mock_response
        mock_api.get(rate_regex_url, body=json.dumps(resp))
        mock_api.get(mark_regex_url, body=json.dumps(resp))

        event_messages = [asyncio.CancelledError]
        mock_queue_get.side_effect = event_messages

        try:
            self.async_run_with_timeout(self.exchange._listen_for_funding_info())
        except asyncio.CancelledError:
            pass

        funding_info: FundingInfo = self.exchange.get_funding_info(self.trading_pair)

        self.assertEqual(self.trading_pair, funding_info.trading_pair)
        self.assertEqual(self.target_funding_info_index_price, funding_info.index_price)
        self.assertEqual(self.target_funding_info_mark_price, funding_info.mark_price)
        self.assertEqual(
            self.target_funding_info_next_funding_utc_timestamp,
            funding_info.next_funding_utc_timestamp
        )
        self.assertEqual(self.target_funding_info_rate, funding_info.rate)

    def test_product_type_associated_to_trading_pair(self):
        self.exchange._set_trading_pair_symbol_map(
            bidict({
                self.exchange_trading_pair: self.trading_pair,
                "ETHPERP": "ETH-USDC",
            })
        )

        product_type = self.async_run_with_timeout(
            self.exchange.product_type_associated_to_trading_pair(self.trading_pair))

        self.assertEqual(CONSTANTS.USDT_PRODUCT_TYPE, product_type)

        product_type = self.async_run_with_timeout(
            self.exchange.product_type_associated_to_trading_pair("ETH-USDC")
        )

        self.assertEqual(CONSTANTS.USDC_PRODUCT_TYPE, product_type)

        product_type = self.async_run_with_timeout(
            self.exchange.product_type_associated_to_trading_pair("XMR-ETH")
        )

        self.assertEqual(CONSTANTS.USD_PRODUCT_TYPE, product_type)

    @aioresponses()
    def test_update_positions_reads_paginated_data_list(self, mock_api):
        # V3 current-position wraps the rows in a paginated object (data.list).
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair})
        )
        url = web_utils.private_rest_url(CONSTANTS.ALL_POSITIONS_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?"))
        response = {
            "code": "00000",
            "msg": "success",
            "requestTime": 1695807725658,
            "data": {
                "list": [
                    {
                        "symbol": self.exchange_trading_pair,
                        "posSide": "long",
                        "unrealisedPnl": "15.5",
                        "avgPrice": "29000",
                        "total": "2",
                        "leverage": "10",
                    }
                ],
                "cursor": "1",
            },
        }
        mock_api.get(regex_url, body=json.dumps(response))

        self.async_run_with_timeout(self.exchange._update_positions())

        positions = self.exchange.account_positions
        self.assertEqual(1, len(positions))
        position = list(positions.values())[0]
        self.assertEqual(self.trading_pair, position.trading_pair)
        self.assertEqual(PositionSide.LONG, position.position_side)
        self.assertEqual(Decimal("15.5"), position.unrealized_pnl)
        self.assertEqual(Decimal("29000"), position.entry_price)
        self.assertEqual(Decimal("2"), position.amount)
        self.assertEqual(Decimal("10"), position.leverage)

    @aioresponses()
    def test_update_positions_handles_null_list(self, mock_api):
        # With no open positions V3 returns data.list = null; this must not raise.
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair})
        )
        url = web_utils.private_rest_url(CONSTANTS.ALL_POSITIONS_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?"))
        response = {
            "code": "00000",
            "msg": "success",
            "requestTime": 1695807725658,
            "data": {"list": None, "cursor": ""},
        }
        mock_api.get(regex_url, body=json.dumps(response))

        self.async_run_with_timeout(self.exchange._update_positions())

        self.assertEqual(0, len(self.exchange.account_positions))

    def test_process_order_event_new_status_sets_open(self):
        # V3 order channel reports a freshly-accepted order with orderStatus "new".
        self.exchange._set_current_timestamp(1640780000)
        self.exchange._perpetual_trading.set_leverage(self.trading_pair, 2)
        self.exchange.start_tracking_order(
            order_id="OID-NEW",
            exchange_order_id="EX-NEW",
            trading_pair=self.trading_pair,
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            price=Decimal("1.05"),
            amount=Decimal("9"),
            position_action=PositionAction.OPEN,
        )
        self.exchange._process_order_event_message(
            {"orderStatus": "new", "clientOid": "OID-NEW", "orderId": "EX-NEW"}
        )
        self.assertTrue(self.exchange.in_flight_orders["OID-NEW"].is_open)

    def test_parse_trade_update_uses_exec_time_for_ws_fill(self):
        # The V3 "fill" websocket channel carries execTime (no createdTime).
        self.exchange._set_current_timestamp(1640780000)
        self.exchange._perpetual_trading.set_leverage(self.trading_pair, 2)
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair})
        )
        self.exchange.start_tracking_order(
            order_id="OID-EXEC",
            exchange_order_id="EX-EXEC",
            trading_pair=self.trading_pair,
            order_type=OrderType.MARKET,
            trade_type=TradeType.BUY,
            price=Decimal("1.05"),
            amount=Decimal("9"),
            position_action=PositionAction.OPEN,
        )
        order = self.exchange.in_flight_orders["OID-EXEC"]
        trade_msg = {
            "execId": "T1",
            "orderId": "EX-EXEC",
            "clientOid": "OID-EXEC",
            "symbol": self.exchange_trading_pair,
            "side": "buy",
            "execPrice": "1.056",
            "execQty": "9",
            "tradeSide": "open",
            "feeDetail": [{"feeCoin": self.quote_asset, "fee": "0.01"}],
            "execTime": "1695718781146",
            "updatedTime": "1695718781150",
        }
        trade_update = self.exchange._parse_trade_update(trade_msg=trade_msg, tracked_order=order)
        self.assertEqual("T1", trade_update.trade_id)
        self.assertEqual(int("1695718781146") * 1e-3, trade_update.fill_timestamp)
        self.assertEqual(Decimal("9"), trade_update.fill_base_amount)

    @aioresponses()
    def test_create_limit_maker_order_sends_post_only(self, mock_api):
        self._simulate_trading_rules_initialized()
        self.exchange._set_current_timestamp(1640780000)
        request_sent_event = asyncio.Event()

        url = self.order_creation_url
        mock_api.post(
            url,
            body=json.dumps(self.order_creation_request_successful_mock_response),
            callback=lambda *args, **kwargs: request_sent_event.set(),
        )

        order_id = self.place_buy_order(order_type=OrderType.LIMIT_MAKER)
        self.async_run_with_timeout(request_sent_event.wait())

        self.assertIn(order_id, self.exchange.in_flight_orders)
        request_data = json.loads(self._all_executed_requests(mock_api, url)[0].kwargs["data"])
        self.assertEqual("limit", request_data["orderType"])
        self.assertEqual(CONSTANTS.POST_ONLY_TIME_IN_FORCE, request_data["timeInForce"])

    @aioresponses()
    def test_update_trading_fees(self, mock_api):
        """
        Fees come from the private fee-rate endpoint, which reports the account's own VIP/BGB
        adjusted rate. The instruments endpoint is public and only ever returns the base rate.
        """
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair})
        )

        url = web_utils.private_rest_url(CONSTANTS.FEE_RATE_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        mock_api.get(regex_url, body=json.dumps({
            "code": "00000",
            "msg": "success",
            "requestTime": 1751972326323,
            "data": {"makerFeeRate": "0.00012", "takerFeeRate": "0.00042"},
        }))

        self.async_run_with_timeout(self.exchange._update_trading_fees())

        request_params = self._all_executed_requests(mock_api, url)[0].kwargs["params"]
        self.assertEqual(CONSTANTS.USDT_PRODUCT_TYPE, request_params["category"])
        self.assertEqual(self.exchange_trading_pair, request_params["symbol"])

        self.assertEqual(
            TradeFeeSchema(
                maker_percent_fee_decimal=Decimal("0.00012"),
                taker_percent_fee_decimal=Decimal("0.00042"),
                buy_percent_fee_deducted_from_returns=True,
            ),
            self.exchange._trading_fees[self.trading_pair],
        )

    @aioresponses()
    def test_update_trading_fees_falls_back_when_the_endpoint_fails(self, mock_api):
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair})
        )
        url = web_utils.private_rest_url(CONSTANTS.FEE_RATE_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        mock_api.get(regex_url, status=500, body=json.dumps({"code": "40000", "msg": "boom"}))

        # A failing fee lookup must not take the polling loop down; _get_fee then falls back to
        # the default schema for that pair.
        self.async_run_with_timeout(self.exchange._update_trading_fees())

        self.assertNotIn(self.trading_pair, self.exchange._trading_fees)

    def test_collateral_token_balance_updated_when_processing_order_creation_update(self):
        self.exchange._set_current_timestamp(1640780000)
        self.exchange._account_balances[self.quote_asset] = Decimal("10000")
        self.exchange._account_available_balances[self.quote_asset] = Decimal("10000")

        order = InFlightOrder(
            exchange_order_id="12345",
            client_order_id="67890",
            trading_pair=self.trading_pair,
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            price=Decimal("1000"),
            amount=Decimal("1"),
            position=PositionAction.OPEN,
            creation_timestamp=1664807277548,
            initial_state=OrderState.OPEN
        )

        mock_response = self.order_event_for_new_order_websocket_update(order)
        mock_response["data"][0]["leverage"] = "1"

        mock_queue = AsyncMock()
        mock_queue.get.side_effect = [mock_response, asyncio.CancelledError]
        self.exchange._user_stream_tracker._user_stream = mock_queue

        try:
            self.async_run_with_timeout(self.exchange._user_stream_event_listener())
        except asyncio.CancelledError:
            pass

        self.assertEqual(Decimal("9000"), self.exchange.available_balances[self.quote_asset])
        self.assertEqual(Decimal("10000"), self.exchange.get_balance(self.quote_asset))

    def test_an_order_event_moves_every_pooled_margin_token(self):
        """
        With USDT and USDC pairs traded, the UTA margin pool is reported in full under both tokens, so an
        order opened against it has to lower both. Otherwise the budget checker approves USDC orders
        against margin a USDT order already holds, until the next balance poll.
        """
        self.exchange._set_current_timestamp(1640780000)
        pooled_tokens = {self.quote_asset, "USDC"}
        self.exchange._pooled_margin_tokens = pooled_tokens
        for token in pooled_tokens:
            self.exchange._account_balances[token] = Decimal("10000")
            self.exchange._account_available_balances[token] = Decimal("10000")

        order = InFlightOrder(
            exchange_order_id="12345",
            client_order_id="67890",
            trading_pair=self.trading_pair,
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            price=Decimal("1000"),
            amount=Decimal("1"),
            position=PositionAction.OPEN,
            creation_timestamp=1664807277548,
            initial_state=OrderState.OPEN
        )
        mock_response = self.order_event_for_new_order_websocket_update(order)
        mock_response["data"][0]["leverage"] = "1"

        mock_queue = AsyncMock()
        mock_queue.get.side_effect = [mock_response, asyncio.CancelledError]
        self.exchange._user_stream_tracker._user_stream = mock_queue

        try:
            self.async_run_with_timeout(self.exchange._user_stream_event_listener())
        except asyncio.CancelledError:
            pass

        for token in pooled_tokens:
            self.assertEqual(Decimal("9000"), self.exchange.available_balances[token])
            self.assertEqual(Decimal("10000"), self.exchange.get_balance(token))

    def test_collateral_token_balance_updated_when_processing_order_cancelation_update(self):
        self.exchange._set_current_timestamp(1640780000)
        self.exchange._account_balances[self.quote_asset] = Decimal("10000")
        self.exchange._account_available_balances[self.quote_asset] = Decimal("9000")

        order = InFlightOrder(
            exchange_order_id="12345",
            client_order_id="67890",
            trading_pair=self.trading_pair,
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            price=Decimal("1000"),
            amount=Decimal("1"),
            position=PositionAction.OPEN,
            creation_timestamp=1664807277548,
            initial_state=OrderState.CANCELED
        )

        mock_response = self.order_event_for_new_order_websocket_update(order)
        mock_response["data"][0]["leverage"] = "1"

        mock_queue = AsyncMock()
        mock_queue.get.side_effect = [mock_response, asyncio.CancelledError]
        self.exchange._user_stream_tracker._user_stream = mock_queue

        try:
            self.async_run_with_timeout(self.exchange._user_stream_event_listener())
        except asyncio.CancelledError:
            pass

        self.assertEqual(Decimal("10000"), self.exchange.available_balances[self.quote_asset])
        self.assertEqual(Decimal("10000"), self.exchange.get_balance(self.quote_asset))

    def test_collateral_token_balance_updated_when_processing_order_creation_update_considering_leverage(
        self
    ):
        self.exchange._set_current_timestamp(1640780000)
        self.exchange._account_balances[self.quote_asset] = Decimal("10000")
        self.exchange._account_available_balances[self.quote_asset] = Decimal("10000")

        order = InFlightOrder(
            exchange_order_id="12345",
            client_order_id="67890",
            trading_pair=self.trading_pair,
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            price=Decimal("1000"),
            amount=Decimal("1"),
            position=PositionAction.OPEN,
            creation_timestamp=1664807277548,
            initial_state=OrderState.OPEN
        )

        mock_response = self.order_event_for_new_order_websocket_update(order)
        mock_response["data"][0]["leverage"] = "10"

        mock_queue = AsyncMock()
        mock_queue.get.side_effect = [mock_response, asyncio.CancelledError]
        self.exchange._user_stream_tracker._user_stream = mock_queue

        try:
            self.async_run_with_timeout(self.exchange._user_stream_event_listener())
        except asyncio.CancelledError:
            pass

        self.assertEqual(Decimal("9900"), self.exchange.available_balances[self.quote_asset])
        self.assertEqual(Decimal("10000"), self.exchange.get_balance(self.quote_asset))

    def test_collateral_token_balance_not_updated_for_order_creation_event_to_not_open_position(
        self
    ):
        self.exchange._set_current_timestamp(1640780000)
        self.exchange._account_balances[self.quote_asset] = Decimal("10000")
        self.exchange._account_available_balances[self.quote_asset] = Decimal("10000")

        order = InFlightOrder(
            exchange_order_id="12345",
            client_order_id="67890",
            trading_pair=self.trading_pair,
            order_type=OrderType.LIMIT,
            trade_type=TradeType.SELL,
            price=Decimal("1000"),
            amount=Decimal("1"),
            position=PositionAction.CLOSE,
            creation_timestamp=1664807277548,
            initial_state=OrderState.OPEN
        )

        mock_response = self.order_event_for_new_order_websocket_update(order)
        mock_response["data"][0]["leverage"] = "1"

        mock_queue = AsyncMock()
        mock_queue.get.side_effect = [mock_response, asyncio.CancelledError]
        self.exchange._user_stream_tracker._user_stream = mock_queue

        try:
            self.async_run_with_timeout(self.exchange._user_stream_event_listener())
        except asyncio.CancelledError:
            pass

        self.assertEqual(Decimal("10000"), self.exchange.available_balances[self.quote_asset])
        self.assertEqual(Decimal("10000"), self.exchange.get_balance(self.quote_asset))

    def test_order_not_found_v3_code_recognized(self):
        # V3 UTA returns 25204 "Order does not exist" when cancelling/querying an order that is
        # unknown or already filled/cancelled; it must be recognised as order-not-found so the base
        # connector handles it gracefully instead of logging a hard error.
        exception = IOError(
            "Error executing request POST https://api.bitget.com/api/v3/trade/cancel-order. "
            'HTTP status is 400. Error: {"code":"25204","msg":"Order does not exist",'
            '"requestTime":1783017943282,"data":null}'
        )
        self.assertTrue(self.exchange._is_order_not_found_during_cancelation_error(exception))
        self.assertTrue(self.exchange._is_order_not_found_during_status_update_error(exception))

    def test_unknown_path_404_is_not_order_not_found(self):
        # Bitget's 404 means the route is wrong; reading it as a missing order would retire live orders.
        exception = IOError(
            "Error executing request POST https://api.bitget.com/api/v3/trade/cancel-order. "
            'HTTP status is 404. Error: {"code":"40404","msg":"Request URL NOT FOUND",'
            '"requestTime":1783017943282,"data":null}'
        )
        self.assertFalse(self.exchange._is_order_not_found_during_cancelation_error(exception))
        self.assertFalse(self.exchange._is_order_not_found_during_status_update_error(exception))

    def _order_cancelation_request_successful_mock_response(self, order: InFlightOrder) -> Any:
        return {
            "code": "00000",
            "data": {
                "orderId": self.expected_exchange_order_id,
                "clientOid": str(order.client_order_id)
            },
            "msg": "success",
            "requestTime": 1627293504612
        }

    def _order_status_request_completely_filled_mock_response(self, order: InFlightOrder) -> Any:
        return {
            "code": "00000",
            "msg": "success",
            "requestTime": 1695823012595,
            "data": {
                "symbol": self.exchange_trading_pair,
                "size": str(order.amount),
                "orderId": str(order.exchange_order_id),
                "clientOid": str(order.client_order_id),
                "baseVolume": str(order.amount),
                "priceAvg": str(order.price),
                "fee": str(self.expected_fill_fee.flat_fees[0].amount),
                "price": str(order.price),
                "state": "filled",
                "side": order.trade_type.name.lower(),
                "force": "gtc",
                "totalProfits": "2112",
                "posSide": "long",
                "marginCoin": self.quote_asset,
                "presetStopSurplusPrice": "1910",
                "presetStopSurplusType": "fill_price",
                "presetStopSurplusExecutePrice": "1911",
                "presetStopLossPrice": "1890",
                "presetStopLossType": "fill_price",
                "presetStopLossExecutePrice": "1989",
                "quoteVolume": str(order.amount),
                "orderType": "limit",
                "leverage": "20",
                "marginMode": "cross",
                "reduceOnly": "yes",
                "enterPointSource": "api",
                "tradeSide": "buy_single",
                "posMode": "one_way_mode",
                "orderSource": "normal",
                "cancelReason": "",
                "cTime": "1627300098776",
                "uTime": "1627300098776"
            }
        }

    def _order_status_request_canceled_mock_response(self, order: InFlightOrder) -> Any:
        resp = self._order_status_request_completely_filled_mock_response(order)
        resp["data"]["state"] = "cancelled"
        resp["data"]["priceAvg"] = "0"
        return resp

    def _order_status_request_open_mock_response(self, order: InFlightOrder) -> Any:
        resp = self._order_status_request_completely_filled_mock_response(order)
        resp["data"]["state"] = "live"
        resp["data"]["priceAvg"] = "0"
        return resp

    def _order_status_request_partially_filled_mock_response(self, order: InFlightOrder) -> Any:
        resp = self._order_status_request_completely_filled_mock_response(order)
        resp["data"]["state"] = "partially_filled"
        resp["data"]["priceAvg"] = str(self.expected_partial_fill_price)
        return resp

    def _order_fills_request_partial_fill_mock_response(self, order: InFlightOrder):
        fee_amount = str(self.expected_partial_fill_fee.flat_fees[0].amount)

        return {
            "code": "00000",
            "data": {
                "list": [
                    {
                        "tradeId": self.expected_fill_trade_id,
                        "symbol": self.exchange_trading_pair,
                        "orderId": order.exchange_order_id,
                        "price": str(self.expected_partial_fill_price),
                        "baseVolume": "10",
                        "feeDetail": [
                            {
                                "deduction": "no",
                                "feeCoin": self.quote_asset,
                                "totalDeductionFee": fee_amount,
                                "totalFee": fee_amount
                            }
                        ],
                        "side": "buy",
                        "quoteVolume": str(self.expected_partial_fill_amount),
                        "profit": "102",
                        "enterPointSource": "api",
                        "tradeSide": "close",
                        "posMode": "hedge_mode",
                        "tradeScope": "taker",
                        "cTime": "1627293509612"
                    }
                ],
                "endId": "123"
            },
            "msg": "success",
            "requestTime": 1627293504612
        }

    def _order_fills_request_full_fill_mock_response(self, order: InFlightOrder):
        fee_amount = str(self.expected_fill_fee.flat_fees[0].amount)

        return {
            "code": "00000",
            "data": {
                "list": [
                    {
                        "tradeId": self.expected_fill_trade_id,
                        "symbol": self.exchange_trading_pair,
                        "orderId": order.exchange_order_id,
                        "price": str(order.price),
                        "baseVolume": "1",
                        "feeDetail": [
                            {
                                "deduction": "no",
                                "feeCoin": self.quote_asset,
                                "totalDeductionFee": fee_amount,
                                "totalFee": fee_amount
                            }
                        ],
                        "side": "buy",
                        "quoteVolume": str(order.amount),
                        "profit": "102",
                        "enterPointSource": "api",
                        "tradeSide": "close",
                        "posMode": "hedge_mode",
                        "tradeScope": "taker",
                        "cTime": "1627293509612"
                    }
                ],
                "endId": "123"
            },
            "msg": "success",
            "requestTime": 1627293504612
        }

    def _configure_balance_response(
            self,
            response: Dict[str, Any],
            mock_api: aioresponses,
            callback: Optional[Callable] = lambda *args, **kwargs: None,
    ) -> str:

        return_url = super()._configure_balance_response(
            response=response,
            mock_api=mock_api,
            callback=callback
        )

        url = self.balance_url + f"?productType={CONSTANTS.USD_PRODUCT_TYPE}"
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        response = {
            "code": "00000",
            "data": [],
            "msg": "success",
            "requestTime": 1630901215622
        }
        mock_api.get(regex_url, body=json.dumps(response))

        url = self.balance_url + f"?productType={CONSTANTS.USDC_PRODUCT_TYPE}"
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        mock_api.get(regex_url, body=json.dumps(response))

        return return_url

    @aioresponses()
    async def test_user_stream_update_for_order_full_fill(self, mock_api):
        self.exchange._set_current_timestamp(1640780000)
        self.exchange.start_tracking_order(
            order_id=self.client_order_id_prefix + "1",
            exchange_order_id=str(self.expected_exchange_order_id),
            trading_pair=self.trading_pair,
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            price=Decimal("10000"),
            amount=Decimal("1"),
        )
        order = self.exchange.in_flight_orders[self.client_order_id_prefix + "1"]

        order_event = self.order_event_for_full_fill_websocket_update(order=order)
        trade_event = self.trade_event_for_full_fill_websocket_update(order=order)

        mock_queue = AsyncMock()
        event_messages = []
        if trade_event:
            event_messages.append(trade_event)
        if order_event:
            event_messages.append(order_event)
        event_messages.append(asyncio.CancelledError)
        mock_queue.get.side_effect = event_messages
        self.exchange._user_stream_tracker._user_stream = mock_queue

        if self.is_order_fill_http_update_executed_during_websocket_order_event_processing:
            self.configure_full_fill_trade_response(
                order=order,
                mock_api=mock_api)

        try:
            await (self.exchange._user_stream_event_listener())
        except asyncio.CancelledError:
            pass
        # Execute one more synchronization to ensure the async task that processes the update is finished
        await (order.wait_until_completely_filled())
        await asyncio.sleep(0.1)

        fill_event: OrderFilledEvent = self.order_filled_logger.event_log[0]
        self.assertEqual(self.exchange.current_timestamp, fill_event.timestamp)
        self.assertEqual(order.client_order_id, fill_event.order_id)
        self.assertEqual(order.trading_pair, fill_event.trading_pair)
        self.assertEqual(order.trade_type, fill_event.trade_type)
        self.assertEqual(order.order_type, fill_event.order_type)
        self.assertEqual(order.price, fill_event.price)
        self.assertEqual(order.amount, fill_event.amount)
        expected_fee = DeductedFromReturnsTradeFee(
            percent_token=self.quote_asset,
            flat_fees=[TokenAmount(token=self.quote_asset, amount=Decimal("0.1"))],
        )
        self.assertEqual(expected_fee, fill_event.trade_fee)

        buy_event: BuyOrderCompletedEvent = self.buy_order_completed_logger.event_log[0]
        self.assertEqual(self.exchange.current_timestamp, buy_event.timestamp)
        self.assertEqual(order.client_order_id, buy_event.order_id)
        self.assertEqual(order.base_asset, buy_event.base_asset)
        self.assertEqual(order.quote_asset, buy_event.quote_asset)
        self.assertEqual(order.amount, buy_event.base_asset_amount)
        self.assertEqual(order.amount * fill_event.price, buy_event.quote_asset_amount)
        self.assertEqual(order.order_type, buy_event.order_type)
        self.assertEqual(order.exchange_order_id, buy_event.exchange_order_id)
        self.assertNotIn(order.client_order_id, self.exchange.in_flight_orders)
        self.assertTrue(order.is_filled)
        self.assertTrue(order.is_done)

        self.assertTrue(
            self.is_logged(
                "INFO",
                f"BUY order {order.client_order_id} completely filled."
            )
        )

    @aioresponses()
    async def test_lost_order_user_stream_full_fill_events_are_processed(self, mock_api):
        self.exchange._set_current_timestamp(1640780000)
        self.exchange.start_tracking_order(
            order_id=self.client_order_id_prefix + "1",
            exchange_order_id=str(self.expected_exchange_order_id),
            trading_pair=self.trading_pair,
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            price=Decimal("10000"),
            amount=Decimal("1"),
        )
        order = self.exchange.in_flight_orders[self.client_order_id_prefix + "1"]

        for _ in range(self.exchange._order_tracker._lost_order_count_limit + 1):
            await (
                self.exchange._order_tracker.process_order_not_found(client_order_id=order.client_order_id))

        self.assertNotIn(order.client_order_id, self.exchange.in_flight_orders)

        order_event = self.order_event_for_full_fill_websocket_update(order=order)
        trade_event = self.trade_event_for_full_fill_websocket_update(order=order)

        mock_queue = AsyncMock()
        event_messages = []
        if trade_event:
            event_messages.append(trade_event)
        if order_event:
            event_messages.append(order_event)
        event_messages.append(asyncio.CancelledError)
        mock_queue.get.side_effect = event_messages
        self.exchange._user_stream_tracker._user_stream = mock_queue

        if self.is_order_fill_http_update_executed_during_websocket_order_event_processing:
            self.configure_full_fill_trade_response(
                order=order,
                mock_api=mock_api)

        try:
            await (self.exchange._user_stream_event_listener())
        except asyncio.CancelledError:
            pass
        # Execute one more synchronization to ensure the async task that processes the update is finished
        await (order.wait_until_completely_filled())
        await asyncio.sleep(0.1)

        fill_event: OrderFilledEvent = self.order_filled_logger.event_log[0]
        self.assertEqual(self.exchange.current_timestamp, fill_event.timestamp)
        self.assertEqual(order.client_order_id, fill_event.order_id)
        self.assertEqual(order.trading_pair, fill_event.trading_pair)
        self.assertEqual(order.trade_type, fill_event.trade_type)
        self.assertEqual(order.order_type, fill_event.order_type)
        self.assertEqual(order.price, fill_event.price)
        self.assertEqual(order.amount, fill_event.amount)
        expected_fee = DeductedFromReturnsTradeFee(
            percent_token=self.quote_asset,
            flat_fees=[TokenAmount(token=self.quote_asset, amount=Decimal("0.1"))],
        )
        self.assertEqual(expected_fee, fill_event.trade_fee)

        self.assertEqual(0, len(self.buy_order_completed_logger.event_log))
        self.assertNotIn(order.client_order_id, self.exchange.in_flight_orders)
        self.assertNotIn(order.client_order_id, self.exchange._order_tracker.lost_orders)
        self.assertTrue(order.is_filled)
        self.assertTrue(order.is_failure)

    def _simulate_trading_rules_initialized(self):
        rule = self.trading_rules_request_mock_response["data"][0]
        self.exchange._initialize_trading_pair_symbols_from_exchange_info([rule])
        collateral_token = rule["supportMarginCoins"][0]

        self.exchange._trading_rules = {
            self.trading_pair: TradingRule(
                trading_pair=self.trading_pair,
                min_order_value=Decimal(rule.get("minTradeUSDT", "0")),
                max_order_size=Decimal(rule.get("maxOrderQty", "0")),
                min_order_size=Decimal(rule["minTradeNum"]),
                min_price_increment=Decimal(f"1e-{int(rule['pricePlace'])}"),
                min_base_amount_increment=Decimal(rule["sizeMultiplier"]),
                buy_order_collateral_token=collateral_token,
                sell_order_collateral_token=collateral_token,
            ),
        }

        return self.exchange._trading_rules

    @aioresponses()
    def test_hedge_mode_close_targets_the_position_being_closed(self, mock_api):
        # A SELL with PositionAction.CLOSE closes the LONG: the order side must stay "sell" and
        # posSide must name the long position, otherwise the order opens/reduces the short and
        # leaves the intended long untouched.
        self._simulate_trading_rules_initialized()
        self.exchange._set_current_timestamp(1640780000)
        self.exchange._perpetual_trading.set_position_mode(PositionMode.HEDGE)
        request_sent_event = asyncio.Event()

        url = self.order_creation_url
        mock_api.post(
            url,
            body=json.dumps(self.order_creation_request_successful_mock_response),
            callback=lambda *args, **kwargs: request_sent_event.set(),
        )

        self.place_sell_order(position_action=PositionAction.CLOSE)
        self.async_run_with_timeout(request_sent_event.wait())

        request_data = json.loads(self._all_executed_requests(mock_api, url)[0].kwargs["data"])
        self.assertEqual("sell", request_data["side"])
        self.assertEqual("long", request_data["posSide"])
        # Bitget rejects posSide and reduceOnly together (25238); posSide alone makes it a close.
        self.assertNotIn("reduceOnly", request_data)

    @aioresponses()
    def test_hedge_mode_close_of_short_targets_short_position(self, mock_api):
        # The mirror case: a BUY with PositionAction.CLOSE closes the SHORT.
        self._simulate_trading_rules_initialized()
        self.exchange._set_current_timestamp(1640780000)
        self.exchange._perpetual_trading.set_position_mode(PositionMode.HEDGE)
        request_sent_event = asyncio.Event()

        url = self.order_creation_url
        mock_api.post(
            url,
            body=json.dumps(self.order_creation_request_successful_mock_response),
            callback=lambda *args, **kwargs: request_sent_event.set(),
        )

        self.place_buy_order(position_action=PositionAction.CLOSE)
        self.async_run_with_timeout(request_sent_event.wait())

        request_data = json.loads(self._all_executed_requests(mock_api, url)[0].kwargs["data"])
        self.assertEqual("buy", request_data["side"])
        self.assertEqual("short", request_data["posSide"])
        self.assertNotIn("reduceOnly", request_data)

    @aioresponses()
    def test_hedge_mode_open_keeps_side_and_position_side_aligned(self, mock_api):
        self._simulate_trading_rules_initialized()
        self.exchange._set_current_timestamp(1640780000)
        self.exchange._perpetual_trading.set_position_mode(PositionMode.HEDGE)
        request_sent_event = asyncio.Event()

        url = self.order_creation_url
        mock_api.post(
            url,
            body=json.dumps(self.order_creation_request_successful_mock_response),
            callback=lambda *args, **kwargs: request_sent_event.set(),
        )

        self.place_buy_order(position_action=PositionAction.OPEN)
        self.async_run_with_timeout(request_sent_event.wait())

        request_data = json.loads(self._all_executed_requests(mock_api, url)[0].kwargs["data"])
        self.assertEqual("buy", request_data["side"])
        self.assertEqual("long", request_data["posSide"])
        self.assertNotIn("reduceOnly", request_data)

    @aioresponses()
    def test_update_positions_removes_position_missing_from_the_response(self, mock_api):
        # A closed position drops out of the V3 current-position list entirely instead of being
        # returned with a zero size, so an empty poll must clear the stale position.
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair})
        )
        pos_key = self.exchange._perpetual_trading.position_key(
            self.trading_pair, PositionSide.LONG
        )
        self.exchange._perpetual_trading.set_position(
            pos_key,
            Position(
                trading_pair=self.trading_pair,
                position_side=PositionSide.LONG,
                unrealized_pnl=Decimal("1"),
                entry_price=Decimal("29000"),
                amount=Decimal("2"),
                leverage=Decimal("10"),
            ),
        )
        self.assertEqual(1, len(self.exchange.account_positions))

        url = web_utils.private_rest_url(CONSTANTS.ALL_POSITIONS_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?"))
        mock_api.get(
            regex_url,
            body=json.dumps({
                "code": "00000",
                "msg": "success",
                "requestTime": 1695807725658,
                "data": {"list": None, "cursor": ""},
            }),
        )

        self.async_run_with_timeout(self.exchange._update_positions())

        self.assertEqual(0, len(self.exchange.account_positions))

    def test_format_trading_rules_from_v3_instrument_payload(self):
        """
        The shared symbol mocks still use the V2 field names, so the V3 branches of
        _format_trading_rules were never exercised. This pins them against the field set the
        live /api/v3/market/instruments endpoint actually returns.
        """
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair})
        )
        instrument = {
            "symbol": self.exchange_trading_pair,
            "category": CONSTANTS.USDT_PRODUCT_TYPE,
            "baseCoin": self.base_asset,
            "quoteCoin": self.quote_asset,
            "minOrderQty": "0.0001",
            "maxOrderQty": "1200",
            "pricePrecision": "1",
            "quantityPrecision": "4",
            # The live futures payload really does return an empty quotePrecision.
            "quotePrecision": "",
            "minOrderAmount": "5",
            "status": "online",
            "deliveryPeriod": "",
            "type": "perpetual",
        }

        rules = self.async_run_with_timeout(self.exchange._format_trading_rules([instrument]))

        self.assertEqual(1, len(rules))
        rule = rules[0]
        self.assertEqual(Decimal("0.0001"), rule.min_order_size)
        self.assertEqual(Decimal("1200"), rule.max_order_size)
        self.assertEqual(Decimal("5"), rule.min_order_value)
        self.assertEqual(Decimal("0.1"), rule.min_price_increment)
        self.assertEqual(Decimal("0.0001"), rule.min_base_amount_increment)
        # USDT-margined: the collateral is the quote coin.
        self.assertEqual(self.quote_asset, rule.buy_order_collateral_token)
        self.assertEqual(self.quote_asset, rule.sell_order_collateral_token)

    def _v3_instrument(self, **overrides):
        instrument = {
            "symbol": self.exchange_trading_pair,
            "category": CONSTANTS.USDT_PRODUCT_TYPE,
            "baseCoin": self.base_asset,
            "quoteCoin": self.quote_asset,
            "minOrderQty": "0.0001",
            "maxOrderQty": "1200",
            "pricePrecision": "1",
            "quantityPrecision": "4",
            "quotePrecision": "",
            "minOrderAmount": "5",
            "status": "online",
            "deliveryPeriod": "",
            "type": "perpetual",
            "fundInterval": "8",
        }
        instrument.update(overrides)
        return instrument

    def _initialize_funding_info(self, trading_pair: str, funding_interval_hours: int) -> FundingInfo:
        funding_info = FundingInfo(
            trading_pair=trading_pair,
            index_price=Decimal("35000"),
            mark_price=Decimal("35000"),
            next_funding_utc_timestamp=1627311600,
            rate=Decimal("0.0002"),
            funding_interval_hours=funding_interval_hours,
        )
        self.exchange._perpetual_trading.initialize_funding_info(funding_info)
        return funding_info

    def test_trading_rules_update_refreshes_a_changed_funding_interval(self):
        """
        The interval is read once when the funding info is initialised and the ticker stream does not carry
        it, so a contract the exchange moves from 8h to 1h must be picked up from the periodic instruments poll.
        """
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair})
        )
        funding_info = self._initialize_funding_info(self.trading_pair, funding_interval_hours=8)
        funding_info_stream = self.exchange._perpetual_trading.funding_info_stream

        for reported_interval, expected_hours in (("1", 1), ("4", 4), ("8", 8)):
            with self.subTest(reported_interval=reported_interval):
                instrument = self._v3_instrument(fundInterval=reported_interval)

                rules = self.async_run_with_timeout(self.exchange._format_trading_rules([instrument]))

                self.assertEqual(1, len(rules))
                self.assertEqual(1, funding_info_stream.qsize())
                funding_info_update = funding_info_stream.get_nowait()
                self.assertEqual(self.trading_pair, funding_info_update.trading_pair)
                funding_info.update(funding_info_update)
                self.assertEqual(expected_hours, funding_info.funding_interval_hours)
                # nothing else in the funding info is touched by the refresh
                self.assertEqual(Decimal("0.0002"), funding_info.rate)
                self.assertEqual(1627311600, funding_info.next_funding_utc_timestamp)

    def test_trading_rules_update_only_refreshes_the_funding_interval_it_is_given(self):
        other_symbol = "ETHUSDT"
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair, other_symbol: "ETH-USDT"})
        )
        instruments = [
            # delivery contracts report an empty interval
            self._v3_instrument(fundInterval=""),
            # a contract this connector does not trade
            self._v3_instrument(symbol=other_symbol, baseCoin="ETH", fundInterval="1"),
        ]

        rules = self.async_run_with_timeout(self.exchange._format_trading_rules(instruments))

        self.assertEqual(2, len(rules))
        self.assertEqual(0, self.exchange._perpetual_trading.funding_info_stream.qsize())

    def test_format_trading_rules_uses_the_exchange_multipliers_as_steps(self):
        # Live SHIBUSDT: sizes must be multiples of 10000 although quantityPrecision is 0.
        self.exchange._set_trading_pair_symbol_map(bidict({"SHIBUSDT": "SHIB-USDT"}))
        instrument = {
            "symbol": "SHIBUSDT",
            "category": CONSTANTS.USDT_PRODUCT_TYPE,
            "baseCoin": "SHIB",
            "quoteCoin": "USDT",
            "minOrderQty": "10000",
            "maxOrderQty": "83000000000",
            "pricePrecision": "9",
            "quantityPrecision": "0",
            "quotePrecision": "",
            "priceMultiplier": "0.000000001",
            "quantityMultiplier": "10000",
            "minOrderAmount": "5",
            "status": "online",
            "deliveryPeriod": "",
            "type": "perpetual",
        }

        rule = self.async_run_with_timeout(self.exchange._format_trading_rules([instrument]))[0]

        self.assertEqual(Decimal("10000"), rule.min_base_amount_increment)
        self.assertEqual(Decimal("0.000000001"), rule.min_price_increment)

    def test_format_trading_rules_ignores_an_empty_multiplier(self):
        self.exchange._set_trading_pair_symbol_map(bidict({self.exchange_trading_pair: self.trading_pair}))
        instrument = {
            "symbol": self.exchange_trading_pair,
            "category": CONSTANTS.USDT_PRODUCT_TYPE,
            "baseCoin": self.base_asset,
            "quoteCoin": self.quote_asset,
            "minOrderQty": "0.0001",
            "pricePrecision": "1",
            "quantityPrecision": "4",
            "priceMultiplier": "",
            "quantityMultiplier": "0",
            "minOrderAmount": "5",
            "status": "online",
            "deliveryPeriod": "",
            "type": "perpetual",
        }

        rule = self.async_run_with_timeout(self.exchange._format_trading_rules([instrument]))[0]

        self.assertEqual(Decimal("0.0001"), rule.min_base_amount_increment)
        self.assertEqual(Decimal("0.1"), rule.min_price_increment)

    def test_format_trading_rules_uses_base_coin_as_collateral_for_coin_futures(self):
        coin_pair = combine_to_hb_trading_pair(self.base_asset, "USD")
        self.exchange._set_trading_pair_symbol_map(
            bidict({f"{self.base_asset}USD": coin_pair})
        )
        instrument = {
            "symbol": f"{self.base_asset}USD",
            "category": CONSTANTS.USD_PRODUCT_TYPE,
            "baseCoin": self.base_asset,
            "quoteCoin": "USD",
            "minOrderQty": "0.01",
            "maxOrderQty": "1000000",
            "pricePrecision": "1",
            "quantityPrecision": "2",
            "minOrderAmount": "5",
            "status": "online",
            "deliveryPeriod": "",
        }

        rules = self.async_run_with_timeout(self.exchange._format_trading_rules([instrument]))

        self.assertEqual(self.base_asset, rules[0].buy_order_collateral_token)
        self.assertEqual(self.base_asset, rules[0].sell_order_collateral_token)

    def test_format_trading_rules_skips_instruments_that_are_not_online(self):
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair})
        )
        instrument = {
            "symbol": self.exchange_trading_pair,
            "category": CONSTANTS.USDT_PRODUCT_TYPE,
            "baseCoin": self.base_asset,
            "quoteCoin": self.quote_asset,
            "minOrderQty": "0.0001",
            "maxOrderQty": "1200",
            "pricePrecision": "1",
            "quantityPrecision": "4",
            "minOrderAmount": "5",
            "status": "offline",
            "deliveryPeriod": "",
        }

        rules = self.async_run_with_timeout(self.exchange._format_trading_rules([instrument]))

        self.assertEqual(0, len(rules))

    def test_suspended_contracts_stay_in_the_symbol_map(self):
        """
        A contract suspended while the account still holds a position on it must remain
        resolvable, or position polling cannot translate the symbol the exchange reports back to
        a trading pair and the whole poll fails.
        """
        self.assertTrue(bitget_perpetual_utils.is_exchange_information_valid(
            {"symbol": self.exchange_trading_pair, "status": "offline", "deliveryPeriod": ""}
        ))
        self.assertFalse(bitget_perpetual_utils.is_instrument_tradable(
            {"symbol": self.exchange_trading_pair, "status": "offline", "deliveryPeriod": ""}
        ))

        self.exchange._initialize_trading_pair_symbols_from_exchange_info([{
            "symbol": self.exchange_trading_pair,
            "baseCoin": self.base_asset,
            "quoteCoin": self.quote_asset,
            "status": "offline",
            "deliveryPeriod": "",
        }])

        self.assertEqual(
            self.trading_pair,
            self.async_run_with_timeout(
                self.exchange.trading_pair_associated_to_exchange_symbol(self.exchange_trading_pair)
            ),
        )

    @aioresponses()
    def test_update_positions_keeps_position_opened_while_the_poll_is_in_flight(self, mock_api):
        """
        The private stream writes positions concurrently with the REST poll. One that appears
        after its category has been queried is absent from the polled response, and must not be
        mistaken for a stale position and removed.
        """
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair})
        )
        pos_key = self.exchange._perpetual_trading.position_key(
            self.trading_pair, PositionSide.LONG
        )

        def open_position_mid_poll(*args, **kwargs):
            # Stands in for the private stream delivering a brand new position.
            self.exchange._perpetual_trading.set_position(
                pos_key,
                Position(
                    trading_pair=self.trading_pair,
                    position_side=PositionSide.LONG,
                    unrealized_pnl=Decimal("1"),
                    entry_price=Decimal("29000"),
                    amount=Decimal("2"),
                    leverage=Decimal("10"),
                ),
            )

        url = web_utils.private_rest_url(CONSTANTS.ALL_POSITIONS_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?"))
        mock_api.get(
            regex_url,
            body=json.dumps({
                "code": "00000",
                "msg": "success",
                "requestTime": 1695807725658,
                "data": {"list": None, "cursor": ""},
            }),
            callback=open_position_mid_poll,
        )

        self.async_run_with_timeout(self.exchange._update_positions())

        self.assertIn(pos_key, self.exchange.account_positions)
        self.assertEqual(Decimal("2"), self.exchange.account_positions[pos_key].amount)

    def test_unknown_order_status_is_logged_and_skipped(self):
        """
        An unmapped status must not raise a bare KeyError: on the user-stream path the listener's
        catch-all swallows it and the update disappears with nothing naming the cause.
        """
        self.exchange._set_current_timestamp(1640780000)
        self.exchange._perpetual_trading.set_leverage(self.trading_pair, 2)
        self.exchange.start_tracking_order(
            order_id="OID-UNKNOWN",
            exchange_order_id="EX-UNKNOWN",
            trading_pair=self.trading_pair,
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            price=Decimal("10000"),
            amount=Decimal("1"),
            leverage=2,
            position_action=PositionAction.OPEN,
        )
        order = self.exchange.in_flight_orders["OID-UNKNOWN"]

        self.exchange._process_order_event_message({
            "orderStatus": "some_status_bitget_added_later",
            "clientOid": "OID-UNKNOWN",
            "orderId": "EX-UNKNOWN",
        })

        self.assertEqual(order.current_state, self.exchange.in_flight_orders["OID-UNKNOWN"].current_state)
        self.assertTrue(self.is_logged(
            "WARNING",
            "Received an unrecognised order status from the exchange: "
            "'some_status_bitget_added_later'. The order update was ignored. This usually means a "
            "status was added to the API that the connector does not map yet."
        ))

    @aioresponses()
    def test_one_way_close_sets_reduce_only(self, mock_api):
        """
        A close is sized against the position as it was when the order was built. Without
        reduceOnly, a position that shrinks first leaves the remainder to trade through zero and
        open a position the other way. That flag used to be set only in hedge mode.
        """
        self._simulate_trading_rules_initialized()
        self.exchange._set_current_timestamp(1640780000)
        self.exchange._perpetual_trading.set_position_mode(PositionMode.ONEWAY)
        request_sent_event = asyncio.Event()

        url = self.order_creation_url
        mock_api.post(
            url,
            body=json.dumps(self.order_creation_request_successful_mock_response),
            callback=lambda *args, **kwargs: request_sent_event.set(),
        )

        self.place_sell_order(position_action=PositionAction.CLOSE)
        self.async_run_with_timeout(request_sent_event.wait())

        request_data = json.loads(self._all_executed_requests(mock_api, url)[0].kwargs["data"])
        self.assertEqual("yes", request_data["reduceOnly"])
        # One-way mode carries no posSide.
        self.assertNotIn("posSide", request_data)

    @aioresponses()
    def test_one_way_open_does_not_set_reduce_only(self, mock_api):
        self._simulate_trading_rules_initialized()
        self.exchange._set_current_timestamp(1640780000)
        self.exchange._perpetual_trading.set_position_mode(PositionMode.ONEWAY)
        request_sent_event = asyncio.Event()

        url = self.order_creation_url
        mock_api.post(
            url,
            body=json.dumps(self.order_creation_request_successful_mock_response),
            callback=lambda *args, **kwargs: request_sent_event.set(),
        )

        self.place_buy_order(position_action=PositionAction.OPEN)
        self.async_run_with_timeout(request_sent_event.wait())

        request_data = json.loads(self._all_executed_requests(mock_api, url)[0].kwargs["data"])
        self.assertNotIn("reduceOnly", request_data)

    def test_partial_position_update_does_not_close_other_positions(self):
        """
        An "update" carries only what changed. Treating it as a full snapshot deletes unrelated
        positions that are still open.
        """
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair, "ETHUSDT": "ETH-USDT"})
        )
        eth_key = self.exchange._perpetual_trading.position_key("ETH-USDT", PositionSide.LONG)
        self.exchange._perpetual_trading.set_position(
            eth_key,
            Position(trading_pair="ETH-USDT", position_side=PositionSide.LONG,
                     unrealized_pnl=Decimal("1"), entry_price=Decimal("3000"),
                     amount=Decimal("2"), leverage=Decimal("10")),
        )

        # A delta naming only BTC must leave the ETH position alone.
        btc_only = [{
            "symbol": self.exchange_trading_pair, "posSide": "long", "size": "1",
            "avgPrice": "29000", "leverage": "10", "unrealisedPnl": "5",
        }]
        self.async_run_with_timeout(
            self.exchange._process_account_position_event(btc_only, is_snapshot=False)
        )

        self.assertIn(eth_key, self.exchange.account_positions)

    def test_snapshot_position_event_still_closes_absent_positions(self):
        """A snapshot lists every open position, so anything missing really has closed."""
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair, "ETHUSDT": "ETH-USDT"})
        )
        eth_key = self.exchange._perpetual_trading.position_key("ETH-USDT", PositionSide.LONG)
        self.exchange._perpetual_trading.set_position(
            eth_key,
            Position(trading_pair="ETH-USDT", position_side=PositionSide.LONG,
                     unrealized_pnl=Decimal("1"), entry_price=Decimal("3000"),
                     amount=Decimal("2"), leverage=Decimal("10")),
        )

        btc_only = [{
            "symbol": self.exchange_trading_pair, "posSide": "long", "size": "1",
            "avgPrice": "29000", "leverage": "10", "unrealisedPnl": "5",
        }]
        self.async_run_with_timeout(
            self.exchange._process_account_position_event(btc_only, is_snapshot=True)
        )

        self.assertNotIn(eth_key, self.exchange.account_positions)

    @aioresponses()
    def test_update_positions_reads_every_page_before_pruning(self, mock_api):
        """
        _update_positions removes positions the poll did not report, so a truncated read would
        delete positions that are still open. A full page has to be followed by the next one.
        """
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair, "ETHUSDT": "ETH-USDT"})
        )

        def _position(symbol):
            return {"symbol": symbol, "posSide": "long", "unrealisedPnl": "1",
                    "avgPrice": "100", "total": "2", "leverage": "10"}

        # A full first page (ETH padded out to the page size) then a short second page with BTC.
        first_page = [_position("ETHUSDT")] * CONSTANTS.PAGINATION_LIMIT
        second_page = [_position(self.exchange_trading_pair)]

        url = web_utils.private_rest_url(CONSTANTS.ALL_POSITIONS_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        mock_api.get(regex_url, body=json.dumps({
            "code": "00000", "msg": "success",
            "data": {"list": first_page, "cursor": "page2"},
        }))
        mock_api.get(regex_url, body=json.dumps({
            "code": "00000", "msg": "success",
            "data": {"list": second_page, "cursor": ""},
        }))

        self.async_run_with_timeout(self.exchange._update_positions())

        # The BTC position lives on page two; reading only page one would have pruned it.
        btc_key = self.exchange._perpetual_trading.position_key(self.trading_pair, PositionSide.LONG)
        eth_key = self.exchange._perpetual_trading.position_key("ETH-USDT", PositionSide.LONG)
        self.assertIn(btc_key, self.exchange.account_positions)
        self.assertIn(eth_key, self.exchange.account_positions)

    @aioresponses()
    def test_update_positions_stops_after_a_short_page(self, mock_api):
        """A page shorter than the limit is the last one, whatever cursor comes back with it."""
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair})
        )

        url = web_utils.private_rest_url(CONSTANTS.ALL_POSITIONS_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        # Only one response is registered: a second request would fail the test outright.
        mock_api.get(regex_url, body=json.dumps({
            "code": "00000", "msg": "success",
            "data": {"list": [{"symbol": self.exchange_trading_pair, "posSide": "long",
                               "unrealisedPnl": "1", "avgPrice": "100", "total": "2",
                               "leverage": "10"}],
                     "cursor": "1"},
        }))

        self.async_run_with_timeout(self.exchange._update_positions())

        self.assertEqual(1, len(self.exchange.account_positions))
        self.assertEqual(1, len(self._all_executed_requests(mock_api, url)))

    @aioresponses()
    def test_update_positions_keeps_positions_when_the_read_fails(self, mock_api):
        """
        Bitget can report an error with HTTP 200 and no data. That has to fail the poll rather than read as
        an empty page, or every tracked position would be pruned while it is still open.
        """
        self.exchange._set_trading_pair_symbol_map(bidict({self.exchange_trading_pair: self.trading_pair}))
        btc_key = self.exchange._perpetual_trading.position_key(self.trading_pair, PositionSide.LONG)
        self.exchange._perpetual_trading.set_position(
            btc_key,
            Position(trading_pair=self.trading_pair, position_side=PositionSide.LONG,
                     unrealized_pnl=Decimal("1"), entry_price=Decimal("100"),
                     amount=Decimal("2"), leverage=Decimal("10")),
        )

        url = web_utils.private_rest_url(CONSTANTS.ALL_POSITIONS_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        mock_api.get(regex_url, body=json.dumps({
            "code": "40010", "msg": "Request timed out", "requestTime": 1695808949356, "data": None,
        }))

        with self.assertRaises(IOError):
            self.async_run_with_timeout(self.exchange._update_positions())

        self.assertIn(btc_key, self.exchange.account_positions)

    def _financial_record(self, record_type: str, ts_ms: int, amount: str = "0.1") -> Dict[str, Any]:
        return {"id": "1", "category": CONSTANTS.USDT_PRODUCT_TYPE, "symbol": self.exchange_trading_pair,
                "amount": amount, "fee": "0", "type": record_type, "coin": self.quote_asset, "balance": "100",
                "ts": str(ts_ms)}

    def _register_financial_record_pages(self, mock_api, *pages) -> str:
        url = web_utils.private_rest_url(CONSTANTS.ACCOUNT_BILLS_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        for rows, cursor in pages:
            mock_api.get(regex_url, body=json.dumps({
                "code": "00000", "msg": "success", "data": {"list": rows, "cursor": cursor},
            }))
        return url

    @aioresponses()
    def test_funding_payment_lookup_stops_at_the_latest_settlement(self, mock_api):
        """
        The lookup runs for every pair at every funding poll. The records come newest first, so the first
        settlement for the symbol is the latest one and nothing past its page needs reading.
        """
        now = 1_800_000_000
        self.exchange._time = MagicMock(return_value=now)
        recent_ms = (now - 3600) * 1000
        first_page = [self._financial_record("CONTRACT_MAIN_TRADE_FEE", recent_ms)] * (CONSTANTS.PAGINATION_LIMIT - 1)
        first_page.append(self._financial_record("CONTRACT_MAIN_SETTLE_FEE_USER_OUT", recent_ms, amount="-0.5"))
        # A second page is registered but must not be read.
        url = self._register_financial_record_pages(mock_api, (first_page, "page2"), ([], ""))

        timestamp, _, payment = self.async_run_with_timeout(self.exchange._fetch_last_fee_payment(self.trading_pair))

        self.assertEqual(Decimal("-0.5"), payment)
        self.assertAlmostEqual(now - 3600, timestamp, places=3)
        self.assertEqual(1, len(self._all_executed_requests(mock_api, url)))

    @aioresponses()
    def test_funding_payment_lookup_reads_past_a_page_without_a_settlement(self, mock_api):
        """A busy account can push the latest settlement past the first page; it still has to be found."""
        now = 1_800_000_000
        self.exchange._time = MagicMock(return_value=now)
        recent_ms = (now - 3600) * 1000
        first_page = [self._financial_record("CONTRACT_MAIN_TRADE_FEE", recent_ms)] * CONSTANTS.PAGINATION_LIMIT
        second_page = [self._financial_record("CONTRACT_MAIN_SETTLE_FEE_USER_IN", recent_ms - 60_000, amount="0.25")]
        url = self._register_financial_record_pages(mock_api, (first_page, "page2"), (second_page, ""))

        timestamp, _, payment = self.async_run_with_timeout(self.exchange._fetch_last_fee_payment(self.trading_pair))

        self.assertEqual(Decimal("0.25"), payment)
        self.assertAlmostEqual(now - 3660, timestamp, places=3)
        self.assertEqual(2, len(self._all_executed_requests(mock_api, url)))

    @aioresponses()
    def test_funding_payment_lookup_stops_once_records_predate_the_lookback(self, mock_api):
        """
        A pair without a recent settlement must not page through the whole history at every poll: a
        settlement older than the lookback is not a payment the poll still has to report.
        """
        now = 1_800_000_000
        self.exchange._time = MagicMock(return_value=now)
        old_ms = (now - CONSTANTS.FUNDING_PAYMENT_LOOKBACK_SECONDS - 3600) * 1000
        first_page = [self._financial_record("CONTRACT_MAIN_TRADE_FEE", old_ms)] * CONSTANTS.PAGINATION_LIMIT
        older_settlement = [self._financial_record("CONTRACT_MAIN_SETTLE_FEE_USER_OUT", old_ms - 60_000)]
        url = self._register_financial_record_pages(mock_api, (first_page, "page2"), (older_settlement, ""))

        timestamp, _, payment = self.async_run_with_timeout(self.exchange._fetch_last_fee_payment(self.trading_pair))

        self.assertEqual(0, timestamp)
        self.assertEqual(Decimal("-1"), payment)
        self.assertEqual(1, len(self._all_executed_requests(mock_api, url)))

    @aioresponses()
    def test_update_positions_skips_instruments_outside_the_symbol_map(self, mock_api):
        """A dated futures position must not stop the poll from updating and pruning perpetual positions."""
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair, "ETHUSDT": "ETH-USDT"})
        )
        eth_key = self.exchange._perpetual_trading.position_key("ETH-USDT", PositionSide.LONG)
        self.exchange._perpetual_trading.set_position(
            eth_key,
            Position(trading_pair="ETH-USDT", position_side=PositionSide.LONG,
                     unrealized_pnl=Decimal("1"), entry_price=Decimal("3000"),
                     amount=Decimal("2"), leverage=Decimal("10")),
        )

        def _position(symbol):
            return {"symbol": symbol, "posSide": "long", "unrealisedPnl": "1",
                    "avgPrice": "100", "total": "2", "leverage": "10"}

        url = web_utils.private_rest_url(CONSTANTS.ALL_POSITIONS_ENDPOINT)
        regex_url = re.compile(f"^{url}".replace(".", r"\.").replace("?", r"\?") + ".*")
        mock_api.get(regex_url, body=json.dumps({
            "code": "00000", "msg": "success",
            "data": {"list": [_position("BTCUSDT0327"), _position(self.exchange_trading_pair)], "cursor": ""},
        }))

        self.async_run_with_timeout(self.exchange._update_positions())

        btc_key = self.exchange._perpetual_trading.position_key(self.trading_pair, PositionSide.LONG)
        self.assertEqual([btc_key], list(self.exchange.account_positions.keys()))

    def test_position_event_skips_instruments_outside_the_symbol_map(self):
        """A dated futures entry must not stop the rest of the message, or the snapshot pruning, from applying."""
        self.exchange._set_trading_pair_symbol_map(
            bidict({self.exchange_trading_pair: self.trading_pair, "ETHUSDT": "ETH-USDT"})
        )
        eth_key = self.exchange._perpetual_trading.position_key("ETH-USDT", PositionSide.LONG)
        self.exchange._perpetual_trading.set_position(
            eth_key,
            Position(trading_pair="ETH-USDT", position_side=PositionSide.LONG,
                     unrealized_pnl=Decimal("1"), entry_price=Decimal("3000"),
                     amount=Decimal("2"), leverage=Decimal("10")),
        )

        def _entry(symbol):
            return {"symbol": symbol, "posSide": "long", "size": "1", "avgPrice": "29000",
                    "leverage": "10", "unrealisedPnl": "5"}

        self.async_run_with_timeout(
            self.exchange._process_account_position_event(
                [_entry("BTCUSDT0327"), _entry(self.exchange_trading_pair)], is_snapshot=True
            )
        )

        btc_key = self.exchange._perpetual_trading.position_key(self.trading_pair, PositionSide.LONG)
        self.assertEqual([btc_key], list(self.exchange.account_positions.keys()))
