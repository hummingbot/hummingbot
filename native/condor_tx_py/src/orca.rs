//! Orca Whirlpools (`condor_venue_orca`) for Python.
//!
//! Every read and build takes the accounts read so far as `{address: (owner,
//! data) or None}` and answers `(needs, answer)`: while `needs` names
//! addresses, the caller reads them, adds them and calls again; once it is
//! empty, `answer` is the result. A build's answer is `(quote, instructions)`.

use std::collections::HashMap;

use condor_tx_core::{guard, Error, Pubkey, Result};
use condor_venue_orca::{self as orca, Account, Build, Quote, Snapshot, Step, Stop, Value};
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::{key, raise, to_py, Ix};

/// Accounts as they cross from Python.
type PySnapshot = HashMap<String, Option<(String, Vec<u8>)>>;

/// An answer as it crosses to Python: the addresses still needed, else the result.
type Answer<T> = (Vec<String>, Option<T>);

/// A liquidity range as it crosses to Python: `(tick_lower, tick_upper,
/// amount_a, amount_b)`.
type PyRange = (i32, i32, u64, u64);

/// A build as it crosses to Python.
type PyBuild<'py> = (Bound<'py, PyDict>, Vec<Ix>);

fn snapshot(accounts: PySnapshot) -> Result<Snapshot> {
    let mut out = HashMap::with_capacity(accounts.len());
    for (address, account) in accounts {
        let address = key(&address, "account")?;
        let account = match account {
            Some((owner, data)) => Some(Account {
                owner: key(&owner, "owner")?,
                data,
            }),
            None => None,
        };
        out.insert(address, account);
    }
    Ok(Snapshot::new(out))
}

fn quote_dict<'py>(py: Python<'py>, quote: Quote) -> PyResult<Bound<'py, PyDict>> {
    let dict = PyDict::new(py);
    for (name, value) in quote {
        match value {
            Value::Int(v) => dict.set_item(name, v)?,
            Value::Big(v) => dict.set_item(name, v)?,
            Value::Float(v) => dict.set_item(name, v)?,
            Value::Bool(v) => dict.set_item(name, v)?,
            Value::Key(v) => dict.set_item(name, v.to_string())?,
        }
    }
    Ok(dict)
}

enum Outcome<T> {
    Needs(Vec<Pubkey>),
    Done(T),
}

/// Run `f` on the snapshot through `guard`, naming `function`.
fn run<T>(
    function: &'static str,
    accounts: PySnapshot,
    f: impl FnOnce(&Snapshot) -> Step<T>,
) -> PyResult<Outcome<T>> {
    guard("orca", function, || {
        let snap = snapshot(accounts)?;
        match f(&snap) {
            Ok(value) => Ok(Outcome::Done(value)),
            Err(Stop::Needs(keys)) => Ok(Outcome::Needs(keys)),
            Err(Stop::Fail(error)) => Err(error),
        }
    })
    .map_err(raise)
}

fn answer<T, U>(outcome: Outcome<T>, done: impl FnOnce(T) -> PyResult<U>) -> PyResult<Answer<U>> {
    Ok(match outcome {
        Outcome::Needs(keys) => (keys.iter().map(Pubkey::to_string).collect(), None),
        Outcome::Done(value) => (vec![], Some(done(value)?)),
    })
}

fn build_py<'py>(py: Python<'py>, outcome: Outcome<Build>) -> PyResult<Answer<PyBuild<'py>>> {
    answer(outcome, |build| {
        Ok((
            quote_dict(py, build.quote)?,
            build.instructions.into_iter().map(to_py).collect(),
        ))
    })
}

fn quote_py<'py>(py: Python<'py>, outcome: Outcome<Quote>) -> PyResult<Answer<Bound<'py, PyDict>>> {
    answer(outcome, |quote| quote_dict(py, quote))
}

fn address(text: &str, what: &str) -> PyResult<Pubkey> {
    guard("orca", "address", || key(text, what)).map_err(raise)
}

fn bps(slippage_bps: u32) -> PyResult<u16> {
    guard("orca", "slippage", || {
        u16::try_from(slippage_bps)
            .ok()
            .filter(|b| *b <= 10_000)
            .ok_or_else(|| Error::new(format!("slippage {slippage_bps} bps is over 10000")))
    })
    .map_err(raise)
}

