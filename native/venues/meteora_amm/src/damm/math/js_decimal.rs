//! The arithmetic of decimal.js as damm-v2-sdk uses it (default precision of
//! 20 significant digits, `ROUND_HALF_UP`), for the few SDK functions that
//! compute with `Decimal` (the initial sqrt price, spot price, price impact).
//! Written to reproduce MeteoraAg/damm-v2-sdk @ 45009e04539b48b0a8e05fede83d5b5f76c8d286
//! (MIT, see NOTICE) digit for digit.
//!
//! A value is `coefficient × 10^exponent`. Construction is exact, like
//! `new Decimal(string)`; every operation computes exactly and then rounds to
//! 20 significant digits, half away from zero, which is what decimal.js's
//! correctly rounded `plus`, `minus`, `times`, `div`, `sqrt` and integer `pow` do.

use condor_tx_core::{Error, Result};
use ruint::aliases::U1024;

/// decimal.js's default `precision`.
pub const PRECISION: usize = 20;
/// The widest scaling an operation may need, in decimal digits; beyond it the
/// coefficient would not fit.
const MAX_DIGITS: usize = 290;

type Coef = U1024;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct JsDecimal {
    negative: bool,
    coef: Coef,
    exp: i64,
}

fn ten_pow(n: usize) -> Result<Coef> {
    if n > MAX_DIGITS {
        return Err(Error::new(format!(
            "decimal scaling by 10^{n} is out of range"
        )));
    }
    let mut v = Coef::from(1u8);
    let ten = Coef::from(10u8);
    for _ in 0..n {
        v = v
            .checked_mul(ten)
            .ok_or_else(|| Error::new("decimal overflow"))?;
    }
    Ok(v)
}

fn digits(c: &Coef) -> usize {
    if c.is_zero() {
        return 1;
    }
    c.to_string().len()
}

fn usize_of(n: i64) -> Result<usize> {
    usize::try_from(n).map_err(|_| Error::new(format!("decimal exponent {n} is out of range")))
}

impl JsDecimal {
    pub const ZERO: JsDecimal = JsDecimal {
        negative: false,
        coef: Coef::ZERO,
        exp: 0,
    };

    /// An exact non-negative integer (`new Decimal(bn.toString())`).
    pub fn from_uint(v: impl Into<u128>) -> Self {
        JsDecimal {
            negative: false,
            coef: Coef::from(v.into()),
            exp: 0,
        }
    }

    /// An exact integer of up to 512 bits.
    pub fn from_big(v: super::utils::Big) -> Self {
        let bytes: [u8; 64] = v.to_le_bytes();
        let mut wide = [0u8; 128];
        for (d, s) in wide.iter_mut().zip(bytes.iter()) {
            *d = *s;
        }
        JsDecimal {
            negative: false,
            coef: Coef::from_le_bytes(wide),
            exp: 0,
        }
    }

    /// An exact signed integer.
    pub fn from_i64(v: i64) -> Self {
        JsDecimal {
            negative: v < 0,
            coef: Coef::from(v.unsigned_abs()),
            exp: 0,
        }
    }

    /// `10^n`, exact (`new Decimal(10 ** n)` for the small `n` the SDK uses).
    pub fn ten_to(n: i64) -> Self {
        JsDecimal {
            negative: false,
            coef: Coef::from(1u8),
            exp: n,
        }
    }

    pub fn is_zero(&self) -> bool {
        self.coef.is_zero()
    }

    fn rounded(self) -> Result<Self> {
        let n = digits(&self.coef);
        if n <= PRECISION {
            return Ok(self);
        }
        let drop = n - PRECISION;
        let divisor = ten_pow(drop)?;
        let q = self.coef / divisor;
        let r = self.coef % divisor;
        let two = Coef::from(2u8);
        let up = r
            .checked_mul(two)
            .ok_or_else(|| Error::new("decimal overflow"))?
            >= divisor;
        let coef = if up { q + Coef::from(1u8) } else { q };
        let exp = self
            .exp
            .checked_add(i64::try_from(drop).map_err(|_| Error::new("decimal exponent overflow"))?)
            .ok_or_else(|| Error::new("decimal exponent overflow"))?;
        Ok(JsDecimal {
            negative: self.negative && !coef.is_zero(),
            coef,
            exp,
        })
    }

