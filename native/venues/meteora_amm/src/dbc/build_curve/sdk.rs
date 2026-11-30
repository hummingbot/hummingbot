//! `buildCurveWithMarketCap` → `buildCurve` and the helpers they call, on the
//! terms every Condor launch keeps (DAMM v2 migration, no migration fee, no
//! locked vesting, a flat base fee, a fixed migrated-pool fee tier), plus the
//! numeric checks `validateConfigParameters` runs before `create_config`.
//!
//! Ported from MeteoraAg/dynamic-bonding-curve-sdk
//! packages/dynamic-bonding-curve/src/helpers/buildCurve.ts,
//! helpers/common.ts, helpers/utils.ts, helpers/validation.ts,
//! math/curve.ts, math/utilsMath.ts, math/safeMath.ts and constants.ts
//! @ a28b7239e71899eb52ff7aacac4dec90441885c4 (MIT, see NOTICE).
//!
//! `BN` is [`BigInt`] (signed, unbounded, dividing toward zero) and `Decimal`
//! is [`Dec`]; each step keeps the SDK's order of operations, since the
//! decimal ones round at every step.

use num_bigint::BigInt;
use num_traits::{One, Signed, Zero};

use condor_tx_core::{Error, Result};

use super::decimal::Dec;

pub(crate) const MIN_SQRT_PRICE: u128 = 4_295_048_016;
pub(crate) const MAX_SQRT_PRICE: u128 = 79_226_673_521_066_979_257_578_248_091;
const RESOLUTION: usize = 64;
const FEE_DENOMINATOR: u64 = 1_000_000_000;
const MAX_BASIS_POINT: u64 = 10_000;
const MIN_FEE_NUMERATOR: u64 = 2_500_000;
const SWAP_BUFFER_PERCENTAGE: u64 = 25;
const MAX_CURVE_POINT: usize = 16;
pub(crate) const BIN_STEP_BPS_DEFAULT: u16 = 1;
pub(crate) const BIN_STEP_BPS_U128_DEFAULT: u128 = 1_844_674_407_370_955;
pub(crate) const DYNAMIC_FEE_FILTER_PERIOD_DEFAULT: u16 = 10;
pub(crate) const DYNAMIC_FEE_DECAY_PERIOD_DEFAULT: u16 = 120;
pub(crate) const DYNAMIC_FEE_REDUCTION_FACTOR_DEFAULT: u16 = 5_000;
const MAX_PRICE_CHANGE_BPS_DEFAULT: u64 = 1_500;

fn big(v: u128) -> BigInt {
    BigInt::from(v)
}

fn min_sqrt() -> BigInt {
    big(MIN_SQRT_PRICE)
}

fn max_sqrt() -> BigInt {
    big(MAX_SQRT_PRICE)
}

// ── math/safeMath.ts, math/utilsMath.ts ─────────────────────────────────────

fn safe_sub(a: &BigInt, b: &BigInt) -> Result<BigInt> {
    if b > a {
        return Err(Error::new("SafeMath: subtraction overflow"));
    }
    Ok(a - b)
}

fn safe_div(a: &BigInt, b: &BigInt) -> Result<BigInt> {
    if b.is_zero() {
        return Err(Error::new("SafeMath: division by zero"));
    }
    Ok(a / b)
}

/// `mulDiv(x, y, den, Rounding.Up)`: every product the builder divides rounds up.
fn mul_div_up(x: &BigInt, y: &BigInt, den: &BigInt) -> Result<BigInt> {
    if den.is_zero() {
        return Err(Error::new("MulDiv: division by zero"));
    }
    if den.is_one() || x.is_zero() || y.is_zero() {
        return Ok(x * y);
    }
    Ok((x * y + (den - 1)) / den)
}

// ── math/curve.ts ───────────────────────────────────────────────────────────

pub(crate) fn initial_liquidity_from_delta_quote(
    quote_amount: &BigInt,
    sqrt_min_price: &BigInt,
    sqrt_price: &BigInt,
) -> Result<BigInt> {
    let price_delta = safe_sub(sqrt_price, sqrt_min_price)?;
    safe_div(&(quote_amount << 128), &price_delta)
}

