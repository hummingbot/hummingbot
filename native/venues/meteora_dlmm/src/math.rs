//! Ported from @meteora-ag/dlmm 1.7.5 (ISC, see LICENSE-THIRD-PARTY):
//! the SDK's Q64.64 bin math and fees (`helpers/u64xu64_math.ts`,
//! `helpers/math.ts`, `helpers/fee.ts`), ported with BN semantics.

use condor_tx_core::{Error, Result};
use num_traits::{One, Zero};

use crate::bn::{bn, div, divmod, shln, shrn, Bn};
use crate::dlmm::types::{StaticParameters, VariableParameters};
use crate::{BASIS_POINT_MAX, FEE_PRECISION, MAX_FEE_RATE, SCALE_OFFSET};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Rounding {
    Up,
    Down,
}

/// 1.0 in Q64.64.
pub fn one() -> Bn {
    shln(&bn(1), SCALE_OFFSET)
}

fn max_u128() -> Bn {
    shln(&bn(1), 128) - 1
}

const MAX_EXPONENTIAL: u32 = 524_288;

/// `pow(base, exp)`: `base`^`exp` in Q64.64, by the program's 19-bit
/// square-and-multiply; zero when the result is out of range.
pub fn pow(base: &Bn, exp: i64) -> Bn {
    let mut invert = exp < 0;
    if exp == 0 {
        return one();
    }
    let exp = exp.unsigned_abs();
    if exp > u64::from(MAX_EXPONENTIAL) {
        return bn(0);
    }
    let mut squared_base = base.clone();
    let mut result = one();
    if squared_base >= result {
        // MAX / squared_base; squared_base >= 1.0 so it is not zero.
        squared_base = max_u128() / &squared_base;
        invert = !invert;
    }
    for bit in 0..19u32 {
        if bit > 0 {
            squared_base = shrn(&(&squared_base * &squared_base), SCALE_OFFSET);
        }
        if exp & (1u64 << bit) != 0 {
            result = shrn(&(&result * &squared_base), SCALE_OFFSET);
        }
    }
    if result.is_zero() {
        return bn(0);
    }
    if invert {
        result = max_u128() / &result;
    }
    result
}

/// `getQPriceBaseFactor`: 1 + bin_step / 10000 in Q64.64.
pub fn q_price_base_factor(bin_step: u16) -> Bn {
    one() + shln(&bn(bin_step), SCALE_OFFSET) / bn(BASIS_POINT_MAX)
}

/// `getQPriceFromId`: the price of bin `bin_id` in Q64.64.
pub fn q_price_from_id(bin_id: i64, bin_step: u16) -> Bn {
    pow(&q_price_base_factor(bin_step), bin_id)
}

/// `mulDiv(x, y, denominator, rounding)`.
pub fn mul_div(x: &Bn, y: &Bn, denominator: &Bn, rounding: Rounding) -> Result<Bn> {
    let (quotient, remainder) = divmod(&(x * y), denominator)?;
    if rounding == Rounding::Up && !remainder.is_zero() {
        return Ok(quotient + 1);
    }
    Ok(quotient)
}

/// `mulShr(x, y, offset, rounding)`: (x·y) >> offset.
pub fn mul_shr(x: &Bn, y: &Bn, offset: u32, rounding: Rounding) -> Result<Bn> {
    mul_div(x, y, &shln(&bn(1), offset), rounding)
}

/// `shlDiv(x, y, offset, rounding)`: (x << offset) / y.
pub fn shl_div(x: &Bn, y: &Bn, offset: u32, rounding: Rounding) -> Result<Bn> {
    mul_div(x, &shln(&bn(1), offset), y, rounding)
}

/// `getBaseFee`.
pub fn base_fee(bin_step: u16, s: &StaticParameters) -> Bn {
    bn(s.base_factor)
        * bn(bin_step)
        * bn(10)
        * num_traits::pow(bn(10), usize::from(s.base_fee_power_factor))
}

/// `getVariableFee`.
pub fn variable_fee(bin_step: u16, s: &StaticParameters, v: &VariableParameters) -> Result<Bn> {
    if s.variable_fee_control > 0 {
        let vfa_bin = bn(v.volatility_accumulator) * bn(bin_step);
        let square_vfa_bin = &vfa_bin * &vfa_bin;
        let v_fee = bn(s.variable_fee_control) * square_vfa_bin;
        return div(&(v_fee + bn(99_999_999_999u64)), &bn(100_000_000_000u64));
    }
    Ok(bn(0))
}

