//! Ported from MeteoraAg/damm-v2-sdk src/math/feeMath.ts, src/math/poolFees/
//! (dynamicFee.ts, baseFee/baseFeesHandler.ts, feeScheduler.ts,
//! feeTimeScheduler.ts, feeMarketCapScheduler.ts, rateLimiter.ts) and
//! src/helpers/feeCodec.ts @ 45009e04539b48b0a8e05fede83d5b5f76c8d286 (MIT, see NOTICE).

use condor_tx_core::{Error, Result};

use super::utils::{
    add, big, div, mul, mul_div, one_q64, pow, rem, sqrt, sub, to_u64, u128_max, u64_max, Big,
    Rounding, BASIS_POINT_MAX, DYNAMIC_FEE_ROUNDING_OFFSET, DYNAMIC_FEE_SCALING_FACTOR,
    FEE_DENOMINATOR, MAX_FEE_BPS_V0, MAX_FEE_BPS_V1, MAX_FEE_NUMERATOR_V0, MAX_FEE_NUMERATOR_V1,
    SCALE_OFFSET, U16_MAX,
};
use crate::cp_amm::types::PoolFeesStruct;

/// A pool's `collect_fee_mode`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CollectFeeMode {
    BothToken,
    OnlyB,
    Compounding,
}

