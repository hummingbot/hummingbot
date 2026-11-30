//! Raydium CPMM (`raydium_cp_swap`): pool reads, the program's swap, deposit
//! and withdraw arithmetic (curve, trade, protocol, fund and creator fees,
//! Token-2022 transfer fees), and its instructions.

pub mod curve;

use anchor_lang::{AccountDeserialize, InstructionData, ToAccountMetas};
use condor_tx_core::{Error, Instruction, Pubkey, Result};

use crate::idl::raydium_cp_swap::{self as program, accounts, client};
use crate::token::{self, MintInfo, TransferFees, TOKEN_PROGRAM, WSOL_MINT};
use crate::{bps_down, bps_up, find_pda};
use curve::{CurveCalculator, RoundDirection, TradeDirection};

pub use accounts::{AmmConfig, PoolState};

pub const PROGRAM_ID: Pubkey = program::ID;
pub const PROGRAM_NAME: &str = "Raydium CPMM";

/// The instructions this module builds, by name and discriminator.
pub fn discriminators() -> Vec<(&'static str, &'static [u8])> {
    use anchor_lang::Discriminator;
    use client::args as a;
    vec![
        ("swap_base_input", a::SwapBaseInput::DISCRIMINATOR),
        ("swap_base_output", a::SwapBaseOutput::DISCRIMINATOR),
        ("deposit", a::Deposit::DISCRIMINATOR),
        ("withdraw", a::Withdraw::DISCRIMINATOR),
        ("collect_creator_fee", a::CollectCreatorFee::DISCRIMINATOR),
    ]
}

const AUTH_SEED: &[u8] = b"vault_and_lp_mint_auth_seed";
const POOL_SEED: &[u8] = b"pool";

/// Pool status bits: a set bit disables the operation.
const STATUS_DEPOSIT: u8 = 0;
const STATUS_WITHDRAW: u8 = 1;
const STATUS_SWAP: u8 = 2;

pub fn authority() -> Pubkey {
    find_pda(&[AUTH_SEED], &PROGRAM_ID)
}

pub fn pool_address(amm_config: &Pubkey, mint_0: &Pubkey, mint_1: &Pubkey) -> Pubkey {
    find_pda(
        &[
            POOL_SEED,
            amm_config.as_ref(),
            mint_0.as_ref(),
            mint_1.as_ref(),
        ],
        &PROGRAM_ID,
    )
}

pub fn read_pool(data: &[u8]) -> Result<PoolState> {
    PoolState::try_deserialize(&mut &data[..])
        .map_err(|e| Error::new(format!("not a CPMM pool account: {e}")))
}

pub fn read_config(data: &[u8]) -> Result<AmmConfig> {
    AmmConfig::try_deserialize(&mut &data[..])
        .map_err(|e| Error::new(format!("not a CPMM config account: {e}")))
}

/// A pool as a quote needs it: its state, its config, its vaults' balances
/// and its two mints read at the current epoch.
pub struct Pool {
    pub address: Pubkey,
    pub state: PoolState,
    pub config: AmmConfig,
    pub vault_0_amount: u64,
    pub vault_1_amount: u64,
    pub mint_0: MintInfo,
    pub mint_1: MintInfo,
}

impl Pool {
    fn status_allows(&self, bit: u8, what: &str) -> Result<()> {
        if self.state.status & (1 << bit) == 0 {
            Ok(())
        } else {
            Err(Error::new(format!("the pool has {what} disabled")))
        }
    }

    /// The vaults' balances less the protocol, fund and creator fees they
    /// hold (`vault_amount_without_fee`).
    pub fn reserves(&self) -> Result<(u64, u64)> {
        let s = &self.state;
        let fees_0 = s
            .protocol_fees_token_0
            .checked_add(s.fund_fees_token_0)
            .and_then(|f| f.checked_add(s.creator_fees_token_0));
        let fees_1 = s
            .protocol_fees_token_1
            .checked_add(s.fund_fees_token_1)
            .and_then(|f| f.checked_add(s.creator_fees_token_1));
        match (
            fees_0.and_then(|f| self.vault_0_amount.checked_sub(f)),
            fees_1.and_then(|f| self.vault_1_amount.checked_sub(f)),
        ) {
            (Some(r0), Some(r1)) => Ok((r0, r1)),
            _ => Err(Error::new("the pool's vaults hold less than its fees")),
        }
    }

