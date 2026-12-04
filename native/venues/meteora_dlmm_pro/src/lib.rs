//! Meteora DLMM Pro (`dPro1D5wiqnGMH8vMDG23jh35btTHoWdyqXjqkqxe8n`, program
//! 0.1.0, beta): tick-based concentrated liquidity with in-pool limit orders.
//!
//! Account layouts, tick math and the swap quote come from Meteora's
//! `dlmm-pro-commons`; this crate reads the caller's accounts into them and
//! builds instructions. No I/O.

pub use dlmm_pro_commons as commons;
pub use dlmm_pro_commons::dlmm_pro;

use anchor_lang::prelude::Pubkey;

pub mod order;
pub mod position;
pub mod state;
pub mod swap;

pub const PROGRAM_ID: Pubkey = dlmm_pro::ID;

/// A commons (Anchor) error as this workspace's error.
pub(crate) fn anchor(
    what: &str,
) -> impl Fn(anchor_lang::error::Error) -> condor_tx_core::Error + '_ {
    move |e| condor_tx_core::Error::new(format!("{what}: {e}"))
}
