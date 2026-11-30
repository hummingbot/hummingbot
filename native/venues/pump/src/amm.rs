//! PumpSwap, the AMM a coin graduates to: swap quotes and trades, and
//! deposits and withdrawals. (No agent creates pools: a coin reaches its pool
//! by the curve's migration.)
//!
//! A pool's reserves are its two vaults' token balances, read by the caller;
//! the quote side is priced with the pool's virtual quote reserves added (they
//! may be negative), as PumpSwap does. A pool quoted in SOL takes and pays wSOL:
//! each build wraps what it spends into the user's wSOL account and closes that
//! account after, so the user holds native SOL before and after.

use crate::client::constants::{NATIVE_MINT, SPL_TOKEN_2022_PROGRAM_ID, SPL_TOKEN_PROGRAM_ID};
use crate::client::math::utils::{add_slippage, sub_slippage};
use crate::client::pda;
use crate::client::pump_amm::client::{accounts, args};
use crate::client::token::{
    create_associated_token_account_idempotent, unwrap_sol_instruction, wrap_sol_instructions,
};
use crate::client::{AmmQuoteSource, PumpSdk, TradeTxWithVenueParams, TradeVenue};
use anchor_lang::{InstructionData, ToAccountMetas};
use condor_tx_core::{Error, Instruction, Pubkey, Result};

use crate::state::{self, FeeConfig, GlobalConfig, Pool};
use crate::{check_slippage, quote_error, Quote, Side};

/// A pool and what prices it: its vault balances and the coin's live supply.
pub struct PoolState<'a> {
    pub address: Pubkey,
    pub pool: &'a Pool,
    pub base_reserve: u64,
    pub quote_reserve: u64,
    pub base_mint_supply: u64,
}

/// The pool's price in raw quote units per raw token, on its effective quote
/// reserves.
pub fn price(state: &PoolState<'_>) -> Result<f64> {
    let quote = crate::client::math::amm::effective_quote_reserve(state.pool, state.quote_reserve)
        .map_err(|e| quote_error("the pool's reserves", e))?;
    if state.base_reserve == 0 {
        return Err(Error::new("the pool holds no tokens"));
    }
    Ok(quote as f64 / state.base_reserve as f64)
}

/// A swap's quote on the pool, as [`crate::curve::quote`] reads its arguments.
pub fn quote(
    config: &GlobalConfig,
    fee_config: &FeeConfig,
    state: &PoolState<'_>,
    side: Side,
    amount: u64,
    exact_out: bool,
    slippage_bps: u16,
) -> Result<Quote> {
    let slippage_bps = check_slippage(slippage_bps)?;
    if amount == 0 {
        return Err(Error::new("a trade of 0"));
    }
    let source = AmmQuoteSource::Pool {
        pool: state.pool,
        base_reserve: state.base_reserve,
        quote_reserve: state.quote_reserve,
        base_mint_supply: state.base_mint_supply,
    };
    let sdk = PumpSdk::new();
    match (side, exact_out) {
        (Side::Buy, true) => {
            let q = sdk
                .buy_quote_amm_token_out(config, fee_config, source, amount, slippage_bps)
                .map_err(|e| quote_error("the PumpSwap buy", e))?;
            Ok(Quote {
                amount_in: q.amount,
                amount_out: amount,
                max_in: q.max_input,
                min_out: amount,
            })
        }
        (Side::Buy, false) => {
            let q = sdk
                .buy_quote_amm_sol_in(config, fee_config, source, amount, slippage_bps)
                .map_err(|e| quote_error("the PumpSwap buy", e))?;
            Ok(Quote {
                amount_in: amount,
                amount_out: q.amount,
                max_in: amount,
                min_out: q.min_out,
            })
        }
        (Side::Sell, false) => {
            let q = sdk
                .sell_quote_amm(config, fee_config, source, amount, slippage_bps)
                .map_err(|e| quote_error("the PumpSwap sell", e))?;
            Ok(Quote {
                amount_in: amount,
                amount_out: q.amount,
                max_in: amount,
                min_out: q.min_out,
            })
        }
        (Side::Sell, true) => Err(Error::new(
            "a PumpSwap sell is exact-in: name the tokens to sell",
        )),
    }
}

/// The instructions that carry out `quote` on the pool for `user`. An
/// exact-in buy buys the quote's least output for at most what it spends.
#[allow(clippy::too_many_arguments)]
pub fn trade(
    config: &GlobalConfig,
    state: &PoolState<'_>,
    base_program: Pubkey,
    quote_program: Pubkey,
    user: Pubkey,
    side: Side,
    exact_out: bool,
    quote: &Quote,
) -> Result<Vec<Instruction>> {
    let pinned = state::pinned_amm_global(config)?;
    let (base_amount, threshold) = match side {
        Side::Buy if exact_out => (quote.amount_out, quote.max_in),
        Side::Buy => (quote.min_out, quote.max_in),
        Side::Sell => (quote.amount_in, quote.min_out),
    };
    PumpSdk::new()
        .trade_tx_instructions_with_venue(TradeTxWithVenueParams {
            mint: state.pool.base_mint,
            base_token_program: base_program,
            quote_token_program: quote_program,
            user,
            is_buy: side == Side::Buy,
            venue: TradeVenue::Amm {
                pool: state.address,
                amm_global: &pinned,
                pool_state: state.pool,
            },
            base_amount,
            sol_amount_threshold: threshold,
        })
        .ok_or_else(|| Error::new("PumpSwap's global config names no fee recipient"))
}

