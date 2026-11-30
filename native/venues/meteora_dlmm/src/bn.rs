//! `BN.js` arithmetic, as the SDK does it, over `num_bigint::BigInt`.
//!
//! Two BN behaviours differ from BigInt's own operators and are kept here:
//! `shrn` shifts the magnitude (a negative number rounds toward zero, where
//! BigInt's `>>` rounds toward negative infinity), and `div`/`mod` truncate
//! toward zero (which BigInt's `/` and `%` already do).

use condor_tx_core::{Error, Result};
use num_bigint::{BigInt, Sign};
use num_traits::{Signed, ToPrimitive, Zero};

pub type Bn = BigInt;

pub fn bn<T: Into<BigInt>>(value: T) -> Bn {
    value.into()
}

/// `BN.shrn(bits)`: the magnitude shifted right, the sign kept.
pub fn shrn(value: &Bn, bits: u32) -> Bn {
    let magnitude = value.magnitude() >> bits;
    BigInt::from_biguint(value.sign(), magnitude)
}

/// `BN.shln(bits)`.
pub fn shln(value: &Bn, bits: u32) -> Bn {
    value << bits
}

/// `BN.div`: truncates toward zero. An error, not a panic, on a zero divisor.
pub fn div(a: &Bn, b: &Bn) -> Result<Bn> {
    if b.is_zero() {
        return Err(Error::new("division by zero"));
    }
    Ok(a / b)
}

/// `BN.divmod(b)` as `{ div, mod }`: both truncated toward zero, the
/// remainder taking the dividend's sign.
pub fn divmod(a: &Bn, b: &Bn) -> Result<(Bn, Bn)> {
    if b.is_zero() {
        return Err(Error::new("division by zero"));
    }
    Ok((a / b, a % b))
}

pub fn is_neg(value: &Bn) -> bool {
    value.sign() == Sign::Minus
}

/// A BN that must fit a u64 (an amount the program takes).
pub fn to_u64(value: &Bn, what: &str) -> Result<u64> {
    value
        .to_u64()
        .ok_or_else(|| Error::new(format!("{what} {value} does not fit a u64")))
}

pub fn to_i64(value: &Bn, what: &str) -> Result<i64> {
    value
        .to_i64()
        .ok_or_else(|| Error::new(format!("{what} {value} does not fit an i64")))
}

pub fn to_u128(value: &Bn, what: &str) -> Result<u128> {
    value
        .to_u128()
        .ok_or_else(|| Error::new(format!("{what} {value} does not fit a u128")))
}

pub fn abs(value: &Bn) -> Bn {
    value.abs()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shrn_rounds_a_negative_toward_zero() {
        assert_eq!(shrn(&bn(-5), 1), bn(-2));
        assert_eq!(shrn(&bn(5), 1), bn(2));
    }

    #[test]
    fn div_and_mod_truncate_toward_zero() {
        assert_eq!(divmod(&bn(-7), &bn(2)).unwrap(), (bn(-3), bn(-1)));
        assert!(div(&bn(1), &bn(0)).is_err());
    }
}
