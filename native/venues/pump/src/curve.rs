//! Trades on a coin's bonding curve: quotes, and the buy or sell that carries
//! one out.
//!
//! A buy is exact-out (`buy_v2`: this many tokens, at most this much quote) or
//! exact-in (`buy_exact_quote_in_v2`: this much quote, at least this many
//! tokens); a sell is exact-in (`sell_v2`). A coin minted under SPL Token, from
//! before Pump's v2 instructions, trades through Pump's `buy` and `sell`.

use crate::client::constants::{SPL_TOKEN_2022_PROGRAM_ID, SPL_TOKEN_PROGRAM_ID};
use crate::client::token::create_associated_token_account_idempotent;
use crate::client::PumpSdk;
use condor_tx_core::{Error, Instruction, Pubkey, Result};

use crate::state::{self, BondingCurve, FeeConfig, Global};
use crate::{check_slippage, quote_error, Quote, Side};

/// A curve's price in raw quote units per raw token, from its virtual reserves.
pub fn price(curve: &BondingCurve) -> Result<f64> {
    if curve.virtual_token_reserves == 0 {
        return Err(Error::new(
            "the curve has no token reserves: it has graduated",
        ));
    }
    Ok(curve.virtual_quote_reserves as f64 / curve.virtual_token_reserves as f64)
}

/// The curve's quote for `amount` raw units: tokens bought (`exact_out`) or
/// quote spent on a buy, tokens sold on a sell.
#[allow(clippy::too_many_arguments)]
pub fn quote(
    global: &Global,
    fee_config: &FeeConfig,
    curve: &BondingCurve,
    mint_supply: u64,
    side: Side,
    amount: u64,
    exact_out: bool,
    slippage_bps: u16,
) -> Result<Quote> {
    let slippage_bps = check_slippage(slippage_bps)?;
    if curve.complete || curve.virtual_token_reserves == 0 {
        return Err(Error::new(
            "the curve has graduated: the coin trades on its PumpSwap pool",
        ));
    }
    if amount == 0 {
        return Err(Error::new("a trade of 0"));
    }
    let sdk = PumpSdk::new();
    match (side, exact_out) {
        (Side::Buy, true) => {
            if amount > curve.real_token_reserves {
                return Err(Error::new(format!(
                    "only {} raw tokens remain on the curve; buying them all graduates it",
                    curve.real_token_reserves
                )));
            }
            let q = sdk
                .buy_quote_bonding_curve_token_out(
                    global,
                    fee_config,
                    curve,
                    mint_supply,
                    amount,
                    slippage_bps,
                )
                .map_err(|e| quote_error("the curve buy", e))?;
            Ok(Quote {
                amount_in: q.amount,
                amount_out: q.min_out,
                max_in: q.max_input,
                min_out: q.min_out,
            })
        }
        (Side::Buy, false) => {
            let q = sdk
                .buy_quote_bonding_curve_sol_in(
                    global,
                    fee_config,
                    curve,
                    mint_supply,
                    amount,
                    slippage_bps,
                )
                .map_err(|e| quote_error("the curve buy", e))?;
            if q.amount == 0 {
                return Err(Error::new(format!(
                    "{amount} raw quote units buy no tokens after fees"
                )));
            }
            Ok(Quote {
                amount_in: q.input_amount_used,
                amount_out: q.amount,
                max_in: q.max_input,
                min_out: q.min_out,
            })
        }
        (Side::Sell, false) => {
            let q = sdk
                .sell_quote_bonding_curve(
                    global,
                    fee_config,
                    curve,
                    mint_supply,
                    amount,
                    slippage_bps,
                )
                .map_err(|e| quote_error("the curve sell", e))?;
            Ok(Quote {
                amount_in: amount,
                amount_out: q.amount,
                max_in: amount,
                min_out: q.min_out,
            })
        }
        (Side::Sell, true) => Err(Error::new(
            "a curve sell is exact-in: name the tokens to sell",
        )),
    }
}

