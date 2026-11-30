//! Raydium CPMM, CLMM and LaunchLab for Python (`condor_venue_raydium`).
//!
//! Accounts cross as `(owner, data)`, addresses as base58 text, amounts as
//! ints; reads and quotes come back as dicts, builds as a list of
//! instructions. Every function is named `raydium_<program>_<what>`.

use condor_tx_core::{guard, Error, Result};
use condor_venue_raydium::{amm_v4, clmm, cpmm, launchlab, token};
use pyo3::prelude::*;
use pyo3::IntoPyObject;

use super::{key as pubkey, raise, to_py, Ix};

/// An account as it crosses: `(owner program, data)`.
type Acc = (String, Vec<u8>);

/// A program as it is declared: `(id, name, [(instruction, discriminator)])`.
type Program = (String, String, Vec<(String, Vec<u8>)>);

fn mint(acc: &Acc, epoch: u64, what: &str) -> Result<token::MintInfo> {
    let owner = pubkey(&acc.0, what)?;
    token::read_mint(&owner, &acc.1, epoch).map_err(|e| Error::new(format!("{what}: {e}")))
}

fn token_amount(acc: &Acc, what: &str) -> Result<u64> {
    let owner = pubkey(&acc.0, what)?;
    token::read_amount(&owner, &acc.1).map_err(|e| Error::new(format!("{what}: {e}")))
}

fn ixs(v: Vec<condor_tx_core::Instruction>) -> Vec<Ix> {
    v.into_iter().map(to_py).collect()
}

// ── CPMM ────────────────────────────────────────────────────────────────

#[derive(IntoPyObject)]
struct CpmmPool {
    amm_config: String,
    pool_creator: String,
    token_0_vault: String,
    token_1_vault: String,
    lp_mint: String,
    token_0_mint: String,
    token_1_mint: String,
    token_0_program: String,
    token_1_program: String,
    observation_key: String,
    status: u8,
    lp_mint_decimals: u8,
    mint_0_decimals: u8,
    mint_1_decimals: u8,
    lp_supply: u64,
    protocol_fees_token_0: u64,
    protocol_fees_token_1: u64,
    fund_fees_token_0: u64,
    fund_fees_token_1: u64,
    open_time: u64,
    creator_fee_on: u8,
    enable_creator_fee: bool,
    creator_fees_token_0: u64,
    creator_fees_token_1: u64,
}

/// A CPMM pool account, decoded.
#[pyfunction]
fn raydium_cpmm_pool(data: Vec<u8>) -> PyResult<CpmmPool> {
    guard("raydium_cpmm", "pool", || {
        let s = cpmm::read_pool(&data)?;
        Ok(CpmmPool {
            amm_config: s.amm_config.to_string(),
            pool_creator: s.pool_creator.to_string(),
            token_0_vault: s.token_0_vault.to_string(),
            token_1_vault: s.token_1_vault.to_string(),
            lp_mint: s.lp_mint.to_string(),
            token_0_mint: s.token_0_mint.to_string(),
            token_1_mint: s.token_1_mint.to_string(),
            token_0_program: s.token_0_program.to_string(),
            token_1_program: s.token_1_program.to_string(),
            observation_key: s.observation_key.to_string(),
            status: s.status,
            lp_mint_decimals: s.lp_mint_decimals,
            mint_0_decimals: s.mint_0_decimals,
            mint_1_decimals: s.mint_1_decimals,
            lp_supply: s.lp_supply,
            protocol_fees_token_0: s.protocol_fees_token_0,
            protocol_fees_token_1: s.protocol_fees_token_1,
            fund_fees_token_0: s.fund_fees_token_0,
            fund_fees_token_1: s.fund_fees_token_1,
            open_time: s.open_time,
            creator_fee_on: s.creator_fee_on,
            enable_creator_fee: s.enable_creator_fee,
            creator_fees_token_0: s.creator_fees_token_0,
            creator_fees_token_1: s.creator_fees_token_1,
        })
    })
    .map_err(raise)
}

#[derive(IntoPyObject)]
struct CpmmConfig {
    index: u16,
    disable_create_pool: bool,
    trade_fee_rate: u64,
    protocol_fee_rate: u64,
    fund_fee_rate: u64,
    creator_fee_rate: u64,
    create_pool_fee: u64,
}

/// A CPMM amm-config account, decoded. Rates are in millionths.
#[pyfunction]
fn raydium_cpmm_config(data: Vec<u8>) -> PyResult<CpmmConfig> {
    guard("raydium_cpmm", "config", || {
        let c = cpmm::read_config(&data)?;
        Ok(CpmmConfig {
            index: c.index,
            disable_create_pool: c.disable_create_pool,
            trade_fee_rate: c.trade_fee_rate,
            protocol_fee_rate: c.protocol_fee_rate,
            fund_fee_rate: c.fund_fee_rate,
            creator_fee_rate: c.creator_fee_rate,
            create_pool_fee: c.create_pool_fee,
        })
    })
    .map_err(raise)
}

/// The pool accounts a CPMM quote reads: `(pool address, pool, config,
/// vault 0, vault 1, mint 0, mint 1)`, each account as `(owner, data)`.
type CpmmAccounts = (String, Acc, Acc, Acc, Acc, Acc, Acc);

