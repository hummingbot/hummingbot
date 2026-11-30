// Vendored from pump-rust-client 0.2.0 (crates.io), src/sdk/pump_amm_ix.rs, MIT (see LICENSE-pump).
// Condor: `crate::` paths are `crate::client::`; its tests are left out.

use anchor_lang::solana_program::{
    instruction::{AccountMeta, Instruction},
    pubkey::Pubkey,
};
use anchor_lang::system_program;
use anchor_lang::{InstructionData, ToAccountMetas};

use crate::client::pump_amm::{
    client as amm_client, types::OptionBool as AmmOptionBool, ID as PUMP_AMM_PROGRAM_ID,
};
use crate::client::state::pump_amm::{GlobalConfig, Pool};
use crate::client::token::create_associated_token_account_idempotent;
use crate::client::{constants, pda};

use super::PumpSdk;

/// Pubkeys derived once and threaded into both `Buy` and `Sell` AMM
/// instructions (which share the same account set apart from buy's extra
/// volume-accumulator slots).
struct AmmTradeAccounts {
    coin_creator_vault_authority: Pubkey,
    user_volume_accumulator: Pubkey,
    user_base_token_account: Pubkey,
    user_quote_token_account: Pubkey,
    pool_base_token_account: Pubkey,
    pool_quote_token_account: Pubkey,
    protocol_fee_recipient_token_account: Pubkey,
    coin_creator_vault_ata: Pubkey,
}

impl AmmTradeAccounts {
    fn derive(
        pool: Pubkey,
        base_mint: Pubkey,
        quote_mint: Pubkey,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        coin_creator: Pubkey,
        protocol_fee_recipient: Pubkey,
    ) -> Self {
        let coin_creator_vault_authority =
            pda::pump_amm::coin_creator_vault_authority(&coin_creator).0;
        let user_volume_accumulator = pda::pump_amm::user_volume_accumulator(&user).0;
        let ata = |owner: &Pubkey, token_program: &Pubkey, mint: &Pubkey| {
            pda::associated_token(owner, token_program, mint).0
        };
        Self {
            coin_creator_vault_authority,
            user_volume_accumulator,
            user_base_token_account: ata(&user, &base_token_program, &base_mint),
            user_quote_token_account: ata(&user, &quote_token_program, &quote_mint),
            pool_base_token_account: ata(&pool, &base_token_program, &base_mint),
            pool_quote_token_account: ata(&pool, &quote_token_program, &quote_mint),
            protocol_fee_recipient_token_account: ata(
                &protocol_fee_recipient,
                &quote_token_program,
                &quote_mint,
            ),
            coin_creator_vault_ata: ata(
                &coin_creator_vault_authority,
                &quote_token_program,
                &quote_mint,
            ),
        }
    }
}

impl PumpSdk {
    /// `pump_amm` buy. Fees from [`GlobalConfig`], pool layout from [`Pool`]. Use default `coin_creator` to omit `pool_v2`.
    ///
    /// The program reads the cashback and `pool_v2` remaining accounts only
    /// while the trade's creator fee is non-zero and otherwise expects the
    /// buyback recipient first. These builders append them whenever the pool
    /// has a coin creator, so a trade whose creator fee is zero (a schedule
    /// with a zero creator rate, or a trade so small the fee rounds to zero)
    /// fails with `BuybackFeeRecipientNotAuthorized`. Size trades
    /// accordingly, or use the v2 builders (no remaining accounts).
    pub fn buy_amm_instruction(
        &self,
        pool: Pubkey,
        amm_global: &GlobalConfig,
        pool_state: &Pool,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        base_amount_out: u64,
        max_quote_amount_in: u64,
    ) -> Option<Instruction> {
        let (protocol_fee_recipient, buyback_fee_recipient) =
            Self::amm_fee_recipients_pair(amm_global)?;
        Some(self.buy_amm_instruction_with_recipients(
            pool,
            pool_state.base_mint,
            pool_state.quote_mint,
            base_token_program,
            quote_token_program,
            user,
            pool_state.coin_creator,
            protocol_fee_recipient,
            buyback_fee_recipient,
            pool_state.is_cashback_coin,
            base_amount_out,
            max_quote_amount_in,
        ))
    }

