//! `meteora_amm` for Python: Meteora DAMM v2 and Dynamic Bonding Curve
//! account reads, math and instructions. Every function runs through
//! `guard`, so an error or panic raises `NativeError` naming it.

use std::str::FromStr;

use condor_tx_core::{guard, Error, Failure, Instruction, Pubkey, Result};
use meteora_amm::{damm, dbc};
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::NativeError;

type Ix = (String, Vec<(String, bool, bool)>, Vec<u8>);

fn raise(failure: Failure) -> PyErr {
    NativeError::new_err(failure.to_string())
}

fn key(text: &str, what: &str) -> Result<Pubkey> {
    Pubkey::from_str(text)
        .map_err(|e| Error::new(format!("{what} {text:?} is not an address: {e}")))
}

fn keys(texts: &[String], what: &str) -> Result<Vec<Pubkey>> {
    texts.iter().map(|t| key(t, what)).collect()
}

fn to_py(ix: Instruction) -> Ix {
    (
        ix.program_id.to_string(),
        ix.accounts
            .into_iter()
            .map(|a| (a.pubkey.to_string(), a.is_signer, a.is_writable))
            .collect(),
        ix.data,
    )
}

fn all_to_py(ixs: Vec<Instruction>) -> Vec<Ix> {
    ixs.into_iter().map(to_py).collect()
}

/// A field of a decoded account as it crosses to Python.
enum Value {
    Key(Pubkey),
    Int(u128),
}

type Fields = Vec<(&'static str, Value)>;

fn to_dict<'py>(py: Python<'py>, fields: Fields) -> PyResult<Bound<'py, PyDict>> {
    let dict = PyDict::new(py);
    for (name, value) in fields {
        match value {
            Value::Key(k) => dict.set_item(name, k.to_string())?,
            Value::Int(n) => dict.set_item(name, n)?,
        }
    }
    Ok(dict)
}

fn swap_mode(mode: &str) -> Result<damm::ix::SwapMode> {
    match mode {
        "exact_in" => Ok(damm::ix::SwapMode::ExactIn),
        "partial_fill" => Ok(damm::ix::SwapMode::PartialFill),
        "exact_out" => Ok(damm::ix::SwapMode::ExactOut),
        other => Err(Error::new(format!(
            "a swap mode is exact_in, partial_fill or exact_out, not {other:?}"
        ))),
    }
}

// ── DAMM v2 accounts ─────────────────────────────────────────────────────────

/// A DAMM v2 pool's fields, from its account bytes.
#[pyfunction]
fn damm_pool<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let fields = guard("meteora_damm", "pool", || {
        let p = damm::state::pool(data)?;
        Ok(vec![
            ("token_a_mint", Value::Key(p.token_a_mint)),
            ("token_b_mint", Value::Key(p.token_b_mint)),
            ("token_a_vault", Value::Key(p.token_a_vault)),
            ("token_b_vault", Value::Key(p.token_b_vault)),
            (
                "token_a_program",
                Value::Key(damm::state::token_program(p.token_a_flag)?),
            ),
            (
                "token_b_program",
                Value::Key(damm::state::token_program(p.token_b_flag)?),
            ),
            ("creator", Value::Key(p.creator)),
            ("liquidity", Value::Int(p.liquidity)),
            ("sqrt_price", Value::Int(p.sqrt_price)),
            ("sqrt_min_price", Value::Int(p.sqrt_min_price)),
            ("sqrt_max_price", Value::Int(p.sqrt_max_price)),
            ("token_a_amount", Value::Int(p.token_a_amount.into())),
            ("token_b_amount", Value::Int(p.token_b_amount.into())),
            ("activation_point", Value::Int(p.activation_point.into())),
            ("activation_type", Value::Int(p.activation_type.into())),
            ("pool_status", Value::Int(p.pool_status.into())),
            ("collect_fee_mode", Value::Int(p.collect_fee_mode.into())),
            ("pool_type", Value::Int(p.pool_type.into())),
            ("fee_version", Value::Int(p.fee_version.into())),
            (
                "protocol_fee_percent",
                Value::Int(p.pool_fees.protocol_fee_percent.into()),
            ),
            (
                "compounding_fee_bps",
                Value::Int(p.pool_fees.compounding_fee_bps.into()),
            ),
            (
                "permanent_lock_liquidity",
                Value::Int(p.permanent_lock_liquidity),
            ),
        ])
    })
    .map_err(raise)?;
    to_dict(py, fields)
}

/// A DAMM v2 position's fields, from its account bytes.
#[pyfunction]
fn damm_position<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let fields = guard("meteora_damm", "position", || {
        let p = damm::state::position(data)?;
        Ok(vec![
            ("pool", Value::Key(p.pool)),
            ("nft_mint", Value::Key(p.nft_mint)),
            (
                "position_nft_account",
                Value::Key(damm::state::position_nft_account(&p.nft_mint)),
            ),
            ("unlocked_liquidity", Value::Int(p.unlocked_liquidity)),
            ("vested_liquidity", Value::Int(p.vested_liquidity)),
            (
                "permanent_locked_liquidity",
                Value::Int(p.permanent_locked_liquidity),
            ),
            ("fee_a_pending", Value::Int(p.fee_a_pending.into())),
            ("fee_b_pending", Value::Int(p.fee_b_pending.into())),
            (
                "total_claimed_a_fee",
                Value::Int(p.metrics.total_claimed_a_fee.into()),
            ),
            (
                "total_claimed_b_fee",
                Value::Int(p.metrics.total_claimed_b_fee.into()),
            ),
        ])
    })
    .map_err(raise)?;
    to_dict(py, fields)
}

/// A DAMM v2 config's fields, from its account bytes.
#[pyfunction]
fn damm_config<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let fields = guard("meteora_damm", "config", || {
        let c = damm::state::config(data)?;
        Ok(vec![
            (
                "pool_creator_authority",
                Value::Key(c.pool_creator_authority),
            ),
            ("activation_type", Value::Int(c.activation_type.into())),
            ("collect_fee_mode", Value::Int(c.collect_fee_mode.into())),
            ("config_type", Value::Int(c.config_type.into())),
            ("sqrt_min_price", Value::Int(c.sqrt_min_price)),
            ("sqrt_max_price", Value::Int(c.sqrt_max_price)),
        ])
    })
    .map_err(raise)?;
    to_dict(py, fields)
}

