import asyncio
import unittest
from decimal import Decimal
from typing import List
from unittest.mock import AsyncMock, MagicMock, patch

from hummingbot.client.config.client_config_map import GatewayConfigMap
from hummingbot.connector.gateway.gateway_base import TX_DATA_UNAVAILABLE, GatewayBase, RetryAction, assert_wallet_binding
from hummingbot.core.data_type.common import OrderType, TradeType
from hummingbot.core.data_type.in_flight_order import OrderState, OrderUpdate, TradeUpdate
from hummingbot.core.data_type.trade_fee import AddedToCostTradeFee, TokenAmount
from hummingbot.core.event.event_logger import EventLogger
from hummingbot.core.event.events import BuyOrderCreatedEvent, MarketEvent, SellOrderCreatedEvent


class MockGatewayConnector(GatewayBase):
    """Mock Gateway connector for testing."""

    def __init__(self):
        super().__init__(
            connector_name="test_connector",
            chain="solana",
            network="mainnet-beta",
            address="test_address",
            trading_pairs=["SOL-USDC"],
            trading_required=True,
        )
        self._name = "solana-mainnet-beta"
        self._native_currency = "SOL"

    @property
    def name(self) -> str:
        return self._name


class GatewayBaseEventOrderingTest(unittest.TestCase):
    """Tests for Gateway connector event ordering to prevent regression."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.ev_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(cls.ev_loop)

        cls.base_asset = "SOL"
        cls.quote_asset = "USDC"
        cls.trading_pair = f"{cls.base_asset}-{cls.quote_asset}"

    def setUp(self) -> None:
        super().setUp()
        self.connector = MockGatewayConnector()
        self.connector._set_current_timestamp(1640000000.0)
        self._initialize_event_loggers()
        self.events_received: List[str] = []

    def _initialize_event_loggers(self):
        """Set up event loggers to track event order."""
        self.buy_order_completed_logger = EventLogger()
        self.buy_order_created_logger = EventLogger()
        self.sell_order_created_logger = EventLogger()
        self.order_filled_logger = EventLogger()

        events_and_loggers = [
            (MarketEvent.BuyOrderCompleted, self.buy_order_completed_logger),
            (MarketEvent.BuyOrderCreated, self.buy_order_created_logger),
            (MarketEvent.SellOrderCreated, self.sell_order_created_logger),
            (MarketEvent.OrderFilled, self.order_filled_logger),
        ]

        for event, logger in events_and_loggers:
            self.connector.add_listener(event, logger)

    def async_run_with_timeout(self, coroutine, timeout: float = 1):
        return self.ev_loop.run_until_complete(asyncio.wait_for(coroutine, timeout))

    def test_start_tracking_order_emits_order_created_event_for_buy(self):
        """Verify that start_tracking_order emits OrderCreated event immediately for buy orders."""
        order_id = "buy-SOL-USDC-123456"

        self.connector.start_tracking_order(
            order_id=order_id,
            trading_pair=self.trading_pair,
            trade_type=TradeType.BUY,
            price=Decimal("100"),
            amount=Decimal("1.0"),
            order_type=OrderType.AMM_SWAP,
            is_approval=False,
        )

        # Check BuyOrderCreatedEvent was emitted
        self.assertEqual(1, len(self.buy_order_created_logger.event_log))
        event = self.buy_order_created_logger.event_log[0]
        self.assertIsInstance(event, BuyOrderCreatedEvent)
        self.assertEqual(event.order_id, order_id)
        self.assertEqual(event.trading_pair, self.trading_pair)
        self.assertEqual(event.amount, Decimal("1.0"))

    def test_start_tracking_order_emits_order_created_event_for_sell(self):
        """Verify that start_tracking_order emits OrderCreated event immediately for sell orders."""
        order_id = "sell-SOL-USDC-123456"

        self.connector.start_tracking_order(
            order_id=order_id,
            trading_pair=self.trading_pair,
            trade_type=TradeType.SELL,
            price=Decimal("100"),
            amount=Decimal("1.0"),
            order_type=OrderType.AMM_SWAP,
            is_approval=False,
        )

        # Check SellOrderCreatedEvent was emitted
        self.assertEqual(1, len(self.sell_order_created_logger.event_log))
        event = self.sell_order_created_logger.event_log[0]
        self.assertIsInstance(event, SellOrderCreatedEvent)
        self.assertEqual(event.order_id, order_id)

    def test_start_tracking_order_does_not_emit_event_for_approval(self):
        """Verify that approval orders do not emit OrderCreated event."""
        order_id = "approve-SOL-123456"

        self.connector.start_tracking_order(
            order_id=order_id,
            trading_pair=self.trading_pair,
            trade_type=TradeType.BUY,
            price=Decimal("0"),
            amount=Decimal("0"),
            order_type=OrderType.AMM_SWAP,
            is_approval=True,
        )

        # No OrderCreated event should be emitted for approvals
        self.assertEqual(0, len(self.buy_order_created_logger.event_log))
        self.assertEqual(0, len(self.sell_order_created_logger.event_log))

    def test_start_tracking_order_sets_state_to_open(self):
        """Verify that order state is OPEN after start_tracking_order (not PENDING_CREATE)."""
        order_id = "buy-SOL-USDC-123456"

        self.connector.start_tracking_order(
            order_id=order_id,
            trading_pair=self.trading_pair,
            trade_type=TradeType.BUY,
            price=Decimal("100"),
            amount=Decimal("1.0"),
            order_type=OrderType.AMM_SWAP,
            is_approval=False,
        )

        # Order should be in OPEN state, not PENDING_CREATE
        order = self.connector._order_tracker.fetch_order(order_id)
        self.assertIsNotNone(order)
        self.assertEqual(order.current_state, OrderState.OPEN)
        self.assertTrue(order.is_open)

    def test_approval_order_stays_in_pending_approval_state(self):
        """Verify that approval orders remain in PENDING_APPROVAL state."""
        order_id = "approve-SOL-123456"

        self.connector.start_tracking_order(
            order_id=order_id,
            trading_pair=self.trading_pair,
            trade_type=TradeType.BUY,
            price=Decimal("0"),
            amount=Decimal("0"),
            order_type=OrderType.AMM_SWAP,
            is_approval=True,
        )

        order = self.connector._order_tracker.fetch_order(order_id)
        self.assertIsNotNone(order)
        self.assertEqual(order.current_state, OrderState.PENDING_APPROVAL)

    def test_no_duplicate_order_created_on_order_update(self):
        """Verify that process_order_update does not emit duplicate OrderCreated event."""
        order_id = "buy-SOL-USDC-123456"

        # Start tracking emits OrderCreated
        self.connector.start_tracking_order(
            order_id=order_id,
            trading_pair=self.trading_pair,
            trade_type=TradeType.BUY,
            price=Decimal("100"),
            amount=Decimal("1.0"),
            order_type=OrderType.AMM_SWAP,
            is_approval=False,
        )

        self.assertEqual(1, len(self.buy_order_created_logger.event_log))

        # Process order update to FILLED state
        order_update = OrderUpdate(
            client_order_id=order_id,
            exchange_order_id="tx_hash_123",
            trading_pair=self.trading_pair,
            update_timestamp=self.connector.current_timestamp,
            new_state=OrderState.FILLED,
        )

        # Force the order to be considered completely filled
        order = self.connector._order_tracker.fetch_order(order_id)
        order.completely_filled_event.set()

        update_future = self.connector._order_tracker.process_order_update(order_update)
        self.async_run_with_timeout(update_future)

        # Should still only have 1 OrderCreated event (no duplicate)
        self.assertEqual(1, len(self.buy_order_created_logger.event_log))

    def test_order_filled_event_after_order_created(self):
        """Verify OrderFilled comes after OrderCreated in the event sequence."""
        order_id = "buy-SOL-USDC-123456"
        events_order = []

        # Custom listener to track event order
        def on_buy_created(event_tag, connector, event):
            events_order.append("BuyOrderCreated")

        def on_order_filled(event_tag, connector, event):
            events_order.append("OrderFilled")

        from hummingbot.core.event.event_forwarder import SourceInfoEventForwarder
        created_forwarder = SourceInfoEventForwarder(on_buy_created)
        filled_forwarder = SourceInfoEventForwarder(on_order_filled)

        self.connector.add_listener(MarketEvent.BuyOrderCreated, created_forwarder)
        self.connector.add_listener(MarketEvent.OrderFilled, filled_forwarder)

        # Start tracking - emits OrderCreated
        self.connector.start_tracking_order(
            order_id=order_id,
            trading_pair=self.trading_pair,
            trade_type=TradeType.BUY,
            price=Decimal("100"),
            amount=Decimal("1.0"),
            order_type=OrderType.AMM_SWAP,
            is_approval=False,
        )

        # Process trade update - emits OrderFilled
        trade_update = TradeUpdate(
            trade_id="tx_hash_123",
            client_order_id=order_id,
            exchange_order_id="tx_hash_123",
            trading_pair=self.trading_pair,
            fill_timestamp=self.connector.current_timestamp,
            fill_price=Decimal("100"),
            fill_base_amount=Decimal("1.0"),
            fill_quote_amount=Decimal("100"),
            fee=AddedToCostTradeFee(flat_fees=[TokenAmount("SOL", Decimal("0.001"))]),
        )

        self.connector._order_tracker.process_trade_update(trade_update)

        # Verify event order: OrderCreated should come before OrderFilled
        self.assertEqual(["BuyOrderCreated", "OrderFilled"], events_order)

    def test_full_swap_lifecycle_event_order(self):
        """
        Test the complete swap lifecycle event ordering:
        1. OrderCreated (when order starts tracking)
        2. OrderCompleted (when order state transitions to FILLED)
        3. OrderFilled (when trade update is processed)

        This ensures external systems (like databases) receive events in the correct order.
        """
        order_id = "buy-SOL-USDC-123456"
        events_order = []

        from hummingbot.core.event.event_forwarder import SourceInfoEventForwarder

        def on_buy_created(event_tag, connector, event):
            events_order.append("BuyOrderCreated")

        def on_order_filled(event_tag, connector, event):
            events_order.append("OrderFilled")

        def on_buy_completed(event_tag, connector, event):
            events_order.append("BuyOrderCompleted")

        created_forwarder = SourceInfoEventForwarder(on_buy_created)
        filled_forwarder = SourceInfoEventForwarder(on_order_filled)
        completed_forwarder = SourceInfoEventForwarder(on_buy_completed)

        self.connector.add_listener(MarketEvent.BuyOrderCreated, created_forwarder)
        self.connector.add_listener(MarketEvent.OrderFilled, filled_forwarder)
        self.connector.add_listener(MarketEvent.BuyOrderCompleted, completed_forwarder)

        # Step 1: Start tracking order (emits OrderCreated)
        self.connector.start_tracking_order(
            order_id=order_id,
            trading_pair=self.trading_pair,
            trade_type=TradeType.BUY,
            price=Decimal("100"),
            amount=Decimal("1.0"),
            order_type=OrderType.AMM_SWAP,
            is_approval=False,
        )

        # Step 2: Process order update to FILLED (emits OrderCompleted)
        order = self.connector._order_tracker.fetch_order(order_id)
        order.completely_filled_event.set()

        order_update = OrderUpdate(
            client_order_id=order_id,
            exchange_order_id="tx_hash_123",
            trading_pair=self.trading_pair,
            update_timestamp=self.connector.current_timestamp,
            new_state=OrderState.FILLED,
        )
        update_future = self.connector._order_tracker.process_order_update(order_update)
        self.async_run_with_timeout(update_future)

        # Step 3: Process trade update (emits OrderFilled)
        trade_update = TradeUpdate(
            trade_id="tx_hash_123",
            client_order_id=order_id,
            exchange_order_id="tx_hash_123",
            trading_pair=self.trading_pair,
            fill_timestamp=self.connector.current_timestamp,
            fill_price=Decimal("100"),
            fill_base_amount=Decimal("1.0"),
            fill_quote_amount=Decimal("100"),
            fee=AddedToCostTradeFee(flat_fees=[TokenAmount("SOL", Decimal("0.001"))]),
        )
        self.connector._order_tracker.process_trade_update(trade_update)

        # Verify event order
        self.assertEqual(
            ["BuyOrderCreated", "BuyOrderCompleted", "OrderFilled"],
            events_order,
            "Events must be emitted in order: OrderCreated -> OrderCompleted -> OrderFilled"
        )


class GatewayBaseOrderSizeQuantumTest(unittest.TestCase):
    """Tests for get_order_size_quantum's handling of tokens missing from the token list."""

    def setUp(self) -> None:
        super().setUp()
        self.connector = MockGatewayConnector()
        self.connector._amount_quantum_dict = {"SOL": Decimal("1e-9"), "USDC": Decimal("1e-6")}

    def test_known_tokens_use_their_listed_quantum(self):
        quantum = self.connector.get_order_size_quantum("SOL-USDC", Decimal("1"))
        self.assertEqual(Decimal("1e-6"), quantum)  # max of SOL 1e-9 and USDC 1e-6

    def test_unknown_base_token_falls_back_to_six_decimals(self):
        # Memecoins are traded by mint address (symbols collide), so they don't appear in the
        # symbol-keyed token dict. This used to raise KeyError and crash the order.
        quantum = self.connector.get_order_size_quantum("PUMP-SOL", Decimal("1"))
        self.assertEqual(Decimal("1e-6"), quantum)  # max of the 1e-6 fallback and SOL 1e-9

    def test_both_tokens_unknown_falls_back_to_six_decimals(self):
        quantum = self.connector.get_order_size_quantum("PUMP-WIF", Decimal("1"))
        self.assertEqual(Decimal("1e-6"), quantum)


