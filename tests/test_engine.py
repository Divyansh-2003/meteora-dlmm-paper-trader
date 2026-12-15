import json
from dataclasses import replace

import pytest

from dlmm_paper.backtest import bar_between, run_recording
from dlmm_paper.config import BookConfig, Gates, SimConfig, default_books, load_config
from dlmm_paper.engine import Bar, Engine
from dlmm_paper.ledger import Ledger, pack_bins, unpack_bins
from dlmm_paper.report import book_stats, format_table
from dlmm_paper.sources import PoolMeta, parse_pool

T0 = 1_800_000_000.0


def meta(**kw) -> PoolMeta:
    base = dict(address="POOL", name="TOK-SOL", token_mint="MINT", token_symbol="TOK", token_decimals=6,
                sol_is_x=False, bin_step_bps=100, base_fee_rate=0.02, dynamic_fee_rate=0.0,
                protocol_fee_share=0.05, created_at=T0 - 7200, price=1e-6, sol_usd=100.0, tvl_usd=20_000,
                mcap_usd=1_000_000, holders=2000, freeze_disabled=True, is_blacklisted=False,
                cum_volume_usd=5e6, cum_fees_usd=10_000, ts=T0)
    return PoolMeta(**{**base, **kw})


def bar(i, c=1e-6, o=None, vol=4000.0, **kw) -> Bar:
    o = c if o is None else o
    return Bar(T0 + 60 * (i + 1), 60, o, max(o, c), min(o, c), c, vol, 100.0, 20_000, 1_000_000, **kw)


def engine(books=None, sim=None, **kw):
    led = Ledger()
    return Engine(sim or SimConfig(wallets_usd=(100.0,)), books or [BookConfig("b")], led, "t", **kw), led


def warm(e, m, n=10, **kw):   # the 10th one-minute bar completes the 10 minutes of history the gates need
    for i in range(n):
        e.on_bar(m, bar(i, **kw))
    return n


def test_accepts_after_history_and_records_signal_with_sizing():
    e, led = engine()
    m = meta()
    warm(e, m)
    pos = led.rows("SELECT * FROM positions")
    assert len(pos) == 1 and pos[0]["status"] == "open"
    assert pos[0]["size_sol"] == pytest.approx(0.2)            # 20% of a $100 wallet at $100/SOL
    sig = led.rows("SELECT * FROM signals WHERE accepted=1")
    assert len(sig) == 1 and sig[0]["ts"] == pos[0]["opened_ts"]
    assert json.loads(sig[0]["features"])["size_cap"] == "wallet_fraction"
    early = led.rows("SELECT reasons FROM signals WHERE accepted=0 AND ts < ?", (pos[0]["opened_ts"],))
    assert early and all("history" in json.loads(r["reasons"]) for r in early)


@pytest.mark.parametrize("change,reason", [
    (dict(mcap_usd=100_000), "mcap_low"), (dict(holders=10), "holders"),
    (dict(freeze_disabled=False), "freeze_authority"), (dict(is_blacklisted=True), "blacklisted"),
    (dict(cum_fees_usd=100), "pool_fees"), (dict(created_at=T0 + 300), "too_young"),
])
def test_gates_reject_and_log_reason(change, reason):
    e, led = engine()
    m = meta(**change)
    for i in range(12):
        b = bar(i)
        b.mcap_usd = m.mcap_usd
        e.on_bar(m, b)
    assert not led.rows("SELECT * FROM positions")
    rej = led.rows("SELECT reasons, ts FROM signals WHERE accepted=0 ORDER BY ts")
    assert reason in json.loads(rej[-1]["reasons"]) and rej[-1]["ts"] > T0


def test_no_trigger_means_no_signal_row():
    e, led = engine()
    warm(e, meta(), vol=10.0)
    assert not led.rows("SELECT * FROM signals")


