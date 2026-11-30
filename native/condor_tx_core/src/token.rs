//! SPL Token and Token-2022: associated accounts, transfers, the extra
//! accounts a mint's transfer hook needs, and reading mint and token accounts.

use std::collections::HashMap;
use std::future::Future;
use std::pin::pin;
use std::task::{self, Poll, Waker};

use crate::{AccountMeta, Error, Instruction, Pubkey, Result};
use spl_token_2022_interface::extension::default_account_state::DefaultAccountState;
use spl_token_2022_interface::extension::non_transferable::NonTransferable;
use spl_token_2022_interface::extension::pausable::PausableConfig;
use spl_token_2022_interface::extension::permanent_delegate::get_permanent_delegate;
use spl_token_2022_interface::extension::transfer_fee::{
    TransferFee as FeeSchedule, TransferFeeAmount, TransferFeeConfig,
};
use spl_token_2022_interface::extension::{
    transfer_hook, BaseStateWithExtensions, StateWithExtensions,
};
use spl_token_2022_interface::state::{Account, AccountState, Mint};
use spl_transfer_hook_interface::offchain::add_extra_account_metas_for_execute;

/// The classic SPL Token program.
pub fn token_program() -> Pubkey {
    Pubkey::from_str_const("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA")
}

/// Token-2022.
pub fn token_2022_program() -> Pubkey {
    spl_token_2022_interface::id()
}

pub fn ata_program() -> Pubkey {
    spl_associated_token_account_interface::program::id()
}

fn check_program(program: &Pubkey) -> Result<()> {
    if *program == token_program() || *program == token_2022_program() {
        Ok(())
    } else {
        Err(Error::new(format!("{program} is not a token program")))
    }
}

/// `owner`'s associated token account for `mint` under `program`.
pub fn ata(owner: &Pubkey, mint: &Pubkey, program: &Pubkey) -> Result<Pubkey> {
    check_program(program)?;
    Ok(
        spl_associated_token_account_interface::address::get_associated_token_address_with_program_id(
            owner, mint, program,
        ),
    )
}

/// Create `owner`'s associated account for `mint`, paid by `payer`; a no-op
/// when it exists.
pub fn create_ata_idempotent(
    payer: &Pubkey,
    owner: &Pubkey,
    mint: &Pubkey,
    program: &Pubkey,
) -> Result<Instruction> {
    check_program(program)?;
    Ok(
        spl_associated_token_account_interface::instruction::create_associated_token_account_idempotent(
            payer, owner, mint, program,
        ),
    )
}

/// `amount` raw units of `mint` (with `decimals`) from `source` to
/// `destination`, signed by `authority`.
pub fn transfer_checked(
    program: &Pubkey,
    source: &Pubkey,
    mint: &Pubkey,
    destination: &Pubkey,
    authority: &Pubkey,
    amount: u64,
    decimals: u8,
) -> Result<Instruction> {
    check_program(program)?;
    spl_token_2022_interface::instruction::transfer_checked(
        program,
        source,
        mint,
        destination,
        authority,
        &[],
        amount,
        decimals,
    )
    .map_err(|e| Error::new(format!("transfer_checked: {e}")))
}

/// [`transfer_checked`], followed by the accounts `mint`'s transfer hook
/// (`hook`, its program) needs for exactly this transfer: resolved from
/// `accounts` (the hook's extra-account-metas account, and any account its
/// seeds read) by [`transfer_hook_accounts`]. No hook: the plain transfer.
#[allow(clippy::too_many_arguments)]
pub fn transfer_checked_hooked(
    program: &Pubkey,
    source: &Pubkey,
    mint: &Pubkey,
    destination: &Pubkey,
    authority: &Pubkey,
    amount: u64,
    decimals: u8,
    hook: Option<&Pubkey>,
    accounts: &HashMap<Pubkey, Vec<u8>>,
) -> Result<Instruction> {
    let mut ix = transfer_checked(
        program,
        source,
        mint,
        destination,
        authority,
        amount,
        decimals,
    )?;
    if let Some(hook) = hook {
        let extra = transfer_hook_accounts(
            program,
            source,
            mint,
            destination,
            authority,
            amount,
            decimals,
            hook,
            accounts,
        )?;
        ix.accounts.extend(extra);
    }
    Ok(ix)
}

