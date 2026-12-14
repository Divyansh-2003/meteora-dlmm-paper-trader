# Public Meteora DLMM LP traders: methods, evidence, and testable variants

Research date: 2026-12-15. Scope: people who publicly document providing liquidity on Meteora DLMM (X threads/articles, YouTube, personal sites, open-source bots). Every method below is reconstructed from the cited primary source; where a parameter is my inference it is marked *(inferred)*. Machine-readable variants are in [`strategies/research_variants.yaml`](../../strategies/research_variants.yaml).

## TL;DR

1. Almost every documented edge is the same trade: **one-sided SOL (quote-side) liquidity placed below the price of a memecoin that just pumped**, earning dynamic fees on the dump and exiting on the first bounce. Variants differ in range width (−10% to −94%), shape (Spot / Curve / Bid-Ask), layering, and exit trigger.
2. Only **one** source publishes an audited-style, month-by-month record with losing months and a stated methodology (Michael Zogot's Layer Cake coaching wallet: +98.9% summed over 12 months, 77.4% win rate, 1,121 closed positions). The wallet address is not given in the sources read, so even this is **self-reported**.
3. Everything else is screenshots of single winning positions, bootcamp/education content from people affiliated with Meteora / LP Army, or referral-linked marketing. Treat those as hypotheses, not evidence.
4. Independent evidence on concentrated-liquidity LPs (Uniswap v3) finds LPs lose to HODL in aggregate. Meteora's dynamic fee (up to 10%) on high-volatility memecoins is the plausible reason these strategies may differ — that is exactly what the paper trader should measure.
5. Win rate is a misleading headline here: Zogot's own table shows avg win ~+3% vs avg loss −5% to −15% and single losses of −69% to −100%. Tail losses (rugs, slow bleeds) decide PnL.

## DLMM mechanics the simulator must get right

Source: [Meteora docs — DLMM formulas](https://docs.meteora.ag/core-products/dlmm/formulas), [strategies](https://docs.meteora.ag/core-products/dlmm/strategies-and-use-cases).

- Bin price: `P_i = (1 + binStep/10_000)^i`. Each bin is constant-sum (`L = P·x + y`), zero price impact inside a bin.
- Fee: `min(baseFee + variableFee, 10%)`; `baseFee = baseFactor·binStep·10·10^powerFactor` (1e9 precision); `variableFee = ceil(variableFeeControl·(volatilityAccumulator·binStep)^2 / 1e11)`; accumulator grows with bins crossed and decays by `filter_period`/`decay_period`/`reduction_factor`. Fees go only to liquidity in the active bin; protocol keeps up to 25%.
- Shapes: Spot (uniform), Curve (concentrated at centre), Bid-Ask (concentrated at edges). One-sided SOL below price = a laddered buy wall; one-sided token above price = laddered sell wall.
- **Traders quote pools as "bin step / base fee"** (e.g. "100/2" = 100 bps step, 2% base fee; "200/10%"). **"100 bins" in Evil Panda's posts means bin step 100, not 100 bins.** Range depth for a one-sided position below price is `1 − (1+binStep/1e4)^−nBins`:

| bin step | bins | range below price |
| --- | --- | --- |
| 100 | 10 / 15 / 20 | −9.5% / −13.9% / −18.0% |
| 100 | 69 (UI default) | −49.7% |
| 125 | 69 | −57.6% |
| 200 | 69 | −74.5% |
| 250 | 69 | −81.8% |
| 100 | 140 | −75.2% |
| 100 | 198 / 232 / 283 | −86% / −90% / −94% |

These match the percentages the traders quote (49/57/73/81%, −74% for 140 bins), which is a useful sanity check on our bin math.

## Trader profiles

Evidence grade: **A** = verifiable on-chain record; **B** = self-reported aggregate record with stated methodology incl. losses; **C** = method documented plus anecdotal single-trade screenshots; **D** = marketing / unverifiable return claims.

### 1. Logical TA / "Evil Panda" (@EvilPanda, formerly @tendorian9) — grade C
Posts as part of Meteora Indonesia / LP Army ([hub page](https://www.lparmy.com/tendorian9)). Most precisely specified strategy in the sample.
- **Screening** ([coins to avoid, Feb 2026](https://en.rattibha.com/thread/2019606663280619857); [screening thread](https://en.rattibha.com/thread/1949828443706904881); [Bootcamp #7 summary](https://en.rattibha.com/thread/2004311197995446725)): Dexscreener MC ≥ $250k and 24h vol ≥ $1M, sort by age; skip no logo/socials, political/celebrity/"justice for"/animal-celebrity/dev (BAGS) coins, vamp coins, CTO coins, Bubblemaps clusters. GMGN: total fees > 30 (< 20 = scam, > 50 "safe"), top10 < 30%, dev < 5% (ideally 0), insiders < 10%, phishing < 30%, bundling < 60%, LP burnt.
- **Entry**: 15m chart, price breaks above Supertrend / near ATH. No TA for entry otherwise ([Q&A #2](https://www.youtube.com/watch?v=zlVsEigOOnk)).
- **Range/shape**: one-sided SOL, −86% to −94% on 80/100/125 bin-step pools. Bootcamp summary says Spot or Bid-Ask "is up to you"; in Q&A #2 he says he personally has "never used bid-ask". Earlier pool-selection method ([Jul 2025 thread](https://xitter.cf/tendorian9/status/1950221325680988204)): draw fib from ATH to 0 at 0.51/0.43/0.27/0.19 (= 100/125/200/250 bin-step × 69 bins), pick the first pool whose bottom is below the 15m Supertrend support; 10% fee pool for new coins.
- **Monitoring**: 15m only; does not touch fees until close.
- **Exit**: on the first bounce, confluence of 2 indicators on 15m: RSI(2) close > 90 **and** (close > Bollinger upper **or** first green MACD histogram). Re-enter only on a new ATH. Cut immediately if a rug is recognised.
- **Sizing**: split the stack into at least 6 positions; increase size only after a day with 100% wins, otherwise hold size; no new positions after 6pm; no revenge trades after a loss.
- **Evidence**: method fully public; results are screenshots and anecdotes ("last rug I suffered", "closed early at >100%"). No aggregate record.

### 2. Michael Zogot (@MichaelZogot) — grade B (best available)
#3 on LP Army leaderboard, builds DLMM Alert, posts referral links. Site: [michaelzogot.xyz](https://www.michaelzogot.xyz/posts/).
- **Layer Cake** ([playbook](https://www.michaelzogot.xyz/posts/layer-cake-strategy/), [video](https://www.youtube.com/watch?v=dnO2k5nGx1A)): token in a real uptrend (HH/HL); top signals = no new HH, bearish RSI divergence on higher TF, channel break. One-sided SOL **Bid-Ask**, bin step 100, 140 bins (−74/−75%), range middle (or lower part) on a support "looked left". Layer 2 when price is 50–60% into layer 1's range, same width, same or **2×** size; usually 2–3 layers. Close top layer first on the bounce, ideally at old support turned resistance. "Volume down, TVL down, MC down → cake is finished, close everything." No re-entry FOMO.
- **Upgrades**: two-sided Spot at the lower edge of the upper layer to fill the gap (claims ~50% less IL on the bounce); Spot layer when expecting chop; layering across bin-step pools.
- **Spot variant** ([post](https://www.michaelzogot.xyz/posts/meteora-spot-strategy/)): avoids MC < $10M (< $3M "dangerous" → Layer Cake or −80/−90% range); 24h liquidity:volume ≥ 1:2 (ideal 1:4); bin step 20 stretched ≥ 2× / up to −32% (SOL, ZEC), or 138 bins instead of 69; keep the 50% mark of the range on visible support (IL accelerates past it).
- **Risk/sizing** ([guide](https://www.michaelzogot.xyz/posts/ultimate-meteora-lp-guide/)): ≤ 20% of stack per position; < $1M MC = degen, one-sided only; avoid whales > 50%; keep 0.5–1 SOL aside for fees.
- **Evidence**: [track-record dashboard](https://layercake.83-169-6-234.sslip.io/) (data as of 2026-12-01): fixed 22.5→25 SOL stack, closed positions only (from LP Agent), Dec 2025–Nov 2026: **+98.9% (sum of monthly %, not compounded), 868W/253L = 77.4%, 9 green / 3 red months**, worst month −14.1%, avg loss −0.65% to −15.19%, worst trades −100% (RNGR), −82% (CONTRA), −69% (RNUT). Includes losers and red months — strong point. Weaknesses: wallet address not disclosed in what I read; open positions excluded (losers held open are invisible); "dust and old leftovers" excluded from % stats; summed not compounded; his own [Nov 2026 article](https://www.michaelzogot.xyz/posts/) says DLMM fees fell ~70% since Sept.

### 3. yunus (@0xyunss) / Meridian bot — grade C (method) / D (income claim)
- **Thread** ([May 2026](https://threadnavigator.com/thread/1974820609873096837/)): (a) **Heart Attack** — runner with MC > $5M (*"5mcap"*) and ~$1M volume per 5m; 5–20 bins on a 100/2 pool (−10% to −15%), one-sided SOL Spot/Curve (two-sided if up-only); exit at +2–5% within 1–3 minutes. (b) **Post-dump Spot** — after the first dump, wait for retrace, one-sided SOL Spot −35% to −49%; hold for hours while volume/community active, target +10–30%. (c) **Bid-Ask flip** — one-sided SOL Bid-Ask −20% to −25% opened at the top; once SOL has converted to token, withdraw and re-add the token one-sided (Spot/Bid-Ask) above.
- **Open-source bot** ([yunus-0x/meridian](https://github.com/yunus-0x/meridian), [config](https://raw.githubusercontent.com/yunus-0x/meridian/main/user-config.example.json)): the most concrete parameter set in public. Entry trigger = ≥ 2 tracked "smart" LP wallets adding ≥ 0.1 SOL quote-side liquidity to the same mint within 120 s, price moved ≤ 5% since. Filters: TVL $10k–150k, MC $150k–10M, holders ≥ 500, organic score ≥ 60, bin step 80–125, fee/active-TVL ≥ 0.05, token fees ≥ 30 SOL, top10 ≤ 60%, bot holders ≤ 30%, fee/TVL 24h ≥ 7. Position: Bid-Ask, 35–69 bins below, 0.5 SOL or 35% of balance, max 3 positions. Exit: TP +5% with trailing (arm +3%, give back 1.5%), SL −50%, close if > 10 bins out of range for 30 min, 12 h cooldown after 3 OOR/repeat deploys, 10 min management loop. Ships in shadow (dry-run) mode by default.
- **Evidence**: claims ~$1.5k/month from the agent ([Indonesian tutorial](https://www.youtube.com/watch?v=V3zRR-rAcy0)); unverified. Thread shows "+13%" screenshots.

### 4. Smuff (@smuffalog, Meteora PH team) — grade C
- **Dip Hunter** ([pinned post](https://nitter.cf/smuffalog)): don't enter at ATH; plot fib on the pump, place a narrow Spot (or Bid-Ask) range on the 0.5–0.618 retracement (follower variant: second range 0.618–0.786); hit-and-run, exit on the relief bounce. Claims "+17.33% in 10 minutes"; follower "+30.74% combined". Screenshots only.

### 5. satsmonkes (@satsmonkes) — grade C
[Hub page](https://www.lparmy.com/satsmonkes). One-sided SOL Spot "full range" (69 bins) on short timeframes, **fixed +5% take-profit**, quick exits; Heart Attack on aggressive first legs ("exited +14% in minutes"); SOL/USDC single-sided back-and-forth in fear markets.

### 6. Lochie (@lochiejarvis201, self-described Meteora intern) — grade C
[Hub](https://www.lparmy.com/lochie); [20–30% fee play](https://meme-insider.com/en/article/high-risk-meteora-dlmm-strategy-20-30-fees-solana-meme-tokens): one-sided SOL on a one-way pumper earned almost nothing (+$1 after reopening), so switched to 50/50 Spot −20%/+40%, claiming fees every ~30 s and recycling them into a one-sided Bid-Ask at the +40% edge; 5 SOL → +1.15 SOL in < 15 min. He says he uses it "~1% of the time". Useful as a **negative** finding: SOL-only below price earns nothing on a straight-up move.

### 7. Others (methods only, grade C/D)
- **Narko** (@narkokek, LP Army educator): Bid-Ask-Flip thread (SOL-side bid at the top → token-side ask after conversion), DLMM as slippage-free DCA exit tool. [Hub](https://www.lparmy.com/narko); flow also in [bootcamp recap](https://meteora-dlmm-recap.vercel.app/day-2/).
- **Meteora / LP Army "Anti-Sawtooth"** ([Meteora thread via Meme Insider](https://meme-insider.com/en/article/new-dlmm-strategy-the-anti-sawtooth-strategy)): two adjacent one-sided Bid-Ask positions (80% of capital) plus 20% Curve added to the second to smooth the gap between them. Protocol marketing; no results.
- **Sinagster** (@sinag_crypto, Meteora PH lead, referral code): one-sided SOL **Curve** — narrow on old coins with 1H–4H uptrend, wide on new coins with sub-hour uptrend ([post](https://www.nitter.gq/sinag_crypto/status/2127446317450600806)).
- **molu** (@molusol): bear-market Bid-Ask on plays with MC ≥ $500k, ≥ 100 holders, TVL ≥ $10k ([hub](https://www.lparmy.com/molu)).
- **YouTube marketing**: ["$300/day"](https://www.youtube.com/watch?v=B3Fd16CRiqw), ["100% Win Rate"](https://www.youtube.com/watch?v=zqb3Pm3jWu4), ["Best DLMM yield farming"](https://www.youtube.com/watch?v=O9qyzG4-osc) (Tokleo filter: age ≥ 100 h, coin in a dip, 2% pool, bid-ask). Grade D; one useful concrete filter (token age ≥ 4–5 days).

## Evidence vs marketing

| Claim type | Examples | How to treat |
| --- | --- | --- |
| Monthly record incl. losses, stated method | Zogot dashboard | Best prior; still self-reported, survivorship (open positions excluded) |
| Single-trade screenshots | Evil Panda, Smuff +17%, satsmonkes +14%, yunus +13%, Lochie +23% | Selection bias: winners get posted. Use only to extract parameters |
| Income / win-rate headlines | "$300/day", "100% win rate", "$1.5k/month" | Marketing; ignore numbers |
| Affiliation | Evil Panda (Meteora IDN lead), Sinagster/Smuff (Meteora PH), Lochie (intern), Narko/Zogot (LP Army content), referral links, paid LP Army challenges | Incentive to promote LPing; does not invalidate methods |

Independent counter-evidence:
- Loesch et al., [Impermanent Loss in Uniswap v3](https://arxiv.org/abs/2111.09192): 17 pools, fees $199.3M vs IL $260.1M; more active LPs did not outperform.
- Cartea, Drissi, Monga, [Predictable losses of liquidity provision](https://doi.org/10.1080/1350486x.2023.2277957): LP in CFMs/CLMMs is "loss-leading" on Uniswap v3 data.
- Heimbach, Schertenleib, Wattenhofer, [Risks and returns of Uniswap v3 LPs](https://doi.org/10.1145/3558535.3559772).
- On-chain cross-check is possible: Dune [DLMM PnL v4 wallet leaderboard](https://dune.com/kagren0/dlmm-pnl-v4-wallet-leaderboard-last-30-days) (gains vs HODL per wallet) and the self-priced longtail query [8033831](https://dune.com/queries/8033831).

## Common patterns → simulator requirements

1. **Quote-side below price** dominates. The simulator must model one-sided SOL deposits converting to token as price falls, and fees accruing only in the active bin.
2. **Dynamic fee matters**: entries are timed to high volatility (post-ATH dumps) when the variable fee is high. Replaying `volatility_accumulator` per swap (or at least per bin crossing) is required; a flat base-fee model will understate returns for these strategies.
3. **Fee share depends on competing liquidity in the same bins**. Our position's share = our liquidity / total bin liquidity at each swap. Thick-TVL pools dilute fees (yunus and Smuff explicitly target low TVL / narrow ranges).
4. **Exit triggers are price-chart signals on 15m/5m candles** (RSI(2), BB(20,2), MACD, Supertrend) or fixed % PnL (TP +2–5%, trailing). Needs OHLCV from swaps.
5. **Rugs/tail risk**: several sources lose −70% to −100% on single positions. Backtests must include dead/rugged pools (no survivorship filter) and realistic exit slippage when liquidity vanishes.
6. **Costs**: ~0.01–0.03 SOL gas per close/swap/open cycle ([met.guide](https://met.guide/guides/rebalancing-in-range)); position rent; swap spread when converting token back to SOL.

## Proposed tests (priority order)

1. **EP-SPOT-WIDE vs LC-BIDASK-LAYERED** on the same universe (MC ≥ $250k, 24h vol ≥ $1M, near-ATH trigger): the two most-specified strategies, opposite shape choices. Sweep range depth (−50/−74/−86/−94%) × shape (Spot/Bid-Ask/Curve).
2. **Exit ablation**: RSI(2)>90 + BB/MACD confluence vs fixed TP +5% vs trailing TP vs "bounce to old support" vs time stop. Same entries.
3. **Layering**: single position vs 2-layer (layer 2 at 50–60% into range, 1× vs 2× size).
4. **Screening filter value**: run with and without the GMGN-style holder filters (top10, dev, insiders, bundling, total fees) to measure how much they cut tail losses.
5. **Heart Attack / Dip Hunter** (narrow, minutes-long): only if the data has swap-level resolution; otherwise mark untestable.
6. **Meridian smart-wallet trigger**: requires tracking LP-add events of chosen wallets — testable from on-chain `addLiquidity` events.

Report per variant: net SOL PnL vs HODL-SOL, fee income vs IL split, win rate, avg win/avg loss, worst-trade, max drawdown, % of positions ending fully converted to token, time in range.
