//! Raydium CLMM (`raydium_clmm`): pool, tick-array, bitmap-extension and
//! position reads; the program's swap walk (dynamic fees and limit orders
//! included) and liquidity arithmetic; and the swap and position
//! instructions.
//!
//! The math is the program's own (`vendor`, from raydium-clmm, Apache-2.0).

pub mod vendor;

use std::collections::BTreeMap;

use anchor_lang::{AccountDeserialize, InstructionData, ToAccountMetas};
use condor_tx_core::{AccountMeta, Error, Instruction, Pubkey, Result};

use crate::find_pda;
use crate::idl::raydium_clmm::{self as program, accounts, client, types};
use crate::token::{self, MintInfo, TransferFees, TOKEN_2022_PROGRAM, TOKEN_PROGRAM, WSOL_MINT};
use crate::{bps_down, bps_up};
use vendor::states as vs;
use vendor::swap::{swap_internal, TickArrays};
use vendor::{liquidity_math, tick_math};

pub use accounts::{AmmConfig, PersonalPositionState, PoolState};

pub const PROGRAM_ID: Pubkey = program::ID;
pub const PROGRAM_NAME: &str = "Raydium CLMM";
pub const METADATA_PROGRAM: Pubkey =
    Pubkey::from_str_const("metaqbxxUerdq28cj1RbAWkYQm3ybzjb6a8bt518x1s");

const TICK_ARRAY_SEED: &[u8] = b"tick_array";
const POSITION_SEED: &[u8] = b"position";
const BITMAP_SEED: &[u8] = b"pool_tick_array_bitmap_extension";

/// The instructions this module builds, by name and discriminator.
pub fn discriminators() -> Vec<(&'static str, &'static [u8])> {
    use anchor_lang::Discriminator;
    use client::args as a;
    vec![
        ("swap_v2", a::SwapV2::DISCRIMINATOR),
        ("open_position_v2", a::OpenPositionV2::DISCRIMINATOR),
        (
            "open_position_with_token22_nft",
            a::OpenPositionWithToken22Nft::DISCRIMINATOR,
        ),
        (
            "increase_liquidity_v2",
            a::IncreaseLiquidityV2::DISCRIMINATOR,
        ),
        (
            "decrease_liquidity_v2",
            a::DecreaseLiquidityV2::DISCRIMINATOR,
        ),
        ("close_position", a::ClosePosition::DISCRIMINATOR),
    ]
}

// ── addresses ────────────────────────────────────────────────────────────

pub fn tick_array_address(pool: &Pubkey, start_index: i32) -> Pubkey {
    find_pda(
        &[TICK_ARRAY_SEED, pool.as_ref(), &start_index.to_be_bytes()],
        &PROGRAM_ID,
    )
}

pub fn personal_position_address(nft_mint: &Pubkey) -> Pubkey {
    find_pda(&[POSITION_SEED, nft_mint.as_ref()], &PROGRAM_ID)
}

/// The deprecated protocol-position account the position instructions
/// still name (the program no longer checks it): Raydium's SDK derives it
/// with little-endian ticks, and so does this, so builds match the SDK's.
pub fn protocol_position_address(pool: &Pubkey, tick_lower: i32, tick_upper: i32) -> Pubkey {
    find_pda(
        &[
            POSITION_SEED,
            pool.as_ref(),
            &tick_lower.to_le_bytes(),
            &tick_upper.to_le_bytes(),
        ],
        &PROGRAM_ID,
    )
}

pub fn bitmap_extension_address(pool: &Pubkey) -> Pubkey {
    find_pda(&[BITMAP_SEED, pool.as_ref()], &PROGRAM_ID)
}

pub fn metadata_address(mint: &Pubkey) -> Pubkey {
    find_pda(
        &[b"metadata", METADATA_PROGRAM.as_ref(), mint.as_ref()],
        &METADATA_PROGRAM,
    )
}

/// The start index of the tick array holding `tick`: the vendored
/// `get_array_start_index`, in checked arithmetic, for a tick within
/// [`tick_math::MIN_TICK`]..=[`tick_math::MAX_TICK`] and a nonzero spacing
/// (the vendored one wraps around at the ends of `i32`).
pub fn tick_array_start(tick: i32, tick_spacing: u16) -> Result<i32> {
    if !(tick_math::MIN_TICK..=tick_math::MAX_TICK).contains(&tick) {
        return Err(Error::new(format!(
            "tick {tick} is outside {}..={}",
            tick_math::MIN_TICK,
            tick_math::MAX_TICK
        )));
    }
    if tick_spacing == 0 {
        return Err(Error::new("a tick spacing of 0"));
    }
    let per_array = i64::from(vs::TICK_ARRAY_SIZE) * i64::from(tick_spacing);
    let start = i64::from(tick).div_euclid(per_array) * per_array;
    i32::try_from(start)
        .map_err(|_| Error::new(format!("tick {tick}'s array start {start} is not an i32")))
}

// ── reads ────────────────────────────────────────────────────────────────

fn read<T: AccountDeserialize>(data: &[u8], what: &str) -> Result<T> {
    T::try_deserialize(&mut &data[..])
        .map_err(|e| Error::new(format!("not a CLMM {what} account: {e}")))
}

pub fn read_pool(data: &[u8]) -> Result<PoolState> {
    read(data, "pool")
}

pub fn read_config(data: &[u8]) -> Result<AmmConfig> {
    read(data, "amm config")
}

pub fn read_position(data: &[u8]) -> Result<PersonalPositionState> {
    read(data, "personal position")
}

fn tick(t: &types::TickState) -> vs::TickState {
    vs::TickState {
        tick: t.tick,
        liquidity_net: t.liquidity_net,
        liquidity_gross: t.liquidity_gross,
        fee_growth_outside_0_x64: t.fee_growth_outside_0_x64,
        fee_growth_outside_1_x64: t.fee_growth_outside_1_x64,
        order_phase: t.order_phase,
        orders_amount: t.orders_amount,
        part_filled_orders_remaining: t.part_filled_orders_remaining,
        unfilled_ratio_x64: t.unfilled_ratio_x64,
    }
}

/// A tick-array account of `pool`: `(start index, the array)`.
pub fn read_tick_array(pool: &Pubkey, data: &[u8]) -> Result<vs::TickArrayState> {
    let a: accounts::TickArrayState = read(data, "tick array")?;
    let owner_pool = a.pool_id;
    if owner_pool != *pool {
        return Err(Error::new(format!(
            "tick array {} belongs to pool {owner_pool}, not {pool}",
            { a.start_tick_index }
        )));
    }
    let ticks = a.ticks;
    Ok(vs::TickArrayState {
        start_tick_index: a.start_tick_index,
        ticks: ticks.map(|t| tick(&t)),
        initialized_tick_count: a.initialized_tick_count,
    })
}

