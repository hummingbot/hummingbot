//! Streamflow's stake pool program (`STAKEvGqQTtzJZH6BWDcbpzXXn2BBerPAgQ3EGLN2GH`):
//! the instructions Condor builds — `create_pool_v2`, `stake`,
//! `request_unstake`, `unstake` — the program's addresses, and the two
//! accounts it reads, `StakePool` and `StakeEntry`.
//!
//! Encoded by hand from the program's public interface: its Anchor
//! discriminators (`sha256("global:<name>")[..8]`, `sha256("account:<Name>")[..8]`)
//! and its account layouts, which the fork tests of INV-130 checked. The
//! accounts are larger than the fields the IDL names (a pool is 296 bytes,
//! an entry 224); a reader refuses any other size or discriminator, so a
//! program upgrade that changes a layout is an error, never a misread.

use crate::{token, AccountMeta, Error, Instruction, Pubkey, Result};

/// The program's id.
pub const PROGRAM_ID: Pubkey =
    Pubkey::from_str_const("STAKEvGqQTtzJZH6BWDcbpzXXn2BBerPAgQ3EGLN2GH");

pub const CREATE_POOL_V2: [u8; 8] = [133, 27, 21, 38, 67, 86, 91, 132];
pub const STAKE: [u8; 8] = [206, 176, 202, 18, 200, 209, 179, 108];
pub const REQUEST_UNSTAKE: [u8; 8] = [44, 154, 110, 253, 160, 202, 54, 34];
pub const UNSTAKE: [u8; 8] = [90, 95, 107, 42, 205, 124, 50, 225];

pub const POOL_DISCRIMINATOR: [u8; 8] = [121, 34, 206, 21, 79, 127, 255, 28];
pub const ENTRY_DISCRIMINATOR: [u8; 8] = [187, 127, 9, 35, 155, 68, 86, 40];

/// A `StakePool` account's size, in bytes.
pub const POOL_SIZE: usize = 296;
/// A `StakeEntry` account's size, in bytes.
pub const ENTRY_SIZE: usize = 224;

/// The offsets a `getProgramAccounts` filter of the entries uses.
pub const ENTRY_POOL_OFFSET: usize = 12;
pub const ENTRY_AUTHORITY_OFFSET: usize = 76;

/// `[(discriminator, name)]` of every instruction a build may contain.
pub fn instructions() -> Vec<([u8; 8], &'static str)> {
    vec![
        (CREATE_POOL_V2, "create_pool_v2"),
        (STAKE, "stake"),
        (REQUEST_UNSTAKE, "request_unstake"),
        (UNSTAKE, "unstake"),
    ]
}

fn pda(seeds: &[&[u8]]) -> Pubkey {
    Pubkey::find_program_address(seeds, &PROGRAM_ID).0
}

/// The pool `creator` makes for `mint` with `nonce`.
pub fn pool_address(mint: &Pubkey, creator: &Pubkey, nonce: u8) -> Pubkey {
    pda(&[b"stake-pool", mint.as_ref(), creator.as_ref(), &[nonce]])
}

/// The pool's vault: the token account that holds what is staked.
pub fn vault_address(pool: &Pubkey) -> Pubkey {
    pda(&[b"stake-vault", pool.as_ref()])
}

/// The pool's receipt mint.
pub fn stake_mint_address(pool: &Pubkey) -> Pubkey {
    pda(&[b"stake-mint", pool.as_ref()])
}

/// The entry `authority` holds in `pool` with `nonce`.
pub fn entry_address(pool: &Pubkey, authority: &Pubkey, nonce: u32) -> Pubkey {
    pda(&[
        b"stake-entry",
        pool.as_ref(),
        authority.as_ref(),
        &nonce.to_le_bytes(),
    ])
}

/// The program's rent sponsor.
pub fn rent_sponsor() -> Pubkey {
    pda(&[b"rent-sponsor"])
}

/// What a new pool is made with (`create_pool_v2`'s arguments).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PoolSettings {
    pub nonce: u8,
    pub max_weight: u64,
    pub min_duration: u64,
    pub max_duration: u64,
    pub permissionless: bool,
    pub freeze_stake_mint: bool,
    pub unstake_period: u64,
    pub max_total_stake_cumulative: u64,
    pub expiry_ts: u64,
    pub auto_unstake: bool,
}

