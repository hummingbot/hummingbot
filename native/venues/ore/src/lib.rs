//! ORE mining for Condor Agents (INV-654): the program
//! `oreV3EG1i9BEgiAJ8b177Z2S2rMarzak4NMv1kULvWv` (ORE v4). Account bytes and
//! parameters in, instructions and what a miner is owed out; no I/O.
//!
//! A round is a 5×5 board of 25 squares. A miner deploys SOL on squares; when
//! the round ends, one square wins. Since v4 no SOL moves between miners: each
//! miner's SOL comes back less Ore's fees (1% on every square, and 10% of the
//! rest on a losing square), and the winning square's miners share the
//! round's ORE (split by SOL, or all to one miner drawn by SOL) and, when it
//! hits, the motherlode. A miner checkpoints a round once it ended and was
//! reset (its entropy is set) before it deploys in a later round, and claims
//! its ORE (and any SOL the checkpoint kept) apart.
//!
//! **Ported from `ore-api` 3.8.25** (regolith-labs/ore, commit
//! `b59c13379d92ae13d3420f1acb6df214c86d2ead`, `api/`), under the Apache
//! License 2.0 (`vendor/LICENSE-ore-apache-2.0`; the repository's `NOTICE`):
//! the constants of `consts.rs`, the account layouts of `state/*.rs`, the
//! builders `deploy`, `checkpoint`, `claim_sol` and `claim_ore` of `sdk.rs`,
//! and what `program/src/checkpoint.rs` and `Miner::claim_ore` and
//! `Miner::update_rewards` compute. Condor's changes: the crate does not
//! depend on `ore-api`, `steel` or `entropy-api` (they bring another Solana
//! line), so the `#[repr(C)]` Pod structs are read field by field from their
//! offsets, and each reader refuses an account of another size or
//! discriminator; the entropy var is the program's constant `VAR_ADDRESS`;
//! a deploy's authority is always its signer (no automation), and the squares
//! are given as indexes, not 25 booleans. Steel's discriminators are one
//! byte: an instruction's first byte, an account's first byte then seven
//! zeros. Checked against mainnet on 2026-10-28 (round 456,694, slot
//! 462,738,831; `tests/fixtures`).

use condor_tx_core::{token, AccountMeta, Error, Instruction, Pubkey, Result};

/// The program.
pub const PROGRAM_ID: Pubkey =
    Pubkey::from_str_const("oreV3EG1i9BEgiAJ8b177Z2S2rMarzak4NMv1kULvWv");
/// The ORE mint (SPL Token, 11 decimals).
pub const MINT: Pubkey = Pubkey::from_str_const("oreoU2P8bN6jkk3jbaiVxYnG1dCXcYxwhwyK9jSybcp");
/// The board (`["board"]`): the current round.
pub const BOARD: Pubkey = Pubkey::from_str_const("BrcSxdp1nXFzou1YyDnQJcPNBNHgoypZmTsyKBSLLXzi");
/// The config (`["config"]`): the round's length and the fees.
pub const CONFIG: Pubkey = Pubkey::from_str_const("9c9X7aDRAF41faiDs94ELjT19UrGnn72wBW9hPsS4Awy");
/// The treasury (`["treasury"]`): the motherlode and the ORE owed.
pub const TREASURY: Pubkey = Pubkey::from_str_const("45db2FSR4mcXdSVVZbKbwojU6uYDpMyhpEi7cC8nHaWG");
/// The entropy var a round's first deploy moves on (`VAR_ADDRESS`).
pub const VAR: Pubkey = Pubkey::from_str_const("BWCaDY96Xe4WkFq1M7UiCCRcChsJ3p51L5KrGzhxgm2E");
/// The entropy program.
pub const ENTROPY_PROGRAM: Pubkey =
    Pubkey::from_str_const("3jSkUuYBoJzQPMEzTvkDFXCZUBksPamrVhrnHR9igu2X");
/// What `split` names in `Round::top_miner`: the ORE is split by SOL.
pub const SPLIT_ADDRESS: Pubkey =
    Pubkey::from_str_const("SpLiT11111111111111111111111111111111111112");

/// ORE's decimals: 100 billion grams an ORE.
pub const TOKEN_DECIMALS: u8 = 11;
/// The squares of the board.
pub const SQUARES: usize = 25;
/// Lamports a miner's first deploy puts aside to pay a bot that checkpoints
/// it near the round's expiry (`CHECKPOINT_FEE`).
pub const CHECKPOINT_FEE: u64 = 10_000;
/// The basis points of a whole.
const DENOMINATOR_BPS: u64 = 10_000;

