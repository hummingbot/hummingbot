// The reference side was recorded from the retired Gateway (gateway-condor-agents);
// re-recording it needs a gateway-condor-agents checkout.
// Golden vectors for LaunchLab's curves and fees, recorded once from the
// Raydium SDK the reference Gateway quotes with. A dev tool, not part of the
// build: the SDK is GPL-3.0 and is only RUN here to record input/output
// pairs; its code is neither copied nor ported (the Rust math is written from
// the program's account state and the curves' public formulas, and checked
// against these vectors and mainnet simulations).
//
//   node native/venues/raydium/scripts/golden_launchlab.mjs <gateway repo>
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const gatewayDir = process.argv[2];
const require = createRequire(path.join(gatewayDir, 'package.json'));
const sdk = require('@raydium-io/raydium-sdk-v2');
const BN = require('bn.js');

const root = path.resolve(path.dirname(new URL(import.meta.url).pathname), '../../../..');
const fixtures = path.join(root, 'tests/fixtures/raydium');
const out = path.join(root, 'native/venues/raydium/tests/golden/launchlab.json');
const s = (x) => x.toString();
const curves = { 0: sdk.LaunchConstantProductCurve, 1: sdk.FixedPriceCurve, 2: sdk.LinearPriceCurve };

// Fresh curves: getInitParam across supplies, sell shares, raises and
// migrate fees, for each curve type.
const inits = [];
const terms = [
  [1_000_000_000_000_000n, 800_000_000_000_000n, 85_000_000_000n, 0n],
  [1_000_000_000_000_000n, 793_100_000_000_000n, 85_000_000_000n, 0n],
  [1_000_000_000_000_000n, 800_000_000_000_000n, 30_000_000_000n, 1_000_000n],
  [10_000_000_000_000n, 6_000_000_000_000n, 24_000_000_000n, 0n],
  [1_000_000_000_000_000n, 510_000_000_000_000n, 1_000_000n, 0n],
  [1_000_000_000_000_000n, 850_000_000_000_000n, 12_345_678_901n, 5_000_000n],
  [5_000_000_000_000_000n, 4_200_000_000_000_000n, 1_000_000_000_000n, 0n],
];
for (const [curveType, curve] of Object.entries(curves)) {
  for (const [supply, sell, raise, migrateFee] of terms) {
    const row = { curve_type: Number(curveType), supply: s(supply), total_sell: s(sell), total_fund_raising: s(raise), migrate_fee: s(migrateFee) };
    try {
      const { a, b, c } = curve.getInitParam({ supply: new BN(s(supply)), totalSell: new BN(s(sell)), totalLockedAmount: new BN(0), totalFundRaising: new BN(s(raise)), migrateFee: new BN(s(migrateFee)) });
      Object.assign(row, { a: s(a), b: s(b), c: s(c) });
    } catch (e) { row.error = String(e.message || e).slice(0, 100); }
    inits.push(row);
  }
}

