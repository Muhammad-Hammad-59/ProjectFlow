"""Card positions in app/tasks/positions.py, checked directly. Only the last test uses the database."""
import re

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy import text

from app.db.session import SessionLocal
from app.tasks.positions import position_between

FORMAT = re.compile(r"[0-9]{8}([0-9A-Za-z]*[1-9A-Za-z])?")


def insert_at(positions, i):
    """Add a card so that it becomes number `i` in the list."""
    low = positions[i - 1] if i else None
    high = positions[i] if i < len(positions) else None
    new = position_between(low, high)
    assert FORMAT.fullmatch(new) and new != "00000000", (low, high, new)
    assert (low is None or low < new) and (high is None or new < high), (low, high, new)
    positions.insert(i, new)


@given(
    st.sampled_from([[], ["00000001"], ["00000000V"], ["99999999"], ["99999999z"], ["50000000", "50000001V"]]),
    st.lists(st.integers(min_value=0, max_value=10_000), max_size=60),
)
def test_there_is_always_room_anywhere(start, places):
    positions = list(start)
    for place in places:
        insert_at(positions, place % (len(positions) + 1))


def test_positions_stay_short_at_both_ends():
    positions = []
    for _ in range(1000):
        insert_at(positions, len(positions))
        insert_at(positions, 0)
    assert {len(p) for p in positions} == {8}


@pytest.mark.parametrize("pair", [("50000000", "50000000"), ("50000001", "50000000")])
def test_wrong_order_is_refused(pair):
    with pytest.raises(ValueError):
        position_between(*pair)


def test_postgresql_sorts_them_the_same_way():
    positions = []
    for i in range(150):  # always near the middle, so the endings use every kind of character
        insert_at(positions, (len(positions) + i % 3) // 2)
    assert any(len(p) > 8 for p in positions)
    with SessionLocal() as db:
        rows = db.scalars(text('SELECT p FROM unnest(CAST(:p AS text[])) AS p ORDER BY p COLLATE "C"'),
                          {"p": positions[::-1]}).all()
    assert rows == positions
