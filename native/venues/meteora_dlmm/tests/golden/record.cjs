// The reference side was recorded from the retired Gateway (gateway-condor-agents);
// re-recording it needs a gateway-condor-agents checkout.
// Golden vectors from @meteora-ag/dlmm 1.7.5 (the SDK Gateway builds with),
// recorded once and committed; the SDK is not a dependency of this crate.
//
//   node native/venues/meteora_dlmm/tests/golden/record.cjs \
//       ~/gateway-condor-agents/node_modules > native/venues/meteora_dlmm/tests/golden/vectors.json
const path = require("path");
const modules = process.argv[2];
const dlmm = require(path.join(modules, "@meteora-ag/dlmm"));
const { BN } = require(path.join(modules, "@coral-xyz/anchor"));

const s = (bn) => bn.toString();
const out = { strategies: [], slippage: [] };

// Distributions: every strategy over bid-only, ask-only and both-sided ranges.
const pools = [
  { binStep: 4, activeId: -5331 },
  { binStep: 100, activeId: -214 },
  { binStep: 25, activeId: 1234 },
];
const ranges = [
  [-69, 0], [-34, 34], [0, 69], [1, 69], [-69, -1], [-10, 10], [-3, 5], [0, 0], [-139, 0], [-60, 67],
];
const amounts = [
  ["1000000000", "118000000"],
  ["50000000", "0"],
  ["0", "5000000"],
  ["123456789", "987654321"],
  ["7", "13"],
];
for (const { binStep, activeId } of pools) {
  for (const [minDelta, maxDelta] of ranges) {
    for (const [ax, ay] of amounts) {
      for (const strategyType of [0, 1, 2]) {
        const builder = dlmm.getLiquidityStrategyParameterBuilder(strategyType);
        let p;
        try {
          p = dlmm.buildLiquidityStrategyParameters(
            new BN(ax), new BN(ay), new BN(minDelta), new BN(maxDelta),
            new BN(binStep), false, new BN(activeId), builder,
          );
        } catch (e) {
          out.strategies.push({ binStep, activeId, minDelta, maxDelta, ax, ay, strategyType, error: String(e.message || e) });
          continue;
        }
        const bins = dlmm.toAmountIntoBins(
          new BN(activeId), new BN(minDelta), new BN(maxDelta), p.deltaX, p.deltaY, p.x0, p.y0,
          new BN(binStep), false,
        );
        out.strategies.push({
          binStep, activeId, minDelta, maxDelta, ax, ay, strategyType,
          x0: s(p.x0), y0: s(p.y0), deltaX: s(p.deltaX), deltaY: s(p.deltaY),
          bins: bins.map((b) => [b.binId.toNumber(), s(b.amountX), s(b.amountY)]),
        });
      }
    }
  }
}

// Deposit slippage bounds.
for (const amount of ["0", "1", "999", "1000000", "123456789012345678", "18000000000000000000"]) {
  for (const pct of [0.01, 0.5, 1, 1.5, 2, 5, 100]) {
    out.slippage.push({ amount, pct, max: s(dlmm.getSlippageMaxAmount(new BN(amount), pct)) });
  }
}
process.stdout.write(JSON.stringify(out) + "\n");
