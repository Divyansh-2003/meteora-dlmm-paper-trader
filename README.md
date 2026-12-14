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
python3 -m dlmm_paper config > my.json                             # dump defaults; edit; pass with --config my.json
python3 -m pytest -q
```

Create a file named `PAUSE` in the working directory to stop new entries (open positions are still managed);
delete it to resume. Entries also pause by themselves when data is stale.

## What it does

- **Live**: every 15 s it reads all SOL-paired pools passing a volume/TVL filter from the Meteora Data API, stores
  each sample, and feeds the strategy books. In the background it snapshots on-chain bin liquidity for the 20 most
  active pools plus every pool with an open position.
- **Books** (`dlmm_paper/config.py`): Spot at 30 %, 50 % and 70 % below price, a support-anchored Spot, a defensive
  bid-ask at 75 %, and a slow-cook book. Each runs with a $10, $100 and $1,000 virtual wallet side by side.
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
  uses the assumed-liquidity model and today's TVL. Use it to compare variants, not to predict returns.
- **Costs**: transaction fees per open/close/swap and position resize transactions are charged. Position rent is
  refundable and not charged; new bin-array rent (about 0.075 SOL, not refundable) is off by default
  (`bin_array_rent_sol`). Priority fees and failed transactions are not modelled.
- **Strategy**: the gates and exits are built from the public notes in `docs/research/` and the supplied material.
  They do not reproduce any trader's private or discretionary logic.
