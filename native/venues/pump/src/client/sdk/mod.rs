// Vendored from pump-rust-client 0.2.0 (crates.io), src/sdk/mod.rs, MIT (see LICENSE-pump).
// Condor: `crate::` paths are `crate::client::`; its tests are left out; no `tokenized_agent_buyback_bps`; a fee recipient is the first candidate, not a random one (no fastrand).

use anchor_lang::solana_program::pubkey::Pubkey;

use crate::client::math::amm::{
    self as amm_math, effective_quote_reserve, real_quote_reserve, AmmContext, BuyBaseInputResult,
    BuyQuoteInputResult, SellBaseInputResult,
};
use crate::client::math::bonding_curve as bc_math;
use crate::client::math::utils::{add_slippage, sub_slippage};
pub use crate::client::math::QuoteError;
use crate::client::math::QuoteResult;
use crate::client::pda;
use crate::client::state::pump_amm::{GlobalConfig, Pool};
use crate::client::state::{BondingCurve, FeeConfig, Global};

mod pump_amm_ix;
mod pump_legacy;
mod pump_v2;
mod pump_v3;
mod trade_tx;

/// Quote output: `amount` is tokens-out or lamports-out; `min_out` / `max_input` carry slippage where relevant.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Quote {
    pub amount: u64,
    pub min_out: u64,
    pub input_amount_used: u64,
    pub max_input: u64,
}

/// Force bonding-curve vs AMM routing for [`PumpSdk::trade_tx_instructions_with_venue`].
#[derive(Clone, Copy, Debug)]
pub enum TradeVenue<'a> {
    BondingCurve {
        global: &'a Global,
        bonding_curve: &'a BondingCurve,
    },
    Amm {
        pool: Pubkey,
        amm_global: &'a GlobalConfig,
        pool_state: &'a Pool,
    },
}

/// AMM quote inputs: live pool reserves, or estimated reserves from a completed curve (not on-chain AMM state).
#[derive(Clone, Copy, Debug)]
pub enum AmmQuoteSource<'a> {
    Pool {
        pool: &'a Pool,
        base_reserve: u64,
        quote_reserve: u64,
        base_mint_supply: u64,
    },
    BondingCurveComplete {
        global: &'a Global,
        bonding_curve: &'a BondingCurve,
        base_mint: &'a Pubkey,
        base_mint_supply: u64,
    },
}

/// [`PumpSdk::trade_tx_instructions_with_venue`] parameters. wSOL uses wrap/unwrap;
/// amounts come from the `*_quote_*` helpers.
#[derive(Clone, Copy, Debug)]
pub struct TradeTxWithVenueParams<'a> {
    pub mint: Pubkey,
    pub base_token_program: Pubkey,
    pub quote_token_program: Pubkey,
    pub user: Pubkey,
    pub is_buy: bool,
    pub venue: TradeVenue<'a>,
    pub base_amount: u64,
    pub sol_amount_threshold: u64,
}

/// `pump_amm` pool after migration (`BondingCurve::complete`).
#[derive(Clone, Copy, Debug)]
pub struct PumpPoolCtx<'a> {
    pub pool: Pubkey,
    pub amm_global: &'a GlobalConfig,
    pub pool_state: &'a Pool,
}

/// [`PumpSdk::trade_tx_instructions`] parameters: routes from [`BondingCurve::complete`].
/// `pump_pool` is required when the curve is complete.
#[derive(Clone, Copy, Debug)]
pub struct TradeTxParams<'a> {
    pub mint: Pubkey,
    pub base_token_program: Pubkey,
    pub quote_token_program: Pubkey,
    pub user: Pubkey,
    pub is_buy: bool,
    pub base_amount: u64,
    pub sol_amount_threshold: u64,
    pub pump_global: &'a Global,
    pub bonding_curve: &'a BondingCurve,
    pub pump_pool: Option<PumpPoolCtx<'a>>,
}

/// `pump_amm` pool quote inputs — like [`PumpPoolCtx`] but with the reserves and
/// fee config the AMM math needs.
#[derive(Clone, Copy, Debug)]
pub struct PumpPoolQuoteCtx<'a> {
    pub amm_global: &'a GlobalConfig,
    pub amm_fee_config: &'a FeeConfig,
    pub pool_state: &'a Pool,
    pub base_reserve: u64,
    pub quote_reserve: u64,
}