class GatewayBaseConnectorSettingsRegistrationTest(unittest.TestCase):
    """A Gateway connector self-registers in AllConnectorSettings so it exists whether or
    not the Gateway container / status monitor is running, without a 0.003-vs-0 fee mismatch."""

    def tearDown(self) -> None:
        from hummingbot.client.settings import AllConnectorSettings
        AllConnectorSettings.get_connector_settings().pop("test_connector", None)
        super().tearDown()

    def test_construction_alone_does_not_register(self):
        # Registration happens in start_network (after Gateway validates the name), not in
        # __init__ — so an unstarted / invalid connector never pollutes AllConnectorSettings.
        from hummingbot.client.settings import AllConnectorSettings
        AllConnectorSettings.get_connector_settings().pop("test_connector", None)
        MockGatewayConnector()
        self.assertNotIn("test_connector", AllConnectorSettings.get_connector_settings())

    def test_connector_registers_with_zero_fee_schema(self):
        from hummingbot.client.settings import AllConnectorSettings, ConnectorType
        all_settings = AllConnectorSettings.get_connector_settings()
        all_settings.pop("test_connector", None)

        MockGatewayConnector()._ensure_registered_in_connector_settings()

        self.assertIn("test_connector", all_settings)
        cs = all_settings["test_connector"]
        self.assertEqual(ConnectorType.GATEWAY_DEX, cs.type)
        self.assertEqual(Decimal("0"), cs.trade_fee_schema.maker_percent_fee_decimal)
        self.assertEqual(Decimal("0"), cs.trade_fee_schema.taker_percent_fee_decimal)

    def test_registration_makes_build_trade_fee_not_raise(self):
        # Without registration, build_trade_fee raises "does not exist in AllConnectorSettings".
        from hummingbot.core.utils.estimate_fee import build_trade_fee
        MockGatewayConnector()._ensure_registered_in_connector_settings()
        fee = build_trade_fee(
            "test_connector", False, "SOL", "USDC", OrderType.MARKET, TradeType.SELL, Decimal("1"), Decimal("1"),
        )
        self.assertEqual(Decimal("0"), fee.percent)


