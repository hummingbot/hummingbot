//! Collecting a position's fees and rewards, and closing it, as Orca's
//! `harvestPositionInstructions` and `closePositionInstructions` build them:
//! only what is owed is collected, into accounts created when missing.

use condor_tx_core::{Error, Instruction, Pubkey};
use orca_whirlpools_client::{
    ClosePosition, ClosePositionWithTokenExtensions, CollectFeesV2, CollectFeesV2InstructionArgs,
    CollectRewardV2, CollectRewardV2InstructionArgs, UpdateFeesAndRewards,
};
use orca_whirlpools_core::{
    collect_fees_quote, collect_rewards_quote, decrease_liquidity_quote, CollectFeesQuote,
    CollectRewardsQuote, DecreaseLiquidityQuote, TransferFee,
};

use crate::accounts::{fail, mint, token_2022_program, token_program, Mint, Snapshot, Step};
use crate::build::{Build, Quote};
use crate::liquidity::{decrease_ix, extra_for, held, Held};
use crate::state;
use crate::tokens::{self, Want};

#[derive(Debug, Clone, Copy)]
pub struct CollectParams {
    pub position: Pubkey,
    pub owner: Pubkey,
    pub epoch: u64,
    /// Unix seconds, for the rewards emitted since the pool last updated.
    pub timestamp: u64,
    /// The slippage on the withdrawal a close makes.
    pub slippage_bps: u16,
    /// A close's least of each token the withdrawal must return, as quoted;
    /// `None` for a quote, which computes them from the pool now.
    pub minimums: Option<(u64, u64)>,
}

struct Owed {
    fees: CollectFeesQuote,
    rewards: CollectRewardsQuote,
    /// The mint of each reward slot in use.
    reward_mints: [Option<Mint>; 3],
}

/// What `h`'s position is owed now.
fn owed(snap: &Snapshot, h: &Held, p: &CollectParams) -> Step<Owed> {
    let keys = extra_for(&h.pool, &h.position)?;
    let n_rewards = keys.len() - 2;
    let read = snap.stage(&keys)?;
    let (lower_key, upper_key) = match (keys.get(n_rewards), keys.get(n_rewards + 1)) {
        (Some(l), Some(u)) => (*l, *u),
        _ => return fail("the position's tick arrays"),
    };
    let spacing = h.pool.tick_spacing;
    let lower = state::tick(
        &lower_key,
        read.get(n_rewards).copied().flatten(),
        h.position.tick_lower_index,
        spacing,
    )?;
    let upper = state::tick(
        &upper_key,
        read.get(n_rewards + 1).copied().flatten(),
        h.position.tick_upper_index,
        spacing,
    )?;

    let mut reward_mints: [Option<Mint>; 3] = [None, None, None];
    let mut used = 0usize;
    for (slot, info) in h.pool.reward_infos.iter().enumerate() {
        if info.mint == Pubkey::default() {
            continue;
        }
        let m = mint(&info.mint, read.get(used).copied().flatten(), p.epoch)?;
        used += 1;
        if let Some(s) = reward_mints.get_mut(slot) {
            *s = Some(m);
        }
    }
    let fee = |i: usize| -> Option<TransferFee> {
        reward_mints
            .get(i)
            .copied()
            .flatten()
            .and_then(|m| m.transfer_fee)
    };
    let fees = collect_fees_quote(
        h.pool.clone().into(),
        h.position.clone().into(),
        lower,
        upper,
        h.mint_a.transfer_fee,
        h.mint_b.transfer_fee,
    )
    .map_err(|e| Error::new(format!("fees quote: {e}")))?;
    let timestamp = p.timestamp.max(h.pool.reward_last_updated_timestamp);
    let rewards = collect_rewards_quote(
        h.pool.clone().into(),
        h.position.clone().into(),
        lower,
        upper,
        timestamp,
        fee(0),
        fee(1),
        fee(2),
    )
    .map_err(|e| Error::new(format!("rewards quote: {e}")))?;
    Ok(Owed {
        fees,
        rewards,
        reward_mints,
    })
}

