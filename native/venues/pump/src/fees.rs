//! Creator fees: what a creator collects, a coin's fee sharing (its locked
//! shareholders), the permissionless distribution that pays them, and the
//! migration of a completed curve.
//!
//! A coin whose fees are shared names its sharing config as its creator, so
//! its fees accrue in the sharing config's creator vault and only
//! `distribute_creator_fees_v2` pays them out; after graduation,
//! `transfer_creator_fees_to_pump_v2` first sweeps PumpSwap's creator fees
//! into that vault. A coin whose fees are not shared pays its creator through
//! `collect_creator_fee_v2` (the curve vault, across all the creator's coins)
//! and PumpSwap's `collect_coin_creator_fee`.

use crate::client::constants::{NATIVE_MINT, SPL_ATA_PROGRAM_ID};
use crate::client::pda;
use crate::client::PumpSdk;
use anchor_lang::{InstructionData, ToAccountMetas};
use condor_tx_core::{AccountMeta, Error, Instruction, Pubkey, Result};

use crate::pump_fees::client::{accounts, args};
use crate::pump_fees::types::Shareholder;
use crate::state::SharingConfig;

/// Pump's cap on a coin's shareholders.
pub const MAX_SHAREHOLDERS: usize = 10;

/// `shareholders` checked against Pump's rules: 1 to 10 distinct addresses,
/// each a positive share, summing to 10,000 bps.
pub fn check_shareholders(shareholders: &[(Pubkey, u16)]) -> Result<()> {
    if shareholders.is_empty() || shareholders.len() > MAX_SHAREHOLDERS {
        return Err(Error::new(format!(
            "a coin's fees are shared among 1 to {MAX_SHAREHOLDERS} addresses, not {}",
            shareholders.len()
        )));
    }
    let mut total: u32 = 0;
    for (i, (address, bps)) in shareholders.iter().enumerate() {
        if *bps == 0 {
            return Err(Error::new(format!(
                "shareholder {address} has a share of 0"
            )));
        }
        if shareholders.iter().take(i).any(|(a, _)| a == address) {
            return Err(Error::new(format!("shareholder {address} is named twice")));
        }
        total += u32::from(*bps);
    }
    if total != 10_000 {
        return Err(Error::new(format!(
            "the shares sum to {total} bps, not 10000"
        )));
    }
    Ok(())
}