class GatewayBaseRetryClassificationTest(unittest.TestCase):
    """The connector retries transport timeouts only; operation errors propagate.

    What a failure means for an operation is the caller's decision — the LP
    executor's CLOSING loop owns close retries (and passes max_retries=0 for a
    single connector attempt per re-entry), so the classifier must never retry
    slippage/simulation-class errors itself.
    """

    def setUp(self) -> None:
        super().setUp()
        self.connector = MockGatewayConnector()

    def test_slippage_is_fail_immediate(self):
        error = Exception("Gateway error: slippage [code: SLIPPAGE_EXCEEDED]")
        action = self.connector._classify_error(error, "close position", 0, 10)
        self.assertEqual(RetryAction.FAIL_IMMEDIATE, action)

    def test_tx_not_confirmed_is_fail_immediate(self):
        error = Exception("Transaction sig not confirmed on-chain [code: TX_NOT_CONFIRMED]")
        action = self.connector._classify_error(error, "close position", 0, 10)
        self.assertEqual(RetryAction.FAIL_IMMEDIATE, action)

    def test_timeout_is_retryable(self):
        error = Exception("Gateway error: pending [code: TRANSACTION_TIMEOUT]")
        action = self.connector._classify_error(error, "execute swap", 0, 10)
        self.assertEqual(RetryAction.RETRY, action)

    def test_timeout_stops_at_zero_budget(self):
        # max_retries=0 (the close path) means one attempt: even a timeout stops.
        error = Exception("Gateway error: pending [code: TRANSACTION_TIMEOUT]")
        action = self.connector._classify_error(error, "close position", 0, 0)
        self.assertEqual(RetryAction.STOP, action)

    def test_unknown_error_is_fail_immediate(self):
        error = Exception("connection reset by peer")
        action = self.connector._classify_error(error, "close position", 0, 10)
        self.assertEqual(RetryAction.FAIL_IMMEDIATE, action)


