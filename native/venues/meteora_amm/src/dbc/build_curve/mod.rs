//! A DBC config built for one launch from its terms (market caps, fees,
//! supply, the partner's share), and the curve's preview figures.
//!
//! Ported from gateway-condor-agents src/launch/launch-config.ts
//! (`buildChildCurveParams`, `curveBetweenCaps`, `curveWithLeftover`,
//! `curveBase`, `meteoraTokenSupply`, `poolFeeOptionOf`, `QUOTE_ASSETS`),
//! src/launch/launch-common.ts (`meteoraCurveOptions`),
//! src/launch/launch-wallet.ts (the `meteora` branch and `partnerTerms`) and
//! src/launch/curve-terms.ts (`meteoraLaunchCurve`) @ 0e2acbce, on
//! MeteoraAg/dynamic-bonding-curve-sdk's `buildCurveWithMarketCap` @
//! a28b7239e71899eb52ff7aacac4dec90441885c4 (MIT, see NOTICE), ported in
//! [`sdk`] with decimal.js's arithmetic in [`decimal`].
//!
//! The terms every Condor launch keeps: a Token-2022 base mint of six
//! decimals and a fixed supply with immutable authorities, a flat curve fee
//! collected in quote with the SDK's default dynamic fee, no pool creation
//! fee and no first-swap discount, timestamp activation, no locked vesting,
//! nothing taken from the raise at graduation, and the graduated DAMM v2 pool
//! on a fixed fee tier with all of its liquidity permanently locked (the
//! creator's, less the partner's share when a partner is named).

mod decimal;
mod sdk;

use num_bigint::BigInt;

use condor_tx_core::{Error, Pubkey, Result};

use crate::dynamic_bonding_curve::types::{
    BaseFeeParameters, ConfigParameters, DynamicFeeParameters, LiquidityDistributionParameters,
    LiquidityVestingInfoParams, LockedVestingParams, MigratedPoolFee,
    MigratedPoolMarketCapFeeSchedulerParams, MigrationFee, PoolFeeParameters, TokenSupplyParams,
};
use decimal::Dec;

/// The two assets a launch may be quoted in.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum QuoteAsset {
    Sol,
    Usdc,
}

const SOL_MINT: &str = "So11111111111111111111111111111111111111112";
const USDC_MINT: &str = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v";

/// What a launch's default curve raises: ten SOL, or a thousand USDC.
const GRADUATION_TARGET_SOL: f64 = 10.0;
const GRADUATION_TARGET_USDC: f64 = 1_000.0;
/// How far a default curve climbs: sixteen times where it starts.
const GRADUATION_CAP_RATIO: f64 = 16.0;
/// The pool's share of the raise the default caps were solved for.
const DEFAULT_CAPS_POOL_SHARE: f64 = 0.2;

impl QuoteAsset {
    /// The asset a quote mint is, or a refusal naming the two.
    pub fn from_mint(mint: &Pubkey) -> Result<Self> {
        match mint.to_string().as_str() {
            SOL_MINT => Ok(QuoteAsset::Sol),
            USDC_MINT => Ok(QuoteAsset::Usdc),
            other => Err(Error::new(format!(
                "a launch cannot be quoted in {other}: Condor launches against SOL ({SOL_MINT}) and USDC ({USDC_MINT})"
            ))),
        }
    }

    /// The quote mint's decimals.
    pub fn decimals(self) -> u8 {
        match self {
            QuoteAsset::Sol => 9,
            QuoteAsset::Usdc => 6,
        }
    }

    fn graduation_target(self) -> f64 {
        match self {
            QuoteAsset::Sol => GRADUATION_TARGET_SOL,
            QuoteAsset::Usdc => GRADUATION_TARGET_USDC,
        }
    }

    /// The default curve's graduation cap (`capFor`).
    fn default_graduation_market_cap(self) -> f64 {
        self.graduation_target() * (GRADUATION_CAP_RATIO.sqrt() + DEFAULT_CAPS_POOL_SHARE)
    }

