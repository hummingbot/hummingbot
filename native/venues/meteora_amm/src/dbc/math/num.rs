//! Ported from MeteoraAg/dynamic-bonding-curve-sdk
//! packages/dynamic-bonding-curve/src/math/{safeMath,utilsMath}.ts @
//! a28b7239e71899eb52ff7aacac4dec90441885c4 (MIT, see NOTICE).
//!
//! The SDK computes in `BN` (unbounded); every intermediate here is a 512-bit
//! unsigned integer, wide enough for any product the quote math forms (at most
//! two `u128`s and a `u64`), and a subtraction that would go negative is an
//! error, as `SafeMath.sub` makes it.

use ruint::aliases::U512;

use super::QuoteError;

pub type Big = U512;

/// Resolution of the Q64.64 fixed-point numbers.
pub const RESOLUTION: usize = 64;

pub fn big(value: u128) -> Big {
    Big::from(value)
}

pub fn add(a: Big, b: Big) -> Result<Big, QuoteError> {
    a.checked_add(b)
        .ok_or_else(|| QuoteError::Math("SafeMath: addition overflow".into()))
}

pub fn sub(a: Big, b: Big) -> Result<Big, QuoteError> {
    a.checked_sub(b)
        .ok_or_else(|| QuoteError::Math("SafeMath: subtraction overflow".into()))
}

pub fn mul(a: Big, b: Big) -> Result<Big, QuoteError> {
    a.checked_mul(b)
        .ok_or_else(|| QuoteError::Math("SafeMath: multiplication overflow".into()))
}

pub fn div(a: Big, b: Big) -> Result<Big, QuoteError> {
    if b.is_zero() {
        return Err(QuoteError::Math("SafeMath: division by zero".into()));
    }
    Ok(a / b)
}

pub fn shl(a: Big, bits: usize) -> Result<Big, QuoteError> {
    // `BN.shln` never overflows; 512 bits hold every shift the math makes of a
    // value it has (at most a u128 shifted by 128).
    if a.bit_len() + bits > Big::BITS {
        return Err(QuoteError::Math("SafeMath: shift overflow".into()));
    }
    Ok(a << bits)
}

pub fn shr(a: Big, bits: usize) -> Big {
    a >> bits
}

/// Rounding direction of a division.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Rounding {
    Up,
    Down,
}

/// `x * y / denominator`, rounded as asked (`mulDiv`).
pub fn mul_div(x: Big, y: Big, denominator: Big, rounding: Rounding) -> Result<Big, QuoteError> {
    if denominator.is_zero() {
        return Err(QuoteError::Math("MulDiv: division by zero".into()));
    }
    if denominator == Big::from(1u8) || x.is_zero() || y.is_zero() {
        return mul(x, y);
    }
    let prod = mul(x, y)?;
    match rounding {
        Rounding::Up => div(add(prod, sub(denominator, Big::from(1u8))?)?, denominator),
        Rounding::Down => div(prod, denominator),
    }
}

/// Integer square root by Newton's method, as `sqrt` does.
pub fn sqrt(value: Big) -> Big {
    if value.is_zero() {
        return Big::ZERO;
    }
    let one = Big::from(1u8);
    if value == one {
        return one;
    }
    let two = Big::from(2u8);
    let mut x = value;
    // value + 1 cannot overflow for any value the math takes the root of.
    let mut y = value.saturating_add(one) / two;
    while y < x {
        x = y;
        y = (x + value / x) / two;
    }
    x
}

/// `base^exponent` in Q64.64 (`pow` with scaling), for a non-negative
/// `exponent` as the fee scheduler uses it; a negative one inverts, as the
/// SDK's does.
pub fn pow_q64(base: Big, exponent: i64) -> Result<Big, QuoteError> {
    let one = Big::from(1u8) << RESOLUTION;
    if exponent == 0 {
        return Ok(one);
    }
    if base.is_zero() {
        return Ok(Big::ZERO);
    }
    if base == one {
        return Ok(one);
    }
    let mut result = one;
    let mut current = base;
    let mut exp = exponent.unsigned_abs();
    while exp != 0 {
        if exp & 1 == 1 {
            result = div(mul(result, current)?, one)?;
        }
        current = div(mul(current, current)?, one)?;
        exp >>= 1;
    }
    if exponent < 0 {
        result = div(mul(one, one)?, result)?;
    }
    Ok(result)
}

pub fn to_u64(value: Big) -> Result<u64, QuoteError> {
    u64::try_from(&value).map_err(|_| QuoteError::Math("Math overflow: exceeds u64".into()))
}

pub fn to_u128(value: Big) -> Result<u128, QuoteError> {
    u128::try_from(&value).map_err(|_| QuoteError::Math("Math overflow: exceeds u128".into()))
}
