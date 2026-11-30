//! Accounts as the caller read them, and the DLMM accounts decoded from them.

use std::collections::HashMap;

use anchor_lang::prelude::Pubkey;
use anchor_lang::Discriminator;
use bytemuck::AnyBitPattern;
use condor_tx_core::{Error, Result};

use crate::bitmap::{
    bin_array_indexes_coverage, bin_array_key, bin_array_lower_upper_bin_id, bitmap_extension_key,
};
use crate::dlmm::accounts::{BinArray, BinArrayBitmapExtension, LbPair, PositionV2};
use crate::spl::{TOKEN_2022_PROGRAM_ID, TOKEN_PROGRAM_ID};
use crate::PROGRAM_ID;

/// An account as read from the chain: the program that owns it and its data.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Account {
    pub owner: Pubkey,
    pub data: Vec<u8>,
}

/// What the caller read: each address it asked for and found. An address that
/// is absent was not found (or not asked for).
#[derive(Debug, Default, Clone)]
pub struct Accounts(HashMap<Pubkey, Account>);

impl Accounts {
    pub fn new(accounts: impl IntoIterator<Item = (Pubkey, Account)>) -> Self {
        Self(accounts.into_iter().collect())
    }

    pub fn get(&self, key: &Pubkey) -> Option<&Account> {
        self.0.get(key)
    }

    pub fn exists(&self, key: &Pubkey) -> bool {
        self.0.contains_key(key)
    }

    /// `key`, which the build needs: an error naming `what` when it was not read.
    pub fn need(&self, key: &Pubkey, what: &str) -> Result<&Account> {
        self.get(key)
            .ok_or_else(|| Error::new(format!("{what} {key} was not read")))
    }

    pub fn iter(&self) -> impl Iterator<Item = (&Pubkey, &Account)> {
        self.0.iter()
    }

    /// Every account's data, for resolving transfer hooks.
    pub fn data(&self) -> HashMap<Pubkey, Vec<u8>> {
        self.0.iter().map(|(k, a)| (*k, a.data.clone())).collect()
    }
}

/// `T` from an account the DLMM program owns, its discriminator checked.
pub fn decode<T: AnyBitPattern + Discriminator>(
    account: &Account,
    key: &Pubkey,
    what: &str,
) -> Result<T> {
    if account.owner != PROGRAM_ID {
        return Err(Error::new(format!(
            "{key} is not a DLMM {what}: it belongs to {}",
            account.owner
        )));
    }
    if !account.data.starts_with(T::DISCRIMINATOR) {
        return Err(Error::new(format!("{key} is not a DLMM {what}")));
    }
    let size = std::mem::size_of::<T>();
    let body = account
        .data
        .get(8..8 + size)
        .ok_or_else(|| Error::new(format!("{key} is too short for a DLMM {what}")))?;
    Ok(bytemuck::pod_read_unaligned(body))
}

pub fn lb_pair(accounts: &Accounts, key: &Pubkey) -> Result<LbPair> {
    decode(accounts.need(key, "pool")?, key, "pool (lb pair)")
}

/// The pool's bitmap extension, if it has one.
pub fn bitmap_extension(
    accounts: &Accounts,
    pair: &Pubkey,
) -> Result<Option<BinArrayBitmapExtension>> {
    let key = bitmap_extension_key(pair);
    accounts
        .get(&key)
        .map(|a| decode(a, &key, "bin array bitmap extension"))
        .transpose()
}

/// Bin array `index` of `pair`, if it was read (and exists).
pub fn bin_array(
    accounts: &Accounts,
    pair: &Pubkey,
    index: i64,
) -> Result<Option<(Pubkey, BinArray)>> {
    let key = bin_array_key(pair, index);
    accounts
        .get(&key)
        .map(|a| decode::<BinArray>(a, &key, "bin array").map(|array| (key, array)))
        .transpose()
}