pub(crate) fn initial_liquidity_from_delta_base(
    base_amount: &BigInt,
    sqrt_max_price: &BigInt,
    sqrt_price: &BigInt,
) -> Result<BigInt> {
    let price_delta = safe_sub(sqrt_max_price, sqrt_price)?;
    let prod = base_amount * sqrt_price * sqrt_max_price;
    safe_div(&prod, &price_delta)
}

/// `getDeltaAmountBaseUnsigned(.., Rounding.Up)`.
pub(crate) fn delta_amount_base(
    lower_sqrt_price: &BigInt,
    upper_sqrt_price: &BigInt,
    liquidity: &BigInt,
) -> Result<BigInt> {
    let numerator = safe_sub(upper_sqrt_price, lower_sqrt_price)?;
    let denominator = lower_sqrt_price * upper_sqrt_price;
    if denominator.is_zero() {
        return Err(Error::new("Denominator cannot be zero"));
    }
    mul_div_up(liquidity, &numerator, &denominator)
}

/// `getDeltaAmountQuoteUnsigned(.., Rounding.Up)`.
pub(crate) fn delta_amount_quote(
    lower_sqrt_price: &BigInt,
    upper_sqrt_price: &BigInt,
    liquidity: &BigInt,
) -> Result<BigInt> {
    let delta = safe_sub(upper_sqrt_price, lower_sqrt_price)?;
    let prod = liquidity * delta;
    let denominator = BigInt::one() << (RESOLUTION * 2);
    safe_div(&(prod + (&denominator - 1)), &denominator)
}

/// `getNextSqrtPriceFromInput(.., baseForQuote = false)`: quote in, price up.
fn next_sqrt_price_from_quote_in(
    sqrt_price: &BigInt,
    liquidity: &BigInt,
    amount_in: &BigInt,
) -> Result<BigInt> {
    if sqrt_price.is_zero() {
        return Err(Error::new("sqrt_price must be greater than 0"));
    }
    if liquidity.is_zero() {
        return Err(Error::new("liquidity must be greater than 0"));
    }
    let quotient = safe_div(&(amount_in << (RESOLUTION * 2)), liquidity)?;
    Ok(sqrt_price + quotient)
}

// ── helpers/common.ts ───────────────────────────────────────────────────────

/// One curve point: `LiquidityDistributionParameters`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Point {
    pub sqrt_price: BigInt,
    pub liquidity: BigInt,
}

/// `new Decimal(10 ** n)` for the decimals differences a launch has.
fn js_ten_pow(n: i32) -> Result<Dec> {
    Dec::parse(&format!("1e{n}"))
}

/// `getSqrtPriceFromPrice(price, a, b)`.
fn sqrt_price_from_price(price: &Dec, token_a_decimal: u8, token_b_decimal: u8) -> Result<BigInt> {
    let adjusted = price.div(&js_ten_pow(
        i32::from(token_a_decimal) - i32::from(token_b_decimal),
    )?)?;
    let sqrt = adjusted.sqrt()?;
    Ok(sqrt.mul(&Dec::from_u64(2).pow(64)?).floor())
}

pub(crate) fn base_token_for_swap(
    sqrt_start_price: &BigInt,
    sqrt_migration_price: &BigInt,
    curve: &[Point],
) -> Result<BigInt> {
    let mut total = BigInt::zero();
    let mut lower = sqrt_start_price;
    for point in curve {
        if &point.sqrt_price > sqrt_migration_price {
            total += delta_amount_base(lower, sqrt_migration_price, &point.liquidity)?;
            break;
        }
        total += delta_amount_base(lower, &point.sqrt_price, &point.liquidity)?;
        lower = &point.sqrt_price;
    }
    Ok(total)
}

/// `getMigrationQuoteAmountFromMigrationQuoteThreshold`.
fn migration_quote_amount_from_threshold(threshold: &Dec, fee_percent: u8) -> Result<Dec> {
    threshold
        .mul(&Dec::from_u64(100).sub(&Dec::from_u64(u64::from(fee_percent))))
        .div(&Dec::from_u64(100))
}

