//! The 101-bin CARDS/SOL position of LP Expert chat `60008308140c` (INV-81):
//! bins 25..=125 over bin arrays 0 and 1, its accounts read from mainnet
//! (`fixtures/cards_sol_101_bins.json`). A claim puts one `ClaimFee2` per 70
//! bins in as few transactions as its limit allows; an add is cut at the bin
//! arrays, never 70 bins in.

#![allow(clippy::unwrap_used, clippy::indexing_slicing)]
use std::str::FromStr;

use anchor_lang::prelude::Pubkey;
use anchor_lang::Discriminator;
use meteora_dlmm::build::{self, Deposit, HookAccounts, Step, Withdrawal};
use meteora_dlmm::dlmm::client::args;
use meteora_dlmm::position::{self, Position};
use meteora_dlmm::state::{self, Account, Accounts, Pool};
use meteora_dlmm::strategy::Strategy;
use serde_json::Value;

const POSITION: &str = "7489B66HdPGr8GjWGtBMzs4rgqVi4uhHL6fGCtNayxbg";
const OWNER: &str = "DRpaJDurGtinzUPWSYnripFsJTBXm4HG7AC3LSgJNtNB";
const CLOCK: &str = "SysvarC1ock11111111111111111111111111111111";

fn key(text: &str) -> Pubkey {
    Pubkey::from_str(text).unwrap()
}

fn hex(text: &str) -> Vec<u8> {
    (0..text.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&text[i..i + 2], 16).unwrap())
        .collect()
}

fn read() -> Accounts {
    let fixture: Value =
        serde_json::from_str(include_str!("fixtures/cards_sol_101_bins.json")).unwrap();
    Accounts::new(
        fixture["accounts"]
            .as_object()
            .unwrap()
            .iter()
            .map(|(address, account)| {
                (
                    key(address),
                    Account {
                        owner: key(account["owner"].as_str().unwrap()),
                        data: hex(account["data"].as_str().unwrap()),
                    },
                )
            }),
    )
}

fn pool_and_position(read: &Accounts) -> (Pool, Position) {
    let position = Position::read(read, &key(POSITION)).unwrap();
    let pool = Pool::read(read, &position.inner.lb_pair).unwrap();
    (pool, position)
}

fn withdrawal(read: &Accounts) -> (Pool, Withdrawal) {
    let (pool, position) = pool_and_position(read);
    let clock = state::clock(&read.get(&key(CLOCK)).unwrap().data).unwrap();
    let arrays: Vec<_> = [0, 1]
        .into_iter()
        .map(|index| {
            let (_, array) = state::bin_array(read, &pool.key, index).unwrap().unwrap();
            (i32::try_from(index).unwrap(), array)
        })
        .collect();
    let value = position::value(&position, &pool.lb_pair, &arrays, &clock).unwrap();
    let w = Withdrawal {
        owner: key(OWNER),
        position: key(POSITION),
        value,
        has_bitmap_extension: false,
        hooks: HookAccounts::default(),
        rewards: vec![None, None],
    };
    (pool, w)
}

fn named<'a>(step: &'a Step, discriminator: &[u8]) -> Vec<&'a [u8]> {
    step.instructions
        .iter()
        .filter(|ix| {
            ix.program_id == meteora_dlmm::PROGRAM_ID && ix.data.starts_with(discriminator)
        })
        .map(|ix| ix.data.as_slice())
        .collect()
}

fn i32_at(data: &[u8], offset: usize) -> i32 {
    i32::from_le_bytes(data[offset..offset + 4].try_into().unwrap())
}

fn u64_at(data: &[u8], offset: usize) -> u64 {
    u64::from_le_bytes(data[offset..offset + 8].try_into().unwrap())
}

/// The bin range each `ClaimFee2` of `step` claims.
fn claims(step: &Step) -> Vec<(i32, i32)> {
    named(step, args::ClaimFee2::DISCRIMINATOR)
        .into_iter()
        .map(|data| (i32_at(data, 8), i32_at(data, 12)))
        .collect()
}

#[test]
fn the_claim_of_101_bins_is_one_transaction_with_a_claim_per_70_bins() {
    let read = read();
    let (pool, w) = withdrawal(&read);
    assert_eq!(w.value.bin_range_with_liquidity(), Some((25, 125)));
    let steps = build::collect(&pool, &w, 350).unwrap();
    let [step] = steps.as_slice() else {
        panic!("{} transactions, not one", steps.len());
    };
    assert_eq!(claims(step), vec![(25, 94), (95, 125)]);
    // The owner's two token accounts made once, wrapped SOL closed once.
    assert_eq!(step.instructions.len(), 5);
    assert_eq!(step.compute_units, None);

    // At the SDK's cut, as Condor claimed it on 2026-10-03: two transactions.
    let cut = build::collect(&pool, &w, 70).unwrap();
    assert_eq!(
        cut.iter().map(claims).collect::<Vec<_>>(),
        vec![vec![(25, 94)], vec![(95, 125)]]
    );
}

#[test]
fn the_claim_of_70_bins_is_one_transaction_with_one_claim() {
    let read = read();
    let (pool, mut w) = withdrawal(&read);
    w.value.bins.retain(|b| b.bin_id <= 94);
    assert_eq!(w.value.bin_range_with_liquidity(), Some((25, 94)));
    let steps = build::collect(&pool, &w, 350).unwrap();
    assert_eq!(
        steps.iter().map(claims).collect::<Vec<_>>(),
        vec![vec![(25, 94)]]
    );
}

/// How many `ClosePositionIfEmpty` each step calls.
fn closes(steps: &[Step]) -> Vec<usize> {
    steps
        .iter()
        .map(|s| named(s, args::ClosePositionIfEmpty::DISCRIMINATOR).len())
        .collect()
}

