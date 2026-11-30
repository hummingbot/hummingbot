//! MetaDAO's launchpad v0.7 for Python: `condor_tx_core::launchpad` behind
//! `guard`, account bytes in, instructions (as [`Ix`]) and fields out.

use condor_tx_core::launchpad::{self as lp, FundingRecord, Launch};
use condor_tx_core::{guard, Pubkey, Result};
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::{key, raise, to_py, Ix};

/// The program as it crosses: `(id, [(discriminator, name)], launch size,
/// record size, record funder offset, record launch offset)`.
type Program = (String, Vec<(Vec<u8>, String)>, usize, usize, usize, usize);

fn run<T>(function: &'static str, f: impl FnOnce() -> Result<T>) -> PyResult<T> {
    guard("metadao_launchpad", function, f).map_err(raise)
}

fn text(k: &Pubkey) -> String {
    k.to_string()
}

/// `(program id, [(discriminator, name)], launch size, record size, record
/// funder offset, record launch offset)`.
#[pyfunction]
fn launchpad_program() -> PyResult<Program> {
    run("program", || {
        Ok((
            lp::PROGRAM_ID.to_string(),
            lp::instructions()
                .into_iter()
                .map(|(d, n)| (d.to_vec(), n.to_string()))
                .collect(),
            lp::LAUNCH_SIZE,
            lp::FUNDING_RECORD_SIZE,
            lp::RECORD_FUNDER_OFFSET,
            lp::RECORD_LAUNCH_OFFSET,
        ))
    })
}

/// `funder`'s funding record in `launch`.
#[pyfunction]
fn launchpad_funding_record_address(launch: &str, funder: &str) -> PyResult<String> {
    run("funding_record_address", || {
        Ok(
            lp::funding_record_address(&key(launch, "launch")?, &key(funder, "funder")?)
                .to_string(),
        )
    })
}

/// A `Launch` account's fields, by name (raw USDC units, unix seconds).
#[pyfunction]
fn launchpad_read<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let l = run("read_launch", || lp::read_launch(data))?;
    let d = PyDict::new(py);
    d.set_item("state", l.state.name())?;
    d.set_item("minimum_raise_amount", l.minimum_raise_amount)?;
    d.set_item(
        "monthly_spending_limit_amount",
        l.monthly_spending_limit_amount,
    )?;
    d.set_item(
        "monthly_spending_limit_members",
        l.monthly_spending_limit_members
            .iter()
            .map(text)
            .collect::<Vec<_>>(),
    )?;
    d.set_item("launch_authority", text(&l.launch_authority))?;
    d.set_item("launch_signer", text(&l.launch_signer))?;
    d.set_item("launch_quote_vault", text(&l.launch_quote_vault))?;
    d.set_item("launch_base_vault", text(&l.launch_base_vault))?;
    d.set_item("base_mint", text(&l.base_mint))?;
    d.set_item("quote_mint", text(&l.quote_mint))?;
    d.set_item("unix_timestamp_started", l.unix_timestamp_started)?;
    d.set_item("unix_timestamp_closed", l.unix_timestamp_closed)?;
    d.set_item("ends_at", l.ends_at())?;
    d.set_item("total_committed_amount", l.total_committed_amount)?;
    d.set_item("seconds_for_launch", l.seconds_for_launch)?;
    d.set_item("dao", l.dao.as_ref().map(text))?;
    d.set_item("dao_vault", l.dao_vault.as_ref().map(text))?;
    d.set_item(
        "performance_package_grantee",
        text(&l.performance_package_grantee),
    )?;
    d.set_item(
        "performance_package_token_amount",
        l.performance_package_token_amount,
    )?;
    d.set_item(
        "months_until_insiders_can_unlock",
        l.months_until_insiders_can_unlock,
    )?;
    d.set_item("team_address", text(&l.team_address))?;
    d.set_item("total_approved_amount", l.total_approved_amount)?;
    d.set_item("additional_tokens_amount", l.additional_tokens_amount)?;
    d.set_item(
        "additional_tokens_recipient",
        l.additional_tokens_recipient.as_ref().map(text),
    )?;
    d.set_item("unix_timestamp_completed", l.unix_timestamp_completed)?;
    d.set_item("has_bid_wall", l.has_bid_wall)?;
    d.set_item("tokens_to_backers", lp::TOKENS_TO_BACKERS)?;
    Ok(d)
}

