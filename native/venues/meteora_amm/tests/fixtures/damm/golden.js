// Golden vectors for the DAMM v2 math port, computed by Meteora's own SDK.
//
// Run once, by hand, after record_accounts.py:
//
//   npm i @meteora-ag/cp-amm-sdk@1.5.0   (in a scratch directory)
//   NODE_PATH=<scratch>/node_modules node golden.js
//
// It reads accounts.json (real mainnet pools and positions) and writes
// golden.json: every pool the cases run on (the real ones, and variants of
// them with their base fee, dynamic fee, activation or status rewritten to
// cover every fee mode), and each case's inputs and the SDK's answer (or that
// it threw). Amounts are decimal strings.

const fs = require('fs');
const path = require('path');
const BN = require('bn.js');
const sdk = require('@meteora-ag/cp-amm-sdk');
const { Connection } = require('@solana/web3.js');

const here = __dirname;
const accounts = JSON.parse(fs.readFileSync(path.join(here, 'accounts.json')));
const cp = new sdk.CpAmm(new Connection('http://127.0.0.1:1'));
const decode = (kind, hex) => cp._program.coder.accounts.decode(kind, Buffer.from(hex, 'hex'));

// ── pools and variants ───────────────────────────────────────────────────────

const pools = {};
for (const [addr, p] of Object.entries(accounts.pools)) pools[addr] = { covers: p.covers, data: p.data };

// Pool-relative offsets (the account adds the 8-byte discriminator).
const OFF = {
  baseFee: 8 + 0,
  dynInitialized: 8 + 48,
  dynVariableFeeControl: 8 + 60,
  dynBinStep: 8 + 64,
  dynVolatilityAccumulator: 8 + 112,
  initSqrtPrice: 8 + 144,
  sqrtPrice: 8 + 448,
  activationPoint: 8 + 464,
  poolStatus: 8 + 473,
};

function u64le(v) {
  const b = Buffer.alloc(8);
  b.writeBigUInt64LE(BigInt(v));
  return b;
}
function u128le(v) {
  const b = Buffer.alloc(16);
  let x = BigInt(v);
  for (let i = 0; i < 16; i++) {
    b[i] = Number(x & 0xffn);
    x >>= 8n;
  }
  return b;
}
function readU128(buf, at) {
  let x = 0n;
  for (let i = 15; i >= 0; i--) x = (x << 8n) | BigInt(buf[at + i]);
  return x;
}

function baseFeeTime({ cliff, mode, periods, frequency, reduction }) {
  const b = Buffer.alloc(32);
  u64le(cliff).copy(b, 0);
  b[8] = mode;
  b.writeUInt16LE(periods, 14);
  u64le(frequency).copy(b, 16);
  u64le(reduction).copy(b, 24);
  return b;
}
function baseFeeRateLimiter({ cliff, increment, duration, maxBps, reference }) {
  const b = Buffer.alloc(32);
  u64le(cliff).copy(b, 0);
  b[8] = 2;
  b.writeUInt16LE(increment, 14);
  b.writeUInt32LE(duration, 16);
  b.writeUInt32LE(maxBps, 20);
  u64le(reference).copy(b, 24);
  return b;
}
function baseFeeMarketCap({ cliff, mode, periods, step, expiration, reduction }) {
  const b = Buffer.alloc(32);
  u64le(cliff).copy(b, 0);
  b[8] = mode;
  b.writeUInt16LE(periods, 14);
  b.writeUInt32LE(step, 16);
  b.writeUInt32LE(expiration, 20);
  u64le(reduction).copy(b, 24);
  return b;
}

function variant(from, name, covers, edit) {
  const buf = Buffer.from(pools[from].data, 'hex');
  edit(buf);
  pools[name] = { covers, data: buf.toString('hex') };
}

const TS = accounts.timestamp;
const SOL_USDC = '8Pm2kZpnxD3hoMmt4bjStX2Pw2Z9abpbHzZxMPqxPmie';
const ONLY_B = 'C7r9jXWiVYmBYR2Jj5YSLiEitUGJPjQXWeg7HPU8NwUk';
const COMPOUNDING = 'DxSBgaYreFNFxGu9TEC17n4Usq5jjy4Zf9djT7RBLrGf';