    pub(crate) fn buy_amm_instruction_with_recipients(
        &self,
        pool: Pubkey,
        base_mint: Pubkey,
        quote_mint: Pubkey,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        coin_creator: Pubkey,
        protocol_fee_recipient: Pubkey,
        buyback_fee_recipient: Pubkey,
        is_cashback_coin: bool,
        base_amount_out: u64,
        max_quote_amount_in: u64,
    ) -> Instruction {
        let a = AmmTradeAccounts::derive(
            pool,
            base_mint,
            quote_mint,
            base_token_program,
            quote_token_program,
            user,
            coin_creator,
            protocol_fee_recipient,
        );
        let accounts = amm_client::accounts::Buy {
            pool,
            user,
            global_config: pda::pump_amm::global_config().0,
            base_mint,
            quote_mint,
            user_base_token_account: a.user_base_token_account,
            user_quote_token_account: a.user_quote_token_account,
            pool_base_token_account: a.pool_base_token_account,
            pool_quote_token_account: a.pool_quote_token_account,
            protocol_fee_recipient,
            protocol_fee_recipient_token_account: a.protocol_fee_recipient_token_account,
            base_token_program,
            quote_token_program,
            system_program: system_program::ID,
            associated_token_program: constants::SPL_ATA_PROGRAM_ID,
            event_authority: pda::pump_amm::event_authority().0,
            program: PUMP_AMM_PROGRAM_ID,
            coin_creator_vault_ata: a.coin_creator_vault_ata,
            coin_creator_vault_authority: a.coin_creator_vault_authority,
            global_volume_accumulator: pda::pump_amm::global_volume_accumulator().0,
            user_volume_accumulator: a.user_volume_accumulator,
            fee_config: pda::pump_amm::fee_config().0,
            fee_program: constants::FEE_PROGRAM_ID,
        };
        let args = amm_client::args::Buy {
            base_amount_out,
            max_quote_amount_in,
            track_volume: AmmOptionBool(true),
        };
        let mut metas = accounts.to_account_metas(None);
        if is_cashback_coin {
            metas.push(AccountMeta::new(
                pda::associated_token(
                    &a.user_volume_accumulator,
                    &quote_token_program,
                    &quote_mint,
                )
                .0,
                false,
            ));
        }
        if coin_creator != Pubkey::default() {
            metas.push(AccountMeta::new_readonly(
                pda::pump_amm::pool_v2(&base_mint).0,
                false,
            ));
        }
        metas.push(AccountMeta::new(buyback_fee_recipient, false));
        metas.push(AccountMeta::new(
            pda::associated_token(&buyback_fee_recipient, &quote_token_program, &quote_mint).0,
            false,
        ));
        Instruction {
            program_id: PUMP_AMM_PROGRAM_ID,
            accounts: metas,
            data: args.data(),
        }
    }

    /// [`Self::buy_amm_instruction`] plus idempotent user base ATA create.
    pub fn buy_amm_instructions(
        &self,
        pool: Pubkey,
        amm_global: &GlobalConfig,
        pool_state: &Pool,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        base_amount_out: u64,
        max_quote_amount_in: u64,
    ) -> Option<Vec<Instruction>> {
        let buy = self.buy_amm_instruction(
            pool,
            amm_global,
            pool_state,
            base_token_program,
            quote_token_program,
            user,
            base_amount_out,
            max_quote_amount_in,
        )?;
        Some(vec![
            create_associated_token_account_idempotent(
                &user,
                &user,
                &pool_state.base_mint,
                &base_token_program,
            ),
            buy,
        ])
    }

