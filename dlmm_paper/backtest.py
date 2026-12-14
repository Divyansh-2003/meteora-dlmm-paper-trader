"""Historical replay from public candles, or from samples recorded by the live paper trader."""
from __future__ import annotations

import bisect
import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Callable, Iterable, Optional

from . import sources
from .config import BookConfig, SimConfig
from .engine import Bar, Engine
from .ledger import Ledger, unpack_bins
from .net import FetchError
from .sources import PoolMeta, parse_pool


def pick_universe(n: int, min_tvl_usd: float, sort_by: str = "volume_24h:desc") -> list[PoolMeta]:
    raw = sources.list_pools(f"tvl>{min_tvl_usd} && is_blacklisted=false", sort_by, page_size=min(1000, n * 10))
    metas = [m for m in (parse_pool(p) for p in raw) if m]
    # Pools no book could trade (freezable token, or a bin step so fine the range needs thousands of bins) go last.
    metas.sort(key=lambda m: not (m.freeze_disabled and m.bin_step_bps >= 20))
    return metas[:n]


def sol_usd_series(start: int, end: int) -> Callable[[float], float]:
    rows, _ = sources.gecko_candles(sources.SOL_USDC_POOL, start - 7200, end, "hour", "usd")
    ts, px = [r[0] for r in rows], [r[1] for r in rows]   # the hour's open: its close is not known inside the hour

    def at(t: float) -> float:
        i = bisect.bisect_right(ts, t) - 1
        return px[max(0, i)] if px else 0.0
    return at


def candle_bars(meta: PoolMeta, start: int, end: int, sol_usd: Callable[[float], float]) -> list[Bar]:
    """1m bars. Price and volume are per-minute history; fee rate comes from Meteora's 5m fee history.

    TVL is today's snapshot (no public history) and market cap is today's supply at the bar price.
    """
    rows, sol_is_base = sources.gecko_candles(meta.address, start, end)
    fees = sources.fee_history_5m(meta.address, start, end)
    bars = []
    for ts, o, h, low, c, vol in rows:
        if min(o, h, low, c) <= 0:
            continue
        if sol_is_base:
            o, h, low, c = 1 / o, 1 / low, 1 / h, 1 / c
        fv = fees.get(int(ts) // 300 * 300)
        fee_usd = vol * fv[1] / fv[0] if fv and fv[0] > 0 else None
        bars.append(Bar(ts + 60, 60, o, h, low, c, vol, sol_usd(ts), meta.tvl_usd,
                        meta.mcap_usd * c / meta.price if meta.price > 0 else 0.0, fee_usd))
    return bars


def recorded_bars(ledger: Ledger, start: float = 0, end: float = 1e18) -> tuple[dict, list[tuple[PoolMeta, Bar]]]:
    """Bars rebuilt from live samples: every field is what was observable at that time."""
    metas: dict[str, PoolMeta] = {}
    prev: dict[str, PoolMeta] = {}
    out = []
    for r in ledger.rows("SELECT * FROM samples WHERE ts BETWEEN ? AND ? ORDER BY ts", (start, end)):
        pool = r["pool"]
        if r["meta"]:
            metas[pool] = PoolMeta(**json.loads(r["meta"]))
        if pool not in metas:
            continue
        m = replace(metas[pool], ts=r["ts"], price=r["price"], sol_usd=r["sol_usd"], tvl_usd=r["tvl_usd"],
                    mcap_usd=r["mcap_usd"], holders=r["holders"], cum_volume_usd=r["cum_volume_usd"],
                    cum_fees_usd=r["cum_fees_usd"])
        p = prev.get(pool)
        if p and m.ts > p.ts:
            out.append((m, bar_between(p, m)))
        prev[pool] = m
    return metas, out


def bar_between(p: PoolMeta, m: PoolMeta) -> Bar:
    vol = max(0.0, m.cum_volume_usd - p.cum_volume_usd)
    fee = max(0.0, m.cum_fees_usd - p.cum_fees_usd)
    return Bar(m.ts, m.ts - p.ts, p.price, max(p.price, m.price), min(p.price, m.price), m.price,
               vol, m.sol_usd, m.tvl_usd, m.mcap_usd, fee if vol > 0 else None)


def run_backtest(sim: SimConfig, books: list[BookConfig], ledger: Ledger, run: str, *,
                 pools: Optional[Iterable[str]] = None, universe: int = 20, hours: float = 24,
                 min_tvl_usd: float = 3000, workers: int = 6, end: Optional[int] = None,
                 log: Callable[[str], None] = print, verbose: bool = False) -> Engine:
    end = int(end or time.time()) // 60 * 60
    start = end - int(hours * 3600)
    if pools:
        with ThreadPoolExecutor(workers) as ex:
            metas = [m for m in ex.map(lambda a: parse_pool(sources.get_pool(a)), pools) if m]
    else:
        metas = pick_universe(universe, min_tvl_usd)
    log(f"replaying {len(metas)} pools over {hours:g}h ending {time.strftime('%Y-%m-%d %H:%M', time.gmtime(end))} UTC")
    sol_usd = sol_usd_series(start, end)

    def load(meta: PoolMeta):
        try:
            bars = candle_bars(meta, start, end, sol_usd)
        except FetchError as e:
            log(f"  skip {meta.name}: {e}")
            return meta, []
        log(f"  {meta.name:<18} {len(bars):>5} bars  tvl ${meta.tvl_usd:,.0f}  bin step {meta.bin_step_bps:g}")
        return meta, bars

    with ThreadPoolExecutor(workers) as ex:
        loaded = list(ex.map(load, metas))
    events = sorted(((b.ts, i, b) for i, (_, bars) in enumerate(loaded) for b in bars), key=lambda e: e[:2])
    engine = Engine(sim, books, ledger, run, log=log if verbose else (lambda s: None))
    for _, i, bar in events:
        engine.on_bar(loaded[i][0], bar)
    engine.close_all({m.address: m for m, _ in loaded}, "end_of_data")
    engine.commit()
    return engine


def run_recording(sim: SimConfig, books: list[BookConfig], source: Ledger, ledger: Ledger, run: str,
                  log: Callable[[str], None] = print, verbose: bool = False) -> Engine:
    metas, events = recorded_bars(source)
    log(f"replaying {len(events)} recorded bars across {len(metas)} pools")
    engine = Engine(sim, books, ledger, run, log=log if verbose else (lambda s: None))
    last: dict[str, PoolMeta] = {}
    snaps = source.rows("SELECT ts, pool, active_id, bins, arrays FROM bin_snapshots ORDER BY ts")
    si = 0
    pending: dict[str, dict] = {}   # pool -> its latest snapshot not yet handed to the engine
    for m, bar in events:
        while si < len(snaps) and snaps[si]["ts"] <= bar.ts:   # only snapshots already taken at this bar
            pending[snaps[si]["pool"]] = snaps[si]
            si += 1
        r = pending.pop(m.address, None)
        if r:   # taken during this bar: valued at the bar's opening price, the last one seen before it
            engine.set_bin_liquidity(replace(m, price=bar.o), r["ts"], r["active_id"], unpack_bins(r["bins"]),
                                     json.loads(r["arrays"]) if r["arrays"] else None)
        last[m.address] = m
        engine.on_bar(m, bar, allow_entries=bar.dt <= sim.stale_after_s)
    engine.close_all(last, "end_of_data")
    engine.commit()
    return engine
