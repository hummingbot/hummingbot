//! Ported from MeteoraAg/dynamic-bonding-curve-sdk
//! packages/dynamic-bonding-curve/src/math/swapQuote.ts (the SwapQuote V2
//! half) and services/pool.ts (`swapQuote2`, `getQuoteFromInputAmount`,
//! `getQuoteFromOutputAmount`) @ a28b7239e71899eb52ff7aacac4dec90441885c4
//! (MIT, see NOTICE).
//!
//! A swap on a DBC virtual pool: the fee, and the walk along the curve's
//! segments from the pool's sqrt price toward the migration price.

use super::curve::{
    delta_amount_base, delta_amount_quote, next_sqrt_price_from_input, next_sqrt_price_from_output,
};
use super::fee::{
    fee_mode, fee_on_amount, included_fee_amount, split_fees, total_fee_numerator, FeeMode,
    TradeDirection,
};
use super::num::{add, big, mul, sub, to_u128, to_u64, Big, Rounding};
use super::{CurvePoint, PoolSnapshot, QuoteConfig, QuoteError};

/// What a swap names: exact in, partial fill (up to the migration
/// threshold, the rest left with the trader), or exact out.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SwapMode {
    ExactIn { amount_in: u64 },
    PartialFill { amount_in: u64 },
    ExactOut { amount_out: u64 },
}

impl SwapMode {
    /// The program's `swap_mode` argument of `swap2`.
    pub fn code(&self) -> u8 {
        match self {
            SwapMode::ExactIn { .. } => 0,
            SwapMode::PartialFill { .. } => 1,
            SwapMode::ExactOut { .. } => 2,
        }
    }
}

/// `SwapQuote2Result`, in raw units. `minimum_amount_out` is set for exact
/// in and partial fill, `maximum_amount_in` for exact out.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SwapQuote {
    pub amount_left: u64,
    pub included_fee_input_amount: u64,
    pub excluded_fee_input_amount: u64,
    pub output_amount: u64,
    pub next_sqrt_price: u128,
    pub trading_fee: u64,
    pub protocol_fee: u64,
    pub referral_fee: u64,
    pub minimum_amount_out: Option<u64>,
    pub maximum_amount_in: Option<u64>,
}

/// A swap result before its slippage bound (`SwapResult2`), still wide.
struct SwapResult {
    amount_left: Big,
    included_fee_input_amount: Big,
    excluded_fee_input_amount: Big,
    output_amount: Big,
    next_sqrt_price: Big,
    trading_fee: Big,
    protocol_fee: Big,
    referral_fee: Big,
}

struct SwapAmount {
    output_amount: Big,
    next_sqrt_price: Big,
    amount_left: Big,
}

/// `swapQuote2` on `pool` under `config`.
#[allow(clippy::too_many_arguments)]
pub fn quote(
    pool: &PoolSnapshot,
    config: &QuoteConfig,
    swap_base_for_quote: bool,
    mode: SwapMode,
    has_referral: bool,
    eligible_for_first_swap_with_min_fee: bool,
    current_point: u64,
    slippage_bps: u32,
) -> Result<SwapQuote, QuoteError> {
    if pool.quote_reserve >= config.migration_quote_threshold {
        return Err(QuoteError::PoolCompleted);
    }
    let amount = match mode {
        SwapMode::ExactIn { amount_in } | SwapMode::PartialFill { amount_in } => amount_in,
        SwapMode::ExactOut { amount_out } => amount_out,
    };
    if amount == 0 {
        return Err(QuoteError::AmountZero);
    }
    let direction = if swap_base_for_quote {
        TradeDirection::BaseToQuote
    } else {
        TradeDirection::QuoteToBase
    };
    let fees = fee_mode(config.collect_fee_mode, direction, has_referral);
    let ctx = Ctx {
        pool,
        config,
        fees,
        direction,
        current_point,
        eligible: eligible_for_first_swap_with_min_fee,
    };
    let slippage = Big::from(slippage_bps);
    let bps = Big::from(10_000u32);
    match mode {
        SwapMode::ExactIn { amount_in } | SwapMode::PartialFill { amount_in } => {
            let result = if matches!(mode, SwapMode::ExactIn { .. }) {
                ctx.exact_input(big(u128::from(amount_in)))?
            } else {
                ctx.partial_input(big(u128::from(amount_in)))?
            };
            let minimum = if slippage_bps > 0 {
                let factor = sub(bps, slippage)?;
                mul(result.output_amount, factor)? / bps
            } else {
                result.output_amount
            };
            finish(result, Some(to_u64(minimum)?), None)
        }
        SwapMode::ExactOut { amount_out } => {
            let result = ctx.exact_output(big(u128::from(amount_out)))?;
            let maximum = if slippage_bps > 0 {
                mul(result.included_fee_input_amount, add(bps, slippage)?)? / bps
            } else {
                result.included_fee_input_amount
            };
            finish(result, None, Some(to_u64(maximum)?))
        }
    }
}

