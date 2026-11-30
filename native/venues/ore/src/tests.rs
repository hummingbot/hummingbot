//! The builds against mainnet transactions of the program, and the readers
//! against its accounts, recorded on 2026-10-28 (`tests/fixtures`, slot
//! 462,738,831: protocol accounts only, no person's wallet).

use super::*;

fn key(s: &str) -> Pubkey {
    s.parse().unwrap()
}

fn hex(text: &str) -> Vec<u8> {
    let text = text.trim();
    (0..text.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&text[i..i + 2], 16).unwrap())
        .collect()
}

fn fixture(name: &str) -> Vec<u8> {
    let path = format!("{}/tests/fixtures/{name}.hex", env!("CARGO_MANIFEST_DIR"));
    hex(&std::fs::read_to_string(path).unwrap())
}

fn keys(ix: &Instruction) -> Vec<String> {
    ix.accounts.iter().map(|a| a.pubkey.to_string()).collect()
}

/// A miner of deploys on mainnet (2026-10-28), its accounts as the
/// transactions name them.
const MINER_SIGNER: &str = "SfHYCAKADAaDBMKszx19sfqRxfqD6U1THgHufCFxe5z";

#[test]
fn the_singletons_are_the_programs_pdas() {
    assert_eq!(pda(&[b"board"]), BOARD);
    assert_eq!(pda(&[b"config"]), CONFIG);
    assert_eq!(pda(&[b"treasury"]), TREASURY);
    let var = Pubkey::find_program_address(
        &[b"var", BOARD.as_ref(), &0u64.to_le_bytes()],
        &ENTROPY_PROGRAM,
    )
    .0;
    assert_eq!(var, VAR);
}

#[test]
fn the_pdas_are_the_ones_mainnet_transactions_name() {
    let signer = key(MINER_SIGNER);
    assert_eq!(
        miner_address(&signer).to_string(),
        "99Tci4QvygJReVC1X39xfGf6dkv1ggaXGM3BfQV6o8r7"
    );
    assert_eq!(
        automation_address(&signer).to_string(),
        "BF9xwx6dsTG7wrpd7K6ChSEukDAaUUqQxTeTg1mmxoec"
    );
    assert_eq!(
        round_address(456_683).to_string(),
        "48ZBX4xWaQyhU9YbQvb5yJ59ef7YdudLBtwFJLCzwRAE"
    );
    assert_eq!(
        round_address(456_689).to_string(),
        "HhQNUsxCdwHoHn7MMPiMNRvJ3oX2oCKnttKZvtZJPwyX"
    );
}

/// `3RxxyCghEYwMin2wcwd9yuki3jsGS6G8DJyKPE8sLfSUcPaAuMMzSD4nF1v61SzR46ZZbY41vArdHpAdVbEPdC4g`
/// (slot 462,736,895): a checkpoint of round 456,688, then a deploy of
/// 0.001 SOL on each of 20 squares in round 456,689.
#[test]
fn a_deploy_is_the_one_on_mainnet() {
    let ix = deploy(&key(MINER_SIGNER), 456_689, 1_000_000, 0x01ff_7fc6).unwrap();
    assert_eq!(ix.program_id, PROGRAM_ID);
    assert_eq!(ix.data, hex("0640420f0000000000c67fff01"));
    assert_eq!(
        keys(&ix),
        [
            MINER_SIGNER,
            MINER_SIGNER,
            "BF9xwx6dsTG7wrpd7K6ChSEukDAaUUqQxTeTg1mmxoec",
            "BrcSxdp1nXFzou1YyDnQJcPNBNHgoypZmTsyKBSLLXzi",
            "9c9X7aDRAF41faiDs94ELjT19UrGnn72wBW9hPsS4Awy",
            "99Tci4QvygJReVC1X39xfGf6dkv1ggaXGM3BfQV6o8r7",
            "HhQNUsxCdwHoHn7MMPiMNRvJ3oX2oCKnttKZvtZJPwyX",
            "45db2FSR4mcXdSVVZbKbwojU6uYDpMyhpEi7cC8nHaWG",
            "11111111111111111111111111111111",
            "oreV3EG1i9BEgiAJ8b177Z2S2rMarzak4NMv1kULvWv",
            "BWCaDY96Xe4WkFq1M7UiCCRcChsJ3p51L5KrGzhxgm2E",
            "3jSkUuYBoJzQPMEzTvkDFXCZUBksPamrVhrnHR9igu2X",
        ]
    );
    assert!(ix.accounts[0].is_signer && ix.accounts.iter().skip(1).all(|a| !a.is_signer));
    let squares: Vec<u8> = (0..25).filter(|i| 0x01ff_7fc6u32 & (1 << i) != 0).collect();
    assert_eq!(squares.len(), 20);
    assert_eq!(mask(&squares).unwrap(), 0x01ff_7fc6);
}

