//! The few System, SPL Token and Associated Token Account instructions
//! Meteora's SDKs put around a venue instruction: create an account for a
//! mint, wrap SOL into it, and close it again.

use condor_tx_core::{AccountMeta, Instruction, Pubkey};

pub const SYSTEM_PROGRAM: Pubkey = Pubkey::from_str_const("11111111111111111111111111111111");
pub const TOKEN_PROGRAM: Pubkey =
    Pubkey::from_str_const("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA");
pub const TOKEN_2022_PROGRAM: Pubkey =
    Pubkey::from_str_const("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb");
pub const ASSOCIATED_TOKEN_PROGRAM: Pubkey =
    Pubkey::from_str_const("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL");
pub const NATIVE_MINT: Pubkey =
    Pubkey::from_str_const("So11111111111111111111111111111111111111112");
pub const SYSVAR_INSTRUCTIONS: Pubkey =
    Pubkey::from_str_const("Sysvar1nstructions1111111111111111111111111");
pub const METAPLEX_PROGRAM: Pubkey =
    Pubkey::from_str_const("metaqbxxUerdq28cj1RbAWkYQm3ybzjb6a8bt518x1s");

/// `owner`'s associated token account for `mint` under `token_program`.
pub fn associated_token_address(owner: &Pubkey, mint: &Pubkey, token_program: &Pubkey) -> Pubkey {
    Pubkey::find_program_address(
        &[owner.as_ref(), token_program.as_ref(), mint.as_ref()],
        &ASSOCIATED_TOKEN_PROGRAM,
    )
    .0
}

/// `CreateIdempotent`: `owner`'s account for `mint`, paid by `payer`, a no-op
/// when it exists.
pub fn create_ata_idempotent(
    payer: &Pubkey,
    owner: &Pubkey,
    mint: &Pubkey,
    token_program: &Pubkey,
) -> Instruction {
    Instruction {
        program_id: ASSOCIATED_TOKEN_PROGRAM,
        accounts: vec![
            AccountMeta::new(*payer, true),
            AccountMeta::new(associated_token_address(owner, mint, token_program), false),
            AccountMeta::new_readonly(*owner, false),
            AccountMeta::new_readonly(*mint, false),
            AccountMeta::new_readonly(SYSTEM_PROGRAM, false),
            AccountMeta::new_readonly(*token_program, false),
        ],
        data: vec![1],
    }
}

/// System `Transfer` of `lamports`.
pub fn system_transfer(from: &Pubkey, to: &Pubkey, lamports: u64) -> Instruction {
    let mut data = 2u32.to_le_bytes().to_vec();
    data.extend_from_slice(&lamports.to_le_bytes());
    Instruction {
        program_id: SYSTEM_PROGRAM,
        accounts: vec![AccountMeta::new(*from, true), AccountMeta::new(*to, false)],
        data,
    }
}

/// SPL Token `SyncNative` on a wrapped-SOL account.
pub fn sync_native(account: &Pubkey) -> Instruction {
    Instruction {
        program_id: TOKEN_PROGRAM,
        accounts: vec![AccountMeta::new(*account, false)],
        data: vec![17],
    }
}

/// SPL Token `CloseAccount`: `account`'s lamports to `destination`, signed by `owner`.
pub fn close_account(account: &Pubkey, destination: &Pubkey, owner: &Pubkey) -> Instruction {
    Instruction {
        program_id: TOKEN_PROGRAM,
        accounts: vec![
            AccountMeta::new(*account, false),
            AccountMeta::new(*destination, false),
            AccountMeta::new_readonly(*owner, true),
        ],
        data: vec![9],
    }
}

/// The SDKs' `wrapSOLInstruction`: move `lamports` into the wrapped-SOL
/// account `to` and sync it.
pub fn wrap_sol(from: &Pubkey, to: &Pubkey, lamports: u64) -> [Instruction; 2] {
    [system_transfer(from, to, lamports), sync_native(to)]
}

/// The SDKs' `unwrapSOLInstruction`: close `owner`'s wrapped-SOL account into `receiver`.
pub fn unwrap_sol(owner: &Pubkey, receiver: &Pubkey) -> Instruction {
    close_account(
        &associated_token_address(owner, &NATIVE_MINT, &TOKEN_PROGRAM),
        receiver,
        owner,
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_ata_is_where_the_ata_program_puts_it() {
        let owner = Pubkey::from_str_const("82SggYRE2Vo4jN4a2pk3aQ4SET4ctafZJGbowmCqyHx5");
        let usdc = Pubkey::from_str_const("EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v");
        let ata = associated_token_address(&owner, &usdc, &TOKEN_PROGRAM);
        let ix = create_ata_idempotent(&owner, &owner, &usdc, &TOKEN_PROGRAM);
        assert_eq!(ix.accounts[1].pubkey, ata);
        assert_eq!(ix.data, vec![1]);
    }

    #[test]
    fn a_transfer_encodes_its_lamports() {
        let a = Pubkey::new_unique();
        let ix = system_transfer(&a, &a, 5);
        assert_eq!(ix.data, vec![2, 0, 0, 0, 5, 0, 0, 0, 0, 0, 0, 0]);
    }
}
