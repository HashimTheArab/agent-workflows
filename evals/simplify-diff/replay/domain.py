"""Dispatch records. A missing field in an older snapshot takes its current default."""
from dataclasses import dataclass


@dataclass
class Dispatch:
    destination: str
    quantity: int
    expedited: bool = False
    memo: str = ""
    agreed_price: int = 0


# The warehouse may change only these fields. Prices come from checkout.
EDITABLE = {"destination", "quantity", "expedited", "memo"}


def valid(record):
    return (isinstance(record.destination, str) and record.destination.strip()
            and type(record.quantity) is int and record.quantity > 0
            and type(record.expedited) is bool and isinstance(record.memo, str))
