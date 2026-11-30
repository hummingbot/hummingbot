//! What a build hands back: its instructions and the quote they carry out.

use condor_tx_core::{Instruction, Pubkey};

/// One quoted value.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Value {
    Int(i128),
    Float(f64),
    Big(u128),
    Bool(bool),
    Key(Pubkey),
}

impl From<u64> for Value {
    fn from(v: u64) -> Self {
        Value::Int(v.into())
    }
}
impl From<i32> for Value {
    fn from(v: i32) -> Self {
        Value::Int(v.into())
    }
}
impl From<u16> for Value {
    fn from(v: u16) -> Self {
        Value::Int(v.into())
    }
}
impl From<u8> for Value {
    fn from(v: u8) -> Self {
        Value::Int(v.into())
    }
}
impl From<u128> for Value {
    fn from(v: u128) -> Self {
        Value::Big(v)
    }
}
impl From<f64> for Value {
    fn from(v: f64) -> Self {
        Value::Float(v)
    }
}
impl From<bool> for Value {
    fn from(v: bool) -> Self {
        Value::Bool(v)
    }
}
impl From<Pubkey> for Value {
    fn from(v: Pubkey) -> Self {
        Value::Key(v)
    }
}

pub type Quote = Vec<(&'static str, Value)>;

#[derive(Debug, Clone)]
pub struct Build {
    pub instructions: Vec<Instruction>,
    pub quote: Quote,
}

impl Build {
    pub fn value(&self, name: &str) -> Option<Value> {
        self.quote.iter().find(|(k, _)| *k == name).map(|(_, v)| *v)
    }
}
