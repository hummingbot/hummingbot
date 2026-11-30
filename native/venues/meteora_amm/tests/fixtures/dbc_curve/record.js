// The reference side was recorded from the retired Gateway (gateway-condor-agents);
// re-recording it needs a gateway-condor-agents checkout.
// Records what Gateway builds for a Meteora launch's own DBC config, and the
// curve preview it answers, over a grid of launch terms — the golden vectors
// src/dbc/build_curve is tested against. Run once, by hand, from a built
// gateway-condor-agents checkout (0e2acbce, dynamic-bonding-curve-sdk 1.5.12):
//
//   GATEWAY=~/gateway-condor-agents-wt/tx-meteora-amm \
//     node native/venues/meteora_amm/tests/fixtures/dbc_curve/record.js
//
// It calls Gateway's own compiled code — the `meteora` branch of
// `buildWalletLaunch` (partnerTerms, meteoraCurveOptions,
// buildChildCurveParams), the SDK's validateConfigParameters that
// `createConfigAndPool` runs, and `launchCurve` — and nothing on the network.
// Each case's ConfigParameters are saved as JSON (integers as decimal strings)
// and as the `create_config` argument bytes Anchor encodes, hex.

const path = require('path');
const fs = require('fs');

const GATEWAY = process.env.GATEWAY;
if (!GATEWAY) throw new Error('set GATEWAY to a built gateway-condor-agents checkout');
const req = (p) => require(path.join(GATEWAY, p));

const { PublicKey, Connection, Keypair } = req('node_modules/@solana/web3.js');
const { AnchorProvider, Program, Wallet } = req('node_modules/@coral-xyz/anchor');
const sdk = req('node_modules/@meteora-ag/dynamic-bonding-curve-sdk');
const { buildChildCurveParams, quoteAssetFor } = req('dist/launch/launch-config.js');
const { meteoraCurveOptions } = req('dist/launch/launch-common.js');
const { partnerTerms } = req('dist/launch/launch-wallet.js');
const { launchCurve } = req('dist/launch/curve-terms.js');

const SOL = 'So11111111111111111111111111111111111111112';
const USDC = 'EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v';
const KEEPER = 'DQcmxgGCEwThGCzV6NmFG2WsbUpch3HLoZAhctcgeRM9';
const WALLET = new PublicKey('82SggYRE2Vo4jN4a2pk3aQ4SET4ctafZJGbowmCqyHx5');

const program = new Program(
  sdk.DynamicBondingCurveIdl,
  new AnchorProvider(new Connection('http://127.0.0.1:1'), new Wallet(Keypair.generate()), {}),
);

/** `v` with every BN as its decimal string (BN's own toJSON is hex). */
const plain = (v) => {
  if (v && typeof v === 'object' && v.constructor && v.constructor.name === 'BN') return v.toString();
  if (Array.isArray(v)) return v.map(plain);
  if (v && typeof v === 'object') return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, plain(x)]));
  return v;
};

/** The `meteora` branch of launch-wallet.ts's buildWalletLaunch, up to the config it validates. */
function launchConfig(input) {
  const quoteMint = new PublicKey(input.quoteMint);
  const asset = quoteAssetFor(quoteMint);
  const partner = partnerTerms(input);
  const curve = {
    ...buildChildCurveParams({
      ...meteoraCurveOptions({ connector: 'meteora', ...input }, asset),
      graduationRaisePct: 0,
      quoteDecimals: quoteMint.equals(new PublicKey(SOL)) ? 9 : 6,
    }),
    ...(partner ? partner.curve : {}),
  };
  sdk.validateConfigParameters({ ...curve, leftoverReceiver: WALLET });
  const data = program.coder.instruction.encode('createConfig', { configParameters: curve });
  return { config: plain(curve), args: Buffer.from(data.subarray(8)).toString('hex') };
}

/** Caps for a raise at a rise: graduation = raise × (√rise + 1), initial = graduation ÷ rise. */
function caps(raise, multiple) {
  const rise = multiple <= 1 ? 1.0001 : multiple;
  const graduation = raise * (Math.sqrt(rise) + 1);
  return { initialMarketCap: graduation / rise, graduationMarketCap: graduation };
}

const capSets = {
  [SOL]: [
    ['default', {}],
    ['chat', caps(10, 16)],
    ['r5x4', caps(5, 4)],
    ['r85x16', caps(85, 16)],
    ['flat', caps(10, 1)],
    ['1to1000', { initialMarketCap: 1, graduationMarketCap: 1000 }],
    ['odd', { initialMarketCap: 0.3333, graduationMarketCap: 7.77 }],
  ],
  [USDC]: [
    ['default', {}],
    ['chat', caps(10000, 16)],
    ['r1000x16', caps(1000, 16)],
    ['r100flat', caps(100, 1)],
    ['r250000x9', caps(250000, 9)],
    ['odd', { initialMarketCap: 123.45, graduationMarketCap: 6789.01 }],
  ],
};
const supplies = [undefined, 1000, 10000, 1_000_000, 1_000_000_000, 10_000_000_000];
const fees = [
  [100, 25],
  [25, 30],
  [1000, 100],
  [100, 200],
  [250, 400],
  [33, 600],
];
const partners = [
  {},
  { partner: KEEPER, partnerFeePct: 100, partnerLockedLpPct: 100 },
  { partner: KEEPER, partnerFeePct: 50, partnerLockedLpPct: 20 },
];

