//! Opening a position and moving liquidity in and out of one, on Orca's SDK:
//! a deposit is quoted first ([`deposit`]: from the amounts given, the
//! smaller liquidity when both are) and built from that quote, its estimates
//! the most it may take and the quoted price bounded by the slippage; a
//! withdrawal is built with the minimums its quote computed.

use condor_tx_core::{Error, Instruction, Pubkey};
use orca_whirlpools_client::{
    DecreaseLiquidityV2, DecreaseLiquidityV2InstructionArgs, IncreaseLiquidityByTokenAmountsV2,
    IncreaseLiquidityByTokenAmountsV2InstructionArgs, IncreaseLiquidityMethod,
    InitializeDynamicTickArray, InitializeDynamicTickArrayInstructionArgs,
    OpenPositionWithTokenExtensions, OpenPositionWithTokenExtensionsInstructionArgs, Position,
    Whirlpool,
};
use orca_whirlpools_core::{
    decrease_liquidity_quote, get_full_range_tick_indexes, get_sqrt_price_slippage_bounds,
    increase_liquidity_quote_a, increase_liquidity_quote_b, IncreaseLiquidityQuote,
};

use crate::accounts::{fail, mint, token_2022_program, Mint, Snapshot, Step};
use crate::build::{Build, Quote};
use crate::state::{self, SPLASH_POOL_TICK_SPACING};
use crate::tokens::{self, Want};

/// The metadata update authority Orca's position NFTs name.
const METADATA_UPDATE_AUTH: Pubkey =
    Pubkey::from_str_const("3axbTs2z5GBy6usVbNVoqEgZMng3vZvMnAoX29BFfwhr");

/// The deposit `amount_a` and/or `amount_b` make over `[lower, upper]` at
/// `sqrt_price`: the smaller liquidity when both are given. A range the price
/// is not inside takes one token only, and an amount of the other is refused
/// by name.
fn deposit_quote(
    amount_a: u64,
    amount_b: u64,
    slippage_bps: u16,
    (sqrt_price, current): (u128, i32),
    (lower, upper): (i32, i32),
    (mint_a, mint_b): (&Mint, &Mint),
) -> Step<IncreaseLiquidityQuote> {
    if current < lower && amount_a == 0 {
        return fail(format!(
            "the range [{lower}, {upper}] is above the price (tick {current}): it takes only token A (base)"
        ));
    }
    if current >= upper && amount_b == 0 {
        return fail(format!(
            "the range [{lower}, {upper}] is below the price (tick {current}): it takes only token B (quote)"
        ));
    }
    let quote = |from_a: bool, amount: u64| {
        let q = if from_a {
            increase_liquidity_quote_a(
                amount,
                slippage_bps,
                sqrt_price,
                lower,
                upper,
                mint_a.transfer_fee,
                mint_b.transfer_fee,
            )
        } else {
            increase_liquidity_quote_b(
                amount,
                slippage_bps,
                sqrt_price,
                lower,
                upper,
                mint_a.transfer_fee,
                mint_b.transfer_fee,
            )
        };
        q.map_err(|e| Error::new(format!("deposit quote: {e}")))
    };
    // A side the range does not take is no bound on the deposit.
    let takes_a = current < upper;
    let takes_b = current >= lower;
    let chosen = match (amount_a > 0 && takes_a, amount_b > 0 && takes_b) {
        (true, true) => {
            let from_a = quote(true, amount_a)?;
            let from_b = quote(false, amount_b)?;
            if from_a.liquidity_delta < from_b.liquidity_delta {
                from_a
            } else {
                from_b
            }
        }
        (true, false) => quote(true, amount_a)?,
        (false, true) => quote(false, amount_b)?,
        (false, false) => return fail("a deposit needs an amount of either token"),
    };
    if chosen.liquidity_delta == 0 {
        return fail("the amount is too small to add any liquidity");
    }
    Ok(chosen)
}

fn mint_values(pool: &Whirlpool, mint_a: &Mint, mint_b: &Mint) -> Quote {
    vec![
        ("mint_a", pool.token_mint_a.into()),
        ("mint_b", pool.token_mint_b.into()),
        ("program_a", mint_a.program.into()),
        ("program_b", mint_b.program.into()),
        ("decimals_a", mint_a.decimals.into()),
        ("decimals_b", mint_b.decimals.into()),
    ]
}

