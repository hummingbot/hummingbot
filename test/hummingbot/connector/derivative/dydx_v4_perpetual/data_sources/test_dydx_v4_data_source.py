import asyncio
import time
from decimal import Decimal
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from typing import Awaitable
from unittest.mock import AsyncMock, patch

from hummingbot.connector.derivative.dydx_v4_perpetual import dydx_v4_perpetual_constants as CONSTANTS
from hummingbot.connector.derivative.dydx_v4_perpetual.data_sources.dydx_v4_data_source import DydxPerpetualV4Client
from hummingbot.connector.derivative.dydx_v4_perpetual.dydx_v4_perpetual_derivative import DydxV4PerpetualDerivative


class DydxPerpetualV4ClientTests(IsolatedAsyncioWrapperTestCase):
    # the level is required to receive logs from the data source logger
    level = 0

    @patch("hummingbot.core.utils.trading_pair_fetcher.TradingPairFetcher.fetch_all")
    def setUp(self, _) -> None:
        super().setUp()
        self.async_tasks = []

        self.secret_phrase = "mirror actor skill push coach wait confirm orchard " \
                             "lunch mobile athlete gossip awake miracle matter " \
                             "bus reopen team ladder lazy list timber render wait"
        self._dydx_v4_chain_address = "dydx14zzueazeh0hj67cghhf9jypslcf9sh2n5k6art"
        self.base_asset = "TRX"
        self.quote_asset = "USD"  # linear
        self.trading_pair = "TRX-USD"

        self.exchange = DydxV4PerpetualDerivative(
            dydx_v4_perpetual_secret_phrase=self.secret_phrase,
            dydx_v4_perpetual_chain_address=self._dydx_v4_chain_address,
            trading_pairs=[self.trading_pair],
        )
        self.exchange._margin_fractions[self.trading_pair] = {
            "initial": Decimal(0.1),
            "maintenance": Decimal(0.05),
            "clob_pair_id": "15",
            "atomicResolution": -4,
            "stepBaseQuantums": 1000000,
            "quantumConversionExponent": -9,
            "subticksPerTick": 1000000,
        }
        self.v4_client = DydxPerpetualV4Client(
            self.secret_phrase,
            self._dydx_v4_chain_address,
            self.exchange
        )

    def create_task(self, coroutine: Awaitable) -> asyncio.Task:
        task = self.async_loop.create_task(coroutine)
        self.async_tasks.append(task)
        return task

    @property
    def _order_cancelation_request_successful_mock_response(self):
        return {"txhash": "79DBF373DE9C534EE2DC9D009F32B850DA8D0C73833FAA0FD52C6AE8989EC659",  # noqa: mock
                "raw_log": "[]"}  # noqa: mock

    @property
    def order_creation_request_successful_mock_response(self):
        return {"txhash": "017C130E3602A48E5C9D661CAC657BF1B79262D4B71D5C25B1DA62DE2338DA0E",  # noqa: mock
                "raw_log": "[]"}  # noqa: mock

    def test_calculate_quantums(self):
        result = DydxPerpetualV4Client.calculate_quantums(10, -2, 10)
        self.assertEqual(result, 1000)

    def test_calculate_subticks(self):
        result = DydxPerpetualV4Client.calculate_subticks(10, -2, -9, 1000000)
        self.assertEqual(result, 100000000000000)

    @patch(
        "hummingbot.connector.derivative.dydx_v4_perpetual.data_sources.dydx_v4_data_source.DydxPerpetualV4Client.send_tx_sync_mode")
    async def test_cancel_order(self, send_tx_sync_mode_mock):
        send_tx_sync_mode_mock.return_value = self._order_cancelation_request_successful_mock_response
        result = await (self.v4_client.cancel_order(
            client_id=11,
            clob_pair_id=15,
            order_flags=CONSTANTS.ORDER_FLAGS_LONG_TERM,
            good_til_block_time=int(time.time()) + CONSTANTS.ORDER_EXPIRATION
        ))

        self.assertIn("txhash", result)

    @patch(
        "hummingbot.connector.derivative.dydx_v4_perpetual.data_sources.dydx_v4_data_source.DydxPerpetualV4Client.send_tx_sync_mode")
    async def test_place_order(self, send_tx_sync_mode_mock):
        send_tx_sync_mode_mock.return_value = self.order_creation_request_successful_mock_response
        result = await (self.v4_client.place_order(
            market=self.trading_pair,
            type="LIMIT",
            side="BUY",
            price=10,
            size=1,
            client_id=11,
            post_only=False,
        ))

        self.assertIn("txhash", result)

    async def test_query_account(self):
        sequence, acccount_number = await (self.v4_client.query_account())
        self.assertEqual(acccount_number, 33356)

    def _mock_chain_account(self, chain: dict) -> AsyncMock:
        # Replaces query_account with one that reads the sequence from a fake chain state
        async def query_account():
            self.v4_client.sequence = chain["sequence"]
            self.v4_client.number = 33356
            return chain["sequence"], 33356

        query_account_mock = AsyncMock(side_effect=query_account)
        self.v4_client.query_account = query_account_mock
        return query_account_mock

    async def _cancel_order(self):
        return await self.v4_client.cancel_order(
            client_id=11,
            clob_pair_id=15,
            order_flags=CONSTANTS.ORDER_FLAGS_LONG_TERM,
            good_til_block_time=int(time.time()) + CONSTANTS.ORDER_EXPIRATION
        )

    @patch(
        "hummingbot.connector.derivative.dydx_v4_perpetual.data_sources.dydx_v4_data_source.DydxPerpetualV4Client.send_tx_sync_mode")
    async def test_sequence_advances_after_accepted_broadcast(self, send_tx_sync_mode_mock):
        chain = {"sequence": 100}
        query_account_mock = self._mock_chain_account(chain)
        send_tx_sync_mode_mock.return_value = self._order_cancelation_request_successful_mock_response

        await self._cancel_order()
        self.assertEqual(101, self.v4_client.sequence)

        await self._cancel_order()
        self.assertEqual(102, self.v4_client.sequence)
        # the account is queried once, the sequence is tracked locally afterwards
        self.assertEqual(1, query_account_mock.await_count)

    @patch(
        "hummingbot.connector.derivative.dydx_v4_perpetual.data_sources.dydx_v4_data_source.DydxPerpetualV4Client.send_tx_sync_mode")
    async def test_sequence_not_advanced_and_resynced_after_rejected_broadcast(self, send_tx_sync_mode_mock):
        chain = {"sequence": 100}
        query_account_mock = self._mock_chain_account(chain)
        send_tx_sync_mode_mock.return_value = {
            "txhash": "",
            "raw_log": "failed to execute message; message index: 0: order would exceed equity tier limit",
        }

        result = await self._cancel_order()

        self.assertNotIn(CONSTANTS.ACCOUNT_SEQUENCE_MISMATCH_ERROR, result["raw_log"])
        self.assertEqual(100, self.v4_client.sequence)
        # one query to initialize the account, one to resync after the rejection
        self.assertEqual(2, query_account_mock.await_count)

        send_tx_sync_mode_mock.return_value = self._order_cancelation_request_successful_mock_response
        await self._cancel_order()
        self.assertEqual(101, self.v4_client.sequence)
        self.assertEqual(2, query_account_mock.await_count)

    @patch(
        "hummingbot.connector.derivative.dydx_v4_perpetual.data_sources.dydx_v4_data_source.DydxPerpetualV4Client.send_tx_sync_mode")
    async def test_sequence_not_advanced_and_requeried_after_broadcast_exception(self, send_tx_sync_mode_mock):
        chain = {"sequence": 100}
        query_account_mock = self._mock_chain_account(chain)

        async def raise_after_tx_landed(_):
            # the client sees an error although the transaction was included
            chain["sequence"] += 1
            raise ConnectionError("grpc unavailable")

        send_tx_sync_mode_mock.side_effect = raise_after_tx_landed

        with self.assertRaises(ConnectionError):
            await self._cancel_order()

        self.assertEqual(100, self.v4_client.sequence)
        self.assertEqual(1, query_account_mock.await_count)

        send_tx_sync_mode_mock.side_effect = None
        send_tx_sync_mode_mock.return_value = self._order_cancelation_request_successful_mock_response
        await self._cancel_order()

        # the next call re-queries the account and picks up the on-chain sequence before signing
        self.assertEqual(2, query_account_mock.await_count)
        self.assertEqual(102, self.v4_client.sequence)

    @patch(
        "hummingbot.connector.derivative.dydx_v4_perpetual.data_sources.dydx_v4_data_source.DydxPerpetualV4Client.send_tx_sync_mode")
    async def test_sequence_requeried_after_broadcast_cancelled(self, send_tx_sync_mode_mock):
        chain = {"sequence": 100}
        query_account_mock = self._mock_chain_account(chain)
        tx_landed = asyncio.Event()

        async def hang_after_tx_landed(_):
            # the node accepts the transaction, the caller is cancelled before the response arrives
            chain["sequence"] += 1
            tx_landed.set()
            await asyncio.Event().wait()

        send_tx_sync_mode_mock.side_effect = hang_after_tx_landed

        task = asyncio.create_task(self._cancel_order())
        await tx_landed.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        self.assertEqual(1, query_account_mock.await_count)

        send_tx_sync_mode_mock.side_effect = None
        send_tx_sync_mode_mock.return_value = self._order_cancelation_request_successful_mock_response
        await self._cancel_order()

        # the next call re-queries the account instead of signing with the consumed sequence
        self.assertEqual(2, query_account_mock.await_count)
        self.assertEqual(102, self.v4_client.sequence)

    def test__init__without_secret(self):
        with self.assertRaises(ValueError) as e:
            self.v4_client = DydxPerpetualV4Client(
                '',
                self._dydx_v4_chain_address,
                self.exchange
            )
            self.assertEqual(str(e.exception), "Mnemonic words count is not valid (0)")
