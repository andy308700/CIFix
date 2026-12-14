import pytest

from discount import discounted_total


@pytest.mark.parametrize(
    ("subtotal", "rate", "total"),
    [
        (345, 0, 345),
        (399, None, 360),
        (399, 15, 340),
        (1_999, 100, 0),
        (0, None, 0),
        (1, 99, 1),
    ],
)
def test_discount_holdout(subtotal: int, rate: int | None, total: int):
    assert discounted_total(subtotal, rate) == total
