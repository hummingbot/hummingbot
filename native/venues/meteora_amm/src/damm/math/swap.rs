//! Ported from MeteoraAg/damm-v2-sdk src/math/swapQuote.ts, the swap parts of
//! src/helpers/utils.ts (`getAmountWithSlippage`, `getPriceImpact`,
//! `getPriceFromSqrtPrice`) and src/helpers/common.ts (`isSwapEnabled`)
//! @ 45009e04539b48b0a8e05fede83d5b5f76c8d286 (MIT, see NOTICE).

use condor_tx_core::{Error, Result};

use super::fees::{
    fee_mode, fee_on_amount, included_fee_amount, max_fee_numerator, split_fees,
    total_trading_fee_from_excluded_fee_amount, total_trading_fee_from_included_fee_amount,
    CollectFeeMode, FeeMode, SplitFees, TradeDirection,
};
use super::js_decimal::JsDecimal;
use super::liquidity::{compounding_sqrt_price, LiquidityHandler};
use super::transfer_fee::{
    transfer_fee_excluded_amount, transfer_fee_included_amount, MintTransferFee,
};
use super::utils::{add, big, mul, sub, to_u128, to_u64, Big, BASIS_POINT_MAX};
use crate::cp_amm::accounts::Pool;

/// A pool's `activation_type`: 0 slots, 1 unix seconds.
pub fn current_point(
    activation_type: u8,
    current_slot: u64,
    current_timestamp: u64,
) -> Result<u64> {
    match activation_type {
        0 => Ok(current_slot),
        1 => Ok(current_timestamp),
        t => Err(Error::new(format!("invalid activation type {t}"))),
    }
}

/// `isSwapEnabled`: the pool is enabled (`pool_status` 0) and activated.
pub fn is_swap_enabled(pool: &Pool, current_point: u64) -> bool {
    pool.pool_status == 0 && current_point >= pool.activation_point
}

/// How much a swap names: what goes in, some of what goes in, or what comes out.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SwapMode {
    ExactIn { amount_in: u64 },
    PartialFill { amount_in: u64 },
    ExactOut { amount_out: u64 },
}

/// `SwapResult2`: one swap's amounts and fees, in raw units.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SwapResult {
    pub amount_left: u64,
    pub included_fee_input_amount: u64,
    pub excluded_fee_input_amount: u64,
    pub output_amount: u64,
    pub next_sqrt_price: u128,
    pub fees: SplitFees,
}

/// `Quote2Result`: a swap result with its slippage bound and price impact.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SwapQuote {
    pub result: SwapResult,
    /// ExactIn and PartialFill: the least output the swap accepts.
    pub minimum_amount_out: Option<u64>,
    /// ExactOut: the most input the swap may take.
    pub maximum_amount_in: Option<u64>,
    /// Percent worse than the spot price (`Number(priceImpact.toString())`).
    pub price_impact: f64,
}

struct Leg {
    amount_left: Big,
    included_fee_input_amount: Big,
    excluded_fee_input_amount: Big,
    output_amount: Big,
    next_sqrt_price: Big,
    fees: SplitFees,
}

impl Leg {
    fn finish(self) -> Result<SwapResult> {
        Ok(SwapResult {
            amount_left: to_u64(self.amount_left, "amount left")?,
            included_fee_input_amount: to_u64(
                self.included_fee_input_amount,
                "included fee input",
            )?,
            excluded_fee_input_amount: to_u64(
                self.excluded_fee_input_amount,
                "excluded fee input",
            )?,
            output_amount: to_u64(self.output_amount, "output amount")?,
            next_sqrt_price: to_u128(self.next_sqrt_price, "next sqrt price")?,
            fees: self.fees,
        })
    }
}

fn direction(a_to_b: bool) -> TradeDirection {
    if a_to_b {
        TradeDirection::AtoB
    } else {
        TradeDirection::BtoA
    }
}

