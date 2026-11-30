//! MetaDAO's launchpad v0.7 (`moontUzsdepotRGe5xsfip7vLPTJnVuafqdUWexVnPM`,
//! `launchpad_v7`): a raise is one `Launch` account, a backer's commitment one
//! `FundingRecord`. The instructions a backer signs — `fund` (commit USDC),
//! `claim` (the coin, once the raise is complete) and `refund` (the USDC not
//! taken) — the program's addresses, the two accounts and what a commitment
//! is owed.
//!
//! Encoded by hand from the program's public interface: its Anchor
//! discriminators (`sha256("global:<name>")[..8]`, `sha256("account:<Name>")[..8]`)
//! and its borsh account layouts, checked against mainnet on 2026-10-21
//! (`docs/reference/metadao-raises.md`). The program's source is under the
//! Business Source License, so nothing of it is copied here. A reader refuses
//! any other size or discriminator, so a program upgrade that changes a layout
//! is an error, never a misread.

use crate::{token, AccountMeta, Error, Instruction, Pubkey, Result};

/// The program's id.
pub const PROGRAM_ID: Pubkey =
    Pubkey::from_str_const("moontUzsdepotRGe5xsfip7vLPTJnVuafqdUWexVnPM");

pub const FUND: [u8; 8] = [218, 188, 111, 221, 152, 113, 174, 7];
pub const CLAIM: [u8; 8] = [62, 198, 214, 193, 213, 159, 108, 210];
pub const REFUND: [u8; 8] = [2, 96, 183, 251, 63, 208, 46, 46];

pub const LAUNCH_DISCRIMINATOR: [u8; 8] = [144, 51, 51, 163, 206, 85, 213, 38];
pub const FUNDING_RECORD_DISCRIMINATOR: [u8; 8] = [20, 34, 251, 238, 204, 117, 11, 67];

/// A `Launch` account's size, in bytes (its fields at their longest).
pub const LAUNCH_SIZE: usize = 785;
/// A `FundingRecord` account's size, in bytes.
pub const FUNDING_RECORD_SIZE: usize = 115;
/// The offsets a `getProgramAccounts` filter of the funding records uses.
pub const RECORD_FUNDER_OFFSET: usize = 9;
pub const RECORD_LAUNCH_OFFSET: usize = 41;

/// The coins a complete raise pays its backers, in raw units (10M with 6
/// decimals), shared by their approved amounts.
pub const TOKENS_TO_BACKERS: u64 = 10_000_000_000_000;

/// `[(discriminator, name)]` of every instruction a build may contain.
pub fn instructions() -> Vec<([u8; 8], &'static str)> {
    vec![(FUND, "fund"), (CLAIM, "claim"), (REFUND, "refund")]
}

fn pda(seeds: &[&[u8]]) -> Pubkey {
    Pubkey::find_program_address(seeds, &PROGRAM_ID).0
}

/// `funder`'s commitment in `launch`.
pub fn funding_record_address(launch: &Pubkey, funder: &Pubkey) -> Pubkey {
    pda(&[b"funding_record", launch.as_ref(), funder.as_ref()])
}

/// The authority of Anchor's `emit_cpi!` events.
pub fn event_authority() -> Pubkey {
    pda(&[b"__event_authority"])
}

/// A raise's state, as the program keeps it. The program changes it only
/// when an instruction is sent: a `Live` raise past its end is not closed
/// until someone sends `close_launch`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum State {
    Initialized,
    Live,
    Closed,
    Complete,
    Refunding,
}

impl State {
    pub fn name(self) -> &'static str {
        match self {
            State::Initialized => "Initialized",
            State::Live => "Live",
            State::Closed => "Closed",
            State::Complete => "Complete",
            State::Refunding => "Refunding",
        }
    }
}