/// The address of a position (and of the account holding its NFT), by the NFT's mint.
#[pyfunction]
fn damm_position_addresses(nft_mint: &str) -> PyResult<(String, String)> {
    guard("meteora_damm", "position_addresses", || {
        let mint = key(nft_mint, "nft_mint")?;
        Ok((
            damm::state::position_address(&mint).to_string(),
            damm::state::position_nft_account(&mint).to_string(),
        ))
    })
    .map_err(raise)
}

/// `[(instruction name, discriminator)]` of every DAMM v2 instruction the adapter builds.
#[pyfunction]
fn damm_discriminators() -> PyResult<Vec<(String, Vec<u8>)>> {
    guard("meteora_damm", "discriminators", || {
        Ok(damm::ix::discriminators()
            .into_iter()
            .map(|(n, d)| (n.to_string(), d.to_vec()))
            .collect())
    })
    .map_err(raise)
}

/// `[(instruction name, discriminator)]` of every DBC instruction the adapter builds.
#[pyfunction]
fn dbc_discriminators() -> PyResult<Vec<(String, Vec<u8>)>> {
    guard("meteora_dbc", "discriminators", || {
        Ok(dbc::ix::discriminators()
            .into_iter()
            .map(|(n, d)| (n.to_string(), d.to_vec()))
            .collect())
    })
    .map_err(raise)
}

/// The pool `initialize_pool` creates for two mints on a config.
#[pyfunction]
fn damm_pool_address(config: &str, mint_a: &str, mint_b: &str) -> PyResult<String> {
    guard("meteora_damm", "pool_address", || {
        Ok(damm::state::pool_address(
            &key(config, "config")?,
            &key(mint_a, "mint_a")?,
            &key(mint_b, "mint_b")?,
        )
        .to_string())
    })
    .map_err(raise)
}

