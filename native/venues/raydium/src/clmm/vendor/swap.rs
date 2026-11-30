// Adapted from raydium-clmm instructions/swap.rs (see mod.rs): `SwapState`
// and `swap_internal`, walking tick arrays held in memory by start index
// rather than popped from the instruction's accounts, and recording the
// order it visits them in (the order the instruction must list them).
// Left out, as they do not change what the swap pays or receives: the
// fee-growth and reward bookkeeping on crossed ticks, the observation
// update, the flips of emptied tick arrays in the bitmaps, and the write of
// the result back to the pool.

use std::collections::BTreeMap;
use std::ops::Neg;

use super::big_num::U128;
use super::full_math::MulDiv;
use super::states::{
    tick_spacing_index_from_tick, DynamicFeeInfo, PoolState, TickArrayBitmapExtension,
    TickArrayState, DYNAMIC_FEE_CONTROL_DENOMINATOR, FEE_RATE_DENOMINATOR_VALUE,
    MAX_FEE_RATE_NUMERATOR, STATUS_SWAP, VOLATILITY_ACCUMULATOR_SCALE,
};
use super::{liquidity_math, swap_math, tick_math, ErrorCode, Result};

/// Aggregated outcome returned by `swap_internal` after the swap loop finishes.
#[derive(Debug, Clone)]
pub struct SwapInternalResult {
    /// Net token_0 amount the pool absorbs (input side) or releases (output side)
    pub amount_0: u64,
    /// Net token_1 amount the pool absorbs (input side) or releases (output side)
    pub amount_1: u64,
    /// Total AMM trade fee (lp + protocol + fund) charged in token_0 during the swap
    pub trade_fee_0: u64,
    /// Total AMM trade fee (lp + protocol + fund) charged in token_1 during the swap
    pub trade_fee_1: u64,
    /// Pool sqrt(price) (Q64.64) after the swap
    pub sqrt_price_x64: u128,
    /// Pool liquidity after the swap
    pub liquidity: u128,
    /// Pool current tick after the swap
    pub tick: i32,
    /// The start indexes of the tick arrays the swap visited, in order.
    pub tick_arrays: Vec<i32>,
}

/// Why a walk stopped for want of a tick array the caller did not provide.
pub const MISSING_TICK_ARRAY: &str = "missing tick array";

// the top level state of the swap, the results of which are recorded in storage at the end
#[derive(Debug)]
pub struct SwapState {
    pub amount_specified_remaining: u64,
    pub amount_calculated: u64,
    pub sqrt_price_x64: u128,
    pub tick: i32,
    pub lp_fee: u64,
    pub protocol_fee: u64,
    pub fund_fee: u64,
    pub liquidity: u128,
    pub sqrt_price_next_x64: u128,
    pub tick_next: i32,
    pub tick_spacing: u16,
    pub base_fee_rate: u32,
    pub tick_spacing_index: i32,
    pub dynamic_fee_info: Option<DynamicFeeInfo>,
}

impl SwapState {
    pub fn new(
        pool_state: &PoolState,
        amount_specified: u64,
        base_fee_rate: u32,
        block_timestamp: u64,
    ) -> Result<Self> {
        let mut state = Self {
            amount_specified_remaining: amount_specified,
            amount_calculated: 0,
            sqrt_price_x64: pool_state.sqrt_price_x64,
            tick: pool_state.tick_current,
            lp_fee: 0,
            protocol_fee: 0,
            fund_fee: 0,
            liquidity: pool_state.liquidity,
            sqrt_price_next_x64: 0,
            tick_next: 0,
            base_fee_rate: base_fee_rate,
            tick_spacing: pool_state.tick_spacing,
            tick_spacing_index: 0,
            dynamic_fee_info: pool_state.get_dynamic_fee_info(),
        };
        if let Some(dynamic_fee_info) = &mut state.dynamic_fee_info {
            state.tick_spacing_index = tick_spacing_index_from_tick(state.tick, state.tick_spacing);
            dynamic_fee_info.update_reference(state.tick_spacing_index, block_timestamp)?;
        }
        Ok(state)
    }

