//! Exact-in swaps: the tick arrays one crosses, its quote (the program's own
//! swap loop, from commons) and its instructions.

use anchor_lang::prelude::{AccountMeta, Pubkey};
use anchor_lang::solana_program::instruction::Instruction;
use anchor_lang::{InstructionData, ToAccountMetas};
use condor_tx_core::{Error, Result};
use dlmm_pro_commons::dlmm_pro::client::{accounts, args};
use dlmm_pro_commons::dlmm_pro::types::{RemainingAccountsInfo, SwapParameters};
use dlmm_pro_commons::{
    derive_event_authority, pool_authority, quote_exact_in, tick_arrays_for_swap,
    QuoteExactInParams, QuoteExactInResult,
};
use meteora_dlmm::spl::{self, MEMO_PROGRAM_ID, NATIVE_MINT};
use meteora_dlmm::token;

use crate::state::{self, Accounts, Pool};
use crate::{anchor, PROGRAM_ID};

/// Up to `count` tick arrays holding liquidity that a swap from the current
/// tick crosses, in the order the program walks them.
pub fn tick_arrays(
    read: &Accounts,
    pool: &Pool,
    swap_for_y: bool,
    count: usize,
) -> Result<Vec<Pubkey>> {
    let extension = state::bitmap_extension(read, pool)?;
    tick_arrays_for_swap(
        pool.key,
        &pool.state.pool,
        extension.as_ref(),
        swap_for_y,
        count,
    )
    .map_err(anchor("selecting the swap's tick arrays"))
}

/// The quote of swapping `amount` in across `tick_arrays` (from
/// [`tick_arrays`], all among `read`). `amount_left` above zero means the
/// arrays ran out of liquidity and the swap would fail on chain.
pub fn quote(
    read: &Accounts,
    pool: &Pool,
    tick_arrays: &[Pubkey],
    amount: u64,
    swap_for_y: bool,
    swapper: Option<Pubkey>,
    clock: &anchor_lang::prelude::Clock,
) -> Result<QuoteExactInResult> {
    let extension = state::bitmap_extension(read, pool)?;
    let arrays = tick_arrays
        .iter()
        .map(|key| state::tick_array(read, pool, key))
        .collect::<Result<Vec<_>>>()?;
    let (mint_in, mint_out) = if swap_for_y {
        (&pool.mint_x, &pool.mint_y)
    } else {
        (&pool.mint_y, &pool.mint_x)
    };
    quote_exact_in(QuoteExactInParams {
        pool_address: pool.key,
        pool: &pool.state,
        tick_arrays: &arrays,
        bitmap_extension: extension.as_ref(),
        input_amount: amount,
        swap_for_y,
        has_referral: false,
        swapper,
        clock,
        input_mint_data: &mint_in.data,
        output_mint_data: &mint_out.data,
    })
    .map_err(anchor("quoting the swap"))
}

/// What a swap build needs besides the pool.
#[derive(Debug, Clone)]
pub struct SwapParams {
    pub user: Pubkey,
    pub swap_for_y: bool,
    pub amount: u64,
    pub minimum_out: u64,
    pub tick_arrays: Vec<Pubkey>,
    pub user_token_in_exists: bool,
    pub user_token_out_exists: bool,
}

/// `swap`: one transaction's instructions, wrapping and unwrapping SOL and
/// creating the user's token accounts as needed.
pub fn build(pool: &Pool, p: &SwapParams) -> Result<Vec<Instruction>> {
    if p.amount == 0 {
        return Err(Error::new("a swap's amount in is zero"));
    }
    let state = &pool.state.pool;
    for (mint, account) in [
        (state.token_x_mint, &pool.mint_x),
        (state.token_y_mint, &pool.mint_y),
    ] {
        if let Some(hook) = token::transfer_hook_program(account)? {
            return Err(Error::new(format!(
                "mint {mint} has transfer hook {hook}: this build does not pass transfer-hook accounts yet"
            )));
        }
    }
    let (program_x, program_y) = (pool.mint_x.owner, pool.mint_y.owner);
    let (in_mint, out_mint, in_program, out_program) = if p.swap_for_y {
        (state.token_x_mint, state.token_y_mint, program_x, program_y)
    } else {
        (state.token_y_mint, state.token_x_mint, program_y, program_x)
    };
    let user_token_in = spl::ata(&p.user, &in_mint, &in_program);
    let user_token_out = spl::ata(&p.user, &out_mint, &out_program);
    let mut ixs = Vec::new();
    if !p.user_token_in_exists {
        ixs.push(spl::create_ata_idempotent(
            &p.user,
            &p.user,
            &in_mint,
            &in_program,
        ));
    }
    if !p.user_token_out_exists {
        ixs.push(spl::create_ata_idempotent(
            &p.user,
            &p.user,
            &out_mint,
            &out_program,
        ));
    }
    if in_mint == NATIVE_MINT {
        ixs.extend(spl::wrap_sol(&p.user, &user_token_in, p.amount));
    }
    let mut metas = accounts::Swap {
        pool: pool.key,
        pool_authority: pool_authority::ID,
        tick_array_bitmap_extension: pool.bitmap_extension_key(),
        reserve_x: state.reserve_x,
        reserve_y: state.reserve_y,
        user_token_in,
        user_token_out,
        referral: None,
        token_x_mint: state.token_x_mint,
        token_y_mint: state.token_y_mint,
        oracle: pool.oracle(),
        user: p.user,
        token_x_program: program_x,
        token_y_program: program_y,
        memo_program: MEMO_PROGRAM_ID,
        event_authority: derive_event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    metas.extend(
        p.tick_arrays
            .iter()
            .map(|key| AccountMeta::new(*key, false)),
    );
    ixs.push(Instruction {
        program_id: PROGRAM_ID,
        accounts: metas,
        data: args::Swap {
            parameters: SwapParameters {
                input_amount: p.amount,
                minimum_output_amount: p.minimum_out,
            },
            remaining_accounts_info: RemainingAccountsInfo { slices: vec![] },
        }
        .data(),
    });
    if in_mint == NATIVE_MINT || out_mint == NATIVE_MINT {
        ixs.push(spl::unwrap_sol(&p.user));
    }
    Ok(ixs)
}

/// The pool's trading fee at `clock`, over 1e9: the base fee (on its
/// schedule) plus the volatility surcharge decayed to now, as a swap landing
/// now would be charged before it moves the price.
pub fn fee_rate(
    pool: &dlmm_pro_commons::DynamicPool,
    clock: &anchor_lang::prelude::Clock,
) -> Result<u64> {
    let mut state = pool.pool;
    let point = dlmm_pro_commons::get_current_point(state.activation_type, clock)
        .map_err(anchor("reading the pool's activation point"))?;
    let now = u64::try_from(clock.unix_timestamp)
        .map_err(|_| Error::new("the Clock sysvar's timestamp is negative"))?;
    state
        .update_dynamic_fee_pre_swap(now)
        .map_err(anchor("decaying the volatility accumulator"))?;
    state
        .get_total_trading_fee_numerator(point)
        .map_err(anchor("reading the trading fee"))
}
