#!/usr/bin/env python3
"""Tier 0 deterministic failure-history replay tests for scripts/policy.js."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "scripts" / "policy.js"


def call_policy(expr: str, payload: object) -> object:
    script = (
        f"const p = require({json.dumps(str(POLICY))});"
        f"const data = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
        f"console.log(JSON.stringify(({expr})(p, data)));"
    )
    out = subprocess.check_output(
        ["node", "-e", script],
        input=json.dumps(payload),
        text=True,
    )
    return json.loads(out)


# Sanitized historical commit-1 vs final production diff trajectories (draftGross, finalGross, finalNet).
BLOATED_CASES = [
    ("bloat-standalone-engine", 486, 707, 707),
    ("bloat-config-rename", 726, 1983, 1511),
    ("bloat-hud-presenter", 979, 1173, 584),
    ("bloat-lifecycle-table", 1001, 983, 542),
    ("bloat-growth-940", 188, 1128, 1052),
    ("bloat-elytra-12r", 247, 458, 336),
    ("bloat-dropguard-7r", 258, 521, 453),
    ("bloat-feature-1759", 1203, 1759, 1724),
    ("bloat-feature-980", 630, 980, 929),
]

REBUILD_REFS = [
    ("ref-config-rename", 275, 275, 225),
    ("ref-hud-subtitles", 613, 654, 21),
    ("ref-combat-refactor-net-neg", 532, 912, -26),
    ("ref-elytra", 212, 246, 230),
    ("ref-rebuild-291", 197, 291, 270),
    ("ref-rebuild-376", 301, 376, 350),
    ("ref-rebuild-633", 550, 633, 590),
    ("ref-dropguard", 323, 344, 330),
]


class PolicyTest(unittest.TestCase):
    def test_size_stop_catches_all_bloated_and_passes_all_clean_rebuilds(self) -> None:
        for name, d_gross, f_gross, f_net in BLOATED_CASES:
            res = call_policy(
                "(p, d) => p.checkSizeStop(d)",
                {"draftGross": d_gross, "finalGross": f_gross, "finalNet": f_net},
            )
            self.assertTrue(res["stop"], f"expected size/growth stop on {name}: {res}")

        for name, d_gross, f_gross, f_net in REBUILD_REFS:
            res = call_policy(
                "(p, d) => p.checkSizeStop(d)",
                {"draftGross": d_gross, "finalGross": f_gross, "finalNet": f_net},
            )
            self.assertFalse(res["stop"], f"unexpected stop on clean rebuild {name}: {res}")

    def test_size_stop_ignores_zero_code_first_commit_growth(self) -> None:
        # Docs/plan-only first commit (draftGross=0) followed by a normal 600-line feature commit.
        res = call_policy(
            "(p, d) => p.checkSizeStop(d)",
            {"draftGross": 0, "finalGross": 607, "finalNet": 590},
        )
        self.assertFalse(res["stop"], res)

    def test_blocking_predicate_filters_noise_and_keeps_real_bugs(self) -> None:
        cases = [
            # Real normal-operation P1 bugs MUST block:
            ({"severity": "P1", "origin": "introduced", "faults": 0, "evidence_rung": 3, "contradicts_non_goal": False}, True),
            ({"severity": "P0", "origin": "newly-reached", "faults": 1, "evidence_rung": 4, "contradicts_non_goal": False}, True),
            ({"severity": "P1", "origin": "breaks-outcome", "faults": 0, "evidence_rung": 3, "contradicts_non_goal": False}, True),
            # Legacy finding without new metadata still blocks on P0/P1:
            ({"severity": "P1", "correctness": True}, True),
            # P2/P3 NEVER block even if legacy correctness=true (fixes codex-review vs converge-pr split-brain):
            ({"severity": "P2", "correctness": True, "origin": "introduced", "faults": 0, "evidence_rung": 3}, False),
            ({"severity": "P3", "correctness": True}, False),
            # Multi-fault compound chain (e.g. SIGKILL + corrupt journal + manual edit):
            ({"severity": "P1", "origin": "introduced", "faults": 2, "evidence_rung": 3, "contradicts_non_goal": False}, False),
            # Unrelated pre-existing base defect:
            ({"severity": "P1", "origin": "unrelated-pre-existing", "faults": 0, "evidence_rung": 3}, False),
            # Unproven prose assertion (rung < 3):
            ({"severity": "P1", "origin": "introduced", "faults": 0, "evidence_rung": 2}, False),
            # Explicitly excluded by PR Non-goals:
            ({"severity": "P1", "origin": "introduced", "faults": 1, "evidence_rung": 3, "contradicts_non_goal": True}, False),
        ]
        for finding, expected in cases:
            got = call_policy("(p, f) => p.isBlockingFinding(f)", finding)
            self.assertEqual(got, expected, finding)

    def test_lint_outcomes_flags_universal_quantifiers_unless_grave(self) -> None:
        warns = call_policy(
            "(p, xs) => p.lintOutcomes(xs)",
            [
                "Never lose a config on crash",
                "Reject any invalid header",
                "Never lose customer funds (grave)",
                "Preserve local configs on case-only renames",
            ],
        )
        self.assertEqual(len(warns), 2, warns)


if __name__ == "__main__":
    unittest.main()