    /// Apply swap step result by updating remaining and calculated amounts
    pub fn apply_swap_amounts(
        &mut self,
        amount_in: u64,
        amount_out: u64,
        fee_amount: u64,
        is_base_input: bool,
        is_fee_on_input: bool,
        protocol_fee_rate: u32,
        fund_fee_rate: u32,
    ) -> Result<()> {
        let amount_in_consumed = if is_fee_on_input {
            amount_in
                .checked_add(fee_amount)
                .ok_or(ErrorCode::CalculateOverflow)?
        } else {
            amount_in
        };

        if is_base_input {
            self.amount_specified_remaining = self
                .amount_specified_remaining
                .checked_sub(amount_in_consumed)
                .ok_or(ErrorCode::CalculateOverflow)?;
            self.amount_calculated = self
                .amount_calculated
                .checked_add(amount_out)
                .ok_or(ErrorCode::CalculateOverflow)?;
        } else {
            self.amount_specified_remaining = self
                .amount_specified_remaining
                .checked_sub(amount_out)
                .ok_or(ErrorCode::CalculateOverflow)?;
            self.amount_calculated = self
                .amount_calculated
                .checked_add(amount_in_consumed)
                .ok_or(ErrorCode::CalculateOverflow)?;
        }
        self.spilt_fees(fee_amount, protocol_fee_rate, fund_fee_rate)?;
        Ok(())
    }

    pub fn spilt_fees(
        &mut self,
        fee_amont: u64,
        protocol_fee_rate: u32,
        fund_fee_rate: u32,
    ) -> Result<()> {
        let denom = FEE_RATE_DENOMINATOR_VALUE as u128;
        let fee_u128 = fee_amont as u128;

        let protocol_fee_delta = if protocol_fee_rate > 0 {
            (fee_u128 * protocol_fee_rate as u128 / denom) as u64
        } else {
            0
        };
        let fund_fee_delta = if fund_fee_rate > 0 {
            (fee_u128 * fund_fee_rate as u128 / denom) as u64
        } else {
            0
        };

        if protocol_fee_delta > 0 {
            self.protocol_fee = self
                .protocol_fee
                .checked_add(protocol_fee_delta)
                .ok_or(ErrorCode::CalculateOverflow)?;
        }
        if fund_fee_delta > 0 {
            self.fund_fee = self
                .fund_fee
                .checked_add(fund_fee_delta)
                .ok_or(ErrorCode::CalculateOverflow)?;
        }

        let remaining_fee = fee_amont
            .checked_sub(protocol_fee_delta)
            .and_then(|v| v.checked_sub(fund_fee_delta))
            .ok_or(ErrorCode::CalculateOverflow)?;

        if self.liquidity > 0 {
            self.lp_fee = self
                .lp_fee
                .checked_add(remaining_fee)
                .ok_or(ErrorCode::CalculateOverflow)?;
        } else {
            self.protocol_fee = self
                .protocol_fee
                .checked_add(remaining_fee)
                .ok_or(ErrorCode::CalculateOverflow)?;
        }
        Ok(())
    }

    pub fn settle_amounts(
        &self,
        amount_specified: u64,
        zero_for_one: bool,
        is_base_input: bool,
        fee_on_token0: bool,
    ) -> Result<(u64, u64, u64, u64)> {
        let consumed = amount_specified
            .checked_sub(self.amount_specified_remaining)
            .ok_or(ErrorCode::CalculateOverflow)?;
        let (amount_0, amount_1) = if zero_for_one == is_base_input {
            (consumed, self.amount_calculated)
        } else {
            (self.amount_calculated, consumed)
        };

        let total_trade_fee = self
            .lp_fee
            .checked_add(self.protocol_fee)
            .and_then(|v| v.checked_add(self.fund_fee))
            .ok_or(ErrorCode::CalculateOverflow)?;
        let (trade_fee_0, trade_fee_1) = if fee_on_token0 {
            (total_trade_fee, 0u64)
        } else {
            (0u64, total_trade_fee)
        };

        Ok((amount_0, amount_1, trade_fee_0, trade_fee_1))
    }

    fn get_target_price_based_on_next_tick(
        &mut self,
        tick_next: i32,
        zero_for_one: bool,
        sqrt_price_limit_x64: u128,
    ) -> Result<u128> {
        self.tick_next = tick_next;
        if self.tick_next < tick_math::MIN_TICK {
            self.tick_next = tick_math::MIN_TICK;
        } else if self.tick_next > tick_math::MAX_TICK {
            self.tick_next = tick_math::MAX_TICK;
        }

        self.sqrt_price_next_x64 = tick_math::get_sqrt_price_at_tick(self.tick_next)?;

        let target_price = if (zero_for_one && self.sqrt_price_next_x64 < sqrt_price_limit_x64)
            || (!zero_for_one && self.sqrt_price_next_x64 > sqrt_price_limit_x64)
        {
            sqrt_price_limit_x64
        } else {
            self.sqrt_price_next_x64
        };

        if zero_for_one {
            require_gte!(self.tick, self.tick_next);
            require_gte!(self.sqrt_price_x64, self.sqrt_price_next_x64);
            require_gte!(self.sqrt_price_x64, target_price);
        } else {
            require_gt!(self.tick_next, self.tick);
            require_gte!(self.sqrt_price_next_x64, self.sqrt_price_x64);
            require_gte!(target_price, self.sqrt_price_x64);
        }

        Ok(target_price)
    }

