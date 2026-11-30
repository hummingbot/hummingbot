// Vendored from pump-rust-client 0.2.0 (crates.io), src/math/bonding_curve.rs, MIT (see LICENSE-pump).
// Condor: `crate::` paths are `crate::client::`.

//! Bonding-curve buy/sell quotes.

use anchor_lang::solana_program::pubkey::Pubkey;

use crate::client::math::fees::{
    compute_bonding_curve_fee_bps, creator_fee_amount, exact_in_fees, fee_amount,
    BondingCurveFeeBps,
};
use crate::client::math::utils::{mul_div_u128, slippage_bounds, swap_exact_input};
use crate::client::math::{QuoteError, QuoteResult};
use crate::client::state::{BondingCurve, FeeConfig, Global};

/// Fixed curve supply: 1B tokens × 10^6 decimals (used by [`validate_market_cap`]).
pub const TOKEN_SUPPLY: u128 = 1_000_000_000_000_000;

/// Tokens received for a quote input on the bonding curve, after fees
/// (`buy_exact_quote_in_v2` / `_v3`): the program's `exact_quote_in_fees`
/// derivation (floor net, per-component ceil fees, shave), then
/// `swap_exact_input(net - 1)`. Caps at `bonding_curve.real_token_reserves`
/// like the on-chain program.
///
/// Returns `Ok(0)` for zero input, an input too small to cover the fees, or
/// a migrated curve (`virtual_token_reserves == 0`).
pub fn buy_token_amount_from_sol_amount(
    global: &Global,
    fee_config: &FeeConfig,
    bonding_curve: &BondingCurve,
    mint_supply: u64,
    sol_amount: u64,
) -> QuoteResult<u64> {
    if sol_amount == 0 || bonding_curve.virtual_token_reserves == 0 {
        return Ok(0);
    }
    if bonding_curve.virtual_quote_reserves == 0 {
        return Err(QuoteError::EmptyReserves);
    }

    let BondingCurveFeeBps {
        protocol_fee_bps,
        creator_fee_bps,
    } = compute_bonding_curve_fee_bps(
        global,
        fee_config,
        &bonding_curve.quote_mint,
        bonding_curve.creator_fee_bps,
        curve_tier_supply(bonding_curve, mint_supply),
        bonding_curve.virtual_quote_reserves,
        bonding_curve.virtual_token_reserves,
    )?;
    let creator_fee_bps = if bonding_curve.creator != Pubkey::default() {
        creator_fee_bps
    } else {
        0
    };

    let net = match exact_in_fees(sol_amount, [protocol_fee_bps, creator_fee_bps, 0]) {
        Ok(net) => net,
        Err(QuoteError::ZeroAmount) => return Ok(0),
        Err(e) => return Err(e),
    };
    let tokens = swap_exact_input(
        u128::from(net) - 1,
        u128::from(bonding_curve.virtual_quote_reserves),
        u128::from(bonding_curve.virtual_token_reserves),
    )?;

    let capped = tokens.min(bonding_curve.real_token_reserves as u128);
    Ok(capped as u64)
}

/// SOL needed to buy a desired token amount on the bonding curve, including
/// fees. Caller-side amount is capped at `real_token_reserves` like the
/// on-chain program.
///
/// Returns `Ok(0)` for zero input or for a migrated curve. Returns
/// `Err(DepletedBondingCurve)` if the capped trade size would empty the
/// curve.
pub fn buy_sol_amount_from_token_amount(
    global: &Global,
    fee_config: &FeeConfig,
    bonding_curve: &BondingCurve,
    mint_supply: u64,
    token_amount: u64,
) -> QuoteResult<u64> {
    if token_amount == 0 || bonding_curve.virtual_token_reserves == 0 {
        return Ok(0);
    }

    let min_amount = (token_amount as u128).min(bonding_curve.real_token_reserves as u128);
    if min_amount >= bonding_curve.virtual_token_reserves as u128 {
        return Err(QuoteError::DepletedBondingCurve);
    }

    let sol_cost = min_amount * (bonding_curve.virtual_quote_reserves as u128)
        / ((bonding_curve.virtual_token_reserves as u128) - min_amount)
        + 1;

    let fee = fee_for_quote(global, fee_config, bonding_curve, mint_supply, sol_cost)?;
    Ok((sol_cost + fee) as u64)
}

