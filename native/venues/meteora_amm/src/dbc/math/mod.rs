//! DBC quote math, ported from MeteoraAg/dynamic-bonding-curve-sdk
//! packages/dynamic-bonding-curve/src/{math, services/pool.ts} @
//! a28b7239e71899eb52ff7aacac4dec90441885c4 (MIT, see NOTICE).
//!
//! [`swap_quote`] quotes a swap on a live virtual pool from its account and
//! its config's; [`fresh_quote`] quotes one on the pool a config not yet on
//! chain would create (a launch's first buy). Both are the SDK's `swapQuote2`,
//! answer for answer; golden vectors recorded from the SDK hold them to it
//! (`tests/fixtures/dbc_swap`).

pub mod curve;
pub mod fee;
pub mod num;
pub mod swap;

use std::fmt;

use crate::dynamic_bonding_curve::accounts::{PoolConfig, VirtualPool};
use crate::dynamic_bonding_curve::types::ConfigParameters;

pub use fee::{BaseFee, DynamicFee, TradeDirection};
pub use swap::{migration_threshold_sqrt_price, SwapMode, SwapQuote};

/// Why the SDK refuses a quote. [`QuoteError::InsufficientLiquidity`] is
/// the exact-in trade that would buy past the migration threshold, which a
/// caller answers with a partial fill.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum QuoteError {
    /// "Insufficient Liquidity": the trade does not fit before migration.
    InsufficientLiquidity,
    /// "Virtual pool is completed": the pool has reached its threshold.
    PoolCompleted,
    /// "Amount is zero".
    AmountZero,
    /// "Not enough liquidity": an exact-out buy past the curve's end.
    NotEnoughLiquidity,
    /// Anything else the math refuses (overflow, a malformed curve).
    Math(String),
}

pub const INSUFFICIENT_LIQUIDITY: &str = "Insufficient Liquidity";

impl fmt::Display for QuoteError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            QuoteError::InsufficientLiquidity => f.write_str(INSUFFICIENT_LIQUIDITY),
            QuoteError::PoolCompleted => f.write_str("Virtual pool is completed"),
            QuoteError::AmountZero => f.write_str("Amount is zero"),
            QuoteError::NotEnoughLiquidity => f.write_str("Not enough liquidity"),
            QuoteError::Math(message) => f.write_str(message),
        }
    }
}

impl std::error::Error for QuoteError {}

impl From<QuoteError> for condor_tx_core::Error {
    fn from(e: QuoteError) -> Self {
        condor_tx_core::Error::new(e.to_string())
    }
}

/// One point of a curve: the sqrt price a segment ends at, and its liquidity.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CurvePoint {
    pub sqrt_price: u128,
    pub liquidity: u128,
}

/// What of a virtual pool the quote reads.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PoolSnapshot {
    pub sqrt_price: u128,
    pub quote_reserve: u64,
    pub activation_point: u64,
    pub volatility_accumulator: u128,
}

impl PoolSnapshot {
    pub fn from_virtual_pool(pool: &VirtualPool) -> Self {
        let s = &pool.pool_state;
        PoolSnapshot {
            sqrt_price: s.sqrt_price,
            quote_reserve: s.quote_reserve,
            activation_point: s.activation_point,
            volatility_accumulator: s.volatility_tracker.volatility_accumulator,
        }
    }

    /// The pool a launch creates: at the start price, empty, never traded
    /// (`buildSimulatedVirtualPool`).
    pub fn fresh(sqrt_start_price: u128) -> Self {
        PoolSnapshot {
            sqrt_price: sqrt_start_price,
            quote_reserve: 0,
            activation_point: 0,
            volatility_accumulator: 0,
        }
    }
}

/// What of a config the quote reads: an on-chain `PoolConfig`, or the
/// `ConfigParameters` a launch will create one from.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct QuoteConfig {
    pub base_fee: BaseFee,
    pub dynamic_fee: Option<DynamicFee>,
    pub collect_fee_mode: u8,
    pub migration_quote_threshold: u64,
    pub migration_sqrt_price: u128,
    pub sqrt_start_price: u128,
    /// Every point, zeros included for an on-chain config's 20: the walk
    /// skips them as the SDK's does.
    pub curve: Vec<CurvePoint>,
}

impl QuoteConfig {
    pub fn from_pool_config(config: &PoolConfig) -> Self {
        let base = &config.pool_fees.base_fee;
        let dynamic = &config.pool_fees.dynamic_fee;
        QuoteConfig {
            base_fee: BaseFee {
                cliff_fee_numerator: base.cliff_fee_numerator,
                first_factor: base.first_factor,
                second_factor: base.second_factor,
                third_factor: base.third_factor,
                base_fee_mode: base.base_fee_mode,
            },
            dynamic_fee: (dynamic.initialized != 0).then_some(DynamicFee {
                bin_step: dynamic.bin_step,
                variable_fee_control: dynamic.variable_fee_control,
            }),
            collect_fee_mode: config.collect_fee_mode,
            migration_quote_threshold: config.migration_quote_threshold,
            migration_sqrt_price: config.migration_sqrt_price,
            sqrt_start_price: config.sqrt_start_price,
            curve: config
                .curve
                .iter()
                .map(|p| CurvePoint {
                    sqrt_price: p.sqrt_price,
                    liquidity: p.liquidity,
                })
                .collect(),
        }
    }

