//! What an instruction of a program the core knows says, for the sign card
//! and for `prepare`'s checks: the program's name, the instruction's name and
//! its fields as text.

use crate::{compute_budget, lookup_table, memo, system, token, Instruction, Pubkey};
use borsh::BorshDeserialize;
use solana_address_lookup_table_interface::instruction::ProgramInstruction as LookupTableInstruction;
use solana_compute_budget_interface::ComputeBudgetInstruction;
use solana_system_interface::instruction::SystemInstruction;
use spl_token_2022_interface::instruction::TokenInstruction;

/// One decoded instruction.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Decoded {
    pub program: &'static str,
    pub name: String,
    pub fields: Vec<(&'static str, String)>,
}

fn decoded(program: &'static str, name: &str, fields: Vec<(&'static str, String)>) -> Decoded {
    Decoded {
        program,
        name: name.to_string(),
        fields,
    }
}

/// The address at account `index`, or `?` when the instruction is short of it.
fn account(ix: &Instruction, index: usize) -> String {
    ix.accounts
        .get(index)
        .map_or_else(|| "?".to_string(), |a| a.pubkey.to_string())
}

/// The variant's name from its `Debug` form (`TransferChecked { .. }` → `TransferChecked`).
fn variant_name(debug: &str) -> String {
    debug
        .split(|c: char| !c.is_alphanumeric())
        .next()
        .unwrap_or_default()
        .to_string()
}

/// `ix` decoded, or `None` for a program the core does not decode or data it
/// cannot read.
pub fn instruction(ix: &Instruction) -> Option<Decoded> {
    let program = ix.program_id;
    if program == memo::program_id() {
        let text = String::from_utf8_lossy(&ix.data).into_owned();
        return Some(decoded("Memo", "Memo", vec![("text", text)]));
    }
    if program == system::program_id() {
        return decode_system(ix);
    }
    if program == compute_budget::program_id() {
        return decode_compute_budget(ix);
    }
    if program == token::token_program() {
        return decode_token("SPL Token", ix);
    }
    if program == token::token_2022_program() {
        return decode_token("Token-2022", ix);
    }
    if program == token::ata_program() {
        return decode_ata(ix);
    }
    if program == lookup_table::program_id() {
        return decode_lookup_table(ix);
    }
    None
}

fn is_token_program(key: &Pubkey) -> bool {
    *key == token::token_program() || *key == token::token_2022_program()
}

fn decode_system(ix: &Instruction) -> Option<Decoded> {
    let parsed: SystemInstruction = bincode::deserialize(&ix.data).ok()?;
    let name = variant_name(&format!("{parsed:?}"));
    let fields = match parsed {
        SystemInstruction::Transfer { lamports } => vec![
            ("from", account(ix, 0)),
            ("to", account(ix, 1)),
            ("lamports", lamports.to_string()),
        ],
        SystemInstruction::CreateAccount {
            lamports,
            space,
            owner,
        } => vec![
            ("from", account(ix, 0)),
            ("account", account(ix, 1)),
            ("lamports", lamports.to_string()),
            ("space", space.to_string()),
            ("owner", owner.to_string()),
        ],
        _ => vec![],
    };
    Some(decoded("System", &name, fields))
}

fn decode_compute_budget(ix: &Instruction) -> Option<Decoded> {
    let parsed = ComputeBudgetInstruction::try_from_slice(&ix.data).ok()?;
    let name = variant_name(&format!("{parsed:?}"));
    let fields = match parsed {
        ComputeBudgetInstruction::SetComputeUnitLimit(units) => vec![("units", units.to_string())],
        ComputeBudgetInstruction::SetComputeUnitPrice(price) => {
            vec![("micro_lamports", price.to_string())]
        }
        ComputeBudgetInstruction::RequestHeapFrame(bytes)
        | ComputeBudgetInstruction::SetLoadedAccountsDataSizeLimit(bytes) => {
            vec![("bytes", bytes.to_string())]
        }
        ComputeBudgetInstruction::Unused => vec![],
    };
    Some(decoded("Compute Budget", &name, fields))
}

fn decode_token(program: &'static str, ix: &Instruction) -> Option<Decoded> {
    let parsed = TokenInstruction::unpack(&ix.data).ok()?;
    let name = variant_name(&format!("{parsed:?}"));
    #[allow(deprecated)]
    let fields = match parsed {
        TokenInstruction::TransferChecked { amount, decimals } => vec![
            ("source", account(ix, 0)),
            ("mint", account(ix, 1)),
            ("destination", account(ix, 2)),
            ("authority", account(ix, 3)),
            ("amount", amount.to_string()),
            ("decimals", decimals.to_string()),
        ],
        TokenInstruction::Transfer { amount } => vec![
            ("source", account(ix, 0)),
            ("destination", account(ix, 1)),
            ("authority", account(ix, 2)),
            ("amount", amount.to_string()),
        ],
        TokenInstruction::Burn { amount } => vec![
            ("account", account(ix, 0)),
            ("mint", account(ix, 1)),
            ("authority", account(ix, 2)),
            ("amount", amount.to_string()),
        ],
        TokenInstruction::BurnChecked { amount, decimals } => vec![
            ("account", account(ix, 0)),
            ("mint", account(ix, 1)),
            ("authority", account(ix, 2)),
            ("amount", amount.to_string()),
            ("decimals", decimals.to_string()),
        ],
        TokenInstruction::CloseAccount => vec![
            ("account", account(ix, 0)),
            ("destination", account(ix, 1)),
            ("authority", account(ix, 2)),
        ],
        TokenInstruction::SyncNative => vec![("account", account(ix, 0))],
        _ => vec![],
    };
    Some(decoded(program, &name, fields))
}

