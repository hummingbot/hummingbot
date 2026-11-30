//! Ported from @meteora-ag/dlmm 1.7.5 (ISC, see LICENSE-THIRD-PARTY),
//! `dlmm/index.ts` `swapQuote` and `swapQuoteExactOut`: the multi-bin walk
//! with the variable (volatility) fee, over the bin arrays the caller read.

use std::collections::HashMap;

use anchor_lang::prelude::Pubkey;
use condor_tx_core::{Error, Result};
use num_traits::Zero;

use crate::bitmap::{is_bin_id_within_bin_array, next_bin_array_index_with_liquidity};
use crate::bn::{bn, to_u64};
use crate::dlmm::accounts::{BinArray, BinArrayBitmapExtension};
use crate::math::{
    swap_exact_in_quote_at_bin, swap_exact_out_quote_at_bin, update_reference,
    update_volatility_accumulator, QuoteBin,
};
use crate::state::Pool;
use crate::token::{transfer_fee_excluded, transfer_fee_included};
use crate::BASIS_POINT_MAX;

/// The bin arrays a quote walks, by index.
pub type BinArrays = HashMap<i32, (Pubkey, BinArray)>;

/// A quote. Amounts are raw units. For an exact-in quote `amount_in` is what
/// is consumed and `threshold` the minimum out; for exact-out, `amount_in` is
/// the expected input and `threshold` the most it may take.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SwapQuote {
    pub amount_in: u64,
    pub amount_out: u64,
    pub threshold: u64,
    pub fee: u64,
    pub protocol_fee: u64,
    /// The bin arrays the swap crosses, in order: the swap instruction's
    /// remaining accounts.
    pub bin_arrays: Vec<Pubkey>,
    /// The active bin before the swap, and the last one it takes from.
    pub start_bin_id: i32,
    pub end_bin_id: i32,
}

fn quote_bin(array: &BinArray, bin_id: i32) -> Result<QuoteBin> {
    let (lower, _) = crate::bitmap::bin_array_lower_upper_bin_id(
        i32::try_from(array.index).map_err(|_| Error::new("a bin array index is out of range"))?,
    );
    let bin = usize::try_from(bin_id - lower)
        .ok()
        .and_then(|i| array.bins.get(i))
        .ok_or_else(|| Error::new(format!("bin {bin_id} is not in bin array {}", array.index)))?;
    Ok(QuoteBin {
        amount_x: bn(bin.amount_x),
        amount_y: bn(bin.amount_y),
        price: bn(bin.price),
    })
}

/// `findNextBinArrayWithLiquidity`: the next bin array with liquidity, if it
/// was read.
fn next_array<'a>(
    swap_for_y: bool,
    active_id: i32,
    pool: &Pool,
    ext: Option<&BinArrayBitmapExtension>,
    arrays: &'a BinArrays,
) -> Result<Option<(i32, &'a (Pubkey, BinArray))>> {
    let Some(index) =
        next_bin_array_index_with_liquidity(swap_for_y, active_id, &pool.lb_pair, ext)?
    else {
        return Ok(None);
    };
    Ok(arrays.get(&index).map(|array| (index, array)))
}

fn push_unique(keys: &mut Vec<Pubkey>, key: Pubkey) {
    if !keys.contains(&key) {
        keys.push(key);
    }
}

fn in_out_mints(pool: &Pool, swap_for_y: bool) -> (&crate::state::Account, &crate::state::Account) {
    if swap_for_y {
        (&pool.mint_x, &pool.mint_y)
    } else {
        (&pool.mint_y, &pool.mint_x)
    }
}