/// `getMigrationBaseToken` for DAMM v2.
pub(crate) fn migration_base_token(
    migration_quote_amount: &BigInt,
    sqrt_migration_price: &BigInt,
) -> Result<BigInt> {
    let liquidity = initial_liquidity_from_delta_quote(
        migration_quote_amount,
        &min_sqrt(),
        sqrt_migration_price,
    )?;
    delta_amount_base(sqrt_migration_price, &max_sqrt(), &liquidity)
}

fn liquidity_of(
    base: &BigInt,
    quote: &BigInt,
    min_sqrt_price: &BigInt,
    max_sqrt_price: &BigInt,
) -> Result<BigInt> {
    let from_base = initial_liquidity_from_delta_base(base, max_sqrt_price, min_sqrt_price)?;
    let from_quote = initial_liquidity_from_delta_quote(quote, min_sqrt_price, max_sqrt_price)?;
    Ok(from_base.min(from_quote))
}

/// `getFirstCurve`.
fn first_curve(
    migration_sqrt_price: &BigInt,
    migration_base_amount: &BigInt,
    swap_amount: &BigInt,
    migration_quote_threshold: &BigInt,
    migration_fee_percent: u8,
) -> Result<(BigInt, Vec<Point>)> {
    let denominator = Dec::int(swap_amount)
        .mul(&Dec::from_u64(100).sub(&Dec::from_u64(u64::from(migration_fee_percent))))
        .div(&Dec::from_u64(100))?;
    let sqrt_start_price = Dec::int(migration_sqrt_price)
        .mul(&Dec::int(migration_base_amount))
        .div(&denominator)?
        .floor();
    let liquidity = liquidity_of(
        swap_amount,
        migration_quote_threshold,
        &sqrt_start_price,
        migration_sqrt_price,
    )?;
    Ok((
        sqrt_start_price,
        vec![Point {
            sqrt_price: migration_sqrt_price.clone(),
            liquidity,
        }],
    ))
}

/// `getMigrationThresholdPrice`.
pub(crate) fn migration_threshold_price(
    threshold: &BigInt,
    sqrt_start_price: &BigInt,
    curve: &[Point],
) -> Result<BigInt> {
    let first = curve.first().ok_or_else(|| Error::new("Curve is empty"))?;
    let total = delta_amount_quote(sqrt_start_price, &first.sqrt_price, &first.liquidity)?;
    if &total > threshold {
        return next_sqrt_price_from_quote_in(sqrt_start_price, &first.liquidity, threshold);
    }
    let mut amount_left = threshold - total;
    let mut next = first.sqrt_price.clone();
    for point in curve.iter().skip(1) {
        let max_amount = delta_amount_quote(&next, &point.sqrt_price, &point.liquidity)?;
        if max_amount > amount_left {
            next = next_sqrt_price_from_quote_in(&next, &point.liquidity, &amount_left)?;
            amount_left = BigInt::zero();
            break;
        }
        amount_left -= max_amount;
        next = point.sqrt_price.clone();
    }
    if !amount_left.is_zero() {
        return Err(Error::new(format!(
            "Not enough liquidity, migrationThreshold: {threshold}  amountLeft: {amount_left}"
        )));
    }
    Ok(next)
}

/// `getSwapAmountWithBuffer`.
fn swap_amount_with_buffer(
    swap_base_amount: &BigInt,
    sqrt_start_price: &BigInt,
    curve: &[Point],
) -> Result<BigInt> {
    let buffered = swap_base_amount + swap_base_amount * SWAP_BUFFER_PERCENTAGE / 100u32;
    let most = base_token_for_swap(sqrt_start_price, &max_sqrt(), curve)?;
    Ok(buffered.min(most))
}

