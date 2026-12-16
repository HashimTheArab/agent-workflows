# Paired Click changes

Run all six [requests](tasks.json) once per arm in the listed order, alternating the first
arm launched. Use fresh copies of each [Click](https://github.com/pallets/click) base
tree without upstream history. Give both builders the same request, visible test modules,
Python environment and Codex model (GPT-6.3 Astra, high). Allow normal testing and
self-review. No looking up upstream code, reference tests or other solutions.

- Solo gets one fresh session without the plugin or outside review.
- Loop follows delivery-loop at 4af5bb8. For these public behavior changes, get two
  independent designs, then build and run the stock Codex converge-pr runner on a local
  Git remote. Emulate only PR metadata, an empty bot feed and body updates. Count a
  handoff even if its code passes.

Primary outcome per pair is whether the listed modules pass in a fresh tree with the
candidate's source and the reference commit's tests. Check first that the base passes
its own modules, fails the reference checks and the reference passes them. Keep the
reference tests out of all agent checkouts. Score initial loop builds too, separately.

Record elapsed time, model calls, source churn, review rounds and readiness. Keep failures
and ties. Allow 15 minutes per builder and 30 minutes for review. Resume only infrastructure
failures, recording them. No task replacement, solution retries or changes after scoring.
