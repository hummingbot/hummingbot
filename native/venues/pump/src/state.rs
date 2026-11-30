//! Pump's accounts from their bytes, and the fee recipients a build names.

use crate::client::accounts as decode;
use crate::client::constants::NATIVE_MINT;
pub use crate::client::state::pump_amm::{GlobalConfig, Pool};
pub use crate::client::state::{BondingCurve, FeeConfig, Global, SharingConfig};
use condor_tx_core::{Error, Pubkey, Result};

fn named<T>(what: &str, decoded: crate::client::Result<T>) -> Result<T> {
    decoded.map_err(|e| Error::new(format!("{what} does not decode: {e}")))
}

/// Pump's `Global`.
pub fn global(data: &[u8]) -> Result<Global> {
    named("Pump's global account", decode::decode_global(data))
}

/// A Pump Fees `FeeConfig` (the curve's, or PumpSwap's).
pub fn fee_config(data: &[u8]) -> Result<FeeConfig> {
    named("the fee config", decode::decode_fee_config(data))
}

/// A coin's bonding curve. A curve older than the account's newer fields reads
/// them as zero, as the program does; its default quote mint reads as wSOL.
pub fn bonding_curve(data: &[u8]) -> Result<BondingCurve> {
    let mut curve = named("the bonding curve", decode::decode_bonding_curve(data))?;
    if curve.quote_mint == Pubkey::default() {
        curve.quote_mint = NATIVE_MINT;
    }
    Ok(curve)
}

/// A coin's fee-sharing config.
pub fn sharing_config(data: &[u8]) -> Result<SharingConfig> {
    named("the sharing config", decode::decode_sharing_config(data))
}

/// PumpSwap's `GlobalConfig`.
pub fn amm_global_config(data: &[u8]) -> Result<GlobalConfig> {
    named(
        "PumpSwap's global config",
        decode::pump_amm::decode_global_config(data),
    )
}

/// A PumpSwap pool.
pub fn pool(data: &[u8]) -> Result<Pool> {
    named("the PumpSwap pool", decode::pump_amm::decode_pool(data))
}

/// `(fee recipient, buyback fee recipient)` every curve build names: Pump's
/// primary fee recipient (its reserved one on a Mayhem coin) and its first
/// buyback recipient.
pub fn fee_recipients(global: &Global, mayhem: bool) -> Result<(Pubkey, Pubkey)> {
    let primary = if mayhem {
        global.reserved_fee_recipient
    } else {
        global.fee_recipient
    };
    if primary == Pubkey::default() {
        return Err(Error::new("Pump's global names no fee recipient"));
    }
    let buyback = first_set(&global.buyback_fee_recipients)
        .ok_or_else(|| Error::new("Pump's global names no buyback fee recipient"))?;
    Ok((primary, buyback))
}

/// `global` with its fee recipient lists cut to [`fee_recipients`], so the
/// client's random pick has one choice.
pub fn pinned_global(global: &Global) -> Result<Global> {
    let (_, buyback) = fee_recipients(global, false)?;
    let mut pinned = global.clone();
    pinned.fee_recipients = [Pubkey::default(); 7];
    pinned.reserved_fee_recipients = [Pubkey::default(); 7];
    pinned.buyback_fee_recipients = with_first([Pubkey::default(); 8], buyback);
    Ok(pinned)
}

/// `(protocol fee recipient, buyback fee recipient)` a PumpSwap trade names:
/// the first of each list.
pub fn amm_fee_recipients(config: &GlobalConfig) -> Result<(Pubkey, Pubkey)> {
    let protocol = first_set(&config.protocol_fee_recipients)
        .ok_or_else(|| Error::new("PumpSwap's global config names no protocol fee recipient"))?;
    let buyback = first_set(&config.buyback_fee_recipients)
        .ok_or_else(|| Error::new("PumpSwap's global config names no buyback fee recipient"))?;
    Ok((protocol, buyback))
}

/// `config` with its fee recipient lists cut to [`amm_fee_recipients`].
pub fn pinned_amm_global(config: &GlobalConfig) -> Result<GlobalConfig> {
    let (protocol, buyback) = amm_fee_recipients(config)?;
    let mut pinned = config.clone();
    pinned.protocol_fee_recipients = with_first([Pubkey::default(); 8], protocol);
    pinned.buyback_fee_recipients = with_first([Pubkey::default(); 8], buyback);
    pinned.reserved_fee_recipients = [Pubkey::default(); 7];
    Ok(pinned)
}

fn first_set(keys: &[Pubkey]) -> Option<Pubkey> {
    keys.iter().copied().find(|k| *k != Pubkey::default())
}

fn with_first<const N: usize>(mut keys: [Pubkey; N], first: Pubkey) -> [Pubkey; N] {
    if let Some(slot) = keys.first_mut() {
        *slot = first;
    }
    keys
}

/// The PumpSwap pool a graduated coin trades in: the canonical pool Pump
/// migrates it to.
pub fn canonical_pool(mint: &Pubkey, quote_mint: &Pubkey) -> Pubkey {
    crate::client::pda::pump_amm::canonical_pool(mint, quote_mint).0
}

/// A coin's bonding curve address.
pub fn bonding_curve_address(mint: &Pubkey) -> Pubkey {
    crate::client::pda::pump::bonding_curve(mint).0
}

/// A coin's fee-sharing config address.
pub fn sharing_config_address(mint: &Pubkey) -> Pubkey {
    crate::client::pda::pump::sharing_config(mint).0
}

/// A creator's vault on the curve (it holds SOL creator fees as lamports).
pub fn creator_vault(creator: &Pubkey) -> Pubkey {
    crate::client::pda::pump::creator_vault(creator).0
}

/// A coin creator's PumpSwap fee vault: its token account for `quote_mint`.
pub fn amm_creator_vault(creator: &Pubkey, quote_mint: &Pubkey, quote_program: &Pubkey) -> Pubkey {
    let authority = crate::client::pda::pump_amm::coin_creator_vault_authority(creator).0;
    crate::client::pda::associated_token(&authority, quote_program, quote_mint).0
}

/// Pump's global, fee config and PumpSwap's global config and fee config: the
/// fixed accounts every read starts from.
pub fn fixed_accounts() -> [(&'static str, Pubkey); 4] {
    use crate::client::pda;
    [
        ("global", pda::pump::global().0),
        ("fee_config", pda::pump::fee_config().0),
        ("amm_global_config", pda::pump_amm::global_config().0),
        ("amm_fee_config", pda::pump_amm::fee_config().0),
    ]
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_short_legacy_curve_reads_its_quote_as_wsol() {
        use anchor_lang::AccountSerialize;
        let curve = BondingCurve::default();
        let mut bytes = Vec::new();
        curve.try_serialize(&mut bytes).unwrap();
        // A curve from before the creator field: discriminator + 5 u64 + bool.
        bytes.truncate(8 + 5 * 8 + 1);
        let read = bonding_curve(&bytes).unwrap();
        assert_eq!(read.quote_mint, NATIVE_MINT);
        assert_eq!(read.creator, Pubkey::default());
    }

    #[test]
    fn garbage_is_named() {
        let err = global(&[1, 2, 3]).unwrap_err();
        assert!(
            err.0.starts_with("Pump's global account does not decode"),
            "{err}"
        );
    }
}
