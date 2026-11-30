//! Streamflow's stake pool program for Python: `condor_tx_core::stake_pool`
//! behind `guard`, account bytes in, instructions (as [`Ix`]) and fields out.

use condor_tx_core::stake_pool::{self as sp, Pool, PoolSettings};
use condor_tx_core::{guard, Result};
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::{key, raise, to_py, Ix};

/// The program as it crosses: `(id, [(discriminator, name)], entry pool
/// offset, entry authority offset)`.
type Program = (String, Vec<(Vec<u8>, String)>, usize, usize);

fn run<T>(function: &'static str, f: impl FnOnce() -> Result<T>) -> PyResult<T> {
    guard("stake_pool", function, f).map_err(raise)
}

/// `(program id, [(discriminator, instruction name)], entry pool offset,
/// entry authority offset)`.
#[pyfunction]
fn stake_pool_program() -> PyResult<Program> {
    run("program", || {
        Ok((
            sp::PROGRAM_ID.to_string(),
            sp::instructions()
                .into_iter()
                .map(|(d, n)| (d.to_vec(), n.to_string()))
                .collect(),
            sp::ENTRY_POOL_OFFSET,
            sp::ENTRY_AUTHORITY_OFFSET,
        ))
    })
}

/// The pool `creator` makes for `mint` with `nonce`: `(pool, vault, stake_mint)`.
#[pyfunction]
fn stake_pool_addresses(
    mint: &str,
    creator: &str,
    nonce: u8,
) -> PyResult<(String, String, String)> {
    run("addresses", || {
        let pool = sp::pool_address(&key(mint, "mint")?, &key(creator, "creator")?, nonce);
        Ok((
            pool.to_string(),
            sp::vault_address(&pool).to_string(),
            sp::stake_mint_address(&pool).to_string(),
        ))
    })
}

/// The entry `authority` holds in `pool` with `nonce`.
#[pyfunction]
fn stake_pool_entry_address(pool: &str, authority: &str, nonce: u32) -> PyResult<String> {
    run("entry_address", || {
        Ok(
            sp::entry_address(&key(pool, "pool")?, &key(authority, "authority")?, nonce)
                .to_string(),
        )
    })
}

/// A `StakePool` account's fields, by name.
#[pyfunction]
fn stake_pool_read<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let p = run("read_pool", || sp::read_pool(data))?;
    let d = PyDict::new(py);
    d.set_item("nonce", p.nonce)?;
    d.set_item("mint", p.mint.to_string())?;
    d.set_item("creator", p.creator.to_string())?;
    d.set_item("authority", p.authority.to_string())?;
    d.set_item("min_weight", p.min_weight)?;
    d.set_item("max_weight", p.max_weight)?;
    d.set_item("min_duration", p.min_duration)?;
    d.set_item("max_duration", p.max_duration)?;
    d.set_item("permissionless", p.permissionless)?;
    d.set_item("vault", p.vault.to_string())?;
    d.set_item("stake_mint", p.stake_mint.to_string())?;
    d.set_item("total_stake", p.total_stake)?;
    d.set_item("freeze_stake_mint", p.freeze_stake_mint)?;
    d.set_item("unstake_period", p.unstake_period)?;
    d.set_item("is_total_stake_capped", p.is_total_stake_capped)?;
    d.set_item("expiry_ts", p.expiry_ts)?;
    d.set_item("auto_unstake", p.auto_unstake)?;
    Ok(d)
}

/// A `StakeEntry` account's fields, by name.
#[pyfunction]
fn stake_pool_read_entry<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let e = run("read_entry", || sp::read_entry(data))?;
    let d = PyDict::new(py);
    d.set_item("nonce", e.nonce)?;
    d.set_item("stake_pool", e.stake_pool.to_string())?;
    d.set_item("payer", e.payer.to_string())?;
    d.set_item("authority", e.authority.to_string())?;
    d.set_item("amount", e.amount)?;
    d.set_item("duration", e.duration)?;
    d.set_item("created_ts", e.created_ts)?;
    d.set_item("closed_ts", e.closed_ts)?;
    d.set_item("unstake_ts", e.unstake_ts)?;
    Ok(d)
}

/// A new pool: `(instruction, pool)`.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn stake_pool_create(
    mint: &str,
    creator: &str,
    token_program: &str,
    nonce: u8,
    max_weight: u64,
    min_duration: u64,
    max_duration: u64,
    freeze_stake_mint: bool,
    unstake_period: u64,
) -> PyResult<(Ix, String)> {
    run("create_pool_v2", || {
        let settings = PoolSettings {
            nonce,
            max_weight,
            min_duration,
            max_duration,
            permissionless: false,
            freeze_stake_mint,
            unstake_period,
            max_total_stake_cumulative: 0,
            expiry_ts: 0,
            auto_unstake: false,
        };
        let (ix, pool) = sp::create_pool_v2(
            &key(mint, "mint")?,
            &key(creator, "creator")?,
            &key(token_program, "token program")?,
            &settings,
        )?;
        Ok((to_py(ix), pool.to_string()))
    })
}

fn pool_of(data: &[u8]) -> Result<Pool> {
    sp::read_pool(data)
}

/// Stake `amount` raw units from `payer`'s account into a new entry `nonce`
/// of `authority`'s in the pool at `pool` (its account bytes `pool_data`):
/// the receipt account's idempotent create, then the stake. `payer` and
/// `authority` are one wallet for its own stake.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn stake_pool_stake(
    pool: &str,
    pool_data: &[u8],
    payer: &str,
    authority: &str,
    nonce: u32,
    amount: u64,
    duration: u64,
    token_program: &str,
) -> PyResult<Vec<Ix>> {
    run("stake", || {
        Ok(sp::stake(
            &key(pool, "pool")?,
            &pool_of(pool_data)?,
            &key(payer, "payer")?,
            &key(authority, "authority")?,
            nonce,
            amount,
            duration,
            &key(token_program, "token program")?,
        )?
        .into_iter()
        .map(to_py)
        .collect())
    })
}

/// Ask to unstake `entry`.
#[pyfunction]
fn stake_pool_request_unstake(pool: &str, entry: &str, authority: &str) -> PyResult<Ix> {
    run("request_unstake", || {
        Ok(to_py(sp::request_unstake(
            &key(pool, "pool")?,
            &key(entry, "entry")?,
            &key(authority, "authority")?,
        )))
    })
}

/// Unstake the whole of `entry`, closing it.
#[pyfunction]
fn stake_pool_unstake(
    pool: &str,
    pool_data: &[u8],
    entry: &str,
    authority: &str,
    token_program: &str,
) -> PyResult<Ix> {
    run("unstake", || {
        Ok(to_py(sp::unstake(
            &key(pool, "pool")?,
            &pool_of(pool_data)?,
            &key(entry, "entry")?,
            &key(authority, "authority")?,
            &key(token_program, "token program")?,
            true,
        )?))
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(stake_pool_program, m)?)?;
    m.add_function(wrap_pyfunction!(stake_pool_addresses, m)?)?;
    m.add_function(wrap_pyfunction!(stake_pool_entry_address, m)?)?;
    m.add_function(wrap_pyfunction!(stake_pool_read, m)?)?;
    m.add_function(wrap_pyfunction!(stake_pool_read_entry, m)?)?;
    m.add_function(wrap_pyfunction!(stake_pool_create, m)?)?;
    m.add_function(wrap_pyfunction!(stake_pool_stake, m)?)?;
    m.add_function(wrap_pyfunction!(stake_pool_request_unstake, m)?)?;
    m.add_function(wrap_pyfunction!(stake_pool_unstake, m)?)?;
    Ok(())
}
