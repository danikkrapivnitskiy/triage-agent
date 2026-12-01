import pytest

from payments.client import SandboxClient
from payments.errors import InvalidAmount


def test_sandbox_charge_is_accepted() -> None:
    client = SandboxClient.from_env()
    receipt = client.charge(amount_cents=1250, currency="EUR")
    assert receipt.status == "accepted"


def test_charge_rejects_zero_amount() -> None:
    client = SandboxClient(offline=True)
    with pytest.raises(InvalidAmount):
        client.charge(amount_cents=0, currency="EUR")


def test_charge_formats_currency() -> None:
    assert SandboxClient(offline=True).format_amount(1250, "EUR") == "12.50 EUR"
