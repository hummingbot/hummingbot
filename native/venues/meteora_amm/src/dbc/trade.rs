//! Trades on a curve as Condor makes them: exact in on both sides, and a buy
//! that reaches the migration threshold filled up to it (the rest of its
//! input stays with the buyer), so someone can always be the buyer that
//! completes a curve (ported from the retired gateway-condor-agents
//! src/connectors/meteora/launch-routes/quoteSwap.ts @ 0e2acbce), on the
//! ported `swapQuote2` ([`crate::dbc::math`]).

use condor_tx_core::{Error, Result};

use crate::dbc::build_curve::{launch_config, LaunchTerms};
use crate::dbc::math::fee::{fee_mode, TradeDirection};
use crate::dbc::math::{
    fresh_quote, swap, swap_quote, PoolSnapshot, QuoteConfig, QuoteError, SwapMode, SwapQuote,
};
use crate::dynamic_bonding_curve::accounts::{PoolConfig, VirtualPool};

/// A trade's quote and how it is built.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CurveTrade {
    pub quote: SwapQuote,
    /// A buy filled only up to the threshold (`swap2`'s partial-fill mode).
    pub partial_fill: bool,
    /// What the trade spends: all of the input, or up to the threshold.
    pub spent: u64,
    /// Whether `swap2` names the instructions sysvar (the rate limiter
    /// applies, or the config grants a first swap its minimum fee).
    pub sysvar_instructions: bool,
}

/// `amount_in` spent on the curve: base for quote (a sell) or quote for base
/// (a buy), bounded by `slippage_bps`.
pub fn curve_trade(
    pool: &VirtualPool,
    config: &PoolConfig,
    base_for_quote: bool,
    amount_in: u64,
    slippage_bps: u32,
    current_point: u64,
) -> Result<CurveTrade> {
    let first_swap = config.enable_first_swap_with_min_fee != 0 && pool.pool_state.has_swap == 0;
    let quote = |mode| {
        swap_quote(
            pool,
            config,
            base_for_quote,
            mode,
            false,
            first_swap,
            current_point,
            slippage_bps,
        )
    };
    let partial = || quote(SwapMode::PartialFill { amount_in });
    let (quote, partial_fill) = match quote(SwapMode::ExactIn { amount_in }) {
        Ok(q) if !base_for_quote && q.amount_left > 0 => (partial()?, true),
        Ok(q) => (q, false),
        Err(QuoteError::InsufficientLiquidity) if !base_for_quote => (partial()?, true),
        Err(e) => return Err(e.into()),
    };
    if quote.amount_left > 0 && !partial_fill {
        return Err(Error::new(format!(
            "only {} of the {amount_in} raw units can be sold into this curve; sell less",
            amount_in - quote.amount_left
        )));
    }
    let spent = amount_in - quote.amount_left;
    if spent == 0 || quote.output_amount == 0 {
        return Err(Error::new(
            "the curve is complete and sells no more: trade the token on the pool it migrated to",
        ));
    }
    let direction = if base_for_quote {
        TradeDirection::BaseToQuote
    } else {
        TradeDirection::QuoteToBase
    };
    let rate_limited = QuoteConfig::from_pool_config(config)
        .base_fee
        .rate_limiter_applied(current_point, pool.pool_state.activation_point, direction);
    Ok(CurveTrade {
        quote,
        partial_fill,
        spent,
        sysvar_instructions: rate_limited || config.enable_first_swap_with_min_fee != 0,
    })
}

/// A launch's first buy of `amount_in` quote on the curve `terms` build,
/// before its config exists: refused when it
/// buys past the curve.
pub fn first_buy(terms: &LaunchTerms, amount_in: u64, slippage_bps: u32) -> Result<SwapQuote> {
    fresh_buy(
        &QuoteConfig::from_config_parameters(&launch_config(terms)?)?,
        amount_in,
        slippage_bps,
    )
}

/// A first buy of `amount_in` quote on a new pool of the existing `config`.
pub fn first_buy_on_config(
    config: &PoolConfig,
    amount_in: u64,
    slippage_bps: u32,
) -> Result<SwapQuote> {
    fresh_buy(
        &QuoteConfig::from_pool_config(config),
        amount_in,
        slippage_bps,
    )
}

