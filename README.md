# meteora-dlmm-paper-trader

Read-only Meteora DLMM strategy backtester and live paper trader for SOL-sided liquidity positions.

It cannot trade. There is no wallet, key, signing library or transaction code in the package; the only network
access is HTTPS GET to public data hosts plus three account-reading Solana RPC methods
(`getAccountInfo`, `getMultipleAccounts`, `getSlot`). `tests/test_read_only.py` enforces this.

## Run it

Python 3.10+, standard library only (`pip install pytest ruff` for the checks).

```bash
python3 -m dlmm_paper --db paper.sqlite live                       # live paper trading until Ctrl-C
python3 -m dlmm_paper --db paper.sqlite live --minutes 60 --run tonight
scripts/collect_until.sh "2026-12-15 10:00 IST" paper.sqlite       # keep it running until a wall-clock time
python3 -m dlmm_paper --db paper.sqlite report --run tonight       # summary of a run
python3 -m dlmm_paper --db out.sqlite replay --from-db paper.sqlite  # re-run strategies over recorded samples
python3 -m dlmm_paper --db bt.sqlite backtest --universe 20 --hours 24  # replay public 1-minute candles
python3 -m dlmm_paper --db h.sqlite --books all history --days 60    # 60-day replay of every qualifying pool
python3 -m dlmm_paper --books all --db paper.sqlite live           # default books plus the research variants
python3 -m dlmm_paper config > my.json                             # dump defaults; edit; pass with --config my.json
python3 -m pytest -q
```

Create a file named `PAUSE` in the working directory to stop new entries (open positions are still managed);
delete it to resume. Entries also pause by themselves when data is stale.

## Recording on GitHub Actions

`.github/workflows/record.yml` keeps the live paper recorder running without a server. It uses no secrets and
no wallet. Start it once from the Actions tab ("record", Run workflow); stop it by disabling the workflow.

- Each run records one 5.5-hour segment (run name `actions-v1`, all books) and uploads it as the artifact
  `segment-<run id>-<attempt>`: the gzipped SQLite ledger, the summary JSON and the positions CSV. Artifacts are kept 90 days.
- Balances and positions pass to the next segment through the `ledger-state` artifact, so P&L is cumulative
  and each segment's `positions` table holds every position so far. Signals, samples and bin snapshots are per segment.
- A run starts its successor when it ends; an hourly schedule restarts the chain if a run dies.
- At each handover about a minute is not sampled. Open positions carry over and are still managed.
- Every 30 minutes a run also uploads the ledger written so far as `checkpoint-<run id>-<attempt>` (kept 7 days,
  each upload replacing the last), so a running segment can be inspected and its log lines show up step by step.
- A run that is killed before it finishes leaves only its last checkpoint, and the next run resumes balances and
  positions from the state before that run, not from the checkpoint.
- Continuous recording uses about 43,000 runner minutes a month: free on a public repository, far over the
  free allowance on a private one.

## What it does

- **Live**: every 15 s it reads all SOL-paired pools passing a volume/TVL filter from the Meteora Data API, stores
  each sample, and feeds the strategy books. In the background it snapshots on-chain bin liquidity for the 20 most
  active pools plus every pool with an open position.
- **Books** (`dlmm_paper/config.py`): Spot at 30 %, 50 % and 70 % below price, a support-anchored Spot, a defensive
  bid-ask at 75 %, and a slow-cook book. Each runs with a $10, $100 and $1,000 virtual wallet side by side.
- **Research books** (`--books research` or `all`): nine of the twelve variants in
  `strategies/research_variants.yaml` as `rv_*` books, keeping each variant's range, shape, bin step, sizing and
  numeric exits. All of them enter on the engine's 5-minute volume trigger; the chart-indicator entries and exits
  (Supertrend, RSI, MACD), multi-layer positions and holder screens are not modelled. `RESEARCH_NOT_MODELLED` in
  `config.py` lists what each book leaves out, and `RESEARCH_UNSUPPORTED` the three variants that are not built
  (`dip_hunter`, `anti_sawtooth`, `meridian_smart_wallet`) and why.
- **History**: `history` replays Meteora's own 5-minute candles and fee history for every SOL-paired pool created
  in the window with enough lifetime fees, including pools that have since died, plus today's most active older
  pools. Days below a volume floor are replayed as one daily bar (exits only).
- **Signals**: every evaluated entry is written to `signals` with its timestamp, accepted or rejected, the rejection
  reasons and the features it was judged on.
- **Sizing**: a position is the smallest of: a wallet fraction, the remaining exposure budget, a share of the SOL
  resting in the bins it would occupy, a share of the last 5 minutes of volume, and the size whose exit would move
  the pool more than the allowed impact. The cap that set the size is recorded (`size_cap`).
- **Exits**: max hold, stop loss, take profit, range breach, fee-velocity collapse, daily loss cap, cooldown.
- **Reporting**: primary figures are net liquidation value and return % in USD, with SOL return alongside. Every
  modelled cost is included, and open positions are valued as if liquidated now. On exit, leftover tokens are valued
  at a Jupiter sell quote for that exact amount (live) or a modelled slippage-plus-impact haircut (replay), so token
  appreciation is not counted as LP profit. The scaling table shows return by wallet size and which cap bound.

## SQLite tables

| table | contents |
|---|---|
| `samples` | every pool observation: price, TVL, cumulative volume and fees, SOL/USD |
| `bin_snapshots` | on-chain per-bin reserves and fee accumulators around the active bin (zlib-packed), with slot |
| `signals` | every accepted and rejected entry signal |
| `positions` | each paper position: size, cap, fees, inventory P&L, swap and transaction costs, exit reason |
| `books` | each virtual wallet's starting balance and SOL/USD marks |

## How far to trust the numbers

- **Fee share is approximate.** A position earns pool fees in proportion to its share of the liquidity in each bin
  the price trades through. With a fresh bin snapshot the competing liquidity is measured; otherwise it is assumed
  (half of TVL spread evenly over the bins within 50 % below price). Volume inside a 15 s interval is spread evenly
  along a straight price path because the public APIs have no per-swap history.
- **Historical backtests are weaker than live.** There is no historical bin liquidity or TVL, so `backtest` always
  uses the assumed-liquidity model and today's TVL, and its universe is today's most active pools (survivors only). Use it to compare variants, not to predict returns.
- **`history` is the weakest mode.** Bars are 5 minutes, so anything faster than that is invisible. TVL has no
  public history and is assumed to be `hist_tvl_per_vol24h` (0.45, today's median across active pools) times
  trailing 24-hour volume; per-bin liquidity is the assumed model; holder counts and token supply are today's.
  Re-run with `--set hist_tvl_per_vol24h=...` to see how much the result depends on it.
- **Costs**: every transaction (open, each resize, close, exit swap) pays the base fee `tx_fee_sol` (0.000005 SOL)
  plus `priority_fee_sol` (0.001 SOL, an assumption; real priority fees vary with congestion). Each bin array the
  range needs that does not exist on-chain costs `bin_array_rent_sol` (0.075 SOL, not refundable). Live knows
  which arrays exist from the bin snapshot; where there is no snapshot (always in `backtest` and `history`),
  `unknown_bin_array_new_frac` of the needed arrays are assumed missing, 0 by default, so those modes understate
  rent on fresh pools. Position rent is refundable and not charged. Failed transactions are not modelled.
- **Strategy**: the gates and exits are built from the public notes in `docs/research/` and the supplied material.
  They do not reproduce any trader's private or discretionary logic.