    fn direction(&self, input_mint: &Pubkey) -> Result<TradeDirection> {
        if *input_mint == self.state.token_0_mint {
            Ok(TradeDirection::ZeroForOne)
        } else if *input_mint == self.state.token_1_mint {
            Ok(TradeDirection::OneForZero)
        } else {
            Err(Error::new(format!(
                "{input_mint} is neither of the pool's mints"
            )))
        }
    }

    /// `is_creator_fee_on_input`: creator_fee_on 0 = both tokens, 1 = token 0
    /// only, 2 = token 1 only.
    pub fn creator_fee_on_input(&self, direction: TradeDirection) -> Result<bool> {
        match (self.state.creator_fee_on, direction) {
            (0, _) => Ok(true),
            (1, TradeDirection::ZeroForOne) | (2, TradeDirection::OneForZero) => Ok(true),
            (1 | 2, _) => Ok(false),
            (other, _) => Err(Error::new(format!("unknown creator_fee_on {other}"))),
        }
    }

    pub fn creator_fee_rate(&self) -> u64 {
        if self.state.enable_creator_fee {
            self.config.creator_fee_rate
        } else {
            0
        }
    }

    fn sides(&self, direction: TradeDirection) -> Result<(u64, u64, &MintInfo, &MintInfo)> {
        let (r0, r1) = self.reserves()?;
        Ok(match direction {
            TradeDirection::ZeroForOne => (r0, r1, &self.mint_0, &self.mint_1),
            TradeDirection::OneForZero => (r1, r0, &self.mint_1, &self.mint_0),
        })
    }

    /// Selling exactly `amount_in` (what leaves the wallet) of `input_mint`,
    /// as `swap_base_input` computes it at `now` (unix seconds).
    pub fn quote_base_input(
        &self,
        input_mint: &Pubkey,
        amount_in: u64,
        slippage_bps: u16,
        now: u64,
    ) -> Result<SwapQuote> {
        self.check_swappable(now)?;
        let direction = self.direction(input_mint)?;
        let (reserve_in, reserve_out, mint_in, mint_out) = self.sides(direction)?;
        let input_transfer_fee = mint_in.fee_on(amount_in)?;
        let actual_in = amount_in.saturating_sub(input_transfer_fee);
        if actual_in == 0 {
            return Err(Error::new("nothing is left to swap after the transfer fee"));
        }
        let r = CurveCalculator::swap_base_input(
            u128::from(actual_in),
            u128::from(reserve_in),
            u128::from(reserve_out),
            self.config.trade_fee_rate,
            self.creator_fee_rate(),
            self.config.protocol_fee_rate,
            self.config.fund_fee_rate,
            self.creator_fee_on_input(direction)?,
        )
        .ok_or_else(|| Error::new("the swap computes to zero or overflows"))?;
        let out = to_u64(r.output_amount, "the output")?;
        let output_transfer_fee = mint_out.fee_on(out)?;
        let received = out
            .checked_sub(output_transfer_fee)
            .filter(|v| *v > 0)
            .ok_or_else(|| Error::new("nothing arrives after the output transfer fee"))?;
        Ok(SwapQuote {
            base_input: true,
            amount_in,
            amount_out: received,
            limit: bps_down(received, slippage_bps)?,
            trade_fee: to_u64(r.trade_fee, "the trade fee")?,
            creator_fee: to_u64(r.creator_fee, "the creator fee")?,
            protocol_fee: to_u64(r.protocol_fee, "the protocol fee")?,
            fund_fee: to_u64(r.fund_fee, "the fund fee")?,
            input_transfer_fee,
            output_transfer_fee,
        })
    }