    pub fn update_volatility_accumulator(&mut self) -> Result<()> {
        if let Some(dynamic_fee_info) = &mut self.dynamic_fee_info {
            dynamic_fee_info.update_volatility_accumulator(self.tick_spacing_index)?;
        }
        Ok(())
    }

    pub fn update_dynamic_fee_index(
        &mut self,
        zero_for_one: bool,
        is_skipped_tick_spacing: bool,
    ) -> Result<()> {
        if let Some(dynamic_fee_info) = &self.dynamic_fee_info {
            if is_skipped_tick_spacing {
                let tick_index = if self.sqrt_price_x64 == self.sqrt_price_next_x64 {
                    self.tick_next
                } else {
                    self.tick
                };
                let mut tick_spacing_index =
                    tick_spacing_index_from_tick(tick_index, self.tick_spacing);
                if !zero_for_one && tick_index % (self.tick_spacing as i32) == 0 {
                    tick_spacing_index = tick_spacing_index - 1;
                }
                self.tick_spacing_index = tick_spacing_index;

                if dynamic_fee_info.volatility_accumulator
                    != dynamic_fee_info.max_volatility_accumulator
                {
                    self.update_volatility_accumulator()?;
                }
            }
            self.tick_spacing_index += if zero_for_one { -1 } else { 1 };
        }
        Ok(())
    }

    pub fn get_spacing_bounded_price(
        &self,
        target_price: u128,
        zero_for_one: bool,
    ) -> Result<(bool, u128, Option<i32>)> {
        if let Some(dynamic_fee_info) = &self.dynamic_fee_info {
            if self.liquidity == 0
                || dynamic_fee_info.volatility_accumulator
                    == dynamic_fee_info.max_volatility_accumulator
            {
                return Ok((true, target_price, None));
            }

            let tick_spacing_i32 = i32::from(self.tick_spacing);
            let bounded_tick = if zero_for_one {
                self.tick_spacing_index.saturating_mul(tick_spacing_i32)
            } else {
                self.tick_spacing_index
                    .saturating_add(1)
                    .saturating_mul(tick_spacing_i32)
            };
            let bounded_tick_clamped = bounded_tick.clamp(tick_math::MIN_TICK, tick_math::MAX_TICK);
            let bounded_sqrt_price = tick_math::get_sqrt_price_at_tick(bounded_tick_clamped)?;

            if zero_for_one {
                if target_price > bounded_sqrt_price {
                    Ok((false, target_price, None))
                } else {
                    Ok((false, bounded_sqrt_price, Some(bounded_tick_clamped)))
                }
            } else {
                if target_price < bounded_sqrt_price {
                    Ok((false, target_price, None))
                } else {
                    Ok((false, bounded_sqrt_price, Some(bounded_tick_clamped)))
                }
            }
        } else {
            Ok((true, target_price, None))
        }
    }

    pub fn get_total_fee_rate(&self) -> Result<u32> {
        if let Some(dynamic_fee_info) = &self.dynamic_fee_info {
            let dynamic_fee_rate =
                Self::compute_dynamic_fee_rate(dynamic_fee_info, self.tick_spacing)?;
            let total_fee_rate = self.base_fee_rate + dynamic_fee_rate;
            return Ok(total_fee_rate.min(MAX_FEE_RATE_NUMERATOR));
        }
        Ok(self.base_fee_rate)
    }

    fn compute_dynamic_fee_rate(
        dynamic_fee_info: &DynamicFeeInfo,
        tick_spacing: u16,
    ) -> Result<u32> {
        let crossed = dynamic_fee_info.volatility_accumulator * tick_spacing as u32;
        let squared = u64::from(crossed) * u64::from(crossed);
        let denominator = U128::from(DYNAMIC_FEE_CONTROL_DENOMINATOR)
            * U128::from(VOLATILITY_ACCUMULATOR_SCALE)
            * U128::from(VOLATILITY_ACCUMULATOR_SCALE);
        let fee_rate = U128::from(dynamic_fee_info.dynamic_fee_control)
            .mul_div_ceil(U128::from(squared), denominator)
            .ok_or(ErrorCode::CalculateOverflow)?
            .as_u128();
        if fee_rate > MAX_FEE_RATE_NUMERATOR as u128 {
            Ok(MAX_FEE_RATE_NUMERATOR)
        } else {
            Ok(fee_rate as u32)
        }
    }
}

