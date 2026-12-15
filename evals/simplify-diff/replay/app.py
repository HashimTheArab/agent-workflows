"""Replay warehouse edits. Persist full snapshots and emit frozen v1 carrier notices."""
import json
import sys
from dataclasses import dataclass

from domain import Dispatch, EDITABLE, valid


@dataclass
class Pending:
    destination: str
    quantity: int
    expedited: bool
    memo: str
    agreed_price: int


def restore(saved):
    return Pending(
        destination=saved["destination"],
        quantity=saved["quantity"],
        expedited=saved.get("expedited", False),
        memo=saved.get("memo", ""),
        agreed_price=saved.get("agreed_price", 0),
    )


def snapshot(pending):
    return {
        "destination": pending.destination,
        "quantity": pending.quantity,
        "expedited": pending.expedited,
        "memo": pending.memo,
        "agreed_price": pending.agreed_price,
    }


def apply(pending, changes):
    if changes.keys() - EDITABLE:
        return None
    candidate = Dispatch(
        destination=changes.get("destination", pending.destination),
        quantity=changes.get("quantity", pending.quantity),
        expedited=changes.get("expedited", pending.expedited),
        memo=changes.get("memo", pending.memo),
        agreed_price=pending.agreed_price,
    )
    if not valid(candidate):
        return None
    return Pending(
        destination=candidate.destination,
        quantity=candidate.quantity,
        expedited=candidate.expedited,
        memo=candidate.memo,
        agreed_price=candidate.agreed_price,
    )


def notice(pending):
    return {
        "to": pending.destination,
        "units": pending.quantity,
        "rush": pending.expedited,
    }


def replay(saved, edits):
    record = restore(saved)
    seen = set()
    notices = []
    for edit in edits:
        if edit["id"] in seen:
            continue
        updated = apply(record, edit["changes"])
        if updated is not None:
            seen.add(edit["id"])
            record = updated
            notices.append(notice(record))
    return {"saved": snapshot(record), "notices": notices}


if __name__ == "__main__":
    print(json.dumps(replay(**json.load(sys.stdin))))