fn cpmm_pool(accounts: &CpmmAccounts, epoch: u64) -> Result<cpmm::Pool> {
    let (address, pool, config, vault_0, vault_1, mint_0, mint_1) = accounts;
    let state = cpmm::read_pool(&pool.1)?;
    let pool = cpmm::Pool {
        address: pubkey(address, "pool")?,
        config: cpmm::read_config(&config.1)?,
        vault_0_amount: token_amount(vault_0, "vault 0")?,
        vault_1_amount: token_amount(vault_1, "vault 1")?,
        mint_0: mint(mint_0, epoch, "mint 0")?,
        mint_1: mint(mint_1, epoch, "mint 1")?,
        state,
    };
    Ok(pool)
}

/// A CPMM pool's reserves: its vaults less the fees they hold.
#[pyfunction]
fn raydium_cpmm_reserves(accounts: CpmmAccounts, epoch: u64) -> PyResult<(u64, u64)> {
    guard("raydium_cpmm", "reserves", || {
        cpmm_pool(&accounts, epoch)?.reserves()
    })
    .map_err(raise)
}

#[derive(IntoPyObject)]
struct CpmmSwapQuote {
    base_input: bool,
    amount_in: u64,
    amount_out: u64,
    limit: u64,
    trade_fee: u64,
    creator_fee: u64,
    protocol_fee: u64,
    fund_fee: u64,
    input_transfer_fee: u64,
    output_transfer_fee: u64,
}

/// A CPMM swap of `amount` of `input_mint` (`base_input`) or for `amount` of
/// the other mint, at `epoch` and unix time `now`.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn raydium_cpmm_quote_swap(
    accounts: CpmmAccounts,
    epoch: u64,
    now: u64,
    input_mint: &str,
    base_input: bool,
    amount: u64,
    slippage_bps: u16,
) -> PyResult<CpmmSwapQuote> {
    guard("raydium_cpmm", "quote_swap", || {
        let pool = cpmm_pool(&accounts, epoch)?;
        let input_mint = pubkey(input_mint, "input mint")?;
        let q = if base_input {
            pool.quote_base_input(&input_mint, amount, slippage_bps, now)?
        } else {
            pool.quote_base_output(&input_mint, amount, slippage_bps, now)?
        };
        Ok(CpmmSwapQuote {
            base_input: q.base_input,
            amount_in: q.amount_in,
            amount_out: q.amount_out,
            limit: q.limit,
            trade_fee: q.trade_fee,
            creator_fee: q.creator_fee,
            protocol_fee: q.protocol_fee,
            fund_fee: q.fund_fee,
            input_transfer_fee: q.input_transfer_fee,
            output_transfer_fee: q.output_transfer_fee,
        })
    })
    .map_err(raise)
}

#[derive(IntoPyObject)]
struct CpmmDepositQuote {
    lp_amount: u64,
    amount_0: u64,
    amount_1: u64,
    max_0: u64,
    max_1: u64,
}

/// A CPMM deposit of at most `amount_0` and/or `amount_1`.
#[pyfunction]
fn raydium_cpmm_quote_deposit(
    accounts: CpmmAccounts,
    epoch: u64,
    amount_0: Option<u64>,
    amount_1: Option<u64>,
    slippage_bps: u16,
) -> PyResult<CpmmDepositQuote> {
    guard("raydium_cpmm", "quote_deposit", || {
        let q = cpmm_pool(&accounts, epoch)?.quote_deposit(amount_0, amount_1, slippage_bps)?;
        Ok(CpmmDepositQuote {
            lp_amount: q.lp_amount,
            amount_0: q.amount_0,
            amount_1: q.amount_1,
            max_0: q.max_0,
            max_1: q.max_1,
        })
    })
    .map_err(raise)
}

#[derive(IntoPyObject)]
struct CpmmWithdrawQuote {
    lp_amount: u64,
    amount_0: u64,
    amount_1: u64,
    min_0: u64,
    min_1: u64,
}

/// A CPMM withdrawal of `lp_amount` LP tokens.
#[pyfunction]
fn raydium_cpmm_quote_withdraw(
    accounts: CpmmAccounts,
    epoch: u64,
    lp_amount: u64,
    slippage_bps: u16,
) -> PyResult<CpmmWithdrawQuote> {
    guard("raydium_cpmm", "quote_withdraw", || {
        let q = cpmm_pool(&accounts, epoch)?.quote_withdraw(lp_amount, slippage_bps)?;
        Ok(CpmmWithdrawQuote {
            lp_amount: q.lp_amount,
            amount_0: q.amount_0,
            amount_1: q.amount_1,
            min_0: q.min_0,
            min_1: q.min_1,
        })
    })
    .map_err(raise)
}

/// A CPMM swap's instructions for `owner` (see `cpmm::build_swap`).
#[pyfunction]
fn raydium_cpmm_build_swap(
    pool: &str,
    pool_data: Vec<u8>,
    owner: &str,
    input_mint: &str,
    base_input: bool,
    amount: u64,
    limit: u64,
) -> PyResult<Vec<Ix>> {
    guard("raydium_cpmm", "build_swap", || {
        cpmm::build_swap(
            &pubkey(pool, "pool")?,
            &cpmm::read_pool(&pool_data)?,
            &pubkey(owner, "owner")?,
            &pubkey(input_mint, "input mint")?,
            base_input,
            amount,
            limit,
        )
        .map(ixs)
    })
    .map_err(raise)
}

/// A CPMM deposit's instructions for `owner`.
#[pyfunction]
fn raydium_cpmm_build_deposit(
    pool: &str,
    pool_data: Vec<u8>,
    owner: &str,
    lp_amount: u64,
    max_0: u64,
    max_1: u64,
) -> PyResult<Vec<Ix>> {
    guard("raydium_cpmm", "build_deposit", || {
        cpmm::build_deposit(
            &pubkey(pool, "pool")?,
            &cpmm::read_pool(&pool_data)?,
            &pubkey(owner, "owner")?,
            lp_amount,
            max_0,
            max_1,
        )
        .map(ixs)
    })
    .map_err(raise)
}

