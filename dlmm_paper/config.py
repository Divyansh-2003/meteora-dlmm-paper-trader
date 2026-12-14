"""Explicit, testable strategy parameters. Every number here is an assumption, not Gaurav's private rule."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from typing import Optional


@dataclass
class Gates:
    min_vol5m_usd: float = 3_000        # trigger: 5m pool volume
    min_vol5m_tvl_ratio: float = 0.3     # 5m volume / TVL
    min_tvl_usd: float = 3_000
    min_mcap_usd: float = 400_000        # chat: "increase min mcap to 400k"
    max_mcap_usd: Optional[float] = None
    min_pool_fees_sol: float = 30.0      # chat: "min fees to 30 sol" (cumulative pool fees here)
    min_holders: int = 500
    min_age_s: float = 600
    max_age_s: Optional[float] = None
    min_history_s: float = 600           # need this much price history to judge support
    max_drop_5m_pct: float = 0.25        # do not enter a free fall
    require_freeze_disabled: bool = True


@dataclass
class BookConfig:
    """One virtual wallet running one rule set, so variants run side by side."""
    name: str
    shape: str = "spot"
    range_mode: str = "fixed"            # "fixed" or "support"
    range_pct: float = 0.50
    min_range_pct: float = 0.30          # clamp for support mode
    max_range_pct: float = 0.70
    support_lookback_s: float = 3600
    support_buffer_pct: float = 0.05     # bottom edge this far below the detected support
    size_frac: float = 0.20              # target position size as a share of wallet equity
    max_exposure_frac: float = 0.60      # total open size as a share of wallet equity
    max_bin_share: float = 0.10          # our SOL per bin <= this x estimated competing SOL per bin
    max_vol5m_frac: float = 0.05         # size <= this x trailing 5m volume
    max_exit_impact: float = 0.02        # size <= what the model says exits with this much impact
    max_bins: int = 350                  # skip ranges needing more bins than this (fine-step pools)
    min_size_usd: float = 1.0            # skip positions smaller than this
    max_open: int = 3
    max_hold_s: float = 360              # chat: "5-6min max"
    min_hold_s: float = 60
    stop_loss_pct: float = 0.15
    take_profit_pct: Optional[float] = 0.15
    fee_collapse_ratio: float = 0.2      # exit when trailing volume rate < this x entry rate
    fee_collapse_window_s: float = 120
    daily_loss_cap_frac: float = 0.15    # of starting wallet, per UTC day
    max_consecutive_losses: int = 5      # then pause for the rest of the UTC day
    cooldown_s: float = 600              # per pool, after an exit
    gates: Gates = field(default_factory=Gates)


@dataclass
class SimConfig:
    """Market-model assumptions shared by backtest and live paper trading."""
    quote_side_tvl_frac: float = 0.5     # share of pool TVL that is SOL-side liquidity competing with us
    competitor_depth_pct: float = 0.5    # ...assumed spread evenly this far below the price
    exit_slippage_bps: float = 100       # modelled exit swap cost when no executable quote is available
    exit_impact_coeff: float = 1.0       # extra cost = coeff * token value / pool TVL
    wallets_usd: tuple = (10.0, 100.0, 1000.0)   # every book runs once per virtual wallet size
    tx_fee_sol: float = 0.001            # base + priority fee per transaction (open, resize, close, exit swap)
    bin_array_rent_sol: float = 0.0      # non-refundable ~0.075 SOL per bin array we would have to create
    max_fee_rate: float = 0.10
    stale_after_s: float = 90            # live: no entries on data older than this
    bin_snapshot_pools: int = 20         # live: on-chain bin snapshots for this many most active pools
    bin_snapshot_max_age_s: float = 300  # use measured bin liquidity only while a snapshot is this fresh
    collect_filter: str = "volume_30m>500 && tvl>500 && is_blacklisted=false"  # live sampling universe


def default_books() -> list[BookConfig]:
    slow = Gates(min_vol5m_usd=3_000, min_vol5m_tvl_ratio=0.05, min_tvl_usd=20_000,
                 min_age_s=24 * 3600, min_history_s=3600, max_drop_5m_pct=0.10)
    return [
        BookConfig("fast_spot_30", range_pct=0.30),
        BookConfig("fast_spot_50", range_pct=0.50),
        BookConfig("fast_spot_70", range_pct=0.70),
        BookConfig("fast_spot_support", range_mode="support"),
        BookConfig("defensive_bidask_75", shape="bidask", range_pct=0.75),
        BookConfig("slow_cook", range_pct=0.70, size_frac=0.10, max_hold_s=4 * 3600, min_hold_s=900,
                   stop_loss_pct=0.20, take_profit_pct=None, fee_collapse_ratio=0.1,
                   fee_collapse_window_s=1800, cooldown_s=3600, gates=slow),
    ]


def _build(cls, data: dict):
    known = {f.name for f in fields(cls)}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"unknown {cls.__name__} keys: {sorted(unknown)}")
    return cls(**data)


def load_config(path: Optional[str]) -> tuple[SimConfig, list[BookConfig]]:
    if not path:
        return SimConfig(), default_books()
    raw = json.load(open(path))
    sim = _build(SimConfig, raw.get("sim", {}))
    sim.wallets_usd = tuple(sim.wallets_usd)
    books = []
    for b in raw.get("books", []):
        b = dict(b)
        gates = _build(Gates, b.pop("gates", {}))
        books.append(_build(BookConfig, {**b, "gates": gates}))
    return sim, books or default_books()


def dump_config(sim: SimConfig, books: list[BookConfig]) -> str:
    return json.dumps({"sim": asdict(sim), "books": [asdict(b) for b in books]}, indent=2)
