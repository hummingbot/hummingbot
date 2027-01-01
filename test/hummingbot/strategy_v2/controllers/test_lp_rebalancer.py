from decimal import Decimal
from unittest import TestCase
from unittest.mock import MagicMock

from controllers.generic.lp_rebalancer.lp_rebalancer import LPRebalancer, LPRebalancerConfig
from hummingbot.core.data_type.common import TradeType
from hummingbot.strategy_v2.executors.lp_executor.data_types import LPExecutorConfig
from hummingbot.strategy_v2.executors.order_executor.data_types import OrderExecutorConfig
from hummingbot.strategy_v2.models.base import RunnableStatus
from hummingbot.strategy_v2.models.executor_actions import CreateExecutorAction
from hummingbot.strategy_v2.models.executors import CloseType
from hummingbot.strategy_v2.models.executors_info import ExecutorInfo


def make_rebalancer(
    *,
    base_balance: Decimal,
    quote_balance: Decimal,
    native_currency: str = "",
    native_buffer: Decimal = Decimal("0.005"),
    swap_buffer_pct: Decimal = Decimal("0"),
) -> LPRebalancer:
    controller = object.__new__(LPRebalancer)
    controller.config = MagicMock(spec=LPRebalancerConfig)
    controller.config.id = "lp-rebalancer-test"
    controller.config.connector_name = "solana-mainnet-beta"
    controller.config.trading_pair = "SOL-USDC"
    controller.config.autoswap = True
    controller.config.swap_buffer_pct = swap_buffer_pct
    controller.config.total_amount_quote = Decimal("200")
    controller.config.position_width_pct = Decimal("10")
    controller.config.position_offset_pct = Decimal("0")

    controller._base_token = "SOL"
    controller._quote_token = "USDC"
    controller._current_price = Decimal("100")
    controller._last_closed_base_amount = None
    controller._last_closed_quote_amount = None
    controller._last_closed_base_fee = None
    controller._last_closed_quote_fee = None
    controller._position_hold_base = Decimal("0")
    controller._position_hold_quote = Decimal("0")
    controller._initial_position_created = False
    controller._pending_balance_update = False
    controller._initial_base_balance = base_balance
    controller._initial_quote_balance = quote_balance
    controller._orphaned_position_address = None
    controller._swap_pending = False
    controller._swap_executor_id = None
    controller._pending_swap_side = None
    controller._autoswap_insufficient_balance = False
    controller._current_executor_id = None
    controller.executors_info = []

    connector = MagicMock()
    connector.native_currency = native_currency
    connector.get_native_currency_buffer = MagicMock(return_value=native_buffer)

    mdp = MagicMock()
    mdp.time.return_value = 1700000000.0
    mdp.get_balance.side_effect = lambda _conn, token: base_balance if token == "SOL" else quote_balance
    mdp.get_connector.return_value = connector
    controller.market_data_provider = mdp
    controller._logger = MagicMock()
    controller.logger = MagicMock(return_value=controller._logger)
    return controller


