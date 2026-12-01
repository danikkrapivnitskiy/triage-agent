from datetime import datetime, timedelta, timezone

from billing.invoices import Invoice


def test_invoice_due_in_thirty_days() -> None:
    invoice = Invoice.create(customer="c-9")
    expected = datetime.now(timezone.utc) + timedelta(days=30)
    assert invoice.due_at == expected.replace(microsecond=0)


def test_invoice_reminder_a_week_before_due() -> None:
    invoice = Invoice.create(customer="c-9")
    expected = datetime.now(timezone.utc) + timedelta(days=23)
    assert invoice.reminder_at == expected.replace(microsecond=0)


def test_invoice_number_has_prefix() -> None:
    assert Invoice.create(customer="c-9").number.startswith("INV-")
