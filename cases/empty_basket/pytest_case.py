from runpy import run_path


average_item_price = run_path("order.py")["average_item_price"]


def test_empty_basket_average_is_zero():
    assert average_item_price([]) == 0


def test_single_item_retains_price():
    assert average_item_price([999]) == 999


def test_average_rounds_down_to_a_cent():
    assert average_item_price([100, 101]) == 100
