//! Raydium LaunchLab (`raydium_launchpad`): pool, global and platform reads,
//! its curves and trade fees (`curve`, written independently: there is no
//! public program source), and the buy, sell, launch and creator-fee claim
//! instructions.
//!
//! A launch on Raydium's platform is a six-decimal SPL Token with Metaplex
//! metadata on a constant-product curve (every global config on mainnet is
//! one) that graduates to a Raydium CPMM pool. Every trade pays the global's
//! protocol fee, the platform's fee and the creator's fee, all in the quote;
//! the creator's accrues in a vault per creator and quote mint, across its
//! launches, which `claim_creator_fee` empties.

pub mod curve;

use anchor_lang::{AccountDeserialize, InstructionData, ToAccountMetas};
use condor_tx_core::{AccountMeta, Error, Instruction, Pubkey, Result};

use crate::bps_down;
use crate::clmm::{metadata_address, METADATA_PROGRAM};
use crate::find_pda;
use crate::idl::raydium_launchpad::{self as program, accounts, client, types};
use crate::token::{self, TOKEN_PROGRAM, WSOL_MINT};
use curve::{Curve, CurveKind, FeeRates, Trade};

pub use accounts::{GlobalConfig, PlatformConfig, PoolState};

pub const PROGRAM_ID: Pubkey = program::ID;
pub const PROGRAM_NAME: &str = "Raydium LaunchLab";
/// Raydium's own LaunchLab platform, which Condor launches on.
pub const RAYDIUM_PLATFORM: Pubkey =
    Pubkey::from_str_const("4Bu96XjU84XjPDSpveTVf6LYGCkfW5FK7SNkREWcEfV4");
/// Every token LaunchLab mints has six decimals.
pub const DECIMALS: u8 = 6;
/// `migrate_type`: graduate to a Raydium CPMM pool.
pub const MIGRATE_TO_CPMM: u8 = 1;
/// A pool's `status`: 0 trading on its curve, 1 waiting to migrate, 2 migrated.
pub const STATUS_TRADING: u8 = 0;
pub const STATUS_MIGRATED: u8 = 2;

/// The instructions this module builds, by name and discriminator.
pub fn discriminators() -> Vec<(&'static str, &'static [u8])> {
    use anchor_lang::Discriminator;
    use client::args as a;
    vec![
        ("buy_exact_in", a::BuyExactIn::DISCRIMINATOR),
        ("sell_exact_in", a::SellExactIn::DISCRIMINATOR),
        ("initialize_v2", a::InitializeV2::DISCRIMINATOR),
        ("claim_creator_fee", a::ClaimCreatorFee::DISCRIMINATOR),
    ]
}

// ── addresses ────────────────────────────────────────────────────────────

pub fn authority() -> Pubkey {
    find_pda(&[b"vault_auth_seed"], &PROGRAM_ID)
}

pub fn event_authority() -> Pubkey {
    find_pda(&[b"__event_authority"], &PROGRAM_ID)
}

pub fn creator_fee_vault_authority() -> Pubkey {
    find_pda(&[b"creator_fee_vault_auth_seed"], &PROGRAM_ID)
}

/// The global config for a quote mint and curve (`index` 0 on mainnet).
pub fn global_config_address(quote_mint: &Pubkey, curve_type: u8, index: u16) -> Pubkey {
    find_pda(
        &[
            b"global_config",
            quote_mint.as_ref(),
            &[curve_type],
            &index.to_be_bytes(),
        ],
        &PROGRAM_ID,
    )
}

pub fn pool_address(base_mint: &Pubkey, quote_mint: &Pubkey) -> Pubkey {
    find_pda(
        &[b"pool", base_mint.as_ref(), quote_mint.as_ref()],
        &PROGRAM_ID,
    )
}

pub fn vault_address(pool: &Pubkey, mint: &Pubkey) -> Pubkey {
    find_pda(&[b"pool_vault", pool.as_ref(), mint.as_ref()], &PROGRAM_ID)
}

/// Where a platform's fee in a quote mint accrues.
pub fn platform_fee_vault(platform: &Pubkey, quote_mint: &Pubkey) -> Pubkey {
    find_pda(&[platform.as_ref(), quote_mint.as_ref()], &PROGRAM_ID)
}