// ── DAMM v2 instructions ─────────────────────────────────────────────────────

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn damm_swap_ix(
    pool: &str,
    pool_data: &[u8],
    payer: &str,
    input_mint: &str,
    mode: &str,
    amount_0: u64,
    amount_1: u64,
    sysvar_instructions: bool,
) -> PyResult<Vec<Ix>> {
    guard("meteora_damm", "swap_ix", || {
        damm::ix::swap(
            &key(pool, "pool")?,
            &damm::state::pool(pool_data)?,
            &key(payer, "payer")?,
            &key(input_mint, "input_mint")?,
            swap_mode(mode)?,
            amount_0,
            amount_1,
            sysvar_instructions,
        )
        .map(all_to_py)
    })
    .map_err(raise)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn damm_create_position_ix(
    pool: &str,
    pool_data: &[u8],
    owner: &str,
    nft_mint: &str,
    liquidity_delta: u128,
    threshold_a: u64,
    threshold_b: u64,
    max_a: u64,
    max_b: u64,
) -> PyResult<Vec<Ix>> {
    guard("meteora_damm", "create_position_ix", || {
        damm::ix::create_position_and_add_liquidity(
            &key(pool, "pool")?,
            &damm::state::pool(pool_data)?,
            &key(owner, "owner")?,
            &key(nft_mint, "nft_mint")?,
            damm::ix::LiquidityChange {
                liquidity_delta,
                threshold_a,
                threshold_b,
            },
            max_a,
            max_b,
        )
        .map(all_to_py)
    })
    .map_err(raise)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn damm_add_liquidity_ix(
    pool: &str,
    pool_data: &[u8],
    owner: &str,
    position: &str,
    nft_account: &str,
    liquidity_delta: u128,
    threshold_a: u64,
    threshold_b: u64,
    max_a: u64,
    max_b: u64,
) -> PyResult<Vec<Ix>> {
    guard("meteora_damm", "add_liquidity_ix", || {
        damm::ix::add_liquidity(
            &key(pool, "pool")?,
            &damm::state::pool(pool_data)?,
            &key(owner, "owner")?,
            &key(position, "position")?,
            &key(nft_account, "nft_account")?,
            damm::ix::LiquidityChange {
                liquidity_delta,
                threshold_a,
                threshold_b,
            },
            max_a,
            max_b,
        )
        .map(all_to_py)
    })
    .map_err(raise)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn damm_remove_liquidity_ix(
    pool: &str,
    pool_data: &[u8],
    owner: &str,
    position: &str,
    nft_account: &str,
    liquidity_delta: u128,
    threshold_a: u64,
    threshold_b: u64,
    vestings: Vec<String>,
) -> PyResult<Vec<Ix>> {
    guard("meteora_damm", "remove_liquidity_ix", || {
        damm::ix::remove_liquidity(
            &key(pool, "pool")?,
            &damm::state::pool(pool_data)?,
            &key(owner, "owner")?,
            &key(position, "position")?,
            &key(nft_account, "nft_account")?,
            damm::ix::LiquidityChange {
                liquidity_delta,
                threshold_a,
                threshold_b,
            },
            &keys(&vestings, "vesting")?,
        )
        .map(all_to_py)
    })
    .map_err(raise)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn damm_close_position_ix(
    pool: &str,
    pool_data: &[u8],
    owner: &str,
    position: &str,
    position_data: &[u8],
    nft_account: &str,
    threshold_a: u64,
    threshold_b: u64,
    vestings: Vec<String>,
) -> PyResult<Vec<Ix>> {
    guard("meteora_damm", "close_position_ix", || {
        damm::ix::remove_all_liquidity_and_close(
            &key(pool, "pool")?,
            &damm::state::pool(pool_data)?,
            &key(owner, "owner")?,
            &key(position, "position")?,
            &damm::state::position(position_data)?,
            &key(nft_account, "nft_account")?,
            threshold_a,
            threshold_b,
            &keys(&vestings, "vesting")?,
        )
        .map(all_to_py)
    })
    .map_err(raise)
}

#[pyfunction]
fn damm_claim_position_fee_ix(
    pool: &str,
    pool_data: &[u8],
    owner: &str,
    payer: &str,
    position: &str,
    nft_account: &str,
) -> PyResult<Vec<Ix>> {
    guard("meteora_damm", "claim_position_fee_ix", || {
        damm::ix::claim_position_fee(
            &key(pool, "pool")?,
            &damm::state::pool(pool_data)?,
            &key(owner, "owner")?,
            &key(payer, "payer")?,
            &key(position, "position")?,
            &key(nft_account, "nft_account")?,
        )
        .map(all_to_py)
    })
    .map_err(raise)
}

// ── DBC accounts ─────────────────────────────────────────────────────────────

/// A DBC virtual pool's fields, from its account bytes.
#[pyfunction]
fn dbc_pool<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let fields = guard("meteora_dbc", "pool", || {
        let p = dbc::state::pool(data)?.pool_state;
        Ok(vec![
            ("config", Value::Key(p.config)),
            ("creator", Value::Key(p.creator)),
            ("base_mint", Value::Key(p.base_mint)),
            ("base_vault", Value::Key(p.base_vault)),
            ("quote_vault", Value::Key(p.quote_vault)),
            ("base_reserve", Value::Int(p.base_reserve.into())),
            ("quote_reserve", Value::Int(p.quote_reserve.into())),
            ("partner_base_fee", Value::Int(p.partner_base_fee.into())),
            ("partner_quote_fee", Value::Int(p.partner_quote_fee.into())),
            ("creator_base_fee", Value::Int(p.creator_base_fee.into())),
            ("creator_quote_fee", Value::Int(p.creator_quote_fee.into())),
            ("protocol_base_fee", Value::Int(p.protocol_base_fee.into())),
            (
                "protocol_quote_fee",
                Value::Int(p.protocol_quote_fee.into()),
            ),
            ("sqrt_price", Value::Int(p.sqrt_price)),
            ("activation_point", Value::Int(p.activation_point.into())),
            ("pool_type", Value::Int(p.pool_type.into())),
            ("is_migrated", Value::Int(p.is_migrated.into())),
            (
                "migration_progress",
                Value::Int(p.migration_progress.into()),
            ),
            ("has_swap", Value::Int(p.has_swap.into())),
            (
                "finish_curve_timestamp",
                Value::Int(p.finish_curve_timestamp.into()),
            ),
            (
                "total_trading_base_fee",
                Value::Int(p.metrics.total_trading_base_fee.into()),
            ),
            (
                "total_trading_quote_fee",
                Value::Int(p.metrics.total_trading_quote_fee.into()),
            ),
        ])
    })
    .map_err(raise)?;
    to_dict(py, fields)
}

/// A DBC pool config's fields, from its account bytes.
#[pyfunction]
fn dbc_config<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let fields = guard("meteora_dbc", "config", || {
        let c = dbc::state::config(data)?;
        Ok(vec![
            ("quote_mint", Value::Key(c.quote_mint)),
            ("fee_claimer", Value::Key(c.fee_claimer)),
            ("leftover_receiver", Value::Key(c.leftover_receiver)),
            (
                "quote_program",
                Value::Key(dbc::state::token_program(c.quote_token_flag)?),
            ),
            (
                "base_program",
                Value::Key(dbc::state::token_program(c.token_type)?),
            ),
            ("token_type", Value::Int(c.token_type.into())),
            ("token_decimal", Value::Int(c.token_decimal.into())),
            ("collect_fee_mode", Value::Int(c.collect_fee_mode.into())),
            ("migration_option", Value::Int(c.migration_option.into())),
            (
                "migration_fee_option",
                Value::Int(c.migration_fee_option.into()),
            ),
            ("activation_type", Value::Int(c.activation_type.into())),
            (
                "creator_trading_fee_percentage",
                Value::Int(c.creator_trading_fee_percentage.into()),
            ),
            (
                "partner_permanent_locked_liquidity_percentage",
                Value::Int(c.partner_permanent_locked_liquidity_percentage.into()),
            ),
            (
                "creator_permanent_locked_liquidity_percentage",
                Value::Int(c.creator_permanent_locked_liquidity_percentage.into()),
            ),
            (
                "migration_quote_threshold",
                Value::Int(c.migration_quote_threshold.into()),
            ),
            (
                "migration_base_threshold",
                Value::Int(c.migration_base_threshold.into()),
            ),
            ("swap_base_amount", Value::Int(c.swap_base_amount.into())),
            ("migration_sqrt_price", Value::Int(c.migration_sqrt_price)),
            ("sqrt_start_price", Value::Int(c.sqrt_start_price)),
            (
                "base_fee_mode",
                Value::Int(c.pool_fees.base_fee.base_fee_mode.into()),
            ),
            (
                "cliff_fee_numerator",
                Value::Int(c.pool_fees.base_fee.cliff_fee_numerator.into()),
            ),
            (
                "dynamic_fee_initialized",
                Value::Int(c.pool_fees.dynamic_fee.initialized.into()),
            ),
            (
                "enable_first_swap_with_min_fee",
                Value::Int(c.enable_first_swap_with_min_fee.into()),
            ),
            (
                "locked_vesting_amount_per_period",
                Value::Int(c.locked_vesting_config.amount_per_period.into()),
            ),
            (
                "locked_vesting_cliff_unlock_amount",
                Value::Int(c.locked_vesting_config.cliff_unlock_amount.into()),
            ),
            (
                "pre_migration_token_supply",
                Value::Int(c.pre_migration_token_supply.into()),
            ),
            (
                "post_migration_token_supply",
                Value::Int(c.post_migration_token_supply.into()),
            ),
        ])
    })
    .map_err(raise)?;
    to_dict(py, fields)
}

/// The virtual pool a launch of `base_mint` on `config` creates.
#[pyfunction]
fn dbc_pool_address(config: &str, base_mint: &str, quote_mint: &str) -> PyResult<String> {
    guard("meteora_dbc", "pool_address", || {
        Ok(dbc::state::pool_address(
            &key(config, "config")?,
            &key(base_mint, "base_mint")?,
            &key(quote_mint, "quote_mint")?,
        )
        .to_string())
    })
    .map_err(raise)
}

/// The DAMM v2 pool a curve migrates into.
#[pyfunction]
fn dbc_migrated_pool_address(
    migration_fee_option: u8,
    base_mint: &str,
    quote_mint: &str,
) -> PyResult<String> {
    guard("meteora_dbc", "migrated_pool_address", || {
        let config = dbc::state::damm_v2_migration_config(migration_fee_option)?;
        Ok(damm::state::pool_address(
            &config,
            &key(base_mint, "base_mint")?,
            &key(quote_mint, "quote_mint")?,
        )
        .to_string())
    })
    .map_err(raise)
}

// ── DBC instructions ─────────────────────────────────────────────────────────

fn curve(pool: &str, pool_data: &[u8], config_data: &[u8]) -> Result<dbc::ix::Curve> {
    dbc::ix::Curve::of(
        &key(pool, "pool")?,
        &dbc::state::pool(pool_data)?,
        &dbc::state::config(config_data)?,
    )
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn dbc_swap_ix(
    pool: &str,
    pool_data: &[u8],
    config_data: &[u8],
    owner: &str,
    base_for_quote: bool,
    mode: &str,
    amount_0: u64,
    amount_1: u64,
    create_input: bool,
    create_output: bool,
    sysvar_instructions: bool,
) -> PyResult<Vec<Ix>> {
    guard("meteora_dbc", "swap_ix", || {
        Ok(all_to_py(dbc::ix::swap(
            &curve(pool, pool_data, config_data)?,
            &key(owner, "owner")?,
            base_for_quote,
            swap_mode(mode)?,
            amount_0,
            amount_1,
            create_input,
            create_output,
            sysvar_instructions,
        )))
    })
    .map_err(raise)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn dbc_claim_trading_fee_ix(
    pool: &str,
    pool_data: &[u8],
    config_data: &[u8],
    side: &str,
    claimer: &str,
    payer: &str,
    max_base: u64,
    max_quote: u64,
    create_base: bool,
    create_quote: bool,
) -> PyResult<Vec<Ix>> {
    guard("meteora_dbc", "claim_trading_fee_ix", || {
        let side = match side {
            "partner" => dbc::ix::FeeSide::Partner,
            "creator" => dbc::ix::FeeSide::Creator,
            other => {
                return Err(Error::new(format!(
                    "a DBC fee side is partner or creator, not {other:?}"
                )))
            }
        };
        Ok(all_to_py(dbc::ix::claim_trading_fee(
            &curve(pool, pool_data, config_data)?,
            side,
            &key(claimer, "claimer")?,
            &key(payer, "payer")?,
            max_base,
            max_quote,
            create_base,
            create_quote,
        )))
    })
    .map_err(raise)
}

#[pyfunction]
fn dbc_create_locker_ix(
    pool: &str,
    pool_data: &[u8],
    config_data: &[u8],
    payer: &str,
) -> PyResult<Vec<Ix>> {
    guard("meteora_dbc", "create_locker_ix", || {
        dbc::ix::create_locker(
            &key(pool, "pool")?,
            &dbc::state::pool(pool_data)?,
            &dbc::state::config(config_data)?,
            &key(payer, "payer")?,
        )
        .map(all_to_py)
    })
    .map_err(raise)
}

#[pyfunction]
fn dbc_migrate_ix(
    pool: &str,
    pool_data: &[u8],
    config_data: &[u8],
    payer: &str,
    first_nft: &str,
    second_nft: &str,
) -> PyResult<Ix> {
    guard("meteora_dbc", "migrate_ix", || {
        dbc::ix::migrate_to_damm_v2(
            &key(pool, "pool")?,
            &dbc::state::pool(pool_data)?,
            &dbc::state::config(config_data)?,
            &key(payer, "payer")?,
            &key(first_nft, "first_nft")?,
            &key(second_nft, "second_nft")?,
        )
        .map(to_py)
    })
    .map_err(raise)
}

// ── DBC launches ─────────────────────────────────────────────────────────────

/// A launch's curve terms from Python: `quote_mint`, `initial_market_cap`
/// and `graduation_market_cap` (floats), `base_fee_bps`,
/// `pool_fee_bps`, `supply` (whole tokens or None) and, when a partner takes
/// the fees, `partner` with `partner_fee_pct` and `partner_locked_lp_pct`.
struct Terms {
    launch: dbc::build_curve::LaunchTerms,
    quote_mint: Pubkey,
    partner: Option<Pubkey>,
    /// An SPL Token base mint with a Metaplex metadata account, instead of the
    /// Token-2022 mint with its metadata extension Condor launches by default.
    spl_base_mint: bool,
}

impl Terms {
    /// The config the launch creates, for the base mint's token program.
    fn config(&self) -> Result<meteora_amm::dynamic_bonding_curve::types::ConfigParameters> {
        let mut params = dbc::build_curve::launch_config(&self.launch)?;
        if self.spl_base_mint {
            params.token_type = 0;
        }
        Ok(params)
    }
}

fn terms(dict: &Bound<'_, PyDict>) -> PyResult<Terms> {
    fn item<'py>(dict: &Bound<'py, PyDict>, name: &str) -> PyResult<Option<Bound<'py, PyAny>>> {
        Ok(dict.get_item(name)?.filter(|v| !v.is_none()))
    }
    macro_rules! get {
        ($name:expr, $t:ty) => {
            match item(dict, $name)? {
                None => None,
                Some(v) => Some(v.extract::<$t>()?),
            }
        };
    }
    macro_rules! need {
        ($name:expr, $t:ty) => {
            get!($name, $t).ok_or_else(|| {
                NativeError::new_err(format!("meteora_dbc.terms: {} is missing", $name))
            })?
        };
    }
    let quote_text: String = need!("quote_mint", String);
    let quote_mint =
        key(&quote_text, "quote_mint").map_err(|e| NativeError::new_err(e.to_string()))?;
    let quote = dbc::build_curve::QuoteAsset::from_mint(&quote_mint)
        .map_err(|e| NativeError::new_err(e.to_string()))?;
    let partner_text: Option<String> = get!("partner", String);
    let partner = partner_text
        .map(|p| key(&p, "partner"))
        .transpose()
        .map_err(|e| NativeError::new_err(e.to_string()))?;
    let partner_terms = match partner {
        Some(_) => Some(dbc::build_curve::PartnerTerms {
            fee_pct: need!("partner_fee_pct", u8),
            locked_lp_pct: need!("partner_locked_lp_pct", u8),
        }),
        None => None,
    };
    Ok(Terms {
        launch: dbc::build_curve::LaunchTerms {
            curve: dbc::build_curve::CurveTerms {
                quote,
                initial_market_cap: get!("initial_market_cap", f64),
                graduation_market_cap: get!("graduation_market_cap", f64),
                base_fee_bps: need!("base_fee_bps", u16),
                pool_fee_bps: need!("pool_fee_bps", u16),
                supply: get!("supply", u64),
            },
            partner: partner_terms,
        },
        quote_mint,
        partner,
        spl_base_mint: get!("spl_base_mint", bool).unwrap_or(false),
    })
}

/// A fresh curve's figures before a launch: `{virtual_base, virtual_quote,
/// sellable_base, graduation_quote, fee_bps}` in UI units.
#[pyfunction]
fn dbc_launch_curve<'py>(
    py: Python<'py>,
    terms_dict: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PyDict>> {
    let t = terms(terms_dict)?;
    let preview = guard("meteora_dbc", "launch_curve", || {
        dbc::build_curve::launch_curve_preview(&t.launch.curve)
    })
    .map_err(raise)?;
    let dict = PyDict::new(py);
    dict.set_item("virtual_base", preview.virtual_base)?;
    dict.set_item("virtual_quote", preview.virtual_quote)?;
    dict.set_item("sellable_base", preview.sellable_base)?;
    dict.set_item("graduation_quote", preview.graduation_quote)?;
    dict.set_item("fee_bps", preview.fee_bps)?;
    Ok(dict)
}

/// A launch's two transactions: `(prepare, launch)` (see `meteora_amm::dbc::ix::launch`).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(signature = (terms_dict, config, mint, wallet, name, symbol, uri, buy=None, minimum_out=None, held=0))]
fn dbc_launch_ix(
    terms_dict: &Bound<'_, PyDict>,
    config: &str,
    mint: &str,
    wallet: &str,
    name: String,
    symbol: String,
    uri: String,
    buy: Option<u64>,
    minimum_out: Option<u64>,
    held: u64,
) -> PyResult<(Vec<Ix>, Vec<Ix>)> {
    let t = terms(terms_dict)?;
    guard("meteora_dbc", "launch_ix", || {
        let wallet = key(wallet, "wallet")?;
        let first_buy = match (buy, minimum_out) {
            (Some(amount_in), Some(minimum_out)) => Some(dbc::ix::FirstBuy {
                amount_in,
                minimum_out,
                held,
            }),
            (None, None) => None,
            _ => return Err(Error::new("a first buy names both buy and minimum_out")),
        };
        let (prepare, launch) = dbc::ix::launch(
            t.config()?,
            &key(config, "config")?,
            &key(mint, "mint")?,
            &wallet,
            &t.partner.unwrap_or(wallet),
            &t.quote_mint,
            dbc::ix::TokenMetadata { name, symbol, uri },
            first_buy,
        )?;
        Ok((all_to_py(prepare), all_to_py(launch)))
    })
    .map_err(raise)
}

/// A launch resumed on `config`, a config of these terms that exists (its
/// config landed and its launch did not): one transaction, the first buy's
/// wrap, the pool and the buy (see `meteora_amm::dbc::ix::resume_launch`).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(signature = (terms_dict, config, mint, wallet, name, symbol, uri, buy=None, minimum_out=None, held=0))]
fn dbc_resume_launch_ix(
    terms_dict: &Bound<'_, PyDict>,
    config: &str,
    mint: &str,
    wallet: &str,
    name: String,
    symbol: String,
    uri: String,
    buy: Option<u64>,
    minimum_out: Option<u64>,
    held: u64,
) -> PyResult<Vec<Ix>> {
    let t = terms(terms_dict)?;
    guard("meteora_dbc", "resume_launch_ix", || {
        let first_buy = match (buy, minimum_out) {
            (Some(amount_in), Some(minimum_out)) => Some(dbc::ix::FirstBuy {
                amount_in,
                minimum_out,
                held,
            }),
            (None, None) => None,
            _ => return Err(Error::new("a first buy names both buy and minimum_out")),
        };
        let launch = dbc::ix::resume_launch(
            &t.config()?,
            &key(config, "config")?,
            &key(mint, "mint")?,
            &key(wallet, "wallet")?,
            &t.quote_mint,
            dbc::ix::TokenMetadata { name, symbol, uri },
            first_buy,
        )?;
        Ok(all_to_py(launch))
    })
    .map_err(raise)
}

/// Whether the DBC config account `config_data` is the one a launch of
/// `wallet` on these terms creates (see `meteora_amm::dbc::ix::config_matches`).
#[pyfunction]
fn dbc_config_matches(
    terms_dict: &Bound<'_, PyDict>,
    config_data: &[u8],
    wallet: &str,
) -> PyResult<bool> {
    let t = terms(terms_dict)?;
    guard("meteora_dbc", "config_matches", || {
        let wallet = key(wallet, "wallet")?;
        Ok(dbc::ix::config_matches(
            &dbc::state::config(config_data)?,
            &t.config()?,
            &wallet,
            &t.partner.unwrap_or(wallet),
            &t.quote_mint,
        ))
    })
    .map_err(raise)
}

// ── DAMM v2 math ─────────────────────────────────────────────────────────────

/// A mint's transfer fee in force as the SDK's math takes it: `(bps, maximum)`.
fn transfer_fee(fee: Option<(u16, u64)>) -> Option<damm::math::MintTransferFee> {
    fee.map(|(bps, maximum)| {
        let now = damm::math::TransferFee {
            epoch: 0,
            maximum_fee: maximum,
            transfer_fee_basis_points: bps,
        };
        damm::math::MintTransferFee {
            older: now,
            newer: now,
            current_epoch: 0,
        }
    })
}

/// A pool's fee rate at `current_point` (its activation clock: slot or unix
/// seconds): `(base, dynamic, total, base fee mode)`, numerators over 1e9.
/// The mode is `time_scheduler`, `market_cap_scheduler` or `rate_limiter`.
#[pyfunction]
fn damm_fee_rate(pool_data: &[u8], current_point: u64) -> PyResult<(u64, u64, u64, &'static str)> {
    let (rate, mode) = guard("meteora_damm", "fee_rate", || {
        let pool = damm::state::pool(pool_data)?;
        let mode = match damm::math::BaseFee::from_pod_aligned(
            &pool.pool_fees.base_fee.base_fee_info.data,
        )? {
            damm::math::BaseFee::TimeScheduler { .. } => "time_scheduler",
            damm::math::BaseFee::MarketCapScheduler { .. } => "market_cap_scheduler",
            damm::math::BaseFee::RateLimiter { .. } => "rate_limiter",
        };
        Ok((damm::math::fee_rate(&pool, current_point)?, mode))
    })
    .map_err(raise)?;
    Ok((rate.base, rate.dynamic, rate.total, mode))
}

/// A swap's quote (the SDK's `getQuote2`): `mode` exact_in, partial_fill or
/// exact_out of `amount`; `fee_a`/`fee_b` the mints' Token-2022 transfer fees
/// `(bps, maximum)` in force. Also whether the pool's rate limiter applies to
/// this trade (its swap then carries the instructions sysvar).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(signature = (pool_data, current_point, a_to_b, mode, amount, slippage_bps, decimals_a, decimals_b, fee_a=None, fee_b=None))]
fn damm_swap_quote<'py>(
    py: Python<'py>,
    pool_data: &[u8],
    current_point: u64,
    a_to_b: bool,
    mode: &str,
    amount: u64,
    slippage_bps: u32,
    decimals_a: u8,
    decimals_b: u8,
    fee_a: Option<(u16, u64)>,
    fee_b: Option<(u16, u64)>,
) -> PyResult<Bound<'py, PyDict>> {
    let (q, limited, exact_out) = guard("meteora_damm", "swap_quote", || {
        let pool = damm::state::pool(pool_data)?;
        let swap_mode = match swap_mode(mode)? {
            damm::ix::SwapMode::ExactIn => damm::math::SwapMode::ExactIn { amount_in: amount },
            damm::ix::SwapMode::PartialFill => {
                damm::math::SwapMode::PartialFill { amount_in: amount }
            }
            damm::ix::SwapMode::ExactOut => damm::math::SwapMode::ExactOut { amount_out: amount },
        };
        let (fa, fb) = (transfer_fee(fee_a), transfer_fee(fee_b));
        let (input_fee, output_fee) = if a_to_b {
            (fa.as_ref(), fb.as_ref())
        } else {
            (fb.as_ref(), fa.as_ref())
        };
        let q = damm::math::swap_quote(
            &pool,
            current_point,
            a_to_b,
            swap_mode,
            false,
            slippage_bps,
            damm::math::QuoteTokens {
                token_a_decimal: decimals_a,
                token_b_decimal: decimals_b,
                input_fee,
                output_fee,
            },
        )?;
        let limited = match damm::math::BaseFee::from_pod_aligned(
            &pool.pool_fees.base_fee.base_fee_info.data,
        )? {
            damm::math::BaseFee::RateLimiter {
                fee_increment_bps,
                max_limiter_duration,
                max_fee_bps,
                reference_amount,
                ..
            } => damm::math::is_rate_limiter_applied(
                reference_amount,
                max_limiter_duration,
                max_fee_bps,
                fee_increment_bps,
                current_point,
                pool.activation_point,
                if a_to_b {
                    damm::math::TradeDirection::AtoB
                } else {
                    damm::math::TradeDirection::BtoA
                },
            ),
            _ => false,
        };
        Ok((
            q,
            limited,
            matches!(swap_mode, damm::math::SwapMode::ExactOut { .. }),
        ))
    })
    .map_err(raise)?;
    let r = &q.result;
    let dict = PyDict::new(py);
    dict.set_item("amount_in", r.included_fee_input_amount)?;
    dict.set_item("amount_left", r.amount_left)?;
    dict.set_item("amount_out", r.output_amount)?;
    dict.set_item(
        "minimum_amount_out",
        if exact_out {
            r.output_amount
        } else {
            q.minimum_amount_out.unwrap_or(r.output_amount)
        },
    )?;
    dict.set_item(
        "maximum_amount_in",
        q.maximum_amount_in.unwrap_or(r.included_fee_input_amount),
    )?;
    dict.set_item("next_sqrt_price", r.next_sqrt_price)?;
    dict.set_item("trading_fee", r.fees.claiming_fee + r.fees.compounding_fee)?;
    dict.set_item("protocol_fee", r.fees.protocol_fee)?;
    dict.set_item("price_impact_pct", q.price_impact)?;
    dict.set_item("rate_limiter_applied", limited)?;
    Ok(dict)
}

