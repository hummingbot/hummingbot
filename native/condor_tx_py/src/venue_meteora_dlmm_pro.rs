//! Meteora DLMM Pro for Python (`meteora_dlmm_pro` crate). Accounts cross as
//! `[(address, owner, data)]`, every one the caller read; an address that is
//! not there was not found.

use std::str::FromStr;

use anchor_lang::prelude::Pubkey;
use anchor_lang::solana_program::instruction::Instruction;
use anchor_lang::Discriminator;
use condor_tx_core::{guard, Error, Result};
use meteora_dlmm::spl;
use meteora_dlmm_pro::commons::{derive_oracle, derive_tick_array_bitmap_extension};
use meteora_dlmm_pro::dlmm_pro::client::args;
use meteora_dlmm_pro::order;
use meteora_dlmm_pro::position::{self, Actor, RangeDeposit};
use meteora_dlmm_pro::state::{self, Account, Accounts, Pool};
use meteora_dlmm_pro::swap::{self, SwapParams};
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::{raise, Ix};

type AccountTuple = (String, String, Vec<u8>);
/// `(program id, [(discriminator, instruction name)])`.
type Declaration = (String, Vec<(Vec<u8>, String)>);

const CLOCK: &str = "SysvarC1ock11111111111111111111111111111111";

fn run<T>(function: &'static str, f: impl FnOnce() -> Result<T>) -> PyResult<T> {
    guard("meteora_dlmm_pro", function, f).map_err(raise)
}

fn key(text: &str, what: &str) -> Result<Pubkey> {
    Pubkey::from_str(text)
        .map_err(|e| Error::new(format!("{what} {text:?} is not an address: {e}")))
}

fn keys(texts: &[String], what: &str) -> Result<Vec<Pubkey>> {
    texts.iter().map(|k| key(k, what)).collect()
}

fn accounts(read: Vec<AccountTuple>) -> Result<Accounts> {
    read.into_iter()
        .map(|(address, owner, data)| {
            Ok((
                key(&address, "an account")?,
                Account {
                    owner: key(&owner, "an account's owner")?,
                    data,
                },
            ))
        })
        .collect::<Result<Vec<_>>>()
        .map(Accounts::new)
}

fn ix_to_py(ix: Instruction) -> Ix {
    (
        ix.program_id.to_string(),
        ix.accounts
            .into_iter()
            .map(|a| (a.pubkey.to_string(), a.is_signer, a.is_writable))
            .collect(),
        ix.data,
    )
}

/// `(program id, [(discriminator, instruction name)])`: what the adapter declares.
#[pyfunction]
fn meteora_dlmm_pro_declaration() -> PyResult<Declaration> {
    run("declaration", || {
        Ok((
            meteora_dlmm_pro::PROGRAM_ID.to_string(),
            vec![
                (args::Swap::DISCRIMINATOR.to_vec(), "swap".to_string()),
                (
                    args::InitializeTickArray::DISCRIMINATOR.to_vec(),
                    "initialize_tick_array".to_string(),
                ),
                (
                    args::OpenPosition::DISCRIMINATOR.to_vec(),
                    "open_position".to_string(),
                ),
                (
                    args::AddLiquidity::DISCRIMINATOR.to_vec(),
                    "add_liquidity".to_string(),
                ),
                (
                    args::RemoveLiquidityByBps::DISCRIMINATOR.to_vec(),
                    "remove_liquidity_by_bps".to_string(),
                ),
                (
                    args::RefreshFeesAndRewards::DISCRIMINATOR.to_vec(),
                    "refresh_fees_and_rewards".to_string(),
                ),
                (
                    args::ClaimFee::DISCRIMINATOR.to_vec(),
                    "claim_fee".to_string(),
                ),
                (
                    args::ClosePosition::DISCRIMINATOR.to_vec(),
                    "close_position".to_string(),
                ),
                (
                    args::ExpandPosition::DISCRIMINATOR.to_vec(),
                    "expand_position".to_string(),
                ),
                (
                    args::RemovePosition::DISCRIMINATOR.to_vec(),
                    "remove_position".to_string(),
                ),
                (
                    args::UpdatePositionDelegatePermission::DISCRIMINATOR.to_vec(),
                    "update_position_delegate_permission".to_string(),
                ),
                (
                    args::UpdateLimitOrderDelegatePermission::DISCRIMINATOR.to_vec(),
                    "update_limit_order_delegate_permission".to_string(),
                ),
                (
                    args::OpenLimitOrder::DISCRIMINATOR.to_vec(),
                    "open_limit_order".to_string(),
                ),
                (
                    args::CancelLimitOrder::DISCRIMINATOR.to_vec(),
                    "cancel_limit_order".to_string(),
                ),
                (
                    args::CloseLimitOrder::DISCRIMINATOR.to_vec(),
                    "close_limit_order".to_string(),
                ),
            ],
        ))
    })
}