/// A coin's fee sharing set up and locked, for its creator to sign:
/// `sweep_creator_fee` first, then `create_fee_sharing_config` (the creator
/// becomes the sole shareholder and the sharing config the coin's creator;
/// `pool`, the graduated pool, if any), then `update_fee_shares_v2` to
/// `shareholders`, which revokes the creator's right to change them.
///
/// The sweep (permissionless, the creator paying; a no-op on an empty
/// bucket) pays the creator fees that v3 trades leave on the curve into the
/// creator's own vault. Pump refuses a sharing config while that bucket
/// holds fees (`CreatorFeesNotSwept`, 6095), and on mainnet bots buy a new
/// coin with v3 trades in the slots after its create (INV-273).
pub fn share(
    creator: Pubkey,
    mint: Pubkey,
    pool: Option<Pubkey>,
    shareholders: &[(Pubkey, u16)],
    quote_mint: Pubkey,
    quote_program: Pubkey,
) -> Result<Vec<Instruction>> {
    check_shareholders(shareholders)?;
    let program = crate::PUMP_FEES_PROGRAM;
    let event_authority = event_authority(&program);
    let pump_event_authority = event_authority_of(&crate::PUMP_PROGRAM);
    let amm_event_authority = event_authority_of(&crate::PUMP_AMM_PROGRAM);
    let global = pda::pump::global().0;
    let sharing_config = pda::pump::sharing_config(&mint).0;
    let bonding_curve = pda::pump::bonding_curve(&mint).0;

    let create = accounts::CreateFeeSharingConfig {
        event_authority,
        program,
        payer: creator,
        global,
        mint,
        sharing_config,
        system_program: anchor_lang::system_program::ID,
        bonding_curve,
        pump_program: crate::PUMP_PROGRAM,
        pump_event_authority,
        pool,
        pump_amm_program: Some(crate::PUMP_AMM_PROGRAM),
        pump_amm_event_authority: Some(amm_event_authority),
    };

    let pump_creator_vault = pda::pump::creator_vault(&sharing_config).0;
    let coin_creator_vault_authority =
        pda::pump_amm::coin_creator_vault_authority(&sharing_config).0;
    let update = accounts::UpdateFeeSharesV2 {
        event_authority,
        program,
        authority: creator,
        global,
        mint,
        sharing_config,
        bonding_curve,
        pump_creator_vault,
        pump_creator_vault_ata: pda::associated_token(
            &pump_creator_vault,
            &quote_program,
            &quote_mint,
        )
        .0,
        system_program: anchor_lang::system_program::ID,
        pump_program: crate::PUMP_PROGRAM,
        pump_event_authority,
        pump_amm_program: crate::PUMP_AMM_PROGRAM,
        amm_event_authority,
        quote_mint,
        token_program: quote_program,
        associated_token_program: SPL_ATA_PROGRAM_ID,
        coin_creator_vault_authority,
        coin_creator_vault_ata: pda::associated_token(
            &coin_creator_vault_authority,
            &quote_program,
            &quote_mint,
        )
        .0,
    };
    // The shareholders being replaced: the creator alone, just after the create.
    let mut update_metas = update.to_account_metas(None);
    update_metas.push(AccountMeta::new(creator, false));
    if quote_mint != NATIVE_MINT {
        update_metas.push(AccountMeta::new(
            pda::associated_token(&creator, &quote_program, &quote_mint).0,
            false,
        ));
    }
    let shares = shareholders
        .iter()
        .map(|(address, share_bps)| Shareholder {
            address: *address,
            share_bps: *share_bps,
        })
        .collect();

    Ok(vec![
        sweep(creator, mint, creator, quote_mint, quote_program),
        Instruction {
            program_id: program,
            accounts: create.to_account_metas(None),
            data: args::CreateFeeSharingConfig {}.data(),
        },
        Instruction {
            program_id: program,
            accounts: update_metas,
            data: args::UpdateFeeSharesV2 {
                shareholders: shares,
            }
            .data(),
        },
    ])
}

fn event_authority_of(program: &Pubkey) -> Pubkey {
    Pubkey::find_program_address(&[b"__event_authority"], program).0
}

fn event_authority(program: &Pubkey) -> Pubkey {
    event_authority_of(program)
}

/// A coin's sharing: its shareholders `(address, bps)` and whether they are
/// locked (the admin revoked).
pub fn sharing(config: &SharingConfig) -> (Vec<(Pubkey, u16)>, bool) {
    (
        config
            .shareholders
            .iter()
            .map(|s| (s.address, s.share_bps))
            .collect(),
        config.admin_revoked,
    )
}

/// `sweep_creator_fee`: the creator fees that v3 trades leave on `mint`'s
/// curve (its `creator_fee` bucket) paid into the creator vault of `creator`,
/// `payer` paying. Permissionless; nothing moves when the bucket is empty.
/// `creator` must be the creator the curve names, or Pump refuses it.
pub fn sweep(
    payer: Pubkey,
    mint: Pubkey,
    creator: Pubkey,
    quote_mint: Pubkey,
    quote_program: Pubkey,
) -> Instruction {
    PumpSdk::new().sweep_creator_fee_instruction(payer, mint, creator, quote_mint, quote_program)
}