    pub fn negated(self) -> Self {
        JsDecimal {
            negative: !self.negative && !self.coef.is_zero(),
            ..self
        }
    }

    pub fn abs(self) -> Self {
        JsDecimal {
            negative: false,
            ..self
        }
    }

    pub fn times(self, other: Self) -> Result<Self> {
        let coef = self
            .coef
            .checked_mul(other.coef)
            .ok_or_else(|| Error::new("decimal overflow in times"))?;
        JsDecimal {
            negative: (self.negative != other.negative) && !coef.is_zero(),
            coef,
            exp: self.exp + other.exp,
        }
        .rounded()
    }

    pub fn plus(self, other: Self) -> Result<Self> {
        if other.coef.is_zero() {
            return self.rounded();
        }
        if self.coef.is_zero() {
            return other.rounded();
        }
        let exp = self.exp.min(other.exp);
        let a = self
            .coef
            .checked_mul(ten_pow(usize_of(self.exp - exp)?)?)
            .ok_or_else(|| Error::new("decimal overflow in plus"))?;
        let b = other
            .coef
            .checked_mul(ten_pow(usize_of(other.exp - exp)?)?)
            .ok_or_else(|| Error::new("decimal overflow in plus"))?;
        let (negative, coef) = if self.negative == other.negative {
            (
                self.negative,
                a.checked_add(b)
                    .ok_or_else(|| Error::new("decimal overflow in plus"))?,
            )
        } else if a >= b {
            (self.negative, a - b)
        } else {
            (other.negative, b - a)
        };
        JsDecimal {
            negative: negative && !coef.is_zero(),
            coef,
            exp,
        }
        .rounded()
    }

    pub fn minus(self, other: Self) -> Result<Self> {
        self.plus(other.negated())
    }

    pub fn divided_by(self, other: Self) -> Result<Self> {
        if other.coef.is_zero() {
            return Err(Error::new("decimal division by zero"));
        }
        if self.coef.is_zero() {
            return Ok(JsDecimal::ZERO);
        }
        // Scale the dividend so the quotient carries at least PRECISION + 2
        // digits; the digits beyond are only needed to round.
        let da = digits(&self.coef);
        let db = digits(&other.coef);
        let k = (PRECISION + 2 + db + 1).saturating_sub(da);
        let n = self
            .coef
            .checked_mul(ten_pow(k)?)
            .ok_or_else(|| Error::new("decimal overflow in div"))?;
        let q = n / other.coef;
        let k = i64::try_from(k).map_err(|_| Error::new("decimal exponent overflow"))?;
        JsDecimal {
            negative: self.negative != other.negative,
            coef: q,
            exp: self.exp - other.exp - k,
        }
        .rounded()
    }

    pub fn sqrt(self) -> Result<Self> {
        if self.negative && !self.coef.is_zero() {
            return Err(Error::new("decimal square root of a negative number"));
        }
        if self.coef.is_zero() {
            return Ok(JsDecimal::ZERO);
        }
        let (mut coef, mut exp) = (self.coef, self.exp);
        if exp.rem_euclid(2) != 0 {
            coef = coef
                .checked_mul(Coef::from(10u8))
                .ok_or_else(|| Error::new("decimal overflow in sqrt"))?;
            exp -= 1;
        }
        let d = digits(&coef);
        // sqrt of a d-digit number has about d/2 digits; scale by 10^(2k) so
        // the root carries at least PRECISION + 2 digits.
        let k = (PRECISION + 3).saturating_sub(d / 2);
        let scaled = coef
            .checked_mul(ten_pow(2 * k)?)
            .ok_or_else(|| Error::new("decimal overflow in sqrt"))?;
        let root = scaled.root(2);
        let k = i64::try_from(k).map_err(|_| Error::new("decimal exponent overflow"))?;
        JsDecimal {
            negative: false,
            coef: root,
            exp: exp / 2 - k,
        }
        .rounded()
    }