class TestLPRebalancerAutoswapAndState(TestCase):

    def test_buy_autoswap_skips_when_quote_surplus_above_lp_collateral_is_insufficient(self):
        # 2-sided RANGE needs base=1 SOL, quote=100 USDC @ price=100.
        # Wallet has base=0.5 SOL (deficit 0.5 SOL -> requires 51 USDC with 1.02 buffer)
        # and quote=130 USDC. Total quote (130) >= 51, but surplus above LP collateral is only 30 < 51.
        controller = make_rebalancer(base_balance=Decimal("0.5"), quote_balance=Decimal("130"))
        controller._calculate_position_amounts = MagicMock(return_value=(Decimal("1"), Decimal("100")))

        result = controller._check_autoswap_needed(TradeType.RANGE, Decimal("100"))

        self.assertIsNone(result)

    def test_buy_autoswap_proceeds_when_quote_surplus_covers_swap_and_collateral(self):
        # Wallet has base=0.5 SOL (needs 0.5 -> 51 USDC) and quote=160 USDC (surplus=60 >= 51).
        controller = make_rebalancer(base_balance=Decimal("0.5"), quote_balance=Decimal("160"))
        controller._calculate_position_amounts = MagicMock(return_value=(Decimal("1"), Decimal("100")))

        result = controller._check_autoswap_needed(TradeType.RANGE, Decimal("100"))

        self.assertIsInstance(result, OrderExecutorConfig)
        self.assertEqual(result.side, TradeType.BUY)
        self.assertEqual(result.amount, Decimal("0.5"))

    def test_buy_autoswap_respects_native_buffer_on_quote_token(self):
        # Quote is native currency with 5 unit buffer; quote=155, quote_amt=100 -> surplus=50 < 51.
        controller = make_rebalancer(
            base_balance=Decimal("0.5"),
            quote_balance=Decimal("155"),
            native_currency="USDC",
            native_buffer=Decimal("5"),
        )
        controller._calculate_position_amounts = MagicMock(return_value=(Decimal("1"), Decimal("100")))

        result = controller._check_autoswap_needed(TradeType.RANGE, Decimal("100"))

        self.assertIsNone(result)

    def test_sell_autoswap_skips_when_base_surplus_above_lp_collateral_is_insufficient(self):
        # 2-sided RANGE needs base=1 SOL, quote=100 USDC @ price=100.
        # Wallet has quote=50 USDC (deficit 50 -> needs 0.51 SOL to sell)
        # and base=1.3 SOL. Total base (1.3) >= 0.51, but surplus above LP collateral is only 0.3 < 0.51.
        controller = make_rebalancer(base_balance=Decimal("1.3"), quote_balance=Decimal("50"))
        controller._calculate_position_amounts = MagicMock(return_value=(Decimal("1"), Decimal("100")))

        result = controller._check_autoswap_needed(TradeType.RANGE, Decimal("100"))

        self.assertIsNone(result)

    def test_sell_autoswap_respects_native_buffer_on_base_token(self):
        # Base is native SOL with 0.05 buffer; base=1.55, base_amt=1.0 -> surplus=0.50 < 0.51.
        controller = make_rebalancer(
            base_balance=Decimal("1.55"),
            quote_balance=Decimal("50"),
            native_currency="SOL",
            native_buffer=Decimal("0.05"),
        )
        controller._calculate_position_amounts = MagicMock(return_value=(Decimal("1"), Decimal("100")))

        result = controller._check_autoswap_needed(TradeType.RANGE, Decimal("100"))

        self.assertIsNone(result)

    def test_sell_autoswap_proceeds_when_base_surplus_covers_swap_and_collateral(self):
        # Wallet has quote=50 USDC (needs 0.51 SOL) and base=1.6 SOL (surplus=0.6 >= 0.51).
        controller = make_rebalancer(base_balance=Decimal("1.6"), quote_balance=Decimal("50"))
        controller._calculate_position_amounts = MagicMock(return_value=(Decimal("1"), Decimal("100")))

        result = controller._check_autoswap_needed(TradeType.RANGE, Decimal("100"))

        self.assertIsInstance(result, OrderExecutorConfig)
        self.assertEqual(result.side, TradeType.SELL)
        self.assertEqual(result.amount, Decimal("0.5"))

    def test_post_swap_lp_creation_clears_last_closed_amounts(self):
        controller = make_rebalancer(base_balance=Decimal("1"), quote_balance=Decimal("100"))
        controller._last_closed_base_amount = Decimal("0.8")
        controller._last_closed_quote_amount = Decimal("80")
        controller._last_closed_base_fee = Decimal("0.01")
        controller._last_closed_quote_fee = Decimal("1.5")
        controller._swap_executor_id = "swap-1"
        controller._pending_swap_side = TradeType.RANGE

        swap_info = MagicMock(spec=ExecutorInfo)
        swap_info.id = "swap-1"
        swap_info.status = RunnableStatus.TERMINATED
        swap_info.close_type = CloseType.COMPLETED
        swap_info.custom_info = {
            "side": TradeType.BUY,
            "executed_amount_base": Decimal("0.5"),
            "average_executed_price": Decimal("100"),
        }
        controller.executors_info = [swap_info]
        controller.is_swap_executor_done = MagicMock(return_value=True)
        controller.get_swap_executor = MagicMock(return_value=swap_info)
        controller._trigger_balance_update = MagicMock()
        lp_cfg = LPExecutorConfig(
            timestamp=1700000000.0,
            connector_name="solana-mainnet-beta",
            lp_provider="meteora/clmm",
            trading_pair="SOL-USDC",
            pool_address="pool-address",
            lower_price=Decimal("95"),
            upper_price=Decimal("105"),
            base_amount=Decimal("1"),
            quote_amount=Decimal("100"),
            side=1,
        )
        controller._create_executor_config = MagicMock(return_value=lp_cfg)

        actions = controller.determine_executor_actions()

        self.assertEqual(len(actions), 1)
        self.assertIsInstance(actions[0], CreateExecutorAction)
        self.assertIsNone(controller._last_closed_base_amount)
        self.assertIsNone(controller._last_closed_quote_amount)
        self.assertIsNone(controller._last_closed_base_fee)
        self.assertIsNone(controller._last_closed_quote_fee)

    def test_determine_executor_actions_skips_lp_when_autoswap_surplus_insufficient(self):
        controller = make_rebalancer(base_balance=Decimal("0.5"), quote_balance=Decimal("130"))
        controller._pool_price = Decimal("100")
        controller.config.side = TradeType.RANGE
        controller.active_executor = MagicMock(return_value=None)
        controller.is_tracked_executor_terminated = MagicMock(return_value=True)
        controller.get_tracked_executor = MagicMock(return_value=None)
        controller._is_price_within_limits = MagicMock(return_value=True)
        controller._calculate_amounts = MagicMock(return_value=(Decimal("1"), Decimal("100")))
        controller._create_executor_config = MagicMock()

        actions = controller.determine_executor_actions()

        self.assertEqual(actions, [])
        self.assertTrue(controller._autoswap_insufficient_balance)
        controller._create_executor_config.assert_not_called()