/// The mint's transfer-hook program, if it has one (a Token-2022 mint whose
/// hook extension names a program).
pub fn transfer_hook_program(program: &Pubkey, data: &[u8]) -> Result<Option<Pubkey>> {
    if *program != token_2022_program() {
        return Ok(None);
    }
    let state = StateWithExtensions::<Mint>::unpack(data)
        .map_err(|e| Error::new(format!("not a mint account: {e}")))?;
    Ok(transfer_hook::get_program_id(&state).filter(|id| *id != Pubkey::default()))
}

/// The address a transfer hook keeps its extra account metas at.
pub fn extra_account_metas_address(mint: &Pubkey, hook: &Pubkey) -> Pubkey {
    spl_transfer_hook_interface::get_extra_account_metas_address(mint, hook)
}

/// Poll a future that never waits (every account it asks for is already in
/// memory) to its end.
fn run_ready<F: Future>(future: F) -> Result<F::Output> {
    let mut future = pin!(future);
    match future
        .as_mut()
        .poll(&mut task::Context::from_waker(Waker::noop()))
    {
        Poll::Ready(output) => Ok(output),
        Poll::Pending => Err(Error::new("transfer-hook resolution waited on the network")),
    }
}

/// `getExtraAccountMetasForTransferHook` (ported from @meteora-ag/dlmm 1.7.5,
/// ISC, `helpers/token_2022.ts`): the accounts after a `transfer_checked`'s
/// first four that `mint`'s hook program `hook` needs for that transfer — its
/// extra accounts, then the hook program and its extra-account-metas account —
/// resolved from `accounts`. A list that was not read is an error.
#[allow(clippy::too_many_arguments)]
pub fn transfer_hook_accounts(
    program: &Pubkey,
    source: &Pubkey,
    mint: &Pubkey,
    destination: &Pubkey,
    authority: &Pubkey,
    amount: u64,
    decimals: u8,
    hook: &Pubkey,
    accounts: &HashMap<Pubkey, Vec<u8>>,
) -> Result<Vec<AccountMeta>> {
    let mut transfer = transfer_checked(
        program,
        source,
        mint,
        destination,
        authority,
        amount,
        decimals,
    )?;
    let fetch = |address: Pubkey| {
        let data = accounts.get(&address).cloned();
        async move { Ok::<Option<Vec<u8>>, Box<dyn std::error::Error + Send + Sync>>(data) }
    };
    run_ready(add_extra_account_metas_for_execute(
        &mut transfer,
        hook,
        source,
        mint,
        destination,
        authority,
        amount,
        fetch,
    ))?
    .map_err(|e| Error::new(format!("resolving the transfer hook of {mint}: {e}")))?;
    Ok(transfer.accounts.into_iter().skip(4).collect())
}

/// Burn `amount` raw units of `mint` (with `decimals`) from `account`, signed
/// by `authority`.
pub fn burn_checked(
    program: &Pubkey,
    account: &Pubkey,
    mint: &Pubkey,
    authority: &Pubkey,
    amount: u64,
    decimals: u8,
) -> Result<Instruction> {
    check_program(program)?;
    spl_token_2022_interface::instruction::burn_checked(
        program,
        account,
        mint,
        authority,
        &[],
        amount,
        decimals,
    )
    .map_err(|e| Error::new(format!("burn_checked: {e}")))
}

/// Close `account`, its lamports to `destination`, signed by `owner`.
pub fn close_account(
    program: &Pubkey,
    account: &Pubkey,
    destination: &Pubkey,
    owner: &Pubkey,
) -> Result<Instruction> {
    check_program(program)?;
    spl_token_2022_interface::instruction::close_account(program, account, destination, owner, &[])
        .map_err(|e| Error::new(format!("close_account: {e}")))
}

/// What a transfer of a mint costs in its own fee (Token-2022's transfer-fee
/// extension), at an epoch.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TransferFee {
    pub bps: u16,
    pub maximum: u64,
}