fn decode_ata(ix: &Instruction) -> Option<Decoded> {
    let name = match ix.data.as_slice() {
        [] | [0] => "Create",
        [1] => "CreateIdempotent",
        [2] => "RecoverNested",
        _ => return None,
    };
    if name == "RecoverNested" {
        return Some(decoded("Associated Token Account", name, vec![]));
    }
    if !ix
        .accounts
        .get(5)
        .is_some_and(|a| is_token_program(&a.pubkey))
    {
        return None;
    }
    let fields = vec![
        ("payer", account(ix, 0)),
        ("account", account(ix, 1)),
        ("owner", account(ix, 2)),
        ("mint", account(ix, 3)),
        ("token_program", account(ix, 5)),
    ];
    Some(decoded("Associated Token Account", name, fields))
}

fn decode_lookup_table(ix: &Instruction) -> Option<Decoded> {
    let parsed: LookupTableInstruction = bincode::deserialize(&ix.data).ok()?;
    let name = variant_name(&format!("{parsed:?}"));
    let fields = match parsed {
        LookupTableInstruction::CreateLookupTable { recent_slot, .. } => vec![
            ("table", account(ix, 0)),
            ("authority", account(ix, 1)),
            ("recent_slot", recent_slot.to_string()),
        ],
        LookupTableInstruction::ExtendLookupTable { new_addresses } => vec![
            ("table", account(ix, 0)),
            ("authority", account(ix, 1)),
            ("addresses", new_addresses.len().to_string()),
        ],
        _ => vec![("table", account(ix, 0)), ("authority", account(ix, 1))],
    };
    Some(decoded("Address Lookup Table", &name, fields))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fields(d: &Decoded) -> Vec<(&str, &str)> {
        d.fields.iter().map(|(k, v)| (*k, v.as_str())).collect()
    }

    #[test]
    fn a_memo_decodes_to_its_text() {
        let ix = memo::instruction("c1|a=s:x|k=swap").unwrap();
        let d = instruction(&ix).unwrap();
        assert_eq!((d.program, d.name.as_str()), ("Memo", "Memo"));
        assert_eq!(fields(&d), vec![("text", "c1|a=s:x|k=swap")]);
    }

    #[test]
    fn a_system_transfer_names_both_ends_and_its_lamports() {
        let (a, b) = (Pubkey::new_unique(), Pubkey::new_unique());
        let d = instruction(&system::transfer(&a, &b, 1_000)).unwrap();
        assert_eq!(d.name, "Transfer");
        let (a, b) = (a.to_string(), b.to_string());
        assert_eq!(
            fields(&d),
            vec![
                ("from", a.as_str()),
                ("to", b.as_str()),
                ("lamports", "1000")
            ]
        );
    }

    #[test]
    fn the_compute_budget() {
        let d = instruction(&compute_budget::limit(200_000)).unwrap();
        assert_eq!(d.name, "SetComputeUnitLimit");
        assert_eq!(fields(&d), vec![("units", "200000")]);
        let d = instruction(&compute_budget::price(5)).unwrap();
        assert_eq!(d.name, "SetComputeUnitPrice");
        assert_eq!(fields(&d), vec![("micro_lamports", "5")]);
    }

    #[test]
    fn a_token_transfer_and_an_ata_create() {
        let (owner, to, mint) = (
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
        );
        let program = token::token_program();
        let src = token::ata(&owner, &mint, &program).unwrap();
        let dst = token::ata(&to, &mint, &program).unwrap();
        let ix = token::transfer_checked(&program, &src, &mint, &dst, &owner, 7, 6).unwrap();
        let d = instruction(&ix).unwrap();
        assert_eq!(
            (d.program, d.name.as_str()),
            ("SPL Token", "TransferChecked")
        );
        assert_eq!(fields(&d)[4..], [("amount", "7"), ("decimals", "6")]);

        let create = token::create_ata_idempotent(&owner, &to, &mint, &program).unwrap();
        let d = instruction(&create).unwrap();
        assert_eq!(d.name, "CreateIdempotent");
        let dst = dst.to_string();
        assert_eq!(fields(&d)[1], ("account", dst.as_str()));
    }

    #[test]
    fn lookup_table_instructions() {
        let (authority, payer) = (Pubkey::new_unique(), Pubkey::new_unique());
        let (create, table) = lookup_table::create(&authority, &payer, 42);
        let d = instruction(&create).unwrap();
        assert_eq!(d.name, "CreateLookupTable");
        let table_text = table.to_string();
        assert_eq!(fields(&d)[0], ("table", table_text.as_str()));
        let extend = lookup_table::extend(&table, &authority, &payer, vec![payer]).unwrap();
        assert_eq!(instruction(&extend).unwrap().name, "ExtendLookupTable");
        let freeze = lookup_table::freeze(&table, &authority);
        assert_eq!(instruction(&freeze).unwrap().name, "FreezeLookupTable");
    }

    #[test]
    fn an_unknown_program_or_unreadable_data_is_none() {
        let ix = Instruction::new_with_bytes(Pubkey::new_unique(), &[1], vec![]);
        assert_eq!(instruction(&ix), None);
        let bad = Instruction::new_with_bytes(system::program_id(), &[99, 0, 0, 0], vec![]);
        assert_eq!(instruction(&bad), None);
    }
}
