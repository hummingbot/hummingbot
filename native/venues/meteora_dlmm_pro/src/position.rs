//! Liquidity positions: a Token-2022 NFT whose position array holds 1 to 45
//! ranges ("slots"). Reads decode every slot. Builds open a position of one or
//! more ranges, deposit into slots, add and remove ranges, withdraw, claim,
//! close, and grant a delegate.
//!
//! An [`Actor`] names the NFT's owner and who signs: the owner, or a delegate
//! the owner approved on the NFT account. A delegate deposits from its own
//! token accounts and withdraws only into the owner's.

use anchor_lang::prelude::{AccountMeta, Pubkey};
use anchor_lang::solana_program::instruction::Instruction;
use anchor_lang::{InstructionData, ToAccountMetas};
use condor_tx_core::{Error, Result};
use dlmm_pro_commons::dlmm_pro::client::{accounts, args};
use dlmm_pro_commons::dlmm_pro::types::{
    AddLiquidityParameters, OpenPositionParameters, RemainingAccountsInfo,
    RemoveLiquidityByBpsParameters, RemovePositionParameters, TickRange,
};
use dlmm_pro_commons::{
    claimable_fees, derive_event_authority, derive_position, derive_tick_array,
    get_amounts_from_liquidity, get_liquidity_from_amount_x, get_liquidity_from_amount_y,
    get_sqrt_price_from_tick_id, pool_authority, tick_arrays_for_tick_ids, DynamicPositionArray,
    TickArray, MAX_TICK_ID, MIN_TICK_ID,
};
use meteora_dlmm::spl::{
    self, ASSOCIATED_TOKEN_PROGRAM_ID, MEMO_PROGRAM_ID, NATIVE_MINT, SYSTEM_PROGRAM_ID,
    TOKEN_2022_PROGRAM_ID,
};
use meteora_dlmm::token;

use crate::state::{self, Accounts, Pool};
use crate::{anchor, PROGRAM_ID};

/// The position array account of the position whose NFT is `nft_mint`.
pub fn address(nft_mint: &Pubkey) -> Pubkey {
    derive_position(*nft_mint)
}

/// `owner`'s token account for an NFT (position or limit order): Token-2022.
pub fn nft_account(nft_mint: &Pubkey, owner: &Pubkey) -> Pubkey {
    spl::ata(owner, nft_mint, &TOKEN_2022_PROGRAM_ID)
}

/// The tick arrays holding `tick_ids`, ascending: what the position and
/// limit-order instructions take after their accounts.
pub fn tick_arrays(pool: &Pool, tick_ids: &[i32]) -> Result<Vec<Pubkey>> {
    tick_arrays_for_tick_ids(pool.key, tick_ids, pool.state.pool.tick_spacing)
        .map_err(anchor("deriving tick arrays"))
}

/// Refuse a tick the pool's grid does not have.
pub fn check_tick(pool: &Pool, what: &str, tick_id: i32) -> Result<()> {
    let spacing = pool.state.pool.tick_spacing;
    if !TickArray::is_usable_tick_id(tick_id, spacing) {
        return Err(Error::new(format!(
            "{what} {tick_id} is not a tick of this pool: ticks are multiples of {spacing} from {MIN_TICK_ID} to {MAX_TICK_ID}"
        )));
    }
    Ok(())
}

/// The bitmap extension a liquidity or order instruction passes: only when
/// the pool has one and one of `tick_ids`' arrays lies outside the pool's
/// inline bitmap.
pub(crate) fn extension_for(pool: &Pool, tick_ids: &[i32]) -> Result<Option<Pubkey>> {
    let Some(key) = pool.bitmap_extension_key() else {
        return Ok(None);
    };
    for tick_id in tick_ids {
        let index = TickArray::get_tick_index_from_tick_id(*tick_id, pool.state.pool.tick_spacing)
            .map_err(anchor("locating a tick array"))?;
        if pool.state.pool.is_overflow_default_tick_array_bitmap(index) {
            return Ok(Some(key));
        }
    }
    Ok(None)
}

/// `initialize_tick_array` for each of `tick_ids`' arrays that is not among `read`.
pub(crate) fn init_missing_arrays(
    read: &Accounts,
    pool: &Pool,
    tick_ids: &[i32],
    funder: &Pubkey,
) -> Result<Vec<Instruction>> {
    let spacing = pool.state.pool.tick_spacing;
    let mut indexes = tick_ids
        .iter()
        .map(|id| TickArray::get_tick_index_from_tick_id(*id, spacing))
        .collect::<anchor_lang::Result<Vec<i32>>>()
        .map_err(anchor("locating a tick array"))?;
    indexes.sort_unstable();
    indexes.dedup();
    Ok(indexes
        .into_iter()
        .filter(|index| !read.exists(&derive_tick_array(pool.key, *index)))
        .map(|index| Instruction {
            program_id: PROGRAM_ID,
            accounts: accounts::InitializeTickArray {
                pool: pool.key,
                tick_array: derive_tick_array(pool.key, index),
                funder: *funder,
                system_program: SYSTEM_PROGRAM_ID,
                event_authority: derive_event_authority(),
                program: PROGRAM_ID,
            }
            .to_account_metas(None),
            data: args::InitializeTickArray { index }.data(),
        })
        .collect())
}

