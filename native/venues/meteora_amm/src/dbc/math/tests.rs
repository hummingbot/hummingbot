//! The quote math against the SDK's own answers: golden vectors recorded
//! once from dynamic-bonding-curve-sdk 1.5.12 (`tests/fixtures/dbc_swap`,
//! `record.mjs`) over real mainnet pools and configs, and over fresh configs
//! `buildCurveWithMarketCap` made.

use anchor_lang::AccountDeserialize;
use serde_json::Value;

use super::*;
use crate::dynamic_bonding_curve::accounts::{PoolConfig, VirtualPool};

const FIXTURES: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/dbc_swap");

fn load(name: &str) -> Value {
    let text = std::fs::read_to_string(format!("{FIXTURES}/{name}")).unwrap();
    serde_json::from_str(&text).unwrap()
}

fn base64(text: &str) -> Vec<u8> {
    const ALPHABET: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = Vec::new();
    let (mut acc, mut bits) = (0u32, 0u32);
    for c in text.bytes().filter(|c| *c != b'=') {
        let v = ALPHABET.iter().position(|a| *a == c).unwrap() as u32;
        acc = (acc << 6) | v;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((acc >> bits) as u8);
            acc &= (1 << bits) - 1;
        }
    }
    out
}

fn num<T: std::str::FromStr>(v: &Value) -> T
where
    T::Err: std::fmt::Debug,
{
    match v {
        Value::String(s) => s.parse().unwrap(),
        Value::Number(n) => n.to_string().parse().unwrap(),
        other => panic!("not a number: {other}"),
    }
}

fn mode(code: u64, amount: u64) -> SwapMode {
    match code {
        0 => SwapMode::ExactIn { amount_in: amount },
        1 => SwapMode::PartialFill { amount_in: amount },
        2 => SwapMode::ExactOut { amount_out: amount },
        other => panic!("swap mode {other}"),
    }
}

/// The SDK's answer against ours: equal fields, or the same refusal. An
/// answer is the SDK's fields in `record.mjs`'s `RESULT_FIELDS` order; a
/// refusal, its message.
fn check(what: &str, expected: &Value, got: Result<SwapQuote, QuoteError>) {
    if let Some(err) = expected.as_str() {
        match got {
            Ok(q) => panic!("{what}: the SDK refused ({err}), we quoted {q:?}"),
            Err(e) => {
                let named = [
                    INSUFFICIENT_LIQUIDITY,
                    "Virtual pool is completed",
                    "Amount is zero",
                    "Not enough liquidity",
                ];
                if named.contains(&err) {
                    assert_eq!(e.to_string(), err, "{what}");
                }
            }
        }
        return;
    }
    let q = got.unwrap_or_else(|e| panic!("{what}: the SDK quoted {expected}, we refused: {e}"));
    let optional = |v: &Value| (!v.is_null()).then(|| num::<u128>(v));
    let ours = [
        Some(u128::from(q.amount_left)),
        Some(u128::from(q.included_fee_input_amount)),
        Some(u128::from(q.excluded_fee_input_amount)),
        Some(u128::from(q.output_amount)),
        Some(q.next_sqrt_price),
        Some(u128::from(q.trading_fee)),
        Some(u128::from(q.protocol_fee)),
        Some(u128::from(q.referral_fee)),
        q.minimum_amount_out.map(u128::from),
        q.maximum_amount_in.map(u128::from),
    ];
    let theirs: Vec<Option<u128>> = expected.as_array().unwrap().iter().map(optional).collect();
    assert_eq!(ours.to_vec(), theirs, "{what}");
}

#[test]
fn live_pools_quote_as_the_sdk_does() {
    let accounts = load("accounts.json");
    let vectors = load("vectors.json");
    let mut seen = std::collections::BTreeMap::<String, (usize, usize)>::new();
    for v in vectors["pools"].as_array().unwrap() {
        let case = v[0].as_str().unwrap();
        let acct = &accounts[case];
        let pool =
            VirtualPool::try_deserialize(&mut &base64(acct["pool_data"].as_str().unwrap())[..])
                .unwrap();
        let config =
            PoolConfig::try_deserialize(&mut &base64(acct["config_data"].as_str().unwrap())[..])
                .unwrap();
        let amount: u64 = num(&v[3]);
        let got = swap_quote(
            &pool,
            &config,
            v[1].as_bool().unwrap(),
            mode(v[2].as_u64().unwrap(), amount),
            v[5].as_bool().unwrap(),
            v[6].as_bool().unwrap(),
            num(&v[4]),
            num(&v[7]),
        );
        let entry = seen.entry(case.to_string()).or_default();
        if v[8].is_array() {
            entry.0 += 1;
        } else {
            entry.1 += 1;
        }
        check(&format!("{v}"), &v[8], got);
    }
    // Every pool quoted, both answers and refusals.
    assert_eq!(seen.len(), accounts.as_object().unwrap().len());
    let quoted: usize = seen.values().map(|(ok, _)| ok).sum();
    assert!(quoted > 5_000, "{seen:?}");
}

