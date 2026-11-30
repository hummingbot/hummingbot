//! Meteora DLMM for Python (`meteora_dlmm` crate). Accounts cross as
//! `[(address, owner, data)]`, every one the caller read; an address that is
//! not there was not found. Builds cross as steps: `[(instructions,
//! compute_units)]`, one per transaction, in order.

use std::str::FromStr;

use anchor_lang::prelude::Pubkey;
use anchor_lang::solana_program::instruction::Instruction;
use anchor_lang::Discriminator;
use condor_tx_core::{guard, Error, Result};
use meteora_dlmm::bitmap::{
    bin_array_indexes_bounded, bin_array_indexes_coverage, bin_array_key, bin_arrays_for_swap,
    bitmap_extension_key,
};
use meteora_dlmm::build::{
    self, Deposit, HookAccounts, RewardAccounts, Step, SwapParams, Withdrawal,
};
use meteora_dlmm::dlmm::client::args;
use meteora_dlmm::position::{self, Position, PositionValue};
use meteora_dlmm::quote::{self, BinArrays};
use meteora_dlmm::spl;
use meteora_dlmm::state::{self, Account, Accounts, Clock, Pool};
use meteora_dlmm::strategy::Strategy;
use meteora_dlmm::token;
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::{raise, Ix};

type AccountTuple = (String, String, Vec<u8>);
/// A step's instructions, its compute units when it cannot be simulated yet,
/// and the raw X and Y it deposits (None: it deposits nothing).
type StepTuple = (Vec<Ix>, Option<u32>, Option<(u64, u64)>);
/// `(program id, [(discriminator, instruction name)])`.
type Declaration = (String, Vec<(Vec<u8>, String)>);

fn run<T>(function: &'static str, f: impl FnOnce() -> Result<T>) -> PyResult<T> {
    guard("meteora_dlmm", function, f).map_err(raise)
}