    /// `pump_amm` sell (remaining accounts differ from buy for cashback / buyback).
    /// Same creator-fee caveat as [`Self::buy_amm_instruction`].
    pub fn sell_amm_instruction(
        &self,
        pool: Pubkey,
        amm_global: &GlobalConfig,
        pool_state: &Pool,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        base_amount_in: u64,
        min_quote_amount_out: u64,
    ) -> Option<Instruction> {
        let (protocol_fee_recipient, buyback_fee_recipient) =
            Self::amm_fee_recipients_pair(amm_global)?;
        Some(self.sell_amm_instruction_with_recipients(
            pool,
            pool_state.base_mint,
            pool_state.quote_mint,
            base_token_program,
            quote_token_program,
            user,
            pool_state.coin_creator,
            protocol_fee_recipient,
            buyback_fee_recipient,
            pool_state.is_cashback_coin,
            base_amount_in,
            min_quote_amount_out,
        ))
    }

    pub(crate) fn sell_amm_instruction_with_recipients(
        &self,
        pool: Pubkey,
        base_mint: Pubkey,
        quote_mint: Pubkey,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        coin_creator: Pubkey,
        protocol_fee_recipient: Pubkey,
        buyback_fee_recipient: Pubkey,
        is_cashback_coin: bool,
        base_amount_in: u64,
        min_quote_amount_out: u64,
    ) -> Instruction {
        let a = AmmTradeAccounts::derive(
            pool,
            base_mint,
            quote_mint,
            base_token_program,
            quote_token_program,
            user,
            coin_creator,
            protocol_fee_recipient,
        );
        let accounts = amm_client::accounts::Sell {
            pool,
            user,
            global_config: pda::pump_amm::global_config().0,
            base_mint,
            quote_mint,
            user_base_token_account: a.user_base_token_account,
            user_quote_token_account: a.user_quote_token_account,
            pool_base_token_account: a.pool_base_token_account,
            pool_quote_token_account: a.pool_quote_token_account,
            protocol_fee_recipient,
            protocol_fee_recipient_token_account: a.protocol_fee_recipient_token_account,
            base_token_program,
            quote_token_program,
            system_program: system_program::ID,
            associated_token_program: constants::SPL_ATA_PROGRAM_ID,
            event_authority: pda::pump_amm::event_authority().0,
            program: PUMP_AMM_PROGRAM_ID,
            coin_creator_vault_ata: a.coin_creator_vault_ata,
            coin_creator_vault_authority: a.coin_creator_vault_authority,
            fee_config: pda::pump_amm::fee_config().0,
            fee_program: constants::FEE_PROGRAM_ID,
        };
        let args = amm_client::args::Sell {
            base_amount_in,
            min_quote_amount_out,
        };
        let mut metas = accounts.to_account_metas(None);
        if is_cashback_coin {
            metas.push(AccountMeta::new(
                pda::associated_token(
                    &a.user_volume_accumulator,
                    &quote_token_program,
                    &quote_mint,
                )
                .0,
                false,
            ));
            metas.push(AccountMeta::new(a.user_volume_accumulator, false));
        }
        if coin_creator != Pubkey::default() {
            metas.push(AccountMeta::new_readonly(
                pda::pump_amm::pool_v2(&base_mint).0,
                false,
            ));
        }
        metas.push(AccountMeta::new_readonly(buyback_fee_recipient, false));
        metas.push(AccountMeta::new(
            pda::associated_token(&buyback_fee_recipient, &quote_token_program, &quote_mint).0,
            false,
        ));
        Instruction {
            program_id: PUMP_AMM_PROGRAM_ID,
            accounts: metas,
            data: args.data(),
        }
    }

    /// [`Self::sell_amm_instruction`] plus idempotent user quote ATA create.
    pub fn sell_amm_instructions(
        &self,
        pool: Pubkey,
        amm_global: &GlobalConfig,
        pool_state: &Pool,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        base_amount_in: u64,
        min_quote_amount_out: u64,
    ) -> Option<Vec<Instruction>> {
        let sell = self.sell_amm_instruction(
            pool,
            amm_global,
            pool_state,
            base_token_program,
            quote_token_program,
            user,
            base_amount_in,
            min_quote_amount_out,
        )?;
        Some(vec![
            create_associated_token_account_idempotent(
                &user,
                &user,
                &pool_state.quote_mint,
                &quote_token_program,
            ),
            sell,
        ])
    }

