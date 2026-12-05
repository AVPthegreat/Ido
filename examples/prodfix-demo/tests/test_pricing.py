from shop.pricing import average_order_value


def test_average_order_value():
    assert average_order_value([{"amount": 10}, {"amount": 20}]) == 15
