//! Recorded mainnet accounts (`tests/fixtures/raydium` at the repo root) and
//! golden vectors (`tests/golden`).
#![allow(dead_code, clippy::unwrap_used, clippy::indexing_slicing)]

use std::path::PathBuf;
use std::str::FromStr;

use base64::Engine;
use condor_tx_core::Pubkey;
use serde_json::Value;

pub fn repo() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../..")
}

pub fn fixture(name: &str) -> Value {
    let path = repo().join("tests/fixtures/raydium").join(name);
    serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap()
}

pub fn golden(name: &str) -> Value {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/golden")
        .join(name);
    serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap()
}

/// `(owner, data)` of a recorded account.
pub fn account(fx: &Value, key: &str) -> (Pubkey, Vec<u8>) {
    let acc = &fx["accounts"][key];
    let owner = Pubkey::from_str(acc["owner"].as_str().unwrap()).unwrap();
    let data = base64::engine::general_purpose::STANDARD
        .decode(acc["data"][0].as_str().unwrap())
        .unwrap();
    (owner, data)
}

pub fn key(s: &str) -> Pubkey {
    Pubkey::from_str(s).unwrap()
}

pub fn num(v: &Value) -> u128 {
    v.as_str().unwrap().parse().unwrap()
}
