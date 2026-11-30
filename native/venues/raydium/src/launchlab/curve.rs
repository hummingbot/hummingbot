//! LaunchLab's bonding curves and trade fees, written from the program's
//! account state (a pool's virtual and real reserves, its global and platform
//! configs' fee rates) and the curves' public definitions. Checked against
//! golden vectors run once from Raydium's SDK and against mainnet simulations;
//! no SDK code is copied or translated.
//!
//! Base is the launched token (`A`), quote what it sells for (`B`). A pool
//! holds virtual reserves `a`, `b` and what it has sold and raised,
//! `real_a`, `real_b`; it sells at most `total_sell` for `total_fund_raising`.

use condor_tx_core::{Error, Result};

/// Fee rates are millionths.
pub const FEE_DENOMINATOR: u64 = 1_000_000;

/// The price curve a global config sets (`curve_type`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CurveKind {
    /// `(a - real_a) × (b + real_b)` held constant.
    ConstantProduct,
    /// One price, `b / a`.
    Fixed,
    /// A price rising linearly with what is sold: `a × sold / 2^64`.
    Linear,
}

impl CurveKind {
    pub fn from_u8(curve_type: u8) -> Result<Self> {
        match curve_type {
            0 => Ok(Self::ConstantProduct),
            1 => Ok(Self::Fixed),
            2 => Ok(Self::Linear),
            other => Err(Error::new(format!("unknown LaunchLab curve type {other}"))),
        }
    }
}

/// A curve as a pool holds it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Curve {
    pub kind: CurveKind,
    pub virtual_a: u64,
    pub virtual_b: u64,
    pub real_a: u64,
    pub real_b: u64,
    pub total_sell: u64,
    pub total_fund_raising: u64,
}

/// What a trade's fee pays: the protocol (the global config's trade fee),
/// the platform, the creator and an optional share to whoever routed it.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct FeeRates {
    pub protocol: u64,
    pub platform: u64,
    pub creator: u64,
    pub share: u64,
}

impl FeeRates {
    fn total(&self) -> Result<u64> {
        self.protocol
            .checked_add(self.platform)
            .and_then(|t| t.checked_add(self.creator))
            .and_then(|t| t.checked_add(self.share))
            .filter(|t| *t < FEE_DENOMINATOR)
            .ok_or_else(|| Error::new("LaunchLab's fee rates add up to 100% or more"))
    }
}

/// A trade's fee, by who is paid.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Fees {
    pub protocol: u64,
    pub platform: u64,
    pub creator: u64,
    pub share: u64,
}

impl Fees {
    pub fn total(&self) -> u64 {
        self.protocol + self.platform + self.creator + self.share
    }
}

/// A trade as the curve settles it: `amount_in` is what it takes (less than
/// asked when a buy reaches the curve's end), `amount_out` what it gives.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Trade {
    pub amount_in: u64,
    pub amount_out: u64,
    pub fees: Fees,
}

fn mul_div_floor(a: u128, b: u128, c: u128) -> Result<u128> {
    if c == 0 {
        return Err(Error::new("a curve divides by zero"));
    }
    a.checked_mul(b)
        .map(|n| n / c)
        .ok_or_else(|| Error::new("a curve computation overflows"))
}

fn mul_div_ceil(a: u128, b: u128, c: u128) -> Result<u128> {
    if c == 0 {
        return Err(Error::new("a curve divides by zero"));
    }
    a.checked_mul(b)
        .map(|n| n.div_ceil(c))
        .ok_or_else(|| Error::new("a curve computation overflows"))
}

fn to_u64(v: u128) -> Result<u64> {
    u64::try_from(v).map_err(|_| Error::new("a curve amount overflows u64"))
}

/// A fee of `amount` at `rate` millionths, rounded up.
pub fn fee_on(amount: u64, rate: u64) -> Result<u64> {
    to_u64(mul_div_ceil(
        amount.into(),
        rate.into(),
        FEE_DENOMINATOR.into(),
    )?)
}

/// `total` split by the rates: the platform, creator and share parts rounded
/// down, the protocol taking the rest.
pub fn split(total: u64, rates: &FeeRates) -> Result<Fees> {
    let sum = u128::from(rates.total()?);
    if sum == 0 {
        return Ok(Fees::default());
    }
    let part =
        |rate: u64| -> Result<u64> { to_u64(mul_div_floor(total.into(), rate.into(), sum)?) };
    let platform = part(rates.platform)?;
    let creator = part(rates.creator)?;
    let share = part(rates.share)?;
    Ok(Fees {
        protocol: total - platform - creator - share,
        platform,
        creator,
        share,
    })
}

