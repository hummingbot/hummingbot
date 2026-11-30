//! Pump's official Rust client, vendored.
//!
//! Source: pump-rust-client 0.2.0 (crates.io, `src/`), MIT license, by
//! pump.fun; the license and notice are in `native/venues/pump/LICENSE-pump`.
//! Vendored rather than depended on because the crate pulls anchor-spl with its
//! `metadata` feature, and so mpl-token-metadata, whose license we cannot take.
//!
//! Condor's changes, each also named at the head of the file it touches:
//! - the programs' clients are generated here, by `declare_program!` on the
//!   crate's own IDLs (`idls/pump.json`, `idls/pump_amm.json`);
//! - anchor-spl is gone: the program ids and native mints are literals, and the
//!   ATA create, `sync_native` and `close_account` are written out (`token.rs`);
//! - the pump_agent_payments program and `agent_initialize` are left out;
//! - the async RPC client (`async_client.rs`) and the SDK's integration tests
//!   are left out; each math module keeps its own unit tests;
//! - a random fee-recipient pick is the first candidate instead (`sdk/mod.rs`);
//! - paths are `crate::client::` for `crate::`.

#![allow(clippy::all, unexpected_cfgs, deprecated)]

pub mod pump {
    use anchor_lang::{self, declare_program};
    declare_program!(pump);
    // We export accounts from state, which are wrapped for better deseralization
    pub(crate) use pump::accounts;
    pub use pump::{client, constants, cpi, events, program, types, ID, ID_CONST};
}
pub mod pump_amm {
    use anchor_lang::{self, declare_program};
    declare_program!(pump_amm);
    // We export accounts from state, which are wrapped for better deseralization
    pub(crate) use pump_amm::accounts;
    pub use pump_amm::{client, constants, cpi, events, program, types, ID, ID_CONST};
}

pub mod account_wrapper;
pub mod accounts;
pub mod constants;
pub mod errors;
pub mod math;
pub mod pda;
pub mod sdk;
pub mod state;
pub mod token;

pub use account_wrapper::AccountWrapper;
pub use accounts::decode;
pub use errors::{PumpClientError, Result};
pub use sdk::{
    AmmQuoteSource, CreateCoinParams, PumpPoolCtx, PumpPoolQuoteCtx, PumpSdk, Quote,
    TradeQuoteParams, TradeTxParams, TradeTxWithVenueParams, TradeVenue,
};