fn fresh_buy(config: &QuoteConfig, amount_in: u64, slippage_bps: u32) -> Result<SwapQuote> {
    let past = || {
        Error::new(format!(
            "a first buy of {amount_in} base units is more than the curve sells before it migrates"
        ))
    };
    let quote = match fresh_quote(
        config,
        false,
        SwapMode::ExactIn { amount_in },
        false,
        false,
        0,
        slippage_bps,
    ) {
        Err(QuoteError::InsufficientLiquidity) => return Err(past()),
        other => other?,
    };
    if quote.amount_left > 0 {
        return Err(past());
    }
    if quote.minimum_amount_out.is_none() {
        return Err(Error::new("the first buy's quote has no minimum out"));
    }
    Ok(quote)
}

/// A dry run's pretend coin's curve (INV-1043): what a swap moves of the
/// virtual pool a launch would create, which is never on chain.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PretendCurve {
    pub sqrt_price: u128,
    pub base_reserve: u64,
    pub quote_reserve: u64,
}

/// A pretend launch: what its first buy got, its curve after that buy, and
/// its token's supply (raw) and decimals.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PretendLaunch {
    pub bought: u64,
    pub curve: PretendCurve,
    pub supply: u64,
    pub decimals: u8,
}

/// A pretend launch on `terms` with a first buy of `amount_in` quote: the
/// pool its config creates holds the config's whole pre-migration supply at
/// the start price and no quote, and the first buy trades on it.
pub fn pretend_launch(terms: &LaunchTerms, amount_in: u64) -> Result<PretendLaunch> {
    let params = launch_config(terms)?;
    let supply = params
        .token_supply
        .as_ref()
        .ok_or_else(|| Error::new("the launch config names no token supply"))?
        .pre_migration_token_supply;
    let fresh = PretendCurve {
        sqrt_price: params.sqrt_start_price,
        base_reserve: supply,
        quote_reserve: 0,
    };
    let (bought, curve) = pretend_trade(terms, fresh, false, amount_in)?;
    Ok(PretendLaunch {
        bought,
        curve,
        supply,
        decimals: params.token_decimal,
    })
}

/// One exact-in trade on a pretend curve of `terms`: `base_for_quote` sells
/// `amount_in` raw tokens, else it buys with `amount_in` raw quote. What it
/// gives (after the curve's fee) and the curve after it.
///
/// The quote is the SDK's `swapQuote2` at the curve's state, with no
/// referral and a volatility accumulator of zero: the dynamic fee is not
/// counted (on a fresh pool it is zero, so a first buy is exact). The base
/// fee is the config's cliff fee at every point (a linear scheduler of zero
/// periods), so no clock is read. The reserves move as a swap moves a
/// virtual pool's: the input less any fee taken from it goes in; the output,
/// with the fee when the fee is taken from the output, goes out.
pub fn pretend_trade(
    terms: &LaunchTerms,
    curve: PretendCurve,
    base_for_quote: bool,
    amount_in: u64,
) -> Result<(u64, PretendCurve)> {
    let config = QuoteConfig::from_config_parameters(&launch_config(terms)?)?;
    let pool = PoolSnapshot {
        sqrt_price: curve.sqrt_price,
        quote_reserve: curve.quote_reserve,
        activation_point: 0,
        volatility_accumulator: 0,
    };
    trade_on(
        &config,
        &pool,
        curve.base_reserve,
        base_for_quote,
        amount_in,
        0,
    )
}

/// An exact-in trade on `pool` (its base reserve `base_reserve`) under
/// `config` at `current_point`: what it gives and the curve after it.
fn trade_on(
    config: &QuoteConfig,
    pool: &PoolSnapshot,
    base_reserve: u64,
    base_for_quote: bool,
    amount_in: u64,
    current_point: u64,
) -> Result<(u64, PretendCurve)> {
    let q = match swap::quote(
        pool,
        config,
        base_for_quote,
        SwapMode::ExactIn { amount_in },
        false,
        false,
        current_point,
        0,
    ) {
        Err(QuoteError::InsufficientLiquidity) if !base_for_quote => {
            return Err(Error::new(format!(
                "a buy of {amount_in} raw quote units buys past the curve's migration \
                 threshold: a pretend coin cannot graduate"
            )))
        }
        other => other?,
    };
    if q.amount_left > 0 {
        return Err(Error::new(format!(
            "only {} of the {amount_in} raw units fit the curve",
            amount_in - q.amount_left
        )));
    }
    let direction = if base_for_quote {
        TradeDirection::BaseToQuote
    } else {
        TradeDirection::QuoteToBase
    };
    let paid_out = if fee_mode(config.collect_fee_mode, direction, false).fees_on_input {
        Some(q.output_amount)
    } else {
        q.output_amount
            .checked_add(q.trading_fee)
            .and_then(|v| v.checked_add(q.protocol_fee))
            .and_then(|v| v.checked_add(q.referral_fee))
    }
    .ok_or_else(|| Error::new("the trade's output overflows"))?;
    let short = || Error::new("the trade takes more out of the curve than it holds");
    let over = || Error::new("the trade overflows the curve's reserve");
    let (base_reserve, quote_reserve) = if base_for_quote {
        (
            base_reserve
                .checked_add(q.excluded_fee_input_amount)
                .ok_or_else(over)?,
            pool.quote_reserve.checked_sub(paid_out).ok_or_else(short)?,
        )
    } else {
        (
            base_reserve.checked_sub(paid_out).ok_or_else(short)?,
            pool.quote_reserve
                .checked_add(q.excluded_fee_input_amount)
                .ok_or_else(over)?,
        )
    };
    Ok((
        q.output_amount,
        PretendCurve {
            sqrt_price: q.next_sqrt_price,
            base_reserve,
            quote_reserve,
        },
    ))
}