/// A deposit of `amount` of one side (`is_token_a`), the SDK's
/// `getDepositQuote`: `(liquidity_delta, other side's amount)`.
#[pyfunction]
#[pyo3(signature = (pool_data, amount, is_token_a, fee_a=None, fee_b=None))]
fn damm_deposit_quote(
    pool_data: &[u8],
    amount: u64,
    is_token_a: bool,
    fee_a: Option<(u16, u64)>,
    fee_b: Option<(u16, u64)>,
) -> PyResult<(u128, u64)> {
    guard("meteora_damm", "deposit_quote", || {
        let pool = damm::math::PoolLiquidity::of(&damm::state::pool(pool_data)?)?;
        let (fa, fb) = (transfer_fee(fee_a), transfer_fee(fee_b));
        let (input, output) = if is_token_a {
            (fa.as_ref(), fb.as_ref())
        } else {
            (fb.as_ref(), fa.as_ref())
        };
        let q = damm::math::deposit_quote(&pool, amount, is_token_a, input, output)?;
        Ok((q.liquidity_delta, q.output_amount))
    })
    .map_err(raise)
}

/// What withdrawing `liquidity_delta` from the pool pays out: `(a, b)`
/// (the SDK's `getWithdrawQuote`).
#[pyfunction]
#[pyo3(signature = (pool_data, liquidity_delta, fee_a=None, fee_b=None))]
fn damm_withdraw_quote(
    pool_data: &[u8],
    liquidity_delta: u128,
    fee_a: Option<(u16, u64)>,
    fee_b: Option<(u16, u64)>,
) -> PyResult<(u64, u64)> {
    guard("meteora_damm", "withdraw_quote", || {
        let pool = damm::math::PoolLiquidity::of(&damm::state::pool(pool_data)?)?;
        let (fa, fb) = (transfer_fee(fee_a), transfer_fee(fee_b));
        let q = damm::math::withdraw_quote(&pool, liquidity_delta, fa.as_ref(), fb.as_ref())?;
        Ok((q.out_amount_a, q.out_amount_b))
    })
    .map_err(raise)
}

