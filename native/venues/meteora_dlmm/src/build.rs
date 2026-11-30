//! Ported from @meteora-ag/dlmm 1.7.5 (ISC, see LICENSE-THIRD-PARTY),
//! `dlmm/index.ts` (`swap`, `swapExactOut`,
//! `initializePositionAndAddLiquidityByStrategy`,
//! `initializeMultiplePositionAndAddLiquidityByStrategy`,
//! `addLiquidityByStrategyChunkable`, `removeLiquidity`, `claimSwapFee`,
//! `closePositionIfEmpty`) and `helpers/index.ts`
//! (`chunkDepositWithRebalanceEndpoint`): the instructions of every DLMM
//! action, in the SDK's order, grouped into the transactions it sends them in.
//!
//! Deliberate differences from the SDK: no compute-budget instructions (the
//! pipeline sizes each transaction; a chunk that cannot be simulated before
//! its predecessor lands carries the SDK's own estimate as `compute_units`);
//! the swap marks the bitmap extension writable, as the program's IDL says
//! (the SDK's 0.9.1 IDL does not); a remove, collect or close keeps the SDK's
//! instruction per 70 bins but puts as many in one transaction as the caller's
//! `bins_per_transaction` allows (Meteora's app claims 101 bins in one); an
//! add is cut at its bin arrays, not every 70 bins (`add`); and a close of
//! several transactions closes in a last one of its own, not in each (`close`).

use anchor_lang::prelude::pubkey;
use anchor_lang::prelude::{AccountMeta, Pubkey};
use anchor_lang::solana_program::instruction::Instruction;
use anchor_lang::{InstructionData, ToAccountMetas};
use condor_tx_core::{Error, Result};
use num_traits::Zero;

use crate::bitmap::{
    bin_array_indexes_coverage, bin_array_key, bin_array_lower_upper_bin_id,
    bin_array_metas_coverage, bin_id_to_bin_array_index, bitmap_extension_key, event_authority,
    is_overflow_default_bin_array_bitmap,
};
use crate::bn::{to_u64, Bn};
use crate::dlmm::client::{accounts, args};
use crate::dlmm::types::{
    AccountsType, AddLiquidityParams, LiquidityParameterByStrategy, RebalanceLiquidityParams,
    RemainingAccountsInfo, RemainingAccountsSlice, StrategyParameters, StrategyType,
};
use crate::position::PositionValue;
use crate::spl::{self, MEMO_PROGRAM_ID, NATIVE_MINT, SYSTEM_PROGRAM_ID};
use crate::state::Pool;
use crate::strategy::{
    amount_into_bins, bit_flag_and_magnitudes, build_parameters, reset_uninvolved,
    slippage_max_amount, Parameters, Strategy,
};
use crate::token::transfer_fee_included;
use crate::{
    DEFAULT_ADD_LIQUIDITY_CU, DEFAULT_BIN_PER_POSITION, DEFAULT_INIT_BIN_ARRAY_CU, MAX_CU,
    POSITION_MAX_LENGTH, PROGRAM_ID,
};

/// One transaction of a build: its instructions, the compute units it
/// needs when it cannot be simulated until an earlier one has landed, and
/// what it deposits.
#[derive(Debug, Clone, PartialEq)]
pub struct Step {
    pub instructions: Vec<Instruction>,
    pub compute_units: Option<u32>,
    /// The raw X and Y this transaction deposits into its position: what its
    /// platform fee is charged on. None for one that deposits nothing.
    pub deposit: Option<(u64, u64)>,
}

/// The accounts a mint's transfer hook needs, for token X and token Y.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct HookAccounts {
    pub x: Vec<AccountMeta>,
    pub y: Vec<AccountMeta>,
}

impl HookAccounts {
    /// `getPotentialToken2022IxDataAndAccounts(Liquidity)`: both slices, even
    /// empty ones, then the accounts.
    fn liquidity(&self) -> Result<(RemainingAccountsInfo, Vec<AccountMeta>)> {
        let length = |metas: &Vec<AccountMeta>| {
            u8::try_from(metas.len())
                .map_err(|_| Error::new("a transfer hook needs over 255 accounts"))
        };
        let info = RemainingAccountsInfo {
            slices: vec![
                RemainingAccountsSlice {
                    accounts_type: AccountsType::TransferHookX,
                    length: length(&self.x)?,
                },
                RemainingAccountsSlice {
                    accounts_type: AccountsType::TransferHookY,
                    length: length(&self.y)?,
                },
            ],
        };
        Ok((info, self.x.iter().chain(&self.y).cloned().collect()))
    }
}

/// The Rent sysvar.
const RENT_SYSVAR: Pubkey = pubkey!("SysvarRent111111111111111111111111111111111");

fn instruction(metas: Vec<AccountMeta>, remaining: Vec<AccountMeta>, data: Vec<u8>) -> Instruction {
    let mut accounts = metas;
    accounts.extend(remaining);
    Instruction {
        program_id: PROGRAM_ID,
        accounts,
        data,
    }
}

fn is_native(mint: &Pubkey) -> bool {
    *mint == NATIVE_MINT
}

// --- Swap -----------------------------------------------------------------

/// What a swap build needs besides the pool.
#[derive(Debug, Clone)]
pub struct SwapParams {
    pub user: Pubkey,
    pub swap_for_y: bool,
    pub exact_out: bool,
    /// Exact in: the amount in. Exact out: the amount out.
    pub amount: u64,
    /// Exact in: the minimum out. Exact out: the most in.
    pub threshold: u64,
    pub bin_arrays: Vec<Pubkey>,
    /// Whether the user's input and output token accounts exist.
    pub user_token_in_exists: bool,
    pub user_token_out_exists: bool,
    pub has_bitmap_extension: bool,
    pub hooks: HookAccounts,
}