/// `getTotalSupplyFromCurve` (no locked vesting).
fn total_supply_from_curve(
    threshold: &BigInt,
    sqrt_start_price: &BigInt,
    curve: &[Point],
    leftover: &BigInt,
    migration_fee_percent: u8,
) -> Result<BigInt> {
    let sqrt_migration_price = migration_threshold_price(threshold, sqrt_start_price, curve)?;
    let swap_base = base_token_for_swap(sqrt_start_price, &sqrt_migration_price, curve)?;
    let buffered = swap_amount_with_buffer(&swap_base, sqrt_start_price, curve)?;
    let quote = migration_quote_amount_from_threshold(&Dec::int(threshold), migration_fee_percent)?;
    let migration_base = migration_base_token(&quote.floor(), &sqrt_migration_price)?;
    Ok(buffered + migration_base + leftover)
}

/// `getPercentageSupplyOnMigration` (no locked vesting).
fn percentage_supply_on_migration(
    initial_market_cap: &Dec,
    migration_market_cap: &Dec,
    total_leftover: &BigInt,
    total_supply: &BigInt,
) -> Result<f64> {
    let sqrt_ratio = initial_market_cap.div(migration_market_cap)?.sqrt()?;
    let hundred = Dec::from_u64(100);
    let vesting_percentage = Dec::zero().mul(&hundred).div(&Dec::int(total_supply))?;
    let leftover_percentage = Dec::int(total_leftover)
        .mul(&hundred)
        .div(&Dec::int(total_supply))?;
    let numerator = hundred.mul(&sqrt_ratio).sub(
        &vesting_percentage
            .add(&leftover_percentage)
            .mul(&sqrt_ratio),
    );
    let denominator = Dec::from_u64(1).add(&sqrt_ratio);
    Ok(numerator.div(&denominator)?.to_f64())
}

/// `convertToLamports(amount, decimals)` for a JS number.
fn to_lamports(amount: f64, decimals: u8) -> Result<BigInt> {
    Ok(Dec::js_number(amount)?
        .mul(&Dec::from_u64(10).pow(i32::from(decimals))?)
        .floor())
}

/// `bpsToFeeNumerator`.
pub(crate) fn bps_to_fee_numerator(bps: u16) -> u64 {
    u64::from(bps) * FEE_DENOMINATOR / MAX_BASIS_POINT
}

/// `getDynamicFeeParams(baseFeeBps)` at the default 15 % max price change:
/// `(max_volatility_accumulator, variable_fee_control)`.
pub(crate) fn dynamic_fee(base_fee_bps: u16) -> Result<(u32, u32)> {
    // JS: 1500 / 10000 + 1, read back as its text "1.15".
    let price_ratio = MAX_PRICE_CHANGE_BPS_DEFAULT as f64 / MAX_BASIS_POINT as f64 + 1.0;
    let sqrt_ratio_q64 = Dec::js_number(price_ratio)?
        .sqrt()?
        .mul(&Dec::from_u64(2).pow(64)?)
        .floor();
    let delta_bin_id =
        (sqrt_ratio_q64 - (BigInt::one() << 64)) / big(BIN_STEP_BPS_U128_DEFAULT) * 2u32;
    let max_volatility_accumulator = delta_bin_id * MAX_BASIS_POINT;
    let square_vfa_bin = num_traits::pow(
        &max_volatility_accumulator * u32::from(BIN_STEP_BPS_DEFAULT),
        2,
    );
    let base_fee_numerator = BigInt::from(bps_to_fee_numerator(base_fee_bps));
    let max_dynamic_fee_numerator = base_fee_numerator * 20u32 / 100u32;
    let v_fee = max_dynamic_fee_numerator * 100_000_000_000u64 - 99_999_999_999u64;
    let variable_fee_control = safe_div(&v_fee, &square_vfa_bin)?;
    let as_u32 = |v: &BigInt, what: &str| {
        u32::try_from(v).map_err(|_| Error::new(format!("{what} {v} does not fit a u32")))
    };
    Ok((
        as_u32(&max_volatility_accumulator, "maxVolatilityAccumulator")?,
        as_u32(&variable_fee_control, "variableFeeControl")?,
    ))
}

// ── helpers/buildCurve.ts ───────────────────────────────────────────────────

