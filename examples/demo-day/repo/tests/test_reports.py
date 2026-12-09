from shop.reports import average_order_value


def test_average_order_value():
    assert average_order_value([{"amount": 1_000}, {"amount": 3_000}]) == 20.0