/// The instructions a build may contain (`OreInstruction`).
pub const CHECKPOINT: u8 = 2;
pub const CLAIM_SOL: u8 = 3;
pub const CLAIM_ORE: u8 = 4;
pub const DEPLOY: u8 = 6;

/// `[(discriminator, name)]` of every instruction a build may contain.
pub fn instructions() -> Vec<(Vec<u8>, &'static str)> {
    vec![
        (vec![CHECKPOINT], "checkpoint"),
        (vec![CLAIM_SOL], "claim_sol"),
        (vec![CLAIM_ORE], "claim_ore"),
        (vec![DEPLOY], "deploy"),
    ]
}

/// The accounts (`OreAccount`): discriminator byte and size, in bytes.
const AUTOMATION: (u8, usize) = (100, 160);
const CONFIG_ACCOUNT: (u8, usize) = (101, 232);
const MINER: (u8, usize) = (103, 752);
const TREASURY_ACCOUNT: (u8, usize) = (104, 48);
const BOARD_ACCOUNT: (u8, usize) = (105, 40);
const ROUND: (u8, usize) = (109, 952);

/// A miner account's size, for its rent.
pub const MINER_SIZE: usize = MINER.1;

fn pda(seeds: &[&[u8]]) -> Pubkey {
    Pubkey::find_program_address(seeds, &PROGRAM_ID).0
}

/// `authority`'s miner account.
pub fn miner_address(authority: &Pubkey) -> Pubkey {
    pda(&[b"miner", authority.as_ref()])
}

/// `authority`'s automation account (Ore's own repeat of a deploy).
pub fn automation_address(authority: &Pubkey) -> Pubkey {
    pda(&[b"automation", authority.as_ref()])
}

/// Round `id`'s account.
pub fn round_address(id: u64) -> Pubkey {
    pda(&[b"round", &id.to_le_bytes()])
}

/// A reader of a Pod account's fields, little-endian, refusing to read past
/// it.
struct Reader<'a> {
    data: &'a [u8],
    at: usize,
    what: &'static str,
}

impl Reader<'_> {
    fn new<'a>(data: &'a [u8], what: &'static str, account: (u8, usize)) -> Result<Reader<'a>> {
        let (discriminator, size) = account;
        if data.len() != size {
            return Err(Error::new(format!(
                "an ORE {what} is {size} bytes, not {}: the program's layout changed or this is another account",
                data.len()
            )));
        }
        let mut head = [0u8; 8];
        head[0] = discriminator;
        if data.get(..8) != Some(&head[..]) {
            return Err(Error::new(format!(
                "the account is not an ORE {what}: its discriminator is not {head:?}"
            )));
        }
        Ok(Reader { data, at: 8, what })
    }

    fn bytes<const N: usize>(&mut self) -> Result<[u8; N]> {
        let end = self.at + N;
        let slice = self
            .data
            .get(self.at..end)
            .ok_or_else(|| Error::new(format!("an ORE {} ends before byte {end}", self.what)))?;
        self.at = end;
        let mut out = [0u8; N];
        out.copy_from_slice(slice);
        Ok(out)
    }

    fn u64(&mut self) -> Result<u64> {
        Ok(u64::from_le_bytes(self.bytes::<8>()?))
    }

    fn i64(&mut self) -> Result<i64> {
        Ok(i64::from_le_bytes(self.bytes::<8>()?))
    }

    fn i128(&mut self) -> Result<i128> {
        Ok(i128::from_le_bytes(self.bytes::<16>()?))
    }

    fn key(&mut self) -> Result<Pubkey> {
        Ok(Pubkey::new_from_array(self.bytes::<32>()?))
    }

    fn squares(&mut self) -> Result<[u64; SQUARES]> {
        let mut out = [0u64; SQUARES];
        for slot in out.iter_mut() {
            *slot = self.u64()?;
        }
        Ok(out)
    }
}

/// The board: the current round and its slots.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Board {
    pub round_id: u64,
    /// The slot the round started mining at.
    pub start_slot: u64,
    /// The slot it stops taking deploys at; `u64::MAX` while it waits for
    /// its first deploy.
    pub end_slot: u64,
    /// The moving average of what an ORE cost to mine, in lamports.
    pub production_cost_ema: u64,
}

impl Board {
    /// Whether the round takes a deploy at `slot`.
    pub fn open_at(&self, slot: u64) -> bool {
        slot >= self.start_slot && slot < self.end_slot
    }
}