/// A CPMM withdrawal's instructions for `owner`.
#[pyfunction]
fn raydium_cpmm_build_withdraw(
    pool: &str,
    pool_data: Vec<u8>,
    owner: &str,
    lp_amount: u64,
    min_0: u64,
    min_1: u64,
) -> PyResult<Vec<Ix>> {
    guard("raydium_cpmm", "build_withdraw", || {
        cpmm::build_withdraw(
            &pubkey(pool, "pool")?,
            &cpmm::read_pool(&pool_data)?,
            &pubkey(owner, "owner")?,
            lp_amount,
            min_0,
            min_1,
        )
        .map(ixs)
    })
    .map_err(raise)
}

/// The pool creator's claim of its creator fees.
#[pyfunction]
fn raydium_cpmm_build_collect_creator_fee(
    pool: &str,
    pool_data: Vec<u8>,
    creator: &str,
) -> PyResult<Vec<Ix>> {
    guard("raydium_cpmm", "build_collect_creator_fee", || {
        cpmm::build_collect_creator_fee(
            &pubkey(pool, "pool")?,
            &cpmm::read_pool(&pool_data)?,
            &pubkey(creator, "creator")?,
        )
        .map(ixs)
    })
    .map_err(raise)
}

// ── CLMM ────────────────────────────────────────────────────────────────

#[derive(IntoPyObject)]
struct ClmmPool {
    amm_config: String,
    owner: String,
    token_mint_0: String,
    token_mint_1: String,
    token_vault_0: String,
    token_vault_1: String,
    observation_key: String,
    mint_decimals_0: u8,
    mint_decimals_1: u8,
    tick_spacing: u16,
    liquidity: u128,
    sqrt_price_x64: u128,
    tick_current: i32,
    status: u8,
    fee_on: u8,
    fee_growth_global_0_x64: u128,
    fee_growth_global_1_x64: u128,
    open_time: u64,
    /// `[(vault, mint)]` of each initialized reward.
    rewards: Vec<(String, String)>,
    dynamic_fee: bool,
}

/// A CLMM pool account, decoded.
#[pyfunction]
fn raydium_clmm_pool(data: Vec<u8>) -> PyResult<ClmmPool> {
    guard("raydium_clmm", "pool", || {
        let s = clmm::read_pool(&data)?;
        let d = s.dynamic_fee_info;
        let dynamic_fee = { d.filter_period } != 0 || { d.max_volatility_accumulator } != 0;
        Ok(ClmmPool {
            amm_config: s.amm_config.to_string(),
            owner: s.owner.to_string(),
            token_mint_0: s.token_mint_0.to_string(),
            token_mint_1: s.token_mint_1.to_string(),
            token_vault_0: s.token_vault_0.to_string(),
            token_vault_1: s.token_vault_1.to_string(),
            observation_key: s.observation_key.to_string(),
            mint_decimals_0: s.mint_decimals_0,
            mint_decimals_1: s.mint_decimals_1,
            tick_spacing: s.tick_spacing,
            liquidity: s.liquidity,
            sqrt_price_x64: s.sqrt_price_x64,
            tick_current: s.tick_current,
            status: s.status,
            fee_on: s.fee_on,
            fee_growth_global_0_x64: s.fee_growth_global_0_x64,
            fee_growth_global_1_x64: s.fee_growth_global_1_x64,
            open_time: s.open_time,
            rewards: clmm::rewards(&s)
                .into_iter()
                .map(|(v, m)| (v.to_string(), m.to_string()))
                .collect(),
            dynamic_fee,
        })
    })
    .map_err(raise)
}

#[derive(IntoPyObject)]
struct ClmmConfig {
    index: u16,
    trade_fee_rate: u32,
    protocol_fee_rate: u32,
    fund_fee_rate: u32,
    tick_spacing: u16,
}

/// A CLMM amm-config account, decoded. Rates are in millionths.
#[pyfunction]
fn raydium_clmm_config(data: Vec<u8>) -> PyResult<ClmmConfig> {
    guard("raydium_clmm", "config", || {
        let c = clmm::read_config(&data)?;
        Ok(ClmmConfig {
            index: c.index,
            trade_fee_rate: c.trade_fee_rate,
            protocol_fee_rate: c.protocol_fee_rate,
            fund_fee_rate: c.fund_fee_rate,
            tick_spacing: c.tick_spacing,
        })
    })
    .map_err(raise)
}

#[derive(IntoPyObject)]
struct ClmmPosition {
    nft_mint: String,
    pool_id: String,
    tick_lower_index: i32,
    tick_upper_index: i32,
    liquidity: u128,
    token_fees_owed_0: u64,
    token_fees_owed_1: u64,
}

/// A CLMM personal-position account, decoded.
#[pyfunction]
fn raydium_clmm_position(data: Vec<u8>) -> PyResult<ClmmPosition> {
    guard("raydium_clmm", "position", || {
        let p = clmm::read_position(&data)?;
        Ok(ClmmPosition {
            nft_mint: p.nft_mint.to_string(),
            pool_id: p.pool_id.to_string(),
            tick_lower_index: p.tick_lower_index,
            tick_upper_index: p.tick_upper_index,
            liquidity: p.liquidity,
            token_fees_owed_0: p.token_fees_owed_0,
            token_fees_owed_1: p.token_fees_owed_1,
        })
    })
    .map_err(raise)
}

