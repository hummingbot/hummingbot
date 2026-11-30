//! A whirlpool's liquidity, tick range by tick range around its price, read
//! from the initialized ticks of the tick arrays read: what the range view
//! and a pool read draw.

use condor_tx_core::{Error, Pubkey};
use orca_whirlpools_client::Whirlpool;
use orca_whirlpools_core::{
    tick_index_to_sqrt_price, try_get_amount_delta_a, try_get_amount_delta_b, TickArrayFacade,
};

use crate::accounts::{Snapshot, Step};
use crate::state;

/// An initialized tick: its index and its net liquidity.
type NetTick = (i32, i128);

/// One range of a pool's liquidity between two neighbouring initialized
/// ticks: what it holds of each token, raw.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct LiquidityRange {
    pub tick_lower: i32,
    pub tick_upper: i32,
    pub amount_a: u64,
    pub amount_b: u64,
}

fn core(what: &str) -> impl Fn(orca_whirlpools_core::CoreError) -> Error + '_ {
    move |e| Error::new(format!("{what}: {e}"))
}

/// The ranges from the pool's current tick, price and active liquidity, out
/// to the last initialized tick of `arrays` each side, lowest first. The
/// range the price sits in holds token B below the price and token A above
/// it; every range above holds only token A and every range below only
/// token B. A range past the last array read is not known and not listed.
pub fn liquidity_ranges(
    current: i32,
    sqrt_now: u128,
    active: u128,
    spacing: u16,
    arrays: &[TickArrayFacade],
) -> Result<Vec<LiquidityRange>, Error> {
    let mut ticks: Vec<NetTick> = Vec::new();
    for array in arrays {
        for (i, tick) in array.ticks.iter().enumerate() {
            if tick.liquidity_gross > 0 {
                let offset = i32::try_from(i).map_err(|_| Error::new("tick offset"))?;
                ticks.push((
                    array.start_tick_index + offset * i32::from(spacing),
                    tick.liquidity_net,
                ));
            }
        }
    }
    ticks.sort_by_key(|t| t.0);
    ticks.dedup_by_key(|t| t.0);
    let (below, above): (Vec<NetTick>, Vec<NetTick>) = ticks.iter().partition(|t| t.0 <= current);
    let unsigned = |l: i128, at: i32| -> Result<u128, Error> {
        u128::try_from(l).map_err(|_| Error::new(format!("the liquidity at tick {at} is negative")))
    };
    let signed = |l: u128| -> Result<i128, Error> {
        i128::try_from(l).map_err(|_| Error::new("liquidity overflows"))
    };

    // Upward: each range from the price (then each tick) to the next tick up.
    let mut up = Vec::new();
    let (mut from, mut from_sqrt, mut liquidity) = (current, sqrt_now, active);
    for &(tick, net) in &above {
        let upper_sqrt: u128 = tick_index_to_sqrt_price(tick);
        let a = try_get_amount_delta_a(from_sqrt, upper_sqrt, liquidity, false)
            .map_err(core("amount A"))?;
        up.push((from, tick, a));
        liquidity = unsigned(signed(liquidity)? + net, tick)?;
        (from, from_sqrt) = (tick, upper_sqrt);
    }
    // Downward: each range from the next tick down to the price (then each tick).
    let mut down = Vec::new();
    let (mut to, mut to_sqrt, mut liquidity) = (current, sqrt_now, active);
    for &(tick, net) in below.iter().rev() {
        let lower_sqrt: u128 = tick_index_to_sqrt_price(tick);
        let b = try_get_amount_delta_b(lower_sqrt, to_sqrt, liquidity, false)
            .map_err(core("amount B"))?;
        down.push((tick, to, b));
        liquidity = unsigned(signed(liquidity)? - net, tick)?;
        (to, to_sqrt) = (tick, lower_sqrt);
    }
    // The range the price sits in is the first of each walk, joined.
    let mut out: Vec<LiquidityRange> = down
        .iter()
        .skip(1)
        .rev()
        .map(|&(l, u, b)| LiquidityRange {
            tick_lower: l,
            tick_upper: u,
            amount_a: 0,
            amount_b: b,
        })
        .collect();
    match (down.first().copied(), up.first().copied()) {
        (Some((l, _, b)), Some((_, u, a))) => out.push(LiquidityRange {
            tick_lower: l,
            tick_upper: u,
            amount_a: a,
            amount_b: b,
        }),
        (Some((l, u, b)), None) => out.push(LiquidityRange {
            tick_lower: l,
            tick_upper: u,
            amount_a: 0,
            amount_b: b,
        }),
        (None, Some((l, u, a))) => out.push(LiquidityRange {
            tick_lower: l,
            tick_upper: u,
            amount_a: a,
            amount_b: 0,
        }),
        (None, None) => {}
    }
    out.extend(up.iter().skip(1).map(|&(l, u, a)| LiquidityRange {
        tick_lower: l,
        tick_upper: u,
        amount_a: a,
        amount_b: 0,
    }));
    Ok(out)
}