/// The owner's accounts for `withdraws` of the pool's tokens (a withdrawal or
/// fees owed) and every reward owed, then the collect instructions.
fn collect(
    snap: &Snapshot,
    h: &Held,
    o: &Owed,
    p: &CollectParams,
    withdraws: bool,
) -> Step<(tokens::TokenAccounts, Vec<Instruction>)> {
    let fees_owed = o.fees.fee_owed_a > 0 || o.fees.fee_owed_b > 0;
    let mut wants: Vec<Want> = Vec::new();
    if withdraws || fees_owed {
        wants.push(Want {
            mint: h.mint_a,
            balance: None,
        });
        wants.push(Want {
            mint: h.mint_b,
            balance: None,
        });
    }
    let mut owed_rewards: Vec<(u8, Mint, Pubkey)> = Vec::new();
    for (slot, (quote, info)) in o
        .rewards
        .rewards
        .iter()
        .zip(h.pool.reward_infos.iter())
        .enumerate()
    {
        if quote.rewards_owed == 0 {
            continue;
        }
        let Some(m) = o.reward_mints.get(slot).copied().flatten() else {
            return fail(format!("reward {slot} is owed but its mint is not set"));
        };
        wants.push(Want {
            mint: m,
            balance: None,
        });
        owed_rewards.push((slot as u8, m, info.vault));
    }
    let wants = tokens::distinct(wants);
    let ata_keys: Vec<Pubkey> = wants
        .iter()
        .map(|w| tokens::ata(&p.owner, &w.mint))
        .collect();
    let atas = snap.stage(&ata_keys)?;
    let accounts = tokens::prepare(&p.owner, &wants, &atas)?;

    let mut ixs = Vec::new();
    if fees_owed {
        let mut ix = CollectFeesV2 {
            whirlpool: h.position.whirlpool,
            position_authority: p.owner,
            position: p.position,
            position_token_account: h.position_token_account,
            token_mint_a: h.pool.token_mint_a,
            token_mint_b: h.pool.token_mint_b,
            token_owner_account_a: tokens::ata(&p.owner, &h.mint_a),
            token_vault_a: h.pool.token_vault_a,
            token_owner_account_b: tokens::ata(&p.owner, &h.mint_b),
            token_vault_b: h.pool.token_vault_b,
            token_program_a: h.mint_a.program,
            token_program_b: h.mint_b.program,
            memo_program: spl_memo_interface::v3::id(),
        }
        .instruction(CollectFeesV2InstructionArgs {
            remaining_accounts_info: None,
        });
        ix.program_id = state::program_id();
        ixs.push(ix);
    }
    for (slot, m, vault) in owed_rewards {
        let mut ix = CollectRewardV2 {
            whirlpool: h.position.whirlpool,
            position_authority: p.owner,
            position: p.position,
            position_token_account: h.position_token_account,
            reward_owner_account: tokens::ata(&p.owner, &m),
            reward_mint: m.address,
            reward_vault: vault,
            reward_token_program: m.program,
            memo_program: spl_memo_interface::v3::id(),
        }
        .instruction(CollectRewardV2InstructionArgs {
            reward_index: slot,
            remaining_accounts_info: None,
        });
        ix.program_id = state::program_id();
        ixs.push(ix);
    }
    Ok((accounts, ixs))
}

fn owed_values(o: &Owed) -> Quote {
    let mut quote: Quote = vec![
        ("fee_owed_a", o.fees.fee_owed_a.into()),
        ("fee_owed_b", o.fees.fee_owed_b.into()),
    ];
    const NAMES: [(&str, &str); 3] = [
        ("reward_owed_0", "reward_mint_0"),
        ("reward_owed_1", "reward_mint_1"),
        ("reward_owed_2", "reward_mint_2"),
    ];
    for (i, (owed_name, mint_name)) in NAMES.iter().enumerate() {
        if let Some(m) = o.reward_mints.get(i).copied().flatten() {
            let owed = o.rewards.rewards.get(i).map_or(0, |r| r.rewards_owed);
            quote.push((owed_name, owed.into()));
            quote.push((mint_name, m.address.into()));
        }
    }
    quote
}