    /// `collect_coin_creator_fee`. Sweeps the AMM coin-creator vault's
    /// `quote_mint` balance into the coin creator's own quote ATA.
    /// Works for any supported quote mint (wSOL or non-SOL).
    pub fn collect_coin_creator_fee_instruction(
        &self,
        coin_creator: Pubkey,
        quote_mint: Pubkey,
        quote_token_program: Pubkey,
    ) -> Instruction {
        let coin_creator_vault_authority =
            pda::pump_amm::coin_creator_vault_authority(&coin_creator).0;
        let coin_creator_vault_ata = pda::associated_token(
            &coin_creator_vault_authority,
            &quote_token_program,
            &quote_mint,
        )
        .0;
        let coin_creator_token_account =
            pda::associated_token(&coin_creator, &quote_token_program, &quote_mint).0;
        let accounts = amm_client::accounts::CollectCoinCreatorFee {
            quote_mint,
            quote_token_program,
            coin_creator,
            coin_creator_vault_authority,
            coin_creator_vault_ata,
            coin_creator_token_account,
            event_authority: pda::pump_amm::event_authority().0,
            program: PUMP_AMM_PROGRAM_ID,
        };
        Instruction {
            program_id: PUMP_AMM_PROGRAM_ID,
            accounts: accounts.to_account_metas(None),
            data: amm_client::args::CollectCoinCreatorFee.data(),
        }
    }

    /// [`Self::collect_coin_creator_fee_instruction`] with an optional
    /// idempotent ATA create for the coin creator's quote ATA prepended.
    /// `payer` only matters when the ATA create runs.
    pub fn collect_coin_creator_fee_instructions(
        &self,
        payer: Pubkey,
        coin_creator: Pubkey,
        quote_mint: Pubkey,
        quote_token_program: Pubkey,
        create_coin_creator_ata: bool,
    ) -> Vec<Instruction> {
        let mut ixs = Vec::with_capacity(2);
        if create_coin_creator_ata {
            ixs.push(create_associated_token_account_idempotent(
                &payer,
                &coin_creator,
                &quote_mint,
                &quote_token_program,
            ));
        }
        ixs.push(self.collect_coin_creator_fee_instruction(
            coin_creator,
            quote_mint,
            quote_token_program,
        ));
        ixs
    }

    /// The pool's own address from its stored seeds (`create_pool`).
    fn pool_address(pool_state: &Pool) -> Pubkey {
        pda::pump_amm::pool(
            pool_state.index,
            &pool_state.creator,
            &pool_state.base_mint,
            &pool_state.quote_mint,
        )
        .0
    }

    /// `pump_amm` v2 trades share one 17-account set (`TradeV2`): no fee
    /// recipients, no creator vault. The protocol fee (less its buyback
    /// slice) and the coin-creator fee stay in the pool's quote vault until
    /// `sweep_*_fee` pays them out; the buyback slice is paid in the trade to
    /// `buyback_fee_recipient`'s quote ATA (index 14), which must already
    /// exist. Any pool but a cashback coin's (a mayhem pool takes no buyback
    /// slice, a non-pump pool pays the flat fees); the quote helpers
    /// (`buy_quote_amm_*`, `sell_quote_amm`) apply.
    fn amm_v2_instruction(
        pool_state: &Pool,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        buyback_fee_recipient: Pubkey,
        data: Vec<u8>,
    ) -> Instruction {
        let ata = |owner: &Pubkey, token_program: &Pubkey, mint: &Pubkey| {
            pda::associated_token(owner, token_program, mint).0
        };
        let accounts = amm_client::accounts::BuyV2 {
            pool: Self::pool_address(pool_state),
            user,
            global_config: pda::pump_amm::global_config().0,
            base_mint: pool_state.base_mint,
            quote_mint: pool_state.quote_mint,
            user_base_token_account: ata(&user, &base_token_program, &pool_state.base_mint),
            user_quote_token_account: ata(&user, &quote_token_program, &pool_state.quote_mint),
            pool_base_token_account: pool_state.pool_base_token_account,
            pool_quote_token_account: pool_state.pool_quote_token_account,
            base_token_program,
            quote_token_program,
            system_program: system_program::ID,
            user_volume_accumulator: pda::pump_amm::user_volume_accumulator(&user).0,
            fee_config: pda::pump_amm::fee_config().0,
            buyback_fee_recipient: ata(
                &buyback_fee_recipient,
                &quote_token_program,
                &pool_state.quote_mint,
            ),
            event_authority: pda::pump_amm::event_authority().0,
            program: PUMP_AMM_PROGRAM_ID,
        };
        Instruction {
            program_id: PUMP_AMM_PROGRAM_ID,
            accounts: accounts.to_account_metas(None),
            data,
        }
    }

