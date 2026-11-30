//! Dynamic Bonding Curve instructions, each with the account setup Meteora's
//! dynamic-bonding-curve-sdk (MIT) puts around it, in the SDK's order.
//!
//! Where the SDK reads the chain to decide whether to create a token account
//! (its `getOrCreateATAInstruction`, which also creates one that exists
//! under Token-2022, since it checks the SPL Token owner only), the caller
//! passes that decision in.

use anchor_lang::{InstructionData, ToAccountMetas};
use condor_tx_core::{AccountMeta, Instruction, Pubkey, Result};

use crate::damm;
use crate::dbc::state::{
    damm_v2_migration_config, damm_v2_migration_metadata, event_authority, locker_base,
    locker_escrow, locker_event_authority, mint_metadata, pool_address, pool_authority,
    token_program, token_vault, LOCKER_PROGRAM,
};
use crate::dynamic_bonding_curve::accounts::{PoolConfig, VirtualPool};
use crate::dynamic_bonding_curve::client::{accounts, args};
use crate::dynamic_bonding_curve::types::{
    ConfigParameters, InitializePoolParameters, SwapParameters, SwapParameters2,
};
use crate::dynamic_bonding_curve::ID as PROGRAM_ID;
use crate::spl::{
    associated_token_address, create_ata_idempotent, unwrap_sol, wrap_sol, METAPLEX_PROGRAM,
    NATIVE_MINT, SYSTEM_PROGRAM, SYSVAR_INSTRUCTIONS, TOKEN_2022_PROGRAM, TOKEN_PROGRAM,
};

pub use crate::damm::ix::SwapMode;

fn instruction(
    accounts: impl ToAccountMetas,
    data: impl InstructionData,
    remaining: Vec<AccountMeta>,
) -> Instruction {
    let mut metas = accounts.to_account_metas(None);
    metas.extend(remaining);
    Instruction {
        program_id: PROGRAM_ID,
        accounts: metas,
        data: data.data(),
    }
}

fn sysvar(needed: bool) -> Vec<AccountMeta> {
    if needed {
        vec![AccountMeta::new_readonly(SYSVAR_INSTRUCTIONS, false)]
    } else {
        Vec::new()
    }
}

/// `create_config`: a config account (`config`, a new keypair that signs)
/// holding `params`, its fees claimable by `fee_claimer`.
pub fn create_config(
    config: &Pubkey,
    fee_claimer: &Pubkey,
    leftover_receiver: &Pubkey,
    quote_mint: &Pubkey,
    payer: &Pubkey,
    params: ConfigParameters,
) -> Instruction {
    instruction(
        accounts::CreateConfig {
            config: *config,
            fee_claimer: *fee_claimer,
            leftover_receiver: *leftover_receiver,
            quote_mint: *quote_mint,
            payer: *payer,
            system_program: SYSTEM_PROGRAM,
            event_authority: event_authority(),
            program: PROGRAM_ID,
        },
        args::CreateConfig {
            config_parameters: params,
        },
        Vec::new(),
    )
}

/// The metadata a new token is minted with.
#[derive(Debug, Clone)]
pub struct TokenMetadata {
    pub name: String,
    pub symbol: String,
    pub uri: String,
}

