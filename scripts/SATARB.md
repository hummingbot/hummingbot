# SATARB for Hummingbot

Unofficial V2 report client for Base. Customer approval is required for each 0.02 USDC report. Spending defaults off. No trades are executed. A report cannot guarantee executable quotes or profit.

## Direct API pilot — customer-funded

SATARB advertises same-block, two-pool arbitrage estimates on Base for **0.02 USDC per report**, using x402 v2 exact. Existing compatible x402 clients can call the API directly; the Hummingbot adapter is not required.

- Paid route: POST https://satarb.globalbtc.workers.dev/v1/report
- Public payment metadata: https://satarb.globalbtc.workers.dev/v1/payment-info
- Example request: `{"token":"0x4200000000000000000000000000000000000006","usdcAmount":"100000000","executionCostUsdc":"100000"}`

An unsigned HTTP 402 challenge was observed on December 13, 2026. Live settlement and successful delivery are not yet verified. Independent prospective customers may opt into a single paid pilot using their own compatible wallet and explicit approval. Do not retry payment after an uncertain outcome. Reports are estimates, not trade instructions or guaranteed profit. Please use repository issues for integration feedback, with no keys, signatures or private customer data.


## Install and test

From the Hummingbot source root, install the optional client with `uv sync --locked --extra satarb` and follow the normal Hummingbot build instructions. The development dependency group includes the SDK. With Node.js 20+ available for the simulated browser provider, run `uv run --locked --extra satarb python -B -m unittest discover -s test/scripts/satarb -t . -v`. Tests use synthetic data and require no wallet or funds.

Use the [V2 script workflow](https://hummingbot.org/strategies/scripts/) with satarb_report. Leave connectors and controllers empty, authorize_payment false and lifetime_limit_atomic zero. No request runs by default. The interactive CLI installation has not been exercised.

## Customer-authorized pilot

Only independent customers may opt in. For one report set customer_address to your own Base EOA, order_id to a fresh opaque identifier (8–80 letters, digits, hyphens or underscores), lifetime_limit_atomic to 20000 for a fresh ledger, and authorize_payment to true. Check token, amount_usdc and execution_cost_usdc before launch. Verify the wallet prompt for the pinned recipient and 0.02 USDC. Reject unexpected prompts. Never share keys or signatures. A wallet signature authorizes a transfer even if the report fails. There is no recurring approval. Return authorize_payment to false after use.

Base finality usually follows report generation. Reconcile the original order after finality using the instructions below. A pending report is not a verified delivery. Do not use stale estimates to trade. [Pilot feedback](https://github.com/psvcyber/satarb-hummingbot/issues/2) is voluntary.

## Desktop wallet

The desktop flow uses a one-time loopback page in the user's default browser and an injected EIP-1193 wallet such as MetaMask. No customer-written bridge or private key import is required. It targets externally owned accounts with eth_signTypedData_v4 on Base. The browser must run on the same desktop as Hummingbot. Headless containers and smart contract wallets are outside this candidate. The SDK builds one exact EIP-3009 authorization. The customer must review each payment. Account recovery checks the signature before submission. Browser behavior has been simulated only.

The owner supplied the Base address `0xE103509C233C7304d4f67Cf92Fa1c37754A7368c`. The client pins this address independently of the challenge. Its checksum passes. The lowercase payTo in the owner-supplied x402-discovery-r2 metadata matches this pin. The advertised timeout is 120 seconds. Discovery reports settlementVerified=false.

The request uses token, usdcAmount and executionCostUsdc in six-decimal atomic units for USDC. The client expects x402 v2, eip155:8453, native Base USDC, 20000 atomic units, USD Coin domain version 2 and a 1–300 second timeout. Unsupported extensions fail closed. Synthetic responses use a nonempty report object and receipt with success, network, transaction, payer and amount. The receipt amount is assumed to be atomic. Confirm these assumptions against production before release.

## Recovery without a second payment

Keep a persistent, private home directory. ~/.satarb/orders.sqlite stores plaintext requests, addresses, order IDs, nonces, transactions and reports. Protect it from disclosure, rollback and deletion. No signature is saved. Each unique order reserves 20000 atomic units against the per-payer lifetime limit even on failure. Different IDs or independent ledgers defeat local duplicate protection.

From the same home, call `scripts.satarb_payment.reconcile(order_id)` to recheck finalized Base USDC events through mainnet.base.org. If the entire response was lost, supply the customer's public transaction hash with `transaction=...`. The receipt must match the recorded nonce, payer, recipient and amount. When the report is missing, `recover=True` permits one unsigned POST of the saved body and original idempotency key. Only matching settlement evidence and a valid report are accepted. Server replay support is unverified. If it returns another challenge or no report, retain the order and contact merchant support. Never generate a replacement payment.

See the [client review evidence](https://github.com/psvcyber/satarb-hummingbot/blob/808c783/REVIEW.md).

## License

[Apache 2.0](../LICENSE) applies to the client modules, tests and client documentation. SATARB backend code, hosted service, commercial reports and data rights are excluded.
