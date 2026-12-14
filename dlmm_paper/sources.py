"""Public data sources: Meteora DLMM Data API, GeckoTerminal candles, Jupiter quotes."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .net import FetchError, get_json

METEORA = "https://dlmm.datapi.meteora.ag"
GECKO = "https://api.geckoterminal.com/api/v2/networks/solana"
JUP_QUOTE = "https://lite-api.jup.ag/swap/v1/quote"
SOL_MINT = "So11111111111111111111111111111111111111112"
SOL_USDC_POOL = "5rCf1DM8LjKTw4YqhnoLcngyZYeNnQqztScTogYHAS6"
CHUNK_5M_S = 8 * 3600   # the Data API rejects 5m ranges longer than this


@dataclass
class PoolMeta:
    """Pool snapshot, normalised so `price` is SOL per token whichever side SOL is on."""
    address: str
    name: str
    token_mint: str
    token_symbol: str
    token_decimals: int
    sol_is_x: bool
    bin_step_bps: float
    base_fee_rate: float
    dynamic_fee_rate: float
    protocol_fee_share: float
    created_at: float
    price: float
    sol_usd: float
    tvl_usd: float
    mcap_usd: float
    holders: int
    freeze_disabled: bool
    is_blacklisted: bool
    cum_volume_usd: float
    cum_fees_usd: float
    launchpad: str = ""
    ts: float = 0.0


def parse_pool(p: dict, ts: float = 0.0) -> Optional[PoolMeta]:
    x, y = p["token_x"], p["token_y"]
    if y["address"] == SOL_MINT:
        tok, sol, sol_is_x = x, y, False
    elif x["address"] == SOL_MINT:
        tok, sol, sol_is_x = y, x, True
    else:
        return None
    cp = float(p.get("current_price") or 0)
    if cp <= 0:
        return None
    cfg, cum = p["pool_config"], p.get("cumulative_metrics") or {}
    return PoolMeta(
        address=p["address"], name=p["name"], token_mint=tok["address"],
        token_symbol=tok.get("symbol") or "?", token_decimals=int(tok.get("decimals") or 0),
        sol_is_x=sol_is_x, bin_step_bps=float(cfg["bin_step"]),
        base_fee_rate=float(cfg["base_fee_pct"]) / 100,
        dynamic_fee_rate=float(p.get("dynamic_fee_pct") or 0) / 100,
        protocol_fee_share=float(cfg.get("protocol_fee_pct") or 0) / 100,
        created_at=float(p.get("created_at") or 0) / 1000,
        price=1 / cp if sol_is_x else cp, sol_usd=float(sol.get("price") or 0),
        tvl_usd=float(p.get("tvl") or 0), mcap_usd=float(tok.get("market_cap") or 0),
        holders=int(tok.get("holders") or 0),
        freeze_disabled=bool(tok.get("freeze_authority_disabled")),
        is_blacklisted=bool(p.get("is_blacklisted")),
        cum_volume_usd=float(cum.get("volume") or 0), cum_fees_usd=float(cum.get("fees") or 0),
        launchpad=p.get("launchpad") or "", ts=ts)


def list_pools(filter_by: str, sort_by: str, page_size: int = 200, pages: int = 1) -> list[dict]:
    out = []
    for page in range(1, pages + 1):
        d = get_json(f"{METEORA}/pools", {"page": page, "page_size": page_size,
                                          "sort_by": sort_by, "filter_by": filter_by})
        out += d.get("data", [])
        if page >= d.get("pages", 1):
            break
    return out


def get_pool(address: str) -> dict:
    return get_json(f"{METEORA}/pools/{address}")


def _chunked_5m(address: str, what: str, start: int, end: int) -> list[dict]:
    """5m buckets starting in [start, end).

    Meteora zeroes the volume and fees of the bucket that contains `end_time`, so each chunk asks one bucket past
    its end and drops it; the next chunk returns that bucket complete.
    """
    out: dict[int, dict] = {}
    for s in range(int(start), int(end), CHUNK_5M_S):
        e = min(int(end), s + CHUNK_5M_S)
        d = get_json(f"{METEORA}/pools/{address}/{what}", {"timeframe": "5m", "start_time": s, "end_time": e})
        out.update((int(b["timestamp"]), b) for b in d.get("data", []) if int(b["timestamp"]) < e)
    return [out[k] for k in sorted(out)]


def fee_history_5m(address: str, start: int, end: int) -> dict[int, tuple[float, float]]:
    """{bucket_ts: (volume_usd, fees_usd)} from Meteora's own accounting (includes dynamic fees)."""
    return {int(b["timestamp"]): (float(b["volume"]), float(b["fees"]))
            for b in _chunked_5m(address, "volume/history", start, end)}


def ohlcv_5m(address: str, start: int, end: int) -> list[dict]:
    return _chunked_5m(address, "ohlcv", start, end)


def daily_history(address: str, start: int, end: int) -> tuple[list[dict], list[dict]]:
    """(daily candles, daily volume/fees) for up to 61 days."""
    q = {"timeframe": "24h", "start_time": int(start), "end_time": int(end)}
    return (get_json(f"{METEORA}/pools/{address}/ohlcv", q).get("data", []),
            get_json(f"{METEORA}/pools/{address}/volume/history", q).get("data", []))


def pools_created_since(ts: float, max_pages: int = 60) -> list[dict]:
    """Every pool created after `ts`, newest first, whatever its state today."""
    out = []
    for page in range(1, max_pages + 1):
        d = get_json(f"{METEORA}/pools", {"page": page, "page_size": 1000, "sort_by": "pool_created_at:desc"})
        rows = d.get("data", [])
        out += [p for p in rows if (p.get("created_at") or 0) / 1000 >= ts]
        if not rows or (rows[-1].get("created_at") or 0) / 1000 < ts or page >= d.get("pages", 1):
            break
    return out


def gecko_candles(pool: str, start: int, end: int, timeframe: str = "minute",
                  currency: str = "token") -> tuple[list[list[float]], bool]:
    """Ascending [ts, o, h, l, c, volume_usd] and whether SOL is the base token (prices need inverting)."""
    rows: dict[int, list[float]] = {}
    before, sol_is_base = int(end), False
    while before > start:
        d = get_json(f"{GECKO}/pools/{pool}/ohlcv/{timeframe}",
                     {"aggregate": 1, "limit": 1000, "before_timestamp": before, "currency": currency})
        sol_is_base = d.get("meta", {}).get("base", {}).get("address") == SOL_MINT
        chunk = d["data"]["attributes"]["ohlcv_list"]
        if not chunk:
            break
        for r in chunk:
            rows[int(r[0])] = [float(v) for v in r]
        oldest = min(int(r[0]) for r in chunk)
        if oldest >= before or len(chunk) < 1000:
            break
        before = oldest
    return [rows[t] for t in sorted(rows) if start <= t <= end], sol_is_base


def jupiter_sell_quote(token_mint: str, raw_amount: int, slippage_bps: int = 300) -> Optional[float]:
    """Executable SOL out for selling `raw_amount` base units of the token; None if no route."""
    if raw_amount <= 0:
        return 0.0
    try:
        q = get_json(JUP_QUOTE, {"inputMint": token_mint, "outputMint": SOL_MINT,
                                 "amount": int(raw_amount), "slippageBps": slippage_bps}, retries=2)
        return int(q["outAmount"]) / 1e9
    except (FetchError, KeyError, ValueError):
        return None