/// The CLMM addresses a read derives: `what` is `tick_array` (`pool`,
/// `index` = start index), `position` (`pool` = the NFT mint) or
/// `bitmap_extension` (`pool`).
#[pyfunction]
fn raydium_clmm_address(what: &str, pool: &str, index: i32) -> PyResult<String> {
    guard("raydium_clmm", "address", || {
        let key = pubkey(pool, "address")?;
        Ok(match what {
            "tick_array" => clmm::tick_array_address(&key, index),
            "position" => clmm::personal_position_address(&key),
            "bitmap_extension" => clmm::bitmap_extension_address(&key),
            other => return Err(Error::new(format!("no CLMM address {other:?}"))),
        }
        .to_string())
    })
    .map_err(raise)
}

/// A pool's liquidity range by range around its price, lowest first:
/// `[(tick_lower, tick_upper, amount_0, amount_1)]`, raw, from the tick arrays
/// read (`[data]`, any order).
#[pyfunction]
fn raydium_clmm_liquidity(
    pool: &str,
    pool_data: Vec<u8>,
    arrays: Vec<Vec<u8>>,
) -> PyResult<Vec<(i32, i32, u64, u64)>> {
    guard("raydium_clmm", "liquidity", || {
        let address = pubkey(pool, "pool")?;
        let state = clmm::read_pool(&pool_data)?;
        let arrays = arrays
            .iter()
            .map(|data| clmm::read_tick_array(&address, data))
            .collect::<Result<Vec<_>>>()?;
        Ok(clmm::pool_liquidity_ranges(&state, &arrays)?
            .into_iter()
            .map(|r| (r.tick_lower, r.tick_upper, r.amount_0, r.amount_1))
            .collect())
    })
    .map_err(raise)
}

/// The start index of the tick array holding `tick`.
#[pyfunction]
fn raydium_clmm_tick_array_start(tick: i32, tick_spacing: u16) -> PyResult<i32> {
    guard("raydium_clmm", "tick_array_start", || {
        clmm::tick_array_start(tick, tick_spacing)
    })
    .map_err(raise)
}

/// The tick at `sqrt_price_x64`, rounded onto `tick_spacing` away from zero.
#[pyfunction]
fn raydium_clmm_tick_for_sqrt_price(sqrt_price_x64: u128, tick_spacing: u16) -> PyResult<i32> {
    guard("raydium_clmm", "tick_for_sqrt_price", || {
        clmm::tick_for_sqrt_price(sqrt_price_x64, tick_spacing)
    })
    .map_err(raise)
}

/// The sqrt price (Q64.64) at `tick`.
#[pyfunction]
fn raydium_clmm_sqrt_price_at_tick(tick: i32) -> PyResult<u128> {
    guard("raydium_clmm", "sqrt_price_at_tick", || {
        clmm::sqrt_price_at_tick(tick)
    })
    .map_err(raise)
}

/// The accounts a CLMM quote reads: `(pool address, pool, config, mint 0,
/// mint 1, bitmap extension or None, [tick arrays])`.
type ClmmAccounts = (String, Acc, Acc, Acc, Acc, Option<Acc>, Vec<Acc>);

fn clmm_pool(accounts: &ClmmAccounts, epoch: u64) -> Result<clmm::Pool> {
    let (address, pool, config, mint_0, mint_1, extension, arrays) = accounts;
    let address = pubkey(address, "pool")?;
    let state = clmm::read_pool(&pool.1)?;
    let extension = extension
        .as_ref()
        .map(|e| clmm::read_bitmap_extension(&address, &e.1))
        .transpose()?;
    let tick_arrays = arrays
        .iter()
        .map(|a| clmm::read_tick_array(&address, &a.1).map(|t| (t.start_tick_index, t)))
        .collect::<Result<_>>()?;
    Ok(clmm::Pool {
        address,
        config: clmm::read_config(&config.1)?,
        mint_0: mint(mint_0, epoch, "mint 0")?,
        mint_1: mint(mint_1, epoch, "mint 1")?,
        extension,
        tick_arrays,
        state,
    })
}

/// Up to `count` initialized tick arrays a swap `zero_for_one` walks.
#[pyfunction]
fn raydium_clmm_swap_tick_arrays(
    accounts: ClmmAccounts,
    epoch: u64,
    zero_for_one: bool,
    count: usize,
) -> PyResult<Vec<i32>> {
    guard("raydium_clmm", "swap_tick_arrays", || {
        clmm_pool(&accounts, epoch)?.swap_tick_arrays(zero_for_one, count)
    })
    .map_err(raise)
}

#[derive(IntoPyObject)]
struct ClmmSwapQuote {
    base_input: bool,
    amount_in: u64,
    amount_out: u64,
    limit: u64,
    trade_fee: u64,
    input_transfer_fee: u64,
    output_transfer_fee: u64,
    sqrt_price_after_x64: u128,
    tick_after: i32,
    tick_arrays: Vec<i32>,
}

