//! The DLMM Pro accounts a build or quote needs, decoded from what the caller read.

use anchor_lang::prelude::{Clock, Pubkey};
use condor_tx_core::{Error, Result};
use dlmm_pro_commons::{
    derive_oracle, derive_tick_array_bitmap_extension, deserialize_anchor_pod_account, DynamicPool,
    DynamicTickArray, TickArrayBitmapExtension,
};
pub use meteora_dlmm::state::{Account, Accounts};

use crate::{anchor, PROGRAM_ID};

/// A pool with the token programs of its two mints.
#[derive(Debug, Clone)]
pub struct Pool {
    pub key: Pubkey,
    pub state: DynamicPool,
    pub mint_x: Account,
    pub mint_y: Account,
}

impl Pool {
    /// The pool at `key` and its two mints, all among `read`.
    pub fn read(read: &Accounts, key: &Pubkey) -> Result<Self> {
        let state = pool(read.need(key, "pool")?, key)?;
        let mint_x = read
            .need(&state.pool.token_x_mint, "the pool's token X mint")?
            .clone();
        let mint_y = read
            .need(&state.pool.token_y_mint, "the pool's token Y mint")?
            .clone();
        Ok(Self {
            key: *key,
            state,
            mint_x,
            mint_y,
        })
    }

    pub fn oracle(&self) -> Pubkey {
        derive_oracle(self.key)
    }

    /// The bitmap extension's address when the pool has initialised one.
    pub fn bitmap_extension_key(&self) -> Option<Pubkey> {
        (self.state.pool.is_bitmap_extension_initialized == 1)
            .then(|| derive_tick_array_bitmap_extension(self.key))
    }
}

/// A pool account decoded, its owner checked.
pub fn pool(account: &Account, key: &Pubkey) -> Result<DynamicPool> {
    if account.owner != PROGRAM_ID {
        return Err(Error::new(format!(
            "{key} is not a DLMM Pro pool: it is owned by {}",
            account.owner
        )));
    }
    DynamicPool::deserialize(&account.data).map_err(anchor(&format!("pool {key}")))
}

/// The pool's bitmap extension: `None` when the pool has none, an error when
/// it has one that was not read.
pub fn bitmap_extension(read: &Accounts, pool: &Pool) -> Result<Option<TickArrayBitmapExtension>> {
    let Some(key) = pool.bitmap_extension_key() else {
        return Ok(None);
    };
    let account = read.need(&key, "the pool's tick array bitmap extension")?;
    deserialize_anchor_pod_account(&account.data)
        .map(Some)
        .map_err(anchor(&format!("bitmap extension {key}")))
}

/// The tick array at `key`, in the pool's tick layout.
pub fn tick_array(read: &Accounts, pool: &Pool, key: &Pubkey) -> Result<DynamicTickArray> {
    let account = read.need(key, "tick array")?;
    if account.owner != PROGRAM_ID {
        return Err(Error::new(format!(
            "tick array {key} is owned by {}",
            account.owner
        )));
    }
    let array = DynamicTickArray::deserialize(&account.data, &pool.state.pool)
        .map_err(anchor(&format!("tick array {key}")))?;
    if array.fixed.pool != pool.key {
        return Err(Error::new(format!(
            "tick array {key} belongs to pool {}",
            array.fixed.pool
        )));
    }
    Ok(array)
}

/// The Clock sysvar's account data decoded.
pub fn clock(data: &[u8]) -> Result<Clock> {
    let word = |at: usize| -> Result<[u8; 8]> {
        data.get(at..at + 8)
            .and_then(|b| b.try_into().ok())
            .ok_or_else(|| Error::new("the Clock sysvar is shorter than 40 bytes"))
    };
    Ok(Clock {
        slot: u64::from_le_bytes(word(0)?),
        epoch_start_timestamp: i64::from_le_bytes(word(8)?),
        epoch: u64::from_le_bytes(word(16)?),
        leader_schedule_epoch: u64::from_le_bytes(word(24)?),
        unix_timestamp: i64::from_le_bytes(word(32)?),
    })
}
