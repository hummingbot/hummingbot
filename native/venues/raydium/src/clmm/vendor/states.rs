// Adapted from raydium-clmm states/{tick_array,tickarray_bitmap_extension,
// pool,pool_fee,config}.rs (see mod.rs): the reads and in-memory updates a
// swap makes, on plain structs. Fee-growth and reward bookkeeping, account
// loading and PDA checks are left out; nothing else is changed.

use super::big_num::{U1024, U128, U512};
use super::full_math::MulDiv;
use super::tick_array_bit_map::{
    self, check_current_tick_array_is_initialized, get_bitmap_tick_boundary,
    max_tick_in_tickarray_bitmap, TickArryBitmap, TICK_ARRAY_BITMAP_SIZE,
};
use super::{fixed_point_64, tick_math, ErrorCode, Result};

// config.rs
pub const FEE_RATE_DENOMINATOR_VALUE: u32 = 1_000_000;

// pool_fee.rs
pub const MAX_FEE_RATE_NUMERATOR: u32 = 100_000;
pub const VOLATILITY_ACCUMULATOR_SCALE: u16 = 10_000;
pub const REDUCTION_FACTOR_DENOMINATOR: u16 = 10_000;
pub const DYNAMIC_FEE_CONTROL_DENOMINATOR: u32 = 100_000;

// tick_array.rs
pub const TICK_ARRAY_SIZE_USIZE: usize = 60;
pub const TICK_ARRAY_SIZE: i32 = 60;

// tickarray_bitmap_extension.rs
pub const EXTENSION_TICKARRAY_BITMAP_SIZE: usize = 14;

#[derive(Debug, Clone, Copy, Default)]
pub struct LimitOrderMatchResult {
    pub amount_in: u64,
    pub amount_out: u64,
    pub amm_fee_amount: u64,
}

/// A tick: what a swap reads of `TickState`.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct TickState {
    pub tick: i32,
    pub liquidity_net: i128,
    pub liquidity_gross: u128,
    pub fee_growth_outside_0_x64: u128,
    pub fee_growth_outside_1_x64: u128,
    pub order_phase: u64,
    pub orders_amount: u64,
    pub part_filled_orders_remaining: u64,
    pub unfilled_ratio_x64: u128,
}

impl TickState {
    /// `cross` without the fee-growth and reward bookkeeping: the liquidity
    /// that enters (or, reversed, leaves) the range.
    pub fn cross(&self) -> i128 {
        self.liquidity_net
    }

    pub fn is_initialized(&self) -> bool {
        self.has_liquidity() || self.has_limit_orders()
    }

    pub fn has_limit_orders(&self) -> bool {
        self.orders_amount > 0 || self.part_filled_orders_remaining > 0
    }

    pub fn has_liquidity(&self) -> bool {
        self.liquidity_gross > 0
    }

    fn get_limit_order_output_with_price(
        amount_in: u64,
        token_0_price_x64: U128,
        zero_for_one: bool,
    ) -> Result<U128> {
        let output_amount = if zero_for_one {
            U128::from(amount_in).mul_div_floor(token_0_price_x64, U128::from(fixed_point_64::Q64))
        } else {
            U128::from(amount_in).mul_div_floor(U128::from(fixed_point_64::Q64), token_0_price_x64)
        }
        .ok_or(ErrorCode::CalculateOverflow)?;
        Ok(output_amount)
    }

    pub fn get_limit_order_input_with_price(
        amount_out: u64,
        token_0_price_x64: U128,
        zero_for_one: bool,
    ) -> Result<u64> {
        let amount_in = if zero_for_one {
            U128::from(amount_out)
                .mul_div_ceil(token_0_price_x64, U128::from(fixed_point_64::Q64))
                .ok_or(ErrorCode::CalculateOverflow)?
        } else {
            U128::from(amount_out)
                .mul_div_ceil(U128::from(fixed_point_64::Q64), token_0_price_x64)
                .ok_or(ErrorCode::CalculateOverflow)?
        };
        if amount_in > U128::from(u64::MAX) {
            return err!(ErrorCode::CalculateOverflow);
        }
        Ok(amount_in.as_u64())
    }