/// A CLMM swap (see `clmm::Pool::quote_swap`). A walk past the tick arrays
/// given raises an error naming `needs tick array <start>`.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn raydium_clmm_quote_swap(
    accounts: ClmmAccounts,
    epoch: u64,
    now: u64,
    input_mint: &str,
    base_input: bool,
    amount: u64,
    slippage_bps: u16,
) -> PyResult<ClmmSwapQuote> {
    guard("raydium_clmm", "quote_swap", || {
        let q = clmm_pool(&accounts, epoch)?.quote_swap(
            &pubkey(input_mint, "input mint")?,
            base_input,
            amount,
            slippage_bps,
            now,
        )?;
        Ok(ClmmSwapQuote {
            base_input: q.base_input,
            amount_in: q.amount_in,
            amount_out: q.amount_out,
            limit: q.limit,
            trade_fee: q.trade_fee,
            input_transfer_fee: q.input_transfer_fee,
            output_transfer_fee: q.output_transfer_fee,
            sqrt_price_after_x64: q.sqrt_price_after_x64,
            tick_after: q.tick_after,
            tick_arrays: q.tick_arrays,
        })
    })
    .map_err(raise)
}

#[derive(IntoPyObject)]
struct ClmmDepositQuote {
    base_is_0: bool,
    liquidity: u128,
    amount_0: u64,
    amount_1: u64,
    max_0: u64,
    max_1: u64,
    needs_extension: bool,
}

/// A CLMM deposit into `[tick_lower, tick_upper]`.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn raydium_clmm_quote_deposit(
    accounts: ClmmAccounts,
    epoch: u64,
    tick_lower: i32,
    tick_upper: i32,
    amount_0: Option<u64>,
    amount_1: Option<u64>,
    slippage_bps: u16,
) -> PyResult<ClmmDepositQuote> {
    guard("raydium_clmm", "quote_deposit", || {
        let pool = clmm_pool(&accounts, epoch)?;
        let q = pool.quote_deposit(tick_lower, tick_upper, amount_0, amount_1, slippage_bps)?;
        Ok(ClmmDepositQuote {
            base_is_0: q.base_is_0,
            liquidity: q.liquidity,
            amount_0: q.amount_0,
            amount_1: q.amount_1,
            max_0: q.max_0,
            max_1: q.max_1,
            needs_extension: pool.needs_extension(tick_lower, tick_upper)?,
        })
    })
    .map_err(raise)
}

#[derive(IntoPyObject)]
struct ClmmWithdrawQuote {
    liquidity: u128,
    amount_0: u64,
    amount_1: u64,
    min_0: u64,
    min_1: u64,
    fees_0: u64,
    fees_1: u64,
    needs_extension: bool,
}

/// Withdrawing `liquidity` (0: collect only) from the position in
/// `position_data`; `accounts` must hold its range's tick arrays.
#[pyfunction]
fn raydium_clmm_quote_withdraw(
    accounts: ClmmAccounts,
    epoch: u64,
    position_data: Vec<u8>,
    liquidity: u128,
    slippage_bps: u16,
) -> PyResult<ClmmWithdrawQuote> {
    guard("raydium_clmm", "quote_withdraw", || {
        let pool = clmm_pool(&accounts, epoch)?;
        let position = clmm::read_position(&position_data)?;
        let (lower, upper) = (position.tick_lower_index, position.tick_upper_index);
        let q = pool.quote_withdraw(
            &position,
            &pool.tick(lower)?,
            &pool.tick(upper)?,
            liquidity,
            slippage_bps,
        )?;
        Ok(ClmmWithdrawQuote {
            liquidity: q.liquidity,
            amount_0: q.amount_0,
            amount_1: q.amount_1,
            min_0: q.min_0,
            min_1: q.min_1,
            fees_0: q.fees_0,
            fees_1: q.fees_1,
            needs_extension: pool.needs_extension(lower, upper)?,
        })
    })
    .map_err(raise)
}

fn mints_of((program_0, program_1): &(String, String)) -> Result<clmm::Mints> {
    Ok(clmm::Mints {
        program_0: pubkey(program_0, "mint 0 program")?,
        program_1: pubkey(program_1, "mint 1 program")?,
    })
}

/// A CLMM swap's instructions. `programs`: the token programs of mint 0 and 1.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn raydium_clmm_build_swap(
    pool: &str,
    pool_data: Vec<u8>,
    programs: (String, String),
    owner: &str,
    input_mint: &str,
    base_input: bool,
    amount: u64,
    limit: u64,
    tick_arrays: Vec<i32>,
    extension: bool,
) -> PyResult<Vec<Ix>> {
    guard("raydium_clmm", "build_swap", || {
        clmm::build_swap(
            &pubkey(pool, "pool")?,
            &clmm::read_pool(&pool_data)?,
            &mints_of(&programs)?,
            &pubkey(owner, "owner")?,
            &pubkey(input_mint, "input mint")?,
            base_input,
            amount,
            limit,
            &tick_arrays,
            extension,
        )
        .map(ixs)
    })
    .map_err(raise)
}

/// `(base_is_0, liquidity, max_0, max_1)` as a quote gave them.
type Deposit = (bool, u128, u64, u64);

fn deposit((base_is_0, liquidity, max_0, max_1): Deposit) -> clmm::DepositQuote {
    clmm::DepositQuote {
        base_is_0,
        liquidity,
        amount_0: 0,
        amount_1: 0,
        max_0,
        max_1,
    }
}

/// A new CLMM position's instructions; `nft_mint` is the new keypair's address.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn raydium_clmm_build_open(
    pool: &str,
    pool_data: Vec<u8>,
    programs: (String, String),
    owner: &str,
    nft_mint: &str,
    nft_2022: bool,
    tick_lower: i32,
    tick_upper: i32,
    amounts: Deposit,
    extension: bool,
) -> PyResult<Vec<Ix>> {
    guard("raydium_clmm", "build_open", || {
        clmm::build_open_position(
            &pubkey(pool, "pool")?,
            &clmm::read_pool(&pool_data)?,
            &mints_of(&programs)?,
            &pubkey(owner, "owner")?,
            &pubkey(nft_mint, "position NFT mint")?,
            nft_2022,
            tick_lower,
            tick_upper,
            &deposit(amounts),
            extension,
        )
        .map(ixs)
    })
    .map_err(raise)
}