pub(crate) fn writable(keys: Vec<Pubkey>) -> impl Iterator<Item = AccountMeta> {
    keys.into_iter().map(|key| AccountMeta::new(key, false))
}

pub(crate) fn refuse_hooks(pool: &Pool) -> Result<()> {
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
    Ok(())
}

/// One range of a position.
#[derive(Debug, Clone)]
pub struct Slot {
    pub index: usize,
    pub tick_lower_id: i32,
    pub tick_upper_id: i32,
    pub liquidity: u128,
    pub unlocked_liquidity: u128,
    /// What the slot's liquidity is worth at the pool's price, rounded down.
    pub amount_x: u64,
    pub amount_y: u64,
}

/// A position as it is now.
#[derive(Debug, Clone)]
pub struct View {
    pub pool: Pubkey,
    pub nft_mint: Pubkey,
    pub layout_version: u16,
    pub delegate_permission: u32,
    /// How many slots the position array holds: a new range takes the next index.
    pub slot_count: usize,
    pub slots: Vec<Slot>,
    /// Fees a claim would pay; `None` when the slots' tick arrays were not read.
    pub fees: Option<(u64, u64)>,
}

/// The pool an account that starts `discriminator, pool` belongs to: a
/// position array's or a limit order's.
pub(crate) fn header_pool(data: &[u8], discriminator: &[u8], what: &str) -> Result<Pubkey> {
    if !data.starts_with(discriminator) {
        return Err(Error::new(format!("the account is not a DLMM Pro {what}")));
    }
    data.get(8..40)
        .and_then(|b| <[u8; 32]>::try_from(b).ok())
        .map(Pubkey::new_from_array)
        .ok_or_else(|| Error::new(format!("the {what} account is too short")))
}

/// The pool a position array account belongs to, read from its header.
pub fn pool_of(data: &[u8]) -> Result<Pubkey> {
    use anchor_lang::Discriminator;
    header_pool(
        data,
        dlmm_pro_commons::PositionArray::DISCRIMINATOR,
        "position",
    )
}

/// The position of `nft_mint` in `pool`, both among `read`. Fees need the
/// tick arrays of every slot's two ticks among `read` too.
pub fn read(read: &Accounts, pool: &Pool, nft_mint: &Pubkey) -> Result<View> {
    let key = address(nft_mint);
    let account = read.need(&key, "position")?;
    if account.owner != PROGRAM_ID {
        return Err(Error::new(format!(
            "{key} is not a DLMM Pro position: it is owned by {}",
            account.owner
        )));
    }
    let array = DynamicPositionArray::deserialize(&account.data, &pool.state.pool)
        .map_err(anchor(&format!("position {key}")))?;
    if array.fixed.pool != pool.key {
        return Err(Error::new(format!(
            "position {key} is in pool {}, not {}",
            array.fixed.pool, pool.key
        )));
    }
    let state = &pool.state.pool;
    let positions = array.positions.base_positions();
    let mut slots = Vec::new();
    for (index, p) in positions.iter().enumerate() {
        if p.tick_lower_id == p.tick_upper_id {
            continue;
        }
        let liquidity = p
            .total_liquidity()
            .map_err(anchor("summing a slot's liquidity"))?;
        let (amount_x, amount_y) = get_amounts_from_liquidity(
            liquidity,
            p.tick_lower_id,
            p.tick_upper_id,
            state.tick_current_id,
            state.sqrt_price,
            false,
        )
        .map_err(anchor("valuing a slot"))?;
        slots.push(Slot {
            index,
            tick_lower_id: p.tick_lower_id,
            tick_upper_id: p.tick_upper_id,
            liquidity,
            unlocked_liquidity: p.unlocked_liquidity,
            amount_x,
            amount_y,
        });
    }
    let tick_ids: Vec<i32> = slots
        .iter()
        .flat_map(|s| [s.tick_lower_id, s.tick_upper_id])
        .collect();
    let arrays = tick_arrays(pool, &tick_ids)?;
    let fees = if arrays.iter().all(|k| read.exists(k)) {
        let mut ticks = Vec::new();
        for k in &arrays {
            ticks.extend(state::tick_array(read, pool, k)?.ticks.base_ticks());
        }
        let live: Vec<_> = positions
            .iter()
            .filter(|p| p.tick_lower_id != p.tick_upper_id)
            .copied()
            .collect();
        Some(
            claimable_fees(state, &live, &ticks)
                .map_err(anchor("previewing the position's fees"))?,
        )
    } else {
        None
    };
    Ok(View {
        pool: array.fixed.pool,
        nft_mint: array.fixed.nft_mint,
        layout_version: array.fixed.layout_version,
        delegate_permission: array.fixed.delegate_permission,
        slot_count: positions.len(),
        slots,
        fees,
    })
}

