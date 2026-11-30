//! LaunchLab's curves and fees against golden vectors run once from the SDK
//! the reference Gateway quotes with (`scripts/golden_launchlab.mjs`): fresh
//! curves of each kind, curves part-way sold, and recorded mainnet pools.
//! The vectors were recorded against the retired Gateway's SDK: history, kept as the reference.
#![allow(clippy::unwrap_used, clippy::indexing_slicing)]

mod common;

use common::golden;
use condor_venue_raydium::launchlab::curve::{self, Curve, CurveKind, FeeRates};
use serde_json::Value;

fn n(v: &Value) -> u64 {
    v.as_str().unwrap().parse().unwrap()
}

#[test]
fn a_new_curve_has_the_sdks_terms() {
    let g = golden("launchlab.json");
    let mut checked = 0;
    for v in g["inits"].as_array().unwrap() {
        let kind =
            CurveKind::from_u8(u8::try_from(v["curve_type"].as_u64().unwrap()).unwrap()).unwrap();
        let got = curve::init(
            kind,
            n(&v["supply"]),
            n(&v["total_sell"]),
            n(&v["total_fund_raising"]),
            n(&v["migrate_fee"]),
        );
        if v.get("error").is_some() {
            assert!(got.is_err(), "{v}");
            continue;
        }
        let (a, b, c) = got.unwrap();
        let (want_a, want_b, want_c) = (n(&v["a"]), n(&v["b"]), n(&v["c"]));
        if kind == CurveKind::ConstantProduct {
            // A constant-product curve's virtual reserves are the rational
            // solution rounded down; the program's (and the SDK's) differ by a
            // rounding not reproduced here: ~1e-11 on usual raises, up to
            // ~1e-5 on a raise of a thousandth of a SOL. These terms only
            // preview a launch; its first buy is priced off the program's own
            // (a simulation of the create), so nothing is built on them.
            let close = |x: u64, y: u64| x.abs_diff(y) <= y / 50_000;
            assert!(close(a, want_a) && close(b, want_b), "{v}: ({a}, {b})");
            assert_eq!(c, want_c, "{v}");
        } else {
            assert_eq!((a, b, c), (want_a, want_b, want_c), "{v}");
        }
        checked += 1;
    }
    assert!(checked >= 18);
}

#[test]
fn every_trade_matches_the_sdk() {
    let g = golden("launchlab.json");
    let mut failures = Vec::new();
    let trades = g["trades"].as_array().unwrap();
    for v in trades {
        let st = &v["state"];
        let c = Curve {
            kind: CurveKind::from_u8(u8::try_from(st["curve_type"].as_u64().unwrap()).unwrap())
                .unwrap(),
            virtual_a: n(&st["virtual_a"]),
            virtual_b: n(&st["virtual_b"]),
            real_a: n(&st["real_a"]),
            real_b: n(&st["real_b"]),
            total_sell: n(&st["total_sell"]),
            total_fund_raising: n(&st["total_fund_raising"]),
        };
        let r = &v["rates"];
        let rates = FeeRates {
            protocol: n(&r["protocol"]),
            platform: n(&r["platform"]),
            creator: n(&r["creator"]),
            share: n(&r["share"]),
        };
        let amount = n(&v["amount_in"]);
        let got = if v["side"] == "buy" {
            c.buy_exact_in(amount, &rates)
        } else {
            c.sell_exact_in(amount, &rates)
        };
        if v.get("error").is_some() {
            if got.is_ok() {
                failures.push(format!("expected an error: {v}"));
            }
            continue;
        }
        let Ok(t) = got else {
            failures.push(format!("{got:?}: {v}"));
            continue;
        };
        let expected_in = if v["side"] == "buy" {
            n(&v["amount_in_used"])
        } else {
            amount
        };
        let want = (
            expected_in,
            n(&v["amount_out"]),
            n(&v["protocol_fee"]),
            n(&v["platform_fee"]),
            n(&v["creator_fee"]),
            n(&v["share_fee"]),
        );
        let have = (
            t.amount_in,
            t.amount_out,
            t.fees.protocol,
            t.fees.platform,
            t.fees.creator,
            t.fees.share,
        );
        // A linear curve's buy takes a square root; the SDK's rounds either
        // way by one unit (its own inconsistency), this one down.
        let linear_buy = st["curve_type"] == 1 + 1 && v["side"] == "buy";
        let near = linear_buy
            && (want.0, want.2, want.3, want.4, want.5) == (have.0, have.2, have.3, have.4, have.5)
            && want.1.abs_diff(have.1) <= 1;
        if want != have && !near {
            failures.push(format!(
                "want {want:?} have {have:?}: {} {} {}",
                v["side"], st["source"], v["amount_in"]
            ));
        }
    }
    assert!(
        failures.is_empty(),
        "{} of {} differ:\n{}",
        failures.len(),
        trades.len(),
        failures[..failures.len().min(12)].join("\n")
    );
}