#[test]
fn a_checkpoint_is_the_one_on_mainnet() {
    let ix = checkpoint(&key(MINER_SIGNER), 456_688);
    assert_eq!(ix.data, vec![2]);
    assert_eq!(
        keys(&ix),
        [
            MINER_SIGNER,
            MINER_SIGNER,
            "BF9xwx6dsTG7wrpd7K6ChSEukDAaUUqQxTeTg1mmxoec",
            "BrcSxdp1nXFzou1YyDnQJcPNBNHgoypZmTsyKBSLLXzi",
            "99Tci4QvygJReVC1X39xfGf6dkv1ggaXGM3BfQV6o8r7",
            "BHRsG2HUbNBqMh6nVgyAbmxnc4oNb2D65LEK2Azqo6hs",
            "45db2FSR4mcXdSVVZbKbwojU6uYDpMyhpEi7cC8nHaWG",
            "11111111111111111111111111111111",
        ]
    );
}

/// `5b8MPHSifUEmqvZJLPWNt6HHPSPQMRekvZ7GkWfM4kVThLpChJC6cHd5y2yRX9LeiNqiTr5bYk14yrQMZZVx5ksV`.
#[test]
fn a_sol_claim_is_the_one_on_mainnet() {
    let signer = "2tEiQi4hBGUTMfX8GsT76KfeG7wJAeRENax1chmY2awv";
    let ix = claim_sol(&key(signer));
    assert_eq!(ix.data, vec![3]);
    assert_eq!(
        keys(&ix),
        [
            signer,
            "BrcSxdp1nXFzou1YyDnQJcPNBNHgoypZmTsyKBSLLXzi",
            "5CpMJL3wT3DBvhdrtZXb2EtCpp3T3Ws52VM6r7UGxwbg",
            "11111111111111111111111111111111",
            "oreV3EG1i9BEgiAJ8b177Z2S2rMarzak4NMv1kULvWv",
        ]
    );
}

/// `5f1Honr5dPCgv39LVkXwPDn5QK5jfztVwRALPqksgifdPnaXheSccXsHAMdnQLJ18nkQuCod3n1qd9CeUucjPJ6N`:
/// a claim of 387 bps; ours claims all, 10,000.
#[test]
fn an_ore_claim_is_the_one_on_mainnet_for_the_whole() {
    let signer = "5pBjTDa7g192tpKiA6UpdVKKSE1Lkm8YghWcsN93Qytm";
    let ix = claim_ore(&key(signer)).unwrap();
    assert_eq!(ix.data, hex("041027000000000000"));
    assert_eq!(&hex("048301000000000000")[..1], &ix.data[..1]);
    assert_eq!(
        keys(&ix),
        [
            signer,
            "BrcSxdp1nXFzou1YyDnQJcPNBNHgoypZmTsyKBSLLXzi",
            "3b1auHoqKCBEQ7upkFeaM4qmekmriyrjn2k9E8p45U8y",
            "oreoU2P8bN6jkk3jbaiVxYnG1dCXcYxwhwyK9jSybcp",
            "75Dxwc11bBsG8MKk6gdHtyqAEf5U5QkhWLDBBnvpEAaz",
            "45db2FSR4mcXdSVVZbKbwojU6uYDpMyhpEi7cC8nHaWG",
            "GwZS8yBuPPkPgY4uh7eEhHN5EEdpkf7EBZ1za6nuP3wF",
            "11111111111111111111111111111111",
            "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
            "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",
            "oreV3EG1i9BEgiAJ8b177Z2S2rMarzak4NMv1kULvWv",
        ]
    );
}

#[test]
fn the_recorded_accounts_read() {
    let board = read_board(&fixture("board")).unwrap();
    assert_eq!(board.round_id, 456_694);
    assert!(board.end_slot > board.start_slot);
    let config = read_config(&fixture("config")).unwrap();
    assert_eq!(
        config,
        Config {
            admin_fee_bps: 100,
            protocol_fee_bps: 1_000,
            intermission_slots: 60,
            round_slots: 300,
        }
    );
    assert_eq!(board.end_slot - board.start_slot, config.round_slots);
    let treasury = read_treasury(&fixture("treasury")).unwrap();
    assert!(treasury.motherlode > 0 && treasury.total_unclaimed > 0);
    let live = read_round(&fixture("round_live")).unwrap();
    assert_eq!(live.id, 456_694);
    assert!(!live.settled() && live.winning_square().is_none());
    let settled = read_round(&fixture("round_settled")).unwrap();
    assert_eq!(settled.id, 456_693);
    assert!(settled.settled());
    let won = settled.winning_square().unwrap();
    assert!(won < SQUARES);
    assert!(settled.total_deployed() > 0 && settled.total_miners > 0);
    // The reset minted the round's ORE: one ORE on square 0.
    assert_eq!(settled.top_miner_reward(), 100_000_000_000);
}