/// A raise, as the program keeps it. Amounts are raw USDC units, times unix
/// seconds on the chain's clock.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Launch {
    pub minimum_raise_amount: u64,
    pub monthly_spending_limit_amount: u64,
    pub monthly_spending_limit_members: Vec<Pubkey>,
    pub launch_authority: Pubkey,
    pub launch_signer: Pubkey,
    pub launch_quote_vault: Pubkey,
    pub launch_base_vault: Pubkey,
    pub base_mint: Pubkey,
    pub quote_mint: Pubkey,
    pub unix_timestamp_started: Option<i64>,
    pub unix_timestamp_closed: Option<i64>,
    pub total_committed_amount: u64,
    pub state: State,
    pub seconds_for_launch: u32,
    pub dao: Option<Pubkey>,
    pub dao_vault: Option<Pubkey>,
    pub performance_package_grantee: Pubkey,
    pub performance_package_token_amount: u64,
    pub months_until_insiders_can_unlock: u8,
    pub team_address: Pubkey,
    pub total_approved_amount: u64,
    pub additional_tokens_amount: u64,
    pub additional_tokens_recipient: Option<Pubkey>,
    pub unix_timestamp_completed: Option<i64>,
    pub has_bid_wall: bool,
}

impl Launch {
    /// When commitments stop: `started + seconds_for_launch`; None before
    /// the raise starts.
    pub fn ends_at(&self) -> Option<i64> {
        self.unix_timestamp_started
            .map(|s| s.saturating_add(i64::from(self.seconds_for_launch)))
    }
}

/// One backer's commitment in one raise.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FundingRecord {
    pub funder: Pubkey,
    pub launch: Pubkey,
    pub committed_amount: u64,
    pub is_tokens_claimed: bool,
    pub is_usdc_refunded: bool,
    pub approved_amount: u64,
}

/// A little-endian borsh reader over account bytes that refuses to read past
/// them.
struct Reader<'a> {
    data: &'a [u8],
    at: usize,
    what: &'static str,
}

impl Reader<'_> {
    fn bytes<const N: usize>(&mut self) -> Result<[u8; N]> {
        let end = self.at + N;
        let slice = self
            .data
            .get(self.at..end)
            .ok_or_else(|| Error::new(format!("a {} ends before byte {end}", self.what)))?;
        self.at = end;
        let mut out = [0u8; N];
        out.copy_from_slice(slice);
        Ok(out)
    }

    fn u8(&mut self) -> Result<u8> {
        Ok(self.bytes::<1>()?[0])
    }

    fn bool(&mut self) -> Result<bool> {
        match self.u8()? {
            0 => Ok(false),
            1 => Ok(true),
            other => Err(Error::new(format!(
                "a {} has {other} where a bool is (byte {})",
                self.what,
                self.at - 1
            ))),
        }
    }

    fn u32(&mut self) -> Result<u32> {
        Ok(u32::from_le_bytes(self.bytes::<4>()?))
    }

    fn u64(&mut self) -> Result<u64> {
        Ok(u64::from_le_bytes(self.bytes::<8>()?))
    }

    fn i64(&mut self) -> Result<i64> {
        Ok(i64::from_le_bytes(self.bytes::<8>()?))
    }

    fn key(&mut self) -> Result<Pubkey> {
        Ok(Pubkey::new_from_array(self.bytes::<32>()?))
    }

    fn option<T>(&mut self, read: impl FnOnce(&mut Self) -> Result<T>) -> Result<Option<T>> {
        if self.bool()? {
            Ok(Some(read(self)?))
        } else {
            Ok(None)
        }
    }
}

fn reader<'a>(
    data: &'a [u8],
    what: &'static str,
    discriminator: [u8; 8],
    size: usize,
) -> Result<Reader<'a>> {
    if data.len() != size {
        return Err(Error::new(format!(
            "a MetaDAO launchpad v0.7 {what} is {size} bytes, not {}: the program's layout changed or this is another account",
            data.len()
        )));
    }
    let mut r = Reader { data, at: 0, what };
    if r.bytes::<8>()? != discriminator {
        return Err(Error::new(format!(
            "the account is not a MetaDAO launchpad {what}: its discriminator is not {discriminator:?}"
        )));
    }
    Ok(r)
}

/// The most wallets the program lets share the monthly spend.
const MAX_SPENDING_MEMBERS: u32 = 10;