/// What pays a shared coin's accrued creator fees to its shareholders,
/// `payer` paying the transaction: with `sweep` (v3 trades' creator fees sit
/// on the curve: Pump refuses a distribution then, `CreatorFeesNotSwept`,
/// 6095; INV-275), first `sweep_creator_fee` into the sharing config's
/// creator vault; after graduation PumpSwap's creator fees moved into the
/// vault; then `distribute_creator_fees_v2`.
///
/// The sweep is only there when the curve holds such fees as the claim is
/// built: a sweep also makes its payer top up a curve that holds less than
/// its rent and reserves, which the keeper does not pay. A v3 trade landing
/// between the build and the send fails that one transaction (6095); the
/// next build sweeps. The keeper signs the sweep only first in this
/// transaction, for a coin it holds a share of
/// (`condor.signing._check_pump_sweep`).
pub fn distribute(
    payer: Pubkey,
    mint: Pubkey,
    config: &SharingConfig,
    quote_mint: Pubkey,
    quote_program: Pubkey,
    graduated: bool,
    sweep_first: bool,
) -> Result<Vec<Instruction>> {
    if config.mint != mint {
        return Err(Error::new(format!(
            "the sharing config is {}'s, not {mint}'s",
            config.mint
        )));
    }
    let creator = pda::pump::sharing_config(&mint).0;
    let shareholders: Vec<Pubkey> = config.shareholders.iter().map(|s| s.address).collect();
    let sdk = PumpSdk::new();
    let mut ixs = Vec::new();
    if sweep_first {
        ixs.push(sweep(payer, mint, creator, quote_mint, quote_program));
    }
    if graduated {
        ixs.push(sdk.transfer_creator_fees_to_pump_v2_instruction(
            payer,
            creator,
            quote_mint,
            quote_program,
        ));
    }
    ixs.push(sdk.distribute_creator_fees_v2_instruction(
        payer,
        mint,
        creator,
        quote_mint,
        quote_program,
        true,
        &shareholders,
    ));
    Ok(ixs)
}

/// A creator's collection of what it earned: the curve side
/// (`collect_creator_fee_v2`, across all its coins) and, with `amm`, the
/// PumpSwap side (`collect_coin_creator_fee`), into its own accounts.
pub fn collect(
    creator: Pubkey,
    payer: Pubkey,
    quote_mint: Pubkey,
    quote_program: Pubkey,
    curve: bool,
    amm: bool,
) -> Result<Vec<Instruction>> {
    if !curve && !amm {
        return Err(Error::new("nothing to collect"));
    }
    let sdk = PumpSdk::new();
    let mut ixs = Vec::new();
    if curve {
        ixs.extend(sdk.collect_creator_fee_v2_instructions(
            payer,
            creator,
            quote_mint,
            quote_program,
            quote_mint != NATIVE_MINT,
        ));
    }
    if amm {
        ixs.extend(sdk.collect_coin_creator_fee_instructions(
            payer,
            creator,
            quote_mint,
            quote_program,
            true,
        ));
        if quote_mint == NATIVE_MINT {
            ixs.push(crate::client::token::unwrap_sol_instruction(&creator));
        }
    }
    Ok(ixs)
}

