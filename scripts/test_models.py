#!/usr/bin/env python3
from __future__ import annotations

import json
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / "models.json").read_text(encoding="utf-8"))
WORKFLOW = ROOT / "plugins" / "engineering-workflows" / "workflows" / "converge-pr.js"
# A model family followed by a version, e.g. an ID or a display label.
VERSIONED = re.compile(r"\b(?:gpt|claude|gemini|opus|sonnet|haiku|fable|sol|astra|neon)[- ]?\d+(?:[.-]\d+)*\b", re.I)


def live_files() -> list[Path]:
    """Tracked files that ship, leaving out models.json, frozen eval logs and test fixtures."""
    names = subprocess.run(["git", "-C", str(ROOT), "ls-files"], check=True, capture_output=True, text=True).stdout.split()
    return [ROOT / n for n in names
            if n != "models.json" and not n.startswith("evals/") and not Path(n).name.startswith("test_")]


def role_keys() -> list[tuple[str, str]]:
    out = []
    for name, value in MANIFEST["roles"].items():
        out += [(f"roles.{name}", k) for k in (value if isinstance(value, list) else [value])]
    for profile, roles in MANIFEST["profiles"].items():
        out += [(f"profiles.{profile}.{name}", k) for name, k in roles.items()]
    return out


class ModelsManifestTest(unittest.TestCase):
    def test_roles_name_defined_models(self) -> None:
        for where, key in role_keys():
            if where != "roles.coordinatorDefault":
                self.assertIn(key, MANIFEST["models"], where)
        for key, m in MANIFEST["models"].items():
            self.assertLessEqual({"id", "driver", "effort", "label"}, m.keys(), key)

    def test_no_banned_model_is_defined_or_used(self) -> None:
        banned = re.compile(r"\b(?:" + "|".join(map(re.escape, MANIFEST["banned"])) + r")\b", re.I)
        for key, m in MANIFEST["models"].items():
            self.assertIsNone(banned.search(" ".join([key, m["id"], m["label"], m.get("claudeAlias", "")])), key)
        for where, key in role_keys():
            self.assertIsNone(banned.search(key), where)
        for f in live_files():
            for n, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                self.assertIsNone(banned.search(line), f"{f.relative_to(ROOT)}:{n}")

    def test_model_versions_live_only_in_manifest(self) -> None:
        ids = [m["id"] for m in MANIFEST["models"].values()]
        for f in live_files():
            for n, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                where = f"{f.relative_to(ROOT)}:{n}"
                self.assertIsNone(VERSIONED.search(line), where)
                self.assertFalse([i for i in ids if i in line], where)

    def test_native_workflow_aliases_match_manifest(self) -> None:
        source = WORKFLOW.read_text(encoding="utf-8")
        for const, role in (("JUDGE", "judge"), ("SHELL", "shell")):
            m = MANIFEST["models"][MANIFEST["roles"][role]]
            found = re.search(const + r" = \{ model: '([^']+)', effort: '([^']+)' \}", source)
            self.assertIsNotNone(found, const)
            self.assertEqual(found.groups(), (m["claudeAlias"], m["effort"]), const)


if __name__ == "__main__":
    unittest.main()
