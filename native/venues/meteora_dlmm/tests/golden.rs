//! The strategy distributions and deposit bounds against golden vectors
//! recorded from @meteora-ag/dlmm 1.7.5 (`tests/golden/record.cjs`).

#![allow(clippy::unwrap_used, clippy::indexing_slicing)]
use meteora_dlmm::bn::bn;
use meteora_dlmm::strategy::{amount_into_bins, build_parameters, slippage_max_amount, Strategy};
use num_bigint::BigInt;
use serde_json::Value;

fn vectors() -> Value {
    serde_json::from_str(include_str!("golden/vectors.json")).unwrap()
}

fn int(v: &Value) -> BigInt {
    v.as_str().unwrap().parse().unwrap()
}

#[test]
fn distributions_match_the_sdk() {
    let mut failures = Vec::new();
    let cases = vectors()["strategies"].as_array().unwrap().clone();
    for case in &cases {
        let bin_step = case["binStep"].as_u64().unwrap() as u16;
        let active = case["activeId"].as_i64().unwrap();
        let (min, max) = (
            case["minDelta"].as_i64().unwrap(),
            case["maxDelta"].as_i64().unwrap(),
        );
        let ax: u64 = case["ax"].as_str().unwrap().parse().unwrap();
        let ay: u64 = case["ay"].as_str().unwrap().parse().unwrap();
        let strategy = Strategy::from_index(case["strategyType"].as_u64().unwrap() as u8).unwrap();
        let got = build_parameters(strategy, ax, ay, min, max, bin_step, false, active);
        if case.get("error").is_some() {
            if got.is_ok() {
                failures.push(format!("{case}: the SDK refuses, we do not"));
            }
            continue;
        }
        let p = match got {
            Ok(p) => p,
            Err(e) => {
                failures.push(format!("{case}: {e}"));
                continue;
            }
        };
        let want = (
            int(&case["x0"]),
            int(&case["y0"]),
            int(&case["deltaX"]),
            int(&case["deltaY"]),
        );
        if (
            p.x0.clone(),
            p.y0.clone(),
            p.delta_x.clone(),
            p.delta_y.clone(),
        ) != want
        {
            failures.push(format!(
                "step {bin_step} active {active} [{min},{max}] {ax}/{ay} {strategy:?}: ({}, {}, {}, {}) against {want:?}",
                p.x0, p.y0, p.delta_x, p.delta_y
            ));
            continue;
        }
        let bins = amount_into_bins(
            active, min, max, &p.delta_x, &p.delta_y, &p.x0, &p.y0, bin_step, false,
        );
        let want_bins: Vec<(i64, BigInt, BigInt)> = case["bins"]
            .as_array()
            .unwrap()
            .iter()
            .map(|b| (b[0].as_i64().unwrap(), int(&b[1]), int(&b[2])))
            .collect();
        let got_bins: Vec<(i64, BigInt, BigInt)> = bins
            .into_iter()
            .map(|b| (b.bin_id, b.amount_x, b.amount_y))
            .collect();
        if got_bins != want_bins {
            failures.push(format!(
                "step {bin_step} active {active} [{min},{max}] {strategy:?}: bins differ"
            ));
        }
    }
    assert!(
        failures.is_empty(),
        "{} of {} differ:\n{}",
        failures.len(),
        cases.len(),
        failures.join("\n")
    );
}

#[test]
fn slippage_bounds_match_the_sdk() {
    for case in vectors()["slippage"].as_array().unwrap() {
        let amount = int(&case["amount"]);
        let pct = case["pct"].as_f64().unwrap();
        let bps = (pct * 100.0).round() as u64;
        let want: BigInt = int(&case["max"]);
        match slippage_max_amount(&amount, bps) {
            Ok(got) => assert_eq!(bn(got), want, "{case}"),
            Err(e) => assert!(want > bn(u64::MAX), "{case}: {e}"),
        }
    }
}