/// `swap` / `swapExactOut`: one transaction.
pub fn swap(pool: &Pool, p: &SwapParams) -> Result<Step> {
    let lb = &pool.lb_pair;
    let (in_mint, out_mint, in_program, out_program) = if p.swap_for_y {
        (
            lb.token_x_mint,
            lb.token_y_mint,
            pool.program_x,
            pool.program_y,
        )
    } else {
        (
            lb.token_y_mint,
            lb.token_x_mint,
            pool.program_y,
            pool.program_x,
        )
    };
    let user_token_in = spl::ata(&p.user, &in_mint, &in_program);
    let user_token_out = spl::ata(&p.user, &out_mint, &out_program);
    let mut pre = Vec::new();
    let mut post = Vec::new();
    if !p.user_token_in_exists {
        pre.push(spl::create_ata_idempotent(
            &p.user,
            &p.user,
            &in_mint,
            &in_program,
        ));
    }
    if !p.user_token_out_exists {
        pre.push(spl::create_ata_idempotent(
            &p.user,
            &p.user,
            &out_mint,
            &out_program,
        ));
    }
    if is_native(&in_mint) {
        let wrapped = if p.exact_out { p.threshold } else { p.amount };
        pre.extend(spl::wrap_sol(&p.user, &user_token_in, wrapped));
        post.push(spl::unwrap_sol(&p.user));
    }
    if is_native(&out_mint) {
        post.push(spl::unwrap_sol(&p.user));
    }
    let (info, hook_metas) = p.hooks.liquidity()?;
    let bin_arrays: Vec<AccountMeta> = p
        .bin_arrays
        .iter()
        .map(|k| AccountMeta::new(*k, false))
        .collect();
    let remaining: Vec<AccountMeta> = hook_metas.into_iter().chain(bin_arrays).collect();
    let bitmap = p
        .has_bitmap_extension
        .then(|| bitmap_extension_key(&pool.key));
    let swap_ix = if p.exact_out {
        let metas = accounts::SwapExactOut2 {
            lb_pair: pool.key,
            bin_array_bitmap_extension: bitmap,
            reserve_x: lb.reserve_x,
            reserve_y: lb.reserve_y,
            user_token_in,
            user_token_out,
            token_x_mint: lb.token_x_mint,
            token_y_mint: lb.token_y_mint,
            oracle: lb.oracle,
            host_fee_in: None,
            user: p.user,
            token_x_program: pool.program_x,
            token_y_program: pool.program_y,
            memo_program: MEMO_PROGRAM_ID,
            event_authority: event_authority(),
            program: PROGRAM_ID,
        }
        .to_account_metas(None);
        let data = args::SwapExactOut2 {
            max_in_amount: p.threshold,
            out_amount: p.amount,
            remaining_accounts_info: info,
        }
        .data();
        instruction(metas, remaining, data)
    } else {
        let metas = accounts::Swap2 {
            lb_pair: pool.key,
            bin_array_bitmap_extension: bitmap,
            reserve_x: lb.reserve_x,
            reserve_y: lb.reserve_y,
            user_token_in,
            user_token_out,
            token_x_mint: lb.token_x_mint,
            token_y_mint: lb.token_y_mint,
            oracle: lb.oracle,
            host_fee_in: None,
            user: p.user,
            token_x_program: pool.program_x,
            token_y_program: pool.program_y,
            memo_program: MEMO_PROGRAM_ID,
            event_authority: event_authority(),
            program: PROGRAM_ID,
        }
        .to_account_metas(None);
        let data = args::Swap2 {
            amount_in: p.amount,
            min_amount_out: p.threshold,
            remaining_accounts_info: info,
        }
        .data();
        instruction(metas, remaining, data)
    };
    let mut instructions = pre;
    instructions.push(swap_ix);
    instructions.extend(post);
    Ok(Step {
        instructions,
        compute_units: None,
        deposit: None,
    })
}

// --- Liquidity: shared pieces ---------------------------------------------