/// The tick arrays a walk may use, by start index; a start index it needs
/// and is not given stops it with [`MISSING_TICK_ARRAY`].
pub struct TickArrays {
    pub arrays: BTreeMap<i32, TickArrayState>,
    /// The start index the walk wanted and did not find.
    pub missing: Option<i32>,
}

impl TickArrays {
    fn take(&mut self, start_index: i32) -> Result<TickArrayState> {
        match self.arrays.get(&start_index) {
            Some(array) => Ok(array.clone()),
            None => {
                self.missing = Some(start_index);
                Err(ErrorCode::NotEnoughTickArrayAccount)
            }
        }
    }
}

#[allow(clippy::too_many_arguments)]
pub fn swap_internal(
    trade_fee_rate: u32,
    protocol_fee_rate: u32,
    fund_fee_rate: u32,
    pool_state: &PoolState,
    tick_arrays: &mut TickArrays,
    tickarray_bitmap_extension: &Option<TickArrayBitmapExtension>,
    amount_specified: u64,
    sqrt_price_limit_x64: u128,
    zero_for_one: bool,
    is_base_input: bool,
    block_timestamp: u32,
) -> Result<SwapInternalResult> {
    require!(amount_specified != 0, ErrorCode::ZeroAmountSpecified);
    if !pool_state.get_status_by_bit(STATUS_SWAP) {
        return err!(ErrorCode::NotApproved);
    }
    require!(
        if zero_for_one {
            sqrt_price_limit_x64 < pool_state.sqrt_price_x64
                && sqrt_price_limit_x64 > tick_math::MIN_SQRT_PRICE_X64
        } else {
            sqrt_price_limit_x64 > pool_state.sqrt_price_x64
                && sqrt_price_limit_x64 < tick_math::MAX_SQRT_PRICE_X64
        },
        ErrorCode::SqrtPriceLimitOverflow
    );

    let (mut first_tick_array_contains_pool_tick, first_valid_tick_array_start_index) =
        pool_state.get_first_initialized_tick_array(tickarray_bitmap_extension, zero_for_one)?;
    let mut current_valid_tick_array_start_index = first_valid_tick_array_start_index;

    let mut tick_array_current = tick_arrays.take(current_valid_tick_array_start_index)?;
    let mut visited = vec![current_valid_tick_array_start_index];

    let is_fee_on_input = pool_state.is_fee_on_input(zero_for_one);
    let mut state = SwapState::new(
        pool_state,
        amount_specified,
        trade_fee_rate,
        block_timestamp as u64,
    )?;
    while state.amount_specified_remaining != 0 && state.sqrt_price_x64 != sqrt_price_limit_x64 {
        let mut next_initialized_tick = {
            if let Some(tick_state) = tick_array_current.next_initialized_tick(
                state.tick,
                pool_state.tick_spacing,
                zero_for_one,
            )? {
                tick_state
            } else if !first_tick_array_contains_pool_tick {
                first_tick_array_contains_pool_tick = true;
                tick_array_current.first_initialized_tick(zero_for_one)?
            } else {
                let next_tick_array_index = pool_state
                    .next_initialized_tick_array_start_index(
                        tickarray_bitmap_extension,
                        current_valid_tick_array_start_index,
                        zero_for_one,
                    )?
                    .ok_or(ErrorCode::LiquidityInsufficient)?;

                tick_array_current = tick_arrays.take(next_tick_array_index)?;
                visited.push(next_tick_array_index);
                current_valid_tick_array_start_index = next_tick_array_index;

                tick_array_current.first_initialized_tick(zero_for_one)?
            }
        };
        require_eq!(next_initialized_tick.is_initialized(), true);

        let target_price = state.get_target_price_based_on_next_tick(
            next_initialized_tick.tick,
            zero_for_one,
            sqrt_price_limit_x64,
        )?;

        let mut liquidity_next = state.liquidity;
        loop {
            state.update_volatility_accumulator()?;
            let total_fee_rate = state.get_total_fee_rate()?;
            let (is_skipped_tick_spacing, bounded_price, bounded_tick_opt) =
                state.get_spacing_bounded_price(target_price, zero_for_one)?;

            let is_price_change = state.sqrt_price_x64 != bounded_price;
            let swap_computed_result = if is_price_change {
                let swap_computed_result = swap_math::compute_swap(
                    state.sqrt_price_x64,
                    bounded_price,
                    state.liquidity,
                    state.amount_specified_remaining,
                    total_fee_rate,
                    is_base_input,
                    zero_for_one,
                    is_fee_on_input,
                )?;
                state.apply_swap_amounts(
                    swap_computed_result.amount_in,
                    swap_computed_result.amount_out,
                    swap_computed_result.fee_amount,
                    is_base_input,
                    is_fee_on_input,
                    protocol_fee_rate,
                    fund_fee_rate,
                )?;
                swap_computed_result
            } else {
                swap_math::SwapComputationResult::new(bounded_price)
            };
            let limit_order_unfilled_amount_before =
                next_initialized_tick.limit_order_unfilled_amount()?;
            if state.sqrt_price_next_x64 == swap_computed_result.sqrt_price_next_x64 {
                let limit_order_result = next_initialized_tick.match_limit_order_with_sqrt_price(
                    state.amount_specified_remaining,
                    zero_for_one,
                    is_base_input,
                    total_fee_rate,
                    is_fee_on_input,
                    state.sqrt_price_next_x64,
                )?;
                if limit_order_result.amount_in != 0
                    || limit_order_result.amount_out != 0
                    || limit_order_result.amm_fee_amount != 0
                {
                    state.apply_swap_amounts(
                        limit_order_result.amount_in,
                        limit_order_result.amount_out,
                        limit_order_result.amm_fee_amount,
                        is_base_input,
                        is_fee_on_input,
                        protocol_fee_rate,
                        fund_fee_rate,
                    )?;
                }
                if !next_initialized_tick.is_initialized() {
                    tick_array_current.update_initialized_tick_count(false)?;
                }

                if next_initialized_tick.has_liquidity()
                    && !next_initialized_tick.has_limit_orders()
                {
                    let mut liquidity_net = next_initialized_tick.cross();
                    if zero_for_one {
                        liquidity_net = liquidity_net.neg();
                    }
                    liquidity_next = liquidity_math::add_delta(state.liquidity, liquidity_net)?;
                }

                tick_array_current.update_tick_state(
                    next_initialized_tick.tick,
                    pool_state.tick_spacing.into(),
                    next_initialized_tick,
                )?;
                tick_arrays.arrays.insert(
                    tick_array_current.start_tick_index,
                    tick_array_current.clone(),
                );

                state.tick = if (zero_for_one && !next_initialized_tick.has_limit_orders())
                    || (!zero_for_one && next_initialized_tick.has_limit_orders())
                {
                    state.tick_next - 1
                } else {
                    state.tick_next
                };
            } else if state.sqrt_price_x64 != swap_computed_result.sqrt_price_next_x64 {
                state.tick = match bounded_tick_opt {
                    Some(t) if swap_computed_result.sqrt_price_next_x64 == bounded_price => t,
                    _ => {
                        tick_math::get_tick_at_sqrt_price(swap_computed_result.sqrt_price_next_x64)?
                    }
                };
            }
            state.sqrt_price_x64 = swap_computed_result.sqrt_price_next_x64;
            state.update_dynamic_fee_index(zero_for_one, is_skipped_tick_spacing)?;
            if state.amount_specified_remaining == 0 || state.sqrt_price_x64 == target_price {
                let limit_order_unfilled_amount_after =
                    next_initialized_tick.limit_order_unfilled_amount()?;
                if state.amount_specified_remaining != 0
                    && limit_order_unfilled_amount_after != limit_order_unfilled_amount_before
                {
                    require_eq!(limit_order_unfilled_amount_after, 0);
                }
                break;
            }
        }
        state.liquidity = liquidity_next;
    }

    let (amount_0, amount_1, trade_fee_0, trade_fee_1) = state.settle_amounts(
        amount_specified,
        zero_for_one,
        is_base_input,
        pool_state.is_fee_on_token0(zero_for_one),
    )?;

    Ok(SwapInternalResult {
        amount_0,
        amount_1,
        trade_fee_0,
        trade_fee_1,
        sqrt_price_x64: state.sqrt_price_x64,
        liquidity: state.liquidity,
        tick: state.tick,
        tick_arrays: visited,
    })
}
