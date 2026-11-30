//! DAMM v2 accounts read from their bytes, and the addresses the program
//! derives.

use anchor_lang::AccountDeserialize;
use condor_tx_core::{Error, Pubkey, Result};

use crate::cp_amm::accounts::{Config, Pool, Position, Vesting};
use crate::cp_amm::ID as PROGRAM_ID;
use crate::spl::{TOKEN_2022_PROGRAM, TOKEN_PROGRAM};

fn read<T: AccountDeserialize>(data: &[u8], what: &str) -> Result<T> {
    T::try_deserialize(&mut &data[..])
        .map_err(|e| Error::new(format!("not a DAMM v2 {what} account: {e}")))
}

/// A pool account's bytes as the pool.
pub fn pool(data: &[u8]) -> Result<Pool> {
    read(data, "pool")
}

/// A position account's bytes as the position.
pub fn position(data: &[u8]) -> Result<Position> {
    read(data, "position")
}

/// A config account's bytes as the config.
pub fn config(data: &[u8]) -> Result<Config> {
    read(data, "config")
}

/// A vesting account's bytes as the vesting.
pub fn vesting(data: &[u8]) -> Result<Vesting> {
    read(data, "vesting")
}

/// The token program a pool's side uses, by its flag (0 SPL Token, 1 Token-2022).
pub fn token_program(flag: u8) -> Result<Pubkey> {
    match flag {
        0 => Ok(TOKEN_PROGRAM),
        1 => Ok(TOKEN_2022_PROGRAM),
        other => Err(Error::new(format!("unknown DAMM v2 token flag {other}"))),
    }
}

fn pda(seeds: &[&[u8]]) -> Pubkey {
    Pubkey::find_program_address(seeds, &PROGRAM_ID).0
}

/// `["pool_authority"]`: owns every pool's vaults.
pub fn pool_authority() -> Pubkey {
    pda(&[b"pool_authority"])
}

/// `["__event_authority"]`: Anchor's event CPI signer.
pub fn event_authority() -> Pubkey {
    pda(&[b"__event_authority"])
}

/// A position, by its NFT's mint.
pub fn position_address(nft_mint: &Pubkey) -> Pubkey {
    pda(&[b"position", nft_mint.as_ref()])
}

/// The account holding a position's NFT, by the NFT's mint.
pub fn position_nft_account(nft_mint: &Pubkey) -> Pubkey {
    pda(&[b"position_nft_account", nft_mint.as_ref()])
}

/// A pool's vault for `mint`.
pub fn token_vault(mint: &Pubkey, pool: &Pubkey) -> Pubkey {
    pda(&[b"token_vault", mint.as_ref(), pool.as_ref()])
}

/// The larger then the smaller of two mints, byte-wise: how pools are keyed.
fn ordered<'a>(a: &'a Pubkey, b: &'a Pubkey) -> (&'a Pubkey, &'a Pubkey) {
    if a.as_ref() > b.as_ref() {
        (a, b)
    } else {
        (b, a)
    }
}

/// The pool `initialize_pool` creates for two mints on `config`.
pub fn pool_address(config: &Pubkey, mint_a: &Pubkey, mint_b: &Pubkey) -> Pubkey {
    let (first, second) = ordered(mint_a, mint_b);
    pda(&[b"pool", config.as_ref(), first.as_ref(), second.as_ref()])
}

/// The pool `initialize_customizable_pool` creates for two mints.
pub fn customizable_pool_address(mint_a: &Pubkey, mint_b: &Pubkey) -> Pubkey {
    let (first, second) = ordered(mint_a, mint_b);
    pda(&[b"cpool", first.as_ref(), second.as_ref()])
}

/// A mint's token badge.
pub fn token_badge(mint: &Pubkey) -> Pubkey {
    pda(&[b"token_badge", mint.as_ref()])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_pool_authority_is_meteoras() {
        assert_eq!(
            pool_authority().to_string(),
            "HLnpSz9h2S4hiLQ43rnSD9XkcUThA7B8hQMKmDaiTLcC"
        );
    }

    #[test]
    fn pool_keys_order_the_mints() {
        let (a, b, c) = (
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
        );
        assert_eq!(pool_address(&c, &a, &b), pool_address(&c, &b, &a));
        assert_eq!(
            customizable_pool_address(&a, &b),
            customizable_pool_address(&b, &a)
        );
    }

    #[test]
    fn garbage_is_not_a_pool() {
        assert!(pool(&[0u8; 16]).is_err());
    }
}