/// The instructions that carry out `quote` for `user`: its token account made
/// first on a buy. `base_program` owns the coin's mint (Token-2022 for a v2
/// coin), `quote_program` the curve's quote mint.
#[allow(clippy::too_many_arguments)]
pub fn trade(
    global: &Global,
    curve: &BondingCurve,
    mint: Pubkey,
    base_program: Pubkey,
    quote_program: Pubkey,
    user: Pubkey,
    side: Side,
    exact_out: bool,
    quote: &Quote,
) -> Result<Vec<Instruction>> {
    let pinned = state::pinned_global(global)?;
    let sdk = PumpSdk::new();
    let none = || Error::new("Pump's global names no fee recipient");
    if base_program == SPL_TOKEN_2022_PROGRAM_ID {
        return match (side, exact_out) {
            (Side::Buy, true) => sdk
                .buy_v2_instructions(
                    &pinned,
                    curve,
                    mint,
                    quote_program,
                    user,
                    quote.amount_out,
                    quote.max_in,
                )
                .ok_or_else(none),
            (Side::Buy, false) => sdk
                .buy_exact_quote_in_v2_instructions(
                    &pinned,
                    curve,
                    mint,
                    quote_program,
                    user,
                    quote.max_in,
                    quote.min_out,
                )
                .ok_or_else(none),
            (Side::Sell, _) => sdk
                .sell_v2_instructions(
                    &pinned,
                    curve,
                    mint,
                    quote_program,
                    user,
                    quote.amount_in,
                    quote.min_out,
                )
                .ok_or_else(none),
        };
    }
    if base_program != SPL_TOKEN_PROGRAM_ID {
        return Err(Error::new(format!(
            "{mint}'s mint is owned by {base_program}, not a token program"
        )));
    }
    legacy_trade(&pinned, curve, mint, user, side, exact_out, quote)
}

/// A coin minted under SPL Token: Pump's `buy` and `sell`, which pay in SOL.
#[allow(deprecated)]
fn legacy_trade(
    global: &Global,
    curve: &BondingCurve,
    mint: Pubkey,
    user: Pubkey,
    side: Side,
    exact_out: bool,
    quote: &Quote,
) -> Result<Vec<Instruction>> {
    if curve.quote_mint != crate::client::constants::NATIVE_MINT {
        return Err(Error::new("an SPL Token coin's curve trades in SOL only"));
    }
    let (fee_recipient, buyback) = state::fee_recipients(global, curve.is_mayhem_mode)?;
    let sdk = PumpSdk::new();
    Ok(match side {
        Side::Buy => {
            let tokens = if exact_out {
                quote.amount_out
            } else {
                quote.min_out
            };
            vec![
                create_associated_token_account_idempotent(
                    &user,
                    &user,
                    &mint,
                    &SPL_TOKEN_PROGRAM_ID,
                ),
                sdk.buy_instruction(
                    mint,
                    user,
                    curve.creator,
                    fee_recipient,
                    buyback,
                    tokens,
                    quote.max_in,
                    SPL_TOKEN_PROGRAM_ID,
                ),
            ]
        }
        Side::Sell => vec![sdk.sell_instruction(
            mint,
            user,
            curve.creator,
            fee_recipient,
            buyback,
            quote.amount_in,
            quote.min_out,
            SPL_TOKEN_PROGRAM_ID,
            curve.is_cashback_coin,
        )],
    })
}

/// What a trade on the curve pays now, in bps: `(protocol, creator)`, from
/// the pump-fees schedule its quotes use (by quote mint and market cap).
pub fn fee_bps(
    global: &Global,
    fee_config: &FeeConfig,
    curve: &BondingCurve,
    mint_supply: u64,
) -> Result<(u64, u64)> {
    use crate::client::math::{
        bonding_curve::curve_tier_supply, fees::compute_bonding_curve_fee_bps,
    };
    let fees = compute_bonding_curve_fee_bps(
        global,
        fee_config,
        &curve.quote_mint,
        curve.creator_fee_bps,
        curve_tier_supply(curve, mint_supply),
        curve.virtual_quote_reserves,
        curve.virtual_token_reserves,
    )
    .map_err(|e| quote_error("the curve's fee", e))?;
    let creator = if curve.creator == Pubkey::default() {
        0
    } else {
        fees.creator_fee_bps
    };
    Ok((fees.protocol_fee_bps, creator))
}