pub fn read_bitmap_extension(pool: &Pubkey, data: &[u8]) -> Result<vs::TickArrayBitmapExtension> {
    let e: accounts::TickArrayBitmapExtension = read(data, "tick-array bitmap extension")?;
    let owner_pool = e.pool_id;
    if owner_pool != *pool {
        return Err(Error::new(format!(
            "the bitmap extension belongs to pool {owner_pool}, not {pool}"
        )));
    }
    Ok(vs::TickArrayBitmapExtension {
        positive_tick_array_bitmap: e.positive_tick_array_bitmap,
        negative_tick_array_bitmap: e.negative_tick_array_bitmap,
    })
}

fn vendor_pool(s: &PoolState) -> vs::PoolState {
    let d = s.dynamic_fee_info;
    vs::PoolState {
        tick_spacing: s.tick_spacing,
        liquidity: s.liquidity,
        sqrt_price_x64: s.sqrt_price_x64,
        tick_current: s.tick_current,
        status: s.status,
        fee_on: s.fee_on,
        tick_array_bitmap: s.tick_array_bitmap,
        open_time: s.open_time,
        dynamic_fee_info: vs::DynamicFeeInfo {
            filter_period: d.filter_period,
            decay_period: d.decay_period,
            reduction_factor: d.reduction_factor,
            dynamic_fee_control: d.dynamic_fee_control,
            max_volatility_accumulator: d.max_volatility_accumulator,
            tick_spacing_index_reference: d.tick_spacing_index_reference,
            volatility_reference: d.volatility_reference,
            volatility_accumulator: d.volatility_accumulator,
            last_update_timestamp: d.last_update_timestamp,
        },
    }
}

fn vendor_err(e: vendor::ErrorCode) -> Error {
    Error::new(e.to_string())
}

/// One range of a pool's liquidity, between two neighbouring initialized
/// ticks: what it holds of each token, raw.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct LiquidityRange {
    pub tick_lower: i32,
    pub tick_upper: i32,
    pub amount_0: u64,
    pub amount_1: u64,
}

fn delta_0(lower: i32, upper_sqrt: u128, lower_sqrt: Option<u128>, liquidity: u128) -> Result<u64> {
    let a = match lower_sqrt {
        Some(s) => s,
        None => tick_math::get_sqrt_price_at_tick(lower).map_err(vendor_err)?,
    };
    liquidity_math::get_delta_amount_0_unsigned(a, upper_sqrt, liquidity, false).map_err(vendor_err)
}

/// The pool's liquidity range by range around its current price, lowest
/// first, from the initialized ticks of the tick arrays read (any order; a
/// range past the last one read is not known and not listed). The range the
/// price sits in holds token 1 below the price and token 0 above it; every
/// range above holds only token 0 and every range below only token 1.
pub fn pool_liquidity_ranges(
    state: &PoolState,
    arrays: &[vs::TickArrayState],
) -> Result<Vec<LiquidityRange>> {
    liquidity_ranges(
        state.tick_current,
        state.sqrt_price_x64,
        state.liquidity,
        arrays,
    )
}

/// `pool_liquidity_ranges` from the pool's current tick, price and
/// active liquidity.
pub fn liquidity_ranges(
    current: i32,
    sqrt_now: u128,
    active: u128,
    arrays: &[vs::TickArrayState],
) -> Result<Vec<LiquidityRange>> {
    let mut ticks: Vec<vs::TickState> = arrays
        .iter()
        .flat_map(|a| a.ticks.iter().copied())
        .filter(|t| t.liquidity_gross > 0)
        .collect();
    ticks.sort_by_key(|t| t.tick);
    ticks.dedup_by_key(|t| t.tick);
    let (below, above): (Vec<vs::TickState>, Vec<vs::TickState>) =
        ticks.iter().partition(|t| t.tick <= current);

    let signed = |l: i128, what: i32| -> Result<u128> {
        u128::try_from(l)
            .map_err(|_| Error::new(format!("the liquidity at tick {what} is negative")))
    };
    // Upward: each range from the price (then each tick) to the next tick up.
    let mut up = Vec::new();
    let (mut from, mut from_sqrt, mut liquidity) = (current, Some(sqrt_now), active);
    for t in &above {
        let upper_sqrt = tick_math::get_sqrt_price_at_tick(t.tick).map_err(vendor_err)?;
        up.push((
            from,
            t.tick,
            delta_0(from, upper_sqrt, from_sqrt, liquidity)?,
        ));
        liquidity = signed(
            i128::try_from(liquidity).map_err(|_| Error::new("liquidity overflows"))?
                + t.liquidity_net,
            t.tick,
        )?;
        (from, from_sqrt) = (t.tick, None);
    }
    // Downward: each range from the next tick down to the price (then each tick).
    let mut down = Vec::new();
    let (mut to, mut to_sqrt, mut liquidity) = (current, sqrt_now, active);
    for t in below.iter().rev() {
        let lower_sqrt = tick_math::get_sqrt_price_at_tick(t.tick).map_err(vendor_err)?;
        let amount =
            liquidity_math::get_delta_amount_1_unsigned(lower_sqrt, to_sqrt, liquidity, false)
                .map_err(vendor_err)?;
        down.push((t.tick, to, amount));
        liquidity = signed(
            i128::try_from(liquidity).map_err(|_| Error::new("liquidity overflows"))?
                - t.liquidity_net,
            t.tick,
        )?;
        (to, to_sqrt) = (t.tick, lower_sqrt);
    }
    // The range the price sits in is the first of each walk, joined.
    let mut out: Vec<LiquidityRange> = down
        .iter()
        .skip(1)
        .rev()
        .map(|&(l, u, a1)| LiquidityRange {
            tick_lower: l,
            tick_upper: u,
            amount_0: 0,
            amount_1: a1,
        })
        .collect();
    let first_down = down.first().copied();
    let first_up = up.first().copied();
    match (first_down, first_up) {
        (Some((l, _, a1)), Some((_, u, a0))) => out.push(LiquidityRange {
            tick_lower: l,
            tick_upper: u,
            amount_0: a0,
            amount_1: a1,
        }),
        (Some((l, u, a1)), None) => out.push(LiquidityRange {
            tick_lower: l,
            tick_upper: u,
            amount_0: 0,
            amount_1: a1,
        }),
        (None, Some((l, u, a0))) => out.push(LiquidityRange {
            tick_lower: l,
            tick_upper: u,
            amount_0: a0,
            amount_1: 0,
        }),
        (None, None) => {}
    }
    out.extend(up.iter().skip(1).map(|&(l, u, a0)| LiquidityRange {
        tick_lower: l,
        tick_upper: u,
        amount_0: a0,
        amount_1: 0,
    }));
    Ok(out)
}

