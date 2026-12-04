//! Limit orders: one token resting on 1 to 25 ticks of one side, held by a
//! Token-2022 NFT. A fill is paid only when the owner cancels the tick.

use anchor_lang::prelude::Pubkey;
use anchor_lang::solana_program::instruction::Instruction;
use anchor_lang::{Discriminator, InstructionData, ToAccountMetas};
use condor_tx_core::{Error, Result};
use dlmm_pro_commons::dlmm_pro::client::{accounts, args};
use dlmm_pro_commons::dlmm_pro::types::{
    CancelLimitOrderParameters, OpenLimitOrderParameters, RemainingAccountsInfo,
    TickLimitOrderAmount,
};
use dlmm_pro_commons::{
    derive_event_authority, derive_limit_order, pool_authority, DynamicLimitOrder,
};
use meteora_dlmm::spl::{
    self, ASSOCIATED_TOKEN_PROGRAM_ID, MEMO_PROGRAM_ID, NATIVE_MINT, SYSTEM_PROGRAM_ID,
    TOKEN_2022_PROGRAM_ID,
};

use crate::position::{
    check_tick, extension_for, header_pool, init_missing_arrays, nft_account, refuse_hooks,
    tick_arrays, writable,
};
use crate::state::{Accounts, Pool};
use crate::{anchor, PROGRAM_ID};

/// The most ticks one order rests on.
pub const MAX_TICKS: usize = 25;

/// The limit order account of the order whose NFT is `nft_mint`.
pub fn address(nft_mint: &Pubkey) -> Pubkey {
    derive_limit_order(*nft_mint)
}

/// The pool a limit order account belongs to, read from its header.
pub fn pool_of(data: &[u8]) -> Result<Pubkey> {
    header_pool(
        data,
        dlmm_pro_commons::LimitOrder::DISCRIMINATOR,
        "limit order",
    )
}

/// One tick of an order as its account holds it.
#[derive(Debug, Clone)]
pub struct Leg {
    pub tick_id: i32,
    pub is_ask: bool,
    /// What was placed on the tick, in the order's token.
    pub amount: u64,
}

#[derive(Debug, Clone)]
pub struct View {
    pub pool: Pubkey,
    pub nft_mint: Pubkey,
    pub legs: Vec<Leg>,
}

/// The order of `nft_mint`, among `read`. Legs already cancelled are left out.
pub fn read(read: &Accounts, nft_mint: &Pubkey) -> Result<View> {
    let key = address(nft_mint);
    let account = read.need(&key, "limit order")?;
    if account.owner != PROGRAM_ID {
        return Err(Error::new(format!(
            "{key} is not a DLMM Pro limit order: it is owned by {}",
            account.owner
        )));
    }
    let order = DynamicLimitOrder::deserialize(&account.data)
        .map_err(anchor(&format!("limit order {key}")))?;
    Ok(View {
        pool: order.fixed.pool,
        nft_mint: order.fixed.nft_mint,
        legs: order
            .orders
            .iter()
            .filter(|leg| !leg.is_empty())
            .map(|leg| Leg {
                tick_id: leg.tick_id,
                is_ask: leg.is_ask(),
                amount: leg.amount,
            })
            .collect(),
    })
}

