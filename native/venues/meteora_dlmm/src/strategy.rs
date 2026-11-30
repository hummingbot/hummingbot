//! Ported from @meteora-ag/dlmm 1.7.5 (ISC, see LICENSE-THIRD-PARTY),
//! `helpers/rebalance/rebalancePosition.ts`,
//! `helpers/rebalance/liquidity_strategy/{spot,curve,bidAsk,index}.ts` and
//! `helpers/index.ts`: the Spot, Curve and BidAsk distributions as the
//! rebalance endpoint takes them (a base amount and a per-bin delta for each
//! side), and the slippage bounds a deposit carries.

use condor_tx_core::{Error, Result};
use num_traits::{Signed, Zero};

use crate::bn::{bn, div, is_neg, shln, shrn, to_u64, Bn};
use crate::math::{pow, q_price_base_factor, q_price_from_id};
use crate::SCALE_OFFSET;

/// `StrategyType`: how a deposit spreads over its bins.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Strategy {
    Spot,
    Curve,
    BidAsk,
}

impl Strategy {
    /// The SDK's numbering (`strategyType`): 0 Spot, 1 Curve, 2 BidAsk.
    pub fn from_index(index: u8) -> Result<Self> {
        match index {
            0 => Ok(Self::Spot),
            1 => Ok(Self::Curve),
            2 => Ok(Self::BidAsk),
            other => Err(Error::new(format!(
                "strategy {other} is not Spot (0), Curve (1) or BidAsk (2)"
            ))),
        }
    }
}

/// The deposit a bin receives.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BinAmount {
    pub bin_id: i64,
    pub amount_x: Bn,
    pub amount_y: Bn,
}

/// `{ x0, y0, deltaX, deltaY }`: each side's amount in its first bin and how
/// it changes per bin away from the active one.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Parameters {
    pub x0: Bn,
    pub y0: Bn,
    pub delta_x: Bn,
    pub delta_y: Bn,
}

impl Parameters {
    fn zero() -> Self {
        Self {
            x0: bn(0),
            y0: bn(0),
            delta_x: bn(0),
            delta_y: bn(0),
        }
    }
}

/// `getAmountInBinsBidSide`.
pub fn amount_in_bins_bid_side(
    active_id: i64,
    min_delta: i64,
    max_delta: i64,
    delta_y: &Bn,
    y0: &Bn,
) -> Vec<BinAmount> {
    ((active_id + min_delta)..=(active_id + max_delta))
        .map(|bin_id| BinAmount {
            bin_id,
            amount_x: bn(0),
            amount_y: y0 + delta_y * bn(active_id - bin_id),
        })
        .collect()
}

/// `getAmountInBinsAskSide`.
pub fn amount_in_bins_ask_side(
    active_id: i64,
    bin_step: u16,
    min_delta: i64,
    max_delta: i64,
    delta_x: &Bn,
    x0: &Bn,
) -> Vec<BinAmount> {
    let min_bin = active_id + min_delta;
    let max_bin = active_id + max_delta;
    let base = q_price_base_factor(bin_step);
    let mut inverse_base_price = pow(&base, -max_bin);
    let mut bins = Vec::new();
    for bin_id in (min_bin..=max_bin).rev() {
        let total_delta_x = delta_x * bn(bin_id - active_id);
        let amount_x = shrn(&((x0 + total_delta_x) * &inverse_base_price), SCALE_OFFSET);
        bins.push(BinAmount {
            bin_id,
            amount_x,
            amount_y: bn(0),
        });
        inverse_base_price = shrn(&(&inverse_base_price * &base), SCALE_OFFSET);
    }
    bins.reverse();
    bins
}

fn only_bid_side(max_delta: i64, favor_x: bool) -> bool {
    if favor_x {
        max_delta < 0
    } else {
        max_delta <= 0
    }
}

fn only_ask_side(min_delta: i64, favor_x: bool) -> bool {
    if favor_x {
        min_delta >= 0
    } else {
        min_delta > 0
    }
}