impl CollectFeeMode {
    pub fn from_u8(v: u8) -> Result<Self> {
        match v {
            0 => Ok(Self::BothToken),
            1 => Ok(Self::OnlyB),
            2 => Ok(Self::Compounding),
            _ => Err(Error::new(format!("invalid collect fee mode {v}"))),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TradeDirection {
    AtoB,
    BtoA,
}

/// Where a swap's fee is taken (`getFeeMode`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FeeMode {
    pub fees_on_input: bool,
    pub fees_on_token_a: bool,
    pub has_referral: bool,
}

pub fn fee_mode(
    collect_fee_mode: CollectFeeMode,
    direction: TradeDirection,
    has_referral: bool,
) -> FeeMode {
    let (fees_on_input, fees_on_token_a) = match (collect_fee_mode, direction) {
        (CollectFeeMode::BothToken, TradeDirection::AtoB) => (false, false),
        (CollectFeeMode::BothToken, TradeDirection::BtoA) => (false, true),
        (CollectFeeMode::OnlyB | CollectFeeMode::Compounding, TradeDirection::AtoB) => {
            (false, false)
        }
        (CollectFeeMode::OnlyB | CollectFeeMode::Compounding, TradeDirection::BtoA) => {
            (true, false)
        }
    };
    FeeMode {
        fees_on_input,
        fees_on_token_a,
        has_referral,
    }
}

/// `toNumerator`: bps as a fee numerator over `fee_denominator`.
pub fn to_numerator(bps: u64, fee_denominator: u64) -> Result<Big> {
    mul_div(
        big(bps),
        big(fee_denominator),
        big(BASIS_POINT_MAX),
        Rounding::Down,
    )
}

pub fn max_fee_numerator(fee_version: u8) -> Result<Big> {
    match fee_version {
        0 => Ok(big(MAX_FEE_NUMERATOR_V0)),
        1 => Ok(big(MAX_FEE_NUMERATOR_V1)),
        v => Err(Error::new(format!("invalid pool fee version {v}"))),
    }
}

pub fn max_fee_bps(fee_version: u8) -> Result<u64> {
    match fee_version {
        0 => Ok(MAX_FEE_BPS_V0),
        1 => Ok(MAX_FEE_BPS_V1),
        v => Err(Error::new(format!("invalid pool fee version {v}"))),
    }
}

/// `getFeeInPeriod`: `cliff × (1 − reduction/10_000)^period`.
pub fn fee_in_period(
    cliff_fee_numerator: u64,
    reduction_factor: u64,
    passed_period: u64,
) -> Result<Big> {
    if reduction_factor == 0 {
        return Ok(big(cliff_fee_numerator));
    }
    let bps = div(big(reduction_factor) << SCALE_OFFSET, big(BASIS_POINT_MAX))?;
    let base = sub(one_q64(), bps)?;
    let result = pow(base, passed_period)?;
    if result > u128_max() {
        return Err(Error::new("math overflow in fee_in_period"));
    }
    Ok(mul(result, big(cliff_fee_numerator))? >> SCALE_OFFSET)
}

/// `getDynamicFeeNumerator`.
pub fn dynamic_fee_numerator(
    volatility_accumulator: u128,
    bin_step: u16,
    variable_fee_control: u32,
) -> Result<Big> {
    let vfa_bin = mul(big(volatility_accumulator), big(bin_step))?;
    let square = mul(vfa_bin, vfa_bin)?;
    let v_fee = mul(big(variable_fee_control), square)?;
    div(
        add(v_fee, big(DYNAMIC_FEE_ROUNDING_OFFSET))?,
        big(DYNAMIC_FEE_SCALING_FACTOR),
    )
}

// ── base fee handlers ─────────────────────────────────────────────────────────

/// A pool's base fee, decoded from the 32 bytes of its `base_fee_info`
/// (the pod-aligned layout, mode at byte 8).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BaseFee {
    /// Modes 0 (linear) and 1 (exponential).
    TimeScheduler {
        cliff_fee_numerator: u64,
        number_of_period: u16,
        period_frequency: u64,
        reduction_factor: u64,
        exponential: bool,
    },
    /// Mode 2 (deprecated for new pools; existing ones still trade).
    RateLimiter {
        cliff_fee_numerator: u64,
        fee_increment_bps: u16,
        max_limiter_duration: u32,
        max_fee_bps: u32,
        reference_amount: u64,
    },
    /// Modes 3 (linear) and 4 (exponential).
    MarketCapScheduler {
        cliff_fee_numerator: u64,
        number_of_period: u16,
        sqrt_price_step_bps: u32,
        scheduler_expiration_duration: u32,
        reduction_factor: u64,
        exponential: bool,
    },
}

fn le_u64(d: &[u8; 32], at: usize) -> u64 {
    let mut b = [0u8; 8];
    for (i, x) in b.iter_mut().enumerate() {
        *x = d.get(at + i).copied().unwrap_or(0);
    }
    u64::from_le_bytes(b)
}

fn le_u32(d: &[u8; 32], at: usize) -> u32 {
    let mut b = [0u8; 4];
    for (i, x) in b.iter_mut().enumerate() {
        *x = d.get(at + i).copied().unwrap_or(0);
    }
    u32::from_le_bytes(b)
}

fn le_u16(d: &[u8; 32], at: usize) -> u16 {
    let mut b = [0u8; 2];
    for (i, x) in b.iter_mut().enumerate() {
        *x = d.get(at + i).copied().unwrap_or(0);
    }
    u16::from_le_bytes(b)
}

impl BaseFee {
    /// `getBaseFeeHandlerFromPodAlignedData`.
    pub fn from_pod_aligned(data: &[u8; 32]) -> Result<Self> {
        let cliff_fee_numerator = le_u64(data, 0);
        let mode = data[8];
        match mode {
            0 | 1 => Ok(BaseFee::TimeScheduler {
                cliff_fee_numerator,
                number_of_period: le_u16(data, 14),
                period_frequency: le_u64(data, 16),
                reduction_factor: le_u64(data, 24),
                exponential: mode == 1,
            }),
            2 => Ok(BaseFee::RateLimiter {
                cliff_fee_numerator,
                fee_increment_bps: le_u16(data, 14),
                max_limiter_duration: le_u32(data, 16),
                max_fee_bps: le_u32(data, 20),
                reference_amount: le_u64(data, 24),
            }),
            3 | 4 => Ok(BaseFee::MarketCapScheduler {
                cliff_fee_numerator,
                number_of_period: le_u16(data, 14),
                sqrt_price_step_bps: le_u32(data, 16),
                scheduler_expiration_duration: le_u32(data, 20),
                reduction_factor: le_u64(data, 24),
                exponential: mode == 4,
            }),
            m => Err(Error::new(format!("invalid base fee mode {m}"))),
        }
    }

    /// The base fee numerator for a trade of `amount` fee-included input.
    pub fn numerator_from_included_fee_amount(
        &self,
        current_point: u64,
        activation_point: u64,
        direction: TradeDirection,
        included_fee_amount: Big,
        init_sqrt_price: u128,
        current_sqrt_price: u128,
    ) -> Result<Big> {
        match *self {
            BaseFee::RateLimiter {
                cliff_fee_numerator,
                fee_increment_bps,
                max_limiter_duration,
                max_fee_bps,
                reference_amount,
            } => {
                if is_rate_limiter_applied(
                    reference_amount,
                    max_limiter_duration,
                    max_fee_bps,
                    fee_increment_bps,
                    current_point,
                    activation_point,
                    direction,
                ) {
                    rate_limiter_fee_numerator_from_included_fee_amount(
                        included_fee_amount,
                        reference_amount,
                        cliff_fee_numerator,
                        max_fee_bps,
                        fee_increment_bps,
                    )
                } else {
                    Ok(big(cliff_fee_numerator))
                }
            }
            _ => self.scheduled_numerator(
                current_point,
                activation_point,
                init_sqrt_price,
                current_sqrt_price,
            ),
        }
    }

