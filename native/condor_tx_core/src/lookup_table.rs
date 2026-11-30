//! Address lookup tables: create, extend, freeze.

use crate::{Error, Instruction, Pubkey, Result};
use solana_address_lookup_table_interface::instruction as alt;

/// The most addresses one extend may add and still fit a transaction.
pub const EXTEND_MAX: usize = 30;

pub fn program_id() -> Pubkey {
    solana_address_lookup_table_interface::program::id()
}

/// A new table with `authority`, paid by `payer`, derived from `recent_slot`
/// (a slot the cluster still has in its slot hashes): the instruction and the
/// table's address.
pub fn create(authority: &Pubkey, payer: &Pubkey, recent_slot: u64) -> (Instruction, Pubkey) {
    alt::create_lookup_table(*authority, *payer, recent_slot)
}

/// Add `addresses` to `table`; `payer` funds the rent it grows by.
pub fn extend(
    table: &Pubkey,
    authority: &Pubkey,
    payer: &Pubkey,
    addresses: Vec<Pubkey>,
) -> Result<Instruction> {
    if addresses.is_empty() || addresses.len() > EXTEND_MAX {
        return Err(Error::new(format!(
            "an extend adds 1 to {EXTEND_MAX} addresses, not {}",
            addresses.len()
        )));
    }
    Ok(alt::extend_lookup_table(
        *table,
        *authority,
        Some(*payer),
        addresses,
    ))
}

/// Make `table` immutable for good.
pub fn freeze(table: &Pubkey, authority: &Pubkey) -> Instruction {
    alt::freeze_lookup_table(*table, *authority)
}