for (const base of [ONLY_B, SOL_USDC, COMPOUNDING]) {
  const short = base.slice(0, 4);
  variant(base, `${short}-rate-limiter-on`, 'rate limiter inside its window', (b) => {
    baseFeeRateLimiter({ cliff: 10_000_000, increment: 10, duration: 3600, maxBps: 5000, reference: 1_000_000_000 }).copy(b, OFF.baseFee);
    u64le(TS - 100).copy(b, OFF.activationPoint);
  });
  variant(base, `${short}-rate-limiter-off`, 'rate limiter past its window', (b) => {
    baseFeeRateLimiter({ cliff: 10_000_000, increment: 10, duration: 3600, maxBps: 5000, reference: 1_000_000_000 }).copy(b, OFF.baseFee);
    u64le(TS - 10_000).copy(b, OFF.activationPoint);
  });
  variant(base, `${short}-rate-limiter-small-ref`, 'rate limiter, small reference, many steps', (b) => {
    baseFeeRateLimiter({ cliff: 2_500_000, increment: 5, duration: 600, maxBps: 9900, reference: 777_777 }).copy(b, OFF.baseFee);
    u64le(TS - 1).copy(b, OFF.activationPoint);
  });
  variant(base, `${short}-linear-time`, 'linear time scheduler mid-schedule', (b) => {
    baseFeeTime({ cliff: 500_000_000, mode: 0, periods: 100, frequency: 60, reduction: 4_000_000 }).copy(b, OFF.baseFee);
    u64le(TS - 601).copy(b, OFF.activationPoint);
  });
  variant(base, `${short}-linear-time-done`, 'linear time scheduler past its last period', (b) => {
    baseFeeTime({ cliff: 500_000_000, mode: 0, periods: 100, frequency: 60, reduction: 4_000_000 }).copy(b, OFF.baseFee);
    u64le(TS - 1_000_000).copy(b, OFF.activationPoint);
  });
  variant(base, `${short}-exp-time`, 'exponential time scheduler mid-schedule', (b) => {
    baseFeeTime({ cliff: 800_000_000, mode: 1, periods: 50, frequency: 30, reduction: 500 }).copy(b, OFF.baseFee);
    u64le(TS - 331).copy(b, OFF.activationPoint);
  });
  variant(base, `${short}-mcap-linear`, 'linear market-cap scheduler, price above its start', (b) => {
    baseFeeMarketCap({ cliff: 300_000_000, mode: 3, periods: 20, step: 100, expiration: 86_400, reduction: 10_000_000 }).copy(b, OFF.baseFee);
    const sqrt = readU128(b, OFF.sqrtPrice);
    u128le((sqrt * 95n) / 100n).copy(b, OFF.initSqrtPrice);
    u64le(TS - 3600).copy(b, OFF.activationPoint);
  });
  variant(base, `${short}-mcap-exp`, 'exponential market-cap scheduler, price above its start', (b) => {
    baseFeeMarketCap({ cliff: 300_000_000, mode: 4, periods: 40, step: 50, expiration: 86_400, reduction: 300 }).copy(b, OFF.baseFee);
    const sqrt = readU128(b, OFF.sqrtPrice);
    u128le((sqrt * 90n) / 100n).copy(b, OFF.initSqrtPrice);
    u64le(TS - 3600).copy(b, OFF.activationPoint);
  });
  variant(base, `${short}-mcap-expired`, 'market-cap scheduler past expiration', (b) => {
    baseFeeMarketCap({ cliff: 300_000_000, mode: 3, periods: 20, step: 100, expiration: 600, reduction: 10_000_000 }).copy(b, OFF.baseFee);
    u64le(TS - 3600).copy(b, OFF.activationPoint);
  });
  variant(base, `${short}-dynamic`, 'dynamic fee with volatility', (b) => {
    b[OFF.dynInitialized] = 1;
    b.writeUInt32LE(1_000_000, OFF.dynVariableFeeControl);
    b.writeUInt16LE(1, OFF.dynBinStep);
    u128le(350_000n).copy(b, OFF.dynVolatilityAccumulator);
  });
  variant(base, `${short}-dynamic-capped`, 'dynamic fee over the cap', (b) => {
    b[OFF.dynInitialized] = 1;
    b.writeUInt32LE(4_000_000_000, OFF.dynVariableFeeControl);
    b.writeUInt16LE(100, OFF.dynBinStep);
    u128le(10_000_000_000n).copy(b, OFF.dynVolatilityAccumulator);
  });
  variant(base, `${short}-disabled`, 'pool disabled', (b) => {
    b[OFF.poolStatus] = 1;
  });
  variant(base, `${short}-not-active`, 'not yet activated', (b) => {
    u64le(TS + 1000).copy(b, OFF.activationPoint);
  });
}

