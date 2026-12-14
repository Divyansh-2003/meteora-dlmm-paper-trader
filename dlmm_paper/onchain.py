"""Read-only decoding of Meteora DLMM accounts (LbPair, BinArray) for per-bin liquidity snapshots."""
from __future__ import annotations

import base64
import hashlib
import math
import struct
from typing import Optional

from .net import rpc_read

PROGRAM_ID = "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo"
BINS_PER_ARRAY = 70
BIN_ARRAY_HEADER = 56      # discriminator 8, index i64, version u8 + padding 7, lb_pair 32
BIN_SIZE = 144
ACTIVE_ID_OFFSET = 76      # LbPair: discriminator 8, static params 32, variable params 32, seeds/type 4
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_P = 2 ** 255 - 19
_D = -121665 * pow(121666, _P - 2, _P) % _P


def b58decode(s: str) -> bytes:
    n = 0
    for ch in s:
        n = n * 58 + _B58.index(ch)
    pad = len(s) - len(s.lstrip("1"))
    return b"\0" * pad + n.to_bytes((n.bit_length() + 7) // 8, "big")


def b58encode(b: bytes) -> str:
    n, out = int.from_bytes(b, "big"), ""
    while n:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    return "1" * (len(b) - len(b.lstrip(b"\0"))) + out


def _on_curve(b: bytes) -> bool:
    y = int.from_bytes(b, "little") & ((1 << 255) - 1)
    if y >= _P:
        return False
    u, v = (y * y - 1) % _P, (_D * y * y + 1) % _P
    x2 = u * pow(v, _P - 2, _P) % _P
    return x2 == 0 or pow(x2, (_P - 1) // 2, _P) == 1


def find_program_address(seeds: list[bytes], program_id: str = PROGRAM_ID) -> str:
    pid = b58decode(program_id).rjust(32, b"\0")
    for bump in range(255, -1, -1):
        h = hashlib.sha256(b"".join(seeds) + bytes([bump]) + pid + b"ProgramDerivedAddress").digest()
        if not _on_curve(h):
            return b58encode(h)
    raise ValueError("no program address found")


def bin_array_index(bin_id: int) -> int:
    return bin_id // BINS_PER_ARRAY  # floor division, also for negative ids


def bin_array_address(lb_pair: str, index: int) -> str:
    return find_program_address([b"bin_array", b58decode(lb_pair).rjust(32, b"\0"), struct.pack("<q", index)])


def decode_active_id(lb_pair_data: bytes) -> tuple[int, int]:
    """(active bin id, bin step in bps)."""
    active_id, bin_step = struct.unpack_from("<iH", lb_pair_data, ACTIVE_ID_OFFSET)
    return active_id, bin_step


def decode_bin_array(data: bytes) -> tuple[int, list[tuple]]:
    """(array index, [(bin_id, amount_x, amount_y, liquidity_supply, fee_x_per_token, fee_y_per_token)]).

    Amounts are raw base units; the per-token fee accumulators are the program's Q64.64 running totals.
    """
    index = struct.unpack_from("<q", data, 8)[0]
    bins = []
    for i in range(BINS_PER_ARRAY):
        off = BIN_ARRAY_HEADER + i * BIN_SIZE
        ax, ay = struct.unpack_from("<QQ", data, off)
        u128 = lambda o: int.from_bytes(data[off + o:off + o + 16], "little")
        bins.append((index * BINS_PER_ARRAY + i, ax, ay, u128(32), u128(80), u128(96)))
    return index, bins


def _accounts(addresses: list[str]) -> tuple[int, list]:
    r = rpc_read("getMultipleAccounts", [addresses, {"encoding": "base64", "commitment": "confirmed"}])
    return r["context"]["slot"], [base64.b64decode(v["data"][0]) if v else None for v in r["value"]]


MAX_ARRAYS_EACH_SIDE = 4


def arrays_for_depth(bin_step_bps: float, depth_pct: float = 0.9) -> int:
    """Bin arrays needed on one side of the active bin to cover a range `depth_pct` below the price."""
    bins = math.ceil(-math.log(1 - depth_pct) / math.log(1 + bin_step_bps / 1e4))
    return max(1, min(MAX_ARRAYS_EACH_SIDE, math.ceil(bins / BINS_PER_ARRAY)))


def snapshot(lb_pair: str, arrays_each_side: Optional[int] = None) -> dict:
    """Current active bin, every non-empty bin in the bin arrays around it, and which of those arrays exist."""
    _, (pair,) = _accounts([lb_pair])
    if pair is None:
        raise ValueError(f"no LbPair account at {lb_pair}")
    active_id, bin_step = decode_active_id(pair)
    centre = bin_array_index(active_id)
    if arrays_each_side is None:
        arrays_each_side = arrays_for_depth(bin_step)
    indexes = list(range(centre - arrays_each_side, centre + arrays_each_side + 1))
    addrs = [bin_array_address(lb_pair, i) for i in indexes]
    slot, datas = _accounts([lb_pair] + addrs)
    active_id, bin_step = decode_active_id(datas[0])
    bins, present = [], []
    for i, d in zip(indexes, datas[1:]):
        if d and len(d) >= BIN_ARRAY_HEADER + BINS_PER_ARRAY * BIN_SIZE:
            present.append(i)
            bins += [b for b in decode_bin_array(d)[1] if b[1] or b[2]]
    return {"slot": slot, "active_id": active_id, "bin_step": bin_step, "bins": bins,
            "arrays": {"lo": indexes[0], "hi": indexes[-1], "present": present}}