    pub fn limit_order_unfilled_amount(&self) -> Result<u64> {
        let total_unfilled_amount = self
            .orders_amount
            .checked_add(self.part_filled_orders_remaining)
            .ok_or(ErrorCode::CalculateOverflow)?;
        Ok(total_unfilled_amount)
    }

    pub fn match_limit_order_with_sqrt_price(
        &mut self,
        swap_amount: u64,
        swap_direction_zero_for_one: bool,
        is_base_input: bool,
        fee_rate: u32,
        is_fee_on_input: bool,
        sqrt_price_x64: u128,
    ) -> Result<LimitOrderMatchResult> {
        let mut result = LimitOrderMatchResult::default();
        let total_unfilled_amount = self.limit_order_unfilled_amount()?;
        if swap_amount == 0 || total_unfilled_amount == 0 {
            return Ok(result);
        }
        let token_0_price_x64 =
            tick_math::get_price_from_sqrt_price(sqrt_price_x64, !swap_direction_zero_for_one)?;
        if is_base_input {
            if is_fee_on_input {
                result.amm_fee_amount = swap_amount
                    .mul_div_ceil((fee_rate).into(), u64::from(FEE_RATE_DENOMINATOR_VALUE))
                    .ok_or(ErrorCode::CalculateOverflow)?;
                result.amount_in = swap_amount - result.amm_fee_amount;
            } else {
                result.amount_in = swap_amount;
            }
            let matched_output = TickState::get_limit_order_output_with_price(
                result.amount_in,
                token_0_price_x64,
                swap_direction_zero_for_one,
            )?;
            if matched_output > U128::from(total_unfilled_amount) {
                result.amount_out = total_unfilled_amount;
                result.amount_in = TickState::get_limit_order_input_with_price(
                    total_unfilled_amount,
                    token_0_price_x64,
                    !swap_direction_zero_for_one,
                )?;
                if is_fee_on_input {
                    result.amm_fee_amount = result
                        .amount_in
                        .mul_div_ceil(
                            (fee_rate).into(),
                            u64::from(FEE_RATE_DENOMINATOR_VALUE - fee_rate),
                        )
                        .ok_or(ErrorCode::CalculateOverflow)?;
                }
            } else {
                result.amount_out = matched_output.as_u64();
            }
        } else {
            let net_output = swap_amount.min(total_unfilled_amount);
            result.amount_out = if is_fee_on_input {
                net_output
            } else {
                net_output
                    .mul_div_ceil(
                        u64::from(FEE_RATE_DENOMINATOR_VALUE).into(),
                        (FEE_RATE_DENOMINATOR_VALUE - fee_rate).into(),
                    )
                    .ok_or(ErrorCode::CalculateOverflow)?
                    .min(total_unfilled_amount)
            };
            result.amount_in = TickState::get_limit_order_input_with_price(
                result.amount_out,
                token_0_price_x64,
                !swap_direction_zero_for_one,
            )?;
            if is_fee_on_input {
                result.amm_fee_amount = result
                    .amount_in
                    .mul_div_ceil(
                        (fee_rate).into(),
                        u64::from(FEE_RATE_DENOMINATOR_VALUE - fee_rate),
                    )
                    .ok_or(ErrorCode::CalculateOverflow)?;
            }
        }
        let mut consume_from_part_remaining = 0;
        if self.part_filled_orders_remaining > 0 {
            consume_from_part_remaining = self.part_filled_orders_remaining.min(result.amount_out);
            if consume_from_part_remaining > 0 {
                self.unfilled_ratio_x64 = U128::from(self.unfilled_ratio_x64)
                    .mul_div_floor(
                        U128::from(self.part_filled_orders_remaining - consume_from_part_remaining),
                        U128::from(self.part_filled_orders_remaining),
                    )
                    .ok_or(ErrorCode::CalculateOverflow)?
                    .as_u128();
            }
            self.part_filled_orders_remaining = self
                .part_filled_orders_remaining
                .saturating_sub(consume_from_part_remaining);
        }
        let amount_out_continue_to_consume = result
            .amount_out
            .saturating_sub(consume_from_part_remaining);
        if amount_out_continue_to_consume > 0 {
            require_eq!(self.part_filled_orders_remaining, 0);
            require_gte!(
                self.orders_amount,
                amount_out_continue_to_consume,
                ErrorCode::InvalidLimitOrderAmount
            );
            self.order_phase = self.order_phase.saturating_add(1);
            self.unfilled_ratio_x64 = U128::from(fixed_point_64::Q64)
                .mul_div_floor(
                    U128::from(self.orders_amount - amount_out_continue_to_consume),
                    U128::from(self.orders_amount),
                )
                .ok_or(ErrorCode::CalculateOverflow)?
                .as_u128();
            self.part_filled_orders_remaining = self.orders_amount - amount_out_continue_to_consume;
            self.orders_amount = 0;
        }
        if !is_fee_on_input {
            result.amm_fee_amount = result
                .amount_out
                .mul_div_ceil((fee_rate).into(), u64::from(FEE_RATE_DENOMINATOR_VALUE))
                .ok_or(ErrorCode::CalculateOverflow)?;
            result.amount_out = result
                .amount_out
                .checked_sub(result.amm_fee_amount)
                .ok_or(ErrorCode::CalculateOverflow)?;
        }
        Ok(result)
    }