#[test]
fn the_close_of_101_bins_that_hold_only_fees_claims_per_70_bins_then_closes() {
    let read = read();
    let (pool, mut w) = withdrawal(&read);
    // Every share removed (a 100% remove landed); the fees are still owed.
    for bin in &mut w.value.bins {
        bin.position_liquidity = 0;
    }
    assert_eq!(w.value.bin_range_with_shares(), None);
    assert!(w.value.fee_x != 0 || w.value.fee_y != 0);
    let steps = build::close(&pool, &w, 140).unwrap();
    assert_eq!(
        steps.iter().map(claims).collect::<Vec<_>>(),
        vec![vec![(25, 94), (95, 125)]]
    );
    assert_eq!(closes(&steps), vec![1]);
    // The close after the claims; the wrapped SOL unwrapped last.
    let programs: Vec<_> = steps[0]
        .instructions
        .iter()
        .map(|ix| ix.program_id)
        .collect();
    let n = programs.len();
    assert_eq!(programs[n - 2], meteora_dlmm::PROGRAM_ID);
    assert_ne!(programs[n - 1], meteora_dlmm::PROGRAM_ID);

    // Cut at 70 bins: the two claims, then the close on its own, as it
    // closes only once both landed.
    let cut = build::close(&pool, &w, 70).unwrap();
    assert_eq!(
        cut.iter().map(claims).collect::<Vec<_>>(),
        vec![vec![(25, 94)], vec![(95, 125)], vec![]]
    );
    assert_eq!(closes(&cut), vec![0, 0, 1]);
    assert_eq!(cut[2].instructions.len(), 1);
}

#[test]
fn a_close_over_several_transactions_closes_in_one_of_its_own_after_them() {
    let read = read();
    let (pool, w) = withdrawal(&read);
    assert!(w.value.bin_range_with_shares().is_some());
    assert_eq!(closes(&build::close(&pool, &w, 140).unwrap()), vec![1]);
    let cut = build::close(&pool, &w, 70).unwrap();
    assert_eq!(closes(&cut), vec![0, 0, 1]);
    assert_eq!(cut[2].instructions.len(), 1);
}

#[test]
fn a_transaction_holds_at_least_one_cut_of_70_bins() {
    let read = read();
    let (pool, w) = withdrawal(&read);
    let refused = build::collect(&pool, &w, 69).unwrap_err();
    assert_eq!(
        refused.to_string(),
        "a transaction holds at least 70 bins, not 69"
    );
}

/// The deposit of chat `60008308140c`: 625.7 CARDS and 1.2 SOL, Spot, 1%.
fn deposit(read: &Accounts, position: &Position) -> Deposit {
    let clock = state::clock(&read.get(&key(CLOCK)).unwrap().data).unwrap();
    Deposit {
        owner: key(OWNER),
        position: key(POSITION),
        min_bin_id: position.lower_bin_id(),
        max_bin_id: position.upper_bin_id(),
        amount_x: 625_700_000,
        amount_y: 1_200_000_000,
        strategy: Strategy::Spot,
        slippage_bps: Some(100),
        hooks: HookAccounts::default(),
        has_bitmap_extension: false,
        existing_bin_arrays: vec![0, 1],
        user_token_x_exists: true,
        user_token_y_exists: true,
        epoch: clock.epoch,
    }
}

/// Each `RebalanceLiquidity` of `step`: its bin range and its most X and Y in.
fn deposits(step: &Step, active: i32) -> Vec<((i32, i32), u64, u64)> {
    named(step, args::RebalanceLiquidity::DISCRIMINATOR)
        .into_iter()
        .map(|data| {
            // active id, slippage, two flags, then min withdraw X, max
            // deposit X, min withdraw Y, max deposit Y; after the shrink mode,
            // padding and an empty removes, the one add's deltas.
            let range = (active + i32_at(data, 88), active + i32_at(data, 92));
            (range, u64_at(data, 24), u64_at(data, 40))
        })
        .collect()
}

#[test]
fn the_add_of_101_bins_is_cut_at_its_bin_arrays() {
    let read = read();
    let (pool, position) = pool_and_position(&read);
    let d = deposit(&read, &position);
    assert_eq!((d.min_bin_id, d.max_bin_id), (25, 125));
    let active = pool.lb_pair.active_id;

    // Both bin arrays fit one transaction under the add's limit (105 bins).
    let whole = build::add(&pool, &d, 105).unwrap();
    let [step] = whole.as_slice() else {
        panic!("{} transactions, not one", whole.len());
    };
    let [(range, x, y)] = deposits(step, active)[..] else {
        panic!("one deposit instruction");
    };
    assert_eq!(range, (25, 125));

    // Under 101 bins, the cut falls between bin array 0 (bins 25..=69) and
    // bin array 1 (70..=125), not 70 bins in (94/95) as the SDK cuts it.
    let cut = build::add(&pool, &d, 70).unwrap();
    let parts: Vec<_> = cut.iter().flat_map(|s| deposits(s, active)).collect();
    assert_eq!(
        parts.iter().map(|p| p.0).collect::<Vec<_>>(),
        vec![(25, 69), (70, 125)]
    );
    // The two together deposit what the one does, to rounding.
    let (sum_x, sum_y) = parts.iter().fold((0, 0), |(a, b), p| (a + p.1, b + p.2));
    assert!(
        sum_x.abs_diff(x) <= 2 && sum_y.abs_diff(y) <= 2,
        "{parts:?} against {x}, {y}"
    );
    // Each array's transaction initializes only its own array.
    for step in &cut {
        assert_eq!(
            named(step, args::InitializeBinArray::DISCRIMINATOR).len(),
            1
        );
    }
}