    /// Receiving exactly `amount_out` (what arrives in the wallet) of the
    /// other mint for `input_mint`, as `swap_base_output` computes it.
    pub fn quote_base_output(
        &self,
        input_mint: &Pubkey,
        amount_out: u64,
        slippage_bps: u16,
        now: u64,
    ) -> Result<SwapQuote> {
        self.check_swappable(now)?;
        if amount_out == 0 {
            return Err(Error::new("an exact-out swap receives more than zero"));
        }
        let direction = self.direction(input_mint)?;
        let (reserve_in, reserve_out, mint_in, mint_out) = self.sides(direction)?;
        let output_transfer_fee = mint_out.inverse_fee_on(amount_out)?;
        let out_with_fee = amount_out
            .checked_add(output_transfer_fee)
            .ok_or_else(|| Error::new("the output with its transfer fee overflows"))?;
        if out_with_fee >= reserve_out {
            return Err(Error::new(format!(
                "{amount_out} is more than the pool's reserve of {reserve_out}"
            )));
        }
        let r = CurveCalculator::swap_base_output(
            u128::from(out_with_fee),
            u128::from(reserve_in),
            u128::from(reserve_out),
            self.config.trade_fee_rate,
            self.creator_fee_rate(),
            self.config.protocol_fee_rate,
            self.config.fund_fee_rate,
            self.creator_fee_on_input(direction)?,
        )
        .ok_or_else(|| Error::new("the swap computes to zero or overflows"))?;
        let input = to_u64(r.input_amount, "the input")?;
        let input_transfer_fee = mint_in.inverse_fee_on(input)?;
        let amount_in = input
            .checked_add(input_transfer_fee)
            .ok_or_else(|| Error::new("the input with its transfer fee overflows"))?;
        Ok(SwapQuote {
            base_input: false,
            amount_in,
            amount_out,
            limit: bps_up(amount_in, slippage_bps)?,
            trade_fee: to_u64(r.trade_fee, "the trade fee")?,
            creator_fee: to_u64(r.creator_fee, "the creator fee")?,
            protocol_fee: to_u64(r.protocol_fee, "the protocol fee")?,
            fund_fee: to_u64(r.fund_fee, "the fund fee")?,
            input_transfer_fee,
            output_transfer_fee,
        })
    }

    fn check_swappable(&self, now: u64) -> Result<()> {
        self.status_allows(STATUS_SWAP, "swaps")?;
        let open_time = self.state.open_time;
        if now < open_time {
            return Err(Error::new(format!(
                "the pool opens for swaps at {open_time}"
            )));
        }
        Ok(())
    }

    /// A deposit of at most `amount_0` and/or `amount_1` (what may leave the
    /// wallet), as LP tokens the program mints: the LP amount the smaller
    /// side buys at today's reserves, less `slippage_bps`, and the most of
    /// each token that LP amount can cost if the price moves by as much.
    pub fn quote_deposit(
        &self,
        amount_0: Option<u64>,
        amount_1: Option<u64>,
        slippage_bps: u16,
    ) -> Result<DepositQuote> {
        self.status_allows(STATUS_DEPOSIT, "deposits")?;
        let (r0, r1) = self.reserves()?;
        let supply = self.state.lp_supply;
        if r0 == 0 || r1 == 0 || supply == 0 {
            return Err(Error::new("the pool is empty"));
        }
        let lp_for = |amount: u64, mint: &MintInfo, reserve: u64| -> Result<u64> {
            let net = amount.saturating_sub(mint.fee_on(amount)?);
            let lp = u128::from(net) * u128::from(supply) / u128::from(reserve);
            to_u64(lp, "the LP amount")
        };
        let lp = match (amount_0, amount_1) {
            (None, None) => return Err(Error::new("a deposit names an amount of either token")),
            (Some(a), None) => lp_for(a, &self.mint_0, r0)?,
            (None, Some(b)) => lp_for(b, &self.mint_1, r1)?,
            (Some(a), Some(b)) => lp_for(a, &self.mint_0, r0)?.min(lp_for(b, &self.mint_1, r1)?),
        };
        let lp = bps_down(lp, slippage_bps)?;
        let t = CurveCalculator::lp_tokens_to_trading_tokens(
            u128::from(lp),
            u128::from(supply),
            u128::from(r0),
            u128::from(r1),
            RoundDirection::Ceiling,
        )
        .filter(|t| t.token_0_amount > 0 && t.token_1_amount > 0)
        .ok_or_else(|| Error::new("the deposit is too small to mint any LP tokens"))?;
        let need_0 = to_u64(t.token_0_amount, "token 0")?;
        let need_1 = to_u64(t.token_1_amount, "token 1")?;
        let in_0 = need_0 + self.mint_0.inverse_fee_on(need_0)?;
        let in_1 = need_1 + self.mint_1.inverse_fee_on(need_1)?;
        let cap = |need: u64, given: Option<u64>| -> Result<u64> {
            let up = bps_up(need, slippage_bps)?;
            Ok(given.map_or(up, |g| up.min(g).max(need)))
        };
        Ok(DepositQuote {
            lp_amount: lp,
            amount_0: in_0,
            amount_1: in_1,
            max_0: cap(in_0, amount_0)?,
            max_1: cap(in_1, amount_1)?,
        })
    }

