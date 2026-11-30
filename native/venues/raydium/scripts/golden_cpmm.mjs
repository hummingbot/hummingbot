// The reference side was recorded from the retired Gateway (gateway-condor-agents);
// re-recording it needs a gateway-condor-agents checkout.
// Golden vectors for the CPMM quote, recorded once from the Raydium SDK the
// reference Gateway quotes with (a dev tool, not part of the build; the SDK
// is GPL-3.0 and is only run here, never copied or ported).
//
// For each recorded pool (tests/fixtures/raydium/cpmm_*.json) it decodes the
// pool and config with the SDK's layouts, takes the reserves as Gateway does
// (vaults less protocol, fund and creator fees) and prices a ladder of
// swaps with CurveCalculator exactly as Gateway's quoteCpmmSwap calls it.
//
//   node native/venues/raydium/scripts/golden_cpmm.mjs <gateway repo>
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const gatewayDir = process.argv[2];
const require = createRequire(path.join(gatewayDir, 'package.json'));
const sdk = require('@raydium-io/raydium-sdk-v2');
const BN = require('bn.js');
const { AccountLayout } = require('@solana/spl-token');

const root = path.resolve(path.dirname(new URL(import.meta.url).pathname), '../../../..');
const fixtures = path.join(root, 'tests/fixtures/raydium');
const out = path.join(root, 'native/venues/raydium/tests/golden/cpmm.json');

const data = (acc) => Buffer.from(acc.data[0], 'base64');
const vectors = [];
for (const file of fs.readdirSync(fixtures).filter((f) => f.startsWith('cpmm_swap')).sort()) {
  const fx = JSON.parse(fs.readFileSync(path.join(fixtures, file)));
  const poolId = fx.quote.details.pool;
  const pool = sdk.CpmmPoolInfoLayout.decode(data(fx.accounts[poolId]));
  const config = sdk.CpmmConfigInfoLayout.decode(data(fx.accounts[pool.configId.toBase58()]));
  const vault = (k) => new BN(AccountLayout.decode(data(fx.accounts[k.toBase58()])).amount.toString());
  const baseReserve = vault(pool.vaultA).sub(pool.protocolFeesMintA).sub(pool.fundFeesMintA).sub(pool.creatorFeesMintA);
  const quoteReserve = vault(pool.vaultB).sub(pool.protocolFeesMintB).sub(pool.fundFeesMintB).sub(pool.creatorFeesMintB);
  for (const baseIn of [true, false]) {
    const feeOn = pool.feeOn;
    const creatorRate = pool.enableCreatorFee ? config.creatorFeeRate : new BN(0);
    const onInput = feeOn === 0 || (feeOn === 1 && baseIn) || (feeOn === 2 && !baseIn);
    const [rin, rout] = baseIn ? [baseReserve, quoteReserve] : [quoteReserve, baseReserve];
    for (const exp of [3, 5, 7, 9, 11]) {
      const amount = new BN(10).pow(new BN(exp)).muln(3);
      const row = { fixture: file, pool: poolId, base_in: baseIn, amount: amount.toString() };
      const i = sdk.CurveCalculator.swapBaseInput(amount, rin, rout, config.tradeFeeRate, creatorRate, config.protocolFeeRate, config.fundFeeRate, onInput);
      row.exact_in = { output: i.outputAmount.toString(), trade_fee: i.tradeFee.toString(), creator_fee: i.creatorFee.toString() };
      if (amount.lt(rout)) {
        const o = sdk.CurveCalculator.swapBaseOutput(amount, rin, rout, config.tradeFeeRate, creatorRate, config.protocolFeeRate, config.fundFeeRate, onInput);
        row.exact_out = { input: o.inputAmount.toString(), trade_fee: o.tradeFee.toString(), creator_fee: o.creatorFee.toString() };
      }
      vectors.push(row);
    }
  }
}
fs.writeFileSync(out, JSON.stringify({ source: '@raydium-io/raydium-sdk-v2 0.2.73-alpha CurveCalculator, run by scripts/golden_cpmm.mjs', vectors }, null, 1) + '\n');
console.log(`${vectors.length} vectors -> ${out}`);