    pub fn check_is_out_of_boundary(tick: i32) -> bool {
        tick < tick_math::MIN_TICK || tick > tick_math::MAX_TICK
    }
}

/// A tick array: what a swap reads of `TickArrayState`.
#[derive(Debug, Clone)]
pub struct TickArrayState {
    pub start_tick_index: i32,
    pub ticks: [TickState; TICK_ARRAY_SIZE_USIZE],
    pub initialized_tick_count: u8,
}

impl TickArrayState {
    pub fn update_initialized_tick_count(&mut self, add: bool) -> Result<()> {
        if add {
            self.initialized_tick_count = self
                .initialized_tick_count
                .checked_add(1)
                .ok_or(ErrorCode::CalculateOverflow)?;
        } else {
            self.initialized_tick_count = self
                .initialized_tick_count
                .checked_sub(1)
                .ok_or(ErrorCode::CalculateOverflow)?;
        }
        Ok(())
    }

    pub fn update_tick_state(
        &mut self,
        tick_index: i32,
        tick_spacing: u16,
        tick_state: TickState,
    ) -> Result<()> {
        let offset_in_array = self.get_tick_offset_in_array(tick_index, tick_spacing)?;
        self.ticks[offset_in_array] = tick_state;
        Ok(())
    }

    fn get_tick_offset_in_array(&self, tick_index: i32, tick_spacing: u16) -> Result<usize> {
        let start_tick_index = TickArrayState::get_array_start_index(tick_index, tick_spacing);
        require_eq!(
            start_tick_index,
            self.start_tick_index,
            ErrorCode::InvalidTickArray
        );
        let offset_in_array =
            ((tick_index - self.start_tick_index) / i32::from(tick_spacing)) as usize;
        Ok(offset_in_array)
    }

    /// Base on swap directioin, return the first initialized tick in the tick array.
    pub fn first_initialized_tick(&self, zero_for_one: bool) -> Result<TickState> {
        if zero_for_one {
            self.ticks
                .iter()
                .rev()
                .find(|tick| tick.is_initialized())
                .copied()
                .ok_or(ErrorCode::InvalidTickArray)
        } else {
            self.ticks
                .iter()
                .find(|tick| tick.is_initialized())
                .copied()
                .ok_or(ErrorCode::InvalidTickArray)
        }
    }