fn key(text: &str, what: &str) -> Result<Pubkey> {
    Pubkey::from_str(text)
        .map_err(|e| Error::new(format!("{what} {text:?} is not an address: {e}")))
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

fn steps_to_py(steps: Vec<Step>) -> Vec<StepTuple> {
    steps
        .into_iter()
        .map(|s| {
            (
                s.instructions.into_iter().map(ix_to_py).collect(),
                s.compute_units,
                s.deposit,
            )
        })
        .collect()
}

fn clock(accounts: &Accounts) -> Result<Clock> {
    let sysvar = key(
        "SysvarC1ock11111111111111111111111111111111",
        "the Clock sysvar",
    )?;
    state::clock(&accounts.need(&sysvar, "the Clock sysvar")?.data)
}

/// The transfer-hook accounts of the pool's two mints.
fn hooks(pool: &Pool, read: &Accounts) -> Result<HookAccounts> {
    let data = read.data();
    Ok(HookAccounts {
        x: token::transfer_hook_accounts(&pool.lb_pair.token_x_mint, &pool.mint_x, &data)?,
        y: token::transfer_hook_accounts(&pool.lb_pair.token_y_mint, &pool.mint_y, &data)?,
    })
}

fn bin_arrays_read(read: &Accounts, pair: &Pubkey, lower: i32, upper: i32) -> Result<BinArrays> {
    let mut arrays = BinArrays::new();
    for index in bin_array_indexes_coverage(lower, upper) {
        if let Some(found) = state::bin_array(read, pair, index.into())? {
            arrays.insert(index, found);
        }
    }
    Ok(arrays)
}

fn strategy(index: u8) -> Result<Strategy> {
    Strategy::from_index(index)
}

/// `(program id, [(discriminator, instruction name)])`: what the adapter declares.
#[pyfunction]
fn meteora_dlmm_declaration() -> PyResult<Declaration> {
    run("declaration", || {
        let named: Vec<(Vec<u8>, String)> = vec![
            (args::Swap2::DISCRIMINATOR.to_vec(), "swap2".into()),
            (
                args::SwapExactOut2::DISCRIMINATOR.to_vec(),
                "swap_exact_out2".into(),
            ),
            (
                args::InitializePosition::DISCRIMINATOR.to_vec(),
                "initialize_position".into(),
            ),
            (
                args::InitializeBinArray::DISCRIMINATOR.to_vec(),
                "initialize_bin_array".into(),
            ),
            (
                args::InitializeBinArrayBitmapExtension::DISCRIMINATOR.to_vec(),
                "initialize_bin_array_bitmap_extension".into(),
            ),
            (
                args::AddLiquidityByStrategy2::DISCRIMINATOR.to_vec(),
                "add_liquidity_by_strategy2".into(),
            ),
            (
                args::RebalanceLiquidity::DISCRIMINATOR.to_vec(),
                "rebalance_liquidity".into(),
            ),
            (
                args::RemoveLiquidityByRange2::DISCRIMINATOR.to_vec(),
                "remove_liquidity_by_range2".into(),
            ),
            (args::ClaimFee2::DISCRIMINATOR.to_vec(), "claim_fee2".into()),
            (
                args::ClaimReward2::DISCRIMINATOR.to_vec(),
                "claim_reward2".into(),
            ),
            (
                args::ClosePositionIfEmpty::DISCRIMINATOR.to_vec(),
                "close_position_if_empty".into(),
            ),
        ];
        Ok((meteora_dlmm::PROGRAM_ID.to_string(), named))
    })
}

/// A pool (lb pair) account decoded: what the adapter reads next and prices by.
#[pyfunction]
fn meteora_dlmm_pool<'py>(
    py: Python<'py>,
    pair: &str,
    owner: &str,
    data: Vec<u8>,
) -> PyResult<Bound<'py, PyDict>> {
    let (pair_key, lb) = run("pool", || {
        let pair_key = key(pair, "pool")?;
        let lb = state::decode::<meteora_dlmm::dlmm::accounts::LbPair>(
            &Account {
                owner: key(owner, "the pool's owner")?,
                data,
            },
            &pair_key,
            "pool (lb pair)",
        )?;
        Ok((pair_key, lb))
    })?;
    let out = PyDict::new(py);
    out.set_item("token_x_mint", lb.token_x_mint.to_string())?;
    out.set_item("token_y_mint", lb.token_y_mint.to_string())?;
    out.set_item("reserve_x", lb.reserve_x.to_string())?;
    out.set_item("reserve_y", lb.reserve_y.to_string())?;
    out.set_item("oracle", lb.oracle.to_string())?;
    out.set_item("bin_step", lb.bin_step)?;
    out.set_item("active_id", lb.active_id)?;
    out.set_item("status", lb.status)?;
    out.set_item("pair_type", lb.pair_type)?;
    out.set_item("base_factor", lb.parameters.base_factor)?;
    out.set_item("base_fee_power_factor", lb.parameters.base_fee_power_factor)?;
    out.set_item("protocol_share", lb.parameters.protocol_share)?;
    out.set_item(
        "reward_mints",
        lb.reward_infos
            .iter()
            .map(|r| (r.mint != Pubkey::default()).then(|| r.mint.to_string()))
            .collect::<Vec<_>>(),
    )?;
    out.set_item(
        "bitmap_extension",
        bitmap_extension_key(&pair_key).to_string(),
    )?;
    Ok(out)
}

/// A pool's fee rate at `now` (unix seconds), as the SDK's `getDynamicFee`
/// reads it: `(base, variable, total)` numerators over 1e9, the total capped
/// at 10%.
#[pyfunction]
fn meteora_dlmm_fee_rate(
    pair: &str,
    owner: &str,
    data: Vec<u8>,
    now: f64,
) -> PyResult<(u64, u64, u64)> {
    run("fee_rate", || {
        let pair_key = key(pair, "pool")?;
        let lb = state::decode::<meteora_dlmm::dlmm::accounts::LbPair>(
            &Account {
                owner: key(owner, "the pool's owner")?,
                data,
            },
            &pair_key,
            "pool (lb pair)",
        )?;
        let rate = meteora_dlmm::math::fee_rate(
            lb.active_id,
            lb.bin_step,
            &lb.parameters,
            &lb.v_parameters,
            now,
        )?;
        Ok((rate.base, rate.variable, rate.total))
    })
}

/// What each bin from `lower` to `upper` holds: `[(bin id, amount_x,
/// amount_y)]`, raw, from the bin arrays among `read`.
#[pyfunction]
fn meteora_dlmm_bins(
    pair: &str,
    read: Vec<AccountTuple>,
    lower: i32,
    upper: i32,
) -> PyResult<Vec<(i32, u64, u64)>> {
    run("bins", || {
        state::bins(&accounts(read)?, &key(pair, "pool")?, lower, upper)
    })
}

