//! Ported from @meteora-ag/dlmm 1.7.5 (ISC, see LICENSE-THIRD-PARTY),
//! `helpers/token_2022.ts`: Token-2022 transfer fees and the extra accounts a
//! mint's transfer hook needs.

use std::collections::HashMap;

use anchor_lang::prelude::{AccountMeta, Pubkey};
use condor_tx_core::{Error, Result};
use spl_token_2022_interface::extension::transfer_fee::{
    TransferFee, TransferFeeConfig, MAX_FEE_BASIS_POINTS,
};
use spl_token_2022_interface::extension::{BaseStateWithExtensions, StateWithExtensions};
use spl_token_2022_interface::state::Mint;

use crate::bn::{bn, Bn};
use crate::spl::{TOKEN_2022_PROGRAM_ID, TOKEN_PROGRAM_ID};
use crate::state::Account;

fn unpack(mint: &Account) -> Result<StateWithExtensions<'_, Mint>> {
    StateWithExtensions::<Mint>::unpack(&mint.data)
        .map_err(|e| Error::new(format!("a mint account does not unpack: {e}")))
}

/// A mint's decimals.
pub fn decimals(mint: &Account) -> Result<u8> {
    Ok(unpack(mint)?.base.decimals)
}

/// The mint's transfer fee in force at `epoch`, if it charges one.
pub fn epoch_fee(mint: &Account, epoch: u64) -> Result<Option<TransferFee>> {
    if mint.owner != TOKEN_2022_PROGRAM_ID {
        return Ok(None);
    }
    let state = unpack(mint)?;
    Ok(state
        .get_extension::<TransferFeeConfig>()
        .ok()
        .map(|config| *config.get_epoch_fee(epoch)))
}

fn calculate_fee(fee: &TransferFee, amount: &Bn) -> Result<Bn> {
    let amount = crate::bn::to_u64(amount, "a transfer amount")?;
    fee.calculate_fee(amount)
        .map(bn)
        .ok_or_else(|| Error::new("the transfer fee overflows"))
}

fn pre_fee_amount(fee: &TransferFee, post_fee_amount: &Bn) -> Bn {
    use num_traits::Zero;
    if post_fee_amount.is_zero() {
        return bn(0);
    }
    let bps = u16::from(fee.transfer_fee_basis_points);
    if bps == 0 {
        return post_fee_amount.clone();
    }
    let maximum_fee = bn(u64::from(fee.maximum_fee));
    if bps == MAX_FEE_BASIS_POINTS {
        return post_fee_amount + maximum_fee;
    }
    let one = bn(MAX_FEE_BASIS_POINTS);
    let denominator = &one - bn(bps);
    let raw = (post_fee_amount * &one + &denominator - 1) / &denominator;
    if &raw - post_fee_amount >= maximum_fee {
        return post_fee_amount + maximum_fee;
    }
    raw
}

/// `calculateTransferFeeIncludedAmount`: what to send for `amount` to arrive.
pub fn transfer_fee_included(amount: &Bn, mint: &Account, epoch: u64) -> Result<Bn> {
    use num_traits::Zero;
    if amount.is_zero() {
        return Ok(bn(0));
    }
    let Some(fee) = epoch_fee(mint, epoch)? else {
        return Ok(amount.clone());
    };
    let transfer_fee = if u16::from(fee.transfer_fee_basis_points) == MAX_FEE_BASIS_POINTS {
        bn(u64::from(fee.maximum_fee))
    } else {
        calculate_fee(&fee, &pre_fee_amount(&fee, amount))?
    };
    Ok(amount + transfer_fee)
}

/// `calculateTransferFeeExcludedAmount`: what arrives when `amount` is sent.
pub fn transfer_fee_excluded(amount: &Bn, mint: &Account, epoch: u64) -> Result<Bn> {
    let Some(fee) = epoch_fee(mint, epoch)? else {
        return Ok(amount.clone());
    };
    Ok(amount - calculate_fee(&fee, amount)?)
}

/// The mint's transfer-hook program, if it has one.
pub fn transfer_hook_program(mint: &Account) -> Result<Option<Pubkey>> {
    condor_tx_core::token::transfer_hook_program(&mint.owner, &mint.data)
}

/// The address a transfer hook keeps its extra account metas at.
pub fn extra_account_metas_address(mint: &Pubkey, hook_program: &Pubkey) -> Pubkey {
    condor_tx_core::token::extra_account_metas_address(mint, hook_program)
}

