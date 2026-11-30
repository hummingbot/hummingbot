//! SPL Memo: the tag every platform build carries.

use crate::{Error, Instruction, Result};

/// The most bytes a memo may hold: metadata, not a message.
pub const MAX_BYTES: usize = 128;

/// The program every memo goes to (SPL Memo v3).
pub fn program_id() -> crate::Pubkey {
    spl_memo_interface::v3::id()
}

/// A signer-less memo of `text`, refused when empty or over [`MAX_BYTES`].
pub fn instruction(text: &str) -> Result<Instruction> {
    let bytes = text.as_bytes();
    if bytes.is_empty() {
        return Err(Error::new("the memo is empty"));
    }
    if bytes.len() > MAX_BYTES {
        return Err(Error::new(format!(
            "the memo is {} bytes; at most {MAX_BYTES}",
            bytes.len()
        )));
    }
    Ok(spl_memo_interface::instruction::build_memo(
        &program_id(),
        bytes,
        &[],
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_memo_has_no_accounts_and_its_text_as_data() {
        let ix = instruction("c1|a=token_launcher|k=swap").unwrap();
        assert_eq!(
            ix.program_id.to_string(),
            "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"
        );
        assert!(ix.accounts.is_empty());
        assert_eq!(ix.data, b"c1|a=token_launcher|k=swap");
    }

    #[test]
    fn an_empty_or_long_memo_is_refused() {
        assert!(instruction("").is_err());
        assert_eq!(
            instruction(&"x".repeat(129)).unwrap_err().0,
            "the memo is 129 bytes; at most 128"
        );
        assert!(instruction(&"x".repeat(128)).is_ok());
    }
}