/// Refuse a range the whirlpool cannot hold a position over: its bounds on
/// the pool's tick spacing, inside its full range, and in increasing order.
fn check_range(pool: &Whirlpool, lower: i32, upper: i32) -> Step<()> {
    let spacing = pool.tick_spacing;
    if spacing == SPLASH_POOL_TICK_SPACING {
        return fail("a splash pool only takes full-range positions");
    }
    let full = get_full_range_tick_indexes(spacing);
    let s = i32::from(spacing);
    if lower % s != 0 || upper % s != 0 {
        return fail(format!(
            "the ticks [{lower}, {upper}] are not on the pool's tick spacing {spacing}"
        ));
    }
    if lower >= upper {
        return fail(format!(
            "the range rounds to ticks [{lower}, {upper}], which hold no liquidity: widen it"
        ));
    }
    if lower < full.tick_lower_index || upper > full.tick_upper_index {
        return fail(format!(
            "the ticks [{lower}, {upper}] are outside the pool's range [{}, {}]",
            full.tick_lower_index, full.tick_upper_index
        ));
    }
    Ok(())
}

#[derive(Debug, Clone, Copy)]
pub struct DepositParams {
    pub whirlpool: Pubkey,
    pub tick_lower: i32,
    pub tick_upper: i32,
    pub amount_a: u64,
    pub amount_b: u64,
    pub slippage_bps: u16,
    pub epoch: u64,
}

/// What the deposit `amount_a` and/or `amount_b` make over
/// `[tick_lower, tick_upper]` in `whirlpool` now: its liquidity, what it
/// takes of each token (`token_max_*`, the most the build may take) and the
/// sqrt price it was read at, which the build bounds its slippage around.
pub fn deposit(snap: &Snapshot, p: &DepositParams) -> Step<Quote> {
    let pool = state::whirlpool(
        &p.whirlpool,
        snap.stage(&[p.whirlpool])?.first().copied().flatten(),
    )?;
    check_range(&pool, p.tick_lower, p.tick_upper)?;
    let read = snap.stage(&[pool.token_mint_a, pool.token_mint_b])?;
    let mint_a = mint(&pool.token_mint_a, read.first().copied().flatten(), p.epoch)?;
    let mint_b = mint(&pool.token_mint_b, read.get(1).copied().flatten(), p.epoch)?;
    let q = deposit_quote(
        p.amount_a,
        p.amount_b,
        p.slippage_bps,
        (pool.sqrt_price, pool.tick_current_index),
        (p.tick_lower, p.tick_upper),
        (&mint_a, &mint_b),
    )?;
    let mut quote: Quote = vec![
        ("liquidity", q.liquidity_delta.into()),
        // The program takes at most these at the quoted price; the slippage
        // bounds the price, not the amounts.
        ("token_max_a", q.token_est_a.into()),
        ("token_max_b", q.token_est_b.into()),
        ("sqrt_price", pool.sqrt_price.into()),
        ("tick_current", pool.tick_current_index.into()),
        ("tick_spacing", pool.tick_spacing.into()),
        ("tick_lower", p.tick_lower.into()),
        ("tick_upper", p.tick_upper.into()),
    ];
    quote.extend(mint_values(&pool, &mint_a, &mint_b));
    Ok(quote)
}

struct Increase<'a> {
    whirlpool: Pubkey,
    pool: &'a Whirlpool,
    mint_a: &'a Mint,
    mint_b: &'a Mint,
    owner: Pubkey,
    position: Pubkey,
    position_token_account: Pubkey,
    lower: i32,
    upper: i32,
    token_max_a: u64,
    token_max_b: u64,
    /// The price the deposit was quoted at: the slippage bounds it.
    sqrt_price: u128,
    slippage_bps: u16,
}