/// `swapQuote`: swap exactly `in_amount` (not partially filled).
#[allow(clippy::too_many_arguments)]
pub fn exact_in(
    pool: &Pool,
    ext: Option<&BinArrayBitmapExtension>,
    arrays: &BinArrays,
    in_amount: u64,
    swap_for_y: bool,
    slippage_bps: u64,
    now: f64,
    epoch: u64,
) -> Result<SwapQuote> {
    let (in_mint, out_mint) = in_out_mints(pool, swap_for_y);
    let lb = &pool.lb_pair;
    let s = &lb.parameters;
    let mut v = lb.v_parameters;
    let in_amount_bn = bn(in_amount);
    let excluded_in = transfer_fee_excluded(&in_amount_bn, in_mint, epoch)?;
    let mut left = excluded_in.clone();
    let mut active_id = lb.active_id;
    update_reference(active_id, &mut v, s, now);

    let mut crossed: Vec<Pubkey> = Vec::new();
    let mut total_out = bn(0);
    let mut fee = bn(0);
    let mut protocol_fee = bn(0);
    let mut start_bin: Option<QuoteBin> = None;
    let mut last_filled = active_id;
    while !left.is_zero() {
        let Some((index, (key, array))) = next_array(swap_for_y, active_id, pool, ext, arrays)?
        else {
            return Err(Error::new(
                "insufficient liquidity in the bin arrays read for this swap",
            ));
        };
        push_unique(&mut crossed, *key);
        update_volatility_accumulator(&mut v, s, active_id);
        if is_bin_id_within_bin_array(active_id, index) {
            let bin = quote_bin(array, active_id)?;
            let fill = swap_exact_in_quote_at_bin(&bin, lb.bin_step, s, &v, &left, swap_for_y)?;
            if !fill.amount_in.is_zero() {
                left -= &fill.amount_in;
                total_out += &fill.amount_out;
                fee += &fill.fee;
                protocol_fee += &fill.protocol_fee;
                if start_bin.is_none() {
                    start_bin = Some(bin);
                }
                last_filled = active_id;
            }
        }
        if !left.is_zero() {
            active_id = if swap_for_y {
                active_id - 1
            } else {
                active_id + 1
            };
        }
    }
    if start_bin.is_none() {
        return Err(Error::new("insufficient liquidity"));
    }
    let actual_in = &excluded_in - &left;
    let consumed = transfer_fee_included(&actual_in, in_mint, epoch)?.min(in_amount_bn);
    let out = transfer_fee_excluded(&total_out, out_mint, epoch)?;
    let min_out = &out * bn(BASIS_POINT_MAX as u64 - slippage_bps) / bn(BASIS_POINT_MAX);
    Ok(SwapQuote {
        amount_in: to_u64(&consumed, "the amount in")?,
        amount_out: to_u64(&out, "the amount out")?,
        threshold: to_u64(&min_out, "the minimum out")?,
        fee: to_u64(&fee, "the fee")?,
        protocol_fee: to_u64(&protocol_fee, "the protocol fee")?,
        bin_arrays: crossed,
        start_bin_id: lb.active_id,
        end_bin_id: last_filled,
    })
}

/// `swapQuoteExactOut`: receive exactly `out_amount`.
#[allow(clippy::too_many_arguments)]
pub fn exact_out(
    pool: &Pool,
    ext: Option<&BinArrayBitmapExtension>,
    arrays: &BinArrays,
    out_amount_wanted: u64,
    swap_for_y: bool,
    slippage_bps: u64,
    now: f64,
    epoch: u64,
) -> Result<SwapQuote> {
    let (in_mint, out_mint) = in_out_mints(pool, swap_for_y);
    let lb = &pool.lb_pair;
    let s = &lb.parameters;
    let mut v = lb.v_parameters;
    let mut left = transfer_fee_included(&bn(out_amount_wanted), out_mint, epoch)?;
    let mut active_id = lb.active_id;
    update_reference(active_id, &mut v, s, now);

    let mut crossed: Vec<Pubkey> = Vec::new();
    let mut actual_in = bn(0);
    let mut fee = bn(0);
    let mut protocol_fee = bn(0);
    while !left.is_zero() {
        let Some((index, (key, array))) = next_array(swap_for_y, active_id, pool, ext, arrays)?
        else {
            return Err(Error::new(
                "insufficient liquidity in the bin arrays read for this swap",
            ));
        };
        push_unique(&mut crossed, *key);
        update_volatility_accumulator(&mut v, s, active_id);
        if is_bin_id_within_bin_array(active_id, index) {
            let bin = quote_bin(array, active_id)?;
            let fill = swap_exact_out_quote_at_bin(&bin, lb.bin_step, s, &v, &left, swap_for_y)?;
            if !fill.amount_out.is_zero() {
                left -= &fill.amount_out;
                actual_in += &fill.amount_in;
                fee += &fill.fee;
                protocol_fee += &fill.protocol_fee;
            }
        }
        if !left.is_zero() {
            active_id = if swap_for_y {
                active_id - 1
            } else {
                active_id + 1
            };
        }
    }
    let in_with_fee = transfer_fee_included(&(actual_in + &fee), in_mint, epoch)?;
    let max_in = &in_with_fee * bn(BASIS_POINT_MAX as u64 + slippage_bps) / bn(BASIS_POINT_MAX);
    Ok(SwapQuote {
        amount_in: to_u64(&in_with_fee, "the amount in")?,
        amount_out: out_amount_wanted,
        threshold: to_u64(&max_in, "the maximum in")?,
        fee: to_u64(&fee, "the fee")?,
        protocol_fee: to_u64(&protocol_fee, "the protocol fee")?,
        bin_arrays: crossed,
        start_bin_id: lb.active_id,
        end_bin_id: active_id,
    })
}