/// A new pool for `mint`, made and paid for by `creator`: the instruction and
/// the pool's address.
pub fn create_pool_v2(
    mint: &Pubkey,
    creator: &Pubkey,
    token_program: &Pubkey,
    settings: &PoolSettings,
) -> Result<(Instruction, Pubkey)> {
    if *token_program != token::token_program() && *token_program != token::token_2022_program() {
        return Err(Error::new(format!(
            "{token_program} is not a token program"
        )));
    }
    if settings.min_duration == 0 || settings.min_duration >= settings.max_duration {
        return Err(Error::new(format!(
            "a pool's min_duration is at least 1 s and below its max_duration, not {} and {}",
            settings.min_duration, settings.max_duration
        )));
    }
    if settings.auto_unstake && settings.unstake_period > 0 {
        return Err(Error::new(
            "the program refuses auto_unstake together with an unstake period",
        ));
    }
    let pool = pool_address(mint, creator, settings.nonce);
    let mut data = CREATE_POOL_V2.to_vec();
    data.push(settings.nonce);
    data.extend_from_slice(&settings.max_weight.to_le_bytes());
    data.extend_from_slice(&settings.min_duration.to_le_bytes());
    data.extend_from_slice(&settings.max_duration.to_le_bytes());
    data.push(u8::from(settings.permissionless));
    data.push(u8::from(settings.freeze_stake_mint));
    data.extend_from_slice(&settings.unstake_period.to_le_bytes());
    data.extend_from_slice(&settings.max_total_stake_cumulative.to_le_bytes());
    data.extend_from_slice(&settings.expiry_ts.to_le_bytes());
    data.push(u8::from(settings.auto_unstake));
    let ix = Instruction {
        program_id: PROGRAM_ID,
        accounts: vec![
            AccountMeta::new(pool, false),
            AccountMeta::new_readonly(*mint, false),
            AccountMeta::new(vault_address(&pool), false),
            AccountMeta::new(stake_mint_address(&pool), false),
            AccountMeta::new(*creator, true),
            AccountMeta::new_readonly(*token_program, false),
            AccountMeta::new_readonly(crate::system::program_id(), false),
        ],
        data,
    };
    Ok((ix, pool))
}

/// A stake pool, as the program keeps it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Pool {
    pub bump: u8,
    pub nonce: u8,
    pub mint: Pubkey,
    pub creator: Pubkey,
    pub authority: Pubkey,
    pub min_weight: u64,
    pub max_weight: u64,
    pub min_duration: u64,
    pub max_duration: u64,
    pub permissionless: bool,
    pub vault: Pubkey,
    pub stake_mint: Pubkey,
    pub total_stake: u64,
    pub total_effective_stake: u128,
    pub freeze_stake_mint: bool,
    pub unstake_period: u64,
    pub is_total_stake_capped: bool,
    pub remaining_total_stake: u64,
    pub expiry_ts: u64,
    pub auto_unstake: bool,
}

/// One stake, as the program keeps it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Entry {
    pub nonce: u32,
    pub stake_pool: Pubkey,
    pub payer: Pubkey,
    pub authority: Pubkey,
    pub amount: u64,
    pub duration: u64,
    pub effective_amount: u128,
    pub created_ts: u64,
    pub closed_ts: u64,
    pub unstake_ts: u64,
    pub is_sponsored: bool,
    pub auto_unstake: bool,
}

/// A little-endian reader over account bytes that refuses to read past them.
struct Reader<'a> {
    data: &'a [u8],
    at: usize,
    what: &'static str,
}

impl<'a> Reader<'a> {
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
        Ok(u8::from_le_bytes(self.bytes::<1>()?))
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
    fn u128(&mut self) -> Result<u128> {
        Ok(u128::from_le_bytes(self.bytes::<16>()?))
    }
    fn key(&mut self) -> Result<Pubkey> {
        Ok(Pubkey::new_from_array(self.bytes::<32>()?))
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
            "a Streamflow {what} is {size} bytes, not {}: the program's layout changed or this is another account",
            data.len()
        )));
    }
    let mut r = Reader { data, at: 0, what };
    if r.bytes::<8>()? != discriminator {
        return Err(Error::new(format!(
            "the account is not a Streamflow {what}: its discriminator is not {discriminator:?}"
        )));
    }
    Ok(r)
}