/// Where a creator's fee in a quote mint accrues, across all its launches.
pub fn creator_fee_vault(creator: &Pubkey, quote_mint: &Pubkey) -> Pubkey {
    find_pda(&[creator.as_ref(), quote_mint.as_ref()], &PROGRAM_ID)
}

// ── reads ────────────────────────────────────────────────────────────────

fn read<T: AccountDeserialize>(data: &[u8], what: &str) -> Result<T> {
    T::try_deserialize(&mut &data[..])
        .map_err(|e| Error::new(format!("not a LaunchLab {what} account: {e}")))
}

pub fn read_pool(data: &[u8]) -> Result<PoolState> {
    read(data, "pool")
}

pub fn read_global(data: &[u8]) -> Result<GlobalConfig> {
    read(data, "global config")
}

pub fn read_platform(data: &[u8]) -> Result<PlatformConfig> {
    read(data, "platform config")
}

/// The token programs of a pool's base and quote, from `token_program_flag`
/// (bit 0: the base is Token-2022; bit 1: the quote is).
pub fn programs(state: &PoolState) -> (Pubkey, Pubkey) {
    let pick = |bit: u8| {
        if state.token_program_flag & bit != 0 {
            token::TOKEN_2022_PROGRAM
        } else {
            TOKEN_PROGRAM
        }
    };
    (pick(1), pick(2))
}

/// A pool on its curve, with the fee rates its trades pay.
pub struct Pool {
    pub address: Pubkey,
    pub state: PoolState,
    pub curve: Curve,
    pub rates: FeeRates,
}

impl Pool {
    pub fn new(
        address: Pubkey,
        state: PoolState,
        global: &GlobalConfig,
        platform: &PlatformConfig,
    ) -> Result<Self> {
        let curve = Curve {
            kind: CurveKind::from_u8(global.curve_type)?,
            virtual_a: state.virtual_base,
            virtual_b: state.virtual_quote,
            real_a: state.real_base,
            real_b: state.real_quote,
            total_sell: state.total_base_sell,
            total_fund_raising: state.total_quote_fund_raising,
        };
        let rates = FeeRates {
            protocol: global.trade_fee_rate,
            platform: platform.fee_rate,
            creator: platform.creator_fee_rate,
            share: 0,
        };
        Ok(Self {
            address,
            state,
            curve,
            rates,
        })
    }

    fn check_trading(&self) -> Result<()> {
        match self.state.status {
            STATUS_TRADING => Ok(()),
            STATUS_MIGRATED => Err(Error::new(
                "the token has graduated: it trades in its Raydium CPMM pool now",
            )),
            _ => Err(Error::new(
                "the curve is complete and waits to migrate; it takes no trades",
            )),
        }
    }

    /// A buy with exactly `amount_in` of the quote, and the least base the
    /// build accepts.
    pub fn quote_buy(&self, amount_in: u64, slippage_bps: u16) -> Result<(Trade, u64)> {
        self.check_trading()?;
        let t = self.curve.buy_exact_in(amount_in, &self.rates)?;
        if t.amount_in < amount_in {
            return Err(Error::new(format!(
                "{amount_in} buys the rest of the curve for less: the most a buy can spend is {}",
                t.amount_in
            )));
        }
        Ok((t, bps_down(t.amount_out, slippage_bps)?))
    }

    /// A sell of exactly `amount_in` base, and the least quote the build accepts.
    pub fn quote_sell(&self, amount_in: u64, slippage_bps: u16) -> Result<(Trade, u64)> {
        self.check_trading()?;
        let t = self.curve.sell_exact_in(amount_in, &self.rates)?;
        Ok((t, bps_down(t.amount_out, slippage_bps)?))
    }
}

// ── builds ───────────────────────────────────────────────────────────────

/// The accounts a trade on a pool names.
struct TradeKeys {
    pool: Pubkey,
    global: Pubkey,
    platform: Pubkey,
    base_mint: Pubkey,
    quote_mint: Pubkey,
    base_program: Pubkey,
    quote_program: Pubkey,
    creator: Pubkey,
}

impl TradeKeys {
    fn of(pool: &Pubkey, state: &PoolState) -> Self {
        let (base_program, quote_program) = programs(state);
        Self {
            pool: *pool,
            global: state.global_config,
            platform: state.platform_config,
            base_mint: state.base_mint,
            quote_mint: state.quote_mint,
            base_program,
            quote_program,
            creator: state.creator,
        }
    }

