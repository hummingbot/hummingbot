//! Pump for Python: `condor_venue_pump` behind `guard`, account bytes in,
//! instructions (as [`Ix`]) and raw-unit quotes out.
//!
//! A quote crosses as `(amount_in, amount_out, max_in, min_out)`.

use condor_tx_core::{guard, Error, Result};
use condor_venue_pump::{amm, curve, fees, launch, state, Quote, Side};
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::{key as pubkey, raise, to_py, Ix};

type QuoteTuple = (u64, u64, u64, u64);
/// A sharing config as it crosses: `(mint, [(shareholder, bps)], locked)`.
type Sharing = (String, Vec<(String, u16)>, bool);

fn from_quote(q: Quote) -> QuoteTuple {
    (q.amount_in, q.amount_out, q.max_in, q.min_out)
}

fn to_quote((amount_in, amount_out, max_in, min_out): QuoteTuple) -> Quote {
    Quote {
        amount_in,
        amount_out,
        max_in,
        min_out,
    }
}

fn ixs(built: Vec<condor_tx_core::Instruction>) -> Vec<Ix> {
    built.into_iter().map(to_py).collect()
}

fn run<T>(function: &'static str, f: impl FnOnce() -> Result<T>) -> PyResult<T> {
    guard("pump", function, f).map_err(raise)
}

fn slippage(bps: u32) -> Result<u16> {
    u16::try_from(bps).map_err(|_| Error::new(format!("slippage of {bps} bps")))
}

/// `[(program, discriminator, instruction name)]` for every instruction a Pump
/// build may contain.
#[pyfunction]
fn pump_instructions() -> PyResult<Vec<(String, Vec<u8>, String)>> {
    run("instructions", || {
        Ok(condor_venue_pump::instructions()
            .into_iter()
            .map(|(program, disc, name)| (program.to_string(), disc.to_vec(), name.to_string()))
            .collect())
    })
}

/// Pump's fixed accounts: `{global, fee_config, amm_global_config, amm_fee_config}`.
#[pyfunction]
fn pump_fixed_accounts() -> PyResult<Vec<(String, String)>> {
    run("fixed_accounts", || {
        Ok(state::fixed_accounts()
            .iter()
            .map(|(name, key)| (name.to_string(), key.to_string()))
            .collect())
    })
}

/// `mint`'s Pump accounts: its bonding curve, sharing config and canonical
/// PumpSwap pool against `quote_mint`.
#[pyfunction]
fn pump_coin_accounts(mint: &str, quote_mint: &str) -> PyResult<Vec<(String, String)>> {
    run("coin_accounts", || {
        let mint = pubkey(mint, "mint")?;
        let quote = pubkey(quote_mint, "quote mint")?;
        Ok(vec![
            (
                "bonding_curve".into(),
                state::bonding_curve_address(&mint).to_string(),
            ),
            (
                "sharing_config".into(),
                state::sharing_config_address(&mint).to_string(),
            ),
            (
                "pool".into(),
                state::canonical_pool(&mint, &quote).to_string(),
            ),
        ])
    })
}

/// A creator's two fee vaults: the curve's (lamports) and PumpSwap's (its
/// token account for `quote_mint`).
#[pyfunction]
fn pump_creator_vaults(
    creator: &str,
    quote_mint: &str,
    quote_program: &str,
) -> PyResult<(String, String)> {
    run("creator_vaults", || {
        let creator = pubkey(creator, "creator")?;
        Ok((
            state::creator_vault(&creator).to_string(),
            state::amm_creator_vault(
                &creator,
                &pubkey(quote_mint, "quote mint")?,
                &pubkey(quote_program, "quote program")?,
            )
            .to_string(),
        ))
    })
}

