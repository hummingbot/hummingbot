// Vendored from pump-rust-client 0.2.0 (crates.io), src/errors.rs, MIT (see LICENSE-pump).
// Condor: `crate::` paths are `crate::client::`; the RPC error variant (the `client` feature) is left out.

//! Error type for the offline `PumpSdk` and the async `AsyncPumpClient`.

use anchor_lang::solana_program::pubkey::Pubkey;

#[derive(Debug)]
pub enum PumpClientError {
    /// `try_deserialize` rejected the buffer (wrong discriminator, truncated, etc).
    Decode(Box<anchor_lang::error::Error>),
    /// Required account did not exist on chain.
    AccountNotFound { name: &'static str, address: Pubkey },
    /// Quote math rejected the trade (route or reserve problem).
    Quote(crate::client::math::QuoteError),
}

impl std::fmt::Display for PumpClientError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Decode(e) => write!(f, "anchor decode error: {e}"),
            Self::AccountNotFound { name, address } => {
                write!(f, "account not found ({name}): {address}")
            }
            Self::Quote(e) => write!(f, "quote error: {e}"),
        }
    }
}

impl std::error::Error for PumpClientError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Decode(e) => Some(&**e),
            Self::AccountNotFound { .. } => None,
            Self::Quote(e) => Some(e),
        }
    }
}

impl From<crate::client::math::QuoteError> for PumpClientError {
    fn from(e: crate::client::math::QuoteError) -> Self {
        Self::Quote(e)
    }
}

impl From<anchor_lang::error::Error> for PumpClientError {
    fn from(e: anchor_lang::error::Error) -> Self {
        Self::Decode(Box::new(e))
    }
}

pub type Result<T> = std::result::Result<T, PumpClientError>;