/// A virtual pool for a new `base_mint` (which signs) on `config`, created by
/// `creator` (who signs) and paid by `payer`. `token_type` is the config's:
/// 1 mints a Token-2022 token with its metadata extension, 0 an SPL Token
/// with a Metaplex metadata account.
#[allow(clippy::too_many_arguments)]
pub fn initialize_pool(
    config: &Pubkey,
    token_type: u8,
    quote_mint: &Pubkey,
    quote_program: &Pubkey,
    base_mint: &Pubkey,
    creator: &Pubkey,
    payer: &Pubkey,
    metadata: TokenMetadata,
) -> Result<Instruction> {
    let pool = pool_address(config, base_mint, quote_mint);
    let params = InitializePoolParameters {
        name: metadata.name,
        symbol: metadata.symbol,
        uri: metadata.uri,
    };
    match token_type {
        1 => Ok(instruction(
            accounts::InitializeVirtualPoolWithToken2022 {
                config: *config,
                pool_authority: pool_authority(),
                creator: *creator,
                base_mint: *base_mint,
                quote_mint: *quote_mint,
                pool,
                base_vault: token_vault(&pool, base_mint),
                quote_vault: token_vault(&pool, quote_mint),
                payer: *payer,
                token_quote_program: *quote_program,
                token_program: TOKEN_2022_PROGRAM,
                system_program: SYSTEM_PROGRAM,
                event_authority: event_authority(),
                program: PROGRAM_ID,
            },
            args::InitializeVirtualPoolWithToken2022 { params },
            Vec::new(),
        )),
        0 => Ok(instruction(
            accounts::InitializeVirtualPoolWithSplToken {
                config: *config,
                pool_authority: pool_authority(),
                creator: *creator,
                base_mint: *base_mint,
                quote_mint: *quote_mint,
                pool,
                base_vault: token_vault(&pool, base_mint),
                quote_vault: token_vault(&pool, quote_mint),
                mint_metadata: mint_metadata(base_mint),
                metadata_program: METAPLEX_PROGRAM,
                payer: *payer,
                token_quote_program: *quote_program,
                token_program: TOKEN_PROGRAM,
                system_program: SYSTEM_PROGRAM,
                event_authority: event_authority(),
                program: PROGRAM_ID,
            },
            args::InitializeVirtualPoolWithSplToken { params },
            Vec::new(),
        )),
        other => Err(condor_tx_core::Error::new(format!(
            "unknown DBC token type {other}"
        ))),
    }
}

/// The accounts a trade on a curve names, from its pool and config or, for
/// a curve created in the same transaction, from what creates it.
#[derive(Debug, Clone)]
pub struct Curve {
    pub pool: Pubkey,
    pub config: Pubkey,
    pub base_mint: Pubkey,
    pub quote_mint: Pubkey,
    pub base_program: Pubkey,
    pub quote_program: Pubkey,
}

impl Curve {
    /// A curve on the chain.
    pub fn of(pool_address: &Pubkey, pool: &VirtualPool, config: &PoolConfig) -> Result<Self> {
        Ok(Self {
            pool: *pool_address,
            config: pool.pool_state.config,
            base_mint: pool.pool_state.base_mint,
            quote_mint: config.quote_mint,
            base_program: token_program(pool.pool_state.pool_type)?,
            quote_program: token_program(config.quote_token_flag)?,
        })
    }

    /// A curve `initialize_pool` is about to create.
    pub fn new(
        config: &Pubkey,
        token_type: u8,
        base_mint: &Pubkey,
        quote_mint: &Pubkey,
        quote_program: &Pubkey,
    ) -> Result<Self> {
        Ok(Self {
            pool: pool_address(config, base_mint, quote_mint),
            config: *config,
            base_mint: *base_mint,
            quote_mint: *quote_mint,
            base_program: token_program(token_type)?,
            quote_program: *quote_program,
        })
    }

    fn base_vault(&self) -> Pubkey {
        token_vault(&self.pool, &self.base_mint)
    }

    fn quote_vault(&self) -> Pubkey {
        token_vault(&self.pool, &self.quote_mint)
    }

    /// (input mint, input program, output mint, output program).
    fn sides(&self, base_for_quote: bool) -> (Pubkey, Pubkey, Pubkey, Pubkey) {
        if base_for_quote {
            (
                self.base_mint,
                self.base_program,
                self.quote_mint,
                self.quote_program,
            )
        } else {
            (
                self.quote_mint,
                self.quote_program,
                self.base_mint,
                self.base_program,
            )
        }
    }
}

