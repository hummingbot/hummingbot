//! Ported from MeteoraAg/dynamic-bonding-curve-sdk
//! packages/dynamic-bonding-curve/src/math/{feeMath.ts, poolFees/baseFee.ts,
//! poolFees/feeScheduler.ts, poolFees/rateLimiter.ts, poolFees/dynamicFee.ts} @
//! a28b7239e71899eb52ff7aacac4dec90441885c4 (MIT, see NOTICE).
//!
//! A DBC pool's trading fee: a base fee (a fee scheduler, linear or
//! exponential, or a rate limiter) plus a variable fee from the pool's
//! volatility, capped at 99%, split into the trading (partner and creator),
//! protocol and referral shares.

use super::num::{add, big, div, mul, mul_div, pow_q64, sqrt, sub, Big, Rounding, RESOLUTION};
use super::QuoteError;

pub const FEE_DENOMINATOR: u64 = 1_000_000_000;
pub const MAX_BASIS_POINT: u64 = 10_000;
pub const MAX_FEE_NUMERATOR: u64 = 990_000_000;
pub const PROTOCOL_FEE_PERCENT: u64 = 20;
pub const HOST_FEE_PERCENT: u64 = 20;
pub const DYNAMIC_FEE_SCALING_FACTOR: u64 = 100_000_000_000;
pub const DYNAMIC_FEE_ROUNDING_OFFSET: u64 = 99_999_999_999;
const U16_MAX: i64 = 65_535;

/// `BaseFeeMode`.
pub const FEE_SCHEDULER_LINEAR: u8 = 0;
pub const FEE_SCHEDULER_EXPONENTIAL: u8 = 1;
pub const RATE_LIMITER: u8 = 2;

/// `CollectFeeMode`.
pub const COLLECT_QUOTE_TOKEN: u8 = 0;
pub const COLLECT_OUTPUT_TOKEN: u8 = 1;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TradeDirection {
    BaseToQuote,
    QuoteToBase,
}

/// A config's base fee, as `BaseFeeConfig` and `BaseFeeParameters` hold it.
/// The factors mean, for a fee scheduler: number of periods, period frequency,
/// reduction factor; for a rate limiter: fee increment bps, max limiter
/// duration, reference amount.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BaseFee {
    pub cliff_fee_numerator: u64,
    pub first_factor: u16,
    pub second_factor: u64,
    pub third_factor: u64,
    pub base_fee_mode: u8,
}

/// The dynamic fee's settings the fee math reads; `None` when disabled.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DynamicFee {
    pub bin_step: u16,
    pub variable_fee_control: u32,
}

/// Which side the fee is taken from (`getFeeMode`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FeeMode {
    pub fees_on_input: bool,
    pub fees_on_base_token: bool,
    pub has_referral: bool,
}

pub fn fee_mode(collect_fee_mode: u8, direction: TradeDirection, has_referral: bool) -> FeeMode {
    let (fees_on_input, fees_on_base_token) = if collect_fee_mode == COLLECT_OUTPUT_TOKEN {
        match direction {
            TradeDirection::BaseToQuote => (false, false),
            TradeDirection::QuoteToBase => (false, true),
        }
    } else {
        match direction {
            TradeDirection::BaseToQuote => (false, false),
            TradeDirection::QuoteToBase => (true, false),
        }
    };
    FeeMode {
        fees_on_input,
        fees_on_base_token,
        has_referral,
    }
}

fn n(value: u64) -> Big {
    Big::from(value)
}

/// bps as a fee numerator over `fee_denominator`.
pub fn to_numerator(bps: Big, fee_denominator: Big) -> Result<Big, QuoteError> {
    mul_div(bps, fee_denominator, n(MAX_BASIS_POINT), Rounding::Down)
}

impl BaseFee {
    fn is_scheduler(&self) -> Result<bool, QuoteError> {
        match self.base_fee_mode {
            FEE_SCHEDULER_LINEAR | FEE_SCHEDULER_EXPONENTIAL => Ok(true),
            RATE_LIMITER => Ok(false),
            _ => Err(QuoteError::Math("Invalid base fee mode".into())),
        }
    }

