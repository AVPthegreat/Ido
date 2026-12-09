from shop.cart import line_total, shipping_fee


def test_line_total_without_discount():
    assert line_total(2_500, 2) == 5_000


def test_shipping_is_free_from_rs_499():
    assert shipping_fee(49_900) == 0
    assert shipping_fee(49_899) == 4_000