/// The increase-liquidity instruction, its owner accounts read from `snap`,
/// and the token-account instructions around it.
fn increase(snap: &Snapshot, i: &Increase<'_>) -> Step<(tokens::TokenAccounts, Instruction)> {
    let wants = [
        Want {
            mint: *i.mint_a,
            balance: Some(i.token_max_a),
        },
        Want {
            mint: *i.mint_b,
            balance: Some(i.token_max_b),
        },
    ];
    let ata_a = tokens::ata(&i.owner, i.mint_a);
    let ata_b = tokens::ata(&i.owner, i.mint_b);
    let atas = snap.stage(&[ata_a, ata_b])?;
    let accounts = tokens::prepare(&i.owner, &wants, &atas)?;
    let (_, lower_array) = state::tick_array_for(&i.whirlpool, i.lower, i.pool.tick_spacing)?;
    let (_, upper_array) = state::tick_array_for(&i.whirlpool, i.upper, i.pool.tick_spacing)?;
    let bounds = get_sqrt_price_slippage_bounds(i.sqrt_price, i.slippage_bps);
    let mut ix = IncreaseLiquidityByTokenAmountsV2 {
        whirlpool: i.whirlpool,
        token_program_a: i.mint_a.program,
        token_program_b: i.mint_b.program,
        memo_program: spl_memo_interface::v3::id(),
        position_authority: i.owner,
        position: i.position,
        position_token_account: i.position_token_account,
        token_mint_a: i.pool.token_mint_a,
        token_mint_b: i.pool.token_mint_b,
        token_owner_account_a: ata_a,
        token_owner_account_b: ata_b,
        token_vault_a: i.pool.token_vault_a,
        token_vault_b: i.pool.token_vault_b,
        tick_array_lower: lower_array,
        tick_array_upper: upper_array,
    }
    .instruction(IncreaseLiquidityByTokenAmountsV2InstructionArgs {
        method: IncreaseLiquidityMethod::ByTokenAmounts {
            token_max_a: i.token_max_a,
            token_max_b: i.token_max_b,
            min_sqrt_price: bounds.min_sqrt_price,
            max_sqrt_price: bounds.max_sqrt_price,
        },
        remaining_accounts_info: None,
    });
    ix.program_id = state::program_id();
    Ok((accounts, ix))
}

/// A quoted deposit, as a build carries it out.
#[derive(Debug, Clone, Copy)]
pub struct Deposit {
    pub token_max_a: u64,
    pub token_max_b: u64,
    /// The sqrt price the deposit was quoted at.
    pub sqrt_price: u128,
    pub slippage_bps: u16,
}

#[derive(Debug, Clone, Copy)]
pub struct OpenParams {
    pub whirlpool: Pubkey,
    pub owner: Pubkey,
    /// The new position's mint: a fresh keypair the caller signs with.
    pub position_mint: Pubkey,
    pub tick_lower: i32,
    pub tick_upper: i32,
    pub deposit: Deposit,
    pub epoch: u64,
}

/// A position over `[tick_lower, tick_upper]` opened with the quoted deposit:
/// the tick arrays of its bounds initialized when missing, the position NFT
/// minted under Token-2022 with its metadata, and the deposit made.
pub fn open(snap: &Snapshot, p: &OpenParams) -> Step<Build> {
    let pool = state::whirlpool(
        &p.whirlpool,
        snap.stage(&[p.whirlpool])?.first().copied().flatten(),
    )?;
    let (lower, upper) = (p.tick_lower, p.tick_upper);
    check_range(&pool, lower, upper)?;
    let read = snap.stage(&[pool.token_mint_a, pool.token_mint_b])?;
    let mint_a = mint(&pool.token_mint_a, read.first().copied().flatten(), p.epoch)?;
    let mint_b = mint(&pool.token_mint_b, read.get(1).copied().flatten(), p.epoch)?;

    let position = state::position_address(&p.position_mint)?;
    let position_token_account = spl_associated_token_account_interface::address::get_associated_token_address_with_program_id(
        &p.owner,
        &p.position_mint,
        &token_2022_program(),
    );
    let (lower_start, lower_array) = state::tick_array_for(&p.whirlpool, lower, pool.tick_spacing)?;
    let (upper_start, upper_array) = state::tick_array_for(&p.whirlpool, upper, pool.tick_spacing)?;
    let (accounts, increase_ix) = increase(
        snap,
        &Increase {
            whirlpool: p.whirlpool,
            pool: &pool,
            mint_a: &mint_a,
            mint_b: &mint_b,
            owner: p.owner,
            position,
            position_token_account,
            lower,
            upper,
            token_max_a: p.deposit.token_max_a,
            token_max_b: p.deposit.token_max_b,
            sqrt_price: p.deposit.sqrt_price,
            slippage_bps: p.deposit.slippage_bps,
        },
    )?;
    let arrays = snap.stage(&[lower_array, upper_array])?;

    let mut instructions = accounts.create;
    let init_array = |array: Pubkey, start: i32| {
        let mut ix = InitializeDynamicTickArray {
            whirlpool: p.whirlpool,
            funder: p.owner,
            tick_array: array,
            system_program: solana_system_interface::program::id(),
        }
        .instruction(InitializeDynamicTickArrayInstructionArgs {
            start_tick_index: start,
            idempotent: false,
        });
        ix.program_id = state::program_id();
        ix
    };
    if arrays.first().copied().flatten().is_none() {
        instructions.push(init_array(lower_array, lower_start));
    }
    if arrays.get(1).copied().flatten().is_none() && lower_start != upper_start {
        instructions.push(init_array(upper_array, upper_start));
    }
    let mut open_ix = OpenPositionWithTokenExtensions {
        funder: p.owner,
        owner: p.owner,
        position,
        position_mint: p.position_mint,
        position_token_account,
        whirlpool: p.whirlpool,
        token2022_program: token_2022_program(),
        system_program: solana_system_interface::program::id(),
        associated_token_program: spl_associated_token_account_interface::program::id(),
        metadata_update_auth: METADATA_UPDATE_AUTH,
    }
    .instruction(OpenPositionWithTokenExtensionsInstructionArgs {
        tick_lower_index: lower,
        tick_upper_index: upper,
        with_token_metadata_extension: true,
    });
    open_ix.program_id = state::program_id();
    instructions.push(open_ix);
    instructions.push(increase_ix);
    instructions.extend(accounts.cleanup);

    let mut quote: Quote = vec![
        ("position", position.into()),
        ("tick_lower", lower.into()),
        ("tick_upper", upper.into()),
    ];
    quote.extend(mint_values(&pool, &mint_a, &mint_b));
    Ok(Build {
        instructions,
        quote,
    })
}