/// What each bin from `lower` to `upper` of `pair` holds for market making,
/// `(bin id, amount_x, amount_y)` in raw units, from the bin arrays read. A
/// bin whose array was not read (it does not exist) holds nothing.
pub fn bins(
    accounts: &Accounts,
    pair: &Pubkey,
    lower: i32,
    upper: i32,
) -> Result<Vec<(i32, u64, u64)>> {
    if lower > upper {
        return Err(Error::new(format!("bin range {lower}..{upper} is empty")));
    }
    let mut out = Vec::new();
    for index in bin_array_indexes_coverage(lower, upper) {
        let (first, last) = bin_array_lower_upper_bin_id(index);
        let array = bin_array(accounts, pair, index.into())?;
        for id in first.max(lower)..=last.min(upper) {
            let held = match &array {
                Some((_, a)) => {
                    let offset = usize::try_from(id - first)
                        .map_err(|_| Error::new("a bin below its array"))?;
                    let bin = a
                        .bins
                        .get(offset)
                        .ok_or_else(|| Error::new("a bin past its array"))?;
                    ({ bin.amount_x }, { bin.amount_y })
                }
                None => (0, 0),
            };
            out.push((id, held.0, held.1));
        }
    }
    Ok(out)
}

pub fn position(accounts: &Accounts, key: &Pubkey) -> Result<PositionV2> {
    decode(accounts.need(key, "position")?, key, "position")
}

/// The Clock sysvar as bincode lays it out: slot, epoch start, epoch, leader
/// schedule epoch, unix timestamp.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Clock {
    pub slot: u64,
    pub epoch: u64,
    pub unix_timestamp: i64,
}

pub fn clock(data: &[u8]) -> Result<Clock> {
    let field = |i: usize| -> Result<[u8; 8]> {
        data.get(i * 8..i * 8 + 8)
            .and_then(|b| b.try_into().ok())
            .ok_or_else(|| Error::new("the Clock sysvar is shorter than 40 bytes"))
    };
    Ok(Clock {
        slot: u64::from_le_bytes(field(0)?),
        epoch: u64::from_le_bytes(field(2)?),
        unix_timestamp: i64::from_le_bytes(field(4)?),
    })
}

/// The token program of a pool mint, from the pool's flag for it.
pub fn token_program(flag: u8) -> Result<Pubkey> {
    match flag {
        0 => Ok(TOKEN_PROGRAM_ID),
        1 => Ok(TOKEN_2022_PROGRAM_ID),
        other => Err(Error::new(format!("unknown token program flag {other}"))),
    }
}

/// A pool and what its builds keep reaching for.
#[derive(Debug, Clone)]
pub struct Pool {
    pub key: Pubkey,
    pub lb_pair: LbPair,
    pub program_x: Pubkey,
    pub program_y: Pubkey,
    pub mint_x: Account,
    pub mint_y: Account,
}

impl Pool {
    /// The pool at `key`, with both mints, from what was read.
    pub fn read(accounts: &Accounts, key: &Pubkey) -> Result<Self> {
        let lb_pair = lb_pair(accounts, key)?;
        let mint_x = accounts.need(&lb_pair.token_x_mint, "mint X")?.clone();
        let mint_y = accounts.need(&lb_pair.token_y_mint, "mint Y")?.clone();
        Ok(Self {
            key: *key,
            program_x: mint_x.owner,
            program_y: mint_y.owner,
            lb_pair,
            mint_x,
            mint_y,
        })
    }
}

#[cfg(test)]
mod bins_tests {
    use super::*;
    use crate::dlmm::accounts::BinArray;

    fn array_account(pair: &Pubkey, index: i64, filled: &[(usize, u64, u64)]) -> (Pubkey, Account) {
        let mut array: BinArray = bytemuck::Zeroable::zeroed();
        array.index = index;
        array.lb_pair = *pair;
        for &(at, x, y) in filled {
            array.bins[at].amount_x = x;
            array.bins[at].amount_y = y;
        }
        let mut data = BinArray::DISCRIMINATOR.to_vec();
        data.extend_from_slice(bytemuck::bytes_of(&array));
        (
            bin_array_key(pair, index),
            Account {
                owner: PROGRAM_ID,
                data,
            },
        )
    }

    #[test]
    fn bins_read_across_arrays_and_a_missing_one_holds_nothing() {
        let pair = Pubkey::new_unique();
        // Array -1 holds bins -70..=-1, array 0 holds 0..=69; array 1 was never made.
        let read = Accounts::new([
            array_account(&pair, -1, &[(69, 5, 0)]),
            array_account(&pair, 0, &[(0, 7, 9), (69, 0, 3)]),
        ]);
        let got = bins(&read, &pair, -1, 70).unwrap();
        assert_eq!(got.len(), 72);
        assert_eq!(got[0], (-1, 5, 0));
        assert_eq!(got[1], (0, 7, 9));
        assert_eq!(got[70], (69, 0, 3));
        assert_eq!(got[71], (70, 0, 0));
        assert!(bins(&read, &pair, 3, 2).is_err());
    }
}
