//! decimal.js 10.5 arithmetic at its defaults (precision 20 significant
//! digits, ROUND_HALF_UP), as dynamic-bonding-curve-sdk's curve builder uses
//! it, so a curve built here is the one the SDK builds.
//!
//! What decimal.js does, and so what this does:
//! - a Decimal made from a string or an integer is exact (never rounded);
//! - one made from a JS number reads the number's `Number.prototype.toString`
//!   digits: the fewest that round-trip, the closest of those;
//! - every `plus`, `minus`, `times`, `div` and `sqrt` result is correctly
//!   rounded to 20 significant digits, ties away from zero;
//! - `pow` with a small integer exponent is exact then rounded (a negative
//!   exponent is `1 / x^|n|`), which holds for every power the builder takes;
//! - `floor` is exact, and `toNumber` is JS's correctly rounded parse.

use std::cmp::Ordering;

use num_bigint::{BigInt, BigUint, Sign};
use num_integer::Integer;
use num_traits::{Signed, Zero};

use condor_tx_core::{Error, Result};

/// decimal.js's default `precision`.
const PRECISION: usize = 20;
/// The most digits an exact integer power may have: decimal.js's `intPow`
/// keeps at least that many before rounding (7 words of 7 digits).
const INT_POW_DIGITS: usize = 49;

/// `±coeff · 10^exp`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Dec {
    neg: bool,
    coeff: BigUint,
    exp: i64,
}

fn ten_pow(n: u64) -> BigUint {
    num_traits::pow(BigUint::from(10u32), n as usize)
}

fn digits(n: &BigUint) -> usize {
    if n.is_zero() {
        1
    } else {
        n.to_str_radix(10).len()
    }
}

impl Dec {
    pub(crate) fn zero() -> Self {
        Dec {
            neg: false,
            coeff: BigUint::zero(),
            exp: 0,
        }
    }

    /// An integer, exactly (`new Decimal(bn.toString())`).
    pub(crate) fn int(value: &BigInt) -> Self {
        Dec {
            neg: value.sign() == Sign::Minus,
            coeff: value.magnitude().clone(),
            exp: 0,
        }
    }

    pub(crate) fn from_u64(value: u64) -> Self {
        Dec::int(&BigInt::from(value))
    }

    /// `new Decimal(text)`, exactly: `[-]digits[.digits][e[+-]n]`.
    pub(crate) fn parse(text: &str) -> Result<Self> {
        let bad = || Error::new(format!("{text:?} is not a decimal number"));
        let (neg, rest) = match text.strip_prefix('-') {
            Some(rest) => (true, rest),
            None => (false, text),
        };
        let (mantissa, exp) = match rest.split_once(['e', 'E']) {
            Some((m, e)) => (m, e.parse::<i64>().map_err(|_| bad())?),
            None => (rest, 0),
        };
        let (int_part, frac_part) = mantissa.split_once('.').unwrap_or((mantissa, ""));
        if int_part.is_empty() && frac_part.is_empty() {
            return Err(bad());
        }
        let all = format!("{int_part}{frac_part}");
        if !all.bytes().all(|b| b.is_ascii_digit()) {
            return Err(bad());
        }
        let coeff = BigUint::parse_bytes(all.as_bytes(), 10).ok_or_else(bad)?;
        let exp = exp.checked_sub(frac_part.len() as i64).ok_or_else(bad)?;
        Ok(Dec { neg, coeff, exp }.normal())
    }

    /// `new Decimal(number)`: the digits of `Number.prototype.toString` —
    /// the fewest that read back as the number and, of those, the closest
    /// to it (ties to even), as ECMAScript's Number::toString picks them.
    /// Rust's shortest formatting gives the count but may pick other digits.
    pub(crate) fn js_number(value: f64) -> Result<Self> {
        if !value.is_finite() {
            return Err(Error::new(format!("{value} is not a finite number")));
        }
        if value == 0.0 {
            return Ok(Dec::zero());
        }
        let shortest = format!("{:e}", value.abs());
        let k = shortest
            .split_once('e')
            .map(|(m, _)| m.bytes().filter(u8::is_ascii_digit).count())
            .unwrap_or(1);
        // The double's exact value: m · 2^e = m · 5^-e · 10^e when e < 0.
        let bits = value.abs().to_bits();
        let raw_exp = ((bits >> 52) & 0x7ff) as i64;
        let fraction = bits & ((1u64 << 52) - 1);
        let (m, e) = if raw_exp == 0 {
            (fraction, -1074)
        } else {
            (fraction | (1u64 << 52), raw_exp - 1075)
        };
        let exact = if e >= 0 {
            Dec {
                neg: false,
                coeff: BigUint::from(m) << (e as usize),
                exp: 0,
            }
        } else {
            Dec {
                neg: false,
                coeff: BigUint::from(m)
                    * num_traits::pow(BigUint::from(5u32), e.unsigned_abs() as usize),
                exp: e,
            }
        };
        let mut closest = exact.round_half_even(k);
        closest.neg = value < 0.0;
        Ok(closest.normal())
    }