/// Up to `count` bin arrays a swap from the active bin would cross, nearest
/// first (the pool, and its bitmap extension if it has one, among `read`).
#[pyfunction]
fn meteora_dlmm_swap_bin_arrays(
    pair: &str,
    read: Vec<AccountTuple>,
    swap_for_y: bool,
    count: usize,
) -> PyResult<Vec<String>> {
    run("swap_bin_arrays", || {
        let pair = key(pair, "pool")?;
        let read = accounts(read)?;
        let lb = state::lb_pair(&read, &pair)?;
        let ext = state::bitmap_extension(&read, &pair)?;
        Ok(
            bin_arrays_for_swap(&pair, &lb, ext.as_ref(), swap_for_y, count)?
                .into_iter()
                .map(|k| k.to_string())
                .collect(),
        )
    })
}

/// A swap quote: `(amount_in, amount_out, threshold, fee, protocol_fee,
/// [bin arrays], start_bin_id, end_bin_id)`. `now` is seconds since the epoch.
#[pyfunction]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
fn meteora_dlmm_quote(
    pair: &str,
    read: Vec<AccountTuple>,
    swap_for_y: bool,
    exact_out: bool,
    amount: u64,
    slippage_bps: u64,
    now: f64,
    epoch: u64,
) -> PyResult<(u64, u64, u64, u64, u64, Vec<String>, i32, i32)> {
    run("quote", || {
        let pair = key(pair, "pool")?;
        let read = accounts(read)?;
        let pool = Pool::read(&read, &pair)?;
        let ext = state::bitmap_extension(&read, &pair)?;
        let mut arrays = BinArrays::new();
        for (index, _) in all_bin_arrays(&read, &pair)? {
            if let Some(found) = state::bin_array(&read, &pair, index)? {
                arrays.insert(
                    i32::try_from(index)
                        .map_err(|_| Error::new("a bin array index is out of range"))?,
                    found,
                );
            }
        }
        let q = if exact_out {
            quote::exact_out(
                &pool,
                ext.as_ref(),
                &arrays,
                amount,
                swap_for_y,
                slippage_bps,
                now,
                epoch,
            )?
        } else {
            quote::exact_in(
                &pool,
                ext.as_ref(),
                &arrays,
                amount,
                swap_for_y,
                slippage_bps,
                now,
                epoch,
            )?
        };
        Ok((
            q.amount_in,
            q.amount_out,
            q.threshold,
            q.fee,
            q.protocol_fee,
            q.bin_arrays.iter().map(|k| k.to_string()).collect(),
            q.start_bin_id,
            q.end_bin_id,
        ))
    })
}

/// Every bin array of `pair` among `read`, by index.
fn all_bin_arrays(read: &Accounts, pair: &Pubkey) -> Result<Vec<(i64, Pubkey)>> {
    let mut found = Vec::new();
    for (address, account) in read.iter() {
        if account.owner == meteora_dlmm::PROGRAM_ID
            && account
                .data
                .starts_with(meteora_dlmm::dlmm::accounts::BinArray::DISCRIMINATOR)
        {
            let array: meteora_dlmm::dlmm::accounts::BinArray =
                state::decode(account, address, "bin array")?;
            if array.lb_pair == *pair && bin_array_key(pair, array.index) == *address {
                found.push((array.index, *address));
            }
        }
    }
    Ok(found)
}

/// A swap's instructions: one transaction.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn meteora_dlmm_swap(
    pair: &str,
    read: Vec<AccountTuple>,
    user: &str,
    swap_for_y: bool,
    exact_out: bool,
    amount: u64,
    threshold: u64,
    bin_arrays: Vec<String>,
) -> PyResult<Vec<Ix>> {
    run("swap", || {
        let pair = key(pair, "pool")?;
        let user = key(user, "user")?;
        let read = accounts(read)?;
        let pool = Pool::read(&read, &pair)?;
        let (in_mint, out_mint, in_program, out_program) = if swap_for_y {
            (
                pool.lb_pair.token_x_mint,
                pool.lb_pair.token_y_mint,
                pool.program_x,
                pool.program_y,
            )
        } else {
            (
                pool.lb_pair.token_y_mint,
                pool.lb_pair.token_x_mint,
                pool.program_y,
                pool.program_x,
            )
        };
        let params = SwapParams {
            user,
            swap_for_y,
            exact_out,
            amount,
            threshold,
            bin_arrays: bin_arrays
                .iter()
                .map(|k| key(k, "a bin array"))
                .collect::<Result<_>>()?,
            user_token_in_exists: read.exists(&spl::ata(&user, &in_mint, &in_program)),
            user_token_out_exists: read.exists(&spl::ata(&user, &out_mint, &out_program)),
            has_bitmap_extension: read.exists(&bitmap_extension_key(&pair)),
            hooks: hooks(&pool, &read)?,
        };
        Ok(build::swap(&pool, &params)?
            .instructions
            .into_iter()
            .map(ix_to_py)
            .collect())
    })
}