/// A bonding curve's fields, by name.
#[pyfunction]
fn pump_read_curve<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let c = run("read_curve", || state::bonding_curve(data))?;
    let d = PyDict::new(py);
    d.set_item("virtual_token_reserves", c.virtual_token_reserves)?;
    d.set_item("virtual_quote_reserves", c.virtual_quote_reserves)?;
    d.set_item("real_token_reserves", c.real_token_reserves)?;
    d.set_item("real_quote_reserves", c.real_quote_reserves)?;
    d.set_item("token_total_supply", c.token_total_supply)?;
    d.set_item("complete", c.complete)?;
    d.set_item("creator", c.creator.to_string())?;
    d.set_item("quote_mint", c.quote_mint.to_string())?;
    d.set_item("mayhem", c.is_mayhem_mode)?;
    d.set_item("cashback", c.is_cashback_coin)?;
    d.set_item("creator_fee_bps", c.creator_fee_bps)?;
    // The creator fees v3 trades left on the curve, until a sweep moves them.
    d.set_item("creator_fee", c.creator_fee)?;
    Ok(d)
}

/// A sharing config: `(mint, [(shareholder, bps)], locked)`.
#[pyfunction]
fn pump_read_sharing(data: &[u8]) -> PyResult<Sharing> {
    run("read_sharing", || {
        let config = state::sharing_config(data)?;
        let (shareholders, locked) = fees::sharing(&config);
        Ok((
            config.mint.to_string(),
            shareholders
                .into_iter()
                .map(|(a, b)| (a.to_string(), b))
                .collect(),
            locked,
        ))
    })
}

/// A PumpSwap pool's fields, by name.
#[pyfunction]
fn pump_read_pool<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let p = run("read_pool", || state::pool(data))?;
    let d = PyDict::new(py);
    d.set_item("creator", p.creator.to_string())?;
    d.set_item("base_mint", p.base_mint.to_string())?;
    d.set_item("quote_mint", p.quote_mint.to_string())?;
    d.set_item("lp_mint", p.lp_mint.to_string())?;
    d.set_item(
        "pool_base_token_account",
        p.pool_base_token_account.to_string(),
    )?;
    d.set_item(
        "pool_quote_token_account",
        p.pool_quote_token_account.to_string(),
    )?;
    d.set_item("lp_supply", p.lp_supply)?;
    d.set_item("coin_creator", p.coin_creator.to_string())?;
    d.set_item("virtual_quote_reserves", p.virtual_quote_reserves)?;
    Ok(d)
}

/// A trade on a coin's bonding curve, quoted.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn pump_curve_quote(
    global: &[u8],
    fee_config: &[u8],
    bonding_curve: &[u8],
    mint_supply: u64,
    side: &str,
    amount: u64,
    exact_out: bool,
    slippage_bps: u32,
) -> PyResult<QuoteTuple> {
    run("curve_quote", || {
        curve::quote(
            &state::global(global)?,
            &state::fee_config(fee_config)?,
            &state::bonding_curve(bonding_curve)?,
            mint_supply,
            Side::parse(side)?,
            amount,
            exact_out,
            slippage(slippage_bps)?,
        )
        .map(from_quote)
    })
}

/// The instructions of a quoted curve trade.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn pump_curve_trade(
    global: &[u8],
    bonding_curve: &[u8],
    mint: &str,
    base_program: &str,
    quote_program: &str,
    user: &str,
    side: &str,
    exact_out: bool,
    quote: QuoteTuple,
) -> PyResult<Vec<Ix>> {
    run("curve_trade", || {
        curve::trade(
            &state::global(global)?,
            &state::bonding_curve(bonding_curve)?,
            pubkey(mint, "mint")?,
            pubkey(base_program, "base program")?,
            pubkey(quote_program, "quote program")?,
            pubkey(user, "user")?,
            Side::parse(side)?,
            exact_out,
            &to_quote(quote),
        )
        .map(ixs)
    })
}

#[allow(clippy::too_many_arguments)]
fn launch_of(
    mint: &str,
    user: &str,
    creator: &str,
    name: &str,
    symbol: &str,
    uri: &str,
    quote_mint: &str,
    quote_program: &str,
    dry_run: bool,
) -> Result<launch::Launch> {
    Ok(launch::Launch {
        mint: pubkey(mint, "mint")?,
        user: pubkey(user, "user")?,
        creator: pubkey(creator, "creator")?,
        name: name.to_string(),
        symbol: symbol.to_string(),
        uri: uri.to_string(),
        quote_mint: pubkey(quote_mint, "quote mint")?,
        quote_program: pubkey(quote_program, "quote program")?,
        dry_run,
    })
}