    /// Get next initialized tick in tick array, `current_tick_index` can be any tick index, in other words, `current_tick_index` not exactly a point in the tickarray,
    /// and current_tick_index % tick_spacing maybe not equal zero.
    /// If price move to left tick <= current_tick_index, or to right tick > current_tick_index
    pub fn next_initialized_tick(
        &self,
        current_tick_index: i32,
        tick_spacing: u16,
        zero_for_one: bool,
    ) -> Result<Option<TickState>> {
        let current_tick_array_start_index =
            TickArrayState::get_array_start_index(current_tick_index, tick_spacing);
        if current_tick_array_start_index != self.start_tick_index {
            return Ok(None);
        }
        let offset_in_array =
            (current_tick_index - self.start_tick_index) / i32::from(tick_spacing);

        let found_index = if zero_for_one {
            (0..=offset_in_array)
                .rev()
                .find(|&i| self.ticks[i as usize].is_initialized())
        } else {
            ((offset_in_array + 1)..TICK_ARRAY_SIZE)
                .find(|&i| self.ticks[i as usize].is_initialized())
        };

        Ok(found_index.map(|i| self.ticks[i as usize]))
    }

    /// Input an arbitrary tick_index, output the start_index of the tick_array it sits on
    pub fn get_array_start_index(tick_index: i32, tick_spacing: u16) -> i32 {
        let ticks_in_array = TickArrayState::tick_count(tick_spacing);
        let mut start = tick_index / ticks_in_array;
        if tick_index < 0 && tick_index % ticks_in_array != 0 {
            start = start - 1
        }
        start * ticks_in_array
    }

    pub fn check_is_valid_start_index(tick_index: i32, tick_spacing: u16) -> bool {
        if TickState::check_is_out_of_boundary(tick_index) {
            if tick_index > tick_math::MAX_TICK {
                return false;
            }
            let min_start_index =
                TickArrayState::get_array_start_index(tick_math::MIN_TICK, tick_spacing);
            return tick_index == min_start_index;
        }
        tick_index % TickArrayState::tick_count(tick_spacing) == 0
    }

    pub fn tick_count(tick_spacing: u16) -> i32 {
        TICK_ARRAY_SIZE * i32::from(tick_spacing)
    }
}

/// `TickArrayBitmapExtension`'s bitmaps.
#[derive(Debug, Clone)]
pub struct TickArrayBitmapExtension {
    pub positive_tick_array_bitmap: [[u64; 8]; EXTENSION_TICKARRAY_BITMAP_SIZE],
    pub negative_tick_array_bitmap: [[u64; 8]; EXTENSION_TICKARRAY_BITMAP_SIZE],
}

impl TickArrayBitmapExtension {
    fn get_bitmap_offset(tick_index: i32, tick_spacing: u16) -> Result<usize> {
        require!(
            TickArrayState::check_is_valid_start_index(tick_index, tick_spacing),
            ErrorCode::InvalidTickIndex
        );
        Self::check_extension_boundary(tick_index, tick_spacing)?;
        let ticks_in_one_bitmap = max_tick_in_tickarray_bitmap(tick_spacing);
        let mut offset = tick_index.abs() / ticks_in_one_bitmap - 1;
        if tick_index < 0 && tick_index.abs() % ticks_in_one_bitmap == 0 {
            offset -= 1;
        }
        Ok(offset as usize)
    }

    /// According to the given tick, calculate its corresponding tickarray and then find the bitmap it belongs to.
    fn get_bitmap(&self, tick_index: i32, tick_spacing: u16) -> Result<(usize, TickArryBitmap)> {
        let offset = Self::get_bitmap_offset(tick_index, tick_spacing)?;
        if tick_index < 0 {
            Ok((offset, self.negative_tick_array_bitmap[offset]))
        } else {
            Ok((offset, self.positive_tick_array_bitmap[offset]))
        }
    }

