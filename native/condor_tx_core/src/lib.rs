//! Condor Agents' transaction core: pure functions that encode programs'
//! instructions and do their math. Account bytes and parameters in,
//! instructions and quotes out; nothing here reads the network or holds a key.
//!
//! Every public function returns [`Result`]; the Python binding runs each one
//! through [`guard`], so an error or a panic reaches Python as one exception
//! naming the adapter and function it came from.

pub mod compute_budget;
pub mod decode;
pub mod error;
pub mod fee;
pub mod launchpad;
pub mod lookup_table;
pub mod memo;
pub mod stake_pool;
pub mod system;
pub mod token;

pub use error::{guard, Error, Failure, Result};
pub use solana_program::instruction::{AccountMeta, Instruction};
pub use solana_program::pubkey::Pubkey;