/// The bare `swap` (v1) of `amount_in` for at least `minimum_amount_out`,
/// between `payer`'s associated accounts, with no account setup: what a
/// launch's first buy uses. `sysvar_instructions` for a curve whose fee reads
/// it (a rate limiter, or a first swap at the minimum fee).
pub fn swap_v1(
    curve: &Curve,
    payer: &Pubkey,
    base_for_quote: bool,
    amount_in: u64,
    minimum_amount_out: u64,
    sysvar_instructions: bool,
) -> Instruction {
    let (input_mint, input_program, output_mint, output_program) = curve.sides(base_for_quote);
    instruction(
        accounts::Swap {
            pool_authority: pool_authority(),
            config: curve.config,
            pool: curve.pool,
            input_token_account: associated_token_address(payer, &input_mint, &input_program),
            output_token_account: associated_token_address(payer, &output_mint, &output_program),
            base_vault: curve.base_vault(),
            quote_vault: curve.quote_vault(),
            base_mint: curve.base_mint,
            quote_mint: curve.quote_mint,
            payer: *payer,
            token_base_program: curve.base_program,
            token_quote_program: curve.quote_program,
            referral_token_account: None,
            event_authority: event_authority(),
            program: PROGRAM_ID,
        },
        args::Swap {
            params: SwapParameters {
                amount_in,
                minimum_amount_out,
            },
        },
        sysvar(sysvar_instructions),
    )
}

/// A trade on a curve as the SDK's `swap2` builds it for `owner`: its input
/// and output accounts created when `create_input` / `create_output` say so,
/// SOL wrapped in and the wrapped-SOL account closed after.
#[allow(clippy::too_many_arguments)]
pub fn swap(
    curve: &Curve,
    owner: &Pubkey,
    base_for_quote: bool,
    mode: SwapMode,
    amount_0: u64,
    amount_1: u64,
    create_input: bool,
    create_output: bool,
    sysvar_instructions: bool,
) -> Vec<Instruction> {
    let (input_mint, input_program, output_mint, output_program) = curve.sides(base_for_quote);
    let input_account = associated_token_address(owner, &input_mint, &input_program);
    let mut out = Vec::new();
    if create_input {
        out.push(create_ata_idempotent(
            owner,
            owner,
            &input_mint,
            &input_program,
        ));
    }
    if create_output {
        out.push(create_ata_idempotent(
            owner,
            owner,
            &output_mint,
            &output_program,
        ));
    }
    if input_mint == NATIVE_MINT {
        let wrapped = match mode {
            SwapMode::ExactIn | SwapMode::PartialFill => amount_0,
            SwapMode::ExactOut => amount_1,
        };
        out.extend(wrap_sol(owner, &input_account, wrapped));
    }
    out.push(instruction(
        accounts::Swap2 {
            pool_authority: pool_authority(),
            config: curve.config,
            pool: curve.pool,
            input_token_account: input_account,
            output_token_account: associated_token_address(owner, &output_mint, &output_program),
            base_vault: curve.base_vault(),
            quote_vault: curve.quote_vault(),
            base_mint: curve.base_mint,
            quote_mint: curve.quote_mint,
            payer: *owner,
            token_base_program: curve.base_program,
            token_quote_program: curve.quote_program,
            referral_token_account: None,
            event_authority: event_authority(),
            program: PROGRAM_ID,
        },
        args::Swap2 {
            params: SwapParameters2 {
                amount_0,
                amount_1,
                swap_mode: mode as u8,
            },
        },
        sysvar(sysvar_instructions),
    ));
    if input_mint == NATIVE_MINT || output_mint == NATIVE_MINT {
        out.push(unwrap_sol(owner, owner));
    }
    out
}

/// Whose trading fees a claim collects.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FeeSide {
    /// The config's fee claimer (`claim_trading_fee`).
    Partner,
    /// The pool's creator (`claim_creator_trading_fee`).
    Creator,
}