    /// The base fee numerator for a trade of `amount` fee-excluded input.
    pub fn numerator_from_excluded_fee_amount(
        &self,
        current_point: u64,
        activation_point: u64,
        direction: TradeDirection,
        excluded_fee_amount: Big,
        init_sqrt_price: u128,
        current_sqrt_price: u128,
    ) -> Result<Big> {
        match *self {
            BaseFee::RateLimiter {
                cliff_fee_numerator,
                fee_increment_bps,
                max_limiter_duration,
                max_fee_bps,
                reference_amount,
            } => {
                if is_rate_limiter_applied(
                    reference_amount,
                    max_limiter_duration,
                    max_fee_bps,
                    fee_increment_bps,
                    current_point,
                    activation_point,
                    direction,
                ) {
                    rate_limiter_fee_numerator_from_excluded_fee_amount(
                        excluded_fee_amount,
                        reference_amount,
                        cliff_fee_numerator,
                        max_fee_bps,
                        fee_increment_bps,
                    )
                } else {
                    Ok(big(cliff_fee_numerator))
                }
            }
            _ => self.scheduled_numerator(
                current_point,
                activation_point,
                init_sqrt_price,
                current_sqrt_price,
            ),
        }
    }

    fn scheduled_numerator(
        &self,
        current_point: u64,
        activation_point: u64,
        init_sqrt_price: u128,
        current_sqrt_price: u128,
    ) -> Result<Big> {
        match *self {
            BaseFee::TimeScheduler {
                cliff_fee_numerator,
                number_of_period,
                period_frequency,
                reduction_factor,
                exponential,
            } => time_scheduler_numerator(
                cliff_fee_numerator,
                number_of_period,
                period_frequency,
                reduction_factor,
                exponential,
                current_point,
                activation_point,
            ),
            BaseFee::MarketCapScheduler {
                cliff_fee_numerator,
                number_of_period,
                sqrt_price_step_bps,
                scheduler_expiration_duration,
                reduction_factor,
                exponential,
            } => market_cap_scheduler_numerator(
                cliff_fee_numerator,
                number_of_period,
                sqrt_price_step_bps,
                scheduler_expiration_duration,
                reduction_factor,
                exponential,
                current_point,
                activation_point,
                init_sqrt_price,
                current_sqrt_price,
            ),
            BaseFee::RateLimiter {
                cliff_fee_numerator,
                ..
            } => Ok(big(cliff_fee_numerator)),
        }
    }
}

fn scheduler_numerator_by_period(
    cliff_fee_numerator: u64,
    reduction_factor: u64,
    period: u64,
    exponential: bool,
) -> Result<Big> {
    if exponential {
        if period == 0 {
            return Ok(big(cliff_fee_numerator));
        }
        let bps = div(big(reduction_factor) << 64, big(BASIS_POINT_MAX))?;
        let base = sub(one_q64(), bps)?;
        let result = pow(base, period)?;
        div(mul(big(cliff_fee_numerator), result)?, one_q64())
    } else {
        sub(
            big(cliff_fee_numerator),
            mul(big(period), big(reduction_factor))?,
        )
    }
}

/// `getFeeTimeBaseFeeNumerator`.
pub fn time_scheduler_numerator(
    cliff_fee_numerator: u64,
    number_of_period: u16,
    period_frequency: u64,
    reduction_factor: u64,
    exponential: bool,
    current_point: u64,
    activation_point: u64,
) -> Result<Big> {
    if period_frequency == 0 {
        return Ok(big(cliff_fee_numerator));
    }
    let number_of_period = u64::from(number_of_period);
    let period = if current_point < activation_point {
        number_of_period
    } else {
        ((current_point - activation_point) / period_frequency).min(number_of_period)
    };
    let period = period.min(number_of_period);
    if period > U16_MAX {
        return Err(Error::new("math overflow: fee period"));
    }
    scheduler_numerator_by_period(cliff_fee_numerator, reduction_factor, period, exponential)
}

/// `getFeeMarketCapBaseFeeNumerator`.
#[allow(clippy::too_many_arguments)]
pub fn market_cap_scheduler_numerator(
    cliff_fee_numerator: u64,
    number_of_period: u16,
    sqrt_price_step_bps: u32,
    scheduler_expiration_duration: u32,
    reduction_factor: u64,
    exponential: bool,
    current_point: u64,
    activation_point: u64,
    init_sqrt_price: u128,
    current_sqrt_price: u128,
) -> Result<Big> {
    let number_of_period = u64::from(number_of_period);
    let expiration_point = u128::from(activation_point) + u128::from(scheduler_expiration_duration);
    let period = if u128::from(current_point) > expiration_point || current_point < activation_point
    {
        number_of_period
    } else if current_sqrt_price <= init_sqrt_price {
        0
    } else {
        let passed = div(
            div(
                mul(
                    big(current_sqrt_price - init_sqrt_price),
                    big(BASIS_POINT_MAX),
                )?,
                big(init_sqrt_price),
            )?,
            big(sqrt_price_step_bps),
        )?;
        if passed > big(number_of_period) {
            number_of_period
        } else {
            to_u64(passed, "market cap fee period")?
        }
    };
    scheduler_numerator_by_period(
        cliff_fee_numerator,
        reduction_factor,
        period.min(number_of_period),
        exponential,
    )
}

// ── rate limiter ──────────────────────────────────────────────────────────────

pub fn is_zero_rate_limiter(
    reference_amount: u64,
    max_limiter_duration: u32,
    max_fee_bps: u32,
    fee_increment_bps: u16,
) -> bool {
    reference_amount == 0 && max_limiter_duration == 0 && max_fee_bps == 0 && fee_increment_bps == 0
}

/// `isRateLimiterApplied`: B→A trades within `max_limiter_duration` of
/// activation. A swap it applies to lists the instructions sysvar.
pub fn is_rate_limiter_applied(
    reference_amount: u64,
    max_limiter_duration: u32,
    max_fee_bps: u32,
    fee_increment_bps: u16,
    current_point: u64,
    activation_point: u64,
    direction: TradeDirection,
) -> bool {
    if is_zero_rate_limiter(
        reference_amount,
        max_limiter_duration,
        max_fee_bps,
        fee_increment_bps,
    ) {
        return false;
    }
    if direction == TradeDirection::AtoB {
        return false;
    }
    if current_point < activation_point {
        return false;
    }
    let last = u128::from(activation_point) + u128::from(max_limiter_duration);
    u128::from(current_point) <= last
}

fn rate_limiter_max_index(
    max_fee_bps: u32,
    cliff_fee_numerator: u64,
    fee_increment_bps: u16,
) -> Result<Big> {
    let max_fee_numerator = to_numerator(u64::from(max_fee_bps), FEE_DENOMINATOR)?;
    if big(cliff_fee_numerator) > max_fee_numerator {
        return Err(Error::new(
            "cliffFeeNumerator cannot be greater than maxFeeNumerator",
        ));
    }
    let delta = sub(max_fee_numerator, big(cliff_fee_numerator))?;
    let increment = to_numerator(u64::from(fee_increment_bps), FEE_DENOMINATOR)?;
    if increment.is_zero() {
        return Err(Error::new("feeIncrementNumerator cannot be zero"));
    }
    div(delta, increment)
}

/// `getFeeNumeratorFromIncludedFeeAmount` (rate limiter).
pub fn rate_limiter_fee_numerator_from_included_fee_amount(
    input_amount: Big,
    reference_amount: u64,
    cliff_fee_numerator: u64,
    max_fee_bps: u32,
    fee_increment_bps: u16,
) -> Result<Big> {
    let x0 = big(reference_amount);
    let c = big(cliff_fee_numerator);
    if input_amount <= x0 {
        return Ok(c);
    }
    let max_fee_numerator = to_numerator(u64::from(max_fee_bps), FEE_DENOMINATOR)?;
    let input_minus_ref = sub(input_amount, x0)?;
    let a = div(input_minus_ref, x0)?;
    let b = rem(input_minus_ref, x0)?;
    let max_index = rate_limiter_max_index(max_fee_bps, cliff_fee_numerator, fee_increment_bps)?;
    let i = to_numerator(u64::from(fee_increment_bps), FEE_DENOMINATOR)?;
    let one = big(1u8);
    let two = big(2u8);
    let trading_fee_numerator = if a < max_index {
        let n1 = add(
            add(c, mul(c, a)?)?,
            div(mul(mul(i, a)?, add(a, one)?)?, two)?,
        )?;
        let n2 = add(c, mul(i, add(a, one)?)?)?;
        add(mul(x0, n1)?, mul(b, n2)?)?
    } else {
        let n1 = add(
            add(c, mul(c, max_index)?)?,
            div(mul(mul(i, max_index)?, add(max_index, one)?)?, two)?,
        )?;
        let first = mul(x0, n1)?;
        let d = sub(a, max_index)?;
        let left = add(mul(d, x0)?, b)?;
        add(first, mul(left, max_fee_numerator)?)?
    };
    let denominator = big(FEE_DENOMINATOR);
    let trading_fee = div(
        sub(add(trading_fee_numerator, denominator)?, one)?,
        denominator,
    )?;
    let numerator = mul_div(trading_fee, denominator, input_amount, Rounding::Up)?;
    if numerator > u64_max() {
        return Err(Error::new("math overflow: numerator does not fit in u64"));
    }
    Ok(numerator)
}

fn rate_limiter_excluded_from_included(
    included: Big,
    reference_amount: u64,
    cliff_fee_numerator: u64,
    max_fee_bps: u32,
    fee_increment_bps: u16,
) -> Result<Big> {
    let n = rate_limiter_fee_numerator_from_included_fee_amount(
        included,
        reference_amount,
        cliff_fee_numerator,
        max_fee_bps,
        fee_increment_bps,
    )?;
    Ok(excluded_fee_amount(n, included)?.0)
}

/// `getFeeNumeratorFromExcludedFeeAmount` (rate limiter).
pub fn rate_limiter_fee_numerator_from_excluded_fee_amount(
    excluded: Big,
    reference_amount: u64,
    cliff_fee_numerator: u64,
    max_fee_bps: u32,
    fee_increment_bps: u16,
) -> Result<Big> {
    let x0 = big(reference_amount);
    let c = big(cliff_fee_numerator);
    let excluded_reference = rate_limiter_excluded_from_included(
        x0,
        reference_amount,
        cliff_fee_numerator,
        max_fee_bps,
        fee_increment_bps,
    )?;
    if excluded <= excluded_reference {
        return Ok(c);
    }
    // getCheckedAmounts
    let max_index = rate_limiter_max_index(max_fee_bps, cliff_fee_numerator, fee_increment_bps)?;
    let one = big(1u8);
    let max_index_input = mul(add(max_index, one)?, x0)?;
    let (checked_included, is_overflow) = if max_index_input <= u64_max() {
        (max_index_input, false)
    } else {
        (u64_max(), true)
    };
    let checked_excluded = rate_limiter_excluded_from_included(
        checked_included,
        reference_amount,
        cliff_fee_numerator,
        max_fee_bps,
        fee_increment_bps,
    )?;
    if excluded == checked_excluded {
        return rate_limiter_fee_numerator_from_included_fee_amount(
            checked_included,
            reference_amount,
            cliff_fee_numerator,
            max_fee_bps,
            fee_increment_bps,
        );
    }
    let included = if excluded < checked_excluded {
        let two = big(2u8);
        let four = big(4u8);
        let i = to_numerator(u64::from(fee_increment_bps), FEE_DENOMINATOR)?;
        let d = big(FEE_DENOMINATOR);
        let x = i;
        let y = sub(
            add(mul(mul(two, d)?, x0)?, mul(i, x0)?)?,
            mul(mul(two, c)?, x0)?,
        )?;
        let z = mul(mul(mul(two, excluded)?, d)?, x0)?;
        let discriminant = sub(mul(y, y)?, mul(mul(four, x)?, z)?)?;
        let sqrt_discriminant = sqrt(discriminant)?;
        let first_included = div(sub(y, sqrt_discriminant)?, mul(two, x)?)?;
        let a_plus_one = div(first_included, x0)?;
        let first_excluded = rate_limiter_excluded_from_included(
            first_included,
            reference_amount,
            cliff_fee_numerator,
            max_fee_bps,
            fee_increment_bps,
        )?;
        let remaining_excluded = sub(excluded, first_excluded)?;
        let remaining_numerator = add(c, mul(i, a_plus_one)?)?;
        let (remaining_included, _) = included_fee_amount(remaining_numerator, remaining_excluded)?;
        add(first_included, remaining_included)?
    } else {
        if is_overflow {
            return Err(Error::new(
                "math overflow in getFeeNumeratorFromExcludedFeeAmount",
            ));
        }
        let remaining_excluded = sub(excluded, checked_excluded)?;
        let max_fee_numerator = to_numerator(u64::from(max_fee_bps), FEE_DENOMINATOR)?;
        let (remaining_included, _) = included_fee_amount(max_fee_numerator, remaining_excluded)?;
        add(remaining_included, checked_included)?
    };
    let trading_fee = sub(included, excluded)?;
    let fee_numerator = mul_div(trading_fee, big(FEE_DENOMINATOR), included, Rounding::Up)?;
    if fee_numerator < c {
        return Err(Error::new("feeNumerator is less than cliffFeeNumerator"));
    }
    Ok(fee_numerator)
}

// ── the rate now ──────────────────────────────────────────────────────────────

/// A pool's fee rate now, as numerators over `FEE_DENOMINATOR`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FeeRate {
    pub base: u64,
    pub dynamic: u64,
    /// `base + dynamic`, capped at the pool's fee version's maximum.
    pub total: u64,
}