/// The liquidity `cap_x` and `cap_y` fund in `[lower, upper)` at the pool's
/// price, and what a deposit of it takes of each token (rounded up, as the
/// program takes it).
pub fn liquidity_for(
    pool: &Pool,
    lower: i32,
    upper: i32,
    cap_x: u64,
    cap_y: u64,
) -> Result<(u128, u64, u64)> {
    let state = &pool.state.pool;
    let (sqrt_lower, sqrt_upper) = (
        get_sqrt_price_from_tick_id(lower),
        get_sqrt_price_from_tick_id(upper),
    );
    let from_x = |low, high| {
        get_liquidity_from_amount_x(low, high, cap_x).map_err(anchor("liquidity from token X"))
    };
    let from_y = |low, high| {
        get_liquidity_from_amount_y(low, high, cap_y).map_err(anchor("liquidity from token Y"))
    };
    let wide = if state.tick_current_id < lower {
        from_x(sqrt_lower, sqrt_upper)?
    } else if state.tick_current_id >= upper {
        from_y(sqrt_lower, sqrt_upper)?
    } else {
        match (
            from_x(state.sqrt_price, sqrt_upper)?,
            from_y(sqrt_lower, state.sqrt_price)?,
        ) {
            (Some(x), Some(y)) => Some(x.min(y)),
            (x, y) => x.or(y),
        }
    };
    let liquidity = wide.and_then(|l| u128::try_from(l).ok()).ok_or_else(|| {
        Error::new("the range is empty or the liquidity does not fit: check the ticks and amounts")
    })?;
    if liquidity == 0 {
        return Err(Error::new(
            "the amounts fund no liquidity in this range at the pool's price: a range above the price takes the base token, one below it the quote token",
        ));
    }
    let (x, y) = get_amounts_from_liquidity(
        liquidity,
        lower,
        upper,
        state.tick_current_id,
        state.sqrt_price,
        true,
    )
    .map_err(anchor("the deposit's amounts"))?;
    Ok((liquidity, x, y))
}

/// Who acts on a position: its NFT's owner and the signer (the owner, or a
/// delegate).
#[derive(Debug, Clone)]
pub struct Actor {
    pub owner: Pubkey,
    pub signer: Pubkey,
    pub nft_mint: Pubkey,
}

impl Actor {
    fn is_owner(&self) -> bool {
        self.owner == self.signer
    }

    fn nft_account(&self) -> Pubkey {
        nft_account(&self.nft_mint, &self.owner)
    }
}

/// The program's position delegate permission bits.
pub mod permission {
    pub const ADD_LIQUIDITY: u32 = 1;
    pub const REMOVE_LIQUIDITY: u32 = 2;
    pub const CLAIM_FEE: u32 = 4;
    pub const CLAIM_REWARD: u32 = 8;
    pub const UPDATE_POSITION_RANGE: u32 = 16;
    pub const ALL: u32 = 31;
    /// A limit order's one bit.
    pub const CANCEL_LIMIT_ORDER: u32 = 1;
}

/// Refuse a delegate the position does not let do `needed`.
fn allow(view: &View, actor: &Actor, needed: u32, what: &str) -> Result<()> {
    if actor.is_owner() || view.delegate_permission & needed == needed {
        return Ok(());
    }
    Err(Error::new(format!(
        "{} is not the owner of position {} and its delegate permissions ({:#07b}) do not allow {what}",
        actor.signer, view.nft_mint, view.delegate_permission
    )))
}

struct Tokens {
    user_x: Pubkey,
    user_y: Pubkey,
    program_x: Pubkey,
    program_y: Pubkey,
    pre: Vec<Instruction>,
    post: Vec<Instruction>,
}

/// The token accounts an instruction moves tokens through, created when
/// missing (the signer pays). A deposit (`wrap` set) draws on the signer's,
/// with `wrap` lamports of SOL wrapped before and the rest unwrapped after. A
/// withdrawal pays into the owner's; its SOL is unwrapped only when the
/// owner signs (a delegate cannot close the owner's account).
fn tokens(read: &Accounts, pool: &Pool, actor: &Actor, wrap: Option<(u64, u64)>) -> Tokens {
    let state = &pool.state.pool;
    let (program_x, program_y) = (pool.mint_x.owner, pool.mint_y.owner);
    let holder = if wrap.is_some() {
        actor.signer
    } else {
        actor.owner
    };
    let user_x = spl::ata(&holder, &state.token_x_mint, &program_x);
    let user_y = spl::ata(&holder, &state.token_y_mint, &program_y);
    let (wrap_x, wrap_y) = wrap.unwrap_or((0, 0));
    let mut pre = Vec::new();
    let mut post = Vec::new();
    let sides = [
        (state.token_x_mint, program_x, user_x, wrap_x),
        (state.token_y_mint, program_y, user_y, wrap_y),
    ];
    for (mint, program, account, lamports) in sides {
        if !read.exists(&account) {
            pre.push(spl::create_ata_idempotent(
                &actor.signer,
                &holder,
                &mint,
                &program,
            ));
        }
        if mint == NATIVE_MINT {
            if lamports > 0 {
                pre.extend(spl::wrap_sol(&actor.signer, &account, lamports));
            }
            if holder == actor.signer {
                post.push(spl::unwrap_sol(&actor.signer));
            }
        }
    }
    Tokens {
        user_x,
        user_y,
        program_x,
        program_y,
        pre,
        post,
    }
}