fn finish(
    r: SwapResult,
    minimum_amount_out: Option<u64>,
    maximum_amount_in: Option<u64>,
) -> Result<SwapQuote, QuoteError> {
    Ok(SwapQuote {
        amount_left: to_u64(r.amount_left)?,
        included_fee_input_amount: to_u64(r.included_fee_input_amount)?,
        excluded_fee_input_amount: to_u64(r.excluded_fee_input_amount)?,
        output_amount: to_u64(r.output_amount)?,
        next_sqrt_price: to_u128(r.next_sqrt_price)?,
        trading_fee: to_u64(r.trading_fee)?,
        protocol_fee: to_u64(r.protocol_fee)?,
        referral_fee: to_u64(r.referral_fee)?,
        minimum_amount_out,
        maximum_amount_in,
    })
}

struct Ctx<'a> {
    pool: &'a PoolSnapshot,
    config: &'a QuoteConfig,
    fees: FeeMode,
    direction: TradeDirection,
    current_point: u64,
    eligible: bool,
}

impl Ctx<'_> {
    fn fee_from_included(&self, amount: Big) -> Result<Big, QuoteError> {
        if self.eligible {
            return self.config.base_fee.min_base_fee_numerator();
        }
        let base = self
            .config
            .base_fee
            .base_fee_numerator_from_included_fee_amount(
                self.current_point,
                self.pool.activation_point,
                self.direction,
                amount,
            )?;
        total_fee_numerator(
            base,
            self.config.dynamic_fee,
            self.pool.volatility_accumulator,
        )
    }

    fn fee_from_excluded(&self, amount: Big) -> Result<Big, QuoteError> {
        if self.eligible {
            return self.config.base_fee.min_base_fee_numerator();
        }
        let base = self
            .config
            .base_fee
            .base_fee_numerator_from_excluded_fee_amount(
                self.current_point,
                self.pool.activation_point,
                self.direction,
                amount,
            )?;
        total_fee_numerator(
            base,
            self.config.dynamic_fee,
            self.pool.volatility_accumulator,
        )
    }

    fn walk_from_input(&self, amount_in: Big) -> Result<SwapAmount, QuoteError> {
        let sqrt_price = big(self.pool.sqrt_price);
        match self.direction {
            TradeDirection::BaseToQuote => {
                base_to_quote_from_amount_in(self.config, sqrt_price, amount_in)
            }
            TradeDirection::QuoteToBase => quote_to_base_from_amount_in(
                &self.config.curve,
                sqrt_price,
                amount_in,
                big(self.config.migration_sqrt_price),
            ),
        }
    }

    /// `getSwapResultFromExactInput`.
    fn exact_input(&self, amount_in: Big) -> Result<SwapResult, QuoteError> {
        let numerator = self.fee_from_included(amount_in)?;
        let mut trading_fee = Big::ZERO;
        let mut protocol_fee = Big::ZERO;
        let mut referral_fee = Big::ZERO;
        let actual_amount_in = if self.fees.fees_on_input {
            let f = fee_on_amount(numerator, amount_in, self.fees.has_referral)?;
            trading_fee = f.trading_fee;
            protocol_fee = f.protocol_fee;
            referral_fee = f.referral_fee;
            f.amount
        } else {
            amount_in
        };
        let walk = self.walk_from_input(actual_amount_in)?;
        if !walk.amount_left.is_zero() {
            return Err(QuoteError::InsufficientLiquidity);
        }
        let output_amount = if self.fees.fees_on_input {
            walk.output_amount
        } else {
            let f = fee_on_amount(numerator, walk.output_amount, self.fees.has_referral)?;
            trading_fee = f.trading_fee;
            protocol_fee = f.protocol_fee;
            referral_fee = f.referral_fee;
            f.amount
        };
        Ok(SwapResult {
            amount_left: walk.amount_left,
            included_fee_input_amount: amount_in,
            excluded_fee_input_amount: actual_amount_in,
            output_amount,
            next_sqrt_price: walk.next_sqrt_price,
            trading_fee,
            protocol_fee,
            referral_fee,
        })
    }

    /// `getSwapResultFromPartialInput`.
    fn partial_input(&self, amount_in: Big) -> Result<SwapResult, QuoteError> {
        let numerator = self.fee_from_included(amount_in)?;
        let mut trading_fee = Big::ZERO;
        let mut protocol_fee = Big::ZERO;
        let mut referral_fee = Big::ZERO;
        let mut actual_amount_in = if self.fees.fees_on_input {
            let f = fee_on_amount(numerator, amount_in, self.fees.has_referral)?;
            trading_fee = f.trading_fee;
            protocol_fee = f.protocol_fee;
            referral_fee = f.referral_fee;
            f.amount
        } else {
            amount_in
        };
        let walk = self.walk_from_input(actual_amount_in)?;
        let included_fee_input_amount = if !walk.amount_left.is_zero() {
            actual_amount_in = sub(actual_amount_in, walk.amount_left)?;
            if self.fees.fees_on_input {
                let partial_numerator = self.fee_from_excluded(actual_amount_in)?;
                let (included, fee) = included_fee_amount(partial_numerator, actual_amount_in)?;
                let (t, p, r) = split_fees(fee, self.fees.has_referral)?;
                trading_fee = t;
                protocol_fee = p;
                referral_fee = r;
                included
            } else {
                actual_amount_in
            }
        } else {
            amount_in
        };
        let output_amount = if self.fees.fees_on_input {
            walk.output_amount
        } else {
            let f = fee_on_amount(numerator, walk.output_amount, self.fees.has_referral)?;
            trading_fee = f.trading_fee;
            protocol_fee = f.protocol_fee;
            referral_fee = f.referral_fee;
            f.amount
        };
        Ok(SwapResult {
            amount_left: walk.amount_left,
            included_fee_input_amount,
            excluded_fee_input_amount: actual_amount_in,
            output_amount,
            next_sqrt_price: walk.next_sqrt_price,
            trading_fee,
            protocol_fee,
            referral_fee,
        })
    }

    /// `getSwapResultFromExactOutput`.
    fn exact_output(&self, amount_out: Big) -> Result<SwapResult, QuoteError> {
        let mut trading_fee = Big::ZERO;
        let mut protocol_fee = Big::ZERO;
        let mut referral_fee = Big::ZERO;
        let included_fee_out_amount = if self.fees.fees_on_input {
            amount_out
        } else {
            let numerator = self.fee_from_excluded(amount_out)?;
            let (included, fee) = included_fee_amount(numerator, amount_out)?;
            let (t, p, r) = split_fees(fee, self.fees.has_referral)?;
            trading_fee = t;
            protocol_fee = p;
            referral_fee = r;
            included
        };
        let sqrt_price = big(self.pool.sqrt_price);
        let walk = match self.direction {
            TradeDirection::BaseToQuote => {
                base_to_quote_from_amount_out(self.config, sqrt_price, included_fee_out_amount)?
            }
            TradeDirection::QuoteToBase => quote_to_base_from_amount_out(
                &self.config.curve,
                sqrt_price,
                included_fee_out_amount,
            )?,
        };
        let amount_in = walk.output_amount;
        if walk.next_sqrt_price > big(self.config.migration_sqrt_price) {
            return Err(QuoteError::InsufficientLiquidity);
        }
        let (excluded_fee_input_amount, included_fee_input_amount) = if self.fees.fees_on_input {
            let numerator = self.fee_from_excluded(amount_in)?;
            let (included, fee) = included_fee_amount(numerator, amount_in)?;
            let (t, p, r) = split_fees(fee, self.fees.has_referral)?;
            trading_fee = t;
            protocol_fee = p;
            referral_fee = r;
            (amount_in, included)
        } else {
            (amount_in, amount_in)
        };
        Ok(SwapResult {
            amount_left: Big::ZERO,
            included_fee_input_amount,
            excluded_fee_input_amount,
            output_amount: amount_out,
            next_sqrt_price: walk.next_sqrt_price,
            trading_fee,
            protocol_fee,
            referral_fee,
        })
    }
}

