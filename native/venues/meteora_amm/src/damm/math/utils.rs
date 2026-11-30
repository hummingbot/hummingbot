//! Ported from MeteoraAg/damm-v2-sdk src/math/utilsMath.ts and src/constants.ts
//! @ 45009e04539b48b0a8e05fede83d5b5f76c8d286 (MIT, see NOTICE).
//!
//! The SDK computes with `bn.js`, whose integers have no width. Here every
//! intermediate is a 512-bit unsigned integer ([`Big`]), wide enough for every
//! product the SDK forms from u64 amounts and u128 prices; a result that would
//! be negative in the SDK is an error here.

use condor_tx_core::{Error, Result};
use ruint::aliases::U512;

/// The integer every intermediate is computed in.
pub type Big = U512;

pub const SCALE_OFFSET: usize = 64;
pub const LIQUIDITY_SCALE: usize = 128;
pub const BASIS_POINT_MAX: u64 = 10_000;
pub const FEE_DENOMINATOR: u64 = 1_000_000_000;
pub const MAX_FEE_NUMERATOR_V0: u64 = 500_000_000;
pub const MAX_FEE_NUMERATOR_V1: u64 = 990_000_000;
pub const MAX_FEE_BPS_V0: u64 = 5_000;
pub const MAX_FEE_BPS_V1: u64 = 9_900;
pub const MIN_SQRT_PRICE: u128 = 4_295_048_016;
pub const MAX_SQRT_PRICE: u128 = 79_226_673_521_066_979_257_578_248_091;
pub const DYNAMIC_FEE_SCALING_FACTOR: u64 = 100_000_000_000;
pub const DYNAMIC_FEE_ROUNDING_OFFSET: u64 = 99_999_999_999;
pub const MAX_EXPONENTIAL: u64 = 0x80000;
pub const U16_MAX: u64 = 65_535;

/// `100 << 64`: the liquidity a compounding pool burns at creation.
pub fn dead_liquidity() -> Big {
    big(100u64) << SCALE_OFFSET
}

/// `1 << 64`.
pub fn one_q64() -> Big {
    Big::from(1u8) << SCALE_OFFSET
}

/// `2^128 - 1`, the SDK's `MAX` and `U128_MAX`.
pub fn u128_max() -> Big {
    Big::from(u128::MAX)
}

pub fn u64_max() -> Big {
    Big::from(u64::MAX)
}

/// Any unsigned integer as a [`Big`].
pub fn big(v: impl Into<u128>) -> Big {
    Big::from(v.into())
}

/// Which way a division rounds.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Rounding {
    Up,
    Down,
}

pub fn overflow(what: &str) -> Error {
    Error::new(format!("math overflow: {what}"))
}

pub fn add(a: Big, b: Big) -> Result<Big> {
    a.checked_add(b).ok_or_else(|| overflow("add"))
}

/// `a - b`; an error where the SDK would go negative.
pub fn sub(a: Big, b: Big) -> Result<Big> {
    a.checked_sub(b)
        .ok_or_else(|| Error::new(format!("math underflow: {a} - {b}")))
}

pub fn mul(a: Big, b: Big) -> Result<Big> {
    a.checked_mul(b).ok_or_else(|| overflow("mul"))
}

pub fn div(a: Big, b: Big) -> Result<Big> {
    a.checked_div(b)
        .ok_or_else(|| Error::new("math error: division by zero"))
}

pub fn rem(a: Big, b: Big) -> Result<Big> {
    a.checked_rem(b)
        .ok_or_else(|| Error::new("math error: division by zero"))
}

/// `x * y / denominator`, rounded as asked (`mulDiv`).
pub fn mul_div(x: Big, y: Big, denominator: Big, rounding: Rounding) -> Result<Big> {
    let prod = mul(x, y)?;
    let q = div(prod, denominator)?;
    if rounding == Rounding::Up && !rem(prod, denominator)?.is_zero() {
        return add(q, Big::from(1u8));
    }
    Ok(q)
}

/// Floor square root (`sqrt`), by the SDK's own Newton iteration.
pub fn sqrt(value: Big) -> Result<Big> {
    let one = Big::from(1u8);
    if value.is_zero() {
        return Ok(Big::ZERO);
    }
    if value == one {
        return Ok(one);
    }
    let two = Big::from(2u8);
    let mut x = value;
    let mut y = div(add(value, one)?, two)?;
    while y < x {
        x = y;
        y = div(add(x, div(value, x)?)?, two)?;
    }
    Ok(x)
}

/// `base^exp` in Q64.64 (`pow`), `exp` taken as non-negative (the SDK only
/// raises to a period count).
pub fn pow(base: Big, exp: u64) -> Result<Big> {
    if exp == 0 {
        return Ok(one_q64());
    }
    if exp > MAX_EXPONENTIAL {
        return Ok(Big::ZERO);
    }
    let max = u128_max();
    let mut invert = false;
    let mut squared_base = base;
    let mut result = one_q64();
    if squared_base >= result {
        squared_base = div(max, squared_base)?;
        invert = !invert;
    }
    let mut bit = 1u64;
    while bit <= 0x40000 {
        if exp & bit != 0 {
            result = mul(result, squared_base)? >> SCALE_OFFSET;
        }
        if bit < 0x40000 {
            squared_base = mul(squared_base, squared_base)? >> SCALE_OFFSET;
        }
        bit <<= 1;
    }
    if result.is_zero() {
        return Ok(Big::ZERO);
    }
    if invert {
        result = div(max, result)?;
    }
    Ok(result)
}

/// A [`Big`] that must fit a u64.
pub fn to_u64(v: Big, what: &str) -> Result<u64> {
    u64::try_from(v).map_err(|_| Error::new(format!("{what} ({v}) does not fit in u64")))
}

/// A [`Big`] that must fit a u128.
pub fn to_u128(v: Big, what: &str) -> Result<u128> {
    u128::try_from(v).map_err(|_| Error::new(format!("{what} ({v}) does not fit in u128")))
}

/// A little-endian 256-bit field (the pool's and position's fee checkpoints).
pub fn read_u256_le(bytes: &[u8; 32]) -> Big {
    let mut wide = [0u8; 64];
    for (dst, src) in wide.iter_mut().zip(bytes.iter()) {
        *dst = *src;
    }
    Big::from_le_bytes(wide)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mul_div_rounds() {
        assert_eq!(
            mul_div(big(7u8), big(3u8), big(2u8), Rounding::Down).unwrap(),
            big(10u8)
        );
        assert_eq!(
            mul_div(big(7u8), big(3u8), big(2u8), Rounding::Up).unwrap(),
            big(11u8)
        );
        assert!(mul_div(big(1u8), big(1u8), Big::ZERO, Rounding::Up).is_err());
    }

    #[test]
    fn sqrt_floors() {
        assert_eq!(sqrt(big(99u8)).unwrap(), big(9u8));
        assert_eq!(sqrt(big(100u8)).unwrap(), big(10u8));
    }

    #[test]
    fn pow_of_a_half() {
        let half = Big::from(1u8) << 63;
        assert_eq!(pow(half, 2).unwrap(), Big::from(1u8) << 62);
        assert_eq!(pow(big(5u8), 0).unwrap(), one_q64());
    }
}
