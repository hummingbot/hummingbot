// Vendored from pump-rust-client 0.2.0 (crates.io), src/token.rs, MIT (see
// LICENSE-pump). Condor: rewritten without anchor-spl — the ATA create,
// `sync_native`, `close_account` and the System transfer are written out.

//! SPL Token / Token-2022 instruction helpers used by the SDK.
//!
//! [`wrap_sol_instructions`] and [`unwrap_sol_instruction`] cover the
//! wSOL roundtrip every wSOL-quoted buy needs.

use anchor_lang::solana_program::instruction::{AccountMeta, Instruction};
use anchor_lang::solana_program::pubkey::Pubkey;

use crate::client::{constants, pda};

const SYSTEM_PROGRAM_ID: Pubkey = Pubkey::from_str_const("11111111111111111111111111111111");

/// The associated token program's `CreateIdempotent` (instruction 1): `owner`'s
/// account for `mint` under `token_program`, `payer` paying.
pub fn create_associated_token_account_idempotent(
    payer: &Pubkey,
    owner: &Pubkey,
    mint: &Pubkey,
    token_program: &Pubkey,
) -> Instruction {
    Instruction {
        program_id: constants::SPL_ATA_PROGRAM_ID,
        accounts: vec![
            AccountMeta::new(*payer, true),
            AccountMeta::new(pda::associated_token(owner, token_program, mint).0, false),
            AccountMeta::new_readonly(*owner, false),
            AccountMeta::new_readonly(*mint, false),
            AccountMeta::new_readonly(SYSTEM_PROGRAM_ID, false),
            AccountMeta::new_readonly(*token_program, false),
        ],
        data: vec![1],
    }
}

/// The System program's `Transfer` (instruction 2) of `lamports`.
fn system_transfer(from: &Pubkey, to: &Pubkey, lamports: u64) -> Instruction {
    let mut data = 2u32.to_le_bytes().to_vec();
    data.extend_from_slice(&lamports.to_le_bytes());
    Instruction {
        program_id: SYSTEM_PROGRAM_ID,
        accounts: vec![AccountMeta::new(*from, true), AccountMeta::new(*to, false)],
        data,
    }
}

fn user_wsol_ata(user: &Pubkey) -> Pubkey {
    pda::associated_token(
        user,
        &constants::SPL_TOKEN_PROGRAM_ID,
        &constants::NATIVE_MINT,
    )
    .0
}

/// `system_transfer(user → user_wsol_ata, lamports)` followed by
/// `sync_native(user_wsol_ata)` (SPL Token instruction 17). Used before any
/// wSOL-quoted buy.
pub fn wrap_sol_instructions(user: &Pubkey, lamports: u64) -> [Instruction; 2] {
    let ata = user_wsol_ata(user);
    [
        system_transfer(user, &ata, lamports),
        Instruction {
            program_id: constants::SPL_TOKEN_PROGRAM_ID,
            accounts: vec![AccountMeta::new(ata, false)],
            data: vec![17],
        },
    ]
}

/// `close_account(user_wsol_ata)` (SPL Token instruction 9) with destination
/// and owner both `user`. Unwraps the wSOL balance back to lamports on the
/// user's main account.
pub fn unwrap_sol_instruction(user: &Pubkey) -> Instruction {
    Instruction {
        program_id: constants::SPL_TOKEN_PROGRAM_ID,
        accounts: vec![
            AccountMeta::new(user_wsol_ata(user), false),
            AccountMeta::new(*user, false),
            AccountMeta::new_readonly(*user, true),
        ],
        data: vec![9],
    }
}