/// A fresh curve against `quote_mint`, in raw units: `(virtual_base,
/// virtual_quote, sellable_base, graduation_quote, fee_bps)`.
#[pyfunction]
fn pump_fresh_curve(
    global: &[u8],
    fee_config: &[u8],
    quote_mint: &str,
) -> PyResult<(u64, u64, u64, u64, u64)> {
    run("fresh_curve", || {
        let c = launch::fresh_curve(
            &state::global(global)?,
            &state::fee_config(fee_config)?,
            &pubkey(quote_mint, "quote mint")?,
        )?;
        Ok((
            c.virtual_base,
            c.virtual_quote,
            c.sellable_base,
            c.graduation_quote,
            c.fee_bps,
        ))
    })
}

/// A launch's first buy of `budget` raw quote units, quoted on the fresh curve.
#[pyfunction]
fn pump_first_buy_quote(
    global: &[u8],
    fee_config: &[u8],
    creator: &str,
    quote_mint: &str,
    budget: u64,
) -> PyResult<QuoteTuple> {
    run("first_buy_quote", || {
        let placeholder = condor_tx_core::Pubkey::default().to_string();
        let l = launch_of(
            &placeholder,
            &placeholder,
            creator,
            "-",
            "-",
            "-",
            quote_mint,
            &placeholder,
            false,
        )?;
        launch::first_buy_quote(
            &state::global(global)?,
            &state::fee_config(fee_config)?,
            &l,
            budget,
        )
        .map(from_quote)
    })
}

fn pretend_launch(creator: &str, quote_mint: &str) -> Result<launch::Launch> {
    let placeholder = condor_tx_core::Pubkey::default().to_string();
    launch_of(
        &placeholder,
        &placeholder,
        creator,
        "-",
        "-",
        "-",
        quote_mint,
        &placeholder,
        false,
    )
}

/// A pretend curve's reserves: `(virtual_token, virtual_quote, real_token,
/// real_quote)`, raw units.
type Reserves = (u64, u64, u64, u64);

fn reserves_tuple(r: launch::Reserves) -> Reserves {
    (r.virtual_token, r.virtual_quote, r.real_token, r.real_quote)
}

/// A dry run's pretend coin (INV-595): the tokens its first buy of `budget`
/// raw quote units got, and its curve's reserves after that buy.
#[pyfunction]
fn pump_pretend_curve(
    global: &[u8],
    fee_config: &[u8],
    creator: &str,
    quote_mint: &str,
    budget: u64,
) -> PyResult<(u64, Reserves)> {
    run("pretend_curve", || {
        let (bought, curve) = launch::pretend_curve(
            &state::global(global)?,
            &state::fee_config(fee_config)?,
            &pretend_launch(creator, quote_mint)?,
            budget,
        )?;
        Ok((bought, reserves_tuple(curve)))
    })
}

/// One trade on a pretend coin's curve (INV-604): `side` "buy" spends
/// `amount` raw quote units, "sell" sells `amount` raw tokens. What it gives
/// (tokens, or quote after Pump's fees) and the curve's reserves after it.
#[pyfunction]
fn pump_pretend_trade(
    global: &[u8],
    fee_config: &[u8],
    creator: &str,
    quote_mint: &str,
    reserves: Reserves,
    side: &str,
    amount: u64,
) -> PyResult<(u64, Reserves)> {
    run("pretend_trade", || {
        let (out, after) = launch::pretend_trade(
            &state::global(global)?,
            &state::fee_config(fee_config)?,
            &pretend_launch(creator, quote_mint)?,
            launch::Reserves {
                virtual_token: reserves.0,
                virtual_quote: reserves.1,
                real_token: reserves.2,
                real_quote: reserves.3,
            },
            Side::parse(side)?,
            amount,
        )?;
        Ok((out, reserves_tuple(after)))
    })
}

