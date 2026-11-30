//! What a position holds and is owed, read from one snapshot of it, its pool,
//! mints and boundary ticks (as Gateway's `getPositionDetails` reads it).

use condor_tx_core::{Error, Pubkey};
use orca_whirlpools_core::{
    collect_fees_quote, sqrt_price_to_price, tick_index_to_price, tick_index_to_sqrt_price,
    try_get_amount_delta_a, try_get_amount_delta_b,
};

use crate::accounts::{mint, Snapshot, Step};
use crate::build::Quote;
use crate::state;

pub fn position(snap: &Snapshot, position_key: &Pubkey, epoch: u64) -> Step<Quote> {
    let position = state::position(
        position_key,
        snap.stage(&[*position_key])?.first().copied().flatten(),
    )?;
    let pool = state::whirlpool(
        &position.whirlpool,
        snap.stage(&[position.whirlpool])?
            .first()
            .copied()
            .flatten(),
    )?;
    let (_, lower_key) = state::tick_array_for(
        &position.whirlpool,
        position.tick_lower_index,
        pool.tick_spacing,
    )?;
    let (_, upper_key) = state::tick_array_for(
        &position.whirlpool,
        position.tick_upper_index,
        pool.tick_spacing,
    )?;
    let read = snap.stage(&[pool.token_mint_a, pool.token_mint_b, lower_key, upper_key])?;
    let mint_a = mint(&pool.token_mint_a, read.first().copied().flatten(), epoch)?;
    let mint_b = mint(&pool.token_mint_b, read.get(1).copied().flatten(), epoch)?;
    let spacing = pool.tick_spacing;
    let lower = state::tick(
        &lower_key,
        read.get(2).copied().flatten(),
        position.tick_lower_index,
        spacing,
    )?;
    let upper = state::tick(
        &upper_key,
        read.get(3).copied().flatten(),
        position.tick_upper_index,
        spacing,
    )?;
    let fees = collect_fees_quote(
        pool.clone().into(),
        position.clone().into(),
        lower,
        upper,
        mint_a.transfer_fee,
        mint_b.transfer_fee,
    )
    .map_err(|e| Error::new(format!("fees quote: {e}")))?;

    let sqrt_lower = tick_index_to_sqrt_price(position.tick_lower_index);
    let sqrt_upper = tick_index_to_sqrt_price(position.tick_upper_index);
    let liquidity = position.liquidity;
    let delta =
        |r: Result<u64, &'static str>| r.map_err(|e| Error::new(format!("position amounts: {e}")));
    let (amount_a, amount_b) = if liquidity == 0 {
        (0, 0)
    } else if pool.tick_current_index < position.tick_lower_index {
        (
            delta(try_get_amount_delta_a(
                sqrt_lower, sqrt_upper, liquidity, false,
            ))?,
            0,
        )
    } else if pool.tick_current_index >= position.tick_upper_index {
        (
            0,
            delta(try_get_amount_delta_b(
                sqrt_lower, sqrt_upper, liquidity, false,
            ))?,
        )
    } else {
        (
            delta(try_get_amount_delta_a(
                pool.sqrt_price,
                sqrt_upper,
                liquidity,
                false,
            ))?,
            delta(try_get_amount_delta_b(
                sqrt_lower,
                pool.sqrt_price,
                liquidity,
                false,
            ))?,
        )
    };
    let (da, db) = (mint_a.decimals, mint_b.decimals);
    Ok(vec![
        ("whirlpool", position.whirlpool.into()),
        ("position_mint", position.position_mint.into()),
        ("mint_a", pool.token_mint_a.into()),
        ("mint_b", pool.token_mint_b.into()),
        ("decimals_a", da.into()),
        ("decimals_b", db.into()),
        ("liquidity", liquidity.into()),
        ("tick_lower", position.tick_lower_index.into()),
        ("tick_upper", position.tick_upper_index.into()),
        ("tick_current", pool.tick_current_index.into()),
        ("amount_a", amount_a.into()),
        ("amount_b", amount_b.into()),
        ("fee_owed_a", fees.fee_owed_a.into()),
        ("fee_owed_b", fees.fee_owed_b.into()),
        (
            "lower_price",
            tick_index_to_price(position.tick_lower_index, da, db).into(),
        ),
        (
            "upper_price",
            tick_index_to_price(position.tick_upper_index, da, db).into(),
        ),
        ("price", sqrt_price_to_price(pool.sqrt_price, da, db).into()),
    ])
}

/// A whirlpool's mints, spacing and price, read from `snap`.
pub fn pool(snap: &Snapshot, whirlpool: &Pubkey, epoch: u64) -> Step<Quote> {
    let pool = state::whirlpool(
        whirlpool,
        snap.stage(&[*whirlpool])?.first().copied().flatten(),
    )?;
    let read = snap.stage(&[pool.token_mint_a, pool.token_mint_b])?;
    let mint_a = mint(&pool.token_mint_a, read.first().copied().flatten(), epoch)?;
    let mint_b = mint(&pool.token_mint_b, read.get(1).copied().flatten(), epoch)?;
    let (da, db) = (mint_a.decimals, mint_b.decimals);
    Ok(vec![
        ("mint_a", pool.token_mint_a.into()),
        ("mint_b", pool.token_mint_b.into()),
        ("program_a", mint_a.program.into()),
        ("program_b", mint_b.program.into()),
        ("decimals_a", da.into()),
        ("decimals_b", db.into()),
        ("vault_a", pool.token_vault_a.into()),
        ("vault_b", pool.token_vault_b.into()),
        ("tick_spacing", pool.tick_spacing.into()),
        ("tick_current", pool.tick_current_index.into()),
        ("sqrt_price", pool.sqrt_price.into()),
        ("liquidity", pool.liquidity.into()),
        ("fee_rate", pool.fee_rate.into()),
        ("adaptive_fee", state::has_adaptive_fee(&pool).into()),
        ("price", sqrt_price_to_price(pool.sqrt_price, da, db).into()),
    ])
}
