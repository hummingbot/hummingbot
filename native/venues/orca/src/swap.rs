//! A swap through one whirlpool, as Orca's `swapInstructions` builds it.

use condor_tx_core::{AccountMeta, Error, Pubkey};
use orca_whirlpools_client::{
    AccountsType, RemainingAccountsInfo, RemainingAccountsSlice, SwapV2, SwapV2InstructionArgs,
};
use orca_whirlpools_core::{
    get_tick_array_start_tick_index, swap_quote_by_input_token, swap_quote_by_output_token,
    TickArrays, TICK_ARRAY_SIZE,
};

use crate::accounts::{fail, mint, Snapshot, Step};
use crate::build::{Build, Quote};
use crate::state;
use crate::tokens::{self, Want};

#[derive(Debug, Clone, Copy)]
pub struct SwapParams {
    pub whirlpool: Pubkey,
    pub owner: Pubkey,
    /// The mint `amount` is of: the input (`exact_in`) or the output.
    pub mint: Pubkey,
    pub amount: u64,
    pub exact_in: bool,
    pub slippage_bps: u16,
    pub epoch: u64,
    pub timestamp: u64,
}

/// The five tick arrays a swap reads, around the current tick: its own, the
/// two above and the two below, in that order.
fn tick_array_starts(pool: &orca_whirlpools_client::Whirlpool) -> [i32; 5] {
    let start = get_tick_array_start_tick_index(pool.tick_current_index, pool.tick_spacing);
    let offset = i32::from(pool.tick_spacing) * TICK_ARRAY_SIZE as i32;
    [
        start,
        start + offset,
        start + offset * 2,
        start - offset,
        start - offset * 2,
    ]
}