/// What a trade pays now (`getTotalFeeNumerator` over the base fee in force
/// at `current_point`): a time or market-cap scheduler's fee at this point, a
/// rate limiter's cliff fee (what a trade under its reference amount pays;
/// a larger one pays more), plus the dynamic fee off the pool's volatility
/// accumulator, capped.
pub fn fee_rate(pool: &crate::cp_amm::accounts::Pool, current_point: u64) -> Result<FeeRate> {
    let base = BaseFee::from_pod_aligned(&pool.pool_fees.base_fee.base_fee_info.data)?
        .scheduled_numerator(
            current_point,
            pool.activation_point,
            pool.pool_fees.init_sqrt_price,
            pool.sqrt_price,
        )?;
    let dynamic = if pool.pool_fees.dynamic_fee.initialized != 0 {
        dynamic_fee_numerator(
            pool.pool_fees.dynamic_fee.volatility_accumulator,
            pool.pool_fees.dynamic_fee.bin_step,
            pool.pool_fees.dynamic_fee.variable_fee_control,
        )?
    } else {
        Big::ZERO
    };
    let total = total_fee_numerator(&pool.pool_fees, base, max_fee_numerator(pool.fee_version)?)?;
    Ok(FeeRate {
        base: to_u64(base, "the base fee")?,
        dynamic: to_u64(dynamic, "the dynamic fee")?,
        total: to_u64(total, "the total fee")?,
    })
}