    /// `buy_v2`: `base_amount_out` tokens for at most `max_quote_amount_in`.
    /// `buyback_fee_recipient` is a listed `GlobalConfig.buyback_fee_recipients`
    /// wallet (see [`Self::buyback_fee_recipient_from_amm_global`]).
    pub fn buy_amm_v2_instruction(
        &self,
        pool_state: &Pool,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        buyback_fee_recipient: Pubkey,
        base_amount_out: u64,
        max_quote_amount_in: u64,
    ) -> Instruction {
        Self::amm_v2_instruction(
            pool_state,
            base_token_program,
            quote_token_program,
            user,
            buyback_fee_recipient,
            amm_client::args::BuyV2 {
                base_amount_out,
                max_quote_amount_in,
            }
            .data(),
        )
    }

    /// `buy_exact_quote_in_v2`: spend `spendable_quote_in` for at least
    /// `min_base_amount_out`. Accounts as [`Self::buy_amm_v2_instruction`].
    pub fn buy_exact_quote_in_amm_v2_instruction(
        &self,
        pool_state: &Pool,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        buyback_fee_recipient: Pubkey,
        spendable_quote_in: u64,
        min_base_amount_out: u64,
    ) -> Instruction {
        Self::amm_v2_instruction(
            pool_state,
            base_token_program,
            quote_token_program,
            user,
            buyback_fee_recipient,
            amm_client::args::BuyExactQuoteInV2 {
                spendable_quote_in,
                min_base_amount_out,
            }
            .data(),
        )
    }

    /// `sell_v2`: `base_amount_in` tokens for at least `min_quote_amount_out`.
    /// Accounts as [`Self::buy_amm_v2_instruction`].
    pub fn sell_amm_v2_instruction(
        &self,
        pool_state: &Pool,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        buyback_fee_recipient: Pubkey,
        base_amount_in: u64,
        min_quote_amount_out: u64,
    ) -> Instruction {
        Self::amm_v2_instruction(
            pool_state,
            base_token_program,
            quote_token_program,
            user,
            buyback_fee_recipient,
            amm_client::args::SellV2 {
                base_amount_in,
                min_quote_amount_out,
            }
            .data(),
        )
    }

    /// [`Self::buy_amm_v2_instruction`] plus idempotent user base ATA create.
    pub fn buy_amm_v2_instructions(
        &self,
        pool_state: &Pool,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        buyback_fee_recipient: Pubkey,
        base_amount_out: u64,
        max_quote_amount_in: u64,
    ) -> Vec<Instruction> {
        vec![
            create_associated_token_account_idempotent(
                &user,
                &user,
                &pool_state.base_mint,
                &base_token_program,
            ),
            self.buy_amm_v2_instruction(
                pool_state,
                base_token_program,
                quote_token_program,
                user,
                buyback_fee_recipient,
                base_amount_out,
                max_quote_amount_in,
            ),
        ]
    }

