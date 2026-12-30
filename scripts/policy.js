// Single source of truth for deterministic review blocking and size-stop policy.
// Shared by codex-review.js, converge-pr.js, and Tier 0 failure-history tests.
'use strict'

const SMALL_LINES = 150
const MAX_ROUNDS = 2
const DEFAULT_MAX_TOTAL_GROSS = 800
const DEFAULT_MAX_TOTAL_NET = 300
const DEFAULT_MAX_GROWTH_GROSS = 200
const DEFAULT_MIN_NET_FOR_GROWTH = 250

const UNIVERSAL_QUANTIFIER = /\b(?:never|any|all)\b/i

/**
 * Deterministic blocking predicate shared by codex-review and converge-pr.
 * Legacy findings that omit origin/faults/evidence_rung fall back cleanly to P0/P1.
 */
function isBlockingFinding(f) {
  if (!f || (f.severity !== 'P0' && f.severity !== 'P1')) return false
  if (f.contradicts_non_goal === true) return false
  if (f.origin === 'pre-existing' || f.origin === 'unrelated-pre-existing') return false
  if (typeof f.faults === 'number' && f.faults > 1) return false
  if (typeof f.evidence_rung === 'number' && f.evidence_rung < 3) return false
  return true
}

/**
 * Mechanical size & growth stop (pause and hand back to owner; never auto-rewrite).
 * Empirically calibrated (Tier 0 v2e across 98 commit-by-commit PRs + 409 cross-repo PRs):
 * - Total cap trips when gross non-test additions > 800 AND net non-test > 300 (avoids flagging code-deleting refactors).
 * - Review growth trips when draft had prod code (>0), gross growth > +200, AND final net > 250.
 */
function checkSizeStop({
  draftGross = 0,
  finalGross = 0,
  finalNet = 0,
  maxTotalGross = DEFAULT_MAX_TOTAL_GROSS,
  maxTotalNet = DEFAULT_MAX_TOTAL_NET,
  maxGrowthGross = DEFAULT_MAX_GROWTH_GROSS,
  minNetForGrowth = DEFAULT_MIN_NET_FOR_GROWTH,
} = {}) {
  if (finalGross > maxTotalGross && finalNet > maxTotalNet) {
    return {
      stop: true,
      kind: 'total-size',
      reason: `non-test additions reached +${finalGross} (net ${finalNet >= 0 ? '+' : ''}${finalNet}), exceeding the +${maxTotalGross} gross / +${maxTotalNet} net limit without owner-accepted`,
    }
  }
  const growth = draftGross > 0 ? finalGross - draftGross : 0
  if (growth > maxGrowthGross && finalNet > minNetForGrowth) {
    return {
      stop: true,
      kind: 'review-growth',
      reason: `review fixes grew non-test additions by +${growth} (+${draftGross} -> +${finalGross}, net ${finalNet >= 0 ? '+' : ''}${finalNet}), exceeding the +${maxGrowthGross} growth stop`,
    }
  }
  return { stop: false, kind: '', reason: '' }
}

/** Flag universal quantifiers in outcome lines unless explicitly marked grave. */
function lintOutcomes(outcomes) {
  const warnings = []
  for (const line of outcomes || []) {
    const s = String(line || '').trim()
    if (!s || /\bgrave\b/i.test(s)) continue
    if (UNIVERSAL_QUANTIFIER.test(s)) warnings.push(s)
  }
  return warnings
}

module.exports = {
  SMALL_LINES,
  MAX_ROUNDS,
  DEFAULT_MAX_TOTAL_GROSS,
  DEFAULT_MAX_TOTAL_NET,
  DEFAULT_MAX_GROWTH_GROSS,
  DEFAULT_MIN_NET_FOR_GROWTH,
  isBlockingFinding,
  checkSizeStop,
  lintOutcomes,
}