/// The accounts the pool's (and its rewards') transfer hooks keep their extra
/// account metas in: read them before building.
#[pyfunction]
fn meteora_dlmm_hook_accounts(pair: &str, read: Vec<AccountTuple>) -> PyResult<Vec<String>> {
    run("hook_accounts", || {
        let pair = key(pair, "pool")?;
        let read = accounts(read)?;
        let lb = state::lb_pair(&read, &pair)?;
        let mut mints = vec![lb.token_x_mint, lb.token_y_mint];
        mints.extend(
            lb.reward_infos
                .iter()
                .map(|r| r.mint)
                .filter(|m| *m != Pubkey::default()),
        );
        let mut out = Vec::new();
        for mint in mints {
            let account = read.need(&mint, "mint")?;
            if let Some(program) = token::transfer_hook_program(account)? {
                out.push(token::extra_account_metas_address(&mint, &program).to_string());
            }
        }
        Ok(out)
    })
}

/// The bin arrays covering `[lower, upper]`.
#[pyfunction]
fn meteora_dlmm_bin_arrays(pair: &str, lower: i32, upper: i32) -> PyResult<Vec<String>> {
    run("bin_arrays", || {
        let pair = key(pair, "pool")?;
        Ok(bin_array_indexes_bounded(lower, upper)?
            .into_iter()
            .map(|i| bin_array_key(&pair, i.into()).to_string())
            .collect())
    })
}

/// A position account's pool, owner and range: `(pool, owner, lower, upper)`.
#[pyfunction]
fn meteora_dlmm_position_range(
    position: &str,
    owner: &str,
    data: Vec<u8>,
) -> PyResult<(String, String, i32, i32)> {
    run("position_range", || {
        let position = key(position, "position")?;
        let read = Accounts::new([(
            position,
            Account {
                owner: key(owner, "the position's owner")?,
                data,
            },
        )]);
        let p = Position::read(&read, &position)?;
        Ok((
            p.inner.lb_pair.to_string(),
            p.inner.owner.to_string(),
            p.lower_bin_id(),
            p.upper_bin_id(),
        ))
    })
}

fn position_value(read: &Accounts, position: &Pubkey) -> Result<(Pool, Position, PositionValue)> {
    let p = Position::read(read, position)?;
    let pool = Pool::read(read, &p.inner.lb_pair)?;
    let clock = clock(read)?;
    let arrays: Vec<(i32, meteora_dlmm::dlmm::accounts::BinArray)> =
        bin_arrays_read(read, &p.inner.lb_pair, p.lower_bin_id(), p.upper_bin_id())?
            .into_iter()
            .map(|(i, (_, a))| (i, a))
            .collect();
    let value = position::value(&p, &pool.lb_pair, &arrays, &clock)?;
    Ok((pool, p, value))
}

/// A position valued: `(lower, upper, owner, x, y, fee_x, fee_y, [reward0,
/// reward1], [(bin_id, x, y, fee_x, fee_y, liquidity)])`, amounts raw, before
/// any Token-2022 transfer fee (as the SDK's `totalXAmount` and `feeX`).
#[pyfunction]
#[allow(clippy::type_complexity)]
fn meteora_dlmm_position(
    position: &str,
    read: Vec<AccountTuple>,
) -> PyResult<(
    i32,
    i32,
    String,
    u64,
    u64,
    u64,
    u64,
    [u64; 2],
    Vec<(i32, u64, u64, u64, u64, u128)>,
)> {
    run("position", || {
        let position = key(position, "position")?;
        let read = accounts(read)?;
        let (_, _, v) = position_value(&read, &position)?;
        Ok((
            v.lower_bin_id,
            v.upper_bin_id,
            v.owner.to_string(),
            v.total_x,
            v.total_y,
            v.fee_x,
            v.fee_y,
            v.rewards,
            v.bins
                .iter()
                .map(|b| {
                    (
                        b.bin_id,
                        b.amount_x,
                        b.amount_y,
                        b.fee_x,
                        b.fee_y,
                        b.position_liquidity,
                    )
                })
                .collect(),
        ))
    })
}

