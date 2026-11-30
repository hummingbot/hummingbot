//! The CLMM swap walk against golden vectors recorded from the SDK the
//! reference Gateway quotes with (`scripts/golden_clmm.mjs`), on recorded
//! pools: SOL-USDC (tick spacing 1, bitmap extension) and NFLX-SOL (dynamic
//! fee, fees taken in token 1 only).
//! The vectors were recorded against the retired Gateway's SDK: history, kept as the reference.
#![allow(clippy::unwrap_used, clippy::indexing_slicing)]

mod common;

use std::collections::BTreeMap;

use common::{account, fixture, golden, key, num};
use condor_venue_raydium::{clmm, token};

const CLMM: &str = "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK";

fn pool(fixture_name: &str, address: &str) -> clmm::Pool {
    let fx = fixture(fixture_name);
    let epoch = fx["epoch"].as_u64().unwrap();
    let address = key(address);
    let state = clmm::read_pool(&account(&fx, &address.to_string()).1).unwrap();
    let config = clmm::read_config(&account(&fx, &state.amm_config.to_string()).1).unwrap();
    let mint = |k: condor_tx_core::Pubkey| {
        let (o, d) = account(&fx, &k.to_string());
        token::read_mint(&o, &d, epoch).unwrap()
    };
    let ext_key = clmm::bitmap_extension_address(&address).to_string();
    let extension = fx["accounts"]
        .get(&ext_key)
        .filter(|v| !v.is_null())
        .map(|_| clmm::read_bitmap_extension(&address, &account(&fx, &ext_key).1).unwrap());
    let mut tick_arrays = BTreeMap::new();
    for (k, v) in fx["accounts"].as_object().unwrap() {
        if v.is_null() || v["owner"] != CLMM {
            continue;
        }
        let (_, data) = account(&fx, k);
        if data.len() == 10240 {
            let t = clmm::read_tick_array(&address, &data).unwrap();
            tick_arrays.insert(t.start_tick_index, t);
        }
    }
    clmm::Pool {
        address,
        mint_0: mint(state.token_mint_0),
        mint_1: mint(state.token_mint_1),
        config,
        extension,
        tick_arrays,
        state,
    }
}

#[test]
fn the_swap_walk_matches_the_sdk_on_every_vector() {
    let g = golden("clmm.json");
    let mut checked = 0;
    for v in g["vectors"].as_array().unwrap() {
        let Some(sdk) = v.get("exact_in") else {
            continue;
        };
        let expected = num(&sdk["output"]);
        if expected == 0 {
            continue; // the program refuses a swap that moves nothing
        }
        let p = pool(v["fixture"].as_str().unwrap(), v["pool"].as_str().unwrap());
        let base_in = v["base_in"].as_bool().unwrap();
        let input = if base_in {
            p.state.token_mint_0
        } else {
            p.state.token_mint_1
        };
        let amount = u64::try_from(num(&v["amount"])).unwrap();
        let now = v["time"].as_u64().unwrap();
        let q = p.quote_swap(&input, true, amount, 100, now).unwrap();
        assert_eq!(u128::from(q.amount_out), expected, "{v}");
        assert_eq!(u128::from(q.trade_fee), num(&sdk["fee"]), "{v}");
        checked += 1;
    }
    assert!(checked >= 20, "{checked}");
}

#[test]
fn an_exact_out_swap_inverts_an_exact_in_one() {
    // The SDK's exact-out walk fails in this version ("Non-base58
    // character", as Gateway's exact-out builds do): an exact-out quote for
    // what an exact-in one returns asks no more than that input.
    let p = pool(
        "clmm_swap_exact_in.json",
        "3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv",
    );
    let sol = token::WSOL_MINT;
    let now = 2_000_000_000;
    for amount in [30_000_u64, 3_000_000, 300_000_000, 3_000_000_000] {
        let fwd = p.quote_swap(&sol, true, amount, 100, now).unwrap();
        let back = p.quote_swap(&sol, false, fwd.amount_out, 100, now).unwrap();
        assert!(
            back.amount_in <= amount,
            "{amount}: {} > {amount}",
            back.amount_in
        );
        assert!(amount - back.amount_in <= amount / 100_000 + 2, "{amount}");
        assert_eq!(back.limit, back.amount_in * 10_100 / 10_000);
    }
}

#[test]
fn a_swap_lists_its_tick_arrays_with_slack_either_side() {
    let p = pool(
        "clmm_swap_exact_in.json",
        "3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv",
    );
    let q = p
        .quote_swap(&token::WSOL_MINT, true, 10_000_000, 100, 2_000_000_000)
        .unwrap();
    let start = clmm::tick_array_start(p.state.tick_current, p.state.tick_spacing).unwrap();
    // SOL in moves the price down: the walk starts in the current array,
    // with the next one down after it.
    assert!(q.tick_arrays.contains(&start));
    assert!(q
        .tick_arrays
        .windows(2)
        .any(|w| w[0] == start && w[1] == start - 60));
}

#[test]
fn a_price_maps_to_a_tick_away_from_zero() {
    let at = |t: i32| clmm::sqrt_price_at_tick(t).unwrap();
    assert_eq!(clmm::tick_for_sqrt_price(at(-21_305), 10).unwrap(), -21_310);
    assert_eq!(clmm::tick_for_sqrt_price(at(21_305), 10).unwrap(), 21_310);
    assert_eq!(clmm::tick_for_sqrt_price(at(21_300), 10).unwrap(), 21_300);
    assert_eq!(clmm::tick_for_sqrt_price(at(0), 60).unwrap(), 0);
}