def test_free_fall_rejected():
    e, led = engine()
    m = meta()
    for i in range(9):
        e.on_bar(m, bar(i, vol=100.0))
    e.on_bar(m, bar(9, c=0.6e-6, o=1e-6, vol=50_000.0))
    assert not led.rows("SELECT * FROM positions")
    assert "free_fall" in json.loads(led.rows("SELECT reasons FROM signals ORDER BY id DESC")[0]["reasons"])


def test_max_hold_exit_books_all_costs():
    e, led = engine()
    m = meta()
    n = warm(e, m)
    for i in range(n, n + 8):
        e.on_bar(m, bar(i))
    p = led.rows("SELECT * FROM positions ORDER BY id")[0]
    assert p["status"] == "closed" and p["exit_reason"] == "max_hold"
    assert p["closed_ts"] - p["opened_ts"] == pytest.approx(360)
    assert p["tx_cost_sol"] > 0
    assert p["net_pnl_sol"] == pytest.approx(
        p["fees_sol"] + p["inventory_pnl_sol"] - p["swap_cost_sol"] - p["tx_cost_sol"])


def test_stop_loss_marks_tokens_at_exit_quote_not_mid():
    quotes = []

    def quoter(m, tokens, price):
        quotes.append(tokens)
        return tokens * price * 0.5, "test_quote"     # executable quote far below mid

    e, led = engine(exit_quoter=quoter)
    m = meta()
    n = warm(e, m)
    e.on_bar(m, bar(n, c=0.6e-6, o=1e-6, vol=100.0))
    p = led.rows("SELECT * FROM positions ORDER BY id")[0]
    assert p["exit_reason"] == "stop_loss" and p["exit_source"] == "test_quote"
    assert quotes and p["swap_cost_sol"] > 0
    assert p["net_pnl_sol"] < p["inventory_pnl_sol"]


def test_range_breach_exit():
    e, led = engine([BookConfig("b", range_pct=0.3, stop_loss_pct=0.99)])
    m = meta()
    n = warm(e, m)
    e.on_bar(m, bar(n, c=0.5e-6, o=1e-6, vol=100.0))
    assert led.rows("SELECT exit_reason FROM positions")[0]["exit_reason"] == "range_breach"


def test_fee_velocity_collapse_exit():
    e, led = engine([BookConfig("b", max_hold_s=3600)])
    m = meta()
    n = warm(e, m)
    for i in range(n, n + 4):
        e.on_bar(m, bar(i, vol=1.0))
    assert led.rows("SELECT exit_reason FROM positions")[0]["exit_reason"] == "fee_velocity_collapse"


def test_cooldown_blocks_immediate_reentry():
    e, led = engine()
    m = meta()
    n = warm(e, m)
    for i in range(n, n + 12):
        e.on_bar(m, bar(i))
    assert len(led.rows("SELECT * FROM positions")) == 1
    assert led.rows("SELECT * FROM signals WHERE reasons LIKE '%cooldown%'")


def test_size_is_capped_by_measured_bin_liquidity():
    e, led = engine(sim=SimConfig(wallets_usd=(1000.0,)))
    m = meta()
    for i in range(9):
        e.on_bar(m, bar(i))
    bins = [(-k, 0, int(0.01e9), 1, 0, 0) for k in range(1, 80)]   # 0.01 SOL resting per bin below price
    e.set_bin_liquidity(m, T0 + 60 * 9, 0, bins)
    e.on_bar(m, bar(9))
    sig = json.loads(led.rows("SELECT features FROM signals WHERE accepted=1")[0]["features"])
    assert sig["size_cap"] == "bin_liquidity[onchain_bins]"
    assert sig["size_sol"] == pytest.approx(0.10 * 0.01 * 69, rel=0.05)   # far below 20% of 10 SOL


