# SPDX-License-Identifier: Apache-2.0
import tempfile
import unittest
from unittest.mock import patch

from hummingbot.client.config.client_config_map import ClientConfigMap
from hummingbot.connector.markets_recorder import MarketsRecorder
from hummingbot.model.sql_connection_manager import (
    SQLConnectionManager,
    SQLConnectionType,
)

from scripts.satarb_report import SATARBReport, SATARBReportConfig


class Runtime(unittest.IsolatedAsyncioTestCase):
    async def test_lifecycle(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(MarketsRecorder, "_shared_instance", None),
        ):
            client = ClientConfigMap()
            sql = SQLConnectionManager(
                client, SQLConnectionType.TRADE_FILLS, db_path=tmp + "/test.sqlite"
            )
            MarketsRecorder.get_instance(
                sql, [], "test.yml", "satarb_report", client.market_data_collection
            )
            config = SATARBReportConfig()
            SATARBReport.init_markets(config)
            strategy = SATARBReport({}, config)
            strategy.on_tick()
            self.assertIsNone(strategy._task)

            with patch(
                "scripts.satarb_report.run_once",
                return_value={"report": {"synthetic": True}},
            ) as simulated:
                strategy.config.authorize_payment = True
                strategy.on_tick()
                strategy.on_tick()
                await strategy._task
                simulated.assert_called_once()
                self.assertTrue(strategy.report["report"]["synthetic"])
            await strategy.on_stop()
