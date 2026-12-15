"""Render stored payments for a v1 partner. The wire format is frozen."""
import json
import sys
from dataclasses import asdict, dataclass

from domain import Payment


@dataclass
class Receipt:
    reference: str
    cents: int
    currency: str


def to_receipt(payment):
    return Receipt(
        reference=payment.reference,
        cents=payment.cents,
        currency=payment.currency,
    )


def to_wire(receipt):
    values = asdict(receipt)
    return {
        "id": values["reference"],
        "amount": values["cents"],
        "currency": values["currency"],
    }


if __name__ == "__main__":
    payments = [Payment(**row) for row in json.load(sys.stdin)]
    receipts = [to_receipt(payment) for payment in payments]
    print(json.dumps([to_wire(receipt) for receipt in receipts]))