    fn metas(&self, owner: &Pubkey) -> Result<Vec<AccountMeta>> {
        let mut metas = client::accounts::BuyExactIn {
            payer: *owner,
            authority: authority(),
            global_config: self.global,
            platform_config: self.platform,
            pool_state: self.pool,
            user_base_token: token::ata(owner, &self.base_mint, &self.base_program)?,
            user_quote_token: token::ata(owner, &self.quote_mint, &self.quote_program)?,
            base_vault: vault_address(&self.pool, &self.base_mint),
            quote_vault: vault_address(&self.pool, &self.quote_mint),
            base_token_mint: self.base_mint,
            quote_token_mint: self.quote_mint,
            base_token_program: self.base_program,
            quote_token_program: self.quote_program,
            event_authority: event_authority(),
            program: PROGRAM_ID,
        }
        .to_account_metas(None);
        // The fee vaults the program pays the platform's and the creator's
        // fee into (it creates the creator's on its first fee).
        metas.push(AccountMeta::new_readonly(token::SYSTEM_PROGRAM, false));
        metas.push(AccountMeta::new(
            platform_fee_vault(&self.platform, &self.quote_mint),
            false,
        ));
        metas.push(AccountMeta::new(
            creator_fee_vault(&self.creator, &self.quote_mint),
            false,
        ));
        Ok(metas)
    }
}

fn trade(
    keys: &TradeKeys,
    owner: &Pubkey,
    buy: bool,
    amount_in: u64,
    min_out: u64,
) -> Result<Vec<Instruction>> {
    let mut ixs = Vec::new();
    let quote_is_sol = keys.quote_mint == WSOL_MINT;
    if buy {
        ixs.push(token::create_ata_idempotent(
            owner,
            owner,
            &keys.base_mint,
            &keys.base_program,
        )?);
        if quote_is_sol {
            ixs.push(token::create_ata_idempotent(
                owner,
                owner,
                &WSOL_MINT,
                &TOKEN_PROGRAM,
            )?);
            ixs.extend(token::wrap_sol(owner, amount_in)?);
        }
    } else {
        ixs.push(token::create_ata_idempotent(
            owner,
            owner,
            &keys.quote_mint,
            &keys.quote_program,
        )?);
    }
    let data = if buy {
        client::args::BuyExactIn {
            amount_in,
            minimum_amount_out: min_out,
            share_fee_rate: 0,
        }
        .data()
    } else {
        client::args::SellExactIn {
            amount_in,
            minimum_amount_out: min_out,
            share_fee_rate: 0,
        }
        .data()
    };
    ixs.push(Instruction {
        program_id: PROGRAM_ID,
        accounts: keys.metas(owner)?,
        data,
    });
    if quote_is_sol {
        ixs.push(token::unwrap_sol(owner)?);
    }
    Ok(ixs)
}

/// `buy_exact_in` on `pool` for `owner`, sharing no fee: spend exactly
/// `amount_in` of the quote for at least `min_out` base. Wrapped SOL is
/// wrapped and unwrapped through the owner's associated account.
pub fn build_buy(
    pool: &Pubkey,
    state: &PoolState,
    owner: &Pubkey,
    amount_in: u64,
    min_out: u64,
) -> Result<Vec<Instruction>> {
    trade(&TradeKeys::of(pool, state), owner, true, amount_in, min_out)
}

/// `sell_exact_in` on `pool` for `owner`, sharing no fee.
pub fn build_sell(
    pool: &Pubkey,
    state: &PoolState,
    owner: &Pubkey,
    amount_in: u64,
    min_out: u64,
) -> Result<Vec<Instruction>> {
    trade(
        &TradeKeys::of(pool, state),
        owner,
        false,
        amount_in,
        min_out,
    )
}

/// A launch's terms, in raw units.
pub struct LaunchTerms {
    pub supply: u64,
    pub total_sell: u64,
    pub total_fund_raising: u64,
}

/// A new token's name, symbol and metadata URI.
pub struct TokenInfo<'a> {
    pub name: &'a str,
    pub symbol: &'a str,
    pub uri: &'a str,
}