    /// The lowest base fee the config charges (`getMinBaseFeeNumerator`).
    pub fn min_base_fee_numerator(&self) -> Result<Big, QuoteError> {
        if self.is_scheduler()? {
            self.scheduler_fee_by_period(i64::from(self.first_factor))
        } else {
            Ok(n(self.cliff_fee_numerator))
        }
    }

    pub fn base_fee_numerator_from_included_fee_amount(
        &self,
        current_point: u64,
        activation_point: u64,
        direction: TradeDirection,
        included_fee_amount: Big,
    ) -> Result<Big, QuoteError> {
        if self.is_scheduler()? {
            return self.scheduler_fee(current_point, activation_point);
        }
        if self.rate_limiter_applied(current_point, activation_point, direction) {
            rate_limiter_fee_numerator_from_included_amount(
                n(self.cliff_fee_numerator),
                n(self.third_factor),
                n(u64::from(self.first_factor)),
                included_fee_amount,
            )
        } else {
            Ok(n(self.cliff_fee_numerator))
        }
    }

    pub fn base_fee_numerator_from_excluded_fee_amount(
        &self,
        current_point: u64,
        activation_point: u64,
        direction: TradeDirection,
        excluded_fee_amount: Big,
    ) -> Result<Big, QuoteError> {
        if self.is_scheduler()? {
            return self.scheduler_fee(current_point, activation_point);
        }
        if self.rate_limiter_applied(current_point, activation_point, direction) {
            rate_limiter_fee_numerator_from_excluded_amount(
                n(self.cliff_fee_numerator),
                n(self.third_factor),
                n(u64::from(self.first_factor)),
                excluded_fee_amount,
            )
        } else {
            Ok(n(self.cliff_fee_numerator))
        }
    }

    /// Whether a rate limiter raises this trade's fee (`isRateLimiterApplied`):
    /// a quote-to-base trade, within `max_limiter_duration` of activation.
    pub fn rate_limiter_applied(
        &self,
        current_point: u64,
        activation_point: u64,
        direction: TradeDirection,
    ) -> bool {
        if self.base_fee_mode != RATE_LIMITER {
            return false;
        }
        is_rate_limiter_applied(
            current_point,
            activation_point,
            direction,
            self.second_factor,
            self.third_factor,
            u64::from(self.first_factor),
        )
    }

    /// `getBaseFeeNumerator`: the scheduler's fee at `current_point`.
    fn scheduler_fee(&self, current_point: u64, activation_point: u64) -> Result<Big, QuoteError> {
        let period_frequency = self.second_factor;
        if period_frequency == 0 {
            return Ok(n(self.cliff_fee_numerator));
        }
        // BN: (current - activation) / frequency, truncated toward zero.
        let elapsed = i128::from(current_point) - i128::from(activation_point);
        let period = elapsed / i128::from(period_frequency);
        let period = i64::try_from(period).map_err(|_| QuoteError::Math("Math overflow".into()))?;
        self.scheduler_fee_by_period(period)
    }

    /// `getBaseFeeNumeratorByPeriod`.
    fn scheduler_fee_by_period(&self, period: i64) -> Result<Big, QuoteError> {
        let period = period.min(i64::from(self.first_factor));
        if period > U16_MAX {
            return Err(QuoteError::Math("Math overflow".into()));
        }
        let cliff = n(self.cliff_fee_numerator);
        let reduction_factor = n(self.third_factor);
        match self.base_fee_mode {
            FEE_SCHEDULER_LINEAR => {
                let reduction = mul(Big::from(period.unsigned_abs()), reduction_factor)?;
                if period < 0 {
                    add(cliff, reduction)
                } else {
                    sub(cliff, reduction)
                }
            }
            FEE_SCHEDULER_EXPONENTIAL => {
                if period == 0 {
                    return Ok(cliff);
                }
                let one_q64 = Big::from(1u8) << RESOLUTION;
                let bps = div(reduction_factor << RESOLUTION, n(MAX_BASIS_POINT))?;
                let base = sub(one_q64, bps)?;
                let result = pow_q64(base, period)?;
                div(mul(cliff, result)?, one_q64)
            }
            _ => Err(QuoteError::Math("Invalid fee scheduler mode".into())),
        }
    }
}

