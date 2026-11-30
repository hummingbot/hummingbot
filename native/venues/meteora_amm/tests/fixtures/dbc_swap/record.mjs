// The reference side was recorded from the retired Gateway (gateway-condor-agents);
// re-recording it needs a gateway-condor-agents checkout.
// Record the DBC SDK's swap quotes as golden vectors for src/dbc/math.
//
// Run once, by hand, after fetch_accounts.py:
//
//   DBC_SDK_NODE_MODULES=~/gateway-condor-agents-wt/for-b2/node_modules \
//     node native/venues/meteora_amm/tests/fixtures/dbc_swap/record.mjs
//
// DBC_SDK_NODE_MODULES is a node_modules holding
// @meteora-ag/dynamic-bonding-curve-sdk (1.5.12, what Gateway runs; its math
// is 1.5.13's), @coral-xyz/anchor and bn.js. Writes vectors.json: for every
// pool in accounts.json, swapQuote2 over both directions, the three swap
// modes, amounts across the scale, and a spread of current points, referral,
// first-swap fee and slippage; and fresh-pool quotes (getQuoteFromInputAmount /
// getQuoteFromOutputAmount) on configs buildCurveWithMarketCap makes.

import { createRequire } from 'node:module';
import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const modules = process.env.DBC_SDK_NODE_MODULES;
if (!modules) throw new Error('set DBC_SDK_NODE_MODULES to a node_modules with the DBC SDK');
const require = createRequire(join(modules, 'noop.js'));
const sdk = require('@meteora-ag/dynamic-bonding-curve-sdk');
const { BorshAccountsCoder } = require('@coral-xyz/anchor');
const BN = require('bn.js');

const coder = new BorshAccountsCoder(sdk.DynamicBondingCurveIdl);
// The coder answers the IDL's snake_case; the SDK reads camelCase, as an
// Anchor Program decodes it.
const camel = (s) => s.replace(/_([a-z0-9])/g, (_, c) => c.toUpperCase());
function camelize(v) {
  if (Array.isArray(v)) return v.map(camelize);
  if (v && typeof v === 'object' && v.constructor === Object) {
    return Object.fromEntries(Object.entries(v).map(([k, x]) => [camel(k), camelize(x)]));
  }
  return v;
}
const accounts = JSON.parse(readFileSync(join(here, 'accounts.json'), 'utf8'));

const pow10 = (k) => new BN(10).pow(new BN(k));
const range = (lo, hi) => Array.from({ length: hi - lo + 1 }, (_, i) => lo + i);
const odd = [new BN('123456789'), new BN('3141592653'), new BN('27182818284'), new BN('999999999999')];
const AMOUNTS = {
  buyIn: [...range(0, 13).map(pow10), ...odd],
  sellIn: [...range(0, 17).map(pow10), ...odd, new BN('18446744073709551615')],
  buyOut: [...range(0, 16).map(pow10), ...odd],
  sellOut: [...range(0, 13).map(pow10), ...odd],
};
// [offset from activation, referral, first-swap fee, slippage bps]
const SETTINGS = [
  [0, false, false, 0],
  [1, false, false, 1],
  [60, true, false, 100],
  [3_600, false, true, 250],
  [86_401, true, false, 50],
  [10_000_000, false, false, 10_000],
];

// A quote as an array in this order (null where the mode sets no bound); a
// refusal as the SDK's message.
const RESULT_FIELDS = [
  'amountLeft',
  'includedFeeInputAmount',
  'excludedFeeInputAmount',
  'outputAmount',
  'nextSqrtPrice',
  'tradingFee',
  'protocolFee',
  'referralFee',
  'minimumAmountOut',
  'maximumAmountIn',
];

function attempt(fn) {
  try {
    const result = fn();
    return RESULT_FIELDS.map((k) => (result[k] === undefined || result[k] === null ? null : result[k].toString()));
  } catch (e) {
    return String(e?.message ?? e);
  }
}