    fn default_initial_market_cap(self) -> f64 {
        self.default_graduation_market_cap() / GRADUATION_CAP_RATIO
    }
}

/// The curve a launch asks for: the fields a curve preview and a wallet
/// launch's `meteora` terms take.
#[derive(Debug, Clone, PartialEq)]
pub struct CurveTerms {
    pub quote: QuoteAsset,
    /// The curve's starting market cap, in quote; the asset's default when `None`.
    pub initial_market_cap: Option<f64>,
    /// The market cap it graduates at, in quote; the asset's default when `None`.
    pub graduation_market_cap: Option<f64>,
    /// The curve's fee, in bps: 25 to 1,000.
    pub base_fee_bps: u16,
    /// The graduated DAMM v2 pool's fee, in bps: 25, 30, 100, 200, 400 or 600.
    pub pool_fee_bps: u16,
    /// Whole tokens minted, at six decimals: 1,000 to 10,000,000,000; 10,000 when `None`.
    pub supply: Option<u64>,
}

/// A DBC partner (fee claimer) and its share: `fee_pct` of every curve fee
/// and `locked_lp_pct` of the graduated liquidity, permanently locked; the
/// creator keeps the rest of both.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PartnerTerms {
    pub fee_pct: u8,
    pub locked_lp_pct: u8,
}

/// A launch's config terms: its curve and, optionally, a partner.
#[derive(Debug, Clone, PartialEq)]
pub struct LaunchTerms {
    pub curve: CurveTerms,
    pub partner: Option<PartnerTerms>,
}

/// A fresh curve's figures, as a curve preview answers them: a buy of
/// `q` quote after fees gets `virtual_base − virtual_base·virtual_quote /
/// (virtual_quote + q)` tokens, and the curve graduates after selling
/// `sellable_base` tokens for `graduation_quote`. UI units.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CurvePreview {
    pub virtual_base: f64,
    pub virtual_quote: f64,
    pub sellable_base: f64,
    pub graduation_quote: f64,
    pub fee_bps: u16,
}

/// The fixed fee tiers of a graduated pool, by `MigrationFeeOption`.
const POOL_FEE_OPTION_BPS: [u16; 6] = [25, 30, 100, 200, 400, 600];
const DEFAULT_TOKEN_SUPPLY: u64 = 10_000;
const MIN_TOKEN_SUPPLY: u64 = 1_000;
const MAX_TOKEN_SUPPLY: u64 = 10_000_000_000;
/// The base mint's decimals.
const TOKEN_DECIMALS: u8 = 6;
const BASE_FEE_BPS_MIN: u16 = 25;
const BASE_FEE_BPS_MAX: u16 = 1_000;
/// Half a token per million of supply: the rounding margin held back.
const LEFTOVER_DUST_SHARE: f64 = 0.5 / 1_000_000.0;
/// How many raw units past it the margin may grow looking for a curve DBC's
/// builder accepts.
const LEFTOVER_MARGIN_SEARCH: u64 = 256;
/// The creator's share of the curve's fees, absent a partner.
const CREATOR_TRADING_FEE_PCT: u8 = 100;

/// `Number.prototype.toString` of a finite number, for messages.
fn js(value: f64) -> String {
    let abs = value.abs();
    if abs == 0.0 || (1e-7..1e21).contains(&abs) {
        return Dec::js_number(value)
            .map(|d| d.to_string())
            .unwrap_or_else(|_| value.to_string());
    }
    let text = format!("{value:e}");
    match text.split_once('e') {
        Some((m, e)) if !e.starts_with('-') => format!("{m}e+{e}"),
        _ => text,
    }
}

/// `poolFeeOptionOf`.
fn pool_fee_option_of(bps: u16) -> Result<u8> {
    POOL_FEE_OPTION_BPS
        .iter()
        .position(|&b| b == bps)
        .map(|i| i as u8)
        .ok_or_else(|| {
            Error::new(format!(
                "poolFeeBps must be one of 25, 30, 100, 200, 400, 600 (got {bps})"
            ))
        })
}

