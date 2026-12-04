"""The DLMM Pro sample controllers' arithmetic (skills/hummingbot-meteora)."""
import importlib.util
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase

SAMPLES = Path(__file__).resolve().parents[7] / "skills" / "hummingbot-meteora" / "references" / "controllers"


def _load(name: str, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, SAMPLES / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


base = _load("meteora_pro_base", "controllers.generic.meteora_pro_base")
reshaper = _load("meteora_pro_reshaper", "hummingbot_meteora_skill.meteora_pro_reshaper")


def pool(tick: int, price: str = "60") -> SimpleNamespace:
    """What ``around`` reads of a controller: the pool, its tick and spacing."""
    return SimpleNamespace(tick=tick, spacing=4, pool={"price": float(price)})


class TickArithmeticTest(TestCase):
    def test_a_percent_is_a_hundred_ticks(self):
        self.assertEqual(base.ticks_for_pct(Decimal(1)), 100)

    def test_align_rounds_onto_the_spacing_in_the_direction_asked(self):
        self.assertEqual(base.align(-27886, 4, up=False), -27888)
        self.assertEqual(base.align(-27886, 4, up=True), -27884)
        self.assertEqual(base.align(-27888, 4, up=True), -27888)

    def test_a_ladder_steps_away_from_its_first_tick(self):
        self.assertEqual(base.ladder(-27880, 8, 3, up=True), [-27880, -27872, -27864])
        self.assertEqual(base.ladder(-27896, 8, 3, up=False), [-27896, -27904, -27912])

    def test_split_shares_by_weight_and_adds_up(self):
        parts = base.split(Decimal(10), [Decimal(1), Decimal(3)])
        self.assertEqual(parts, [Decimal("2.5"), Decimal("7.5")])


def around(*args):
    return base.MeteoraProController.around(*args)


class AroundTest(TestCase):
    def test_both_tokens_make_a_range_around_the_price(self):
        spot = around(pool(-27886), 100, Decimal(1), Decimal(60), 20)
        self.assertEqual((spot["lowerTick"], spot["upperTick"]), (-27988, -27784))
        self.assertLessEqual(spot["lowerTick"], -27886)
        self.assertGreater(spot["upperTick"], -27886)
        self.assertEqual(spot["bounds"], (-28008, -27764))

    def test_quote_alone_goes_below_the_price_and_waits_for_it(self):
        spot = around(pool(-27886), 100, Decimal("0.0001"), Decimal(60), 20)
        self.assertEqual(spot["baseTokenAmount"], 0)
        self.assertLessEqual(spot["upperTick"], -27886)
        low, high = spot["bounds"]
        width = spot["upperTick"] - spot["lowerTick"]
        # The price may fall into the range (its fill) and rise a range's width past it.
        self.assertEqual((low, high), (spot["lowerTick"] - 20, spot["upperTick"] + width + 20))

    def test_base_alone_goes_above_the_price(self):
        spot = around(pool(-27886), 100, Decimal(1), Decimal("0.01"), 20)
        self.assertEqual(spot["quoteTokenAmount"], 0)
        self.assertGreater(spot["lowerTick"], -27886)

    def test_nothing_held_is_an_error(self):
        with self.assertRaises(RuntimeError):
            around(pool(-27886), 100, Decimal(0), Decimal(0), 20)


class ReshaperPlanTest(TestCase):
    def test_shapes_weigh_the_middle_or_the_edges(self):
        curve = reshaper.weights(5, "curve")
        bid_ask = reshaper.weights(5, "bid_ask")
        self.assertEqual(reshaper.weights(5, "spot"), [Decimal(1)] * 5)
        self.assertEqual(max(curve), curve[2])
        self.assertEqual(min(bid_ask), bid_ask[2])

    def test_the_plan_is_adjacent_slices_on_the_grid(self):
        ranges = reshaper.plan(-27886, 4, 6, 40, "spot", Decimal("0.06"), Decimal(6))
        self.assertEqual(len(ranges), 6)
        for left, right in zip(ranges, ranges[1:]):
            self.assertEqual(left["upperTick"], right["lowerTick"])
        self.assertTrue(all(r["lowerTick"] % 4 == 0 for r in ranges))

    def test_base_funds_slices_above_and_quote_below_the_price(self):
        ranges = reshaper.plan(-27886, 4, 6, 40, "spot", Decimal("0.06"), Decimal(6))
        for r in ranges:
            if r["lowerTick"] > -27886:
                self.assertEqual(r["quoteTokenAmount"], 0)
            if r["upperTick"] <= -27886:
                self.assertEqual(r["baseTokenAmount"], 0)
        self.assertEqual(sum(r["baseTokenAmount"] for r in ranges), Decimal("0.06"))
        self.assertEqual(sum(r["quoteTokenAmount"] for r in ranges), Decimal(6))

    def test_the_slice_holding_the_price_takes_both_tokens_or_neither(self):
        ranges = reshaper.plan(-27886, 4, 6, 40, "spot", Decimal(0), Decimal(6))
        middle = next(r for r in ranges if r["lowerTick"] <= -27886 < r["upperTick"])
        self.assertEqual((middle["baseTokenAmount"], middle["quoteTokenAmount"]), (0, 0))
