from dataclasses import dataclass


@dataclass
class Payment:
    reference: str
    cents: int
    currency: str
    internal_id: str
