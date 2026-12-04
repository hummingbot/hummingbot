//! `condor_tx_py`: condor_tx_core for Python.
//!
//! An instruction crosses as `(program_id, [(pubkey, is_signer, is_writable)],
//! data)`, addresses in base58 and data as bytes; `condor.tx.ix` turns it into
//! a `solders` Instruction. Every function runs through `condor_tx_core::guard`,
//! so any error or panic raises `NativeError` naming the adapter and function.

use std::collections::HashMap;
use std::str::FromStr;

mod raydium;

use condor_tx_core::{
    compute_budget, decode, fee, guard, lookup_table, memo, system, token, AccountMeta, Error,
    Failure, Instruction, Pubkey, Result,
};
use pyo3::create_exception;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;

mod launchpad;
mod meteora_amm;
mod orca;
mod ore;
mod pump;
mod stake_pool;
mod venue_meteora_dlmm;
mod venue_meteora_dlmm_pro;

create_exception!(
    condor_tx_py,
    NativeError,
    PyException,
    "An error or panic in condor_tx_core, naming the adapter and function."
);

/// An instruction as it crosses to and from Python.
type Ix = (String, Vec<(String, bool, bool)>, Vec<u8>);

/// A decoded instruction as it crosses to Python: `(program, name, [(field, value)])`.
type DecodedIx = (String, String, Vec<(String, String)>);

/// A mint as it crosses to Python:
/// `(program, decimals, supply, fee bps, fee maximum, transfer-hook program,
/// paused, non-transferable, default state frozen, permanent delegate,
/// freeze authority)`.
type MintTuple = (
    String,
    u8,
    u64,
    Option<u16>,
    Option<u64>,
    Option<String>,
    bool,
    bool,
    bool,
    Option<String>,
    Option<String>,
);

/// A token account as it crosses to Python:
/// `(mint, owner, amount, delegate, close_authority, frozen, withheld)`.
type TokenAccountTuple = (
    String,
    String,
    u64,
    Option<String>,
    Option<String>,
    bool,
    u64,
);

fn raise(failure: Failure) -> PyErr {
    NativeError::new_err(failure.to_string())
}

/// Run `f` for `adapter.function`, raising `NativeError` on any error or panic.
fn run<T>(
    adapter: &'static str,
    function: &'static str,
    f: impl FnOnce() -> Result<T>,
) -> PyResult<T> {
    guard(adapter, function, f).map_err(raise)
}

fn key(text: &str, what: &str) -> Result<Pubkey> {
    Pubkey::from_str(text)
        .map_err(|e| Error::new(format!("{what} {text:?} is not an address: {e}")))
}

fn keys(texts: &[String], what: &str) -> Result<Vec<Pubkey>> {
    texts.iter().map(|t| key(t, what)).collect()
}

