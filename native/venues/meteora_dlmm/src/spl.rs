//! The System, SPL Token and Associated Token Account instructions the DLMM
//! builds wrap around its own, encoded as `@solana/spl-token` encodes them;
//! `wrap_sol` and `unwrap_sol` follow @meteora-ag/dlmm 1.7.5 (ISC, see
//! LICENSE-THIRD-PARTY) `helpers/index.ts`.

use anchor_lang::prelude::{pubkey, AccountMeta, Pubkey};
use anchor_lang::solana_program::instruction::Instruction;

pub const SYSTEM_PROGRAM_ID: Pubkey = pubkey!("11111111111111111111111111111111");
pub const ASSOCIATED_TOKEN_PROGRAM_ID: Pubkey =
    pubkey!("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL");
pub const NATIVE_MINT: Pubkey = pubkey!("So11111111111111111111111111111111111111112");
pub const MEMO_PROGRAM_ID: Pubkey = pubkey!("MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr");

pub const TOKEN_PROGRAM_ID: Pubkey = pubkey!("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA");
pub const TOKEN_2022_PROGRAM_ID: Pubkey = pubkey!("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb");

/// `owner`'s associated token account for `mint` under `token_program`.
pub fn ata(owner: &Pubkey, mint: &Pubkey, token_program: &Pubkey) -> Pubkey {
    Pubkey::find_program_address(
        &[owner.as_ref(), token_program.as_ref(), mint.as_ref()],
        &ASSOCIATED_TOKEN_PROGRAM_ID,
    )
    .0
}

/// CreateIdempotent: `payer` creates `owner`'s ATA for `mint` unless it exists.
pub fn create_ata_idempotent(
    payer: &Pubkey,
    owner: &Pubkey,
    mint: &Pubkey,
    token_program: &Pubkey,
) -> Instruction {
    Instruction {
        program_id: ASSOCIATED_TOKEN_PROGRAM_ID,
        accounts: vec![
            AccountMeta::new(*payer, true),
            AccountMeta::new(ata(owner, mint, token_program), false),
            AccountMeta::new_readonly(*owner, false),
            AccountMeta::new_readonly(*mint, false),
            AccountMeta::new_readonly(SYSTEM_PROGRAM_ID, false),
            AccountMeta::new_readonly(*token_program, false),
        ],
        data: vec![1],
    }
}

/// System Transfer of `lamports` from `from` to `to`.
pub fn system_transfer(from: &Pubkey, to: &Pubkey, lamports: u64) -> Instruction {
    let mut data = vec![2, 0, 0, 0];
    data.extend_from_slice(&lamports.to_le_bytes());
    Instruction {
        program_id: SYSTEM_PROGRAM_ID,
        accounts: vec![AccountMeta::new(*from, true), AccountMeta::new(*to, false)],
        data,
    }
}

/// SPL Token SyncNative on a wrapped-SOL account.
pub fn sync_native(account: &Pubkey) -> Instruction {
    Instruction {
        program_id: TOKEN_PROGRAM_ID,
        accounts: vec![AccountMeta::new(*account, false)],
        data: vec![17],
    }
}

/// SPL Token CloseAccount of `account`, rent to `destination`, signed by `owner`.
pub fn close_account(account: &Pubkey, destination: &Pubkey, owner: &Pubkey) -> Instruction {
    Instruction {
        program_id: TOKEN_PROGRAM_ID,
        accounts: vec![
            AccountMeta::new(*account, false),
            AccountMeta::new(*destination, false),
            AccountMeta::new_readonly(*owner, true),
        ],
        data: vec![9],
    }
}

/// `wrapSOLInstruction`: move `lamports` into `owner`'s wrapped-SOL account
/// and sync it.
pub fn wrap_sol(owner: &Pubkey, wsol_account: &Pubkey, lamports: u64) -> Vec<Instruction> {
    vec![
        system_transfer(owner, wsol_account, lamports),
        sync_native(wsol_account),
    ]
}

/// `unwrapSOLInstruction`: close `owner`'s wrapped-SOL ATA back to them.
pub fn unwrap_sol(owner: &Pubkey) -> Instruction {
    let account = ata(owner, &NATIVE_MINT, &TOKEN_PROGRAM_ID);
    close_account(&account, owner, owner)
}
