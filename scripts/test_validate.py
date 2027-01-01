#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import io
import unittest
from unittest import mock

import validate


class MarketplaceOwnerTest(unittest.TestCase):
    def check(self, owner: object) -> None:
        load = validate.load_json

        def with_owner(path):
            data = load(path)
            return {**data, "owner": owner} if path.parent.name == ".claude-plugin" and path.name == "marketplace.json" else data

        with mock.patch.object(validate, "load_json", with_owner):
            validate.validate_manifests()

    def test_owner_name_must_be_a_nonempty_string(self) -> None:
        """omp refuses a catalog whose owner is not an object with a string name."""
        self.check({"name": "Someone"})
        for owner in (None, "Someone", ["Someone"], {}, {"name": ""}, {"name": 123}, {"name": ["Someone"]}):
            err = io.StringIO()
            with self.subTest(owner=owner):
                with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
                    self.check(owner)
                self.assertIn("owner.name", err.getvalue())


if __name__ == "__main__":
    unittest.main()
