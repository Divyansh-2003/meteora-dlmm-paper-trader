"""SQLite ledger: every signal (accepted or rejected), every position, and recorded market samples."""
from __future__ import annotations

import json
import sqlite3
import struct
import zlib
import threading

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals(
  id INTEGER PRIMARY KEY, run TEXT, ts REAL, pool TEXT, name TEXT, book TEXT,
  accepted INTEGER, reasons TEXT, features TEXT);
CREATE TABLE IF NOT EXISTS positions(
  id INTEGER PRIMARY KEY, run TEXT, book TEXT, pool TEXT, name TEXT, status TEXT,
  opened_ts REAL, closed_ts REAL, entry_price REAL, exit_price REAL, size_sol REAL,
  shape TEXT, range_pct REAL, n_bins INTEGER, exit_reason TEXT, exit_source TEXT,
  fees_sol REAL, inventory_pnl_sol REAL, swap_cost_sol REAL, tx_cost_sol REAL, net_pnl_sol REAL,
  min_price REAL, state TEXT);
CREATE TABLE IF NOT EXISTS samples(
  ts REAL, pool TEXT, price REAL, sol_usd REAL, tvl_usd REAL, mcap_usd REAL, holders INTEGER,
  cum_volume_usd REAL, cum_fees_usd REAL, meta TEXT);
CREATE TABLE IF NOT EXISTS bin_snapshots(
  ts REAL, slot INTEGER, pool TEXT, active_id INTEGER, bin_step INTEGER, n_bins INTEGER, bins BLOB);
CREATE INDEX IF NOT EXISTS bin_snapshots_pool_ts ON bin_snapshots(pool, ts);
CREATE TABLE IF NOT EXISTS books(
  run TEXT, book TEXT, strategy TEXT, wallet_usd REAL, start_sol REAL, start_sol_usd REAL, start_ts REAL,
  last_sol_usd REAL, last_ts REAL, PRIMARY KEY(run, book));
CREATE INDEX IF NOT EXISTS samples_pool_ts ON samples(pool, ts);
CREATE INDEX IF NOT EXISTS positions_run ON positions(run, book);
"""


class Ledger:
    def __init__(self, path: str = ":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        for col in ("sol_usd_open REAL", "sol_usd_close REAL", "size_cap TEXT"):
            try:
                self.db.execute(f"ALTER TABLE positions ADD COLUMN {col}")
            except sqlite3.OperationalError:
                pass  # already present
        try:
            self.db.execute("ALTER TABLE bin_snapshots ADD COLUMN arrays TEXT")
        except sqlite3.OperationalError:
            pass
        self.lock = threading.Lock()

    def _exec(self, sql: str, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            return cur

    def commit(self):
        with self.lock:
            self.db.commit()

    def signal(self, run, ts, pool, name, book, accepted, reasons, features):
        self._exec("INSERT INTO signals(run,ts,pool,name,book,accepted,reasons,features) VALUES(?,?,?,?,?,?,?,?)",
                   (run, ts, pool, name, book, int(accepted), json.dumps(reasons), json.dumps(features)))

    def open_position(self, run, book, pool, name, ts, pos, state, sol_usd, size_cap) -> int:
        cur = self._exec(
            "INSERT INTO positions(run,book,pool,name,status,opened_ts,entry_price,size_sol,shape,range_pct,n_bins,"
            "state,sol_usd_open,size_cap) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run, book, pool, name, "open", ts, pos.entry_price, pos.size_sol, pos.shape, pos.range_pct,
             pos.n_bins, json.dumps(state), sol_usd, size_cap))
        return cur.lastrowid

    def update_state(self, pid: int, state: dict):
        self._exec("UPDATE positions SET state=? WHERE id=?", (json.dumps(state), pid))

    def close_position(self, pid: int, **f):
        cols = ",".join(f"{k}=?" for k in f)
        self._exec(f"UPDATE positions SET status='closed',{cols} WHERE id=?", (*f.values(), pid))

    def book_start(self, run, book, strategy, wallet_usd, start_sol, sol_usd, ts):
        self._exec("INSERT OR IGNORE INTO books VALUES(?,?,?,?,?,?,?,?,?)",
                   (run, book, strategy, wallet_usd, start_sol, sol_usd, ts, sol_usd, ts))

    def book_mark(self, run, sol_usd, ts):
        self._exec("UPDATE books SET last_sol_usd=?, last_ts=? WHERE run=?", (sol_usd, ts, run))

    def bin_snapshot(self, ts, pool, snap):
        self._exec("INSERT INTO bin_snapshots(ts, slot, pool, active_id, bin_step, n_bins, bins, arrays) "
                   "VALUES(?,?,?,?,?,?,?,?)",
                   (ts, snap["slot"], pool, snap["active_id"], snap["bin_step"], len(snap["bins"]),
                    pack_bins(snap["bins"]), json.dumps(snap.get("arrays"))))

    def sample(self, m, meta_json=None):
        """Record one market sample; pass meta_json the first time a pool is seen so recordings replay."""
        self._exec("INSERT INTO samples VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (m.ts, m.address, m.price, m.sol_usd, m.tvl_usd, m.mcap_usd, m.holders,
                    m.cum_volume_usd, m.cum_fees_usd, meta_json))

    def rows(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self.lock:
            return self.db.execute(sql, args).fetchall()


_BIN = struct.Struct("<iQQ16s16s16s")


def carry_state(src: str, dst: str) -> None:
    """Start a new ledger at `dst` holding only the books and positions of `src`.

    A recorder that works in segments keeps balances and open positions across them this way, while each
    segment's signals, samples and bin snapshots stay in that segment's own file.
    """
    Ledger(src).db.close()  # bring an older file up to the current columns
    out = Ledger(dst)
    out.db.execute("ATTACH DATABASE ? AS src", (src,))
    for table in ("books", "positions"):
        cols = ",".join(r["name"] for r in out.db.execute(f"PRAGMA table_info({table})"))
        out.db.execute(f"INSERT INTO {table}({cols}) SELECT {cols} FROM src.{table}")
    out.db.commit()
    out.db.close()


def pack_bins(bins) -> bytes:
    """Compress [(bin_id, amount_x, amount_y, liquidity_supply, fee_x_per_token, fee_y_per_token)]."""
    return zlib.compress(b"".join(
        _BIN.pack(i, ax, ay, *(v.to_bytes(16, "little") for v in (sup, fx, fy))) for i, ax, ay, sup, fx, fy in bins))


def unpack_bins(blob: bytes) -> list[tuple]:
    raw = zlib.decompress(blob)
    out = []
    for off in range(0, len(raw), _BIN.size):
        i, ax, ay, sup, fx, fy = _BIN.unpack_from(raw, off)
        out.append((i, ax, ay, *(int.from_bytes(v, "little") for v in (sup, fx, fy))))
    return out