/// A launch's instructions: `create_v2`, and the quoted first buy if any.
/// `dry_run` (INV-739): a loop dry run's launch, with an empty `uri`.
#[pyfunction]
#[pyo3(signature = (global, mint, user, creator, name, symbol, uri, quote_mint, quote_program, first_buy, dry_run=false))]
#[allow(clippy::too_many_arguments)]
fn pump_launch(
    global: &[u8],
    mint: &str,
    user: &str,
    creator: &str,
    name: &str,
    symbol: &str,
    uri: &str,
    quote_mint: &str,
    quote_program: &str,
    first_buy: Option<QuoteTuple>,
    dry_run: bool,
) -> PyResult<Vec<Ix>> {
    run("launch", || {
        let l = launch_of(
            mint,
            user,
            creator,
            name,
            symbol,
            uri,
            quote_mint,
            quote_program,
            dry_run,
        )?;
        launch::create(
            &state::global(global)?,
            &l,
            first_buy.map(to_quote).as_ref(),
        )
        .map(ixs)
    })
}

/// A coin's fee sharing, set up and locked by its creator.
#[pyfunction]
fn pump_share(
    creator: &str,
    mint: &str,
    pool: Option<&str>,
    shareholders: Vec<(String, u16)>,
    quote_mint: &str,
    quote_program: &str,
) -> PyResult<Vec<Ix>> {
    run("share", || {
        let shares = shareholders
            .iter()
            .map(|(a, b)| Ok((pubkey(a, "shareholder")?, *b)))
            .collect::<Result<Vec<_>>>()?;
        fees::share(
            pubkey(creator, "creator")?,
            pubkey(mint, "mint")?,
            pool.map(|p| pubkey(p, "pool")).transpose()?,
            &shares,
            pubkey(quote_mint, "quote mint")?,
            pubkey(quote_program, "quote program")?,
        )
        .map(ixs)
    })
}

/// `sweep_creator_fee` of `mint`'s curve into `creator`'s vault, `payer`
/// paying: what the keeper's policy compares a claim's sweep with.
#[pyfunction]
fn pump_sweep(
    payer: &str,
    mint: &str,
    creator: &str,
    quote_mint: &str,
    quote_program: &str,
) -> PyResult<Ix> {
    run("sweep", || {
        Ok(to_py(fees::sweep(
            pubkey(payer, "payer")?,
            pubkey(mint, "mint")?,
            pubkey(creator, "creator")?,
            pubkey(quote_mint, "quote mint")?,
            pubkey(quote_program, "quote program")?,
        )))
    })
}

/// The distribution of a shared coin's creator fees, `payer` paying.
#[pyfunction]
fn pump_distribute(
    payer: &str,
    mint: &str,
    sharing_config: &[u8],
    quote_mint: &str,
    quote_program: &str,
    graduated: bool,
    sweep: bool,
) -> PyResult<Vec<Ix>> {
    run("distribute", || {
        fees::distribute(
            pubkey(payer, "payer")?,
            pubkey(mint, "mint")?,
            &state::sharing_config(sharing_config)?,
            pubkey(quote_mint, "quote mint")?,
            pubkey(quote_program, "quote program")?,
            graduated,
            sweep,
        )
        .map(ixs)
    })
}

/// A creator's collection of its fees, from the curve and/or PumpSwap.
#[pyfunction]
fn pump_collect(
    creator: &str,
    payer: &str,
    quote_mint: &str,
    quote_program: &str,
    curve: bool,
    amm: bool,
) -> PyResult<Vec<Ix>> {
    run("collect", || {
        fees::collect(
            pubkey(creator, "creator")?,
            pubkey(payer, "payer")?,
            pubkey(quote_mint, "quote mint")?,
            pubkey(quote_program, "quote program")?,
            curve,
            amm,
        )
        .map(ixs)
    })
}