fn derived(what: &'static str, step: Step<Pubkey>) -> PyResult<String> {
    guard("orca", what, || match step {
        Ok(found) => Ok(found.to_string()),
        Err(Stop::Fail(error)) => Err(error),
        Err(Stop::Needs(_)) => Err(Error::new("a derivation reads no accounts")),
    })
    .map_err(raise)
}

/// A swap of `amount` raw units of `mint` in (`exact_in`) or out through `whirlpool`.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn orca_swap<'py>(
    py: Python<'py>,
    accounts: PySnapshot,
    whirlpool: &str,
    owner: &str,
    mint: &str,
    amount: u64,
    exact_in: bool,
    slippage_bps: u32,
    epoch: u64,
    timestamp: u64,
) -> PyResult<Answer<PyBuild<'py>>> {
    let p = orca::swap::SwapParams {
        whirlpool: address(whirlpool, "whirlpool")?,
        owner: address(owner, "owner")?,
        mint: address(mint, "mint")?,
        amount,
        exact_in,
        slippage_bps: bps(slippage_bps)?,
        epoch,
        timestamp,
    };
    build_py(py, run("swap", accounts, |s| orca::swap::swap(s, &p))?)
}

/// What the deposit `amount_a` and/or `amount_b` raw units make over
/// `[tick_lower, tick_upper]` in `whirlpool` now.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn orca_deposit<'py>(
    py: Python<'py>,
    accounts: PySnapshot,
    whirlpool: &str,
    tick_lower: i32,
    tick_upper: i32,
    amount_a: u64,
    amount_b: u64,
    slippage_bps: u32,
    epoch: u64,
) -> PyResult<Answer<Bound<'py, PyDict>>> {
    let p = orca::liquidity::DepositParams {
        whirlpool: address(whirlpool, "whirlpool")?,
        tick_lower,
        tick_upper,
        amount_a,
        amount_b,
        slippage_bps: bps(slippage_bps)?,
        epoch,
    };
    quote_py(
        py,
        run("deposit", accounts, |s| orca::liquidity::deposit(s, &p))?,
    )
}

fn deposit(
    token_max_a: u64,
    token_max_b: u64,
    sqrt_price: u128,
    slippage_bps: u32,
) -> PyResult<orca::liquidity::Deposit> {
    Ok(orca::liquidity::Deposit {
        token_max_a,
        token_max_b,
        sqrt_price,
        slippage_bps: bps(slippage_bps)?,
    })
}

/// A position over `[tick_lower, tick_upper]` in `whirlpool`, its NFT
/// `position_mint`, opened with a deposit of at most `token_max_a` and
/// `token_max_b` raw units quoted at `sqrt_price`.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn orca_open<'py>(
    py: Python<'py>,
    accounts: PySnapshot,
    whirlpool: &str,
    owner: &str,
    position_mint: &str,
    tick_lower: i32,
    tick_upper: i32,
    token_max_a: u64,
    token_max_b: u64,
    sqrt_price: u128,
    slippage_bps: u32,
    epoch: u64,
) -> PyResult<Answer<PyBuild<'py>>> {
    let p = orca::liquidity::OpenParams {
        whirlpool: address(whirlpool, "whirlpool")?,
        owner: address(owner, "owner")?,
        position_mint: address(position_mint, "position mint")?,
        tick_lower,
        tick_upper,
        deposit: deposit(token_max_a, token_max_b, sqrt_price, slippage_bps)?,
        epoch,
    };
    build_py(py, run("open", accounts, |s| orca::liquidity::open(s, &p))?)
}

/// A deposit of at most `token_max_a` and `token_max_b` raw units, quoted at
/// `sqrt_price`, added to `position`.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn orca_add<'py>(
    py: Python<'py>,
    accounts: PySnapshot,
    position: &str,
    owner: &str,
    token_max_a: u64,
    token_max_b: u64,
    sqrt_price: u128,
    slippage_bps: u32,
    epoch: u64,
) -> PyResult<Answer<PyBuild<'py>>> {
    let p = orca::liquidity::IncreaseParams {
        position: address(position, "position")?,
        owner: address(owner, "owner")?,
        deposit: deposit(token_max_a, token_max_b, sqrt_price, slippage_bps)?,
        epoch,
    };
    build_py(py, run("add", accounts, |s| orca::liquidity::add(s, &p))?)
}

