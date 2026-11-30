// Vendored from pump-rust-client 0.2.0 (crates.io), src/sdk/pump_v3.rs, MIT (see LICENSE-pump).
// Condor: `crate::` paths are `crate::client::`; its tests are left out.

//! pump v3 trades and the creator fee sweep.
//!
//! `buy_v3` / `buy_exact_quote_in_v3` / `sell_v3` take one shared 17-account
//! set: no fee recipients, no creator vault, no volume-accumulator ATAs. The
//! protocol fee (less its buyback slice) and the creator fee stay on the
//! curve (`BondingCurve.protocol_fees` / `creator_fee`) until a
//! permissionless sweep pays them out; the buyback slice is paid in the trade
//! to `buyback_fee_recipient` (index 13). Pricing and the fee schedule are
//! identical to v2, so the v2 quote helpers apply. Cashback coins are refused
//! by the program; keep them on v2.
//!
//! Every builder here works from keys alone (no fetched state): the curve's
//! `quote_mint` (`Pubkey::default()` or wSOL for a SOL curve), the base token
//! program (Token-2022 for `create_v2` coins, SPL Token for legacy `create`
//! coins), the quote token program and a listed `Global.buyback_fee_recipients`
//! wallet (see [`PumpSdk::buyback_fee_recipient_from_pump_global`]).
//! [`crate::client::AsyncPumpClient`] derives all of them from chain state in
//! `build_buy_v3` / `build_sell_v3`.

use anchor_lang::solana_program::{instruction::Instruction, pubkey::Pubkey};
use anchor_lang::system_program;
use anchor_lang::{InstructionData, ToAccountMetas};

use crate::client::token::create_associated_token_account_idempotent;
use crate::client::{constants, pda, pump::client, pump::types::OptionBool};

use super::PumpSdk;

/// Keys of one v3 trade, shared by the three instructions.
#[derive(Clone, Copy)]
struct V3Trade {
    base_mint: Pubkey,
    /// Resolved quote (`Pubkey::default()` → wSOL).
    quote_mint: Pubkey,
    base_token_program: Pubkey,
    quote_token_program: Pubkey,
    user: Pubkey,
    /// The listed recipient wallet (not its ATA).
    buyback_fee_recipient: Pubkey,
}

impl V3Trade {
    fn new(
        base_mint: Pubkey,
        quote_mint: Pubkey,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        buyback_fee_recipient: Pubkey,
    ) -> Self {
        Self {
            base_mint,
            quote_mint: PumpSdk::resolve_quote_mint(quote_mint),
            base_token_program,
            quote_token_program,
            user,
            buyback_fee_recipient,
        }
    }

    fn is_token_quoted(&self) -> bool {
        self.quote_mint != constants::NATIVE_MINT
    }

    /// The shared account set as the generated `BuyV3` struct; the other two
    /// instructions have the same fields in the same order.
    fn accounts(&self) -> client::accounts::BuyV3 {
        let bonding_curve = pda::pump::bonding_curve(&self.base_mint).0;
        let ata = |owner: &Pubkey, token_program: &Pubkey, mint: &Pubkey| {
            pda::associated_token(owner, token_program, mint).0
        };
        client::accounts::BuyV3 {
            global: pda::pump::global().0,
            base_mint: self.base_mint,
            quote_mint: self.quote_mint,
            base_token_program: self.base_token_program,
            quote_token_program: self.quote_token_program,
            bonding_curve,
            associated_base_bonding_curve: ata(
                &bonding_curve,
                &self.base_token_program,
                &self.base_mint,
            ),
            associated_quote_bonding_curve: ata(
                &bonding_curve,
                &self.quote_token_program,
                &self.quote_mint,
            ),
            user: self.user,
            associated_base_user: ata(&self.user, &self.base_token_program, &self.base_mint),
            associated_quote_user: ata(&self.user, &self.quote_token_program, &self.quote_mint),
            user_volume_accumulator: pda::pump::user_volume_accumulator(&self.user).0,
            fee_config: pda::pump::fee_config().0,
            // The wallet itself on a SOL curve, its canonical quote ATA on a
            // token quote. The program never creates that ATA: it must exist.
            buyback_fee_recipient: if self.is_token_quoted() {
                ata(
                    &self.buyback_fee_recipient,
                    &self.quote_token_program,
                    &self.quote_mint,
                )
            } else {
                self.buyback_fee_recipient
            },
            system_program: system_program::ID,
            event_authority: pda::pump::event_authority().0,
            program: crate::client::pump::ID,
        }
    }