/// A `FundingRecord` account's fields, by name.
#[pyfunction]
fn launchpad_read_record<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let r = run("read_funding_record", || lp::read_funding_record(data))?;
    let d = PyDict::new(py);
    d.set_item("funder", text(&r.funder))?;
    d.set_item("launch", text(&r.launch))?;
    d.set_item("committed_amount", r.committed_amount)?;
    d.set_item("is_tokens_claimed", r.is_tokens_claimed)?;
    d.set_item("is_usdc_refunded", r.is_usdc_refunded)?;
    d.set_item("approved_amount", r.approved_amount)?;
    Ok(d)
}

fn both(launch: &[u8], record: &[u8]) -> Result<(Launch, FundingRecord)> {
    Ok((lp::read_launch(launch)?, lp::read_funding_record(record)?))
}

/// What the record can claim from the raise now: `(coin raw, USDC raw)`.
#[pyfunction]
fn launchpad_owed(launch_data: &[u8], record_data: &[u8]) -> PyResult<(u64, u64)> {
    run("owed", || {
        let (l, r) = both(launch_data, record_data)?;
        lp::owed(&l, &r)
    })
}

/// Commit `amount` raw USDC from `funder` to the raise at `launch`.
#[pyfunction]
fn launchpad_fund(
    launch: &str,
    launch_data: &[u8],
    funder: &str,
    payer: &str,
    amount: u64,
) -> PyResult<Ix> {
    run("fund", || {
        Ok(to_py(lp::fund(
            &key(launch, "launch")?,
            &lp::read_launch(launch_data)?,
            &key(funder, "funder")?,
            &key(payer, "payer")?,
            amount,
        )?))
    })
}

/// Claim `funder`'s coin: its account's idempotent create, then the claim.
#[pyfunction]
fn launchpad_claim(
    launch: &str,
    launch_data: &[u8],
    funder: &str,
    payer: &str,
) -> PyResult<Vec<Ix>> {
    run("claim", || {
        Ok(lp::claim(
            &key(launch, "launch")?,
            &lp::read_launch(launch_data)?,
            &key(funder, "funder")?,
            &key(payer, "payer")?,
        )?
        .into_iter()
        .map(to_py)
        .collect())
    })
}

/// Give back `funder`'s USDC not taken: its account's idempotent create, then
/// the refund.
#[pyfunction]
fn launchpad_refund(
    launch: &str,
    launch_data: &[u8],
    funder: &str,
    payer: &str,
) -> PyResult<Vec<Ix>> {
    run("refund", || {
        Ok(lp::refund(
            &key(launch, "launch")?,
            &lp::read_launch(launch_data)?,
            &key(funder, "funder")?,
            &key(payer, "payer")?,
        )?
        .into_iter()
        .map(to_py)
        .collect())
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(launchpad_program, m)?)?;
    m.add_function(wrap_pyfunction!(launchpad_funding_record_address, m)?)?;
    m.add_function(wrap_pyfunction!(launchpad_read, m)?)?;
    m.add_function(wrap_pyfunction!(launchpad_read_record, m)?)?;
    m.add_function(wrap_pyfunction!(launchpad_owed, m)?)?;
    m.add_function(wrap_pyfunction!(launchpad_fund, m)?)?;
    m.add_function(wrap_pyfunction!(launchpad_claim, m)?)?;
    m.add_function(wrap_pyfunction!(launchpad_refund, m)?)?;
    Ok(())
}