pub fn read_board(data: &[u8]) -> Result<Board> {
    let mut r = Reader::new(data, "board", BOARD_ACCOUNT)?;
    Ok(Board {
        round_id: r.u64()?,
        start_slot: r.u64()?,
        end_slot: r.u64()?,
        production_cost_ema: r.u64()?,
    })
}

/// The config: the fee rates (bps) and a round's slots.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Config {
    pub admin_fee_bps: u64,
    pub protocol_fee_bps: u64,
    pub intermission_slots: u64,
    pub round_slots: u64,
}

pub fn read_config(data: &[u8]) -> Result<Config> {
    let mut r = Reader::new(data, "config", CONFIG_ACCOUNT)?;
    let _admin = r.key()?;
    let _admin_fee_collector = r.key()?;
    let admin_fee_bps = r.u64()?;
    let _protocol = r.key()?;
    let _protocol_fee_collector = r.key()?;
    let protocol_fee_bps = r.u64()?;
    let intermission_slots = r.u64()?;
    let round_slots = r.u64()?;
    Ok(Config {
        admin_fee_bps,
        protocol_fee_bps,
        intermission_slots,
        round_slots,
    })
}

/// The treasury: the motherlode and what the miners are owed of ORE.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Treasury {
    /// The motherlode, in grams.
    pub motherlode: u64,
    /// `miner_rewards_factor`: Steel's `Numeric`, an I80F48's bits.
    pub rewards_factor: i128,
    pub total_refined: u64,
    pub total_unclaimed: u64,
}

pub fn read_treasury(data: &[u8]) -> Result<Treasury> {
    let mut r = Reader::new(data, "treasury", TREASURY_ACCOUNT)?;
    Ok(Treasury {
        motherlode: r.u64()?,
        rewards_factor: r.i128()?,
        total_refined: r.u64()?,
        total_unclaimed: r.u64()?,
    })
}

/// One round.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Round {
    pub id: u64,
    /// Lamports deployed on each square.
    pub deployed: [u64; SQUARES],
    /// The miners on each square.
    pub count: [u64; SQUARES],
    /// The round's entropy: zero until it is reset.
    pub slot_hash: [u8; 32],
    /// The slot after which the round's account may be closed and its
    /// rewards are forfeit.
    pub expires_at: u64,
    /// The motherlode this round paid, in grams (0 when it did not hit).
    pub motherlode: u64,
    /// The ORE the round mints for its winners, in grams (on square 0).
    pub rewards: [u64; SQUARES],
    pub total_vaulted: u64,
    pub total_returned_sol: u64,
    pub total_miners: u64,
    /// The miner who won the ORE, [`SPLIT_ADDRESS`] when it is split, the
    /// default key before the reset found one.
    pub top_miner: Pubkey,
}

pub fn read_round(data: &[u8]) -> Result<Round> {
    let mut r = Reader::new(data, "round", ROUND)?;
    let id = r.u64()?;
    let deployed = r.squares()?;
    let _mass = r.squares()?;
    let count = r.squares()?;
    let slot_hash = r.bytes::<32>()?;
    let expires_at = r.u64()?;
    let motherlode = r.u64()?;
    let _rent_payer = r.key()?;
    let rewards = r.squares()?;
    Ok(Round {
        id,
        deployed,
        count,
        slot_hash,
        expires_at,
        motherlode,
        rewards,
        total_vaulted: r.u64()?,
        total_returned_sol: r.u64()?,
        total_miners: r.u64()?,
        top_miner: r.key()?,
    })
}

impl Round {
    /// The round's random number once it was reset (`Round::rng`): None
    /// while its entropy is not set, or when the reset found none (every
    /// miner is refunded then).
    pub fn rng(&self) -> Option<u64> {
        if self.slot_hash == [0; 32] || self.slot_hash == [u8::MAX; 32] {
            return None;
        }
        let mut r = 0u64;
        for chunk in self.slot_hash.chunks_exact(8) {
            let mut word = [0u8; 8];
            word.copy_from_slice(chunk);
            r ^= u64::from_le_bytes(word);
        }
        Some(r)
    }

    /// Whether the round was reset: its entropy is set (a checkpoint of it
    /// does its work).
    pub fn settled(&self) -> bool {
        self.slot_hash != [0; 32]
    }

    /// The winning square, 0 to 24, once the round has its number.
    pub fn winning_square(&self) -> Option<usize> {
        self.rng().map(|r| (r % SQUARES as u64) as usize)
    }