fn with_slippage(amount: u64, slippage_bps: u64) -> Result<u64> {
    let padded = u128::from(amount) * u128::from(10_000 + slippage_bps) / 10_000;
    u64::try_from(padded).map_err(|_| {
        Error::new("the amount with its slippage is more than a token amount can hold")
    })
}

fn bitmap(indexes: &[usize]) -> Result<u64> {
    let mut bits = 0u64;
    for index in indexes {
        let bit = u32::try_from(*index)
            .ok()
            .and_then(|i| 1u64.checked_shl(i))
            .ok_or_else(|| Error::new(format!("slot index {index} is out of range")))?;
        bits |= bit;
    }
    Ok(bits)
}

/// A range to open or add, and the most of each token to put in it.
#[derive(Debug, Clone, Copy)]
pub struct RangeDeposit {
    pub lower: i32,
    pub upper: i32,
    pub cap_x: u64,
    pub cap_y: u64,
}

/// What a deposit puts in each slot: `(liquidity, x, y)`.
pub type Funded = Vec<(u128, u64, u64)>;

fn check_range(pool: &Pool, lower: i32, upper: i32) -> Result<()> {
    check_tick(pool, "the lower tick", lower)?;
    check_tick(pool, "the upper tick", upper)?;
    if lower >= upper {
        return Err(Error::new(format!(
            "the lower tick ({lower}) must be below the upper tick ({upper})"
        )));
    }
    Ok(())
}

fn fund(pool: &Pool, ranges: &[(i32, i32, u64, u64)]) -> Result<Funded> {
    ranges
        .iter()
        .map(|(lower, upper, cap_x, cap_y)| {
            liquidity_for(pool, *lower, *upper, *cap_x, *cap_y)
                .map_err(|e| Error::new(format!("range [{lower}, {upper}): {e}")))
        })
        .collect()
}