    /// `base^n` for a non-negative integer `n` (`Decimal.pow(base, n)`).
    pub fn pow_int(base: Self, n: u32) -> Result<Self> {
        let mut coef = Coef::from(1u8);
        for _ in 0..n {
            coef = coef
                .checked_mul(base.coef)
                .ok_or_else(|| Error::new("decimal overflow in pow"))?;
        }
        JsDecimal {
            negative: base.negative && n % 2 == 1,
            coef,
            exp: base.exp * i64::from(n),
        }
        .rounded()
    }

    /// `x.floor()` as a non-negative integer; an error for a negative value
    /// (`new BN(x.floor().toFixed())` would not take one where the SDK uses it).
    pub fn floor_uint(self) -> Result<super::utils::Big> {
        if self.negative && !self.coef.is_zero() {
            return Err(Error::new(
                "a negative decimal where an unsigned integer is needed",
            ));
        }
        let v = if self.exp >= 0 {
            self.coef
                .checked_mul(ten_pow(usize_of(self.exp)?)?)
                .ok_or_else(|| Error::new("decimal overflow in floor"))?
        } else {
            let e = usize_of(-self.exp)?;
            if e > MAX_DIGITS {
                Coef::ZERO
            } else {
                self.coef / ten_pow(e)?
            }
        };
        let bytes: [u8; 128] = v.to_le_bytes();
        if bytes.iter().skip(64).any(|b| *b != 0) {
            return Err(Error::new("decimal floor does not fit in 512 bits"));
        }
        let mut narrow = [0u8; 64];
        for (d, s) in narrow.iter_mut().zip(bytes.iter()) {
            *d = *s;
        }
        Ok(super::utils::Big::from_le_bytes(narrow))
    }

    /// `Number(x.toString())`: the nearest f64, as JavaScript parses it.
    pub fn to_f64(self) -> Result<f64> {
        let text = format!(
            "{}{}e{}",
            if self.negative { "-" } else { "" },
            self.coef,
            self.exp
        );
        text.parse::<f64>()
            .map_err(|e| Error::new(format!("decimal {text} is not a number: {e}")))
    }
}

/// `coefficient e exponent`: exact, and read as a number by Python's `Decimal`.
impl std::fmt::Display for JsDecimal {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            f,
            "{}{}e{}",
            if self.negative { "-" } else { "" },
            self.coef,
            self.exp
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn d(v: u128) -> JsDecimal {
        JsDecimal::from_uint(v)
    }

    #[test]
    fn division_rounds_to_twenty_digits_half_up() {
        // 2/3 = 0.66666666666666666667 in decimal.js
        let x = d(2).divided_by(d(3)).unwrap();
        assert_eq!(x.coef, Coef::from(66_666_666_666_666_666_667u128));
        let x = d(1).divided_by(d(3)).unwrap();
        assert_eq!(x.coef, Coef::from(33_333_333_333_333_333_333u128));
        assert_eq!(x.exp, -20);
    }

    #[test]
    fn two_to_128_rounds() {
        let p = JsDecimal::pow_int(d(2), 128).unwrap();
        assert_eq!(p.coef, Coef::from(34_028_236_692_093_846_346u128));
        assert_eq!(p.exp, 19);
    }

    #[test]
    fn sqrt_is_correctly_rounded() {
        let r = d(2).sqrt().unwrap();
        // 1.4142135623730950488|0168872...
        assert_eq!(r.coef, Coef::from(14_142_135_623_730_950_488u128));
        let r = d(10).sqrt().unwrap();
        // 3.1622776601683793319|988935...
        assert_eq!(r.coef, Coef::from(31_622_776_601_683_793_320u128));
    }

    #[test]
    fn floor_of_a_fraction() {
        let x = d(7).divided_by(d(2)).unwrap();
        assert_eq!(x.floor_uint().unwrap(), super::super::utils::big(3u8));
    }
}