    pub fn total_deployed(&self) -> u64 {
        self.deployed.iter().sum()
    }

    /// The ORE the round's winners share, in grams.
    pub fn top_miner_reward(&self) -> u64 {
        self.rewards.iter().sum()
    }

    fn top_miner_sample(&self, rng: u64, square: usize) -> u64 {
        match self.deployed.get(square) {
            Some(&d) if d > 0 => rng.reverse_bits() % d,
            _ => 0,
        }
    }
}

/// A miner account.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Miner {
    pub authority: Pubkey,
    /// Whether a checkpoint sends the SOL straight to the authority.
    pub auto_return: bool,
    /// The last round it checkpointed.
    pub checkpoint_id: u64,
    pub checkpoint_fee: u64,
    /// Lamports it deployed on each square in [`Miner::round_id`].
    pub deployed: [u64; SQUARES],
    /// The SOL deployed on each square before this miner's deploy there.
    pub cumulative: [u64; SQUARES],
    /// The last round it deployed in.
    pub round_id: u64,
    pub rewards_factor: i128,
    /// Lamports it may claim.
    pub rewards_sol: u64,
    /// Grams of refined ORE (no fee to claim).
    pub refined_ore: u64,
    /// Grams of ORE it mined (10% refining fee to claim).
    pub rewards_ore: u64,
    pub lifetime_rewards_ore: u64,
    pub lifetime_deployed: u64,
    pub lifetime_rewards_sol: u64,
}

pub fn read_miner(data: &[u8]) -> Result<Miner> {
    let mut r = Reader::new(data, "miner", MINER)?;
    let authority = r.key()?;
    let auto_return = r.u64()? > 0;
    let checkpoint_id = r.u64()?;
    let checkpoint_fee = r.u64()?;
    let deployed = r.squares()?;
    let _mass = r.squares()?;
    let cumulative = r.squares()?;
    let round_id = r.u64()?;
    let rewards_factor = r.i128()?;
    let rewards_sol = r.u64()?;
    let refined_ore = r.u64()?;
    let rewards_ore = r.u64()?;
    let _last_claim_ore_at = r.i64()?;
    let _last_claim_sol_at = r.i64()?;
    Ok(Miner {
        authority,
        auto_return,
        checkpoint_id,
        checkpoint_fee,
        deployed,
        cumulative,
        round_id,
        rewards_factor,
        rewards_sol,
        refined_ore,
        rewards_ore,
        lifetime_rewards_ore: r.u64()?,
        lifetime_deployed: r.u64()?,
        lifetime_rewards_sol: r.u64()?,
    })
}

/// Whether an account's bytes are an automation (a deploy of its authority
/// is then the automation's own amount and squares, not the one asked).
pub fn is_automation(data: &[u8]) -> bool {
    Reader::new(data, "automation", AUTOMATION).is_ok()
}

impl Miner {
    /// Whether its last round is not checkpointed yet: a deploy in a later
    /// round needs that checkpoint first.
    pub fn needs_checkpoint(&self) -> bool {
        self.checkpoint_id != self.round_id
    }

    /// The lamports it deployed in [`Miner::round_id`].
    pub fn total_deployed(&self) -> u64 {
        self.deployed.iter().sum()
    }
}

/// What a miner may claim now (`Miner::update_rewards`, then
/// `Miner::claim_ore` of the whole).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Owed {
    /// Lamports `claim_sol` pays.
    pub sol: u64,
    /// Grams of refined ORE, with what the treasury's factor added since
    /// the miner's last update.
    pub refined_ore: u64,
    /// Grams of ORE mined, before the refining fee.
    pub unrefined_ore: u64,
    /// Grams the claim keeps back: 10% of the unrefined ORE (at least 1).
    pub refining_fee: u64,
    /// Grams `claim_ore` pays.
    pub ore: u64,
}