// ── helpers ──────────────────────────────────────────────────────────────────

function currentPointOf(state) {
  return state.activationType === 1 ? accounts.timestamp : accounts.slot;
}
function run(f) {
  try {
    return f();
  } catch (e) {
    return { error: String((e && e.message) || e) };
  }
}
const s = (bn) => bn.toString();

// A Token-2022 mint with a transfer fee, as @solana/spl-token's Mint carries it.
function transferFeeMint({ olderEpoch, olderMax, olderBps, newerEpoch, newerMax, newerBps }) {
  const tlv = Buffer.alloc(4 + 108);
  tlv.writeUInt16LE(1, 0);
  tlv.writeUInt16LE(108, 2);
  let o = 4 + 64 + 8;
  u64le(olderEpoch).copy(tlv, o);
  u64le(olderMax).copy(tlv, o + 8);
  tlv.writeUInt16LE(olderBps, o + 16);
  o += 18;
  u64le(newerEpoch).copy(tlv, o);
  u64le(newerMax).copy(tlv, o + 8);
  tlv.writeUInt16LE(newerBps, o + 16);
  return { tlvData: tlv };
}
const FEES = {
  newer: { olderEpoch: 0, olderMax: 1_000_000, olderBps: 50, newerEpoch: 500, newerMax: 5_000_000, newerBps: 125 },
  older: { olderEpoch: 0, olderMax: 2_000_000, olderBps: 300, newerEpoch: 5000, newerMax: 5_000_000, newerBps: 125 },
  capped: { olderEpoch: 0, olderMax: 10, olderBps: 100, newerEpoch: 1, newerMax: 10, newerBps: 100 },
  full: { olderEpoch: 0, olderMax: 7, olderBps: 10000, newerEpoch: 1, newerMax: 7, newerBps: 10000 },
};
const EPOCH = 800;

// ── cases ────────────────────────────────────────────────────────────────────

const AMOUNTS = ['1', '777', '123456', '10000003', '5000000000', '1000000000000', '300000000000000', '100000000000000000', '18446744073709551615'];
const SLIPPAGES = [0, 25, 100, 5000];
const DECIMALS = [
  [9, 6],
  [6, 9],
  [6, 6],
];

const swaps = [];
const deposits = [];
const withdraws = [];
const deltas = [];
const fees = [];
const prices = [];

