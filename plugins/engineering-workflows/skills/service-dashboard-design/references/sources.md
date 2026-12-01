# Sources

The published source behind each sourced rule in the skill. Quotes are short and verbatim. Rules not listed here (for example some query traps, low-traffic display and the done checks) are the skill's own reasoning from running these queries.

## Question, audience, layout

- A dashboard answers one question and goes from general to specific: "A dashboard should tell a story or answer a
  question"; "large to small or general to specific". Request and error rate left, duration right, one row per
  service, row order follows the data flow.
  [Grafana best practices](https://grafana.com/docs/grafana/latest/visualizations/dashboards/build-dashboards/best-practices/)
- Start from the dashboard's goal. Overview group at the top; macro to micro; upstream to downstream.
  [Datadog effective dashboards](https://github.com/DataDog/effective-dashboards/blob/main/guidelines.md),
  [Datadog integration dashboards](https://docs.datadoghq.com/extend/integrations/create-an-integration-dashboard/)
- Different views for different audiences; be ready to drill down ad hoc.
  [SRE Workbook: Monitoring](https://sre.google/workbook/monitoring/)
- One overview per system, then service dashboards, logs and traces.
  [incident.io](https://incident.io/blog/building-on-call-our-observability-strategy)

## Golden signals, symptoms first

- Dashboards "normally include some form of the four golden signals" (latency, traffic, errors, saturation). Spend
  "much more effort on catching symptoms than causes". Separate the latency of successful and failed requests.
  Saturation needs a utilization target, because systems degrade before 100%.
  [SRE Book ch. 6](https://sre.google/sre-book/monitoring-distributed-systems/)
- RED (rate, errors, duration) for services, USE (utilization, saturation, errors) for resources: "The USE method
  tells you how happy your machines are, the RED method tells you how happy your users are."
  [Grafana best practices](https://grafana.com/docs/grafana/latest/visualizations/dashboards/build-dashboards/best-practices/),
  [The RED method](https://grafana.com/blog/the-red-method-how-to-instrument-your-services/)
- Work metrics (throughput, success, errors, performance) show top-level health; resource metrics explain it.
  Investigate from the highest-level symptom down.
  [Datadog: collecting data](https://www.datadoghq.com/blog/monitoring-101-collecting-data/),
  [Datadog: investigation](https://www.datadoghq.com/blog/monitoring-101-investigation/),
  [Datadog: alerting](https://www.datadoghq.com/blog/monitoring-101-alerting/)
- Users online is a health signal of its own: an outage timeline starts from "the number of online players dropped
  to 50% of normal".
  [Roblox return to service](https://about.roblox.com/newsroom/2022/01/roblox-return-to-service-10-28-10-31-2021)
- Show concurrent users and the platform split, and the absolute count next to any failure rate.
  [Roblox performance analytics](https://create.roblox.com/docs/en-us/production/analytics/performance.md)

## SLOs and the verdict row

- An SLI is good events over total events. SLI metrics "should appear prominently in your service's dashboard,
  ideally on its landing page". A four-week rolling window is a good default. Measure close to the user.
  [SRE Workbook: Implementing SLOs](https://sre.google/workbook/implementing-slos/),
  [SRE Workbook: Monitoring](https://sre.google/workbook/monitoring/)
- "With a single click, it becomes possible to know whether a service currently meets or doesn't meet user
  expectations." [Meta SLICK](https://engineering.fb.com/2021/12/13/production-engineering/slick/)
- Burn rate paging: 14.4x over 1 h with a 5 min short window, 6x over 6 h with 30 min; ticket at 1x over 3 d. At
  10 requests an hour "a single failed request results in an hourly error rate of 10%": low-traffic services need
  longer windows, volume gates or synthetic traffic.
  [SRE Workbook: Alerting on SLOs](https://sre.google/workbook/alerting-on-slos/)
- Pages go through alerts; nobody should watch a screen. Dashboards hold subcritical problems.
  [SRE Book ch. 6](https://sre.google/sre-book/monitoring-distributed-systems/),
  [SRE Book: Practical alerting](https://sre.google/sre-book/practical-alerting/)

## Alerts and dashboards agree

- "Most dashboards should be linked to by alerts." [Grafana best practices](https://grafana.com/docs/grafana/latest/visualizations/dashboards/build-dashboards/best-practices/)
- Generate dashboards "in sync with the generated alerts"; alert on ratios so magnitude changes do not matter.
  [Uber: observability at scale](https://www.uber.com/blog/observability-at-scale/)
- A monitor summary in the overview group. [Datadog integration dashboards](https://docs.datadoghq.com/extend/integrations/create-an-integration-dashboard/)
- Show alerts on the service summary page.
  [Riot: operating services](https://www.riotgames.com/en/news/improving-developer-experience-operating-services)

## Where: slices

- Monitor at the city level, not only the total. [Uber: observability at scale](https://www.uber.com/blog/observability-at-scale/)
- An outage confined to one zone was hidden by aggregate metrics.
  [Discord voice outage](https://discord.com/blog/behind-the-scenes-of-the-3-25-26-voice-outage)
- Slice by region, client OS and release so local regressions show before the total moves.
  [Meta Systems @Scale Tel Aviv 2019](https://engineering.fb.com/2019/12/20/core-infra/systems-scale-tel-aviv-2019/),
  [Cursor: app stability](https://cursor.com/blog/app-stability)
- Automated dimension analysis when an alert fires; a by-slice table does the same job by hand.
  [Meta DrP](https://engineering.fb.com/2025/12/19/data-infrastructure/drp-metas-root-cause-analysis-platform-at-scale/)
- Many items over time go in one status history, not a wall of gauges; "all versions suddenly go red at the same
  time" points at a shared cause. Thresholds from history: a random threshold means "the same metric can look good or
  bad for no real reason".
  [Grafana: how EA monitors 200 metrics](https://grafana.com/blog/from-chaos-to-clarity-with-grafana-dashboards-how-video-game-company-ea-monitors-200-metrics/)

## Dependencies, changes, monitoring health

- Monitor responses from direct dependencies, and the version of the binary; surface changes on dashboards.
  [SRE Workbook: Monitoring](https://sre.google/workbook/monitoring/)
- "Most incidents and outages happen due to configuration changes or deployments."
  [Uber: observability at scale](https://www.uber.com/blog/observability-at-scale/)
- Show nearby deployments next to health.
  [Netflix Telltale (InfoQ)](https://www.infoq.com/news/2020/09/netflix-presents-telltale/)
- One place for service status and location.
  [Riot: running online services, part V](https://technology.riotgames.com/news/running-online-services-riot-part-v)
- Monitoring that depends on the failing system leaves you blind; show whether telemetry itself is healthy. Data
  "more than four to five minutes stale" slows response.
  [Roblox return to service](https://about.roblox.com/newsroom/2022/01/roblox-return-to-service-10-28-10-31-2021),
  [SRE Workbook: Monitoring](https://sre.google/workbook/monitoring/)

## Hierarchy, variables, upkeep

- Maturity model: template variables instead of copies, JSON in version control, hierarchical dashboards with
  drill-downs, no editing in the browser, generate from code. Panel descriptions document each panel.
  [Grafana best practices](https://grafana.com/docs/grafana/latest/visualizations/dashboards/build-dashboards/best-practices/),
  [Grafana dashboard types](https://grafana.com/blog/2022/06/06/grafana-dashboards-a-complete-guide-to-all-the-different-types-you-can-build/)
- Treat monitoring configuration as code. Signals no dashboard or alert uses are candidates for removal.
  [SRE Workbook: Monitoring](https://sre.google/workbook/monitoring/),
  [SRE Book ch. 6](https://sre.google/sre-book/monitoring-distributed-systems/)
- Describe template variables in the dashboard description.
  [Datadog effective dashboards](https://github.com/DataDog/effective-dashboards/blob/main/guidelines.md)
- An overview that leads to drill-downs by directed browsing, built for tired on-call readers.
  [Grafana: foolproof Kubernetes dashboards](https://grafana.com/blog/grafana-labs-at-kubecon-foolproof-kubernetes-dashboards-for-sleep-deprived-on-calls/)

## Reading and query cost

- Less to read; colour for meaning; compare like with like; normalize axes; stacking can "hide
  important data". [Grafana best practices](https://grafana.com/docs/grafana/latest/visualizations/dashboards/build-dashboards/best-practices/)
- Colour "to improve readability, not for style"; semantic colour only where there are obvious thresholds.
  [Datadog integration dashboards](https://docs.datadoghq.com/extend/integrations/create-an-integration-dashboard/)
- Instant queries for current values; consolidate repeated panels; avoid needless refresh.
  [Grafana: query performance](https://grafana.com/blog/grafana-dashboards-tips-for-optimizing-query-performance/),
  [Grafana best practices](https://grafana.com/docs/grafana/latest/visualizations/dashboards/build-dashboards/best-practices/)
- Log counts and rates on the overview; raw lines one click away.
  [Grafana: log dashboards](https://grafana.com/blog/6-easy-ways-to-improve-your-log-dashboards-with-grafana-and-grafana-loki/)

## Query semantics

- Counter resets, `rate` and `increase` for counters, `deriv`/`delta` for gauges, rate before aggregation,
  histogram aggregation `by (le)`. [PromQL functions](https://prometheus.io/docs/prometheus/latest/querying/functions/)

## Where sources differ

- **Baseline.** 24 h ago keeps the time of day but not the weekday; last week keeps both, so this skill uses it.
  The previous window keeps neither.
- **Logs on the overview.** Grafana's log guidance puts only counts on the overview; this skill keeps a
  collapsed logs row there, with the count panel first.
- **User counts on a health page.** Roblox treats users online as a health signal; business mixes (paid share,
  revenue) have no good or bad threshold and belong on a product dashboard.
- **Expected inventory.** Counting targets against "what should exist" needs an expected count. Grafana's maturity
  model argues against hand-kept lists; derive it from the orchestrator's desired state where possible, and mark
  any hard-coded number.
- **SLO window.** The workbook suggests four weeks; its burn-rate table assumes 30 days. Either works; pick one
  and use it everywhere.
- **Company sources.** Netflix, Uber and Riot publish practices, not dashboard layouts. xAI and Cursor publish
  nothing on internal dashboards beyond Cursor's release-regression note.