/// A position's unclaimed fees, `(a, b)` raw.
#[pyfunction]
fn damm_unclaimed_fees(pool_data: &[u8], position_data: &[u8]) -> PyResult<(u64, u64)> {
    guard("meteora_damm", "unclaimed_fees", || {
        damm::math::unclaimed_position_fee(
            &damm::state::pool(pool_data)?,
            &damm::state::position(position_data)?,
        )
    })
    .map_err(raise)
}

/// The pool's price, token B per token A in token units, as a decimal string
/// (the SDK's `getPriceFromSqrtPrice`).
#[pyfunction]
fn damm_price(pool_data: &[u8], decimals_a: u8, decimals_b: u8) -> PyResult<String> {
    guard("meteora_damm", "price", || {
        let pool = damm::state::pool(pool_data)?;
        Ok(damm::math::swap::price_from_sqrt_price_decimal(
            pool.sqrt_price,
            decimals_a,
            decimals_b,
        )?
        .to_string())
    })
    .map_err(raise)
}

// ── DBC math ─────────────────────────────────────────────────────────────────

/// A trade on a live curve (`dbc::trade::curve_trade`): `{mode, amount_in}`
/// (what it spends), `amount_out`, `minimum_amount_out`, `amount_left` and
/// whether `swap2` carries the instructions sysvar.
#[pyfunction]
fn dbc_swap_quote<'py>(
    py: Python<'py>,
    pool_data: &[u8],
    config_data: &[u8],
    base_for_quote: bool,
    amount: u64,
    slippage_bps: u32,
    current_point: u64,
) -> PyResult<Bound<'py, PyDict>> {
    let t = guard("meteora_dbc", "swap_quote", || {
        dbc::trade::curve_trade(
            &dbc::state::pool(pool_data)?,
            &dbc::state::config(config_data)?,
            base_for_quote,
            amount,
            slippage_bps,
            current_point,
        )
    })
    .map_err(raise)?;
    let dict = PyDict::new(py);
    dict.set_item(
        "mode",
        if t.partial_fill {
            "partial_fill"
        } else {
            "exact_in"
        },
    )?;
    dict.set_item("amount_in", t.spent)?;
    dict.set_item("amount_out", t.quote.output_amount)?;
    dict.set_item(
        "minimum_amount_out",
        t.quote.minimum_amount_out.unwrap_or(t.quote.output_amount),
    )?;
    dict.set_item("amount_left", t.quote.amount_left)?;
    dict.set_item("trading_fee", t.quote.trading_fee)?;
    dict.set_item("sysvar_instructions", t.sysvar_instructions)?;
    Ok(dict)
}