    /// Withdrawing `lp_amount` LP tokens: what arrives of each token (after
    /// transfer fees) and the least of each the build accepts.
    pub fn quote_withdraw(&self, lp_amount: u64, slippage_bps: u16) -> Result<WithdrawQuote> {
        self.status_allows(STATUS_WITHDRAW, "withdrawals")?;
        if lp_amount == 0 {
            return Err(Error::new("a withdrawal burns more than zero LP tokens"));
        }
        let (r0, r1) = self.reserves()?;
        let t = CurveCalculator::lp_tokens_to_trading_tokens(
            u128::from(lp_amount),
            u128::from(self.state.lp_supply),
            u128::from(r0),
            u128::from(r1),
            RoundDirection::Floor,
        )
        .filter(|t| t.token_0_amount > 0 && t.token_1_amount > 0)
        .ok_or_else(|| Error::new("the withdrawal is too small to return both tokens"))?;
        let out_0 = to_u64(t.token_0_amount, "token 0")?.min(r0);
        let out_1 = to_u64(t.token_1_amount, "token 1")?.min(r1);
        let got_0 = out_0 - self.mint_0.fee_on(out_0)?;
        let got_1 = out_1 - self.mint_1.fee_on(out_1)?;
        Ok(WithdrawQuote {
            lp_amount,
            amount_0: got_0,
            amount_1: got_1,
            min_0: bps_down(got_0, slippage_bps)?,
            min_1: bps_down(got_1, slippage_bps)?,
        })
    }
}

/// A swap as the program would settle it. `amount_in` is what leaves the
/// wallet and `amount_out` what arrives, transfer fees included; `limit` is
/// the minimum out (base input) or maximum in (base output) the build sets.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SwapQuote {
    pub base_input: bool,
    pub amount_in: u64,
    pub amount_out: u64,
    pub limit: u64,
    pub trade_fee: u64,
    pub creator_fee: u64,
    pub protocol_fee: u64,
    pub fund_fee: u64,
    pub input_transfer_fee: u64,
    pub output_transfer_fee: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DepositQuote {
    pub lp_amount: u64,
    pub amount_0: u64,
    pub amount_1: u64,
    pub max_0: u64,
    pub max_1: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WithdrawQuote {
    pub lp_amount: u64,
    pub amount_0: u64,
    pub amount_1: u64,
    pub min_0: u64,
    pub min_1: u64,
}

fn to_u64(v: u128, what: &str) -> Result<u64> {
    u64::try_from(v).map_err(|_| Error::new(format!("{what} overflows u64")))
}

/// The accounts a build of a pool names, read from its state.
struct Keys<'a> {
    pool: &'a Pubkey,
    state: &'a PoolState,
}

impl Keys<'_> {
    fn side(&self, mint: &Pubkey) -> Result<(Pubkey, Pubkey)> {
        let s = self.state;
        if *mint == s.token_0_mint {
            Ok((s.token_0_vault, s.token_0_program))
        } else if *mint == s.token_1_mint {
            Ok((s.token_1_vault, s.token_1_program))
        } else {
            Err(Error::new(format!(
                "{mint} is neither of pool {}'s mints",
                self.pool
            )))
        }
    }
}