class GatewayBaseResubmitReconciliationTest(unittest.TestCase):
    """A broadcast-but-unconfirmed transaction must be POLLED to a terminal state,
    never re-submitted while it can still land — re-invoking the operation posts a
    brand-new transaction while every previous pending one remains landable."""

    def setUp(self) -> None:
        super().setUp()
        self.connector = MockGatewayConnector()
        self.connector._chain = "solana"
        self.connector._network = "mainnet-beta"
        self.connector.SIGNATURE_POLL_INTERVAL = 0.001
        # Real value is 120s (it has to outlast a blockhash); the verdict logic is
        # identical at any deadline, so shrink it to keep the suite fast.
        self.connector.SIGNATURE_POLL_TIMEOUT = 0.05
        self.submissions = 0

    def _patch_poll(self, results):
        """Patch the gateway poll to return the given txStatus values in order.

        The last value repeats once the list runs out: a cluster keeps answering, and
        the terminal verdict is now read at the deadline rather than on a streak, so a
        sequence that simply stopped would be testing exhaustion instead of status.
        """
        seq = iter(results)
        last = {"value": None}

        async def fake_poll(chain, network, tx_hash, fail_silently=False):
            try:
                last["value"] = next(seq)
            except StopIteration:
                pass
            return {"txStatus": last["value"]}

        gateway = MagicMock()
        gateway.get_transaction_status = fake_poll
        self.connector._get_gateway_instance = MagicMock(return_value=gateway)

    async def _pending_operation(self):
        self.submissions += 1
        return {"signature": f"sig-{self.submissions}", "status": 0}

    def test_pending_polls_to_confirmed_without_resubmitting(self):
        self._patch_poll([0, 1])
        result = asyncio.run(self.connector._execute_with_retry(
            self._pending_operation, "test swap", max_retries=10))
        self.assertEqual(1, result["status"])
        self.assertEqual("sig-1", result["signature"])
        self.assertEqual(1, self.submissions)  # never re-submitted

    def test_pending_dropped_resubmits_once(self):
        # First submission's signature is still unknown to the cluster at the deadline,
        # by which point its blockhash has expired and it can never land; the second
        # submission confirms inline.
        self._patch_poll([-2])
        original_op = self._pending_operation

        async def operation():
            if self.submissions == 0:
                return await original_op()
            self.submissions += 1
            return {"signature": f"sig-{self.submissions}", "status": 1}

        result = asyncio.run(self.connector._execute_with_retry(
            operation, "test swap", max_retries=10, retry_delay=0.0))
        self.assertEqual(1, result["status"])
        self.assertEqual(2, self.submissions)

    def test_not_found_streak_before_the_deadline_is_not_dropped(self):
        # The regression this deadline exists for: NOT_FOUND early means "the cluster
        # has not seen it YET", and the transaction is still landable until its
        # blockhash expires. Ruling on a streak alone re-submitted a live transaction.
        self._patch_poll([-2, -2, -2, -2, 1])
        result = asyncio.run(self.connector._execute_with_retry(
            self._pending_operation, "test swap", max_retries=10, retry_delay=0.0))
        self.assertEqual(1, result["status"])
        self.assertEqual("sig-1", result["signature"])
        self.assertEqual(1, self.submissions)  # never re-submitted

    def test_still_pending_at_the_deadline_is_unresolved_not_dropped(self):
        # Seen by the cluster but unconfirmed: it may still land, so this must never
        # become a re-submission. TX_UNRESOLVED classifies non-retryable.
        self._patch_poll([0])
        with self.assertRaises(Exception) as ctx:
            asyncio.run(self.connector._execute_with_retry(
                self._pending_operation, "test swap", max_retries=10, retry_delay=0.0))
        self.assertIn("TX_UNRESOLVED", str(ctx.exception))
        self.assertEqual(1, self.submissions)

    def test_a_streak_that_ends_in_pending_is_unresolved_not_dropped(self):
        """The EVM shape: not-found for a while, then seen in the mempool.

        This path is shared with non-Solana chains, where the 120s deadline is not tied
        to anything like a blockhash window and a transaction can stay landable well
        past it. It is safe anyway, for a reason that lives on the Gateway side: EVM's
        eth_getTransactionByHash returns MEMPOOL transactions, so a still-landable
        transaction polls PENDING, not NOT_FOUND (chains/ethereum/routes/poll.ts says
        so in as many words). Any non-NOT_FOUND status resets the streak, and a zero
        streak at the deadline is TX_UNRESOLVED -- which classifies non-retryable.

        So the DROPPED verdict is unreachable for a transaction the node can still see,
        on any chain, whatever the deadline is worth there.
        """
        self._patch_poll([-2, -2, -2, 0])
        with self.assertRaises(Exception) as ctx:
            asyncio.run(self.connector._execute_with_retry(
                self._pending_operation, "test swap", max_retries=10, retry_delay=0.0))
        self.assertIn("TX_UNRESOLVED", str(ctx.exception))
        self.assertEqual(1, self.submissions)  # never re-submitted

    def test_unreadable_polls_are_unresolved_not_dropped(self):
        # An RPC that never answers says nothing about the transaction. Absence of a
        # NOT_FOUND streak is what keeps this off the re-submission path.
        gateway = MagicMock()

        async def failing_poll(chain, network, tx_hash, fail_silently=False):
            raise Exception("RPC unavailable")

        gateway.get_transaction_status = failing_poll
        self.connector._get_gateway_instance = MagicMock(return_value=gateway)
        with self.assertRaises(Exception) as ctx:
            asyncio.run(self.connector._execute_with_retry(
                self._pending_operation, "test swap", max_retries=10, retry_delay=0.0))
        self.assertIn("TX_UNRESOLVED", str(ctx.exception))
        self.assertEqual(1, self.submissions)

    def test_pending_landed_but_failed_raises_typed(self):
        self._patch_poll([-1])
        with self.assertRaises(Exception) as ctx:
            asyncio.run(self.connector._execute_with_retry(
                self._pending_operation, "test swap", max_retries=10))
        self.assertIn("TX_NOT_CONFIRMED", str(ctx.exception))
        self.assertEqual(1, self.submissions)

    def test_timeout_exception_reconciles_signature_before_resubmit(self):
        # Gateway's 504 embeds the signature; if the tx then confirms, the client
        # must NOT re-submit.
        self._patch_poll([1])

        async def operation():
            self.submissions += 1
            raise Exception(
                "Transaction timeout-sig was not confirmed before its blockhash expired. "
                "It most likely did not land [code: TRANSACTION_TIMEOUT]")

        result = asyncio.run(self.connector._execute_with_retry(
            operation, "test swap", max_retries=10, retry_delay=0.0))
        self.assertEqual(1, result["status"])
        self.assertEqual("timeout-sig", result["signature"])
        self.assertEqual(1, self.submissions)

    def test_rate_limited_is_retryable(self):
        error = Exception("Gateway error: too many requests [code: RATE_LIMITED]")
        action = self.connector._classify_error(error, "execute swap", 0, 10)
        self.assertEqual(RetryAction.RETRY, action)

    def test_pending_reconciled_to_confirmed_flags_missing_data(self):
        # The PENDING reply carries no `data` and poll only returns raw chain txData, so
        # the reconciled response must SAY the data is missing instead of passing for a
        # normal confirmation whose amounts merely happen to be absent — callers read
        # those keys with .get(key, 0) and would book real fees/amounts as zero.
        self._patch_poll([1])
        result = asyncio.run(self.connector._execute_with_retry(
            self._pending_operation, "close position", max_retries=10))
        self.assertEqual(1, result["status"])
        self.assertTrue(result[TX_DATA_UNAVAILABLE])
        self.assertNotIn("data", result)

    def test_timeout_reconciled_to_confirmed_flags_missing_data(self):
        self._patch_poll([1])

        async def operation():
            self.submissions += 1
            raise Exception(
                "Transaction timeout-sig was not confirmed before its blockhash expired. "
                "It most likely did not land [code: TRANSACTION_TIMEOUT]")

        result = asyncio.run(self.connector._execute_with_retry(
            operation, "close position", max_retries=10, retry_delay=0.0))
        self.assertTrue(result[TX_DATA_UNAVAILABLE])
        self.assertNotIn("data", result)

    def test_directly_confirmed_response_keeps_its_data_and_is_not_flagged(self):
        async def operation():
            return {"signature": "sig-direct", "status": 1, "data": {"positionAddress": "pos-1"}}

        result = asyncio.run(self.connector._execute_with_retry(operation, "open position"))
        self.assertNotIn(TX_DATA_UNAVAILABLE, result)
        self.assertEqual("pos-1", result["data"]["positionAddress"])