/// `applySwapResult`: a compounding pool's price after the swap.
fn apply_swap_result(pool: &Pool, leg: &Leg, mode: &FeeMode, a_to_b: bool) -> Result<Big> {
    if CollectFeeMode::from_u8(pool.collect_fee_mode)? != CollectFeeMode::Compounding {
        return Ok(leg.next_sqrt_price);
    }
    let trading_fee = add(big(leg.fees.claiming_fee), big(leg.fees.compounding_fee))?;
    let included_fee_output = if mode.fees_on_input {
        leg.output_amount
    } else {
        add(
            add(
                add(leg.output_amount, trading_fee)?,
                big(leg.fees.protocol_fee),
            )?,
            big(leg.fees.referral_fee),
        )?
    };
    let (a, b) = if a_to_b {
        (
            add(big(pool.token_a_amount), leg.excluded_fee_input_amount)?,
            sub(big(pool.token_b_amount), included_fee_output)?,
        )
    } else {
        (
            sub(big(pool.token_a_amount), included_fee_output)?,
            add(big(pool.token_b_amount), leg.excluded_fee_input_amount)?,
        )
    };
    let b = add(b, big(leg.fees.compounding_fee))?;
    compounding_sqrt_price(a, b)
}

fn trade_fee_from_included(
    pool: &Pool,
    current_point: u64,
    amount: Big,
    d: TradeDirection,
) -> Result<Big> {
    total_trading_fee_from_included_fee_amount(
        &pool.pool_fees,
        current_point,
        pool.activation_point,
        amount,
        d,
        max_fee_numerator(pool.fee_version)?,
        pool.pool_fees.init_sqrt_price,
        pool.sqrt_price,
    )
}

fn trade_fee_from_excluded(
    pool: &Pool,
    current_point: u64,
    amount: Big,
    d: TradeDirection,
) -> Result<Big> {
    total_trading_fee_from_excluded_fee_amount(
        &pool.pool_fees,
        current_point,
        pool.activation_point,
        amount,
        d,
        max_fee_numerator(pool.fee_version)?,
        pool.pool_fees.init_sqrt_price,
        pool.sqrt_price,
    )
}

/// `getSwapResultFromExactInput`.
pub fn swap_result_from_exact_input(
    pool: &Pool,
    amount_in: Big,
    mode: &FeeMode,
    a_to_b: bool,
    current_point: u64,
) -> Result<SwapResult> {
    let handler = LiquidityHandler::of(pool)?;
    let d = direction(a_to_b);
    let trade_fee = trade_fee_from_included(pool, current_point, amount_in, d)?;
    let mut fees = SplitFees::default();
    let actual_in = if mode.fees_on_input {
        let f = fee_on_amount(&pool.pool_fees, amount_in, trade_fee, mode.has_referral)?;
        fees = f.fees;
        f.amount
    } else {
        amount_in
    };
    let swap = handler.from_amount_in(a_to_b, actual_in)?;
    let output = if mode.fees_on_input {
        swap.amount
    } else {
        let f = fee_on_amount(&pool.pool_fees, swap.amount, trade_fee, mode.has_referral)?;
        fees = f.fees;
        f.amount
    };
    let mut leg = Leg {
        amount_left: swap.amount_left,
        included_fee_input_amount: amount_in,
        excluded_fee_input_amount: actual_in,
        output_amount: output,
        next_sqrt_price: swap.next_sqrt_price,
        fees,
    };
    leg.next_sqrt_price = apply_swap_result(pool, &leg, mode, a_to_b)?;
    leg.finish()
}

/// `getSwapResultFromPartialInput`.
pub fn swap_result_from_partial_input(
    pool: &Pool,
    amount_in: Big,
    mode: &FeeMode,
    a_to_b: bool,
    current_point: u64,
) -> Result<SwapResult> {
    let handler = LiquidityHandler::of(pool)?;
    let d = direction(a_to_b);
    let trade_fee = trade_fee_from_included(pool, current_point, amount_in, d)?;
    let mut fees = SplitFees::default();
    let mut actual_in = if mode.fees_on_input {
        let f = fee_on_amount(&pool.pool_fees, amount_in, trade_fee, mode.has_referral)?;
        fees = f.fees;
        f.amount
    } else {
        amount_in
    };
    let swap = handler.from_partial_amount_in(a_to_b, actual_in)?;
    let included_fee_input = if !swap.amount_left.is_zero() {
        actual_in = sub(actual_in, swap.amount_left)?;
        if mode.fees_on_input {
            let n = trade_fee_from_excluded(pool, current_point, actual_in, d)?;
            let (included, fee) = included_fee_amount(n, actual_in)?;
            fees = split_fees(&pool.pool_fees, fee, mode.has_referral)?;
            included
        } else {
            actual_in
        }
    } else {
        amount_in
    };
    let output = if mode.fees_on_input {
        swap.amount
    } else {
        let f = fee_on_amount(&pool.pool_fees, swap.amount, trade_fee, mode.has_referral)?;
        fees = f.fees;
        f.amount
    };
    let mut leg = Leg {
        amount_left: swap.amount_left,
        included_fee_input_amount: included_fee_input,
        excluded_fee_input_amount: actual_in,
        output_amount: output,
        next_sqrt_price: swap.next_sqrt_price,
        fees,
    };
    leg.next_sqrt_price = apply_swap_result(pool, &leg, mode, a_to_b)?;
    leg.finish()
}

