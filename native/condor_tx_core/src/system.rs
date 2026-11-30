//! The System program: SOL transfers.

use crate::{Instruction, Pubkey};

pub fn program_id() -> Pubkey {
    solana_system_interface::program::id()
}

/// Move `lamports` from `from` (a signer) to `to`.
pub fn transfer(from: &Pubkey, to: &Pubkey, lamports: u64) -> Instruction {
    solana_system_interface::instruction::transfer(from, to, lamports)
}

/// A 0-lamport transfer from `payer` to itself carrying `references` as
/// read-only, unsigned accounts: how a build lists the platform's reference
/// accounts on any venue (the System program ignores the extra accounts).
pub fn tag_transfer(payer: &Pubkey, references: &[Pubkey]) -> Instruction {
    let mut ix = transfer(payer, payer, 0);
    ix.accounts.extend(
        references
            .iter()
            .map(|r| crate::AccountMeta::new_readonly(*r, false)),
    );
    ix
}