/// `liquidity` withdrawn from `position`, returning at least `minimums`
/// (`None`: computed from the pool now, as a quote does).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn orca_remove<'py>(
    py: Python<'py>,
    accounts: PySnapshot,
    position: &str,
    owner: &str,
    liquidity: u128,
    slippage_bps: u32,
    minimums: Option<(u64, u64)>,
    epoch: u64,
) -> PyResult<Answer<PyBuild<'py>>> {
    let p = orca::liquidity::DecreaseParams {
        position: address(position, "position")?,
        owner: address(owner, "owner")?,
        liquidity,
        slippage_bps: bps(slippage_bps)?,
        minimums,
        epoch,
    };
    build_py(
        py,
        run("remove", accounts, |s| orca::liquidity::remove(s, &p))?,
    )
}

fn collect_params(
    position: &str,
    owner: &str,
    slippage_bps: u32,
    minimums: Option<(u64, u64)>,
    epoch: u64,
    timestamp: u64,
) -> PyResult<orca::harvest::CollectParams> {
    Ok(orca::harvest::CollectParams {
        position: address(position, "position")?,
        owner: address(owner, "owner")?,
        epoch,
        timestamp,
        slippage_bps: bps(slippage_bps)?,
        minimums,
    })
}

/// Every fee and reward `position` is owed, collected.
#[pyfunction]
fn orca_harvest<'py>(
    py: Python<'py>,
    accounts: PySnapshot,
    position: &str,
    owner: &str,
    epoch: u64,
    timestamp: u64,
) -> PyResult<Answer<PyBuild<'py>>> {
    let p = collect_params(position, owner, 0, None, epoch, timestamp)?;
    build_py(
        py,
        run("harvest", accounts, |s| orca::harvest::harvest(s, &p))?,
    )
}

/// `position` emptied (returning at least `minimums`; `None`: computed from
/// the pool now), its fees and rewards collected, and closed.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn orca_close<'py>(
    py: Python<'py>,
    accounts: PySnapshot,
    position: &str,
    owner: &str,
    slippage_bps: u32,
    minimums: Option<(u64, u64)>,
    epoch: u64,
    timestamp: u64,
) -> PyResult<Answer<PyBuild<'py>>> {
    let p = collect_params(position, owner, slippage_bps, minimums, epoch, timestamp)?;
    build_py(py, run("close", accounts, |s| orca::harvest::close(s, &p))?)
}

/// What `position` holds and is owed.
#[pyfunction]
fn orca_position<'py>(
    py: Python<'py>,
    accounts: PySnapshot,
    position: &str,
    epoch: u64,
) -> PyResult<Answer<Bound<'py, PyDict>>> {
    let position = address(position, "position")?;
    quote_py(
        py,
        run("position", accounts, |s| {
            orca::details::position(s, &position, epoch)
        })?,
    )
}

/// A whirlpool's mints, spacing, price and fee rate field.
#[pyfunction]
fn orca_pool<'py>(
    py: Python<'py>,
    accounts: PySnapshot,
    whirlpool: &str,
    epoch: u64,
) -> PyResult<Answer<Bound<'py, PyDict>>> {
    let whirlpool = address(whirlpool, "whirlpool")?;
    quote_py(
        py,
        run("pool", accounts, |s| {
            orca::details::pool(s, &whirlpool, epoch)
        })?,
    )
}

/// `whirlpool`'s liquidity by range across the tick arrays starting at
/// `starts`: `[(tick_lower, tick_upper, amount_a, amount_b)]`, lowest first.
#[pyfunction]
fn orca_liquidity(
    accounts: PySnapshot,
    whirlpool: &str,
    starts: Vec<i32>,
) -> PyResult<Answer<Vec<PyRange>>> {
    let whirlpool = address(whirlpool, "whirlpool")?;
    answer(
        run("liquidity", accounts, |s| {
            orca::ranges::pool_liquidity(s, &whirlpool, &starts)
        })?,
        |(_, ranges)| {
            Ok(ranges
                .into_iter()
                .map(|r| (r.tick_lower, r.tick_upper, r.amount_a, r.amount_b))
                .collect())
        },
    )
}

