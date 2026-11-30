//! SPL Token and Token-2022 as the Raydium programs use them: wrapped SOL,
//! and the transfer fee a Token-2022 mint withholds, forward and inverse, as
//! the programs compute it. Associated accounts and reading mint and token
//! accounts are `condor_tx_core::token`'s.

use condor_tx_core::{AccountMeta, Error, Instruction, Pubkey, Result};
use spl_token_2022_interface::extension::transfer_fee::{
    TransferFee as SplTransferFee, MAX_FEE_BASIS_POINTS,
};

pub use condor_tx_core::token::{ata, create_ata_idempotent, MintInfo, TransferFee};

pub const TOKEN_PROGRAM: Pubkey =
    Pubkey::from_str_const("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA");
pub const TOKEN_2022_PROGRAM: Pubkey =
    Pubkey::from_str_const("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb");
pub const ATA_PROGRAM: Pubkey =
    Pubkey::from_str_const("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL");
pub const SYSTEM_PROGRAM: Pubkey = Pubkey::from_str_const("11111111111111111111111111111111");
pub const MEMO_PROGRAM: Pubkey =
    Pubkey::from_str_const("MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr");
pub const RENT_SYSVAR: Pubkey =
    Pubkey::from_str_const("SysvarRent111111111111111111111111111111111");
pub const WSOL_MINT: Pubkey = Pubkey::from_str_const("So11111111111111111111111111111111111111112");

/// A mint read at `epoch`: `(owner program, data)`.
pub fn read_mint(owner: &Pubkey, data: &[u8], epoch: u64) -> Result<MintInfo> {
    condor_tx_core::token::mint(owner, data, epoch)
}

/// A token account's balance: `(owner program, data)`.
pub fn read_amount(owner: &Pubkey, data: &[u8]) -> Result<u64> {
    condor_tx_core::token::token_account(owner, data).map(|a| a.amount)
}

/// Move `lamports` into `owner`'s wrapped-SOL account (which must exist or be
/// created first) and sync its balance.
pub fn wrap_sol(owner: &Pubkey, lamports: u64) -> Result<Vec<Instruction>> {
    let account = ata(owner, &WSOL_MINT, &TOKEN_PROGRAM)?;
    let mut data = vec![2, 0, 0, 0];
    data.extend_from_slice(&lamports.to_le_bytes());
    let transfer = Instruction {
        program_id: SYSTEM_PROGRAM,
        accounts: vec![
            AccountMeta::new(*owner, true),
            AccountMeta::new(account, false),
        ],
        data,
    };
    let sync = spl_token_2022_interface::instruction::sync_native(&TOKEN_PROGRAM, &account)
        .map_err(|e| Error::new(format!("sync_native: {e}")))?;
    Ok(vec![transfer, sync])
}

/// Close `owner`'s wrapped-SOL account, returning its SOL to `owner`.
pub fn unwrap_sol(owner: &Pubkey) -> Result<Instruction> {
    let account = ata(owner, &WSOL_MINT, &TOKEN_PROGRAM)?;
    spl_token_2022_interface::instruction::close_account(
        &TOKEN_PROGRAM,
        &account,
        owner,
        owner,
        &[],
    )
    .map_err(|e| Error::new(format!("close_account: {e}")))
}

/// The transfer fee of a mint, forward and inverse.
pub trait TransferFees {
    /// The fee withheld from a transfer of `amount` (what leaves the sender).
    fn fee_on(&self, amount: u64) -> Result<u64>;
    /// The fee to add to `post_fee_amount` so that exactly it arrives.
    fn inverse_fee_on(&self, post_fee_amount: u64) -> Result<u64>;
}

fn spl_fee(fee: TransferFee) -> SplTransferFee {
    SplTransferFee {
        epoch: 0.into(),
        maximum_fee: fee.maximum.into(),
        transfer_fee_basis_points: fee.bps.into(),
    }
}

impl TransferFees for MintInfo {
    /// Token-2022's own `calculate_fee`.
    fn fee_on(&self, amount: u64) -> Result<u64> {
        match self.transfer_fee {
            None => Ok(0),
            Some(fee) => spl_fee(fee)
                .calculate_fee(amount)
                .ok_or_else(|| Error::new(format!("the transfer fee on {amount} overflows"))),
        }
    }

    /// As the Raydium programs compute it (`get_transfer_inverse_fee`): the
    /// maximum at 100%, else Token-2022's `calculate_inverse_fee`, refused
    /// when it does not invert.
    fn inverse_fee_on(&self, post_fee_amount: u64) -> Result<u64> {
        let Some(fee) = self.transfer_fee else {
            return Ok(0);
        };
        if post_fee_amount == 0 {
            return Err(Error::new("an inverse transfer fee on 0"));
        }
        if fee.bps == MAX_FEE_BASIS_POINTS {
            return Ok(fee.maximum);
        }
        let fee = spl_fee(fee);
        let inverse = fee.calculate_inverse_fee(post_fee_amount).ok_or_else(|| {
            Error::new(format!("the transfer fee on {post_fee_amount} overflows"))
        })?;
        let check = post_fee_amount
            .checked_add(inverse)
            .and_then(|pre| fee.calculate_fee(pre))
            .ok_or_else(|| Error::new("the amount with its transfer fee overflows"))?;
        if check != inverse {
            return Err(Error::new(format!(
                "the transfer fee to receive {post_fee_amount} does not invert ({inverse} vs {check})"
            )));
        }
        Ok(inverse)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fee(bps: u16, maximum: u64) -> MintInfo {
        MintInfo {
            program: TOKEN_2022_PROGRAM,
            decimals: 6,
            supply: 0,
            transfer_fee: Some(TransferFee { bps, maximum }),
            transfer_hook: None,
            paused: false,
            non_transferable: false,
            default_frozen: false,
            permanent_delegate: None,
            freeze_authority: None,
        }
    }

    #[test]
    fn the_fee_rounds_up_and_caps() {
        assert_eq!(fee(100, u64::MAX).fee_on(1).unwrap(), 1);
        assert_eq!(fee(100, u64::MAX).fee_on(10_000).unwrap(), 100);
        assert_eq!(fee(100, u64::MAX).fee_on(10_001).unwrap(), 101);
        assert_eq!(fee(100, 50).fee_on(10_000).unwrap(), 50);
    }

    #[test]
    fn the_inverse_fee_delivers_the_amount() {
        for post in [1_u64, 99, 9_900, 1_000_000, 123_456_789] {
            let m = fee(250, u64::MAX);
            let f = m.inverse_fee_on(post).unwrap();
            assert_eq!(post + f - m.fee_on(post + f).unwrap(), post);
        }
        assert_eq!(fee(10_000, 7).inverse_fee_on(5).unwrap(), 7);
    }

    #[test]
    fn a_classic_mint_has_no_fee() {
        let m = MintInfo {
            program: TOKEN_PROGRAM,
            decimals: 9,
            supply: 0,
            transfer_fee: None,
            transfer_hook: None,
            paused: false,
            non_transferable: false,
            default_frozen: false,
            permanent_delegate: None,
            freeze_authority: None,
        };
        assert_eq!(m.fee_on(1_000).unwrap(), 0);
        assert_eq!(m.inverse_fee_on(1_000).unwrap(), 0);
    }
}
