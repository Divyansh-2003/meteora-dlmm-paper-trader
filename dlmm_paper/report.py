"""Per-book results from the ledger. Primary figure: net liquidation value and return in USD (USDC)."""
from __future__ import annotations

import csv
import json
from collections import Counter

from .ledger import Ledger


def book_stats(ledger: Ledger, run: str) -> list[dict]:
    """One row per strategy and wallet size.

    NLV = starting SOL + realised net P&L + open positions marked as if liquidated now (all costs, tokens
    sold back to SOL), valued at the latest SOL/USD. Wallets start in SOL, so the USD return includes the
    SOL price move; the SOL return isolates the LP result.
    """
    out = []
    for b in ledger.rows("SELECT * FROM books WHERE run=? ORDER BY strategy, wallet_usd", (run,)):
        book, start = b["book"], b["start_sol"]
        rows = ledger.rows("SELECT * FROM positions WHERE run=? AND book=? AND status='closed' ORDER BY closed_ts",
                           (run, book))
        opened = ledger.rows("SELECT * FROM positions WHERE run=? AND book=? AND status='open'", (run, book))
        unreal = sum(json.loads(r["state"]).get("mark_net_sol", 0.0) for r in opened)
        net = [r["net_pnl_sol"] for r in rows]
        equity = peak = start
        max_dd = 0.0
        for x in net:
            equity += x
            peak = max(peak, equity)
            max_dd = max(max_dd, peak - equity)
        nlv_sol = start + sum(net) + unreal
        counts = {r["accepted"]: r["n"] for r in ledger.rows(
            "SELECT accepted, COUNT(*) n FROM signals WHERE run=? AND book=? GROUP BY accepted", (run, book))}
        reasons = Counter()
        for r in ledger.rows("SELECT reasons FROM signals WHERE run=? AND book=? AND accepted=0", (run, book)):
            reasons.update(json.loads(r["reasons"]))
        breaches = [r for r in rows if r["exit_reason"] == "range_breach"]
        every = list(rows) + list(opened)
        sizes_usd = [r["size_sol"] * (r["sol_usd_open"] or b["start_sol_usd"]) for r in every]
        out.append({
            "book": book, "strategy": b["strategy"], "wallet_usd": b["wallet_usd"],
            "nlv_usd": nlv_sol * b["last_sol_usd"],
            "return_usd_pct": 100 * (nlv_sol * b["last_sol_usd"] / b["wallet_usd"] - 1),
            "return_sol_pct": 100 * (nlv_sol / start - 1) if start else 0.0,
            "net_pnl_sol": sum(net) + unreal, "unrealised_sol": unreal,
            "trades": len(rows), "open": len(opened),
            "win_rate": sum(x > 0 for x in net) / len(net) if net else 0.0,
            "max_drawdown_pct": 100 * max_dd / start if start else 0.0,
            "fees_sol": sum(r["fees_sol"] for r in rows),
            "inventory_pnl_sol": sum(r["inventory_pnl_sol"] for r in rows),
            "swap_cost_sol": sum(r["swap_cost_sol"] for r in rows),
            "tx_cost_sol": sum(r["tx_cost_sol"] for r in rows),
            "exposure_h": sum(r["closed_ts"] - r["opened_ts"] for r in rows) / 3600,
            "range_breaches": len(breaches), "range_breach_loss_sol": sum(r["net_pnl_sol"] for r in breaches),
            "worst_trade_sol": min(net) if net else 0.0,
            "avg_size_usd": sum(sizes_usd) / len(sizes_usd) if sizes_usd else 0.0,
            "avg_size_pct_of_wallet": 100 * sum(sizes_usd) / len(sizes_usd) / b["wallet_usd"] if sizes_usd else 0.0,
            "size_caps": dict(Counter(r["size_cap"] for r in every)),
            "signals_accepted": counts.get(1, 0), "signals_rejected": counts.get(0, 0),
            "exit_reasons": dict(Counter(r["exit_reason"] for r in rows)),
            "top_reject_reasons": dict(reasons.most_common(5)),
            "start_sol_usd": b["start_sol_usd"], "last_sol_usd": b["last_sol_usd"],
        })
    return out


COLS = [("book", "book", "<26", 26), ("nlv_usd", "NLV $", ">10.2f", 10), ("return_usd_pct", "ret $%", ">+8.3f", 8),
        ("return_sol_pct", "ret SOL%", ">+8.3f", 8), ("trades", "trades", ">6", 6), ("open", "open", ">4", 4),
        ("win_rate", "win%", ">5.0%", 5), ("fees_sol", "fees", ">+9.5f", 9),
        ("inventory_pnl_sol", "inventory", ">+9.5f", 9), ("swap_cost_sol", "swap", ">8.5f", 8),
        ("tx_cost_sol", "tx", ">8.5f", 8), ("max_drawdown_pct", "maxDD%", ">6.2f", 6),
        ("avg_size_pct_of_wallet", "size%", ">6.1f", 6), ("signals_rejected", "reject", ">6", 6)]


def format_table(stats: list[dict]) -> str:
    if not stats:
        return "no books recorded for this run"
    lines = ["NLV and returns include every modelled cost; open positions are marked as if liquidated now.",
             " ".join(f"{h:{f[0]}{w}}" for _, h, f, w in COLS)]
    for s in stats:
        lines.append(" ".join(f"{s[k]:{f}}" for k, _, f, _ in COLS))
    lines += ["", "Scaling: SOL return % by wallet size (average position as % of wallet; caps that set the size)"]
    wallets = sorted({s["wallet_usd"] for s in stats})
    for strat in dict.fromkeys(s["strategy"] for s in stats):
        cells = []
        for w in wallets:
            s = next((x for x in stats if x["strategy"] == strat and x["wallet_usd"] == w), None)
            if s:
                caps = ",".join(f"{k}:{v}" for k, v in s["size_caps"].items()) or "-"
                cells.append(f"${w:g}: {s['return_sol_pct']:+.3f}% ({s['avg_size_pct_of_wallet']:.1f}%; {caps})")
        lines.append(f"{strat:<22} " + " | ".join(cells))
    lines.append("")
    for strat in dict.fromkeys(s["strategy"] for s in stats):
        s = next(x for x in stats if x["strategy"] == strat)
        lines.append(f"{strat}: exits {s['exit_reasons']}; rejects {s['top_reject_reasons']}")
    return "\n".join(lines)


def export_csv(ledger: Ledger, run: str, prefix: str) -> list[str]:
    paths = []
    for table, order in (("positions", "opened_ts"), ("signals", "ts")):
        rows = ledger.rows(f"SELECT * FROM {table} WHERE run=? ORDER BY {order}", (run,))
        path = f"{prefix}_{table}.csv"
        with open(path, "w", newline="") as fh:
            w = csv.writer(fh)
            if rows:
                keys = [k for k in rows[0].keys() if k != "state"]
                w.writerow(keys)
                w.writerows([r[k] for k in keys] for r in rows)
        paths.append(path)
    return paths