fn ata(owner: &Pubkey, program: &Pubkey, mint: &Pubkey) -> Pubkey {
    pda::associated_token(owner, program, mint).0
}

/// `quote_program`'s account of `user` for `quote_mint`, made first; for SOL,
/// `lamports` wrapped into it.
fn fund_quote(
    user: &Pubkey,
    quote_mint: &Pubkey,
    quote_program: &Pubkey,
    lamports: u64,
) -> Vec<Instruction> {
    let mut ixs = vec![create_associated_token_account_idempotent(
        user,
        user,
        quote_mint,
        quote_program,
    )];
    if *quote_mint == NATIVE_MINT && lamports > 0 {
        ixs.extend(wrap_sol_instructions(user, lamports));
    }
    ixs
}

/// An LP deposit or withdrawal in raw units: `lp` pool tokens against at most
/// (deposit) or at least (withdraw) these amounts of each side.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Liquidity {
    pub lp: u64,
    pub base: u64,
    pub quote: u64,
}

fn mul_div(a: u64, b: u64, c: u64, round_up: bool) -> Result<u64> {
    if c == 0 {
        return Err(Error::new("the pool is empty"));
    }
    let product = u128::from(a) * u128::from(b);
    let quotient = if round_up {
        product.div_ceil(u128::from(c))
    } else {
        product / u128::from(c)
    };
    u64::try_from(quotient).map_err(|_| Error::new("an LP amount overflows"))
}

/// A deposit of `base` raw tokens and the quote that matches it at the pool's
/// ratio: the LP tokens it mints, and each side at most `slippage_bps` over.
pub fn deposit_quote(state: &PoolState<'_>, base: u64, slippage_bps: u16) -> Result<Liquidity> {
    let slippage_bps = check_slippage(slippage_bps)?;
    if base == 0 {
        return Err(Error::new("a deposit of 0"));
    }
    let quote = mul_div(base, state.quote_reserve, state.base_reserve, true)?;
    let lp = mul_div(base, state.pool.lp_supply, state.base_reserve, false)?;
    if lp == 0 {
        return Err(Error::new("the deposit is too small to mint an LP token"));
    }
    Ok(Liquidity {
        lp,
        base: add_slippage(base, slippage_bps),
        quote: add_slippage(quote, slippage_bps),
    })
}

/// A withdrawal of `lp` pool tokens: each side it pays, at least
/// `slippage_bps` under.
pub fn withdraw_quote(state: &PoolState<'_>, lp: u64, slippage_bps: u16) -> Result<Liquidity> {
    let slippage_bps = check_slippage(slippage_bps)?;
    if lp == 0 || lp > state.pool.lp_supply {
        return Err(Error::new(format!(
            "a withdrawal of {lp} LP tokens from a pool of {}",
            state.pool.lp_supply
        )));
    }
    let base = mul_div(lp, state.base_reserve, state.pool.lp_supply, false)?;
    let quote = mul_div(lp, state.quote_reserve, state.pool.lp_supply, false)?;
    Ok(Liquidity {
        lp,
        base: sub_slippage(base, slippage_bps),
        quote: sub_slippage(quote, slippage_bps),
    })
}

struct LpAccounts {
    lp_mint: Pubkey,
    user_base: Pubkey,
    user_quote: Pubkey,
    user_lp: Pubkey,
    pool_base: Pubkey,
    pool_quote: Pubkey,
}

fn lp_accounts(
    state: &PoolState<'_>,
    user: &Pubkey,
    base_program: &Pubkey,
    quote_program: &Pubkey,
) -> LpAccounts {
    let pool = state.pool;
    let lp_mint = pool.lp_mint;
    LpAccounts {
        lp_mint,
        user_base: ata(user, base_program, &pool.base_mint),
        user_quote: ata(user, quote_program, &pool.quote_mint),
        user_lp: ata(user, &SPL_TOKEN_2022_PROGRAM_ID, &lp_mint),
        pool_base: pool.pool_base_token_account,
        pool_quote: pool.pool_quote_token_account,
    }
}