/// The reward vaults a pool pays out of: `(vault, mint)` of each initialized one.
pub fn rewards(state: &PoolState) -> Vec<(Pubkey, Pubkey)> {
    let infos = state.reward_infos;
    infos
        .iter()
        .filter(|r| r.token_mint != Pubkey::default())
        .map(|r| (r.token_vault, r.token_mint))
        .collect()
}

// ── a pool, read ─────────────────────────────────────────────────────────

/// A pool as a quote needs it.
pub struct Pool {
    pub address: Pubkey,
    pub state: PoolState,
    pub config: AmmConfig,
    pub mint_0: MintInfo,
    pub mint_1: MintInfo,
    /// The bitmap extension, when the pool has one.
    pub extension: Option<vs::TickArrayBitmapExtension>,
    /// Tick arrays read so far, by start index.
    pub tick_arrays: BTreeMap<i32, vs::TickArrayState>,
}

/// A swap as the program would settle it. `amount_in` is what leaves the
/// wallet and `amount_out` what arrives, transfer fees included; `limit` is
/// the minimum out (base input) or maximum in (base output).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SwapQuote {
    pub base_input: bool,
    pub amount_in: u64,
    pub amount_out: u64,
    pub limit: u64,
    pub trade_fee: u64,
    pub input_transfer_fee: u64,
    pub output_transfer_fee: u64,
    pub sqrt_price_after_x64: u128,
    pub tick_after: i32,
    /// The tick arrays the swap walks, in order: the instruction's remaining accounts.
    pub tick_arrays: Vec<i32>,
}

/// What a position deposit takes: `base_is_0` names the side whose amount
/// fixes the liquidity (the instruction's `base_flag`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DepositQuote {
    pub base_is_0: bool,
    pub liquidity: u128,
    pub amount_0: u64,
    pub amount_1: u64,
    pub max_0: u64,
    pub max_1: u64,
}

/// What a withdrawal of `liquidity` returns (after transfer fees), the least
/// the build accepts, and the fees the position has earned.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WithdrawQuote {
    pub liquidity: u128,
    pub amount_0: u64,
    pub amount_1: u64,
    pub min_0: u64,
    pub min_1: u64,
    pub fees_0: u64,
    pub fees_1: u64,
}

/// The marker in the error of a walk that ran out of tick arrays.
pub const NEEDS_TICK_ARRAY: &str = "needs tick array";

impl Pool {
    fn vendor(&self) -> vs::PoolState {
        vendor_pool(&self.state)
    }

    /// Up to `count` initialized tick arrays a swap `zero_for_one` would
    /// walk, starting with the one it starts in.
    pub fn swap_tick_arrays(&self, zero_for_one: bool, count: usize) -> Result<Vec<i32>> {
        let pool = self.vendor();
        let (_, first) = pool
            .get_first_initialized_tick_array(&self.extension, zero_for_one)
            .map_err(vendor_err)?;
        let mut out = vec![first];
        let mut last = first;
        while out.len() < count {
            match pool
                .next_initialized_tick_array_start_index(&self.extension, last, zero_for_one)
                .map_err(vendor_err)?
            {
                Some(next) => {
                    out.push(next);
                    last = next;
                }
                None => break,
            }
        }
        Ok(out)
    }

    /// The tick arrays a swap lists: the ones it walks, with slack for a
    /// price that moves before it lands — up to two initialized arrays the
    /// other way from the current one first (the program skips arrays before
    /// the one it starts in) and the next one the swap's way last, as
    /// Raydium's SDK lists them.
    fn swap_accounts(&self, walked: Vec<i32>, zero_for_one: bool) -> Result<Vec<i32>> {
        let pool = self.vendor();
        let mut behind = Vec::new();
        let (_, first) = pool
            .get_first_initialized_tick_array(&self.extension, !zero_for_one)
            .map_err(vendor_err)?;
        behind.push(first);
        if let Some(next) = pool
            .next_initialized_tick_array_start_index(&self.extension, first, !zero_for_one)
            .map_err(vendor_err)?
        {
            behind.push(next);
        }
        let mut out: Vec<i32> = behind
            .into_iter()
            .filter(|start| walked.first() != Some(start))
            .collect();
        let last = walked.last().copied();
        out.extend(walked);
        if let Some(last) = last {
            if let Some(next) = pool
                .next_initialized_tick_array_start_index(&self.extension, last, zero_for_one)
                .map_err(vendor_err)?
            {
                out.push(next);
            }
        }
        Ok(out)
    }

    fn zero_for_one(&self, input_mint: &Pubkey) -> Result<bool> {
        let (m0, m1) = (self.state.token_mint_0, self.state.token_mint_1);
        if *input_mint == m0 {
            Ok(true)
        } else if *input_mint == m1 {
            Ok(false)
        } else {
            Err(Error::new(format!(
                "{input_mint} is neither of the pool's mints"
            )))
        }
    }