fn point(curve: &[CurvePoint], i: usize) -> Result<(Big, Big), QuoteError> {
    curve
        .get(i)
        .map(|p| (big(p.sqrt_price), big(p.liquidity)))
        .ok_or_else(|| QuoteError::Math(format!("curve has no point {i}")))
}

/// `calculateBaseToQuoteFromAmountIn`: selling base walks the curve down.
fn base_to_quote_from_amount_in(
    config: &QuoteConfig,
    current_sqrt_price: Big,
    amount_in: Big,
) -> Result<SwapAmount, QuoteError> {
    let curve = &config.curve;
    let mut total_output = Big::ZERO;
    let mut current = current_sqrt_price;
    let mut amount_left = amount_in;

    for i in (0..curve.len().saturating_sub(1)).rev() {
        let (sqrt_i, liquidity_i) = point(curve, i)?;
        if sqrt_i.is_zero() || liquidity_i.is_zero() {
            continue;
        }
        if sqrt_i < current {
            let (_, liquidity_next) = point(curve, i + 1)?;
            let max_amount_in = delta_amount_base(sqrt_i, current, liquidity_next, Rounding::Up)?;
            if amount_left < max_amount_in {
                let next = next_sqrt_price_from_input(current, liquidity_next, amount_left, true)?;
                let output = delta_amount_quote(next, current, liquidity_next, Rounding::Down)?;
                total_output = add(total_output, output)?;
                current = next;
                amount_left = Big::ZERO;
                break;
            }
            let next = sqrt_i;
            let output = delta_amount_quote(next, current, liquidity_next, Rounding::Down)?;
            total_output = add(total_output, output)?;
            current = next;
            amount_left = sub(amount_left, max_amount_in)?;
        }
    }

    if !amount_left.is_zero() {
        let (_, liquidity_0) = point(curve, 0)?;
        let start = big(config.sqrt_start_price);
        let mut next = next_sqrt_price_from_input(current, liquidity_0, amount_left, true)?;
        if next < start {
            next = start;
            let amount = delta_amount_base(next, current, liquidity_0, Rounding::Up)?;
            amount_left = sub(amount_left, amount)?;
        } else {
            amount_left = Big::ZERO;
        }
        let output = delta_amount_quote(next, current, liquidity_0, Rounding::Down)?;
        total_output = add(total_output, output)?;
        current = next;
    }

    Ok(SwapAmount {
        output_amount: total_output,
        next_sqrt_price: current,
        amount_left,
    })
}

