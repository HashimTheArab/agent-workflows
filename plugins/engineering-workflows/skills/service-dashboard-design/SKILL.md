---
name: service-dashboard-design
description: Use when designing, reviewing or rebuilding an operational dashboard for a live service (Grafana or similar), or the queries, thresholds and drill-downs behind one.
---

# Service Dashboard Design

A service overview answers one question: is it working for users right now, and if not, where? Build from that
question, not from the list of metrics that exist. Rules and their sources: [sources](references/sources.md).

## Method

1. Name the audience (on-call person, ops agent, owner on a phone) and the question each section answers. A panel
   that names no action someone would take from it moves to a drill-down or goes away.
2. Inventory before designing: metric names and current label values from the store, the alert rules, deploy and
   restart events. Read the code that emits a metric when its meaning is unclear.
3. Lay out the overview top to bottom, symptoms before causes:
   - **Verdict**: firing alerts, the main success ratio, error budget left (once an SLO exists), latency, users
     online, monitoring coverage. Colour only verdicts; counts stay neutral.
   - **Golden signals**: traffic, errors, latency, saturation.
   - **Where**: a table with one row per region or cell, and a status history or heatmap of the same slices. One
     red row is that slice; every row red is a shared cause.
   - **The request path in order**: success and failures by reason per stage, upstream to downstream.
   - **Dependencies and changes**: error ratio per outside service, versions running, monitoring health.
   - **Users and traffic**: now against the same time last week.
   - **Logs**, collapsed: error-line rate per slice, then the lines.
4. Resource detail (USE), runtime internals and product analytics go in drill-down dashboards, linked from panel
   titles with the time range and variables carried over.
5. Annotate deploys, restarts and config changes on every dashboard in the set.
6. Start with one draft SLO on the success ratio closest to the user, set from history and marked for the owner to
   decide. Add per-stage objectives only after that one holds up.

## Query traps

The rules hold for any metrics backend; the syntax shown is PromQL.

- `rate`/`increase` on counters, over a window. A ratio of raw counter values is a lifetime ratio: it resets on
  restart and ignores the time picker.
- Show a gauge's level as is. For its change over time use `deriv` or `delta`; `rate` on a gauge reads every drop
  as a counter reset.
- Rate, then aggregate. Aggregate histogram buckets `by (le, <slice>)` before `histogram_quantile`; `by (le)` alone
  merges every slice.
- A replaced pod or instance is a new series, so `changes(...)` misses it, and container restart counts start again
  at zero in the new pod. Count replacements from pod creation times or deploy events.
- A selector on a label or value that no longer exists returns nothing, and an empty stat can render green. A
  matcher that accepts an empty value (`=~".*"`) instead matches series without the label and shows the wrong
  scope. Check selectors and the returned labels against current values; make "no data" look unknown, not healthy.
- Both sides of a comparison use the same metric and selectors. Compare with the same time last week (`offset 1w`),
  not the previous window (`offset $__range`), which changes with the picker and lands on another time of day.
- Stats, tables and bar gauges use instant queries. `increase(x[$__interval])` changes height with zoom; use a fixed
  window and put it in the title. `topk` in a range query picks per step and floods the legend.
- Low volume: a ratio over a few events flaps between 0 and 100%. Below a minimum count show "low traffic", not a
  number. Never clamp the denominator: it turns "no events" into 0%. Show the count next to the ratio.
- A metric reported from one place cannot be split by a label it lacks; mark the panel global instead of letting
  the filter empty it. Filter process metrics by job so other exporters are not summed in.
- `count(up == 0)` misses targets that vanished. Count fresh `up == 1` targets against what should exist.

## Units, thresholds, controls

- Units match the data: 0-1 ratios as percent, binary bytes, cores as cores. Capacity as % of the real limit.
- Thresholds match the alert rules, ideally generated from the same source; mark any copied number. Without an
  alert, set them from history. Read limits from metrics, never typed constants.
- Variables come from label values, and each one filters every panel it claims to. Delete unused ones.
- Latency of successes apart from failures. No stacking when one series dwarfs the rest.
- Outside the verdict row, a "now" stat beside the same time series is a duplicate; use the legend's last value.
- Every panel has a description: what it counts, the window, what bad looks like.
- Refresh no faster than the data changes; put long-window queries in recording rules.

## Done means

For a build, all three; for a review, run what access allows and say which checks were not run. Import into a
shared instance only when asked to change it.

- Every query ran against live data and returns what its title claims, or is a marked placeholder for a metric
  that needs code.
- The dashboard was imported and rendered, and you read the screenshots: no empty or overlapping panels, the
  verdict readable on the first screen.
- The dashboard lives in version control or is generated; the live copy is not the source of truth.
