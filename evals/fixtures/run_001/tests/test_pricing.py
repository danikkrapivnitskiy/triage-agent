from decimal import Decimal

from shop.cart import Cart, Line
from shop.pricing import checkout_total


def make_cart() -> Cart:
    return Cart(lines=[Line(sku="A-17", qty=2, unit_price=Decimal("100.00"))])


def test_checkout_applies_member_rate() -> None:
    total = checkout_total(make_cart(), member_rate=20)
    assert total == Decimal("160.00")


def test_checkout_without_rate_keeps_subtotal() -> None:
    assert checkout_total(make_cart(), member_rate=0) == Decimal("200.00")
