from decimal import Decimal
from unittest import TestCase

from hummingbot.connector.gateway.solana.connectors.meteora_pro_clmm import meteora_pro_clmm_adapter as adapter
from hummingbot.connector.gateway.solana.intents import (
    CHAIN_NETWORK,
    CLMM_CONNECTORS,
    CancelLimitOrder,
    ExecuteClmmSwap,
    IntentError,
    OpenClmmPosition,
    OpenLimitOrder,
    OrderLevel,
)

WALLET = "CuTHT6SidrC1gHAwdJeEaSmy11HmTkcZt3TYfsDJBJJL"
POOL = "AdmoAEv4VKu2nUwYt8Ps59SoPnF53yFxQgZD6sFwMZF5"
# SOL/USDC: 9 and 6 decimals, tick spacing 4.
DX, DY, SPACING = 9, 6, 4
INFO = {"tick_spacing": SPACING, "tick_current_id": -27886}


def order(**fields):
    base = dict(chainNetwork=CHAIN_NETWORK, walletAddress=WALLET, fee_payer=WALLET, connector="meteora_pro")
    return OpenLimitOrder(**{**base, "poolAddress": POOL, **fields})


def position(**fields):
    base = dict(chainNetwork=CHAIN_NETWORK, walletAddress=WALLET, fee_payer=WALLET, connector="meteora_pro",
                poolAddress=POOL, slippagePct=Decimal("1"))
    return OpenClmmPosition(**{**base, **fields})


class TicksTest(TestCase):
    def test_a_tick_is_one_hundredth_of_a_percent(self):
        low, high = adapter.price_at_tick(-27888, DX, DY), adapter.price_at_tick(-27887, DX, DY)
        self.assertAlmostEqual(float(high / low), 1.0001, places=12)
        self.assertAlmostEqual(float(low), 61.5035, places=3)

    def test_a_price_rounds_onto_the_grid_in_the_direction_asked(self):
        price = Decimal("61.5100")
        down = adapter.tick_at_price(price, DX, DY, SPACING, up=False)
        up = adapter.tick_at_price(price, DX, DY, SPACING, up=True)
        self.assertEqual((down, up), (-27888, -27884))
        self.assertLessEqual(adapter.price_at_tick(down, DX, DY), price)
        self.assertGreaterEqual(adapter.price_at_tick(up, DX, DY), price)

    def test_a_price_on_the_grid_is_its_own_tick(self):
        # A hair inside the tick's price, as a price read back from a pool is.
        price = adapter.price_at_tick(-27888, DX, DY)
        self.assertEqual(adapter.tick_at_price(price * Decimal("1.0000001"), DX, DY, SPACING, up=False), -27888)
        self.assertEqual(adapter.tick_at_price(price * Decimal("0.9999999"), DX, DY, SPACING, up=True), -27888)

    def test_a_price_of_zero_is_refused(self):
        with self.assertRaises(adapter.DlmmProError):
            adapter.tick_at_price(Decimal(0), DX, DY, SPACING, up=False)

    def test_the_pool_price_reads_from_its_sqrt_price(self):
        sqrt_price = int(Decimal("1.0001") ** (Decimal(-27888) / 2) * 2 ** 64)
        self.assertAlmostEqual(float(adapter.price_of(sqrt_price, DX, DY)), 61.5035, places=3)


class OpenRangeTest(TestCase):
    def test_prices_widen_onto_the_grid(self):
        lower, upper = adapter.open_ticks(
            position(lowerPrice=Decimal("60.9"), upperPrice=Decimal("62.1"), baseTokenAmount=Decimal("0.01")),
            INFO, DX, DY,
        )
        self.assertEqual((lower % SPACING, upper % SPACING), (0, 0))
        self.assertLessEqual(adapter.price_at_tick(lower, DX, DY), Decimal("60.9"))
        self.assertGreaterEqual(adapter.price_at_tick(upper, DX, DY), Decimal("62.1"))

    def test_an_inverted_range_is_refused(self):
        with self.assertRaises(IntentError):
            adapter.open_ticks(
                position(lowerPrice=Decimal("62.1"), upperPrice=Decimal("60.9"), baseTokenAmount=Decimal("0.01")),
                INFO, DX, DY,
            )


class IntentsTest(TestCase):
    def test_meteora_pro_routes_to_the_adapter(self):
        self.assertEqual(CLMM_CONNECTORS["meteora_pro"], adapter.NAME)
        self.assertEqual(ExecuteClmmSwap.connectors["meteora_pro"], adapter.NAME)
        self.assertEqual(order(side="SELL", levels=(OrderLevel(amount=Decimal("0.05"), tick=-27864),)).adapter, adapter.NAME)

    def test_a_level_names_a_price_or_a_tick_not_both_or_neither(self):
        for level in (OrderLevel(amount=Decimal(1)), OrderLevel(amount=Decimal(1), price=Decimal(60), tick=-27888)):
            with self.assertRaises(IntentError):
                order(side="BUY", levels=(level,))

    def test_an_order_needs_a_level_and_a_side(self):
        with self.assertRaises(IntentError):
            order(side="BUY", levels=())
        with self.assertRaises(IntentError):
            order(side="LONG", levels=(OrderLevel(amount=Decimal(1), tick=-27888),))

    def test_limit_orders_are_meteora_pro_only(self):
        with self.assertRaises(IntentError):
            order(connector="orca", side="BUY", levels=(OrderLevel(amount=Decimal(1), tick=-27888),))
        with self.assertRaises(IntentError):
            CancelLimitOrder(chainNetwork=CHAIN_NETWORK, walletAddress=WALLET, fee_payer=WALLET, connector="orca",
                             orderAddress=POOL)
