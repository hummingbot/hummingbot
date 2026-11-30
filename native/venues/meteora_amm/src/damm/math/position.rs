//! A position's unclaimed LP fees. Ported from MeteoraAg/damm-v2-sdk
//! src/helpers/utils.ts (`getUnClaimLpFee`, `positionLiquidity`)
//! @ 45009e04539b48b0a8e05fede83d5b5f76c8d286 (MIT, see NOTICE).

use condor_tx_core::Result;

use super::utils::{add, big, mul, read_u256_le, to_u64, u64_max, Big, LIQUIDITY_SCALE};
use crate::cp_amm::accounts::{Pool, Position};

/// `positionLiquidity`: unlocked, vested and permanently locked together.
pub fn position_liquidity(position: &Position) -> Result<Big> {
    add(
        add(
            big(position.unlocked_liquidity),
            big(position.vested_liquidity),
        )?,
        big(position.permanent_locked_liquidity),
    )
}

/// `wrappingSubU256`.
fn wrapping_sub_u256(value: Big, checkpoint: Big) -> Big {
    let modulus = Big::from(1u8) << 256;
    // Both are below 2^256, so adding the modulus first never underflows.
    (value + modulus - checkpoint) % modulus
}

/// `calculatePositionFeeOrReward`, saturating at u64::MAX.
fn fee_for(liquidity: Big, per_liquidity_delta: Big) -> Result<Big> {
    Ok((mul(liquidity, per_liquidity_delta)? >> LIQUIDITY_SCALE).min(u64_max()))
}

/// `getUnClaimLpFee`'s fees: `(fee_token_a, fee_token_b)` the position can claim.
pub fn unclaimed_position_fee(pool: &Pool, position: &Position) -> Result<(u64, u64)> {
    let liquidity = position_liquidity(position)?;
    let a_delta = wrapping_sub_u256(
        read_u256_le(&pool.fee_a_per_liquidity),
        read_u256_le(&position.fee_a_per_token_checkpoint),
    );
    let b_delta = wrapping_sub_u256(
        read_u256_le(&pool.fee_b_per_liquidity),
        read_u256_le(&position.fee_b_per_token_checkpoint),
    );
    let fee_a = add(big(position.fee_a_pending), fee_for(liquidity, a_delta)?)?.min(u64_max());
    let fee_b = add(big(position.fee_b_pending), fee_for(liquidity, b_delta)?)?.min(u64_max());
    Ok((to_u64(fee_a, "fee A")?, to_u64(fee_b, "fee B")?))
}
