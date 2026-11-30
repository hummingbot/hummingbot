//! The crate's quotes against Gateway's for the same chain state: each case in
//! `vectors/gateway_quotes.txt` was built by Gateway (its instruction's amount and
//! slippage bound) and recorded with the accounts it priced
//! (`tests/fixtures/pump/record.py`). Gateway is retired: the vectors are
//! history, kept as the reference.

#![allow(clippy::unwrap_used, clippy::indexing_slicing)] // test helpers

use condor_tx_core::Pubkey;
use condor_venue_pump::{curve, launch, state, Side};

const DATA: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/vectors");

fn bytes(case: &str, account: &str) -> Vec<u8> {
    std::fs::read(format!("{DATA}/{case}.{account}.bin")).unwrap()
}

struct Case {
    name: String,
    side: String,
    exact_out: bool,
    amount: u64,
    slippage: u16,
    supply: u64,
    reference_amount: u64,
    reference_bound: u64,
}

fn cases() -> Vec<Case> {
    std::fs::read_to_string(format!("{DATA}/gateway_quotes.txt"))
        .unwrap()
        .lines()
        .map(|line| {
            let f: Vec<&str> = line.split_whitespace().collect();
            Case {
                name: f[0].into(),
                side: f[1].into(),
                exact_out: f[2] == "true",
                amount: f[3].parse().unwrap(),
                slippage: f[4].parse().unwrap(),
                supply: f[5].parse().unwrap(),
                reference_amount: f[6].parse().unwrap(),
                reference_bound: f[7].parse().unwrap(),
            }
        })
        .collect()
}

#[test]
fn curve_trades_quote_what_the_reference_built() {
    let mut checked = 0;
    for c in cases().iter().filter(|c| c.side != "first_buy") {
        let q = curve::quote(
            &state::global(&bytes(&c.name, "global")).unwrap(),
            &state::fee_config(&bytes(&c.name, "fee_config")).unwrap(),
            &state::bonding_curve(&bytes(&c.name, "curve")).unwrap(),
            c.supply,
            Side::parse(&c.side).unwrap(),
            c.amount,
            c.exact_out,
            c.slippage,
        )
        .unwrap();
        match c.side.as_str() {
            // Exact tokens out, for at most Gateway's bound.
            "buy" => {
                assert_eq!(q.amount_out, c.reference_amount, "{}", c.name);
                assert_eq!(q.max_in, c.reference_bound, "{}", c.name);
            }
            // Exact tokens in, for at least Gateway's bound.
            _ => {
                assert_eq!(q.amount_in, c.reference_amount, "{}", c.name);
                assert_eq!(q.min_out, c.reference_bound, "{}", c.name);
            }
        }
        checked += 1;
    }
    assert_eq!(checked, 2);
}

#[test]
fn a_first_buy_quotes_what_the_reference_built() {
    let mut checked = 0;
    for c in cases().iter().filter(|c| c.side == "first_buy") {
        let global = state::global(&bytes(&c.name, "global")).unwrap();
        let fee_config = state::fee_config(&bytes(&c.name, "fee_config")).unwrap();
        let l = launch::Launch {
            mint: Pubkey::new_unique(),
            user: Pubkey::new_unique(),
            creator: Pubkey::new_unique(),
            name: "n".into(),
            symbol: "s".into(),
            uri: "u".into(),
            quote_mint: condor_venue_pump::client::constants::NATIVE_MINT,
            quote_program: condor_venue_pump::client::constants::SPL_TOKEN_PROGRAM_ID,
            dry_run: false,
        };
        let q = launch::first_buy_quote(&global, &fee_config, &l, c.amount).unwrap();
        // The same most it may cost: the budget and 1% over.
        assert_eq!(q.max_in, c.reference_bound, "{}", c.name);
        // Gateway's SDK rounds Pump's fees the older way: within a millionth.
        let diff = q.amount_out.abs_diff(c.reference_amount);
        assert!(
            diff <= c.reference_amount / 1_000_000,
            "{}: {} vs {}",
            c.name,
            q.amount_out,
            c.reference_amount
        );
        checked += 1;
    }
    assert_eq!(checked, 2);
}

#[test]
fn a_quote_is_the_clients_own() {
    // The adapter's curve quote is the vendored client's, unchanged.
    let case = "curve_buy";
    let global = state::global(&bytes(case, "global")).unwrap();
    let fee_config = state::fee_config(&bytes(case, "fee_config")).unwrap();
    let curve_state = state::bonding_curve(&bytes(case, "curve")).unwrap();
    let ours = curve::quote(
        &global,
        &fee_config,
        &curve_state,
        1_000_000_000_000_000,
        Side::Buy,
        50_000_000,
        false,
        250,
    )
    .unwrap();
    let theirs = condor_venue_pump::client::PumpSdk::new()
        .buy_quote_bonding_curve_sol_in(
            &global,
            &fee_config,
            &curve_state,
            1_000_000_000_000_000,
            50_000_000,
            250,
        )
        .unwrap();
    assert_eq!(
        (ours.amount_out, ours.min_out, ours.max_in),
        (theirs.amount, theirs.min_out, theirs.max_input)
    );
}