class GatewayBaseNotFoundPollingTest(unittest.TestCase):
    """The status poller must not wait forever on a transaction the chain does not know.

    Gateway reports txStatus NOT_FOUND (-2) for a signature the cluster has never
    seen. Right after submission that is transient, but once the order is older than
    TX_NOT_FOUND_DEADLINE the transaction can no longer land (Solana blockhash
    expiry), so each further miss must feed the tracker's lost-order machinery
    instead of polling as pending forever.
    """

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.ev_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(cls.ev_loop)

    def setUp(self) -> None:
        super().setUp()
        self.connector = MockGatewayConnector()
        self.start_timestamp = 1640000000.0
        self.connector._set_current_timestamp(self.start_timestamp)
        self.order_id = "test-not-found-order"
        self.tx_hash = "5" * 88
        self.connector.start_tracking_order(
            order_id=self.order_id,
            exchange_order_id=self.tx_hash,
            trading_pair="SOL-USDC",
            trade_type=TradeType.BUY,
            price=Decimal("100"),
            amount=Decimal("1"),
        )

    def async_run_with_timeout(self, coroutine, timeout: float = 1):
        return self.ev_loop.run_until_complete(asyncio.wait_for(coroutine, timeout))

    def _poll_with_status(self, tx_status: int):
        gateway_mock = MagicMock()
        gateway_mock.get_transaction_status = AsyncMock(return_value={
            "signature": self.tx_hash,
            "txStatus": tx_status,
            "fee": 0,
        })
        order = self.connector._order_tracker.fetch_tracked_order(self.order_id)
        with patch.object(MockGatewayConnector, "_get_gateway_instance", return_value=gateway_mock):
            self.async_run_with_timeout(self.connector.update_order_status([order]))

    def test_not_found_before_deadline_is_ignored(self):
        self.connector._set_current_timestamp(self.start_timestamp + 10.0)
        self._poll_with_status(-2)
        self.assertEqual(0, self.connector._order_tracker._order_not_found_records[self.order_id])
        self.assertIn(self.order_id, self.connector._order_tracker.active_orders)

    def test_not_found_after_deadline_counts_toward_lost_order_limit(self):
        self.connector._set_current_timestamp(
            self.start_timestamp + self.connector.TX_NOT_FOUND_DEADLINE + 1.0
        )
        self._poll_with_status(-2)
        self.assertEqual(1, self.connector._order_tracker._order_not_found_records[self.order_id])
        self.assertIn(self.order_id, self.connector._order_tracker.active_orders)

    def test_not_found_past_limit_marks_order_lost(self):
        self.connector._set_current_timestamp(
            self.start_timestamp + self.connector.TX_NOT_FOUND_DEADLINE + 1.0
        )
        for _ in range(self.connector._order_tracker.lost_order_count_limit + 1):
            self._poll_with_status(-2)
        self.assertNotIn(self.order_id, self.connector._order_tracker.active_orders)
        self.assertIn(self.order_id, self.connector._order_tracker.lost_orders)

    def test_pending_after_deadline_keeps_waiting(self):
        # PENDING means the chain has seen the transaction - it can still confirm,
        # so age alone must not fail it.
        self.connector._set_current_timestamp(
            self.start_timestamp + self.connector.TX_NOT_FOUND_DEADLINE + 1000.0
        )
        self._poll_with_status(0)
        self.assertEqual(0, self.connector._order_tracker._order_not_found_records[self.order_id])
        self.assertIn(self.order_id, self.connector._order_tracker.active_orders)


