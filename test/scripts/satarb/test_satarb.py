# SPDX-License-Identifier: Apache-2.0
import base64
import json
import unittest

from scripts.satarb_payment import NETWORK, URL, USDC, parse_challenge
from scripts.satarb_report import request_body

PAYEE = "0xE103509C233C7304d4f67Cf92Fa1c37754A7368c"


class Tests(unittest.TestCase):
    def test_amounts(self):
        self.assertEqual(
            request_body("0x" + "1" * 40, "100", "0.1")["executionCostUsdc"], "100000"
        )

    def test_precision(self):
        with self.assertRaises(ValueError):
            request_body("0x" + "1" * 40, "0.0000001", "0")

    def test_token(self):
        with self.assertRaises(ValueError):
            request_body("ETH", "100", "0")

    def challenge(self, fee="20000", network=NETWORK, resource=URL):
        return {
            "PAYMENT-REQUIRED": base64.b64encode(
                json.dumps(
                    {
                        "x402Version": 2,
                        "resource": {"url": resource},
                        "accepts": [
                            {
                                "payTo": PAYEE,
                                "extra": {"name": "USD Coin", "version": "2"},
                                "maxTimeoutSeconds": 60,
                                "scheme": "exact",
                                "network": network,
                                "asset": USDC,
                                "amount": fee,
                            }
                        ],
                    }
                ).encode()
            ).decode()
        }

    def test_valid(self):
        self.assertEqual(parse_challenge(self.challenge(), PAYEE)["amount"], "20000")

    def test_fee(self):
        with self.assertRaises(ValueError):
            parse_challenge(self.challenge("20001"), PAYEE)

    def test_network(self):
        with self.assertRaises(ValueError):
            parse_challenge(self.challenge(network="eip155:1"), PAYEE)

    def test_resource(self):
        with self.assertRaises(ValueError):
            parse_challenge(self.challenge(resource="https://example.com"), PAYEE)


if __name__ == "__main__":
    unittest.main()
