"""Normalize a JSON batch of worker configs. Return null for each invalid config."""
import json
import sys

from domain import OPTIONS


def valid(name, value):
    _, low, high = OPTIONS[name]
    return type(value) is int and low <= value <= high


def normalize(raw):
    if not isinstance(raw, dict) or raw.keys() - {"workers", "delay", "attempts"}:
        return None
    workers = raw.get("workers", OPTIONS["workers"][0])
    delay = raw.get("delay", OPTIONS["delay"][0])
    attempts = raw.get("attempts", OPTIONS["attempts"][0])
    if not valid("workers", workers):
        return None
    if not valid("delay", delay):
        return None
    if not valid("attempts", attempts):
        return None
    return {"workers": workers, "delay": delay, "attempts": attempts}


if __name__ == "__main__":
    print(json.dumps([normalize(item) for item in json.load(sys.stdin)]))