/// `calculateQuoteToBaseFromAmountIn`: buying base walks the curve up to
/// `stop_sqrt_price` (the migration price).
fn quote_to_base_from_amount_in(
    curve: &[CurvePoint],
    current_sqrt_price: Big,
    amount_in: Big,
    stop_sqrt_price: Big,
) -> Result<SwapAmount, QuoteError> {
    if amount_in.is_zero() {
        return Ok(SwapAmount {
            output_amount: Big::ZERO,
            next_sqrt_price: current_sqrt_price,
            amount_left: Big::ZERO,
        });
    }
    let mut total_output = Big::ZERO;
    let mut current = current_sqrt_price;
    let mut amount_left = amount_in;

    for i in 0..curve.len() {
        let (sqrt_i, liquidity_i) = point(curve, i)?;
        if sqrt_i.is_zero() || liquidity_i.is_zero() {
            break;
        }
        let reference = stop_sqrt_price.min(sqrt_i);
        if reference > current {
            let max_amount_in = delta_amount_quote(current, reference, liquidity_i, Rounding::Up)?;
            if amount_left < max_amount_in {
                let next = next_sqrt_price_from_input(current, liquidity_i, amount_left, false)?;
                let output = delta_amount_base(current, next, liquidity_i, Rounding::Down)?;
                total_output = add(total_output, output)?;
                current = next;
                amount_left = Big::ZERO;
                break;
            }
            let next = reference;
            let output = delta_amount_base(current, next, liquidity_i, Rounding::Down)?;
            total_output = add(total_output, output)?;
            current = next;
            amount_left = sub(amount_left, max_amount_in)?;
            if next == stop_sqrt_price {
                break;
            }
        }
    }

    Ok(SwapAmount {
        output_amount: total_output,
        next_sqrt_price: current,
        amount_left,
    })
}