fn pool_values(h: &Held) -> Quote {
    vec![
        ("whirlpool", h.position.whirlpool.into()),
        ("mint_a", h.pool.token_mint_a.into()),
        ("mint_b", h.pool.token_mint_b.into()),
        ("decimals_a", h.mint_a.decimals.into()),
        ("decimals_b", h.mint_b.decimals.into()),
    ]
}

/// Every fee and reward `position` is owed, collected.
pub fn harvest(snap: &Snapshot, p: &CollectParams) -> Step<Build> {
    let h = held(snap, &p.position, &p.owner, p.epoch, true)?;
    let o = owed(snap, &h, p)?;
    let (accounts, collects) = collect(snap, &h, &o, p, false)?;
    let mut instructions = accounts.create;
    if h.position.liquidity > 0 {
        let (_, lower) = state::tick_array_for(
            &h.position.whirlpool,
            h.position.tick_lower_index,
            h.pool.tick_spacing,
        )?;
        let (_, upper) = state::tick_array_for(
            &h.position.whirlpool,
            h.position.tick_upper_index,
            h.pool.tick_spacing,
        )?;
        let mut ix = UpdateFeesAndRewards {
            whirlpool: h.position.whirlpool,
            position: p.position,
            tick_array_lower: lower,
            tick_array_upper: upper,
        }
        .instruction();
        ix.program_id = state::program_id();
        instructions.push(ix);
    }
    instructions.extend(collects);
    instructions.extend(accounts.cleanup);
    let mut quote = owed_values(&o);
    quote.extend(pool_values(&h));
    Ok(Build {
        instructions,
        quote,
    })
}

/// `position` emptied (every bit of liquidity withdrawn, fees and rewards
/// collected) and closed, its rent back to the owner.
pub fn close(snap: &Snapshot, p: &CollectParams) -> Step<Build> {
    let h = held(snap, &p.position, &p.owner, p.epoch, true)?;
    let withdrawal: DecreaseLiquidityQuote = decrease_liquidity_quote(
        h.position.liquidity,
        p.slippage_bps,
        h.pool.sqrt_price,
        h.position.tick_lower_index,
        h.position.tick_upper_index,
        h.mint_a.transfer_fee,
        h.mint_b.transfer_fee,
    )
    .map_err(|e| Error::new(format!("withdrawal quote: {e}")))?;
    let o = owed(snap, &h, p)?;
    let withdraws = withdrawal.liquidity_delta > 0;
    let (token_min_a, token_min_b) = p
        .minimums
        .unwrap_or((withdrawal.token_min_a, withdrawal.token_min_b));
    let (accounts, collects) = collect(snap, &h, &o, p, withdraws)?;
    let mut instructions = accounts.create;
    if withdraws {
        instructions.push(decrease_ix(
            &h,
            &p.position,
            &p.owner,
            withdrawal.liquidity_delta,
            token_min_a,
            token_min_b,
        )?);
    }
    instructions.extend(collects);
    let program = h.position_mint.program;
    let mut close_ix = if program == token_program() {
        ClosePosition {
            position_authority: p.owner,
            receiver: p.owner,
            position: p.position,
            position_mint: h.position_mint.address,
            position_token_account: h.position_token_account,
            token_program: program,
        }
        .instruction()
    } else if program == token_2022_program() {
        ClosePositionWithTokenExtensions {
            position_authority: p.owner,
            receiver: p.owner,
            position: p.position,
            position_mint: h.position_mint.address,
            position_token_account: h.position_token_account,
            token2022_program: program,
        }
        .instruction()
    } else {
        return fail(format!(
            "position mint program {program} is not a token program"
        ));
    };
    close_ix.program_id = state::program_id();
    instructions.push(close_ix);
    instructions.extend(accounts.cleanup);

    let mut quote: Quote = vec![
        ("liquidity", withdrawal.liquidity_delta.into()),
        ("token_est_a", withdrawal.token_est_a.into()),
        ("token_est_b", withdrawal.token_est_b.into()),
        ("token_min_a", token_min_a.into()),
        ("token_min_b", token_min_b.into()),
    ];
    quote.extend(owed_values(&o));
    quote.extend(pool_values(&h));
    Ok(Build {
        instructions,
        quote,
    })
}
