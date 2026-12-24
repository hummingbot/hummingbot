import asyncio
import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

from hummingbot.connector.client_order_tracker import ClientOrderTracker
from hummingbot.connector.gateway.gateway import CLMMPoolInfo, Gateway
from hummingbot.connector.gateway.gateway_base import TX_DATA_UNAVAILABLE, GatewayBase
from hummingbot.core.data_type.common import TradeType
from hummingbot.core.data_type.in_flight_order import OrderState
from hummingbot.core.data_type.trade_fee import TradeFeeSchema
from hummingbot.core.event.events import MarketEvent


def _fake_connector():
    """Bare `self` for calling the Gateway LP verbs unbound.

    They only touch network/chain/address, the order tracker, the LP metadata dict and
    the gateway HTTP client, so a full connector (which needs a live event loop and
    settings registration) is unnecessary.
    """
    fake = MagicMock()
    fake.network = "mainnet-beta"
    fake.chain = "solana"
    fake.address = "WALLET"
    fake.logger = MagicMock(return_value=MagicMock())
    fake._lp_orders_metadata = {}
    fake._order_tracker.fetch_order.return_value = None
    fake.get_pool_address = AsyncMock(return_value="POOL")

    gateway_instance = MagicMock()
    fake._get_gateway_instance = MagicMock(return_value=gateway_instance)

    async def passthrough(operation, operation_name, max_retries=10, **kwargs):
        return await operation()

    fake._execute_with_retry = AsyncMock(side_effect=passthrough)
    return fake, gateway_instance