/// `toAmountIntoBins`: what each bin of `[active+min_delta, active+max_delta]` receives.
#[allow(clippy::too_many_arguments)]
pub fn amount_into_bins(
    active_id: i64,
    min_delta: i64,
    max_delta: i64,
    delta_x: &Bn,
    delta_y: &Bn,
    x0: &Bn,
    y0: &Bn,
    bin_step: u16,
    favor_x: bool,
) -> Vec<BinAmount> {
    if only_bid_side(max_delta, favor_x) {
        return amount_in_bins_bid_side(active_id, min_delta, max_delta, delta_y, y0);
    }
    if only_ask_side(min_delta, favor_x) {
        return amount_in_bins_ask_side(active_id, bin_step, min_delta, max_delta, delta_x, x0);
    }
    let (bid_end, ask_start) = if favor_x { (-1, 0) } else { (0, 1) };
    let mut bins = amount_in_bins_bid_side(active_id, min_delta, bid_end, delta_y, y0);
    bins.extend(amount_in_bins_ask_side(
        active_id, bin_step, ask_start, max_delta, delta_x, x0,
    ));
    bins
}

fn total_x(bins: &[BinAmount]) -> Bn {
    bins.iter().map(|b| &b.amount_x).sum()
}

fn total_y(bins: &[BinAmount]) -> Bn {
    bins.iter().map(|b| &b.amount_y).sum()
}