#[test]
fn fresh_pools_quote_as_the_sdk_does() {
    let vectors = load("vectors.json");
    for f in vectors["fresh"].as_array().unwrap() {
        let case = f["case"].as_str().unwrap();
        let c = &f["config"];
        let curve: Vec<CurvePoint> = c["curve"]
            .as_array()
            .unwrap()
            .iter()
            .map(|p| CurvePoint {
                sqrt_price: num(&p[0]),
                liquidity: num(&p[1]),
            })
            .collect();
        let sqrt_start_price: u128 = num(&c["sqrt_start_price"]);
        let threshold: u64 = num(&c["migration_quote_threshold"]);
        let migration_sqrt_price =
            migration_threshold_sqrt_price(threshold, sqrt_start_price, &curve).unwrap();
        assert_eq!(
            migration_sqrt_price,
            num::<u128>(&f["migration_sqrt_price"]),
            "{case}"
        );
        let b = &c["base_fee"];
        let config = QuoteConfig {
            base_fee: BaseFee {
                cliff_fee_numerator: num(&b["cliff_fee_numerator"]),
                first_factor: num(&b["first_factor"]),
                second_factor: num(&b["second_factor"]),
                third_factor: num(&b["third_factor"]),
                base_fee_mode: num(&b["base_fee_mode"]),
            },
            dynamic_fee: (!c["dynamic_fee"].is_null()).then(|| DynamicFee {
                bin_step: num(&c["dynamic_fee"]["bin_step"]),
                variable_fee_control: num(&c["dynamic_fee"]["variable_fee_control"]),
            }),
            collect_fee_mode: num(&c["collect_fee_mode"]),
            migration_quote_threshold: threshold,
            migration_sqrt_price,
            sqrt_start_price,
            curve,
        };
        for q in f["quotes"].as_array().unwrap() {
            let amount: u64 = num(&q[2]);
            let got = fresh_quote(
                &config,
                q[0].as_bool().unwrap(),
                mode(q[1].as_u64().unwrap(), amount),
                false,
                false,
                0,
                num(&q[3]),
            );
            check(&format!("{case} {q}"), &q[4], got);
        }
    }
}

#[test]
fn a_buy_past_the_threshold_is_insufficient_liquidity() {
    let err = QuoteError::InsufficientLiquidity;
    assert_eq!(err.to_string(), "Insufficient Liquidity");
    let core: condor_tx_core::Error = err.into();
    assert_eq!(core.0, INSUFFICIENT_LIQUIDITY);
}

#[test]
fn the_price_reads_off_the_sqrt_price() {
    // sqrt_price 2^64 is a raw price of 1: one 6-decimal token for 1e-3 SOL.
    let price = price_from_sqrt_price(1u128 << 64, 6, 9);
    assert!((price - 1e-3).abs() < 1e-15, "{price}");
    assert_eq!(migration_progress(5, 10), 0.5);
    assert_eq!(migration_progress(20, 10), 1.0);
    assert_eq!(migration_progress(1, 0), 0.0);
}

#[test]
fn a_launch_config_quotes_its_first_buy() {
    use crate::dbc::build_curve::{launch_config, CurveTerms, LaunchTerms, QuoteAsset};
    let params = launch_config(&LaunchTerms {
        curve: CurveTerms {
            quote: QuoteAsset::Sol,
            initial_market_cap: None,
            graduation_market_cap: None,
            base_fee_bps: 100,
            pool_fee_bps: 100,
            supply: None,
        },
        partner: None,
    })
    .unwrap();
    let config = QuoteConfig::from_config_parameters(&params).unwrap();
    assert!(config.migration_sqrt_price > config.sqrt_start_price);
    // 0.1 SOL buys tokens; the whole raise and more is past the threshold.
    let q = fresh_quote(
        &config,
        false,
        SwapMode::ExactIn {
            amount_in: 100_000_000,
        },
        false,
        false,
        0,
        200,
    )
    .unwrap();
    assert!(q.output_amount > 0 && q.minimum_amount_out < Some(q.output_amount));
    let past = params.migration_quote_threshold * 2;
    assert_eq!(
        fresh_quote(
            &config,
            false,
            SwapMode::ExactIn { amount_in: past },
            false,
            false,
            0,
            0
        ),
        Err(QuoteError::InsufficientLiquidity)
    );
    let fill = fresh_quote(
        &config,
        false,
        SwapMode::PartialFill { amount_in: past },
        false,
        false,
        0,
        0,
    )
    .unwrap();
    assert!(fill.amount_left > 0);
    assert_eq!(fill.next_sqrt_price, config.migration_sqrt_price);
}