/// A position's whirlpool, mints and position token account: the reads every
/// action on an existing position starts with.
pub(crate) struct Held {
    pub position: Position,
    pub pool: Whirlpool,
    pub position_mint: Mint,
    pub mint_a: Mint,
    pub mint_b: Mint,
    pub position_token_account: Pubkey,
}

/// `position` and what it stands on; with `collects`, its reward mints and the
/// tick arrays of its bounds are read in the same stage as its mints.
pub(crate) fn held(
    snap: &Snapshot,
    position_key: &Pubkey,
    owner: &Pubkey,
    epoch: u64,
    collects: bool,
) -> Step<Held> {
    let position = state::position(
        position_key,
        snap.stage(&[*position_key])?.first().copied().flatten(),
    )?;
    let read = snap.stage(&[position.whirlpool, position.position_mint])?;
    let pool = state::whirlpool(&position.whirlpool, read.first().copied().flatten())?;
    let position_mint = mint(
        &position.position_mint,
        read.get(1).copied().flatten(),
        epoch,
    )?;
    let mut keys = vec![pool.token_mint_a, pool.token_mint_b];
    if collects {
        keys.extend(extra_for(&pool, &position)?);
    }
    let read = snap.stage(&keys)?;
    let mint_a = mint(&pool.token_mint_a, read.first().copied().flatten(), epoch)?;
    let mint_b = mint(&pool.token_mint_b, read.get(1).copied().flatten(), epoch)?;
    let position_token_account = tokens::ata(owner, &position_mint);
    Ok(Held {
        position,
        pool,
        position_mint,
        mint_a,
        mint_b,
        position_token_account,
    })
}

/// What an action on `position` reads beside its mints: the reward mints in
/// use and the two tick arrays holding its bounds.
pub(crate) fn extra_for(pool: &Whirlpool, position: &Position) -> Step<Vec<Pubkey>> {
    let mut keys: Vec<Pubkey> = pool
        .reward_infos
        .iter()
        .map(|r| r.mint)
        .filter(|m| *m != Pubkey::default())
        .collect();
    let (_, lower) = state::tick_array_for(
        &position.whirlpool,
        position.tick_lower_index,
        pool.tick_spacing,
    )?;
    let (_, upper) = state::tick_array_for(
        &position.whirlpool,
        position.tick_upper_index,
        pool.tick_spacing,
    )?;
    keys.push(lower);
    keys.push(upper);
    Ok(keys)
}

#[derive(Debug, Clone, Copy)]
pub struct IncreaseParams {
    pub position: Pubkey,
    pub owner: Pubkey,
    pub deposit: Deposit,
    pub epoch: u64,
}

