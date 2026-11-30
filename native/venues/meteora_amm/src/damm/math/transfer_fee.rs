//! Token-2022 transfer fees as damm-v2-sdk applies them to quotes. Ported from
//! MeteoraAg/damm-v2-sdk src/helpers/token2022.ts @ 45009e04539b48b0a8e05fede83d5b5f76c8d286
//! (MIT, see NOTICE), with `calculateFee`/`getEpochFee` from @solana/spl-token (Apache-2.0).
//!
//! The caller reads the mint's `TransferFeeConfig` extension; a mint without
//! one takes no fee and is passed as `None`.

use condor_tx_core::Result;

use super::utils::{add, big, div, mul, sub, Big};

const MAX_FEE_BASIS_POINTS: u16 = 10_000;

/// One epoch's transfer fee.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TransferFee {
    pub epoch: u64,
    pub maximum_fee: u64,
    pub transfer_fee_basis_points: u16,
}

/// A mint's transfer fee at the current epoch (the SDK's `{ mint, currentEpoch }`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MintTransferFee {
    pub older: TransferFee,
    pub newer: TransferFee,
    pub current_epoch: u64,
}

impl MintTransferFee {
    /// `getEpochFee`.
    pub fn epoch_fee(&self) -> TransferFee {
        if self.current_epoch >= self.newer.epoch {
            self.newer
        } else {
            self.older
        }
    }
}

/// `calculateFee`: the fee on a pre-fee amount.
pub fn calculate_fee(fee: &TransferFee, pre_fee_amount: Big) -> Result<Big> {
    if fee.transfer_fee_basis_points == 0 || pre_fee_amount.is_zero() {
        return Ok(Big::ZERO);
    }
    let one = big(MAX_FEE_BASIS_POINTS);
    let numerator = mul(pre_fee_amount, big(fee.transfer_fee_basis_points))?;
    let raw = div(sub(add(numerator, one)?, big(1u8))?, one)?;
    Ok(raw.min(big(fee.maximum_fee)))
}

fn pre_fee_amount(fee: &TransferFee, post_fee_amount: Big) -> Result<Big> {
    if post_fee_amount.is_zero() {
        return Ok(Big::ZERO);
    }
    if fee.transfer_fee_basis_points == 0 {
        return Ok(post_fee_amount);
    }
    let maximum_fee = big(fee.maximum_fee);
    if fee.transfer_fee_basis_points == MAX_FEE_BASIS_POINTS {
        return add(post_fee_amount, maximum_fee);
    }
    let one = big(MAX_FEE_BASIS_POINTS);
    let numerator = mul(post_fee_amount, one)?;
    let denominator = sub(one, big(fee.transfer_fee_basis_points))?;
    let raw = div(sub(add(numerator, denominator)?, big(1u8))?, denominator)?;
    if sub(raw, post_fee_amount)? >= maximum_fee {
        return add(post_fee_amount, maximum_fee);
    }
    Ok(raw)
}

/// `calculateTransferFeeExcludedAmount`: what arrives of `amount` sent.
pub fn transfer_fee_excluded_amount(amount: Big, fee: Option<&MintTransferFee>) -> Result<Big> {
    match fee {
        None => Ok(amount),
        Some(f) => sub(amount, calculate_fee(&f.epoch_fee(), amount)?),
    }
}

/// `calculateTransferFeeIncludedAmount`: what must be sent for `amount` to arrive.
pub fn transfer_fee_included_amount(amount: Big, fee: Option<&MintTransferFee>) -> Result<Big> {
    if amount.is_zero() {
        return Ok(Big::ZERO);
    }
    let Some(f) = fee else {
        return Ok(amount);
    };
    let epoch_fee = f.epoch_fee();
    let transfer_fee = if epoch_fee.transfer_fee_basis_points == MAX_FEE_BASIS_POINTS {
        big(epoch_fee.maximum_fee)
    } else {
        calculate_fee(&epoch_fee, pre_fee_amount(&epoch_fee, amount)?)?
    };
    add(amount, transfer_fee)
}