    /// [`Self::sell_amm_v2_instruction`] plus idempotent user quote ATA create.
    pub fn sell_amm_v2_instructions(
        &self,
        pool_state: &Pool,
        base_token_program: Pubkey,
        quote_token_program: Pubkey,
        user: Pubkey,
        buyback_fee_recipient: Pubkey,
        base_amount_in: u64,
        min_quote_amount_out: u64,
    ) -> Vec<Instruction> {
        vec![
            create_associated_token_account_idempotent(
                &user,
                &user,
                &pool_state.quote_mint,
                &quote_token_program,
            ),
            self.sell_amm_v2_instruction(
                pool_state,
                base_token_program,
                quote_token_program,
                user,
                buyback_fee_recipient,
                base_amount_in,
                min_quote_amount_out,
            ),
        ]
    }

    /// `sweep_creator_fee` (permissionless): pays `Pool.creator_fees` from the
    /// pool's quote vault into the coin-creator vault authority's quote ATA
    /// (`creator_vault` PDA of `pool.coin_creator`, the same account
    /// `collect_coin_creator_fee` drains). `payer` funds the realloc and any
    /// missing ATA. The programs refuse `admin_cto_pool`, fee-sharing setup and
    /// pump-fees `update_fee_shares(_v2)` while this bucket holds fees, so
    /// prepend it in the same transaction on a graduated coin with a v2 trade.
    pub fn sweep_pool_creator_fee_instruction(
        &self,
        payer: Pubkey,
        pool_state: &Pool,
        quote_token_program: Pubkey,
    ) -> Instruction {
        let pool = Self::pool_address(pool_state);
        let recipient = pda::pump_amm::coin_creator_vault_authority(&pool_state.coin_creator).0;
        let accounts = amm_client::accounts::SweepCreatorFee {
            payer,
            global_config: pda::pump_amm::global_config().0,
            pool,
            quote_mint: pool_state.quote_mint,
            quote_token_program,
            pool_quote_token_account: pool_state.pool_quote_token_account,
            recipient,
            recipient_token_account: pda::associated_token(
                &recipient,
                &quote_token_program,
                &pool_state.quote_mint,
            )
            .0,
            system_program: system_program::ID,
            associated_token_program: constants::SPL_ATA_PROGRAM_ID,
            event_authority: pda::pump_amm::event_authority().0,
            program: PUMP_AMM_PROGRAM_ID,
        };
        Instruction {
            program_id: PUMP_AMM_PROGRAM_ID,
            accounts: accounts.to_account_metas(None),
            data: amm_client::args::SweepCreatorFee.data(),
        }
    }

    pub fn transfer_creator_fees_to_pump_v2_instruction(
        &self,
        payer: Pubkey,
        coin_creator: Pubkey,
        quote_mint: Pubkey,
        token_program: Pubkey,
    ) -> Instruction {
        let coin_creator_vault_authority =
            pda::pump_amm::coin_creator_vault_authority(&coin_creator).0;
        let coin_creator_vault_ata =
            pda::associated_token(&coin_creator_vault_authority, &token_program, &quote_mint).0;
        let pump_creator_vault = pda::pump::creator_vault(&coin_creator).0;
        let pump_creator_vault_ata =
            pda::associated_token(&pump_creator_vault, &token_program, &quote_mint).0;
        let accounts = amm_client::accounts::TransferCreatorFeesToPumpV2 {
            payer,
            quote_mint,
            token_program,
            system_program: system_program::ID,
            associated_token_program: constants::SPL_ATA_PROGRAM_ID,
            coin_creator,
            coin_creator_vault_authority,
            coin_creator_vault_ata,
            pump_creator_vault,
            pump_creator_vault_ata,
            event_authority: pda::pump_amm::event_authority().0,
            program: PUMP_AMM_PROGRAM_ID,
        };
        Instruction {
            program_id: PUMP_AMM_PROGRAM_ID,
            accounts: accounts.to_account_metas(None),
            data: amm_client::args::TransferCreatorFeesToPumpV2.data(),
        }
    }
}
