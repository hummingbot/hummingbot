//! A coin's launch: `create_v2` (Token-2022, Pump's fixed billion supply on a
//! fresh curve) and, optionally, its launcher's first buy in the same
//! transaction, quoted against the curve that transaction creates.

use crate::client::constants::NATIVE_MINT;
use crate::client::math::bonding_curve::buy_token_amount_from_sol_amount;
use crate::client::math::utils::add_slippage;
use crate::client::PumpSdk;
use condor_tx_core::{Error, Instruction, Pubkey, Result};

use crate::state::{self, BondingCurve, FeeConfig, Global};
use crate::{quote_error, Quote, Side};

/// Pump's own limits on what `create_v2` stores.
pub const MAX_NAME_BYTES: usize = 32;
pub const MAX_SYMBOL_BYTES: usize = 13;
pub const MAX_URI_BYTES: usize = 200;
/// What a first buy may cost over its budget: the tokens it buys are priced
/// from the budget, and buying exactly them can round a lamport or so higher.
pub const FIRST_BUY_SLIPPAGE_BPS: u16 = 100;

/// What a launch names.
#[derive(Clone, Debug)]
pub struct Launch {
    pub mint: Pubkey,
    /// Pays for the curve and makes any first buy.
    pub user: Pubkey,
    /// Earns the coin's creator fees: an argument, not a signer.
    pub creator: Pubkey,
    pub name: String,
    pub symbol: String,
    pub uri: String,
    /// SOL (wSOL's mint) or a quote Pump's global whitelists (USDC).
    pub quote_mint: Pubkey,
    /// The program that owns `quote_mint`.
    pub quote_program: Pubkey,
    /// INV-739: a loop dry run's launch, built and simulated but never signed
    /// or sent: it pins no metadata, so its `uri` is empty, and only it.
    pub dry_run: bool,
}

impl Launch {
    fn check(&self) -> Result<()> {
        for (what, value, max) in [
            ("name", &self.name, MAX_NAME_BYTES),
            ("symbol", &self.symbol, MAX_SYMBOL_BYTES),
            ("uri", &self.uri, MAX_URI_BYTES),
        ] {
            // INV-739: only a dry run's launch has no metadata.
            if value.is_empty() && !(what == "uri" && self.dry_run) {
                return Err(Error::new(format!("a launch needs a {what}")));
            }
            if value.len() > max {
                return Err(Error::new(format!(
                    "the {what} is {} bytes; Pump stores at most {max}",
                    value.len()
                )));
            }
        }
        if self.dry_run && !self.uri.is_empty() {
            return Err(Error::new(
                "a dry run's launch pins no metadata: its uri is empty",
            ));
        }
        Ok(())
    }
}

/// The virtual quote reserves a fresh curve in `quote_mint` starts with, or an
/// error when Pump does not take that quote.
fn initial_quote_reserves(global: &Global, quote_mint: &Pubkey) -> Result<u64> {
    PumpSdk::initial_virtual_quote_reserves(global, None, quote_mint).ok_or_else(|| {
        Error::new(format!(
            "Pump does not launch against {quote_mint}: it is not SOL or a quote its global whitelists"
        ))
    })
}

/// A fresh curve's terms in raw units, for pricing a first buy before
/// anything is built: its virtual reserves, what it sells, the quote it holds
/// once all of that is sold (when it graduates), and the fee a trade on it
/// pays in bps (protocol plus creator, at its opening market cap).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FreshCurve {
    pub virtual_base: u64,
    pub virtual_quote: u64,
    pub sellable_base: u64,
    pub graduation_quote: u64,
    pub fee_bps: u64,
}

/// The curve a launch against `quote_mint` opens with, from Pump's global and
/// its fee config.
pub fn fresh_curve(
    global: &Global,
    fee_config: &FeeConfig,
    quote_mint: &Pubkey,
) -> Result<FreshCurve> {
    let virtual_quote = initial_quote_reserves(global, quote_mint)?;
    let virtual_base = global.initial_virtual_token_reserves;
    let sellable_base = global.initial_real_token_reserves;
    let left = virtual_base
        .checked_sub(sellable_base)
        .filter(|left| *left > 0)
        .ok_or_else(|| Error::new("Pump's global sells its whole virtual supply"))?;
    let k = u128::from(virtual_base) * u128::from(virtual_quote);
    let graduated = k.div_ceil(u128::from(left));
    let graduation_quote = u64::try_from(graduated - u128::from(virtual_quote))
        .map_err(|_| Error::new("a fresh curve's graduation quote overflows"))?;
    let fees = crate::client::math::fees::compute_bonding_curve_fee_bps(
        global,
        fee_config,
        quote_mint,
        0,
        global.token_total_supply,
        virtual_quote,
        virtual_base,
    )
    .map_err(|e| quote_error("the fresh curve's fee", e))?;
    Ok(FreshCurve {
        virtual_base,
        virtual_quote,
        sellable_base,
        graduation_quote,
        fee_bps: fees.protocol_fee_bps + fees.creator_fee_bps,
    })
}