/// `deposit` of `liquidity` by `user`: its LP account made first, SOL wrapped.
pub fn deposit(
    state: &PoolState<'_>,
    user: Pubkey,
    base_program: Pubkey,
    quote_program: Pubkey,
    liquidity: &Liquidity,
) -> Result<Vec<Instruction>> {
    let a = lp_accounts(state, &user, &base_program, &quote_program);
    let quote_mint = state.pool.quote_mint;
    let accounts = accounts::Deposit {
        pool: state.address,
        global_config: pda::pump_amm::global_config().0,
        user,
        base_mint: state.pool.base_mint,
        quote_mint,
        lp_mint: a.lp_mint,
        user_base_token_account: a.user_base,
        user_quote_token_account: a.user_quote,
        user_pool_token_account: a.user_lp,
        pool_base_token_account: a.pool_base,
        pool_quote_token_account: a.pool_quote,
        token_program: SPL_TOKEN_PROGRAM_ID,
        token_2022_program: SPL_TOKEN_2022_PROGRAM_ID,
        event_authority: pda::pump_amm::event_authority().0,
        program: crate::PUMP_AMM_PROGRAM,
    };
    let data = args::Deposit {
        lp_token_amount_out: liquidity.lp,
        max_base_amount_in: liquidity.base,
        max_quote_amount_in: liquidity.quote,
    };
    let mut ixs = vec![create_associated_token_account_idempotent(
        &user,
        &user,
        &a.lp_mint,
        &SPL_TOKEN_2022_PROGRAM_ID,
    )];
    ixs.extend(fund_quote(
        &user,
        &quote_mint,
        &quote_program,
        liquidity.quote,
    ));
    ixs.push(Instruction {
        program_id: crate::PUMP_AMM_PROGRAM,
        accounts: accounts.to_account_metas(None),
        data: data.data(),
    });
    if quote_mint == NATIVE_MINT {
        ixs.push(unwrap_sol_instruction(&user));
    }
    Ok(ixs)
}

/// `withdraw` of `liquidity` by `user`: its token accounts made first, wSOL
/// unwrapped after.
pub fn withdraw(
    state: &PoolState<'_>,
    user: Pubkey,
    base_program: Pubkey,
    quote_program: Pubkey,
    liquidity: &Liquidity,
) -> Result<Vec<Instruction>> {
    let a = lp_accounts(state, &user, &base_program, &quote_program);
    let quote_mint = state.pool.quote_mint;
    let accounts = accounts::Withdraw {
        pool: state.address,
        global_config: pda::pump_amm::global_config().0,
        user,
        base_mint: state.pool.base_mint,
        quote_mint,
        lp_mint: a.lp_mint,
        user_base_token_account: a.user_base,
        user_quote_token_account: a.user_quote,
        user_pool_token_account: a.user_lp,
        pool_base_token_account: a.pool_base,
        pool_quote_token_account: a.pool_quote,
        token_program: SPL_TOKEN_PROGRAM_ID,
        token_2022_program: SPL_TOKEN_2022_PROGRAM_ID,
        event_authority: pda::pump_amm::event_authority().0,
        program: crate::PUMP_AMM_PROGRAM,
    };
    let data = args::Withdraw {
        lp_token_amount_in: liquidity.lp,
        min_base_amount_out: liquidity.base,
        min_quote_amount_out: liquidity.quote,
    };
    let ixs = vec![
        create_associated_token_account_idempotent(
            &user,
            &user,
            &state.pool.base_mint,
            &base_program,
        ),
        create_associated_token_account_idempotent(&user, &user, &quote_mint, &quote_program),
        Instruction {
            program_id: crate::PUMP_AMM_PROGRAM,
            accounts: accounts.to_account_metas(None),
            data: data.data(),
        },
    ];
    let mut ixs = ixs;
    if quote_mint == NATIVE_MINT {
        ixs.push(unwrap_sol_instruction(&user));
    }
    Ok(ixs)
}

/// What a trade on the pool pays now, in bps: `(lp, protocol, coin creator)`,
/// from the pump-fees schedule its quotes use (by the pool's origin, quote
/// mint and market cap), as [`quote`] prices a swap.
pub fn fee_bps(
    config: &GlobalConfig,
    fee_config: &FeeConfig,
    state: &PoolState<'_>,
) -> Result<(u64, u64, u64)> {
    use crate::client::math::{amm::effective_quote_reserve, fees::compute_amm_fee_bps};
    let pool = state.pool;
    let quote_reserve = effective_quote_reserve(pool, state.quote_reserve)
        .map_err(|e| quote_error("the pool's reserves", e))?;
    let supply = if pool.is_mayhem_mode {
        crate::client::math::TOKEN_SUPPLY as u64
    } else {
        state.base_mint_supply
    };
    let fees = compute_amm_fee_bps(
        config,
        fee_config,
        &pool.base_mint,
        &pool.creator,
        &pool.quote_mint,
        pool.creator_fee_bps,
        supply,
        state.base_reserve,
        quote_reserve,
    )
    .map_err(|e| quote_error("the pool's fee", e))?;
    let creator = if pool.coin_creator == Pubkey::default() {
        0
    } else {
        fees.creator_fee_bps
    };
    Ok((fees.lp_fee_bps, fees.protocol_fee_bps, creator))
}