const Q64: u128 = 1 << 64;

#[allow(clippy::all)]
mod wide {
    uint::construct_uint! {
        /// Wide enough for a launch's terms multiplied together.
        pub struct U256(4);
    }
}
use wide::U256;

fn wide_mul_div_floor(a: u128, b: u128, c: u128) -> Result<u128> {
    if c == 0 {
        return Err(Error::new("a curve divides by zero"));
    }
    let v = U256::from(a) * U256::from(b) / U256::from(c);
    if v > U256::from(u128::MAX) {
        return Err(Error::new("a curve computation overflows"));
    }
    Ok(v.as_u128())
}

fn isqrt(n: u128) -> u128 {
    if n < 2 {
        return n;
    }
    let mut x = 1u128 << (n.ilog2() / 2 + 1);
    loop {
        let y = (x + n / x) / 2;
        if y >= x {
            return x;
        }
        x = y;
    }
}

impl Curve {
    fn left_a(&self) -> Result<u128> {
        self.virtual_a
            .checked_sub(self.real_a)
            .map(u128::from)
            .ok_or_else(|| Error::new("the pool has sold more than its virtual base"))
    }

    fn real_b_u128(&self) -> u128 {
        u128::from(self.real_b)
    }

    /// What a linear curve has raised once `sold` is sold, rounded up:
    /// `k·sold²/2^65`.
    fn raised_at(&self, sold: u128) -> Result<u128> {
        let square = sold
            .checked_mul(sold)
            .ok_or_else(|| Error::new("a curve computation overflows"))?;
        mul_div_ceil(self.virtual_a.into(), square, 2 * Q64)
    }

    fn with_b(&self) -> u128 {
        u128::from(self.virtual_b) + u128::from(self.real_b)
    }

    /// Base out for `net` quote in, fees already taken.
    fn base_out(&self, net: u64) -> Result<u64> {
        let net = u128::from(net);
        to_u64(match self.kind {
            CurveKind::ConstantProduct => mul_div_floor(self.left_a()?, net, self.with_b() + net)?,
            CurveKind::Fixed => mul_div_floor(net, self.virtual_a.into(), self.virtual_b.into())?,
            CurveKind::Linear => {
                // What has sold is where the raise, plus this, reaches on
                // the quadratic it pays for: sold² = 2·raised·2^64/k.
                let raised = self.real_b_u128() + net;
                let x1 = isqrt(mul_div_floor(2 * raised, Q64, self.virtual_a.into())?);
                x1.saturating_sub(self.real_a.into())
            }
        })
    }

    /// Quote in (fees not included) that buys exactly `out` base.
    fn quote_for_base(&self, out: u64) -> Result<u64> {
        let out = u128::from(out);
        to_u64(match self.kind {
            CurveKind::ConstantProduct => {
                let left = self.left_a()?;
                if out >= left {
                    return Err(Error::new("the curve cannot sell that much"));
                }
                mul_div_ceil(self.with_b(), out, left - out)?
            }
            CurveKind::Fixed => mul_div_ceil(out, self.virtual_b.into(), self.virtual_a.into())?,
            CurveKind::Linear => {
                let x1 = u128::from(self.real_a) + out;
                self.raised_at(x1)?.saturating_sub(self.real_b_u128())
            }
        })
    }

    /// Quote out (fees not taken) for `a` base sold back.
    fn quote_out(&self, a: u64) -> Result<u64> {
        let a = u128::from(a);
        to_u64(match self.kind {
            CurveKind::ConstantProduct => mul_div_floor(self.with_b(), a, self.left_a()? + a)?,
            CurveKind::Fixed => mul_div_floor(a, self.virtual_b.into(), self.virtual_a.into())?,
            CurveKind::Linear => {
                let x1 = u128::from(self.real_a)
                    .checked_sub(a)
                    .ok_or_else(|| Error::new("more base is sold back than was bought"))?;
                self.real_b_u128().saturating_sub(self.raised_at(x1)?)
            }
        })
    }