/// The first buy's quote: the tokens `budget` raw quote units buy on the
/// fresh curve, and what buying exactly them may cost at most.
pub fn first_buy_quote(
    global: &Global,
    fee_config: &FeeConfig,
    launch: &Launch,
    budget: u64,
) -> Result<Quote> {
    if budget == 0 {
        return Err(Error::new("a first buy of 0"));
    }
    let reserves = initial_quote_reserves(global, &launch.quote_mint)?;
    let curve = PumpSdk::initial_bonding_curve(
        global,
        launch.creator,
        launch.quote_mint,
        reserves,
        false,
        false,
        0,
    );
    let tokens = buy_token_amount_from_sol_amount(
        global,
        fee_config,
        &curve,
        global.token_total_supply,
        budget,
    )
    .map_err(|e| quote_error("the first buy", e))?;
    if tokens == 0 {
        return Err(Error::new(format!(
            "a first buy of {budget} raw quote units buys no tokens after fees"
        )));
    }
    Ok(Quote {
        amount_in: budget,
        amount_out: tokens,
        max_in: add_slippage(budget, FIRST_BUY_SLIPPAGE_BPS),
        min_out: tokens,
    })
}

/// A pretend coin's curve (INV-595, INV-604): its four reserves, in raw units.
/// A dry run's launch never lands, so the curve lives in the loops' store and
/// moves only by the dry runs' own trades on it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Reserves {
    pub virtual_token: u64,
    pub virtual_quote: u64,
    pub real_token: u64,
    pub real_quote: u64,
}

/// The bonding curve `launch` opens with, at `reserves`.
fn curve_at(global: &Global, launch: &Launch, reserves: Reserves) -> Result<BondingCurve> {
    let mut curve = PumpSdk::initial_bonding_curve(
        global,
        launch.creator,
        launch.quote_mint,
        initial_quote_reserves(global, &launch.quote_mint)?,
        false,
        false,
        0,
    );
    curve.virtual_token_reserves = reserves.virtual_token;
    curve.virtual_quote_reserves = reserves.virtual_quote;
    curve.real_token_reserves = reserves.real_token;
    curve.real_quote_reserves = reserves.real_quote;
    Ok(curve)
}

/// The curve after a buy of `tokens`: the quote that goes into it, before
/// its fees, is the constant product for exactly those tokens, rounded up as
/// the program does.
fn bought(curve: Reserves, tokens: u64) -> Result<Reserves> {
    if tokens >= curve.real_token {
        return Err(Error::new(format!(
            "only {} raw tokens remain on the pretend curve; buying {tokens} graduates \
             it, and a dry run cannot rehearse a graduation",
            curve.real_token
        )));
    }
    let into = u128::from(tokens) * u128::from(curve.virtual_quote)
        / u128::from(curve.virtual_token - tokens)
        + 1;
    let into = u64::try_from(into).map_err(|_| Error::new("the buy overflows"))?;
    Ok(Reserves {
        virtual_token: curve.virtual_token - tokens,
        virtual_quote: curve.virtual_quote + into,
        real_token: curve.real_token - tokens,
        real_quote: curve.real_quote + into,
    })
}

/// The curve after a sale of `tokens`: the quote that leaves it, before its
/// fees, is the constant product's.
fn sold(curve: Reserves, tokens: u64) -> Result<Reserves> {
    let gross = u128::from(tokens) * u128::from(curve.virtual_quote)
        / (u128::from(curve.virtual_token) + u128::from(tokens));
    let gross = u64::try_from(gross).map_err(|_| Error::new("the sale overflows"))?;
    if gross > curve.real_quote {
        return Err(Error::new(format!(
            "the pretend curve holds {} raw quote units, less than the {gross} this sale takes",
            curve.real_quote
        )));
    }
    Ok(Reserves {
        virtual_token: curve.virtual_token + tokens,
        virtual_quote: curve.virtual_quote - gross,
        real_token: curve.real_token + tokens,
        real_quote: curve.real_quote - gross,
    })
}

/// A dry run's pretend coin (INV-595): a launch that never lands. Its curve
/// is the fresh curve after the launcher's first buy of `budget` raw quote
/// units. Answers the tokens the first buy got and the curve's reserves.
pub fn pretend_curve(
    global: &Global,
    fee_config: &FeeConfig,
    launch: &Launch,
    budget: u64,
) -> Result<(u64, Reserves)> {
    let tokens = first_buy_quote(global, fee_config, launch, budget)?.amount_out;
    let fresh = Reserves {
        virtual_token: global.initial_virtual_token_reserves,
        virtual_quote: initial_quote_reserves(global, &launch.quote_mint)?,
        real_token: global.initial_real_token_reserves,
        real_quote: 0,
    };
    Ok((tokens, bought(fresh, tokens)?))
}

