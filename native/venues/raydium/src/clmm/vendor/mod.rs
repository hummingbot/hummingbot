// Vendored from raydium-io/raydium-clmm at
// ed1eb41519d5355755f7df52b43fa9610938b60b (programs/amm/src).
// Copyright Raydium; licensed under the Apache License, Version 2.0
// (vendor/LICENSE-raydium-apache-2.0 at the crate root).
//
// - `big_num`, `fixed_point_64`, `full_math`, `liquidity_math`,
//   `sqrt_price_math`, `swap_math`, `tick_array_bit_map`, `tick_math`,
//   `unsafe_math`: `libraries/*.rs`, with their `#[cfg(test)]` modules dropped
//   and their `use` lines pointed here. The arithmetic is unchanged.
// - `states`: the parts of `states/{tick_array,tickarray_bitmap_extension,
//   pool,pool_fee}.rs` a swap reads, on plain structs instead of Anchor
//   account loaders; `swap`: `swap_internal` from `instructions/swap.rs`
//   without the writes to pool, observation and reward state that do not
//   change what a swap pays or receives.
//
// The program's `ErrorCode` and Anchor's `require!` family are replaced by
// the shim below. Upstream's panics (`unwrap`, indexing) are kept as they are
// so the code stays comparable line for line; every entry point into this
// module runs under `condor_tx_core::guard`, which turns a panic into an
// error naming the adapter and function.
#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::indexing_slicing,
    clippy::panic,
    clippy::all,
    dead_code,
    unused_imports
)]

/// The program's error codes this code raises.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ErrorCode {
    CalculateOverflow,
    InvalidTickArrayBoundary,
    InvalidTickIndex,
    LiquidityAddValueErr,
    LiquiditySubValueErr,
    MaxTokenOverflow,
    SqrtPriceX64,
    TickUpperOverflow,
    ZeroLiquidity,
    ZeroSqrtPrice,
    InvalidTickArray,
    ZeroAmountSpecified,
    NotApproved,
    SqrtPriceLimitOverflow,
    NotEnoughTickArrayAccount,
    InvalidFirstTickArrayAccount,
    LiquidityInsufficient,
    InsufficientLiquidityForDirection,
    MissingTickArrayBitmapExtensionAccount,
    InvalidLimitOrderAmount,
    /// A `require_*!` without a code of its own.
    RequireViolated,
}

impl std::fmt::Display for ErrorCode {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "Raydium CLMM {self:?}")
    }
}

pub type Result<T> = std::result::Result<T, ErrorCode>;

macro_rules! err {
    ($code:expr) => {
        Err($code)
    };
}

macro_rules! error {
    ($code:expr) => {
        $code
    };
}

macro_rules! require {
    ($cond:expr, $code:expr) => {
        if !($cond) {
            return Err($code);
        }
    };
}

macro_rules! require_gt {
    ($a:expr, $b:expr) => {
        if !($a > $b) {
            return Err($crate::clmm::vendor::ErrorCode::RequireViolated);
        }
    };
    ($a:expr, $b:expr, $code:expr) => {
        if !($a > $b) {
            return Err($code);
        }
    };
}

macro_rules! require_gte {
    ($a:expr, $b:expr) => {
        if !($a >= $b) {
            return Err($crate::clmm::vendor::ErrorCode::RequireViolated);
        }
    };
    ($a:expr, $b:expr, $code:expr) => {
        if !($a >= $b) {
            return Err($code);
        }
    };
}

macro_rules! require_eq {
    ($a:expr, $b:expr) => {
        if $a != $b {
            return Err($crate::clmm::vendor::ErrorCode::RequireViolated);
        }
    };
    ($a:expr, $b:expr, $code:expr) => {
        if $a != $b {
            return Err($code);
        }
    };
}

pub mod big_num;
pub mod fixed_point_64;
pub mod full_math;
pub mod liquidity_math;
pub mod sqrt_price_math;
pub mod states;
pub mod swap;
pub mod swap_math;
pub mod tick_array_bit_map;
pub mod tick_math;
pub mod unsafe_math;

pub use big_num::*;
pub use fixed_point_64::*;
pub use full_math::*;
pub use liquidity_math::*;
pub use sqrt_price_math::*;
pub use swap_math::*;
pub use tick_array_bit_map::*;
pub use tick_math::*;
pub use unsafe_math::*;

/// `libraries` as the vendored files name it.
pub mod libraries {
    pub use super::*;
}

/// What the vendored files take from `anchor_lang::prelude`.
pub mod prelude {
    pub use super::{ErrorCode, Result};
}