def test_tiny_capped_size_is_rejected_not_traded():
    e, led = engine(sim=SimConfig(wallets_usd=(1000.0,)))
    m = meta()
    for i in range(9):
        e.on_bar(m, bar(i))
    e.set_bin_liquidity(m, T0 + 60 * 9, 0, [(-1, 0, 1000, 1, 0, 0)])
    e.on_bar(m, bar(9))
    assert not led.rows("SELECT * FROM positions")
    last = json.loads(led.rows("SELECT reasons FROM signals ORDER BY id DESC")[0]["reasons"])
    assert last == ["size_below_min:bin_liquidity[onchain_bins]"]


def test_fine_step_pools_rejected_for_bin_count():
    e, led = engine()
    warm(e, meta(bin_step_bps=1))
    assert not led.rows("SELECT * FROM positions")
    assert led.rows("SELECT * FROM signals WHERE reasons LIKE '%too_many_bins%'")


def test_wallet_sizes_run_side_by_side_and_report_usd_and_sol_returns():
    e, led = engine(sim=SimConfig(wallets_usd=(10.0, 100.0, 1000.0)))
    m = meta()
    n = warm(e, m)
    for i in range(n, n + 8):
        e.on_bar(m, bar(i))
    e.commit()
    stats = book_stats(led, "t")
    assert [s["wallet_usd"] for s in stats] == [10.0, 100.0, 1000.0]
    for s in stats:
        assert s["trades"] == 1
        assert s["nlv_usd"] == pytest.approx(s["wallet_usd"] * (1 + s["return_usd_pct"] / 100))
        assert s["return_sol_pct"] == pytest.approx(s["return_usd_pct"])     # SOL price flat in this fixture
    # fixed transaction costs weigh most on the smallest wallet
    assert stats[0]["return_sol_pct"] < stats[1]["return_sol_pct"] < stats[2]["return_sol_pct"]
    assert "Scaling" in format_table(stats)


def test_usd_return_includes_sol_price_move():
    e, led = engine([BookConfig("b", gates=Gates(min_vol5m_usd=1e12))])
    m = meta()
    e.on_bar(m, bar(0))
    b = bar(1)
    b.sol_usd = 110.0
    e.on_bar(m, b)
    e.commit()
    s = book_stats(led, "t")[0]
    assert s["return_sol_pct"] == pytest.approx(0.0)
    assert s["return_usd_pct"] == pytest.approx(10.0)


def test_restore_resumes_open_positions_and_balances():
    e, led = engine()
    m = meta()
    warm(e, m)
    e.commit()
    e2 = Engine(e.sim, [BookConfig("b")], led, "t")
    e2.restore()
    assert list(e2.books[0].open) == ["POOL"]
    assert e2.books[0].free_sol == pytest.approx(e.books[0].free_sol)


def test_recorded_samples_replay_without_lookahead(tmp_path):
    src = Ledger()
    m0 = meta(ts=T0)
    for i in range(60):
        m = replace(m0, ts=T0 + 15 * i, cum_volume_usd=5e6 + 1000 * i, cum_fees_usd=10_000 + 20 * i)
        src.sample(m, json.dumps(m.__dict__) if i == 0 else None)
    out = Ledger()
    e = run_recording(SimConfig(wallets_usd=(100.0,)), [BookConfig("b")], src, out, "r", log=lambda s: None)
    sig = out.rows("SELECT ts, accepted FROM signals ORDER BY ts")
    first_ok = next(r["ts"] for r in sig if r["accepted"])
    assert first_ok >= T0 + 600                              # needs 10 minutes of observed history first
    assert e.stats["accepted"] >= 1
    assert not out.rows("SELECT * FROM positions WHERE status='open'")


def test_bar_between_uses_cumulative_deltas():
    a = meta(ts=T0, price=1e-6)
    b = replace(a, ts=T0 + 15, price=0.9e-6, cum_volume_usd=a.cum_volume_usd + 500, cum_fees_usd=a.cum_fees_usd + 9)
    x = bar_between(a, b)
    assert (x.dt, x.vol_usd, x.fee_usd, x.o, x.c, x.l) == (15, 500, 9, 1e-6, 0.9e-6, 0.9e-6)


