// Vendored from pump-rust-client 0.2.0 (crates.io), src/state.rs, MIT (see LICENSE-pump).
// Condor: `crate::` paths are `crate::client::`; the pump_agent_payments accounts are left out.

use crate::client::account_wrapper::AccountWrapper;

// `SharingConfig` is re-exported unwrapped because the IDL-generated struct
// does not derive `Default`, so it cannot satisfy `AccountWrapper`'s
// `AccountDeserialize` bound. Same for `pump_amm::SharingConfig` below, and
// for `QuoteControl` (its `_reserved: [u8; 64]` has no `Default`).
pub(crate) use crate::client::pump::accounts::{
    BondingCurve as BondingCurveFromIdl, FeeConfig as FeeConfigFromIdl, Global as GlobalFromIdl,
    GlobalVolumeAccumulator as GlobalVolumeAccumulatorFromIdl,
    UserVolumeAccumulator as UserVolumeAccumulatorFromIdl,
};
pub use crate::client::pump::accounts::{QuoteControl, SharingConfig};
pub use crate::client::pump::types::QuoteControlMint;

pub type BondingCurve = AccountWrapper<BondingCurveFromIdl>;
pub type FeeConfig = AccountWrapper<FeeConfigFromIdl>;
pub type Global = AccountWrapper<GlobalFromIdl>;
pub type GlobalVolumeAccumulator = AccountWrapper<GlobalVolumeAccumulatorFromIdl>;
pub type UserVolumeAccumulator = AccountWrapper<UserVolumeAccumulatorFromIdl>;

pub mod pump_amm {
    use crate::client::account_wrapper::AccountWrapper;

    pub(crate) use crate::client::pump_amm::accounts::{
        GlobalConfig as GlobalConfigFromIdl,
        GlobalVolumeAccumulator as GlobalVolumeAccumulatorFromIdl, Pool as PoolFromIdl,
        UserVolumeAccumulator as UserVolumeAccumulatorFromIdl,
    };

    pub type GlobalConfig = AccountWrapper<GlobalConfigFromIdl>;
    pub type GlobalVolumeAccumulator = AccountWrapper<GlobalVolumeAccumulatorFromIdl>;
    pub type Pool = AccountWrapper<PoolFromIdl>;
    pub type UserVolumeAccumulator = AccountWrapper<UserVolumeAccumulatorFromIdl>;
}
