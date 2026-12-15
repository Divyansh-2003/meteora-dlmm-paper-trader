"""Deterministic signal, sizing and exit rules, shared by the historical replay and the live paper trader."""
from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Optional

from .config import BookConfig, SimConfig
from .ledger import Ledger
from .onchain import BINS_PER_ARRAY
from .position import Position, bins_for_range, candle_path, segment_volumes
from .sources import PoolMeta


@dataclass
class Bar:
    ts: float                 # bar end time (unix seconds)
    dt: float                 # bar length in seconds
    o: float                  # prices: SOL per token
    h: float
    l: float
    c: float
    vol_usd: float
    sol_usd: float
    tvl_usd: float
    mcap_usd: float
    fee_usd: Optional[float] = None   # pool fees in this bar if known (else the static fee rate is used)


@dataclass
class Trade:
    pid: int
    pool: str
    name: str
    pos: Position
    opened_ts: float
    entry_vol_rate: float     # USD per second at entry
    min_price: float
    mark_net_sol: float = 0.0  # modelled net P&L if liquidated at the last bar, all costs included
    rent_sol: float = 0.0      # non-refundable bin-array rent paid at entry

    def state(self) -> dict:
        return {"pos": self.pos.to_dict(), "opened_ts": self.opened_ts, "entry_vol_rate": self.entry_vol_rate,
                "min_price": self.min_price, "mark_net_sol": self.mark_net_sol, "rent_sol": self.rent_sol}


@dataclass
class Book:
    cfg: BookConfig
    name: str                 # "<strategy>@<wallet usd>"
    wallet_usd: float
    start_sol: float = 0.0    # set from the SOL price on the first bar
    free_sol: float = 0.0
    open: dict = field(default_factory=dict)          # pool -> Trade
    last_exit: dict = field(default_factory=dict)     # pool -> ts
    day_pnl: dict = field(default_factory=dict)       # utc day -> realised SOL
    loss_streak: int = 0
    paused_day: Optional[int] = None


ExitQuoter = Callable[[PoolMeta, float, float], Optional[tuple[float, str]]]