def test_parse_pool_normalises_price_to_sol_per_token():
    tok = {"address": "MINT", "symbol": "TOK", "decimals": 6, "holders": 5, "freeze_authority_disabled": True,
           "market_cap": 1.0, "price": 0.5}
    sol = {"address": "So11111111111111111111111111111111111111112", "symbol": "SOL", "decimals": 9, "price": 100.0}
    raw = {"address": "P", "name": "x", "token_x": tok, "token_y": sol, "current_price": 0.005, "tvl": 1,
           "pool_config": {"bin_step": 100, "base_fee_pct": 2.0, "protocol_fee_pct": 5.0}, "created_at": 1000}
    assert parse_pool(raw).price == 0.005 and not parse_pool(raw).sol_is_x
    flipped = {**raw, "token_x": sol, "token_y": tok, "current_price": 200.0}
    assert parse_pool(flipped).price == pytest.approx(0.005) and parse_pool(flipped).sol_is_x
    assert parse_pool({**raw, "token_y": {**tok, "address": "USDC"}}) is None
    assert parse_pool(raw).base_fee_rate == pytest.approx(0.02)


def test_bin_blob_round_trip():
    bins = [(-7162, 5, 7, 2 ** 100, 2 ** 70, 3), (12, 0, 2 ** 63, 1, 0, 0)]
    assert unpack_bins(pack_bins(bins)) == bins


def test_config_round_trip_and_unknown_keys(tmp_path):
    from dlmm_paper.config import dump_config
    p = tmp_path / "c.json"
    p.write_text(dump_config(SimConfig(), default_books()))
    sim, books = load_config(str(p))
    assert sim == SimConfig() and books == default_books()
    p.write_text(json.dumps({"sim": {"sign_transactions": True}}))
    with pytest.raises(ValueError):
        load_config(str(p))


def test_history_only_bars_do_not_touch_restored_positions():
    e, led = engine()
    m = meta()
    warm(e, m)
    t = next(iter(e.books[0].open.values()))
    fees, opened = t.pos.fee_sol + t.pos.fee_token, t.opened_ts
    # warm-up candles replayed after a restart: older than the position, with a crash that would stop it out
    e.on_bar(m, Bar(opened - 300, 300, 1e-6, 1e-6, 1e-8, 1e-8, 9e5, 100.0, 20_000, 1_000_000), history_only=True)
    assert e.books[0].open and t.pos.fee_sol + t.pos.fee_token == fees
    assert not led.rows("SELECT 1 FROM positions WHERE closed_ts IS NOT NULL")


def test_volume_from_a_sampling_gap_is_not_counted_as_recent():
    e, _ = engine()
    m = meta()
    e.on_bar(m, Bar(T0, 60, 1e-6, 1e-6, 1e-6, 1e-6, 0.0, 100.0, 20_000, 1_000_000), allow_entries=False)
    # the pool reappears after an hour; the cumulative delta covers the whole gap
    e.on_bar(m, Bar(T0 + 3600, 3600, 1e-6, 1e-6, 1e-6, 1e-6, 120_000.0, 100.0, 20_000, 1_000_000),
             allow_entries=False)
    assert e.features(m.address, T0 + 3600)["vol5m_usd"] == pytest.approx(10_000.0)
    assert e.features(m.address, T0 + 3615)["vol5m_usd"] == pytest.approx(120_000.0 * 285 / 3600)


