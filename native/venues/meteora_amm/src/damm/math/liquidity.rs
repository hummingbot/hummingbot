//! Ported from MeteoraAg/damm-v2-sdk src/math/liquidity/liquidityHandler.ts,
//! concentratedLiquidity.ts and compoundingLiquidity.ts
//! @ 45009e04539b48b0a8e05fede83d5b5f76c8d286 (MIT, see NOTICE).
//!
//! A DAMM v2 pool holds its liquidity one of two ways: over a price range
//! (`BothToken` and `OnlyB` pools, the concentrated handler) or as plain
//! reserves (`Compounding` pools, constant product on `token_a_amount` and
//! `token_b_amount`).

use condor_tx_core::{Error, Result};

use super::fees::CollectFeeMode;
use super::utils::{add, big, div, mul, mul_div, sqrt, sub, u64_max, Big, Rounding, SCALE_OFFSET};

/// What a swap leg moves: output for an input, or input for an output.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SwapAmount {
    /// Output for an input leg; input for an output leg.
    pub amount: Big,
    pub next_sqrt_price: Big,
    pub amount_left: Big,
}

fn price_range_violation() -> Error {
    Error::new("trade is over the pool's price range")
}

// ── concentrated ──────────────────────────────────────────────────────────────

/// `getAmountBFromLiquidityDeltaForConcentratedLiquidity`.
pub fn concentrated_amount_b(
    lower: Big,
    upper: Big,
    liquidity: Big,
    rounding: Rounding,
) -> Result<Big> {
    let prod = mul(liquidity, sub(upper, lower)?)?;
    let shift = SCALE_OFFSET * 2;
    Ok(match rounding {
        Rounding::Up => {
            let denominator = big(1u8) << shift;
            div(add(prod, sub(denominator, big(1u8))?)?, denominator)?
        }
        Rounding::Down => prod >> shift,
    })
}

/// `getAmountAFromLiquidityDeltaForConcentratedLiquidity`.
pub fn concentrated_amount_a(
    lower: Big,
    upper: Big,
    liquidity: Big,
    rounding: Rounding,
) -> Result<Big> {
    let denominator = mul(lower, upper)?;
    if denominator.is_zero() {
        return Err(Error::new(
            "math overflow: denominator must be greater than zero",
        ));
    }
    mul_div(liquidity, sub(upper, lower)?, denominator, rounding)
}

fn next_sqrt_price_from_amount_in_a_rounding_up(
    sqrt_price: Big,
    liquidity: Big,
    amount: Big,
) -> Result<Big> {
    if amount.is_zero() {
        return Ok(sqrt_price);
    }
    let denominator = add(liquidity, mul(amount, sqrt_price)?)?;
    mul_div(liquidity, sqrt_price, denominator, Rounding::Up)
}

fn next_sqrt_price_from_amount_out_a_rounding_up(
    sqrt_price: Big,
    liquidity: Big,
    amount: Big,
) -> Result<Big> {
    if amount.is_zero() {
        return Ok(sqrt_price);
    }
    let product = mul(amount, sqrt_price)?;
    let denominator = liquidity
        .checked_sub(product)
        .filter(|d| !d.is_zero())
        .ok_or_else(|| Error::new("math overflow: denominator is zero or negative"))?;
    mul_div(liquidity, sqrt_price, denominator, Rounding::Up)
}

fn next_sqrt_price_from_amount_in_b_rounding_down(
    sqrt_price: Big,
    liquidity: Big,
    amount: Big,
) -> Result<Big> {
    let quotient = div(amount << (SCALE_OFFSET * 2), liquidity)?;
    add(sqrt_price, quotient)
}

fn next_sqrt_price_from_amount_out_b_rounding_down(
    sqrt_price: Big,
    liquidity: Big,
    amount: Big,
) -> Result<Big> {
    let numerator = amount << (SCALE_OFFSET * 2);
    let quotient = div(sub(add(numerator, liquidity)?, big(1u8))?, liquidity)?;
    sqrt_price
        .checked_sub(quotient)
        .ok_or_else(|| Error::new("math overflow: sqrt price cannot be negative"))
}

fn check_positive(sqrt_price: Big, liquidity: Big) -> Result<()> {
    if sqrt_price.is_zero() {
        return Err(Error::new("sqrtPrice must be greater than 0"));
    }
    if liquidity.is_zero() {
        return Err(Error::new("liquidity must be greater than 0"));
    }
    Ok(())
}