class GatewayLPRetryChokepointTest(unittest.IsolatedAsyncioTestCase):
    """Every LP transaction verb must go through _execute_with_retry.

    A Gateway transaction response carries a signature for status 0 (broadcast but
    unconfirmed) and status -1 (landed and failed) too, so returning the signature
    without that check books an unlanded or reverted transaction as a success.
    """

    async def test_clmm_remove_liquidity_goes_through_execute_with_retry(self):
        fake, gateway_instance = _fake_connector()
        gateway_instance.clmm_remove_liquidity = AsyncMock(
            return_value={"signature": "sig", "status": 1, "data": {"baseTokenAmountRemoved": 5}}
        )

        result = await Gateway._clmm_remove_liquidity(
            fake, TradeType.RANGE, "oid", "SOL-USDC", "POS", 50.0, dex_name="meteora"
        )

        self.assertEqual("sig", result)
        self.assertEqual(1, fake._execute_with_retry.await_count)
        self.assertEqual(Decimal("5"), fake._lp_orders_metadata["oid"]["base_amount"])

    async def test_clmm_remove_liquidity_failure_is_not_reported_as_success(self):
        fake, gateway_instance = _fake_connector()
        gateway_instance.clmm_remove_liquidity = AsyncMock(
            return_value={"signature": "sig", "status": -1}
        )
        fake._execute_with_retry = AsyncMock(
            side_effect=Exception("Transaction sig not confirmed on-chain [code: TX_NOT_CONFIRMED]")
        )

        result = await Gateway._clmm_remove_liquidity(
            fake, TradeType.RANGE, "oid", "SOL-USDC", "POS", 50.0, dex_name="meteora"
        )

        self.assertIsNone(result)
        self.assertTrue(fake._handle_operation_failure.called)

    async def test_amm_add_liquidity_goes_through_execute_with_retry(self):
        fake, gateway_instance = _fake_connector()
        gateway_instance.amm_add_liquidity = AsyncMock(return_value={"signature": "sig", "status": 1})

        result = await Gateway._amm_add_liquidity(
            fake, TradeType.RANGE, "oid", "SOL-USDC", 100.0, 1.0, 2.0, dex_name="meteora"
        )

        self.assertEqual("sig", result)
        self.assertEqual(1, fake._execute_with_retry.await_count)

    async def test_amm_remove_liquidity_goes_through_execute_with_retry_and_names_the_position(self):
        fake, gateway_instance = _fake_connector()
        gateway_instance.amm_remove_liquidity = AsyncMock(return_value={"signature": "sig", "status": 1})

        result = await Gateway._amm_remove_liquidity(
            fake, TradeType.RANGE, "oid", "SOL-USDC", 100.0, dex_name="meteora", position_address="POS"
        )

        self.assertEqual("sig", result)
        self.assertEqual(1, fake._execute_with_retry.await_count)
        self.assertEqual("POS", gateway_instance.amm_remove_liquidity.call_args.kwargs["position_address"])

    async def test_amm_remove_liquidity_forwards_slippage_pct(self):
        """A withdrawal's slippage_pct must reach Gateway's AmmRemoveRequest, or the
        user's max_slippage_pct (and the executor's widened retry tolerance) silently
        has no effect on a remove - see Greptile finding "Withdrawals ignore user
        limits"."""
        fake, gateway_instance = _fake_connector()
        gateway_instance.amm_remove_liquidity = AsyncMock(return_value={"signature": "sig", "status": 1})

        await Gateway._amm_remove_liquidity(
            fake, TradeType.RANGE, "oid", "SOL-USDC", 100.0, dex_name="meteora",
            position_address="POS", slippage_pct=2.5,
        )

        self.assertEqual(2.5, gateway_instance.amm_remove_liquidity.call_args.kwargs["slippage_pct"])

    async def test_amm_add_liquidity_uses_explicit_pool_address_without_resolving_default(self):
        """A caller that already knows which pool to use (e.g. a non-default pool for
        the pair) must have that pool used as-is, not silently overridden by the dex's
        default pool for the trading pair."""
        fake, gateway_instance = _fake_connector()
        gateway_instance.amm_add_liquidity = AsyncMock(return_value={"signature": "sig", "status": 1})

        await Gateway._amm_add_liquidity(
            fake, TradeType.RANGE, "oid", "SOL-USDC", 100.0, 1.0, 2.0, dex_name="meteora",
            pool_address="EXPLICIT_POOL",
        )

        fake.get_pool_address.assert_not_called()
        self.assertEqual("EXPLICIT_POOL", gateway_instance.amm_add_liquidity.call_args.kwargs["pool_address"])

    async def test_amm_remove_liquidity_uses_explicit_pool_address_without_resolving_default(self):
        fake, gateway_instance = _fake_connector()
        gateway_instance.amm_remove_liquidity = AsyncMock(return_value={"signature": "sig", "status": 1})

        await Gateway._amm_remove_liquidity(
            fake, TradeType.RANGE, "oid", "SOL-USDC", 100.0, dex_name="meteora",
            position_address="POS", pool_address="EXPLICIT_POOL",
        )

        fake.get_pool_address.assert_not_called()
        self.assertEqual("EXPLICIT_POOL", gateway_instance.amm_remove_liquidity.call_args.kwargs["pool_address"])