def test_token_only_bins_and_unmeasured_bins_still_compete():
    e, _ = engine()
    e.sol_usd = 100.0
    m = meta()   # SOL is token Y (column 2), token has 6 decimals at 1e-6 SOL
    e.set_bin_liquidity(m, T0, 0, [(-1, 0, 5 * 10**9), (-2, 3 * 10**12, 0)])
    comp, source = e.competitor(m, T0 + 1)
    assert source == "onchain_bins"
    assert comp(1) == pytest.approx(5.0)
    assert comp(2) == pytest.approx(3.0)     # 3e6 tokens at 1e-6 SOL
    assert comp(3) == 0.0                     # measured and empty
    flat, _ = Engine(SimConfig(wallets_usd=(100.0,)), [BookConfig("b")], Ledger(), "t").competitor(m, T0 + 1)
    assert comp(500) == flat(500) > 0         # beyond the fetched bin arrays: modelled, not zero


# ---------------------------------------------------------------- rent, priority fees, research books, history
def test_priority_fee_is_charged_on_every_transaction():
    costs = []
    for prio in (0.0, 0.002):
        e, led = engine(sim=SimConfig(wallets_usd=(100.0,), priority_fee_sol=prio))
        m = meta()
        n = warm(e, m)
        for i in range(n, n + 12):
            e.on_bar(m, bar(i))
        e.close_all({m.address: m}, "end")
        rows = led.rows("SELECT tx_cost_sol FROM positions WHERE closed_ts IS NOT NULL")
        assert rows
        costs.append(rows[0]["tx_cost_sol"])
    assert costs[1] > costs[0]
    assert (costs[1] - costs[0]) / 0.002 == pytest.approx(round((costs[1] - costs[0]) / 0.002))


@pytest.mark.parametrize("present,one_array,two_arrays", [([-2, -1, 0], 0, 0), ([-1, 0], 0, 1), ([0], 1, 2)])
def test_missing_bin_arrays_charge_rent_and_existing_ones_do_not(present, one_array, two_arrays):
    m = meta()   # SOL is token Y, so the position sits in bins -1 downward: -1..-70 is array -1, then array -2
    e, _ = engine()
    e.set_bin_liquidity(m, T0, 0, [], {"lo": -2, "hi": 1, "present": present})
    assert e.new_bin_arrays(m, T0 + 10, 70) == (one_array, "onchain")
    assert e.new_bin_arrays(m, T0 + 10, 100) == (two_arrays, "onchain")


def test_rent_is_part_of_the_position_cost_and_wallet_balance():
    sim = SimConfig(wallets_usd=(1000.0,), bin_array_rent_sol=0.075, unknown_bin_array_new_frac=1.0)
    e, led = engine(sim=sim)
    m = meta()
    n = warm(e, m)
    book = e.books[0]
    assert book.open
    t = next(iter(book.open.values()))
    assert t.rent_sol > 0
    assert book.free_sol == pytest.approx(book.start_sol - t.pos.size_sol - t.rent_sol)
    del n
    e.close_all({m.address: m}, "end")
    row = led.rows("SELECT * FROM positions")[0]
    assert row["tx_cost_sol"] >= t.rent_sol
    assert book.free_sol == pytest.approx(book.start_sol + row["net_pnl_sol"])


def test_stale_array_snapshot_falls_back_to_the_assumption():
    e, _ = engine(sim=SimConfig(wallets_usd=(100.0,), unknown_bin_array_new_frac=0.5))
    m = meta()
    e.set_bin_liquidity(m, T0, 0, [], {"lo": -1, "hi": 1, "present": [-1, 0, 1]})
    assert e.new_bin_arrays(m, T0 + 10_000, 70) == (0.5, "assumed")


def test_research_books_cover_every_variant_in_the_yaml():
    import re
    from pathlib import Path

    from dlmm_paper.config import RESEARCH_NOT_MODELLED, RESEARCH_UNSUPPORTED, books_for, research_books
    text = (Path(__file__).parent.parent / "strategies" / "research_variants.yaml").read_text()
    ids = set(re.findall(r"^\s*- id: (\w+)", text, re.M))
    assert ids
    mapped = {b.name[3:] for b in research_books()}
    assert mapped == set(RESEARCH_NOT_MODELLED)
    assert mapped | set(RESEARCH_UNSUPPORTED) == ids
    assert not mapped & set(RESEARCH_UNSUPPORTED)
    assert len(books_for("all")) == len(default_books()) + len(mapped)