/// `getNextSqrtPriceFromInput`.
pub fn next_sqrt_price_from_input(
    sqrt_price: Big,
    liquidity: Big,
    amount_in: Big,
    a_for_b: bool,
) -> Result<Big> {
    check_positive(sqrt_price, liquidity)?;
    if a_for_b {
        next_sqrt_price_from_amount_in_a_rounding_up(sqrt_price, liquidity, amount_in)
    } else {
        next_sqrt_price_from_amount_in_b_rounding_down(sqrt_price, liquidity, amount_in)
    }
}

/// `getNextSqrtPriceFromOutput`.
pub fn next_sqrt_price_from_output(
    sqrt_price: Big,
    liquidity: Big,
    amount_out: Big,
    a_for_b: bool,
) -> Result<Big> {
    check_positive(sqrt_price, liquidity)?;
    if a_for_b {
        next_sqrt_price_from_amount_out_b_rounding_down(sqrt_price, liquidity, amount_out)
    } else {
        next_sqrt_price_from_amount_out_a_rounding_up(sqrt_price, liquidity, amount_out)
    }
}

/// `getLiquidityDeltaFromAmountAForConcentratedLiquidity`.
pub fn concentrated_liquidity_from_amount_a(amount_a: Big, lower: Big, upper: Big) -> Result<Big> {
    div(mul(mul(amount_a, lower)?, upper)?, sub(upper, lower)?)
}

/// `getLiquidityDeltaFromAmountBForConcentratedLiquidity`.
pub fn concentrated_liquidity_from_amount_b(amount_b: Big, lower: Big, upper: Big) -> Result<Big> {
    div(amount_b << 128, sub(upper, lower)?)
}

// ── compounding ───────────────────────────────────────────────────────────────

/// `getSqrtPriceFromAmountsForCompoundingLiquidity`.
pub fn compounding_sqrt_price(token_a_amount: Big, token_b_amount: Big) -> Result<Big> {
    sqrt(div(token_b_amount << 128, token_a_amount)?)
}

// ── the handler a pool uses ───────────────────────────────────────────────────

/// A pool's liquidity as its collect fee mode holds it (`getLiquidityHandler`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LiquidityHandler {
    Concentrated {
        sqrt_min_price: Big,
        sqrt_max_price: Big,
        sqrt_price: Big,
        liquidity: Big,
    },
    Compounding {
        token_a_amount: Big,
        token_b_amount: Big,
        liquidity: Big,
    },
}

impl LiquidityHandler {
    pub fn of(pool: &crate::cp_amm::accounts::Pool) -> Result<Self> {
        Ok(match CollectFeeMode::from_u8(pool.collect_fee_mode)? {
            CollectFeeMode::Compounding => LiquidityHandler::Compounding {
                token_a_amount: big(pool.token_a_amount),
                token_b_amount: big(pool.token_b_amount),
                liquidity: big(pool.liquidity),
            },
            _ => LiquidityHandler::Concentrated {
                sqrt_min_price: big(pool.sqrt_min_price),
                sqrt_max_price: big(pool.sqrt_max_price),
                sqrt_price: big(pool.sqrt_price),
                liquidity: big(pool.liquidity),
            },
        })
    }

    /// `getAmountsForModifyLiquidity`.
    pub fn amounts_for_modify_liquidity(
        &self,
        liquidity_delta: Big,
        round: Rounding,
    ) -> Result<(Big, Big)> {
        match *self {
            LiquidityHandler::Concentrated {
                sqrt_min_price,
                sqrt_max_price,
                sqrt_price,
                ..
            } => Ok((
                concentrated_amount_a(sqrt_price, sqrt_max_price, liquidity_delta, round)?,
                concentrated_amount_b(sqrt_min_price, sqrt_price, liquidity_delta, round)?,
            )),
            LiquidityHandler::Compounding {
                token_a_amount,
                token_b_amount,
                liquidity,
            } => Ok((
                mul_div(liquidity_delta, token_a_amount, liquidity, round)?,
                mul_div(liquidity_delta, token_b_amount, liquidity, round)?,
            )),
        }
    }