class GatewayLPMissingResponseDataTest(unittest.IsolatedAsyncioTestCase):
    """A transaction reconciled from its signature comes back with no `data` block. The
    LP verbs must record that gap rather than reading the missing keys as zeros."""

    async def test_open_position_records_the_gap_instead_of_a_blank_address(self):
        fake, gateway_instance = _fake_connector()
        gateway_instance.clmm_open_position = AsyncMock(
            return_value={"signature": "sig", "status": 1, TX_DATA_UNAVAILABLE: True}
        )

        result = await Gateway._clmm_add_liquidity(
            fake, TradeType.RANGE, "oid", "SOL-USDC", 100.0,
            lower_price=90.0, upper_price=110.0, base_token_amount=1.0, dex_name="meteora",
        )

        self.assertEqual("sig", result)
        metadata = fake._lp_orders_metadata["oid"]
        self.assertTrue(metadata["data_unavailable"])
        # No blank position address, and no zero-valued amounts that read as real figures.
        self.assertNotIn("position_address", metadata)
        self.assertNotIn("position_rent", metadata)

    async def test_close_position_does_not_book_zero_fees_when_data_is_missing(self):
        fake, gateway_instance = _fake_connector()
        gateway_instance.clmm_close_position = AsyncMock(
            return_value={"signature": "sig", "status": 1, TX_DATA_UNAVAILABLE: True}
        )

        result = await Gateway._clmm_close_position(
            fake, TradeType.RANGE, "oid", "SOL-USDC", "POS", dex_name="meteora"
        )

        self.assertEqual("sig", result)
        metadata = fake._lp_orders_metadata["oid"]
        self.assertTrue(metadata["data_unavailable"])
        for key in ("base_fee", "quote_fee", "position_rent_refunded",
                    "base_amount", "quote_amount", "tx_fee"):
            self.assertNotIn(key, metadata)

    async def test_close_position_books_the_data_when_it_is_present(self):
        fake, gateway_instance = _fake_connector()
        gateway_instance.clmm_close_position = AsyncMock(return_value={
            "signature": "sig",
            "status": 1,
            "data": {
                "baseTokenAmountRemoved": 1.5,
                "quoteTokenAmountRemoved": 2.5,
                "baseFeeAmountCollected": 0.1,
                "quoteFeeAmountCollected": 0.2,
                "positionRentRefunded": 0.05,
                "fee": 0.001,
            },
        })

        await Gateway._clmm_close_position(
            fake, TradeType.RANGE, "oid", "SOL-USDC", "POS", dex_name="meteora"
        )

        metadata = fake._lp_orders_metadata["oid"]
        self.assertNotIn("data_unavailable", metadata)
        self.assertEqual(Decimal("0.1"), metadata["base_fee"])
        self.assertEqual(Decimal("0.05"), metadata["position_rent_refunded"])


class CLMMPoolInfoSchemaTest(unittest.TestCase):
    """binStep is Optional in Gateway's CLMM PoolInfo schema (only bin-based CLMMs report
    one). Requiring it turned every other connector's pool-info into a ValidationError
    that surfaced as a misleading "pool not found"."""

    def test_pool_info_parses_without_bin_step(self):
        pool = CLMMPoolInfo(**{
            "address": "POOL",
            "baseTokenAddress": "BASE",
            "quoteTokenAddress": "QUOTE",
            "feePct": 0.3,
            "price": 100.0,
            "baseTokenAmount": 1.0,
            "quoteTokenAmount": 2.0,
            "activeBinId": 7,
        })
        self.assertIsNone(pool.bin_step)

    def test_pool_info_keeps_bin_step_when_reported(self):
        pool = CLMMPoolInfo(**{
            "address": "POOL",
            "baseTokenAddress": "BASE",
            "quoteTokenAddress": "QUOTE",
            "binStep": 20,
            "feePct": 0.3,
            "price": 100.0,
            "baseTokenAmount": 1.0,
            "quoteTokenAmount": 2.0,
            "activeBinId": 7,
        })
        self.assertEqual(20, pool.bin_step)


if __name__ == "__main__":
    unittest.main()


