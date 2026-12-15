"""Command line: backtest, live paper trading, replay of recorded samples, and reports."""
from __future__ import annotations

import argparse
import json
import os
import time

from .config import dump_config, load_config
from .ledger import Ledger
from .report import book_stats, export_csv, format_table

KILL_FILE = "PAUSE"


def _finish(ledger, run, books, args):
    stats = book_stats(ledger, run)
    print("\n" + format_table(stats))
    if getattr(args, "json", None):
        with open(args.json, "w") as fh:
            json.dump({"run": run, "books": stats}, fh, indent=2)
        print(f"wrote {args.json}")
    if getattr(args, "csv", None):
        print("wrote " + ", ".join(export_csv(ledger, run, args.csv)))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="dlmm_paper", description=__doc__ + " Read-only: no wallet, no signing.")
    ap.add_argument("--config", help="JSON config (see `dlmm_paper config`)")
    ap.add_argument("--db", default="paper.sqlite", help="SQLite ledger path")
    ap.add_argument("--books", choices=["default", "research", "all"], default="default",
                    help="which built-in books to run when --config has none")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                    help="override a market-model setting, e.g. --set hist_tvl_per_vol24h=0.2")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("backtest", help="replay public 1m candles through every book")
    b.add_argument("--pools", nargs="*", help="pool addresses (default: top pools by 24h volume)")
    b.add_argument("--universe", type=int, default=20)
    b.add_argument("--hours", type=float, default=24)
    b.add_argument("--min-tvl", type=float, default=3000)
    b.add_argument("--workers", type=int, default=6)
    b.add_argument("--verbose", action="store_true")

    lv = sub.add_parser("live", help="live paper trading against public data")
    lv.add_argument("--poll", type=float, default=15)
    lv.add_argument("--minutes", type=float, help="stop after this long (default: run until Ctrl-C)")
    lv.add_argument("--no-jupiter", action="store_true", help="model exit swaps instead of quoting Jupiter")
    lv.add_argument("--run", default="live")

    h = sub.add_parser("history", help="multi-week replay of every qualifying pool created in the window")
    h.add_argument("--days", type=float, default=60)
    h.add_argument("--max-pools", type=int)
    h.add_argument("--min-cum-fees", type=float, default=1500, help="pool lifetime fees in USD")
    h.add_argument("--min-day-volume", type=float, default=20_000, help="load 5m data for days above this")
    h.add_argument("--extra-active", type=int, default=40,
                   help="also replay this many of today's most active older pools (each costs ~360 API calls)")
    h.add_argument("--cache", default=".history_cache")
    h.add_argument("--workers", type=int, default=4)
    h.add_argument("--run")
    h.add_argument("--verbose", action="store_true")

    rp = sub.add_parser("replay", help="replay samples recorded by `live` (no look-ahead)")
    rp.add_argument("--from-db", help="ledger holding the samples (default: --db)")
    rp.add_argument("--verbose", action="store_true")

    r = sub.add_parser("report", help="summarise a run from the ledger")
    r.add_argument("--run", default="live")

    for p in (b, lv, rp, r, h):
        p.add_argument("--json", help="write the summary as JSON")
        p.add_argument("--csv", help="write <prefix>_positions.csv and <prefix>_signals.csv")
    sub.add_parser("config", help="print the default config as JSON")
    cy = sub.add_parser("carry", help="start a new ledger at --db with only the books and positions of another")
    cy.add_argument("source", help="ledger to carry balances and positions from")

    args = ap.parse_args(argv)
    sim, books = load_config(args.config, args.books)
    for kv in args.set:
        k, _, v = kv.partition("=")
        if not hasattr(sim, k):
            ap.error(f"unknown setting {k!r}")
        setattr(sim, k, type(getattr(sim, k))(v))
    if args.cmd == "config":
        print(dump_config(sim, books))
        return 0
    if args.cmd == "carry":
        from .ledger import carry_state
        if os.path.exists(args.db):
            ap.error(f"{args.db} already exists")
        carry_state(args.source, args.db)
        return 0
    ledger = Ledger(args.db)
    if args.cmd == "report":
        _finish(ledger, args.run, books, args)
        return 0
    if args.cmd == "backtest":
        from .backtest import run_backtest
        run = f"backtest-{int(time.time())}"
        run_backtest(sim, books, ledger, run, pools=args.pools, universe=args.universe, hours=args.hours,
                     min_tvl_usd=args.min_tvl, workers=args.workers, verbose=args.verbose)
    elif args.cmd == "history":
        from .history import run_history
        run = args.run or f"history-{int(time.time())}"
        if ledger.rows("SELECT 1 FROM books WHERE run=? LIMIT 1", (run,)):
            ap.error(f"run {run!r} already has results in {args.db}; pick another --run name")
        run_history(sim, books, ledger, run, days=args.days, max_pools=args.max_pools,
                    min_cum_fees_usd=args.min_cum_fees, min_day_volume_usd=args.min_day_volume, extra_active=args.extra_active,
                    cache_dir=args.cache, workers=args.workers, verbose=args.verbose)
    elif args.cmd == "replay":
        from .backtest import run_recording
        run = f"replay-{int(time.time())}"
        src = Ledger(args.from_db) if args.from_db else ledger
        run_recording(sim, books, src, ledger, run, verbose=args.verbose)
    else:
        from .live import run_live
        run = args.run
        try:
            run_live(sim, books, ledger, run, poll_s=args.poll,
                     duration_s=args.minutes * 60 if args.minutes else None, use_jupiter=not args.no_jupiter,
                     paused=lambda: os.path.exists(KILL_FILE))
        except KeyboardInterrupt:
            print("\nstopped; open paper positions are kept in the ledger and resume on restart")
    _finish(ledger, run, books, args)
    return 0