/// A `StakePool` account's fields; refused unless it is one, at its size.
pub fn read_pool(data: &[u8]) -> Result<Pool> {
    let mut r = reader(data, "stake pool", POOL_DISCRIMINATOR, POOL_SIZE)?;
    Ok(Pool {
        bump: r.u8()?,
        nonce: r.u8()?,
        mint: r.key()?,
        creator: r.key()?,
        authority: r.key()?,
        min_weight: r.u64()?,
        max_weight: r.u64()?,
        min_duration: r.u64()?,
        max_duration: r.u64()?,
        permissionless: r.bool()?,
        vault: r.key()?,
        stake_mint: r.key()?,
        total_stake: r.u64()?,
        total_effective_stake: r.u128()?,
        freeze_stake_mint: r.bool()?,
        unstake_period: r.u64()?,
        is_total_stake_capped: r.bool()?,
        remaining_total_stake: r.u64()?,
        expiry_ts: r.u64()?,
        auto_unstake: r.bool()?,
    })
}

/// A `StakeEntry` account's fields; refused unless it is one, at its size.
pub fn read_entry(data: &[u8]) -> Result<Entry> {
    let mut r = reader(data, "stake entry", ENTRY_DISCRIMINATOR, ENTRY_SIZE)?;
    let nonce = r.u32()?;
    let stake_pool = r.key()?;
    let payer = r.key()?;
    let authority = r.key()?;
    let amount = r.u64()?;
    let duration = r.u64()?;
    let effective_amount = r.u128()?;
    let created_ts = r.u64()?;
    let closed_ts = r.u64()?;
    let _prior_total_effective_stake = r.u128()?;
    let unstake_ts = r.u64()?;
    Ok(Entry {
        nonce,
        stake_pool,
        payer,
        authority,
        amount,
        duration,
        effective_amount,
        created_ts,
        closed_ts,
        unstake_ts,
        is_sponsored: r.bool()?,
        auto_unstake: r.bool()?,
    })
}

/// Stake `amount` raw units of the pool's mint from `payer`'s associated
/// account into a new entry `nonce` of `authority`'s, locked `duration`
/// seconds; `payer` signs and pays. First creates `authority`'s receipt
/// account (idempotent, `payer` paying its rent). `payer` and `authority` are
/// one wallet for its own stake; the keeper stakes a creator wallet's earned
/// CNDR for it as `payer` (INV-217): the program takes a payer apart from the
/// entry's authority, and only the authority may ask to unstake or unstake.
#[allow(clippy::too_many_arguments)]
pub fn stake(
    pool_address: &Pubkey,
    pool: &Pool,
    payer: &Pubkey,
    authority: &Pubkey,
    nonce: u32,
    amount: u64,
    duration: u64,
    token_program: &Pubkey,
) -> Result<Vec<Instruction>> {
    if amount == 0 {
        return Err(Error::new("a stake moves a positive amount"));
    }
    if duration < pool.min_duration || duration > pool.max_duration {
        return Err(Error::new(format!(
            "the pool takes a duration from {} to {} s, not {duration}",
            pool.min_duration, pool.max_duration
        )));
    }
    let receipt = token::ata(authority, &pool.stake_mint, token_program)?;
    let create_receipt =
        token::create_ata_idempotent(payer, authority, &pool.stake_mint, token_program)?;
    let mut data = STAKE.to_vec();
    data.extend_from_slice(&nonce.to_le_bytes());
    data.extend_from_slice(&amount.to_le_bytes());
    data.extend_from_slice(&duration.to_le_bytes());
    let ix = Instruction {
        program_id: PROGRAM_ID,
        accounts: vec![
            AccountMeta::new(*pool_address, false),
            AccountMeta::new(entry_address(pool_address, authority, nonce), false),
            AccountMeta::new(token::ata(payer, &pool.mint, token_program)?, false),
            AccountMeta::new(pool.vault, false),
            AccountMeta::new(receipt, false),
            AccountMeta::new(*payer, true),
            AccountMeta::new_readonly(*authority, false),
            AccountMeta::new(pool.mint, false),
            AccountMeta::new(pool.stake_mint, false),
            AccountMeta::new(rent_sponsor(), false),
            AccountMeta::new_readonly(*token_program, false),
            AccountMeta::new_readonly(crate::system::program_id(), false),
        ],
        data,
    };
    Ok(vec![create_receipt, ix])
}

/// Ask to unstake `entry`: it stops counting now and may be unstaked after
/// the pool's unstake period. There is no cancel.
pub fn request_unstake(pool_address: &Pubkey, entry: &Pubkey, authority: &Pubkey) -> Instruction {
    Instruction {
        program_id: PROGRAM_ID,
        accounts: vec![
            AccountMeta::new(*pool_address, false),
            AccountMeta::new(*entry, false),
            AccountMeta::new(*authority, true),
        ],
        data: REQUEST_UNSTAKE.to_vec(),
    }
}