/// Every trading fee `claimer` is owed on a curve, up to `max_base` and
/// `max_quote`, into its own accounts: the SDK's `claimPartnerTradingFee` /
/// `claimCreatorTradingFee` with no other receiver. A SOL quote goes through
/// the claimer's wrapped-SOL account, created and then closed; otherwise the
/// accounts are created when `create_base` / `create_quote` say so.
#[allow(clippy::too_many_arguments)]
pub fn claim_trading_fee(
    curve: &Curve,
    side: FeeSide,
    claimer: &Pubkey,
    payer: &Pubkey,
    max_base: u64,
    max_quote: u64,
    create_base: bool,
    create_quote: bool,
) -> Vec<Instruction> {
    let base_account = associated_token_address(claimer, &curve.base_mint, &curve.base_program);
    let quote_account = associated_token_address(claimer, &curve.quote_mint, &curve.quote_program);
    let sol = curve.quote_mint == NATIVE_MINT;
    let mut out = Vec::new();
    if sol || create_base {
        out.push(create_ata_idempotent(
            payer,
            claimer,
            &curve.base_mint,
            &curve.base_program,
        ));
    }
    if sol || create_quote {
        out.push(create_ata_idempotent(
            payer,
            claimer,
            &curve.quote_mint,
            &curve.quote_program,
        ));
    }
    out.push(match side {
        FeeSide::Partner => instruction(
            accounts::ClaimTradingFee {
                pool_authority: pool_authority(),
                config: curve.config,
                pool: curve.pool,
                token_a_account: base_account,
                token_b_account: quote_account,
                base_vault: curve.base_vault(),
                quote_vault: curve.quote_vault(),
                base_mint: curve.base_mint,
                quote_mint: curve.quote_mint,
                fee_claimer: *claimer,
                token_base_program: curve.base_program,
                token_quote_program: curve.quote_program,
                event_authority: event_authority(),
                program: PROGRAM_ID,
            },
            args::ClaimTradingFee {
                max_amount_a: max_base,
                max_amount_b: max_quote,
            },
            Vec::new(),
        ),
        FeeSide::Creator => instruction(
            accounts::ClaimCreatorTradingFee {
                pool_authority: pool_authority(),
                pool: curve.pool,
                token_a_account: base_account,
                token_b_account: quote_account,
                base_vault: curve.base_vault(),
                quote_vault: curve.quote_vault(),
                base_mint: curve.base_mint,
                quote_mint: curve.quote_mint,
                creator: *claimer,
                token_base_program: curve.base_program,
                token_quote_program: curve.quote_program,
                event_authority: event_authority(),
                program: PROGRAM_ID,
            },
            args::ClaimCreatorTradingFee {
                max_base_amount: max_base,
                max_quote_amount: max_quote,
            },
            Vec::new(),
        ),
    });
    if sol {
        out.push(unwrap_sol(claimer, claimer));
    }
    out
}

/// The locker a curve with locked vesting needs before it migrates: the
/// SDK's `createLocker`.
pub fn create_locker(
    pool_address: &Pubkey,
    pool: &VirtualPool,
    config: &PoolConfig,
    payer: &Pubkey,
) -> Result<Vec<Instruction>> {
    let base_program = token_program(config.token_type)?;
    let base = locker_base(pool_address);
    let escrow = locker_escrow(&base);
    Ok(vec![
        create_ata_idempotent(payer, &escrow, &pool.pool_state.base_mint, &base_program),
        Instruction {
            program_id: PROGRAM_ID,
            accounts: accounts::CreateLocker {
                virtual_pool: *pool_address,
                config: pool.pool_state.config,
                pool_authority: pool_authority(),
                base_vault: pool.pool_state.base_vault,
                base_mint: pool.pool_state.base_mint,
                base,
                creator: pool.pool_state.creator,
                escrow,
                escrow_token: associated_token_address(
                    &escrow,
                    &pool.pool_state.base_mint,
                    &base_program,
                ),
                payer: *payer,
                token_program: base_program,
                locker_program: LOCKER_PROGRAM,
                locker_event_authority: locker_event_authority(),
                system_program: SYSTEM_PROGRAM,
            }
            .to_account_metas(None),
            data: args::CreateLocker {}.data(),
        },
    ])
}