/// A position as it crosses: `(NFT mint, NFT token program, position data)`.
type PositionArg = (String, String, Vec<u8>);

fn position((nft_mint, nft_program, data): &PositionArg) -> Result<clmm::Position> {
    Ok(clmm::Position {
        nft_mint: pubkey(nft_mint, "position NFT mint")?,
        nft_program: pubkey(nft_program, "position NFT program")?,
        state: clmm::read_position(data)?,
    })
}

/// More liquidity in a CLMM position.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn raydium_clmm_build_increase(
    pool: &str,
    pool_data: Vec<u8>,
    programs: (String, String),
    owner: &str,
    position_arg: PositionArg,
    amounts: Deposit,
    extension: bool,
) -> PyResult<Vec<Ix>> {
    guard("raydium_clmm", "build_increase", || {
        clmm::build_increase(
            &pubkey(pool, "pool")?,
            &clmm::read_pool(&pool_data)?,
            &mints_of(&programs)?,
            &pubkey(owner, "owner")?,
            &position(&position_arg)?,
            &deposit(amounts),
            extension,
        )
        .map(ixs)
    })
    .map_err(raise)
}

/// A CLMM withdrawal (`liquidity` 0: collect fees and rewards), closing the
/// position when `close`. `reward_programs`: the token programs of the pool's
/// initialized rewards' mints, in order.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn raydium_clmm_build_decrease(
    pool: &str,
    pool_data: Vec<u8>,
    programs: (String, String),
    owner: &str,
    position_arg: PositionArg,
    liquidity: u128,
    min_0: u64,
    min_1: u64,
    reward_programs: Vec<String>,
    extension: bool,
    close: bool,
) -> PyResult<Vec<Ix>> {
    guard("raydium_clmm", "build_decrease", || {
        let reward_programs = reward_programs
            .iter()
            .map(|p| pubkey(p, "reward program"))
            .collect::<Result<Vec<_>>>()?;
        clmm::build_decrease(
            &pubkey(pool, "pool")?,
            &clmm::read_pool(&pool_data)?,
            &mints_of(&programs)?,
            &pubkey(owner, "owner")?,
            &position(&position_arg)?,
            liquidity,
            min_0,
            min_1,
            &reward_programs,
            extension,
            close,
        )
        .map(ixs)
    })
    .map_err(raise)
}

// ── LaunchLab ───────────────────────────────────────────────────────────

#[derive(IntoPyObject)]
struct LaunchPool {
    status: u8,
    migrate_type: u8,
    base_decimals: u8,
    quote_decimals: u8,
    supply: u64,
    total_base_sell: u64,
    virtual_base: u64,
    virtual_quote: u64,
    real_base: u64,
    real_quote: u64,
    total_quote_fund_raising: u64,
    global_config: String,
    platform_config: String,
    base_mint: String,
    quote_mint: String,
    base_vault: String,
    quote_vault: String,
    creator: String,
    base_program: String,
    quote_program: String,
}

/// A LaunchLab pool account, decoded.
#[pyfunction]
fn raydium_launchlab_pool(data: Vec<u8>) -> PyResult<LaunchPool> {
    guard("raydium_launchlab", "pool", || {
        let p = launchlab::read_pool(&data)?;
        let (base_program, quote_program) = launchlab::programs(&p);
        Ok(LaunchPool {
            status: p.status,
            migrate_type: p.migrate_type,
            base_decimals: p.base_decimals,
            quote_decimals: p.quote_decimals,
            supply: p.supply,
            total_base_sell: p.total_base_sell,
            virtual_base: p.virtual_base,
            virtual_quote: p.virtual_quote,
            real_base: p.real_base,
            real_quote: p.real_quote,
            total_quote_fund_raising: p.total_quote_fund_raising,
            global_config: p.global_config.to_string(),
            platform_config: p.platform_config.to_string(),
            base_mint: p.base_mint.to_string(),
            quote_mint: p.quote_mint.to_string(),
            base_vault: p.base_vault.to_string(),
            quote_vault: p.quote_vault.to_string(),
            creator: p.creator.to_string(),
            base_program: base_program.to_string(),
            quote_program: quote_program.to_string(),
        })
    })
    .map_err(raise)
}

#[derive(IntoPyObject)]
struct LaunchGlobal {
    curve_type: u8,
    index: u16,
    migrate_fee: u64,
    trade_fee_rate: u64,
    max_share_fee_rate: u64,
    min_base_supply: u64,
    max_lock_rate: u64,
    min_base_sell_rate: u64,
    min_base_migrate_rate: u64,
    min_quote_fund_raising: u64,
    quote_mint: String,
}

/// A LaunchLab global-config account, decoded. Rates are millionths.
#[pyfunction]
fn raydium_launchlab_global(data: Vec<u8>) -> PyResult<LaunchGlobal> {
    guard("raydium_launchlab", "global", || {
        let g = launchlab::read_global(&data)?;
        Ok(LaunchGlobal {
            curve_type: g.curve_type,
            index: g.index,
            migrate_fee: g.migrate_fee,
            trade_fee_rate: g.trade_fee_rate,
            max_share_fee_rate: g.max_share_fee_rate,
            min_base_supply: g.min_base_supply,
            max_lock_rate: g.max_lock_rate,
            min_base_sell_rate: g.min_base_sell_rate,
            min_base_migrate_rate: g.min_base_migrate_rate,
            min_quote_fund_raising: g.min_quote_fund_raising,
            quote_mint: g.quote_mint.to_string(),
        })
    })
    .map_err(raise)
}

