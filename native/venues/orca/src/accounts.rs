//! The accounts a build reads, handed in as bytes, and the stop that asks for
//! more of them.
//!
//! A build reads accounts in stages, each stage's addresses following from
//! the last one's data (a position names its whirlpool, a whirlpool its
//! mints). It runs against a [`Snapshot`] of what has been read so far and,
//! the first time a stage needs an address the snapshot has not read, stops
//! with [`Stop::Needs`] naming every address of that stage. The caller reads
//! them, adds them and runs the build again, until it is done.

use std::collections::HashMap;

use condor_tx_core::{Error, Pubkey};
use orca_whirlpools_core::TransferFee;
use spl_token_2022_interface::extension::transfer_fee::TransferFeeConfig;
use spl_token_2022_interface::extension::{BaseStateWithExtensions, StateWithExtensions};
use spl_token_2022_interface::state::{Account as TokenAccount, Mint as MintState};

/// An account's owner program and data.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Account {
    pub owner: Pubkey,
    pub data: Vec<u8>,
}

/// Why a build did not finish: it needs accounts not read yet, or it refused.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Stop {
    Needs(Vec<Pubkey>),
    Fail(Error),
}

impl From<Error> for Stop {
    fn from(error: Error) -> Self {
        Stop::Fail(error)
    }
}

pub type Step<T> = std::result::Result<T, Stop>;

/// Refuse with `message`.
pub fn fail<T>(message: impl Into<String>) -> Step<T> {
    Err(Stop::Fail(Error::new(message)))
}

/// Every account read so far: `None` for one that does not exist.
#[derive(Debug, Clone, Default)]
pub struct Snapshot(HashMap<Pubkey, Option<Account>>);

impl Snapshot {
    pub fn new(accounts: HashMap<Pubkey, Option<Account>>) -> Self {
        Self(accounts)
    }

    /// The accounts at `keys`, in order; [`Stop::Needs`] naming those not read.
    pub fn stage(&self, keys: &[Pubkey]) -> Step<Vec<Option<&Account>>> {
        let mut missing: Vec<Pubkey> = Vec::new();
        for key in keys {
            if !self.0.contains_key(key) && !missing.contains(key) {
                missing.push(*key);
            }
        }
        if !missing.is_empty() {
            return Err(Stop::Needs(missing));
        }
        Ok(keys
            .iter()
            .map(|key| self.0.get(key).and_then(Option::as_ref))
            .collect())
    }

    /// The one account at `key`, which must exist.
    pub fn existing(&self, key: &Pubkey, what: &str) -> Step<&Account> {
        let found = self.stage(std::slice::from_ref(key))?;
        match found.first().copied().flatten() {
            Some(account) => Ok(account),
            None => fail(format!("{what} {key} does not exist")),
        }
    }
}

/// `account` as `what` at `key`, which must exist.
pub fn exists<'a>(account: Option<&'a Account>, key: &Pubkey, what: &str) -> Step<&'a Account> {
    match account {
        Some(account) => Ok(account),
        None => fail(format!("{what} {key} does not exist")),
    }
}

pub fn token_program() -> Pubkey {
    Pubkey::from_str_const("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA")
}

pub fn token_2022_program() -> Pubkey {
    spl_token_2022_interface::ID
}

pub fn native_mint() -> Pubkey {
    Pubkey::from_str_const("So11111111111111111111111111111111111111112")
}

/// A mint as a build uses it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Mint {
    pub address: Pubkey,
    pub program: Pubkey,
    pub decimals: u8,
    /// Token-2022's transfer fee in force at the build's epoch.
    pub transfer_fee: Option<TransferFee>,
}

/// `account` read as the mint `address` at `epoch`.
pub fn mint(address: &Pubkey, account: Option<&Account>, epoch: u64) -> Step<Mint> {
    let account = exists(account, address, "mint")?;
    if account.owner != token_program() && account.owner != token_2022_program() {
        return fail(format!(
            "{address} is owned by {}, not a token program",
            account.owner
        ));
    }
    let state = StateWithExtensions::<MintState>::unpack(&account.data)
        .map_err(|e| Error::new(format!("{address} is not a mint: {e}")))?;
    let transfer_fee = state
        .get_extension::<TransferFeeConfig>()
        .ok()
        .map(|config| {
            let fee = config.get_epoch_fee(epoch);
            TransferFee {
                fee_bps: fee.transfer_fee_basis_points.into(),
                max_fee: fee.maximum_fee.into(),
            }
        });
    Ok(Mint {
        address: *address,
        program: account.owner,
        decimals: state.base.decimals,
        transfer_fee,
    })
}

/// The balance of token account `address`, `0` when it does not exist.
pub fn token_balance(address: &Pubkey, account: Option<&Account>) -> Step<u64> {
    let Some(account) = account else {
        return Ok(0);
    };
    let state = StateWithExtensions::<TokenAccount>::unpack(&account.data)
        .map_err(|e| Error::new(format!("{address} is not a token account: {e}")))?;
    Ok(state.base.amount)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_stage_names_every_address_not_read() {
        let (a, b, c) = (
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
        );
        let snap = Snapshot::new(HashMap::from([(a, None)]));
        assert_eq!(snap.stage(&[a, b, c, b]), Err(Stop::Needs(vec![b, c])));
        assert_eq!(snap.stage(&[a]), Ok(vec![None]));
    }

    #[test]
    fn a_missing_account_is_refused_by_name() {
        let a = Pubkey::new_unique();
        let snap = Snapshot::new(HashMap::from([(a, None)]));
        assert_eq!(
            snap.existing(&a, "whirlpool"),
            fail(format!("whirlpool {a} does not exist"))
        );
    }
}