pub fn is_rate_limiter_applied(
    current_point: u64,
    activation_point: u64,
    direction: TradeDirection,
    max_limiter_duration: u64,
    reference_amount: u64,
    fee_increment_bps: u64,
) -> bool {
    if reference_amount == 0 && max_limiter_duration == 0 && fee_increment_bps == 0 {
        return false;
    }
    if direction == TradeDirection::BaseToQuote {
        return false;
    }
    let last_effective = u128::from(activation_point) + u128::from(max_limiter_duration);
    u128::from(current_point) <= last_effective
}

fn rate_limiter_max_index(
    cliff_fee_numerator: Big,
    fee_increment_bps: Big,
) -> Result<Big, QuoteError> {
    if cliff_fee_numerator > n(MAX_FEE_NUMERATOR) {
        return Err(QuoteError::Math(
            "Cliff fee numerator exceeds maximum fee numerator".into(),
        ));
    }
    let delta = sub(n(MAX_FEE_NUMERATOR), cliff_fee_numerator)?;
    let increment = to_numerator(fee_increment_bps, n(FEE_DENOMINATOR))?;
    if increment.is_zero() {
        return Err(QuoteError::Math(
            "Fee increment numerator cannot be zero".into(),
        ));
    }
    div(delta, increment)
}

/// `getFeeNumeratorFromIncludedAmount` of the rate limiter.
pub fn rate_limiter_fee_numerator_from_included_amount(
    cliff_fee_numerator: Big,
    reference_amount: Big,
    fee_increment_bps: Big,
    included_fee_amount: Big,
) -> Result<Big, QuoteError> {
    if included_fee_amount <= reference_amount {
        return Ok(cliff_fee_numerator);
    }
    let c = cliff_fee_numerator;
    let diff = sub(included_fee_amount, reference_amount)?;
    let a = div(diff, reference_amount)?;
    let b = diff % reference_amount;
    let max_index = rate_limiter_max_index(cliff_fee_numerator, fee_increment_bps)?;
    let i = to_numerator(fee_increment_bps, n(FEE_DENOMINATOR))?;
    let x0 = reference_amount;
    let one = Big::from(1u8);
    let two = Big::from(2u8);

    let trading_fee_numerator = if a < max_index {
        let numerator1 = add(
            add(c, mul(c, a)?)?,
            div(mul(mul(i, a)?, add(a, one)?)?, two)?,
        )?;
        let numerator2 = add(c, mul(i, add(a, one)?)?)?;
        add(mul(x0, numerator1)?, mul(b, numerator2)?)?
    } else {
        let numerator1 = add(
            add(c, mul(c, max_index)?)?,
            div(mul(mul(i, max_index)?, add(max_index, one)?)?, two)?,
        )?;
        let first_fee = mul(x0, numerator1)?;
        let d = sub(a, max_index)?;
        let left_amount = add(mul(d, x0)?, b)?;
        add(first_fee, mul(left_amount, n(MAX_FEE_NUMERATOR))?)?
    };

    let denominator = n(FEE_DENOMINATOR);
    let trading_fee = div(
        sub(add(trading_fee_numerator, denominator)?, one)?,
        denominator,
    )?;
    mul_div(
        trading_fee,
        n(FEE_DENOMINATOR),
        included_fee_amount,
        Rounding::Up,
    )
}

fn rate_limiter_excluded_fee_amount(
    cliff_fee_numerator: Big,
    reference_amount: Big,
    fee_increment_bps: Big,
    included_fee_amount: Big,
) -> Result<Big, QuoteError> {
    let fee_numerator = rate_limiter_fee_numerator_from_included_amount(
        cliff_fee_numerator,
        reference_amount,
        fee_increment_bps,
        included_fee_amount,
    )?;
    let trading_fee = mul_div(
        included_fee_amount,
        fee_numerator,
        n(FEE_DENOMINATOR),
        Rounding::Up,
    )?;
    sub(included_fee_amount, trading_fee)
}