pub fn swap(snap: &Snapshot, p: &SwapParams) -> Step<Build> {
    if p.amount == 0 {
        return fail("a swap moves more than 0");
    }
    let pool = state::whirlpool(
        &p.whirlpool,
        snap.stage(&[p.whirlpool])?.first().copied().flatten(),
    )?;
    let specified_a = if p.mint == pool.token_mint_a {
        true
    } else if p.mint == pool.token_mint_b {
        false
    } else {
        return fail(format!(
            "{} is neither of whirlpool {}'s mints ({}, {})",
            p.mint, p.whirlpool, pool.token_mint_a, pool.token_mint_b
        ));
    };

    let starts = tick_array_starts(&pool);
    let mut tick_keys = Vec::with_capacity(5);
    for start in starts {
        tick_keys.push(state::tick_array_address(&p.whirlpool, start)?);
    }
    let oracle_key = state::oracle_address(&p.whirlpool)?;
    let adaptive = state::has_adaptive_fee(&pool);
    let mut keys = vec![pool.token_mint_a, pool.token_mint_b];
    keys.extend(&tick_keys);
    if adaptive {
        keys.push(oracle_key);
    }
    let read = snap.stage(&keys)?;
    let mint_a = mint(&pool.token_mint_a, read.first().copied().flatten(), p.epoch)?;
    let mint_b = mint(&pool.token_mint_b, read.get(1).copied().flatten(), p.epoch)?;
    let mut arrays = Vec::with_capacity(5);
    for (i, (key, start)) in tick_keys.iter().zip(starts).enumerate() {
        arrays.push(match read.get(2 + i).copied().flatten() {
            Some(account) => state::tick_array(key, account)?,
            None => state::empty_tick_array(start),
        });
    }
    let oracle = if adaptive {
        Some(state::oracle(&oracle_key, read.get(7).copied().flatten())?.into())
    } else {
        None
    };
    let [a0, a1, a2, a3, a4]: [_; 5] = arrays
        .try_into()
        .map_err(|_| Error::new("five tick arrays"))?;
    let tick_arrays = TickArrays::Five(a0, a1, a2, a3, a4);

    // The pool's clock: a timestamp before its last reward update would underflow.
    let timestamp = p.timestamp.max(pool.reward_last_updated_timestamp);
    let facade = pool.clone().into();
    let (max_in, threshold, mut quote): (u64, u64, Quote) = if p.exact_in {
        let q = swap_quote_by_input_token(
            p.amount,
            specified_a,
            p.slippage_bps,
            facade,
            oracle,
            tick_arrays,
            timestamp,
            mint_a.transfer_fee,
            mint_b.transfer_fee,
        )
        .map_err(|e| Error::new(format!("swap quote: {e}")))?;
        (
            q.token_in,
            q.token_min_out,
            vec![
                ("token_in", q.token_in.into()),
                ("token_est_out", q.token_est_out.into()),
                ("token_min_out", q.token_min_out.into()),
                ("trade_fee", q.trade_fee.into()),
            ],
        )
    } else {
        let q = swap_quote_by_output_token(
            p.amount,
            specified_a,
            p.slippage_bps,
            facade,
            oracle,
            tick_arrays,
            timestamp,
            mint_a.transfer_fee,
            mint_b.transfer_fee,
        )
        .map_err(|e| Error::new(format!("swap quote: {e}")))?;
        (
            q.token_max_in,
            q.token_max_in,
            vec![
                ("token_out", q.token_out.into()),
                ("token_est_in", q.token_est_in.into()),
                ("token_max_in", q.token_max_in.into()),
                ("trade_fee", q.trade_fee.into()),
            ],
        )
    };
    let a_to_b = specified_a == p.exact_in;
    quote.push(("a_to_b", a_to_b.into()));
    quote.push(("mint_a", pool.token_mint_a.into()));
    quote.push(("mint_b", pool.token_mint_b.into()));
    quote.push(("decimals_a", mint_a.decimals.into()));
    quote.push(("decimals_b", mint_b.decimals.into()));

    let wants = [
        Want {
            mint: mint_a,
            balance: Some(if a_to_b { max_in } else { 0 }),
        },
        Want {
            mint: mint_b,
            balance: Some(if a_to_b { 0 } else { max_in }),
        },
    ];
    let ata_a = tokens::ata(&p.owner, &mint_a);
    let ata_b = tokens::ata(&p.owner, &mint_b);
    let atas = snap.stage(&[ata_a, ata_b])?;
    let accounts = tokens::prepare(&p.owner, &wants, &atas)?;

    let [t0, t1, t2, t3, t4] = tick_keys
        .try_into()
        .map_err(|_| Error::new("five tick array addresses"))?;
    let mut ix = SwapV2 {
        token_program_a: mint_a.program,
        token_program_b: mint_b.program,
        memo_program: spl_memo_interface::v3::id(),
        token_authority: p.owner,
        whirlpool: p.whirlpool,
        token_mint_a: pool.token_mint_a,
        token_mint_b: pool.token_mint_b,
        token_owner_account_a: ata_a,
        token_vault_a: pool.token_vault_a,
        token_owner_account_b: ata_b,
        token_vault_b: pool.token_vault_b,
        tick_array0: t0,
        tick_array1: t1,
        tick_array2: t2,
        oracle: oracle_key,
    }
    .instruction_with_remaining_accounts(
        SwapV2InstructionArgs {
            amount: p.amount,
            other_amount_threshold: threshold,
            sqrt_price_limit: 0,
            amount_specified_is_input: p.exact_in,
            a_to_b,
            remaining_accounts_info: Some(RemainingAccountsInfo {
                slices: vec![RemainingAccountsSlice {
                    accounts_type: AccountsType::SupplementalTickArrays,
                    length: 2,
                }],
            }),
        },
        &[AccountMeta::new(t3, false), AccountMeta::new(t4, false)],
    );
    ix.program_id = state::program_id();

    let mut instructions = accounts.create;
    instructions.push(ix);
    instructions.extend(accounts.cleanup);
    Ok(Build {
        instructions,
        quote,
    })
}