/// A pool account decoded: what the adapter reads next and prices by.
/// `sqrt_price` is Q64.64 of token Y atoms per token X atom, as a string.
#[pyfunction]
fn meteora_dlmm_pro_pool<'py>(
    py: Python<'py>,
    pool: &str,
    owner: &str,
    data: Vec<u8>,
) -> PyResult<Bound<'py, PyDict>> {
    let (pool_key, decoded) = run("pool", || {
        let pool_key = key(pool, "pool")?;
        let decoded = state::pool(
            &Account {
                owner: key(owner, "the pool's owner")?,
                data,
            },
            &pool_key,
        )?;
        Ok((pool_key, decoded))
    })?;
    let p = &decoded.pool;
    let out = PyDict::new(py);
    out.set_item("token_x_mint", p.token_x_mint.to_string())?;
    out.set_item("token_y_mint", p.token_y_mint.to_string())?;
    out.set_item("reserve_x", p.reserve_x.to_string())?;
    out.set_item("reserve_y", p.reserve_y.to_string())?;
    out.set_item("oracle", derive_oracle(pool_key).to_string())?;
    out.set_item("tick_current_id", p.tick_current_id)?;
    out.set_item("tick_spacing", p.tick_spacing)?;
    out.set_item("sqrt_price", p.sqrt_price.to_string())?;
    out.set_item("liquidity", p.liquidity.to_string())?;
    out.set_item("pool_status", p.pool_status)?;
    out.set_item("pool_type", p.pool_type)?;
    out.set_item("collect_fee_mode", p.collect_fee_mode)?;
    out.set_item("extensions", p.extensions)?;
    // The variable fee's state and its config: the surcharge follows the
    // volatility accumulator, decaying toward the reference.
    let dynamic = &p.fee_config.dynamic_fee;
    out.set_item(
        "volatility_accumulator",
        p.variable_fee.volatility_accumulator,
    )?;
    out.set_item("volatility_reference", p.variable_fee.volatility_reference)?;
    out.set_item(
        "max_volatility_accumulator",
        dynamic.max_volatility_accumulator,
    )?;
    out.set_item("variable_fee_control", dynamic.variable_fee_control)?;
    out.set_item("dynamic_fee_initialized", dynamic.initialized == 1)?;
    out.set_item("base_fee_mode", p.fee_config.base_fee.base_fee_mode)?;
    out.set_item("has_liquidity_mining", decoded.pool_reward.is_some())?;
    out.set_item("has_activation", decoded.pool_activation.is_some())?;
    out.set_item(
        "bitmap_extension",
        (p.is_bitmap_extension_initialized == 1)
            .then(|| derive_tick_array_bitmap_extension(pool_key).to_string()),
    )?;
    Ok(out)
}

/// The pool's trading fee now, over 1e9 (`clock`: the Clock sysvar's data).
#[pyfunction]
fn meteora_dlmm_pro_fee_rate(
    pool: &str,
    owner: &str,
    data: Vec<u8>,
    clock: Vec<u8>,
) -> PyResult<u64> {
    run("fee_rate", || {
        let decoded = state::pool(
            &Account {
                owner: key(owner, "the pool's owner")?,
                data,
            },
            &key(pool, "pool")?,
        )?;
        swap::fee_rate(&decoded, &state::clock(&clock)?)
    })
}

