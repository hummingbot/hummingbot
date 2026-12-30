import hashlib
from unittest import TestCase

from hummingbot.connector.exchange.slipway import slipway_signer as signer

KEY = bytes.fromhex("1f" * 32)  # noqa: mock


class SlipwaySignerTests(TestCase):

    def test_parse_private_key(self):
        self.assertEqual(KEY, signer.parse_private_key("0x" + "1F" * 32))
        self.assertEqual(KEY, signer.parse_private_key("  " + "1f" * 32 + "\n"))
        with self.assertRaises(ValueError):
            signer.parse_private_key("1f" * 31)

    def test_public_key_and_address(self):
        self.assertEqual("02505f234a81fe3af88625ebda259dbaec44c72b181e2f64735f8b8ec8d7cf7377",  # noqa: mock
                         signer.public_key(KEY).hex())
        self.assertEqual("slip1767l3dc579pfeegsy0mcgrjrpu5u8m4s8unxcm", signer.address_of(KEY))  # noqa: mock

    def test_signature_is_deterministic_low_s(self):
        sig = signer.sign(KEY, b"slipway")
        self.assertEqual(
            "31ab49d3b5fd7b05e061a7773e37545669ebfd91d46e2b60539c21cb06a5f95d"  # noqa: mock
            "67304cab2d1539414738b3884d17b2cd702061946686de317d9776475117a654",  # noqa: mock
            sig.hex())
        self.assertEqual(sig, signer.sign(KEY, b"slipway"))
        n = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
        self.assertLessEqual(int.from_bytes(sig[32:], "big"), n // 2)

    def test_place_order_msg(self):
        msg = signer.place_order_msg("slip1abc", 2, "buy", "1.25", "2.5")
        self.assertEqual(
            "0a222f736c69707761792e65786368616e67652e76312e4d7367506c6163654f72646572121d0a08736c697031616263"  # noqa: mock
            "100218012204312e32352a0732353030303030",  # noqa: mock
            msg.hex())
        sell = signer.place_order_msg("slip1abc", 2, "sell", "1.25", "2.5", immediate=True)
        self.assertIn(b"\x18\x02", sell)  # side = 2 (sell)
        self.assertTrue(sell.endswith(b"\x30\x01"))  # immediate = true

    def test_cancel_order_msg(self):
        self.assertEqual(
            "0a232f736c69707761792e65786368616e67652e76312e4d736743616e63656c4f72646572120c0a08736c697031616263102a",  # noqa: mock
            signer.cancel_order_msg("slip1abc", 42).hex())

    def test_to_base_units(self):
        self.assertEqual("2500000", signer.to_base_units("2.5"))
        self.assertEqual("1", signer.to_base_units("0.000001"))
        for bad in ("0", "-1", "0.0000001"):
            with self.assertRaises(ValueError):
                signer.to_base_units(bad)

    def test_varint_multi_byte(self):
        self.assertEqual(b"\x10\xac\x02", signer.field_uint(2, 300))
        self.assertEqual(b"", signer.field_uint(2, 0))
        self.assertEqual(b"", signer.field_str(2, ""))

    def test_build_tx_vector(self):
        msg = signer.place_order_msg("slip1abc", 2, "buy", "1.25", "2.5")
        tx = signer.build_tx(KEY, [msg], "slipway-practice-1", 7, 3, 175000, "uusdc", "875")
        self.assertEqual(241, len(tx))
        self.assertEqual("879d9c461a78e6bbc67902e2b9cb33a0ff9490ecfeaa4050fb8dc2cf303a2d43",  # noqa: mock
                         hashlib.sha256(tx).hexdigest())
        self.assertIn(msg, tx)
        self.assertIn(b"uusdc", tx)

    def test_build_tx_without_fee_coins(self):
        msg = signer.cancel_order_msg("slip1abc", 1)
        tx = signer.build_tx(KEY, [msg], "slipway-1", 7, 3, 175000, "uusdc", None)
        self.assertNotIn(b"uusdc", tx)
        self.assertIn(msg, tx)