    /// A swap of `amount` of `input_mint` (`base_input`) or for `amount` of
    /// the other mint, as `swap_v2` settles it at unix time `now`. Errors
    /// with [`NEEDS_TICK_ARRAY`] and the start index when it walks past the
    /// tick arrays read.
    pub fn quote_swap(
        &self,
        input_mint: &Pubkey,
        base_input: bool,
        amount: u64,
        slippage_bps: u16,
        now: u64,
    ) -> Result<SwapQuote> {
        let zero_for_one = self.zero_for_one(input_mint)?;
        let open_time = self.state.open_time;
        if now <= open_time {
            return Err(Error::new(format!(
                "the pool opens for swaps at {open_time}"
            )));
        }
        let (mint_in, mint_out) = if zero_for_one {
            (&self.mint_0, &self.mint_1)
        } else {
            (&self.mint_1, &self.mint_0)
        };
        let (specified, fee_on_specified) = if base_input {
            let fee = mint_in.fee_on(amount)?;
            (amount - fee, fee)
        } else {
            let fee = mint_out.inverse_fee_on(amount)?;
            let with_fee = amount
                .checked_add(fee)
                .ok_or_else(|| Error::new("the amount with its transfer fee overflows"))?;
            (with_fee, fee)
        };
        if specified == 0 {
            return Err(Error::new("nothing is left to swap after the transfer fee"));
        }
        let limit_price = if zero_for_one {
            tick_math::MIN_SQRT_PRICE_X64 + 1
        } else {
            tick_math::MAX_SQRT_PRICE_X64 - 1
        };
        let mut arrays = TickArrays {
            arrays: self.tick_arrays.clone(),
            missing: None,
        };
        let pool = self.vendor();
        let result = swap_internal(
            self.config.trade_fee_rate,
            self.config.protocol_fee_rate,
            self.config.fund_fee_rate,
            &pool,
            &mut arrays,
            &self.extension,
            specified,
            limit_price,
            zero_for_one,
            base_input,
            u32::try_from(now).map_err(|_| Error::new("the time overflows u32"))?,
        );
        let r = match (result, arrays.missing) {
            (Ok(r), _) => r,
            (Err(_), Some(start)) => {
                return Err(Error::new(format!("{NEEDS_TICK_ARRAY} {start}")));
            }
            (Err(vendor::ErrorCode::LiquidityInsufficient), None) => {
                return Err(Error::new(format!(
                    "the pool cannot fill {amount}: it runs out of liquidity"
                )));
            }
            (Err(e), None) => return Err(vendor_err(e)),
        };
        if r.amount_0 == 0 || r.amount_1 == 0 {
            return Err(Error::new("the swap is too small to move either token"));
        }
        let (swap_in, swap_out) = if zero_for_one {
            (r.amount_0, r.amount_1)
        } else {
            (r.amount_1, r.amount_0)
        };
        // Without a price limit the program refuses a partial fill.
        let filled = if base_input { swap_in } else { swap_out };
        if filled != specified {
            return Err(Error::new(format!(
                "the pool fills only {filled} of {specified}: it runs out of liquidity"
            )));
        }
        let input_transfer_fee = if base_input {
            fee_on_specified
        } else {
            mint_in.inverse_fee_on(swap_in)?
        };
        let output_transfer_fee = mint_out.fee_on(swap_out)?;
        let amount_in = swap_in
            .checked_add(if base_input { 0 } else { input_transfer_fee })
            .ok_or_else(|| Error::new("the input with its transfer fee overflows"))?;
        let amount_in = if base_input { amount } else { amount_in };
        let amount_out = swap_out
            .checked_sub(output_transfer_fee)
            .ok_or_else(|| Error::new("the output transfer fee exceeds the output"))?;
        Ok(SwapQuote {
            base_input,
            amount_in,
            amount_out,
            limit: if base_input {
                bps_down(amount_out, slippage_bps)?
            } else {
                bps_up(amount_in, slippage_bps)?
            },
            trade_fee: r.trade_fee_0.max(r.trade_fee_1),
            input_transfer_fee,
            output_transfer_fee,
            sqrt_price_after_x64: r.sqrt_price_x64,
            tick_after: r.tick,
            tick_arrays: self.swap_accounts(r.tick_arrays, zero_for_one)?,
        })
    }

    /// A deposit into `[tick_lower, tick_upper]` of at most `amount_0`
    /// and/or `amount_1` (what may leave the wallet). A range beside the
    /// price takes only the one token it holds; with both, the side that
    /// buys less liquidity fixes it (as the SDK picks). The instruction
    /// recomputes the liquidity from that side's amount when it lands, so
    /// the other side's maximum is what it costs at the edge of the
    /// `slippage_bps` price band (not the amount plus slippage, which a
    /// narrow range outgrows at the smallest price move), and at most what
    /// was given.
    pub fn quote_deposit(
        &self,
        tick_lower: i32,
        tick_upper: i32,
        amount_0: Option<u64>,
        amount_1: Option<u64>,
        slippage_bps: u16,
    ) -> Result<DepositQuote> {
        check_range(tick_lower, tick_upper, self.state.tick_spacing)?;
        let tick = self.state.tick_current;
        let sqrt_price = self.state.sqrt_price_x64;
        let sqrt_lower = tick_math::get_sqrt_price_at_tick(tick_lower).map_err(vendor_err)?;
        let sqrt_upper = tick_math::get_sqrt_price_at_tick(tick_upper).map_err(vendor_err)?;
        let net_0 = |a: u64| -> Result<u64> { Ok(a - self.mint_0.fee_on(a)?) };
        let net_1 = |a: u64| -> Result<u64> { Ok(a - self.mint_1.fee_on(a)?) };
        let liquidity_0 = |sqrt: u128, a: u64| -> Result<u128> {
            liquidity_math::get_liquidity_from_single_amount_0(
                sqrt,
                sqrt_lower,
                sqrt_upper,
                net_0(a)?,
            )
            .map_err(vendor_err)
        };
        let liquidity_1 = |sqrt: u128, a: u64| -> Result<u128> {
            liquidity_math::get_liquidity_from_single_amount_1(
                sqrt,
                sqrt_lower,
                sqrt_upper,
                net_1(a)?,
            )
            .map_err(vendor_err)
        };
        let base_is_0 = if tick < tick_lower {
            if amount_0.is_none() {
                return Err(Error::new(
                    "the range is above the price: it takes only the base token (token 0)",
                ));
            }
            true
        } else if tick >= tick_upper {
            if amount_1.is_none() {
                return Err(Error::new(
                    "the range is below the price: it takes only the quote token (token 1)",
                ));
            }
            false
        } else {
            match (amount_0, amount_1) {
                (None, None) => {
                    return Err(Error::new("a deposit names an amount of either token"))
                }
                (Some(_), None) => true,
                (None, Some(_)) => false,
                (Some(a), Some(b)) => liquidity_0(sqrt_price, a)? < liquidity_1(sqrt_price, b)?,
            }
        };
        let liquidity = match (base_is_0, amount_0, amount_1) {
            (true, Some(a), _) => liquidity_0(sqrt_price, a)?,
            (false, _, Some(b)) => liquidity_1(sqrt_price, b)?,
            _ => return Err(Error::new("a deposit names an amount of either token")),
        };
        if liquidity == 0 {
            return Err(Error::new("the deposit is too small to buy any liquidity"));
        }
        let (need_0, need_1) = liquidity_math::get_delta_amounts_signed(
            tick,
            sqrt_price,
            tick_lower,
            tick_upper,
            i128::try_from(liquidity).map_err(|_| Error::new("the liquidity overflows"))?,
        )
        .map_err(vendor_err)?;
        let with_fee = |need: u64, mint: &MintInfo| -> Result<u64> {
            if need == 0 {
                Ok(0)
            } else {
                Ok(need + mint.inverse_fee_on(need)?)
            }
        };
        let in_0 = with_fee(need_0, &self.mint_0)?;
        let in_1 = with_fee(need_1, &self.mint_1)?;
        let (lo, hi) = sqrt_band(sqrt_price, slippage_bps)?;
        // The other side at the band's edge that makes it dearest: a higher
        // price for a token-0 base, a lower one for a token-1 base.
        let cap = |need: u64, edge: u64, given: Option<u64>| -> u64 {
            let most = edge.max(need);
            given.map_or(most, |g| most.min(g).max(need))
        };
        let (max_0, max_1) = if base_is_0 {
            let base = amount_0.unwrap_or(in_0);
            let l = liquidity_0(hi, base)?;
            let edge = amounts_at(hi, sqrt_lower, sqrt_upper, l, true)?.1;
            (base, cap(in_1, with_fee(edge, &self.mint_1)?, amount_1))
        } else {
            let base = amount_1.unwrap_or(in_1);
            let l = liquidity_1(lo, base)?;
            let edge = amounts_at(lo, sqrt_lower, sqrt_upper, l, true)?.0;
            (cap(in_0, with_fee(edge, &self.mint_0)?, amount_0), base)
        };
        Ok(DepositQuote {
            base_is_0,
            liquidity,
            amount_0: in_0,
            amount_1: in_1,
            max_0,
            max_1,
        })
    }