/// Up to `count` tick arrays a swap from the current tick would cross, in the
/// program's order (the pool, its mints, and its bitmap extension if it has
/// one, among `read`).
#[pyfunction]
fn meteora_dlmm_pro_swap_tick_arrays(
    pool: &str,
    read: Vec<AccountTuple>,
    swap_for_y: bool,
    count: usize,
) -> PyResult<Vec<String>> {
    run("swap_tick_arrays", || {
        let read = accounts(read)?;
        let pool = Pool::read(&read, &key(pool, "pool")?)?;
        Ok(swap::tick_arrays(&read, &pool, swap_for_y, count)?
            .into_iter()
            .map(|k| k.to_string())
            .collect())
    })
}

/// An exact-in swap quote across `tick_arrays` (the Clock sysvar among `read`):
/// consumed in, amount left unfilled, amount out before the output mint's
/// transfer fee, amount the user receives, LP fee, limit-order fee, protocol
/// fee, next sqrt price, next tick.
#[pyfunction]
#[allow(clippy::type_complexity)]
fn meteora_dlmm_pro_quote<'py>(
    py: Python<'py>,
    pool: &str,
    read: Vec<AccountTuple>,
    swap_for_y: bool,
    amount: u64,
    tick_arrays: Vec<String>,
    swapper: Option<String>,
) -> PyResult<Bound<'py, PyDict>> {
    let q = run("quote", || {
        let read = accounts(read)?;
        let pool = Pool::read(&read, &key(pool, "pool")?)?;
        let clock = state::clock(
            &read
                .need(&key(CLOCK, "the Clock sysvar")?, "the Clock sysvar")?
                .data,
        )?;
        let swapper = swapper.as_deref().map(|s| key(s, "swapper")).transpose()?;
        swap::quote(
            &read,
            &pool,
            &keys(&tick_arrays, "a tick array")?,
            amount,
            swap_for_y,
            swapper,
            &clock,
        )
    })?;
    let out = PyDict::new(py);
    out.set_item("consumed_in", q.consumed_in_amount)?;
    out.set_item("amount_left", q.amount_left)?;
    out.set_item("out_amount", q.out_amount)?;
    out.set_item("received", q.transfer_fee_excluded_out_amount)?;
    out.set_item("lp_fee", q.mm_fee)?;
    out.set_item("limit_order_fee", q.limit_order_fee)?;
    out.set_item("protocol_fee", q.protocol_fee)?;
    out.set_item("next_sqrt_price", q.next_sqrt_price.to_string())?;
    out.set_item("next_tick_id", q.next_tick_id)?;
    Ok(out)
}

/// An exact-in swap's instructions: one transaction.
#[pyfunction]
fn meteora_dlmm_pro_swap(
    pool: &str,
    read: Vec<AccountTuple>,
    user: &str,
    swap_for_y: bool,
    amount: u64,
    minimum_out: u64,
    tick_arrays: Vec<String>,
) -> PyResult<Vec<Ix>> {
    run("swap", || {
        let read = accounts(read)?;
        let user = key(user, "user")?;
        let pool = Pool::read(&read, &key(pool, "pool")?)?;
        let p = &pool.state.pool;
        let (in_mint, out_mint, in_program, out_program) = if swap_for_y {
            (
                p.token_x_mint,
                p.token_y_mint,
                pool.mint_x.owner,
                pool.mint_y.owner,
            )
        } else {
            (
                p.token_y_mint,
                p.token_x_mint,
                pool.mint_y.owner,
                pool.mint_x.owner,
            )
        };
        let params = SwapParams {
            user,
            swap_for_y,
            amount,
            minimum_out,
            tick_arrays: keys(&tick_arrays, "a tick array")?,
            user_token_in_exists: read.exists(&spl::ata(&user, &in_mint, &in_program)),
            user_token_out_exists: read.exists(&spl::ata(&user, &out_mint, &out_program)),
        };
        Ok(swap::build(&pool, &params)?
            .into_iter()
            .map(ix_to_py)
            .collect())
    })
}

// --- positions --------------------------------------------------------------

/// A build's instructions with the liquidity and raw X and Y its deposit takes.
type FundedTuple = (Vec<Ix>, Vec<(String, u64, u64)>);

fn ixs_to_py(ixs: Vec<Instruction>) -> Vec<Ix> {
    ixs.into_iter().map(ix_to_py).collect()
}

fn actor(owner: &str, signer: &str, nft_mint: &str) -> Result<Actor> {
    Ok(Actor {
        owner: key(owner, "owner")?,
        signer: key(signer, "signer")?,
        nft_mint: key(nft_mint, "the position's NFT mint")?,
    })
}

