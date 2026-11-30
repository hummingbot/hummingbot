//! The DAMM v2 math port against golden vectors that Meteora's own SDK
//! (@meteora-ag/cp-amm-sdk 1.5.0) computed over real mainnet pools and
//! variants of them (tests/fixtures/damm: record_accounts.py, golden.js).
//! Every answer must be equal, digit for digit; where the SDK threw, the port
//! must refuse too.

#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::indexing_slicing,
    clippy::panic
)]

use std::collections::HashMap;

use anchor_lang::AccountDeserialize;
use meteora_amm::cp_amm::accounts::{Pool, Position};
use meteora_amm::damm::math::{
    deposit_quote, liquidity_delta, price_from_sqrt_price, swap_quote, unclaimed_position_fee,
    withdraw_quote, MintTransferFee, PoolLiquidity, QuoteTokens, SwapMode, TransferFee,
};
use serde_json::Value;

fn hex(s: &str) -> Vec<u8> {
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap())
        .collect()
}

struct Golden {
    json: Value,
    pools: HashMap<String, Pool>,
    positions: HashMap<String, Position>,
}

fn golden() -> Golden {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/tests/fixtures/damm/golden.json"
    );
    let json: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    let pools = json["pools"]
        .as_object()
        .unwrap()
        .iter()
        .map(|(k, v)| {
            let data = hex(v["data"].as_str().unwrap());
            (k.clone(), Pool::try_deserialize(&mut &data[..]).unwrap())
        })
        .collect();
    let positions = json["positions"]
        .as_object()
        .unwrap()
        .iter()
        .map(|(k, v)| {
            let data = hex(v.as_str().unwrap());
            (
                k.clone(),
                Position::try_deserialize(&mut &data[..]).unwrap(),
            )
        })
        .collect();
    Golden {
        json,
        pools,
        positions,
    }
}

fn u(v: &Value) -> u64 {
    v.as_str().unwrap().parse().unwrap()
}

fn u128_of(v: &Value) -> u128 {
    v.as_str().unwrap().parse().unwrap()
}

fn cases<'a>(g: &'a Golden, key: &str) -> &'a Vec<Value> {
    g.json[key].as_array().unwrap()
}

/// A decimal.js string, as `Number()` reads it.
fn number(v: &Value) -> f64 {
    v.as_str().unwrap().parse().unwrap()
}

fn mode_of(case: &Value, amount: u64) -> SwapMode {
    match case["mode"].as_str().unwrap() {
        "ExactIn" => SwapMode::ExactIn { amount_in: amount },
        "PartialFill" => SwapMode::PartialFill { amount_in: amount },
        "ExactOut" => SwapMode::ExactOut { amount_out: amount },
        m => panic!("unknown mode {m}"),
    }
}

fn transfer_fee(name: &str, epoch: u64) -> MintTransferFee {
    let (older, newer) = match name {
        "newer" => ((0, 1_000_000, 50), (500, 5_000_000, 125)),
        "older" => ((0, 2_000_000, 300), (5000, 5_000_000, 125)),
        "capped" => ((0, 10, 100), (1, 10, 100)),
        "full" => ((0, 7, 10000), (1, 7, 10000)),
        n => panic!("unknown fee {n}"),
    };
    let fee = |(epoch, maximum_fee, bps): (u64, u64, u16)| TransferFee {
        epoch,
        maximum_fee,
        transfer_fee_basis_points: bps,
    };
    MintTransferFee {
        older: fee(older),
        newer: fee(newer),
        current_epoch: epoch,
    }
}

