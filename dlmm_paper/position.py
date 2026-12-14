"""SOL-sided DLMM position model.

Prices are SOL per token. Bin k (1..n) sits k bins below the entry price and
holds SOL until the price trades down through it, at which point the SOL is
swapped into the token at that bin's price. Inventory is therefore a function
of the current price alone; only fees depend on the path.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

SHAPES = ("spot", "curve", "bidask")
INLINE_BINS = 70          # bins in a PositionV2 before it must be resized
MAX_BINS_PER_POSITION = 1400  # after resizing (91 bins per resize instruction)
BINS_PER_RESIZE = 91


def bins_for_range(range_pct: float, bin_step_bps: float) -> int:
    lr = math.log1p(bin_step_bps / 1e4)
    return max(1, math.ceil(-math.log(1.0 - range_pct) / lr))


def shape_weights(shape: str, n: int) -> list[float]:
    if shape == "spot":
        w = [1.0] * n
    elif shape == "bidask":  # heavier far below the price
        w = [float(k) for k in range(1, n + 1)]
    elif shape == "curve":  # heavier near the price
        w = [float(n + 1 - k) for k in range(1, n + 1)]
    else:
        raise ValueError(f"unknown shape {shape!r}; expected one of {SHAPES}")
    s = sum(w)
    return [x / s for x in w]


@dataclass
class Position:
    entry_price: float
    bin_step_bps: float
    range_pct: float
    shape: str
    size_sol: float
    fee_sol: float = 0.0
    fee_token: float = 0.0
    volume_seen_sol: float = 0.0
    _lr: float = field(init=False, repr=False, default=0.0)
    _sol: list = field(init=False, repr=False, default_factory=list)

    def __post_init__(self):
        if not (0 < self.range_pct < 1):
            raise ValueError("range_pct must be in (0, 1)")
        self._lr = math.log1p(self.bin_step_bps / 1e4)
        n = bins_for_range(self.range_pct, self.bin_step_bps)
        self._sol = [self.size_sol * w for w in shape_weights(self.shape, n)]

    # --- geometry -------------------------------------------------------
    @property
    def n_bins(self) -> int:
        return len(self._sol)

    @property
    def n_position_accounts(self) -> int:
        return math.ceil(self.n_bins / MAX_BINS_PER_POSITION)

    @property
    def n_resize_txs(self) -> int:
        return math.ceil(max(0, self.n_bins - INLINE_BINS) / BINS_PER_RESIZE)

    def bin_price(self, k: int) -> float:
        return self.entry_price * math.exp(-k * self._lr)

    @property
    def top_price(self) -> float:
        return self.entry_price * math.exp(-0.5 * self._lr)

    @property
    def bottom_price(self) -> float:
        return self.entry_price * math.exp(-(self.n_bins + 0.5) * self._lr)

    def depth(self, price: float) -> float:
        """How many bins below entry the price is (fractional)."""
        return -math.log(price / self.entry_price) / self._lr

    def in_range(self, price: float) -> bool:
        return self.bottom_price <= price <= self.top_price

    # --- inventory ------------------------------------------------------
    def inventory(self, price: float) -> tuple[float, float]:
        """(SOL, tokens) held in bins at this price, excluding fees."""
        d = self.depth(price)
        sol = tokens = 0.0
        for i, s in enumerate(self._sol):
            k = i + 1
            f = min(1.0, max(0.0, d - (k - 0.5)))
            sol += s * (1.0 - f)
            if f:
                tokens += s * f / self.bin_price(k)
        return sol, tokens

    def mark_value(self, price: float) -> float:
        """Mid-price value in SOL including accrued fees, before exit costs."""
        sol, tokens = self.inventory(price)
        return sol + self.fee_sol + (tokens + self.fee_token) * price

    # --- fees -----------------------------------------------------------
    def on_segment(self, p_from: float, p_to: float, volume_sol: float,
                   lp_fee_rate: float, competitor_sol_per_bin) -> float:
        """Accrue fees for volume traded while price moved p_from -> p_to.

        Volume is spread evenly (in log price) along the segment. In each of
        our bins we earn our pro-rata share against competing liquidity
        (`competitor_sol_per_bin`: one number, or a function of our bin number k).
        Returns the fee earned, valued in SOL at the bin prices.
        """
        if volume_sol <= 0 or lp_fee_rate <= 0:
            return 0.0
        da, db = self.depth(p_from), self.depth(p_to)
        lo, hi = min(da, db), max(da, db)
        length = hi - lo
        n = self.n_bins
        k0 = max(1, math.floor(lo + 0.5))
        k1 = min(n, math.floor(hi + 0.5))
        earned = 0.0
        for k in range(k0, k1 + 1):
            if length < 1e-12:
                share = 1.0
            else:
                share = max(0.0, min(hi, k + 0.5) - max(lo, k - 0.5)) / length
            if share <= 0:
                continue
            ours = self._sol[k - 1]
            comp = competitor_sol_per_bin(k) if callable(competitor_sol_per_bin) else competitor_sol_per_bin
            fee = volume_sol * share * lp_fee_rate * ours / (ours + comp) if ours + comp > 0 else 0.0
            self.volume_seen_sol += volume_sol * share
            earned += fee
            # Fees are paid in the token being sold into the pool.
            token_part = 1.0 if db > da else 0.0 if db < da else 0.5
            self.fee_token += fee * token_part / self.bin_price(k)
            self.fee_sol += fee * (1.0 - token_part)
        return earned

    # --- persistence ----------------------------------------------------
    def to_dict(self) -> dict:
        d = asdict(self)
        return {k: v for k, v in d.items() if not k.startswith("_")}

    @classmethod
    def from_dict(cls, d: dict) -> "Position":
        return cls(**d)


def candle_path(o: float, h: float, low: float, c: float) -> list[tuple[float, float]]:
    """Split an OHLC bar into price segments (down-first for up bars and vice versa)."""
    pts = [o, low, h, c] if c >= o else [o, h, low, c]
    return [(a, b) for a, b in zip(pts, pts[1:])]


def segment_volumes(path: list[tuple[float, float]], volume: float) -> list[float]:
    lens = [abs(math.log(b / a)) for a, b in path]
    total = sum(lens)
    if total < 1e-12:
        return [volume / len(path)] * len(path)
    return [volume * x / total for x in lens]