    /// The config `params` would create (`normalizeQuoteConfig`): its
    /// migration price derived from the curve and threshold.
    pub fn from_config_parameters(params: &ConfigParameters) -> Result<Self, QuoteError> {
        if params.curve.is_empty() {
            return Err(QuoteError::Math("config.curve is empty".into()));
        }
        let curve: Vec<CurvePoint> = params
            .curve
            .iter()
            .map(|p| CurvePoint {
                sqrt_price: p.sqrt_price,
                liquidity: p.liquidity,
            })
            .collect();
        let migration_sqrt_price = migration_threshold_sqrt_price(
            params.migration_quote_threshold,
            params.sqrt_start_price,
            &curve,
        )?;
        let base = &params.pool_fees.base_fee;
        Ok(QuoteConfig {
            base_fee: BaseFee {
                cliff_fee_numerator: base.cliff_fee_numerator,
                first_factor: base.first_factor,
                second_factor: base.second_factor,
                third_factor: base.third_factor,
                base_fee_mode: base.base_fee_mode,
            },
            dynamic_fee: params.pool_fees.dynamic_fee.as_ref().map(|d| DynamicFee {
                bin_step: d.bin_step,
                variable_fee_control: d.variable_fee_control,
            }),
            collect_fee_mode: params.collect_fee_mode,
            migration_quote_threshold: params.migration_quote_threshold,
            migration_sqrt_price,
            sqrt_start_price: params.sqrt_start_price,
            curve,
        })
    }
}

/// `swapQuote2` for a swap on a live pool. `eligible_for_first_swap_with_min_fee`
/// is the config's `enable_first_swap_with_min_fee` on a pool that has never
/// swapped (`has_swap == 0`).
#[allow(clippy::too_many_arguments)]
pub fn swap_quote(
    pool: &VirtualPool,
    config: &PoolConfig,
    swap_base_for_quote: bool,
    mode: SwapMode,
    has_referral: bool,
    eligible_for_first_swap_with_min_fee: bool,
    current_point: u64,
    slippage_bps: u32,
) -> Result<SwapQuote, QuoteError> {
    swap::quote(
        &PoolSnapshot::from_virtual_pool(pool),
        &QuoteConfig::from_pool_config(config),
        swap_base_for_quote,
        mode,
        has_referral,
        eligible_for_first_swap_with_min_fee,
        current_point,
        slippage_bps,
    )
}

/// A swap on the fresh pool `config` would create, before it exists
/// (`getQuoteFromInputAmount` / `getQuoteFromOutputAmount`); the SDK's
/// defaults are no referral, not the first-swap fee, current point 0.
#[allow(clippy::too_many_arguments)]
pub fn fresh_quote(
    config: &QuoteConfig,
    swap_base_for_quote: bool,
    mode: SwapMode,
    has_referral: bool,
    eligible_for_first_swap_with_min_fee: bool,
    current_point: u64,
    slippage_bps: u32,
) -> Result<SwapQuote, QuoteError> {
    swap::quote(
        &PoolSnapshot::fresh(config.sqrt_start_price),
        config,
        swap_base_for_quote,
        mode,
        has_referral,
        eligible_for_first_swap_with_min_fee,
        current_point,
        slippage_bps,
    )
}

/// The price of one whole base token in whole quote tokens at `sqrt_price`
/// (Q64.64): `sqrt_price² / 2^128 · 10^(base_decimals − quote_decimals)`.
/// Display only: an `f64` from the exact integers.
pub fn price_from_sqrt_price(sqrt_price: u128, base_decimals: u8, quote_decimals: u8) -> f64 {
    let square = num::big(sqrt_price) * num::big(sqrt_price);
    let whole = square >> 128;
    let fraction = square - (whole << 128);
    // sqrt_price < 2^128, so both halves fit a u128.
    let whole = u128::try_from(&whole).unwrap_or(u128::MAX);
    let fraction = u128::try_from(&fraction).unwrap_or(0);
    let lamport_price = as_f64(whole) + as_f64(fraction) / 2f64.powi(128);
    lamport_price * 10f64.powi(i32::from(base_decimals) - i32::from(quote_decimals))
}

#[allow(clippy::cast_precision_loss)]
fn as_f64(value: u128) -> f64 {
    value as f64
}

/// How far the pool is toward its migration threshold, in `[0, 1]`
/// (`quote_reserve / migration_quote_threshold`).
pub fn migration_progress(quote_reserve: u64, migration_quote_threshold: u64) -> f64 {
    if migration_quote_threshold == 0 {
        return 0.0;
    }
    (as_f64(u128::from(quote_reserve)) / as_f64(u128::from(migration_quote_threshold))).min(1.0)
}
#[cfg(test)]
mod tests;