/// A completed curve moved into its DAMM v2 pool: the SDK's `migrateToDammV2`.
/// `first_nft` and `second_nft` are the two new positions' mints, which sign.
pub fn migrate_to_damm_v2(
    pool_address: &Pubkey,
    pool: &VirtualPool,
    config: &PoolConfig,
    payer: &Pubkey,
    first_nft: &Pubkey,
    second_nft: &Pubkey,
) -> Result<Instruction> {
    let damm_config = damm_v2_migration_config(config.migration_fee_option)?;
    let damm_pool =
        damm::state::pool_address(&damm_config, &pool.pool_state.base_mint, &config.quote_mint);
    let mut metas = accounts::MigrationDammV2 {
        virtual_pool: *pool_address,
        migration_metadata: damm_v2_migration_metadata(pool_address),
        config: pool.pool_state.config,
        pool_authority: pool_authority(),
        pool: damm_pool,
        first_position_nft_mint: *first_nft,
        first_position_nft_account: damm::state::position_nft_account(first_nft),
        first_position: damm::state::position_address(first_nft),
        second_position_nft_mint: Some(*second_nft),
        second_position_nft_account: Some(damm::state::position_nft_account(second_nft)),
        second_position: Some(damm::state::position_address(second_nft)),
        damm_pool_authority: damm::state::pool_authority(),
        amm_program: crate::cp_amm::ID,
        base_mint: pool.pool_state.base_mint,
        quote_mint: config.quote_mint,
        token_a_vault: damm::state::token_vault(&pool.pool_state.base_mint, &damm_pool),
        token_b_vault: damm::state::token_vault(&config.quote_mint, &damm_pool),
        base_vault: pool.pool_state.base_vault,
        quote_vault: pool.pool_state.quote_vault,
        payer: *payer,
        token_base_program: token_program(config.token_type)?,
        token_quote_program: token_program(config.quote_token_flag)?,
        token_2022_program: TOKEN_2022_PROGRAM,
        damm_event_authority: damm::state::event_authority(),
        system_program: SYSTEM_PROGRAM,
    }
    .to_account_metas(None);
    metas.push(AccountMeta::new_readonly(damm_config, false));
    Ok(Instruction {
        program_id: PROGRAM_ID,
        accounts: metas,
        data: args::MigrationDammV2 {}.data(),
    })
}

/// A launch's first buy: `amount_in` of the quote for at least `minimum_out`
/// tokens, with how much of the quote the wallet's SPL account already holds
/// (a SOL buy wraps only what that lacks).
#[derive(Debug, Clone, Copy)]
pub struct FirstBuy {
    pub amount_in: u64,
    pub minimum_out: u64,
    pub held: u64,
}

/// A launch on a config of its own, built for `wallet`, which pays, creates the pool and takes any first
/// buy: `(prepare, launch)`, two transactions. `prepare` creates the config
/// (`config` signs), with `fee_claimer` its partner (the wallet itself when
/// it takes its own fees) and the wallet its leftover receiver, and — for a
/// SOL first buy the wallet's wrapped SOL cannot cover — wraps what it
/// lacks ([`first_buy_wrap`]). `launch` is [`launch_on_config`].
#[allow(clippy::too_many_arguments)]
pub fn launch(
    params: ConfigParameters,
    config: &Pubkey,
    mint: &Pubkey,
    wallet: &Pubkey,
    fee_claimer: &Pubkey,
    quote_mint: &Pubkey,
    metadata: TokenMetadata,
    first_buy: Option<FirstBuy>,
) -> Result<(Vec<Instruction>, Vec<Instruction>)> {
    let token_type = params.token_type;
    let sysvar_instructions = first_swap_reads_sysvar(&params);
    let mut prepare = vec![create_config(
        config,
        fee_claimer,
        wallet,
        quote_mint,
        wallet,
        params,
    )];
    prepare.extend(first_buy_wrap(wallet, quote_mint, first_buy));
    let launch = launch_on_config(
        config,
        token_type,
        sysvar_instructions,
        quote_mint,
        mint,
        wallet,
        metadata,
        first_buy,
    )?;
    Ok((prepare, launch))
}