    /// Check if the tick in tick array bitmap extension
    pub fn check_extension_boundary(tick_index: i32, tick_spacing: u16) -> Result<()> {
        let positive_tick_boundary = max_tick_in_tickarray_bitmap(tick_spacing);
        let negative_tick_boundary = -positive_tick_boundary;
        require_gt!(tick_math::MAX_TICK, positive_tick_boundary);
        require_gt!(negative_tick_boundary, tick_math::MIN_TICK);
        if tick_index >= negative_tick_boundary && tick_index < positive_tick_boundary {
            return err!(ErrorCode::InvalidTickArrayBoundary);
        }
        Ok(())
    }

    /// Check if the tick array is initialized
    pub fn check_tick_array_is_initialized(
        &self,
        tick_array_start_index: i32,
        tick_spacing: u16,
    ) -> Result<(bool, i32)> {
        let (_, tickarray_bitmap) = self.get_bitmap(tick_array_start_index, tick_spacing)?;

        let tick_array_offset_in_bitmap =
            Self::tick_array_offset_in_bitmap(tick_array_start_index, tick_spacing);

        if U512(tickarray_bitmap).bit(tick_array_offset_in_bitmap as usize) {
            return Ok((true, tick_array_start_index));
        }
        Ok((false, tick_array_start_index))
    }

    /// Search for the first initialized bit in bitmap according to the direction, if found return ture and the tick array start index,
    /// if not, return false and tick boundary index
    pub fn next_initialized_tick_array_from_one_bitmap(
        &self,
        last_tick_array_start_index: i32,
        tick_spacing: u16,
        zero_for_one: bool,
    ) -> Result<(bool, i32)> {
        let multiplier = TickArrayState::tick_count(tick_spacing);
        let next_tick_array_start_index = if zero_for_one {
            last_tick_array_start_index - multiplier
        } else {
            last_tick_array_start_index + multiplier
        };
        let min_tick_array_start_index =
            TickArrayState::get_array_start_index(tick_math::MIN_TICK, tick_spacing);
        let max_tick_array_start_index =
            TickArrayState::get_array_start_index(tick_math::MAX_TICK, tick_spacing);

        if next_tick_array_start_index < min_tick_array_start_index
            || next_tick_array_start_index > max_tick_array_start_index
        {
            return Ok((false, next_tick_array_start_index));
        }

        let (_, tickarray_bitmap) = self.get_bitmap(next_tick_array_start_index, tick_spacing)?;

        Ok(Self::next_initialized_tick_array_in_bitmap(
            tickarray_bitmap,
            next_tick_array_start_index,
            tick_spacing,
            zero_for_one,
        ))
    }

    pub fn next_initialized_tick_array_in_bitmap(
        tickarray_bitmap: TickArryBitmap,
        next_tick_array_start_index: i32,
        tick_spacing: u16,
        zero_for_one: bool,
    ) -> (bool, i32) {
        let (bitmap_min_tick_boundary, bitmap_max_tick_boundary) =
            get_bitmap_tick_boundary(next_tick_array_start_index, tick_spacing);

        let tick_array_offset_in_bitmap =
            Self::tick_array_offset_in_bitmap(next_tick_array_start_index, tick_spacing);
        if zero_for_one {
            // tick from upper to lower
            // find from highter bits to lower bits
            let offset_bit_map = U512(tickarray_bitmap)
                << (TICK_ARRAY_BITMAP_SIZE - 1 - tick_array_offset_in_bitmap);

            let next_bit = if offset_bit_map.is_zero() {
                None
            } else {
                Some(u16::try_from(offset_bit_map.leading_zeros()).unwrap())
            };

            if next_bit.is_some() {
                let next_array_start_index = next_tick_array_start_index
                    - i32::from(next_bit.unwrap()) * TickArrayState::tick_count(tick_spacing);
                return (true, next_array_start_index);
            } else {
                // not found til to the end
                return (false, bitmap_min_tick_boundary);
            }
        } else {
            // tick from lower to upper
            // find from lower bits to highter bits
            let offset_bit_map = U512(tickarray_bitmap) >> tick_array_offset_in_bitmap;

            let next_bit = if offset_bit_map.is_zero() {
                None
            } else {
                Some(u16::try_from(offset_bit_map.trailing_zeros()).unwrap())
            };
            if next_bit.is_some() {
                let next_array_start_index = next_tick_array_start_index
                    + i32::from(next_bit.unwrap()) * TickArrayState::tick_count(tick_spacing);
                return (true, next_array_start_index);
            } else {
                // not found til to the end
                return (
                    false,
                    bitmap_max_tick_boundary - TickArrayState::tick_count(tick_spacing),
                );
            }
        }
    }