#[derive(IntoPyObject)]
struct LaunchPlatform {
    fee_rate: u64,
    creator_fee_rate: u64,
    cpswap_config: String,
    platform_fee_wallet: String,
    platform_cp_creator: String,
}

/// A LaunchLab platform-config account, decoded.
#[pyfunction]
fn raydium_launchlab_platform(data: Vec<u8>) -> PyResult<LaunchPlatform> {
    guard("raydium_launchlab", "platform", || {
        let p = launchlab::read_platform(&data)?;
        Ok(LaunchPlatform {
            fee_rate: p.fee_rate,
            creator_fee_rate: p.creator_fee_rate,
            cpswap_config: p.cpswap_config.to_string(),
            platform_fee_wallet: p.platform_fee_wallet.to_string(),
            platform_cp_creator: p.platform_cp_creator.to_string(),
        })
    })
    .map_err(raise)
}

/// LaunchLab addresses: `pool` (base, quote), `global` (quote),
/// `creator_fee_vault` (creator, quote), `graduated_pool` (base, quote, and
/// the platform's cpswap config as `c`), `platform` for Raydium's platform.
#[pyfunction]
#[pyo3(signature = (what, a = None, b = None, c = None))]
fn raydium_launchlab_address(
    what: &str,
    a: Option<&str>,
    b: Option<&str>,
    c: Option<&str>,
) -> PyResult<String> {
    guard("raydium_launchlab", "address", || {
        let key = |v: Option<&str>, name: &str| -> Result<condor_tx_core::Pubkey> {
            pubkey(
                v.ok_or_else(|| Error::new(format!("{what} needs {name}")))?,
                name,
            )
        };
        Ok(match what {
            "pool" => launchlab::pool_address(&key(a, "base")?, &key(b, "quote")?),
            "global" => launchlab::global_config_address(&key(a, "quote")?, 0, 0),
            "creator_fee_vault" => {
                launchlab::creator_fee_vault(&key(a, "creator")?, &key(b, "quote")?)
            }
            "graduated_pool" => launchlab::graduated_pool(
                &key(c, "cpswap config")?,
                &key(a, "base")?,
                &key(b, "quote")?,
            ),
            "platform" => launchlab::RAYDIUM_PLATFORM,
            other => return Err(Error::new(format!("no LaunchLab address {other:?}"))),
        }
        .to_string())
    })
    .map_err(raise)
}

#[derive(IntoPyObject)]
struct LaunchTrade {
    amount_in: u64,
    amount_out: u64,
    min_out: u64,
    protocol_fee: u64,
    platform_fee: u64,
    creator_fee: u64,
}

/// A trade on a LaunchLab pool: `(pool address, pool, global, platform)`
/// data; `buy` spends `amount` of the quote, else sells `amount` base.
#[pyfunction]
fn raydium_launchlab_quote(
    accounts: (String, Vec<u8>, Vec<u8>, Vec<u8>),
    buy: bool,
    amount: u64,
    slippage_bps: u16,
) -> PyResult<LaunchTrade> {
    guard("raydium_launchlab", "quote", || {
        let (address, pool, global, platform) = &accounts;
        let p = launchlab::Pool::new(
            pubkey(address, "pool")?,
            launchlab::read_pool(pool)?,
            &launchlab::read_global(global)?,
            &launchlab::read_platform(platform)?,
        )?;
        let (t, min_out) = if buy {
            p.quote_buy(amount, slippage_bps)?
        } else {
            p.quote_sell(amount, slippage_bps)?
        };
        Ok(LaunchTrade {
            amount_in: t.amount_in,
            amount_out: t.amount_out,
            min_out,
            protocol_fee: t.fees.protocol,
            platform_fee: t.fees.platform,
            creator_fee: t.fees.creator,
        })
    })
    .map_err(raise)
}

/// A pool's price, quote per base in raw units, as `(numerator, denominator)`.
#[pyfunction]
fn raydium_launchlab_price(pool: Vec<u8>, global: Vec<u8>) -> PyResult<(u128, u128)> {
    guard("raydium_launchlab", "price", || {
        let state = launchlab::read_pool(&pool)?;
        let g = launchlab::read_global(&global)?;
        launchlab::curve::Curve {
            kind: launchlab::curve::CurveKind::from_u8(g.curve_type)?,
            virtual_a: state.virtual_base,
            virtual_b: state.virtual_quote,
            real_a: state.real_base,
            real_b: state.real_quote,
            total_sell: state.total_base_sell,
            total_fund_raising: state.total_quote_fund_raising,
        }
        .price()
    })
    .map_err(raise)
}

/// A new constant-product curve's `(virtual base, virtual quote, total
/// sell)` for a preview (a launch's first buy is priced off the program's
/// own terms, from a simulation).
#[pyfunction]
fn raydium_launchlab_init_terms(
    supply: u64,
    total_sell: u64,
    total_fund_raising: u64,
    migrate_fee: u64,
) -> PyResult<(u64, u64, u64)> {
    guard("raydium_launchlab", "init_terms", || {
        launchlab::curve::init(
            launchlab::curve::CurveKind::ConstantProduct,
            supply,
            total_sell,
            total_fund_raising,
            migrate_fee,
        )
    })
    .map_err(raise)
}

