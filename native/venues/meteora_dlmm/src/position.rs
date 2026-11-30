//! Ported from @meteora-ag/dlmm 1.7.5 (ISC, see LICENSE-THIRD-PARTY),
//! `helpers/positions/wrapper.ts` and `dlmm/index.ts` `processPosition`: a
//! position with every bin it spans (one wider than 70 bins keeps the rest
//! after its base account), and what each bin holds and has earned.

use anchor_lang::prelude::Pubkey;
use condor_tx_core::{Error, Result};
use num_traits::Zero;

use crate::bitmap::{
    bin_array_indexes_coverage, bin_array_lower_upper_bin_id, bin_id_to_bin_array_index,
};
use crate::bn::{bn, shrn, to_u64, Bn};
use crate::dlmm::accounts::{BinArray, LbPair, PositionV2};
use crate::dlmm::types::{Bin, PositionBinData};
use crate::math::{mul_shr, Rounding};
use crate::state::{self, Accounts, Clock};
use crate::{DEFAULT_BIN_PER_POSITION, POSITION_BIN_DATA_SIZE, POSITION_MIN_SIZE, SCALE_OFFSET};

/// A position account decoded whole.
#[derive(Debug, Clone)]
pub struct Position {
    pub key: Pubkey,
    pub inner: PositionV2,
    /// Every bin's share, reward and fee record, lower bin first.
    pub bins: Vec<PositionBinData>,
    /// Whether it holds bins past the base account's 70.
    pub extended: bool,
}

impl Position {
    /// `wrapPosition`.
    pub fn read(accounts: &Accounts, key: &Pubkey) -> Result<Self> {
        let account = accounts.need(key, "position")?;
        let inner: PositionV2 = state::decode(account, key, "position")?;
        let width = usize::try_from(inner.upper_bin_id - inner.lower_bin_id + 1)
            .map_err(|_| Error::new(format!("position {key} has an empty range")))?;
        let mut bins: Vec<PositionBinData> = Vec::with_capacity(width);
        for i in 0..width.min(inner.liquidity_shares.len()) {
            bins.push(PositionBinData {
                liquidity_share: inner.liquidity_shares.get(i).copied().unwrap_or(0),
                reward_info: inner
                    .reward_infos
                    .get(i)
                    .copied()
                    .ok_or_else(|| Error::new("reward info out of range"))?,
                fee_info: inner
                    .fee_infos
                    .get(i)
                    .copied()
                    .ok_or_else(|| Error::new("fee info out of range"))?,
            });
        }
        let base = usize::try_from(DEFAULT_BIN_PER_POSITION).unwrap_or(70);
        let extended_bins = width.saturating_sub(base);
        for i in 0..extended_bins {
            let offset = 8 + POSITION_MIN_SIZE + i * POSITION_BIN_DATA_SIZE;
            let bytes = account
                .data
                .get(offset..offset + POSITION_BIN_DATA_SIZE)
                .ok_or_else(|| {
                    Error::new(format!("position {key} is too short for its {width} bins"))
                })?;
            bins.push(bytemuck::pod_read_unaligned(bytes));
        }
        Ok(Self {
            key: *key,
            inner,
            bins,
            extended: extended_bins > 0,
        })
    }

    pub fn lower_bin_id(&self) -> i32 {
        self.inner.lower_bin_id
    }

    pub fn upper_bin_id(&self) -> i32 {
        self.inner.upper_bin_id
    }

    /// `PositionV2Wrapper.getBinArrayIndexesCoverage`.
    pub fn bin_array_indexes(&self) -> Vec<i32> {
        if self.extended {
            bin_array_indexes_coverage(self.lower_bin_id(), self.upper_bin_id())
        } else {
            let lower = bin_id_to_bin_array_index(self.lower_bin_id());
            vec![lower, lower + 1]
        }
    }
}

/// One bin of a position, valued.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PositionBin {
    pub bin_id: i32,
    pub bin_liquidity: u128,
    pub position_liquidity: u128,
    pub amount_x: u64,
    pub amount_y: u64,
    pub fee_x: u64,
    pub fee_y: u64,
    pub rewards: [u64; 2],
}

/// `processPosition`: the position's amounts, claimable fees and rewards, raw
/// (before any Token-2022 transfer fee on the way out).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PositionValue {
    pub lower_bin_id: i32,
    pub upper_bin_id: i32,
    pub owner: Pubkey,
    pub fee_owner: Pubkey,
    pub total_x: u64,
    pub total_y: u64,
    pub fee_x: u64,
    pub fee_y: u64,
    pub rewards: [u64; 2],
    pub bins: Vec<PositionBin>,
}

impl PositionValue {
    /// `getPositionLowerUpperBinIdWithLiquidity`: the bins holding liquidity,
    /// fees or rewards.
    pub fn bin_range_with_liquidity(&self) -> Option<(i32, i32)> {
        let held: Vec<i32> = self
            .bins
            .iter()
            .filter(|b| {
                b.bin_liquidity != 0
                    || b.fee_x != 0
                    || b.fee_y != 0
                    || b.rewards.iter().any(|r| *r != 0)
            })
            .map(|b| b.bin_id)
            .collect();
        Some((*held.first()?, *held.last()?))
    }

    /// The bins the position has liquidity shares in.
    pub fn bin_range_with_shares(&self) -> Option<(i32, i32)> {
        let held: Vec<i32> = self
            .bins
            .iter()
            .filter(|b| b.position_liquidity != 0)
            .map(|b| b.bin_id)
            .collect();
        Some((*held.first()?, *held.last()?))
    }
}

