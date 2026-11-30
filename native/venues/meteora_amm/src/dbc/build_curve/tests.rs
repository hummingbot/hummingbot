//! Golden vectors: every case in `tests/fixtures/dbc_curve/cases.json` was
//! built by Gateway's own code (`record.js` beside it). A config must encode
//! to the same `create_config` argument bytes, a preview must give the same
//! numbers, and a refusal must refuse. The vectors were recorded from
//! gateway-condor-agents, now retired: they are history, kept as the reference.

use anchor_lang::AnchorSerialize;
use serde_json::Value;

use super::*;

const CASES: &str = include_str!("../../../tests/fixtures/dbc_curve/cases.json");

/// Refusals Gateway's request schema makes before its code runs; its code
/// alone (what `record.js` calls) fails later with another message.
const SCHEMA_REFUSALS: [&str; 2] = ["refuse-partner-fee-high", "refuse-partner-lp-high"];

fn cases() -> Vec<Value> {
    serde_json::from_str::<Value>(CASES)
        .unwrap()
        .as_array()
        .unwrap()
        .clone()
}

fn curve_terms(input: &Value) -> CurveTerms {
    let quote =
        QuoteAsset::from_mint(&input["quoteMint"].as_str().unwrap().parse().unwrap()).unwrap();
    CurveTerms {
        quote,
        initial_market_cap: input["initialMarketCap"].as_f64(),
        graduation_market_cap: input["graduationMarketCap"].as_f64(),
        base_fee_bps: input["baseFeeBps"].as_u64().unwrap() as u16,
        pool_fee_bps: input["poolFeeBps"].as_u64().unwrap() as u16,
        supply: input["supply"].as_u64(),
    }
}

fn launch_terms(input: &Value) -> LaunchTerms {
    let partner = input.get("partner").map(|_| PartnerTerms {
        fee_pct: input["partnerFeePct"].as_u64().unwrap() as u8,
        locked_lp_pct: input["partnerLockedLpPct"].as_u64().unwrap() as u8,
    });
    LaunchTerms {
        curve: curve_terms(input),
        partner,
    }
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

#[test]
fn every_config_is_the_recorded_one() {
    let mut built = 0;
    for case in cases() {
        let name = case["name"].as_str().unwrap();
        let result = launch_config(&launch_terms(&case["input"]));
        match (case.get("config"), result) {
            (Some(expected), Ok(config)) => {
                let want = &expected["config"];
                assert_eq!(
                    config.migration_quote_threshold.to_string(),
                    want["migrationQuoteThreshold"].as_str().unwrap(),
                    "{name}: migration quote threshold"
                );
                assert_eq!(
                    config.sqrt_start_price.to_string(),
                    want["sqrtStartPrice"].as_str().unwrap(),
                    "{name}: sqrt start price"
                );
                let curve: Vec<(String, String)> = config
                    .curve
                    .iter()
                    .map(|p| (p.sqrt_price.to_string(), p.liquidity.to_string()))
                    .collect();
                let want_curve: Vec<(String, String)> = want["curve"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|p| {
                        (
                            p["sqrtPrice"].as_str().unwrap().to_string(),
                            p["liquidity"].as_str().unwrap().to_string(),
                        )
                    })
                    .collect();
                assert_eq!(curve, want_curve, "{name}: curve");
                let mut bytes = Vec::new();
                config.serialize(&mut bytes).unwrap();
                assert_eq!(
                    hex(&bytes),
                    expected["args"].as_str().unwrap(),
                    "{name}: encoded config"
                );
                built += 1;
            }
            (None, Err(e)) => {
                if !SCHEMA_REFUSALS.contains(&name) {
                    assert_eq!(
                        e.0,
                        case["configError"].as_str().unwrap(),
                        "{name}: refusal"
                    );
                }
            }
            (Some(_), Err(e)) => panic!("{name}: Gateway built it, this refused: {e}"),
            (None, Ok(_)) => panic!(
                "{name}: Gateway refused it ({}), this built it",
                case["configError"]
            ),
        }
    }
    assert!(built >= 90, "only {built} configs compared");
}

#[test]
fn every_preview_is_the_recorded_one() {
    let mut previewed = 0;
    for case in cases() {
        let name = case["name"].as_str().unwrap();
        let result = launch_curve_preview(&curve_terms(&case["input"]));
        match (case.get("preview"), result) {
            (Some(want), Ok(got)) => {
                assert_eq!(
                    got.virtual_base,
                    want["virtualBase"].as_f64().unwrap(),
                    "{name}: virtualBase"
                );
                assert_eq!(
                    got.virtual_quote,
                    want["virtualQuote"].as_f64().unwrap(),
                    "{name}: virtualQuote"
                );
                assert_eq!(
                    got.sellable_base,
                    want["sellableBase"].as_f64().unwrap(),
                    "{name}: sellableBase"
                );
                assert_eq!(
                    got.graduation_quote,
                    want["graduationQuote"].as_f64().unwrap(),
                    "{name}: graduationQuote"
                );
                assert_eq!(
                    u64::from(got.fee_bps),
                    want["feeBps"].as_u64().unwrap(),
                    "{name}: feeBps"
                );
                previewed += 1;
            }
            (None, Err(e)) => assert_eq!(
                e.0,
                case["previewError"].as_str().unwrap(),
                "{name}: refusal"
            ),
            (Some(_), Err(e)) => panic!("{name}: Gateway previewed it, this refused: {e}"),
            (None, Ok(_)) => panic!(
                "{name}: Gateway refused it ({}), this previewed it",
                case["previewError"]
            ),
        }
    }
    assert!(previewed >= 90, "only {previewed} previews compared");
}

#[test]
fn a_quote_mint_other_than_sol_or_usdc_is_refused() {
    let bonk = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
        .parse()
        .unwrap();
    let e = QuoteAsset::from_mint(&bonk).unwrap_err();
    assert!(e.0.starts_with("a launch cannot be quoted in DezX"), "{e}");
}