// ── totals and splits ─────────────────────────────────────────────────────────

/// `getTotalFeeNumerator`: base plus dynamic, capped.
pub fn total_fee_numerator(
    pool_fees: &PoolFeesStruct,
    base_fee_numerator: Big,
    max_fee_numerator: Big,
) -> Result<Big> {
    let dynamic = if pool_fees.dynamic_fee.initialized != 0 {
        dynamic_fee_numerator(
            pool_fees.dynamic_fee.volatility_accumulator,
            pool_fees.dynamic_fee.bin_step,
            pool_fees.dynamic_fee.variable_fee_control,
        )?
    } else {
        Big::ZERO
    };
    Ok(add(dynamic, base_fee_numerator)?.min(max_fee_numerator))
}

/// `getTotalTradingFeeFromIncludedFeeAmount`.
#[allow(clippy::too_many_arguments)]
pub fn total_trading_fee_from_included_fee_amount(
    pool_fees: &PoolFeesStruct,
    current_point: u64,
    activation_point: u64,
    included_fee_amount: Big,
    direction: TradeDirection,
    max_fee_numerator: Big,
    init_sqrt_price: u128,
    current_sqrt_price: u128,
) -> Result<Big> {
    let base = BaseFee::from_pod_aligned(&pool_fees.base_fee.base_fee_info.data)?
        .numerator_from_included_fee_amount(
            current_point,
            activation_point,
            direction,
            included_fee_amount,
            init_sqrt_price,
            current_sqrt_price,
        )?;
    total_fee_numerator(pool_fees, base, max_fee_numerator)
}