pub fn owed(miner: &Miner, treasury: &Treasury, checkpoint: Option<&Outcome>) -> Result<Owed> {
    let overflow = || Error::new("the miner's ORE overflows");
    // A checkpoint updates the refined ORE on the grams mined before it
    // (`update_rewards`), then adds what the round gave; a claim's own update
    // then adds nothing more.
    let mut refined = miner.refined_ore;
    if treasury.rewards_factor > miner.rewards_factor {
        // Numeric × Numeric::from_u64(rewards_ore), floored: the I80F48 bits
        // of the factor's growth times the grams, over 2^48.
        let growth = treasury.rewards_factor - miner.rewards_factor;
        let product = growth
            .checked_mul(i128::from(miner.rewards_ore))
            .ok_or_else(overflow)?;
        let added = u64::try_from(product >> 48).map_err(|_| overflow())?;
        refined = refined.checked_add(added).ok_or_else(overflow)?;
    }
    let (won_ore, kept_sol) = match checkpoint {
        Some(o) => (o.ore, if miner.auto_return { 0 } else { o.returned_sol }),
        None => (0, 0),
    };
    let unrefined = miner
        .rewards_ore
        .checked_add(won_ore)
        .ok_or_else(overflow)?;
    let unclaimed = treasury
        .total_unclaimed
        .checked_add(won_ore)
        .ok_or_else(overflow)?;
    // `Miner::claim_ore`: 10% of the mined ORE (at least 1) while the
    // treasury owes ORE to other miners after this claim.
    let refining_fee = if unrefined > 0 && unclaimed.saturating_sub(unrefined) > 0 {
        (unrefined / 10).max(1)
    } else {
        0
    };
    Ok(Owed {
        sol: miner
            .rewards_sol
            .checked_add(kept_sol)
            .ok_or_else(overflow)?,
        refined_ore: refined,
        unrefined_ore: unrefined,
        refining_fee,
        ore: refined + unrefined - refining_fee,
    })
}

/// What a checkpoint of the miner's last round gives (`process_checkpoint`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Outcome {
    pub round_id: u64,
    /// The winning square, 0 to 24; None when the round had no number and
    /// every miner is refunded.
    pub winning_square: Option<usize>,
    /// Lamports the miner deployed in the round.
    pub deployed: u64,
    /// Lamports that come back: its SOL less Ore's fees (all of it on a
    /// refund).
    pub returned_sol: u64,
    /// Grams of ORE it won (its share, the top miner's reward, the
    /// motherlode).
    pub ore: u64,
}

/// What a checkpoint of `round` gives `miner`, its last round; None while
/// the round is not reset yet (a checkpoint then does nothing).
pub fn outcome(miner: &Miner, round: &Round) -> Result<Option<Outcome>> {
    if round.id != miner.round_id {
        return Err(Error::new(format!(
            "the miner's last round is {}, not {}",
            miner.round_id, round.id
        )));
    }
    if !round.settled() {
        return Ok(None);
    }
    let deployed = miner.total_deployed();
    let Some(r) = round.rng() else {
        return Ok(Some(Outcome {
            round_id: round.id,
            winning_square: None,
            deployed,
            returned_sol: deployed,
            ore: 0,
        }));
    };
    let winning = (r % SQUARES as u64) as usize;
    let mut sol = 0u64;
    let mut ore = 0u64;
    for (i, (&mine, &total)) in miner.deployed.iter().zip(round.deployed.iter()).enumerate() {
        if mine == 0 {
            continue;
        }
        if total < mine || total == 0 {
            return Err(Error::new(format!(
                "round {} holds {total} lamports on square {i}, less than the miner's {mine}",
                round.id
            )));
        }
        let admin = (total / 100).max(1);
        let returned = if i == winning {
            total.saturating_sub(admin)
        } else {
            let protocol = (total.saturating_sub(admin) / 10).max(1);
            total.saturating_sub(admin + protocol)
        };
        sol += share(mine, returned, total);
        if i != winning {
            continue;
        }
        let cumulative = miner.cumulative.get(i).copied().unwrap_or(0);
        if round.top_miner == SPLIT_ADDRESS {
            ore += share(mine, round.top_miner_reward(), total);
        } else {
            let sample = round.top_miner_sample(r, i);
            if round.top_miner == miner.authority
                || (sample >= cumulative && sample < cumulative + mine)
            {
                ore += round.top_miner_reward();
            }
        }
        if round.motherlode > 0 {
            ore += share(mine, round.motherlode, total);
        }
    }
    Ok(Some(Outcome {
        round_id: round.id,
        winning_square: Some(winning),
        deployed,
        returned_sol: sol,
        ore,
    }))
}

fn share(part: u64, of: u64, total: u64) -> u64 {
    (u128::from(part) * u128::from(of) / u128::from(total)) as u64
}

