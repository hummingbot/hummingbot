//! DAMM v2 instructions, each with the account setup Meteora's damm-v2-sdk
//! (MIT) puts around it: the owner's token accounts created idempotently,
//! SOL wrapped into its wrapped-SOL account before, and that account closed
//! after. The order is the SDK's, so a build decodes like one made with it.

use anchor_lang::{InstructionData, ToAccountMetas};
use condor_tx_core::{AccountMeta, Instruction, Pubkey, Result};

use crate::cp_amm::accounts::{Pool, Position};
use crate::cp_amm::client::{accounts, args};
use crate::cp_amm::types::{AddLiquidityParameters, RemoveLiquidityParameters, SwapParameters2};
use crate::cp_amm::ID as PROGRAM_ID;
use crate::damm::state::{
    event_authority, pool_authority, position_address, position_nft_account, token_program,
};
use crate::spl::{
    associated_token_address, create_ata_idempotent, unwrap_sol, wrap_sol, NATIVE_MINT,
    SYSTEM_PROGRAM, SYSVAR_INSTRUCTIONS, TOKEN_2022_PROGRAM,
};

/// How a swap's two amounts read (the program's `SwapMode`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SwapMode {
    /// `amount_0` in, at least `amount_1` out.
    ExactIn = 0,
    /// Up to `amount_0` in, at least `amount_1` out; what cannot be swapped stays.
    PartialFill = 1,
    /// Exactly `amount_0` out, at most `amount_1` in.
    ExactOut = 2,
}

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

/// A pool's two sides as its instructions name them.
struct Sides {
    mint_a: Pubkey,
    mint_b: Pubkey,
    vault_a: Pubkey,
    vault_b: Pubkey,
    program_a: Pubkey,
    program_b: Pubkey,
}

impl Sides {
    fn of(pool: &Pool) -> Result<Self> {
        Ok(Self {
            mint_a: pool.token_a_mint,
            mint_b: pool.token_b_mint,
            vault_a: pool.token_a_vault,
            vault_b: pool.token_b_vault,
            program_a: token_program(pool.token_a_flag)?,
            program_b: token_program(pool.token_b_flag)?,
        })
    }

    fn has_sol(&self) -> bool {
        self.mint_a == NATIVE_MINT || self.mint_b == NATIVE_MINT
    }

    /// `owner`'s accounts for both sides, and their idempotent creates paid by `payer`.
    fn owner_accounts(&self, payer: &Pubkey, owner: &Pubkey) -> (Pubkey, Pubkey, Vec<Instruction>) {
        (
            associated_token_address(owner, &self.mint_a, &self.program_a),
            associated_token_address(owner, &self.mint_b, &self.program_b),
            vec![
                create_ata_idempotent(payer, owner, &self.mint_a, &self.program_a),
                create_ata_idempotent(payer, owner, &self.mint_b, &self.program_b),
            ],
        )
    }

    /// Wrapping what a deposit of up to `max_a` and `max_b` needs of SOL.
    fn wraps(
        &self,
        owner: &Pubkey,
        account_a: &Pubkey,
        account_b: &Pubkey,
        max_a: u64,
        max_b: u64,
    ) -> Vec<Instruction> {
        let mut out = Vec::new();
        if self.mint_a == NATIVE_MINT {
            out.extend(wrap_sol(owner, account_a, max_a));
        }
        if self.mint_b == NATIVE_MINT {
            out.extend(wrap_sol(owner, account_b, max_b));
        }
        out
    }

    fn unwrap(&self, owner: &Pubkey) -> Vec<Instruction> {
        if self.has_sol() {
            vec![unwrap_sol(owner, owner)]
        } else {
            Vec::new()
        }
    }
}

