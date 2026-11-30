//! ORE mining for Python (INV-654): `condor_venue_ore` behind `guard`,
//! account bytes in, instructions (as [`Ix`]) and fields out.

use condor_tx_core::{guard, Pubkey, Result};
use condor_venue_ore as ore;
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::{key, raise, to_py, Ix};

/// The program as it crosses: `(id, [(discriminator, name)], mint, board,
/// config, treasury, decimals, squares, checkpoint fee, miner size)`.
type Program = (
    String,
    Vec<(Vec<u8>, String)>,
    String,
    String,
    String,
    String,
    u8,
    usize,
    u64,
    usize,
);

fn run<T>(function: &'static str, f: impl FnOnce() -> Result<T>) -> PyResult<T> {
    guard("ore", function, f).map_err(raise)
}

fn text(k: &Pubkey) -> String {
    k.to_string()
}

#[pyfunction]
fn ore_program() -> PyResult<Program> {
    run("program", || {
        Ok((
            ore::PROGRAM_ID.to_string(),
            ore::instructions()
                .into_iter()
                .map(|(d, n)| (d, n.to_string()))
                .collect(),
            ore::MINT.to_string(),
            ore::BOARD.to_string(),
            ore::CONFIG.to_string(),
            ore::TREASURY.to_string(),
            ore::TOKEN_DECIMALS,
            ore::SQUARES,
            ore::CHECKPOINT_FEE,
            ore::MINER_SIZE,
        ))
    })
}

/// `authority`'s miner account.
#[pyfunction]
fn ore_miner_address(authority: &str) -> PyResult<String> {
    run("miner_address", || {
        Ok(ore::miner_address(&key(authority, "authority")?).to_string())
    })
}

/// `authority`'s automation account.
#[pyfunction]
fn ore_automation_address(authority: &str) -> PyResult<String> {
    run("automation_address", || {
        Ok(ore::automation_address(&key(authority, "authority")?).to_string())
    })
}

/// Round `id`'s account.
#[pyfunction]
fn ore_round_address(id: u64) -> PyResult<String> {
    run("round_address", || Ok(ore::round_address(id).to_string()))
}

/// The board's fields: `round_id`, `start_slot`, `end_slot` (`u64::MAX`
/// while the round waits for its first deploy), `production_cost_ema`.
#[pyfunction]
fn ore_read_board<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let b = run("read_board", || ore::read_board(data))?;
    let d = PyDict::new(py);
    d.set_item("round_id", b.round_id)?;
    d.set_item("start_slot", b.start_slot)?;
    d.set_item("end_slot", b.end_slot)?;
    d.set_item("production_cost_ema", b.production_cost_ema)?;
    Ok(d)
}

/// The config's fee rates (bps) and a round's slots.
#[pyfunction]
fn ore_read_config<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let c = run("read_config", || ore::read_config(data))?;
    let d = PyDict::new(py);
    d.set_item("admin_fee_bps", c.admin_fee_bps)?;
    d.set_item("protocol_fee_bps", c.protocol_fee_bps)?;
    d.set_item("intermission_slots", c.intermission_slots)?;
    d.set_item("round_slots", c.round_slots)?;
    Ok(d)
}

/// The treasury's motherlode and its totals, in grams.
#[pyfunction]
fn ore_read_treasury<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let t = run("read_treasury", || ore::read_treasury(data))?;
    let d = PyDict::new(py);
    d.set_item("motherlode", t.motherlode)?;
    d.set_item("total_refined", t.total_refined)?;
    d.set_item("total_unclaimed", t.total_unclaimed)?;
    Ok(d)
}

/// A round's fields: lamports and miners on each square, whether it was
/// reset, its winning square (0 to 24, None before) and its ORE, in grams.
#[pyfunction]
fn ore_read_round<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let r = run("read_round", || ore::read_round(data))?;
    let d = PyDict::new(py);
    d.set_item("id", r.id)?;
    d.set_item("deployed", r.deployed.to_vec())?;
    d.set_item("count", r.count.to_vec())?;
    d.set_item("settled", r.settled())?;
    d.set_item("winning_square", r.winning_square())?;
    d.set_item("expires_at", r.expires_at)?;
    d.set_item("motherlode", r.motherlode)?;
    d.set_item("top_miner_reward", r.top_miner_reward())?;
    d.set_item("total_deployed", r.total_deployed())?;
    d.set_item("total_vaulted", r.total_vaulted)?;
    d.set_item("total_returned_sol", r.total_returned_sol)?;
    d.set_item("total_miners", r.total_miners)?;
    d.set_item("split", r.top_miner == ore::SPLIT_ADDRESS)?;
    d.set_item("top_miner", text(&r.top_miner))?;
    Ok(d)
}

/// A miner's fields: its last round, the lamports on each square there, the
/// round it last checkpointed and what it holds to claim.
#[pyfunction]
fn ore_read_miner<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let m = run("read_miner", || ore::read_miner(data))?;
    let d = PyDict::new(py);
    d.set_item("authority", text(&m.authority))?;
    d.set_item("auto_return", m.auto_return)?;
    d.set_item("round_id", m.round_id)?;
    d.set_item("checkpoint_id", m.checkpoint_id)?;
    d.set_item("needs_checkpoint", m.needs_checkpoint())?;
    d.set_item("deployed", m.deployed.to_vec())?;
    d.set_item("total_deployed", m.total_deployed())?;
    d.set_item("rewards_sol", m.rewards_sol)?;
    d.set_item("refined_ore", m.refined_ore)?;
    d.set_item("rewards_ore", m.rewards_ore)?;
    d.set_item("lifetime_deployed", m.lifetime_deployed)?;
    d.set_item("lifetime_rewards_sol", m.lifetime_rewards_sol)?;
    d.set_item("lifetime_rewards_ore", m.lifetime_rewards_ore)?;
    Ok(d)
}

