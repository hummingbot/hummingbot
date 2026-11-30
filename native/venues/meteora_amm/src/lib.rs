#![allow(unexpected_cfgs)]
//! Meteora's DAMM v2 (`cp_amm`) and Dynamic Bonding Curve programs: their
//! accounts read from bytes, their quote and curve math, and their
//! instructions encoded. Pure functions; nothing here reads the network.
//!
//! The clients are generated with `declare_program!` from the programs' IDLs
//! (`idls/`, as Meteora's MIT-licensed TypeScript SDKs ship them). The math is
//! ported from those SDKs (see `NOTICE`); nothing is taken from the program
//! repositories, which are under Meteora's noncommercial licence.

use anchor_lang::prelude::*;

declare_program!(cp_amm);
declare_program!(dynamic_bonding_curve);

pub mod damm;
pub mod dbc;
pub mod spl;
