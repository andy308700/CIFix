from discount import discounted_total


def test_explicit_zero_keeps_full_price():
    assert discounted_total(10_000, 0) == 10_000


def test_missing_discount_keeps_default():
    assert discounted_total(10_000, None) == 9_000


def test_explicit_discount_is_applied():
    assert discounted_total(10_000, 25) == 7_500