#[allow(clippy::too_many_arguments)]
fn deposit(
    pool: &Pool,
    read: &Accounts,
    owner: Pubkey,
    position: Pubkey,
    range: (i32, i32),
    amounts: (u64, u64),
    strategy_index: u8,
    slippage_bps: Option<u64>,
) -> Result<Deposit> {
    let lb = &pool.lb_pair;
    let existing = bin_array_indexes_coverage(range.0, range.1)
        .into_iter()
        .map(i64::from)
        .filter(|i| read.exists(&bin_array_key(&pool.key, *i)))
        .collect();
    Ok(Deposit {
        owner,
        position,
        min_bin_id: range.0,
        max_bin_id: range.1,
        amount_x: amounts.0,
        amount_y: amounts.1,
        strategy: strategy(strategy_index)?,
        slippage_bps,
        hooks: hooks(pool, read)?,
        has_bitmap_extension: read.exists(&bitmap_extension_key(&pool.key)),
        existing_bin_arrays: existing,
        user_token_x_exists: read.exists(&spl::ata(&owner, &lb.token_x_mint, &pool.program_x)),
        user_token_y_exists: read.exists(&spl::ata(&owner, &lb.token_y_mint, &pool.program_y)),
        epoch: clock(read)?.epoch,
    })
}

/// Open `[min_bin_id, max_bin_id]` at `positions` (new keypairs'
/// addresses): up to 70 bins, one position in one transaction; wider, one
/// position per bin array the range covers, each created and funded in its
/// own transaction, none needing another (`positions`: one per bin array).
/// `chunked` forces one
/// position created on its own and then funded 70 bins per transaction, each
/// needing the one before (`positions`: one), for a range whose transactions
/// do not fit otherwise.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn meteora_dlmm_open(
    pair: &str,
    read: Vec<AccountTuple>,
    owner: &str,
    positions: Vec<String>,
    min_bin_id: i32,
    max_bin_id: i32,
    amount_x: u64,
    amount_y: u64,
    strategy_index: u8,
    slippage_bps: Option<u64>,
    chunked: bool,
) -> PyResult<Vec<StepTuple>> {
    run("open", || {
        let pair = key(pair, "pool")?;
        let read = accounts(read)?;
        let pool = Pool::read(&read, &pair)?;
        let keys = positions
            .iter()
            .map(|p| key(p, "position"))
            .collect::<Result<Vec<_>>>()?;
        let first = *keys
            .first()
            .ok_or_else(|| Error::new("an open names its position"))?;
        let d = deposit(
            &pool,
            &read,
            key(owner, "owner")?,
            first,
            (min_bin_id, max_bin_id),
            (amount_x, amount_y),
            strategy_index,
            slippage_bps,
        )?;
        let wide = max_bin_id - min_bin_id + 1 > meteora_dlmm::DEFAULT_BIN_PER_POSITION;
        if (!wide || chunked) && keys.len() != 1 {
            return Err(Error::new(format!(
                "this open is one position, not {}",
                keys.len()
            )));
        }
        let steps = if chunked {
            build::open_chunked(&pool, &d)?
        } else if wide {
            build::open_positions(&pool, &d, &keys)?
        } else {
            vec![build::open_single(&pool, &d)?]
        };
        Ok(steps_to_py(steps))
    })
}

/// Add to a position over its whole range, cut at its bin arrays: whole bin
/// arrays share a transaction up to `bins_per_transaction` bins.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn meteora_dlmm_add(
    position: &str,
    read: Vec<AccountTuple>,
    owner: &str,
    amount_x: u64,
    amount_y: u64,
    strategy_index: u8,
    slippage_bps: Option<u64>,
    bins_per_transaction: i32,
) -> PyResult<Vec<StepTuple>> {
    run("add", || {
        let position = key(position, "position")?;
        let read = accounts(read)?;
        let p = Position::read(&read, &position)?;
        let pool = Pool::read(&read, &p.inner.lb_pair)?;
        let d = deposit(
            &pool,
            &read,
            key(owner, "owner")?,
            position,
            (p.lower_bin_id(), p.upper_bin_id()),
            (amount_x, amount_y),
            strategy_index,
            slippage_bps,
        )?;
        Ok(steps_to_py(build::add(&pool, &d, bins_per_transaction)?))
    })
}