/// A `Launch` account's fields; refused unless it is one, at its size.
pub fn read_launch(data: &[u8]) -> Result<Launch> {
    let mut r = reader(data, "raise", LAUNCH_DISCRIMINATOR, LAUNCH_SIZE)?;
    let _pda_bump = r.u8()?;
    let minimum_raise_amount = r.u64()?;
    let monthly_spending_limit_amount = r.u64()?;
    let members = r.u32()?;
    if members > MAX_SPENDING_MEMBERS {
        return Err(Error::new(format!(
            "a raise names {members} spending members, more than the program's {MAX_SPENDING_MEMBERS}: the layout changed"
        )));
    }
    let monthly_spending_limit_members =
        (0..members).map(|_| r.key()).collect::<Result<Vec<_>>>()?;
    let launch_authority = r.key()?;
    let launch_signer = r.key()?;
    let _launch_signer_pda_bump = r.u8()?;
    let launch_quote_vault = r.key()?;
    let launch_base_vault = r.key()?;
    let base_mint = r.key()?;
    let quote_mint = r.key()?;
    let unix_timestamp_started = r.option(Reader::i64)?;
    let unix_timestamp_closed = r.option(Reader::i64)?;
    let total_committed_amount = r.u64()?;
    let state = match r.u8()? {
        0 => State::Initialized,
        1 => State::Live,
        2 => State::Closed,
        3 => State::Complete,
        4 => State::Refunding,
        other => {
            return Err(Error::new(format!(
                "a raise's state is 0 to 4, not {other}: the layout changed"
            )))
        }
    };
    let _seq_num = r.u64()?;
    let seconds_for_launch = r.u32()?;
    let dao = r.option(Reader::key)?;
    let dao_vault = r.option(Reader::key)?;
    let performance_package_grantee = r.key()?;
    let performance_package_token_amount = r.u64()?;
    let months_until_insiders_can_unlock = r.u8()?;
    let team_address = r.key()?;
    let total_approved_amount = r.u64()?;
    let additional_tokens_amount = r.u64()?;
    let additional_tokens_recipient = r.option(Reader::key)?;
    let _additional_tokens_claimed = r.bool()?;
    let unix_timestamp_completed = r.option(Reader::i64)?;
    let _is_performance_package_initialized = r.bool()?;
    let _accumulator_activation_delay_seconds = r.u32()?;
    let has_bid_wall = r.bool()?;
    if data
        .get(r.at..)
        .is_some_and(|rest| rest.iter().any(|b| *b != 0))
    {
        return Err(Error::new(format!(
            "a raise's fields end at byte {} but bytes after it are set: the layout changed",
            r.at
        )));
    }
    Ok(Launch {
        minimum_raise_amount,
        monthly_spending_limit_amount,
        monthly_spending_limit_members,
        launch_authority,
        launch_signer,
        launch_quote_vault,
        launch_base_vault,
        base_mint,
        quote_mint,
        unix_timestamp_started,
        unix_timestamp_closed,
        total_committed_amount,
        state,
        seconds_for_launch,
        dao,
        dao_vault,
        performance_package_grantee,
        performance_package_token_amount,
        months_until_insiders_can_unlock,
        team_address,
        total_approved_amount,
        additional_tokens_amount,
        additional_tokens_recipient,
        unix_timestamp_completed,
        has_bid_wall,
    })
}

/// A `FundingRecord` account's fields; refused unless it is one, at its size.
pub fn read_funding_record(data: &[u8]) -> Result<FundingRecord> {
    let mut r = reader(
        data,
        "funding record",
        FUNDING_RECORD_DISCRIMINATOR,
        FUNDING_RECORD_SIZE,
    )?;
    let _pda_bump = r.u8()?;
    Ok(FundingRecord {
        funder: r.key()?,
        launch: r.key()?,
        committed_amount: r.u64()?,
        is_tokens_claimed: r.bool()?,
        is_usdc_refunded: r.bool()?,
        approved_amount: r.u64()?,
    })
}