def test_bin_step_gate():
    e, led = engine(books=[BookConfig("b", gates=Gates(bin_steps=(80, 125)))])
    warm(e, meta())
    assert not e.books[0].open
    assert any("bin_step" in r["reasons"] for r in led.rows("SELECT reasons FROM signals"))


def test_history_bars_have_no_lookahead_and_normalise_price():
    from dlmm_paper.history import history_bars
    day = 86400
    d0 = int(T0) // day * day
    data = {
        "daily_candles": [{"timestamp": d0, "open": 2.0, "high": 4.0, "low": 1.0, "close": 3.0, "volume": 10.0},
                          {"timestamp": d0 + day, "open": 3.0, "high": 3.0, "low": 3.0, "close": 3.0, "volume": 9e4}],
        "daily_fees": [{"timestamp": d0, "volume": 10.0, "fees": 1.0},
                       {"timestamp": d0 + day, "volume": 9e4, "fees": 900.0}],
        "active_days": [d0 + day],
        "candles": [{"timestamp": d0 + day, "open": 3.0, "high": 3.0, "low": 3.0, "close": 3.0, "volume": 4e4},
                    {"timestamp": d0 + day + 300, "open": 3.0, "high": 3.0, "low": 3.0, "close": 3.0, "volume": 5e4}],
        "fees": {str(d0 + day): [4e4, 400.0], str(d0 + day + 300): [5e4, 500.0]},
    }
    m = meta(cum_fees_usd=1901.0, price=3.0)
    out = history_bars(m, data, lambda ts: 100.0, 0.5, start=T0)   # pool older than the window
    assert [b.dt for b, _ in out] == [day, 300, 300]          # quiet day as one bar, active day as 5m bars
    assert [cum for _, cum in out] == [1001.0, 1401.0, 1901.0]  # 1000 earned before the window, then as it accrues
    later = history_bars(m, dict(data, fees_after=600.0), lambda ts: 100.0, 0.5, start=T0)
    assert later[0][1] == 401.0                               # fees earned after the cutoff are not history
    born = history_bars(m, data, lambda ts: 100.0, 0.5, start=T0 - 9000)
    assert [cum for _, cum in born] == [1.0, 401.0, 901.0]    # a pool created inside the window starts at zero
    assert out[1][0].tvl_usd == pytest.approx(0.5 * (10.0 + 4e4))
    assert out[1][0].fee_usd == 400.0
    inv = history_bars(meta(cum_fees_usd=1901.0, price=1 / 3, sol_is_x=True), data, lambda ts: 100.0, 0.5, T0)
    assert inv[0][0].o == pytest.approx(0.5) and inv[0][0].h == pytest.approx(1.0) and inv[0][0].l == 0.25


def test_carry_keeps_books_and_positions_but_not_recordings(tmp_path):
    from dlmm_paper.ledger import carry_state
    src, dst = str(tmp_path / "a.sqlite"), str(tmp_path / "b.sqlite")
    a = Ledger(src)
    a.book_start("r", "b@10", "b", 10.0, 0.2, 50.0, 1.0)
    a._exec("INSERT INTO positions(run,book,pool,status,size_sol,size_cap) VALUES('r','b@10','p','open',0.1,'wallet_fraction')")
    a.signal("r", 1.0, "p", "n", "b@10", False, ["tvl"], {})
    a.commit()
    a.db.close()
    carry_state(src, dst)
    b = Ledger(dst)
    assert [tuple(r) for r in b.rows("SELECT book,start_sol FROM books")] == [("b@10", 0.2)]
    assert [tuple(r) for r in b.rows("SELECT id,pool,status,size_cap FROM positions")] == [(1, "p", "open", "wallet_fraction")]
    assert b.rows("SELECT count(*) c FROM signals")[0]["c"] == 0
