product_bug. The test expects 20 percent off 200.00 (160.00) and that is correct; the application code `apply_discount` subtracts the percent value as a flat amount (200 - 20 = 180).
The log shows the faulty line `return subtotal - Decimal(percent)` in `shop/pricing.py:42`; the test source is fine.