/// `calculateBaseToQuoteFromAmountOut`: the base in for `out_amount` quote.
fn base_to_quote_from_amount_out(
    config: &QuoteConfig,
    current_sqrt_price: Big,
    out_amount: Big,
) -> Result<SwapAmount, QuoteError> {
    let curve = &config.curve;
    let mut current = current_sqrt_price;
    let mut amount_left = out_amount;
    let mut total_in = Big::ZERO;

    for i in (0..curve.len().saturating_sub(1)).rev() {
        let (sqrt_i, liquidity_i) = point(curve, i)?;
        if sqrt_i.is_zero() || liquidity_i.is_zero() {
            continue;
        }
        if sqrt_i < current {
            let (_, liquidity_next) = point(curve, i + 1)?;
            let max_amount_out =
                delta_amount_quote(sqrt_i, current, liquidity_next, Rounding::Down)?;
            if amount_left < max_amount_out {
                let next = next_sqrt_price_from_output(current, liquidity_next, amount_left, true)?;
                let amount = delta_amount_base(next, current, liquidity_next, Rounding::Up)?;
                total_in = add(total_in, amount)?;
                current = next;
                amount_left = Big::ZERO;
                break;
            }
            let next = sqrt_i;
            let amount = delta_amount_base(next, current, liquidity_next, Rounding::Up)?;
            total_in = add(total_in, amount)?;
            current = next;
            amount_left = sub(amount_left, max_amount_out)?;
        }
    }

    if !amount_left.is_zero() {
        let (_, liquidity_0) = point(curve, 0)?;
        let start = big(config.sqrt_start_price);
        let max_amount_out = delta_amount_quote(start, current, liquidity_0, Rounding::Down)?;
        if amount_left > max_amount_out {
            return Err(QuoteError::InsufficientLiquidity);
        }
        let next = next_sqrt_price_from_output(current, liquidity_0, amount_left, true)?;
        if next < start {
            return Err(QuoteError::InsufficientLiquidity);
        }
        let amount = delta_amount_base(next, current, liquidity_0, Rounding::Up)?;
        total_in = add(total_in, amount)?;
        current = next;
    }

    Ok(SwapAmount {
        output_amount: total_in,
        next_sqrt_price: current,
        amount_left: Big::ZERO,
    })
}

/// `calculateQuoteToBaseFromAmountOut`: the quote in for `out_amount` base.
fn quote_to_base_from_amount_out(
    curve: &[CurvePoint],
    current_sqrt_price: Big,
    out_amount: Big,
) -> Result<SwapAmount, QuoteError> {
    let mut total_in = Big::ZERO;
    let mut current = current_sqrt_price;
    let mut amount_left = out_amount;

    for i in 0..curve.len() {
        let (sqrt_i, liquidity_i) = point(curve, i)?;
        if sqrt_i.is_zero() || liquidity_i.is_zero() {
            break;
        }
        if sqrt_i > current {
            let max_amount_out = delta_amount_base(current, sqrt_i, liquidity_i, Rounding::Down)?;
            if amount_left < max_amount_out {
                let next = next_sqrt_price_from_output(current, liquidity_i, amount_left, false)?;
                let amount = delta_amount_quote(current, next, liquidity_i, Rounding::Up)?;
                total_in = add(total_in, amount)?;
                current = next;
                amount_left = Big::ZERO;
                break;
            }
            let next = sqrt_i;
            let amount = delta_amount_quote(current, next, liquidity_i, Rounding::Up)?;
            total_in = add(total_in, amount)?;
            current = next;
            amount_left = sub(amount_left, max_amount_out)?;
        }
    }

    if !amount_left.is_zero() {
        return Err(QuoteError::NotEnoughLiquidity);
    }
    Ok(SwapAmount {
        output_amount: total_in,
        next_sqrt_price: current,
        amount_left: Big::ZERO,
    })
}

/// `getMigrationThresholdPrice`: the sqrt price at which the curve has taken
/// in `migration_threshold` quote — where a config built off chain stops.
pub fn migration_threshold_sqrt_price(
    migration_threshold: u64,
    sqrt_start_price: u128,
    curve: &[CurvePoint],
) -> Result<u128, QuoteError> {
    let threshold = big(u128::from(migration_threshold));
    let (sqrt_0, liquidity_0) =
        point(curve, 0).map_err(|_| QuoteError::Math("Curve is empty".into()))?;
    let mut next = big(sqrt_start_price);
    let total = delta_amount_quote(next, sqrt_0, liquidity_0, Rounding::Up)?;
    if total > threshold {
        next = next_sqrt_price_from_input(next, liquidity_0, threshold, false)?;
    } else {
        let mut amount_left = sub(threshold, total)?;
        next = sqrt_0;
        for i in 1..curve.len() {
            let (sqrt_i, liquidity_i) = point(curve, i)?;
            let max_amount = delta_amount_quote(next, sqrt_i, liquidity_i, Rounding::Up)?;
            if max_amount > amount_left {
                next = next_sqrt_price_from_input(next, liquidity_i, amount_left, false)?;
                amount_left = Big::ZERO;
                break;
            }
            amount_left = sub(amount_left, max_amount)?;
            next = sqrt_i;
        }
        if !amount_left.is_zero() {
            return Err(QuoteError::Math(format!(
                "Not enough liquidity, migrationThreshold: {migration_threshold}  amountLeft: {amount_left}"
            )));
        }
    }
    to_u128(next)
}