    pub fn tick_array_offset_in_bitmap(tick_array_start_index: i32, tick_spacing: u16) -> i32 {
        let m = tick_array_start_index.abs() % max_tick_in_tickarray_bitmap(tick_spacing);
        let mut tick_array_offset_in_bitmap = m / TickArrayState::tick_count(tick_spacing);
        if tick_array_start_index < 0 && m != 0 {
            tick_array_offset_in_bitmap = TICK_ARRAY_BITMAP_SIZE - tick_array_offset_in_bitmap;
        }
        tick_array_offset_in_bitmap
    }
}

/// `DynamicFeeInfo`, the pool's dynamic-fee state.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct DynamicFeeInfo {
    pub filter_period: u16,
    pub decay_period: u16,
    pub reduction_factor: u16,
    pub dynamic_fee_control: u32,
    pub max_volatility_accumulator: u32,
    pub tick_spacing_index_reference: i32,
    pub volatility_reference: u32,
    pub volatility_accumulator: u32,
    pub last_update_timestamp: u64,
}

impl DynamicFeeInfo {
    pub fn update_volatility_accumulator(&mut self, tick_spacing_index: i32) -> Result<()> {
        let index_delta = (self.tick_spacing_index_reference - tick_spacing_index).unsigned_abs();
        let volatility_accumulator = u64::from(self.volatility_reference)
            + u64::from(index_delta) * u64::from(VOLATILITY_ACCUMULATOR_SCALE);
        self.volatility_accumulator = std::cmp::min(
            volatility_accumulator,
            u64::from(self.max_volatility_accumulator),
        ) as u32;
        Ok(())
    }

    pub fn update_reference(
        &mut self,
        tick_spacing_index: i32,
        current_timestamp: u64,
    ) -> Result<()> {
        let time_since_reference_update =
            current_timestamp.saturating_sub(self.last_update_timestamp);
        if time_since_reference_update < self.filter_period as u64 {
        } else if time_since_reference_update < self.decay_period as u64 {
            self.tick_spacing_index_reference = tick_spacing_index;
            self.volatility_reference =
                (u64::from(self.volatility_accumulator) * u64::from(self.reduction_factor)
                    / u64::from(REDUCTION_FACTOR_DENOMINATOR)) as u32;
            self.last_update_timestamp = current_timestamp;
        } else {
            self.tick_spacing_index_reference = tick_spacing_index;
            self.volatility_reference = 0;
            self.last_update_timestamp = current_timestamp;
        }
        Ok(())
    }
}