/// A LaunchLab buy (`buy`) or sell's instructions for `owner`.
#[pyfunction]
fn raydium_launchlab_build_trade(
    pool: &str,
    pool_data: Vec<u8>,
    owner: &str,
    buy: bool,
    amount_in: u64,
    min_out: u64,
) -> PyResult<Vec<Ix>> {
    guard("raydium_launchlab", "build_trade", || {
        let (pool, state, owner) = (
            pubkey(pool, "pool")?,
            launchlab::read_pool(&pool_data)?,
            pubkey(owner, "owner")?,
        );
        if buy {
            launchlab::build_buy(&pool, &state, &owner, amount_in, min_out)
        } else {
            launchlab::build_sell(&pool, &state, &owner, amount_in, min_out)
        }
        .map(ixs)
    })
    .map_err(raise)
}

/// `initialize_v2` for a new token: `(instruction, pool address)`.
/// `accounts`: `(payer, creator, global, platform, mint, quote mint, quote
/// program)`; `info`: `(name, symbol, uri)`; `terms`: `(supply, total sell,
/// total fund raising)` raw.
#[pyfunction]
fn raydium_launchlab_build_initialize(
    accounts: (String, String, String, String, String, String, String),
    info: (String, String, String),
    terms: (u64, u64, u64),
) -> PyResult<(Ix, String)> {
    guard("raydium_launchlab", "build_initialize", || {
        let (payer, creator, global, platform, mint, quote_mint, quote_program) = &accounts;
        let (ix, pool) = launchlab::build_initialize(
            &pubkey(payer, "payer")?,
            &pubkey(creator, "creator")?,
            &pubkey(global, "global config")?,
            &pubkey(platform, "platform config")?,
            &pubkey(mint, "mint")?,
            &pubkey(quote_mint, "quote mint")?,
            &pubkey(quote_program, "quote program")?,
            &launchlab::TokenInfo {
                name: &info.0,
                symbol: &info.1,
                uri: &info.2,
            },
            &launchlab::LaunchTerms {
                supply: terms.0,
                total_sell: terms.1,
                total_fund_raising: terms.2,
            },
        )?;
        Ok((to_py(ix), pool.to_string()))
    })
    .map_err(raise)
}

/// `claim_creator_fee` for `creator` in `quote_mint`.
#[pyfunction]
fn raydium_launchlab_build_claim(
    creator: &str,
    quote_mint: &str,
    quote_program: &str,
) -> PyResult<Vec<Ix>> {
    guard("raydium_launchlab", "build_claim", || {
        launchlab::build_claim_creator_fee(
            &pubkey(creator, "creator")?,
            &pubkey(quote_mint, "quote mint")?,
            &pubkey(quote_program, "quote program")?,
        )
        .map(ixs)
    })
    .map_err(raise)
}

/// A Raydium AMM v4 pool's swap fee: `(numerator, denominator)`.
#[pyfunction]
fn raydium_amm_v4_swap_fee(data: Vec<u8>) -> PyResult<(u64, u64)> {
    guard("raydium_amm_v4", "swap_fee", || amm_v4::swap_fee(&data)).map_err(raise)
}

/// `[(program id, program name, [(instruction name, discriminator)])]` for
/// every Raydium program and instruction the venue crate builds.
#[pyfunction]
fn raydium_programs() -> PyResult<Vec<Program>> {
    guard("raydium", "programs", || Ok(programs())).map_err(raise)
}

fn programs() -> Vec<Program> {
    let declare = |id: condor_tx_core::Pubkey, name: &str, d: Vec<(&str, &[u8])>| {
        (
            id.to_string(),
            name.to_string(),
            d.into_iter()
                .map(|(n, b)| (n.to_string(), b.to_vec()))
                .collect(),
        )
    };
    vec![
        declare(cpmm::PROGRAM_ID, cpmm::PROGRAM_NAME, cpmm::discriminators()),
        declare(clmm::PROGRAM_ID, clmm::PROGRAM_NAME, clmm::discriminators()),
        declare(
            launchlab::PROGRAM_ID,
            launchlab::PROGRAM_NAME,
            launchlab::discriminators(),
        ),
    ]
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(raydium_programs, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_cpmm_pool, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_amm_v4_swap_fee, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_cpmm_config, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_cpmm_reserves, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_cpmm_quote_swap, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_cpmm_quote_deposit, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_cpmm_quote_withdraw, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_cpmm_build_swap, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_cpmm_build_deposit, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_cpmm_build_withdraw, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_cpmm_build_collect_creator_fee, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_clmm_pool, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_clmm_config, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_clmm_position, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_clmm_address, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_clmm_tick_array_start, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_clmm_liquidity, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_clmm_tick_for_sqrt_price, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_clmm_sqrt_price_at_tick, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_clmm_swap_tick_arrays, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_clmm_quote_swap, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_clmm_quote_deposit, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_clmm_quote_withdraw, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_clmm_build_swap, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_clmm_build_open, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_clmm_build_increase, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_clmm_build_decrease, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_launchlab_pool, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_launchlab_global, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_launchlab_platform, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_launchlab_address, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_launchlab_quote, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_launchlab_init_terms, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_launchlab_price, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_launchlab_build_trade, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_launchlab_build_initialize, m)?)?;
    m.add_function(wrap_pyfunction!(raydium_launchlab_build_claim, m)?)?;
    Ok(())
}