/// The quoted deposit added to `position`, over its own range.
pub fn add(snap: &Snapshot, p: &IncreaseParams) -> Step<Build> {
    let h = held(snap, &p.position, &p.owner, p.epoch, false)?;
    let (accounts, ix) = increase(
        snap,
        &Increase {
            whirlpool: h.position.whirlpool,
            pool: &h.pool,
            mint_a: &h.mint_a,
            mint_b: &h.mint_b,
            owner: p.owner,
            position: p.position,
            position_token_account: h.position_token_account,
            lower: h.position.tick_lower_index,
            upper: h.position.tick_upper_index,
            token_max_a: p.deposit.token_max_a,
            token_max_b: p.deposit.token_max_b,
            sqrt_price: p.deposit.sqrt_price,
            slippage_bps: p.deposit.slippage_bps,
        },
    )?;
    let mut instructions = accounts.create;
    instructions.push(ix);
    instructions.extend(accounts.cleanup);
    let mut quote: Quote = vec![("whirlpool", h.position.whirlpool.into())];
    quote.extend(mint_values(&h.pool, &h.mint_a, &h.mint_b));
    Ok(Build {
        instructions,
        quote,
    })
}

#[derive(Debug, Clone, Copy)]
pub struct DecreaseParams {
    pub position: Pubkey,
    pub owner: Pubkey,
    /// The liquidity to take out: at most the position's.
    pub liquidity: u128,
    pub slippage_bps: u16,
    /// The least of each token the withdrawal must return, as quoted; `None`
    /// for a quote, which computes them from the pool now.
    pub minimums: Option<(u64, u64)>,
    pub epoch: u64,
}

pub(crate) fn decrease_ix(
    h: &Held,
    position: &Pubkey,
    owner: &Pubkey,
    liquidity: u128,
    token_min_a: u64,
    token_min_b: u64,
) -> Step<Instruction> {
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
    let mut ix = DecreaseLiquidityV2 {
        whirlpool: h.position.whirlpool,
        token_program_a: h.mint_a.program,
        token_program_b: h.mint_b.program,
        memo_program: spl_memo_interface::v3::id(),
        position_authority: *owner,
        position: *position,
        position_token_account: h.position_token_account,
        token_mint_a: h.pool.token_mint_a,
        token_mint_b: h.pool.token_mint_b,
        token_owner_account_a: tokens::ata(owner, &h.mint_a),
        token_owner_account_b: tokens::ata(owner, &h.mint_b),
        token_vault_a: h.pool.token_vault_a,
        token_vault_b: h.pool.token_vault_b,
        tick_array_lower: lower,
        tick_array_upper: upper,
    }
    .instruction(DecreaseLiquidityV2InstructionArgs {
        liquidity_amount: liquidity,
        token_min_a,
        token_min_b,
        remaining_accounts_info: None,
    });
    ix.program_id = state::program_id();
    Ok(ix)
}

/// `liquidity` taken out of `position` to the owner's token accounts.
pub fn remove(snap: &Snapshot, p: &DecreaseParams) -> Step<Build> {
    let h = held(snap, &p.position, &p.owner, p.epoch, false)?;
    if p.liquidity == 0 || p.liquidity > h.position.liquidity {
        return fail(format!(
            "the liquidity to remove ({}) must be above 0 and at most the position's ({})",
            p.liquidity, h.position.liquidity
        ));
    }
    let q = decrease_liquidity_quote(
        p.liquidity,
        p.slippage_bps,
        h.pool.sqrt_price,
        h.position.tick_lower_index,
        h.position.tick_upper_index,
        h.mint_a.transfer_fee,
        h.mint_b.transfer_fee,
    )
    .map_err(|e| Error::new(format!("withdrawal quote: {e}")))?;
    let wants = [
        Want {
            mint: h.mint_a,
            balance: None,
        },
        Want {
            mint: h.mint_b,
            balance: None,
        },
    ];
    let atas = snap.stage(&[
        tokens::ata(&p.owner, &h.mint_a),
        tokens::ata(&p.owner, &h.mint_b),
    ])?;
    let accounts = tokens::prepare(&p.owner, &wants, &atas)?;
    let (token_min_a, token_min_b) = p.minimums.unwrap_or((q.token_min_a, q.token_min_b));
    let ix = decrease_ix(
        &h,
        &p.position,
        &p.owner,
        q.liquidity_delta,
        token_min_a,
        token_min_b,
    )?;
    let mut instructions = accounts.create;
    instructions.push(ix);
    instructions.extend(accounts.cleanup);
    let mut quote: Quote = vec![
        ("liquidity", q.liquidity_delta.into()),
        ("token_est_a", q.token_est_a.into()),
        ("token_est_b", q.token_est_b.into()),
        ("token_min_a", token_min_a.into()),
        ("token_min_b", token_min_b.into()),
        ("whirlpool", h.position.whirlpool.into()),
    ];
    quote.extend(mint_values(&h.pool, &h.mint_a, &h.mint_b));
    Ok(Build {
        instructions,
        quote,
    })
}