/// A launch's first buy of `amount_in` quote on the curve its terms build:
/// `{amount_out, minimum_amount_out}`.
#[pyfunction]
fn dbc_first_buy_quote<'py>(
    py: Python<'py>,
    terms_dict: &Bound<'py, PyDict>,
    amount_in: u64,
    slippage_bps: u32,
) -> PyResult<Bound<'py, PyDict>> {
    let t = terms(terms_dict)?;
    let q = guard("meteora_dbc", "first_buy_quote", || {
        dbc::trade::first_buy(&t.launch, amount_in, slippage_bps)
    })
    .map_err(raise)?;
    let dict = PyDict::new(py);
    dict.set_item("amount_out", q.output_amount)?;
    dict.set_item(
        "minimum_amount_out",
        q.minimum_amount_out.unwrap_or(q.output_amount),
    )?;
    Ok(dict)
}

/// A pretend curve (INV-1043) to and from Python: `(sqrt_price, base_reserve, quote_reserve)`.
type PretendCurve = (u128, u64, u64);

fn pretend_tuple(c: dbc::trade::PretendCurve) -> PretendCurve {
    (c.sqrt_price, c.base_reserve, c.quote_reserve)
}

/// A dry run's pretend launch on `terms_dict` (INV-1043) with a first buy of
/// `amount_in` raw quote: `(tokens bought, curve after it, supply,
/// decimals)`, raw.
#[pyfunction]
fn dbc_pretend_launch(
    terms_dict: &Bound<'_, PyDict>,
    amount_in: u64,
) -> PyResult<(u64, PretendCurve, u64, u8)> {
    let t = terms(terms_dict)?;
    guard("meteora_dbc", "pretend_launch", || {
        let l = dbc::trade::pretend_launch(&t.launch, amount_in)?;
        Ok((l.bought, pretend_tuple(l.curve), l.supply, l.decimals))
    })
    .map_err(raise)
}