/// Whether a config of `params` makes a swap carry the instructions sysvar
/// (its base fee mode is the rate limiter, or it grants a first swap its
/// minimum fee).
fn first_swap_reads_sysvar(params: &ConfigParameters) -> bool {
    params.pool_fees.base_fee.base_fee_mode == 2 || params.enable_first_swap_with_min_fee
}

/// A launch resumed on `config`, a config of `params` that exists already
/// (its config landed and its launch did not): the wrap its first buy still
/// needs, then the pool, the new `mint` and the first buy, in one transaction.
#[allow(clippy::too_many_arguments)]
pub fn resume_launch(
    params: &ConfigParameters,
    config: &Pubkey,
    mint: &Pubkey,
    wallet: &Pubkey,
    quote_mint: &Pubkey,
    metadata: TokenMetadata,
    first_buy: Option<FirstBuy>,
) -> Result<Vec<Instruction>> {
    let mut out = first_buy_wrap(wallet, quote_mint, first_buy);
    out.extend(launch_on_config(
        config,
        params.token_type,
        first_swap_reads_sysvar(params),
        quote_mint,
        mint,
        wallet,
        metadata,
        first_buy,
    )?);
    Ok(out)
}

/// Whether the config account `config` is the one a launch of `wallet` on
/// `params` creates ([`launch`]): the same quote mint, fee claimer and
/// leftover receiver, and the same curve, fees, supply and migration.
pub fn config_matches(
    config: &PoolConfig,
    params: &ConfigParameters,
    wallet: &Pubkey,
    fee_claimer: &Pubkey,
    quote_mint: &Pubkey,
) -> bool {
    // The config's 20 points: the params' points, then empty ones.
    let curve = params.curve.len() <= config.curve.len()
        && config
            .curve
            .iter()
            .enumerate()
            .all(|(i, c)| match params.curve.get(i) {
                Some(p) => p.sqrt_price == c.sqrt_price && p.liquidity == c.liquidity,
                None => c.sqrt_price == 0 && c.liquidity == 0,
            });
    let supply = match &params.token_supply {
        Some(s) => {
            config.pre_migration_token_supply == s.pre_migration_token_supply
                && config.post_migration_token_supply == s.post_migration_token_supply
        }
        None => config.fixed_token_supply_flag == 0,
    };
    let fees = &params.pool_fees.base_fee;
    let held = &config.pool_fees.base_fee;
    curve
        && supply
        && config.quote_mint == *quote_mint
        && config.fee_claimer == *fee_claimer
        && config.leftover_receiver == *wallet
        && config.sqrt_start_price == params.sqrt_start_price
        && config.migration_quote_threshold == params.migration_quote_threshold
        && config.token_type == params.token_type
        && config.token_decimal == params.token_decimal
        && config.collect_fee_mode == params.collect_fee_mode
        && config.migration_option == params.migration_option
        && config.migration_fee_option == params.migration_fee_option
        && config.activation_type == params.activation_type
        && config.creator_trading_fee_percentage == params.creator_trading_fee_percentage
        && config.partner_liquidity_percentage == params.partner_liquidity_percentage
        && config.partner_permanent_locked_liquidity_percentage
            == params.partner_permanent_locked_liquidity_percentage
        && config.creator_liquidity_percentage == params.creator_liquidity_percentage
        && config.creator_permanent_locked_liquidity_percentage
            == params.creator_permanent_locked_liquidity_percentage
        && held.cliff_fee_numerator == fees.cliff_fee_numerator
        && held.first_factor == fees.first_factor
        && held.second_factor == fees.second_factor
        && held.third_factor == fees.third_factor
        && held.base_fee_mode == fees.base_fee_mode
}

