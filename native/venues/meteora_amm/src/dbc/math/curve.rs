//! Ported from MeteoraAg/dynamic-bonding-curve-sdk
//! packages/dynamic-bonding-curve/src/math/curve.ts @
//! a28b7239e71899eb52ff7aacac4dec90441885c4 (MIT, see NOTICE).
//!
//! Constant-product liquidity math on Q64.64 sqrt prices.

use super::num::{add, big, div, mul, mul_div, shl, shr, sub, Big, Rounding, RESOLUTION};
use super::QuoteError;

/// Δbase = L · (√P_upper − √P_lower) / (√P_upper · √P_lower)
pub fn delta_amount_base(
    lower_sqrt_price: Big,
    upper_sqrt_price: Big,
    liquidity: Big,
    round: Rounding,
) -> Result<Big, QuoteError> {
    let numerator2 = sub(upper_sqrt_price, lower_sqrt_price)?;
    let denominator = mul(lower_sqrt_price, upper_sqrt_price)?;
    if denominator.is_zero() {
        return Err(QuoteError::Math("Denominator cannot be zero".into()));
    }
    mul_div(liquidity, numerator2, denominator, round)
}

/// Δquote = L · (√P_upper − √P_lower), shifted down by 128 bits.
pub fn delta_amount_quote(
    lower_sqrt_price: Big,
    upper_sqrt_price: Big,
    liquidity: Big,
    round: Rounding,
) -> Result<Big, QuoteError> {
    let delta = sub(upper_sqrt_price, lower_sqrt_price)?;
    let prod = mul(liquidity, delta)?;
    match round {
        Rounding::Up => {
            let denominator = shl(Big::from(1u8), RESOLUTION * 2)?;
            div(add(prod, sub(denominator, Big::from(1u8))?)?, denominator)
        }
        Rounding::Down => Ok(shr(prod, RESOLUTION * 2)),
    }
}

/// The sqrt price after `amount_in` enters: base in rounds up, quote in down.
pub fn next_sqrt_price_from_input(
    sqrt_price: Big,
    liquidity: Big,
    amount_in: Big,
    base_for_quote: bool,
) -> Result<Big, QuoteError> {
    if sqrt_price.is_zero() {
        return Err(QuoteError::Math("sqrt_price must be greater than 0".into()));
    }
    if liquidity.is_zero() {
        return Err(QuoteError::Math("liquidity must be greater than 0".into()));
    }
    if base_for_quote {
        next_sqrt_price_from_base_amount_in_rounding_up(sqrt_price, liquidity, amount_in)
    } else {
        next_sqrt_price_from_quote_amount_in_rounding_down(sqrt_price, liquidity, amount_in)
    }
}

/// The sqrt price after `amount_out` leaves.
pub fn next_sqrt_price_from_output(
    sqrt_price: Big,
    liquidity: Big,
    amount_out: Big,
    base_for_quote: bool,
) -> Result<Big, QuoteError> {
    if sqrt_price.is_zero() {
        return Err(QuoteError::Math("sqrt_price must be greater than 0".into()));
    }
    if liquidity.is_zero() {
        return Err(QuoteError::Math("liquidity must be greater than 0".into()));
    }
    if base_for_quote {
        next_sqrt_price_from_quote_amount_out_rounding_down(sqrt_price, liquidity, amount_out)
    } else {
        next_sqrt_price_from_base_amount_out_rounding_up(sqrt_price, liquidity, amount_out)
    }
}

/// √P' = √P − ⌈Δquote·2^128 / L⌉
fn next_sqrt_price_from_quote_amount_out_rounding_down(
    sqrt_price: Big,
    liquidity: Big,
    amount: Big,
) -> Result<Big, QuoteError> {
    let q_amount = shl(amount, 128)?;
    let numerator = add(q_amount, sub(liquidity, Big::from(1u8))?)?;
    let quotient = div(numerator, liquidity)?;
    sub(sqrt_price, quotient)
}

/// √P' = √P · L / (L − Δbase · √P), rounded up.
fn next_sqrt_price_from_base_amount_out_rounding_up(
    sqrt_price: Big,
    liquidity: Big,
    amount: Big,
) -> Result<Big, QuoteError> {
    if amount.is_zero() {
        return Ok(sqrt_price);
    }
    let product = mul(amount, sqrt_price)?;
    if liquidity <= product {
        return Err(QuoteError::Math(
            "Invalid denominator: liquidity must be greater than amount * sqrt_price".into(),
        ));
    }
    let denominator = sub(liquidity, product)?;
    mul_div(liquidity, sqrt_price, denominator, Rounding::Up)
}

/// √P' = √P · L / (L + Δbase · √P), rounded up; L / (L/√P + Δbase) when
/// Δbase · √P passes u128.
fn next_sqrt_price_from_base_amount_in_rounding_up(
    sqrt_price: Big,
    liquidity: Big,
    amount: Big,
) -> Result<Big, QuoteError> {
    if amount.is_zero() {
        return Ok(sqrt_price);
    }
    let product = mul(amount, sqrt_price)?;
    if product > big(u128::MAX) {
        let quotient = div(liquidity, sqrt_price)?;
        let denominator = add(quotient, amount)?;
        return div(liquidity, denominator);
    }
    let denominator = add(liquidity, product)?;
    mul_div(liquidity, sqrt_price, denominator, Rounding::Up)
}

/// √P' = √P + Δquote·2^128 / L
fn next_sqrt_price_from_quote_amount_in_rounding_down(
    sqrt_price: Big,
    liquidity: Big,
    amount: Big,
) -> Result<Big, QuoteError> {
    let quotient = div(shl(amount, RESOLUTION * 2)?, liquidity)?;
    add(sqrt_price, quotient)
}