/// SOL received for selling a token amount on the bonding curve, after
/// subtracting fees.
///
/// Returns `Ok(0)` for zero input or for a migrated curve.
pub fn sell_sol_amount_from_token_amount(
    global: &Global,
    fee_config: &FeeConfig,
    bonding_curve: &BondingCurve,
    mint_supply: u64,
    token_amount: u64,
) -> QuoteResult<u64> {
    if token_amount == 0 || bonding_curve.virtual_token_reserves == 0 {
        return Ok(0);
    }

    let sol_out = (token_amount as u128) * (bonding_curve.virtual_quote_reserves as u128)
        / ((bonding_curve.virtual_token_reserves as u128) + (token_amount as u128));

    let fee = fee_for_quote(global, fee_config, bonding_curve, mint_supply, sol_out)?;
    if (sol_out as i128) - (fee as i128) < 0 {
        return Err(QuoteError::FeesExceedOutput);
    }
    Ok((sol_out - fee) as u64)
}

/// Fee in lamports for a quote amount. The tier market cap uses the stored
/// total supply on mayhem coins and the live mint supply otherwise
/// (`BondingCurve::market_cap`).
fn fee_for_quote(
    global: &Global,
    fee_config: &FeeConfig,
    bonding_curve: &BondingCurve,
    mint_supply: u64,
    amount: u128,
) -> QuoteResult<u128> {
    let BondingCurveFeeBps {
        protocol_fee_bps,
        creator_fee_bps,
    } = compute_bonding_curve_fee_bps(
        global,
        fee_config,
        &bonding_curve.quote_mint,
        bonding_curve.creator_fee_bps,
        curve_tier_supply(bonding_curve, mint_supply),
        bonding_curve.virtual_quote_reserves,
        bonding_curve.virtual_token_reserves,
    )?;

    let protocol = fee_amount(amount, protocol_fee_bps);
    let creator = creator_fee_amount(&bonding_curve.creator, amount, creator_fee_bps);
    Ok(protocol + creator)
}

/// Supply the curve's fee-tier market cap uses (`BondingCurve::market_cap`):
/// the stored total supply on mayhem coins, the live mint supply otherwise.
pub fn curve_tier_supply(curve: &BondingCurve, mint_supply: u64) -> u64 {
    if curve.is_mayhem_mode {
        curve.token_total_supply
    } else {
        mint_supply
    }
}

/// Constant-product sell on the bonding curve, fees not applied.
/// `out = amount * vSol / (vTokens + amount)`.
///
/// Returns [`QuoteError::MathOverflow`] on `u128` overflow.
pub fn sell_quote(
    virtual_sol_reserves: u64,
    virtual_token_reserves: u64,
    amount: u64,
) -> QuoteResult<u128> {
    let amount = u128::from(amount);
    let v_sol = u128::from(virtual_sol_reserves);
    let v_tokens = u128::from(virtual_token_reserves);
    let denom = v_tokens
        .checked_add(amount)
        .ok_or(QuoteError::MathOverflow)?;
    mul_div_u128(amount, v_sol, denom)
}

/// Constant-product buy, fees not applied.
/// `out = sol_amount * vTokens / (vSol + sol_amount)`.
///
/// Returns [`QuoteError::MathOverflow`] on `u128` overflow.
pub fn buy_token_quote_with_sol(
    virtual_sol_reserves: u64,
    virtual_token_reserves: u64,
    sol_amount: u64,
) -> QuoteResult<u128> {
    let sol_amount = u128::from(sol_amount);
    let v_sol = u128::from(virtual_sol_reserves);
    let v_tokens = u128::from(virtual_token_reserves);
    let denom = v_sol
        .checked_add(sol_amount)
        .ok_or(QuoteError::MathOverflow)?;
    mul_div_u128(sol_amount, v_tokens, denom)
}