/// What a commitment can claim now: `(coin raw units, USDC raw units)`. A
/// complete raise pays the coin for the approved amount (`approved × 10M ÷
/// total approved`) and gives back the rest (`committed − approved`); a raise
/// that missed its goal gives back all of it. A part already claimed is 0.
/// Any other state has nothing to claim yet.
pub fn owed(launch: &Launch, record: &FundingRecord) -> Result<(u64, u64)> {
    match launch.state {
        State::Complete => {
            let tokens = if record.is_tokens_claimed || record.approved_amount == 0 {
                0
            } else {
                if launch.total_approved_amount == 0 {
                    return Err(Error::new(
                        "a complete raise with a backer's approval has no total approved",
                    ));
                }
                let share = u128::from(record.approved_amount) * u128::from(TOKENS_TO_BACKERS)
                    / u128::from(launch.total_approved_amount);
                u64::try_from(share).map_err(|_| Error::new("a backer's coin share passes u64"))?
            };
            let usdc = if record.is_usdc_refunded {
                0
            } else {
                record
                    .committed_amount
                    .checked_sub(record.approved_amount)
                    .ok_or_else(|| Error::new("a backer's approval passes its commitment"))?
            };
            Ok((tokens, usdc))
        }
        State::Refunding => Ok((
            0,
            if record.is_usdc_refunded {
                0
            } else {
                record.committed_amount
            },
        )),
        other => Err(Error::new(format!(
            "a {} raise has nothing to claim: it settles when it is Complete or Refunding",
            other.name()
        ))),
    }
}

/// Commit `amount` raw USDC from `funder`'s associated USDC account into
/// the raise; `payer` pays the funding record's rent the first time (it is
/// never closed). The program adds to an existing commitment.
pub fn fund(
    launch_address: &Pubkey,
    launch: &Launch,
    funder: &Pubkey,
    payer: &Pubkey,
    amount: u64,
) -> Result<Instruction> {
    if amount == 0 {
        return Err(Error::new("a commitment moves a positive amount"));
    }
    let program = token::token_program();
    let mut data = FUND.to_vec();
    data.extend_from_slice(&amount.to_le_bytes());
    Ok(Instruction {
        program_id: PROGRAM_ID,
        accounts: vec![
            AccountMeta::new(*launch_address, false),
            AccountMeta::new(funding_record_address(launch_address, funder), false),
            AccountMeta::new(launch.launch_quote_vault, false),
            AccountMeta::new_readonly(*funder, true),
            AccountMeta::new(*payer, true),
            AccountMeta::new(token::ata(funder, &launch.quote_mint, &program)?, false),
            AccountMeta::new_readonly(program, false),
            AccountMeta::new_readonly(crate::system::program_id(), false),
            AccountMeta::new_readonly(event_authority(), false),
            AccountMeta::new_readonly(PROGRAM_ID, false),
        ],
        data,
    })
}

/// Claim `funder`'s coin from a complete raise into its associated account,
/// which is created first (idempotent, `payer` paying its rent).
pub fn claim(
    launch_address: &Pubkey,
    launch: &Launch,
    funder: &Pubkey,
    payer: &Pubkey,
) -> Result<Vec<Instruction>> {
    let program = token::token_program();
    let create = token::create_ata_idempotent(payer, funder, &launch.base_mint, &program)?;
    let ix = Instruction {
        program_id: PROGRAM_ID,
        accounts: vec![
            AccountMeta::new(*launch_address, false),
            AccountMeta::new(funding_record_address(launch_address, funder), false),
            AccountMeta::new_readonly(launch.launch_signer, false),
            AccountMeta::new_readonly(launch.base_mint, false),
            AccountMeta::new(launch.launch_base_vault, false),
            AccountMeta::new_readonly(*funder, false),
            AccountMeta::new(token::ata(funder, &launch.base_mint, &program)?, false),
            AccountMeta::new_readonly(program, false),
            AccountMeta::new_readonly(event_authority(), false),
            AccountMeta::new_readonly(PROGRAM_ID, false),
        ],
        data: CLAIM.to_vec(),
    };
    Ok(vec![create, ix])
}

/// Give `funder`'s USDC not taken back to its associated USDC account
/// (created first, idempotent, `payer` paying): all of it from a raise that
/// missed its goal, the part not approved from a complete one.
pub fn refund(
    launch_address: &Pubkey,
    launch: &Launch,
    funder: &Pubkey,
    payer: &Pubkey,
) -> Result<Vec<Instruction>> {
    let program = token::token_program();
    let create = token::create_ata_idempotent(payer, funder, &launch.quote_mint, &program)?;
    let ix = Instruction {
        program_id: PROGRAM_ID,
        accounts: vec![
            AccountMeta::new(*launch_address, false),
            AccountMeta::new(funding_record_address(launch_address, funder), false),
            AccountMeta::new(launch.launch_quote_vault, false),
            AccountMeta::new_readonly(launch.launch_signer, false),
            AccountMeta::new_readonly(*funder, false),
            AccountMeta::new(token::ata(funder, &launch.quote_mint, &program)?, false),
            AccountMeta::new_readonly(program, false),
            AccountMeta::new_readonly(event_authority(), false),
            AccountMeta::new_readonly(PROGRAM_ID, false),
        ],
        data: REFUND.to_vec(),
    };
    Ok(vec![create, ix])
}

