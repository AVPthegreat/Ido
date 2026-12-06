from shop.refund import refundable


def test_refund_never_exceeds_what_is_left_of_the_charge():
    assert refundable(1000, 400, 900) == 600