/// `meteoraTokenSupply`.
fn token_supply(supply: Option<u64>) -> Result<u64> {
    let Some(supply) = supply else {
        return Ok(DEFAULT_TOKEN_SUPPLY);
    };
    if !(MIN_TOKEN_SUPPLY..=MAX_TOKEN_SUPPLY).contains(&supply) {
        return Err(Error::new(format!(
            "supply must be a whole number of tokens from {MIN_TOKEN_SUPPLY} to {MAX_TOKEN_SUPPLY} (got {supply})"
        )));
    }
    Ok(supply)
}

/// A market cap, when given, is a positive number.
fn positive(value: Option<f64>, what: &str) -> Result<()> {
    match value {
        Some(v) if !(v.is_finite() && v > 0.0) => Err(Error::new(format!(
            "{what} must be positive (got {})",
            js(v)
        ))),
        _ => Ok(()),
    }
}

/// What `meteoraCurveOptions` → `buildChildCurveParams` → `curveBetweenCaps`
/// resolve a launch's curve terms to.
struct Resolved {
    built: sdk::BuiltCurve,
    base_fee_bps: u16,
    pool_fee_option: u8,
}

fn resolve(terms: &CurveTerms) -> Result<Resolved> {
    positive(terms.initial_market_cap, "initialMarketCap")?;
    positive(terms.graduation_market_cap, "graduationMarketCap")?;
    // meteoraCurveOptions
    let initial = terms
        .initial_market_cap
        .unwrap_or_else(|| terms.quote.default_initial_market_cap());
    let graduation = terms
        .graduation_market_cap
        .unwrap_or_else(|| terms.quote.default_graduation_market_cap());
    let supply = token_supply(terms.supply)?;
    // buildChildCurveParams
    if !(BASE_FEE_BPS_MIN..=BASE_FEE_BPS_MAX).contains(&terms.base_fee_bps) {
        return Err(Error::new(format!(
            "baseFeeBps must be between {BASE_FEE_BPS_MIN} and {BASE_FEE_BPS_MAX} (got {})",
            terms.base_fee_bps
        )));
    }
    let pool_fee_option = pool_fee_option_of(terms.pool_fee_bps)?;
    // curveBetweenCaps
    if graduation.partial_cmp(&initial) != Some(std::cmp::Ordering::Greater) {
        return Err(Error::new(format!(
            "graduationMarketCap ({}) must be above initialMarketCap ({}) — a curve that does not rise has nothing to sell",
            js(graduation),
            js(initial)
        )));
    }
    let quote_decimals = terms.quote.decimals();
    let unit = 10f64.powi(i32::from(TOKEN_DECIMALS));
    let margin = (supply as f64 * LEFTOVER_DUST_SHARE * unit).floor() as u64;
    let mut shortfall = String::new();
    for extra in 0..=LEFTOVER_MARGIN_SEARCH {
        let curve = sdk::MarketCapCurve {
            initial_market_cap: initial,
            migration_market_cap: graduation,
            total_token_supply: supply,
            leftover: (margin + extra) as f64 / unit,
            token_base_decimal: TOKEN_DECIMALS,
            token_quote_decimal: quote_decimals,
            migration_fee_percent: 0,
        };
        match sdk::build_curve_with_market_cap(&curve) {
            Ok(built) => {
                return Ok(Resolved {
                    built,
                    base_fee_bps: terms.base_fee_bps,
                    pool_fee_option,
                })
            }
            Err(e) if e.0.contains("Not enough liquidity") => shortfall = e.0,
            Err(e) => return Err(e),
        }
    }
    Err(Error::new(format!(
        "DBC cannot build a curve for caps {} → {} on a supply of {supply} at {quote_decimals} quote decimals \
         ({shortfall}, at every rounding margin from {margin} to {} raw units): the pool's side rounds short \
         when a token is worth too much of the quote in raw units; a larger supply or a smaller raise builds",
        js(initial),
        js(graduation),
        margin + LEFTOVER_MARGIN_SEARCH
    )))
}

