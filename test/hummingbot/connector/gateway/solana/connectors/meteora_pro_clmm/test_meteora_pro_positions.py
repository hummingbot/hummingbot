from decimal import Decimal
from unittest import TestCase

from hummingbot.connector.gateway.solana.intents import (
    CHAIN_NETWORK,
    IntentError,
    OpenProPosition,
    ProRange,
    RemoveProRanges,
    SetProDelegate,
    WithdrawProSlots,
)

OWNER = "CuTHT6SidrC1gHAwdJeEaSmy11HmTkcZt3TYfsDJBJJL"
BOT = "PvMHGjxQnX11aixFasDJTWe4UgDgxCwoYj5nGFUcAHA"
POOL = "AdmoAEv4VKu2nUwYt8Ps59SoPnF53yFxQgZD6sFwMZF5"
MINT = "G9B27t94QJHBAC54cFLqCDuMtdcQpzJWysAZShxjcEnV"
SIGNER = dict(chainNetwork=CHAIN_NETWORK, walletAddress=OWNER, fee_payer=OWNER, connector="meteora_pro")


class ProPositionIntentTest(TestCase):
    def test_a_position_opens_with_several_ranges(self):
        intent = OpenProPosition(**SIGNER, poolAddress=POOL, slippagePct=Decimal(1), ranges=(
            ProRange(lowerTick=-28100, upperTick=-27900, baseTokenAmount=Decimal("0.05"), quoteTokenAmount=Decimal(3)),
            ProRange(lowerTick=-27900, upperTick=-27700, baseTokenAmount=Decimal("0.05")),
        ))
        self.assertEqual(len(intent.ranges), 2)
        self.assertEqual(intent.kind, "pro_open")

    def test_a_range_needs_integer_ticks_and_amounts_of_zero_or_more(self):
        for bad in (ProRange(lowerTick=-28100.5, upperTick=-27900),
                    ProRange(lowerTick=-28100, upperTick=-27900, quoteTokenAmount=Decimal(-1))):
            with self.assertRaises(IntentError):
                OpenProPosition(**SIGNER, poolAddress=POOL, slippagePct=Decimal(1), ranges=(bad,))
        with self.assertRaises(IntentError):
            OpenProPosition(**SIGNER, poolAddress=POOL, slippagePct=Decimal(1), ranges=())

    def test_slots_are_named_once_each_within_the_position(self):
        for slots in ((), (0, 0), (64,), (True,)):
            with self.assertRaises(IntentError):
                RemoveProRanges(**SIGNER, positionAddress=MINT, slots=slots)

    def test_a_withdrawal_is_at_most_all_of_a_slot(self):
        with self.assertRaises(IntentError):
            WithdrawProSlots(**SIGNER, positionAddress=MINT, slots=(0,), percentage=Decimal(101))

    def test_a_delegate_mask_adds_the_permission_bits(self):
        grant = SetProDelegate(**SIGNER, address=MINT, delegate=BOT, permissions=("remove", "claim_fee"))
        self.assertEqual(grant.mask, 2 | 4)
        order = SetProDelegate(**SIGNER, address=MINT, isOrder=True, delegate=BOT, permissions=("cancel",))
        self.assertEqual(order.mask, 1)

    def test_a_delegate_is_another_key_with_known_permissions(self):
        with self.assertRaises(IntentError):
            SetProDelegate(**SIGNER, address=MINT, delegate=OWNER, permissions=("remove",))
        with self.assertRaises(IntentError):
            SetProDelegate(**SIGNER, address=MINT, delegate=BOT, permissions=("close",))
        with self.assertRaises(IntentError):
            SetProDelegate(**SIGNER, address=MINT, isOrder=True, delegate=BOT, permissions=("remove",))

    def test_a_revoke_names_no_delegate_and_no_permission(self):
        self.assertEqual(SetProDelegate(**SIGNER, address=MINT).mask, 0)
        with self.assertRaises(IntentError):
            SetProDelegate(**SIGNER, address=MINT, permissions=("remove",))