/// A swap on `pool` for `owner` (who signs and pays): `input_mint` in,
/// the other mint out. `base_input`: `amount` is exactly what goes in and
/// `limit` the least that must come out; else `amount` is exactly what
/// comes out and `limit` the most that may go in. Wrapped SOL is wrapped
/// from and unwrapped to the wallet's SOL through its associated account;
/// the output's associated account is created if missing.
pub fn build_swap(
    pool: &Pubkey,
    state: &PoolState,
    owner: &Pubkey,
    input_mint: &Pubkey,
    base_input: bool,
    amount: u64,
    limit: u64,
) -> Result<Vec<Instruction>> {
    let keys = Keys { pool, state };
    let (input_vault, input_program) = keys.side(input_mint)?;
    let output_mint = if *input_mint == state.token_0_mint {
        state.token_1_mint
    } else {
        state.token_0_mint
    };
    let (output_vault, output_program) = keys.side(&output_mint)?;
    let input_account = token::ata(owner, input_mint, &input_program)?;
    let output_account = token::ata(owner, &output_mint, &output_program)?;

    let mut ixs = Vec::new();
    if *input_mint == WSOL_MINT {
        ixs.push(token::create_ata_idempotent(
            owner,
            owner,
            input_mint,
            &TOKEN_PROGRAM,
        )?);
        ixs.extend(token::wrap_sol(
            owner,
            if base_input { amount } else { limit },
        )?);
    }
    ixs.push(token::create_ata_idempotent(
        owner,
        owner,
        &output_mint,
        &output_program,
    )?);
    let accounts = client::accounts::SwapBaseInput {
        payer: *owner,
        authority: authority(),
        amm_config: state.amm_config,
        pool_state: *pool,
        input_token_account: input_account,
        output_token_account: output_account,
        input_vault,
        output_vault,
        input_token_program: input_program,
        output_token_program: output_program,
        input_token_mint: *input_mint,
        output_token_mint: output_mint,
        observation_state: state.observation_key,
    }
    .to_account_metas(None);
    let data = if base_input {
        client::args::SwapBaseInput {
            amount_in: amount,
            minimum_amount_out: limit,
        }
        .data()
    } else {
        client::args::SwapBaseOutput {
            max_amount_in: limit,
            amount_out: amount,
        }
        .data()
    };
    ixs.push(Instruction {
        program_id: PROGRAM_ID,
        accounts,
        data,
    });
    if *input_mint == WSOL_MINT || output_mint == WSOL_MINT {
        ixs.push(token::unwrap_sol(owner)?);
    }
    Ok(ixs)
}

/// A deposit minting `lp_amount` LP tokens for at most `max_0` and `max_1`.
/// Wrapped SOL is wrapped from the wallet (up to its maximum) and the rest
/// unwrapped after; the LP token's associated account is created if missing.
pub fn build_deposit(
    pool: &Pubkey,
    state: &PoolState,
    owner: &Pubkey,
    lp_amount: u64,
    max_0: u64,
    max_1: u64,
) -> Result<Vec<Instruction>> {
    let lp_account = token::ata(owner, &state.lp_mint, &TOKEN_PROGRAM)?;
    let account_0 = token::ata(owner, &state.token_0_mint, &state.token_0_program)?;
    let account_1 = token::ata(owner, &state.token_1_mint, &state.token_1_program)?;
    let mut ixs = Vec::new();
    let wsol = wsol_side(state, max_0, max_1);
    if let Some(lamports) = wsol {
        ixs.push(token::create_ata_idempotent(
            owner,
            owner,
            &WSOL_MINT,
            &TOKEN_PROGRAM,
        )?);
        ixs.extend(token::wrap_sol(owner, lamports)?);
    }
    ixs.push(token::create_ata_idempotent(
        owner,
        owner,
        &state.lp_mint,
        &TOKEN_PROGRAM,
    )?);
    ixs.push(Instruction {
        program_id: PROGRAM_ID,
        accounts: client::accounts::Deposit {
            owner: *owner,
            authority: authority(),
            pool_state: *pool,
            owner_lp_token: lp_account,
            token_0_account: account_0,
            token_1_account: account_1,
            token_0_vault: state.token_0_vault,
            token_1_vault: state.token_1_vault,
            token_program: TOKEN_PROGRAM,
            token_program_2022: token::TOKEN_2022_PROGRAM,
            vault_0_mint: state.token_0_mint,
            vault_1_mint: state.token_1_mint,
            lp_mint: state.lp_mint,
        }
        .to_account_metas(None),
        data: client::args::Deposit {
            lp_token_amount: lp_amount,
            maximum_token_0_amount: max_0,
            maximum_token_1_amount: max_1,
        }
        .data(),
    });
    if wsol.is_some() {
        ixs.push(token::unwrap_sol(owner)?);
    }
    Ok(ixs)
}

