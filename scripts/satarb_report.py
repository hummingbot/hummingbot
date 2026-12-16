# SPDX-License-Identifier: Apache-2.0
"""Optional Hummingbot V2 SATARB report requester. One customer-authorized report per order."""

import asyncio
import json
import os
import re
import urllib.error
import urllib.request
from decimal import Decimal
from http.client import HTTPException

from scripts.satarb_payment import MERCHANT, URL, PaymentStop, purchase


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def atomic(value):
    number = Decimal(str(value)) * 1000000
    if not number.is_finite() or number < 0 or number != number.to_integral_value():
        raise ValueError(
            "USDC amounts must be nonnegative with at most six decimal places"
        )
    return str(int(number))


def request_body(token, amount, execution_cost):
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", token):
        raise ValueError("Expected a Base token contract address")
    amount_atomic = atomic(amount)
    if int(amount_atomic) <= 0:
        raise ValueError("Amount must be positive")
    return {
        "token": token,
        "usdcAmount": amount_atomic,
        "executionCostUsdc": atomic(execution_cost),
    }


def post(body, order, signature):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Idempotency-Key": order,
    }
    if signature:
        headers["PAYMENT-SIGNATURE"] = signature
    req = urllib.request.Request(URL, data=body, headers=headers, method="POST")
    try:
        response = urllib.request.build_opener(NoRedirect()).open(req, timeout=20)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        if response.getcode() != 200:
            return response.getcode(), response.headers, None
        try:
            raw = response.read(2000001)
            result = json.loads(raw) if len(raw) <= 2000000 else None
        except (OSError, ValueError, HTTPException):
            result = None
        return 200, response.headers, result


def run_once(config, stop_event=None):
    if stop_event is not None and stop_event.is_set():
        return None
    if config.authorize_payment is not True:
        return None
    body = request_body(config.token, config.amount_usdc, config.execution_cost_usdc)
    return purchase(
        post,
        json.dumps(body, separators=(",", ":")).encode(),
        config.order_id,
        config.customer_address,
        config.recipient,
        config.lifetime_limit_atomic,
        stop_event=stop_event,
    )


# Hummingbot is intentionally optional for offline tests.
try:
    from hummingbot.strategy.strategy_v2_base import (
        StrategyV2Base,
        StrategyV2ConfigBase,
    )
except ModuleNotFoundError as exc:
    if exc.name != "hummingbot":
        raise
    StrategyV2Base = None

if StrategyV2Base is not None:

    class SATARBReportConfig(StrategyV2ConfigBase):
        script_file_name: str = os.path.basename(__file__)
        token: str = "0x4200000000000000000000000000000000000006"
        amount_usdc: Decimal = Decimal(100)
        execution_cost_usdc: Decimal = Decimal("0.10")
        authorize_payment: bool = False
        customer_address: str = ""
        recipient: str = MERCHANT
        lifetime_limit_atomic: int = 0
        order_id: str = ""

    class SATARBReport(StrategyV2Base):
        def __init__(self, connectors, config: SATARBReportConfig):
            if connectors or config.controllers_config:
                raise ValueError("Report only. Disable connectors and controllers.")
            super().__init__(connectors, config)
            self.config = config
            self._requested = False
            self._task = None
            self._stop_event = PaymentStop()

        def on_tick(self):
            if self._stop_event.is_set() or self._requested or not self.config.authorize_payment:
                return
            self._requested = True
            self._task = asyncio.create_task(self._report_once())

        async def on_stop(self):
            self._stop_event.set()
            try:
                if self._task is not None:
                    await asyncio.shield(self._task)
            finally:
                await super().on_stop()

        async def _report_once(self):
            try:
                self.report = await asyncio.to_thread(run_once, self.config, self._stop_event)
                if self.report is not None:
                    self.logger().info("SATARB report received and settlement finalized.")
            except Exception as exc:  # noqa: BLE001 - redact wallet and HTTP errors
                self.logger().warning(
                    "SATARB stopped (%s). Reconcile before any new payment.",
                    type(exc).__name__,
                )