/// What a SOL first buy needs wrapped before it: the wallet's wrapped-SOL
/// account (idempotently) and the lamports its balance lacks. Nothing for a
/// USDC buy or one the wallet's wrapped SOL covers.
pub fn first_buy_wrap(
    wallet: &Pubkey,
    quote_mint: &Pubkey,
    first_buy: Option<FirstBuy>,
) -> Vec<Instruction> {
    match first_buy {
        Some(buy) if *quote_mint == NATIVE_MINT && buy.held < buy.amount_in => {
            let wrapped = associated_token_address(wallet, quote_mint, &TOKEN_PROGRAM);
            let mut out = vec![create_ata_idempotent(
                wallet,
                wallet,
                &NATIVE_MINT,
                &TOKEN_PROGRAM,
            )];
            out.extend(wrap_sol(wallet, &wrapped, buy.amount_in - buy.held));
            out
        }
        _ => Vec::new(),
    }
}

/// A launch on a config that exists: the pool and the new `mint` (which
/// signs), created by `wallet`, and any first buy from the wallet's quote
/// account into its account for the mint — closing a wrapped-SOL account
/// the wrap opened (the wallet held none before). `token_type` and
/// `sysvar_instructions` are the config's (its base fee mode is the rate
/// limiter, or it grants a first swap its minimum fee).
#[allow(clippy::too_many_arguments)]
pub fn launch_on_config(
    config: &Pubkey,
    token_type: u8,
    sysvar_instructions: bool,
    quote_mint: &Pubkey,
    mint: &Pubkey,
    wallet: &Pubkey,
    metadata: TokenMetadata,
    first_buy: Option<FirstBuy>,
) -> Result<Vec<Instruction>> {
    let mut out = vec![initialize_pool(
        config,
        token_type,
        quote_mint,
        &TOKEN_PROGRAM,
        mint,
        wallet,
        wallet,
        metadata,
    )?];
    if let Some(buy) = first_buy {
        let curve = Curve::new(config, token_type, mint, quote_mint, &TOKEN_PROGRAM)?;
        out.push(create_ata_idempotent(
            wallet,
            wallet,
            mint,
            &curve.base_program,
        ));
        out.push(swap_v1(
            &curve,
            wallet,
            false,
            buy.amount_in,
            buy.minimum_out,
            sysvar_instructions,
        ));
        if *quote_mint == NATIVE_MINT && buy.held == 0 {
            out.push(crate::spl::close_account(
                &associated_token_address(wallet, quote_mint, &TOKEN_PROGRAM),
                wallet,
                wallet,
            ));
        }
    }
    Ok(out)
}

/// Every instruction of the program these builds may carry, by name, with
/// its discriminator: what the adapter declares.
pub fn discriminators() -> Vec<(&'static str, &'static [u8])> {
    use anchor_lang::Discriminator;
    vec![
        ("create_config", args::CreateConfig::DISCRIMINATOR),
        (
            "initialize_virtual_pool_with_token2022",
            args::InitializeVirtualPoolWithToken2022::DISCRIMINATOR,
        ),
        (
            "initialize_virtual_pool_with_spl_token",
            args::InitializeVirtualPoolWithSplToken::DISCRIMINATOR,
        ),
        ("swap", args::Swap::DISCRIMINATOR),
        ("swap2", args::Swap2::DISCRIMINATOR),
        ("claim_trading_fee", args::ClaimTradingFee::DISCRIMINATOR),
        (
            "claim_creator_trading_fee",
            args::ClaimCreatorTradingFee::DISCRIMINATOR,
        ),
        ("create_locker", args::CreateLocker::DISCRIMINATOR),
        ("migration_damm_v2", args::MigrationDammV2::DISCRIMINATOR),
    ]
}