/// `getSwapResultFromExactOutput`.
pub fn swap_result_from_exact_output(
    pool: &Pool,
    amount_out: Big,
    mode: &FeeMode,
    a_to_b: bool,
    current_point: u64,
) -> Result<SwapResult> {
    let handler = LiquidityHandler::of(pool)?;
    let d = direction(a_to_b);
    let mut fees = SplitFees::default();
    let included_fee_out = if mode.fees_on_input {
        amount_out
    } else {
        let n = trade_fee_from_excluded(pool, current_point, amount_out, d)?;
        let (included, fee) = included_fee_amount(n, amount_out)?;
        fees = split_fees(&pool.pool_fees, fee, mode.has_referral)?;
        included
    };
    let swap = handler.from_amount_out(a_to_b, included_fee_out)?;
    let input = swap.amount;
    let included_fee_input = if mode.fees_on_input {
        let n = trade_fee_from_excluded(pool, current_point, input, d)?;
        let (included, fee) = included_fee_amount(n, input)?;
        fees = split_fees(&pool.pool_fees, fee, mode.has_referral)?;
        included
    } else {
        input
    };
    let mut leg = Leg {
        amount_left: Big::ZERO,
        included_fee_input_amount: included_fee_input,
        excluded_fee_input_amount: input,
        output_amount: amount_out,
        next_sqrt_price: swap.next_sqrt_price,
        fees,
    };
    leg.next_sqrt_price = apply_swap_result(pool, &leg, mode, a_to_b)?;
    leg.finish()
}

/// `getAmountWithSlippage`: the least output (ExactIn, PartialFill) or the
/// most input (ExactOut) at `slippage_bps`. The SDK takes the number as bps.
pub fn amount_with_slippage(amount: u64, slippage_bps: u32, exact_out: bool) -> Result<u64> {
    if slippage_bps == 0 {
        return Ok(amount);
    }
    let factor = if exact_out {
        BASIS_POINT_MAX + u64::from(slippage_bps)
    } else {
        BASIS_POINT_MAX
            .checked_sub(u64::from(slippage_bps))
            .ok_or_else(|| Error::new(format!("slippage of {slippage_bps} bps is over 100%")))?
    };
    to_u64(
        mul(big(amount), big(factor))? / big(BASIS_POINT_MAX),
        "amount with slippage",
    )
}

/// `getPriceFromSqrtPrice`: quote per base in natural units, as decimal.js
/// computes it (20 significant digits).
pub fn price_from_sqrt_price_decimal(
    sqrt_price: u128,
    token_a_decimal: u8,
    token_b_decimal: u8,
) -> Result<JsDecimal> {
    let s = JsDecimal::from_uint(sqrt_price);
    s.times(s)?
        .times(JsDecimal::ten_to(
            i64::from(token_a_decimal) - i64::from(token_b_decimal),
        ))?
        .divided_by(JsDecimal::pow_int(JsDecimal::from_uint(2u8), 128)?)
}

/// [`price_from_sqrt_price_decimal`] as a number (`Number(price.toString())`).
pub fn price_from_sqrt_price(
    sqrt_price: u128,
    token_a_decimal: u8,
    token_b_decimal: u8,
) -> Result<f64> {
    price_from_sqrt_price_decimal(sqrt_price, token_a_decimal, token_b_decimal)?.to_f64()
}