#[test]
fn swap_quotes_equal_the_sdks() {
    let g = golden();
    let mut checked = 0;
    for case in cases(&g, "swaps") {
        let pool = &g.pools[case["pool"].as_str().unwrap()];
        let amount = u(&case["amount"]);
        let out = &case["out"];
        let got = swap_quote(
            pool,
            case["currentPoint"].as_u64().unwrap(),
            case["aToB"].as_bool().unwrap(),
            mode_of(case, amount),
            case["hasReferral"].as_bool().unwrap(),
            case["slippageBps"].as_u64().unwrap() as u32,
            QuoteTokens {
                token_a_decimal: case["tokenADecimal"].as_u64().unwrap() as u8,
                token_b_decimal: case["tokenBDecimal"].as_u64().unwrap() as u8,
                input_fee: None,
                output_fee: None,
            },
        );
        if out.get("error").is_some() {
            assert!(
                got.is_err(),
                "{case}: the SDK threw, the port answered {got:?}"
            );
            continue;
        }
        let q = got.unwrap_or_else(|e| panic!("{case}: {e}"));
        let r = q.result;
        assert_eq!(r.amount_left, u(&out["amountLeft"]), "{case}");
        assert_eq!(
            r.included_fee_input_amount,
            u(&out["includedFeeInputAmount"]),
            "{case}"
        );
        assert_eq!(
            r.excluded_fee_input_amount,
            u(&out["excludedFeeInputAmount"]),
            "{case}"
        );
        assert_eq!(r.output_amount, u(&out["outputAmount"]), "{case}");
        assert_eq!(r.next_sqrt_price, u128_of(&out["nextSqrtPrice"]), "{case}");
        assert_eq!(r.fees.claiming_fee, u(&out["claimingFee"]), "{case}");
        assert_eq!(r.fees.compounding_fee, u(&out["compoundingFee"]), "{case}");
        assert_eq!(r.fees.protocol_fee, u(&out["protocolFee"]), "{case}");
        assert_eq!(r.fees.referral_fee, u(&out["referralFee"]), "{case}");
        assert_eq!(
            q.minimum_amount_out,
            out.get("minimumAmountOut").map(u),
            "{case}"
        );
        assert_eq!(
            q.maximum_amount_in,
            out.get("maximumAmountIn").map(u),
            "{case}"
        );
        assert_eq!(q.price_impact, number(&out["priceImpact"]), "{case}");
        checked += 1;
    }
    assert!(checked > 2000, "only {checked} answered swap cases");
}

#[test]
fn transfer_fees_equal_the_sdks() {
    let g = golden();
    for case in cases(&g, "transferFees") {
        let pool = &g.pools[case["pool"].as_str().unwrap()];
        let fee = transfer_fee(
            case["fee"].as_str().unwrap(),
            case["epoch"].as_u64().unwrap(),
        );
        let side = case["side"].as_str().unwrap();
        let out = &case["out"];
        let input = (side != "output").then_some(&fee);
        let output = (side != "input").then_some(&fee);
        match case["kind"].as_str().unwrap() {
            "swap" => {
                let got = swap_quote(
                    pool,
                    case["currentPoint"].as_u64().unwrap(),
                    case["aToB"].as_bool().unwrap(),
                    mode_of(case, u(&case["amount"])),
                    false,
                    100,
                    QuoteTokens {
                        token_a_decimal: 9,
                        token_b_decimal: 6,
                        input_fee: input,
                        output_fee: output,
                    },
                );
                if out.get("error").is_some() {
                    assert!(
                        got.is_err(),
                        "{case}: the SDK threw, the port answered {got:?}"
                    );
                    continue;
                }
                let q = got.unwrap_or_else(|e| panic!("{case}: {e}"));
                assert_eq!(q.result.output_amount, u(&out["outputAmount"]), "{case}");
                assert_eq!(
                    q.result.included_fee_input_amount,
                    u(&out["includedFeeInputAmount"]),
                    "{case}"
                );
                assert_eq!(
                    q.minimum_amount_out,
                    out.get("minimumAmountOut").map(u),
                    "{case}"
                );
                assert_eq!(
                    q.maximum_amount_in,
                    out.get("maximumAmountIn").map(u),
                    "{case}"
                );
                assert_eq!(q.price_impact, number(&out["priceImpact"]), "{case}");
            }
            "deposit" => {
                let got = deposit_quote(
                    &PoolLiquidity::of(pool).unwrap(),
                    u(&case["amount"]),
                    case["isTokenA"].as_bool().unwrap(),
                    input,
                    output,
                )
                .unwrap_or_else(|e| panic!("{case}: {e}"));
                assert_eq!(
                    got.actual_input_amount,
                    u(&out["actualInputAmount"]),
                    "{case}"
                );
                assert_eq!(
                    got.liquidity_delta,
                    u128_of(&out["liquidityDelta"]),
                    "{case}"
                );
                assert_eq!(got.output_amount, u(&out["outputAmount"]), "{case}");
            }
            "withdraw" => {
                let (a_fee, b_fee) = if side == "input" {
                    (Some(&fee), None)
                } else {
                    (None, Some(&fee))
                };
                let got = withdraw_quote(
                    &PoolLiquidity::of(pool).unwrap(),
                    u128_of(&case["liquidityDelta"]),
                    a_fee,
                    b_fee,
                )
                .unwrap_or_else(|e| panic!("{case}: {e}"));
                assert_eq!(got.out_amount_a, u(&out["outAmountA"]), "{case}");
                assert_eq!(got.out_amount_b, u(&out["outAmountB"]), "{case}");
            }
            k => panic!("unknown kind {k}"),
        }
    }
}