/// The SDK's `while (!ok(v)) v -= 1`, from `start`: the largest `v <= start`
/// with `ok(v)`. The SDK steps one at a time (and can take millions of steps);
/// every predicate it is used with is monotone (false above a threshold, true
/// at and below it), so a galloping then binary search lands on the same value.
fn step_down(start: Bn, ok: impl Fn(&Bn) -> bool) -> Bn {
    if ok(&start) {
        return start;
    }
    let mut failing = start;
    let mut step = bn(1);
    let passing = loop {
        let candidate = &failing - &step;
        if ok(&candidate) {
            break candidate;
        }
        failing = candidate;
        step *= 2;
    };
    // ok(passing), !ok(failing), passing < failing: the answer is in between.
    let (mut lo, mut hi) = (passing, failing);
    while &hi - &lo > bn(1) {
        let mid = (&lo + &hi) / 2;
        if ok(&mid) {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    lo
}

/// The SDK's `while (below(v)) v += 1`, from `start`: the smallest `v >= start`
/// with `!below(v)`, `below` monotone (true under a threshold).
fn step_up(start: Bn, below: impl Fn(&Bn) -> bool) -> Bn {
    if !below(&start) {
        return start;
    }
    let mut passing = start;
    let mut step = bn(1);
    let failing = loop {
        let candidate = &passing + &step;
        if !below(&candidate) {
            break candidate;
        }
        passing = candidate;
        step *= 2;
    };
    let (mut lo, mut hi) = (passing, failing);
    while &hi - &lo > bn(1) {
        let mid = (&lo + &hi) / 2;
        if below(&mid) {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    hi
}

// --- Spot -----------------------------------------------------------------

fn spot_y0(amount_y: &Bn, min_delta: i64, max_delta: i64) -> Result<Bn> {
    if min_delta > max_delta || amount_y <= &bn(0) {
        return Ok(bn(0));
    }
    let (m1, m2) = (-min_delta, -max_delta);
    div(amount_y, &bn(m1 - m2 + 1))
}

fn spot_base_x0(
    amount_x: &Bn,
    min_delta: i64,
    max_delta: i64,
    bin_step: u16,
    active_id: i64,
) -> Result<Bn> {
    let mut total_weight = bn(0);
    let base_factor = q_price_base_factor(bin_step);
    let mut base_price = q_price_from_id(-(active_id + max_delta), bin_step);
    for _ in (active_id + min_delta)..=(active_id + max_delta) {
        total_weight += &base_price;
        base_price = shrn(&(&base_price * &base_factor), SCALE_OFFSET);
    }
    div(&shln(amount_x, SCALE_OFFSET), &total_weight)
}

fn spot_x0(
    amount_x: &Bn,
    min_delta: i64,
    max_delta: i64,
    bin_step: u16,
    active_id: i64,
) -> Result<Bn> {
    if min_delta > max_delta || amount_x <= &bn(0) {
        return Ok(bn(0));
    }
    let start = spot_base_x0(amount_x, min_delta, max_delta, bin_step, active_id)?;
    let x0 = step_up(start, |x0| {
        total_x(&amount_in_bins_ask_side(
            active_id,
            bin_step,
            min_delta,
            max_delta,
            &bn(0),
            x0,
        )) < *amount_x
    });
    Ok(x0 - 1)
}

// --- Curve ----------------------------------------------------------------

fn curve_base_y0(amount_y: &Bn, min_delta: i64, max_delta: i64) -> Result<Bn> {
    if min_delta > max_delta || amount_y <= &bn(0) {
        return Ok(bn(0));
    }
    if min_delta == max_delta {
        return Ok(amount_y.clone());
    }
    let (m1, m2) = (bn(-min_delta), bn(-max_delta));
    let b = &m1 - &m2 + 1;
    let c = &m1 * (&m1 + 1) / 2;
    let d = &m2 * (&m2 - 1) / 2;
    let a = b - div(&(c - d), &(&m1 + 1))?;
    div(amount_y, &a)
}

fn curve_y(amount_y: &Bn, min_delta: i64, max_delta: i64, active_id: i64) -> Result<(Bn, Bn)> {
    if min_delta > max_delta || amount_y.is_zero() {
        return Ok((bn(0), bn(0)));
    }
    let mut base_y0 = curve_base_y0(amount_y, min_delta, max_delta)?;
    loop {
        let delta_y = div(&(-&base_y0), &bn(-min_delta + 1))?;
        let bins = amount_in_bins_bid_side(active_id, min_delta, max_delta, &delta_y, &base_y0);
        if total_y(&bins) > *amount_y {
            base_y0 -= 1;
        } else {
            return Ok((base_y0, delta_y));
        }
    }
}

fn curve_base_x0(
    amount_x: &Bn,
    min_delta: i64,
    max_delta: i64,
    bin_step: u16,
    active_id: i64,
) -> Result<Bn> {
    if min_delta > max_delta || amount_x <= &bn(0) {
        return Ok(bn(0));
    }
    let (mut b, mut c) = (bn(0), bn(0));
    for m in min_delta..=max_delta {
        let pm = q_price_from_id(-(active_id + m), bin_step);
        b += &pm;
        c += div(&(bn(m) * &pm), &bn(max_delta))?;
    }
    div(&shln(amount_x, SCALE_OFFSET), &(b - c))
}

fn curve_x(
    amount_x: &Bn,
    min_delta: i64,
    max_delta: i64,
    bin_step: u16,
    active_id: i64,
) -> Result<(Bn, Bn)> {
    if min_delta > max_delta || amount_x <= &bn(0) {
        return Ok((bn(0), bn(0)));
    }
    let start = curve_base_x0(amount_x, min_delta, max_delta, bin_step, active_id)?;
    let delta_x = div(&(-&start), &bn(max_delta))?;
    let base_x0 = step_down(start, |x0| {
        total_x(&amount_in_bins_ask_side(
            active_id, bin_step, min_delta, max_delta, &delta_x, x0,
        )) <= *amount_x
    });
    Ok((base_x0, delta_x))
}

// --- BidAsk ---------------------------------------------------------------

fn bid_ask_base_delta_y(amount_y: &Bn, min_delta: i64, max_delta: i64) -> Result<Bn> {
    if min_delta > max_delta || amount_y <= &bn(0) {
        return Ok(bn(0));
    }
    if min_delta == max_delta {
        return Ok(amount_y.clone());
    }
    let (m1, m2) = (bn(-min_delta), bn(-max_delta));
    let b = (-&m2 + 1) * (&m1 - &m2 + 1);
    let c = &m1 * (&m1 + 1) / 2;
    let d = &m2 * (&m2 - 1) / 2;
    let a = b + (c - d);
    div(amount_y, &a)
}

fn bid_ask_y(amount_y: &Bn, min_delta: i64, max_delta: i64, active_id: i64) -> Result<(Bn, Bn)> {
    if min_delta > max_delta || amount_y.is_zero() {
        return Ok((bn(0), bn(0)));
    }
    let start = bid_ask_base_delta_y(amount_y, min_delta, max_delta)?;
    let y0 = -&start * bn(-max_delta - 1);
    let delta_y = step_down(start, |delta| {
        total_y(&amount_in_bins_bid_side(
            active_id, min_delta, max_delta, delta, &y0,
        )) <= *amount_y
    });
    Ok((y0, delta_y))
}

fn bid_ask_base_delta_x(
    amount_x: &Bn,
    min_delta: i64,
    max_delta: i64,
    bin_step: u16,
    active_id: i64,
) -> Result<Bn> {
    if min_delta > max_delta || amount_x <= &bn(0) {
        return Ok(bn(0));
    }
    let (mut b, mut c) = (bn(0), bn(0));
    for m in min_delta..=(max_delta + 1) {
        let pm = q_price_from_id(-(active_id + m), bin_step);
        b += bn(min_delta) * &pm;
        c += bn(m) * &pm;
    }
    div(&shln(amount_x, SCALE_OFFSET), &(c - b))
}

fn bid_ask_x(
    amount_x: &Bn,
    min_delta: i64,
    max_delta: i64,
    bin_step: u16,
    active_id: i64,
) -> Result<(Bn, Bn)> {
    if min_delta > max_delta || amount_x <= &bn(0) {
        return Ok((bn(0), bn(0)));
    }
    let start = bid_ask_base_delta_x(amount_x, min_delta, max_delta, bin_step, active_id)?;
    let x0 = bn(-min_delta) * &start + &start;
    let delta_x = step_down(start, |delta| {
        total_x(&amount_in_bins_ask_side(
            active_id, bin_step, min_delta, max_delta, delta, &x0,
        )) <= *amount_x
    });
    Ok((x0, delta_x))
}

/// `findXParameters`: `(base, delta)` for depositing `amount_x` over the ask side.
fn x_parameters(
    strategy: Strategy,
    amount_x: &Bn,
    min_delta: i64,
    max_delta: i64,
    bin_step: u16,
    active_id: i64,
) -> Result<(Bn, Bn)> {
    match strategy {
        Strategy::Spot => Ok((
            spot_x0(amount_x, min_delta, max_delta, bin_step, active_id)?,
            bn(0),
        )),
        Strategy::Curve => curve_x(amount_x, min_delta, max_delta, bin_step, active_id),
        Strategy::BidAsk => bid_ask_x(amount_x, min_delta, max_delta, bin_step, active_id),
    }
}

/// `findYParameters`: `(base, delta)` for depositing `amount_y` over the bid side.
fn y_parameters(
    strategy: Strategy,
    amount_y: &Bn,
    min_delta: i64,
    max_delta: i64,
    active_id: i64,
) -> Result<(Bn, Bn)> {
    match strategy {
        Strategy::Spot => Ok((spot_y0(amount_y, min_delta, max_delta)?, bn(0))),
        Strategy::Curve => curve_y(amount_y, min_delta, max_delta, active_id),
        Strategy::BidAsk => bid_ask_y(amount_y, min_delta, max_delta, active_id),
    }
}

/// `buildLiquidityStrategyParameters`: the whole deposit's parameters.
#[allow(clippy::too_many_arguments)]
pub fn build_parameters(
    strategy: Strategy,
    amount_x: u64,
    amount_y: u64,
    min_delta: i64,
    max_delta: i64,
    bin_step: u16,
    favor_x: bool,
    active_id: i64,
) -> Result<Parameters> {
    if min_delta > max_delta {
        return Ok(Parameters::zero());
    }
    let (amount_x, amount_y) = (bn(amount_x), bn(amount_y));
    let only_y = max_delta < 0 || (max_delta == 0 && !favor_x);
    let only_x = min_delta > 0 || (min_delta == 0 && favor_x);
    if only_y {
        let (y0, delta_y) = y_parameters(strategy, &amount_y, min_delta, max_delta, active_id)?;
        return Ok(Parameters {
            x0: bn(0),
            delta_x: bn(0),
            y0,
            delta_y,
        });
    }
    if only_x {
        let (x0, delta_x) = x_parameters(
            strategy, &amount_x, min_delta, max_delta, bin_step, active_id,
        )?;
        return Ok(Parameters {
            x0,
            delta_x,
            y0: bn(0),
            delta_y: bn(0),
        });
    }
    let (bid_max, ask_min) = if favor_x { (-1, 0) } else { (0, 1) };
    let (y0, delta_y) = y_parameters(strategy, &amount_y, min_delta, bid_max, active_id)?;
    let (x0, delta_x) = x_parameters(strategy, &amount_x, ask_min, max_delta, bin_step, active_id)?;
    Ok(Parameters {
        x0,
        y0,
        delta_x,
        delta_y,
    })
}

/// `resetUninvolvedLiquidityParams`: zero the side a chunk does not reach.
pub fn reset_uninvolved(
    min_delta: i64,
    max_delta: i64,
    favor_x: bool,
    p: &Parameters,
) -> Parameters {
    let bid_end = if favor_x { -1 } else { 0 };
    let ask_start = bid_end + 1;
    let mut out = p.clone();
    if max_delta <= bid_end {
        out.delta_x = bn(0);
        out.x0 = bn(0);
    }
    if min_delta >= ask_start {
        out.delta_y = bn(0);
        out.y0 = bn(0);
    }
    out
}

/// `buildBitFlagAndNegateStrategyParameters`: magnitudes, with a flag bit for
/// each negative one (x0 1, y0 2, deltaX 4, deltaY 8).
pub fn bit_flag_and_magnitudes(p: &Parameters) -> Result<(u8, [u64; 4])> {
    let mut flag = 0u8;
    let mut out = [0u64; 4];
    for (i, (value, bit)) in [(&p.x0, 1u8), (&p.y0, 2), (&p.delta_x, 4), (&p.delta_y, 8)]
        .into_iter()
        .enumerate()
    {
        if is_neg(value) {
            flag |= bit;
        }
        if let Some(slot) = out.get_mut(i) {
            *slot = to_u64(&value.abs(), "a strategy parameter")?;
        }
    }
    Ok((flag, out))
}

/// `getAndCapMaxActiveBinSlippage` (and `initializePositionAndAddLiquidityByStrategy`'s
/// own copy, which is handed basis points): ceil(slippage / (bin_step / 100))
/// in JavaScript's floating point, or 3 with no slippage.
pub fn max_active_bin_slippage(slippage: Option<f64>, bin_step: u16) -> f64 {
    match slippage {
        Some(s) if s != 0.0 => (s / (f64::from(bin_step) / 100.0)).ceil(),
        _ => f64::from(crate::MAX_ACTIVE_BIN_SLIPPAGE),
    }
}

/// Round a non-negative integer, read as having `scale` decimal places, to 20
/// significant digits, half up: decimal.js's default precision and rounding.
fn round_20(value: &Bn) -> Bn {
    let digits = value.to_string().trim_start_matches('-').len();
    if digits <= 20 {
        return value.clone();
    }
    let unit = num_traits::pow(bn(10), digits - 20);
    let half = &unit / 2;
    ((value + half) / &unit) * unit
}

/// `getSlippageMaxAmount(amount, slippage_pct)`: floor(amount·(100+s)/100)
/// computed in decimal.js (20 significant digits); u64::MAX at 100%.
/// `slippage_bps` is the percentage in hundredths.
pub fn slippage_max_amount(amount: &Bn, slippage_bps: u64) -> Result<u64> {
    if slippage_bps == 10_000 {
        return Ok(u64::MAX);
    }
    // amount × (10000 + bps) / 100 carries two decimals: scale by 10^4 so the
    // division by 100 is exact too.
    let product = round_20(&(amount * bn(10_000 + slippage_bps) * bn(100)));
    let quotient = round_20(&(product / bn(100)));
    to_u64(&(quotient / bn(10_000)), "the maximum deposit")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn slippage_max_amount_floors() {
        assert_eq!(slippage_max_amount(&bn(1_000_000), 100).unwrap(), 1_010_000);
        assert_eq!(slippage_max_amount(&bn(999), 150).unwrap(), 1013);
        assert_eq!(slippage_max_amount(&bn(5), 10_000).unwrap(), u64::MAX);
    }

    #[test]
    fn max_active_bin_slippage_is_javascripts() {
        assert_eq!(max_active_bin_slippage(Some(1.0), 4), 25.0);
        assert_eq!(max_active_bin_slippage(Some(100.0), 4), 2500.0);
        assert_eq!(max_active_bin_slippage(None, 4), 3.0);
    }
}