/// `swap2` on `pool` for `payer`, spending `input_mint` (one of the pool's
/// two). `sysvar_instructions` adds the instructions sysvar the rate limiter
/// reads, when it applies to this trade.
#[allow(clippy::too_many_arguments)]
pub fn swap(
    pool_address: &Pubkey,
    pool: &Pool,
    payer: &Pubkey,
    input_mint: &Pubkey,
    mode: SwapMode,
    amount_0: u64,
    amount_1: u64,
    sysvar_instructions: bool,
) -> Result<Vec<Instruction>> {
    let sides = Sides::of(pool)?;
    let (output_mint, input_program, output_program) = if *input_mint == sides.mint_a {
        (sides.mint_b, sides.program_a, sides.program_b)
    } else if *input_mint == sides.mint_b {
        (sides.mint_a, sides.program_b, sides.program_a)
    } else {
        return Err(condor_tx_core::Error::new(format!(
            "{input_mint} is not a side of DAMM v2 pool {pool_address}"
        )));
    };
    let input_account = associated_token_address(payer, input_mint, &input_program);
    let output_account = associated_token_address(payer, &output_mint, &output_program);
    let mut out = vec![
        create_ata_idempotent(payer, payer, input_mint, &input_program),
        create_ata_idempotent(payer, payer, &output_mint, &output_program),
    ];
    if *input_mint == NATIVE_MINT {
        let wrapped = match mode {
            SwapMode::ExactIn | SwapMode::PartialFill => amount_0,
            SwapMode::ExactOut => amount_1,
        };
        out.extend(wrap_sol(payer, &input_account, wrapped));
    }
    out.push(instruction(
        accounts::Swap2 {
            pool_authority: pool_authority(),
            pool: *pool_address,
            input_token_account: input_account,
            output_token_account: output_account,
            token_a_vault: sides.vault_a,
            token_b_vault: sides.vault_b,
            token_a_mint: sides.mint_a,
            token_b_mint: sides.mint_b,
            payer: *payer,
            token_a_program: sides.program_a,
            token_b_program: sides.program_b,
            referral_token_account: None,
            event_authority: event_authority(),
            program: PROGRAM_ID,
        },
        args::Swap2 {
            _params: SwapParameters2 {
                amount_0,
                amount_1,
                swap_mode: mode as u8,
            },
        },
        if sysvar_instructions {
            vec![AccountMeta::new_readonly(SYSVAR_INSTRUCTIONS, false)]
        } else {
            Vec::new()
        },
    ));
    out.extend(sides.unwrap(payer));
    Ok(out)
}

fn create_position_instruction(
    pool_address: &Pubkey,
    owner: &Pubkey,
    payer: &Pubkey,
    nft_mint: &Pubkey,
) -> Instruction {
    instruction(
        accounts::CreatePosition {
            owner: *owner,
            position_nft_mint: *nft_mint,
            position_nft_account: position_nft_account(nft_mint),
            pool: *pool_address,
            position: position_address(nft_mint),
            pool_authority: pool_authority(),
            payer: *payer,
            token_program: TOKEN_2022_PROGRAM,
            system_program: SYSTEM_PROGRAM,
            event_authority: event_authority(),
            program: PROGRAM_ID,
        },
        args::CreatePosition {},
        Vec::new(),
    )
}

/// What moves liquidity in or out of a position.
#[derive(Debug, Clone, Copy)]
pub struct LiquidityChange {
    pub liquidity_delta: u128,
    /// Adding: the most of each side. Removing: the least.
    pub threshold_a: u64,
    pub threshold_b: u64,
}

#[allow(clippy::too_many_arguments)]
fn add_liquidity_instruction(
    pool_address: &Pubkey,
    sides: &Sides,
    position: &Pubkey,
    nft_account: &Pubkey,
    owner: &Pubkey,
    account_a: &Pubkey,
    account_b: &Pubkey,
    change: LiquidityChange,
) -> Instruction {
    instruction(
        accounts::AddLiquidity {
            pool: *pool_address,
            position: *position,
            token_a_account: *account_a,
            token_b_account: *account_b,
            token_a_vault: sides.vault_a,
            token_b_vault: sides.vault_b,
            token_a_mint: sides.mint_a,
            token_b_mint: sides.mint_b,
            position_nft_account: *nft_account,
            signer: *owner,
            token_a_program: sides.program_a,
            token_b_program: sides.program_b,
            event_authority: event_authority(),
            program: PROGRAM_ID,
        },
        args::AddLiquidity {
            params: AddLiquidityParameters {
                liquidity_delta: change.liquidity_delta,
                token_a_amount_threshold: change.threshold_a,
                token_b_amount_threshold: change.threshold_b,
            },
        },
        Vec::new(),
    )
}

/// A new position (NFT `nft_mint`, which signs) in `pool`, funded with
/// `change`: the SDK's `createPositionAndAddLiquidity`. `max_a` and `max_b`
/// are what is wrapped when a side is SOL.
pub fn create_position_and_add_liquidity(
    pool_address: &Pubkey,
    pool: &Pool,
    owner: &Pubkey,
    nft_mint: &Pubkey,
    change: LiquidityChange,
    max_a: u64,
    max_b: u64,
) -> Result<Vec<Instruction>> {
    let sides = Sides::of(pool)?;
    let (account_a, account_b, creates) = sides.owner_accounts(owner, owner);
    let mut out = vec![create_position_instruction(
        pool_address,
        owner,
        owner,
        nft_mint,
    )];
    out.extend(creates);
    out.extend(sides.wraps(owner, &account_a, &account_b, max_a, max_b));
    out.push(add_liquidity_instruction(
        pool_address,
        &sides,
        &position_address(nft_mint),
        &position_nft_account(nft_mint),
        owner,
        &account_a,
        &account_b,
        change,
    ));
    out.extend(sides.unwrap(owner));
    Ok(out)
}