fn withdrawal(read: &Accounts, position: &Pubkey, owner: &str) -> Result<(Pool, Withdrawal)> {
    let (pool, _, value) = position_value(read, position)?;
    let data = read.data();
    let mut rewards = Vec::new();
    for info in pool.lb_pair.reward_infos.iter() {
        if info.mint == Pubkey::default() {
            rewards.push(None);
            continue;
        }
        let mint = read.need(&info.mint, "reward mint")?;
        rewards.push(Some(RewardAccounts {
            program: mint.owner,
            hooks: token::transfer_hook_accounts(&info.mint, mint, &data)?,
        }));
    }
    let hooks = hooks(&pool, read)?;
    Ok((
        pool.clone(),
        Withdrawal {
            owner: key(owner, "owner")?,
            position: *position,
            value,
            has_bitmap_extension: read.exists(&bitmap_extension_key(&pool.key)),
            hooks,
            rewards,
        },
    ))
}

/// Remove `bps` of the position's liquidity, one instruction per 70 bins, up
/// to `bins_per_transaction` bins in each transaction.
#[pyfunction]
fn meteora_dlmm_remove(
    position: &str,
    read: Vec<AccountTuple>,
    owner: &str,
    bps: u16,
    bins_per_transaction: i32,
) -> PyResult<Vec<StepTuple>> {
    run("remove", || {
        let position = key(position, "position")?;
        let read = accounts(read)?;
        let (pool, w) = withdrawal(&read, &position, owner)?;
        Ok(steps_to_py(build::remove(
            &pool,
            &w,
            bps,
            false,
            bins_per_transaction,
        )?))
    })
}

/// Claim the position's swap fees, one instruction per 70 bins, up to
/// `bins_per_transaction` bins in each transaction.
#[pyfunction]
fn meteora_dlmm_collect(
    position: &str,
    read: Vec<AccountTuple>,
    owner: &str,
    bins_per_transaction: i32,
) -> PyResult<Vec<StepTuple>> {
    run("collect", || {
        let position = key(position, "position")?;
        let read = accounts(read)?;
        let (pool, w) = withdrawal(&read, &position, owner)?;
        Ok(steps_to_py(build::collect(
            &pool,
            &w,
            bins_per_transaction,
        )?))
    })
}

/// Close the position: withdraw everything with fees and rewards, then close;
/// one instruction of each per 70 bins, up to `bins_per_transaction` bins in
/// each transaction.
#[pyfunction]
fn meteora_dlmm_close(
    position: &str,
    read: Vec<AccountTuple>,
    owner: &str,
    bins_per_transaction: i32,
) -> PyResult<Vec<StepTuple>> {
    run("close", || {
        let position = key(position, "position")?;
        let read = accounts(read)?;
        let (pool, w) = withdrawal(&read, &position, owner)?;
        Ok(steps_to_py(build::close(&pool, &w, bins_per_transaction)?))
    })
}

/// A strategy's deposit, bin by bin: `[(bin_id, x, y)]`.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn meteora_dlmm_distribution(
    pair: &str,
    read: Vec<AccountTuple>,
    strategy_index: u8,
    amount_x: u64,
    amount_y: u64,
    min_bin_id: i32,
    max_bin_id: i32,
) -> PyResult<Vec<(i64, u64, u64)>> {
    run("distribution", || {
        let pair = key(pair, "pool")?;
        let read = accounts(read)?;
        let pool = Pool::read(&read, &pair)?;
        build::distribution(
            &pool,
            strategy(strategy_index)?,
            amount_x,
            amount_y,
            min_bin_id,
            max_bin_id,
        )
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(meteora_dlmm_declaration, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_pool, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_fee_rate, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_swap_bin_arrays, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_bins, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_quote, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_swap, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_hook_accounts, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_bin_arrays, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_position_range, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_position, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_open, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_add, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_remove, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_collect, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_close, m)?)?;
    m.add_function(wrap_pyfunction!(meteora_dlmm_distribution, m)?)?;
    Ok(())
}
