//! What a trade in a whirlpool pays now: its static fee rate, plus on a pool
//! with an adaptive fee the variable part its oracle's volatility gives at
//! the current tick group, brought to `timestamp` as a swap starting now
//! brings it (Orca's `FeeRateManager`), capped at the program's hard limit.

use condor_tx_core::Pubkey;
use orca_whirlpools_client::Whirlpool;
use orca_whirlpools_core::{
    AdaptiveFeeConstantsFacade, AdaptiveFeeVariablesFacade, OracleFacade,
    ADAPTIVE_FEE_CONTROL_FACTOR_DENOMINATOR, FEE_RATE_HARD_LIMIT,
    VOLATILITY_ACCUMULATOR_SCALE_FACTOR,
};

use crate::accounts::{fail, Snapshot, Step};
use crate::state;

/// A trade's fee rate now, in millionths of the trade: `(static, adaptive,
/// total)`; `total` is their sum capped at the program's 10%.
pub type FeeRate = (u32, u32, u32);

/// The adaptive part of the fee for `variables`, as the program computes it
/// (`FeeRateManager::compute_adaptive_fee_rate` of `orca_whirlpools_core`).
fn adaptive_rate(
    constants: &AdaptiveFeeConstantsFacade,
    variables: &AdaptiveFeeVariablesFacade,
) -> u32 {
    let crossed =
        u64::from(variables.volatility_accumulator) * u64::from(constants.tick_group_size);
    let squared = u128::from(crossed) * u128::from(crossed);
    let numerator = u128::from(constants.adaptive_fee_control_factor) * squared;
    let denominator = u128::from(ADAPTIVE_FEE_CONTROL_FACTOR_DENOMINATOR)
        * u128::from(VOLATILITY_ACCUMULATOR_SCALE_FACTOR)
        * u128::from(VOLATILITY_ACCUMULATOR_SCALE_FACTOR);
    let rate = numerator.div_ceil(denominator);
    u32::try_from(rate.min(u128::from(FEE_RATE_HARD_LIMIT))).unwrap_or(FEE_RATE_HARD_LIMIT)
}

/// The fee a trade in `pool` pays at `timestamp`, given its `oracle` when it
/// has an adaptive fee.
pub fn rate(pool: &Whirlpool, oracle: Option<OracleFacade>, timestamp: u64) -> Step<FeeRate> {
    let base = u32::from(pool.fee_rate);
    let Some(oracle) = oracle else {
        return Ok((base, 0, base.min(FEE_RATE_HARD_LIMIT)));
    };
    let constants = oracle.adaptive_fee_constants;
    if constants.tick_group_size == 0 {
        return fail("the pool's oracle has a tick group size of 0");
    }
    let group = pool
        .tick_current_index
        .div_euclid(i32::from(constants.tick_group_size));
    let mut variables = oracle.adaptive_fee_variables;
    // A timestamp before the oracle's own last update reads as that update.
    let at = timestamp
        .max(variables.last_reference_update_timestamp)
        .max(variables.last_major_swap_timestamp);
    variables
        .update_reference(group, at, &constants)
        .map_err(|e| condor_tx_core::Error::new(format!("adaptive fee: {e}")))?;
    variables.update_volatility_accumulator(group, &constants);
    let adaptive = adaptive_rate(&constants, &variables);
    Ok((base, adaptive, (base + adaptive).min(FEE_RATE_HARD_LIMIT)))
}

/// `whirlpool`'s fee rate at `timestamp`, read from `snap` (its oracle too,
/// on a pool with an adaptive fee).
pub fn pool_rate(snap: &Snapshot, whirlpool: &Pubkey, timestamp: u64) -> Step<FeeRate> {
    let pool = state::whirlpool(
        whirlpool,
        snap.stage(&[*whirlpool])?.first().copied().flatten(),
    )?;
    let oracle = if state::has_adaptive_fee(&pool) {
        let key = state::oracle_address(whirlpool)?;
        Some(state::oracle(&key, snap.stage(&[key])?.first().copied().flatten())?.into())
    } else {
        None
    };
    rate(&pool, oracle, timestamp)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_adaptive_rate_grows_with_the_square_of_the_volatility() {
        let constants = AdaptiveFeeConstantsFacade {
            adaptive_fee_control_factor: 1_500,
            tick_group_size: 64,
            max_volatility_accumulator: 350_000,
            ..Default::default()
        };
        let at = |v: u32| {
            adaptive_rate(
                &constants,
                &AdaptiveFeeVariablesFacade {
                    volatility_accumulator: v,
                    ..Default::default()
                },
            )
        };
        assert_eq!(at(0), 0);
        // (100_000 × 64)² × 1_500 / (100_000 × 10_000²) = 6_144.
        assert_eq!(at(100_000), 6_144);
        assert_eq!(at(200_000), 4 * 6_144);
        // A fraction of a millionth rounds up, as the program rounds it.
        assert_eq!(at(10_000), 62);
    }
}
