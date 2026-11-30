//! Errors, and the guard that turns a panic into one.

use std::panic::{catch_unwind, AssertUnwindSafe};

/// Why a core function refused its input.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{0}")]
pub struct Error(pub String);

impl Error {
    pub fn new(message: impl Into<String>) -> Self {
        Self(message.into())
    }
}

pub type Result<T> = std::result::Result<T, Error>;

/// An error or panic from a core function, with the adapter and function that
/// raised it.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{adapter}.{function}: {message}")]
pub struct Failure {
    pub adapter: &'static str,
    pub function: &'static str,
    pub message: String,
}

/// Run `f`, naming `adapter` and `function` in any error it returns or panic it
/// raises.
pub fn guard<T>(
    adapter: &'static str,
    function: &'static str,
    f: impl FnOnce() -> Result<T>,
) -> std::result::Result<T, Failure> {
    let fail = |message: String| Failure {
        adapter,
        function,
        message,
    };
    match catch_unwind(AssertUnwindSafe(f)) {
        Ok(Ok(value)) => Ok(value),
        Ok(Err(error)) => Err(fail(error.0)),
        Err(payload) => {
            let what = payload
                .downcast_ref::<&str>()
                .map(|s| s.to_string())
                .or_else(|| payload.downcast_ref::<String>().cloned())
                .unwrap_or_else(|| "a panic with no message".to_string());
            Err(fail(format!("panicked: {what}")))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_error_names_the_adapter_and_function() {
        let failure = guard("memo", "instruction", || -> Result<()> {
            Err(Error::new("empty"))
        })
        .unwrap_err();
        assert_eq!(failure.to_string(), "memo.instruction: empty");
    }

    #[test]
    fn a_panic_becomes_a_failure() {
        let failure = guard("pump", "quote", || -> Result<u64> {
            let values: Vec<u64> = Vec::new();
            Ok(values[3])
        })
        .unwrap_err();
        assert_eq!(failure.adapter, "pump");
        assert_eq!(failure.function, "quote");
        assert!(failure.message.starts_with("panicked: index out of bounds"));
    }

    #[test]
    fn a_value_passes_through() {
        assert_eq!(guard("a", "b", || Ok(7)), Ok(7));
    }
}