    /// Withdrawing `liquidity` from `position` (whose range ticks are in
    /// `lower`/`upper`): what arrives of each token after transfer fees, the
    /// least the build accepts, and the fees the position has earned.
    pub fn quote_withdraw(
        &self,
        position: &PersonalPositionState,
        lower: &vs::TickState,
        upper: &vs::TickState,
        liquidity: u128,
        slippage_bps: u16,
    ) -> Result<WithdrawQuote> {
        let held = position.liquidity;
        if liquidity > held {
            return Err(Error::new(format!(
                "the position holds {held} liquidity; {liquidity} cannot be withdrawn"
            )));
        }
        let (out_0, out_1) = if liquidity == 0 {
            (0, 0)
        } else {
            liquidity_math::get_delta_amounts_signed(
                self.state.tick_current,
                self.state.sqrt_price_x64,
                position.tick_lower_index,
                position.tick_upper_index,
                -i128::try_from(liquidity).map_err(|_| Error::new("the liquidity overflows"))?,
            )
            .map_err(vendor_err)?
        };
        let (fees_0, fees_1) = self.fees_owed(position, lower, upper)?;
        let got_0 = out_0 - self.mint_0.fee_on(out_0)?;
        let got_1 = out_1 - self.mint_1.fee_on(out_1)?;
        // The least of each token the withdrawal returns anywhere in the
        // `slippage_bps` price band: token 0 at its top, token 1 at its
        // bottom (a narrow range's split moves far more than the price).
        let (lo, hi) = sqrt_band(self.state.sqrt_price_x64, slippage_bps)?;
        let sqrt_lower =
            tick_math::get_sqrt_price_at_tick(position.tick_lower_index).map_err(vendor_err)?;
        let sqrt_upper =
            tick_math::get_sqrt_price_at_tick(position.tick_upper_index).map_err(vendor_err)?;
        let least_0 = amounts_at(hi, sqrt_lower, sqrt_upper, liquidity, false)?
            .0
            .min(out_0);
        let least_1 = amounts_at(lo, sqrt_lower, sqrt_upper, liquidity, false)?
            .1
            .min(out_1);
        Ok(WithdrawQuote {
            liquidity,
            amount_0: got_0,
            amount_1: got_1,
            min_0: least_0 - self.mint_0.fee_on(least_0)?,
            min_1: least_1 - self.mint_1.fee_on(least_1)?,
            fees_0,
            fees_1,
        })
    }

    /// The trading fees `position` has earned and not collected.
    pub fn fees_owed(
        &self,
        position: &PersonalPositionState,
        lower: &vs::TickState,
        upper: &vs::TickState,
    ) -> Result<(u64, u64)> {
        let (inside_0, inside_1) = vs::get_fee_growth_inside(
            lower,
            upper,
            self.state.tick_current,
            self.state.fee_growth_global_0_x64,
            self.state.fee_growth_global_1_x64,
        );
        let fees_0 = vs::calculate_latest_token_fees(
            position.token_fees_owed_0,
            position.fee_growth_inside_0_last_x64,
            inside_0,
            position.liquidity,
        )
        .map_err(vendor_err)?;
        let fees_1 = vs::calculate_latest_token_fees(
            position.token_fees_owed_1,
            position.fee_growth_inside_1_last_x64,
            inside_1,
            position.liquidity,
        )
        .map_err(vendor_err)?;
        Ok((fees_0, fees_1))
    }

    /// The tick state of `tick` in the arrays read.
    pub fn tick(&self, tick: i32) -> Result<vs::TickState> {
        let spacing = self.state.tick_spacing;
        let start = tick_array_start(tick, spacing)?;
        let array = self
            .tick_arrays
            .get(&start)
            .ok_or_else(|| Error::new(format!("{NEEDS_TICK_ARRAY} {start}")))?;
        let offset = usize::try_from((tick - start) / i32::from(spacing))
            .map_err(|_| Error::new(format!("tick {tick} is not in array {start}")))?;
        array
            .ticks
            .get(offset)
            .copied()
            .ok_or_else(|| Error::new(format!("tick {tick} is not in array {start}")))
    }

    /// Whether a range's tick arrays sit beyond the pool's own bitmap, so
    /// the bitmap extension must be passed.
    pub fn needs_extension(&self, tick_lower: i32, tick_upper: i32) -> Result<bool> {
        let spacing = self.state.tick_spacing;
        Ok(self.vendor().is_overflow_default_tickarray_bitmap(vec![
            tick_array_start(tick_lower, spacing)?,
            tick_array_start(tick_upper, spacing)?,
        ]))
    }
}

/// The sqrt prices `bps` below and above `sqrt_price_x64` in price terms
/// (`sqrt(1 ± bps)`): the band a slippage allowance lets the price move in.
fn sqrt_band(sqrt_price_x64: u128, bps: u16) -> Result<(u128, u128)> {
    use vendor::big_num::U256;
    if bps >= 10_000 {
        return Err(Error::new(format!("{bps} bps is not a slippage")));
    }
    let factor = |numerator: u64| -> U256 {
        ((U256::from(numerator) << 128) / U256::from(10_000u64)).integer_sqrt()
    };
    let scale = |f: U256| -> u128 {
        let v = (U256::from(sqrt_price_x64) * f) >> 64;
        if v > U256::from(tick_math::MAX_SQRT_PRICE_X64) {
            tick_math::MAX_SQRT_PRICE_X64
        } else {
            v.as_u128()
        }
    };
    let lo = scale(factor(10_000 - u64::from(bps))).max(tick_math::MIN_SQRT_PRICE_X64);
    let hi = scale(factor(10_000 + u64::from(bps)));
    Ok((lo, hi))
}