/// `migrate_v2`: a completed curve moved into its canonical PumpSwap pool,
/// `user` paying. Permissionless once the curve is complete.
pub fn migrate(
    mint: Pubkey,
    quote_mint: Pubkey,
    user: Pubkey,
    withdraw_authority: Pubkey,
    base_program: Pubkey,
    quote_program: Pubkey,
) -> Vec<Instruction> {
    vec![PumpSdk::new().migrate_v2_instruction(
        mint,
        quote_mint,
        user,
        withdraw_authority,
        base_program,
        quote_program,
    )]
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key(n: u8) -> Pubkey {
        Pubkey::new_from_array([n; 32])
    }

    #[test]
    fn shares_must_sum_to_ten_thousand() {
        assert!(check_shareholders(&[(key(1), 10_000)]).is_ok());
        assert!(check_shareholders(&[(key(1), 5_000), (key(2), 5_000)]).is_ok());
        let err = check_shareholders(&[(key(1), 9_999)]).unwrap_err();
        assert!(err.0.contains("9999"), "{err}");
        assert!(check_shareholders(&[]).is_err());
        assert!(check_shareholders(&[(key(1), 5_000), (key(1), 5_000)]).is_err());
        assert!(check_shareholders(&[(key(1), 10_000), (key(2), 0)]).is_err());
    }

    #[test]
    fn a_visitor_launch_shares_all_with_the_keeper() {
        let creator = key(7);
        let keeper = key(9);
        let mint = key(3);
        let ixs = share(
            creator,
            mint,
            None,
            &[(keeper, 10_000)],
            NATIVE_MINT,
            crate::client::constants::SPL_TOKEN_PROGRAM_ID,
        )
        .unwrap();
        assert_eq!(ixs.len(), 3);
        // sweep_creator_fee first: the creator pays, and v3 trades' fees on the
        // curve go to the creator's own vault (INV-273).
        assert_eq!(ixs[0].program_id, crate::PUMP_PROGRAM);
        assert_eq!(ixs[0].data, vec![32, 246, 191, 52, 8, 201, 73, 186]);
        assert_eq!(ixs[0].accounts.len(), 13);
        assert_eq!(ixs[0].accounts[0].pubkey, creator);
        assert!(ixs[0].accounts[0].is_signer);
        assert_eq!(ixs[0].accounts[2].pubkey, mint);
        assert_eq!(ixs[0].accounts[7].pubkey, pda::pump::bonding_curve(&mint).0);
        assert_eq!(
            ixs[0].accounts[9].pubkey,
            pda::pump::creator_vault(&creator).0
        );
        // create_fee_sharing_config: no pool before graduation (the program id stands in).
        assert_eq!(ixs[1].data, vec![195, 78, 86, 76, 111, 52, 251, 213]);
        assert_eq!(ixs[1].accounts.len(), 13);
        assert_eq!(ixs[1].accounts[10].pubkey, crate::PUMP_FEES_PROGRAM);
        // update_fee_shares_v2: [keeper at 10,000], the creator as the shareholder replaced.
        let mut data = vec![111, 251, 49, 6, 78, 78, 106, 18, 1, 0, 0, 0];
        data.extend_from_slice(keeper.as_ref());
        data.extend_from_slice(&10_000u16.to_le_bytes());
        assert_eq!(ixs[2].data, data);
        assert_eq!(ixs[2].accounts.len(), 20);
        assert_eq!(ixs[2].accounts[19].pubkey, creator);
    }

    fn ixs_sweep_data() -> [u8; 8] {
        [32, 246, 191, 52, 8, 201, 73, 186]
    }

    #[test]
    fn a_distribution_sweeps_into_the_sharing_configs_vault_first() {
        use crate::client::pump::types::{ConfigStatus, Shareholder as Holder};
        let payer = key(9);
        let mint = key(3);
        let config = SharingConfig {
            bump: 0,
            version: 1,
            status: ConfigStatus::Active,
            mint,
            admin: Pubkey::default(),
            admin_revoked: true,
            shareholders: vec![Holder {
                address: payer,
                share_bps: 10_000,
            }],
        };
        let program = crate::client::constants::SPL_TOKEN_PROGRAM_ID;
        let creator = pda::pump::sharing_config(&mint).0;
        for graduated in [false, true] {
            let unswept =
                distribute(payer, mint, &config, NATIVE_MINT, program, graduated, false).unwrap();
            assert_eq!(unswept.len(), if graduated { 2 } else { 1 });
            assert!(unswept.iter().all(|ix| ix.data[..8] != ixs_sweep_data()));
            let ixs =
                distribute(payer, mint, &config, NATIVE_MINT, program, graduated, true).unwrap();
            assert_eq!(ixs.len(), if graduated { 3 } else { 2 });
            assert_eq!(ixs[1..], unswept[..]);
            // sweep_creator_fee first, the payer paying, into the sharing
            // config's creator vault: the vault the distribution pays out of.
            assert_eq!(ixs[0], sweep(payer, mint, creator, NATIVE_MINT, program));
            assert_eq!(ixs[0].data, vec![32, 246, 191, 52, 8, 201, 73, 186]);
            assert_eq!(ixs[0].accounts[0].pubkey, payer);
            assert_eq!(ixs[0].accounts[2].pubkey, mint);
            let vault = pda::pump::creator_vault(&creator).0;
            assert_eq!(ixs[0].accounts[9].pubkey, vault);
            let last = ixs.last().unwrap();
            assert_eq!(last.program_id, crate::PUMP_PROGRAM);
            assert_eq!(last.accounts[1].pubkey, mint);
            assert_eq!(last.accounts[4].pubkey, vault);
        }
    }
}