fn to_u64(v: &BigInt, what: &str) -> Result<u64> {
    u64::try_from(v).map_err(|_| Error::new(format!("{what} {v} does not fit a u64")))
}

fn to_u128(v: &BigInt, what: &str) -> Result<u128> {
    u128::try_from(v).map_err(|_| Error::new(format!("{what} {v} does not fit a u128")))
}

/// The `create_config` parameters for a launch on `terms`, checked as the
/// SDK's `validateConfigParameters` checks them before `create_config`.
pub fn launch_config(terms: &LaunchTerms) -> Result<ConfigParameters> {
    // partnerTerms, and the bounds of its two percentages.
    if let Some(p) = terms.partner {
        if !(1..=100).contains(&p.fee_pct) {
            return Err(Error::new(format!(
                "partnerFeePct must be a whole percent from 1 to 100 (got {})",
                p.fee_pct
            )));
        }
        if p.locked_lp_pct > 100 {
            return Err(Error::new(format!(
                "partnerLockedLpPct must be a whole percent from 0 to 100 (got {})",
                p.locked_lp_pct
            )));
        }
    }
    let resolved = resolve(&terms.curve)?;
    let cliff_fee_numerator = sdk::bps_to_fee_numerator(resolved.base_fee_bps);
    sdk::validate(&resolved.built, cliff_fee_numerator, 0)?;
    let built = &resolved.built;
    let (max_volatility_accumulator, variable_fee_control) =
        sdk::dynamic_fee(resolved.base_fee_bps)?;
    let total_supply = to_u64(&built.total_supply, "the token supply")?;
    let curve = built
        .curve
        .iter()
        .map(|p| {
            Ok(LiquidityDistributionParameters {
                sqrt_price: to_u128(&p.sqrt_price, "a curve point's sqrt price")?,
                liquidity: to_u128(&p.liquidity, "a curve point's liquidity")?,
            })
        })
        .collect::<Result<Vec<_>>>()?;
    let (creator_trading_fee_percentage, partner_locked, creator_locked) = match terms.partner {
        Some(p) => (100 - p.fee_pct, p.locked_lp_pct, 100 - p.locked_lp_pct),
        None => (CREATOR_TRADING_FEE_PCT, 0, 100),
    };
    let no_vesting = || LiquidityVestingInfoParams {
        vesting_percentage: 0,
        bps_per_period: 0,
        number_of_periods: 0,
        cliff_duration_from_migration_time: 0,
        frequency: 0,
    };
    Ok(ConfigParameters {
        pool_fees: PoolFeeParameters {
            base_fee: BaseFeeParameters {
                cliff_fee_numerator,
                first_factor: 0,
                second_factor: 0,
                third_factor: 0,
                // FeeSchedulerLinear
                base_fee_mode: 0,
            },
            dynamic_fee: Some(DynamicFeeParameters {
                bin_step: sdk::BIN_STEP_BPS_DEFAULT,
                bin_step_u128: sdk::BIN_STEP_BPS_U128_DEFAULT,
                filter_period: sdk::DYNAMIC_FEE_FILTER_PERIOD_DEFAULT,
                decay_period: sdk::DYNAMIC_FEE_DECAY_PERIOD_DEFAULT,
                reduction_factor: sdk::DYNAMIC_FEE_REDUCTION_FACTOR_DEFAULT,
                max_volatility_accumulator,
                variable_fee_control,
            }),
        },
        // QuoteToken
        collect_fee_mode: 0,
        // MET_DAMM_V2
        migration_option: 1,
        // Timestamp
        activation_type: 1,
        // Token2022
        token_type: 1,
        token_decimal: TOKEN_DECIMALS,
        partner_liquidity_percentage: 0,
        partner_permanent_locked_liquidity_percentage: partner_locked,
        creator_liquidity_percentage: 0,
        creator_permanent_locked_liquidity_percentage: creator_locked,
        migration_quote_threshold: to_u64(
            &built.migration_quote_threshold,
            "the migration quote threshold",
        )?,
        sqrt_start_price: to_u128(&built.sqrt_start_price, "the start sqrt price")?,
        locked_vesting: LockedVestingParams {
            amount_per_period: 0,
            cliff_duration_from_migration_time: 0,
            frequency: 0,
            number_of_period: 0,
            cliff_unlock_amount: 0,
        },
        migration_fee_option: resolved.pool_fee_option,
        token_supply: Some(TokenSupplyParams {
            pre_migration_token_supply: total_supply,
            post_migration_token_supply: total_supply,
        }),
        creator_trading_fee_percentage,
        // Immutable
        token_update_authority: 1,
        migration_fee: MigrationFee {
            fee_percentage: 0,
            creator_fee_percentage: 0,
        },
        migrated_pool_fee: MigratedPoolFee {
            collect_fee_mode: 0,
            dynamic_fee: 0,
            pool_fee_bps: 0,
        },
        pool_creation_fee: 0,
        partner_liquidity_vesting_info: no_vesting(),
        creator_liquidity_vesting_info: no_vesting(),
        // FeeTimeSchedulerLinear
        migrated_pool_base_fee_mode: 0,
        migrated_pool_market_cap_fee_scheduler_params: MigratedPoolMarketCapFeeSchedulerParams {
            number_of_period: 0,
            sqrt_price_step_bps: 0,
            scheduler_expiration_duration: 0,
            reduction_factor: 0,
        },
        enable_first_swap_with_min_fee: false,
        compounding_fee_bps: 0,
        padding: [0; 2],
        curve,
    })
}