#[test]
fn a_reader_refuses_another_account() {
    let board = fixture("board");
    assert!(read_round(&board).is_err());
    assert!(read_board(&board[..39]).is_err());
    let mut other = board.clone();
    other[0] = 104;
    let e = read_board(&other).unwrap_err();
    assert!(e.0.contains("discriminator"), "{e}");
    assert!(!is_automation(&board));
}

fn miner_on(round: &Round, square: usize, amount: u64, before: u64) -> Miner {
    let mut deployed = [0u64; SQUARES];
    deployed[square] = amount;
    let mut cumulative = [0u64; SQUARES];
    cumulative[square] = before;
    Miner {
        authority: key(MINER_SIGNER),
        auto_return: true,
        checkpoint_id: round.id - 1,
        checkpoint_fee: CHECKPOINT_FEE,
        deployed,
        cumulative,
        round_id: round.id,
        rewards_factor: 0,
        rewards_sol: 0,
        refined_ore: 0,
        rewards_ore: 0,
        lifetime_rewards_ore: 0,
        lifetime_deployed: amount,
        lifetime_rewards_sol: 0,
    }
}

#[test]
fn a_checkpoint_returns_the_sol_less_the_fees() {
    let round = read_round(&fixture("round_settled")).unwrap();
    let won = round.winning_square().unwrap();
    let lost = (won + 1) % SQUARES;
    // A miner of the whole of a losing square gets 99% of it, less 10% of that.
    let total = round.deployed[lost];
    assert!(total > 0, "the recorded round has SOL on square {lost}");
    let miner = miner_on(&round, lost, total, 0);
    let got = outcome(&miner, &round).unwrap().unwrap();
    let admin = (total / 100).max(1);
    let protocol = ((total - admin) / 10).max(1);
    assert_eq!(got.returned_sol, total - admin - protocol);
    assert_eq!(got.ore, 0);
    assert_eq!(got.winning_square, Some(won));
    // The whole of the winning square: 99% back, and all its ORE.
    let total = round.deployed[won];
    let miner = miner_on(&round, won, total, 0);
    let got = outcome(&miner, &round).unwrap().unwrap();
    assert_eq!(got.returned_sol, total - (total / 100).max(1));
    assert_eq!(got.ore, round.top_miner_reward() + round.motherlode);
}

#[test]
fn a_round_not_reset_gives_nothing_yet_and_another_round_is_refused() {
    let live = read_round(&fixture("round_live")).unwrap();
    let miner = miner_on(&live, 3, 1_000, 0);
    assert_eq!(outcome(&miner, &live).unwrap(), None);
    let settled = read_round(&fixture("round_settled")).unwrap();
    assert!(outcome(&miner, &settled).is_err());
    assert!(miner.needs_checkpoint());
}

#[test]
fn what_a_miner_is_owed_takes_the_refining_fee_off_the_mined_ore() {
    let treasury = Treasury {
        motherlode: 0,
        rewards_factor: 3 << 47, // 1.5
        total_refined: 0,
        total_unclaimed: 1_000,
    };
    let round = read_round(&fixture("round_settled")).unwrap();
    let mut miner = miner_on(&round, 0, 1, 0);
    miner.rewards_factor = 1 << 48; // 1.0
    miner.rewards_ore = 200;
    miner.refined_ore = 7;
    miner.rewards_sol = 42;
    let o = owed(&miner, &treasury, None).unwrap();
    // 0.5 × 200 refined since the last update, and 10% of 200 kept back.
    assert_eq!(o.refined_ore, 107);
    assert_eq!(o.refining_fee, 20);
    assert_eq!(o.ore, 107 + 200 - 20);
    assert_eq!(o.sol, 42);
    miner.rewards_ore = 0;
    assert_eq!(owed(&miner, &treasury, None).unwrap().refining_fee, 0);
    // A checkpoint's ORE joins the mined ORE; a miner with no auto return
    // keeps its SOL to claim.
    let won = Outcome {
        round_id: round.id,
        winning_square: Some(0),
        deployed: 1,
        returned_sol: 99,
        ore: 50,
    };
    miner.auto_return = false;
    let o = owed(&miner, &treasury, Some(&won)).unwrap();
    assert_eq!((o.unrefined_ore, o.refining_fee, o.sol), (50, 5, 42 + 99));
}

#[test]
fn a_mask_names_squares_on_the_board_once() {
    assert_eq!(mask(&[0, 12, 24]).unwrap(), 1 | 4096 | (1 << 24));
    assert!(mask(&[]).is_err());
    assert!(mask(&[25]).is_err());
    assert!(mask(&[3, 3]).is_err());
    assert!(deploy(&key(MINER_SIGNER), 1, 0, 1).is_err());
    assert!(deploy(&key(MINER_SIGNER), 1, 1, 1 << 25).is_err());
}

#[test]
fn the_declared_instructions_are_the_ones_built() {
    let names: Vec<_> = instructions().into_iter().map(|(_, n)| n).collect();
    assert_eq!(names, ["checkpoint", "claim_sol", "claim_ore", "deploy"]);
}
