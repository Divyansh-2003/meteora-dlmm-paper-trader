import math

import pytest

from dlmm_paper.position import Position, bins_for_range, candle_path, segment_volumes, shape_weights


def test_bins_for_range_reaches_the_requested_depth():
    n = bins_for_range(0.5, 100)
    assert (1.01 ** -n) <= 0.5 < (1.01 ** -(n - 1))


@pytest.mark.parametrize("shape", ["spot", "curve", "bidask"])
def test_shape_weights_sum_to_one(shape):
    w = shape_weights(shape, 40)
    assert math.isclose(sum(w), 1.0)
    if shape == "bidask":
        assert w[-1] > w[0]
    if shape == "curve":
        assert w[0] > w[-1]


def test_unknown_shape_rejected():
    with pytest.raises(ValueError):
        shape_weights("wave", 3)


def test_inventory_is_all_sol_at_entry_and_all_tokens_below_range():
    p = Position(1.0, 100, 0.5, "spot", 2.0)
    assert p.inventory(1.0) == pytest.approx((2.0, 0.0))
    assert p.inventory(1.5) == pytest.approx((2.0, 0.0))          # price above entry: untouched
    sol, tokens = p.inventory(p.bottom_price * 0.9)
    assert sol == pytest.approx(0.0)
    assert tokens > 2.0                              # bought on the way down, below entry price
    # average buy price lies inside the range
    assert p.bottom_price < 2.0 / tokens < 1.0


def test_mark_value_falls_with_price_and_is_worse_than_holding_sol():
    p = Position(1.0, 100, 0.5, "spot", 2.0)
    v = [p.mark_value(x) for x in (1.0, 0.9, 0.7, 0.5, 0.3)]
    assert v == sorted(v, reverse=True)
    assert v[0] == pytest.approx(2.0)
    assert v[-1] < 2.0 * 0.6


def test_bidask_loses_less_than_spot_on_a_shallow_dip():
    spot = Position(1.0, 100, 0.75, "spot", 1.0)
    bidask = Position(1.0, 100, 0.75, "bidask", 1.0)
    assert bidask.mark_value(0.8) > spot.mark_value(0.8)


def test_fees_only_accrue_inside_the_range_and_scale_with_share():
    p = Position(1.0, 100, 0.3, "spot", 1.0)
    assert p.on_segment(1.2, 1.1, 100.0, 0.01, 1.0) == 0.0          # trading above our range
    alone = Position(1.0, 100, 0.3, "spot", 1.0)
    crowded = Position(1.0, 100, 0.3, "spot", 1.0)
    f_alone = alone.on_segment(1.0, 0.9, 100.0, 0.01, 0.0)
    f_crowded = crowded.on_segment(1.0, 0.9, 100.0, 0.01, lambda k: 10.0)
    assert f_alone == pytest.approx(100.0 * 0.01, rel=0.05)           # sole LP earns the whole LP fee
    assert 0 < f_crowded < f_alone / 100


def test_fee_is_paid_in_the_token_sold_into_the_pool():
    down = Position(1.0, 100, 0.3, "spot", 1.0)
    down.on_segment(1.0, 0.9, 10.0, 0.01, 0.0)       # price falling: tokens sold into our SOL
    assert down.fee_token > 0 and down.fee_sol == 0
    up = Position(1.0, 100, 0.3, "spot", 1.0)
    up.on_segment(0.9, 1.0, 10.0, 0.01, 0.0)         # price rising: SOL paid in
    assert up.fee_sol > 0 and up.fee_token == 0


def test_candle_path_and_volume_split():
    assert candle_path(1, 2, 0.5, 1.5) == [(1, 0.5), (0.5, 2), (2, 1.5)]
    assert candle_path(1.5, 2, 0.5, 1) == [(1.5, 2), (2, 0.5), (0.5, 1)]
    path = candle_path(1, 2, 0.5, 1.5)
    assert sum(segment_volumes(path, 90.0)) == pytest.approx(90.0)
    assert segment_volumes([(1, 1), (1, 1)], 10.0) == [5.0, 5.0]


def test_state_round_trip():
    p = Position(1.0, 80, 0.5, "curve", 1.5)
    p.on_segment(1.0, 0.8, 50.0, 0.02, 3.0)
    q = Position.from_dict(p.to_dict())
    assert q.inventory(0.7) == pytest.approx(p.inventory(0.7))
    assert (q.fee_sol, q.fee_token) == (p.fee_sol, p.fee_token)