#[cfg(test)]
mod tests {
    //! The pretend curve's trade held to the program (INV-1043): a live pool
    //! read on mainnet, and its state after a buy and after a sale as
    //! `simulateTransaction` returned it (nothing signed or sent), at
    //! `tests/fixtures/dbc_pretend/<pool>/`.

    use super::*;
    use crate::dbc::state;

    struct Recorded {
        pool: &'static [u8],
        config: &'static [u8],
        buy_after: &'static [u8],
        sell_after: &'static [u8],
        /// `(amount_in, current_point)` of the buy and of the sale.
        buy: (u64, u64),
        sell: (u64, u64),
    }

    macro_rules! recorded {
        ($dir:literal, buy: $buy:expr, sell: $sell:expr) => {
            Recorded {
                pool: include_bytes!(concat!(
                    "../../tests/fixtures/dbc_pretend/",
                    $dir,
                    "/pool.bin"
                )),
                config: include_bytes!(concat!(
                    "../../tests/fixtures/dbc_pretend/",
                    $dir,
                    "/config.bin"
                )),
                buy_after: include_bytes!(concat!(
                    "../../tests/fixtures/dbc_pretend/",
                    $dir,
                    "/buy_after.bin"
                )),
                sell_after: include_bytes!(concat!(
                    "../../tests/fixtures/dbc_pretend/",
                    $dir,
                    "/sell_after.bin"
                )),
                buy: $buy,
                sell: $sell,
            }
        };
    }

    fn check(r: &Recorded) {
        let pool = state::pool(r.pool).unwrap();
        let config = QuoteConfig::from_pool_config(&state::config(r.config).unwrap());
        let snapshot = PoolSnapshot::from_virtual_pool(&pool);
        let base_reserve = pool.pool_state.base_reserve;
        for (after, base_for_quote, (amount_in, point)) in
            [(r.buy_after, false, r.buy), (r.sell_after, true, r.sell)]
        {
            let (_, got) = trade_on(
                &config,
                &snapshot,
                base_reserve,
                base_for_quote,
                amount_in,
                point,
            )
            .unwrap();
            let program = state::pool(after).unwrap().pool_state;
            assert_eq!(
                got,
                PretendCurve {
                    sqrt_price: program.sqrt_price,
                    base_reserve: program.base_reserve,
                    quote_reserve: program.quote_reserve,
                },
                "base_for_quote {base_for_quote}"
            );
        }
    }

    /// Fees in the quote token, as Condor's launches take them, with a
    /// dynamic fee: a buy's fee comes off its input, a sale's off its output.
    #[test]
    fn a_trade_moves_a_quote_fee_pool_as_the_program_does() {
        check(&recorded!(
            "4iWxp1VnSAFCShVGZcHqW58wnW2PjvMNXJSoyZoPJUsm",
            buy: (50_000_000, 469_378_471),
            sell: (381_304_496_235_834, 469_378_471)
        ));
    }

    /// Fees in the output token: a buy's fee comes off the tokens it gets.
    #[test]
    fn a_trade_moves_an_output_fee_pool_as_the_program_does() {
        check(&recorded!(
            "89dGSX4oSc3KtqzCTzuB7duCD2StHqkKRmfLvrSpPRa5",
            buy: (50_000_000, 469_377_779),
            sell: (101_796_197_258, 469_377_779)
        ));
    }
}
