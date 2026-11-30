//! The owner's token accounts around an Orca instruction, as Orca's SDK
//! prepares them with the `ata` native-mint strategy (Gateway's setting):
//! each missing associated token account created first; SOL wrapped into the
//! owner's WSOL account when a deposit needs more than it holds; and a WSOL
//! account the build created closed again at the end.

use condor_tx_core::{Error, Instruction, Pubkey};
use spl_associated_token_account_interface::address::get_associated_token_address_with_program_id;
use spl_associated_token_account_interface::instruction::create_associated_token_account_idempotent;

use crate::accounts::{native_mint, token_balance, Account, Mint, Step};

/// `owner`'s associated token account for `mint`.
pub fn ata(owner: &Pubkey, mint: &Mint) -> Pubkey {
    get_associated_token_address_with_program_id(owner, &mint.address, &mint.program)
}

/// One mint the instruction moves, and what the owner must hold of it
/// (`None`: nothing is checked or wrapped, as for an account that only
/// receives).
#[derive(Debug, Clone, Copy)]
pub struct Want {
    pub mint: Mint,
    pub balance: Option<u64>,
}

#[derive(Debug, Default)]
pub struct TokenAccounts {
    pub create: Vec<Instruction>,
    pub cleanup: Vec<Instruction>,
}

/// The instructions around the operation for `owner`'s accounts of `wants`
/// (distinct mints, in order), given each one's associated token account as
/// read (`atas[i]` for `wants[i]`).
pub fn prepare(owner: &Pubkey, wants: &[Want], atas: &[Option<&Account>]) -> Step<TokenAccounts> {
    if wants.len() != atas.len() {
        return Err(Error::new("each wanted mint needs its token account read").into());
    }
    let mut out = TokenAccounts::default();
    for (want, account) in wants.iter().zip(atas) {
        if account.is_none() {
            out.create.push(create_associated_token_account_idempotent(
                owner,
                owner,
                &want.mint.address,
                &want.mint.program,
            ));
        }
    }
    for (want, account) in wants.iter().zip(atas) {
        if want.mint.address != native_mint() {
            continue;
        }
        let address = ata(owner, &want.mint);
        let held = token_balance(&address, *account)?;
        if let Some(required) = want.balance {
            if held < required {
                out.create
                    .push(solana_system_interface::instruction::transfer(
                        owner,
                        &address,
                        required - held,
                    ));
                out.create.push(
                    spl_token_2022_interface::instruction::sync_native(
                        &want.mint.program,
                        &address,
                    )
                    .map_err(|e| Error::new(format!("sync_native: {e}")))?,
                );
            }
        }
        if account.is_none() {
            out.cleanup.push(
                spl_token_2022_interface::instruction::close_account(
                    &want.mint.program,
                    &address,
                    owner,
                    owner,
                    &[],
                )
                .map_err(|e| Error::new(format!("close_account: {e}")))?,
            );
        }
    }
    Ok(out)
}

/// `wants` without a repeated mint, the first one kept.
pub fn distinct(wants: Vec<Want>) -> Vec<Want> {
    let mut out: Vec<Want> = Vec::new();
    for want in wants {
        if !out.iter().any(|w| w.mint.address == want.mint.address) {
            out.push(want);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::accounts::{token_program, Account};

    fn sol() -> Mint {
        Mint {
            address: native_mint(),
            program: token_program(),
            decimals: 9,
            transfer_fee: None,
        }
    }

    fn usdc() -> Mint {
        Mint {
            address: Pubkey::new_unique(),
            program: token_program(),
            decimals: 6,
            transfer_fee: None,
        }
    }

    fn wsol_account(owner: &Pubkey, amount: u64) -> Account {
        use solana_program::program_pack::Pack;
        use spl_token_2022_interface::state::{Account as State, AccountState};
        let mut data = vec![0u8; State::LEN];
        State {
            mint: native_mint(),
            owner: *owner,
            amount,
            state: AccountState::Initialized,
            ..State::default()
        }
        .pack_into_slice(&mut data);
        Account {
            owner: token_program(),
            data,
        }
    }

    #[test]
    fn a_missing_wsol_account_is_created_funded_and_closed() {
        let owner = Pubkey::new_unique();
        let wants = [
            Want {
                mint: sol(),
                balance: Some(500),
            },
            Want {
                mint: usdc(),
                balance: Some(7),
            },
        ];
        let usdc_account = wsol_account(&owner, 0);
        let out = prepare(&owner, &wants, &[None, Some(&usdc_account)]).unwrap();
        // create WSOL ATA, transfer, sync_native
        assert_eq!(out.create.len(), 3);
        assert_eq!(out.create[1].data[..4], [2, 0, 0, 0]);
        assert_eq!(out.create[2].data, vec![17]);
        assert_eq!(out.cleanup.len(), 1);
        assert_eq!(out.cleanup[0].data, vec![9]);
    }

    #[test]
    fn a_wsol_account_holding_enough_is_left_alone() {
        let owner = Pubkey::new_unique();
        let held = wsol_account(&owner, 900);
        let wants = [Want {
            mint: sol(),
            balance: Some(500),
        }];
        let out = prepare(&owner, &wants, &[Some(&held)]).unwrap();
        assert!(out.create.is_empty() && out.cleanup.is_empty());
    }

    #[test]
    fn a_receive_only_wsol_account_is_created_and_closed_unfunded() {
        let owner = Pubkey::new_unique();
        let wants = [Want {
            mint: sol(),
            balance: None,
        }];
        let out = prepare(&owner, &wants, &[None]).unwrap();
        assert_eq!(out.create.len(), 1);
        assert_eq!(out.cleanup.len(), 1);
    }
}
