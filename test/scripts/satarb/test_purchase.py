# SPDX-License-Identifier: Apache-2.0
import json
import os
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import satarb_payment as pay
from scripts import satarb_report as report
from .test_satarb import PAYEE

PAYER = "0x" + "1" * 40
TX = "0x" + "3" * 64


class Workflow(unittest.TestCase):
    def test_p1_report_survives_rpc_failure(self):
        import sqlite3
        from contextlib import closing
        from pathlib import Path
        with patch.object(pay, "transfer_height", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                report.run_once(self.config)
        with closing(sqlite3.connect(Path.home() / ".satarb" / "orders.sqlite")) as db:
            tx, verified, raw = db.execute(
                "SELECT tx, verified, report FROM orders WHERE id=?",
                (self.config.order_id,),
            ).fetchone()
        self.assertEqual(tx, TX)
        self.assertIsNone(verified)
        self.assertEqual(json.loads(raw), self.result)
        calls = len(self.calls)
        self.assertEqual(pay.reconcile(self.config.order_id), self.result)
        self.assertEqual(len(self.calls), calls)

    def test_p1_stop_after_submission_started(self):
        stop = pay.PaymentStop()
        original = self.server

        def stopping_server(body, key, sig):
            result = original(body, key, sig)
            if sig is not None:
                stop.set()
            return result

        def wallet_approval(typed, **kwargs):
            return self.wallet(
                "eth_signTypedData_v4", [PAYER, json.dumps(typed)]
            )

        with patch.object(pay, "approve", side_effect=wallet_approval):
            with patch.object(report, "post", side_effect=stopping_server):
                self.assertEqual(report.run_once(self.config, stop), self.result)

        self.assertTrue(stop.is_set())
        self.assertEqual(self.signs, 1)
        self.assertEqual(pay.reconcile(self.config.order_id), self.result)

    def test_p1_stop_before_signing(self):
        stop = pay.PaymentStop()
        stop.set()
        self.assertIsNone(report.run_once(self.config, stop))
        self.assertEqual(self.signs, 0)
        self.assertEqual(len(self.calls), 0)

    def test_p1_stop_during_wallet_approval(self):
        stop = pay.PaymentStop()

        def late_approval(typed, **kwargs):
            stop.set()
            return "0x" + "11" * 65

        with patch.object(pay, "approve", side_effect=late_approval):
            with self.assertRaises(InterruptedError):
                report.run_once(self.config, stop)
        self.assertEqual(len(self.calls), 1)


    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.enter_patch(patch.dict(os.environ, HOME=home.name, USERPROFILE=home.name))
        self.enter_patch(
            patch.object(
                pay,
                "approve",
                side_effect=lambda typed: self.wallet(
                    "eth_signTypedData_v4", [PAYER, json.dumps(typed)]
                ),
            )
        )
        self.enter_patch(patch.object(pay, "recovered", return_value=PAYER))
        self.enter_patch(patch.object(pay, "rpc", side_effect=self.wallet))
        self.enter_patch(patch.object(report, "post", side_effect=self.server))
        self.config = SimpleNamespace(
            authorize_payment=True,
            token=PAYER,
            amount_usdc=100,
            execution_cost_usdc="0.1",
            customer_address=PAYER,
            recipient=PAYEE,
            order_id="customer-01",
            lifetime_limit_atomic=40000,
        )
        self.offer = {
            "scheme": "exact",
            "network": pay.NETWORK,
            "asset": pay.USDC,
            "amount": "20000",
            "payTo": PAYEE,
            "maxTimeoutSeconds": 60,
            "extra": {"name": "USD Coin", "version": "2"},
        }
        self.settlement = {
            "success": True,
            "network": pay.NETWORK,
            "payer": PAYER,
            "transaction": TX,
        }
        self.result = {
            "report": {"synthetic": True},
            "receipt": dict(self.settlement, amount="20000"),
        }
        self.calls = []
        self.signs = 0
        self.final = "0xa"
        self.amount = 20000
        self.status = "0x1"
        self.bad_nonce = False

    def enter_patch(self, p):
        p.start()
        self.addCleanup(p.stop)

    def server(self, body, key, sig):
        self.calls.append((body, key))
        if not sig:
            return (
                402,
                {
                    "PAYMENT-REQUIRED": pay.encode(
                        {
                            "x402Version": 2,
                            "resource": {"url": pay.URL},
                            "accepts": [self.offer],
                        }
                    )
                },
                None,
            )
        signed = pay.decode({"sig": sig}, "sig")
        self.assertEqual(signed["accepted"], self.offer)
        self.assertEqual(signed["payload"]["authorization"], self.auth)
        self.assertEqual(self.calls[0], self.calls[1])
        return (
            200,
            {"PAYMENT-RESPONSE": pay.encode(self.settlement)},
            self.result,
        )

    def wallet(self, method, params):
        if method == "eth_chainId":
            return "0x2105"
        if method == "eth_signTypedData_v4":
            self.signs += 1
            typed = json.loads(params[1])
            self.assertEqual(typed["domain"]["verifyingContract"], pay.USDC)
            self.assertEqual(typed["domain"]["chainId"], 8453)
            self.auth = typed["message"]
            self.assertEqual(
                (self.auth["from"], self.auth["to"], self.auth["value"]),
                (PAYER, self.offer["payTo"], "20000"),
            )
            return "0x" + "ab" * 65
        if method == "eth_getBlockByNumber":
            return {"number": self.final, "hash": TX}
        self.assertEqual(method, "eth_getTransactionReceipt")
        sender = "0x" + PAYER[2:].zfill(64)
        return {
            "transactionHash": TX,
            "status": self.status,
            "blockNumber": "0xa",
            "blockHash": TX,
            "logs": [
                {
                    "address": pay.USDC,
                    "topics": [
                        pay.USED,
                        sender,
                        TX if self.bad_nonce else self.auth["nonce"],
                    ],
                },
                {
                    "address": pay.USDC,
                    "topics": [
                        pay.TRANSFER,
                        sender,
                        "0x" + PAYEE[2:].lower().zfill(64),
                    ],
                    "data": hex(self.amount),
                },
            ],
        }

    def test_success_and_duplicate(self):
        self.assertEqual(report.run_once(self.config), self.result)
        with self.assertRaises(pay.sqlite3.IntegrityError):
            report.run_once(self.config)
        self.assertEqual(self.signs, 1)
        self.assertEqual(len(self.calls), 2)

    def test_disabled(self):
        self.config.authorize_payment = False
        self.assertIsNone(report.run_once(self.config))
        self.assertFalse(self.calls)

    def test_wrong_recipient(self):
        self.offer["payTo"] = PAYER
        with self.assertRaises(ValueError):
            report.run_once(self.config)
        self.assertEqual(self.signs, 0)

    def test_budget_after_uncertain_response(self):
        self.config.lifetime_limit_atomic = 20000
        self.settlement["success"] = False
        with self.assertRaises(ValueError):
            report.run_once(self.config)
        self.config.order_id = "customer-02"
        with self.assertRaises(ValueError):
            report.run_once(self.config)
        self.assertEqual(self.signs, 1)

    def test_pending(self):
        self.final = "0x9"
        with self.assertRaises(ValueError):
            report.run_once(self.config)
        self.final = "0xb"
        self.assertEqual(pay.reconcile(self.config.order_id), self.result)
        self.assertEqual(self.signs, 1)
        self.assertEqual(len(self.calls), 2)

    def test_bad_nonce(self):
        self.bad_nonce = True
        with self.assertRaises(ValueError):
            report.run_once(self.config)

    def test_failed_receipt(self):
        self.status = "0x0"
        with self.assertRaises(ValueError):
            report.run_once(self.config)

    def test_bad_transfer(self):
        self.amount = 19999
        with self.assertRaises(ValueError):
            report.run_once(self.config)

    def test_lost_response(self):
        def lose(body, key, sig):
            if sig:
                raise TimeoutError
            return self.server(body, key, sig)

        report.post.side_effect = lose
        with self.assertRaises(TimeoutError):
            report.run_once(self.config)

        def replay(body, key, sig):
            self.assertIsNone(sig)
            self.assertEqual((body, key), self.calls[0])
            return 200, {"PAYMENT-RESPONSE": pay.encode(self.settlement)}, self.result

        report.post.side_effect = replay
        self.assertEqual(
            pay.reconcile(self.config.order_id, transaction=TX, recover=True),
            self.result,
        )
        self.assertEqual(self.signs, 1)

    def test_missing_body(self):
        def missing(body, key, sig):
            status, headers, _ = self.server(body, key, sig)
            return status, headers, None

        report.post.side_effect = missing
        with self.assertRaises(ValueError):
            report.run_once(self.config)
        with self.assertRaisesRegex(ValueError, "Settlement verified"):
            pay.reconcile(self.config.order_id)
        report.post.side_effect = self.server
        with self.assertRaises(ValueError):
            pay.reconcile(self.config.order_id, recover=True)
        self.assertEqual(self.signs, 1)

    def test_wrong_signer(self):
        pay.recovered.return_value = PAYEE
        with self.assertRaises(ValueError):
            report.run_once(self.config)
        self.assertEqual(len(self.calls), 1)

    def test_receipt_mismatch(self):
        self.result["receipt"]["amount"] = "20001"
        with self.assertRaises(ValueError):
            report.run_once(self.config)

    def test_wrong_transaction(self):
        self.result["receipt"]["transaction"] = "0x" + "f" * 64
        with self.assertRaises(ValueError):
            report.run_once(self.config)

    def test_body_only_receipt(self):
        def body_only(body, key, sig):
            status, headers, result = self.server(body, key, sig)
            return status, {} if sig else headers, result

        report.post.side_effect = body_only
        self.assertEqual(report.run_once(self.config), self.result)

    def test_untrusted_config(self):
        self.config.recipient = self.offer["payTo"] = "0x" + "4" * 40
        with self.assertRaises(ValueError):
            report.run_once(self.config)
        self.assertFalse(self.calls)

    def test_owner_discovery_r2(self):
        """Owner's discovery terms inside a simulated x402 v2 response."""
        self.assertEqual(pay.URL, "https://satarb.globalbtc.workers.dev/v1/report")
        self.offer = {
            "scheme": "exact",
            "network": "eip155:8453",
            "amount": "20000",
            "asset": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",
            "payTo": "0xe103509c233c7304d4f67cf92fa1c37754a7368c",
            "maxTimeoutSeconds": 120,
            "extra": {"name": "USD Coin", "version": "2"},
        }
        self.assertEqual(self.offer["payTo"], PAYEE.lower())
        with patch("time.time", return_value=1800000000):
            self.assertEqual(report.run_once(self.config), self.result)
        self.assertEqual(int(self.auth["validBefore"]), 1800000120)
        self.assertEqual(self.signs, 1)

    def test_owner_powershell_402(self):
        """Reconstruct the omitted header value from the captured unsigned body."""
        path = Path(__file__).parent / "fixtures" / "satarb-402-2026-12-13.json"
        challenge = json.loads(path.read_text(encoding="utf-8"))
        headers = Message()
        headers["Payment-Required"] = pay.encode(challenge)
        item = pay.parse_challenge(headers, PAYEE)
        self.assertEqual(item, challenge["accepts"][0])
        self.offer = item
        with patch("time.time", return_value=1800000000):
            encoded, nonce = pay.signature(headers, item, PAYER, PAYEE.lower())
        payload = pay.decode({"sig": encoded}, "sig")
        self.assertEqual(payload["resource"], challenge["resource"])
        self.assertEqual(payload["accepted"], item)
        self.assertEqual(payload["payload"]["authorization"]["nonce"], nonce)
        self.assertEqual(int(self.auth["validBefore"]), 1800000120)
        report.post.assert_not_called()

    def test_decline_never_submits(self):
        pay.approve.side_effect = PermissionError()
        with self.assertRaises(PermissionError):
            report.run_once(self.config)
        self.assertEqual(len(self.calls), 1)
        self.assertIsNone(report.post.call_args.args[2])

    def test_zero_limit(self):
        self.config.lifetime_limit_atomic = 0
        with self.assertRaises(ValueError):
            report.run_once(self.config)
        report.post.assert_not_called()
        pay.approve.assert_not_called()

    def test_no_free_report(self):
        report.post.side_effect = None
        report.post.return_value = (200, {}, self.result)
        with self.assertRaises(ValueError):
            report.run_once(self.config)
        pay.approve.assert_not_called()
