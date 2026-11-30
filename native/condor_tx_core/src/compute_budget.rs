//! Compute Budget: the limit and price every build carries.

use crate::Instruction;
use solana_compute_budget_interface::ComputeBudgetInstruction;

pub fn program_id() -> crate::Pubkey {
    solana_compute_budget_interface::id()
}

/// Set the transaction's compute-unit limit.
pub fn limit(units: u32) -> Instruction {
    ComputeBudgetInstruction::set_compute_unit_limit(units)
}

/// Set the price of a compute unit, in micro-lamports.
pub fn price(micro_lamports: u64) -> Instruction {
    ComputeBudgetInstruction::set_compute_unit_price(micro_lamports)
}