// tick_array.rs
pub fn get_fee_growth_inside(
    tick_lower: &TickState,
    tick_upper: &TickState,
    tick_current: i32,
    fee_growth_global_0_x64: u128,
    fee_growth_global_1_x64: u128,
) -> (u128, u128) {
    // calculate fee growth below
    let (fee_growth_below_0_x64, fee_growth_below_1_x64) = if tick_current >= tick_lower.tick {
        (
            tick_lower.fee_growth_outside_0_x64,
            tick_lower.fee_growth_outside_1_x64,
        )
    } else {
        (
            fee_growth_global_0_x64.wrapping_sub(tick_lower.fee_growth_outside_0_x64),
            fee_growth_global_1_x64.wrapping_sub(tick_lower.fee_growth_outside_1_x64),
        )
    };

    // Calculate fee growth above
    let (fee_growth_above_0_x64, fee_growth_above_1_x64) = if tick_current < tick_upper.tick {
        (
            tick_upper.fee_growth_outside_0_x64,
            tick_upper.fee_growth_outside_1_x64,
        )
    } else {
        (
            fee_growth_global_0_x64.wrapping_sub(tick_upper.fee_growth_outside_0_x64),
            fee_growth_global_1_x64.wrapping_sub(tick_upper.fee_growth_outside_1_x64),
        )
    };
    let fee_growth_inside_0_x64 = fee_growth_global_0_x64
        .wrapping_sub(fee_growth_below_0_x64)
        .wrapping_sub(fee_growth_above_0_x64);
    let fee_growth_inside_1_x64 = fee_growth_global_1_x64
        .wrapping_sub(fee_growth_below_1_x64)
        .wrapping_sub(fee_growth_above_1_x64);

    (fee_growth_inside_0_x64, fee_growth_inside_1_x64)
}

// instructions/increase_liquidity.rs
pub fn calculate_latest_token_fees(
    last_total_fees: u64,
    fee_growth_inside_last_x64: u128,
    fee_growth_inside_latest_x64: u128,
    liquidity: u128,
) -> Result<u64> {
    let fee_growth_delta =
        U128::from(fee_growth_inside_latest_x64.wrapping_sub(fee_growth_inside_last_x64))
            .mul_div_floor(U128::from(liquidity), U128::from(fixed_point_64::Q64))
            .ok_or(ErrorCode::CalculateOverflow)?
            .to_underflow_u64();
    last_total_fees
        .checked_add(fee_growth_delta)
        .ok_or(ErrorCode::CalculateOverflow.into())
}

pub fn tick_spacing_index_from_tick(tick_index: i32, tick_spacing: u16) -> i32 {
    let tick_spacing = i32::from(tick_spacing);
    if tick_index % tick_spacing == 0 || tick_index >= 0 {
        tick_index / tick_spacing
    } else {
        tick_index / tick_spacing - 1
    }
}

/// What a swap reads of `PoolState`.
#[derive(Debug, Clone)]
pub struct PoolState {
    pub tick_spacing: u16,
    pub liquidity: u128,
    pub sqrt_price_x64: u128,
    pub tick_current: i32,
    pub status: u8,
    pub fee_on: u8,
    pub tick_array_bitmap: [u64; 16],
    pub open_time: u64,
    pub dynamic_fee_info: DynamicFeeInfo,
}

/// Pool status bits: a set bit disables the operation.
pub const STATUS_SWAP: u8 = 4;

impl PoolState {
    pub fn get_status_by_bit(&self, bit: u8) -> bool {
        let status = 1u8 << bit;
        self.status & status == 0
    }

    pub fn get_dynamic_fee_info(&self) -> Option<DynamicFeeInfo> {
        if self.dynamic_fee_info == DynamicFeeInfo::default() {
            return None;
        }
        Some(self.dynamic_fee_info)
    }

    pub fn is_fee_on_input(&self, zero_for_one: bool) -> bool {
        match self.fee_on {
            0 => true,
            1 => zero_for_one,
            2 => !zero_for_one,
            _ => true, // default to FromInput
        }
    }

    pub fn is_fee_on_token0(&self, zero_for_one: bool) -> bool {
        match self.fee_on {
            0 => zero_for_one,
            1 => true,
            2 => false,
            _ => zero_for_one,
        }
    }