/// The reward-per-token accumulators, in the bytes 0.12 names for limit orders.
fn reward_per_token_stored(bin: &Bin) -> [u128; 2] {
    let join = |lo: u64, hi: u64| u128::from(lo) | (u128::from(hi) << 64);
    [
        join(bin.fulfilled_order_amount_x, bin.fulfilled_order_amount_y),
        join(bin.limit_order_fee_ask_side, bin.limit_order_fee_bid_side),
    ]
}

fn find_bin(arrays: &[(i32, BinArray)], bin_id: i32) -> Option<&Bin> {
    let index = bin_id_to_bin_array_index(bin_id);
    let (_, array) = arrays.iter().find(|(i, _)| *i == index)?;
    let (lower, _) = bin_array_lower_upper_bin_id(index);
    array.bins.get(usize::try_from(bin_id - lower).ok()?)
}

/// `processPosition` over the bin arrays read (a bin in an array that was not
/// read, or does not exist, holds nothing).
#[allow(clippy::too_many_arguments)]
pub fn value(
    position: &Position,
    lb_pair: &LbPair,
    arrays: &[(i32, BinArray)],
    clock: &Clock,
) -> Result<PositionValue> {
    let mut bins = Vec::with_capacity(position.bins.len());
    let (mut total_x, mut total_y, mut fee_x, mut fee_y) = (bn(0), bn(0), bn(0), bn(0));
    let mut rewards = [bn(0), bn(0)];
    for (idx, data) in position.bins.iter().enumerate() {
        let bin_id = position.lower_bin_id()
            + i32::try_from(idx).map_err(|_| Error::new("too many bins"))?;
        let bin = find_bin(arrays, bin_id);
        let supply = bn(bin.map_or(0, |b| b.liquidity_supply));
        let share = bn(data.liquidity_share);
        let (pos_x, pos_y) = match bin {
            Some(b) if !supply.is_zero() => (
                &share * bn(b.amount_x) / &supply,
                &share * bn(b.amount_y) / &supply,
            ),
            _ => (bn(0), bn(0)),
        };
        total_x += &pos_x;
        total_y += &pos_y;
        let earned = |stored: u128, complete: u128| -> Result<Bn> {
            if share.is_zero() {
                return Ok(bn(0));
            }
            mul_shr(
                &shrn(&share, SCALE_OFFSET),
                &(bn(stored) - bn(complete)),
                SCALE_OFFSET,
                Rounding::Down,
            )
        };
        let claim_x = earned(
            bin.map_or(0, |b| b.fee_amount_x_per_token_stored),
            data.fee_info.fee_x_per_token_complete,
        )? + bn(data.fee_info.fee_x_pending);
        let claim_y = earned(
            bin.map_or(0, |b| b.fee_amount_y_per_token_stored),
            data.fee_info.fee_y_per_token_complete,
        )? + bn(data.fee_info.fee_y_pending);
        fee_x += &claim_x;
        fee_y += &claim_y;
        let mut bin_rewards = [bn(0), bn(0)];
        for (j, reward) in lb_pair.reward_infos.iter().enumerate() {
            if reward.mint == Pubkey::default() {
                continue;
            }
            let mut stored = bn(bin
                .map_or([0, 0], reward_per_token_stored)
                .get(j)
                .copied()
                .unwrap_or(0));
            if bin_id == lb_pair.active_id && !supply.is_zero() {
                let now = u64::try_from(clock.unix_timestamp)
                    .unwrap_or(0)
                    .min(reward.reward_duration_end);
                let delta = bn(now) - bn(reward.last_update_time);
                stored += bn(reward.reward_rate) * delta / bn(15) / shrn(&supply, SCALE_OFFSET);
            }
            let complete = data
                .reward_info
                .reward_per_token_completes
                .get(j)
                .copied()
                .unwrap_or(0);
            let new_reward = if share.is_zero() {
                bn(0)
            } else {
                mul_shr(
                    &(stored - bn(complete)),
                    &shrn(&share, SCALE_OFFSET),
                    SCALE_OFFSET,
                    Rounding::Down,
                )?
            };
            let claimable = new_reward
                + bn(data
                    .reward_info
                    .reward_pendings
                    .get(j)
                    .copied()
                    .unwrap_or(0));
            if let (Some(slot), Some(total)) = (bin_rewards.get_mut(j), rewards.get_mut(j)) {
                *total += &claimable;
                *slot = claimable;
            }
        }
        bins.push(PositionBin {
            bin_id,
            bin_liquidity: bin.map_or(0, |b| b.liquidity_supply),
            position_liquidity: data.liquidity_share,
            amount_x: to_u64(&pos_x, "a bin's X")?,
            amount_y: to_u64(&pos_y, "a bin's Y")?,
            fee_x: to_u64(&claim_x, "a bin's X fee")?,
            fee_y: to_u64(&claim_y, "a bin's Y fee")?,
            rewards: [
                to_u64(&bin_rewards[0], "a reward")?,
                to_u64(&bin_rewards[1], "a reward")?,
            ],
        });
    }
    Ok(PositionValue {
        lower_bin_id: position.lower_bin_id(),
        upper_bin_id: position.upper_bin_id(),
        owner: position.inner.owner,
        fee_owner: position.inner.fee_owner,
        total_x: to_u64(&total_x, "X")?,
        total_y: to_u64(&total_y, "Y")?,
        fee_x: to_u64(&fee_x, "X fee")?,
        fee_y: to_u64(&fee_y, "Y fee")?,
        rewards: [
            to_u64(&rewards[0], "a reward")?,
            to_u64(&rewards[1], "a reward")?,
        ],
        bins,
    })
}