    fn instruction(&self, data: Vec<u8>) -> Instruction {
        Instruction {
            program_id: crate::client::pump::ID,
            accounts: self.accounts().to_account_metas(None),
            data,
        }
    }

    /// Idempotent creates for the user accounts the program reads as-is: the
    /// base ATA on buys, and the quote ATA when the quote is a token (a SOL
    /// curve moves lamports). The curve's own ATAs exist since `create_v2`.
    fn with_user_atas(&self, include_base: bool, trade: Instruction) -> Vec<Instruction> {
        let mut ixs = Vec::with_capacity(3);
        if include_base {
            ixs.push(create_associated_token_account_idempotent(
                &self.user,
                &self.user,
                &self.base_mint,
                &self.base_token_program,
            ));
        }
        if self.is_token_quoted() {
            ixs.push(create_associated_token_account_idempotent(
                &self.user,
                &self.user,
                &self.quote_mint,
                &self.quote_token_program,
            ));
        }
        ixs.push(trade);
        ixs
    }
}

// Buys request a partial fill, as the v2 builders do: past the remaining
// supply the program fills the rest and completes the curve instead of
// failing, which is what the quote helpers price (the exact-in form then
// skips `min_tokens_out`; the spend still stays within the budget).
fn buy_v3_data(amount: u64, max_quote_cost: u64) -> Vec<u8> {
    client::args::BuyV3 {
        amount,
        max_sol_cost: max_quote_cost,
        partial_fill: OptionBool(true),
    }
    .data()
}

fn buy_exact_quote_in_v3_data(spendable_quote_in: u64, min_tokens_out: u64) -> Vec<u8> {
    client::args::BuyExactQuoteInV3 {
        spendable_quote_in,
        min_tokens_out,
        partial_fill: OptionBool(true),
    }
    .data()
}

fn sell_v3_data(amount: u64, min_quote_out: u64) -> Vec<u8> {
    client::args::SellV3 {
        amount,
        min_sol_output: min_quote_out,
    }
    .data()
}

impl PumpSdk {
    /// `buy_v3`: `amount` tokens out for at most `max_quote_cost` of the quote
    /// (fees included). `buyback_fee_recipient` is a listed
    /// `Global.buyback_fee_recipients` wallet; on a token quote its ATA for
    /// the quote mint must already exist.
    pub fn buy_v3_instruction(
        &self,
        base_mint: Pubkey,
        quote_mint: Pubkey,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        buyback_fee_recipient: Pubkey,
        amount: u64,
        max_quote_cost: u64,
    ) -> Instruction {
        V3Trade::new(
            base_mint,
            quote_mint,
            base_token_program,
            quote_token_program,
            user,
            buyback_fee_recipient,
        )
        .instruction(buy_v3_data(amount, max_quote_cost))
    }

    /// `buy_exact_quote_in_v3`: spend `spendable_quote_in` for at least
    /// `min_tokens_out` tokens, or fill the rest of the curve when it holds
    /// less. Accounts as [`Self::buy_v3_instruction`].
    pub fn buy_exact_quote_in_v3_instruction(
        &self,
        base_mint: Pubkey,
        quote_mint: Pubkey,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        buyback_fee_recipient: Pubkey,
        spendable_quote_in: u64,
        min_tokens_out: u64,
    ) -> Instruction {
        V3Trade::new(
            base_mint,
            quote_mint,
            base_token_program,
            quote_token_program,
            user,
            buyback_fee_recipient,
        )
        .instruction(buy_exact_quote_in_v3_data(
            spendable_quote_in,
            min_tokens_out,
        ))
    }

    /// `sell_v3`: `amount` tokens in for at least `min_quote_out` (after
    /// fees). Accounts as [`Self::buy_v3_instruction`].
    pub fn sell_v3_instruction(
        &self,
        base_mint: Pubkey,
        quote_mint: Pubkey,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        buyback_fee_recipient: Pubkey,
        amount: u64,
        min_quote_out: u64,
    ) -> Instruction {
        V3Trade::new(
            base_mint,
            quote_mint,
            base_token_program,
            quote_token_program,
            user,
            buyback_fee_recipient,
        )
        .instruction(sell_v3_data(amount, min_quote_out))
    }