/// The `add_liquidity` of `funded` into slots `indexes`, whose ticks are `ticks`.
#[allow(clippy::too_many_arguments)]
fn add_ix(
    pool: &Pool,
    actor: &Actor,
    t: &Tokens,
    ticks: &[i32],
    indexes: &[usize],
    funded: &Funded,
    slippage_bps: u64,
    layout: Option<u16>,
) -> Result<Instruction> {
    let state = &pool.state.pool;
    let max_x = with_slippage(funded.iter().map(|f| f.1).sum(), slippage_bps)?;
    let max_y = with_slippage(funded.iter().map(|f| f.2).sum(), slippage_bps)?;
    // The program takes the liquidities in slot order.
    let mut pairs: Vec<(usize, u128)> = indexes
        .iter()
        .copied()
        .zip(funded.iter().map(|f| f.0))
        .collect();
    pairs.sort_unstable_by_key(|(i, _)| *i);
    let mut metas = accounts::AddLiquidity {
        pool: pool.key,
        position: address(&actor.nft_mint),
        nft_account: actor.nft_account(),
        tick_array_bitmap_extension: extension_for(pool, ticks)?,
        user_token_x: t.user_x,
        user_token_y: t.user_y,
        reserve_x: state.reserve_x,
        reserve_y: state.reserve_y,
        token_x_mint: state.token_x_mint,
        token_y_mint: state.token_y_mint,
        signer: actor.signer,
        token_x_program: t.program_x,
        token_y_program: t.program_y,
        event_authority: derive_event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    metas.extend(writable(tick_arrays(pool, ticks)?));
    Ok(Instruction {
        program_id: PROGRAM_ID,
        accounts: metas,
        data: args::AddLiquidity {
            parameters: AddLiquidityParameters {
                max_amount_x: max_x,
                max_amount_y: max_y,
                expected_layout_version: layout,
                bitmap: bitmap(indexes)?,
                liquidities: pairs.into_iter().map(|(_, l)| l).collect(),
            },
            remaining_account_info: RemainingAccountsInfo { slices: vec![] },
        }
        .data(),
    })
}

fn deposit_tokens(
    read: &Accounts,
    pool: &Pool,
    actor: &Actor,
    funded: &Funded,
    slippage_bps: u64,
) -> Result<Tokens> {
    let x = with_slippage(funded.iter().map(|f| f.1).sum(), slippage_bps)?;
    let y = with_slippage(funded.iter().map(|f| f.2).sum(), slippage_bps)?;
    Ok(tokens(read, pool, actor, Some((x, y))))
}

fn flat(ranges: &[RangeDeposit]) -> Vec<(i32, i32, u64, u64)> {
    ranges
        .iter()
        .map(|r| (r.lower, r.upper, r.cap_x, r.cap_y))
        .collect()
}

fn range_ticks(ranges: &[RangeDeposit]) -> Vec<i32> {
    ranges.iter().flat_map(|r| [r.lower, r.upper]).collect()
}

/// Open a position of `ranges` for the new `actor.nft_mint` (which signs) and
/// deposit into every range: one transaction. Missing tick arrays are
/// initialised first. The owner signs and pays.
pub fn open(
    read: &Accounts,
    pool: &Pool,
    actor: &Actor,
    ranges: &[RangeDeposit],
    slippage_bps: u64,
) -> Result<(Vec<Instruction>, Funded)> {
    refuse_hooks(pool)?;
    if !actor.is_owner() {
        return Err(Error::new("a position is opened by its owner"));
    }
    if ranges.is_empty() || ranges.len() > MAX_RANGES {
        return Err(Error::new(format!(
            "a position holds 1 to {MAX_RANGES} ranges, not {}",
            ranges.len()
        )));
    }
    for r in ranges {
        check_range(pool, r.lower, r.upper)?;
    }
    let funded = fund(pool, &flat(ranges))?;
    let ticks = range_ticks(ranges);
    let t = deposit_tokens(read, pool, actor, &funded, slippage_bps)?;
    let mut ixs = init_missing_arrays(read, pool, &ticks, &actor.signer)?;
    ixs.extend(t.pre.iter().cloned());
    let mut metas = accounts::OpenPosition {
        pool: pool.key,
        pool_authority: pool_authority::ID,
        nft_mint: actor.nft_mint,
        nft_account: actor.nft_account(),
        position: address(&actor.nft_mint),
        owner: actor.owner,
        payer: actor.signer,
        token_program: TOKEN_2022_PROGRAM_ID,
        system_program: SYSTEM_PROGRAM_ID,
        associated_token_program: ASSOCIATED_TOKEN_PROGRAM_ID,
        event_authority: derive_event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    metas.extend(writable(tick_arrays(pool, &ticks)?));
    ixs.push(Instruction {
        program_id: PROGRAM_ID,
        accounts: metas,
        data: args::OpenPosition {
            parameters: OpenPositionParameters {
                tick_ranges: ranges
                    .iter()
                    .map(|r| TickRange {
                        tick_lower_id: r.lower,
                        tick_upper_id: r.upper,
                    })
                    .collect(),
            },
        }
        .data(),
    });
    let indexes: Vec<usize> = (0..ranges.len()).collect();
    ixs.push(add_ix(
        pool,
        actor,
        &t,
        &ticks,
        &indexes,
        &funded,
        slippage_bps,
        None,
    )?);
    ixs.extend(t.post);
    Ok((ixs, funded))
}

/// The most ranges a position holds.
pub const MAX_RANGES: usize = 45;

fn slot(view: &View, index: usize) -> Result<&Slot> {
    view.slots
        .iter()
        .find(|s| s.index == index)
        .ok_or_else(|| Error::new(format!("position {} has no slot {index}", view.nft_mint)))
}

/// Deposit into existing slots: `(slot index, cap X, cap Y)` each.
pub fn deposit(
    read: &Accounts,
    pool: &Pool,
    view: &View,
    actor: &Actor,
    deposits: &[(usize, u64, u64)],
    slippage_bps: u64,
) -> Result<(Vec<Instruction>, Funded)> {
    refuse_hooks(pool)?;
    allow(view, actor, permission::ADD_LIQUIDITY, "a deposit")?;
    if deposits.is_empty() {
        return Err(Error::new("a deposit names at least one slot"));
    }
    let mut ranges = Vec::new();
    for (index, cap_x, cap_y) in deposits {
        let s = slot(view, *index)?;
        ranges.push((s.tick_lower_id, s.tick_upper_id, *cap_x, *cap_y));
    }
    let funded = fund(pool, &ranges)?;
    let ticks: Vec<i32> = ranges.iter().flat_map(|r| [r.0, r.1]).collect();
    let indexes: Vec<usize> = deposits.iter().map(|d| d.0).collect();
    let t = deposit_tokens(read, pool, actor, &funded, slippage_bps)?;
    let mut ixs = t.pre.clone();
    ixs.push(add_ix(
        pool,
        actor,
        &t,
        &ticks,
        &indexes,
        &funded,
        slippage_bps,
        Some(view.layout_version),
    )?);
    ixs.extend(t.post);
    Ok((ixs, funded))
}

/// Append `ranges` to a position and deposit into them: one transaction. The
/// signer (owner, or a delegate allowed to change ranges and add) pays the
/// extra rent; the program creates missing tick arrays.
pub fn expand(
    read: &Accounts,
    pool: &Pool,
    view: &View,
    actor: &Actor,
    ranges: &[RangeDeposit],
    slippage_bps: u64,
) -> Result<(Vec<Instruction>, Funded)> {
    refuse_hooks(pool)?;
    allow(
        view,
        actor,
        permission::UPDATE_POSITION_RANGE | permission::ADD_LIQUIDITY,
        "adding ranges",
    )?;
    if ranges.is_empty() || view.slot_count + ranges.len() > MAX_RANGES {
        return Err(Error::new(format!(
            "position {} holds {} ranges: it can take 1 to {} more, not {}",
            view.nft_mint,
            view.slot_count,
            MAX_RANGES - view.slot_count.min(MAX_RANGES),
            ranges.len()
        )));
    }
    for r in ranges {
        check_range(pool, r.lower, r.upper)?;
    }
    let funded = fund(pool, &flat(ranges))?;
    let ticks = range_ticks(ranges);
    let t = deposit_tokens(read, pool, actor, &funded, slippage_bps)?;
    let mut ixs = t.pre.clone();
    let mut metas = accounts::ExpandPosition {
        pool: pool.key,
        position: address(&actor.nft_mint),
        nft_account: actor.nft_account(),
        signer: actor.signer,
        payer: actor.signer,
        system_program: SYSTEM_PROGRAM_ID,
        event_authority: derive_event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    metas.extend(writable(tick_arrays(pool, &ticks)?));
    ixs.push(Instruction {
        program_id: PROGRAM_ID,
        accounts: metas,
        data: args::ExpandPosition {
            parameters: OpenPositionParameters {
                tick_ranges: ranges
                    .iter()
                    .map(|r| TickRange {
                        tick_lower_id: r.lower,
                        tick_upper_id: r.upper,
                    })
                    .collect(),
            },
        }
        .data(),
    });
    let indexes: Vec<usize> = (view.slot_count..view.slot_count + ranges.len()).collect();
    // The expand changes the layout version: the deposit skips the check.
    ixs.push(add_ix(
        pool,
        actor,
        &t,
        &ticks,
        &indexes,
        &funded,
        slippage_bps,
        None,
    )?);
    ixs.extend(t.post);
    Ok((ixs, funded))
}

fn slots_of<'a>(view: &'a View, indexes: Option<&[usize]>) -> Result<Vec<&'a Slot>> {
    match indexes {
        None => Ok(view.slots.iter().collect()),
        Some([]) => Err(Error::new("name at least one slot")),
        Some(indexes) => indexes.iter().map(|i| slot(view, *i)).collect(),
    }
}

fn ticks_of(slots: &[&Slot]) -> Vec<i32> {
    slots
        .iter()
        .flat_map(|s| [s.tick_lower_id, s.tick_upper_id])
        .collect()
}

fn remove_ix(
    pool: &Pool,
    view: &View,
    actor: &Actor,
    t: &Tokens,
    bps: u16,
    slots: &[&Slot],
    selected: Option<u64>,
) -> Result<Instruction> {
    let state = &pool.state.pool;
    let ticks = ticks_of(slots);
    let mut metas = accounts::RemoveLiquidityByBps {
        pool: pool.key,
        pool_authority: pool_authority::ID,
        position: address(&actor.nft_mint),
        nft_account: actor.nft_account(),
        tick_array_bitmap_extension: extension_for(pool, &ticks)?,
        user_token_x: t.user_x,
        user_token_y: t.user_y,
        reserve_x: state.reserve_x,
        reserve_y: state.reserve_y,
        token_x_mint: state.token_x_mint,
        token_y_mint: state.token_y_mint,
        signer: actor.signer,
        token_x_program: t.program_x,
        token_y_program: t.program_y,
        memo_program: MEMO_PROGRAM_ID,
        event_authority: derive_event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    metas.extend(writable(tick_arrays(pool, &ticks)?));
    Ok(Instruction {
        program_id: PROGRAM_ID,
        accounts: metas,
        data: args::RemoveLiquidityByBps {
            parameters: RemoveLiquidityByBpsParameters {
                min_amount_x: 0,
                min_amount_y: 0,
                expected_layout_version: Some(view.layout_version),
                bps,
                bitmap: selected,
            },
            remaining_account_info: RemainingAccountsInfo { slices: vec![] },
        }
        .data(),
    })
}

fn refresh_ix(pool: &Pool, actor: &Actor, slots: &[&Slot]) -> Result<Instruction> {
    let indexes: Vec<usize> = slots.iter().map(|s| s.index).collect();
    let mut metas = accounts::RefreshFeesAndRewards {
        pool: pool.key,
        position: address(&actor.nft_mint),
        nft_account: actor.nft_account(),
        signer: actor.signer,
        event_authority: derive_event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    metas.extend(writable(tick_arrays(pool, &ticks_of(slots))?));
    Ok(Instruction {
        program_id: PROGRAM_ID,
        accounts: metas,
        data: args::RefreshFeesAndRewards {
            bitmap: bitmap(&indexes)?,
        }
        .data(),
    })
}

fn claim_ix(pool: &Pool, actor: &Actor, t: &Tokens) -> Instruction {
    let state = &pool.state.pool;
    Instruction {
        program_id: PROGRAM_ID,
        accounts: accounts::ClaimFee {
            pool: pool.key,
            pool_authority: pool_authority::ID,
            position: address(&actor.nft_mint),
            nft_account: actor.nft_account(),
            signer: actor.signer,
            reserve_x: state.reserve_x,
            reserve_y: state.reserve_y,
            user_token_x: t.user_x,
            user_token_y: t.user_y,
            token_x_mint: state.token_x_mint,
            token_y_mint: state.token_y_mint,
            token_x_program: t.program_x,
            token_y_program: t.program_y,
            memo_program: MEMO_PROGRAM_ID,
            event_authority: derive_event_authority(),
            program: PROGRAM_ID,
        }
        .to_account_metas(None),
        data: args::ClaimFee {
            min_amount_x: 0,
            min_amount_y: 0,
            remaining_account_info: RemainingAccountsInfo { slices: vec![] },
        }
        .data(),
    }
}

/// Withdraw `bps` (1 to 10,000) of the unlocked liquidity of `slots` (every
/// slot when `None`).
pub fn remove(
    read: &Accounts,
    pool: &Pool,
    view: &View,
    actor: &Actor,
    bps: u16,
    slots: Option<&[usize]>,
) -> Result<Vec<Instruction>> {
    refuse_hooks(pool)?;
    allow(view, actor, permission::REMOVE_LIQUIDITY, "a withdrawal")?;
    if !(1..=10_000).contains(&bps) {
        return Err(Error::new(format!(
            "a remove takes 1 to 10000 bps, not {bps}"
        )));
    }
    let chosen = slots_of(view, slots)?;
    let selected = slots.map(bitmap).transpose()?;
    let t = tokens(read, pool, actor, None);
    let mut ixs = t.pre.clone();
    ixs.push(remove_ix(pool, view, actor, &t, bps, &chosen, selected)?);
    ixs.extend(t.post);
    Ok(ixs)
}

/// Refresh every range, then claim the position's fees.
pub fn collect(
    read: &Accounts,
    pool: &Pool,
    view: &View,
    actor: &Actor,
) -> Result<Vec<Instruction>> {
    refuse_hooks(pool)?;
    allow(view, actor, permission::CLAIM_FEE, "claiming fees")?;
    let all = slots_of(view, None)?;
    let t = tokens(read, pool, actor, None);
    let mut ixs = t.pre.clone();
    ixs.push(refresh_ix(pool, actor, &all)?);
    ixs.push(claim_ix(pool, actor, &t));
    ixs.extend(t.post);
    Ok(ixs)
}

/// Empty slots `indexes` (withdraw all, claim the position's fees) and delete
/// them, returning their rent to the owner: one transaction.
pub fn remove_ranges(
    read: &Accounts,
    pool: &Pool,
    view: &View,
    actor: &Actor,
    indexes: &[usize],
) -> Result<Vec<Instruction>> {
    refuse_hooks(pool)?;
    allow(
        view,
        actor,
        permission::UPDATE_POSITION_RANGE | permission::REMOVE_LIQUIDITY | permission::CLAIM_FEE,
        "removing ranges",
    )?;
    let chosen = slots_of(view, Some(indexes))?;
    if chosen.len() == view.slots.len() {
        return Err(Error::new(format!(
            "removing every range of position {} would leave it empty: close it instead",
            view.nft_mint
        )));
    }
    if chosen.iter().any(|s| s.liquidity != s.unlocked_liquidity) {
        return Err(Error::new(
            "a range holding locked or vesting liquidity cannot be removed",
        ));
    }
    let selected = bitmap(indexes)?;
    let t = tokens(read, pool, actor, None);
    let mut ixs = t.pre.clone();
    if chosen.iter().any(|s| s.liquidity > 0) {
        ixs.push(remove_ix(
            pool,
            view,
            actor,
            &t,
            10_000,
            &chosen,
            Some(selected),
        )?);
    }
    ixs.push(refresh_ix(pool, actor, &chosen)?);
    ixs.push(claim_ix(pool, actor, &t));
    let mut metas = accounts::RemovePosition {
        pool: pool.key,
        position: address(&actor.nft_mint),
        nft_account: actor.nft_account(),
        signer: actor.signer,
        rent_receiver: actor.owner,
        event_authority: derive_event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    metas.extend(writable(tick_arrays(pool, &ticks_of(&chosen))?));
    ixs.push(Instruction {
        program_id: PROGRAM_ID,
        accounts: metas,
        data: args::RemovePosition {
            parameters: RemovePositionParameters {
                expected_layout_version: Some(view.layout_version),
                bitmap: selected,
            },
        }
        .data(),
    });
    ixs.extend(t.post);
    Ok(ixs)
}

/// Withdraw everything, claim the fees and close the position, burning its
/// NFT and returning its rent: one transaction. Only the owner closes.
pub fn close(read: &Accounts, pool: &Pool, view: &View, actor: &Actor) -> Result<Vec<Instruction>> {
    refuse_hooks(pool)?;
    if !actor.is_owner() {
        return Err(Error::new(format!(
            "only the owner closes position {}: a delegate can withdraw and claim",
            view.nft_mint
        )));
    }
    if view
        .slots
        .iter()
        .any(|s| s.liquidity != s.unlocked_liquidity)
    {
        return Err(Error::new(format!(
            "position {} holds locked or vesting liquidity: it cannot be closed",
            view.nft_mint
        )));
    }
    let all = slots_of(view, None)?;
    let t = tokens(read, pool, actor, None);
    let mut ixs = t.pre.clone();
    if all.iter().any(|s| s.liquidity > 0) {
        ixs.push(remove_ix(pool, view, actor, &t, 10_000, &all, None)?);
    }
    ixs.push(refresh_ix(pool, actor, &all)?);
    ixs.push(claim_ix(pool, actor, &t));
    let mut metas = accounts::ClosePosition {
        nft_mint: actor.nft_mint,
        nft_account: actor.nft_account(),
        pool: pool.key,
        position: address(&actor.nft_mint),
        pool_authority: pool_authority::ID,
        rent_receiver: actor.owner,
        owner: actor.owner,
        token_program: TOKEN_2022_PROGRAM_ID,
        event_authority: derive_event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    metas.extend(writable(tick_arrays(pool, &ticks_of(&all))?));
    ixs.push(Instruction {
        program_id: PROGRAM_ID,
        accounts: metas,
        data: args::ClosePosition {}.data(),
    });
    ixs.extend(t.post);
    Ok(ixs)
}

/// Token-2022 `Approve` of zero (or `Revoke` with no delegate) on an NFT
/// account: the program honours only a delegate approved for zero.
fn approve_ix(nft_account: &Pubkey, owner: &Pubkey, delegate: Option<&Pubkey>) -> Instruction {
    match delegate {
        Some(delegate) => {
            let mut data = vec![4u8];
            data.extend_from_slice(&0u64.to_le_bytes());
            Instruction {
                program_id: TOKEN_2022_PROGRAM_ID,
                accounts: vec![
                    AccountMeta::new(*nft_account, false),
                    AccountMeta::new_readonly(*delegate, false),
                    AccountMeta::new_readonly(*owner, true),
                ],
                data,
            }
        }
        None => Instruction {
            program_id: TOKEN_2022_PROGRAM_ID,
            accounts: vec![
                AccountMeta::new(*nft_account, false),
                AccountMeta::new_readonly(*owner, true),
            ],
            data: vec![5u8],
        },
    }
}

/// Approve `delegate` on the NFT account of a position (`is_order` false) or
/// a limit order and set what it may do; with no delegate, revoke and clear
/// the permissions. The owner signs.
pub fn set_delegate(
    owner: &Pubkey,
    nft_mint: &Pubkey,
    is_order: bool,
    delegate: Option<&Pubkey>,
    permission: u32,
) -> Result<Vec<Instruction>> {
    let max = if is_order {
        permission::CANCEL_LIMIT_ORDER
    } else {
        permission::ALL
    };
    if permission & !max != 0 {
        return Err(Error::new(format!(
            "permission {permission} has bits the program does not define: at most {max}"
        )));
    }
    let permission = if delegate.is_some() { permission } else { 0 };
    let nft = nft_account(nft_mint, owner);
    let update = if is_order {
        Instruction {
            program_id: PROGRAM_ID,
            accounts: accounts::UpdateLimitOrderDelegatePermission {
                limit_order: crate::order::address(nft_mint),
                nft_account: nft,
                owner: *owner,
                event_authority: derive_event_authority(),
                program: PROGRAM_ID,
            }
            .to_account_metas(None),
            data: args::UpdateLimitOrderDelegatePermission { permission }.data(),
        }
    } else {
        Instruction {
            program_id: PROGRAM_ID,
            accounts: accounts::UpdatePositionDelegatePermission {
                position: address(nft_mint),
                nft_account: nft,
                owner: *owner,
                event_authority: derive_event_authority(),
                program: PROGRAM_ID,
            }
            .to_account_metas(None),
            data: args::UpdatePositionDelegatePermission { permission }.data(),
        }
    };
    Ok(vec![approve_ix(&nft, owner, delegate), update])
}