/// What a trade in `whirlpool` pays at `timestamp`, in millionths:
/// `(static, adaptive, total)`.
#[pyfunction]
fn orca_fee_rate(
    accounts: PySnapshot,
    whirlpool: &str,
    timestamp: u64,
) -> PyResult<Answer<(u32, u32, u32)>> {
    let whirlpool = address(whirlpool, "whirlpool")?;
    answer(
        run("fee_rate", accounts, |s| {
            orca::fee::pool_rate(s, &whirlpool, timestamp)
        })?,
        Ok,
    )
}

/// The tick at `sqrt_price` (Q64.64) on `tick_spacing`: rounded up to the
/// next initializable tick with `round_up`, else down.
#[pyfunction]
fn orca_tick_for_sqrt_price(sqrt_price: u128, tick_spacing: u16, round_up: bool) -> i32 {
    orca::state::tick_for_sqrt_price(sqrt_price, tick_spacing, round_up)
}

/// The sqrt price (Q64.64) at `tick`.
#[pyfunction]
fn orca_sqrt_price_at_tick(tick: i32) -> u128 {
    orca::state::sqrt_price_at_tick(tick)
}

/// The first tick of the tick array holding `tick`.
#[pyfunction]
fn orca_tick_array_start(tick: i32, tick_spacing: u16) -> i32 {
    orca::state::tick_array_start(tick, tick_spacing)
}

/// The tick array of `whirlpool` starting at `start`.
#[pyfunction]
fn orca_tick_array_address(whirlpool: &str, start: i32) -> PyResult<String> {
    let whirlpool = address(whirlpool, "whirlpool")?;
    derived(
        "tick_array_address",
        orca::state::tick_array_address(&whirlpool, start),
    )
}

/// The oracle account of `whirlpool`, which an adaptive fee reads.
#[pyfunction]
fn orca_oracle_address(whirlpool: &str) -> PyResult<String> {
    let whirlpool = address(whirlpool, "whirlpool")?;
    derived("oracle_address", orca::state::oracle_address(&whirlpool))
}

/// The position account of the position NFT `position_mint`.
#[pyfunction]
fn orca_position_address(position_mint: &str) -> PyResult<String> {
    let mint = address(position_mint, "position mint")?;
    derived("position_address", orca::state::position_address(&mint))
}

/// The NFT mint of the Orca position account `data`.
#[pyfunction]
fn orca_position_mint(data: &[u8]) -> PyResult<String> {
    guard("orca", "position_mint", || {
        orca::state::position_mint_of(data).map(|m| m.to_string())
    })
    .map_err(raise)
}

/// `(program id, [(instruction name, discriminator)])` of the Whirlpool program.
#[pyfunction]
fn orca_program() -> (String, Vec<(String, Vec<u8>)>) {
    (
        orca::state::program_id().to_string(),
        orca::instruction_names()
            .into_iter()
            .map(|(name, disc)| (name.to_string(), disc.to_vec()))
            .collect(),
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(orca_swap, m)?)?;
    m.add_function(wrap_pyfunction!(orca_deposit, m)?)?;
    m.add_function(wrap_pyfunction!(orca_open, m)?)?;
    m.add_function(wrap_pyfunction!(orca_add, m)?)?;
    m.add_function(wrap_pyfunction!(orca_remove, m)?)?;
    m.add_function(wrap_pyfunction!(orca_harvest, m)?)?;
    m.add_function(wrap_pyfunction!(orca_close, m)?)?;
    m.add_function(wrap_pyfunction!(orca_position, m)?)?;
    m.add_function(wrap_pyfunction!(orca_pool, m)?)?;
    m.add_function(wrap_pyfunction!(orca_liquidity, m)?)?;
    m.add_function(wrap_pyfunction!(orca_fee_rate, m)?)?;
    m.add_function(wrap_pyfunction!(orca_tick_for_sqrt_price, m)?)?;
    m.add_function(wrap_pyfunction!(orca_sqrt_price_at_tick, m)?)?;
    m.add_function(wrap_pyfunction!(orca_tick_array_start, m)?)?;
    m.add_function(wrap_pyfunction!(orca_tick_array_address, m)?)?;
    m.add_function(wrap_pyfunction!(orca_oracle_address, m)?)?;
    m.add_function(wrap_pyfunction!(orca_position_address, m)?)?;
    m.add_function(wrap_pyfunction!(orca_position_mint, m)?)?;
    m.add_function(wrap_pyfunction!(orca_program, m)?)?;
    Ok(())
}