/// `getCheckedAmounts`: (excluded, included, overflowed past u64).
fn rate_limiter_checked_amounts(
    cliff_fee_numerator: Big,
    reference_amount: Big,
    fee_increment_bps: Big,
) -> Result<(Big, Big, bool), QuoteError> {
    let max_index = rate_limiter_max_index(cliff_fee_numerator, fee_increment_bps)?;
    let max_index_input_amount = mul(add(max_index, Big::from(1u8))?, reference_amount)?;
    if max_index_input_amount <= n(u64::MAX) {
        let excluded = rate_limiter_excluded_fee_amount(
            cliff_fee_numerator,
            reference_amount,
            fee_increment_bps,
            max_index_input_amount,
        )?;
        Ok((excluded, max_index_input_amount, false))
    } else {
        let excluded = rate_limiter_excluded_fee_amount(
            cliff_fee_numerator,
            reference_amount,
            fee_increment_bps,
            n(u64::MAX),
        )?;
        Ok((excluded, n(u64::MAX), true))
    }
}

/// `getFeeNumeratorFromExcludedAmount` of the rate limiter.
pub fn rate_limiter_fee_numerator_from_excluded_amount(
    cliff_fee_numerator: Big,
    reference_amount: Big,
    fee_increment_bps: Big,
    excluded_fee_amount: Big,
) -> Result<Big, QuoteError> {
    let excluded_reference = rate_limiter_excluded_fee_amount(
        cliff_fee_numerator,
        reference_amount,
        fee_increment_bps,
        reference_amount,
    )?;
    if excluded_fee_amount <= excluded_reference {
        return Ok(cliff_fee_numerator);
    }
    let (checked_excluded, checked_included, is_overflow) =
        rate_limiter_checked_amounts(cliff_fee_numerator, reference_amount, fee_increment_bps)?;
    if excluded_fee_amount == checked_excluded {
        return rate_limiter_fee_numerator_from_included_amount(
            cliff_fee_numerator,
            reference_amount,
            fee_increment_bps,
            checked_included,
        );
    }

    let d = n(FEE_DENOMINATOR);
    let included_fee_amount = if excluded_fee_amount < checked_excluded {
        let two = Big::from(2u8);
        let four = Big::from(4u8);
        let i = to_numerator(fee_increment_bps, d)?;
        let x0 = reference_amount;
        let c = cliff_fee_numerator;
        let ex = excluded_fee_amount;

        let x = i;
        let y = sub(
            add(mul(mul(two, d)?, x0)?, mul(i, x0)?)?,
            mul(mul(two, c)?, x0)?,
        )?;
        let z = mul(mul(mul(two, ex)?, d)?, x0)?;
        let discriminant = sub(mul(y, y)?, mul(mul(four, x)?, z)?)?;
        let sqrt_discriminant = sqrt(discriminant);
        let first_included = div(sub(y, sqrt_discriminant)?, mul(two, x)?)?;
        let a_plus_one = div(first_included, x0)?;
        let first_excluded = rate_limiter_excluded_fee_amount(
            cliff_fee_numerator,
            reference_amount,
            fee_increment_bps,
            first_included,
        )?;
        let excluded_remaining = sub(excluded_fee_amount, first_excluded)?;
        let remaining_fee_numerator = add(c, mul(i, a_plus_one)?)?;
        let included_remaining = mul_div(
            excluded_remaining,
            d,
            sub(d, remaining_fee_numerator)?,
            Rounding::Up,
        )?;
        add(first_included, included_remaining)?
    } else {
        if is_overflow {
            return Err(QuoteError::Math("Math overflow".into()));
        }
        let excluded_remaining = sub(excluded_fee_amount, checked_excluded)?;
        let included_remaining = mul_div(
            excluded_remaining,
            d,
            sub(d, n(MAX_FEE_NUMERATOR))?,
            Rounding::Up,
        )?;
        add(included_remaining, checked_included)?
    };

    let trading_fee = sub(included_fee_amount, excluded_fee_amount)?;
    let fee_numerator = mul_div(trading_fee, d, included_fee_amount, Rounding::Up)?;
    if fee_numerator < cliff_fee_numerator {
        return Err(QuoteError::Math(
            "Undetermined error: fee numerator less than cliff fee numerator".into(),
        ));
    }
    Ok(fee_numerator)
}