    /// Rounded to `sig` significant digits, ties to even.
    fn round_half_even(self, sig: usize) -> Self {
        let n = digits(&self.coeff);
        if n <= sig {
            return self;
        }
        let drop = (n - sig) as u64;
        let unit = ten_pow(drop);
        let (mut q, r) = self.coeff.div_rem(&unit);
        let twice = r * 2u32;
        if twice > unit || (twice == unit && q.is_odd()) {
            q += 1u32;
        }
        Dec {
            neg: self.neg,
            coeff: q,
            exp: self.exp + drop as i64,
        }
    }

    /// Zero is positive at exponent 0; otherwise trailing zeros move to the
    /// exponent, as decimal.js keeps its digits.
    fn normal(mut self) -> Self {
        if self.coeff.is_zero() {
            self.neg = false;
            self.exp = 0;
            return self;
        }
        let ten = BigUint::from(10u32);
        loop {
            let (q, r) = self.coeff.div_rem(&ten);
            if !r.is_zero() {
                break;
            }
            self.coeff = q;
            self.exp += 1;
        }
        self
    }

    /// Rounded to [`PRECISION`] significant digits, half away from zero.
    fn round(self) -> Self {
        let n = digits(&self.coeff);
        if self.coeff.is_zero() || n <= PRECISION {
            return self.normal();
        }
        let drop = (n - PRECISION) as u64;
        let unit = ten_pow(drop);
        let (mut q, r) = self.coeff.div_rem(&unit);
        if r * 2u32 >= unit {
            q += 1u32;
        }
        Dec {
            neg: self.neg,
            coeff: q,
            exp: self.exp + drop as i64,
        }
        .normal()
    }

    /// `(coeff, exp)` of both at the smaller exponent.
    fn aligned(&self, other: &Dec) -> (BigInt, BigInt, i64) {
        let exp = self.exp.min(other.exp);
        let scale = |d: &Dec| {
            let m = BigInt::from_biguint(Sign::Plus, &d.coeff * ten_pow((d.exp - exp) as u64));
            if d.neg {
                -m
            } else {
                m
            }
        };
        (scale(self), scale(other), exp)
    }

    fn from_signed(value: BigInt, exp: i64) -> Self {
        Dec {
            neg: value.is_negative(),
            coeff: value.magnitude().clone(),
            exp,
        }
        .normal()
    }

    /// `plus`.
    pub(crate) fn add(&self, other: &Dec) -> Self {
        let (a, b, exp) = self.aligned(other);
        Dec::from_signed(a + b, exp).round()
    }

    /// `minus`.
    pub(crate) fn sub(&self, other: &Dec) -> Self {
        let (a, b, exp) = self.aligned(other);
        Dec::from_signed(a - b, exp).round()
    }

    /// `times`.
    pub(crate) fn mul(&self, other: &Dec) -> Self {
        Dec {
            neg: self.neg != other.neg,
            coeff: &self.coeff * &other.coeff,
            exp: self.exp + other.exp,
        }
        .normal()
        .round()
    }

    /// `div`, correctly rounded. A truncated quotient with a digit to spare
    /// rounds half-up exactly as the full one would.
    pub(crate) fn div(&self, other: &Dec) -> Result<Self> {
        if other.coeff.is_zero() {
            return Err(Error::new("Decimal division by zero"));
        }
        let want = (PRECISION + 2) as i64;
        let shift = (want + digits(&other.coeff) as i64 - digits(&self.coeff) as i64).max(0);
        let q = (&self.coeff * ten_pow(shift as u64)) / &other.coeff;
        Ok(Dec {
            neg: self.neg != other.neg,
            coeff: q,
            exp: self.exp - other.exp - shift,
        }
        .normal()
        .round())
    }

    /// `sqrt`, correctly rounded (from the floor of the root, with digits to spare).
    pub(crate) fn sqrt(&self) -> Result<Self> {
        if self.neg && !self.coeff.is_zero() {
            return Err(Error::new("the square root of a negative number"));
        }
        if self.coeff.is_zero() {
            return Ok(Dec::zero());
        }
        let want = 2 * (PRECISION + 2) as i64;
        let mut shift = (want - digits(&self.coeff) as i64).max(0);
        if (self.exp - shift).rem_euclid(2) != 0 {
            shift += 1;
        }
        let root = (&self.coeff * ten_pow(shift as u64)).sqrt();
        Ok(Dec {
            neg: false,
            coeff: root,
            exp: (self.exp - shift) / 2,
        }
        .normal()
        .round())
    }