#[cfg(test)]
mod tests {
    use super::*;
    use solana_program::hash::hash;

    fn anchor(prefix: &str, name: &str) -> [u8; 8] {
        let mut out = [0u8; 8];
        out.copy_from_slice(&hash(format!("{prefix}:{name}").as_bytes()).to_bytes()[..8]);
        out
    }

    #[test]
    fn the_discriminators_are_anchors() {
        assert_eq!(FUND, anchor("global", "fund"));
        assert_eq!(CLAIM, anchor("global", "claim"));
        assert_eq!(REFUND, anchor("global", "refund"));
        assert_eq!(LAUNCH_DISCRIMINATOR, anchor("account", "Launch"));
        assert_eq!(
            FUNDING_RECORD_DISCRIMINATOR,
            anchor("account", "FundingRecord")
        );
    }

    #[test]
    fn the_event_authority_is_the_one_on_chain() {
        assert_eq!(
            event_authority().to_string(),
            "Cv3ApcGZMYzAzKF3vuAbWzwbLvicw17ePYMvrSedGLE4"
        );
    }

    /// The Inner Table, `BGyEf4Ew3VYhrfJBh7aAfr1CR73YivmsGNnaNC3JibRz`, at
    /// slot 459,708,252 (2026-10-21).
    const INNER_TABLE: &str = include_str!("../tests/fixtures/launch_inner_table.hex");

    fn inner_table() -> Vec<u8> {
        let hex = INNER_TABLE.trim();
        (0..hex.len())
            .step_by(2)
            .map(|i| u8::from_str_radix(&hex[i..i + 2], 16).unwrap())
            .collect()
    }

    #[test]
    fn the_recorded_raise_reads_as_backable_shows_it() {
        let l = read_launch(&inner_table()).unwrap();
        assert_eq!(l.state, State::Live);
        assert_eq!(l.minimum_raise_amount, 150_000_000_000);
        assert_eq!(l.total_committed_amount, 117_741_800_000);
        assert_eq!(l.unix_timestamp_started, Some(1_792_517_408));
        assert_eq!(l.ends_at(), Some(1_792_863_008));
        assert_eq!(
            l.base_mint.to_string(),
            "GYYCX5q47qDU7ctwCjZv7KKgW2L3788f4vtdR3Kjmeta"
        );
        assert_eq!(
            l.quote_mint.to_string(),
            "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
        );
        assert_eq!(
            l.launch_quote_vault.to_string(),
            "Hxtr3WBHgE3EiiAYvwdyAY5yJntpZEAXjLULjBduPDea"
        );
        assert_eq!(l.monthly_spending_limit_amount, 25_000_000_000);
        assert_eq!(l.months_until_insiders_can_unlock, 24);
        assert_eq!(l.total_approved_amount, 0);
        assert_eq!(l.dao, None);
    }

    #[test]
    fn another_size_or_a_set_byte_past_the_fields_is_refused() {
        let mut data = inner_table();
        data.push(0);
        assert!(read_launch(&data).is_err());
        let mut data = inner_table();
        data[LAUNCH_SIZE - 1] = 1;
        assert!(read_launch(&data).is_err());
        let mut data = inner_table();
        data[0] ^= 1;
        assert!(read_launch(&data).is_err());
    }

    fn record(committed: u64, approved: u64, claimed: bool, refunded: bool) -> FundingRecord {
        FundingRecord {
            funder: Pubkey::new_unique(),
            launch: Pubkey::new_unique(),
            committed_amount: committed,
            is_tokens_claimed: claimed,
            is_usdc_refunded: refunded,
            approved_amount: approved,
        }
    }