const cases = [];
async function record(name, input) {
  const entry = { name, input };
  try {
    entry.config = launchConfig(input);
  } catch (e) {
    entry.configError = String(e.message);
  }
  const { partner, partnerFeePct, partnerLockedLpPct, ...curveInput } = input;
  try {
    entry.preview = await launchCurve({ connection: null }, { connector: 'meteora', ...curveInput });
  } catch (e) {
    entry.previewError = String(e.message);
  }
  cases.push(entry);
}

(async () => {
  let i = 0;
  for (const quoteMint of [SOL, USDC]) {
    for (const [capName, capTerms] of capSets[quoteMint]) {
      for (const supply of supplies) {
        const [baseFeeBps, poolFeeBps] = fees[i % fees.length];
        const partner = partners[i % partners.length];
        i++;
        const input = { quoteMint, ...capTerms, baseFeeBps, poolFeeBps, ...partner };
        if (supply !== undefined) input.supply = supply;
        await record(`${quoteMint === SOL ? 'sol' : 'usdc'}-${capName}-${supply ?? 'default'}`, input);
      }
    }
  }
  // Every tier and fee edge on the chat's terms, with the keeper as partner.
  for (const poolFeeBps of [25, 30, 100, 200, 400, 600]) {
    for (const baseFeeBps of [25, 100, 1000]) {
      await record(`tier-${baseFeeBps}-${poolFeeBps}`, {
        quoteMint: SOL,
        ...caps(10, 16),
        baseFeeBps,
        poolFeeBps,
        supply: 1_000_000,
        ...partners[1],
      });
    }
  }
  // Random terms (a fixed seed): log-uniform supplies and raises, any rise.
  let seed = 20260930;
  const random = () => {
    seed = (seed * 1103515245 + 12345) % 2147483648;
    return seed / 2147483648;
  };
  const logUniform = (lo, hi) => Math.exp(Math.log(lo) + random() * (Math.log(hi) - Math.log(lo)));
  for (let n = 0; n < 200; n++) {
    const sol = random() < 0.5;
    const raise = sol ? logUniform(0.5, 500) : logUniform(50, 1_000_000);
    const input = {
      quoteMint: sol ? SOL : USDC,
      ...caps(raise, 1 + random() * 49),
      baseFeeBps: 25 + Math.floor(random() * 976),
      poolFeeBps: [25, 30, 100, 200, 400, 600][Math.floor(random() * 6)],
      supply: Math.round(logUniform(1000, 10_000_000_000)),
      ...partners[Math.floor(random() * 3)],
    };
    await record(`random-${n}`, input);
  }
  // Refusals.
  const base = { quoteMint: SOL, baseFeeBps: 100, poolFeeBps: 25 };
  const refusals = {
    'supply-low': { ...base, supply: 999 },
    'supply-high': { ...base, supply: 10_000_000_001 },
    'fee-low': { ...base, baseFeeBps: 24 },
    'fee-high': { ...base, baseFeeBps: 1001 },
    'pool-tier': { ...base, poolFeeBps: 50 },
    'flat-caps': { ...base, initialMarketCap: 42, graduationMarketCap: 42 },
    'falling-caps': { ...base, initialMarketCap: 50, graduationMarketCap: 3 },
    'partner-fee-high': { ...base, partner: KEEPER, partnerFeePct: 101, partnerLockedLpPct: 0 },
    'partner-lp-high': { ...base, partner: KEEPER, partnerFeePct: 10, partnerLockedLpPct: 101 },
    'usdc-dear-token': { quoteMint: USDC, baseFeeBps: 100, poolFeeBps: 25, supply: 1000, ...caps(1_000_000, 16) },
    'sol-dear-token': { quoteMint: SOL, baseFeeBps: 100, poolFeeBps: 25, supply: 1000, ...caps(1_000_000, 16) },
    'sol-huge-rise': { quoteMint: SOL, baseFeeBps: 100, poolFeeBps: 25, supply: 1000, initialMarketCap: 1e-6, graduationMarketCap: 1e9 },
    'usdc-tiny-caps': { quoteMint: USDC, baseFeeBps: 100, poolFeeBps: 25, supply: 10_000_000_000, initialMarketCap: 0.0001, graduationMarketCap: 0.002 },
  };
  for (const [name, input] of Object.entries(refusals)) await record(`refuse-${name}`, input);

  const out = path.join(__dirname, 'cases.json');
  fs.writeFileSync(out, JSON.stringify(cases, null, 1) + '\n');
  const built = cases.filter((c) => c.config).length;
  console.log(`${cases.length} cases, ${built} configs built, ${cases.length - built} refused -> ${out}`);
})();
