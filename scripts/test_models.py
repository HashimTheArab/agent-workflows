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
# A versioned model name: a vendor and a number ("<Vendor> 4", "<vendor>-6"), or a family with an ID-style or
# dotted version ("<family>-5", "<Family> 5.5"). A bare count ("Opus 3") is not one.
_FAMILIES = "|".join([*MANIFEST["models"], *MANIFEST["banned"]])
VERSIONED = re.compile(rf"\b(?:(?:gpt|claude|gemini)[- ]\d+|(?:{_FAMILIES})(?:-\d+|[ ]\d+[.-]\d+))", re.I)

# The review chain as other tests expect it, so a models.json upgrade needs no test edits.
_M, _R = MANIFEST["models"], MANIFEST["roles"]
PRIMARY, RISKY, SHELL = _M[_R["reviewPrimary"]], _M[_R["reviewRisky"]], _M[_R["shell"]]
CLAUDE, LAST = _M[_R["reviewFallback"][0]], _M[_R["reviewFallback"][-1]]
HOST_JUDGE = next(_M[k] for k in [_R["judge"], *_R["reviewFallback"]] if _M[k]["driver"] == "codex")  # judge on the Codex host
_ROLES = {"PRIMARY": PRIMARY, "RISKY": RISKY, "SHELL": SHELL, "CLAUDE": CLAUDE, "LAST": LAST, "HOST_JUDGE": HOST_JUDGE}


def fill(text: str) -> str:
    """Replaces @ROLE.field@ (e.g. @LAST.id@) in fake scripts and expected text."""
    return re.sub(r"@([A-Z_]+)\.(\w+)@", lambda m: _ROLES[m[1]][m[2]], text)


def checked_files() -> list[Path]:
    """Tracked files, including tests, leaving out models.json and frozen eval logs."""
    names = subprocess.run(["git", "-C", str(ROOT), "ls-files"], check=True, capture_output=True, text=True).stdout.split()
    return [ROOT / n for n in names if n != "models.json" and not n.startswith("evals/")]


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
        for f in checked_files():
            for n, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                self.assertIsNone(banned.search(line), f"{f.relative_to(ROOT)}:{n}")

    def test_model_versions_live_only_in_manifest(self) -> None:
        names = [n for m in MANIFEST["models"].values() for n in (m["id"], m["label"])]
        for name in names:
            self.assertIsNotNone(VERSIONED.search(name), f"the drift pattern misses {name}")
        for f in checked_files():
            for n, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                where = f"{f.relative_to(ROOT)}:{n}"
                self.assertIsNone(VERSIONED.search(line), where)
                self.assertFalse([i for i in names if i in line], where)

    def test_native_workflow_aliases_match_manifest(self) -> None:
        source = WORKFLOW.read_text(encoding="utf-8")
        for const, role in (("JUDGE", "judge"), ("SHELL", "shell")):
            m = MANIFEST["models"][MANIFEST["roles"][role]]
            found = re.search(const + r" = \{ model: '([^']+)', effort: '([^']+)' \}", source)
            self.assertIsNotNone(found, const)
            self.assertEqual(found.groups(), (m["claudeAlias"], m["effort"]), const)

    def test_default_fixer_and_primary_reviewer_use_distinct_families(self) -> None:
        exec_model = MANIFEST["models"][MANIFEST["roles"]["execute"]]
        rev_model = MANIFEST["models"][MANIFEST["roles"]["reviewPrimary"]]
        self.assertNotEqual(exec_model["driver"], rev_model["driver"])
        for name, profile in MANIFEST.get("profiles", {}).items():
            eff_exec = MANIFEST["models"][profile.get("execute", MANIFEST["roles"]["execute"])]
            eff_rev = MANIFEST["models"][profile.get("reviewPrimary", MANIFEST["roles"]["reviewPrimary"])]
            self.assertNotEqual(eff_exec["driver"], eff_rev["driver"], f"profile {name} shares fixer/reviewer family")

    def test_neon_opus_profile_defines_distinct_dual_review_roles(self) -> None:
        profile = MANIFEST["profiles"]["neon-opus"]
        self.assertEqual(profile["coordinator"], "neon")
        self.assertEqual(profile["execute"], "sol")
        self.assertEqual(profile["reviewPrimary"], "opus")
        self.assertEqual(profile["reviewRisky"], "astra")
        self.assertEqual(profile["judge"], "opus")
        self.assertNotEqual(profile["reviewPrimary"], profile["reviewRisky"])


if __name__ == "__main__":
    unittest.main()
