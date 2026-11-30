//! The CPMM quote against golden vectors recorded from the SDK the reference
//! Gateway quotes with (`scripts/golden_cpmm.mjs`), on recorded pools.
//! The vectors were recorded against the retired Gateway's SDK: history, kept as the reference.

#![allow(clippy::unwrap_used, clippy::indexing_slicing)]

mod common;

use common::{account, fixture, golden, key, num};
use condor_venue_raydium::cpmm::{self, curve::CurveCalculator, curve::TradeDirection};
use condor_venue_raydium::token;

fn pool(fixture_name: &str, address: &str) -> cpmm::Pool {
    let fx = fixture(fixture_name);
    let epoch = fx["epoch"].as_u64().unwrap();
    let state = cpmm::read_pool(&account(&fx, address).1).unwrap();
    let config = cpmm::read_config(&account(&fx, &state.amm_config.to_string()).1).unwrap();
    let amount = |k: condor_tx_core::Pubkey| {
        let (o, d) = account(&fx, &k.to_string());
        token::read_amount(&o, &d).unwrap()
    };
    let mint = |k: condor_tx_core::Pubkey| {
        let (o, d) = account(&fx, &k.to_string());
        token::read_mint(&o, &d, epoch).unwrap()
    };
    cpmm::Pool {
        address: key(address),
        vault_0_amount: amount(state.token_0_vault),
        vault_1_amount: amount(state.token_1_vault),
        mint_0: mint(state.token_0_mint),
        mint_1: mint(state.token_1_mint),
        config,
        state,
    }
}

#[test]
fn the_curve_matches_the_sdk_on_every_vector() {
    let g = golden("cpmm.json");
    let vectors = g["vectors"].as_array().unwrap();
    assert!(vectors.len() >= 20);
    for v in vectors {
        let p = pool(v["fixture"].as_str().unwrap(), v["pool"].as_str().unwrap());
        let base_in = v["base_in"].as_bool().unwrap();
        let direction = if base_in {
            TradeDirection::ZeroForOne
        } else {
            TradeDirection::OneForZero
        };
        let (r0, r1) = p.reserves().unwrap();
        let (rin, rout) = if base_in { (r0, r1) } else { (r1, r0) };
        let amount = num(&v["amount"]);
        let args = (
            p.config.trade_fee_rate,
            p.creator_fee_rate(),
            p.config.protocol_fee_rate,
            p.config.fund_fee_rate,
            p.creator_fee_on_input(direction).unwrap(),
        );
        let i = CurveCalculator::swap_base_input(
            amount,
            rin.into(),
            rout.into(),
            args.0,
            args.1,
            args.2,
            args.3,
            args.4,
        )
        .unwrap();
        let sdk_fee = num(&v["exact_in"]["trade_fee"]) + num(&v["exact_in"]["creator_fee"]);
        if args.4 && args.1 > 0 {
            // A creator fee on the input: the program rounds the trade and
            // creator fees up together and splits them; the SDK rounds each
            // up alone, so it can take one unit more and price a hair lower.
            // The adapter follows the program (simulations agree to the unit).
            let fee = i.trade_fee + i.creator_fee;
            assert!(sdk_fee == fee || sdk_fee == fee + 1, "{v}");
            if sdk_fee == fee {
                assert_eq!(i.output_amount, num(&v["exact_in"]["output"]), "{v}");
            } else {
                assert!(i.output_amount >= num(&v["exact_in"]["output"]), "{v}");
            }
        } else {
            assert_eq!(i.output_amount, num(&v["exact_in"]["output"]), "{v}");
            assert_eq!(i.trade_fee, num(&v["exact_in"]["trade_fee"]), "{v}");
            assert_eq!(i.creator_fee, num(&v["exact_in"]["creator_fee"]), "{v}");
        }
        if let Some(o) = v.get("exact_out") {
            let r = CurveCalculator::swap_base_output(
                amount,
                rin.into(),
                rout.into(),
                args.0,
                args.1,
                args.2,
                args.3,
                args.4,
            )
            .unwrap();
            assert_eq!(r.input_amount, num(&o["input"]), "{v}");
            assert_eq!(r.trade_fee, num(&o["trade_fee"]), "{v}");
            assert_eq!(r.creator_fee, num(&o["creator_fee"]), "{v}");
        }
    }
}

#[test]
fn a_pool_quote_without_transfer_fees_is_the_sdk_quote() {
    let g = golden("cpmm.json");
    let mut checked = 0;
    for v in g["vectors"].as_array().unwrap() {
        let p = pool(v["fixture"].as_str().unwrap(), v["pool"].as_str().unwrap());
        if p.mint_0.transfer_fee.is_some() || p.mint_1.transfer_fee.is_some() {
            continue;
        }
        let base_in = v["base_in"].as_bool().unwrap();
        let input = if base_in {
            p.state.token_0_mint
        } else {
            p.state.token_1_mint
        };
        let amount = u64::try_from(num(&v["amount"])).unwrap();
        let q = p.quote_base_input(&input, amount, 100, u64::MAX).unwrap();
        assert_eq!(
            u128::from(q.amount_out),
            num(&v["exact_in"]["output"]),
            "{v}"
        );
        assert_eq!(q.limit, q.amount_out * 9_900 / 10_000);
        if let Some(o) = v.get("exact_out") {
            let q = p.quote_base_output(&input, amount, 100, u64::MAX).unwrap();
            assert_eq!(u128::from(q.amount_in), num(&o["input"]), "{v}");
            assert_eq!(q.limit, q.amount_in * 10_100 / 10_000);
        }
        checked += 1;
    }
    assert!(checked >= 10);
}

#[test]
fn a_transfer_fee_comes_off_what_arrives() {
    // CURVE (Token-2022, 2% fee) bought with SOL: the curve's output less the
    // fee Token-2022 withholds on the way out.
    let fx = fixture("cpmm_swap_token2022_fee.json");
    let address = fx["quote"]["details"]["pool"].as_str().unwrap();
    let p = pool("cpmm_swap_token2022_fee.json", address);
    let sol = token::WSOL_MINT;
    let q = p.quote_base_input(&sol, 10_000_000, 100, u64::MAX).unwrap();
    assert!(q.output_transfer_fee > 0);
    let gross = q.amount_out + q.output_transfer_fee;
    assert_eq!(q.output_transfer_fee, gross.div_ceil(50));
    assert_eq!(fx["quote"]["out_amount"].as_u64().unwrap(), q.amount_out);
}
