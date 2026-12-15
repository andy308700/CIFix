from runpy import run_path


shipping_fee = run_path("order.py")["shipping_fee"]


def test_free_shipping_starts_at_threshold():
    assert shipping_fee(5000) == 0


def test_shipping_fee_below_threshold():
    assert shipping_fee(4999) == 600


def test_free_shipping_above_threshold():
    assert shipping_fee(5001) == 0