/// What `liquidity` over `[sqrt_lower, sqrt_upper]` holds of each token when
/// the price is `sqrt_price`.
fn amounts_at(
    sqrt_price: u128,
    sqrt_lower: u128,
    sqrt_upper: u128,
    liquidity: u128,
    round_up: bool,
) -> Result<(u64, u64)> {
    let d0 = |a, b| liquidity_math::get_delta_amount_0_unsigned(a, b, liquidity, round_up);
    let d1 = |a, b| liquidity_math::get_delta_amount_1_unsigned(a, b, liquidity, round_up);
    if sqrt_price <= sqrt_lower {
        Ok((d0(sqrt_lower, sqrt_upper).map_err(vendor_err)?, 0))
    } else if sqrt_price < sqrt_upper {
        Ok((
            d0(sqrt_price, sqrt_upper).map_err(vendor_err)?,
            d1(sqrt_lower, sqrt_price).map_err(vendor_err)?,
        ))
    } else {
        Ok((0, d1(sqrt_lower, sqrt_upper).map_err(vendor_err)?))
    }
}

fn check_range(tick_lower: i32, tick_upper: i32, tick_spacing: u16) -> Result<()> {
    let spacing = i32::from(tick_spacing);
    if tick_lower >= tick_upper {
        return Err(Error::new(format!(
            "the lower tick {tick_lower} is not below the upper {tick_upper}"
        )));
    }
    if tick_lower % spacing != 0 || tick_upper % spacing != 0 {
        return Err(Error::new(format!(
            "ticks {tick_lower} and {tick_upper} are not multiples of the spacing {spacing}"
        )));
    }
    if tick_lower < tick_math::MIN_TICK || tick_upper > tick_math::MAX_TICK {
        return Err(Error::new("the range is outside the pool's ticks"));
    }
    Ok(())
}

/// The tick at `sqrt_price_x64` (Q64.64), rounded onto `tick_spacing` away
/// from zero, as the SDK maps a price to a range bound.
pub fn tick_for_sqrt_price(sqrt_price_x64: u128, tick_spacing: u16) -> Result<i32> {
    let t = tick_math::get_tick_at_sqrt_price(sqrt_price_x64).map_err(vendor_err)?;
    let s = i32::from(tick_spacing);
    Ok(if t < 0 {
        t.div_euclid(s) * s
    } else {
        (t + s - 1).div_euclid(s) * s
    })
}

/// The sqrt price (Q64.64) at `tick`.
pub fn sqrt_price_at_tick(tick: i32) -> Result<u128> {
    tick_math::get_sqrt_price_at_tick(tick).map_err(vendor_err)
}

// ── builds ───────────────────────────────────────────────────────────────

/// The pool's two mints with their token programs.
pub struct Mints {
    pub program_0: Pubkey,
    pub program_1: Pubkey,
}

/// A swap on `pool` for `owner`: `input_mint` in, the other out (see
/// `cpmm::build_swap` for `base_input`, `amount` and `limit`), walking
/// `tick_arrays` in order; `extension` when the pool has a bitmap extension.
#[allow(clippy::too_many_arguments)]
pub fn build_swap(
    pool: &Pubkey,
    state: &PoolState,
    mints: &Mints,
    owner: &Pubkey,
    input_mint: &Pubkey,
    base_input: bool,
    amount: u64,
    limit: u64,
    tick_arrays: &[i32],
    extension: bool,
) -> Result<Vec<Instruction>> {
    let (m0, m1) = (state.token_mint_0, state.token_mint_1);
    let (input_vault, output_vault, output_mint, input_program, output_program) =
        if *input_mint == m0 {
            (
                state.token_vault_0,
                state.token_vault_1,
                m1,
                mints.program_0,
                mints.program_1,
            )
        } else if *input_mint == m1 {
            (
                state.token_vault_1,
                state.token_vault_0,
                m0,
                mints.program_1,
                mints.program_0,
            )
        } else {
            return Err(Error::new(format!(
                "{input_mint} is neither of pool {pool}'s mints"
            )));
        };
    let input_account = token::ata(owner, input_mint, &input_program)?;
    let output_account = token::ata(owner, &output_mint, &output_program)?;
    let mut ixs = Vec::new();
    if *input_mint == WSOL_MINT {
        ixs.push(token::create_ata_idempotent(
            owner,
            owner,
            input_mint,
            &TOKEN_PROGRAM,
        )?);
        ixs.extend(token::wrap_sol(
            owner,
            if base_input { amount } else { limit },
        )?);
    }
    ixs.push(token::create_ata_idempotent(
        owner,
        owner,
        &output_mint,
        &output_program,
    )?);
    let mut accounts = client::accounts::SwapV2 {
        payer: *owner,
        amm_config: state.amm_config,
        pool_state: *pool,
        input_token_account: input_account,
        output_token_account: output_account,
        input_vault,
        output_vault,
        observation_state: state.observation_key,
        token_program: TOKEN_PROGRAM,
        token_program_2022: TOKEN_2022_PROGRAM,
        memo_program: token::MEMO_PROGRAM,
        input_vault_mint: *input_mint,
        output_vault_mint: output_mint,
    }
    .to_account_metas(None);
    if extension {
        accounts.push(AccountMeta::new(bitmap_extension_address(pool), false));
    }
    if tick_arrays.is_empty() {
        return Err(Error::new("a CLMM swap walks at least one tick array"));
    }
    for start in tick_arrays {
        accounts.push(AccountMeta::new(tick_array_address(pool, *start), false));
    }
    ixs.push(Instruction {
        program_id: PROGRAM_ID,
        accounts,
        data: client::args::SwapV2 {
            amount,
            other_amount_threshold: limit,
            sqrt_price_limit_x64: 0,
            is_base_input: base_input,
        }
        .data(),
    });
    if *input_mint == WSOL_MINT || output_mint == WSOL_MINT {
        ixs.push(token::unwrap_sol(owner)?);
    }
    Ok(ixs)
}

fn wrap_for(
    state: &PoolState,
    owner: &Pubkey,
    max_0: u64,
    max_1: u64,
) -> Result<Option<Vec<Instruction>>> {
    let lamports = if state.token_mint_0 == WSOL_MINT {
        max_0
    } else if state.token_mint_1 == WSOL_MINT {
        max_1
    } else {
        return Ok(None);
    };
    let mut ixs = vec![token::create_ata_idempotent(
        owner,
        owner,
        &WSOL_MINT,
        &TOKEN_PROGRAM,
    )?];
    ixs.extend(token::wrap_sol(owner, lamports)?);
    Ok(Some(ixs))
}