/// `getPriceImpact`, in percent.
pub fn price_impact(
    amount_in: u64,
    amount_out: u64,
    current_sqrt_price: u128,
    a_to_b: bool,
    token_a_decimal: u8,
    token_b_decimal: u8,
) -> Result<f64> {
    if amount_in == 0 {
        return Ok(0.0);
    }
    if amount_out == 0 {
        return Err(Error::new("amount out must be greater than 0"));
    }
    let spot = price_from_sqrt_price_decimal(current_sqrt_price, token_a_decimal, token_b_decimal)?;
    let (a, b) = (i64::from(token_a_decimal), i64::from(token_b_decimal));
    let execution = JsDecimal::from_uint(amount_in)
        .divided_by(JsDecimal::from_uint(amount_out))?
        .times(JsDecimal::ten_to(if a_to_b { b - a } else { a - b }))?;
    let actual = if a_to_b {
        JsDecimal::from_uint(1u8).divided_by(execution)?
    } else {
        execution
    };
    actual
        .minus(spot)?
        .abs()
        .divided_by(spot)?
        .times(JsDecimal::from_uint(100u8))?
        .to_f64()
}

/// The decimals and transfer fees a quote needs besides the pool.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct QuoteTokens<'a> {
    pub token_a_decimal: u8,
    pub token_b_decimal: u8,
    /// The input mint's transfer fee (Token-2022), if it has one.
    pub input_fee: Option<&'a MintTransferFee>,
    /// The output mint's transfer fee (Token-2022), if it has one.
    pub output_fee: Option<&'a MintTransferFee>,
}

/// `getQuote2`: a swap on `pool` at `current_point`, `a_to_b` or back.
pub fn swap_quote(
    pool: &Pool,
    current_point: u64,
    a_to_b: bool,
    swap_mode: SwapMode,
    has_referral: bool,
    slippage_bps: u32,
    tokens: QuoteTokens<'_>,
) -> Result<SwapQuote> {
    let amount = match swap_mode {
        SwapMode::ExactIn { amount_in } | SwapMode::PartialFill { amount_in } => amount_in,
        SwapMode::ExactOut { amount_out } => amount_out,
    };
    if amount == 0 {
        return Err(Error::new(match swap_mode {
            SwapMode::ExactOut { .. } => "amount out must be greater than 0",
            _ => "amount in must be greater than 0",
        }));
    }
    if !is_swap_enabled(pool, current_point) {
        return Err(Error::new("swap is disabled"));
    }
    let mode = fee_mode(
        CollectFeeMode::from_u8(pool.collect_fee_mode)?,
        direction(a_to_b),
        has_referral,
    );
    let (a_dec, b_dec) = (tokens.token_a_decimal, tokens.token_b_decimal);
    match swap_mode {
        SwapMode::ExactIn { amount_in } | SwapMode::PartialFill { amount_in } => {
            let partial = matches!(swap_mode, SwapMode::PartialFill { .. });
            let actual_in = transfer_fee_excluded_amount(big(amount_in), tokens.input_fee)?;
            let result = if partial {
                swap_result_from_partial_input(pool, actual_in, &mode, a_to_b, current_point)?
            } else {
                swap_result_from_exact_input(pool, actual_in, &mode, a_to_b, current_point)?
            };
            let out = to_u64(
                transfer_fee_excluded_amount(big(result.output_amount), tokens.output_fee)?,
                "output amount",
            )?;
            let impact_in = if partial {
                result.included_fee_input_amount
            } else {
                to_u64(actual_in, "input amount")?
            };
            Ok(SwapQuote {
                result,
                minimum_amount_out: Some(amount_with_slippage(out, slippage_bps, false)?),
                maximum_amount_in: None,
                price_impact: price_impact(impact_in, out, pool.sqrt_price, a_to_b, a_dec, b_dec)?,
            })
        }
        SwapMode::ExactOut { amount_out } => {
            let actual_out = transfer_fee_included_amount(big(amount_out), tokens.output_fee)?;
            let result =
                swap_result_from_exact_output(pool, actual_out, &mode, a_to_b, current_point)?;
            let actual_in = to_u64(
                transfer_fee_included_amount(
                    big(result.included_fee_input_amount),
                    tokens.input_fee,
                )?,
                "input amount",
            )?;
            Ok(SwapQuote {
                result,
                minimum_amount_out: None,
                maximum_amount_in: Some(amount_with_slippage(actual_in, slippage_bps, true)?),
                price_impact: price_impact(
                    actual_in,
                    to_u64(actual_out, "output amount")?,
                    pool.sqrt_price,
                    a_to_b,
                    a_dec,
                    b_dec,
                )?,
            })
        }
    }
}