/// `migrate_v2` of a completed curve.
#[pyfunction]
fn pump_migrate(
    mint: &str,
    quote_mint: &str,
    user: &str,
    withdraw_authority: &str,
    base_program: &str,
    quote_program: &str,
) -> PyResult<Vec<Ix>> {
    run("migrate", || {
        Ok(ixs(fees::migrate(
            pubkey(mint, "mint")?,
            pubkey(quote_mint, "quote mint")?,
            pubkey(user, "user")?,
            pubkey(withdraw_authority, "withdraw authority")?,
            pubkey(base_program, "base program")?,
            pubkey(quote_program, "quote program")?,
        )))
    })
}

/// A PumpSwap pool as its quote and trade builds read it.
fn pool_state<'a>(
    pool: &'a state::Pool,
    address: &str,
    reserves: (u64, u64),
    base_mint_supply: u64,
) -> Result<amm::PoolState<'a>> {
    Ok(amm::PoolState {
        address: pubkey(address, "pool")?,
        pool,
        base_reserve: reserves.0,
        quote_reserve: reserves.1,
        base_mint_supply,
    })
}

/// A swap on a PumpSwap pool, quoted. `reserves` are its vaults' balances.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn pump_amm_quote(
    global_config: &[u8],
    fee_config: &[u8],
    pool: &[u8],
    address: &str,
    reserves: (u64, u64),
    base_mint_supply: u64,
    side: &str,
    amount: u64,
    exact_out: bool,
    slippage_bps: u32,
) -> PyResult<QuoteTuple> {
    run("amm_quote", || {
        let pool = state::pool(pool)?;
        amm::quote(
            &state::amm_global_config(global_config)?,
            &state::fee_config(fee_config)?,
            &pool_state(&pool, address, reserves, base_mint_supply)?,
            Side::parse(side)?,
            amount,
            exact_out,
            slippage(slippage_bps)?,
        )
        .map(from_quote)
    })
}

/// What a trade on a PumpSwap pool pays now, in bps: `(lp, protocol, coin
/// creator)`. `reserves` are its vaults' balances.
#[pyfunction]
fn pump_amm_fee_bps(
    global_config: &[u8],
    fee_config: &[u8],
    pool: &[u8],
    address: &str,
    reserves: (u64, u64),
    base_mint_supply: u64,
) -> PyResult<(u64, u64, u64)> {
    run("amm_fee_bps", || {
        let pool = state::pool(pool)?;
        amm::fee_bps(
            &state::amm_global_config(global_config)?,
            &state::fee_config(fee_config)?,
            &pool_state(&pool, address, reserves, base_mint_supply)?,
        )
    })
}

/// What a trade on a coin's bonding curve pays now, in bps: `(protocol,
/// creator)`.
#[pyfunction]
fn pump_curve_fee_bps(
    global: &[u8],
    fee_config: &[u8],
    bonding_curve: &[u8],
    mint_supply: u64,
) -> PyResult<(u64, u64)> {
    run("curve_fee_bps", || {
        curve::fee_bps(
            &state::global(global)?,
            &state::fee_config(fee_config)?,
            &state::bonding_curve(bonding_curve)?,
            mint_supply,
        )
    })
}

/// The instructions of a quoted PumpSwap swap.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn pump_amm_trade(
    global_config: &[u8],
    pool: &[u8],
    address: &str,
    base_program: &str,
    quote_program: &str,
    user: &str,
    side: &str,
    exact_out: bool,
    quote: QuoteTuple,
) -> PyResult<Vec<Ix>> {
    run("amm_trade", || {
        let pool = state::pool(pool)?;
        amm::trade(
            &state::amm_global_config(global_config)?,
            &pool_state(&pool, address, (0, 0), 0)?,
            pubkey(base_program, "base program")?,
            pubkey(quote_program, "quote program")?,
            pubkey(user, "user")?,
            Side::parse(side)?,
            exact_out,
            &to_quote(quote),
        )
        .map(ixs)
    })
}

/// A deposit of `base` raw tokens: `(lp, max_base, max_quote)`.
#[pyfunction]
fn pump_amm_deposit_quote(
    pool: &[u8],
    address: &str,
    reserves: (u64, u64),
    base: u64,
    slippage_bps: u32,
) -> PyResult<(u64, u64, u64)> {
    run("amm_deposit_quote", || {
        let pool = state::pool(pool)?;
        let l = amm::deposit_quote(
            &pool_state(&pool, address, reserves, 0)?,
            base,
            slippage(slippage_bps)?,
        )?;
        Ok((l.lp, l.base, l.quote))
    })
}

