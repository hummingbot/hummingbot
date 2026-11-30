// The reference side was recorded from the retired Gateway (gateway-condor-agents);
// re-recording it needs a gateway-condor-agents checkout.
// Golden vectors for the CLMM swap quote, recorded once from the Raydium SDK
// the reference Gateway quotes with (a dev tool, not part of the build; the
// SDK is GPL-3.0 and is only run here, never copied or ported).
//
// For each recorded CLMM swap (tests/fixtures/raydium/clmm_swap_*.json) it
// decodes the pool, config, bitmap extension and tick arrays with the SDK's
// layouts and prices a ladder of swaps with the SDK's swap walk
// (PoolUtils.getOutputAmountAndRemainAccounts / getInputAmountAndRemainAccounts,
// under the computeAmountOut / computeAmountIn Gateway's quote calls) at the
// fixture's time.
//
//   node native/venues/raydium/scripts/golden_clmm.mjs <gateway repo>
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const gatewayDir = process.argv[2];
const require = createRequire(path.join(gatewayDir, 'package.json'));
const sdk = require('@raydium-io/raydium-sdk-v2');
const BN = require('bn.js');
const { PublicKey } = require('@solana/web3.js');

const root = path.resolve(path.dirname(new URL(import.meta.url).pathname), '../../../..');
const fixtures = path.join(root, 'tests/fixtures/raydium');
const out = path.join(root, 'native/venues/raydium/tests/golden/clmm.json');
const CLMM = 'CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK';
const data = (acc) => Buffer.from(acc.data[0], 'base64');

const vectors = [];
for (const file of fs.readdirSync(fixtures).filter((f) => f.startsWith('clmm_swap')).sort()) {
  const fx = JSON.parse(fs.readFileSync(path.join(fixtures, file)));
  const poolId = fx.quote.details.pool;
  const accInfo = sdk.PoolInfoLayout.decode(data(fx.accounts[poolId]));
  const config = sdk.ClmmConfigLayout.decode(data(fx.accounts[accInfo.configId.toBase58()]));
  const extAddr = sdk.getPdaExBitmapAccount(new PublicKey(CLMM), new PublicKey(poolId)).publicKey.toBase58();
  const exBitmapInfo = fx.accounts[extAddr] ? sdk.TickArrayBitmapExtensionLayout.decode(data(fx.accounts[extAddr])) : undefined;
  const cache = {};
  for (const [key, acc] of Object.entries(fx.accounts)) {
    if (!acc || acc.owner !== CLMM || data(acc).length !== 10240) continue;
    const t = sdk.TickArrayLayout.decode(data(acc));
    cache[t.startTickIndex] = { ...t, address: new PublicKey(key) };
  }
  const mint = (m, d) => ({ address: m.toBase58(), decimals: d, programId: fx.accounts[m.toBase58()].owner, extensions: {} });
  const poolInfo = {
    accInfo, ...accInfo, id: new PublicKey(poolId), version: 6, programId: new PublicKey(CLMM),
    mintA: mint(accInfo.mintA, accInfo.mintDecimalsA), mintB: mint(accInfo.mintB, accInfo.mintDecimalsB),
    ammConfig: { ...config, id: accInfo.configId, fundOwner: "" },
    exBitmapAccount: new PublicKey(extAddr), exBitmapInfo, startTime: accInfo.startTime.toNumber(), rewardInfos: accInfo.rewardInfos,
  };
  const epochInfo = { epoch: fx.epoch };
  for (const baseIn of [true, false]) {
    const inMint = baseIn ? accInfo.mintA : accInfo.mintB;
    const outMint = baseIn ? accInfo.mintB : accInfo.mintA;
    for (const exp of [2, 4, 6, 8, 10]) {
      const amount = new BN(10).pow(new BN(exp)).muln(3);
      const row = { fixture: file, pool: poolId, time: fx.time, base_in: baseIn, amount: amount.toString() };
      try {
        const r = sdk.PoolUtils.getOutputAmountAndRemainAccounts(poolInfo, exBitmapInfo, cache, inMint, amount, fx.time);
        if (r.allTrade) row.exact_in = { output: r.expectedAmountOut.toString(), fee: r.feeAmount.toString() };
      } catch (e) { row.exact_in_error = String(e.message || e).slice(0, 80); }
      try {
        const r = sdk.PoolUtils.getInputAmountAndRemainAccounts(poolInfo, exBitmapInfo, cache, outMint, amount, fx.time);
        if (r.allTrade) row.exact_out = { input: r.expectedAmountIn.toString(), fee: r.feeAmount.toString() };
      } catch (e) { row.exact_out_error = String(e.message || e).slice(0, 80); }
      vectors.push(row);
    }
  }
}
fs.writeFileSync(out, JSON.stringify({ source: '@raydium-io/raydium-sdk-v2 0.2.73-alpha PoolUtils.computeAmountOut/computeAmountIn, run by scripts/golden_clmm.mjs', vectors }, null, 1) + '\n');
console.log(`${vectors.length} vectors -> ${out}`);
