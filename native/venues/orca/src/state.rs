//! Whirlpool program accounts read from bytes, each checked for its owner and
//! discriminator, and the addresses derived from them.

use condor_tx_core::{Error, Pubkey};
use orca_whirlpools_client::{
    get_oracle_address, get_position_address, get_tick_array_address, Oracle, Position, TickArray,
    Whirlpool, WhirlpoolDeployment, ORACLE_DISCRIMINATOR, POSITION_DISCRIMINATOR,
    WHIRLPOOL_DISCRIMINATOR,
};
use orca_whirlpools_core::{
    get_initializable_tick_index, get_tick_array_start_tick_index, get_tick_index_in_array,
    sqrt_price_to_tick_index, tick_index_to_sqrt_price, TickArrayFacade, TickFacade,
    TICK_ARRAY_SIZE,
};

use crate::accounts::{exists, fail, Account, Step};

/// The deployment every build targets: the mainnet Whirlpool program and its config.
pub fn deployment() -> WhirlpoolDeployment {
    WhirlpoolDeployment::mainnet()
}

pub fn program_id() -> Pubkey {
    deployment().id()
}

/// Tick spacing of a splash pool, which only takes full-range positions.
pub const SPLASH_POOL_TICK_SPACING: u16 = 32896;

fn owned(account: &Account, key: &Pubkey, what: &str) -> Step<()> {
    if account.owner != program_id() {
        return fail(format!(
            "{key} is owned by {}, not the Whirlpool program: not a {what}",
            account.owner
        ));
    }
    Ok(())
}

fn discriminated(data: &[u8], discriminator: &[u8; 8], key: &Pubkey, what: &str) -> Step<()> {
    if data.get(..8) != Some(discriminator.as_slice()) {
        return fail(format!("{key} is not a {what}"));
    }
    Ok(())
}

pub fn whirlpool(key: &Pubkey, account: Option<&Account>) -> Step<Whirlpool> {
    let account = exists(account, key, "whirlpool")?;
    owned(account, key, "whirlpool")?;
    discriminated(&account.data, &WHIRLPOOL_DISCRIMINATOR, key, "whirlpool")?;
    Ok(Whirlpool::from_bytes(&account.data)
        .map_err(|e| Error::new(format!("whirlpool {key} does not read: {e}")))?)
}

pub fn position(key: &Pubkey, account: Option<&Account>) -> Step<Position> {
    let account = exists(account, key, "position")?;
    owned(account, key, "position")?;
    discriminated(&account.data, &POSITION_DISCRIMINATOR, key, "position")?;
    Ok(Position::from_bytes(&account.data)
        .map_err(|e| Error::new(format!("position {key} does not read: {e}")))?)
}

/// The NFT mint of the position account `data` (any key: only its bytes).
pub fn position_mint_of(data: &[u8]) -> Result<Pubkey, Error> {
    if data.get(..8) != Some(POSITION_DISCRIMINATOR.as_slice()) {
        return Err(Error::new("not an Orca position account"));
    }
    Position::from_bytes(data)
        .map(|p| p.position_mint)
        .map_err(|e| Error::new(format!("the position does not read: {e}")))
}

pub fn oracle(key: &Pubkey, account: Option<&Account>) -> Step<Oracle> {
    let account = exists(account, key, "oracle")?;
    owned(account, key, "oracle")?;
    discriminated(&account.data, &ORACLE_DISCRIMINATOR, key, "oracle")?;
    Ok(Oracle::from_bytes(&account.data)
        .map_err(|e| Error::new(format!("oracle {key} does not read: {e}")))?)
}

/// A fixed or dynamic tick array at `key`, as the core's math reads it.
pub fn tick_array(key: &Pubkey, account: &Account) -> Step<TickArrayFacade> {
    owned(account, key, "tick array")?;
    let array = TickArray::from_bytes(&account.data)
        .map_err(|e| Error::new(format!("tick array {key} does not read: {e}")))?;
    Ok(array.into())
}

/// A tick array that does not exist yet: every tick uninitialized.
pub fn empty_tick_array(start_tick_index: i32) -> TickArrayFacade {
    TickArrayFacade {
        start_tick_index,
        ticks: [TickFacade::default(); TICK_ARRAY_SIZE],
    }
}