/// A withdrawal of `lp` pool tokens: `(lp, min_base, min_quote)`.
#[pyfunction]
fn pump_amm_withdraw_quote(
    pool: &[u8],
    address: &str,
    reserves: (u64, u64),
    lp: u64,
    slippage_bps: u32,
) -> PyResult<(u64, u64, u64)> {
    run("amm_withdraw_quote", || {
        let pool = state::pool(pool)?;
        let l = amm::withdraw_quote(
            &pool_state(&pool, address, reserves, 0)?,
            lp,
            slippage(slippage_bps)?,
        )?;
        Ok((l.lp, l.base, l.quote))
    })
}

/// A deposit (`deposit`) or withdrawal of `(lp, base, quote)`.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn pump_amm_liquidity(
    pool: &[u8],
    address: &str,
    user: &str,
    base_program: &str,
    quote_program: &str,
    deposit: bool,
    liquidity: (u64, u64, u64),
) -> PyResult<Vec<Ix>> {
    run("amm_liquidity", || {
        let pool = state::pool(pool)?;
        let s = pool_state(&pool, address, (0, 0), 0)?;
        let l = amm::Liquidity {
            lp: liquidity.0,
            base: liquidity.1,
            quote: liquidity.2,
        };
        let (user, base, quote) = (
            pubkey(user, "user")?,
            pubkey(base_program, "base program")?,
            pubkey(quote_program, "quote program")?,
        );
        if deposit {
            amm::deposit(&s, user, base, quote, &l).map(ixs)
        } else {
            amm::withdraw(&s, user, base, quote, &l).map(ixs)
        }
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(pump_instructions, m)?)?;
    m.add_function(wrap_pyfunction!(pump_fixed_accounts, m)?)?;
    m.add_function(wrap_pyfunction!(pump_coin_accounts, m)?)?;
    m.add_function(wrap_pyfunction!(pump_creator_vaults, m)?)?;
    m.add_function(wrap_pyfunction!(pump_read_curve, m)?)?;
    m.add_function(wrap_pyfunction!(pump_read_sharing, m)?)?;
    m.add_function(wrap_pyfunction!(pump_read_pool, m)?)?;
    m.add_function(wrap_pyfunction!(pump_curve_quote, m)?)?;
    m.add_function(wrap_pyfunction!(pump_curve_trade, m)?)?;
    m.add_function(wrap_pyfunction!(pump_first_buy_quote, m)?)?;
    m.add_function(wrap_pyfunction!(pump_pretend_curve, m)?)?;
    m.add_function(wrap_pyfunction!(pump_pretend_trade, m)?)?;
    m.add_function(wrap_pyfunction!(pump_fresh_curve, m)?)?;
    m.add_function(wrap_pyfunction!(pump_launch, m)?)?;
    m.add_function(wrap_pyfunction!(pump_share, m)?)?;
    m.add_function(wrap_pyfunction!(pump_sweep, m)?)?;
    m.add_function(wrap_pyfunction!(pump_distribute, m)?)?;
    m.add_function(wrap_pyfunction!(pump_collect, m)?)?;
    m.add_function(wrap_pyfunction!(pump_migrate, m)?)?;
    m.add_function(wrap_pyfunction!(pump_amm_quote, m)?)?;
    m.add_function(wrap_pyfunction!(pump_amm_fee_bps, m)?)?;
    m.add_function(wrap_pyfunction!(pump_curve_fee_bps, m)?)?;
    m.add_function(wrap_pyfunction!(pump_amm_trade, m)?)?;
    m.add_function(wrap_pyfunction!(pump_amm_deposit_quote, m)?)?;
    m.add_function(wrap_pyfunction!(pump_amm_withdraw_quote, m)?)?;
    m.add_function(wrap_pyfunction!(pump_amm_liquidity, m)?)?;
    Ok(())
}