/// The accounts the DLMM program passes on to the mint's transfer hook
/// (`remaining_accounts`), resolved by the transaction core's resolver
/// ([`condor_tx_core::token::transfer_hook_accounts`]) as the SDK does: for a
/// transfer whose source, destination and authority are not known yet. A hook
/// with none is still named, by its program.
pub fn transfer_hook_accounts(
    mint_key: &Pubkey,
    mint: &Account,
    accounts: &HashMap<Pubkey, Vec<u8>>,
) -> Result<Vec<AccountMeta>> {
    if mint.owner != TOKEN_PROGRAM_ID && mint.owner != TOKEN_2022_PROGRAM_ID {
        return Ok(vec![]);
    }
    let Some(hook_program) = transfer_hook_program(mint)? else {
        return Ok(vec![]);
    };
    let zero = Pubkey::default();
    let mut metas = condor_tx_core::token::transfer_hook_accounts(
        &mint.owner,
        &zero,
        mint_key,
        &zero,
        &zero,
        0,
        decimals(mint)?,
        &hook_program,
        accounts,
    )?;
    if metas.is_empty() {
        metas.push(AccountMeta::new_readonly(hook_program, false));
    }
    Ok(metas)
}

#[cfg(test)]
mod tests {
    use super::*;
    use spl_tlv_account_resolution::account::ExtraAccountMeta;
    use spl_tlv_account_resolution::state::ExtraAccountMetaList;
    use spl_token_2022_interface::extension::transfer_hook::TransferHook;
    use spl_token_2022_interface::extension::{
        BaseStateWithExtensionsMut, ExtensionType, StateWithExtensionsMut,
    };
    use spl_transfer_hook_interface::instruction::ExecuteInstruction;

    fn sol(key: &Pubkey) -> solana_pubkey::Pubkey {
        solana_pubkey::Pubkey::new_from_array(key.to_bytes())
    }

    fn hooked_mint(hook: &Pubkey) -> Account {
        let size = ExtensionType::try_calculate_account_len::<Mint>(&[ExtensionType::TransferHook])
            .unwrap();
        let mut data = vec![0u8; size];
        let mut state = StateWithExtensionsMut::<Mint>::unpack_uninitialized(&mut data).unwrap();
        state
            .init_extension::<TransferHook>(true)
            .unwrap()
            .program_id = Some(sol(hook)).try_into().unwrap();
        state.base = Mint {
            decimals: 6,
            is_initialized: true,
            ..Mint::default()
        };
        state.pack_base();
        state.init_account_type().unwrap();
        Account {
            owner: TOKEN_2022_PROGRAM_ID,
            data,
        }
    }

    #[test]
    fn a_hooked_mint_names_its_extra_accounts_then_the_hook() {
        let mint = Pubkey::new_unique();
        let hook = Pubkey::new_unique();
        let extra = Pubkey::new_unique();
        let validation = extra_account_metas_address(&mint, &hook);
        let mut list = vec![0u8; ExtraAccountMetaList::size_of(1).unwrap()];
        ExtraAccountMetaList::init::<ExecuteInstruction>(
            &mut list,
            &[ExtraAccountMeta::new_with_pubkey(&sol(&extra), false, true).unwrap()],
        )
        .unwrap();
        let accounts = HashMap::from([(validation, list)]);
        let metas = transfer_hook_accounts(&mint, &hooked_mint(&hook), &accounts).unwrap();
        let keys: Vec<(Pubkey, bool)> = metas.iter().map(|m| (m.pubkey, m.is_writable)).collect();
        assert_eq!(
            keys,
            vec![(extra, true), (hook, false), (validation, false)]
        );
    }

    #[test]
    fn a_hook_whose_list_was_not_read_is_an_error() {
        let mint = Pubkey::new_unique();
        let hook = Pubkey::new_unique();
        let err = transfer_hook_accounts(&mint, &hooked_mint(&hook), &HashMap::new()).unwrap_err();
        assert!(err.0.contains("transfer hook"), "{err}");
    }

    #[test]
    fn a_plain_mint_has_no_hook() {
        let account = Account {
            owner: TOKEN_PROGRAM_ID,
            data: vec![0u8; 82],
        };
        assert!(
            transfer_hook_accounts(&Pubkey::new_unique(), &account, &HashMap::new())
                .unwrap()
                .is_empty()
        );
    }
}