/// One exact-in trade on a pretend curve of `terms_dict` (INV-1043): `side`
/// "buy" spends `amount` raw quote, "sell" sells `amount` raw tokens. What it
/// gives and the curve after it.
#[pyfunction]
fn dbc_pretend_trade(
    terms_dict: &Bound<'_, PyDict>,
    curve: PretendCurve,
    side: &str,
    amount: u64,
) -> PyResult<(u64, PretendCurve)> {
    let t = terms(terms_dict)?;
    guard("meteora_dbc", "pretend_trade", || {
        let base_for_quote = match side {
            "buy" => false,
            "sell" => true,
            other => return Err(Error::new(format!("a side is buy or sell, not {other:?}"))),
        };
        let (sqrt_price, base_reserve, quote_reserve) = curve;
        let (out, after) = dbc::trade::pretend_trade(
            &t.launch,
            dbc::trade::PretendCurve {
                sqrt_price,
                base_reserve,
                quote_reserve,
            },
            base_for_quote,
            amount,
        )?;
        Ok((out, pretend_tuple(after)))
    })
    .map_err(raise)
}

/// A curve's price, whole quote per whole base token.
#[pyfunction]
fn dbc_price(sqrt_price: u128, base_decimals: u8, quote_decimals: u8) -> PyResult<f64> {
    guard("meteora_dbc", "price", || {
        Ok(dbc::math::price_from_sqrt_price(
            sqrt_price,
            base_decimals,
            quote_decimals,
        ))
    })
    .map_err(raise)
}