/// `getTotalFee`: base + variable, capped at 10%.
pub fn total_fee(bin_step: u16, s: &StaticParameters, v: &VariableParameters) -> Result<Bn> {
    let total = base_fee(bin_step, s) + variable_fee(bin_step, s, v)?;
    Ok(total.min(bn(MAX_FEE_RATE)))
}

/// `computeFee`: the fee on an amount that excludes it.
pub fn compute_fee(
    bin_step: u16,
    s: &StaticParameters,
    v: &VariableParameters,
    in_amount: &Bn,
) -> Result<Bn> {
    let total = total_fee(bin_step, s, v)?;
    let denominator = bn(FEE_PRECISION) - &total;
    div(&(in_amount * total + &denominator - 1), &denominator)
}

/// `computeFeeFromAmount`: the fee within an amount that includes it.
pub fn compute_fee_from_amount(
    bin_step: u16,
    s: &StaticParameters,
    v: &VariableParameters,
    in_amount_with_fees: &Bn,
) -> Result<Bn> {
    let total = total_fee(bin_step, s, v)?;
    div(
        &(in_amount_with_fees * total + bn(FEE_PRECISION - 1)),
        &bn(FEE_PRECISION),
    )
}

/// `computeProtocolFee`.
pub fn compute_protocol_fee(fee_amount: &Bn, s: &StaticParameters) -> Bn {
    fee_amount * bn(s.protocol_share) / bn(BASIS_POINT_MAX)
}

/// A bin as the quote reads it.
#[derive(Debug, Clone)]
pub struct QuoteBin {
    pub amount_x: Bn,
    pub amount_y: Bn,
    pub price: Bn,
}

/// What one bin fills.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BinFill {
    pub amount_in: Bn,
    pub amount_out: Bn,
    pub fee: Bn,
    pub protocol_fee: Bn,
}

impl BinFill {
    fn empty() -> Self {
        Self {
            amount_in: bn(0),
            amount_out: bn(0),
            fee: bn(0),
            protocol_fee: bn(0),
        }
    }
}

/// `getOutAmount`.
pub fn out_amount(bin: &QuoteBin, in_amount: &Bn, swap_for_y: bool) -> Result<Bn> {
    if swap_for_y {
        mul_shr(in_amount, &bin.price, SCALE_OFFSET, Rounding::Down)
    } else {
        shl_div(in_amount, &bin.price, SCALE_OFFSET, Rounding::Down)
    }
}

/// `getAmountIn`.
pub fn amount_in(amount_out: &Bn, price: &Bn, swap_for_y: bool) -> Result<Bn> {
    if swap_for_y {
        shl_div(amount_out, price, SCALE_OFFSET, Rounding::Up)
    } else {
        mul_shr(amount_out, price, SCALE_OFFSET, Rounding::Up)
    }
}

fn max_in_out(bin: &QuoteBin, swap_for_y: bool) -> Result<(Bn, Bn)> {
    if swap_for_y {
        let max_out = bin.amount_y.clone();
        let max_in = shl_div(&bin.amount_y, &bin.price, SCALE_OFFSET, Rounding::Up)?;
        Ok((max_in, max_out))
    } else {
        let max_out = bin.amount_x.clone();
        let max_in = mul_shr(&bin.amount_x, &bin.price, SCALE_OFFSET, Rounding::Up)?;
        Ok((max_in, max_out))
    }
}

fn bin_is_dry(bin: &QuoteBin, swap_for_y: bool) -> bool {
    if swap_for_y {
        bin.amount_y.is_zero()
    } else {
        bin.amount_x.is_zero()
    }
}

/// `swapExactInQuoteAtBin`.
pub fn swap_exact_in_quote_at_bin(
    bin: &QuoteBin,
    bin_step: u16,
    s: &StaticParameters,
    v: &VariableParameters,
    in_amount: &Bn,
    swap_for_y: bool,
) -> Result<BinFill> {
    if bin_is_dry(bin, swap_for_y) {
        return Ok(BinFill::empty());
    }
    let (max_in, max_out) = max_in_out(bin, swap_for_y)?;
    let max_fee = compute_fee(bin_step, s, v, &max_in)?;
    let max_in = max_in + &max_fee;
    if *in_amount > max_in {
        let protocol_fee = compute_protocol_fee(&max_fee, s);
        return Ok(BinFill {
            amount_in: max_in,
            amount_out: max_out,
            fee: max_fee,
            protocol_fee,
        });
    }
    let fee = compute_fee_from_amount(bin_step, s, v, in_amount)?;
    let in_after_fee = in_amount - &fee;
    let computed_out = out_amount(bin, &in_after_fee, swap_for_y)?;
    let protocol_fee = compute_protocol_fee(&fee, s);
    Ok(BinFill {
        amount_in: in_amount.clone(),
        amount_out: computed_out.min(max_out),
        fee,
        protocol_fee,
    })
}

