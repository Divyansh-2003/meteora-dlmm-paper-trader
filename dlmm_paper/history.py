"""Multi-week historical replay from Meteora's own 5-minute candles and fee history.

Unlike `backtest` (today's most active pools), the universe is every qualifying pool created in the window,
including ones that have since died, so the result is not limited to survivors.

What is not public and therefore assumed: TVL (estimated from trailing volume), per-bin liquidity (the TVL model),
holder counts and token supply (today's values).
"""
from __future__ import annotations

import json
import os
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

from . import sources
from .backtest import sol_usd_series
from .config import BookConfig, SimConfig
from .engine import Bar, Engine
from .ledger import Ledger
from .net import FetchError
from .sources import PoolMeta, parse_pool

DAY = 86400


def pick_history_universe(start: int, min_cum_fees_usd: float, min_bin_step: float, extra_active: int,
                          max_pools: Optional[int]) -> list[PoolMeta]:
    """SOL-paired pools created since `start` (alive or dead) plus today's most active older pools."""
    raw = sources.pools_created_since(start)
    if extra_active:
        raw += sources.list_pools("is_blacklisted=false", "volume_24h:desc", page_size=extra_active)
    metas: dict[str, PoolMeta] = {}
    for p in raw:
        m = parse_pool(p)
        if (m and m.freeze_disabled and not m.is_blacklisted and m.bin_step_bps >= min_bin_step
                and m.cum_fees_usd >= min_cum_fees_usd):
            metas[m.address] = m
    out = sorted(metas.values(), key=lambda m: -m.cum_fees_usd)
    return out[:max_pools] if max_pools else out


