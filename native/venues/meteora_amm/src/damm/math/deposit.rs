//! Deposits and withdrawals. Ported from MeteoraAg/damm-v2-sdk src/CpAmm.ts
//! (`getLiquidityDelta`, `getDepositQuote`, `getWithdrawQuote`)
//! @ 45009e04539b48b0a8e05fede83d5b5f76c8d286 (MIT, see NOTICE).

use condor_tx_core::{Error, Result};

use super::fees::CollectFeeMode;
use super::liquidity::{
    amount_a_from_liquidity_delta, amount_b_from_liquidity_delta, liquidity_delta_from_amount_a,
    liquidity_delta_from_amount_b, Reserves,
};
use super::transfer_fee::{
    transfer_fee_excluded_amount, transfer_fee_included_amount, MintTransferFee,
};
use super::utils::{big, to_u128, to_u64, Rounding};
use crate::cp_amm::accounts::Pool;

/// The price range, price and reserves a deposit or withdrawal is computed on.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PoolLiquidity {
    pub sqrt_min_price: u128,
    pub sqrt_max_price: u128,
    pub sqrt_price: u128,
    pub collect_fee_mode: CollectFeeMode,
    pub token_a_amount: u64,
    pub token_b_amount: u64,
    pub liquidity: u128,
}

impl PoolLiquidity {
    pub fn of(pool: &Pool) -> Result<Self> {
        Ok(PoolLiquidity {
            sqrt_min_price: pool.sqrt_min_price,
            sqrt_max_price: pool.sqrt_max_price,
            sqrt_price: pool.sqrt_price,
            collect_fee_mode: CollectFeeMode::from_u8(pool.collect_fee_mode)?,
            token_a_amount: pool.token_a_amount,
            token_b_amount: pool.token_b_amount,
            liquidity: pool.liquidity,
        })
    }

    fn reserves(&self) -> Reserves {
        Reserves {
            token_a_amount: big(self.token_a_amount),
            token_b_amount: big(self.token_b_amount),
            liquidity: big(self.liquidity),
        }
    }
}

/// `getLiquidityDelta`: the liquidity the smaller of two maximum deposits buys.
pub fn liquidity_delta(
    pool: &PoolLiquidity,
    max_amount_a: u64,
    max_amount_b: u64,
    token_a_fee: Option<&MintTransferFee>,
    token_b_fee: Option<&MintTransferFee>,
) -> Result<u128> {
    let a = transfer_fee_excluded_amount(big(max_amount_a), token_a_fee)?;
    let b = transfer_fee_excluded_amount(big(max_amount_b), token_b_fee)?;
    let from_a = liquidity_delta_from_amount_a(
        a,
        big(pool.sqrt_price),
        big(pool.sqrt_max_price),
        pool.collect_fee_mode,
        pool.reserves(),
    )?;
    let from_b = liquidity_delta_from_amount_b(
        b,
        big(pool.sqrt_min_price),
        big(pool.sqrt_price),
        pool.collect_fee_mode,
        pool.reserves(),
    )?;
    to_u128(from_a.min(from_b), "liquidity delta")
}

/// `getDepositQuote`'s answer.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DepositQuote {
    /// The input net of its transfer fee.
    pub actual_input_amount: u64,
    pub consumed_input_amount: u64,
    pub liquidity_delta: u128,
    /// The other token needed, transfer fee included.
    pub output_amount: u64,
}

/// `getDepositQuote`: `in_amount` of token A (or B) and what it needs of the other.
pub fn deposit_quote(
    pool: &PoolLiquidity,
    in_amount: u64,
    is_token_a: bool,
    input_fee: Option<&MintTransferFee>,
    output_fee: Option<&MintTransferFee>,
) -> Result<DepositQuote> {
    if is_token_a && pool.sqrt_price >= pool.sqrt_max_price {
        return Err(Error::new(
            "the pool is at its maximum price and takes only token B",
        ));
    }
    if !is_token_a && pool.sqrt_price <= pool.sqrt_min_price {
        return Err(Error::new(
            "the pool is at its minimum price and takes only token A",
        ));
    }
    let actual_in = transfer_fee_excluded_amount(big(in_amount), input_fee)?;
    let (delta, raw_output) = if is_token_a {
        let delta = liquidity_delta_from_amount_a(
            actual_in,
            big(pool.sqrt_price),
            big(pool.sqrt_max_price),
            pool.collect_fee_mode,
            pool.reserves(),
        )?;
        let out = amount_b_from_liquidity_delta(
            big(pool.sqrt_min_price),
            big(pool.sqrt_price),
            delta,
            Rounding::Up,
            pool.collect_fee_mode,
            pool.reserves(),
        )?;
        (delta, out)
    } else {
        let delta = liquidity_delta_from_amount_b(
            actual_in,
            big(pool.sqrt_min_price),
            big(pool.sqrt_price),
            pool.collect_fee_mode,
            pool.reserves(),
        )?;
        let out = amount_a_from_liquidity_delta(
            big(pool.sqrt_price),
            big(pool.sqrt_max_price),
            delta,
            Rounding::Up,
            pool.collect_fee_mode,
            pool.reserves(),
        )?;
        (delta, out)
    };
    let output = transfer_fee_included_amount(raw_output, output_fee)?;
    Ok(DepositQuote {
        actual_input_amount: to_u64(actual_in, "deposit input")?,
        consumed_input_amount: in_amount,
        liquidity_delta: to_u128(delta, "liquidity delta")?,
        output_amount: to_u64(output, "deposit output")?,
    })
}

/// `getWithdrawQuote`'s answer.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct WithdrawQuote {
    pub liquidity_delta: u128,
    /// Token A received, net of its transfer fee.
    pub out_amount_a: u64,
    /// Token B received, net of its transfer fee.
    pub out_amount_b: u64,
}

/// `getWithdrawQuote`: what removing `liquidity_delta` pays out.
pub fn withdraw_quote(
    pool: &PoolLiquidity,
    liquidity_delta: u128,
    token_a_fee: Option<&MintTransferFee>,
    token_b_fee: Option<&MintTransferFee>,
) -> Result<WithdrawQuote> {
    if liquidity_delta == 0 {
        return Err(Error::new(
            "cannot withdraw: liquidityDelta must be greater than zero",
        ));
    }
    if pool.sqrt_price == 0 {
        return Err(Error::new(
            "cannot withdraw: sqrtPrice must be greater than zero",
        ));
    }
    let a = amount_a_from_liquidity_delta(
        big(pool.sqrt_price),
        big(pool.sqrt_max_price),
        big(liquidity_delta),
        Rounding::Down,
        pool.collect_fee_mode,
        pool.reserves(),
    )?;
    let b = amount_b_from_liquidity_delta(
        big(pool.sqrt_min_price),
        big(pool.sqrt_price),
        big(liquidity_delta),
        Rounding::Down,
        pool.collect_fee_mode,
        pool.reserves(),
    )?;
    Ok(WithdrawQuote {
        liquidity_delta,
        out_amount_a: to_u64(
            transfer_fee_excluded_amount(a, token_a_fee)?,
            "withdrawn token A",
        )?,
        out_amount_b: to_u64(
            transfer_fee_excluded_amount(b, token_b_fee)?,
            "withdrawn token B",
        )?,
    })
}