/// More liquidity in an existing position: the SDK's `addLiquidity`.
#[allow(clippy::too_many_arguments)]
pub fn add_liquidity(
    pool_address: &Pubkey,
    pool: &Pool,
    owner: &Pubkey,
    position: &Pubkey,
    nft_account: &Pubkey,
    change: LiquidityChange,
    max_a: u64,
    max_b: u64,
) -> Result<Vec<Instruction>> {
    let sides = Sides::of(pool)?;
    let (account_a, account_b, mut out) = sides.owner_accounts(owner, owner);
    out.extend(sides.wraps(owner, &account_a, &account_b, max_a, max_b));
    out.push(add_liquidity_instruction(
        pool_address,
        &sides,
        position,
        nft_account,
        owner,
        &account_a,
        &account_b,
        change,
    ));
    out.extend(sides.unwrap(owner));
    Ok(out)
}

fn refresh_vesting_instruction(
    pool_address: &Pubkey,
    position: &Pubkey,
    nft_account: &Pubkey,
    owner: &Pubkey,
    vestings: &[Pubkey],
) -> Instruction {
    instruction(
        accounts::RefreshVesting {
            pool: *pool_address,
            position: *position,
            position_nft_account: *nft_account,
            owner: *owner,
        },
        args::RefreshVesting {},
        vestings
            .iter()
            .map(|v| AccountMeta::new(*v, false))
            .collect(),
    )
}

/// Part of a position's liquidity out: the SDK's `removeLiquidity`, with its
/// `vestings` refreshed first when it has any.
#[allow(clippy::too_many_arguments)]
pub fn remove_liquidity(
    pool_address: &Pubkey,
    pool: &Pool,
    owner: &Pubkey,
    position: &Pubkey,
    nft_account: &Pubkey,
    change: LiquidityChange,
    vestings: &[Pubkey],
) -> Result<Vec<Instruction>> {
    let sides = Sides::of(pool)?;
    let (account_a, account_b, mut out) = sides.owner_accounts(owner, owner);
    if !vestings.is_empty() {
        out.push(refresh_vesting_instruction(
            pool_address,
            position,
            nft_account,
            owner,
            vestings,
        ));
    }
    out.push(instruction(
        accounts::RemoveLiquidity {
            pool_authority: pool_authority(),
            pool: *pool_address,
            position: *position,
            token_a_account: account_a,
            token_b_account: account_b,
            token_a_vault: sides.vault_a,
            token_b_vault: sides.vault_b,
            token_a_mint: sides.mint_a,
            token_b_mint: sides.mint_b,
            position_nft_account: *nft_account,
            signer: *owner,
            token_a_program: sides.program_a,
            token_b_program: sides.program_b,
            event_authority: event_authority(),
            program: PROGRAM_ID,
        },
        args::RemoveLiquidity {
            params: RemoveLiquidityParameters {
                liquidity_delta: change.liquidity_delta,
                token_a_amount_threshold: change.threshold_a,
                token_b_amount_threshold: change.threshold_b,
            },
        },
        Vec::new(),
    ));
    out.extend(sides.unwrap(owner));
    Ok(out)
}

#[allow(clippy::too_many_arguments)]
fn claim_position_fee_instruction(
    pool_address: &Pubkey,
    sides: &Sides,
    position: &Pubkey,
    nft_account: &Pubkey,
    owner: &Pubkey,
    account_a: &Pubkey,
    account_b: &Pubkey,
) -> Instruction {
    instruction(
        accounts::ClaimPositionFee {
            pool_authority: pool_authority(),
            pool: *pool_address,
            position: *position,
            token_a_account: *account_a,
            token_b_account: *account_b,
            token_a_vault: sides.vault_a,
            token_b_vault: sides.vault_b,
            token_a_mint: sides.mint_a,
            token_b_mint: sides.mint_b,
            position_nft_account: *nft_account,
            signer: *owner,
            token_a_program: sides.program_a,
            token_b_program: sides.program_b,
            event_authority: event_authority(),
            program: PROGRAM_ID,
        },
        args::ClaimPositionFee {},
        Vec::new(),
    )
}