let n = 0;
for (const [addr, p] of Object.entries(pools)) {
  const state = decode('pool', p.data);
  const point = currentPointOf(state);
  for (const aToB of [true, false]) {
    for (const mode of ['ExactIn', 'PartialFill', 'ExactOut']) {
      for (const amount of AMOUNTS) {
        const referrals = mode === 'ExactIn' ? [false, true] : [false];
        for (const hasReferral of referrals) {
          const slippageBps = SLIPPAGES[n % SLIPPAGES.length];
          const [aDec, bDec] = DECIMALS[n % DECIMALS.length];
          n++;
          const params = {
            inputTokenMint: aToB ? state.tokenAMint : state.tokenBMint,
            slippage: slippageBps,
            poolState: state,
            currentPoint: new BN(point),
            tokenADecimal: aDec,
            tokenBDecimal: bDec,
            hasReferral,
            swapMode: sdk.SwapMode[mode],
          };
          if (mode === 'ExactOut') params.amountOut = new BN(amount);
          else params.amountIn = new BN(amount);
          const out = run(() => {
            const q = cp.getQuote2(params);
            const r = {
              amountLeft: s(q.amountLeft),
              includedFeeInputAmount: s(q.includedFeeInputAmount),
              excludedFeeInputAmount: s(q.excludedFeeInputAmount),
              outputAmount: s(q.outputAmount),
              nextSqrtPrice: s(q.nextSqrtPrice),
              claimingFee: s(q.claimingFee),
              compoundingFee: s(q.compoundingFee),
              protocolFee: s(q.protocolFee),
              referralFee: s(q.referralFee),
              priceImpact: q.priceImpact.toString(),
            };
            if (q.minimumAmountOut) r.minimumAmountOut = s(q.minimumAmountOut);
            if (q.maximumAmountIn) r.maximumAmountIn = s(q.maximumAmountIn);
            return r;
          });
          swaps.push({ pool: addr, currentPoint: point, aToB, mode, amount, hasReferral, slippageBps, tokenADecimal: aDec, tokenBDecimal: bDec, out });
        }
      }
    }
  }

  const common = {
    minSqrtPrice: state.sqrtMinPrice,
    maxSqrtPrice: state.sqrtMaxPrice,
    sqrtPrice: state.sqrtPrice,
    collectFeeMode: state.collectFeeMode,
    tokenAAmount: state.tokenAAmount,
    tokenBAmount: state.tokenBAmount,
    liquidity: state.liquidity,
  };
  for (const isTokenA of [true, false]) {
    for (const amount of ['1', '1000', '1000000', '1000000000', '1000000000000']) {
      const out = run(() => {
        const q = cp.getDepositQuote({ ...common, inAmount: new BN(amount), isTokenA });
        return {
          actualInputAmount: s(q.actualInputAmount),
          consumedInputAmount: s(q.consumedInputAmount),
          liquidityDelta: s(q.liquidityDelta),
          outputAmount: s(q.outputAmount),
        };
      });
      deposits.push({ pool: addr, isTokenA, amount, out });
    }
  }
  const liq = BigInt(state.liquidity.toString());
  for (const delta of [1n, liq / 1_000_000n, liq / 1000n, liq / 2n, liq]) {
    const out = run(() => {
      const q = cp.getWithdrawQuote({ ...common, liquidityDelta: new BN(delta.toString()) });
      return { outAmountA: s(q.outAmountA), outAmountB: s(q.outAmountB) };
    });
    withdraws.push({ pool: addr, liquidityDelta: delta.toString(), out });
  }
  for (const [a, b] of [
    ['1000', '1000'],
    ['1000000000', '1000'],
    ['1000', '1000000000'],
    ['123456789012', '98765432109'],
  ]) {
    const out = run(() => s(cp.getLiquidityDelta({ ...common, maxAmountTokenA: new BN(a), maxAmountTokenB: new BN(b), sqrtMinPrice: state.sqrtMinPrice, sqrtMaxPrice: state.sqrtMaxPrice })));
    deltas.push({ pool: addr, maxAmountTokenA: a, maxAmountTokenB: b, out });
  }
  for (const [aDec, bDec] of DECIMALS) {
    prices.push({ pool: addr, tokenADecimal: aDec, tokenBDecimal: bDec, out: run(() => sdk.getPriceFromSqrtPrice(state.sqrtPrice, aDec, bDec).toString()) });
  }
}