fn from_py((program_id, accounts, data): Ix) -> Result<Instruction> {
    let accounts = accounts
        .iter()
        .enumerate()
        .map(|(i, (pubkey, is_signer, is_writable))| {
            Ok(AccountMeta {
                pubkey: key(pubkey, &format!("account {i}"))?,
                is_signer: *is_signer,
                is_writable: *is_writable,
            })
        })
        .collect::<Result<Vec<_>>>()?;
    Ok(Instruction {
        program_id: key(&program_id, "program id")?,
        accounts,
        data,
    })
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

/// A signer-less SPL Memo instruction carrying `text`.
#[pyfunction]
fn memo_instruction(text: &str) -> PyResult<Ix> {
    run("memo", "instruction", || memo::instruction(text).map(to_py))
}

/// `(program, name, [(field, value)])` for an instruction the core decodes,
/// or `None`.
#[pyfunction]
fn decode_instruction(ix: Ix) -> PyResult<Option<DecodedIx>> {
    run("decode", "instruction", || {
        let ix = from_py(ix)?;
        Ok(decode::instruction(&ix).map(|d| {
            (
                d.program.to_string(),
                d.name,
                d.fields
                    .into_iter()
                    .map(|(k, v)| (k.to_string(), v))
                    .collect(),
            )
        }))
    })
}

#[pyfunction]
fn compute_unit_limit(units: u32) -> PyResult<Ix> {
    run("compute_budget", "limit", || {
        Ok(to_py(compute_budget::limit(units)))
    })
}

#[pyfunction]
fn compute_unit_price(micro_lamports: u64) -> PyResult<Ix> {
    run("compute_budget", "price", || {
        Ok(to_py(compute_budget::price(micro_lamports)))
    })
}

#[pyfunction]
fn system_transfer(source: &str, destination: &str, lamports: u64) -> PyResult<Ix> {
    run("system", "transfer", || {
        Ok(to_py(system::transfer(
            &key(source, "source")?,
            &key(destination, "destination")?,
            lamports,
        )))
    })
}

/// A 0-lamport transfer from `payer` to itself carrying `references`.
#[pyfunction]
fn tag_transfer(payer: &str, references: Vec<String>) -> PyResult<Ix> {
    run("system", "tag_transfer", || {
        Ok(to_py(system::tag_transfer(
            &key(payer, "payer")?,
            &keys(&references, "reference")?,
        )))
    })
}

#[pyfunction]
fn ata_address(owner: &str, mint: &str, program: &str) -> PyResult<String> {
    run("token", "ata", || {
        token::ata(
            &key(owner, "owner")?,
            &key(mint, "mint")?,
            &key(program, "token program")?,
        )
        .map(|k| k.to_string())
    })
}

#[pyfunction]
fn create_ata_idempotent(payer: &str, owner: &str, mint: &str, program: &str) -> PyResult<Ix> {
    run("token", "create_ata_idempotent", || {
        token::create_ata_idempotent(
            &key(payer, "payer")?,
            &key(owner, "owner")?,
            &key(mint, "mint")?,
            &key(program, "token program")?,
        )
        .map(to_py)
    })
}

#[pyfunction]
fn transfer_checked(
    program: &str,
    source: &str,
    mint: &str,
    destination: &str,
    authority: &str,
    amount: u64,
    decimals: u8,
) -> PyResult<Ix> {
    run("token", "transfer_checked", || {
        token::transfer_checked(
            &key(program, "token program")?,
            &key(source, "source")?,
            &key(mint, "mint")?,
            &key(destination, "destination")?,
            &key(authority, "authority")?,
            amount,
            decimals,
        )
        .map(to_py)
    })
}

/// A `transfer_checked` of a mint with the transfer-hook program `hook`,
/// carrying the accounts that hook needs, resolved from `read` (`(address,
/// data)`: its extra-account-metas account, and any its seeds read). No hook:
/// the plain transfer.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn transfer_checked_hooked(
    program: &str,
    source: &str,
    mint: &str,
    destination: &str,
    authority: &str,
    amount: u64,
    decimals: u8,
    hook: Option<&str>,
    read: Vec<(String, Vec<u8>)>,
) -> PyResult<Ix> {
    run("token", "transfer_checked_hooked", || {
        let hook = hook.map(|h| key(h, "transfer-hook program")).transpose()?;
        let read = read
            .into_iter()
            .map(|(address, data)| Ok((key(&address, "an account")?, data)))
            .collect::<Result<HashMap<_, _>>>()?;
        token::transfer_checked_hooked(
            &key(program, "token program")?,
            &key(source, "source")?,
            &key(mint, "mint")?,
            &key(destination, "destination")?,
            &key(authority, "authority")?,
            amount,
            decimals,
            hook.as_ref(),
            &read,
        )
        .map(to_py)
    })
}

/// The account a transfer hook `hook` keeps `mint`'s extra account metas in.
#[pyfunction]
fn transfer_hook_list_address(mint: &str, hook: &str) -> PyResult<String> {
    run("token", "transfer_hook_list_address", || {
        Ok(token::extra_account_metas_address(
            &key(mint, "mint")?,
            &key(hook, "transfer-hook program")?,
        )
        .to_string())
    })
}

#[pyfunction]
fn burn_checked(
    program: &str,
    account: &str,
    mint: &str,
    authority: &str,
    amount: u64,
    decimals: u8,
) -> PyResult<Ix> {
    run("token", "burn_checked", || {
        token::burn_checked(
            &key(program, "token program")?,
            &key(account, "account")?,
            &key(mint, "mint")?,
            &key(authority, "authority")?,
            amount,
            decimals,
        )
        .map(to_py)
    })
}

#[pyfunction]
fn close_account(program: &str, account: &str, destination: &str, owner: &str) -> PyResult<Ix> {
    run("token", "close_account", || {
        token::close_account(
            &key(program, "token program")?,
            &key(account, "account")?,
            &key(destination, "destination")?,
            &key(owner, "owner")?,
        )
        .map(to_py)
    })
}

/// A mint account's data, owned by `program`, read at `epoch`.
#[pyfunction]
fn read_mint(program: &str, data: &[u8], epoch: u64) -> PyResult<MintTuple> {
    run("token", "mint", || {
        let info = token::mint(&key(program, "token program")?, data, epoch)?;
        Ok((
            info.program.to_string(),
            info.decimals,
            info.supply,
            info.transfer_fee.map(|f| f.bps),
            info.transfer_fee.map(|f| f.maximum),
            info.transfer_hook.map(|k| k.to_string()),
            info.paused,
            info.non_transferable,
            info.default_frozen,
            info.permanent_delegate.map(|k| k.to_string()),
            info.freeze_authority.map(|k| k.to_string()),
        ))
    })
}