fn deposits_to_py(funded: position::Funded) -> Vec<(String, u64, u64)> {
    funded
        .into_iter()
        .map(|(l, x, y)| (l.to_string(), x, y))
        .collect()
}

fn ranges(list: Vec<(i32, i32, u64, u64)>) -> Vec<RangeDeposit> {
    list.into_iter()
        .map(|(lower, upper, cap_x, cap_y)| RangeDeposit {
            lower,
            upper,
            cap_x,
            cap_y,
        })
        .collect()
}

/// `(position array, the owner's NFT token account)` of a position's NFT mint.
#[pyfunction]
fn meteora_dlmm_pro_position_address(nft_mint: &str) -> PyResult<String> {
    run("position_address", || {
        Ok(position::address(&key(nft_mint, "NFT mint")?).to_string())
    })
}

/// The limit order account of an order's NFT mint.
#[pyfunction]
fn meteora_dlmm_pro_order_address(nft_mint: &str) -> PyResult<String> {
    run("order_address", || {
        Ok(order::address(&key(nft_mint, "NFT mint")?).to_string())
    })
}

/// The pool a position array account's data names.
#[pyfunction]
fn meteora_dlmm_pro_position_pool(data: Vec<u8>) -> PyResult<String> {
    run(
        "position_pool",
        || Ok(position::pool_of(&data)?.to_string()),
    )
}

/// The pool a limit order account's data names.
#[pyfunction]
fn meteora_dlmm_pro_order_pool(data: Vec<u8>) -> PyResult<String> {
    run("order_pool", || Ok(order::pool_of(&data)?.to_string()))
}

/// The tick arrays holding `tick_ids`, ascending (the pool and its mints among `read`).
#[pyfunction]
fn meteora_dlmm_pro_tick_arrays(
    pool: &str,
    read: Vec<AccountTuple>,
    tick_ids: Vec<i32>,
) -> PyResult<Vec<String>> {
    run("tick_arrays", || {
        let read = accounts(read)?;
        let pool = Pool::read(&read, &key(pool, "pool")?)?;
        Ok(position::tick_arrays(&pool, &tick_ids)?
            .into_iter()
            .map(|k| k.to_string())
            .collect())
    })
}

/// A position as it is now: its slots `(index, lower tick, upper tick,
/// liquidity, unlocked liquidity, raw X, raw Y)` and its claimable fees
/// (`None` unless its slots' tick arrays are among `read`).
#[pyfunction]
fn meteora_dlmm_pro_position<'py>(
    py: Python<'py>,
    pool: &str,
    read: Vec<AccountTuple>,
    nft_mint: &str,
) -> PyResult<Bound<'py, PyDict>> {
    let view = run("position", || {
        let read = accounts(read)?;
        let pool = Pool::read(&read, &key(pool, "pool")?)?;
        position::read(&read, &pool, &key(nft_mint, "NFT mint")?)
    })?;
    let out = PyDict::new(py);
    out.set_item("pool", view.pool.to_string())?;
    out.set_item("nft_mint", view.nft_mint.to_string())?;
    out.set_item("layout_version", view.layout_version)?;
    out.set_item("delegate_permission", view.delegate_permission)?;
    out.set_item("slot_count", view.slot_count)?;
    out.set_item(
        "slots",
        view.slots
            .iter()
            .map(|s| {
                (
                    s.index,
                    s.tick_lower_id,
                    s.tick_upper_id,
                    s.liquidity.to_string(),
                    s.unlocked_liquidity.to_string(),
                    s.amount_x,
                    s.amount_y,
                )
            })
            .collect::<Vec<_>>(),
    )?;
    out.set_item("fees", view.fees)?;
    Ok(out)
}

/// The liquidity raw caps fund in `[lower, upper)` now and the raw X and Y a
/// deposit of it takes.
#[pyfunction]
fn meteora_dlmm_pro_liquidity(
    pool: &str,
    read: Vec<AccountTuple>,
    lower: i32,
    upper: i32,
    cap_x: u64,
    cap_y: u64,
) -> PyResult<(String, u64, u64)> {
    run("liquidity", || {
        let read = accounts(read)?;
        let pool = Pool::read(&read, &key(pool, "pool")?)?;
        position::check_tick(&pool, "the lower tick", lower)?;
        position::check_tick(&pool, "the upper tick", upper)?;
        let (l, x, y) = position::liquidity_for(&pool, lower, upper, cap_x, cap_y)?;
        Ok((l.to_string(), x, y))
    })
}