const vectors = [];
for (const [label, acct] of Object.entries(accounts)) {
  const virtualPool = camelize(coder.decode('VirtualPool', Buffer.from(acct.pool_data, 'base64')));
  const config = camelize(coder.decode('PoolConfig', Buffer.from(acct.config_data, 'base64')));
  const activation = new BN(virtualPool.poolState.activationPoint);
  for (const swapBaseForQuote of [false, true]) {
    for (const [mode, key] of [
      [sdk.SwapMode.ExactIn, swapBaseForQuote ? 'sellIn' : 'buyIn'],
      [sdk.SwapMode.PartialFill, swapBaseForQuote ? 'sellIn' : 'buyIn'],
      [sdk.SwapMode.ExactOut, swapBaseForQuote ? 'sellOut' : 'buyOut'],
    ]) {
      for (const amount of AMOUNTS[key]) {
        for (const [offset, hasReferral, eligible, slippageBps] of SETTINGS) {
          const currentPoint = activation.add(new BN(offset));
          const params = {
            virtualPool,
            config,
            swapBaseForQuote,
            swapMode: mode,
            hasReferral,
            eligibleForFirstSwapWithMinFee: eligible,
            currentPoint,
            slippageBps,
            ...(mode === sdk.SwapMode.ExactOut ? { amountOut: amount } : { amountIn: amount }),
          };
          const quote = attempt(() => new sdk.PoolService(null, 'confirmed').swapQuote2(params));
          vectors.push([
            label,
            swapBaseForQuote,
            mode,
            amount.toString(),
            currentPoint.toString(),
            hasReferral,
            eligible,
            slippageBps,
            quote,
          ]);
        }
      }
    }
  }
}

// Fresh pools: configs a launch would create, quoted before they exist.
// DBC's builder rounds the pool's base side short on some caps ("Not enough
// liquidity"); a raw unit more of leftover at a time fixes it, as Gateway does.
function freshConfig(terms) {
  let last;
  for (let extra = 0; extra <= 256; extra++) {
    try {
      return buildFresh(terms, (Math.floor(terms.supply / 2) + extra) / 1_000_000);
    } catch (e) {
      if (!/Not enough liquidity/.test(String(e?.message))) throw e;
      last = e;
    }
  }
  throw last;
}

function buildFresh({ quoteDecimals, initialMarketCap, migrationMarketCap, supply, baseFee, dynamicFee, collectFeeMode }, leftover) {
  return sdk.buildCurveWithMarketCap({
    token: {
      tokenType: sdk.TokenType.Token2022,
      tokenBaseDecimal: sdk.TokenDecimal.SIX,
      tokenQuoteDecimal: quoteDecimals,
      tokenAuthorityOption: sdk.TokenAuthorityOption.Immutable,
      totalTokenSupply: supply,
      leftover,
    },
    fee: {
      baseFeeParams: baseFee,
      dynamicFeeEnabled: dynamicFee,
      collectFeeMode,
      creatorTradingFeePercentage: 100,
      poolCreationFee: 0,
      enableFirstSwapWithMinFee: false,
    },
    migration: {
      migrationOption: sdk.MigrationOption.MET_DAMM_V2,
      migrationFeeOption: sdk.MigrationFeeOption.FixedBps100,
      migrationFee: { feePercentage: 0, creatorFeePercentage: 0 },
    },
    liquidityDistribution: {
      partnerPermanentLockedLiquidityPercentage: 100,
      partnerLiquidityPercentage: 0,
      creatorPermanentLockedLiquidityPercentage: 0,
      creatorLiquidityPercentage: 0,
    },
    lockedVesting: {
      totalLockedVestingAmount: 0,
      numberOfVestingPeriod: 0,
      cliffUnlockAmount: 0,
      totalVestingDuration: 0,
      cliffDurationFromMigrationTime: 0,
    },
    activationType: sdk.ActivationType.Timestamp,
    initialMarketCap,
    migrationMarketCap,
  });
}