    /// `pow(n)` for a small integer `n`.
    pub(crate) fn pow(&self, n: i32) -> Result<Self> {
        if n == 0 {
            return Ok(Dec::from_u64(1));
        }
        let exact = Dec {
            neg: self.neg && n % 2 != 0,
            coeff: num_traits::pow(self.coeff.clone(), n.unsigned_abs() as usize),
            exp: self.exp * i64::from(n.abs()),
        }
        .normal();
        if digits(&exact.coeff) > INT_POW_DIGITS {
            return Err(Error::new(format!(
                "a power of {} digits is past what decimal.js keeps exactly",
                digits(&exact.coeff)
            )));
        }
        if n < 0 {
            Dec::from_u64(1).div(&exact)
        } else {
            Ok(exact.round())
        }
    }

    /// `floor()` as an integer (`new BN(x.floor().toFixed())`).
    pub(crate) fn floor(&self) -> BigInt {
        let magnitude = if self.exp >= 0 {
            BigInt::from_biguint(Sign::Plus, &self.coeff * ten_pow(self.exp as u64))
        } else {
            let unit = ten_pow(self.exp.unsigned_abs());
            let (q, r) = self.coeff.div_rem(&unit);
            let mut q = BigInt::from_biguint(Sign::Plus, q);
            if self.neg && !r.is_zero() {
                q += 1;
            }
            q
        };
        if self.neg {
            -magnitude
        } else {
            magnitude
        }
    }

    /// `toNumber()`.
    pub(crate) fn to_f64(&self) -> f64 {
        let text = format!(
            "{}{}e{}",
            if self.neg { "-" } else { "" },
            self.coeff,
            self.exp
        );
        text.parse::<f64>().unwrap_or(f64::NAN)
    }

    pub(crate) fn is_positive(&self) -> bool {
        !self.neg && !self.coeff.is_zero()
    }

    fn cmp_value(&self, other: &Dec) -> Ordering {
        let (a, b, _) = self.aligned(other);
        a.cmp(&b)
    }
}

impl PartialOrd for Dec {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp_value(other))
    }
}

impl std::fmt::Display for Dec {
    /// Plain notation, every digit (`toFixed()`).
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let sign = if self.neg { "-" } else { "" };
        if self.exp >= 0 {
            return write!(f, "{sign}{}", &self.coeff * ten_pow(self.exp as u64));
        }
        let text = self.coeff.to_str_radix(10);
        let point = self.exp.unsigned_abs() as usize;
        if text.len() > point {
            let (int, frac) = text.split_at(text.len() - point);
            write!(f, "{sign}{int}.{frac}")
        } else {
            write!(f, "{sign}0.{}{text}", "0".repeat(point - text.len()))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn d(s: &str) -> Dec {
        Dec::parse(s).unwrap()
    }

    #[test]
    fn divisions_round_to_twenty_digits_half_up() {
        assert_eq!(
            d("1").div(&d("3")).unwrap().to_string(),
            "0.33333333333333333333"
        );
        assert_eq!(
            d("2").div(&d("3")).unwrap().to_string(),
            "0.66666666666666666667"
        );
        assert_eq!(d("1").div(&d("1000")).unwrap().to_string(), "0.001");
    }

    #[test]
    fn powers_of_two_round_past_twenty_digits() {
        assert_eq!(d("2").pow(64).unwrap().to_string(), "18446744073709551616");
        assert_eq!(
            d("2").pow(128).unwrap().to_string(),
            "340282366920938463460000000000000000000"
        );
        assert_eq!(d("10").pow(-3).unwrap().to_string(), "0.001");
    }

    #[test]
    fn sqrt_and_js_numbers() {
        assert_eq!(
            d("1.15").sqrt().unwrap().to_string(),
            "1.0723805294763608305"
        );
        assert_eq!(d("2").sqrt().unwrap().to_string(), "1.4142135623730950488");
        assert_eq!(Dec::js_number(42.0).unwrap().to_string(), "42");
        assert_eq!(
            Dec::js_number(0.1 + 0.2).unwrap().to_string(),
            "0.30000000000000004"
        );
        assert_eq!(Dec::js_number(2.625).unwrap().to_f64(), 2.625);
    }

    #[test]
    fn floor_and_signs() {
        assert_eq!(d("-1.5").floor(), BigInt::from(-2));
        assert_eq!(d("1.5").floor(), BigInt::from(1));
        assert_eq!(
            d("12345678901234567890123").mul(&d("1")).to_string(),
            "12345678901234567890000"
        );
        assert_eq!(d("0.5").sub(&d("0.75")).to_string(), "-0.25");
    }
}