class Engine:
    def __init__(self, sim: SimConfig, books: list[BookConfig], ledger: Ledger, run: str,
                 exit_quoter: Optional[ExitQuoter] = None, log: Callable[[str], None] = lambda s: None):
        self.sim, self.ledger, self.run, self.log = sim, ledger, run, log
        self.books = [Book(b, f"{b.name}@{w:g}", w) for b in books for w in sim.wallets_usd]
        self.sol_usd = 0.0
        self.bin_liq: dict[str, tuple] = {}   # pool -> (ts, active bin id, {bin id: SOL value}, measured bin ids)
        self.bin_arrays: dict[str, tuple[float, int, dict]] = {}  # pool -> (ts, active bin id, arrays present)
        self.last_ts = 0.0
        self.exit_quoter = exit_quoter
        self.history: dict[str, deque] = {}
        self.max_lookback = max([b.support_lookback_s for b in books] + [3600]) + 600
        self.stats = {"bars": 0, "triggers": 0, "accepted": 0, "rejected": 0}

    # ------------------------------------------------------------------ measured liquidity
    def set_bin_liquidity(self, meta: PoolMeta, ts: float, active_id: int, bins: list[tuple],
                          arrays: Optional[dict] = None):
        """Record an on-chain snapshot: what other LPs hold in each bin, valued in SOL, and which
        bin arrays around the price exist.

        Bins below the price hold SOL, bins above it hold tokens (valued at the current price): a position that
        has been converted to tokens competes with those when the price comes back up.
        """
        sol, tok = (1, 2) if meta.sol_is_x else (2, 1)
        scale = meta.price / 10 ** meta.token_decimals
        liq = {b[0]: b[sol] / 1e9 + b[tok] * scale for b in bins if b[sol] or b[tok]}
        centre = active_id // BINS_PER_ARRAY   # snapshots recorded before `arrays` existed cover one array each side
        lo, hi = (arrays["lo"], arrays["hi"]) if arrays else (centre - 1, centre + 1)
        self.bin_liq[meta.address] = (ts, active_id, liq, (lo * BINS_PER_ARRAY, (hi + 1) * BINS_PER_ARRAY - 1))
        if arrays:
            self.bin_arrays[meta.address] = (ts, active_id, arrays)

    def new_bin_arrays(self, meta: PoolMeta, now: float, n_bins: int) -> tuple[float, str]:
        """(bin arrays a position of n_bins below the price would have to create, how that is known)."""
        snap = self.bin_arrays.get(meta.address)
        step = 1 if meta.sol_is_x else -1
        if snap and now - snap[0] <= self.sim.bin_snapshot_max_age_s:
            _, active, arr = snap
            needed = {(active + step * k) // BINS_PER_ARRAY for k in range(1, n_bins + 1)}
            covered = {i for i in needed if arr["lo"] <= i <= arr["hi"]}
            missing = len(covered - set(arr["present"]))
            return missing + self.sim.unknown_bin_array_new_frac * len(needed - covered), "onchain"
        return self.sim.unknown_bin_array_new_frac * (1 + (n_bins - 1) // BINS_PER_ARRAY), "assumed"

    def competitor(self, meta: PoolMeta, now: float, depth_now: float = 0.0):
        """(function k -> competing SOL in our bin k, source). k counts bins below the position's entry price;
        `depth_now` is how many bins the price currently sits below that entry."""
        tvl_sol = meta.tvl_usd / meta.sol_usd if meta.sol_usd > 0 else 0.0
        flat = tvl_sol * self.sim.quote_side_tvl_frac / bins_for_range(self.sim.competitor_depth_pct, meta.bin_step_bps)
        snap = self.bin_liq.get(meta.address)
        if snap and now - snap[0] <= self.sim.bin_snapshot_max_age_s and self.sol_usd > 0:
            _, active, liq, (lo, hi) = snap
            step = 1 if meta.sol_is_x else -1   # token price falls -> bin id rises when SOL is token X
            shift = round(depth_now)

            def measured(k):
                i = active + step * (k - shift)
                return liq.get(i, 0.0) if lo <= i <= hi else flat   # outside the snapshot: unknown, not empty
            return measured, "onchain_bins"
        return (lambda k: flat), "tvl_model"

    # ------------------------------------------------------------------ features
    def features(self, pool: str, now: float) -> dict:
        bars = self.history.get(pool, ())
        last = bars[-1]
        # A bar longer than the window (a sampling gap) only counts for the part of it inside the last 5 minutes.
        vol5 = sum(b.vol_usd * min(1.0, (b.ts - (now - 300)) / b.dt if b.dt > 0 else 1.0)
                   for b in bars if b.ts > now - 300)
        ref = next((b.c for b in reversed(bars) if b.ts <= now - 300), bars[0].o)
        return {"ts": now, "price": last.c, "vol5m_usd": vol5, "tvl_usd": last.tvl_usd,
                "vol5m_tvl": vol5 / last.tvl_usd if last.tvl_usd > 0 else 0.0,
                "chg5m": last.c / ref - 1, "history_s": last.ts - (bars[0].ts - bars[0].dt),
                "mcap_usd": last.mcap_usd, "sol_usd": last.sol_usd}

    def support(self, pool: str, now: float, lookback_s: float) -> float:
        return min(b.l for b in self.history[pool] if b.ts > now - lookback_s)

    def gate_reasons(self, cfg: BookConfig, meta: PoolMeta, f: dict, now: float) -> list[str]:
        g, r = cfg.gates, []
        age = now - meta.created_at
        fees_sol = meta.cum_fees_usd / f["sol_usd"] if f["sol_usd"] > 0 else 0.0
        if f["vol5m_tvl"] < g.min_vol5m_tvl_ratio: r.append("vol5m_tvl_ratio")
        if f["tvl_usd"] < g.min_tvl_usd: r.append("tvl")
        if f["mcap_usd"] < g.min_mcap_usd: r.append("mcap_low")
        if g.max_mcap_usd is not None and f["mcap_usd"] > g.max_mcap_usd: r.append("mcap_high")
        if fees_sol < g.min_pool_fees_sol: r.append("pool_fees")
        if meta.holders < g.min_holders: r.append("holders")
        if age < g.min_age_s: r.append("too_young")
        if g.max_age_s is not None and age > g.max_age_s: r.append("too_old")
        if f["history_s"] < g.min_history_s: r.append("history")
        if f["chg5m"] < -g.max_drop_5m_pct: r.append("free_fall")
        if g.require_freeze_disabled and not meta.freeze_disabled: r.append("freeze_authority")
        if g.bin_steps and meta.bin_step_bps not in g.bin_steps: r.append("bin_step")
        if meta.is_blacklisted: r.append("blacklisted")
        return r

    def book_reasons(self, book: Book, pool: str, now: float) -> list[str]:
        cfg, r, day = book.cfg, [], int(now // 86400)
        if pool in book.open: r.append("already_open")
        if now - book.last_exit.get(pool, -1e18) < cfg.cooldown_s: r.append("cooldown")
        if len(book.open) >= cfg.max_open: r.append("max_open")
        if book.day_pnl.get(day, 0.0) <= -cfg.daily_loss_cap_frac * book.start_sol: r.append("daily_loss_cap")
        if book.paused_day == day: r.append("loss_streak_pause")
        return r

    # ------------------------------------------------------------------ bar processing
    def on_bar(self, meta: PoolMeta, bar: Bar, allow_entries: bool = True, history_only: bool = False):
        """`history_only` seeds price/volume history without touching positions (bars that predate this process)."""
        self.stats["bars"] += 1
        pool = meta.address
        if history_only:
            self.history.setdefault(pool, deque()).append(bar)
            return
        self.last_ts = max(self.last_ts, bar.ts)
        if bar.sol_usd > 0:
            self.sol_usd = bar.sol_usd
            for book in self.books:
                if book.start_sol <= 0:
                    book.start_sol = book.free_sol = book.wallet_usd / bar.sol_usd
                    self.ledger.book_start(self.run, book.name, book.cfg.name, book.wallet_usd, book.start_sol,
                                           bar.sol_usd, bar.ts)
        for book in self.books:
            t = book.open.get(pool)
            if t:
                self._accrue(t, meta, bar)
        hist = self.history.setdefault(pool, deque())
        hist.append(bar)
        while hist and hist[0].ts < bar.ts - self.max_lookback:
            hist.popleft()
        for book in self.books:
            t = book.open.get(pool)
            if t:
                reason = self._exit_reason(book, t, bar)
                if reason:
                    self.close(book, t, meta, bar.c, bar.ts, reason)
                else:
                    t.mark_net_sol = self._liquidation(t, meta, bar.c, None)["net"]
                    self.ledger.update_state(t.pid, t.state())
        if allow_entries:
            self._entries(meta, bar)

    def _accrue(self, t: Trade, meta: PoolMeta, bar: Bar):
        if bar.sol_usd <= 0:
            return
        if bar.fee_usd is not None and bar.vol_usd > 0:
            rate = bar.fee_usd / bar.vol_usd
        else:
            rate = meta.base_fee_rate + meta.dynamic_fee_rate
        lp_rate = min(self.sim.max_fee_rate, max(0.0, rate)) * (1 - meta.protocol_fee_share)
        comp, _ = self.competitor(meta, bar.ts, t.pos.depth(bar.o))
        path = candle_path(bar.o, bar.h, bar.l, bar.c)
        for (a, b), v in zip(path, segment_volumes(path, bar.vol_usd / bar.sol_usd)):
            t.pos.on_segment(a, b, v, lp_rate, comp)
        t.min_price = min(t.min_price, bar.l)

    def _exit_reason(self, book: Book, t: Trade, bar: Bar) -> Optional[str]:
        cfg, held = book.cfg, bar.ts - t.opened_ts
        ret = t.pos.mark_value(bar.c) / t.pos.size_sol - 1
        if bar.c < t.pos.bottom_price:
            return "range_breach"
        if ret <= -cfg.stop_loss_pct:
            return "stop_loss"
        if cfg.take_profit_pct is not None and ret >= cfg.take_profit_pct:
            return "take_profit"
        if held >= cfg.max_hold_s:
            return "max_hold"
        if held >= max(cfg.min_hold_s, cfg.fee_collapse_window_s):
            w = [b for b in self.history[t.pool] if b.ts > bar.ts - cfg.fee_collapse_window_s]
            rate = sum(b.vol_usd for b in w) / max(cfg.fee_collapse_window_s, sum(b.dt for b in w))
            if rate < cfg.fee_collapse_ratio * t.entry_vol_rate:
                return "fee_velocity_collapse"
        return None

    def size_for(self, book: Book, meta: PoolMeta, f: dict, rng: float) -> tuple[float, str]:
        """Position size in SOL and the name of the cap that set it."""
        cfg, sim, sol_usd = book.cfg, self.sim, f["sol_usd"]
        equity = book.free_sol + sum(t.pos.size_sol for t in book.open.values())
        tvl_sol = f["tvl_usd"] / sol_usd
        n = bins_for_range(rng, meta.bin_step_bps)
        comp, source = self.competitor(meta, f["ts"])
        caps = {
            "wallet_fraction": cfg.size_frac * equity,
            "total_exposure": cfg.max_exposure_frac * equity - (equity - book.free_sol),
            "free_balance": book.free_sol - 4 * (sim.tx_fee_sol + sim.priority_fee_sol) - f.get("rent_sol", 0.0),
            f"bin_liquidity[{source}]": cfg.max_bin_share * sum(comp(k) for k in range(1, n + 1)),
            "recent_volume": cfg.max_vol5m_frac * f["vol5m_usd"] / sol_usd,
            "exit_slippage": cfg.max_exit_impact * tvl_sol / max(sim.exit_impact_coeff, 1e-9),
        }
        name = min(caps, key=caps.get)
        return max(0.0, caps[name]), name

    def _entries(self, meta: PoolMeta, bar: Bar):
        pool, now = meta.address, bar.ts
        if bar.sol_usd <= 0:
            return
        f = self.features(pool, now)
        gate_cache: dict[int, list[str]] = {}
        for book in self.books:
            cfg = book.cfg
            if f["vol5m_usd"] < cfg.gates.min_vol5m_usd:
                continue  # no trigger: not a signal
            self.stats["triggers"] += 1
            if id(cfg) not in gate_cache:
                gate_cache[id(cfg)] = self.gate_reasons(cfg, meta, f, now)
            reasons = gate_cache[id(cfg)] + self.book_reasons(book, pool, now)
            feats = dict(f)
            if cfg.range_mode == "support":
                sup = self.support(pool, now, cfg.support_lookback_s)
                rng = 1 - sup * (1 - cfg.support_buffer_pct) / bar.c
                rng = min(cfg.max_range_pct, max(cfg.min_range_pct, rng))
                feats["support"] = sup
            else:
                rng = cfg.range_pct
            if bins_for_range(rng, meta.bin_step_bps) > cfg.max_bins:
                reasons = reasons + ["too_many_bins"]
            n_bins = bins_for_range(rng, meta.bin_step_bps)
            new_arrays, rent_source = self.new_bin_arrays(meta, now, n_bins)
            rent = new_arrays * self.sim.bin_array_rent_sol
            size, cap = self.size_for(book, meta, {**f, "rent_sol": rent}, rng)
            feats.update(range_pct=rng, size_sol=size, size_cap=cap, new_bin_arrays=new_arrays,
                         rent_sol=rent, rent_source=rent_source)
            if not reasons and size * bar.sol_usd < cfg.min_size_usd:
                reasons = [f"size_below_min:{cap}"]
            if reasons:
                self.stats["rejected"] += 1
                self.ledger.signal(self.run, now, pool, meta.name, book.name, False, reasons, feats)
                continue
            pos = Position(bar.c, meta.bin_step_bps, rng, cfg.shape, size)
            t = Trade(0, pool, meta.name, pos, now, f["vol5m_usd"] / 300, bar.c, rent_sol=rent)
            t.pid = self.ledger.open_position(self.run, book.name, pool, meta.name, now, pos, t.state(),
                                              bar.sol_usd, cap)
            book.open[pool] = t
            book.free_sol -= size + rent
            self.stats["accepted"] += 1
            self.ledger.signal(self.run, now, pool, meta.name, book.name, True, [], feats)
            self.log(f"OPEN  {book.name:<25} {meta.name:<16} {size:.4f} SOL (cap: {cap}) {cfg.shape} -{rng:.0%} "
                     f"({pos.n_bins} bins) vol5m ${f['vol5m_usd']:,.0f} tvl ${f['tvl_usd']:,.0f}")

    # ------------------------------------------------------------------ exits
    def _liquidation(self, t: Trade, meta: PoolMeta, price: float, quoter: Optional[ExitQuoter]) -> dict:
        """Net result of withdrawing now and selling every token (inventory and token fees) back to SOL."""
        pos, sim = t.pos, self.sim
        sol_inv, tok_inv = pos.inventory(price)
        tokens = tok_inv + pos.fee_token
        mid = tokens * price
        proceeds, source = None, "model"
        if tokens > 0 and quoter:
            q = quoter(meta, tokens, price)
            if q is not None:
                proceeds, source = q
        if proceeds is None:
            tvl_sol = meta.tvl_usd / meta.sol_usd if meta.sol_usd > 0 else 0.0
            impact = min(0.9, sim.exit_impact_coeff * mid / tvl_sol) if tvl_sol > 0 else 0.9
            proceeds = mid * max(0.0, 1 - sim.exit_slippage_bps / 1e4 - impact)
        fees = pos.fee_sol + pos.fee_token * price
        inv_pnl = sol_inv + tok_inv * price - pos.size_sol
        swap_cost = mid - proceeds
        n_tx = 2 * pos.n_position_accounts + pos.n_resize_txs + (1 if tokens > 0 else 0)
        tx_cost = n_tx * (sim.tx_fee_sol + sim.priority_fee_sol) + t.rent_sol
        return {"fees": fees, "inv_pnl": inv_pnl, "swap_cost": swap_cost, "tx_cost": tx_cost, "source": source,
                "net": fees + inv_pnl - swap_cost - tx_cost}

    def close(self, book: Book, t: Trade, meta: PoolMeta, price: float, ts: float, reason: str):
        r = self._liquidation(t, meta, price, self.exit_quoter)
        net, t.mark_net_sol = r["net"], r["net"]
        self.ledger.close_position(
            t.pid, closed_ts=ts, exit_price=price, exit_reason=reason, exit_source=r["source"], fees_sol=r["fees"],
            inventory_pnl_sol=r["inv_pnl"], swap_cost_sol=r["swap_cost"], tx_cost_sol=r["tx_cost"], net_pnl_sol=net,
            min_price=t.min_price, sol_usd_close=self.sol_usd)
        self.ledger.update_state(t.pid, t.state())
        del book.open[t.pool]
        book.free_sol += t.pos.size_sol + t.rent_sol + net   # rent left the wallet at entry and is inside `net`
        book.last_exit[t.pool] = ts
        self._record_result(book, ts, net)
        self.log(f"CLOSE {book.name:<25} {t.name:<16} {reason:<21} held {ts - t.opened_ts:>5.0f}s "
                 f"net {net:+.5f} SOL (fees {r['fees']:+.5f}, inventory {r['inv_pnl']:+.5f}, "
                 f"swap -{r['swap_cost']:.5f}, tx -{r['tx_cost']:.5f}, {r['source']})")

    def _record_result(self, book: Book, ts: float, net: float):
        day = int(ts // 86400)
        book.day_pnl[day] = book.day_pnl.get(day, 0.0) + net
        book.loss_streak = book.loss_streak + 1 if net < 0 else 0
        if book.loss_streak >= book.cfg.max_consecutive_losses:
            book.paused_day, book.loss_streak = day, 0

    def close_all(self, metas: dict, reason: str, ts: Optional[float] = None):
        for book in self.books:
            for t in list(book.open.values()):
                last = self.history[t.pool][-1]
                self.close(book, t, metas[t.pool], last.c, ts or last.ts, reason)

    def commit(self):
        if self.sol_usd > 0:
            self.ledger.book_mark(self.run, self.sol_usd, self.last_ts)
        self.ledger.commit()

    # ------------------------------------------------------------------ restart
    def restore(self):
        """Rebuild balances and open positions for this run from the ledger."""
        by_name = {b.name: b for b in self.books}
        for r in self.ledger.rows("SELECT * FROM books WHERE run=?", (self.run,)):
            if r["book"] in by_name:
                by_name[r["book"]].start_sol = by_name[r["book"]].free_sol = r["start_sol"]
        # closed positions in closing order, so loss streaks and daily losses rebuild as they happened
        for r in self.ledger.rows("SELECT * FROM positions WHERE run=? ORDER BY status='closed' DESC, closed_ts, id",
                                  (self.run,)):
            book = by_name.get(r["book"])
            if not book:
                continue
            if r["status"] == "closed":
                book.free_sol += r["net_pnl_sol"]
                book.last_exit[r["pool"]] = r["closed_ts"]
                self._record_result(book, r["closed_ts"], r["net_pnl_sol"])
            else:
                st = json.loads(r["state"])
                book.open[r["pool"]] = Trade(r["id"], r["pool"], r["name"], Position.from_dict(st["pos"]),
                                             st["opened_ts"], st["entry_vol_rate"], st["min_price"],
                                             st.get("mark_net_sol", 0.0), st.get("rent_sol", 0.0))
                book.free_sol -= r["size_sol"] + st.get("rent_sol", 0.0)