/// The tick at `tick_index` of the tick array `key` that holds it.
pub fn tick(
    key: &Pubkey,
    account: Option<&Account>,
    tick_index: i32,
    tick_spacing: u16,
) -> Step<TickFacade> {
    let account = exists(account, key, "tick array")?;
    let array = tick_array(key, account)?;
    let offset = get_tick_index_in_array(tick_index, array.start_tick_index, tick_spacing)
        .map_err(|e| Error::new(format!("tick {tick_index} in {key}: {e}")))?;
    match array.ticks.get(offset as usize) {
        Some(tick) => Ok(*tick),
        None => fail(format!("tick {tick_index} is not in tick array {key}")),
    }
}

fn pda(result: Result<(Pubkey, u8), impl std::fmt::Display>, what: &str) -> Step<Pubkey> {
    result
        .map(|(key, _)| key)
        .map_err(|e| Error::new(format!("no {what} address: {e}")).into())
}

pub fn position_address(position_mint: &Pubkey) -> Step<Pubkey> {
    pda(
        get_position_address(position_mint, Some(program_id())),
        "position",
    )
}

pub fn oracle_address(whirlpool: &Pubkey) -> Step<Pubkey> {
    pda(get_oracle_address(whirlpool, Some(program_id())), "oracle")
}

pub fn tick_array_address(whirlpool: &Pubkey, start_tick_index: i32) -> Step<Pubkey> {
    pda(
        get_tick_array_address(whirlpool, start_tick_index, Some(program_id())),
        "tick array",
    )
}

/// The tick array holding `tick_index`: its start index and address.
pub fn tick_array_for(
    whirlpool: &Pubkey,
    tick_index: i32,
    tick_spacing: u16,
) -> Step<(i32, Pubkey)> {
    let start = get_tick_array_start_tick_index(tick_index, tick_spacing);
    Ok((start, tick_array_address(whirlpool, start)?))
}

/// The tick at `sqrt_price` (Q64.64) on `tick_spacing`: rounded up to the
/// next initializable tick with `round_up`, else down.
pub fn tick_for_sqrt_price(sqrt_price: u128, tick_spacing: u16, round_up: bool) -> i32 {
    get_initializable_tick_index(
        sqrt_price_to_tick_index(sqrt_price),
        tick_spacing,
        Some(round_up),
    )
}

/// The sqrt price (Q64.64) at `tick`.
pub fn sqrt_price_at_tick(tick: i32) -> u128 {
    tick_index_to_sqrt_price(tick)
}

/// The first tick of the tick array holding `tick`.
pub fn tick_array_start(tick: i32, tick_spacing: u16) -> i32 {
    get_tick_array_start_tick_index(tick, tick_spacing)
}

/// Whether the pool charges an adaptive fee, and so reads its oracle.
pub fn has_adaptive_fee(pool: &Whirlpool) -> bool {
    u16::from_le_bytes(pool.fee_tier_index_seed) != pool.tick_spacing
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_tick_array_address_matches_orcas() {
        // Orca's own test vector for the mainnet program.
        let pool = Pubkey::from_str_const("2kJmUjxWBwL2NGPBV2PiA5hWtmLCqcKY6reQgkrPtaeS");
        assert_eq!(
            tick_array_address(&pool, 0).unwrap(),
            Pubkey::from_str_const("8PhPzk7n4wU98Z6XCbVtPai2LtXSxYnfjkmgWuoAU8Zy")
        );
    }

    #[test]
    fn an_account_of_another_program_is_not_a_whirlpool() {
        let key = Pubkey::new_unique();
        let account = Account {
            owner: Pubkey::new_unique(),
            data: WHIRLPOOL_DISCRIMINATOR.to_vec(),
        };
        let Err(crate::accounts::Stop::Fail(e)) = whirlpool(&key, Some(&account)) else {
            panic!("read");
        };
        assert!(e.0.contains("not the Whirlpool program"));
    }

    #[test]
    fn a_position_is_not_a_whirlpool() {
        let key = Pubkey::new_unique();
        let account = Account {
            owner: program_id(),
            data: [POSITION_DISCRIMINATOR.as_slice(), &[0u8; 700]].concat(),
        };
        assert!(whirlpool(&key, Some(&account)).is_err());
    }
}