/// What `buildCurveWithMarketCap` takes, on Condor's terms.
pub(crate) struct MarketCapCurve {
    pub initial_market_cap: f64,
    pub migration_market_cap: f64,
    /// Whole tokens.
    pub total_token_supply: u64,
    /// Whole tokens (a JS number: the rounding margin).
    pub leftover: f64,
    pub token_base_decimal: u8,
    pub token_quote_decimal: u8,
    /// `migrationFee.feePercentage`.
    pub migration_fee_percent: u8,
}

/// The integer figures `buildCurve` produces for the config.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct BuiltCurve {
    pub migration_quote_threshold: BigInt,
    pub sqrt_start_price: BigInt,
    pub total_supply: BigInt,
    pub curve: Vec<Point>,
}

/// `buildCurveWithMarketCap` (its `migrationFee.feePercentage === 0` branch,
/// the only one a Condor launch takes) then `buildCurve`.
pub(crate) fn build_curve_with_market_cap(p: &MarketCapCurve) -> Result<BuiltCurve> {
    if p.migration_fee_percent != 0 {
        return Err(Error::new(
            "a Condor launch takes no migration fee; the adjusted-percentage curve is not ported",
        ));
    }
    let total_leftover = to_lamports(p.leftover, p.token_base_decimal)?;
    let total_supply = to_lamports(p.total_token_supply as f64, p.token_base_decimal)?;
    let percentage = percentage_supply_on_migration(
        &Dec::js_number(p.initial_market_cap)?,
        &Dec::js_number(p.migration_market_cap)?,
        &total_leftover,
        &total_supply,
    )?;
    // getMigrationQuoteAmount, then getMigrationQuoteThresholdFromMigrationQuoteAmount
    let migration_quote_amount = Dec::js_number(p.migration_market_cap)?
        .mul(&Dec::js_number(percentage)?)
        .div(&Dec::from_u64(100))?;
    let migration_quote_threshold = migration_quote_amount
        .mul(&Dec::from_u64(100))
        .div(&Dec::from_u64(100).sub(&Dec::from_u64(u64::from(p.migration_fee_percent))))?
        .to_f64();
    build_curve(p, percentage, migration_quote_threshold)
}

/// `buildCurve`: the curve's integer figures.
fn build_curve(
    p: &MarketCapCurve,
    percentage_supply_on_migration: f64,
    migration_quote_threshold: f64,
) -> Result<BuiltCurve> {
    let migration_base_supply = Dec::js_number(p.total_token_supply as f64)?
        .mul(&Dec::js_number(percentage_supply_on_migration)?)
        .div(&Dec::from_u64(100))?;
    let total_supply = to_lamports(p.total_token_supply as f64, p.token_base_decimal)?;
    let migration_quote_amount = migration_quote_amount_from_threshold(
        &Dec::js_number(migration_quote_threshold)?,
        p.migration_fee_percent,
    )?;
    let migration_price = migration_quote_amount.div(&migration_base_supply)?;
    let threshold_lamports = to_lamports(migration_quote_threshold, p.token_quote_decimal)?;
    let total_leftover = to_lamports(p.leftover, p.token_base_decimal)?;
    let migrate_sqrt_price = sqrt_price_from_price(
        &migration_price,
        p.token_base_decimal,
        p.token_quote_decimal,
    )?;
    let quote_ten = Dec::js_number(10f64.powi(i32::from(p.token_quote_decimal)))?;
    let migration_quote_lamports = migration_quote_amount.mul(&quote_ten).floor();
    let migration_base_amount =
        migration_base_token(&migration_quote_lamports, &migrate_sqrt_price)?;
    let swap_amount = &total_supply - &migration_base_amount - &total_leftover;
    let (sqrt_start_price, mut curve) = first_curve(
        &migrate_sqrt_price,
        &migration_base_amount,
        &swap_amount,
        &threshold_lamports,
        p.migration_fee_percent,
    )?;
    let total_dynamic_supply = total_supply_from_curve(
        &threshold_lamports,
        &sqrt_start_price,
        &curve,
        &total_leftover,
        p.migration_fee_percent,
    )?;
    let remaining = &total_supply - total_dynamic_supply;
    let last_liquidity =
        initial_liquidity_from_delta_base(&remaining, &max_sqrt(), &migrate_sqrt_price)?;
    if !last_liquidity.is_zero() {
        curve.push(Point {
            sqrt_price: max_sqrt(),
            liquidity: last_liquidity,
        });
    }
    Ok(BuiltCurve {
        migration_quote_threshold: threshold_lamports,
        sqrt_start_price,
        total_supply,
        curve,
    })
}