/// Inverse of [`sell_quote`]: given a desired SOL output, how many tokens
/// must be sold. `out = sol_amount * vTokens / (vSol - sol_amount)`.
///
/// Returns [`QuoteError::MathOverflow`] if `sol_amount >= virtual_sol_reserves`
/// (the denominator would be zero or underflow).
pub fn sell_token_quote_with_sol(
    virtual_sol_reserves: u64,
    virtual_token_reserves: u64,
    sol_amount: u64,
) -> QuoteResult<u128> {
    let sol_amount = u128::from(sol_amount);
    let v_sol = u128::from(virtual_sol_reserves);
    let v_tokens = u128::from(virtual_token_reserves);
    let denom = v_sol
        .checked_sub(sol_amount)
        .ok_or(QuoteError::MathOverflow)?;
    mul_div_u128(sol_amount, v_tokens, denom)
}

/// Validate that the bonding curve's current market cap is within
/// `target_market_cap ± slippage_bps`. Uses the fixed [`TOKEN_SUPPLY`] for
/// market-cap derivation: `mcap = TOKEN_SUPPLY * vSol / vTokens`.
///
/// Returns [`QuoteError::SlippageExceeded`] if the observed market cap falls
/// outside the envelope, or [`QuoteError::MathOverflow`] on intermediate
/// overflow.
pub fn validate_market_cap(
    virtual_sol_reserves: u64,
    virtual_token_reserves: u64,
    target_market_cap: u128,
    slippage_bps: u16,
) -> QuoteResult<()> {
    let v_sol = u128::from(virtual_sol_reserves);
    let v_tokens = u128::from(virtual_token_reserves);

    let current = mul_div_u128(TOKEN_SUPPLY, v_sol, v_tokens)?;

    let (min, max) =
        slippage_bounds(target_market_cap, slippage_bps).ok_or(QuoteError::MathOverflow)?;

    if current < min || current > max {
        return Err(QuoteError::SlippageExceeded);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    const V_SOL: u64 = 30_000_000_000;
    const V_TOKENS: u64 = 1_073_000_000_000_000;

    fn fixture_fee_config(protocol: u64, creator: u64) -> FeeConfig {
        use crate::client::pump::types::{FeeTier, Fees};
        use crate::client::state::FeeConfigFromIdl;
        let fees = Fees {
            lp_fee_bps: 0,
            protocol_fee_bps: protocol,
            creator_fee_bps: creator,
        };
        FeeConfig::new(FeeConfigFromIdl {
            bump: 0,
            admin: Pubkey::default(),
            flat_fees: fees,
            fee_tiers: vec![FeeTier {
                market_cap_lamports_threshold: 0,
                fees,
            }],
            stable_fee_tiers: vec![],
            exotic_flat_fees: fees,
        })
    }

    // Fresh SOL curve at the mainnet constants, protocol 100 / creator 50 bps.
    fn fresh_sol_curve() -> (Global, FeeConfig, BondingCurve) {
        use crate::client::state::{BondingCurveFromIdl, GlobalFromIdl};
        let global = Global::new(GlobalFromIdl::default());
        let curve = BondingCurve::new(BondingCurveFromIdl {
            virtual_token_reserves: V_TOKENS,
            virtual_quote_reserves: V_SOL,
            real_token_reserves: 793_100_000_000_000,
            real_quote_reserves: 0,
            token_total_supply: 1_000_000_000_000_000,
            creator: Pubkey::new_unique(),
            quote_mint: crate::client::constants::NATIVE_MINT,
            ..Default::default()
        });
        (global, fixture_fee_config(100, 50), curve)
    }

    // Partial fill, as the v2 / v3 buys with `partial_fill` set: past the
    // remaining supply both quotes stop at the remainder (793.1e12), which
    // costs buy_quote = 85_005_359_057 plus ceil'd 1% + 0.5% fees.
    #[test]
    fn buys_past_the_curve_fill_the_remainder() {
        let (global, fee_config, curve) = fresh_sol_curve();
        assert_eq!(
            buy_sol_amount_from_token_amount(&global, &fee_config, &curve, 0, 800_000_000_000_000),
            Ok(85_005_359_057 + 850_053_591 + 425_026_796)
        );
        assert_eq!(
            buy_token_amount_from_sol_amount(&global, &fee_config, &curve, 0, 100_000_000_000),
            Ok(793_100_000_000_000)
        );
    }

    // `exact_quote_in_fees` + `quote_buy_exact_sol_in`: the fee is ceil'd on
    // the floor'd net, then `net - 1` is swapped. The old `(sol - 1) * 10_000
    // / (10_000 + bps)` shortcut gave 71_533_328 here.
    #[test]
    fn buy_exact_in_matches_program_derivation() {
        use crate::client::pump::types::{FeeTier, Fees};
        use crate::client::state::{BondingCurveFromIdl, FeeConfigFromIdl, GlobalFromIdl};
        let global = Global::new(GlobalFromIdl::default());
        let fees = Fees {
            lp_fee_bps: 0,
            protocol_fee_bps: 5,
            creator_fee_bps: 0,
        };
        let fee_config = FeeConfig::new(FeeConfigFromIdl {
            bump: 0,
            admin: Pubkey::default(),
            flat_fees: fees,
            fee_tiers: vec![FeeTier {
                market_cap_lamports_threshold: 0,
                fees,
            }],
            stable_fee_tiers: vec![],
            exotic_flat_fees: fees,
        });
        let curve = BondingCurve::new(BondingCurveFromIdl {
            virtual_token_reserves: V_TOKENS,
            virtual_quote_reserves: V_SOL,
            real_token_reserves: V_TOKENS,
            ..Default::default()
        });
        assert_eq!(
            buy_token_amount_from_sol_amount(&global, &fee_config, &curve, 0, 2002),
            Ok(71_497_561)
        );
        // Too small to cover fees: the program refuses, the quote says 0 tokens.
        assert_eq!(
            buy_token_amount_from_sol_amount(&global, &fee_config, &curve, 0, 1),
            Ok(0)
        );
    }

    #[test]
    fn sell_quote_matches_constant_product() {
        let amount: u64 = 1_000_000_000_000;
        let out = sell_quote(V_SOL, V_TOKENS, amount).unwrap();
        let expected = (amount as u128) * (V_SOL as u128) / ((V_TOKENS as u128) + amount as u128);
        assert_eq!(out, expected);
    }

    #[test]
    fn buy_token_quote_round_trips_with_sell_token_quote() {
        let sol_in: u64 = 1_000_000_000;
        let bought = buy_token_quote_with_sol(V_SOL, V_TOKENS, sol_in).unwrap();
        let expected = (sol_in as u128) * (V_TOKENS as u128) / ((V_SOL as u128) + sol_in as u128);
        assert_eq!(bought, expected);

        let inv = sell_token_quote_with_sol(V_SOL, V_TOKENS, sol_in).unwrap();
        let expected_inv =
            (sol_in as u128) * (V_TOKENS as u128) / ((V_SOL as u128) - sol_in as u128);
        assert_eq!(inv, expected_inv);
    }

    #[test]
    fn sell_token_quote_overflow_when_sol_exceeds_reserve() {
        assert_eq!(
            sell_token_quote_with_sol(V_SOL, V_TOKENS, V_SOL),
            Err(QuoteError::MathOverflow)
        );
        assert_eq!(
            sell_token_quote_with_sol(V_SOL, V_TOKENS, V_SOL + 1),
            Err(QuoteError::MathOverflow)
        );
    }

    #[test]
    fn validate_market_cap_passes_within_envelope() {
        let current = TOKEN_SUPPLY * (V_SOL as u128) / (V_TOKENS as u128);
        validate_market_cap(V_SOL, V_TOKENS, current, 0).unwrap();
        validate_market_cap(V_SOL, V_TOKENS, current * 99 / 100, 200).unwrap();
    }

    #[test]
    fn validate_market_cap_fails_outside_envelope() {
        let current = TOKEN_SUPPLY * (V_SOL as u128) / (V_TOKENS as u128);
        assert_eq!(
            validate_market_cap(V_SOL, V_TOKENS, current * 95 / 100, 100),
            Err(QuoteError::SlippageExceeded)
        );
    }
}