fn initialize_position(
    pool: &Pool,
    owner: &Pubkey,
    payer: &Pubkey,
    position: &Pubkey,
    lower_bin_id: i32,
    width: i32,
) -> Instruction {
    let metas = accounts::InitializePosition {
        payer: *payer,
        position: *position,
        lb_pair: pool.key,
        owner: *owner,
        system_program: SYSTEM_PROGRAM_ID,
        rent: RENT_SYSVAR,
        event_authority: event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    instruction(
        metas,
        vec![],
        args::InitializePosition {
            lower_bin_id,
            width,
        }
        .data(),
    )
}

fn initialize_bin_array(pool: &Pool, funder: &Pubkey, index: i64) -> Instruction {
    let metas = accounts::InitializeBinArray {
        lb_pair: pool.key,
        bin_array: bin_array_key(&pool.key, index),
        funder: *funder,
        system_program: SYSTEM_PROGRAM_ID,
    }
    .to_account_metas(None);
    instruction(metas, vec![], args::InitializeBinArray { index }.data())
}

fn initialize_bitmap_extension(pool: &Pool, funder: &Pubkey) -> Instruction {
    let metas = accounts::InitializeBinArrayBitmapExtension {
        lb_pair: pool.key,
        bin_array_bitmap_extension: bitmap_extension_key(&pool.key),
        funder: *funder,
        system_program: SYSTEM_PROGRAM_ID,
        rent: RENT_SYSVAR,
    }
    .to_account_metas(None);
    instruction(
        metas,
        vec![],
        args::InitializeBinArrayBitmapExtension {}.data(),
    )
}

fn strategy_type(strategy: Strategy) -> StrategyType {
    match strategy {
        Strategy::Spot => StrategyType::SpotImBalanced,
        Strategy::Curve => StrategyType::CurveImBalanced,
        Strategy::BidAsk => StrategyType::BidAskImBalanced,
    }
}

/// What an open or add deposits and how.
#[derive(Debug, Clone)]
pub struct Deposit {
    pub owner: Pubkey,
    pub position: Pubkey,
    pub min_bin_id: i32,
    pub max_bin_id: i32,
    pub amount_x: u64,
    pub amount_y: u64,
    pub strategy: Strategy,
    /// The caller's slippage in bps (a percent × 100), if any.
    pub slippage_bps: Option<u64>,
    pub hooks: HookAccounts,
    pub has_bitmap_extension: bool,
    /// Bin arrays of the range that already exist.
    pub existing_bin_arrays: Vec<i64>,
    /// Whether the owner's X and Y token accounts exist.
    pub user_token_x_exists: bool,
    pub user_token_y_exists: bool,
    pub epoch: u64,
}

fn slippage_pct(bps: Option<u64>) -> Option<f64> {
    // The slippage as a percent, a float as the SDK takes it.
    bps.map(|b| b as f64 / 100.0)
}

// --- Open, one transaction ------------------------------------------------

/// `initializePositionAndAddLiquidityByStrategy`: a position of at most 70
/// bins created and funded in one transaction.
pub fn open_single(pool: &Pool, d: &Deposit) -> Result<Step> {
    let lb = &pool.lb_pair;
    let width = d.max_bin_id - d.min_bin_id + 1;
    if width > DEFAULT_BIN_PER_POSITION {
        return Err(Error::new(format!(
            "a {width}-bin position is opened over several transactions, not one"
        )));
    }
    // The SDK's builder takes the percent × 100, in floating point.
    let max_active_bin_slippage = crate::strategy::max_active_bin_slippage(
        slippage_pct(d.slippage_bps).map(|p| p * 100.0),
        lb.bin_step,
    );
    let mut pre = vec![initialize_position(
        pool,
        &d.owner,
        &d.owner,
        &d.position,
        d.min_bin_id,
        width,
    )];
    for index in bin_array_indexes_coverage(d.min_bin_id, d.max_bin_id) {
        if !d.existing_bin_arrays.contains(&i64::from(index)) {
            pre.push(initialize_bin_array(pool, &d.owner, index.into()));
        }
    }
    let user_token_x = spl::ata(&d.owner, &lb.token_x_mint, &pool.program_x);
    let user_token_y = spl::ata(&d.owner, &lb.token_y_mint, &pool.program_y);
    if !d.user_token_x_exists {
        pre.push(spl::create_ata_idempotent(
            &d.owner,
            &d.owner,
            &lb.token_x_mint,
            &pool.program_x,
        ));
    }
    if !d.user_token_y_exists {
        pre.push(spl::create_ata_idempotent(
            &d.owner,
            &d.owner,
            &lb.token_y_mint,
            &pool.program_y,
        ));
    }
    if is_native(&lb.token_x_mint) && d.amount_x != 0 {
        pre.extend(spl::wrap_sol(&d.owner, &user_token_x, d.amount_x));
    }
    if is_native(&lb.token_y_mint) && d.amount_y != 0 {
        pre.extend(spl::wrap_sol(&d.owner, &user_token_y, d.amount_y));
    }
    let mut post = Vec::new();
    if is_native(&lb.token_x_mint) || is_native(&lb.token_y_mint) {
        post.push(spl::unwrap_sol(&d.owner));
    }
    let use_extension =
        is_overflow_default_bin_array_bitmap(bin_id_to_bin_array_index(d.min_bin_id))
            || is_overflow_default_bin_array_bitmap(bin_id_to_bin_array_index(d.max_bin_id));
    let metas = accounts::AddLiquidityByStrategy2 {
        position: d.position,
        lb_pair: pool.key,
        bin_array_bitmap_extension: use_extension.then(|| bitmap_extension_key(&pool.key)),
        user_token_x,
        user_token_y,
        reserve_x: lb.reserve_x,
        reserve_y: lb.reserve_y,
        token_x_mint: lb.token_x_mint,
        token_y_mint: lb.token_y_mint,
        sender: d.owner,
        token_x_program: pool.program_x,
        token_y_program: pool.program_y,
        event_authority: event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    let (info, hook_metas) = d.hooks.liquidity()?;
    let remaining: Vec<AccountMeta> = hook_metas
        .into_iter()
        .chain(bin_array_metas_coverage(
            d.min_bin_id,
            d.max_bin_id,
            &pool.key,
        ))
        .collect();
    let data = args::AddLiquidityByStrategy2 {
        liquidity_parameter: LiquidityParameterByStrategy {
            amount_x: d.amount_x,
            amount_y: d.amount_y,
            active_id: lb.active_id,
            max_active_bin_slippage: js_i32(max_active_bin_slippage, "the active-bin slippage")?,
            strategy_parameters: StrategyParameters {
                min_bin_id: d.min_bin_id,
                max_bin_id: d.max_bin_id,
                strategy_type: strategy_type(d.strategy),
                parameteres: [0u8; 64],
            },
        },
        remaining_accounts_info: info,
    }
    .data();
    let mut instructions = pre;
    instructions.push(instruction(metas, remaining, data));
    instructions.extend(post);
    Ok(Step {
        instructions,
        compute_units: None,
        deposit: Some((d.amount_x, d.amount_y)),
    })
}

fn js_i32(value: f64, what: &str) -> Result<i32> {
    if value.is_finite() && value >= f64::from(i32::MIN) && value <= f64::from(i32::MAX) {
        #[allow(clippy::cast_possible_truncation)]
        Ok(value as i32)
    } else {
        Err(Error::new(format!("{what} {value} does not fit an i32")))
    }
}

fn js_u16(value: f64, what: &str) -> Result<u16> {
    if value.is_finite() && value >= 0.0 && value <= f64::from(u16::MAX) {
        #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
        Ok(value as u16)
    } else {
        Err(Error::new(format!("{what} {value} does not fit a u16")))
    }
}

// --- Chunked deposit (rebalance endpoint) ---------------------------------

/// `chunkDepositWithRebalanceEndpoint`: a deposit into an existing (or just
/// created) position, one transaction per range of `ranges`. `estimate_units`:
/// give each chunk the SDK's compute estimate (a chunk that cannot be
/// simulated before the position exists).
fn chunk_deposit(
    pool: &Pool,
    d: &Deposit,
    parameters: &Parameters,
    ranges: Vec<(i32, i32)>,
    payer: &Pubkey,
    estimate_units: bool,
) -> Result<Vec<Step>> {
    let mut initialized: Vec<Pubkey> = Vec::new();
    let mut calculated_units: u32 = 0;
    let mut steps = Vec::new();
    for (chunk_min, chunk_max) in ranges {
        let (instructions, deposit) = deposit_chunk(
            pool,
            d,
            parameters,
            (chunk_min, chunk_max),
            &d.position,
            payer,
            &mut initialized,
            &mut calculated_units,
        )?;
        steps.push(Step {
            instructions,
            compute_units: estimate_units.then(|| calculated_units.min(MAX_CU)),
            deposit: Some(deposit),
        });
    }
    Ok(steps)
}

/// One chunk of `chunkDepositWithRebalanceEndpoint`: the bins `chunk` of the
/// deposit `parameters` into `position`, with the bin arrays (and bitmap
/// extension) it covers initialized first unless `initialized` already holds
/// them (the program's initializers succeed on an account that exists).
/// `calculated_units` gains the SDK's compute estimate for it. With the
/// instructions, the raw X and Y the chunk deposits.
#[allow(clippy::too_many_arguments)]
fn deposit_chunk(
    pool: &Pool,
    d: &Deposit,
    parameters: &Parameters,
    (chunk_min, chunk_max): (i32, i32),
    position: &Pubkey,
    payer: &Pubkey,
    initialized: &mut Vec<Pubkey>,
    calculated_units: &mut u32,
) -> Result<(Vec<Instruction>, (u64, u64))> {
    let lb = &pool.lb_pair;
    let active = i64::from(lb.active_id);
    let max_active_bin_slippage =
        crate::strategy::max_active_bin_slippage(slippage_pct(d.slippage_bps), lb.bin_step);
    let user_token_x = spl::ata(&d.owner, &lb.token_x_mint, &pool.program_x);
    let user_token_y = spl::ata(&d.owner, &lb.token_y_mint, &pool.program_y);
    let bitmap_key = bitmap_extension_key(&pool.key);
    let indexes = bin_array_indexes_coverage(chunk_min, chunk_max);
    let mut init_bitmap = Vec::new();
    if indexes
        .iter()
        .any(|i| is_overflow_default_bin_array_bitmap(*i))
    {
        init_bitmap.push(initialize_bitmap_extension(pool, payer));
        if !initialized.contains(&bitmap_key) {
            initialized.push(bitmap_key);
        }
    }
    let bin_array_keys: Vec<Pubkey> = indexes
        .iter()
        .map(|i| bin_array_key(&pool.key, (*i).into()))
        .collect();
    let mut init_arrays = Vec::new();
    for (index, key) in indexes.iter().zip(&bin_array_keys) {
        if !initialized.contains(key) {
            init_arrays.push(initialize_bin_array(pool, payer, (*index).into()));
            initialized.push(*key);
            *calculated_units = calculated_units.saturating_add(DEFAULT_INIT_BIN_ARRAY_CU);
        }
    }
    let min_delta = i64::from(chunk_min) - active;
    let max_delta = i64::from(chunk_max) - active;
    let chunk_parameters = reset_uninvolved(min_delta, max_delta, false, parameters);
    let (bit_flag, [x0, y0, delta_x, delta_y]) = bit_flag_and_magnitudes(&chunk_parameters)?;
    let bins = amount_into_bins(
        active,
        min_delta,
        max_delta,
        &chunk_parameters.delta_x,
        &chunk_parameters.delta_y,
        &chunk_parameters.x0,
        &chunk_parameters.y0,
        lb.bin_step,
        false,
    );
    let total_x: Bn = bins.iter().map(|b| &b.amount_x).sum();
    let total_y: Bn = bins.iter().map(|b| &b.amount_y).sum();
    let max_x = transfer_fee_included(&total_x, &pool.mint_x, d.epoch)?;
    let max_y = transfer_fee_included(&total_y, &pool.mint_y, d.epoch)?;
    let slippage = d.slippage_bps.unwrap_or(0);
    let add = AddLiquidityParams {
        min_delta_id: i32::try_from(min_delta)
            .map_err(|_| Error::new("a chunk is out of range"))?,
        max_delta_id: i32::try_from(max_delta)
            .map_err(|_| Error::new("a chunk is out of range"))?,
        x0,
        y0,
        delta_x,
        delta_y,
        bit_flag,
        favor_x_in_active_id: false,
        padding: [0u8; 16],
    };
    let params = RebalanceLiquidityParams {
        active_id: lb.active_id,
        max_active_bin_slippage: js_u16(max_active_bin_slippage, "the active-bin slippage")?,
        should_claim_fee: false,
        should_claim_reward: false,
        min_withdraw_x_amount: 0,
        max_deposit_x_amount: slippage_max_amount(&max_x, slippage)?,
        min_withdraw_y_amount: 0,
        max_deposit_y_amount: slippage_max_amount(&max_y, slippage)?,
        shrink_mode: 0,
        padding: [0u8; 31],
        removes: vec![],
        adds: vec![add],
    };
    let metas = accounts::RebalanceLiquidity {
        position: *position,
        lb_pair: pool.key,
        // The SDK names the program for "no extension" (a read-only
        // placeholder) unless this chunk creates it.
        bin_array_bitmap_extension: (!init_bitmap.is_empty()).then_some(bitmap_key),
        user_token_x,
        user_token_y,
        reserve_x: lb.reserve_x,
        reserve_y: lb.reserve_y,
        token_x_mint: lb.token_x_mint,
        token_y_mint: lb.token_y_mint,
        owner: d.owner,
        rent_payer: *payer,
        token_x_program: pool.program_x,
        token_y_program: pool.program_y,
        memo_program: MEMO_PROGRAM_ID,
        system_program: SYSTEM_PROGRAM_ID,
        event_authority: event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    let (info, hook_metas) = d.hooks.liquidity()?;
    let remaining: Vec<AccountMeta> = hook_metas
        .into_iter()
        .chain(bin_array_keys.iter().map(|k| AccountMeta::new(*k, false)))
        .chain(std::iter::once(AccountMeta::new_readonly(
            PROGRAM_ID, false,
        )))
        .collect();
    let rebalance = instruction(
        metas,
        remaining,
        args::RebalanceLiquidity {
            params,
            remaining_accounts_info: info,
        }
        .data(),
    );
    *calculated_units = calculated_units.saturating_add(DEFAULT_ADD_LIQUIDITY_CU);

    let mut instructions = init_bitmap;
    instructions.extend(init_arrays);
    if is_native(&lb.token_x_mint) {
        instructions.push(spl::create_ata_idempotent(
            payer,
            &d.owner,
            &lb.token_x_mint,
            &pool.program_x,
        ));
        instructions.extend(spl::wrap_sol(
            &d.owner,
            &user_token_x,
            to_u64(&total_x, "the chunk's X")?,
        ));
    }
    if is_native(&lb.token_y_mint) {
        instructions.push(spl::create_ata_idempotent(
            payer,
            &d.owner,
            &lb.token_y_mint,
            &pool.program_y,
        ));
        instructions.extend(spl::wrap_sol(
            &d.owner,
            &user_token_y,
            to_u64(&total_y, "the chunk's Y")?,
        ));
    }
    instructions.push(rebalance);
    if is_native(&lb.token_x_mint) && !total_x.is_zero() {
        instructions.push(spl::close_account(&user_token_x, &d.owner, &d.owner));
    }
    if is_native(&lb.token_y_mint) && !total_y.is_zero() {
        instructions.push(spl::close_account(&user_token_y, &d.owner, &d.owner));
    }
    let deposit = (
        to_u64(&total_x, "the chunk's X")?,
        to_u64(&total_y, "the chunk's Y")?,
    );
    Ok((instructions, deposit))
}

/// `chunkBinRange`: 70 bins at a time.
pub fn chunk_bin_range(min_bin_id: i32, max_bin_id: i32) -> Vec<(i32, i32)> {
    let mut chunks = Vec::new();
    let mut start = min_bin_id;
    while start <= max_bin_id {
        let end = (start + DEFAULT_BIN_PER_POSITION - 1).min(max_bin_id);
        chunks.push((start, end));
        start += DEFAULT_BIN_PER_POSITION;
    }
    chunks
}

/// `chunks` (consecutive ranges, lowest first, each at most 70 bins) put
/// together, in order, as transactions of at most `bins_per_transaction` bins
/// each. Under 70 is refused: a chunk is not split.
pub fn group_chunks(
    chunks: Vec<(i32, i32)>,
    bins_per_transaction: i32,
) -> Result<Vec<Vec<(i32, i32)>>> {
    if bins_per_transaction < DEFAULT_BIN_PER_POSITION {
        return Err(Error::new(format!(
            "a transaction holds at least {DEFAULT_BIN_PER_POSITION} bins, not {bins_per_transaction}"
        )));
    }
    let mut groups: Vec<Vec<(i32, i32)>> = Vec::new();
    let mut bins = 0;
    for (lower, upper) in chunks {
        let width = upper - lower + 1;
        match groups.last_mut() {
            Some(group) if bins + width <= bins_per_transaction => {
                group.push((lower, upper));
                bins += width;
            }
            _ => {
                groups.push(vec![(lower, upper)]);
                bins = width;
            }
        }
    }
    Ok(groups)
}

fn deposit_parameters(pool: &Pool, d: &Deposit) -> Result<Parameters> {
    let active = i64::from(pool.lb_pair.active_id);
    build_parameters(
        d.strategy,
        d.amount_x,
        d.amount_y,
        i64::from(d.min_bin_id) - active,
        i64::from(d.max_bin_id) - active,
        pool.lb_pair.bin_step,
        false,
        active,
    )
}

/// `initializeMultiplePositionAndAddLiquidityByStrategy` for one position: the
/// position created on its own (with the owner's token accounts), then one
/// deposit per 70 bins, each estimated since none can be simulated before the
/// position exists. A range over 1400 bins would need several positions and
/// is refused.
pub fn open_chunked(pool: &Pool, d: &Deposit) -> Result<Vec<Step>> {
    let lb = &pool.lb_pair;
    let bins = d.max_bin_id - d.min_bin_id + 1;
    if bins > POSITION_MAX_LENGTH {
        return Err(Error::new(format!(
            "{bins} bins need several positions; one position holds at most {POSITION_MAX_LENGTH}"
        )));
    }
    let mut first = Vec::new();
    if !is_native(&lb.token_x_mint) {
        first.push(spl::create_ata_idempotent(
            &d.owner,
            &d.owner,
            &lb.token_x_mint,
            &pool.program_x,
        ));
    }
    if !is_native(&lb.token_y_mint) {
        first.push(spl::create_ata_idempotent(
            &d.owner,
            &d.owner,
            &lb.token_y_mint,
            &pool.program_y,
        ));
    }
    first.push(initialize_position(
        pool,
        &d.owner,
        &d.owner,
        &d.position,
        d.min_bin_id,
        bins.min(DEFAULT_BIN_PER_POSITION),
    ));
    let parameters = deposit_parameters(pool, d)?;
    let mut steps = vec![Step {
        instructions: first,
        compute_units: None,
        deposit: None,
    }];
    steps.extend(chunk_deposit(
        pool,
        d,
        &parameters,
        chunk_bin_range(d.min_bin_id, d.max_bin_id),
        &d.owner,
        true,
    )?);
    Ok(steps)
}

/// The range's bins in each bin array it covers, lowest first: a position of
/// at most 70 bins whose deposit names one bin array, the fewest accounts a
/// funded position takes.
pub fn chunk_by_bin_array(min_bin_id: i32, max_bin_id: i32) -> Vec<(i32, i32)> {
    (bin_id_to_bin_array_index(min_bin_id)..=bin_id_to_bin_array_index(max_bin_id))
        .map(|index| {
            let (lower, upper) = bin_array_lower_upper_bin_id(index);
            (lower.max(min_bin_id), upper.min(max_bin_id))
        })
        .collect()
}

/// A wide open as several positions that need nothing of each other: the
/// range's bins in each bin array it covers (`chunk_by_bin_array`), each its
/// own position (`positions`, one per chunk, in order), created and funded
/// with its bins of the whole range's deposit in one transaction. Every
/// transaction simulates against the chain as it is, so a wallet that
/// simulates each before signing passes them all, and they may land in any
/// order. Unused while Condor opens at most 70 bins (`MAX_OPEN_BINS` in
/// `condor/tx/venues/meteora_dlmm.py`); INV-59 can use it.
pub fn open_positions(pool: &Pool, d: &Deposit, positions: &[Pubkey]) -> Result<Vec<Step>> {
    let lb = &pool.lb_pair;
    let chunks = chunk_by_bin_array(d.min_bin_id, d.max_bin_id);
    if positions.len() != chunks.len() {
        return Err(Error::new(format!(
            "{} bins open as {} positions, not {}",
            d.max_bin_id - d.min_bin_id + 1,
            chunks.len(),
            positions.len()
        )));
    }
    let parameters = deposit_parameters(pool, d)?;
    let mut steps = Vec::with_capacity(chunks.len());
    for ((chunk_min, chunk_max), position) in chunks.into_iter().zip(positions) {
        // The owner's token accounts the deposit names, made where missing
        // (idempotent: any of these transactions may land first); wrapped
        // SOL's is made, filled and closed by the deposit itself.
        let mut instructions = Vec::new();
        for (mint, program, exists) in [
            (&lb.token_x_mint, &pool.program_x, d.user_token_x_exists),
            (&lb.token_y_mint, &pool.program_y, d.user_token_y_exists),
        ] {
            if !is_native(mint) && !exists {
                instructions.push(spl::create_ata_idempotent(
                    &d.owner, &d.owner, mint, program,
                ));
            }
        }
        instructions.push(initialize_position(
            pool,
            &d.owner,
            &d.owner,
            position,
            chunk_min,
            chunk_max - chunk_min + 1,
        ));
        // Each transaction initializes every bin array it covers that does not
        // exist yet: it cannot count on another having landed first, and the
        // program's initializer succeeds on one another created meanwhile.
        // One that exists already is left out, to keep the transaction small.
        let mut initialized: Vec<Pubkey> = d
            .existing_bin_arrays
            .iter()
            .map(|i| bin_array_key(&pool.key, *i))
            .collect();
        let mut units = 0;
        let (deposit_instructions, deposit) = deposit_chunk(
            pool,
            d,
            &parameters,
            (chunk_min, chunk_max),
            position,
            &d.owner,
            &mut initialized,
            &mut units,
        )?;
        instructions.extend(deposit_instructions);
        steps.push(Step {
            instructions,
            compute_units: None,
            deposit: Some(deposit),
        });
    }
    Ok(steps)
}

/// `addLiquidityByStrategyChunkable`: a deposit over an existing position's
/// whole range, cut at its bin arrays (`chunk_by_bin_array`) and not every 70
/// bins as the SDK cuts it, so no transaction gets a sliver of a token. Whole
/// bin arrays share a transaction up to `bins_per_transaction` bins, one
/// deposit instruction over them; each transaction can be simulated on its
/// own.
pub fn add(pool: &Pool, d: &Deposit, bins_per_transaction: i32) -> Result<Vec<Step>> {
    let parameters = deposit_parameters(pool, d)?;
    let ranges = group_chunks(
        chunk_by_bin_array(d.min_bin_id, d.max_bin_id),
        bins_per_transaction,
    )?
    .into_iter()
    .filter_map(|group| Some((group.first()?.0, group.last()?.1)))
    .collect();
    chunk_deposit(pool, d, &parameters, ranges, &d.owner, false)
}

// --- Remove, collect, close -----------------------------------------------

/// What a withdrawal from a position needs.
#[derive(Debug, Clone)]
pub struct Withdrawal {
    pub owner: Pubkey,
    pub position: Pubkey,
    pub value: PositionValue,
    pub has_bitmap_extension: bool,
    pub hooks: HookAccounts,
    /// Each initialized pool reward's token program and transfer-hook accounts.
    pub rewards: Vec<Option<RewardAccounts>>,
}

#[derive(Debug, Clone)]
pub struct RewardAccounts {
    pub program: Pubkey,
    pub hooks: Vec<AccountMeta>,
}

fn fee_receiver(w: &Withdrawal) -> Pubkey {
    if w.value.fee_owner == Pubkey::default() {
        w.owner
    } else {
        w.value.fee_owner
    }
}

fn claim_fee(
    pool: &Pool,
    w: &Withdrawal,
    lower: i32,
    upper: i32,
    receiver: &Pubkey,
) -> Result<Instruction> {
    let lb = &pool.lb_pair;
    let metas = accounts::ClaimFee2 {
        lb_pair: pool.key,
        position: w.position,
        sender: w.owner,
        reserve_x: lb.reserve_x,
        reserve_y: lb.reserve_y,
        user_token_x: spl::ata(receiver, &lb.token_x_mint, &pool.program_x),
        user_token_y: spl::ata(receiver, &lb.token_y_mint, &pool.program_y),
        token_x_mint: lb.token_x_mint,
        token_y_mint: lb.token_y_mint,
        token_program_x: pool.program_x,
        token_program_y: pool.program_y,
        memo_program: MEMO_PROGRAM_ID,
        event_authority: event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    let (info, hook_metas) = w.hooks.liquidity()?;
    let remaining = hook_metas
        .into_iter()
        .chain(bin_array_metas_coverage(lower, upper, &pool.key))
        .collect();
    Ok(instruction(
        metas,
        remaining,
        args::ClaimFee2 {
            min_bin_id: lower,
            max_bin_id: upper,
            remaining_accounts_info: info,
        }
        .data(),
    ))
}

fn close_if_empty(w: &Withdrawal) -> Instruction {
    let metas = accounts::ClosePositionIfEmpty {
        position: w.position,
        sender: w.owner,
        rent_receiver: w.owner,
        event_authority: event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    instruction(metas, vec![], args::ClosePositionIfEmpty {}.data())
}

fn has_native(pool: &Pool) -> bool {
    is_native(&pool.lb_pair.token_x_mint) || is_native(&pool.lb_pair.token_y_mint)
}

/// `removeLiquidity`: `bps` of the liquidity in every bin that holds some, one
/// instruction per 70 bins, as many as `bins_per_transaction` allows in each
/// transaction; `claim_and_close` also claims fees and rewards and closes the
/// position once it is empty (the SDK's `closePosition`).
pub fn remove(
    pool: &Pool,
    w: &Withdrawal,
    bps: u16,
    claim_and_close: bool,
    bins_per_transaction: i32,
) -> Result<Vec<Step>> {
    let lb = &pool.lb_pair;
    let Some((from, to)) = w.value.bin_range_with_shares() else {
        return Err(Error::new("the position holds no liquidity to remove"));
    };
    let receiver = fee_receiver(w);
    let user_token_x = spl::ata(&w.owner, &lb.token_x_mint, &pool.program_x);
    let user_token_y = spl::ata(&w.owner, &lb.token_y_mint, &pool.program_y);
    let groups = group_chunks(chunk_bin_range(from, to), bins_per_transaction)?;
    // Closed in its one transaction, or, over several, in one of its own
    // after them (`with_close`).
    let close_each = claim_and_close && groups.len() == 1;
    let mut steps = Vec::new();
    for group in groups {
        let mut pre = Vec::new();
        if claim_and_close {
            pre.push(spl::create_ata_idempotent(
                &w.owner,
                &receiver,
                &lb.token_x_mint,
                &pool.program_x,
            ));
            pre.push(spl::create_ata_idempotent(
                &w.owner,
                &receiver,
                &lb.token_y_mint,
                &pool.program_y,
            ));
            for (index, reward) in lb.reward_infos.iter().enumerate() {
                if reward.mint == Pubkey::default() {
                    continue;
                }
                let accounts_for = reward_accounts(w, index)?;
                pre.push(spl::create_ata_idempotent(
                    &w.owner,
                    &w.owner,
                    &reward.mint,
                    &accounts_for.program,
                ));
            }
        }
        pre.push(spl::create_ata_idempotent(
            &w.owner,
            &w.owner,
            &lb.token_x_mint,
            &pool.program_x,
        ));
        pre.push(spl::create_ata_idempotent(
            &w.owner,
            &w.owner,
            &lb.token_y_mint,
            &pool.program_y,
        ));
        let mut instructions = pre;
        for (lower, upper) in group {
            let metas = accounts::RemoveLiquidityByRange2 {
                position: w.position,
                lb_pair: pool.key,
                bin_array_bitmap_extension: w
                    .has_bitmap_extension
                    .then(|| bitmap_extension_key(&pool.key)),
                user_token_x,
                user_token_y,
                reserve_x: lb.reserve_x,
                reserve_y: lb.reserve_y,
                token_x_mint: lb.token_x_mint,
                token_y_mint: lb.token_y_mint,
                sender: w.owner,
                token_x_program: pool.program_x,
                token_y_program: pool.program_y,
                memo_program: MEMO_PROGRAM_ID,
                event_authority: event_authority(),
                program: PROGRAM_ID,
            }
            .to_account_metas(None);
            let (info, hook_metas) = w.hooks.liquidity()?;
            let remaining = hook_metas
                .into_iter()
                .chain(bin_array_metas_coverage(lower, upper, &pool.key))
                .collect();
            instructions.push(instruction(
                metas,
                remaining,
                args::RemoveLiquidityByRange2 {
                    from_bin_id: lower,
                    to_bin_id: upper,
                    bps_to_remove: bps,
                    remaining_accounts_info: info,
                }
                .data(),
            ));
            if claim_and_close {
                instructions.push(claim_fee(pool, w, lower, upper, &receiver)?);
                for (index, reward) in lb.reward_infos.iter().enumerate() {
                    if reward.mint == Pubkey::default() {
                        continue;
                    }
                    let accounts_for = reward_accounts(w, index)?;
                    instructions.push(claim_reward(pool, w, index, lower, upper, accounts_for)?);
                }
            }
        }
        if close_each {
            instructions.push(close_if_empty(w));
        }
        if has_native(pool) {
            instructions.push(spl::unwrap_sol(&w.owner));
        }
        steps.push(Step {
            instructions,
            compute_units: None,
            deposit: None,
        });
    }
    if claim_and_close && !close_each {
        steps.push(close_step(w));
    }
    Ok(steps)
}

/// The close of a position that the steps before it empty, on its own: it
/// does its work only once they land, so it is measured then.
fn close_step(w: &Withdrawal) -> Step {
    Step {
        instructions: vec![close_if_empty(w)],
        compute_units: None,
        deposit: None,
    }
}

fn reward_accounts(w: &Withdrawal, index: usize) -> Result<&RewardAccounts> {
    w.rewards
        .get(index)
        .and_then(Option::as_ref)
        .ok_or_else(|| Error::new(format!("reward {index}'s mint was not read")))
}

fn claim_reward(
    pool: &Pool,
    w: &Withdrawal,
    index: usize,
    lower: i32,
    upper: i32,
    reward: &RewardAccounts,
) -> Result<Instruction> {
    let info = pool
        .lb_pair
        .reward_infos
        .get(index)
        .ok_or_else(|| Error::new(format!("the pool has no reward {index}")))?;
    let metas = accounts::ClaimReward2 {
        lb_pair: pool.key,
        position: w.position,
        sender: w.owner,
        reward_vault: info.vault,
        reward_mint: info.mint,
        user_token_account: spl::ata(&w.owner, &info.mint, &reward.program),
        token_program: reward.program,
        memo_program: MEMO_PROGRAM_ID,
        event_authority: event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    let length = u8::try_from(reward.hooks.len())
        .map_err(|_| Error::new("a transfer hook needs over 255 accounts"))?;
    let remaining = reward
        .hooks
        .iter()
        .cloned()
        .chain(bin_array_metas_coverage(lower, upper, &pool.key))
        .collect();
    Ok(instruction(
        metas,
        remaining,
        args::ClaimReward2 {
            reward_index: index as u64,
            min_bin_id: lower,
            max_bin_id: upper,
            remaining_accounts_info: RemainingAccountsInfo {
                slices: vec![RemainingAccountsSlice {
                    accounts_type: AccountsType::TransferHookReward,
                    length,
                }],
            },
        }
        .data(),
    ))
}

/// `claimSwapFee`: the position's swap fees over the bins that hold liquidity
/// or fees, one instruction per 70 bins, as many as `bins_per_transaction`
/// allows in each transaction (Meteora's app claims 101 bins in one).
pub fn collect(pool: &Pool, w: &Withdrawal, bins_per_transaction: i32) -> Result<Vec<Step>> {
    if w.value.fee_x == 0 && w.value.fee_y == 0 {
        return Err(Error::new("the position has no fees to collect"));
    }
    let Some((from, to)) = w.value.bin_range_with_liquidity() else {
        return Err(Error::new("the position has no fees to collect"));
    };
    let lb = &pool.lb_pair;
    let receiver = fee_receiver(w);
    let mut steps = Vec::new();
    for group in group_chunks(chunk_bin_range(from, to), bins_per_transaction)? {
        let mut instructions = vec![
            spl::create_ata_idempotent(&w.owner, &receiver, &lb.token_x_mint, &pool.program_x),
            spl::create_ata_idempotent(&w.owner, &receiver, &lb.token_y_mint, &pool.program_y),
        ];
        for (lower, upper) in group {
            instructions.push(claim_fee(pool, w, lower, upper, &receiver)?);
        }
        if has_native(pool) {
            instructions.push(spl::unwrap_sol(&w.owner));
        }
        steps.push(Step {
            instructions,
            compute_units: None,
            deposit: None,
        });
    }
    Ok(steps)
}

/// Close: everything removed with fees and rewards claimed, then the empty
/// position closed (the SDK's `closePosition`). A position that already holds
/// no liquidity is closed directly, its fees claimed first if it has any
/// (where the SDK refuses with "No liquidity to remove"): claimed as a
/// collect is, one `ClaimFee2` per 70 bins and as many as
/// `bins_per_transaction` allows in each transaction. A close that is one
/// transaction closes in it; over several, the close is a last transaction of
/// its own, as the empty position's close costs what no simulation measures
/// before the claims land.
pub fn close(pool: &Pool, w: &Withdrawal, bins_per_transaction: i32) -> Result<Vec<Step>> {
    if w.value.bin_range_with_shares().is_some() {
        return remove(pool, w, 10_000, true, bins_per_transaction);
    }
    let fees = w.value.fee_x != 0 || w.value.fee_y != 0;
    if !fees || w.value.bin_range_with_liquidity().is_none() {
        return Ok(vec![close_step(w)]);
    }
    let mut steps = collect(pool, w, bins_per_transaction)?;
    match steps.as_mut_slice() {
        [one] => {
            // After the claim, and before the wrapped SOL is unwrapped.
            let at = one
                .instructions
                .len()
                .saturating_sub(usize::from(has_native(pool)));
            one.instructions.insert(at, close_if_empty(w));
        }
        _ => steps.push(close_step(w)),
    }
    Ok(steps)
}

/// The deposit a strategy spreads over `[min_bin_id, max_bin_id]`, bin by bin:
/// the rebalance endpoint's distribution, for showing and for tests.
pub fn distribution(
    pool: &Pool,
    strategy: Strategy,
    amount_x: u64,
    amount_y: u64,
    min_bin_id: i32,
    max_bin_id: i32,
) -> Result<Vec<(i64, u64, u64)>> {
    let active = i64::from(pool.lb_pair.active_id);
    let (min_delta, max_delta) = (
        i64::from(min_bin_id) - active,
        i64::from(max_bin_id) - active,
    );
    let p = build_parameters(
        strategy,
        amount_x,
        amount_y,
        min_delta,
        max_delta,
        pool.lb_pair.bin_step,
        false,
        active,
    )?;
    amount_into_bins(
        active,
        min_delta,
        max_delta,
        &p.delta_x,
        &p.delta_y,
        &p.x0,
        &p.y0,
        pool.lb_pair.bin_step,
        false,
    )
    .into_iter()
    .map(|b| {
        Ok((
            b.bin_id,
            to_u64(&b.amount_x, "a bin's X")?,
            to_u64(&b.amount_y, "a bin's Y")?,
        ))
    })
    .collect()
}

#[cfg(test)]
mod chunk_tests {
    use super::chunk_by_bin_array;

    #[test]
    fn a_range_is_cut_at_its_bin_arrays() {
        // The 114-bin STONK/SOL bid: arrays -46 (-3220..-3151) and -45.
        assert_eq!(
            chunk_by_bin_array(-3212, -3099),
            vec![(-3212, -3151), (-3150, -3099)]
        );
        assert_eq!(chunk_by_bin_array(0, 69), vec![(0, 69)]);
        assert_eq!(
            chunk_by_bin_array(10, 150),
            vec![(10, 69), (70, 139), (140, 150)]
        );
    }
}