    /// [`Self::buy_v3_instruction`] behind idempotent creates of the user's
    /// base ATA and, for a token quote, the user's quote ATA.
    pub fn buy_v3_instructions(
        &self,
        base_mint: Pubkey,
        quote_mint: Pubkey,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        buyback_fee_recipient: Pubkey,
        amount: u64,
        max_quote_cost: u64,
    ) -> Vec<Instruction> {
        let trade = V3Trade::new(
            base_mint,
            quote_mint,
            base_token_program,
            quote_token_program,
            user,
            buyback_fee_recipient,
        );
        trade.with_user_atas(true, trade.instruction(buy_v3_data(amount, max_quote_cost)))
    }

    /// [`Self::buy_exact_quote_in_v3_instruction`] with the same ATA prelude as
    /// [`Self::buy_v3_instructions`].
    pub fn buy_exact_quote_in_v3_instructions(
        &self,
        base_mint: Pubkey,
        quote_mint: Pubkey,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        buyback_fee_recipient: Pubkey,
        spendable_quote_in: u64,
        min_tokens_out: u64,
    ) -> Vec<Instruction> {
        let trade = V3Trade::new(
            base_mint,
            quote_mint,
            base_token_program,
            quote_token_program,
            user,
            buyback_fee_recipient,
        );
        trade.with_user_atas(
            true,
            trade.instruction(buy_exact_quote_in_v3_data(
                spendable_quote_in,
                min_tokens_out,
            )),
        )
    }

    /// [`Self::sell_v3_instruction`] behind an idempotent create of the user's
    /// quote ATA when the quote is a token.
    pub fn sell_v3_instructions(
        &self,
        base_mint: Pubkey,
        quote_mint: Pubkey,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        buyback_fee_recipient: Pubkey,
        amount: u64,
        min_quote_out: u64,
    ) -> Vec<Instruction> {
        let trade = V3Trade::new(
            base_mint,
            quote_mint,
            base_token_program,
            quote_token_program,
            user,
            buyback_fee_recipient,
        );
        trade.with_user_atas(
            false,
            trade.instruction(sell_v3_data(amount, min_quote_out)),
        )
    }

    /// `sweep_creator_fee` (permissionless): pays the curve's
    /// `creator_fee` bucket into the pump creator vault
    /// (`creator-vault` PDA of the curve's `creator`; lamports on a SOL curve,
    /// the vault's quote ATA otherwise). `payer` funds the curve realloc and
    /// any missing ATA; an empty bucket is a no-op. The program refuses
    /// `distribute_creator_fees*`, `admin_cto` and fee-sharing creation while
    /// the bucket holds fees (`CreatorFeesNotSwept`), so prepend this in the
    /// same transaction on any coin with a v3 trade
    /// ([`Self::distribute_creator_fees_v2_instructions`] does).
    pub fn sweep_creator_fee_instruction(
        &self,
        payer: Pubkey,
        base_mint: Pubkey,
        creator: Pubkey,
        quote_mint: Pubkey,
        quote_token_program: Pubkey,
    ) -> Instruction {
        let quote_mint = Self::resolve_quote_mint(quote_mint);
        let bonding_curve = pda::pump::bonding_curve(&base_mint).0;
        let recipient = pda::pump::creator_vault(&creator).0;
        let accounts = client::accounts::SweepCreatorFee {
            payer,
            global: pda::pump::global().0,
            base_mint,
            quote_mint,
            quote_token_program,
            associated_token_program: constants::SPL_ATA_PROGRAM_ID,
            system_program: system_program::ID,
            bonding_curve,
            associated_quote_bonding_curve: pda::associated_token(
                &bonding_curve,
                &quote_token_program,
                &quote_mint,
            )
            .0,
            recipient,
            associated_quote_recipient: pda::associated_token(
                &recipient,
                &quote_token_program,
                &quote_mint,
            )
            .0,
            event_authority: pda::pump::event_authority().0,
            program: crate::client::pump::ID,
        };
        Instruction {
            program_id: crate::client::pump::ID,
            accounts: accounts.to_account_metas(None),
            data: client::args::SweepCreatorFee.data(),
        }
    }
}