    /// `calculateAtoBFromAmountIn` / `calculateBtoAFromAmountIn`.
    pub fn from_amount_in(&self, a_to_b: bool, amount_in: Big) -> Result<SwapAmount> {
        match *self {
            LiquidityHandler::Concentrated {
                sqrt_min_price,
                sqrt_max_price,
                sqrt_price,
                liquidity,
            } => {
                let next = next_sqrt_price_from_input(sqrt_price, liquidity, amount_in, a_to_b)?;
                let amount = if a_to_b {
                    if next < sqrt_min_price {
                        return Err(price_range_violation());
                    }
                    concentrated_amount_b(next, sqrt_price, liquidity, Rounding::Down)?
                } else {
                    if next > sqrt_max_price {
                        return Err(price_range_violation());
                    }
                    concentrated_amount_a(sqrt_price, next, liquidity, Rounding::Down)?
                };
                Ok(SwapAmount {
                    amount,
                    next_sqrt_price: next,
                    amount_left: Big::ZERO,
                })
            }
            LiquidityHandler::Compounding {
                token_a_amount,
                token_b_amount,
                ..
            } => {
                let (reserve_in, reserve_out) = if a_to_b {
                    (token_a_amount, token_b_amount)
                } else {
                    (token_b_amount, token_a_amount)
                };
                let amount = mul_div(
                    reserve_out,
                    amount_in,
                    add(reserve_in, amount_in)?,
                    Rounding::Down,
                )?;
                Ok(SwapAmount {
                    amount,
                    next_sqrt_price: Big::ZERO,
                    amount_left: Big::ZERO,
                })
            }
        }
    }

    /// `calculateAtoBFromPartialAmountIn` / `calculateBtoAFromPartialAmountIn`.
    pub fn from_partial_amount_in(&self, a_to_b: bool, amount_in: Big) -> Result<SwapAmount> {
        match *self {
            LiquidityHandler::Concentrated {
                sqrt_min_price,
                sqrt_max_price,
                sqrt_price,
                liquidity,
            } => {
                let max_amount_in = if a_to_b {
                    concentrated_amount_a(sqrt_min_price, sqrt_price, liquidity, Rounding::Up)?
                } else {
                    concentrated_amount_b(sqrt_price, sqrt_max_price, liquidity, Rounding::Up)?
                };
                let (consumed, next) = if amount_in >= max_amount_in {
                    (
                        max_amount_in,
                        if a_to_b {
                            sqrt_min_price
                        } else {
                            sqrt_max_price
                        },
                    )
                } else {
                    (
                        amount_in,
                        next_sqrt_price_from_input(sqrt_price, liquidity, amount_in, a_to_b)?,
                    )
                };
                let amount = if a_to_b {
                    concentrated_amount_b(next, sqrt_price, liquidity, Rounding::Down)?
                } else {
                    concentrated_amount_a(sqrt_price, next, liquidity, Rounding::Down)?
                };
                Ok(SwapAmount {
                    amount,
                    next_sqrt_price: next,
                    amount_left: sub(amount_in, consumed)?,
                })
            }
            LiquidityHandler::Compounding { .. } => self.from_amount_in(a_to_b, amount_in),
        }
    }

    /// `calculateAtoBFromAmountOut` / `calculateBtoAFromAmountOut`: the input
    /// (in `amount`) that buys `amount_out`.
    pub fn from_amount_out(&self, a_to_b: bool, amount_out: Big) -> Result<SwapAmount> {
        match *self {
            LiquidityHandler::Concentrated {
                sqrt_min_price,
                sqrt_max_price,
                sqrt_price,
                liquidity,
            } => {
                let next = next_sqrt_price_from_output(sqrt_price, liquidity, amount_out, a_to_b)?;
                let amount = if a_to_b {
                    if next < sqrt_min_price {
                        return Err(price_range_violation());
                    }
                    concentrated_amount_a(next, sqrt_price, liquidity, Rounding::Up)?
                } else {
                    if next > sqrt_max_price {
                        return Err(price_range_violation());
                    }
                    concentrated_amount_b(sqrt_price, next, liquidity, Rounding::Up)?
                };
                Ok(SwapAmount {
                    amount,
                    next_sqrt_price: next,
                    amount_left: Big::ZERO,
                })
            }
            LiquidityHandler::Compounding {
                token_a_amount,
                token_b_amount,
                ..
            } => {
                let (reserve_in, reserve_out) = if a_to_b {
                    (token_a_amount, token_b_amount)
                } else {
                    (token_b_amount, token_a_amount)
                };
                if amount_out >= reserve_out {
                    return Err(Error::new("insufficient liquidity"));
                }
                let amount = mul_div(
                    reserve_in,
                    amount_out,
                    sub(reserve_out, amount_out)?,
                    Rounding::Up,
                )?;
                Ok(SwapAmount {
                    amount,
                    next_sqrt_price: Big::ZERO,
                    amount_left: Big::ZERO,
                })
            }
        }
    }

