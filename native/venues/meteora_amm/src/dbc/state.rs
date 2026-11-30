//! DBC accounts read from their bytes, and the addresses the program derives.

use anchor_lang::AccountDeserialize;
use condor_tx_core::{Error, Pubkey, Result};

use crate::dynamic_bonding_curve::accounts::{PoolConfig, VirtualPool};
use crate::dynamic_bonding_curve::ID as PROGRAM_ID;
use crate::spl::{METAPLEX_PROGRAM, TOKEN_2022_PROGRAM, TOKEN_PROGRAM};

/// Meteora's locker program, which holds a curve's locked vesting.
pub const LOCKER_PROGRAM: Pubkey =
    Pubkey::from_str_const("LocpQgucEQHbqNABEYvBvwoxCPsSbG91A1QaQhQQqjn");

/// The DAMM v2 configs a curve migrates onto, by `migration_fee_option`
/// (fixed 25, 30, 100, 200, 400, 600 bps, then customizable), as the SDK lists them.
pub const DAMM_V2_MIGRATION_CONFIGS: [Pubkey; 7] = [
    Pubkey::from_str_const("7F6dnUcRuyM2TwR8myT1dYypFXpPSxqwKNSFNkxyNESd"),
    Pubkey::from_str_const("2nHK1kju6XjphBLbNxpM5XRGFj7p9U8vvNzyZiha1z6k"),
    Pubkey::from_str_const("Hv8Lmzmnju6m7kcokVKvwqz7QPmdX9XfKjJsXz8RXcjp"),
    Pubkey::from_str_const("2c4cYd4reUYVRAB9kUUkrq55VPyy2FNQ3FDL4o12JXmq"),
    Pubkey::from_str_const("AkmQWebAwFvWk55wBoCr5D62C6VVDTzi84NJuD9H7cFD"),
    Pubkey::from_str_const("DbCRBj8McvPYHJG1ukj8RE15h2dCNUdTAESG49XpQ44u"),
    Pubkey::from_str_const("A8gMrEPJkacWkcb3DGwtJwTe16HktSEfvwtuDh2MCtck"),
];

fn read<T: AccountDeserialize>(data: &[u8], what: &str) -> Result<T> {
    T::try_deserialize(&mut &data[..])
        .map_err(|e| Error::new(format!("not a DBC {what} account: {e}")))
}

/// A virtual pool account's bytes as the pool.
pub fn pool(data: &[u8]) -> Result<VirtualPool> {
    read(data, "virtual pool")
}

/// A pool config account's bytes as the config.
pub fn config(data: &[u8]) -> Result<PoolConfig> {
    read(data, "pool config")
}

/// The token program for a DBC token type or quote flag (0 SPL Token, 1 Token-2022).
pub fn token_program(flag: u8) -> Result<Pubkey> {
    match flag {
        0 => Ok(TOKEN_PROGRAM),
        1 => Ok(TOKEN_2022_PROGRAM),
        other => Err(Error::new(format!("unknown DBC token type {other}"))),
    }
}

/// The DAMM v2 config a curve with `migration_fee_option` migrates onto.
pub fn damm_v2_migration_config(migration_fee_option: u8) -> Result<Pubkey> {
    DAMM_V2_MIGRATION_CONFIGS
        .get(usize::from(migration_fee_option))
        .copied()
        .ok_or_else(|| {
            Error::new(format!(
                "no DAMM v2 config for migration fee option {migration_fee_option}"
            ))
        })
}

fn pda(seeds: &[&[u8]]) -> Pubkey {
    Pubkey::find_program_address(seeds, &PROGRAM_ID).0
}

/// `["pool_authority"]`: owns every curve's vaults.
pub fn pool_authority() -> Pubkey {
    pda(&[b"pool_authority"])
}

/// `["__event_authority"]`: Anchor's event CPI signer.
pub fn event_authority() -> Pubkey {
    pda(&[b"__event_authority"])
}

/// The virtual pool a launch of `base_mint` on `config` creates.
pub fn pool_address(config: &Pubkey, base_mint: &Pubkey, quote_mint: &Pubkey) -> Pubkey {
    let (first, second) = if quote_mint.as_ref() > base_mint.as_ref() {
        (quote_mint, base_mint)
    } else {
        (base_mint, quote_mint)
    };
    pda(&[b"pool", config.as_ref(), first.as_ref(), second.as_ref()])
}

/// A curve's vault for `mint`.
pub fn token_vault(pool: &Pubkey, mint: &Pubkey) -> Pubkey {
    pda(&[b"token_vault", mint.as_ref(), pool.as_ref()])
}

/// The DAMM v2 migration metadata of a curve.
pub fn damm_v2_migration_metadata(pool: &Pubkey) -> Pubkey {
    pda(&[b"damm_v2", pool.as_ref()])
}

/// The DAMM v1 migration metadata of a curve (a remaining account of `transfer_pool_creator`).
pub fn damm_v1_migration_metadata(pool: &Pubkey) -> Pubkey {
    pda(&[b"meteora", pool.as_ref()])
}

/// The locker base key of a curve.
pub fn locker_base(pool: &Pubkey) -> Pubkey {
    pda(&[b"base_locker", pool.as_ref()])
}

/// The locker escrow of a base key.
pub fn locker_escrow(base: &Pubkey) -> Pubkey {
    Pubkey::find_program_address(&[b"escrow", base.as_ref()], &LOCKER_PROGRAM).0
}

/// The locker program's event authority.
pub fn locker_event_authority() -> Pubkey {
    Pubkey::find_program_address(&[b"__event_authority"], &LOCKER_PROGRAM).0
}

/// A mint's Metaplex metadata account (an SPL Token base mint's).
pub fn mint_metadata(mint: &Pubkey) -> Pubkey {
    Pubkey::find_program_address(
        &[b"metadata", METAPLEX_PROGRAM.as_ref(), mint.as_ref()],
        &METAPLEX_PROGRAM,
    )
    .0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_pool_authority_is_meteoras() {
        assert_eq!(
            pool_authority().to_string(),
            "FhVo3mqL8PW5pH5U2CN4XE33DokiyZnUwuGpH2hmHLuM"
        );
    }

    #[test]
    fn a_fee_option_past_the_list_is_refused() {
        assert!(damm_v2_migration_config(6).is_ok());
        assert!(damm_v2_migration_config(7).is_err());
    }
}