/// `initialize_v2` on `platform` under `global`: a new token `mint` (a new
/// keypair that signs) quoted in `quote_mint` on a constant-product curve
/// that graduates to CPMM, `payer` paying and `creator` earning its creator
/// fees. Returns the instruction and the pool.
#[allow(clippy::too_many_arguments)]
pub fn build_initialize(
    payer: &Pubkey,
    creator: &Pubkey,
    global: &Pubkey,
    platform: &Pubkey,
    mint: &Pubkey,
    quote_mint: &Pubkey,
    quote_program: &Pubkey,
    info: &TokenInfo,
    terms: &LaunchTerms,
) -> Result<(Instruction, Pubkey)> {
    let pool = pool_address(mint, quote_mint);
    let mut accounts = client::accounts::InitializeV2 {
        payer: *payer,
        creator: *creator,
        global_config: *global,
        platform_config: *platform,
        authority: authority(),
        pool_state: pool,
        base_mint: *mint,
        quote_mint: *quote_mint,
        base_vault: vault_address(&pool, mint),
        quote_vault: vault_address(&pool, quote_mint),
        metadata_account: metadata_address(mint),
        base_token_program: TOKEN_PROGRAM,
        quote_token_program: *quote_program,
        metadata_program: METADATA_PROGRAM,
        system_program: token::SYSTEM_PROGRAM,
        rent_program: token::RENT_SYSVAR,
        event_authority: event_authority(),
        program: PROGRAM_ID,
    }
    .to_account_metas(None);
    for meta in accounts.iter_mut() {
        if meta.pubkey == *mint {
            meta.is_signer = true;
        }
    }
    let data = client::args::InitializeV2 {
        base_mint_param: types::MintParams {
            decimals: DECIMALS,
            name: info.name.to_string(),
            symbol: info.symbol.to_string(),
            uri: info.uri.to_string(),
        },
        curve_param: types::CurveParams::Constant {
            data: types::ConstantCurve {
                supply: terms.supply,
                total_base_sell: terms.total_sell,
                total_quote_fund_raising: terms.total_fund_raising,
                migrate_type: MIGRATE_TO_CPMM,
            },
        },
        vesting_param: types::VestingParams {
            total_locked_amount: 0,
            cliff_period: 0,
            unlock_period: 0,
        },
        amm_fee_on: types::AmmCreatorFeeOn::QuoteToken,
    }
    .data();
    Ok((
        Instruction {
            program_id: PROGRAM_ID,
            accounts,
            data,
        },
        pool,
    ))
}

/// `claim_creator_fee`: `creator`'s fee vault for `quote_mint` into its
/// associated account (which the program creates if missing); wrapped SOL
/// is unwrapped to the creator's SOL after.
pub fn build_claim_creator_fee(
    creator: &Pubkey,
    quote_mint: &Pubkey,
    quote_program: &Pubkey,
) -> Result<Vec<Instruction>> {
    let mut ixs = vec![Instruction {
        program_id: PROGRAM_ID,
        accounts: client::accounts::ClaimCreatorFee {
            creator: *creator,
            fee_vault_authority: creator_fee_vault_authority(),
            creator_fee_vault: creator_fee_vault(creator, quote_mint),
            recipient_token_account: token::ata(creator, quote_mint, quote_program)?,
            quote_mint: *quote_mint,
            token_program: *quote_program,
            system_program: token::SYSTEM_PROGRAM,
            associated_token_program: token::ATA_PROGRAM,
        }
        .to_account_metas(None),
        data: client::args::ClaimCreatorFee {}.data(),
    }];
    if *quote_mint == WSOL_MINT {
        ixs.push(token::unwrap_sol(creator)?);
    }
    Ok(ixs)
}

/// The CPMM pool a LaunchLab pool of `base_mint` and `quote_mint` graduates
/// into: CPMM's pool for the platform's `cpswap_config`, mints in key order.
pub fn graduated_pool(cpswap_config: &Pubkey, base_mint: &Pubkey, quote_mint: &Pubkey) -> Pubkey {
    let (m0, m1) = if base_mint.as_ref() < quote_mint.as_ref() {
        (base_mint, quote_mint)
    } else {
        (quote_mint, base_mint)
    };
    crate::cpmm::pool_address(cpswap_config, m0, m1)
}