/// What a transfer of `amount` withholds under a transfer fee of `bps`
/// capped at `maximum`.
#[pyfunction]
fn transfer_fee_on(bps: u16, maximum: u64, amount: u64) -> PyResult<u64> {
    run("token", "fee_on", || token::fee_on(bps, maximum, amount))
}

/// What Token-2022 withholds from a transfer of `amount` of the mint in `data`.
#[pyfunction]
fn token_transfer_fee(program: &str, data: &[u8], epoch: u64, amount: u64) -> PyResult<u64> {
    run("token", "transfer_fee", || {
        token::transfer_fee(&key(program, "token program")?, data, epoch, amount)
    })
}

/// A token account's data, owned by `program`.
#[pyfunction]
fn read_token_account(program: &str, data: &[u8]) -> PyResult<TokenAccountTuple> {
    run("token", "account", || {
        let info = token::token_account(&key(program, "token program")?, data)?;
        Ok((
            info.mint.to_string(),
            info.owner.to_string(),
            info.amount,
            info.delegate.map(|k| k.to_string()),
            info.close_authority.map(|k| k.to_string()),
            info.frozen,
            info.withheld,
        ))
    })
}

/// `(instruction, table address)` for a new lookup table.
#[pyfunction]
fn lookup_table_create(authority: &str, payer: &str, recent_slot: u64) -> PyResult<(Ix, String)> {
    run("lookup_table", "create", || {
        let (ix, table) = lookup_table::create(
            &key(authority, "authority")?,
            &key(payer, "payer")?,
            recent_slot,
        );
        Ok((to_py(ix), table.to_string()))
    })
}

#[pyfunction]
fn lookup_table_extend(
    table: &str,
    authority: &str,
    payer: &str,
    addresses: Vec<String>,
) -> PyResult<Ix> {
    run("lookup_table", "extend", || {
        lookup_table::extend(
            &key(table, "table")?,
            &key(authority, "authority")?,
            &key(payer, "payer")?,
            keys(&addresses, "address")?,
        )
        .map(to_py)
    })
}

#[pyfunction]
fn lookup_table_freeze(table: &str, authority: &str) -> PyResult<Ix> {
    run("lookup_table", "freeze", || {
        Ok(to_py(lookup_table::freeze(
            &key(table, "table")?,
            &key(authority, "authority")?,
        )))
    })
}

/// `rate` hundredths of a bps of `amount` raw units, rounded down.
#[pyfunction]
fn platform_fee(amount: u64, rate: u32) -> PyResult<u64> {
    run("fee", "platform_fee", || fee::platform_fee(amount, rate))
}

#[pymodule]
fn condor_tx_py(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("NativeError", m.py().get_type::<NativeError>())?;
    m.add("LOOKUP_TABLE_EXTEND_MAX", lookup_table::EXTEND_MAX)?;
    m.add("MEMO_MAX_BYTES", memo::MAX_BYTES)?;
    m.add_function(wrap_pyfunction!(memo_instruction, m)?)?;
    m.add_function(wrap_pyfunction!(decode_instruction, m)?)?;
    m.add_function(wrap_pyfunction!(compute_unit_limit, m)?)?;
    m.add_function(wrap_pyfunction!(compute_unit_price, m)?)?;
    m.add_function(wrap_pyfunction!(system_transfer, m)?)?;
    m.add_function(wrap_pyfunction!(tag_transfer, m)?)?;
    m.add_function(wrap_pyfunction!(ata_address, m)?)?;
    m.add_function(wrap_pyfunction!(create_ata_idempotent, m)?)?;
    m.add_function(wrap_pyfunction!(transfer_checked, m)?)?;
    m.add_function(wrap_pyfunction!(transfer_checked_hooked, m)?)?;
    m.add_function(wrap_pyfunction!(transfer_hook_list_address, m)?)?;
    m.add_function(wrap_pyfunction!(burn_checked, m)?)?;
    m.add_function(wrap_pyfunction!(close_account, m)?)?;
    m.add_function(wrap_pyfunction!(read_mint, m)?)?;
    m.add_function(wrap_pyfunction!(token_transfer_fee, m)?)?;
    m.add_function(wrap_pyfunction!(transfer_fee_on, m)?)?;
    m.add_function(wrap_pyfunction!(read_token_account, m)?)?;
    m.add_function(wrap_pyfunction!(lookup_table_create, m)?)?;
    m.add_function(wrap_pyfunction!(lookup_table_extend, m)?)?;
    m.add_function(wrap_pyfunction!(lookup_table_freeze, m)?)?;
    m.add_function(wrap_pyfunction!(platform_fee, m)?)?;
    raydium::register(m)?;
    pump::register(m)?;
    venue_meteora_dlmm::register(m)?;
    venue_meteora_dlmm_pro::register(m)?;
    meteora_amm::register(m)?;
    orca::register(m)?;
    launchpad::register(m)?;
    ore::register(m)?;
    stake_pool::register(m)?;
    Ok(())
}