/// `getVariableFeeNumerator`.
pub fn variable_fee_numerator(
    dynamic_fee: Option<DynamicFee>,
    volatility_accumulator: u128,
) -> Result<Big, QuoteError> {
    let Some(dynamic_fee) = dynamic_fee else {
        return Ok(Big::ZERO);
    };
    let volatility_times_bin_step = mul(
        big(volatility_accumulator),
        n(u64::from(dynamic_fee.bin_step)),
    )?;
    let square = mul(volatility_times_bin_step, volatility_times_bin_step)?;
    let v_fee = mul(square, n(u64::from(dynamic_fee.variable_fee_control)))?;
    div(
        add(v_fee, n(DYNAMIC_FEE_ROUNDING_OFFSET))?,
        n(DYNAMIC_FEE_SCALING_FACTOR),
    )
}

/// Base plus variable fee, capped at 99% (`getTotalFeeNumerator`).
pub fn total_fee_numerator(
    base_fee_numerator: Big,
    dynamic_fee: Option<DynamicFee>,
    volatility_accumulator: u128,
) -> Result<Big, QuoteError> {
    let total = add(
        variable_fee_numerator(dynamic_fee, volatility_accumulator)?,
        base_fee_numerator,
    )?;
    Ok(total.min(n(MAX_FEE_NUMERATOR)))
}

/// An amount with its fee split out (`getFeeOnAmount`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FeeOnAmount {
    pub amount: Big,
    pub trading_fee: Big,
    pub protocol_fee: Big,
    pub referral_fee: Big,
}

pub fn fee_on_amount(
    trade_fee_numerator: Big,
    amount: Big,
    has_referral: bool,
) -> Result<FeeOnAmount, QuoteError> {
    let (amount_after_fee, fee) = excluded_fee_amount(trade_fee_numerator, amount)?;
    let (trading_fee, protocol_fee, referral_fee) = split_fees(fee, has_referral)?;
    Ok(FeeOnAmount {
        amount: amount_after_fee,
        trading_fee,
        protocol_fee,
        referral_fee,
    })
}

/// (included − fee, fee), the fee rounded up.
pub fn excluded_fee_amount(
    trade_fee_numerator: Big,
    included_fee_amount: Big,
) -> Result<(Big, Big), QuoteError> {
    let fee = mul_div(
        included_fee_amount,
        trade_fee_numerator,
        n(FEE_DENOMINATOR),
        Rounding::Up,
    )?;
    Ok((sub(included_fee_amount, fee)?, fee))
}

/// (included, fee) for an amount the fee comes on top of.
pub fn included_fee_amount(
    trade_fee_numerator: Big,
    excluded_fee_amount: Big,
) -> Result<(Big, Big), QuoteError> {
    let included = mul_div(
        excluded_fee_amount,
        n(FEE_DENOMINATOR),
        sub(n(FEE_DENOMINATOR), trade_fee_numerator)?,
        Rounding::Up,
    )?;
    Ok((included, sub(included, excluded_fee_amount)?))
}

/// (trading, protocol, referral): 20% to the protocol, 20% of that to a referrer.
pub fn split_fees(fee_amount: Big, has_referral: bool) -> Result<(Big, Big, Big), QuoteError> {
    let protocol_fee = mul_div(fee_amount, n(PROTOCOL_FEE_PERCENT), n(100), Rounding::Down)?;
    let trading_fee = sub(fee_amount, protocol_fee)?;
    let referral_fee = if has_referral {
        mul_div(protocol_fee, n(HOST_FEE_PERCENT), n(100), Rounding::Down)?
    } else {
        Big::ZERO
    };
    Ok((trading_fee, sub(protocol_fee, referral_fee)?, referral_fee))
}
