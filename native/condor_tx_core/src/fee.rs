//! The platform fee's arithmetic.

use crate::{Error, Result};

/// A fee rate's unit: a hundredth of a basis point. 1_000_000 of them is
/// all of an amount.
pub const RATE_UNITS: u64 = 1_000_000;

/// `rate` hundredths of a bps of `amount` raw units, rounded down. A rate
/// of 0 is no fee (a payer whose CNDR stake takes all of it off).
pub fn platform_fee(amount: u64, rate: u32) -> Result<u64> {
    if u64::from(rate) > RATE_UNITS {
        return Err(Error::new(format!(
            "a fee rate is 0 to {RATE_UNITS} hundredths of a bps, not {rate}"
        )));
    }
    let fee = u128::from(amount) * u128::from(rate) / u128::from(RATE_UNITS);
    u64::try_from(fee).map_err(|_| Error::new("the fee overflows u64"))
}

#[cfg(test)]
mod tests {
    use super::*;

    // The cases of the retired Gateway's platform-fee test (arithmetic), at
    // 5 bps (500 hundredths), and the rates a CNDR stake gives.
    #[test]
    fn a_rate_of_a_raw_amount_rounded_down() {
        assert_eq!(platform_fee(1_000_000_000, 500).unwrap(), 500_000);
        assert_eq!(platform_fee(1_999, 500).unwrap(), 0);
        assert_eq!(platform_fee(2_000, 500).unwrap(), 1);
        assert_eq!(platform_fee(1_000_000_000, 250).unwrap(), 250_000);
        assert_eq!(platform_fee(1_000_000_000, 0).unwrap(), 0);
        assert_eq!(platform_fee(123, 1_000_000).unwrap(), 123);
        assert_eq!(platform_fee(u64::MAX, 1_000_000).unwrap(), u64::MAX);
        assert!(platform_fee(1, 1_000_001).is_err());
    }
}