/// `whirlpool`'s liquidity by range across the tick arrays starting at
/// `starts` (an array that does not exist holds none), read from `snap`.
pub fn pool_liquidity(
    snap: &Snapshot,
    whirlpool: &Pubkey,
    starts: &[i32],
) -> Step<(Whirlpool, Vec<LiquidityRange>)> {
    let pool = state::whirlpool(
        whirlpool,
        snap.stage(&[*whirlpool])?.first().copied().flatten(),
    )?;
    let mut keys = Vec::with_capacity(starts.len());
    for start in starts {
        keys.push(state::tick_array_address(whirlpool, *start)?);
    }
    let read = snap.stage(&keys)?;
    let mut arrays = Vec::new();
    for (key, account) in keys.iter().zip(read) {
        if let Some(account) = account {
            arrays.push(state::tick_array(key, account)?);
        }
    }
    let ranges = liquidity_ranges(
        pool.tick_current_index,
        pool.sqrt_price,
        pool.liquidity,
        pool.tick_spacing,
        &arrays,
    )?;
    Ok((pool, ranges))
}

#[cfg(test)]
mod tests {
    use super::*;
    use orca_whirlpools_core::{TickFacade, TICK_ARRAY_SIZE};

    fn array(start: i32, ticks: &[(usize, i128)]) -> TickArrayFacade {
        let mut out = TickArrayFacade {
            start_tick_index: start,
            ticks: [TickFacade::default(); TICK_ARRAY_SIZE],
        };
        for &(i, net) in ticks {
            out.ticks[i].initialized = true;
            out.ticks[i].liquidity_net = net;
            out.ticks[i].liquidity_gross = net.unsigned_abs();
        }
        out
    }

    #[test]
    fn a_position_around_the_price_is_one_range_holding_both_tokens() {
        // Liquidity 1e9 from tick -10 to tick 10 (spacing 1), the price at 0.
        let l: i128 = 1_000_000_000;
        let arrays = [array(-88, &[(78, l)]), array(0, &[(10, -l)])];
        let sqrt0: u128 = tick_index_to_sqrt_price(0);
        let got = liquidity_ranges(0, sqrt0, l as u128, 1, &arrays).unwrap();
        assert_eq!(got.len(), 1);
        let r = got[0];
        assert_eq!((r.tick_lower, r.tick_upper), (-10, 10));
        assert!(r.amount_a > 0 && r.amount_b > 0);
    }

    #[test]
    fn ranges_above_hold_token_a_and_below_token_b() {
        let l: i128 = 1_000_000_000;
        // [-20, -10) below the price, [-10, 10) around it, [10, 20) above.
        let arrays = [
            array(-88, &[(68, l), (78, l)]),
            array(0, &[(10, -l), (20, -l)]),
        ];
        let sqrt0: u128 = tick_index_to_sqrt_price(0);
        let got = liquidity_ranges(0, sqrt0, 2 * l as u128, 1, &arrays).unwrap();
        let spans: Vec<(i32, i32)> = got.iter().map(|r| (r.tick_lower, r.tick_upper)).collect();
        assert_eq!(spans, vec![(-20, -10), (-10, 10), (10, 20)]);
        assert_eq!(got[0].amount_a, 0);
        assert_eq!(got[2].amount_b, 0);
    }
}