/// A mint account, read.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MintInfo {
    pub program: Pubkey,
    pub decimals: u8,
    pub supply: u64,
    /// The transfer fee in force at the epoch asked about, if the mint has one.
    pub transfer_fee: Option<TransferFee>,
    /// The mint's transfer-hook program, if it has one.
    pub transfer_hook: Option<Pubkey>,
    /// Token-2022's pausable extension, set to paused: no transfer, mint or
    /// burn of it succeeds until it is resumed.
    pub paused: bool,
    /// Token-2022's non-transferable extension: it can't be transferred at all.
    pub non_transferable: bool,
    /// Token-2022's default account state is frozen: every new account for
    /// it starts frozen until its freeze authority thaws it.
    pub default_frozen: bool,
    /// Token-2022's permanent delegate, who may move or burn it out of any
    /// account.
    pub permanent_delegate: Option<Pubkey>,
    /// Who may freeze any account of it, if anyone.
    pub freeze_authority: Option<Pubkey>,
}

/// `data`, a mint account owned by `program`, read at `epoch`.
pub fn mint(program: &Pubkey, data: &[u8], epoch: u64) -> Result<MintInfo> {
    check_program(program)?;
    let state = StateWithExtensions::<Mint>::unpack(data)
        .map_err(|e| Error::new(format!("not a mint account: {e}")))?;
    let transfer_fee = state
        .get_extension::<TransferFeeConfig>()
        .ok()
        .map(|config| {
            let fee = config.get_epoch_fee(epoch);
            TransferFee {
                bps: u16::from(fee.transfer_fee_basis_points),
                maximum: u64::from(fee.maximum_fee),
            }
        });
    Ok(MintInfo {
        program: *program,
        decimals: state.base.decimals,
        supply: state.base.supply,
        transfer_fee,
        transfer_hook: transfer_hook_program(program, data)?,
        paused: state
            .get_extension::<PausableConfig>()
            .is_ok_and(|config| bool::from(config.paused)),
        non_transferable: state.get_extension::<NonTransferable>().is_ok(),
        default_frozen: state
            .get_extension::<DefaultAccountState>()
            .is_ok_and(|default| default.state == AccountState::Frozen as u8),
        permanent_delegate: get_permanent_delegate(&state),
        freeze_authority: state.base.freeze_authority.into(),
    })
}

/// What a transfer of `amount` raw units withholds under a transfer fee of
/// `bps` capped at `maximum` (the fee in force, [`MintInfo::transfer_fee`]):
/// Token-2022's own rounding, up.
pub fn fee_on(bps: u16, maximum: u64, amount: u64) -> Result<u64> {
    FeeSchedule {
        epoch: 0.into(),
        maximum_fee: maximum.into(),
        transfer_fee_basis_points: bps.into(),
    }
    .calculate_fee(amount)
    .ok_or_else(|| Error::new(format!("the transfer fee on {amount} overflows")))
}

/// The fee Token-2022 withholds from a transfer of `amount` raw units of the
/// mint in `data` at `epoch`; 0 for a mint without the extension.
pub fn transfer_fee(program: &Pubkey, data: &[u8], epoch: u64, amount: u64) -> Result<u64> {
    check_program(program)?;
    let state = StateWithExtensions::<Mint>::unpack(data)
        .map_err(|e| Error::new(format!("not a mint account: {e}")))?;
    match state.get_extension::<TransferFeeConfig>() {
        Err(_) => Ok(0),
        Ok(config) => config
            .calculate_epoch_fee(epoch, amount)
            .ok_or_else(|| Error::new(format!("the transfer fee on {amount} overflows"))),
    }
}

/// A token account, read.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TokenAccountInfo {
    pub mint: Pubkey,
    pub owner: Pubkey,
    pub amount: u64,
    pub delegate: Option<Pubkey>,
    pub close_authority: Option<Pubkey>,
    /// Frozen by the mint's freeze authority: nothing moves in or out.
    pub frozen: bool,
    /// What Token-2022's transfer fee withheld in it, outside `amount`.
    pub withheld: u64,
}