// ── helpers/validation.ts: what validateConfigParameters checks numerically ─

/// `getTotalTokenSupply` (no locked vesting).
fn total_token_supply(
    swap_base_amount: &BigInt,
    migration_base_threshold: &BigInt,
) -> Result<BigInt> {
    let total = swap_base_amount + migration_base_threshold;
    if total.is_negative() || total.bits() > 64 {
        return Err(Error::new("Math overflow: Error: Math overflow"));
    }
    Ok(total)
}

/// `validateCurve`.
fn curve_is_valid(curve: &[Point], sqrt_start_price: &BigInt) -> bool {
    let (Some(first), Some(last)) = (curve.first(), curve.last()) else {
        return false;
    };
    if curve.len() > MAX_CURVE_POINT
        || &first.sqrt_price <= sqrt_start_price
        || first.liquidity <= BigInt::zero()
        || first.sqrt_price > max_sqrt()
    {
        return false;
    }
    for pair in curve.windows(2) {
        if let [previous, current] = pair {
            if current.sqrt_price <= previous.sqrt_price || current.liquidity <= BigInt::zero() {
                return false;
            }
        }
    }
    last.sqrt_price <= max_sqrt()
}

/// The checks of `validateConfigParameters` a Condor curve can fail, in its
/// order: the migration price, a curve that sells something, the threshold,
/// the start price, the curve's points, and the supply covering it. The rest
/// (fees, modes, percentages) are fixed by the terms and always pass.
pub(crate) fn validate(
    built: &BuiltCurve,
    cliff_fee_numerator: u64,
    migration_fee_percent: u8,
) -> Result<()> {
    if cliff_fee_numerator < MIN_FEE_NUMERATOR {
        return Err(Error::new("Invalid pool fees"));
    }
    let threshold = &built.migration_quote_threshold;
    let start = &built.sqrt_start_price;
    let sqrt_migration_price = migration_threshold_price(threshold, start, &built.curve)?;
    if sqrt_migration_price >= max_sqrt() {
        return Err(Error::new("Migration sqrt price exceeds maximum"));
    }
    let swap_base = base_token_for_swap(start, &sqrt_migration_price, &built.curve)?;
    let migration_quote =
        migration_quote_amount_from_threshold(&Dec::int(threshold), migration_fee_percent)?;
    let migration_base = migration_base_token(&migration_quote.floor(), &sqrt_migration_price)?;
    if swap_base <= BigInt::zero() || migration_base <= BigInt::zero() {
        return Err(Error::new(
            "Invalid curve: swap base amount and migration base amount must both be greater than 0",
        ));
    }
    if threshold <= &BigInt::zero() {
        return Err(Error::new(
            "Migration quote threshold must be greater than 0",
        ));
    }
    if start < &min_sqrt() || start >= &max_sqrt() {
        return Err(Error::new("Invalid sqrt start price"));
    }
    if !curve_is_valid(&built.curve, start) {
        return Err(Error::new("Invalid curve"));
    }
    let buffered = swap_amount_with_buffer(&swap_base, start, &built.curve)?;
    let with_buffer = total_token_supply(&buffered, &migration_base)?;
    let without_buffer = total_token_supply(&swap_base, &migration_base)?;
    if without_buffer > built.total_supply || with_buffer > built.total_supply {
        return Err(Error::new("Invalid token supply"));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dynamic_fee_matches_the_sdk_at_one_percent() {
        // getDynamicFeeParams(100) in dynamic-bonding-curve-sdk 1.5.12.
        let (max_volatility_accumulator, variable_fee_control) = dynamic_fee(100).unwrap();
        assert_eq!(max_volatility_accumulator, 14_460_000);
        assert_eq!(variable_fee_control, 956);
    }
}