/// Place an order for the new `nft_mint` (which signs): `legs` are `(tick,
/// amount)` of token X above the price (`is_ask`) or token Y at or below it.
/// One transaction; missing tick arrays are initialised first.
pub fn open(
    read: &Accounts,
    pool: &Pool,
    owner: &Pubkey,
    nft_mint: &Pubkey,
    is_ask: bool,
    legs: &[(i32, u64)],
    user_token_exists: bool,
) -> Result<Vec<Instruction>> {
    refuse_hooks(pool)?;
    if legs.is_empty() || legs.len() > MAX_TICKS {
        return Err(Error::new(format!(
            "a limit order rests on 1 to {MAX_TICKS} ticks, not {}",
            legs.len()
        )));
    }
    let state = &pool.state.pool;
    let mut total: u64 = 0;
    for (tick_id, amount) in legs {
        check_tick(pool, "an order tick", *tick_id)?;
        if *amount == 0 {
            return Err(Error::new(format!(
                "the order's amount at tick {tick_id} is zero"
            )));
        }
        if is_ask && *tick_id <= state.tick_current_id {
            return Err(Error::new(format!(
                "an ask rests above the pool's tick ({}): tick {tick_id} is not",
                state.tick_current_id
            )));
        }
        if !is_ask && *tick_id > state.tick_current_id {
            return Err(Error::new(format!(
                "a bid rests at or below the pool's tick ({}): tick {tick_id} is not",
                state.tick_current_id
            )));
        }
        total = total
            .checked_add(*amount)
            .ok_or_else(|| Error::new("the order's total is more than a token amount can hold"))?;
    }
    // The program takes the ticks strictly ascending.
    let mut legs = legs.to_vec();
    legs.sort_unstable_by_key(|(id, _)| *id);
    let ids: Vec<i32> = legs.iter().map(|(id, _)| *id).collect();
    if ids.windows(2).any(|w| w.first() == w.get(1)) {
        return Err(Error::new("an order names each tick once"));
    }
    let (mint, program, reserve) = if is_ask {
        (state.token_x_mint, pool.mint_x.owner, state.reserve_x)
    } else {
        (state.token_y_mint, pool.mint_y.owner, state.reserve_y)
    };
    let user_token = spl::ata(owner, &mint, &program);
    let mut ixs = init_missing_arrays(read, pool, &ids, owner)?;
    if !user_token_exists {
        ixs.push(spl::create_ata_idempotent(owner, owner, &mint, &program));
    }
    if mint == NATIVE_MINT {
        ixs.extend(spl::wrap_sol(owner, &user_token, total));
    }
    let mut metas = accounts::OpenLimitOrder {
        pool: pool.key,
        pool_authority: pool_authority::ID,
        nft_mint: *nft_mint,
        nft_account: nft_account(nft_mint, owner),
        tick_array_bitmap_extension: extension_for(pool, &ids)?,
        reserve,
        token_mint: mint,
        limit_order: address(nft_mint),
        user_token,
        referral: None,
        payer: *owner,
        owner: *owner,
        token_program: program,
        token2022_program: TOKEN_2022_PROGRAM_ID,
        system_program: SYSTEM_PROGRAM_ID,
        associated_token_program: ASSOCIATED_TOKEN_PROGRAM_ID,
        event_authority: derive_event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    metas.extend(writable(tick_arrays(pool, &ids)?));
    ixs.push(Instruction {
        program_id: PROGRAM_ID,
        accounts: metas,
        data: args::OpenLimitOrder {
            parameters: OpenLimitOrderParameters {
                is_ask_side: is_ask,
                max_amount: total,
                relative_tick: None,
                ticks: legs
                    .iter()
                    .map(|(id, amount)| TickLimitOrderAmount {
                        id: *id,
                        amount: *amount,
                    })
                    .collect(),
            },
            remaining_account_info: RemainingAccountsInfo { slices: vec![] },
        }
        .data(),
    });
    if mint == NATIVE_MINT {
        ixs.push(spl::unwrap_sol(owner));
    }
    Ok(ixs)
}

/// Cancel every leg of the order (paying out what is unfilled, what filled
/// and the maker's fee share) and close it, burning its NFT and returning its
/// rent: one transaction.
pub fn cancel(
    pool: &Pool,
    view: &View,
    owner: &Pubkey,
    user_token_x_exists: bool,
    user_token_y_exists: bool,
) -> Result<Vec<Instruction>> {
    refuse_hooks(pool)?;
    let state = &pool.state.pool;
    let (program_x, program_y) = (pool.mint_x.owner, pool.mint_y.owner);
    let user_x = spl::ata(owner, &state.token_x_mint, &program_x);
    let user_y = spl::ata(owner, &state.token_y_mint, &program_y);
    let mut ixs = Vec::new();
    if !user_token_x_exists {
        ixs.push(spl::create_ata_idempotent(
            owner,
            owner,
            &state.token_x_mint,
            &program_x,
        ));
    }
    if !user_token_y_exists {
        ixs.push(spl::create_ata_idempotent(
            owner,
            owner,
            &state.token_y_mint,
            &program_y,
        ));
    }
    let mut ids: Vec<i32> = view.legs.iter().map(|leg| leg.tick_id).collect();
    ids.sort_unstable();
    let nft = nft_account(&view.nft_mint, owner);
    let arrays = tick_arrays(pool, &ids)?;
    if !ids.is_empty() {
        let mut metas = accounts::CancelLimitOrder {
            pool: pool.key,
            pool_authority: pool_authority::ID,
            tick_array_bitmap_extension: extension_for(pool, &ids)?,
            reserve_x: state.reserve_x,
            reserve_y: state.reserve_y,
            token_x_mint: state.token_x_mint,
            token_y_mint: state.token_y_mint,
            limit_order: address(&view.nft_mint),
            nft_account: nft,
            user_token_x: user_x,
            user_token_y: user_y,
            referral_token: None,
            signer: *owner,
            token_x_program: program_x,
            token_y_program: program_y,
            memo_program: MEMO_PROGRAM_ID,
            event_authority: derive_event_authority(),
            program: PROGRAM_ID,
        }
        .to_account_metas(None);
        metas.extend(writable(arrays.clone()));
        ixs.push(Instruction {
            program_id: PROGRAM_ID,
            accounts: metas,
            data: args::CancelLimitOrder {
                parameters: CancelLimitOrderParameters {
                    tick_ids: ids,
                    min_amount_x: 0,
                    min_amount_y: 0,
                },
                remaining_account_info: RemainingAccountsInfo { slices: vec![] },
            }
            .data(),
        });
    }
    let mut metas = accounts::CloseLimitOrder {
        pool: pool.key,
        pool_authority: pool_authority::ID,
        limit_order: address(&view.nft_mint),
        nft_mint: view.nft_mint,
        nft_account: nft,
        owner: *owner,
        rent_receiver: *owner,
        token_program: TOKEN_2022_PROGRAM_ID,
        event_authority: derive_event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    metas.extend(writable(arrays));
    ixs.push(Instruction {
        program_id: PROGRAM_ID,
        accounts: metas,
        data: args::CloseLimitOrder {}.data(),
    });
    if state.token_x_mint == NATIVE_MINT || state.token_y_mint == NATIVE_MINT {
        ixs.push(spl::unwrap_sol(owner));
    }
    Ok(ixs)
}