    pub fn get_first_initialized_tick_array(
        &self,
        tickarray_bitmap_extension: &Option<TickArrayBitmapExtension>,
        zero_for_one: bool,
    ) -> Result<(bool, i32)> {
        let (is_initialized, start_index) =
            if self.is_overflow_default_tickarray_bitmap(vec![self.tick_current]) {
                let extension = tickarray_bitmap_extension
                    .as_ref()
                    .ok_or(ErrorCode::MissingTickArrayBitmapExtensionAccount)?;
                extension.check_tick_array_is_initialized(
                    TickArrayState::get_array_start_index(self.tick_current, self.tick_spacing),
                    self.tick_spacing,
                )?
            } else {
                check_current_tick_array_is_initialized(
                    U1024(self.tick_array_bitmap),
                    self.tick_current,
                    self.tick_spacing.into(),
                )?
            };
        if is_initialized {
            return Ok((true, start_index));
        }
        let next_start_index = self
            .next_initialized_tick_array_start_index(
                tickarray_bitmap_extension,
                TickArrayState::get_array_start_index(self.tick_current, self.tick_spacing),
                zero_for_one,
            )?
            .ok_or(ErrorCode::InsufficientLiquidityForDirection)?;
        Ok((false, next_start_index))
    }

    pub fn next_initialized_tick_array_start_index(
        &self,
        tickarray_bitmap_extension: &Option<TickArrayBitmapExtension>,
        mut last_tick_array_start_index: i32,
        zero_for_one: bool,
    ) -> Result<Option<i32>> {
        last_tick_array_start_index =
            TickArrayState::get_array_start_index(last_tick_array_start_index, self.tick_spacing);

        loop {
            let (is_found, start_index) =
                tick_array_bit_map::next_initialized_tick_array_start_index(
                    U1024(self.tick_array_bitmap),
                    last_tick_array_start_index,
                    self.tick_spacing,
                    zero_for_one,
                )?;
            if is_found {
                return Ok(Some(start_index));
            }
            if self.tick_spacing >= 15 {
                return Ok(None);
            }
            last_tick_array_start_index = start_index;

            let extension = tickarray_bitmap_extension
                .as_ref()
                .ok_or(ErrorCode::MissingTickArrayBitmapExtensionAccount)?;

            let (is_found, start_index) = extension.next_initialized_tick_array_from_one_bitmap(
                last_tick_array_start_index,
                self.tick_spacing,
                zero_for_one,
            )?;
            if is_found {
                return Ok(Some(start_index));
            }
            last_tick_array_start_index = start_index;

            if last_tick_array_start_index < tick_math::MIN_TICK
                || last_tick_array_start_index > tick_math::MAX_TICK
            {
                return Ok(None);
            }
        }
    }

    pub fn is_overflow_default_tickarray_bitmap(&self, tick_indexs: Vec<i32>) -> bool {
        let (min_tick_array_start_index_boundary, max_tick_array_index_boundary) =
            self.tick_array_start_index_range();
        for tick_index in tick_indexs {
            let tick_array_start_index =
                TickArrayState::get_array_start_index(tick_index, self.tick_spacing);
            if tick_array_start_index >= max_tick_array_index_boundary
                || tick_array_start_index < min_tick_array_start_index_boundary
            {
                return true;
            }
        }
        false
    }

    // the range of tick array start index that default tickarray bitmap can represent
    // if tick_spacing = 1, the result range is [-30720, 30720)
    pub fn tick_array_start_index_range(&self) -> (i32, i32) {
        // the range of ticks that default tickarrary can represent
        let mut max_tick_boundary =
            tick_array_bit_map::max_tick_in_tickarray_bitmap(self.tick_spacing);
        let mut min_tick_boundary = -max_tick_boundary;
        if max_tick_boundary > tick_math::MAX_TICK {
            max_tick_boundary =
                TickArrayState::get_array_start_index(tick_math::MAX_TICK, self.tick_spacing);
            // find the next tick array start index
            max_tick_boundary = max_tick_boundary + TickArrayState::tick_count(self.tick_spacing);
        }
        if min_tick_boundary < tick_math::MIN_TICK {
            min_tick_boundary =
                TickArrayState::get_array_start_index(tick_math::MIN_TICK, self.tick_spacing);
        }
        (min_tick_boundary, max_tick_boundary)
    }
}
