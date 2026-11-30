//! Raydium AMM v4, read only: its swap fee. The layout is the program's
//! `AmmInfo` and `Fees` (raydium-io/raydium-amm `program/src/state.rs`,
//! Apache-2.0, see `vendor/LICENSE-raydium-apache-2.0`): sixteen u64 fields,
//! then `Fees`, whose `swap_fee_numerator` and `swap_fee_denominator` are its
//! seventh and eighth u64. Nothing here builds on the program.

use condor_tx_core::{Error, Result};

/// An `AmmInfo` account's size.
pub const ACCOUNT_SIZE: usize = 752;
/// `Fees::swap_fee_numerator`'s offset: 16 u64 fields, then 6 of `Fees`.
const SWAP_FEE_NUMERATOR: usize = 8 * (16 + 6);

fn le_u64(data: &[u8], at: usize) -> Result<u64> {
    let bytes: [u8; 8] = data
        .get(at..at + 8)
        .and_then(|b| b.try_into().ok())
        .ok_or_else(|| Error::new("the AMM v4 pool is too short"))?;
    Ok(u64::from_le_bytes(bytes))
}

/// `(swap_fee_numerator, swap_fee_denominator)`: what a swap pays.
pub fn swap_fee(data: &[u8]) -> Result<(u64, u64)> {
    if data.len() != ACCOUNT_SIZE {
        return Err(Error::new(format!(
            "an AMM v4 pool is {ACCOUNT_SIZE} bytes, not {}",
            data.len()
        )));
    }
    let numerator = le_u64(data, SWAP_FEE_NUMERATOR)?;
    let denominator = le_u64(data, SWAP_FEE_NUMERATOR + 8)?;
    if denominator == 0 || numerator >= denominator {
        return Err(Error::new(format!(
            "the AMM v4 pool's swap fee {numerator}/{denominator} is not a rate"
        )));
    }
    Ok((numerator, denominator))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_the_swap_fee_after_the_sixteen_fields_and_six_of_fees() {
        let mut data = vec![0u8; ACCOUNT_SIZE];
        for (i, v) in [5u64, 10_000, 25, 10_000, 12, 100, 25, 10_000]
            .iter()
            .enumerate()
        {
            data[128 + 8 * i..136 + 8 * i].copy_from_slice(&v.to_le_bytes());
        }
        assert_eq!(swap_fee(&data).unwrap(), (25, 10_000));
        assert!(swap_fee(&data[..700]).is_err());
    }
}