/// `getTotalTradingFeeFromExcludedFeeAmount`.
#[allow(clippy::too_many_arguments)]
pub fn total_trading_fee_from_excluded_fee_amount(
    pool_fees: &PoolFeesStruct,
    current_point: u64,
    activation_point: u64,
    excluded_fee_amount: Big,
    direction: TradeDirection,
    max_fee_numerator: Big,
    init_sqrt_price: u128,
    current_sqrt_price: u128,
) -> Result<Big> {
    let base = BaseFee::from_pod_aligned(&pool_fees.base_fee.base_fee_info.data)?
        .numerator_from_excluded_fee_amount(
            current_point,
            activation_point,
            direction,
            excluded_fee_amount,
            init_sqrt_price,
            current_sqrt_price,
        )?;
    total_fee_numerator(pool_fees, base, max_fee_numerator)
}

/// A fee split between claiming (LPs), compounding, protocol and referral.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct SplitFees {
    pub claiming_fee: u64,
    pub compounding_fee: u64,
    pub protocol_fee: u64,
    pub referral_fee: u64,
}

/// `splitFees`.
pub fn split_fees(
    pool_fees: &PoolFeesStruct,
    fee_amount: Big,
    has_referral: bool,
) -> Result<SplitFees> {
    let protocol = mul_div(
        fee_amount,
        big(pool_fees.protocol_fee_percent),
        big(100u8),
        Rounding::Down,
    )?;
    let trading = sub(fee_amount, protocol)?;
    let (compounding, claiming) = if pool_fees.compounding_fee_bps > 0 {
        let compounding = mul_div(
            trading,
            big(pool_fees.compounding_fee_bps),
            big(BASIS_POINT_MAX),
            Rounding::Down,
        )?;
        (compounding, sub(trading, compounding)?)
    } else {
        (Big::ZERO, trading)
    };
    let referral = if has_referral {
        mul_div(
            protocol,
            big(pool_fees.referral_fee_percent),
            big(100u8),
            Rounding::Down,
        )?
    } else {
        Big::ZERO
    };
    let protocol = sub(protocol, referral)?;
    Ok(SplitFees {
        claiming_fee: to_u64(claiming, "claiming fee")?,
        compounding_fee: to_u64(compounding, "compounding fee")?,
        protocol_fee: to_u64(protocol, "protocol fee")?,
        referral_fee: to_u64(referral, "referral fee")?,
    })
}