/// All of a position out and the position closed, its fees claimed first:
/// the SDK's `removeAllLiquidityAndClosePosition`. The rent comes back to
/// `owner`. A position with no liquidity left skips the removal, which the
/// program would refuse, and is only claimed and closed.
#[allow(clippy::too_many_arguments)]
pub fn remove_all_liquidity_and_close(
    pool_address: &Pubkey,
    pool: &Pool,
    owner: &Pubkey,
    position_address: &Pubkey,
    position: &Position,
    nft_account: &Pubkey,
    threshold_a: u64,
    threshold_b: u64,
    vestings: &[Pubkey],
) -> Result<Vec<Instruction>> {
    let sides = Sides::of(pool)?;
    let (account_a, account_b, mut out) = sides.owner_accounts(owner, owner);
    if !vestings.is_empty() {
        out.push(refresh_vesting_instruction(
            pool_address,
            position_address,
            nft_account,
            owner,
            vestings,
        ));
    }
    out.push(claim_position_fee_instruction(
        pool_address,
        &sides,
        position_address,
        nft_account,
        owner,
        &account_a,
        &account_b,
    ));
    if position.unlocked_liquidity > 0 {
        out.push(instruction(
            accounts::RemoveAllLiquidity {
                pool_authority: pool_authority(),
                pool: *pool_address,
                position: *position_address,
                token_a_account: account_a,
                token_b_account: account_b,
                token_a_vault: sides.vault_a,
                token_b_vault: sides.vault_b,
                token_a_mint: sides.mint_a,
                token_b_mint: sides.mint_b,
                position_nft_account: *nft_account,
                signer: *owner,
                token_a_program: sides.program_a,
                token_b_program: sides.program_b,
                event_authority: event_authority(),
                program: PROGRAM_ID,
            },
            args::RemoveAllLiquidity {
                token_a_amount_threshold: threshold_a,
                token_b_amount_threshold: threshold_b,
            },
            Vec::new(),
        ));
    }
    out.push(instruction(
        accounts::ClosePosition {
            position_nft_mint: position.nft_mint,
            position_nft_account: *nft_account,
            pool: *pool_address,
            position: *position_address,
            pool_authority: pool_authority(),
            rent_receiver: *owner,
            owner: *owner,
            token_program: TOKEN_2022_PROGRAM,
            event_authority: event_authority(),
            program: PROGRAM_ID,
        },
        args::ClosePosition {},
        Vec::new(),
    ));
    out.extend(sides.unwrap(owner));
    Ok(out)
}

/// A position's fees to its owner: the SDK's `claimPositionFee`, the
/// accounts created by `payer`. A SOL side arrives in the owner's
/// wrapped-SOL account, which is closed after, so it lands as SOL.
pub fn claim_position_fee(
    pool_address: &Pubkey,
    pool: &Pool,
    owner: &Pubkey,
    payer: &Pubkey,
    position: &Pubkey,
    nft_account: &Pubkey,
) -> Result<Vec<Instruction>> {
    let sides = Sides::of(pool)?;
    let (account_a, account_b, mut out) = sides.owner_accounts(payer, owner);
    out.push(claim_position_fee_instruction(
        pool_address,
        &sides,
        position,
        nft_account,
        owner,
        &account_a,
        &account_b,
    ));
    out.extend(sides.unwrap(owner));
    Ok(out)
}

/// Every instruction of the program these builds may carry, by name, with
/// its discriminator: what the adapter declares.
pub fn discriminators() -> Vec<(&'static str, &'static [u8])> {
    use anchor_lang::Discriminator;
    vec![
        ("swap2", args::Swap2::DISCRIMINATOR),
        ("create_position", args::CreatePosition::DISCRIMINATOR),
        ("add_liquidity", args::AddLiquidity::DISCRIMINATOR),
        ("remove_liquidity", args::RemoveLiquidity::DISCRIMINATOR),
        (
            "remove_all_liquidity",
            args::RemoveAllLiquidity::DISCRIMINATOR,
        ),
        ("close_position", args::ClosePosition::DISCRIMINATOR),
        ("claim_position_fee", args::ClaimPositionFee::DISCRIMINATOR),
        ("refresh_vesting", args::RefreshVesting::DISCRIMINATOR),
    ]
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_swap_mode_is_its_program_value() {
        assert_eq!(SwapMode::ExactIn as u8, 0);
        assert_eq!(SwapMode::PartialFill as u8, 1);
        assert_eq!(SwapMode::ExactOut as u8, 2);
    }
}