def load_pool(meta: PoolMeta, start: int, end: int, min_day_volume_usd: float, cache_dir: Optional[str]) -> dict:
    """Raw history for one pool: daily candles and fees for the window, 5m candles and fees for active days."""
    path = os.path.join(cache_dir, f"{meta.address}_{start}_{end}_{min_day_volume_usd:g}.json") if cache_dir else None
    if path and os.path.exists(path):
        return json.load(open(path))
    lo = max(start, int(meta.created_at) // DAY * DAY)
    d_candles, d_fees = sources.daily_history(meta.address, lo, end)
    # The API also returns the day that starts at `end`: that is after the cutoff.
    d_candles = [r for r in d_candles if int(r["timestamp"]) < end]
    d_fees = [r for r in d_fees if int(r["timestamp"]) < end]
    active = sorted(int(r["timestamp"]) // DAY * DAY for r in d_fees if float(r["volume"]) >= min_day_volume_usd)
    candles, fees = [], {}
    for day in active:
        a, b = max(day, lo), min(day + DAY, end)
        candles += sources.ohlcv_5m(meta.address, a, b)
        fees.update({str(k): v for k, v in sources.fee_history_5m(meta.address, a, b).items()})
    # A pool older than the window starts with its lifetime fees minus those earned since: also those after the cutoff.
    fees_after = (sum(f for _, f in sources.fee_history_5m(meta.address, end, int(time.time())).values())
                  if meta.created_at < start else 0.0)
    data = {"fees_after": fees_after, "daily_candles": d_candles, "daily_fees": d_fees, "active_days": active, "candles": candles, "fees": fees}
    if path:
        os.makedirs(cache_dir, exist_ok=True)
        with open(path + ".tmp", "w") as f:
            json.dump(data, f)
        os.replace(path + ".tmp", path)
    return data


def history_bars(meta: PoolMeta, data: dict, sol_usd: Callable[[float], float],
                 tvl_per_vol24h: float, start: float = 0) -> list[tuple[Bar, float]]:
    """[(bar, cumulative pool fees in USD known at that bar)], oldest first.

    Active days give 5m bars; other days give one daily bar so a position is never marked across a silent crash.
    """
    def px(r, k):
        v = float(r[k])
        return (1 / v if v > 0 else 0.0) if meta.sol_is_x else v

    def ohlc(r):
        o, c = px(r, "open"), px(r, "close")
        h, low = (px(r, "low"), px(r, "high")) if meta.sol_is_x else (px(r, "high"), px(r, "low"))
        return o, h, low, c

    active = set(data["active_days"])
    day_fee = {int(r["timestamp"]) // DAY * DAY: (float(r["volume"]), float(r["fees"])) for r in data["daily_fees"]}
    rows = [(int(r["timestamp"]), 300, r) for r in data["candles"]]
    rows += [(int(r["timestamp"]), DAY, r) for r in data["daily_candles"]
             if int(r["timestamp"]) // DAY * DAY not in active]
    rows.sort(key=lambda x: x[0] + x[1])
    # Fees earned before the window: none for a pool created inside it, else today's lifetime total minus
    # everything earned since the window started (inside it and after its cutoff).
    cum = 0.0 if meta.created_at >= start else max(
        0.0, meta.cum_fees_usd - sum(f for _, f in day_fee.values()) - data.get("fees_after", 0.0))
    sol_now = meta.sol_usd or 1.0
    win: deque = deque()
    vol24 = 0.0
    out = []
    for ts, dt, r in rows:
        o, h, low, c = ohlc(r)
        if min(o, h, low, c) <= 0:
            continue
        vol = float(r.get("volume") or 0)
        if dt == 300:
            fv = data["fees"].get(str(ts))
            fee = float(fv[1]) if fv else None
        else:
            fee = day_fee.get(ts // DAY * DAY, (0.0, None))[1]
        cum += fee or 0.0
        win.append((ts + dt, vol))
        vol24 += vol
        while win and win[0][0] <= ts + dt - DAY:
            vol24 -= win.popleft()[1]
        s = sol_usd(ts)
        mcap = meta.mcap_usd * (c / meta.price) * (s / sol_now) if meta.price > 0 else 0.0
        out.append((Bar(ts + dt, dt, o, h, low, c, vol, s, tvl_per_vol24h * vol24, mcap, fee), cum))
    return out


def run_history(sim: SimConfig, books: list[BookConfig], ledger: Ledger, run: str, *, days: float = 60,
                min_cum_fees_usd: float = 1500, min_day_volume_usd: float = 20_000, min_bin_step: float = 20,
                extra_active: int = 40, max_pools: Optional[int] = None, cache_dir: Optional[str] = ".history_cache",
                workers: int = 4, end: Optional[int] = None, log: Callable[[str], None] = print,
                verbose: bool = False) -> Engine:
    end = int(end or time.time()) // DAY * DAY
    start = end - int(days * DAY)
    metas = pick_history_universe(start, min_cum_fees_usd, min_bin_step, extra_active, max_pools)
    log(f"history: {len(metas)} pools, {days:g} days ending {time.strftime('%Y-%m-%d', time.gmtime(end))} UTC; "
        f"TVL assumed = {sim.hist_tvl_per_vol24h:g} x trailing 24h volume")
    sol_usd = sol_usd_series(start, end)
    done = [0]

    def load(meta: PoolMeta):
        try:
            data = load_pool(meta, start, end, min_day_volume_usd, cache_dir)
        except (FetchError, KeyError, ValueError) as e:
            log(f"  skip {meta.name}: {e}")
            return meta, []
        done[0] += 1
        if done[0] % 25 == 0:
            log(f"  loaded {done[0]}/{len(metas)} pools")
        return meta, history_bars(meta, data, sol_usd, sim.hist_tvl_per_vol24h, start)

    with ThreadPoolExecutor(workers) as ex:
        loaded = list(ex.map(load, metas))
    events = sorted(((b.ts, i, b, cum) for i, (_, bars) in enumerate(loaded) for b, cum in bars),
                    key=lambda e: e[:2])
    log(f"history: replaying {len(events)} bars")
    engine = Engine(sim, books, ledger, run, log=log if verbose else (lambda s: None))
    seen = {}
    for _, i, bar, cum in events:
        meta = loaded[i][0]
        # Only what was knowable at this bar: price, fees to date, SOL price and the TVL estimate.
        meta.price, meta.sol_usd, meta.tvl_usd, meta.mcap_usd, meta.cum_fees_usd = (
            bar.c, bar.sol_usd, bar.tvl_usd, bar.mcap_usd, cum)
        seen[meta.address] = meta
        engine.on_bar(meta, bar, allow_entries=bar.dt <= 300)
    engine.close_all(seen, "end_of_data")
    engine.commit()
    return engine