// Transfer fees on the input, the output, or both.
const transferFees = [];
for (const addr of [SOL_USDC, COMPOUNDING, ONLY_B]) {
  const state = decode('pool', pools[addr].data);
  const point = currentPointOf(state);
  for (const [feeName, fee] of Object.entries(FEES)) {
    const info = { mint: transferFeeMint(fee), currentEpoch: EPOCH };
    for (const side of ['input', 'output', 'both']) {
      for (const mode of ['ExactIn', 'PartialFill', 'ExactOut']) {
        for (const aToB of [true, false]) {
          for (const amount of ['5000', '10000003', '5000000000']) {
            const params = {
              inputTokenMint: aToB ? state.tokenAMint : state.tokenBMint,
              slippage: 100,
              poolState: state,
              currentPoint: new BN(point),
              tokenADecimal: 9,
              tokenBDecimal: 6,
              hasReferral: false,
              swapMode: sdk.SwapMode[mode],
            };
            if (side !== 'output') params.inputTokenInfo = info;
            if (side !== 'input') params.outputTokenInfo = info;
            if (mode === 'ExactOut') params.amountOut = new BN(amount);
            else params.amountIn = new BN(amount);
            const out = run(() => {
              const q = cp.getQuote2(params);
              const r = { outputAmount: s(q.outputAmount), includedFeeInputAmount: s(q.includedFeeInputAmount), priceImpact: q.priceImpact.toString() };
              if (q.minimumAmountOut) r.minimumAmountOut = s(q.minimumAmountOut);
              if (q.maximumAmountIn) r.maximumAmountIn = s(q.maximumAmountIn);
              return r;
            });
            transferFees.push({ kind: 'swap', pool: addr, fee: feeName, epoch: EPOCH, side, mode, aToB, amount, currentPoint: point, out });
          }
        }
      }
      if (side === 'both') continue;
      const common = {
        minSqrtPrice: state.sqrtMinPrice,
        maxSqrtPrice: state.sqrtMaxPrice,
        sqrtPrice: state.sqrtPrice,
        collectFeeMode: state.collectFeeMode,
        tokenAAmount: state.tokenAAmount,
        tokenBAmount: state.tokenBAmount,
        liquidity: state.liquidity,
      };
      for (const isTokenA of [true, false]) {
        const params = { ...common, inAmount: new BN('1000000000'), isTokenA };
        if (side === 'input') params.inputTokenInfo = info;
        else params.outputTokenInfo = info;
        const out = run(() => {
          const q = cp.getDepositQuote(params);
          return { actualInputAmount: s(q.actualInputAmount), liquidityDelta: s(q.liquidityDelta), outputAmount: s(q.outputAmount) };
        });
        transferFees.push({ kind: 'deposit', pool: addr, fee: feeName, epoch: EPOCH, side, isTokenA, amount: '1000000000', out });
      }
      const delta = (BigInt(state.liquidity.toString()) / 1000n).toString();
      const wparams = { ...common, liquidityDelta: new BN(delta) };
      if (side === 'input') wparams.tokenATokenInfo = info;
      else wparams.tokenBTokenInfo = info;
      const out = run(() => {
        const q = cp.getWithdrawQuote(wparams);
        return { outAmountA: s(q.outAmountA), outAmountB: s(q.outAmountB) };
      });
      transferFees.push({ kind: 'withdraw', pool: addr, fee: feeName, epoch: EPOCH, side, liquidityDelta: delta, out });
    }
  }
}

// Unclaimed fees of every recorded position, against its pool.
for (const [addr, hex] of Object.entries(accounts.positions)) {
  const position = decode('position', hex);
  const pool = position.pool.toBase58();
  const state = decode('pool', pools[pool].data);
  const out = run(() => {
    const f = sdk.getUnClaimLpFee(state, position);
    return { feeTokenA: s(f.feeTokenA), feeTokenB: s(f.feeTokenB) };
  });
  fees.push({ position: addr, pool, out });
}

const golden = {
  note: 'Computed by @meteora-ag/cp-amm-sdk 1.5.0 (MIT) over accounts.json; see golden.js',
  pools,
  positions: accounts.positions,
  swaps,
  deposits,
  withdraws,
  deltas,
  prices,
  transferFees,
  fees,
};
fs.writeFileSync(path.join(here, 'golden.json'), JSON.stringify(golden) + '\n');
const errors = (xs) => xs.filter((x) => x.out && x.out.error).length;
console.log(
  `pools ${Object.keys(pools).length}; swaps ${swaps.length} (${errors(swaps)} errors); deposits ${deposits.length} (${errors(deposits)}); ` +
    `withdraws ${withdraws.length} (${errors(withdraws)}); deltas ${deltas.length}; prices ${prices.length}; ` +
    `transfer fees ${transferFees.length} (${errors(transferFees)}); position fees ${fees.length} (${errors(fees)})`,
);