/// `owner`'s accounts a trade on the curve spends from and pays into: `(input, output)`.
#[pyfunction]
fn dbc_trade_accounts(
    pool: &str,
    pool_data: &[u8],
    config_data: &[u8],
    owner: &str,
    base_for_quote: bool,
) -> PyResult<(String, String)> {
    guard("meteora_dbc", "trade_accounts", || {
        let c = curve(pool, pool_data, config_data)?;
        let owner = key(owner, "owner")?;
        let base =
            meteora_amm::spl::associated_token_address(&owner, &c.base_mint, &c.base_program);
        let quote =
            meteora_amm::spl::associated_token_address(&owner, &c.quote_mint, &c.quote_program);
        Ok(if base_for_quote {
            (base.to_string(), quote.to_string())
        } else {
            (quote.to_string(), base.to_string())
        })
    })
    .map_err(raise)
}

/// A launch on a config that exists, in one transaction: any SOL wrap the
/// first buy needs, the pool and `mint` (which signs), and the first buy of
/// `buy` for at least `minimum_out`.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(signature = (config, config_data, mint, wallet, name, symbol, uri, buy=None, minimum_out=None, held=0))]
fn dbc_launch_on_config_ix(
    config: &str,
    config_data: &[u8],
    mint: &str,
    wallet: &str,
    name: String,
    symbol: String,
    uri: String,
    buy: Option<u64>,
    minimum_out: Option<u64>,
    held: u64,
) -> PyResult<Vec<Ix>> {
    guard("meteora_dbc", "launch_on_config_ix", || {
        let c = dbc::state::config(config_data)?;
        let wallet = key(wallet, "wallet")?;
        let first_buy = match (buy, minimum_out) {
            (Some(amount_in), Some(minimum_out)) => Some(dbc::ix::FirstBuy {
                amount_in,
                minimum_out,
                held,
            }),
            (None, None) => None,
            _ => return Err(Error::new("a first buy names both buy and minimum_out")),
        };
        let mut out = dbc::ix::first_buy_wrap(&wallet, &c.quote_mint, first_buy);
        out.extend(dbc::ix::launch_on_config(
            &key(config, "config")?,
            c.token_type,
            c.pool_fees.base_fee.base_fee_mode == 2 || c.enable_first_swap_with_min_fee != 0,
            &c.quote_mint,
            &key(mint, "mint")?,
            &wallet,
            dbc::ix::TokenMetadata { name, symbol, uri },
            first_buy,
        )?);
        Ok(all_to_py(out))
    })
    .map_err(raise)
}

/// A first buy of `amount_in` on a new pool of the existing config:
/// `{amount_out, minimum_amount_out}`.
#[pyfunction]
fn dbc_first_buy_quote_on_config<'py>(
    py: Python<'py>,
    config_data: &[u8],
    amount_in: u64,
    slippage_bps: u32,
) -> PyResult<Bound<'py, PyDict>> {
    let q = guard("meteora_dbc", "first_buy_quote_on_config", || {
        dbc::trade::first_buy_on_config(&dbc::state::config(config_data)?, amount_in, slippage_bps)
    })
    .map_err(raise)?;
    let dict = PyDict::new(py);
    dict.set_item("amount_out", q.output_amount)?;
    dict.set_item(
        "minimum_amount_out",
        q.minimum_amount_out.unwrap_or(q.output_amount),
    )?;
    Ok(dict)
}

/// Register every function above on the module.
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(damm_pool, m)?)?;
    m.add_function(wrap_pyfunction!(damm_fee_rate, m)?)?;
    m.add_function(wrap_pyfunction!(damm_position, m)?)?;
    m.add_function(wrap_pyfunction!(damm_config, m)?)?;
    m.add_function(wrap_pyfunction!(damm_position_addresses, m)?)?;
    m.add_function(wrap_pyfunction!(damm_pool_address, m)?)?;
    m.add_function(wrap_pyfunction!(damm_discriminators, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_discriminators, m)?)?;
    m.add_function(wrap_pyfunction!(damm_swap_ix, m)?)?;
    m.add_function(wrap_pyfunction!(damm_create_position_ix, m)?)?;
    m.add_function(wrap_pyfunction!(damm_add_liquidity_ix, m)?)?;
    m.add_function(wrap_pyfunction!(damm_remove_liquidity_ix, m)?)?;
    m.add_function(wrap_pyfunction!(damm_close_position_ix, m)?)?;
    m.add_function(wrap_pyfunction!(damm_claim_position_fee_ix, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_pool, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_config, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_pool_address, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_migrated_pool_address, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_swap_ix, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_claim_trading_fee_ix, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_create_locker_ix, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_migrate_ix, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_launch_curve, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_launch_ix, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_resume_launch_ix, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_config_matches, m)?)?;
    m.add_function(wrap_pyfunction!(damm_swap_quote, m)?)?;
    m.add_function(wrap_pyfunction!(damm_deposit_quote, m)?)?;
    m.add_function(wrap_pyfunction!(damm_withdraw_quote, m)?)?;
    m.add_function(wrap_pyfunction!(damm_unclaimed_fees, m)?)?;
    m.add_function(wrap_pyfunction!(damm_price, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_swap_quote, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_first_buy_quote, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_pretend_launch, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_pretend_trade, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_price, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_trade_accounts, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_launch_on_config_ix, m)?)?;
    m.add_function(wrap_pyfunction!(dbc_first_buy_quote_on_config, m)?)?;
    Ok(())
}