/// A withdrawal burning `lp_amount` LP tokens for at least `min_0` and
/// `min_1`; wrapped SOL arrives as SOL.
pub fn build_withdraw(
    pool: &Pubkey,
    state: &PoolState,
    owner: &Pubkey,
    lp_amount: u64,
    min_0: u64,
    min_1: u64,
) -> Result<Vec<Instruction>> {
    let lp_account = token::ata(owner, &state.lp_mint, &TOKEN_PROGRAM)?;
    let account_0 = token::ata(owner, &state.token_0_mint, &state.token_0_program)?;
    let account_1 = token::ata(owner, &state.token_1_mint, &state.token_1_program)?;
    let has_wsol = state.token_0_mint == WSOL_MINT || state.token_1_mint == WSOL_MINT;
    let mut ixs = vec![
        token::create_ata_idempotent(owner, owner, &state.token_0_mint, &state.token_0_program)?,
        token::create_ata_idempotent(owner, owner, &state.token_1_mint, &state.token_1_program)?,
    ];
    ixs.push(Instruction {
        program_id: PROGRAM_ID,
        accounts: client::accounts::Withdraw {
            owner: *owner,
            authority: authority(),
            pool_state: *pool,
            owner_lp_token: lp_account,
            token_0_account: account_0,
            token_1_account: account_1,
            token_0_vault: state.token_0_vault,
            token_1_vault: state.token_1_vault,
            token_program: TOKEN_PROGRAM,
            token_program_2022: token::TOKEN_2022_PROGRAM,
            vault_0_mint: state.token_0_mint,
            vault_1_mint: state.token_1_mint,
            lp_mint: state.lp_mint,
            memo_program: token::MEMO_PROGRAM,
        }
        .to_account_metas(None),
        data: client::args::Withdraw {
            lp_token_amount: lp_amount,
            minimum_token_0_amount: min_0,
            minimum_token_1_amount: min_1,
        }
        .data(),
    });
    if has_wsol {
        ixs.push(token::unwrap_sol(owner)?);
    }
    Ok(ixs)
}

fn wsol_side(state: &PoolState, amount_0: u64, amount_1: u64) -> Option<u64> {
    if state.token_0_mint == WSOL_MINT {
        Some(amount_0)
    } else if state.token_1_mint == WSOL_MINT {
        Some(amount_1)
    } else {
        None
    }
}

/// The creator's claim of the fees `pool` has collected for them
/// (`collect_creator_fee`, signed by the pool's creator), paid to their
/// associated accounts, which the program creates if missing. A WSOL side is
/// unwrapped after the collect: its account is created first, at the top
/// level, so the account the unwrap closes is one the transaction visibly
/// made for the creator (the keeper's signing policy closes only those).
pub fn build_collect_creator_fee(
    pool: &Pubkey,
    state: &PoolState,
    creator: &Pubkey,
) -> Result<Vec<Instruction>> {
    let pool_creator = state.pool_creator;
    if *creator != pool_creator {
        return Err(Error::new(format!(
            "{creator} is not pool {pool}'s creator ({pool_creator})"
        )));
    }
    let creator_token_0 = token::ata(creator, &state.token_0_mint, &state.token_0_program)?;
    let creator_token_1 = token::ata(creator, &state.token_1_mint, &state.token_1_program)?;
    let mut ixs = Vec::new();
    for (mint, program) in [
        (&state.token_0_mint, &state.token_0_program),
        (&state.token_1_mint, &state.token_1_program),
    ] {
        if *mint == WSOL_MINT {
            ixs.push(token::create_ata_idempotent(
                creator, creator, mint, program,
            )?);
        }
    }
    ixs.push(Instruction {
        program_id: PROGRAM_ID,
        accounts: client::accounts::CollectCreatorFee {
            creator: *creator,
            authority: authority(),
            pool_state: *pool,
            amm_config: state.amm_config,
            token_0_vault: state.token_0_vault,
            token_1_vault: state.token_1_vault,
            vault_0_mint: state.token_0_mint,
            vault_1_mint: state.token_1_mint,
            creator_token_0,
            creator_token_1,
            token_0_program: state.token_0_program,
            token_1_program: state.token_1_program,
            associated_token_program: token::ATA_PROGRAM,
            system_program: token::SYSTEM_PROGRAM,
        }
        .to_account_metas(None),
        data: client::args::CollectCreatorFee {}.data(),
    });
    if state.token_0_mint == WSOL_MINT || state.token_1_mint == WSOL_MINT {
        ixs.push(token::unwrap_sol(creator)?);
    }
    Ok(ixs)
}