/// A new position over `[tick_lower, tick_upper]` for `owner`, its NFT
/// minted to `nft_mint` (a new keypair that signs): under Token-2022
/// (`nft_2022`, no Metaplex metadata) or SPL Token with metadata. `deposit` names the base side and the maxima.
#[allow(clippy::too_many_arguments)]
pub fn build_open_position(
    pool: &Pubkey,
    state: &PoolState,
    mints: &Mints,
    owner: &Pubkey,
    nft_mint: &Pubkey,
    nft_2022: bool,
    tick_lower: i32,
    tick_upper: i32,
    deposit: &DepositQuote,
    extension: bool,
) -> Result<Vec<Instruction>> {
    let spacing = state.tick_spacing;
    check_range(tick_lower, tick_upper, spacing)?;
    let lower_start = tick_array_start(tick_lower, spacing)?;
    let upper_start = tick_array_start(tick_upper, spacing)?;
    let nft_program = if nft_2022 {
        TOKEN_2022_PROGRAM
    } else {
        TOKEN_PROGRAM
    };
    let mut ixs = wrap_for(state, owner, deposit.max_0, deposit.max_1)?.unwrap_or_default();
    let common = (
        token::ata(owner, nft_mint, &nft_program)?,
        protocol_position_address(pool, tick_lower, tick_upper),
        tick_array_address(pool, lower_start),
        tick_array_address(pool, upper_start),
        personal_position_address(nft_mint),
        token::ata(owner, &state.token_mint_0, &mints.program_0)?,
        token::ata(owner, &state.token_mint_1, &mints.program_1)?,
    );
    let args = (
        tick_lower,
        tick_upper,
        lower_start,
        upper_start,
        deposit.max_0,
        deposit.max_1,
        Some(deposit.base_is_0),
    );
    let (mut accounts, data) = if nft_2022 {
        (
            client::accounts::OpenPositionWithToken22Nft {
                payer: *owner,
                position_nft_owner: *owner,
                position_nft_mint: *nft_mint,
                position_nft_account: common.0,
                pool_state: *pool,
                protocol_position: common.1,
                tick_array_lower: common.2,
                tick_array_upper: common.3,
                personal_position: common.4,
                token_account_0: common.5,
                token_account_1: common.6,
                token_vault_0: state.token_vault_0,
                token_vault_1: state.token_vault_1,
                rent: token::RENT_SYSVAR,
                system_program: token::SYSTEM_PROGRAM,
                token_program: TOKEN_PROGRAM,
                associated_token_program: token::ATA_PROGRAM,
                token_program_2022: TOKEN_2022_PROGRAM,
                vault_0_mint: state.token_mint_0,
                vault_1_mint: state.token_mint_1,
            }
            .to_account_metas(None),
            client::args::OpenPositionWithToken22Nft {
                tick_lower_index: args.0,
                tick_upper_index: args.1,
                tick_array_lower_start_index: args.2,
                tick_array_upper_start_index: args.3,
                liquidity: 0,
                amount_0_max: args.4,
                amount_1_max: args.5,
                with_metadata: false,
                base_flag: args.6,
            }
            .data(),
        )
    } else {
        (
            client::accounts::OpenPositionV2 {
                payer: *owner,
                position_nft_owner: *owner,
                position_nft_mint: *nft_mint,
                position_nft_account: common.0,
                metadata_account: metadata_address(nft_mint),
                pool_state: *pool,
                protocol_position: common.1,
                tick_array_lower: common.2,
                tick_array_upper: common.3,
                personal_position: common.4,
                token_account_0: common.5,
                token_account_1: common.6,
                token_vault_0: state.token_vault_0,
                token_vault_1: state.token_vault_1,
                rent: token::RENT_SYSVAR,
                system_program: token::SYSTEM_PROGRAM,
                token_program: TOKEN_PROGRAM,
                associated_token_program: token::ATA_PROGRAM,
                metadata_program: METADATA_PROGRAM,
                token_program_2022: TOKEN_2022_PROGRAM,
                vault_0_mint: state.token_mint_0,
                vault_1_mint: state.token_mint_1,
            }
            .to_account_metas(None),
            client::args::OpenPositionV2 {
                tick_lower_index: args.0,
                tick_upper_index: args.1,
                tick_array_lower_start_index: args.2,
                tick_array_upper_start_index: args.3,
                liquidity: 0,
                amount_0_max: args.4,
                amount_1_max: args.5,
                with_metadata: true,
                base_flag: args.6,
            }
            .data(),
        )
    };
    // The new NFT mint signs its own creation.
    for meta in accounts.iter_mut() {
        if meta.pubkey == *nft_mint {
            meta.is_signer = true;
        }
    }
    if extension {
        accounts.push(AccountMeta::new(bitmap_extension_address(pool), false));
    }
    ixs.push(Instruction {
        program_id: PROGRAM_ID,
        accounts,
        data,
    });
    if state.token_mint_0 == WSOL_MINT || state.token_mint_1 == WSOL_MINT {
        ixs.push(token::unwrap_sol(owner)?);
    }
    Ok(ixs)
}

/// A position as its builds name it: its NFT and the token program the NFT
/// lives under, its range and pool.
pub struct Position {
    pub nft_mint: Pubkey,
    pub nft_program: Pubkey,
    pub state: PersonalPositionState,
}

impl Position {
    fn nft_account(&self, owner: &Pubkey) -> Result<Pubkey> {
        token::ata(owner, &self.nft_mint, &self.nft_program)
    }

    fn range(&self) -> (i32, i32) {
        (self.state.tick_lower_index, self.state.tick_upper_index)
    }
}

/// More liquidity in `position`, as `deposit` fixes it.
#[allow(clippy::too_many_arguments)]
pub fn build_increase(
    pool: &Pubkey,
    state: &PoolState,
    mints: &Mints,
    owner: &Pubkey,
    position: &Position,
    deposit: &DepositQuote,
    extension: bool,
) -> Result<Vec<Instruction>> {
    let (lower, upper) = position.range();
    let spacing = state.tick_spacing;
    let mut ixs = wrap_for(state, owner, deposit.max_0, deposit.max_1)?.unwrap_or_default();
    let mut accounts = client::accounts::IncreaseLiquidityV2 {
        nft_owner: *owner,
        nft_account: position.nft_account(owner)?,
        pool_state: *pool,
        protocol_position: protocol_position_address(pool, lower, upper),
        personal_position: personal_position_address(&position.nft_mint),
        tick_array_lower: tick_array_address(pool, tick_array_start(lower, spacing)?),
        tick_array_upper: tick_array_address(pool, tick_array_start(upper, spacing)?),
        token_account_0: token::ata(owner, &state.token_mint_0, &mints.program_0)?,
        token_account_1: token::ata(owner, &state.token_mint_1, &mints.program_1)?,
        token_vault_0: state.token_vault_0,
        token_vault_1: state.token_vault_1,
        token_program: TOKEN_PROGRAM,
        token_program_2022: TOKEN_2022_PROGRAM,
        vault_0_mint: state.token_mint_0,
        vault_1_mint: state.token_mint_1,
    }
    .to_account_metas(None);
    if extension {
        accounts.push(AccountMeta::new(bitmap_extension_address(pool), false));
    }
    ixs.push(Instruction {
        program_id: PROGRAM_ID,
        accounts,
        data: client::args::IncreaseLiquidityV2 {
            liquidity: 0,
            amount_0_max: deposit.max_0,
            amount_1_max: deposit.max_1,
            base_flag: Some(deposit.base_is_0),
        }
        .data(),
    });
    if state.token_mint_0 == WSOL_MINT || state.token_mint_1 == WSOL_MINT {
        ixs.push(token::unwrap_sol(owner)?);
    }
    Ok(ixs)
}

