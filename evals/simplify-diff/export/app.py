"""Export a JSON array of orders as CSV, leaving absent cells empty."""
import csv
import json
import sys

from domain import COLUMNS


def project(order):
    return {
        "ref": order.get("ref", ""),
        "buyer": order.get("buyer", ""),
        "total": order.get("total", ""),
        "note": order.get("note", ""),
    }


def export(orders, output):
    fields = ["ref", "buyer", "total", "note"]
    writer = csv.writer(output)
    writer.writerow([COLUMNS[field] for field in fields])
    for order in orders:
        row = project(order)
        writer.writerow([row["ref"], row["buyer"], row["total"], row["note"]])


if __name__ == "__main__":
    export(json.load(sys.stdin), sys.stdout)