/// Whether the bytes are an ORE automation account.
#[pyfunction]
fn ore_is_automation(data: &[u8]) -> bool {
    ore::is_automation(data)
}

/// What the miner may claim now: `sol` (lamports), `refined_ore`,
/// `unrefined_ore`, `refining_fee` and `ore` (grams a whole claim pays).
/// With `round_data`, its last round's account, the claim comes after a
/// checkpoint of that round (when it needs one and the round was reset).
#[pyfunction]
#[pyo3(signature = (miner_data, treasury_data, round_data=None))]
fn ore_owed<'py>(
    py: Python<'py>,
    miner_data: &[u8],
    treasury_data: &[u8],
    round_data: Option<&[u8]>,
) -> PyResult<Bound<'py, PyDict>> {
    let o = run("owed", || {
        let miner = ore::read_miner(miner_data)?;
        let checkpoint = match round_data {
            Some(data) if miner.needs_checkpoint() => {
                ore::outcome(&miner, &ore::read_round(data)?)?
            }
            _ => None,
        };
        ore::owed(
            &miner,
            &ore::read_treasury(treasury_data)?,
            checkpoint.as_ref(),
        )
    })?;
    let d = PyDict::new(py);
    d.set_item("sol", o.sol)?;
    d.set_item("refined_ore", o.refined_ore)?;
    d.set_item("unrefined_ore", o.unrefined_ore)?;
    d.set_item("refining_fee", o.refining_fee)?;
    d.set_item("ore", o.ore)?;
    Ok(d)
}

/// What a checkpoint of the miner's last round gives: `round_id`,
/// `winning_square`, `deployed` and `returned_sol` (lamports), `ore`
/// (grams); None while that round is not reset.
#[pyfunction]
fn ore_outcome<'py>(
    py: Python<'py>,
    miner_data: &[u8],
    round_data: &[u8],
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let got = run("outcome", || {
        ore::outcome(&ore::read_miner(miner_data)?, &ore::read_round(round_data)?)
    })?;
    let Some(o) = got else {
        return Ok(None);
    };
    let d = PyDict::new(py);
    d.set_item("round_id", o.round_id)?;
    d.set_item("winning_square", o.winning_square)?;
    d.set_item("deployed", o.deployed)?;
    d.set_item("returned_sol", o.returned_sol)?;
    d.set_item("ore", o.ore)?;
    Ok(Some(d))
}

/// The mask of `squares` (indexes 0 to 24, each once).
#[pyfunction]
fn ore_mask(squares: Vec<u8>) -> PyResult<u32> {
    run("mask", || ore::mask(&squares))
}

/// Deploy `amount` lamports on each square of `mask` in round `round_id`.
#[pyfunction]
fn ore_deploy(signer: &str, round_id: u64, amount: u64, mask: u32) -> PyResult<Ix> {
    run("deploy", || {
        Ok(to_py(ore::deploy(
            &key(signer, "signer")?,
            round_id,
            amount,
            mask,
        )?))
    })
}

/// Checkpoint `signer`'s miner on its last round, `round_id`.
#[pyfunction]
fn ore_checkpoint(signer: &str, round_id: u64) -> PyResult<Ix> {
    run("checkpoint", || {
        Ok(to_py(ore::checkpoint(&key(signer, "signer")?, round_id)))
    })
}

/// Claim the SOL `signer`'s miner keeps.
#[pyfunction]
fn ore_claim_sol(signer: &str) -> PyResult<Ix> {
    run("claim_sol", || {
        Ok(to_py(ore::claim_sol(&key(signer, "signer")?)))
    })
}

/// Claim all of `signer`'s ORE into its associated ORE account.
#[pyfunction]
fn ore_claim_ore(signer: &str) -> PyResult<Ix> {
    run("claim_ore", || {
        Ok(to_py(ore::claim_ore(&key(signer, "signer")?)?))
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(ore_program, m)?)?;
    m.add_function(wrap_pyfunction!(ore_miner_address, m)?)?;
    m.add_function(wrap_pyfunction!(ore_automation_address, m)?)?;
    m.add_function(wrap_pyfunction!(ore_round_address, m)?)?;
    m.add_function(wrap_pyfunction!(ore_read_board, m)?)?;
    m.add_function(wrap_pyfunction!(ore_read_config, m)?)?;
    m.add_function(wrap_pyfunction!(ore_read_treasury, m)?)?;
    m.add_function(wrap_pyfunction!(ore_read_round, m)?)?;
    m.add_function(wrap_pyfunction!(ore_read_miner, m)?)?;
    m.add_function(wrap_pyfunction!(ore_is_automation, m)?)?;
    m.add_function(wrap_pyfunction!(ore_owed, m)?)?;
    m.add_function(wrap_pyfunction!(ore_outcome, m)?)?;
    m.add_function(wrap_pyfunction!(ore_mask, m)?)?;
    m.add_function(wrap_pyfunction!(ore_deploy, m)?)?;
    m.add_function(wrap_pyfunction!(ore_checkpoint, m)?)?;
    m.add_function(wrap_pyfunction!(ore_claim_sol, m)?)?;
    m.add_function(wrap_pyfunction!(ore_claim_ore, m)?)?;
    Ok(())
}