/// `swapExactOutQuoteAtBin`.
pub fn swap_exact_out_quote_at_bin(
    bin: &QuoteBin,
    bin_step: u16,
    s: &StaticParameters,
    v: &VariableParameters,
    out: &Bn,
    swap_for_y: bool,
) -> Result<BinFill> {
    if bin_is_dry(bin, swap_for_y) {
        return Ok(BinFill::empty());
    }
    let (max_in, max_out) = max_in_out(bin, swap_for_y)?;
    if *out >= max_out {
        let max_fee = compute_fee(bin_step, s, v, &max_in)?;
        let protocol_fee = compute_protocol_fee(&max_fee, s);
        return Ok(BinFill {
            amount_in: max_in,
            amount_out: max_out,
            fee: max_fee,
            protocol_fee,
        });
    }
    let amount = amount_in(out, &bin.price, swap_for_y)?;
    let fee = compute_fee(bin_step, s, v, &amount)?;
    let protocol_fee = compute_protocol_fee(&fee, s);
    Ok(BinFill {
        amount_in: amount,
        amount_out: out.clone(),
        fee,
        protocol_fee,
    })
}

/// `DLMM.updateReference`: at `now` (seconds, as the SDK's `Date.now() / 1000`).
pub fn update_reference(
    active_id: i32,
    v: &mut VariableParameters,
    s: &StaticParameters,
    now: f64,
) {
    let elapsed = now - v.last_update_timestamp as f64;
    if elapsed >= f64::from(s.filter_period) {
        v.index_reference = active_id;
        if elapsed < f64::from(s.decay_period) {
            // Math.floor(accumulator * reduction / 10000), all small integers.
            let decayed = u64::from(v.volatility_accumulator) * u64::from(s.reduction_factor)
                / u64::from(BASIS_POINT_MAX.unsigned_abs());
            v.volatility_reference = u32::try_from(decayed).unwrap_or(u32::MAX);
        } else {
            v.volatility_reference = 0;
        }
    }
}

/// `DLMM.updateVolatilityAccumulator`.
pub fn update_volatility_accumulator(
    v: &mut VariableParameters,
    s: &StaticParameters,
    active_id: i32,
) {
    let delta_id = (i64::from(v.index_reference) - i64::from(active_id)).unsigned_abs();
    let accumulator =
        u64::from(v.volatility_reference) + delta_id * u64::from(BASIS_POINT_MAX.unsigned_abs());
    v.volatility_accumulator =
        u32::try_from(accumulator.min(u64::from(s.max_volatility_accumulator))).unwrap_or(u32::MAX);
}

/// A pool's fee rate now, as numerators over `FEE_PRECISION`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FeeRate {
    pub base: u64,
    pub variable: u64,
    /// `base + variable`, capped at `MAX_FEE_RATE` (10%).
    pub total: u64,
}

/// `DLMM.getDynamicFee` with its parts: the pool's references brought to
/// `now` (seconds) at its active bin, then the base fee (`base_factor ×
/// bin_step`) and the variable fee off the volatility accumulator. What a
/// trade in the active bin pays now; a trade that crosses bins raises the
/// accumulator as it goes.
pub fn fee_rate(
    active_id: i32,
    bin_step: u16,
    s: &StaticParameters,
    v: &VariableParameters,
    now: f64,
) -> Result<FeeRate> {
    let mut v = *v;
    update_reference(active_id, &mut v, s, now);
    update_volatility_accumulator(&mut v, s, active_id);
    Ok(FeeRate {
        base: crate::bn::to_u64(&base_fee(bin_step, s), "the base fee")?,
        variable: crate::bn::to_u64(&variable_fee(bin_step, s, &v)?, "the variable fee")?,
        total: crate::bn::to_u64(&total_fee(bin_step, s, &v)?, "the total fee")?,
    })
}

/// A u64 amount as the math takes it.
pub fn amount(value: u64) -> Bn {
    bn(value)
}

/// Q64.64 as a float, for display only.
pub fn q_to_f64(value: &Bn) -> f64 {
    use num_traits::ToPrimitive;
    value.to_f64().unwrap_or(f64::NAN) / 2f64.powi(64)
}

/// An error unless `value` is one.
pub fn ensure_one(value: &Bn) -> Result<()> {
    if value.is_one() {
        Ok(())
    } else {
        Err(Error::new(format!("{value} is not one")))
    }
}