class GatewayVolumeLabelTest(unittest.IsolatedAsyncioTestCase):
    """What the trade volume metric needs from the connector: the protocol each order went
    to (the connector's own name is a network), and for a position close the pool's fee rate
    and price, so the fees it collected can be turned into the volume that paid them."""

    def setUp(self):
        self.connector = Gateway.__new__(Gateway)
        self.connector._native_currency = "SOL"
        self.connector._network = "mainnet-beta"
        self.connector._chain = "solana"
        self.connector._wallet_address = "WALLET"
        self.connector._lp_orders_metadata = {}
        self.connector._order_tracker = ClientOrderTracker(connector=self.connector)
        self.connector.trigger_event = MagicMock()
        self.connector.trade_fee_schema = MagicMock(return_value=TradeFeeSchema())
        self.connector.update_order_from_hash = MagicMock()
        self.connector._get_gateway_instance = MagicMock()
        patcher = patch.object(Gateway, "current_timestamp", new_callable=PropertyMock, return_value=1234.0)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_swap_order_is_tracked_under_the_requested_protocol(self):
        self.connector._swap_provider = "jupiter/router"
        self.connector.quantize_order_amount = MagicMock(side_effect=lambda pair, amount: amount)
        self.connector.quantize_order_price = MagicMock(side_effect=lambda pair, price: price)
        self.connector._execute_with_retry = AsyncMock(return_value={})

        await self.connector._create_order(
            TradeType.BUY, "oid", "SOL-USDC", Decimal("1"), Decimal("100"), dex_name="raydium/clmm")

        self.assertEqual("raydium/clmm", self.connector.order_protocol("oid"))

    async def test_slow_pool_read_does_not_hold_up_the_status_poll(self):
        self.connector._execute_with_retry = AsyncMock(return_value={
            "signature": "sig",
            "status": 1,
            "data": {"poolAddress": "POOL", "baseFeeAmountCollected": 0.1, "quoteFeeAmountCollected": 0.2},
        })
        pool_read_cancelled = asyncio.Event()

        async def slow_pool_info(*args, **kwargs):
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                pool_read_cancelled.set()
                raise

        self.connector.get_pool_info_by_address = slow_pool_info
        self.connector.CLOSE_POOL_RATE_TIMEOUT = 0.01

        await self.connector._clmm_close_position(
            TradeType.RANGE, "oid", "SOL-USDC", "POS", dex_name="meteora", trading_type="clmm")
        order = self.connector._order_tracker.fetch_order("oid")
        order.current_state = OrderState.FILLED
        order.get_exchange_order_id = AsyncMock(return_value="sig")
        with patch.object(GatewayBase, "update_order_status", AsyncMock()):
            with self.assertLogs(Gateway.logger(), level="WARNING") as logs:
                await asyncio.wait_for(self.connector.update_order_status([order]), timeout=2)

        self.assertTrue(pool_read_cancelled.is_set())
        self.assertTrue(any("its volume is not reported" in line for line in logs.output))
        # The close itself is still reported, without a fee rate.
        event_tag, event = self.connector.trigger_event.call_args[0]
        self.assertEqual(MarketEvent.RangePositionLiquidityRemoved, event_tag)
        self.assertIsNone(event.fee_pct)
        self.assertEqual(Decimal("0.1"), event.base_fee)
        self.assertNotIn("oid", self.connector._lp_orders_metadata)

    async def test_confirmed_close_emits_fee_rate_price_and_protocol(self):
        self.connector._execute_with_retry = AsyncMock(return_value={
            "signature": "sig",
            "status": 1,
            "data": {
                "poolAddress": "POOL",
                "baseTokenAmountRemoved": 1.5,
                "quoteTokenAmountRemoved": 2.5,
                "baseFeeAmountCollected": 0.1,
                "quoteFeeAmountCollected": 0.2,
                "positionRentRefunded": 0.05,
                "fee": 0.001,
            },
        })
        pool_info = CLMMPoolInfo(**{
            "address": "POOL", "baseTokenAddress": "B", "quoteTokenAddress": "Q",
            "feePct": 0.04, "price": 150.0, "baseTokenAmount": 1.0, "quoteTokenAmount": 1.0,
            "activeBinId": 1,
        })
        self.connector.get_pool_info_by_address = AsyncMock(return_value=pool_info)

        await self.connector._clmm_close_position(
            TradeType.RANGE, "oid", "SOL-USDC", "POS", dex_name="meteora", trading_type="clmm")
        order = self.connector._order_tracker.fetch_order("oid")
        order.current_state = OrderState.FILLED
        order.get_exchange_order_id = AsyncMock(return_value="sig")
        with patch.object(GatewayBase, "update_order_status", AsyncMock()):
            await self.connector.update_order_status([order])

        self.connector.get_pool_info_by_address.assert_awaited_once_with("POOL", "meteora", "clmm")
        event_tag, event = self.connector.trigger_event.call_args[0]
        self.assertEqual(MarketEvent.RangePositionLiquidityRemoved, event_tag)
        self.assertEqual(Decimal("0.04"), event.fee_pct)
        self.assertEqual(Decimal("150.0"), event.mid_price)
        self.assertEqual("meteora/clmm", event.protocol)
        self.assertEqual(Decimal("0.1"), event.base_fee)