/// One trade on a pretend coin's curve (INV-604): a buy of `amount` raw quote
/// units in, or a sale of `amount` raw tokens, quoted as a live trade on a
/// curve is ([`crate::curve::quote`], Pump's fees in). Answers what the
/// trade gives (tokens on a buy, quote after fees on a sale) and the curve
/// after it.
pub fn pretend_trade(
    global: &Global,
    fee_config: &FeeConfig,
    launch: &Launch,
    reserves: Reserves,
    side: Side,
    amount: u64,
) -> Result<(u64, Reserves)> {
    let curve = curve_at(global, launch, reserves)?;
    let quote = crate::curve::quote(
        global,
        fee_config,
        &curve,
        global.token_total_supply,
        side,
        amount,
        false,
        0,
    )?;
    let after = match side {
        Side::Buy => bought(reserves, quote.amount_out)?,
        Side::Sell => {
            let out = global.initial_real_token_reserves - reserves.real_token;
            if amount > out {
                return Err(Error::new(format!(
                    "the pretend curve sold {out} raw tokens, fewer than the {amount} \
                     this sale gives back"
                )));
            }
            sold(reserves, amount)?
        }
    };
    Ok((quote.amount_out, after))
}

/// `create_v2`'s trailing optional arguments at their defaults (`creator_fee_bps`
/// 0, an `OptionU64`; `is_holder_reward` false, an `OptionBool`): Pump reads an
/// argument that is left off as its default, so they are dropped to keep a
/// launch with a first buy inside a transaction.
const DEFAULT_TRAILING_ARGS: usize = 8 + 1;

/// The launch's instructions: `create_v2`, then (with `first_buy`) the
/// launcher's token account and its `buy_v2` of `first_buy.amount_out` tokens
/// for at most `first_buy.max_in`.
pub fn create(
    global: &Global,
    launch: &Launch,
    first_buy: Option<&Quote>,
) -> Result<Vec<Instruction>> {
    launch.check()?;
    initial_quote_reserves(global, &launch.quote_mint)?;
    let sdk = PumpSdk::new();
    let mut ixs = match first_buy {
        None => vec![sdk.create_v2_instruction(
            launch.mint,
            launch.user,
            launch.name.clone(),
            launch.symbol.clone(),
            launch.uri.clone(),
            launch.creator,
            launch.quote_mint,
            launch.quote_program,
            false,
            false,
            0,
        )],
        Some(buy) => sdk
            .create_v2_and_buy_instruction(
                launch.mint,
                launch.user,
                launch.name.clone(),
                launch.symbol.clone(),
                launch.uri.clone(),
                launch.creator,
                launch.quote_mint,
                launch.quote_program,
                false,
                false,
                0,
                &state::pinned_global(global)?,
                buy.amount_out,
                buy.max_in,
            )
            .ok_or_else(|| Error::new("Pump's global names no fee recipient"))?,
    };
    let create = ixs
        .first_mut()
        .ok_or_else(|| Error::new("the launch built no create_v2"))?;
    let len = create.data.len();
    let trailing = create.data.get(len.saturating_sub(DEFAULT_TRAILING_ARGS)..);
    if trailing != Some(&[0u8; DEFAULT_TRAILING_ARGS][..]) {
        return Err(Error::new(
            "create_v2 does not end in its default optional arguments",
        ));
    }
    create.data.truncate(len - DEFAULT_TRAILING_ARGS);
    Ok(ixs)
}

/// Whether `quote_mint` is SOL.
pub fn is_sol(quote_mint: &Pubkey) -> bool {
    *quote_mint == NATIVE_MINT || *quote_mint == Pubkey::default()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn launch(name: &str, symbol: &str, uri: &str, dry_run: bool) -> Launch {
        Launch {
            mint: Pubkey::default(),
            user: Pubkey::default(),
            creator: Pubkey::default(),
            name: name.into(),
            symbol: symbol.into(),
            uri: uri.into(),
            quote_mint: NATIVE_MINT,
            quote_program: Pubkey::default(),
            dry_run,
        }
    }

    #[test]
    fn only_a_dry_runs_launch_has_an_empty_uri() {
        // INV-739: a launch that may be signed always carries its metadata.
        let live = launch("Sloth Mode", "SLOTH", "", false)
            .check()
            .unwrap_err();
        assert!(live.to_string().contains("a launch needs a uri"));
        let uri = "https://x.io/m";
        assert!(launch("Sloth Mode", "SLOTH", uri, false).check().is_ok());
        assert!(launch("Sloth Mode", "SLOTH", "", true).check().is_ok());
        let marked = launch("Sloth Mode", "SLOTH", uri, true)
            .check()
            .unwrap_err();
        assert!(marked
            .to_string()
            .contains("a dry run's launch pins no metadata"));
        let no_name = launch("", "SLOTH", "", true).check().unwrap_err();
        assert!(no_name.to_string().contains("a launch needs a name"));
        let no_symbol = launch("Sloth Mode", "", "", true).check().unwrap_err();
        assert!(no_symbol.to_string().contains("a launch needs a symbol"));
        let long = "u".repeat(MAX_URI_BYTES + 1);
        assert!(launch("Sloth Mode", "SLOTH", &long, false).check().is_err());
    }
}