    /// Buying with exactly `amount_in` quote (`buy_exact_in`). A buy past
    /// what the curve still sells fills it to its end, for less.
    pub fn buy_exact_in(&self, amount_in: u64, rates: &FeeRates) -> Result<Trade> {
        let total_rate = rates.total()?;
        let fee = fee_on(amount_in, total_rate)?;
        let net = amount_in - fee;
        let left = self
            .total_sell
            .checked_sub(self.real_a)
            .ok_or_else(|| Error::new("the pool has sold more than its curve"))?;
        let out = self.base_out(net)?;
        if out <= left {
            return Ok(Trade {
                amount_in,
                amount_out: out,
                fees: split(fee, rates)?,
            });
        }
        // The rest of the curve, and what it costs with the fee on top.
        let net = self.quote_for_base(left)?;
        let gross = to_u64(mul_div_ceil(
            net.into(),
            FEE_DENOMINATOR.into(),
            (FEE_DENOMINATOR - total_rate).into(),
        )?)?;
        Ok(Trade {
            amount_in: gross,
            amount_out: left,
            fees: split(gross - net, rates)?,
        })
    }

    /// Selling exactly `amount_in` base (`sell_exact_in`).
    pub fn sell_exact_in(&self, amount_in: u64, rates: &FeeRates) -> Result<Trade> {
        if amount_in > self.real_a {
            return Err(Error::new(format!(
                "the curve has sold {}; it cannot buy back {amount_in}",
                self.real_a
            )));
        }
        let gross = self.quote_out(amount_in)?;
        let fee = fee_on(gross, rates.total()?)?;
        Ok(Trade {
            amount_in,
            amount_out: gross - fee,
            fees: split(fee, rates)?,
        })
    }

    /// Quote per base at the curve's current point, as a ratio of raw units.
    pub fn price(&self) -> Result<(u128, u128)> {
        Ok(match self.kind {
            CurveKind::ConstantProduct => (self.with_b(), self.left_a()?),
            CurveKind::Fixed => (self.virtual_b.into(), self.virtual_a.into()),
            CurveKind::Linear => (u128::from(self.virtual_a) * u128::from(self.real_a), Q64),
        })
    }
}

/// A new curve's terms, as `initialize_v2` sets them: `(virtual_a,
/// virtual_b, total_sell)` for a launch of `supply` that sells
/// `total_sell` for `total_fund_raising` and graduates at the price its last
/// sale reached, the rest of the supply and the raise less `migrate_fee`
/// seeding the pool. A constant-product curve sells what it is told; a fixed
/// or linear one sells what that price continuity requires.
pub fn init(
    kind: CurveKind,
    supply: u64,
    total_sell: u64,
    total_fund_raising: u64,
    migrate_fee: u64,
) -> Result<(u64, u64, u64)> {
    let f = u128::from(total_fund_raising);
    let q = f
        .checked_sub(migrate_fee.into())
        .filter(|q| *q > 0)
        .ok_or_else(|| Error::new("the raise does not cover the migration fee"))?;
    let supply = u128::from(supply);
    match kind {
        CurveKind::ConstantProduct => {
            let s = u128::from(total_sell);
            let m = supply
                .checked_sub(s)
                .ok_or_else(|| Error::new("the curve sells more than the supply"))?;
            // a·f = s·(b + f) and (b + f)/(a − s) = q/m give
            // b = f²m/(qs − fm) and a = qs²/(qs − fm).
            let qs = q
                .checked_mul(s)
                .ok_or_else(|| Error::new("the curve's terms overflow"))?;
            let fm = f
                .checked_mul(m)
                .ok_or_else(|| Error::new("the curve's terms overflow"))?;
            let d = qs.checked_sub(fm).filter(|d| *d > 0).ok_or_else(|| {
                Error::new("the curve must sell more of the supply than it keeps for the pool")
            })?;
            let b = wide_mul_div_floor(f * f, m, d)?;
            let a = wide_mul_div_floor(qs, s, d)?;
            Ok((to_u64(a)?, to_u64(b)?, total_sell))
        }
        CurveKind::Fixed => {
            // One price f/s must be the pool's q/(supply − s).
            let s = mul_div_floor(f, supply, f + q)?;
            Ok((to_u64(s)?, total_fund_raising, to_u64(s)?))
        }
        CurveKind::Linear => {
            // Raising f = k·s²/2 and ending at k·s = q/(supply − s).
            let s = mul_div_floor(2 * f, supply, q + 2 * f)?;
            let k = mul_div_floor(
                2 * f,
                Q64,
                s.checked_mul(s)
                    .ok_or_else(|| Error::new("the curve's terms overflow"))?,
            )?;
            if k == 0 {
                return Err(Error::new("the linear curve's slope rounds to zero"));
            }
            Ok((to_u64(k)?, 0, to_u64(s)?))
        }
    }
}