/// The mask of `squares` (indexes 0 to 24, each once).
pub fn mask(squares: &[u8]) -> Result<u32> {
    if squares.is_empty() {
        return Err(Error::new("a deploy names at least one square"));
    }
    let mut out = 0u32;
    for &s in squares {
        if usize::from(s) >= SQUARES {
            return Err(Error::new(format!(
                "square {s} is not on the board (0 to 24)"
            )));
        }
        if out & (1 << s) != 0 {
            return Err(Error::new(format!("square {s} is named twice")));
        }
        out |= 1 << s;
    }
    Ok(out)
}

/// Deploy `amount` lamports on each square of `mask` in round `round_id`,
/// from `signer` (its own miner; opened, and its rent and the checkpoint fee
/// paid, at its first deploy). `sdk::deploy` with the signer as authority.
pub fn deploy(signer: &Pubkey, round_id: u64, amount: u64, mask: u32) -> Result<Instruction> {
    if amount == 0 {
        return Err(Error::new("a deploy puts a positive amount on each square"));
    }
    if mask == 0 || mask >> SQUARES != 0 {
        return Err(Error::new(format!(
            "the squares' mask {mask:#x} names no square or one off the board"
        )));
    }
    let mut data = vec![DEPLOY];
    data.extend_from_slice(&amount.to_le_bytes());
    data.extend_from_slice(&mask.to_le_bytes());
    Ok(Instruction {
        program_id: PROGRAM_ID,
        accounts: vec![
            AccountMeta::new(*signer, true),
            AccountMeta::new(*signer, false),
            AccountMeta::new(automation_address(signer), false),
            AccountMeta::new(BOARD, false),
            AccountMeta::new(CONFIG, false),
            AccountMeta::new(miner_address(signer), false),
            AccountMeta::new(round_address(round_id), false),
            AccountMeta::new(TREASURY, false),
            AccountMeta::new_readonly(condor_tx_core::system::program_id(), false),
            AccountMeta::new_readonly(PROGRAM_ID, false),
            AccountMeta::new(VAR, false),
            AccountMeta::new_readonly(ENTROPY_PROGRAM, false),
        ],
        data,
    })
}

/// Checkpoint `signer`'s miner on round `round_id`, its last round
/// (`sdk::checkpoint` with the signer as authority).
pub fn checkpoint(signer: &Pubkey, round_id: u64) -> Instruction {
    Instruction {
        program_id: PROGRAM_ID,
        accounts: vec![
            AccountMeta::new(*signer, true),
            AccountMeta::new(*signer, false),
            AccountMeta::new(automation_address(signer), false),
            AccountMeta::new(BOARD, false),
            AccountMeta::new(miner_address(signer), false),
            AccountMeta::new(round_address(round_id), false),
            AccountMeta::new(TREASURY, false),
            AccountMeta::new_readonly(condor_tx_core::system::program_id(), false),
        ],
        data: vec![CHECKPOINT],
    }
}

/// Claim `signer`'s SOL kept by its miner (`sdk::claim_sol`).
pub fn claim_sol(signer: &Pubkey) -> Instruction {
    Instruction {
        program_id: PROGRAM_ID,
        accounts: vec![
            AccountMeta::new(*signer, true),
            AccountMeta::new(BOARD, false),
            AccountMeta::new(miner_address(signer), false),
            AccountMeta::new_readonly(condor_tx_core::system::program_id(), false),
            AccountMeta::new_readonly(PROGRAM_ID, false),
        ],
        data: vec![CLAIM_SOL],
    }
}

/// Claim all of `signer`'s ORE into its associated ORE account, which the
/// program opens when it does not exist (`sdk::claim_ore` at 10,000 bps).
pub fn claim_ore(signer: &Pubkey) -> Result<Instruction> {
    let program = token::token_program();
    let mut data = vec![CLAIM_ORE];
    data.extend_from_slice(&DENOMINATOR_BPS.to_le_bytes());
    Ok(Instruction {
        program_id: PROGRAM_ID,
        accounts: vec![
            AccountMeta::new(*signer, true),
            AccountMeta::new(BOARD, false),
            AccountMeta::new(miner_address(signer), false),
            AccountMeta::new(MINT, false),
            AccountMeta::new(token::ata(signer, &MINT, &program)?, false),
            AccountMeta::new(TREASURY, false),
            AccountMeta::new(token::ata(&TREASURY, &MINT, &program)?, false),
            AccountMeta::new_readonly(condor_tx_core::system::program_id(), false),
            AccountMeta::new_readonly(program, false),
            AccountMeta::new_readonly(token::ata_program(), false),
            AccountMeta::new_readonly(PROGRAM_ID, false),
        ],
        data,
    })
}

#[cfg(test)]
mod tests;