/// [`PumpSdk::quote_trade`] parameters: routes from [`BondingCurve::complete`], mirroring
/// [`TradeTxParams`]. `pump_pool` is required when the curve is complete.
#[derive(Clone, Copy, Debug)]
pub struct TradeQuoteParams<'a> {
    pub is_buy: bool,
    pub base_amount: u64,
    pub slippage_bps: u16,
    pub base_mint_supply: u64,
    pub pump_global: &'a Global,
    pub pump_fee_config: &'a FeeConfig,
    pub bonding_curve: &'a BondingCurve,
    pub pump_pool: Option<PumpPoolQuoteCtx<'a>>,
}

/// [`PumpSdk::create_coin_instructions`]. New mint keypair must co-sign. The
/// initial buy is in the chosen `quote_mint` (`Pubkey::default()` → wSOL).
#[derive(Clone, Debug)]
pub struct CreateCoinParams<'a> {
    pub mint: Pubkey,
    pub user: Pubkey,
    pub creator: Pubkey,
    pub name: String,
    pub symbol: String,
    pub uri: String,
    pub mayhem_mode: bool,
    pub cashback: bool,
    pub quote_mint: Pubkey,
    /// Program owning `quote_mint` (SPL Token or Token-2022). Ignored for SOL.
    pub quote_token_program: Pubkey,
    /// Per-coin creator fee rate; 0 = pump-fees schedule rate.
    pub creator_fee_bps: u64,
    pub global: &'a Global,
    pub token_amount: u64,
    pub max_quote_tokens: u64,
}

/// Instruction builders (no RPC).
#[derive(Clone, Copy, Debug, Default)]
pub struct PumpSdk;

impl PumpSdk {
    pub const fn new() -> Self {
        Self
    }

    /// Random protocol fee recipient from `Global` (deduped).
    pub fn fee_recipient_from_pump_global(global: &Global, is_mayhem: bool) -> Option<Pubkey> {
        let mut candidates = Vec::new();
        let (primary, pool) = if is_mayhem {
            (
                global.reserved_fee_recipient,
                global.reserved_fee_recipients.as_slice(),
            )
        } else {
            (global.fee_recipient, global.fee_recipients.as_slice())
        };
        if primary != Pubkey::default() {
            candidates.push(primary);
        }
        candidates.extend(pool.iter().copied().filter(|p| *p != Pubkey::default()));
        Self::dedupe_sorted(&mut candidates);
        Self::pick_random_pubkey(&candidates)
    }

    /// Random buyback fee recipient from `Global`.
    pub fn buyback_fee_recipient_from_pump_global(global: &Global) -> Option<Pubkey> {
        let mut candidates: Vec<Pubkey> = global
            .buyback_fee_recipients
            .iter()
            .copied()
            .filter(|p| *p != Pubkey::default())
            .collect();
        Self::dedupe_sorted(&mut candidates);
        Self::pick_random_pubkey(&candidates)
    }

    /// Random protocol fee recipient from AMM `GlobalConfig`.
    pub fn protocol_fee_recipient_from_amm_global(global_config: &GlobalConfig) -> Option<Pubkey> {
        let mut candidates: Vec<Pubkey> = global_config
            .protocol_fee_recipients
            .iter()
            .copied()
            .filter(|p| *p != Pubkey::default())
            .collect();
        Self::dedupe_sorted(&mut candidates);
        Self::pick_random_pubkey(&candidates)
    }

    /// Random buyback fee recipient from AMM `GlobalConfig`.
    pub fn buyback_fee_recipient_from_amm_global(global_config: &GlobalConfig) -> Option<Pubkey> {
        let mut candidates: Vec<Pubkey> = global_config
            .buyback_fee_recipients
            .iter()
            .copied()
            .filter(|p| *p != Pubkey::default())
            .collect();
        Self::dedupe_sorted(&mut candidates);
        Self::pick_random_pubkey(&candidates)
    }

    /// `(fee_recipient, buyback_fee_recipient)` from `Global`. `None` when either pool is empty.
    pub fn pump_fee_recipients_pair(global: &Global, is_mayhem: bool) -> Option<(Pubkey, Pubkey)> {
        Some((
            Self::fee_recipient_from_pump_global(global, is_mayhem)?,
            Self::buyback_fee_recipient_from_pump_global(global)?,
        ))
    }

    /// `(protocol_fee_recipient, buyback_fee_recipient)` from AMM `GlobalConfig`. `None` when either pool is empty.
    pub fn amm_fee_recipients_pair(global_config: &GlobalConfig) -> Option<(Pubkey, Pubkey)> {
        Some((
            Self::protocol_fee_recipient_from_amm_global(global_config)?,
            Self::buyback_fee_recipient_from_amm_global(global_config)?,
        ))
    }

