//! DAMM v2 quote and liquidity math, ported from Meteora's damm-v2-sdk (MIT)
//! @ 45009e04539b48b0a8e05fede83d5b5f76c8d286; each file names what it ports.
//!
//! - [`swap::swap_quote`]: `getQuote2` (exact in, partial fill, exact out) with
//!   every base fee mode, the dynamic fee and the compounding price update;
//! - [`deposit`]: `getDepositQuote`, `getLiquidityDelta`, `getWithdrawQuote`;
//! - [`position::unclaimed_position_fee`]: `getUnClaimLpFee`'s fees;
//! - [`fees`]: the fee schedulers, rate limiter, dynamic fee and fee split.

pub mod deposit;
pub mod fees;
pub mod js_decimal;
pub mod liquidity;
pub mod position;
pub mod swap;
pub mod transfer_fee;
pub mod utils;

pub use deposit::{
    deposit_quote, liquidity_delta, withdraw_quote, DepositQuote, PoolLiquidity, WithdrawQuote,
};
pub use fees::{
    fee_rate, is_rate_limiter_applied, BaseFee, CollectFeeMode, FeeRate, TradeDirection,
};
pub use position::unclaimed_position_fee;
pub use swap::{
    amount_with_slippage, current_point, is_swap_enabled, price_from_sqrt_price, price_impact,
    swap_quote, QuoteTokens, SwapMode, SwapQuote, SwapResult,
};
pub use transfer_fee::{MintTransferFee, TransferFee};