/// Withdraw `liquidity` (0: only collect) from `position`, with its fees and
/// rewards; `close` also burns the NFT and closes the position (all its
/// liquidity must be withdrawn). `reward_programs` are the token programs of
/// the pool's initialized rewards' mints, in order.
#[allow(clippy::too_many_arguments)]
pub fn build_decrease(
    pool: &Pubkey,
    state: &PoolState,
    mints: &Mints,
    owner: &Pubkey,
    position: &Position,
    liquidity: u128,
    min_0: u64,
    min_1: u64,
    reward_programs: &[Pubkey],
    extension: bool,
    close: bool,
) -> Result<Vec<Instruction>> {
    let (lower, upper) = position.range();
    let spacing = state.tick_spacing;
    let rewards = rewards(state);
    if rewards.len() != reward_programs.len() {
        return Err(Error::new(format!(
            "the pool pays {} rewards; {} reward token programs were given",
            rewards.len(),
            reward_programs.len()
        )));
    }
    if close && liquidity != position.state.liquidity {
        return Err(Error::new("closing a position withdraws all its liquidity"));
    }
    let mut ixs = vec![
        token::create_ata_idempotent(owner, owner, &state.token_mint_0, &mints.program_0)?,
        token::create_ata_idempotent(owner, owner, &state.token_mint_1, &mints.program_1)?,
    ];
    let mut remaining = Vec::new();
    if extension {
        remaining.push(AccountMeta::new(bitmap_extension_address(pool), false));
    }
    for ((vault, mint), program) in rewards.iter().zip(reward_programs) {
        let recipient = token::ata(owner, mint, program)?;
        if *mint != state.token_mint_0 && *mint != state.token_mint_1 {
            ixs.push(token::create_ata_idempotent(owner, owner, mint, program)?);
        }
        remaining.push(AccountMeta::new(*vault, false));
        remaining.push(AccountMeta::new(recipient, false));
        remaining.push(AccountMeta::new_readonly(*mint, false));
    }
    let mut accounts = client::accounts::DecreaseLiquidityV2 {
        nft_owner: *owner,
        nft_account: position.nft_account(owner)?,
        personal_position: personal_position_address(&position.nft_mint),
        pool_state: *pool,
        protocol_position: protocol_position_address(pool, lower, upper),
        token_vault_0: state.token_vault_0,
        token_vault_1: state.token_vault_1,
        tick_array_lower: tick_array_address(pool, tick_array_start(lower, spacing)?),
        tick_array_upper: tick_array_address(pool, tick_array_start(upper, spacing)?),
        recipient_token_account_0: token::ata(owner, &state.token_mint_0, &mints.program_0)?,
        recipient_token_account_1: token::ata(owner, &state.token_mint_1, &mints.program_1)?,
        token_program: TOKEN_PROGRAM,
        token_program_2022: TOKEN_2022_PROGRAM,
        memo_program: token::MEMO_PROGRAM,
        vault_0_mint: state.token_mint_0,
        vault_1_mint: state.token_mint_1,
    }
    .to_account_metas(None);
    accounts.extend(remaining);
    ixs.push(Instruction {
        program_id: PROGRAM_ID,
        accounts,
        data: client::args::DecreaseLiquidityV2 {
            liquidity,
            amount_0_min: min_0,
            amount_1_min: min_1,
        }
        .data(),
    });
    if close {
        ixs.push(Instruction {
            program_id: PROGRAM_ID,
            accounts: {
                let mut metas = client::accounts::ClosePosition {
                    nft_owner: *owner,
                    position_nft_mint: position.nft_mint,
                    position_nft_account: position.nft_account(owner)?,
                    personal_position: personal_position_address(&position.nft_mint),
                    system_program: token::SYSTEM_PROGRAM,
                    token_program: position.nft_program,
                }
                .to_account_metas(None);
                // A frozen NFT is thawed by the pool, its freeze authority,
                // which the program then needs; Raydium's SDK always lists it.
                metas.push(AccountMeta::new(*pool, false));
                metas
            },
            data: client::args::ClosePosition {}.data(),
        });
    }
    if state.token_mint_0 == WSOL_MINT || state.token_mint_1 == WSOL_MINT {
        ixs.push(token::unwrap_sol(owner)?);
    }
    Ok(ixs)
}

#[cfg(test)]
mod liquidity_tests {
    use super::*;

    fn tick(at: i32, net: i128) -> vs::TickState {
        vs::TickState {
            tick: at,
            liquidity_net: net,
            liquidity_gross: net.unsigned_abs(),
            ..Default::default()
        }
    }

    #[test]
    fn ranges_hold_token_1_below_the_price_and_token_0_above_it() {
        let (l, m) = (1_000_000_000_000u128, 500_000_000_000u128);
        let mut array = vs::TickArrayState {
            start_tick_index: -30,
            ticks: [vs::TickState::default(); 60],
            initialized_tick_count: 4,
        };
        for (i, t) in [
            tick(-10, l as i128),
            tick(10, -(l as i128)),
            tick(20, m as i128),
            tick(30, -(m as i128)),
        ]
        .into_iter()
        .enumerate()
        {
            array.ticks[i] = t;
        }
        let sqrt = |t: i32| tick_math::get_sqrt_price_at_tick(t).unwrap();
        let got = liquidity_ranges(0, sqrt(0), l, &[array]).unwrap();
        let ticks: Vec<_> = got.iter().map(|r| (r.tick_lower, r.tick_upper)).collect();
        assert_eq!(ticks, vec![(-10, 10), (10, 20), (20, 30)]);
        assert_eq!(
            got[0].amount_1,
            liquidity_math::get_delta_amount_1_unsigned(sqrt(-10), sqrt(0), l, false).unwrap()
        );
        assert_eq!(
            got[0].amount_0,
            liquidity_math::get_delta_amount_0_unsigned(sqrt(0), sqrt(10), l, false).unwrap()
        );
        assert_eq!((got[1].amount_0, got[1].amount_1), (0, 0));
        assert_eq!(
            got[2].amount_0,
            liquidity_math::get_delta_amount_0_unsigned(sqrt(20), sqrt(30), m, false).unwrap()
        );
        assert_eq!(got[2].amount_1, 0);
    }
}