class GatewayBaseWalletBindingTest(unittest.TestCase):
    """A wallet pinned in the Gateway config must reach the connector, never the default wallet."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.ev_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(cls.ev_loop)

    def tearDown(self) -> None:
        from hummingbot.client.settings import AllConnectorSettings
        AllConnectorSettings.get_connector_settings().pop("pinned_wallet_connector", None)
        super().tearDown()

    @staticmethod
    def _connector(gateway_config, address):
        class PinnedWalletConnector(GatewayBase):
            def __init__(self):
                super().__init__(
                    connector_name="pinned_wallet_connector",
                    chain="solana",
                    network="mainnet-beta",
                    address=address,
                    trading_pairs=["SOL-USDC"],
                    trading_required=False,
                    gateway_config=gateway_config,
                )

            @property
            def name(self) -> str:
                return "solana-mainnet-beta"

        return PinnedWalletConnector()

    def test_assert_wallet_binding_accepts_matching_wallet(self):
        assert_wallet_binding("0xAbCd", "0xabcd")

    def test_assert_wallet_binding_accepts_case_difference_on_evm(self):
        assert_wallet_binding("0xAbCd", "0xabcd", chain="binance-smart-chain")

    def test_assert_wallet_binding_accepts_matching_solana_wallet(self):
        wallet = "So11111111111111111111111111111111111111112"
        assert_wallet_binding(wallet, wallet, chain="solana")

    def test_assert_wallet_binding_rejects_case_difference_on_solana(self):
        with self.assertRaises(ValueError):
            assert_wallet_binding(
                "So11111111111111111111111111111111111111112",
                "so11111111111111111111111111111111111111112",
                chain="solana",
            )

    def test_assert_wallet_binding_ignores_unpinned_wallet(self):
        assert_wallet_binding(None, "0xdefault")
        assert_wallet_binding("", "0xdefault")

    def test_assert_wallet_binding_rejects_mismatch(self):
        with self.assertRaises(ValueError):
            assert_wallet_binding("0xabcd", "0xdefault")

    def test_assert_wallet_binding_rejects_missing_resolution(self):
        with self.assertRaises(ValueError):
            assert_wallet_binding("0xabcd", None)

    def test_start_network_keeps_pinned_wallet(self):
        pinned = "0x0000000000000000000000000000000000000001"
        connector = self._connector(GatewayConfigMap(gateway_wallet_address=pinned), pinned)
        gateway = MagicMock()
        gateway.get_configuration = AsyncMock(return_value=None)
        connector._get_gateway_instance = lambda: gateway
        connector.get_chain_info = AsyncMock(return_value=None)
        connector.load_token_data = AsyncMock(return_value=None)

        self.ev_loop.run_until_complete(connector.start_network())

        self.assertEqual(pinned, connector.address)
        self.ev_loop.run_until_complete(connector.stop_network())

    def test_start_network_refuses_to_fall_back_to_default_wallet(self):
        pinned = "0x0000000000000000000000000000000000000001"
        connector = self._connector(GatewayConfigMap(gateway_wallet_address=pinned), None)
        gateway = MagicMock()
        gateway.get_default_wallet = AsyncMock(return_value=("0xdefault", None))
        connector._get_gateway_instance = lambda: gateway

        with self.assertRaisesRegex(ValueError, "Gateway connector wallet mismatch"):
            self.ev_loop.run_until_complete(connector.start_network())


if __name__ == "__main__":
    unittest.main()