/// Unstake the whole of `entry` back to `authority`'s associated account,
/// burning its receipt; `should_close` closes the entry and returns its rent.
pub fn unstake(
    pool_address: &Pubkey,
    pool: &Pool,
    entry: &Pubkey,
    authority: &Pubkey,
    token_program: &Pubkey,
    should_close: bool,
) -> Result<Instruction> {
    let mut data = UNSTAKE.to_vec();
    data.extend_from_slice(&[1, u8::from(should_close)]);
    Ok(Instruction {
        program_id: PROGRAM_ID,
        accounts: vec![
            AccountMeta::new(*pool_address, false),
            AccountMeta::new(*entry, false),
            AccountMeta::new(
                token::ata(authority, &pool.stake_mint, token_program)?,
                false,
            ),
            AccountMeta::new(pool.vault, false),
            AccountMeta::new(token::ata(authority, &pool.mint, token_program)?, false),
            AccountMeta::new(*authority, true),
            AccountMeta::new(pool.mint, false),
            AccountMeta::new(pool.stake_mint, false),
            AccountMeta::new(rent_sponsor(), false),
            AccountMeta::new_readonly(*token_program, false),
        ],
        data,
    })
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
        assert_eq!(CREATE_POOL_V2, anchor("global", "create_pool_v2"));
        assert_eq!(STAKE, anchor("global", "stake"));
        assert_eq!(REQUEST_UNSTAKE, anchor("global", "request_unstake"));
        assert_eq!(UNSTAKE, anchor("global", "unstake"));
        assert_eq!(POOL_DISCRIMINATOR, anchor("account", "StakePool"));
        assert_eq!(ENTRY_DISCRIMINATOR, anchor("account", "StakeEntry"));
    }

    fn settings() -> PoolSettings {
        PoolSettings {
            nonce: 0,
            max_weight: 1_000_000_000,
            min_duration: 1,
            max_duration: 2,
            permissionless: false,
            freeze_stake_mint: true,
            unstake_period: 604_800,
            max_total_stake_cumulative: 0,
            expiry_ts: 0,
            auto_unstake: false,
        }
    }

    fn sample_pool(mint: Pubkey, creator: Pubkey) -> Vec<u8> {
        let pool = pool_address(&mint, &creator, 0);
        let mut d = POOL_DISCRIMINATOR.to_vec();
        d.extend_from_slice(&[255, 0]);
        d.extend_from_slice(mint.as_ref());
        d.extend_from_slice(creator.as_ref());
        d.extend_from_slice(creator.as_ref());
        for v in [1_000_000_000u64, 1_000_000_000, 1, 2] {
            d.extend_from_slice(&v.to_le_bytes());
        }
        d.push(0);
        d.extend_from_slice(vault_address(&pool).as_ref());
        d.extend_from_slice(stake_mint_address(&pool).as_ref());
        d.extend_from_slice(&5u64.to_le_bytes());
        d.extend_from_slice(&5u128.to_le_bytes());
        d.push(1);
        assert_eq!(d.len(), 228);
        d.extend_from_slice(&604_800u64.to_le_bytes());
        d.push(0);
        d.extend_from_slice(&0u64.to_le_bytes());
        d.extend_from_slice(&0u64.to_le_bytes());
        d.push(0);
        d.resize(POOL_SIZE, 0);
        d
    }

    #[test]
    fn a_pool_reads_at_the_offsets_the_fork_checked() {
        let (mint, creator) = (Pubkey::new_unique(), Pubkey::new_unique());
        let pool = read_pool(&sample_pool(mint, creator)).unwrap();
        assert_eq!(pool.mint, mint);
        assert_eq!(pool.creator, creator);
        assert_eq!(pool.unstake_period, 604_800);
        assert!(pool.freeze_stake_mint);
        assert!(!pool.auto_unstake);
        assert_eq!(pool.total_stake, 5);
    }

    #[test]
    fn a_reader_refuses_another_size_or_account() {
        let (mint, creator) = (Pubkey::new_unique(), Pubkey::new_unique());
        let data = sample_pool(mint, creator);
        let short = read_pool(data.get(..291).unwrap()).unwrap_err();
        assert!(short.0.contains("296 bytes, not 291"), "{short}");
        let mut other = data.clone();
        other[0] ^= 1;
        assert!(read_pool(&other).unwrap_err().0.contains("discriminator"));
        assert!(read_entry(&data).is_err());
    }

    #[test]
    fn an_entry_reads_at_its_offsets() {
        let mut d = ENTRY_DISCRIMINATOR.to_vec();
        d.extend_from_slice(&7u32.to_le_bytes());
        let (pool, payer, authority) = (
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
        );
        for k in [pool, payer, authority] {
            d.extend_from_slice(k.as_ref());
        }
        assert_eq!(d.len(), 108);
        d.extend_from_slice(&10u64.to_le_bytes());
        d.extend_from_slice(&1u64.to_le_bytes());
        d.extend_from_slice(&10u128.to_le_bytes());
        assert_eq!(d.len(), 140);
        d.extend_from_slice(&1_700_000_000u64.to_le_bytes());
        d.extend_from_slice(&0u64.to_le_bytes());
        d.extend_from_slice(&0u128.to_le_bytes());
        assert_eq!(d.len(), 172);
        d.extend_from_slice(&1_700_000_500u64.to_le_bytes());
        d.extend_from_slice(&[1, 0]);
        d.resize(ENTRY_SIZE, 0);
        let e = read_entry(&d).unwrap();
        assert_eq!((e.nonce, e.amount, e.duration), (7, 10, 1));
        assert_eq!(
            (e.stake_pool, e.payer, e.authority),
            (pool, payer, authority)
        );
        assert_eq!(
            (e.created_ts, e.closed_ts, e.unstake_ts),
            (1_700_000_000, 0, 1_700_000_500)
        );
        assert!(e.is_sponsored && !e.auto_unstake);
    }

    #[test]
    fn create_pool_encodes_its_arguments() {
        let (mint, creator) = (Pubkey::new_unique(), Pubkey::new_unique());
        let (ix, pool) =
            create_pool_v2(&mint, &creator, &token::token_program(), &settings()).unwrap();
        assert_eq!(pool, pool_address(&mint, &creator, 0));
        assert_eq!(ix.data.len(), 8 + 1 + 24 + 2 + 24 + 1);
        assert_eq!(ix.data.get(..8).unwrap(), CREATE_POOL_V2);
        assert_eq!(ix.data.get(35..43).unwrap(), 604_800u64.to_le_bytes());
        assert!(ix.accounts.get(4).unwrap().is_signer);
        let mut bad = settings();
        bad.auto_unstake = true;
        assert!(create_pool_v2(&mint, &creator, &token::token_program(), &bad).is_err());
    }

    #[test]
    fn stake_creates_the_receipt_account_then_stakes() {
        let (mint, creator, user) = (
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
        );
        let address = pool_address(&mint, &creator, 0);
        let pool = read_pool(&sample_pool(mint, creator)).unwrap();
        let program = token::token_program();
        let ixs = stake(&address, &pool, &user, &user, 3, 50, 1, &program).unwrap();
        assert_eq!(ixs.len(), 2);
        let ix = ixs.get(1).unwrap();
        assert_eq!(ix.data.get(8..12).unwrap(), 3u32.to_le_bytes());
        assert_eq!(
            ix.accounts.get(1).unwrap().pubkey,
            entry_address(&address, &user, 3)
        );
        assert!(stake(&address, &pool, &user, &user, 3, 50, 5, &program).is_err());
        assert!(stake(&address, &pool, &user, &user, 3, 0, 1, &program).is_err());
        let out = unstake(
            &address,
            &pool,
            &entry_address(&address, &user, 3),
            &user,
            &program,
            true,
        )
        .unwrap();
        assert_eq!(out.data.get(8..).unwrap(), [1, 1]);
    }

    #[test]
    fn a_payer_stakes_from_its_own_account_for_another_authority() {
        let (mint, creator, payer, authority) = (
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
        );
        let address = pool_address(&mint, &creator, 0);
        let pool = read_pool(&sample_pool(mint, creator)).unwrap();
        let program = token::token_program();
        let ixs = stake(&address, &pool, &payer, &authority, 7, 50, 1, &program).unwrap();
        let create = ixs.first().unwrap();
        assert_eq!(create.accounts.first().unwrap().pubkey, payer);
        assert_eq!(create.accounts.get(2).unwrap().pubkey, authority);
        let ix = ixs.get(1).unwrap();
        let at = |i: usize| ix.accounts.get(i).unwrap();
        assert_eq!(at(1).pubkey, entry_address(&address, &authority, 7));
        assert_eq!(at(2).pubkey, token::ata(&payer, &mint, &program).unwrap());
        assert_eq!(
            at(4).pubkey,
            token::ata(&authority, &pool.stake_mint, &program).unwrap()
        );
        assert!(at(5).pubkey == payer && at(5).is_signer);
        assert!(at(6).pubkey == authority && !at(6).is_signer);
    }
}