// Trades on curve states: fresh ones from the inits above part-way sold,
// and recorded mainnet pools.
const rates = [
  { protocol: 2500n, platform: 7500n, creator: 500n, share: 0n },
  { protocol: 2500n, platform: 10000n, creator: 0n, share: 1000n },
  { protocol: 1000n, platform: 0n, creator: 3000n, share: 0n },
];
const states = [];
for (const init of inits) {
  if (!init.a) continue;
  const a = new BN(init.a), b = new BN(init.b);
  for (const soldPct of [0n, 30n, 99n]) {
    const realA = new BN(init.total_sell).muln(Number(soldPct)).divn(100);
    let realB = new BN(0);
    if (realA.gtn(0)) realB = curves[init.curve_type].buyExactOut({ poolInfo: { virtualA: a, virtualB: b, realA: new BN(0), realB: new BN(0) }, amount: realA });
    states.push({ source: `init curve ${init.curve_type} supply ${init.supply} sell ${init.total_sell} raise ${init.total_fund_raising}, ${soldPct}% sold`, curve_type: init.curve_type, virtual_a: init.a, virtual_b: init.b, real_a: s(realA), real_b: s(realB), total_sell: init.total_sell, total_fund_raising: init.total_fund_raising });
  }
}
for (const file of fs.readdirSync(fixtures).filter((f) => f.startsWith('launchlab_')).sort()) {
  const fx = JSON.parse(fs.readFileSync(path.join(fixtures, file)));
  const pool = fx.quote?.details?.pool;
  if (!pool || !fx.accounts[pool]) continue;
  const p = sdk.LaunchpadPool.decode(Buffer.from(fx.accounts[pool].data[0], 'base64'));
  states.push({ source: file, curve_type: 0, virtual_a: s(p.virtualA), virtual_b: s(p.virtualB), real_a: s(p.realA), real_b: s(p.realB), total_sell: s(p.totalSellA), total_fund_raising: s(p.totalFundRaisingB) });
}
const trades = [];
for (const st of states) {
  const poolInfo = { virtualA: new BN(st.virtual_a), virtualB: new BN(st.virtual_b), realA: new BN(st.real_a), realB: new BN(st.real_b), totalSellA: new BN(st.total_sell), totalFundRaisingB: new BN(st.total_fund_raising) };
  for (const r of rates) {
    const fee = { protocolFeeRate: new BN(s(r.protocol)), platformFeeRate: new BN(s(r.platform)), creatorFeeRate: new BN(s(r.creator)), shareFeeRate: new BN(s(r.share)), curveType: st.curve_type, transferFeeConfigA: undefined, transferFeeConfigB: undefined, slot: 0 };
    const raise = new BN(st.total_fund_raising);
    for (const frac of [1n, 1000n, 100000n, 3000000n]) {
      const amountB = raise.muln(Number(frac)).divn(10_000_000).addn(7);
      const row = { state: st, rates: Object.fromEntries(Object.entries(r).map(([k, v]) => [k, s(v)])), side: 'buy', amount_in: s(amountB) };
      try {
        const x = sdk.Curve.buyExactIn({ poolInfo, amountB, ...fee });
        Object.assign(row, { amount_out: s(x.amountA.amount), amount_in_used: s(x.amountB), protocol_fee: s(x.splitFee.protocolFee), platform_fee: s(x.splitFee.platformFee), creator_fee: s(x.splitFee.creatorFee), share_fee: s(x.splitFee.shareFee) });
      } catch (e) { row.error = String(e.message || e).slice(0, 100); }
      trades.push(row);
    }
    const realA = new BN(st.real_a);
    for (const frac of [1n, 100n, 5000n, 10000n]) {
      if (realA.isZero()) break;
      const amountA = realA.muln(Number(frac)).divn(10_000);
      if (amountA.isZero()) continue;
      const row = { state: st, rates: Object.fromEntries(Object.entries(r).map(([k, v]) => [k, s(v)])), side: 'sell', amount_in: s(amountA) };
      try {
        const x = sdk.Curve.sellExactIn({ poolInfo, amountA, ...fee });
        Object.assign(row, { amount_out: s(x.amountB), protocol_fee: s(x.splitFee.protocolFee), platform_fee: s(x.splitFee.platformFee), creator_fee: s(x.splitFee.creatorFee), share_fee: s(x.splitFee.shareFee) });
      } catch (e) { row.error = String(e.message || e).slice(0, 100); }
      trades.push(row);
    }
  }
}
fs.writeFileSync(out, JSON.stringify({ source: '@raydium-io/raydium-sdk-v2 0.2.73-alpha (Curve, LaunchConstantProductCurve, FixedPriceCurve, LinearPriceCurve), run by scripts/golden_launchlab.mjs', inits, trades }, null, 1) + '\n');
console.log(`${inits.length} inits, ${trades.length} trades -> ${out}`);
