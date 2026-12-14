"""Live paper trader: polls public data, records samples, and simulates positions. Read-only by construction."""
from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict
from typing import Callable, Optional

from . import onchain, sources
from .backtest import bar_between
from .config import BookConfig, SimConfig
from .engine import Bar, Engine
from .ledger import Ledger
from .net import FetchError
from .sources import PoolMeta, parse_pool


def jupiter_exit_quoter(meta: PoolMeta, tokens: float, price: float):
    out = sources.jupiter_sell_quote(meta.token_mint, int(tokens * 10 ** meta.token_decimals))
    return None if out is None else (out, "jupiter_quote")


def bootstrap_bars(meta: PoolMeta, now: float, lookback_s: float) -> list[Bar]:
    """Seed price/volume history for a newly seen pool from Meteora's 5m candles."""
    start, end = int(now - lookback_s), int(now)
    try:
        candles = sources.ohlcv_5m(meta.address, start, end)
        fees = sources.fee_history_5m(meta.address, start, end)
    except FetchError:
        return []
    bars = []
    for c in candles:
        o, h, low, cl = (float(c[k]) for k in ("open", "high", "low", "close"))
        if min(o, h, low, cl) <= 0 or c["timestamp"] + 300 > now:
            continue
        if meta.sol_is_x:
            o, h, low, cl = 1 / o, 1 / low, 1 / h, 1 / cl
        vol, fee = fees.get(int(c["timestamp"]), (0.0, 0.0))
        bars.append(Bar(c["timestamp"] + 300, 300, o, h, low, cl, vol, meta.sol_usd, meta.tvl_usd,
                        meta.mcap_usd * cl / meta.price, fee if vol > 0 else None))
    return bars


class BinRecorder(threading.Thread):
    """Background on-chain bin snapshots (read-only RPC) for the pools the main loop nominates."""

    def __init__(self, engine: Engine, ledger: Ledger, log):
        super().__init__(daemon=True)
        self.engine, self.ledger, self.log = engine, ledger, log
        self.targets: list[PoolMeta] = []
        self.count = self.errors = 0

    def run(self):
        while True:
            targets = list(self.targets)
            if not targets:
                time.sleep(2)
                continue
            for m in targets:
                try:
                    snap = onchain.snapshot(m.address)
                    now = time.time()
                    self.ledger.bin_snapshot(now, m.address, snap)
                    self.engine.set_bin_liquidity(m, now, snap["active_id"], snap["bins"], snap["arrays"])
                    self.count += 1
                except Exception as e:  # never let recording take the trader down
                    self.errors += 1
                    if self.errors in (1, 10, 100, 1000):
                        self.log(f"bin snapshot failed ({self.errors} so far) for {m.name}: {e}")


def run_live(sim: SimConfig, books: list[BookConfig], ledger: Ledger, run: str = "live", *,
             poll_s: float = 15, duration_s: Optional[float] = None, use_jupiter: bool = True,
             paused: Callable[[], bool] = lambda: False,
             log: Callable[[str], None] = lambda s: print(s, flush=True)) -> Engine:
    engine = Engine(sim, books, ledger, run, exit_quoter=jupiter_exit_quoter if use_jupiter else None, log=log)
    engine.restore()
    flt = sim.collect_filter
    recorder = BinRecorder(engine, ledger, log)
    if sim.bin_snapshot_pools > 0:
        recorder.start()
    prev: dict[str, PoolMeta] = {}
    known_meta: set[str] = set()
    started, cycle = time.time(), 0
    log(f"paper trading (read-only) with {len(books)} books; poll every {poll_s:g}s; filter: {flt}")
    while duration_s is None or time.time() - started < duration_s:
        t0 = time.time()
        cycle += 1
        try:
            raw = sources.list_pools(flt, "volume_30m:desc", page_size=200, pages=3)
            seen = {p["address"] for p in raw}
            for pool in {p for b in engine.books for p in b.open} - seen:
                raw.append(sources.get_pool(pool))   # keep marking open positions that left the scan
        except (FetchError, KeyError, ValueError) as e:
            log(f"data fetch failed, skipping this cycle: {e}")
            time.sleep(poll_s)
            continue
        now = time.time()
        halt = paused()
        if halt and cycle % 20 == 1:
            log("PAUSE file present: no new paper entries; open positions still managed")
        for p in raw:
            m = parse_pool(p, now)
            if not m or m.sol_usd <= 0:
                continue
            first = m.address not in known_meta
            ledger.sample(m, json.dumps(asdict(m)) if first else None)
            known_meta.add(m.address)
            before = prev.get(m.address)
            prev[m.address] = m
            if before is None:
                if m.address not in engine.history:
                    for b in bootstrap_bars(m, now, engine.max_lookback):
                        engine.on_bar(m, b, history_only=True)
                continue
            bar = bar_between(before, m)
            engine.on_bar(m, bar, allow_entries=not halt and bar.dt <= sim.stale_after_s)
        open_pools = {p for b in engine.books for p in b.open}
        active = sorted((m for m in prev.values() if now - m.ts < 60 and m.address in engine.history),
                        key=lambda m: -engine.features(m.address, now)["vol5m_usd"])
        recorder.targets = ([m for m in active if m.address in open_pools]
                            + [m for m in active if m.address not in open_pools][:sim.bin_snapshot_pools])
        engine.commit()
        if cycle % max(1, int(120 / poll_s)) == 1:
            log(status_line(engine, len(raw)) + f" | bin snapshots {recorder.count} ({recorder.errors} failed)")
        time.sleep(max(0.0, poll_s - (time.time() - t0)))
    engine.commit()
    log(status_line(engine, 0))
    return engine


def status_line(engine: Engine, n_pools: int) -> str:
    parts = []
    for b in engine.books:
        nlv = b.free_sol + sum(t.pos.size_sol + t.mark_net_sol for t in b.open.values())
        if b.open or abs(nlv - b.start_sol) > 1e-12:
            parts.append(f"{b.name} ${nlv * engine.sol_usd:,.2f} ({len(b.open)} open)")
    s = engine.stats
    return (f"[{time.strftime('%H:%M:%S')}] pools {n_pools} | signals {s['accepted']} accepted / "
            f"{s['rejected']} rejected | " + (" | ".join(parts) or "no positions yet"))
