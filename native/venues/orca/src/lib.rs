//! Orca Whirlpools for Condor Agents: account bytes in, instructions and
//! quotes out, nothing read from the network.
//!
//! Orca's high-level Rust SDK (`orca_whirlpools`) fetches its own accounts
//! over RPC, so this crate builds on its two pure halves instead: the
//! instruction builders and account layouts of `orca_whirlpools_client` and
//! the math of `orca_whirlpools_core` (the code Orca's TypeScript SDK runs as
//! WASM). Each build follows the TypeScript SDK's flow as Gateway calls it,
//! so that for the same inputs it makes the same instructions.
//!
//! A build runs against a [`Snapshot`] of the accounts read so far and stops
//! with [`Stop::Needs`] until it holds every account it reads (see
//! [`accounts`]).

pub mod accounts;
pub mod build;
pub mod details;
pub mod fee;
pub mod harvest;
pub mod liquidity;
pub mod ranges;
pub mod state;
pub mod swap;
mod tokens;

pub use accounts::{Account, Snapshot, Step, Stop};
pub use build::{Build, Quote, Value};

/// The Whirlpool program's instructions a build may make, by discriminator.
pub fn instruction_names() -> Vec<(&'static str, [u8; 8])> {
    use orca_whirlpools_client as c;
    vec![
        ("swap_v2", c::SWAP_V2_DISCRIMINATOR),
        (
            "open_position_with_token_extensions",
            c::OPEN_POSITION_WITH_TOKEN_EXTENSIONS_DISCRIMINATOR,
        ),
        (
            "increase_liquidity_by_token_amounts_v2",
            c::INCREASE_LIQUIDITY_BY_TOKEN_AMOUNTS_V2_DISCRIMINATOR,
        ),
        (
            "decrease_liquidity_v2",
            c::DECREASE_LIQUIDITY_V2_DISCRIMINATOR,
        ),
        (
            "update_fees_and_rewards",
            c::UPDATE_FEES_AND_REWARDS_DISCRIMINATOR,
        ),
        ("collect_fees_v2", c::COLLECT_FEES_V2_DISCRIMINATOR),
        ("collect_reward_v2", c::COLLECT_REWARD_V2_DISCRIMINATOR),
        ("close_position", c::CLOSE_POSITION_DISCRIMINATOR),
        (
            "close_position_with_token_extensions",
            c::CLOSE_POSITION_WITH_TOKEN_EXTENSIONS_DISCRIMINATOR,
        ),
        (
            "initialize_dynamic_tick_array",
            c::INITIALIZE_DYNAMIC_TICK_ARRAY_DISCRIMINATOR,
        ),
    ]
}