#[test]
fn a_fresh_sol_curve_opens_on_the_globals_reserves_and_graduates_on_its_product() {
    let global = state::global(&bytes("launch_first_buy", "global")).unwrap();
    let fee_config = state::fee_config(&bytes("launch_first_buy", "fee_config")).unwrap();
    let native_mint = Pubkey::from_str_const("So11111111111111111111111111111111111111112");
    let c = launch::fresh_curve(&global, &fee_config, &native_mint).unwrap();
    assert_eq!(c.virtual_base, global.initial_virtual_token_reserves);
    assert_eq!(c.sellable_base, global.initial_real_token_reserves);
    // Selling all it sells keeps the constant product, rounded up in the quote.
    let left = u128::from(c.virtual_base - c.sellable_base);
    let product = u128::from(c.virtual_base) * u128::from(c.virtual_quote);
    let after = u128::from(c.virtual_quote + c.graduation_quote);
    assert!(after * left >= product && (after - 1) * left < product);
    assert!(c.fee_bps > 0 && c.fee_bps < 10_000);
}

#[test]
fn a_pretend_coin_moves_by_the_trades_on_its_curve() {
    let global = state::global(&bytes("launch_first_buy", "global")).unwrap();
    let fee_config = state::fee_config(&bytes("launch_first_buy", "fee_config")).unwrap();
    let l = launch::Launch {
        mint: Pubkey::new_unique(),
        user: Pubkey::new_unique(),
        creator: Pubkey::new_unique(),
        name: "n".into(),
        symbol: "s".into(),
        uri: "u".into(),
        quote_mint: condor_venue_pump::client::constants::NATIVE_MINT,
        quote_program: condor_venue_pump::client::constants::SPL_TOKEN_PROGRAM_ID,
        dry_run: false,
    };
    let budget = 5_000_000; // 0.005 SOL
    let first = launch::first_buy_quote(&global, &fee_config, &l, budget).unwrap();
    let (bought, curve) = launch::pretend_curve(&global, &fee_config, &l, budget).unwrap();
    // The first buy's tokens are the launch quote's, and they left the curve.
    assert_eq!(bought, first.amount_out);
    assert_eq!(
        curve.virtual_token,
        global.initial_virtual_token_reserves - bought
    );
    let price = |c: &launch::Reserves| c.virtual_quote as f64 / c.virtual_token as f64;
    let trade =
        |c, side, amount| launch::pretend_trade(&global, &fee_config, &l, c, side, amount).unwrap();
    // Selling them all back returns the first buy less two rounds of fees.
    let (back, _) = trade(curve, Side::Sell, bought);
    assert!(back < budget && back > budget * 95 / 100, "{back}");
    // A buy is the live curve quote's, and it raises the price by the
    // constant product: 0.1 SOL on a fresh curve is about +0.7%.
    let live = live_curve(&global, l.creator, &curve);
    let quoted = curve::quote(
        &global,
        &fee_config,
        &live,
        global.token_total_supply,
        Side::Buy,
        100_000_000,
        false,
        0,
    )
    .unwrap()
    .amount_out;
    let (tokens, up) = trade(curve, Side::Buy, 100_000_000);
    assert_eq!(tokens, quoted);
    let rise = price(&up) / price(&curve) - 1.0;
    assert!((0.006..0.008).contains(&rise), "{rise}");
    // Selling what the buy got lowers the price again, to about where it was.
    let (_, down) = trade(up, Side::Sell, tokens);
    assert!(price(&down) < price(&up));
    assert!((price(&down) / price(&curve) - 1.0).abs() < 1e-6);
    // A sale of more than the curve ever sold is refused.
    assert!(
        launch::pretend_trade(&global, &fee_config, &l, curve, Side::Sell, bought + 1).is_err()
    );
}

fn live_curve(
    global: &state::Global,
    creator: Pubkey,
    r: &launch::Reserves,
) -> state::BondingCurve {
    let mut c = condor_venue_pump::client::PumpSdk::initial_bonding_curve(
        global,
        creator,
        condor_venue_pump::client::constants::NATIVE_MINT,
        r.virtual_quote,
        false,
        false,
        0,
    );
    c.virtual_token_reserves = r.virtual_token;
    c.virtual_quote_reserves = r.virtual_quote;
    c.real_token_reserves = r.real_token;
    c.real_quote_reserves = r.real_quote;
    c
}