const flat = (bps) => ({
  baseFeeMode: sdk.BaseFeeMode.FeeSchedulerLinear,
  feeSchedulerParam: { startingFeeBps: bps, endingFeeBps: bps, numberOfPeriod: 0, totalDuration: 0 },
});
const scheduled = (mode) => ({
  baseFeeMode: mode,
  feeSchedulerParam: { startingFeeBps: 5_000, endingFeeBps: 100, numberOfPeriod: 60, totalDuration: 600 },
});
const FRESH = {
  sol_flat_100: { quoteDecimals: 9, initialMarketCap: 20, migrationMarketCap: 200, supply: 1_000_000, baseFee: flat(100), dynamicFee: true, collectFeeMode: 0 },
  usdc_flat_25: { quoteDecimals: 6, initialMarketCap: 2_000, migrationMarketCap: 32_000, supply: 1_000_000_000, baseFee: flat(25), dynamicFee: false, collectFeeMode: 0 },
  sol_linear_schedule: { quoteDecimals: 9, initialMarketCap: 30, migrationMarketCap: 500, supply: 1_000_000_000, baseFee: scheduled(sdk.BaseFeeMode.FeeSchedulerLinear), dynamicFee: true, collectFeeMode: 0 },
  sol_exp_schedule_outputfee: { quoteDecimals: 9, initialMarketCap: 10, migrationMarketCap: 85, supply: 100_000_000, baseFee: scheduled(sdk.BaseFeeMode.FeeSchedulerExponential), dynamicFee: false, collectFeeMode: 1 },
};

const fresh = [];
for (const [label, terms] of Object.entries(FRESH)) {
  let config;
  try {
    config = freshConfig(terms);
  } catch (e) {
    throw new Error(`${label}: ${e.message}`);
  }
  const pool = new sdk.PoolService(null, 'confirmed');
  const quotes = [];
  for (const swapBaseForQuote of [false, true]) {
    for (const [mode, key] of [
      [sdk.SwapMode.ExactIn, swapBaseForQuote ? 'sellIn' : 'buyIn'],
      [sdk.SwapMode.PartialFill, swapBaseForQuote ? 'sellIn' : 'buyIn'],
      [sdk.SwapMode.ExactOut, swapBaseForQuote ? 'sellOut' : 'buyOut'],
    ]) {
      for (const amount of AMOUNTS[key]) {
        for (const slippageBps of [0, 200]) {
          const quote = attempt(() =>
            mode === sdk.SwapMode.ExactOut
              ? pool.getQuoteFromOutputAmount({ config, swapBaseForQuote, amountOut: amount, slippageBps })
              : pool.getQuoteFromInputAmount({ config, swapBaseForQuote, amountIn: amount, swapMode: mode, slippageBps }),
          );
          quotes.push([swapBaseForQuote, mode, amount.toString(), slippageBps, quote]);
        }
      }
    }
  }
  fresh.push({
    case: label,
    config: {
      sqrt_start_price: config.sqrtStartPrice.toString(),
      migration_quote_threshold: config.migrationQuoteThreshold.toString(),
      collect_fee_mode: config.collectFeeMode,
      base_fee: {
        cliff_fee_numerator: config.poolFees.baseFee.cliffFeeNumerator.toString(),
        first_factor: config.poolFees.baseFee.firstFactor,
        second_factor: config.poolFees.baseFee.secondFactor.toString(),
        third_factor: config.poolFees.baseFee.thirdFactor.toString(),
        base_fee_mode: config.poolFees.baseFee.baseFeeMode,
      },
      dynamic_fee: config.poolFees.dynamicFee
        ? {
            bin_step: config.poolFees.dynamicFee.binStep,
            variable_fee_control: config.poolFees.dynamicFee.variableFeeControl,
          }
        : null,
      curve: config.curve.map((p) => [p.sqrtPrice.toString(), p.liquidity.toString()]),
    },
    migration_sqrt_price: sdk.getMigrationThresholdPrice(config.migrationQuoteThreshold, config.sqrtStartPrice, config.curve).toString(),
    quotes,
  });
}

writeFileSync(
  join(here, 'vectors.json'),
  JSON.stringify({
    sdk: '1.5.12',
    result_fields: RESULT_FIELDS,
    pool_fields: ['case', 'swap_base_for_quote', 'mode', 'amount', 'current_point', 'has_referral', 'eligible', 'slippage_bps', 'result'],
    fresh_fields: ['swap_base_for_quote', 'mode', 'amount', 'slippage_bps', 'result'],
    pools: vectors,
    fresh,
  }) + '\n',
);
console.log(`${vectors.length} pool vectors, ${fresh.reduce((n, f) => n + f.quotes.length, 0)} fresh vectors`);