    /// `getReservesAmount`.
    pub fn reserves(&self) -> Result<(Big, Big)> {
        match *self {
            LiquidityHandler::Concentrated {
                sqrt_min_price,
                sqrt_max_price,
                sqrt_price,
                liquidity,
            } => Ok((
                concentrated_amount_a(sqrt_price, sqrt_max_price, liquidity, Rounding::Up)?,
                concentrated_amount_b(sqrt_min_price, sqrt_price, liquidity, Rounding::Up)?,
            )),
            LiquidityHandler::Compounding {
                token_a_amount,
                token_b_amount,
                ..
            } => Ok((token_a_amount, token_b_amount)),
        }
    }

    /// `getMaxAmountIn`.
    pub fn max_amount_in(&self, a_to_b: bool) -> Result<Big> {
        match *self {
            LiquidityHandler::Concentrated {
                sqrt_min_price,
                sqrt_max_price,
                sqrt_price,
                liquidity,
            } => {
                let amount = if a_to_b {
                    concentrated_amount_a(sqrt_min_price, sqrt_price, liquidity, Rounding::Up)?
                } else {
                    concentrated_amount_b(sqrt_price, sqrt_max_price, liquidity, Rounding::Up)?
                };
                Ok(amount.min(u64_max()))
            }
            LiquidityHandler::Compounding { .. } => Ok(u64_max()),
        }
    }
}

// ── liquidity from amounts, amounts from liquidity ────────────────────────────

/// A pool's reserves and liquidity, which compounding math needs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Reserves {
    pub token_a_amount: Big,
    pub token_b_amount: Big,
    pub liquidity: Big,
}

/// `getLiquidityDeltaFromAmountA`.
pub fn liquidity_delta_from_amount_a(
    amount_a: Big,
    sqrt_price: Big,
    sqrt_max_price: Big,
    mode: CollectFeeMode,
    reserves: Reserves,
) -> Result<Big> {
    if mode == CollectFeeMode::Compounding {
        let r = reserves;
        return mul_div(amount_a, r.liquidity, r.token_a_amount, Rounding::Down);
    }
    concentrated_liquidity_from_amount_a(amount_a, sqrt_price, sqrt_max_price)
}

/// `getLiquidityDeltaFromAmountB`.
pub fn liquidity_delta_from_amount_b(
    amount_b: Big,
    sqrt_min_price: Big,
    sqrt_price: Big,
    mode: CollectFeeMode,
    reserves: Reserves,
) -> Result<Big> {
    if mode == CollectFeeMode::Compounding {
        let r = reserves;
        return mul_div(amount_b, r.liquidity, r.token_b_amount, Rounding::Down);
    }
    concentrated_liquidity_from_amount_b(amount_b, sqrt_min_price, sqrt_price)
}

/// `getAmountAFromLiquidityDelta`.
pub fn amount_a_from_liquidity_delta(
    sqrt_price: Big,
    sqrt_max_price: Big,
    liquidity_delta: Big,
    rounding: Rounding,
    mode: CollectFeeMode,
    reserves: Reserves,
) -> Result<Big> {
    if mode == CollectFeeMode::Compounding {
        let r = reserves;
        return mul_div(liquidity_delta, r.token_a_amount, r.liquidity, rounding);
    }
    concentrated_amount_a(sqrt_price, sqrt_max_price, liquidity_delta, rounding)
}

/// `getAmountBFromLiquidityDelta`.
pub fn amount_b_from_liquidity_delta(
    sqrt_min_price: Big,
    sqrt_price: Big,
    liquidity_delta: Big,
    rounding: Rounding,
    mode: CollectFeeMode,
    reserves: Reserves,
) -> Result<Big> {
    if mode == CollectFeeMode::Compounding {
        let r = reserves;
        return mul_div(liquidity_delta, r.token_b_amount, r.liquidity, rounding);
    }
    concentrated_amount_b(sqrt_min_price, sqrt_price, liquidity_delta, rounding)
}
