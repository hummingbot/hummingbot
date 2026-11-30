// Vendored from pump-rust-client 0.2.0 (crates.io), src/sdk/pump_legacy.rs, MIT (see LICENSE-pump).
// Condor: `crate::` paths are `crate::client::`.

use anchor_lang::solana_program::{
    instruction::{AccountMeta, Instruction},
    pubkey::Pubkey,
};
use anchor_lang::system_program;
use anchor_lang::{InstructionData, ToAccountMetas};

use crate::client::{constants, pda, pump::client, pump::types::OptionBool};

use super::PumpSdk;

#[allow(deprecated)]
impl PumpSdk {
    /// Legacy create (SPL Token + Metaplex); prefer [`Self::create_v2_instruction`].
    #[deprecated(note = "Use create_v2_instruction instead")]
    pub fn create_instruction(
        &self,
        mint: Pubkey,
        user: Pubkey,
        name: impl Into<String>,
        symbol: impl Into<String>,
        uri: impl Into<String>,
        creator: Pubkey,
    ) -> Instruction {
        let token_program = constants::SPL_TOKEN_PROGRAM_ID;
        let bonding_curve = pda::pump::bonding_curve(&mint).0;
        let accounts = client::accounts::Create {
            mint,
            mint_authority: pda::pump::mint_authority().0,
            bonding_curve,
            associated_bonding_curve: pda::associated_token(&bonding_curve, &token_program, &mint)
                .0,
            global: pda::pump::global().0,
            mpl_token_metadata: constants::MPL_TOKEN_METADATA_PROGRAM_ID,
            metadata: pda::pump::metadata(&mint).0,
            user,
            system_program: system_program::ID,
            token_program,
            associated_token_program: constants::SPL_ATA_PROGRAM_ID,
            rent: Pubkey::from_str_const("SysvarRent111111111111111111111111111111111"),
            event_authority: pda::pump::event_authority().0,
            program: crate::client::pump::ID,
        };
        let args = client::args::Create {
            name: name.into(),
            symbol: symbol.into(),
            uri: uri.into(),
            creator,
        };
        Instruction {
            program_id: crate::client::pump::ID,
            accounts: accounts.to_account_metas(None),
            data: args.data(),
        }
    }

    /// Legacy bonding-curve buy; prefer [`Self::buy_v2_instruction`]. Appends `bonding_curve_v2`, `buyback_fee_recipient`.
    #[deprecated(note = "Use buy_v2_instruction instead")]
    pub fn buy_instruction(
        &self,
        mint: Pubkey,
        user: Pubkey,
        creator: Pubkey,
        fee_recipient: Pubkey,
        buyback_fee_recipient: Pubkey,
        amount: u64,
        max_sol_cost: u64,
        token_program: Pubkey,
    ) -> Instruction {
        let bonding_curve = pda::pump::bonding_curve(&mint).0;
        let accounts = client::accounts::Buy {
            global: pda::pump::global().0,
            fee_recipient,
            mint,
            bonding_curve,
            associated_bonding_curve: pda::associated_token(&bonding_curve, &token_program, &mint)
                .0,
            associated_user: pda::associated_token(&user, &token_program, &mint).0,
            user,
            system_program: system_program::ID,
            token_program,
            creator_vault: pda::pump::creator_vault(&creator).0,
            event_authority: pda::pump::event_authority().0,
            program: crate::client::pump::ID,
            global_volume_accumulator: pda::pump::global_volume_accumulator().0,
            user_volume_accumulator: pda::pump::user_volume_accumulator(&user).0,
            fee_config: pda::pump::fee_config().0,
            fee_program: constants::FEE_PROGRAM_ID,
        };
        let args = client::args::Buy {
            amount,
            max_sol_cost,
            track_volume: OptionBool(true),
            // INV-1060 (SEC-021.4): never a partial fill. This instruction has
            // no minimum-out argument: an exact-in buy passes its quote's
            // `min_out` as `amount`, so a partial fill could land far below
            // that minimum. A buy the curve cannot fill whole fails instead
            // (a buy of a curve's last tokens too).
            partial_fill: OptionBool(false),
        };
        let mut metas = accounts.to_account_metas(None);
        metas.push(AccountMeta::new_readonly(
            pda::pump::bonding_curve_v2(&mint).0,
            false,
        ));
        metas.push(AccountMeta::new(buyback_fee_recipient, false));
        Instruction {
            program_id: crate::client::pump::ID,
            accounts: metas,
            data: args.data(),
        }
    }

    /// Legacy sell; prefer [`Self::sell_v2_instruction`]. Appends UVA, `bonding_curve_v2`.
    #[deprecated(note = "Use sell_v2_instruction instead")]
    pub fn sell_instruction(
        &self,
        mint: Pubkey,
        user: Pubkey,
        creator: Pubkey,
        fee_recipient: Pubkey,
        buyback_fee_recipient: Pubkey,
        amount: u64,
        min_sol_output: u64,
        token_program: Pubkey,
        is_cashback_coin: bool,
    ) -> Instruction {
        let bonding_curve = pda::pump::bonding_curve(&mint).0;
        let accounts = client::accounts::Sell {
            global: pda::pump::global().0,
            fee_recipient,
            mint,
            bonding_curve,
            associated_bonding_curve: pda::associated_token(&bonding_curve, &token_program, &mint)
                .0,
            associated_user: pda::associated_token(&user, &token_program, &mint).0,
            user,
            system_program: system_program::ID,
            creator_vault: pda::pump::creator_vault(&creator).0,
            token_program,
            event_authority: pda::pump::event_authority().0,
            program: crate::client::pump::ID,
            fee_config: pda::pump::fee_config().0,
            fee_program: constants::FEE_PROGRAM_ID,
        };
        let args = client::args::Sell {
            amount,
            min_sol_output,
        };
        let mut metas = accounts.to_account_metas(None);
        if is_cashback_coin {
            metas.push(AccountMeta::new(
                pda::pump::user_volume_accumulator(&user).0,
                false,
            ));
        }
        metas.push(AccountMeta::new_readonly(
            pda::pump::bonding_curve_v2(&mint).0,
            false,
        ));
        metas.push(AccountMeta::new(buyback_fee_recipient, false));
        Instruction {
            program_id: crate::client::pump::ID,
            accounts: metas,
            data: args.data(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// INV-1060: the legacy buy's last argument, `partial_fill`, is false.
    /// Its data: the 8-byte discriminator, `amount` and `max_sol_cost` (u64
    /// each), then `track_volume` and `partial_fill` (one byte each).
    #[test]
    #[allow(deprecated)]
    fn the_legacy_buy_never_fills_part() {
        let ix = PumpSdk::new().buy_instruction(
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            1_000,
            2_000,
            constants::SPL_TOKEN_PROGRAM_ID,
        );
        assert_eq!(ix.data.len(), 8 + 8 + 8 + 1 + 1);
        assert_eq!(&ix.data[8..16], &1_000u64.to_le_bytes());
        assert_eq!(&ix.data[16..24], &2_000u64.to_le_bytes());
        assert_eq!(ix.data[24], 1, "track_volume");
        assert_eq!(ix.data[25], 0, "partial_fill");
    }
}
