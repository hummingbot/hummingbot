# Meteora Pro Keeper: a bot that tends someone else's position as its delegate

**For:** an owner who wants a bot to harvest fees and pull liquidity out on a rule
without giving the bot their key, and for agent-operated positions in general.

**Controller:** `meteora_pro_keeper`. **Config:** `configs/meteora_pro_keeper.yml`
(`dry_run: true`). Runs on the **delegate's** wallet.

## Setting it up

1. The owner opens a DLMM Pro position (any tool).
2. The owner approves the bot's wallet with only what it needs, from an install whose
   connected wallet is the owner's:
   `scripts/pro_owner.py delegate <POSITION_NFT_MINT> <BOT_WALLET> remove claim_fee`.
   It shows what it will sign and sends only after `yes`.
3. In the bot's install (its own wallet, a little SOL for network fees), set
   `position_address` and `owner_address` and start the keeper.

To take the bot off: `scripts/pro_owner.py revoke <POSITION_NFT_MINT>`.

## What it does

- **Harvest** (needs `claim_fee`): claims the fees to the owner once they are worth
  `claim_min_quote`.
- **Exit** (needs `remove`): withdraws every range to the owner when the price is below
  `exit_below_price`, above `exit_above_price`, or outside the ranges by
  `exit_out_of_range_pct`; claims the fees left behind if it may; then stops. The empty
  position stays for the owner to close or refill.

A delegate's withdrawals and claims always pay the owner's token accounts, and it
cannot close the position. A stolen bot key can only move the owner's tokens back to
the owner.

## Tested

4 December 2026, fresh install on a mainnet fork with throwaway owner and delegate
wallets, through `hbot start`: `pro_owner.py` granted `remove` and `claim_fee`; the
keeper (running as the delegate) harvested fees to the owner, then on a price move out
of range withdrew both ranges and claimed the remaining fees to the owner. On chain the
owner's USDC account received the tokens and the delegate had no USDC account at all.
No mainnet transaction.