/// Open a position of `ranges` `(lower tick, upper tick, raw cap X, raw cap
/// Y)` and deposit into each: one transaction, which the new `nft_mint`
/// signs. Answers the instructions and each range's `(liquidity, X, Y)`.
#[pyfunction]
fn meteora_dlmm_pro_open(
    pool: &str,
    read: Vec<AccountTuple>,
    owner: &str,
    nft_mint: &str,
    ranges_: Vec<(i32, i32, u64, u64)>,
    slippage_bps: u64,
) -> PyResult<FundedTuple> {
    run("open", || {
        let read = accounts(read)?;
        let pool = Pool::read(&read, &key(pool, "pool")?)?;
        let actor = actor(owner, owner, nft_mint)?;
        let (ixs, funded) = position::open(&read, &pool, &actor, &ranges(ranges_), slippage_bps)?;
        Ok((ixs_to_py(ixs), deposits_to_py(funded)))
    })
}

/// Deposit into existing slots `(slot index, raw cap X, raw cap Y)`. `signer`
/// is the owner or a delegate.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn meteora_dlmm_pro_deposit(
    pool: &str,
    read: Vec<AccountTuple>,
    owner: &str,
    signer: &str,
    nft_mint: &str,
    deposits: Vec<(usize, u64, u64)>,
    slippage_bps: u64,
) -> PyResult<FundedTuple> {
    run("deposit", || {
        let read = accounts(read)?;
        let pool = Pool::read(&read, &key(pool, "pool")?)?;
        let actor = actor(owner, signer, nft_mint)?;
        let view = position::read(&read, &pool, &actor.nft_mint)?;
        let (ixs, funded) =
            position::deposit(&read, &pool, &view, &actor, &deposits, slippage_bps)?;
        Ok((ixs_to_py(ixs), deposits_to_py(funded)))
    })
}

/// Append `ranges` to a position and deposit into them: one transaction.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn meteora_dlmm_pro_expand(
    pool: &str,
    read: Vec<AccountTuple>,
    owner: &str,
    signer: &str,
    nft_mint: &str,
    ranges_: Vec<(i32, i32, u64, u64)>,
    slippage_bps: u64,
) -> PyResult<FundedTuple> {
    run("expand", || {
        let read = accounts(read)?;
        let pool = Pool::read(&read, &key(pool, "pool")?)?;
        let actor = actor(owner, signer, nft_mint)?;
        let view = position::read(&read, &pool, &actor.nft_mint)?;
        let (ixs, funded) =
            position::expand(&read, &pool, &view, &actor, &ranges(ranges_), slippage_bps)?;
        Ok((ixs_to_py(ixs), deposits_to_py(funded)))
    })
}

/// A position action, signed by `signer` (the owner or a delegate):
/// "remove" `bps` of `slots` (every slot when `None`), "collect" its fees,
/// "remove_ranges" (empty and delete `slots`), or "close" it (owner only).
#[pyfunction]
#[pyo3(signature = (pool, read, owner, signer, nft_mint, action, bps, slots=None))]
#[allow(clippy::too_many_arguments)]
fn meteora_dlmm_pro_position_action(
    pool: &str,
    read: Vec<AccountTuple>,
    owner: &str,
    signer: &str,
    nft_mint: &str,
    action: &str,
    bps: u16,
    slots: Option<Vec<usize>>,
) -> PyResult<Vec<Ix>> {
    run("position_action", || {
        let read = accounts(read)?;
        let pool = Pool::read(&read, &key(pool, "pool")?)?;
        let actor = actor(owner, signer, nft_mint)?;
        let view = position::read(&read, &pool, &actor.nft_mint)?;
        let ixs = match action {
            "remove" => position::remove(&read, &pool, &view, &actor, bps, slots.as_deref())?,
            "collect" => position::collect(&read, &pool, &view, &actor)?,
            "remove_ranges" => {
                let slots = slots.ok_or_else(|| Error::new("remove_ranges names its slots"))?;
                position::remove_ranges(&read, &pool, &view, &actor, &slots)?
            }
            "close" => position::close(&read, &pool, &view, &actor)?,
            other => {
                return Err(Error::new(format!(
                    "a position action is remove, collect, remove_ranges or close, not {other:?}"
                )))
            }
        };
        Ok(ixs_to_py(ixs))
    })
}