#[test]
fn deposit_quotes_equal_the_sdks() {
    let g = golden();
    for case in cases(&g, "deposits") {
        let pool = PoolLiquidity::of(&g.pools[case["pool"].as_str().unwrap()]).unwrap();
        let out = &case["out"];
        let got = deposit_quote(
            &pool,
            u(&case["amount"]),
            case["isTokenA"].as_bool().unwrap(),
            None,
            None,
        );
        // The SDK answers a deposit that would need more than u64::MAX of the
        // other token; no account can hold that, so the port refuses it.
        let beyond_u64 = out["outputAmount"]
            .as_str()
            .is_some_and(|s| s.parse::<u64>().is_err());
        if out.get("error").is_some() || beyond_u64 {
            assert!(got.is_err(), "{case}");
            continue;
        }
        let q = got.unwrap_or_else(|e| panic!("{case}: {e}"));
        assert_eq!(
            q.actual_input_amount,
            u(&out["actualInputAmount"]),
            "{case}"
        );
        assert_eq!(
            q.consumed_input_amount,
            u(&out["consumedInputAmount"]),
            "{case}"
        );
        assert_eq!(q.liquidity_delta, u128_of(&out["liquidityDelta"]), "{case}");
        assert_eq!(q.output_amount, u(&out["outputAmount"]), "{case}");
    }
}

#[test]
fn withdraw_quotes_equal_the_sdks() {
    let g = golden();
    for case in cases(&g, "withdraws") {
        let pool = PoolLiquidity::of(&g.pools[case["pool"].as_str().unwrap()]).unwrap();
        let out = &case["out"];
        let got = withdraw_quote(&pool, u128_of(&case["liquidityDelta"]), None, None);
        if out.get("error").is_some() {
            assert!(got.is_err(), "{case}");
            continue;
        }
        let q = got.unwrap_or_else(|e| panic!("{case}: {e}"));
        assert_eq!(q.out_amount_a, u(&out["outAmountA"]), "{case}");
        assert_eq!(q.out_amount_b, u(&out["outAmountB"]), "{case}");
    }
}

#[test]
fn liquidity_deltas_equal_the_sdks() {
    let g = golden();
    for case in cases(&g, "deltas") {
        let pool = PoolLiquidity::of(&g.pools[case["pool"].as_str().unwrap()]).unwrap();
        let got = liquidity_delta(
            &pool,
            u(&case["maxAmountTokenA"]),
            u(&case["maxAmountTokenB"]),
            None,
            None,
        );
        if case["out"].get("error").is_some() {
            assert!(got.is_err(), "{case}");
            continue;
        }
        assert_eq!(
            got.unwrap_or_else(|e| panic!("{case}: {e}")),
            u128_of(&case["out"]),
            "{case}"
        );
    }
}

#[test]
fn prices_equal_the_sdks() {
    let g = golden();
    for case in cases(&g, "prices") {
        let pool = &g.pools[case["pool"].as_str().unwrap()];
        let got = price_from_sqrt_price(
            pool.sqrt_price,
            case["tokenADecimal"].as_u64().unwrap() as u8,
            case["tokenBDecimal"].as_u64().unwrap() as u8,
        )
        .unwrap();
        assert_eq!(got, number(&case["out"]), "{case}");
    }
}

#[test]
fn unclaimed_position_fees_equal_the_sdks() {
    let g = golden();
    let mut nonzero = 0;
    for case in cases(&g, "fees") {
        let position = &g.positions[case["position"].as_str().unwrap()];
        let pool = &g.pools[case["pool"].as_str().unwrap()];
        let (a, b) = unclaimed_position_fee(pool, position).unwrap();
        assert_eq!(a, u(&case["out"]["feeTokenA"]), "{case}");
        assert_eq!(b, u(&case["out"]["feeTokenB"]), "{case}");
        if a > 0 || b > 0 {
            nonzero += 1;
        }
    }
    assert!(
        nonzero > 10,
        "only {nonzero} positions have fees to compare"
    );
}