/// `data`, a token account owned by `program`.
pub fn token_account(program: &Pubkey, data: &[u8]) -> Result<TokenAccountInfo> {
    check_program(program)?;
    let state = StateWithExtensions::<Account>::unpack(data)
        .map_err(|e| Error::new(format!("not a token account: {e}")))?;
    let base = state.base;
    Ok(TokenAccountInfo {
        mint: base.mint,
        owner: base.owner,
        amount: base.amount,
        delegate: base.delegate.into(),
        close_authority: base.close_authority.into(),
        frozen: base.state == AccountState::Frozen,
        withheld: state
            .get_extension::<TransferFeeAmount>()
            .map_or(0, |fee| u64::from(fee.withheld_amount)),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use solana_program::program_option::COption;
    use solana_program::program_pack::Pack;
    use spl_token_2022_interface::extension::ExtensionType;

    fn classic_mint(decimals: u8) -> Vec<u8> {
        let mut data = vec![0u8; Mint::LEN];
        Mint {
            mint_authority: COption::None,
            supply: 1_000,
            decimals,
            is_initialized: true,
            freeze_authority: COption::None,
        }
        .pack_into_slice(&mut data);
        data
    }

    fn fee_mint(bps: u16, maximum: u64) -> Vec<u8> {
        use spl_token_2022_interface::extension::{
            BaseStateWithExtensionsMut, StateWithExtensionsMut,
        };
        let size =
            ExtensionType::try_calculate_account_len::<Mint>(&[ExtensionType::TransferFeeConfig])
                .unwrap();
        let mut data = vec![0u8; size];
        let mut state = StateWithExtensionsMut::<Mint>::unpack_uninitialized(&mut data).unwrap();
        let config = state.init_extension::<TransferFeeConfig>(true).unwrap();
        config.newer_transfer_fee.transfer_fee_basis_points = bps.into();
        config.newer_transfer_fee.maximum_fee = maximum.into();
        config.older_transfer_fee = config.newer_transfer_fee;
        state.base = Mint {
            mint_authority: COption::None,
            supply: 5,
            decimals: 6,
            is_initialized: true,
            freeze_authority: COption::None,
        };
        state.pack_base();
        state.init_account_type().unwrap();
        data
    }

    #[test]
    fn a_classic_mint_reads_its_decimals_and_has_no_fee() {
        let info = mint(&token_program(), &classic_mint(9), 700).unwrap();
        assert_eq!(
            (info.decimals, info.supply, info.transfer_fee),
            (9, 1_000, None)
        );
        assert_eq!(
            transfer_fee(&token_program(), &classic_mint(9), 700, 1_000_000).unwrap(),
            0
        );
    }

    #[test]
    fn a_token_2022_mint_with_a_transfer_fee() {
        let data = fee_mint(100, 5_000);
        let info = mint(&token_2022_program(), &data, 700).unwrap();
        assert_eq!(
            info.transfer_fee,
            Some(TransferFee {
                bps: 100,
                maximum: 5_000
            })
        );
        // 1% of 100_000, and the maximum caps 1% of 10_000_000.
        assert_eq!(
            transfer_fee(&token_2022_program(), &data, 700, 100_000).unwrap(),
            1_000
        );
        assert_eq!(
            transfer_fee(&token_2022_program(), &data, 700, 10_000_000).unwrap(),
            5_000
        );
    }

    #[test]
    fn garbage_is_not_a_mint_and_a_foreign_program_is_refused() {
        assert!(mint(&token_program(), &[1, 2, 3], 0).is_err());
        let err = mint(&Pubkey::new_unique(), &classic_mint(6), 0).unwrap_err();
        assert!(err.0.ends_with("is not a token program"));
    }

    #[test]
    fn a_transfer_checked_to_an_associated_account() {
        let (owner, to, mint_key) = (
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
        );
        let source = ata(&owner, &mint_key, &token_program()).unwrap();
        let destination = ata(&to, &mint_key, &token_program()).unwrap();
        let ix = transfer_checked(
            &token_program(),
            &source,
            &mint_key,
            &destination,
            &owner,
            2_500,
            6,
        )
        .unwrap();
        assert_eq!(ix.data[0], 12);
        assert_eq!(u64::from_le_bytes(ix.data[1..9].try_into().unwrap()), 2_500);
        assert_eq!(ix.data[9], 6);
        let keys: Vec<_> = ix.accounts.iter().map(|a| a.pubkey).collect();
        assert_eq!(keys, vec![source, mint_key, destination, owner]);
    }

    #[test]
    fn a_burn_checked_and_a_close_name_the_owners_account() {
        let (owner, mint_key) = (Pubkey::new_unique(), Pubkey::new_unique());
        let account = ata(&owner, &mint_key, &token_2022_program()).unwrap();
        let burn = burn_checked(&token_2022_program(), &account, &mint_key, &owner, 70, 6).unwrap();
        assert_eq!(burn.data[0], 15);
        assert_eq!(u64::from_le_bytes(burn.data[1..9].try_into().unwrap()), 70);
        assert_eq!(burn.data[9], 6);
        let keys: Vec<_> = burn.accounts.iter().map(|a| a.pubkey).collect();
        assert_eq!(keys, vec![account, mint_key, owner]);
        let close = close_account(&token_program(), &account, &owner, &owner).unwrap();
        assert_eq!(close.data, vec![9]);
        let keys: Vec<_> = close.accounts.iter().map(|a| a.pubkey).collect();
        assert_eq!(keys, vec![account, owner, owner]);
        assert!(burn_checked(&Pubkey::new_unique(), &account, &mint_key, &owner, 1, 6).is_err());
    }

    #[test]
    fn an_idempotent_create_names_the_account_and_its_owner() {
        let (payer, owner, mint_key) = (
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
        );
        let ix = create_ata_idempotent(&payer, &owner, &mint_key, &token_2022_program()).unwrap();
        assert_eq!(ix.program_id, ata_program());
        assert_eq!(ix.data, vec![1]);
        assert_eq!(
            ix.accounts[1].pubkey,
            ata(&owner, &mint_key, &token_2022_program()).unwrap()
        );
        assert_eq!(ix.accounts[2].pubkey, owner);
    }

    fn hooked_mint(hook: &Pubkey) -> Vec<u8> {
        use spl_token_2022_interface::extension::transfer_hook::TransferHook;
        use spl_token_2022_interface::extension::{
            BaseStateWithExtensionsMut, StateWithExtensionsMut,
        };
        let size = ExtensionType::try_calculate_account_len::<Mint>(&[ExtensionType::TransferHook])
            .unwrap();
        let mut data = vec![0u8; size];
        let mut state = StateWithExtensionsMut::<Mint>::unpack_uninitialized(&mut data).unwrap();
        state
            .init_extension::<TransferHook>(true)
            .unwrap()
            .program_id = Some(*hook).try_into().unwrap();
        state.base = Mint {
            decimals: 6,
            is_initialized: true,
            ..Mint::default()
        };
        state.pack_base();
        state.init_account_type().unwrap();
        data
    }

    /// A Token-2022 mint whose transfers can stop (paused, non-transferable, a
    /// frozen default state) or be undone (a permanent delegate) says so when
    /// read, and a classic mint says none of it.
    #[test]
    fn a_mint_reads_what_can_stop_or_undo_its_transfers() {
        use spl_token_2022_interface::extension::{
            BaseStateWithExtensionsMut, StateWithExtensionsMut,
        };
        let delegate = Pubkey::new_unique();
        let kinds = [
            ExtensionType::Pausable,
            ExtensionType::NonTransferable,
            ExtensionType::DefaultAccountState,
            ExtensionType::PermanentDelegate,
        ];
        let size = ExtensionType::try_calculate_account_len::<Mint>(&kinds).unwrap();
        let mut data = vec![0u8; size];
        let mut state = StateWithExtensionsMut::<Mint>::unpack_uninitialized(&mut data).unwrap();
        state.init_extension::<PausableConfig>(true).unwrap().paused = true.into();
        state.init_extension::<NonTransferable>(true).unwrap();
        state
            .init_extension::<DefaultAccountState>(true)
            .unwrap()
            .state = AccountState::Frozen as u8;
        state
            .init_extension::<spl_token_2022_interface::extension::permanent_delegate::PermanentDelegate>(true)
            .unwrap()
            .delegate = Some(delegate).try_into().unwrap();
        let freezer = Pubkey::new_unique();
        state.base = Mint {
            decimals: 6,
            is_initialized: true,
            freeze_authority: COption::Some(freezer),
            ..Mint::default()
        };
        state.pack_base();
        state.init_account_type().unwrap();
        let info = mint(&token_2022_program(), &data, 0).unwrap();
        assert!(info.paused && info.non_transferable && info.default_frozen);
        assert_eq!(info.permanent_delegate, Some(delegate));
        assert_eq!(info.freeze_authority, Some(freezer));
        let plain = mint(&token_program(), &classic_mint(6), 0).unwrap();
        assert!(!plain.paused && !plain.non_transferable && !plain.default_frozen);
        assert_eq!(plain.permanent_delegate, None);
        assert_eq!(plain.freeze_authority, None);
    }

    /// Token-2022's rounding: up, capped at the maximum, nothing on nothing.
    #[test]
    fn a_transfer_fee_rounds_up_to_its_cap() {
        assert_eq!(fee_on(300, u64::MAX, 1_000).unwrap(), 30);
        assert_eq!(fee_on(300, u64::MAX, 1).unwrap(), 1);
        assert_eq!(fee_on(300, 7, 1_000).unwrap(), 7);
        assert_eq!(fee_on(300, u64::MAX, 0).unwrap(), 0);
        assert_eq!(fee_on(0, u64::MAX, 1_000).unwrap(), 0);
    }

    /// A frozen account and the fee a transfer withheld in it read back.
    #[test]
    fn a_token_account_reads_its_frozen_state_and_withheld_fee() {
        use spl_token_2022_interface::extension::{
            BaseStateWithExtensionsMut, StateWithExtensionsMut,
        };
        let size = ExtensionType::try_calculate_account_len::<Account>(&[
            ExtensionType::TransferFeeAmount,
        ])
        .unwrap();
        let mut data = vec![0u8; size];
        let mut state = StateWithExtensionsMut::<Account>::unpack_uninitialized(&mut data).unwrap();
        state
            .init_extension::<TransferFeeAmount>(true)
            .unwrap()
            .withheld_amount = 42u64.into();
        state.base = Account {
            mint: Pubkey::new_unique(),
            owner: Pubkey::new_unique(),
            amount: 958,
            state: AccountState::Frozen,
            ..Account::default()
        };
        state.pack_base();
        state.init_account_type().unwrap();
        let info = token_account(&token_2022_program(), &data).unwrap();
        assert_eq!((info.amount, info.frozen, info.withheld), (958, true, 42));
    }

    #[test]
    fn a_hooked_mint_reads_its_hook_and_a_plain_one_has_none() {
        let hook = Pubkey::new_unique();
        let info = mint(&token_2022_program(), &hooked_mint(&hook), 0).unwrap();
        assert_eq!(info.transfer_hook, Some(hook));
        assert_eq!(
            mint(&token_program(), &classic_mint(6), 0)
                .unwrap()
                .transfer_hook,
            None
        );
    }

    /// The fee transfer of a hooked mint carries what its hook needs for that
    /// very transfer: an extra account derived from the transfer's own source
    /// (so resolving against placeholder keys would name another), then the
    /// hook program and its list.
    #[test]
    fn a_hooked_transfer_carries_its_hooks_accounts_for_its_own_source() {
        use spl_tlv_account_resolution::account::ExtraAccountMeta;
        use spl_tlv_account_resolution::seeds::Seed;
        use spl_tlv_account_resolution::state::ExtraAccountMetaList;
        use spl_transfer_hook_interface::instruction::ExecuteInstruction;

        let (owner, keeper, mint_key, hook) = (
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
        );
        let program = token_2022_program();
        let source = ata(&owner, &mint_key, &program).unwrap();
        let destination = ata(&keeper, &mint_key, &program).unwrap();
        let validation = extra_account_metas_address(&mint_key, &hook);
        let mut list = vec![0u8; ExtraAccountMetaList::size_of(1).unwrap()];
        ExtraAccountMetaList::init::<ExecuteInstruction>(
            &mut list,
            &[
                ExtraAccountMeta::new_with_seeds(&[Seed::AccountKey { index: 0 }], false, true)
                    .unwrap(),
            ],
        )
        .unwrap();
        let accounts = HashMap::from([(validation, list)]);
        let ix = transfer_checked_hooked(
            &program,
            &source,
            &mint_key,
            &destination,
            &owner,
            500,
            6,
            Some(&hook),
            &accounts,
        )
        .unwrap();
        let per_source = Pubkey::find_program_address(&[source.as_ref()], &hook).0;
        let keys: Vec<(Pubkey, bool)> = ix
            .accounts
            .iter()
            .map(|a| (a.pubkey, a.is_writable))
            .collect();
        assert_eq!(
            keys,
            vec![
                (source, true),
                (mint_key, false),
                (destination, true),
                (owner, false),
                (per_source, true),
                (hook, false),
                (validation, false),
            ]
        );
        let unread = transfer_checked_hooked(
            &program,
            &source,
            &mint_key,
            &destination,
            &owner,
            500,
            6,
            Some(&hook),
            &HashMap::new(),
        )
        .unwrap_err();
        assert!(unread.0.contains("transfer hook"), "{unread}");
    }
}