/// Approve `delegate` on a position's (or with `is_order`, a limit order's)
/// NFT account and set its permission bits; `None` revokes. The owner signs.
#[pyfunction]
fn meteora_dlmm_pro_set_delegate(
    owner: &str,
    nft_mint: &str,
    is_order: bool,
    delegate: Option<&str>,
    permission: u32,
) -> PyResult<Vec<Ix>> {
    run("set_delegate", || {
        let delegate = delegate.map(|d| key(d, "delegate")).transpose()?;
        Ok(ixs_to_py(position::set_delegate(
            &key(owner, "owner")?,
            &key(nft_mint, "NFT mint")?,
            is_order,
            delegate.as_ref(),
            permission,
        )?))
    })
}

// --- limit orders -----------------------------------------------------------

/// A limit order as its account holds it: `(pool, [(tick, is ask, raw amount placed)])`.
#[pyfunction]
#[allow(clippy::type_complexity)]
fn meteora_dlmm_pro_order(
    read: Vec<AccountTuple>,
    nft_mint: &str,
) -> PyResult<(String, Vec<(i32, bool, u64)>)> {
    run("order", || {
        let view = order::read(&accounts(read)?, &key(nft_mint, "NFT mint")?)?;
        Ok((
            view.pool.to_string(),
            view.legs
                .iter()
                .map(|l| (l.tick_id, l.is_ask, l.amount))
                .collect(),
        ))
    })
}

/// Place a limit order: one transaction, which the new `nft_mint` signs.
#[pyfunction]
fn meteora_dlmm_pro_order_open(
    pool: &str,
    read: Vec<AccountTuple>,
    owner: &str,
    nft_mint: &str,
    is_ask: bool,
    legs: Vec<(i32, u64)>,
) -> PyResult<Vec<Ix>> {
    run("order_open", || {
        let read = accounts(read)?;
        let pool = Pool::read(&read, &key(pool, "pool")?)?;
        let owner = key(owner, "owner")?;
        let p = &pool.state.pool;
        let (mint, program) = if is_ask {
            (p.token_x_mint, pool.mint_x.owner)
        } else {
            (p.token_y_mint, pool.mint_y.owner)
        };
        let exists = read.exists(&spl::ata(&owner, &mint, &program));
        Ok(ixs_to_py(order::open(
            &read,
            &pool,
            &owner,
            &key(nft_mint, "NFT mint")?,
            is_ask,
            &legs,
            exists,
        )?))
    })
}

/// Cancel every tick of a limit order and close it: one transaction.
#[pyfunction]
fn meteora_dlmm_pro_order_cancel(
    pool: &str,
    read: Vec<AccountTuple>,
    owner: &str,
    nft_mint: &str,
) -> PyResult<Vec<Ix>> {
    run("order_cancel", || {
        let read = accounts(read)?;
        let pool = Pool::read(&read, &key(pool, "pool")?)?;
        let owner = key(owner, "owner")?;
        let nft_mint = key(nft_mint, "NFT mint")?;
        let p = &pool.state.pool;
        let x_exists = read.exists(&spl::ata(&owner, &p.token_x_mint, &pool.mint_x.owner));
        let y_exists = read.exists(&spl::ata(&owner, &p.token_y_mint, &pool.mint_y.owner));
        let view = order::read(&read, &nft_mint)?;
        if view.pool != pool.key {
            return Err(Error::new(format!(
                "limit order {nft_mint} is in pool {}, not {}",
                view.pool, pool.key
            )));
        }
        Ok(ixs_to_py(order::cancel(
            &pool, &view, &owner, x_exists, y_exists,
        )?))
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_declaration, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_pool, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_fee_rate, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_swap_tick_arrays, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_quote, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_swap, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_position_address, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_order_address, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_position_pool, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_order_pool, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_tick_arrays, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_position, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_liquidity, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_open, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_position_action, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_deposit, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_expand, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_set_delegate, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_order, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_order_open, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pro_order_cancel, m)?)?;
    Ok(())
}