/// A fresh curve's figures for `terms` (`meteoraLaunchCurve`). A market-cap
/// curve sells over one liquidity range up to its migration price, a
/// constant product over virtual reserves: with start price `p`, `S` tokens
/// sold for `Q` quote, `virtual_base = S·Q / (Q − S·p)` and
/// `virtual_quote = p · virtual_base`.
pub fn launch_curve_preview(terms: &CurveTerms) -> Result<CurvePreview> {
    let resolved = resolve(terms)?;
    let built = &resolved.built;
    let quote_decimals = i32::from(terms.quote.decimals());
    let base_decimals = i32::from(TOKEN_DECIMALS);
    // curveSwapBase
    let migration_sqrt_price = sdk::migration_threshold_price(
        &built.migration_quote_threshold,
        &built.sqrt_start_price,
        &built.curve,
    )?;
    let swap_base =
        sdk::base_token_for_swap(&built.sqrt_start_price, &migration_sqrt_price, &built.curve)?;
    let ten = Dec::from_u64(10);
    let sold = Dec::int(&swap_base).div(&ten.pow(base_decimals)?)?;
    let raise = Dec::int(&built.migration_quote_threshold).div(&ten.pow(quote_decimals)?)?;
    let sqrt = Dec::int(&built.sqrt_start_price).div(&Dec::from_u64(2).pow(64)?)?;
    let price = sqrt.pow(2)?.mul(&ten.pow(base_decimals - quote_decimals)?);
    let denominator = raise.sub(&sold.mul(&price));
    if !denominator.is_positive() {
        return Err(Error::new(format!(
            "The curve sells {sold} tokens for {raise} at a start price {price}: not a rising curve"
        )));
    }
    let virtual_base = sold.mul(&raise).div(&denominator)?;
    Ok(CurvePreview {
        virtual_base: virtual_base.to_f64(),
        virtual_quote: virtual_base.mul(&price).to_f64(),
        sellable_base: sold.to_f64(),
        graduation_quote: raise.to_f64(),
        fee_bps: terms.base_fee_bps,
    })
}

#[cfg(test)]
mod tests;