    #[test]
    fn a_record_reads_at_its_offsets() {
        let r = record(5_000_000, 4_000_000, true, false);
        let mut d = FUNDING_RECORD_DISCRIMINATOR.to_vec();
        d.push(254);
        assert_eq!(d.len(), RECORD_FUNDER_OFFSET);
        d.extend_from_slice(r.funder.as_ref());
        assert_eq!(d.len(), RECORD_LAUNCH_OFFSET);
        d.extend_from_slice(r.launch.as_ref());
        d.extend_from_slice(&r.committed_amount.to_le_bytes());
        d.extend_from_slice(&[1, 0]);
        d.extend_from_slice(&r.approved_amount.to_le_bytes());
        d.resize(FUNDING_RECORD_SIZE, 0);
        assert_eq!(read_funding_record(&d).unwrap(), r);
    }

    #[test]
    fn a_complete_raise_owes_the_coin_and_the_rest_back() {
        let mut l = read_launch(&inner_table()).unwrap();
        l.state = State::Complete;
        l.total_approved_amount = 200_000_000_000;
        // 5 USDC committed, 4 approved: 4/200,000 of 10M coins, 1 USDC back.
        assert_eq!(
            owed(&l, &record(5_000_000, 4_000_000, false, false)).unwrap(),
            (200_000_000, 1_000_000)
        );
        assert_eq!(
            owed(&l, &record(5_000_000, 4_000_000, true, false)).unwrap(),
            (0, 1_000_000)
        );
        assert_eq!(
            owed(&l, &record(5_000_000, 5_000_000, false, false)).unwrap(),
            (250_000_000, 0)
        );
        assert!(owed(&l, &record(5_000_000, 6_000_000, false, false)).is_err());
    }

    #[test]
    fn a_missed_raise_owes_all_back_and_a_live_one_nothing() {
        let mut l = read_launch(&inner_table()).unwrap();
        assert!(owed(&l, &record(5_000_000, 0, false, false)).is_err());
        l.state = State::Refunding;
        assert_eq!(
            owed(&l, &record(5_000_000, 0, false, false)).unwrap(),
            (0, 5_000_000)
        );
        assert_eq!(
            owed(&l, &record(5_000_000, 0, false, true)).unwrap(),
            (0, 0)
        );
    }

    #[test]
    fn a_fund_names_the_accounts_in_the_programs_order() {
        let address: Pubkey = "BGyEf4Ew3VYhrfJBh7aAfr1CR73YivmsGNnaNC3JibRz"
            .parse()
            .unwrap();
        let l = read_launch(&inner_table()).unwrap();
        let funder = Pubkey::new_unique();
        let ix = fund(&address, &l, &funder, &funder, 5_000_000).unwrap();
        assert_eq!(ix.data[..8], FUND);
        assert_eq!(ix.data[8..], 5_000_000u64.to_le_bytes());
        let keys: Vec<_> = ix.accounts.iter().map(|a| a.pubkey).collect();
        assert_eq!(keys[0], address);
        assert_eq!(keys[1], funding_record_address(&address, &funder));
        assert_eq!(keys[2], l.launch_quote_vault);
        assert_eq!(keys[3], funder);
        assert_eq!(keys[4], funder);
        assert_eq!(
            keys[5],
            token::ata(&funder, &l.quote_mint, &token::token_program()).unwrap()
        );
        assert_eq!(keys[8], event_authority());
        assert_eq!(keys[9], PROGRAM_ID);
        assert!(ix.accounts[3].is_signer && ix.accounts[4].is_signer && ix.accounts[4].is_writable);
        assert!(fund(&address, &l, &funder, &funder, 0).is_err());
    }

    #[test]
    fn a_claim_and_a_refund_create_the_funders_account_first() {
        let address = Pubkey::new_unique();
        let l = read_launch(&inner_table()).unwrap();
        let funder = Pubkey::new_unique();
        let c = claim(&address, &l, &funder, &funder).unwrap();
        assert_eq!(c.len(), 2);
        assert_eq!(c[0].program_id, token::ata_program());
        assert_eq!(c[1].data, CLAIM);
        assert_eq!(c[1].accounts.len(), 10);
        assert!(c[1].accounts.iter().all(|a| !a.is_signer));
        let r = refund(&address, &l, &funder, &funder).unwrap();
        assert_eq!(r[1].data, REFUND);
        assert_eq!(r[1].accounts.len(), 9);
        assert_eq!(r[1].accounts[2].pubkey, l.launch_quote_vault);
    }
}