/// `getExcludedFeeAmount`: `(excluded, trading_fee)` of a fee-included amount.
pub fn excluded_fee_amount(trade_fee_numerator: Big, included: Big) -> Result<(Big, Big)> {
    let fee = mul_div(
        included,
        trade_fee_numerator,
        big(FEE_DENOMINATOR),
        Rounding::Up,
    )?;
    Ok((sub(included, fee)?, fee))
}

/// `getIncludedFeeAmount`: `(included, fee)` of a fee-excluded amount.
pub fn included_fee_amount(trade_fee_numerator: Big, excluded: Big) -> Result<(Big, Big)> {
    let denominator = big(FEE_DENOMINATOR)
        .checked_sub(trade_fee_numerator)
        .filter(|d| !d.is_zero())
        .ok_or_else(|| Error::new("fee denominator must be positive and non-zero"))?;
    let included = mul_div(excluded, big(FEE_DENOMINATOR), denominator, Rounding::Up)?;
    Ok((included, sub(included, excluded)?))
}

/// What `getFeeOnAmount` answers: the amount net of fee and the fee's split.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FeeOnAmount {
    pub amount: Big,
    pub fees: SplitFees,
}

pub fn fee_on_amount(
    pool_fees: &PoolFeesStruct,
    amount: Big,
    trade_fee_numerator: Big,
    has_referral: bool,
) -> Result<FeeOnAmount> {
    let (excluded, fee) = excluded_fee_amount(trade_fee_numerator, amount)?;
    Ok(FeeOnAmount {
        amount: excluded,
        fees: split_fees(pool_fees, fee, has_referral)?,
    })
}

/// The bps a fee numerator is (`feeNumeratorToBps`, rounded down).
pub fn fee_numerator_to_bps(numerator: u64) -> Result<u64> {
    to_u64(
        mul_div(
            big(numerator),
            big(BASIS_POINT_MAX),
            big(FEE_DENOMINATOR),
            Rounding::Down,
        )?,
        "fee bps",
    )
}