    fn dedupe_sorted(keys: &mut Vec<Pubkey>) {
        keys.sort();
        keys.dedup();
    }

    fn pick_random_pubkey(candidates: &[Pubkey]) -> Option<Pubkey> {
        if candidates.is_empty() {
            return None;
        }
        // Condor: the first candidate, not a random one (no fastrand).
        candidates.first().copied()
    }

    fn map_amm_quote_source<R>(
        global_config: &GlobalConfig,
        fee_config: &FeeConfig,
        source: AmmQuoteSource<'_>,
        with: impl FnOnce(AmmContext<'_>) -> QuoteResult<R>,
    ) -> QuoteResult<R> {
        match source {
            AmmQuoteSource::Pool {
                pool,
                base_reserve,
                quote_reserve,
                base_mint_supply,
            } => {
                let ctx = AmmContext {
                    global_config,
                    fee_config,
                    base_mint: &pool.base_mint,
                    pool_creator: &pool.creator,
                    coin_creator: &pool.coin_creator,
                    quote_mint: &pool.quote_mint,
                    creator_fee_bps: pool.creator_fee_bps,
                    base_reserve,
                    quote_reserve: effective_quote_reserve(pool, quote_reserve)?,
                    base_mint_supply: fee_tier_supply(pool.is_mayhem_mode, base_mint_supply),
                    // Un-swept fee buckets sit in the vault but are not liquidity.
                    real_quote_reserve: real_quote_reserve(pool, quote_reserve)?,
                };
                with(ctx)
            }
            AmmQuoteSource::BondingCurveComplete {
                global,
                bonding_curve,
                base_mint,
                base_mint_supply,
            } => {
                let (base_reserve, quote_reserve) = estimated_reserves(global, bonding_curve)?;
                let pool_creator_pk = pda::pump::pool_authority(base_mint).0;
                let ctx = AmmContext {
                    global_config,
                    fee_config,
                    base_mint,
                    pool_creator: &pool_creator_pk,
                    coin_creator: &bonding_curve.creator,
                    quote_mint: &bonding_curve.quote_mint,
                    // A migrated pool inherits the curve's configured creator rate.
                    creator_fee_bps: bonding_curve.creator_fee_bps,
                    base_reserve,
                    quote_reserve,
                    base_mint_supply: fee_tier_supply(
                        bonding_curve.is_mayhem_mode,
                        base_mint_supply,
                    ),
                    // A freshly migrated pool has no boost, so effective == real.
                    real_quote_reserve: quote_reserve,
                };
                with(ctx)
            }
        }
    }

    /// Bonding curve buy: SOL in → tokens out.
    pub fn buy_quote_bonding_curve_sol_in(
        &self,
        global: &Global,
        fee_config: &FeeConfig,
        bonding_curve: &BondingCurve,
        mint_supply: u64,
        sol_amount: u64,
        slippage_bps: u16,
    ) -> QuoteResult<Quote> {
        let tokens_out = bc_math::buy_token_amount_from_sol_amount(
            global,
            fee_config,
            bonding_curve,
            mint_supply,
            sol_amount,
        )?;
        // Partial fill: the program re-prices the remaining supply and charges
        // only that (plus fees on it), so the budget is an upper bound.
        let input_amount_used = if tokens_out > 0 && tokens_out >= bonding_curve.real_token_reserves
        {
            bc_math::buy_sol_amount_from_token_amount(
                global,
                fee_config,
                bonding_curve,
                mint_supply,
                tokens_out,
            )?
        } else {
            sol_amount
        };
        Ok(Quote {
            amount: tokens_out,
            min_out: sub_slippage(tokens_out, slippage_bps),
            input_amount_used,
            max_input: sol_amount,
        })
    }

    /// Bonding curve buy: fixed token out → SOL cost.
    pub fn buy_quote_bonding_curve_token_out(
        &self,
        global: &Global,
        fee_config: &FeeConfig,
        bonding_curve: &BondingCurve,
        mint_supply: u64,
        token_amount: u64,
        slippage_bps: u16,
    ) -> QuoteResult<Quote> {
        let sol_cost = bc_math::buy_sol_amount_from_token_amount(
            global,
            fee_config,
            bonding_curve,
            mint_supply,
            token_amount,
        )?;
        // The program fills at most the remaining supply; promise no more.
        let tokens = token_amount.min(bonding_curve.real_token_reserves);
        Ok(Quote {
            amount: sol_cost,
            min_out: tokens,
            input_amount_used: tokens,
            max_input: add_slippage(sol_cost, slippage_bps),
        })
    }

    /// Bonding curve sell.
    pub fn sell_quote_bonding_curve(
        &self,
        global: &Global,
        fee_config: &FeeConfig,
        bonding_curve: &BondingCurve,
        mint_supply: u64,
        token_amount: u64,
        slippage_bps: u16,
    ) -> QuoteResult<Quote> {
        let sol_out = bc_math::sell_sol_amount_from_token_amount(
            global,
            fee_config,
            bonding_curve,
            mint_supply,
            token_amount,
        )?;
        Ok(Quote {
            amount: sol_out,
            min_out: sub_slippage(sol_out, slippage_bps),
            input_amount_used: token_amount,
            max_input: token_amount,
        })
    }

    /// AMM buy: quote in.
    pub fn buy_quote_amm_sol_in(
        &self,
        global_config: &GlobalConfig,
        fee_config: &FeeConfig,
        source: AmmQuoteSource<'_>,
        sol_amount: u64,
        slippage_bps: u16,
    ) -> QuoteResult<Quote> {
        Self::map_amm_quote_source(global_config, fee_config, source, |ctx| {
            let BuyQuoteInputResult {
                base_amount_out, ..
            } = amm_math::buy_quote_input(&ctx, sol_amount)?;
            Ok(Quote {
                amount: base_amount_out,
                min_out: sub_slippage(base_amount_out, slippage_bps),
                input_amount_used: sol_amount,
                max_input: add_slippage(sol_amount, slippage_bps),
            })
        })
    }

    /// AMM buy: token amount out.
    pub fn buy_quote_amm_token_out(
        &self,
        global_config: &GlobalConfig,
        fee_config: &FeeConfig,
        source: AmmQuoteSource<'_>,
        token_amount: u64,
        slippage_bps: u16,
    ) -> QuoteResult<Quote> {
        Self::map_amm_quote_source(global_config, fee_config, source, |ctx| {
            let BuyBaseInputResult { total_quote_in, .. } =
                amm_math::buy_base_input(&ctx, token_amount)?;
            Ok(Quote {
                amount: total_quote_in,
                min_out: token_amount,
                input_amount_used: token_amount,
                max_input: add_slippage(total_quote_in, slippage_bps),
            })
        })
    }

    /// AMM sell.
    pub fn sell_quote_amm(
        &self,
        global_config: &GlobalConfig,
        fee_config: &FeeConfig,
        source: AmmQuoteSource<'_>,
        token_amount: u64,
        slippage_bps: u16,
    ) -> QuoteResult<Quote> {
        Self::map_amm_quote_source(global_config, fee_config, source, |ctx| {
            let SellBaseInputResult {
                final_quote_out, ..
            } = amm_math::sell_base_input(&ctx, token_amount)?;
            Ok(Quote {
                amount: final_quote_out,
                min_out: sub_slippage(final_quote_out, slippage_bps),
                input_amount_used: token_amount,
                max_input: token_amount,
            })
        })
    }
}

/// Supply used for the fee-tier market cap: mayhem coins price off the fixed
/// total supply, not the live mint supply. Mirrors `Pool::market_cap`.
fn fee_tier_supply(is_mayhem_mode: bool, base_mint_supply: u64) -> u64 {
    if is_mayhem_mode {
        crate::client::math::bonding_curve::TOKEN_SUPPLY as u64
    } else {
        base_mint_supply
    }
}

/// Reserves `migrate_v2` deposits for a completed curve: the unsold supply,
/// and the raised quote less `pool_migration_fee` on a SOL curve only (a
/// token-quoted migration is paid for by the migrator).
fn estimated_reserves(global: &Global, bonding_curve: &BondingCurve) -> QuoteResult<(u64, u64)> {
    let base_reserve = bonding_curve
        .token_total_supply
        .checked_sub(global.initial_real_token_reserves)
        .ok_or(QuoteError::EmptyReserves)?;
    let migration_fee =
        if crate::client::math::fees::is_sol_like_quote_mint(&bonding_curve.quote_mint) {
            global.pool_migration_fee
        } else {
            0
        };
    let quote_reserve = bonding_curve
        .real_quote_reserves
        .checked_sub(migration_fee)
        .ok_or(QuoteError::EmptyReserves)?;
    if base_reserve == 0 || quote_reserve == 0 {
        return Err(QuoteError::EmptyReserves);
    }
    Ok((base_reserve, quote_reserve))
}
